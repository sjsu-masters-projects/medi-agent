"""Tests for ChatService persistence and history."""

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from postgrest.exceptions import APIError

from app.core.exceptions import ExternalServiceError
from app.models.enums import ChatRole, Language
from app.services.chat_service import ChatService, ConversationStateConflictError


def _response(data):
    return SimpleNamespace(data=data)


@pytest.fixture
def mock_db():
    db = MagicMock()
    table = MagicMock()
    db.table.return_value = table

    for method in ["select", "eq", "is_", "order", "limit", "lt", "insert", "update"]:
        getattr(table, method).return_value = table

    return db


@pytest.mark.asyncio
async def test_save_message_persists_row(mock_db):
    patient_id = str(uuid4())
    saved_row = {
        "id": str(uuid4()),
        "patient_id": patient_id,
        "content": "I feel dizzy",
        "role": "user",
        "intent": None,
        "language": "en",
        "audio_url": None,
        "created_at": "2026-04-16T12:00:00Z",
    }
    mock_db.table().insert().execute.return_value = _response([saved_row])

    service = ChatService(mock_db)
    result = await service.save_message(
        patient_id,
        {
            "content": "I feel dizzy",
            "role": ChatRole.USER,
            "language": Language.EN,
        },
    )

    assert result == saved_row
    mock_db.table.assert_called_with("chat_messages")


@pytest.mark.asyncio
async def test_save_message_raises_when_insert_returns_empty(mock_db):
    mock_db.table().insert().execute.return_value = _response([])
    service = ChatService(mock_db)

    with pytest.raises(ExternalServiceError, match="Failed to save chat message"):
        await service.save_message(
            str(uuid4()),
            {"content": "test", "role": "user", "language": "en"},
        )


@pytest.mark.asyncio
async def test_get_history_supports_cursor_filter(mock_db):
    patient_id = str(uuid4())
    rows = [
        {
            "id": str(uuid4()),
            "patient_id": patient_id,
            "content": "hello",
            "role": "user",
            "intent": None,
            "language": "en",
            "audio_url": None,
            "created_at": "2026-04-16T10:00:00Z",
        }
    ]
    mock_db.table().select().eq().order().limit().lt().execute.return_value = _response(rows)

    service = ChatService(mock_db)
    history = await service.get_history(
        patient_id=patient_id,
        limit=25,
        before="2026-04-16T11:00:00Z",
    )

    assert history == rows
    mock_db.table().select().eq().order().limit().lt.assert_any_call(
        "created_at", "2026-04-16T11:00:00Z"
    )


@pytest.mark.asyncio
async def test_get_context_returns_patient_and_document_context(mock_db):
    patient_id = str(uuid4())
    document_id = str(uuid4())

    med_rows = [{"id": str(uuid4()), "name": "Metformin", "dosage": "500mg"}]
    condition_rows = [{"id": str(uuid4()), "name": "Hypertension", "status": "active"}]
    symptom_rows = [{"id": str(uuid4()), "symptom": "dizziness", "severity": 4}]
    care_team_rows = [
        {
            "id": str(uuid4()),
            "clinician_id": str(uuid4()),
            "role": "primary",
            "specialty_context": "Primary care",
            "clinic_name": "City Health",
            "clinicians": {"first_name": "Emily", "last_name": "Smith"},
        }
    ]
    document_rows = [
        {
            "id": document_id,
            "file_name": "labs.pdf",
            "document_type": "lab",
            "ai_summary": "A1C 8.1",
            "notes": None,
            "parse_status": "completed",
        }
    ]

    mock_db.table().execute.side_effect = [
        _response(med_rows),
        _response(condition_rows),
        _response(symptom_rows),
        _response(care_team_rows),
        _response(document_rows),
    ]

    service = ChatService(mock_db)
    context = await service.get_context(patient_id=patient_id, document_id=document_id)

    assert context["medications"] == med_rows
    assert context["conditions"] == condition_rows
    assert context["recent_symptoms"] == symptom_rows
    assert context["recent_symptoms_available"] is True
    assert context["care_teams"] == care_team_rows
    assert context["document"] is not None
    assert context["document"]["id"] == document_id


