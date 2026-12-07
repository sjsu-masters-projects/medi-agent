"""Grouped answers, record-confirmed medicines and per-answer provenance (synthetic data)."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4, uuid5

import pytest

from app.core.exceptions import ValidationError
from app.intake.library import Bundle
from app.models.auth import CurrentUser
from app.models.symptom_intake import IntakeAnswer, IntakeAnswerBatch
from app.services.symptom_intake_service import SymptomIntakeService

STEP_ONE = ["description", "location", "onset", "duration", "course"]
SOURCE = "Me duele la cabeza desde ayer, 6 de 10"


def v2_bundle() -> Bundle:
    path = Path(__file__).parents[3] / "src/app/intake/question_library/v2.json"
    return Bundle.model_validate(json.loads(path.read_text()))


class FakeQuery:
    """Applies the filters the service sends to an in-memory synthetic medications table."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, Any]] = []

    def select(self, _columns: str) -> "FakeQuery":
        return self

    def eq(self, column: str, value: Any) -> "FakeQuery":
        self.calls.append(("eq", (column, value)))
        self.rows = [r for r in self.rows if r[column] == value]
        return self

    def in_(self, column: str, values: list[str]) -> "FakeQuery":
        self.calls.append(("in", (column, list(values))))
        self.rows = [r for r in self.rows if r[column] in values]
        return self

    def order(self, column: str) -> "FakeQuery":
        self.rows = sorted(self.rows, key=lambda r: r[column])
        return self

    def limit(self, count: int) -> "FakeQuery":
        self.rows = self.rows[:count]
        return self

    def execute(self) -> SimpleNamespace:
        return SimpleNamespace(data=[dict(r) for r in self.rows])


