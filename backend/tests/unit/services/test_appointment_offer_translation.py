"""LOC-003: the note on a visit offer is confirmed in the patient's language before sending."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.core.exceptions import AuthorizationError, ValidationError
from app.services import appointment_offer_translation as module
from app.services.appointment_offer_translation import AppointmentOfferTranslation
from app.services.appointment_service import AppointmentService

NOTE = "Follow-up for muscle aches: repeat CK in 2 weeks."
SPANISH = "Seguimiento por dolores musculares: repite la CK en 2 semanas."
SLOTS = ["2099-10-01T10:00:00+00:00", "2099-10-02T10:00:00+00:00"]


def _context(monkeypatch, locale="es-MX"):
    monkeypatch.setattr(
        AppointmentOfferTranslation, "_patient_context", AsyncMock(return_value=(locale, []))
    )


def _confirmed(text=SPANISH, locale="es-MX", model_id="synthetic-model"):
    return {"text": text, "locale": locale, "model_id": model_id}


@pytest.mark.asyncio
async def test_preview_translates_and_back_translates_for_a_spanish_patient(monkeypatch):
    _context(monkeypatch)
    monkeypatch.setattr(
        module, "translate_message", AsyncMock(return_value=(SPANISH, True, None, "m"))
    )
    monkeypatch.setattr(module, "back_translate_message", AsyncMock(return_value=NOTE))
    result = await AppointmentOfferTranslation(MagicMock()).preview("p", NOTE)
    assert result["needed"] is True
    assert result["translation"] == SPANISH
    assert result["back_translation"] == NOTE
    assert result["target_locale"] == "es-MX"


@pytest.mark.asyncio
async def test_preview_needs_nothing_for_an_english_patient(monkeypatch):
    _context(monkeypatch, "en-US")
    translate = AsyncMock()
    monkeypatch.setattr(module, "translate_message", translate)
    result = await AppointmentOfferTranslation(MagicMock()).preview("p", NOTE)
    assert result["needed"] is False
    translate.assert_not_called()


@pytest.mark.asyncio
async def test_a_guard_failure_is_reported_and_never_back_translated(monkeypatch):
    _context(monkeypatch)
    monkeypatch.setattr(
        module,
        "translate_message",
        AsyncMock(return_value=("repite la CK en 3 semanas", False, "number_changed", "m")),
    )
    back = AsyncMock()
    monkeypatch.setattr(module, "back_translate_message", back)
    result = await AppointmentOfferTranslation(MagicMock()).preview("p", NOTE)
    assert result["guard_passed"] is False
    assert result["back_translation"] is None
    back.assert_not_called()


def _service(monkeypatch, rpc_data):
    db = MagicMock()
    chain = MagicMock()
    team = {"id": "t", "patient_id": "p", "clinician_id": "c"}
    chain.execute.return_value = SimpleNamespace(data=[team])
    for method in ("select", "eq", "limit"):
        getattr(chain, method).return_value = chain
    db.table.return_value = chain
    db.rpc.return_value.execute.return_value = SimpleNamespace(data=rpc_data)
    return AppointmentService(db=db), db


@pytest.mark.asyncio
async def test_confirmed_wording_is_saved_with_the_offer_in_one_call(monkeypatch):
    _context(monkeypatch)
    service, db = _service(monkeypatch, {"appointments": [{"id": "a", "proposal_group_id": "g"}]})
    await service.propose_for_user(
        user_id="c",
        role="clinician",
        data={
            "care_team_id": "t",
            "slots": SLOTS,
            "reason": NOTE,
            "confirmed_reason_translation": _confirmed(),
        },
    )
    name, params = db.rpc.call_args.args
    assert name == "propose_appointment_slots_translated"
    assert params["p_translation"] == SPANISH
    assert params["p_source_locale"] == "en-US"
    assert params["p_target_locale"] == "es-MX"


@pytest.mark.asyncio
async def test_without_confirmed_wording_the_plain_offer_is_used(monkeypatch):
    service, db = _service(monkeypatch, {"appointments": [{"id": "a"}]})
    await service.propose_for_user(
        user_id="c", role="clinician", data={"care_team_id": "t", "slots": SLOTS, "reason": NOTE}
    )
    assert db.rpc.call_args.args[0] == "propose_appointment_slots"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "confirmed",
    [
        _confirmed(text="Seguimiento: repite la CK en 3 semanas."),  # a number changed
        _confirmed(locale="en-US"),  # not the patient's language
        _confirmed(model_id="offline-translation-stub"),
    ],
)
async def test_the_server_rejects_wording_that_fails_its_guards(monkeypatch, confirmed):
    _context(monkeypatch)
    service, db = _service(monkeypatch, {"appointments": [{"id": "a"}]})
    with pytest.raises(ValidationError):
        await service.propose_for_user(
            user_id="c",
            role="clinician",
            data={
                "care_team_id": "t",
                "slots": SLOTS,
                "reason": NOTE,
                "confirmed_reason_translation": confirmed,
            },
        )
    db.rpc.assert_not_called()


@pytest.mark.asyncio
async def test_only_the_assigned_clinician_can_preview(monkeypatch):
    service, _ = _service(monkeypatch, {})
    with pytest.raises(AuthorizationError):
        await service.preview_offer_note(
            user_id=uuid4(), role="clinician", care_team_id=uuid4(), reason=NOTE
        )
    with pytest.raises(AuthorizationError):
        await service.preview_offer_note(
            user_id=uuid4(), role="patient", care_team_id=uuid4(), reason=NOTE
        )


def _attach_db(stored):
    db = MagicMock()
    chain = MagicMock()
    chain.execute.return_value = SimpleNamespace(data=stored)
    for method in ("select", "eq", "in_"):
        getattr(chain, method).return_value = chain
    db.table.return_value = chain
    return db


@pytest.mark.asyncio
async def test_a_patient_read_carries_the_stored_wording_for_their_language(monkeypatch):
    _context(monkeypatch)
    stored = [
        {
            "source_message_id": "g1",
            "translated_text": SPANISH,
            "guard_passed": True,
            "guard_failure_code": None,
            "model_id": "m",
            "target_locale": "es-MX",
        }
    ]
    rows = [
        {"id": "a", "reason": NOTE, "proposal_group_id": "g1"},
        {"id": "b", "reason": NOTE, "proposal_group_id": "g2"},  # an older offer
        {"id": "c", "reason": None, "proposal_group_id": None},
    ]
    await AppointmentOfferTranslation(_attach_db(stored)).attach_for_patient(rows, "p")
    assert rows[0]["reason_translation"] == SPANISH
    assert rows[0]["reason_locale"] == "en-US"
    assert "reason_translation" not in rows[1]
    assert rows[1]["reason_locale"] == "en-US"
    assert rows[2]["reason_locale"] is None


@pytest.mark.asyncio
async def test_a_failed_translation_row_is_never_shown(monkeypatch):
    _context(monkeypatch)
    stored = [
        {
            "source_message_id": "g1",
            "translated_text": "-",
            "guard_passed": False,
            "guard_failure_code": "model_error",
            "model_id": None,
            "target_locale": "es-MX",
        }
    ]
    rows = [{"id": "a", "reason": NOTE, "proposal_group_id": "g1"}]
    await AppointmentOfferTranslation(_attach_db(stored)).attach_for_patient(rows, "p")
    assert "reason_translation" not in rows[0]


@pytest.mark.asyncio
async def test_editing_the_note_drops_the_stale_wording(monkeypatch):
    service, db = _service(monkeypatch, {})
    forget = AsyncMock()
    monkeypatch.setattr(AppointmentOfferTranslation, "forget", forget)
    existing = {"id": "a", "status": "proposed", "reason": NOTE, "proposal_group_id": "g1"}
    monkeypatch.setattr(service, "_get_appointment", AsyncMock(return_value=existing))
    monkeypatch.setattr(service, "_ensure_can_access", AsyncMock())
    db.rpc.return_value.execute.return_value = SimpleNamespace(data={"appointment": {"id": "a"}})
    await service.update_for_user(
        user_id=uuid4(), role="clinician", appointment_id=uuid4(), data={"reason": "New note."}
    )
    forget.assert_awaited_once_with("g1")
    forget.reset_mock()
    await service.update_for_user(
        user_id=uuid4(), role="clinician", appointment_id=uuid4(), data={"reason": NOTE}
    )
    forget.assert_not_called()


def test_the_migration_is_additive_and_keeps_live_offers_out_of_the_purge():
    from pathlib import Path

    sql = (
        Path(module.__file__).resolve().parents[1]
        / "db/migrations/110_appointment_offer_note_translation.sql"
    ).read_text()
    code = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
    assert "'appointment_offer'" in code and "'evidence_excerpt'" in code
    assert "a.proposal_group_id = mt.source_message_id" in code
    assert "DROP TABLE" not in code and "DROP COLUMN" not in code
    assert "REVOKE ALL ON FUNCTION public.propose_appointment_slots_translated" in code
    assert "TO service_role" in code
