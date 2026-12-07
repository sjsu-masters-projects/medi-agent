"""Presenter and service behavior with a synthetic database card; SQL is tested separately."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from postgrest.exceptions import APIError

from app.core.exceptions import (
    AuthorizationError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationError,
)
from app.intake.library import load_library
from app.services.symptom_report_history_service import SymptomReportHistoryService
from app.services.symptom_report_presenter import (
    RATING_QUESTIONS,
    present_clinician,
    present_detail,
    present_list_item,
    translation_texts,
)

PATIENT = uuid4()
REPORT = uuid4()
TEAM = uuid4()
OTHER_TEAM = uuid4()


def card(**over):
    base = {
        "id": str(REPORT),
        "patient_id": str(PATIENT),
        "symptom": "Dizziness",
        "severity": 6,
        "onset": "Yesterday",
        "duration": "Two hours",
        "body_area": None,
        "confirmed_at": "2026-10-20T17:00:00+00:00",
        "locale": "es-MX",
        "timezone": "America/Los_Angeles",
        "handoff_state": "sent",
        "handed_off_at": "2026-10-20T17:00:01+00:00",
        "escalation": None,
        "reviews": [],
        "viewer_care_team_ids": [str(TEAM)],
        "summary": "x",
        "answers": {
            "severity": {"state": "answered", "value": 6, "wording": "seis"},
            "course": {"state": "unknown", "value": None},
            "product": {"state": "answered", "value": {"concern": True, "name": "Prueba"}},
        },
        "provenance": {
            "report_id": str(REPORT),
            "intake_id": str(uuid4()),
            "source_message_id": str(uuid4()),
            "consent_recorded": True,
        },
        "safety": {"rule_version": "triage-floor/1", "result": "no_existing_rule_matched"},
    }
    return {**base, **over}


def review(team, name, mine, at="2026-10-21T01:00:00+00:00", label="Cardiology · Cedar Grove"):
    return {
        "care_team_id": str(team),
        "team_label": label,
        "reviewed_by_name": name,
        "reviewed_at": at,
        "mine": mine,
    }


def test_only_recorded_events_and_status():
    item = present_list_item(card(handoff_state="unrecorded", handed_off_at=None))
    assert [e.kind for e in item.events] == ["reported"] and item.status == "reported"
    assert item.handoff == "unrecorded"
    item = present_list_item(card(reviews=[review(TEAM, "A B", True)]))
    assert [e.kind for e in item.events] == ["reported", "shared_with_care_team", "reviewed"]
    assert item.status == "reviewed" and item.events[-1].actor_name == "A B"


def test_no_active_care_team_is_shown_as_not_sent_never_as_sent():
    item = present_list_item(card(handoff_state="not_sent", handed_off_at=None))
    kinds = [e.kind for e in item.events]
    assert kinds == ["reported", "not_sent_no_care_team"]
    assert item.status == "not_sent" and item.handoff == "not_sent"
    assert "shared_with_care_team" not in kinds
    # A claimed hand-off time without a recorded recipient count is never trusted.
    odd = present_list_item(card(handoff_state="not_sent"))
    assert "shared_with_care_team" not in [e.kind for e in odd.events]


def test_each_team_review_is_its_own_event_and_marked_mine_for_the_viewer():
    report = present_clinician(
        card(
            reviews=[
                review(OTHER_TEAM, "Pat Park", False),
                review(TEAM, "Me Myself", True, "2026-10-21T02:00:00+00:00"),
            ]
        )
    )
    assert [r.mine for r in report.reviews] == [False, True]
    assert report.reviewed_by_your_team is True
    assert [e.actor_name for e in report.events if e.kind == "reviewed"] == [
        "Pat Park",
        "Me Myself",
    ]
    other_only = present_clinician(card(reviews=[review(OTHER_TEAM, "Pat Park", False)]))
    assert other_only.reviewed_by_your_team is False and len(other_only.reviews) == 1


def test_escalation_event_requires_delivery():
    undelivered = {
        "urgency": "urgent",
        "at": "2026-10-20T17:00:02+00:00",
        "delivery_state": "no_recipients",
    }
    assert "flagged_urgent" not in [
        e.kind for e in present_list_item(card(escalation=undelivered)).events
    ]
    delivered = {**undelivered, "delivery_state": "delivered"}
    assert "flagged_urgent" in [
        e.kind for e in present_list_item(card(escalation=delivered)).events
    ]


def test_patient_reads_her_own_language_and_answers_are_never_estimated():
    by_id = {a.question_id: a for a in present_detail(card()).answers}
    assert by_id["severity"].label == "Intensidad (1 a 10)" and by_id["severity"].display == "6"
    assert by_id["course"].display == "No sé" and by_id["course"].state == "unknown"
    assert "Producto: Prueba" in by_id["product"].display


def test_clinician_reads_fixed_labels_in_english_for_a_spanish_report():
    report = present_clinician(card())
    by_id = {a.question_id: a for a in report.answers}
    assert by_id["severity"].label == "Severity (1–10)" and by_id["severity"].display == "6"
    assert by_id["course"].label == "How it has changed"
    assert by_id["course"].display == "I don’t know" and by_id["course"].state == "unknown"
    assert by_id["product"].display == "Product concern: Yes; Product: Prueba"
    assert report.reviews == [] and report.provenance.consent_recorded
    assert report.triage.safety_result == "no_existing_rule_matched"


def test_answer_provenance_is_mapped_and_tolerates_legacy_or_unknown_values():
    kinds = ["patient_typed", "patient_spoken", "patient_message_confirmed", "record_confirmed"]
    answers = {
        f"k{i}": {"state": "answered", "value": "x", "provenance": kind}
        for i, kind in enumerate(kinds)
    }
    answers["product"] = {
        "state": "answered",
        "value": "x",
        "provenance": "record_confirmed",
        "origin": {"kind": "record", "medication_ids": ["m1"], "patient_added": True},
    }
    answers["bogus"] = {"state": "answered", "value": "x", "provenance": "model_guess"}
    answers["legacy"] = {"state": "answered", "value": "x"}
    by_id = {a.question_id: a for a in present_clinician(card(answers=answers)).answers}
    assert [by_id[f"k{i}"].provenance for i in range(4)] == kinds
    assert by_id["product"].patient_added is True and by_id["k0"].patient_added is False
    assert by_id["bogus"].provenance is None
    assert by_id["legacy"].provenance is None and by_id["legacy"].patient_added is False
    assert "medication_ids" not in by_id["product"].model_dump_json()


def test_medication_list_answers_show_english_route_and_cadence_for_clinicians():
    record = {"provenance": "record_confirmed", "origin": {"kind": "record"}}
    answers = {
        "product": {
            "state": "answered",
            "value": {
                "concern": True,
                "name": "Metformina",
                "dose": "Dos veces al día",
                "route": "Por la boca",
            },
            **record,
        },
        "concomitant": {
            "state": "answered",
            "value": "Lisinopril · 10 mg · Todos los días · Por la boca; Aspirina · Una tableta",
            **record,
        },
    }
    by_id = {a.question_id: a for a in present_clinician(card(answers=answers)).answers}
    assert by_id["product"].display == (
        "Product concern: Yes; Product: Metformina; Dose: Twice daily; Route: By mouth"
    )
    assert by_id["concomitant"].display == (
        "Lisinopril · 10 mg · Daily · By mouth; Aspirina · Una tableta"
    )
    patient = {a.question_id: a for a in present_detail(card(answers=answers)).answers}
    assert "Dosis: Dos veces al día; Vía: Por la boca" in patient["product"].display


def test_a_typed_product_keeps_the_patients_words():
    answers = {"product": {"state": "answered", "value": {"name": "Té", "dose": "Por la boca"}}}
    answer = present_clinician(card(answers=answers)).answers[0]
    assert answer.display == "Product: Té; Dose: Por la boca"


def test_a_tapped_severity_is_selected_not_typed():
    def severity(**extra):
        answers = {"severity": {"state": "answered", "value": 7, **extra}}
        return present_clinician(card(answers=answers)).answers[0].provenance

    assert severity(provenance="patient_typed", input_mode="form") == "patient_selected"
    assert severity(provenance="patient_typed", input_mode="typed") == "patient_typed"
    assert severity(provenance="patient_spoken", input_mode="voice") == "patient_spoken"
    assert severity(input_mode="form") is None
    text = {"state": "answered", "value": "x", "provenance": "patient_typed", "input_mode": "form"}
    other = present_clinician(card(answers={"location": text})).answers[0]
    assert other.provenance == "patient_typed"


def test_rating_questions_match_every_approved_release():
    root = Path(load_library.__code__.co_filename).parent / "question_library"
    for version in json.loads((root / "manifest.json").read_text())["bundles"]:
        bundle = load_library(version)
        assert {q.id for q in bundle.questions if q.answer_type == "rating"} == RATING_QUESTIONS


def test_translation_texts_are_the_patients_spanish_words_only():
    answers = {
        "description": {"state": "answered", "value": "Me duele la cabeza", "locale": "es-MX"},
        "location": {"state": "answered", "value": "Cabeza"},
        "onset": {"state": "answered", "value": "Yesterday", "locale": "en-US"},
        "severity": {"state": "answered", "value": 6},
        "course": {"state": "unknown", "value": None},
        "product": {"state": "answered", "value": {"concern": False}},
        "concomitant": {
            "state": "answered",
            "value": "Metformina · Por la boca",
            "provenance": "record_confirmed",
            "origin": {"kind": "record", "patient_added": False},
        },
        "history": {
            "state": "answered",
            "value": "Metformina · Por la boca; un té",
            "provenance": "record_confirmed",
            "origin": {"kind": "record", "patient_added": True},
        },
    }
    texts = translation_texts(
        card(answers=answers, symptom="Me duele la cabeza", summary="¿Qué pasó? Me duele")
    )
    assert texts == {
        "symptom": "Me duele la cabeza",
        "summary": "¿Qué pasó? Me duele",
        "description": "Me duele la cabeza",
        "location": "Cabeza",
        "history": "Metformina · By mouth; un té",
    }
    assert translation_texts(card(answers=answers, locale="en-US")) == {}


@pytest.mark.asyncio
async def test_report_translation_marks_each_piece_and_keeps_the_report():
    from app.services import evidence_gloss
    from app.services.clinician_service import ClinicianService

    answers = {
        "description": {"state": "answered", "value": "Me duele la cabeza"},
        "location": {"state": "answered", "value": "Cabeza"},
    }
    raw = card(answers=answers, symptom="Me duele la cabeza", summary=None)
    service = ClinicianService(MagicMock())
    history = MagicMock()
    history.clinician_card = AsyncMock(return_value=raw)
    service._symptom_reports = MagicMock(return_value=history)  # type: ignore[method-assign]
    service._active_medication_names = AsyncMock(return_value=["Metformina"])  # type: ignore[method-assign]

    async def glosses(self, texts, protected, known_spanish=False):
        assert known_spanish is True and protected == ["Metformina"]
        if texts == ["Cabeza"]:
            return {}  # failed, guard-rejected or retried too soon
        return {"a": {"excerpt": texts[0], "gloss": "My head hurts", "model_id": "m"}}

    with patch.object(evidence_gloss.EvidenceGlossService, "glosses_for", glosses):
        result = await service.translate_symptom_report(uuid4(), PATIENT, REPORT)
    items = {item["key"]: item for item in result["items"]}
    assert items["symptom"]["translation"] == "My head hurts"
    assert items["description"] == {
        "key": "description",
        "status": "translated",
        "translation": "My head hurts",
        "model_id": "m",
    }
    assert items["location"]["status"] == "unavailable"
    assert items["location"]["translation"] is None
    assert raw["answers"]["location"]["value"] == "Cabeza"


@pytest.mark.asyncio
async def test_an_english_report_is_never_sent_for_translation():
    from app.services import evidence_gloss
    from app.services.clinician_service import ClinicianService

    service = ClinicianService(MagicMock())
    history = MagicMock()
    history.clinician_card = AsyncMock(return_value=card(locale="en-US"))
    service._symptom_reports = MagicMock(return_value=history)  # type: ignore[method-assign]
    glosses = AsyncMock()
    with patch.object(evidence_gloss.EvidenceGlossService, "glosses_for", glosses):
        result = await service.translate_symptom_report(uuid4(), PATIENT, REPORT)
    assert result["items"] == []
    glosses.assert_not_awaited()


@pytest.mark.asyncio
async def test_report_translation_is_authorized_like_a_read():
    denied = AsyncMock(side_effect=AuthorizationError("no"))
    service, db = rpc_service(card(), authorize=denied)
    with pytest.raises(AuthorizationError):
        await service.clinician_card(uuid4(), PATIENT, REPORT)
    db.rpc.assert_not_called()


def rpc_service(result=None, error=None, authorize=None):
    db = MagicMock()
    execute = (
        MagicMock(side_effect=error) if error else MagicMock(return_value=MagicMock(data=result))
    )
    db.rpc.return_value.execute = execute
    return SymptomReportHistoryService(db, authorize), db


@pytest.mark.asyncio
async def test_clinician_denial_stops_before_any_read():
    denied = AsyncMock(side_effect=AuthorizationError("no"))
    service, db = rpc_service(card(), authorize=denied)
    with pytest.raises(AuthorizationError):
        await service.detail_for_clinician(uuid4(), PATIENT, REPORT)
    db.rpc.assert_not_called()


@pytest.mark.asyncio
async def test_database_denial_is_not_found_and_failure_is_unavailable():
    service, _ = rpc_service(error=APIError({"code": "42501", "message": "Report unavailable"}))
    with pytest.raises(NotFoundError):
        await service.detail_for_patient(PATIENT, REPORT)
    service, _ = rpc_service(error=APIError({"code": "XX000", "message": "boom"}))
    with pytest.raises(ServiceUnavailableError):
        await service.detail_for_patient(PATIENT, REPORT)


@pytest.mark.asyncio
async def test_review_passes_clinician_identity_and_marks_idempotent_result():
    service, db = rpc_service(card(already_reviewed=True), authorize=AsyncMock())
    clinician = uuid4()
    report = await service.mark_reviewed(clinician, PATIENT, REPORT, TEAM)
    assert db.rpc.call_args.args[1]["p_payload"]["care_team_id"] == str(TEAM)
    args = db.rpc.call_args.args[1]
    assert args["p_actor_id"] == str(clinician) and args["p_action"] == "review"
    assert args["p_payload"]["patient_id"] == str(PATIENT) and report.already_reviewed is True


@pytest.mark.asyncio
async def test_patient_list_uses_only_own_identity():
    service, db = rpc_service({"items": [card()], "has_more": False})
    service._timezone = AsyncMock(return_value="America/Los_Angeles")  # type: ignore[method-assign]
    result = await service.list_for_patient(PATIENT)
    assert db.rpc.call_args.args[1]["p_actor_id"] == str(PATIENT)
    assert db.rpc.call_args.args[1]["p_actor_role"] == "patient"
    assert result.timezone == "America/Los_Angeles" and len(result.items) == 1


@pytest.mark.asyncio
async def test_several_links_without_a_choice_asks_for_a_care_team():
    service, _ = rpc_service(
        error=APIError({"code": "P0001", "message": "CARE_TEAM_REQUIRED"}), authorize=AsyncMock()
    )
    with pytest.raises(ValidationError) as caught:
        await service.mark_reviewed(uuid4(), PATIENT, REPORT)
    assert caught.value.code == "CARE_TEAM_REQUIRED"