class FakeIntake:
    """The revision and mutation-replay rules of `symptom_intake_operation` 'answer'."""

    def __init__(self, row: dict[str, Any], fail_on_call: int | None = None) -> None:
        self.row = row
        self.mutations: dict[str, dict[str, Any]] = {}
        self.fail_on_call = fail_on_call
        self.calls = 0

    async def __call__(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert action == "answer"
        self.calls += 1
        if self.calls == self.fail_on_call:
            raise ValidationError("uncertain", code="INTAKE_PERSISTENCE_UNAVAILABLE")
        saved = self.mutations.get(payload["mutation_id"])
        if saved is not None:
            if saved != payload:
                raise ValidationError("conflict", code="INTAKE_MUTATION_CONFLICT")
            return dict(self.row)
        if payload["expected_revision"] != self.row["revision"]:
            raise ValidationError("conflict", code="INTAKE_REVISION_CONFLICT")
        answer = payload["answer"]
        self.row = {
            **self.row,
            "revision": self.row["revision"] + 1,
            "answers": {**self.row["answers"], answer["question_id"]: answer},
        }
        self.mutations[payload["mutation_id"]] = payload
        return dict(self.row)


def setup(
    answers: dict[str, Any] | None = None,
    medications: list[dict[str, Any]] | None = None,
    fail_on_call: int | None = None,
) -> tuple[SymptomIntakeService, FakeIntake, list[FakeQuery]]:
    patient = uuid4()
    bundle = v2_bundle()
    row = {
        "id": str(uuid4()),
        "patient_id": str(patient),
        "revision": 3,
        "library_version": bundle.version,
        "library_hash": bundle.checksum,
        "locale": "es-MX",
        "timezone": "America/Los_Angeles",
        "session_id": "default",
        "source_message_id": str(uuid4()),
        "status": "collecting",
        "answers": answers or {},
    }
    queries: list[FakeQuery] = []

    def table(name: str) -> FakeQuery:
        assert name == "medications"
        query = FakeQuery(
            [{**m, "patient_id": m.get("patient_id", str(patient))} for m in medications or []]
        )
        queries.append(query)
        return query

    db = MagicMock()
    db.table.side_effect = table
    svc = SymptomIntakeService(
        db, CurrentUser(id=patient, email="synthetic@invalid.test", role="patient")
    )
    svc.library = MagicMock(return_value=bundle)
    fake = FakeIntake(row, fail_on_call)
    svc._read_row = AsyncMock(side_effect=lambda _id: dict(fake.row))
    svc._call = AsyncMock(side_effect=fake.__call__)
    svc._source = AsyncMock(return_value={"content": SOURCE})
    svc.interrupt = AsyncMock(return_value={"status": "interrupted_safety"})
    return svc, fake, queries


def batch(items: list[dict[str, Any]], **overrides: Any) -> IntakeAnswerBatch:
    return IntakeAnswerBatch.model_validate(
        {
            "expected_revision": 3,
            "mutation_id": str(uuid4()),
            "locale": "es-MX",
            "items": items,
            **overrides,
        }
    )


def text_items(ids: list[str]) -> list[dict[str, Any]]:
    return [{"question_id": q, "state": "answered", "value": f"Synthetic {q}"} for q in ids]


def resolved(ids: list[str]) -> dict[str, Any]:
    return {q: {"state": "unknown", "value": None} for q in ids}


METFORMIN = {
    "id": str(uuid4()),
    "name": "Metformina",
    "dosage": "500 mg",
    "frequency": "twice daily",
    "route": "oral",
    "is_active": True,
}
LISINOPRIL = {
    "id": str(uuid4()),
    "name": "Lisinopril",
    "dosage": "10 mg",
    "frequency": "every morning after the walk",
    "route": "other",
    "is_active": True,
}
STOPPED = {
    "id": str(uuid4()),
    "name": "Aspirina",
    "dosage": "81 mg",
    "frequency": "daily",
    "route": "oral",
    "is_active": False,
}


@pytest.mark.asyncio
async def test_step_is_written_in_release_order_with_derived_ids_and_revisions():
    svc, fake, _ = setup()
    data = batch(text_items(STEP_ONE))
    result = await svc.answer_batch(UUID(fake.row["id"]), data)

    payloads = [call.args[1] for call in svc._call.await_args_list]
    assert [p["answer"]["question_id"] for p in payloads] == STEP_ONE
    assert [p["expected_revision"] for p in payloads] == [3, 4, 5, 6, 7]
    assert [p["mutation_id"] for p in payloads] == [
        str(uuid5(data.mutation_id, f"{i}:{q}")) for i, q in enumerate(STEP_ONE)
    ]
    assert fake.row["revision"] == 8
    assert result["current_question"]["id"] == "severity"


@pytest.mark.asyncio
async def test_out_of_order_items_are_sorted_into_release_order():
    svc, fake, _ = setup()
    await svc.answer_batch(UUID(fake.row["id"]), batch(text_items(list(reversed(STEP_ONE)))))
    assert [c.args[1]["answer"]["question_id"] for c in svc._call.await_args_list] == STEP_ONE


@pytest.mark.asyncio
async def test_an_item_ahead_of_the_current_question_rejects_the_whole_group_unwritten():
    svc, fake, _ = setup()
    with pytest.raises(ValidationError) as error:
        await svc.answer_batch(UUID(fake.row["id"]), batch(text_items(["description", "course"])))
    assert error.value.code == "INTAKE_ANSWER_INVALID"
    svc._call.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_after_partial_failure_replays_done_items_and_completes_the_rest():
    svc, fake, _ = setup(fail_on_call=3)
    data = batch(text_items(STEP_ONE))
    with pytest.raises(ValidationError):
        await svc.answer_batch(UUID(fake.row["id"]), data)
    assert sorted(fake.row["answers"]) == ["description", "location"]

    result = await svc.answer_batch(UUID(fake.row["id"]), data)

    assert sorted(fake.row["answers"]) == sorted(STEP_ONE)
    assert fake.row["revision"] == 8  # five writes, no duplicates
    assert len(fake.mutations) == 5
    assert result["current_question"]["id"] == "severity"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "item",
    [
        {"question_id": "course", "state": "answered", "value": "No puedo respirar"},
        {
            "question_id": "course",
            "state": "answered",
            "value": "Igual",
            "wording": "tomé dos tabletas de más",
        },
    ],
)
async def test_a_floor_hit_on_any_item_interrupts_before_anything_is_stored(item):
    svc, fake, _ = setup()
    items = text_items(STEP_ONE[:-1]) + [item]
    data = batch(items)
    result = await svc.answer_batch(UUID(fake.row["id"]), data)

    assert result["status"] == "interrupted_safety"
    svc._call.assert_not_awaited()
    svc.library.assert_not_called()
    _row, request, _decision = svc.interrupt.await_args.args
    assert request == {"expected_revision": 3, "mutation_id": str(data.mutation_id)}


