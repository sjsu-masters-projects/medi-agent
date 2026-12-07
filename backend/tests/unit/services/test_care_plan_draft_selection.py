"""Safety tests for the evidence-constrained automatic draft selector."""

from __future__ import annotations

import json
from copy import deepcopy
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from app.models.care_plan import CarePlanDraftSelection
from app.models.clinical_fact import SourceArtifactType
from app.models.generation import (
    GenerationErrorCode,
    GenerationProviderError,
    GenerationResponse,
    GenerationTelemetry,
)
from app.services import care_plan_classification, care_plan_service
from app.services.care_plan_service import CarePlanService
from tests.unit.services.care_plan_ownership_stub import stub_ownership

MEDICATION_FACT_ID = UUID("00000000-0000-0000-0000-000000000101")
MONITORING_FACT_ID = UUID("00000000-0000-0000-0000-000000000102")


@pytest.mark.parametrize(
    "field,maximum", [("description", 300), ("instructions", 2000), ("frequency", 200)]
)
@pytest.mark.parametrize("extra", [0, 1, 38])
def test_source_field_limits_preserve_evidence_and_block_overflow(
    field: str, maximum: int, extra: int
) -> None:
    fact = _facts()[0 if field == "instructions" else 1]
    fact["value"][field] = "é" * (maximum + extra)
    original = deepcopy(fact)
    item = CarePlanService(MagicMock())._item_from_fact(
        fact, category="medication" if field == "instructions" else "monitoring", conflict={}
    )
    assert fact == original
    assert item["source_fact_id"] == fact["id"]
    assert len(item["title"]) <= 300
    assert len(item["instructions"]) <= 2000
    assert len(item["frequency"]) <= 200
    assert bool(item["blocker_reason"]) is bool(extra)
    if extra and field != "description":
        assert item[field] == ""
    if extra and field == "description":
        assert item["title"].endswith("…")
        assert item["instructions"] == original["value"][field]


@pytest.mark.asyncio
async def test_oversized_title_does_not_fail_the_generation_batch() -> None:
    service = CarePlanService(MagicMock())
    facts = _facts()
    facts[1]["value"]["description"] = "x" * 338
    service._plan_facts = MagicMock(return_value=facts)
    service._classify_facts = AsyncMock(
        return_value={
            str(MEDICATION_FACT_ID): _selection(MEDICATION_FACT_ID, "medication"),
            str(MONITORING_FACT_ID): _selection(MONITORING_FACT_ID, "monitoring"),
        }
    )
    service._open_draft = MagicMock(return_value={"id": str(UUID(int=303))})
    # Translation runs after the atomic write; its own tests cover it.
    service._draft_missing_translations = AsyncMock(return_value={})
    await service._generate(
        {
            "patient_id": str(UUID(int=302)),
            "care_plan_id": str(UUID(int=304)),
            "request_id": str(UUID(int=301)),
            "source_watermark": "2026-10-01T23:00:00Z",
        }
    )
    name, payload = service.db.rpc.call_args.args
    assert name == "complete_care_plan_generation"
    assert len(payload["p_items"]) == 2
    assert payload["p_items"][1]["blocker_reason"] == care_plan_service._SOURCE_TITLE_REVIEW
    assert len(payload["p_items"][1]["title"]) == 300
    service.db.table.assert_not_called()


@pytest.mark.asyncio
async def test_missing_frequency_commits_a_cited_blocker_without_inventing_wording() -> None:
    service = CarePlanService(MagicMock())
    facts = _facts()
    facts[1]["value"].pop("frequency")
    service._plan_facts = MagicMock(return_value=facts)
    service._classify_facts = AsyncMock(
        return_value={
            str(MEDICATION_FACT_ID): _selection(MEDICATION_FACT_ID, "medication"),
            str(MONITORING_FACT_ID): _selection(MONITORING_FACT_ID, "monitoring"),
        }
    )
    service._open_draft = MagicMock(return_value={"id": str(UUID(int=303))})
    # Translation runs after the atomic write; its own tests cover it.
    service._draft_missing_translations = AsyncMock(return_value={})
    await service._generate(
        {
            "patient_id": str(UUID(int=302)),
            "care_plan_id": str(UUID(int=304)),
            "request_id": str(UUID(int=301)),
            "source_watermark": "2026-10-01T23:00:00Z",
        }
    )
    name, payload = service.db.rpc.call_args.args
    assert name == "complete_care_plan_generation"
    item = payload["p_items"][1]
    assert item["source_fact_id"] == str(MONITORING_FACT_ID)
    assert item["frequency"] == ""
    assert item["blocker_reason"]
    service.db.table.assert_not_called()