@pytest.mark.asyncio
async def test_context_before_confirmation_migration_omits_symptoms_without_legacy_read(mock_db):
    missing_confirmation = APIError(
        {
            "code": "42703",
            "message": "column symptom_reports.confirmation_state does not exist",
            "details": None,
            "hint": None,
        }
    )
    mock_db.table().execute.side_effect = [
        _response([{"name": "Synthetic medication"}]),
        _response([]),
        missing_confirmation,
        _response([]),
    ]
    context = await ChatService(mock_db).get_context(str(uuid4()))
    assert context["medications"] == [{"name": "Synthetic medication"}]
    assert context["recent_symptoms"] == []
    assert context["recent_symptoms_available"] is False
    assert [call.args[0] for call in mock_db.table.call_args_list if call.args] == [
        "medications",
        "conditions",
        "symptom_reports",
        "care_teams",
    ]
    mock_db.table().eq.assert_any_call("confirmation_state", "patient_confirmed")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code,message",
    [
        ("42703", "column symptom_reports.patient_id does not exist"),
        ("42501", "permission denied"),
    ],
)
async def test_context_does_not_mask_unrelated_database_errors(mock_db, code, message):
    error = APIError({"code": code, "message": message, "details": None, "hint": None})
    mock_db.table().execute.side_effect = [_response([]), _response([]), error]
    with pytest.raises(APIError):
        await ChatService(mock_db).get_context(str(uuid4()))


@pytest.mark.asyncio
async def test_get_document_catalog_returns_only_safe_document_metadata(mock_db):
    patient_id = str(uuid4())
    document_id = str(uuid4())
    rows = [
        {
            "id": document_id,
            "file_name": "follow-up.pdf",
            "document_type": "discharge_summary",
            "created_at": "2026-09-29T00:00:00Z",
        }
    ]
    mock_db.table().select().eq().order().limit().execute.return_value = _response(rows)

    catalog = await ChatService(mock_db).get_document_catalog(patient_id)

    assert catalog == rows
    assert mock_db.table().select.call_args.args == (
        "id, file_name, document_type, display_title, created_at",
    )


@pytest.mark.asyncio
async def test_save_symptom_report_returns_none_when_payload_invalid(mock_db):
    service = ChatService(mock_db)
    with pytest.raises(ExternalServiceError):
        await service.save_symptom_report(str(uuid4()), {"symptom": "", "severity": 0})


@pytest.mark.asyncio
async def test_notify_assigned_clinicians_creates_in_app_messages(mock_db):
    patient_id = str(uuid4())
    assignments = [{"clinician_id": str(uuid4())}, {"clinician_id": str(uuid4())}]
    mock_db.table().execute.side_effect = [_response(assignments), _response([])]

    service = ChatService(mock_db)
    created_count = await service.notify_assigned_clinicians(
        patient_id=patient_id,
        payload={"urgency": "urgent", "intent": "symptom", "message_excerpt": "Severe dizziness"},
    )

    assert created_count == 2
    rows = mock_db.table().insert.call_args.args[0]
    assert all(row["patient_id"] == patient_id for row in rows)
    assert all(patient_id not in row["body"] for row in rows)


@pytest.mark.asyncio
async def test_patient_messages_exclude_internal_alerts_but_preserve_real_replies(mock_db):
    internal = {
        "id": "internal",
        "subject": "Urgent patient chat escalation",
        "body": "Chat escalation flagged (urgent/general) for patient private-id.",
    }
    reply = {"id": "reply", "subject": "Visit prep", "body": "Bring your medication list."}
    urgent_reply = {
        "id": "urgent-reply",
        "subject": "Urgent patient chat escalation",
        "body": "Please contact the clinic today.",
    }
    mock_db.table().execute.return_value = _response([internal, urgent_reply, reply])
    result = await ChatService(mock_db).get_recent_clinician_messages("synthetic-patient")
    assert result == [reply, urgent_reply]
    mock_db.table().select().eq.assert_called_once_with("patient_id", "synthetic-patient")


@pytest.mark.asyncio
async def test_patient_messages_exclude_every_clinician_notice(mock_db):
    notices = [
        {
            "id": "symptom",
            "subject": "Patient-confirmed symptom for review",
            "body": "Patient confirmed: headache. Severity: 6/10. Review the confirmed summary and "
            "patient-reported products. A cause has not been established.",
        },
        {
            "id": "severe-symptom",
            "subject": "High-severity patient-confirmed symptom",
            "body": "Patient confirmed: chest pain. Severity: 9/10. Review the confirmed summary.",
        },
        {
            "id": "draft-answer",
            "subject": "High-severity symptom answer for review",
            "body": "A patient provided a high-severity answer in an unsubmitted symptom draft. "
            "Check on the patient. Private answers are not included.",
        },
        {
            "id": "medication-error",
            "subject": "Same-day review: possible patient medication error",
            "body": "Possible medication error reported in chat (urgent/medication_question). "
            "Same-day review is recommended; this is not an emergency alert.",
        },
    ]
    reply = {"id": "reply", "subject": "Your results", "body": "Patient confirmed: all good."}
    mock_db.table().execute.return_value = _response([*notices, reply])

    result = await ChatService(mock_db).get_recent_clinician_messages("synthetic-patient")

    assert result == [reply]
    # Linked hand-offs are excluded by their report id before the page limit applies.
    mock_db.table().is_.assert_called_once_with("symptom_report_id", "null")