@pytest.mark.asyncio
async def test_a_medication_error_in_a_record_addition_interrupts_before_any_write():
    svc, fake, _ = setup(resolved(STEP_ONE + ["severity", "associated", "red_flags"]))
    item = {
        "question_id": "concomitant",
        "state": "answered",
        "origin": {"kind": "record", "addition": "tomé dos tabletas de más"},
    }
    assert (await svc.answer_batch(UUID(fake.row["id"]), batch([item])))[
        "status"
    ] == "interrupted_safety"
    svc._call.assert_not_awaited()


@pytest.mark.asyncio
async def test_product_record_answer_is_rebuilt_from_the_active_record():
    svc, fake, queries = setup(
        resolved(STEP_ONE + ["severity", "associated", "red_flags"]), [METFORMIN, LISINOPRIL]
    )
    item = {
        "question_id": "product",
        "state": "answered",
        "value": {"concern": True, "name": "Browser-supplied name"},
        "origin": {"kind": "record", "medication_ids": [METFORMIN["id"]]},
    }
    await svc.answer_batch(UUID(fake.row["id"]), batch([item]))

    saved = fake.row["answers"]["product"]
    assert saved["value"] == {
        "concern": True,
        "name": "Metformina",
        "strength": "500 mg",
        "dose": "Dos veces al día",
        "route": "Por la boca",
    }
    assert saved["provenance"] == "record_confirmed"
    assert saved["origin"] == {
        "kind": "record",
        "medication_ids": [METFORMIN["id"]],
        "patient_added": False,
    }
    assert ("eq", ("patient_id", str(svc.actor.id))) in queries[0].calls
    assert ("eq", ("is_active", True)) in queries[0].calls


@pytest.mark.asyncio
async def test_concomitant_record_answer_joins_labels_and_the_patient_addition():
    svc, fake, _ = setup(
        resolved(STEP_ONE + ["severity", "associated", "red_flags", "product"]),
        [METFORMIN, LISINOPRIL],
    )
    item = {
        "question_id": "concomitant",
        "state": "answered",
        "origin": {
            "kind": "record",
            "medication_ids": [METFORMIN["id"], LISINOPRIL["id"]],
            "addition": "té de manzanilla",
        },
    }
    await svc.answer_batch(UUID(fake.row["id"]), batch([item]))

    saved = fake.row["answers"]["concomitant"]
    assert saved["value"] == (
        "Metformina · 500 mg · Dos veces al día · Por la boca; "
        "Lisinopril · 10 mg · every morning after the walk; té de manzanilla"
    )
    assert saved["origin"]["patient_added"] is True


@pytest.mark.asyncio
async def test_record_answer_without_ids_or_addition_is_invalid():
    svc, fake, _ = setup(resolved(STEP_ONE + ["severity", "associated", "red_flags", "product"]))
    item = {"question_id": "concomitant", "state": "answered", "origin": {"kind": "record"}}
    with pytest.raises(ValidationError) as error:
        await svc.answer_batch(UUID(fake.row["id"]), batch([item]))
    assert error.value.code == "INTAKE_ANSWER_INVALID"
    svc._call.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("candidate", ["inactive", "other_patient", "unknown"])