@pytest.mark.asyncio
async def test_source_contract_failure_has_a_safe_nonretryable_code() -> None:
    service = _service_with_claim()
    service._generate = AsyncMock(side_effect=care_plan_service.CarePlanSourceFieldsError())
    service._finish_request = MagicMock()
    service._retry = MagicMock()
    counts = await service.process_pending(limit=1)
    assert counts["care_plans_failed"] == 1
    assert service._finish_request.call_args.kwargs["failure"] == "source_fields_incomplete"
    service._retry.assert_not_called()


def _selection(fact_id: UUID, category: str, kind: str = "routine") -> CarePlanDraftSelection:
    return CarePlanDraftSelection.model_validate(
        {"source_fact_id": fact_id, "category": category, "schedule_kind": kind}
    )


def _facts() -> list[dict[str, object]]:
    return [
        {
            "id": str(MEDICATION_FACT_ID),
            "fact_type": "medication",
            "value": {
                "name": "Metformin",
                "dosage": "500 mg",
                "frequency": "twice daily",
                "route": "oral",
                "instructions": "Take one tablet by mouth twice daily with meals.",
            },
            "confidence_score": 0.92,
            "uncertainty": [],
        },
        {
            "id": str(MONITORING_FACT_ID),
            "fact_type": "obligation",
            "value": {
                "description": "Check fasting blood glucose before breakfast each day.",
                "frequency": "daily",
                "obligation_type": "monitoring",
            },
            "confidence_score": 0.91,
            "uncertainty": [],
        },
    ]


def _response(response: dict[str, object]) -> GenerationResponse:
    return GenerationResponse(
        text=json.dumps(response),
        telemetry=GenerationTelemetry(provider="flash", model="gemini-test", latency_ms=1),
    )


def _service_with_claim() -> CarePlanService:
    db = MagicMock()
    db.rpc.return_value.execute.return_value.data = [
        {
            "request_id": "00000000-0000-0000-0000-000000000301",
            "patient_id": "00000000-0000-0000-0000-000000000302",
            "attempt": 1,
            "source_watermark": "2026-10-01T23:00:00Z",
        }
    ]
    return CarePlanService(db)


@pytest.mark.asyncio
async def test_draft_selector_accepts_only_complete_fixed_fact_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _response(
        {
            "items": [
                {"source_fact_id": str(MEDICATION_FACT_ID), "category": "medication"},
                {"source_fact_id": str(MONITORING_FACT_ID), "category": "monitoring"},
            ]
        }
    )
    generate = AsyncMock(return_value=response)
    monkeypatch.setattr(care_plan_classification, "generate_for_workload", generate)

    selected = await CarePlanService(MagicMock())._classify_facts(_facts())

    assert {key: value.category.value for key, value in selected.items()} == {
        str(MEDICATION_FACT_ID): "medication",
        str(MONITORING_FACT_ID): "monitoring",
    }
    prompt = generate.await_args.kwargs["prompt"]
    assert "Metformin" in prompt
    assert "source_fact_id" in prompt
    assert generate.await_args.kwargs["response_schema"]["type"] == "object"


@pytest.mark.asyncio
async def test_draft_selector_rejects_an_invented_or_missing_fact_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = _response(
        {
            "items": [
                {"source_fact_id": str(MEDICATION_FACT_ID), "category": "medication"},
                {
                    "source_fact_id": "00000000-0000-0000-0000-000000000999",
                    "category": "monitoring",
                },
            ]
        }
    )
    generate = AsyncMock(return_value=response)
    monkeypatch.setattr(care_plan_classification, "generate_for_workload", generate)

    with pytest.raises(ValueError, match="fact_selection_mismatch"):
        await CarePlanService(MagicMock())._classify_facts(_facts())

    assert generate.await_count == 2