@pytest.mark.asyncio
async def test_get_or_create_conversation_state_inserts_when_missing(mock_db):
    patient_id = str(uuid4())
    inserted = {
        "id": str(uuid4()),
        "patient_id": patient_id,
        "session_id": "default",
        "summary": "",
        "turn_count": 0,
    }
    mock_db.table().execute.side_effect = [_response([]), _response([inserted])]

    service = ChatService(mock_db)
    result = await service.get_or_create_conversation_state(
        patient_id=patient_id,
        options={
            "session_id": "default",
            "summary": "",
            "turn_count": 0,
        },
    )

    assert result["session_id"] == "default"
    assert result["patient_id"] == patient_id


@pytest.mark.asyncio
async def test_update_conversation_state_updates_existing_row(mock_db):
    patient_id = str(uuid4())
    updated = {
        "id": str(uuid4()),
        "patient_id": patient_id,
        "session_id": "s-1",
        "summary": "latest summary",
        "turn_count": 4,
    }
    mock_db.table().execute.side_effect = [_response([updated])]

    service = ChatService(mock_db)
    result = await service.update_conversation_state(
        patient_id=patient_id,
        updates={
            "session_id": "s-1",
            "summary": "latest summary",
            "turn_count": 4,
            "last_intent": "symptom",
            "last_urgency": "urgent",
            "last_route": "symptom",
        },
    )

    assert result["summary"] == "latest summary"
    assert result["turn_count"] == 4


@pytest.mark.asyncio
async def test_update_conversation_state_raises_conflict_on_stale_updated_at(mock_db):
    patient_id = str(uuid4())
    mock_db.table().execute.side_effect = [
        _response([]),
        _response([{"id": str(uuid4())}]),
    ]

    service = ChatService(mock_db)

    with pytest.raises(ConversationStateConflictError, match="changed concurrently"):
        await service.update_conversation_state(
            patient_id=patient_id,
            updates={
                "session_id": "s-1",
                "summary": "latest summary",
                "turn_count": 4,
                "last_intent": "symptom",
                "last_urgency": "urgent",
                "last_route": "symptom",
            },
            expected_updated_at="2026-04-17T00:00:00Z",
        )


@pytest.mark.asyncio
async def test_history_is_the_newest_messages_in_order_for_one_conversation(mock_db):
    newest_first = [{"id": "3"}, {"id": "2"}, {"id": "1"}]
    query = mock_db.table().select().eq().order().limit()
    query.eq().execute.return_value = _response(newest_first)

    history = await ChatService(mock_db).get_history(
        patient_id=str(uuid4()), limit=3, session_id="day-2026-10-10"
    )

    assert [row["id"] for row in history] == ["1", "2", "3"]
    mock_db.table().select().eq().order.assert_any_call("created_at", desc=True)
    query.eq.assert_any_call("session_id", "day-2026-10-10")


@pytest.mark.asyncio
async def test_messages_are_saved_into_their_conversation(mock_db):
    mock_db.table().insert().execute.return_value = _response([{"id": "m1"}])

    await ChatService(mock_db).save_message(
        str(uuid4()), {"content": "hola", "role": "user", "session_id": "chat-abc"}
    )

    payload = mock_db.table().insert.call_args.args[0]
    assert payload["session_id"] == "chat-abc"


@pytest.mark.asyncio
async def test_set_document_context_clears_only_the_patients_own_conversation(mock_db):
    mock_db.table().execute.return_value = _response([])

    await ChatService(mock_db).set_document_context("synthetic-patient", "chat-abc", None)

    mock_db.table.assert_called_with("chat_conversation_states")
    mock_db.table().update.assert_called_with({"document_context": None})
    mock_db.table().update().eq.assert_any_call("patient_id", "synthetic-patient")
    mock_db.table().update().eq.assert_any_call("session_id", "chat-abc")


@pytest.mark.asyncio
async def test_a_turn_update_leaves_the_document_focus_alone(mock_db):
    mock_db.table().execute.side_effect = [_response([{"id": "row"}])]

    await ChatService(mock_db).update_conversation_state(
        patient_id=str(uuid4()),
        updates={"session_id": "s-1", "summary": "latest", "turn_count": 2},
    )

    payload = mock_db.table().update.call_args.args[0]
    assert "document_context" not in payload


@pytest.mark.asyncio
async def test_a_malformed_document_id_names_no_document_without_a_query(mock_db):
    result = await ChatService(mock_db).get_document_context("synthetic-patient", "not-a-uuid")

    assert result is None
    mock_db.table().execute.assert_not_called()