async def test_stale_or_foreign_medication_id_is_one_non_enumerating_error(candidate):
    other = {**METFORMIN, "id": str(uuid4()), "patient_id": str(uuid4())}
    svc, fake, _ = setup(
        resolved(STEP_ONE + ["severity", "associated", "red_flags"]), [METFORMIN, STOPPED, other]
    )
    chosen = {"inactive": STOPPED["id"], "other_patient": other["id"], "unknown": str(uuid4())}
    item = {
        "question_id": "product",
        "state": "answered",
        "origin": {"kind": "record", "medication_ids": [chosen[candidate]]},
    }
    with pytest.raises(ValidationError) as error:
        await svc.answer_batch(UUID(fake.row["id"]), batch(text_items(["associated"]) + [item]))
    assert error.value.code == "INTAKE_CANDIDATE_STALE"
    assert chosen[candidate] not in error.value.message
    svc._call.assert_not_awaited()


@pytest.mark.asyncio
async def test_provenance_for_typed_spoken_verified_and_forged_suggestions():
    svc, fake, _ = setup()
    items = [
        {
            "question_id": "description",
            "state": "answered",
            "value": SOURCE,
            "origin": {"kind": "suggestion"},
        },
        {"question_id": "location", "state": "answered", "value": "Frente", "input_mode": "voice"},
        {
            "question_id": "onset",
            "state": "answered",
            "value": "desde hace un mes",
            "origin": {"kind": "suggestion"},
        },
        {"question_id": "duration", "state": "answered", "value": "Un día"},
        {"question_id": "course", "state": "unknown"},
    ]
    await svc.answer_batch(UUID(fake.row["id"]), batch(items))

    answers = fake.row["answers"]
    assert (answers["description"]["provenance"], answers["description"]["origin"]) == (
        "patient_message_confirmed",
        {"kind": "suggestion"},
    )
    assert answers["location"]["provenance"] == "patient_spoken"
    assert (answers["onset"]["provenance"], answers["onset"]["origin"]) == ("patient_typed", None)
    assert answers["duration"]["provenance"] == "patient_typed"
    assert answers["course"]["provenance"] == "patient_typed"


@pytest.mark.asyncio
async def test_single_answers_are_stamped_too():
    svc, fake, _ = setup()
    for question, mode in [("description", "voice"), ("location", "form")]:
        await svc.answer(
            UUID(fake.row["id"]),
            IntakeAnswer(
                expected_revision=fake.row["revision"],
                mutation_id=uuid4(),
                question_id=question,
                state="answered",
                value="Synthetic",
                locale="en-US",
                input_mode=mode,
            ),
        )
    assert fake.row["answers"]["description"]["provenance"] == "patient_spoken"
    assert fake.row["answers"]["location"]["provenance"] == "patient_typed"
    assert fake.row["answers"]["location"]["origin"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "locale,expected",
    [
        (
            "en-US",
            [
                "Lisinopril · 10 mg · every morning after the walk",
                "Metformina · 500 mg · Twice daily · By mouth",
            ],
        ),
        (
            "es-MX",
            [
                "Lisinopril · 10 mg · every morning after the walk",
                "Metformina · 500 mg · Dos veces al día · Por la boca",
            ],
        ),
    ],
)
async def test_open_drafts_list_active_medicines_labelled_in_the_draft_locale(locale, expected):
    svc, _, _ = setup(medications=[METFORMIN, STOPPED, LISINOPRIL])
    response = await svc.with_medications({"status": "collecting", "locale": locale})
    assert [m["label"] for m in response["medications"]] == expected
    assert [m["id"] for m in response["medications"]] == [LISINOPRIL["id"], METFORMIN["id"]]
    assert response["medications"][0]["name"] == "Lisinopril"


@pytest.mark.asyncio
async def test_medicine_list_is_capped_and_empty_for_closed_drafts():
    many = [{**METFORMIN, "id": str(uuid4()), "name": f"Synthetic {i:02}"} for i in range(10)]
    svc, _, _ = setup(medications=many)
    assert len((await svc.with_medications({"status": "collecting"}))["medications"]) == 8
    assert (await svc.with_medications({"status": "interrupted_safety"}))["medications"] == []
    assert await svc.with_medications(None) is None