@pytest.mark.asyncio
async def test_draft_selector_repairs_one_semantic_contract_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generate = AsyncMock(
        side_effect=[
            _response(
                {"items": [{"source_fact_id": str(MEDICATION_FACT_ID), "category": "medication"}]}
            ),
            _response(
                {
                    "items": [
                        {"source_fact_id": str(MEDICATION_FACT_ID), "category": "medication"},
                        {"source_fact_id": str(MONITORING_FACT_ID), "category": "monitoring"},
                    ]
                }
            ),
        ]
    )
    monkeypatch.setattr(care_plan_classification, "generate_for_workload", generate)

    selected = await CarePlanService(MagicMock())._classify_facts(_facts())
    assert {key: value.category.value for key, value in selected.items()} == {
        str(MEDICATION_FACT_ID): "medication",
        str(MONITORING_FACT_ID): "monitoring",
    }
    assert "final schema-repair attempt" in generate.await_args.kwargs["prompt"]


@pytest.mark.asyncio
async def test_transient_provider_failure_is_scheduled_for_retry() -> None:
    service = _service_with_claim()
    service._generate = AsyncMock(
        side_effect=GenerationProviderError(GenerationErrorCode.TIMEOUT, "safe test failure")
    )
    service._retry = MagicMock(return_value=False)

    counts = await service.process_pending(limit=1)

    assert counts == {
        "care_plans_claimed": 1,
        "care_plans_ready": 0,
        "care_plans_retry": 1,
        "care_plans_failed": 0,
    }
    service._retry.assert_called_once_with(
        {
            "request_id": "00000000-0000-0000-0000-000000000301",
            "patient_id": "00000000-0000-0000-0000-000000000302",
            "attempt": 1,
            "source_watermark": "2026-10-01T23:00:00Z",
        },
        failure="provider_timeout",
    )


@pytest.mark.asyncio
async def test_invalid_model_response_fails_without_a_retry() -> None:
    service = _service_with_claim()
    service._generate = AsyncMock(side_effect=ValueError("safe test failure"))
    service._finish_request = MagicMock()

    counts = await service.process_pending(limit=1)

    assert counts == {
        "care_plans_claimed": 1,
        "care_plans_ready": 0,
        "care_plans_retry": 0,
        "care_plans_failed": 1,
    }
    service._finish_request.assert_called_once_with(
        {
            "request_id": "00000000-0000-0000-0000-000000000301",
            "patient_id": "00000000-0000-0000-0000-000000000302",
            "attempt": 1,
            "source_watermark": "2026-10-01T23:00:00Z",
        },
        status="failed",
        plan_id=None,
        failure="invalid_model_response",
    )


@pytest.mark.asyncio
async def test_terminal_generation_failure_logs_only_safe_operational_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    service = _service_with_claim()
    service._generate = AsyncMock(side_effect=ValueError("private source text must not be logged"))
    service._finish_request = MagicMock()

    with caplog.at_level("WARNING", logger=care_plan_service.__name__):
        await service.process_pending(limit=1)

    events = [
        json.loads(record.getMessage())
        for record in caplog.records
        if record.getMessage().startswith("{")
    ]
    assert events == [
        {
            "attempt": 1,
            "event": "care_plan_generation_outcome",
            "failure_code": "invalid_model_response",
            "outcome": "care_plans_failed",
            "request_id": "00000000-0000-0000-0000-000000000301",
        }
    ]
    assert "private source text" not in caplog.text
    assert "00000000-0000-0000-0000-000000000302" not in caplog.text


@pytest.mark.asyncio
async def test_invalid_contract_logs_only_safe_validation_counts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    service = _service_with_claim()
    service._generate = AsyncMock(
        side_effect=care_plan_service.CarePlanClassificationError(
            "fact_selection_mismatch",
            {"missing_fact_count": 1, "returned_item_count": 1, "repair_attempted": 1},
        )
    )
    service._finish_request = MagicMock()

    with caplog.at_level("WARNING", logger=care_plan_service.__name__):
        await service.process_pending(limit=1)

    event = next(
        json.loads(record.getMessage())
        for record in caplog.records
        if record.getMessage().startswith("{")
    )
    assert event["failure_code"] == "invalid_model_response"
    assert event["missing_fact_count"] == 1
    assert event["repair_attempted"] == 1


