"""Real HTTP boundaries with synthetic services; SQL ownership is tested separately."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.core.security import get_current_user
from app.db.connection import get_db
from app.main import app
from app.models.auth import CurrentUser
from app.services.symptom_intake_service import SymptomIntakeService

ROOT = "/api/v1/patients/me/symptom-intakes"


@pytest.fixture
def patient_dependencies():
    def database() -> MagicMock:
        return MagicMock()

    user = CurrentUser(id=uuid4(), email="synthetic@invalid.test", role="patient")
    previous = dict(app.dependency_overrides)
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = database
    try:
        yield user
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_owned_read_is_private_no_store(client, patient_dependencies, monkeypatch):
    active = AsyncMock(return_value=None)
    monkeypatch.setattr(SymptomIntakeService, "active", active)
    response = client.get(ROOT + "/active?session_id=default")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.json() is None
    active.assert_awaited_once_with("default")


@pytest.mark.parametrize("role", ["clinician", "admin"])
def test_private_intake_has_no_staff_route(client, patient_dependencies, monkeypatch, role):
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        id=uuid4(), email="synthetic@invalid.test", role=role
    )
    active = AsyncMock()
    monkeypatch.setattr(SymptomIntakeService, "active", active)
    assert client.get(ROOT + "/active").status_code == 403
    active.assert_not_awaited()


@pytest.mark.parametrize(
    "extra", [{"patient_id": str(uuid4())}, {"timezone": "UTC"}, {"answers": {"severity": 9}}]
)
def test_start_rejects_browser_identity_and_answers(
    client, patient_dependencies, monkeypatch, extra
):
    start = AsyncMock()
    monkeypatch.setattr(SymptomIntakeService, "start", start)
    response = client.post(
        ROOT, json={"source_message_id": str(uuid4()), "session_id": "default", **extra}
    )
    assert response.status_code == 422
    start.assert_not_awaited()


@pytest.mark.parametrize("consent", [False, None, "yes", 1])
def test_confirmation_requires_explicit_true_consent(
    client, patient_dependencies, monkeypatch, consent
):
    confirm = AsyncMock()
    monkeypatch.setattr(SymptomIntakeService, "confirm", confirm)
    response = client.post(
        ROOT + f"/{uuid4()}/confirm",
        json={
            "expected_revision": 4,
            "confirmation_id": str(uuid4()),
            "preview_hash": "a" * 64,
            "consent": consent,
        },
    )
    assert response.status_code == 422
    confirm.assert_not_awaited()


def test_reply_is_private_and_cannot_carry_confirmation(client, patient_dependencies, monkeypatch):
    reply = AsyncMock(return_value={"status": "collecting"})
    monkeypatch.setattr(SymptomIntakeService, "reply", reply)
    body = {
        "expected_revision": 2,
        "mutation_id": str(uuid4()),
        "question_id": "severity",
        "text": "cinco",
        "locale": "es-MX",
        "input_mode": "voice",
    }
    url = ROOT + f"/{uuid4()}/reply"
    response = client.post(url, json=body)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "private, no-store"
    assert client.post(url, json={**body, "consent": True}).status_code == 422
    assert reply.await_count == 1


def batch_body(**overrides):
    return {
        "expected_revision": 3,
        "mutation_id": str(uuid4()),
        "locale": "es-MX",
        "items": [{"question_id": "description", "state": "answered", "value": "Synthetic"}],
        **overrides,
    }


def test_answer_batch_is_private_and_lists_medicines(client, patient_dependencies, monkeypatch):
    answer_batch = AsyncMock(return_value={"status": "collecting", "locale": "es-MX"})
    monkeypatch.setattr(SymptomIntakeService, "answer_batch", answer_batch)
    monkeypatch.setattr(
        "app.services.symptom_intake_service.active_medications", AsyncMock(return_value=[])
    )
    response = client.post(ROOT + f"/{uuid4()}/answer-batch", json=batch_body())
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.json() == {"status": "collecting", "locale": "es-MX", "medications": []}
    answer_batch.assert_awaited_once()


ITEM = {"question_id": "description", "state": "answered", "value": "Synthetic"}


@pytest.mark.parametrize(
    "body",
    [
        batch_body(patient_id=str(uuid4())),
        batch_body(items=[{**ITEM, "provenance": "record_confirmed"}]),
        batch_body(items=[{**ITEM, "origin": {"kind": "suggestion", "value": "x"}}]),
        batch_body(items=[{**ITEM, "origin": {"kind": "model"}}]),
        batch_body(items=[{**ITEM, "input_mode": "typed"}]),
        batch_body(items=[ITEM, ITEM]),
        batch_body(items=[]),
        batch_body(items=[{**ITEM, "question_id": f"q{i}"} for i in range(13)]),
        batch_body(
            items=[
                {
                    **ITEM,
                    "origin": {"kind": "record", "medication_ids": [str(uuid4())] * 2},
                }
            ]
        ),
    ],
)
def test_answer_batch_rejects_unknown_fields_and_malformed_items(
    client, patient_dependencies, monkeypatch, body
):
    answer_batch = AsyncMock()
    monkeypatch.setattr(SymptomIntakeService, "answer_batch", answer_batch)
    assert client.post(ROOT + f"/{uuid4()}/answer-batch", json=body).status_code == 422
    answer_batch.assert_not_awaited()


def test_answer_batch_for_an_unowned_intake_is_one_non_enumerating_denial(
    client, patient_dependencies
):
    from postgrest.exceptions import APIError

    database = MagicMock()
    database.rpc.return_value.execute.side_effect = APIError(
        {"code": "42501", "message": "Intake unavailable"}
    )
    app.dependency_overrides[get_db] = lambda: database
    bodies = [client.post(ROOT + f"/{uuid4()}/answer-batch", json=batch_body()) for _ in range(2)]
    assert [b.status_code for b in bodies] == [403, 403]
    assert bodies[0].json() == bodies[1].json()
    assert bodies[0].json()["error"]["message"] == "Intake unavailable"


def test_stale_medicine_is_a_standard_error_without_the_id(
    client, patient_dependencies, monkeypatch
):
    from tests.unit.intake.test_answer_batch import v2_bundle

    bundle = v2_bundle()
    resolved = {
        q.id: {"state": "unknown", "value": None}
        for q in bundle.questions[: [q.id for q in bundle.questions].index("product")]
    }
    row = {
        "id": str(uuid4()),
        "revision": 3,
        "locale": "es-MX",
        "library_version": bundle.version,
        "answers": resolved,
    }
    monkeypatch.setattr(SymptomIntakeService, "_read_row", AsyncMock(return_value=row))
    monkeypatch.setattr(SymptomIntakeService, "library", MagicMock(return_value=bundle))
    monkeypatch.setattr(
        "app.services.symptom_intake_service.active_medications", AsyncMock(return_value=[])
    )
    call = AsyncMock()
    monkeypatch.setattr(SymptomIntakeService, "_call", call)
    medication_id = str(uuid4())
    item = {
        "question_id": "product",
        "state": "answered",
        "origin": {"kind": "record", "medication_ids": [medication_id]},
    }
    response = client.post(ROOT + f"/{row['id']}/answer-batch", json=batch_body(items=[item]))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INTAKE_CANDIDATE_STALE"
    assert medication_id not in response.text
    call.assert_not_awaited()