@pytest.mark.asyncio
async def test_non_transient_provider_failure_fails_without_a_retry() -> None:
    service = _service_with_claim()
    service._generate = AsyncMock(
        side_effect=GenerationProviderError(GenerationErrorCode.CONFIGURATION, "safe test failure")
    )
    service._finish_request = MagicMock()

    counts = await service.process_pending(limit=1)

    assert counts["care_plans_failed"] == 1
    assert counts["care_plans_retry"] == 0
    service._finish_request.assert_called_once_with(
        {
            "request_id": "00000000-0000-0000-0000-000000000301",
            "patient_id": "00000000-0000-0000-0000-000000000302",
            "attempt": 1,
            "source_watermark": "2026-10-01T23:00:00Z",
        },
        status="failed",
        plan_id=None,
        failure="provider_configuration",
    )


def test_conflicting_medication_sources_block_every_candidate() -> None:
    facts = [
        _facts()[0],
        {
            "id": "00000000-0000-0000-0000-000000000103",
            "fact_type": "medication",
            "value": {
                "name": "Metformin",
                "dosage": "1000 mg",
                "frequency": "once daily",
                "route": "oral",
                "instructions": "Take one tablet by mouth once daily with the evening meal.",
            },
        },
    ]

    conflicts = CarePlanService._medication_conflicts(facts)

    assert set(conflicts) == {str(MEDICATION_FACT_ID), "00000000-0000-0000-0000-000000000103"}
    item = CarePlanService(MagicMock())._item_from_fact(
        facts[0], category="medication", conflict=conflicts[str(MEDICATION_FACT_ID)]
    )
    assert item["instructions"] == "Take one tablet by mouth twice daily with meals."
    assert item["blocker_reason"] == "Resolve conflicting medication instructions before approval."


@pytest.mark.parametrize("removed,confirmed,blocked", [(False, True, True), (True, False, False)])
def test_confirmation_cannot_supply_missing_instructions(
    removed: bool, confirmed: bool, blocked: bool
) -> None:
    blocker = CarePlanService._blocker(
        category="monitoring",
        title="Record walking",
        instructions="",
        frequency="",
        medication={},
        confidence=0.95,
        removed=removed,
        confirmed=confirmed,
    )
    assert bool(blocker) is blocked


def test_incomplete_removed_item_can_be_submitted_without_fabrication() -> None:
    from app.models.care_plan import CarePlanItemUpdate

    item = CarePlanItemUpdate(
        id=MONITORING_FACT_ID,
        title="Record walking",
        instructions="",
        frequency="",
        is_removed=True,
    )
    assert item.instructions == item.frequency == ""


@pytest.mark.parametrize("schedule", [{}, {"start_date": "2026-11-01"}, {"kind": "routine"}])
@pytest.mark.parametrize("kind", ["routine", "as_needed", "ongoing"])
def test_item_update_accepts_each_kind_and_keeps_other_schedule_keys(schedule, kind) -> None:
    from app.models.care_plan import CarePlanItemUpdate

    stored = {**schedule, "kind": kind} if kind != "routine" else dict(schedule)
    item = CarePlanItemUpdate(
        id=MONITORING_FACT_ID, title="Walk", instructions="Walk", frequency="daily", schedule=stored
    )
    assert item.schedule == stored


@pytest.mark.parametrize("bad", ["sometimes", "", None, 3, "AS_NEEDED"])
def test_item_update_rejects_a_present_but_unknown_kind(bad) -> None:
    from pydantic import ValidationError as PydanticValidationError

    from app.models.care_plan import CarePlanItemUpdate

    with pytest.raises(PydanticValidationError):
        CarePlanItemUpdate(
            id=MONITORING_FACT_ID,
            title="Walk",
            instructions="Walk",
            frequency="daily",
            schedule={"kind": bad},
        )


@pytest.mark.asyncio
async def test_generation_stores_the_selected_kind_in_the_item_schedule() -> None:
    service = CarePlanService(MagicMock())
    service._plan_facts = MagicMock(return_value=_facts())
    service._classify_facts = AsyncMock(
        return_value={
            str(MEDICATION_FACT_ID): _selection(MEDICATION_FACT_ID, "medication", "as_needed"),
            str(MONITORING_FACT_ID): _selection(MONITORING_FACT_ID, "monitoring", "ongoing"),
        }
    )
    service._open_draft = MagicMock(return_value={"id": str(UUID(int=303))})
    service._draft_missing_translations = AsyncMock(return_value={})
    await service._generate(
        {
            "patient_id": str(UUID(int=302)),
            "care_plan_id": str(UUID(int=304)),
            "request_id": str(UUID(int=301)),
            "source_watermark": "2026-10-01T23:00:00Z",
        }
    )
    items = service.db.rpc.call_args.args[1]["p_items"]
    assert [item["schedule"] for item in items] == [{"kind": "as_needed"}, {"kind": "ongoing"}]


def test_legacy_obligation_payload_stages_a_provenance_backed_draft(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clinician_id = UUID("00000000-0000-0000-0000-000000000201")
    patient_id = UUID("00000000-0000-0000-0000-000000000202")
    fact_id = UUID("00000000-0000-0000-0000-000000000203")
    created_candidates = []

    class FakeFactService:
        def __init__(self, _db: MagicMock) -> None:
            pass

        def create_candidate(self, candidate: object, *, actor_id: UUID) -> dict[str, str]:
            created_candidates.append((candidate, actor_id))
            return {"id": str(fact_id)}

    db = MagicMock()
    service = CarePlanService(db)
    monkeypatch.setattr(care_plan_service, "ClinicalFactService", FakeFactService)
    stub_ownership(service)
    monkeypatch.setattr(service, "_open_draft", lambda *_args: {"id": str(UUID(int=204))})
    monkeypatch.setattr(
        service, "_hydrate_plan", lambda plan: {"id": plan["id"], "status": "draft"}
    )

    result = service.add_clinician_authored_obligation(
        clinician_id,
        patient_id,
        {
            "obligation_type": "exercise",
            "description": "Walk for 20 minutes.",
            "frequency": "3x per week",
            "notes": "Stop if you feel unwell.",
        },
    )

    assert result["status"] == "draft"
    candidate, actor_id = created_candidates[0]
    assert actor_id == clinician_id
    assert candidate.provenance.artifact_type is SourceArtifactType.CLINICIAN_ENTRY
    assert candidate.value == {
        "description": "Walk for 20 minutes.",
        "frequency": "3x per week",
        "obligation_type": "exercise",
        "instructions": "Stop if you feel unwell.",
    }
    assert candidate.citations[0].excerpt.startswith("Walk for 20 minutes.")

    item_chain = db.table.return_value
    item_chain.insert.assert_any_call(
        {
            "plan_version_id": str(UUID(int=204)),
            "source_fact_id": str(fact_id),
            "category": "movement",
            "title": "Walk for 20 minutes.",
            "instructions": "Stop if you feel unwell.",
            "frequency": "3x per week",
            "confidence_score": 1.0,
            "uncertainty": [],
            "conflict": {},
            "blocker_reason": None,
        }
    )


def _stop_fact(action_text: str = "STOP") -> dict[str, object]:
    return {
        "id": "00000000-0000-0000-0000-000000000104",
        "fact_type": "medication",
        "value": {
            "name": "Metformin",
            "dosage": "500 mg",
            "frequency": "twice daily",
            "route": "oral",
            "instructions": "Stop taking metformin.",
            "status": action_text,
            "medication_action": "stopped",
        },
        "confidence_score": 0.98,
    }


def test_document_that_stops_a_medicine_blocks_the_matching_instruction() -> None:
    facts = [_facts()[0], _stop_fact()]
    conflicts = CarePlanService._medication_conflicts(facts)

    active = conflicts[str(MEDICATION_FACT_ID)]
    assert active["kind"] == "medication_stopped"
    assert active["stop_fact_ids"] == ["00000000-0000-0000-0000-000000000104"]
    item = CarePlanService(MagicMock())._item_from_fact(
        facts[0], category="medication", conflict=active
    )
    assert "says to stop or hold this medication" in item["blocker_reason"]
    # The clinician may decide the medicine continues; that decision is theirs.
    assert (
        CarePlanService._blocker(
            category="medication",
            title=item["title"],
            instructions=item["instructions"],
            frequency=item["frequency"],
            medication=item["medication"],
            confidence=0.98,
            conflict=active,
            removed=False,
            confirmed=True,
        )
        is None
    )


@pytest.mark.parametrize("confirmed", [False, True])
def test_stop_line_itself_can_never_be_published_as_a_today_task(confirmed: bool) -> None:
    facts = [_stop_fact()]
    conflict = CarePlanService._medication_conflicts(facts)[str(facts[0]["id"])]
    assert conflict["kind"] == "medication_stop_source"
    item = CarePlanService(MagicMock())._item_from_fact(
        facts[0], category="medication", conflict=conflict
    )
    blocker = CarePlanService._blocker(
        category="medication",
        title=item["title"],
        instructions=item["instructions"],
        frequency=item["frequency"],
        medication=item["medication"],
        confidence=0.98,
        conflict=conflict,
        removed=False,
        confirmed=confirmed,
    )
    assert blocker is not None and "cannot become a Today activity" in blocker
    removed = CarePlanService._blocker(
        category="medication",
        title=item["title"],
        instructions=item["instructions"],
        frequency=item["frequency"],
        medication=item["medication"],
        confidence=0.98,
        conflict=conflict,
        removed=True,
        confirmed=confirmed,
    )
    assert removed is None


def test_printed_stop_without_a_stored_action_is_still_recognized() -> None:
    legacy = _stop_fact("Discontinue")
    legacy["value"].pop("medication_action")  # type: ignore[union-attr]
    conflicts = CarePlanService._medication_conflicts([_facts()[0], legacy])
    assert conflicts[str(legacy["id"])]["kind"] == "medication_stop_source"


def test_changed_medication_needs_the_new_dose_confirmed() -> None:
    changed = {
        "id": "00000000-0000-0000-0000-000000000105",
        "fact_type": "medication",
        "value": {
            "name": "Lisinopril",
            "dosage": "10 mg",
            "frequency": "daily",
            "route": "oral",
            "instructions": "1 tablet by mouth daily",
            "status": "Increase to 20 mg daily",
            "medication_action": "changed",
        },
        "confidence_score": 0.98,
    }
    conflict = CarePlanService._medication_conflicts([changed])[str(changed["id"])]
    assert conflict["kind"] == "medication_changed"
    assert conflict["printed_change"] == "Increase to 20 mg daily"
    item = CarePlanService(MagicMock())._item_from_fact(
        changed, category="medication", conflict=conflict
    )
    assert "Enter the new dose" in item["blocker_reason"]
    assert (
        CarePlanService._blocker(
            category="medication",
            title="Lisinopril 20 mg",
            instructions="1 tablet by mouth daily",
            frequency="daily",
            medication={
                "name": "Lisinopril",
                "dosage": "20 mg",
                "frequency": "daily",
                "route": "oral",
            },
            confidence=0.98,
            conflict=conflict,
            removed=False,
            confirmed=True,
        )
        is None
    )


@pytest.mark.parametrize(
    "name,dosage,title",
    [
        ("Atorvastatin 20 mg tablet", "1 tablet", "Atorvastatin 20 mg tablet"),
        ("Metformin", "500 mg", "Metformin 500 mg"),
        ("Insulin glargine 100 units/mL", "10 units", "Insulin glargine 100 units/mL"),
        ("Hydrocortisone cream 1%", "thin layer", "Hydrocortisone cream 1%"),
        ("Lisinopril", "", "Lisinopril"),
    ],
)
def test_medication_title_does_not_repeat_the_dose_after_a_printed_strength(
    name: str, dosage: str, title: str
) -> None:
    fact = deepcopy(_facts()[0])
    fact["value"].update(name=name, dosage=dosage)
    item = CarePlanService(MagicMock())._item_from_fact(fact, category="medication", conflict={})
    assert item["title"] == title
