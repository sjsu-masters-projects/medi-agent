"""Read-only, assignment-scoped care-plan revision context."""

from __future__ import annotations

from unittest.mock import MagicMock
from uuid import UUID

import pytest

from app.core.exceptions import AuthorizationError, ValidationError
from app.models.care_plan import CarePlanDraftUpdate
from app.services.care_plan_service import CarePlanService
from tests.unit.services.care_plan_ownership_stub import stub_ownership
from tests.unit.services.care_plan_wording import verified_wording

PATIENT_ID = UUID("00000000-0000-0000-0000-000000000201")
CLINICIAN_ID = UUID("00000000-0000-0000-0000-000000000202")


def review_service(original: dict) -> CarePlanService:
    service = CarePlanService(MagicMock())
    stub_ownership(service)
    service._draft = MagicMock(return_value={"id": str(PATIENT_ID)})
    service._items = MagicMock(return_value=[original])
    service._patient_locale = MagicMock(return_value="en-US")
    service._active_medications = MagicMock(
        return_value=[{"id": "med-1", "name": "Metformin", "care_plan_item_id": "own-item"}]
    )
    service._own_plan_item_ids = MagicMock(return_value={"own-item"})
    service._audit = MagicMock()
    service._plan = MagicMock(return_value={})
    service._hydrate_plan = MagicMock(return_value={})
    return service


@pytest.mark.parametrize(
    "decision,expected", [("create", "already exists"), (None, "Choose an active")]
)
def test_incomplete_medication_reconciliation_is_saveable_but_blocked(decision, expected) -> None:
    original = {"id": str(PATIENT_ID), "category": "medication", "confidence_score": 0.95}
    service = review_service(original)
    update = CarePlanDraftUpdate.model_validate(
        {
            "items": [
                {
                    "id": str(PATIENT_ID),
                    "title": "Metformin",
                    "instructions": "Synthetic instruction",
                    "frequency": "daily",
                    "clinician_confirmed": True,
                    "medication": {
                        "name": "Metformin",
                        "dosage": "500 mg",
                        "route": "oral",
                        "frequency": "daily",
                        "decision": decision,
                    },
                }
            ]
        }
    )
    service.update_draft(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, update)
    payload = service.db.table.return_value.update.call_args.args[0]
    assert expected in payload["blocker_reason"]
    assert service.db.table.call_args.args == ("care_plan_items",)
    service.db.rpc.assert_not_called()


@pytest.mark.parametrize(
    "change", [None, "title", "instructions", "frequency", "schedule", "medication", "restored"]
)
def test_saved_resolution_survives_only_unchanged_active_review(change: str | None) -> None:
    original = {
        "id": str(PATIENT_ID),
        "category": "movement",
        "confidence_score": 0.5,
        "title": "Walk",
        "instructions": "Synthetic walking instruction",
        "frequency": "daily",
        "schedule": {},
        "medication": {},
        "conflict": {"reason": "Synthetic conflict"},
        "blocker_reason": None,
    }
    service = review_service(original)
    values = {
        k: original[k]
        for k in ("id", "title", "instructions", "frequency", "schedule", "medication")
    }
    if change in ("title", "instructions", "frequency"):
        values[change] = "Changed wording"
    elif change in ("schedule", "medication"):
        values[change] = {"changed": True}
    elif change == "restored":
        original["is_removed"] = True
    service.update_draft(
        CLINICIAN_ID,
        PATIENT_ID,
        PATIENT_ID,
        CarePlanDraftUpdate.model_validate({"items": [values]}),
    )
    payload = service.db.table.return_value.update.call_args.args[0]
    assert bool(payload["blocker_reason"]) is (change is not None)


def test_saved_resolution_cannot_bypass_missing_instruction() -> None:
    original = {
        "id": str(PATIENT_ID),
        "category": "movement",
        "confidence_score": 0.95,
        "title": "Walk",
        "instructions": "",
        "frequency": "daily",
        "blocker_reason": None,
    }
    service = review_service(original)
    values = {k: original[k] for k in ("id", "title", "instructions", "frequency")}
    service.update_draft(
        CLINICIAN_ID,
        PATIENT_ID,
        PATIENT_ID,
        CarePlanDraftUpdate.model_validate({"items": [values]}),
    )
    assert "Clarify" in service.db.table.return_value.update.call_args.args[0]["blocker_reason"]


@pytest.mark.parametrize("status", ["pending", "processing", "retry", "failed"])
def test_partial_generation_cannot_be_approved_even_when_items_are_reviewed(status: str) -> None:
    service = CarePlanService(MagicMock())
    stub_ownership(service)
    service._draft = MagicMock(return_value={"id": str(PATIENT_ID)})
    service._latest_generation = MagicMock(return_value={"status": status})
    with pytest.raises(ValidationError, match="generation must complete"):
        service.approve(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, "Reviewed all visible items")
    service.db.rpc.assert_not_called()


def test_review_context_returns_active_and_proposed_versions() -> None:
    db = MagicMock()
    service = CarePlanService(db)
    stub_ownership(service)
    service._versions = MagicMock(  # type: ignore[method-assign]
        return_value=[
            {"id": "draft", "status": "draft", "version_number": 2},
            {"id": "approved", "status": "approved", "version_number": 1},
        ]
    )
    service._hydrate_plan = MagicMock(side_effect=lambda plan: {**plan, "items": []})  # type: ignore[method-assign]
    service._active_medications = MagicMock(return_value=[])  # type: ignore[method-assign]
    db.table.return_value.select.return_value.eq.return_value.single.return_value.execute.return_value.data = {
        "preferred_language": "en-US"
    }

    result = service.get_review_context_for_clinician(CLINICIAN_ID, PATIENT_ID)

    assert result["latest"]["version_number"] == 2
    assert result["active"]["version_number"] == 1
    assert result["patient_locale"] == "en-US"
    assert result["active_medications"] == []
    service.lineage.select_owned_plan.assert_called_once()


def test_review_context_says_whose_plan_each_active_medicine_belongs_to() -> None:
    """F10: the review screen must follow the same ownership rules as publication."""
    db = MagicMock()
    service = CarePlanService(db)
    stub_ownership(service)
    service._versions = MagicMock(  # type: ignore[method-assign]
        return_value=[{"id": "draft", "status": "draft", "version_number": 2}]
    )
    service._hydrate_plan = MagicMock(side_effect=lambda plan: {**plan, "items": []})  # type: ignore[method-assign]
    service._patient_locale = MagicMock(return_value="en-US")  # type: ignore[method-assign]
    service._active_medications = MagicMock(  # type: ignore[method-assign]
        return_value=[
            {"id": "m-own", "name": "Metformin", "care_plan_item_id": "item-own"},
            {"id": "m-other", "name": "Metformin", "care_plan_item_id": "item-other"},
            {"id": "m-none", "name": "Aspirin", "care_plan_item_id": None},
        ]
    )
    service._own_plan_item_ids = MagicMock(return_value={"item-own"})  # type: ignore[method-assign]

    medicines = {
        row["id"]: row
        for row in service.get_review_context_for_clinician(CLINICIAN_ID, PATIENT_ID)[
            "active_medications"
        ]
    }

    assert medicines["m-own"]["owned_by_this_plan"] is True
    assert medicines["m-own"]["owned_by_other_plan"] is False
    assert medicines["m-other"]["owned_by_this_plan"] is False
    assert medicines["m-other"]["owned_by_other_plan"] is True
    # A medicine no plan projects belongs to nobody: it can be updated, and a same-name
    # create is compared at publication instead of refused here.
    assert medicines["m-none"]["owned_by_this_plan"] is False
    assert medicines["m-none"]["owned_by_other_plan"] is False
    assert medicines["m-other"]["name"] == "Metformin"


def test_creating_a_medicine_another_team_already_has_is_not_refused_here() -> None:
    """F10: only this plan's own medicine blocks a same-name create (publication compares the rest)."""
    other_team = [{"id": "m-other", "name": "Metformin", "care_plan_item_id": "item-other"}]
    own_plan = [{"id": "m-own", "name": "Metformin", "care_plan_item_id": "item-own"}]
    medication = {"name": "Metformin", "decision": "create"}

    CarePlanService._validate_medication_decision(medication, other_team, own_items={"item-own"})
    with pytest.raises(ValidationError, match="already exists"):
        CarePlanService._validate_medication_decision(medication, own_plan, own_items={"item-own"})


def test_review_context_denies_unassigned_clinician_before_reading_plans() -> None:
    db = MagicMock()
    service = CarePlanService(db)
    service.lineage = MagicMock()
    service.lineage.select_owned_plan.side_effect = AuthorizationError(
        "You are not assigned to this patient"
    )

    with pytest.raises(AuthorizationError):
        service.get_review_context_for_clinician(CLINICIAN_ID, PATIENT_ID)

    db.table.assert_not_called()


def test_hydrated_item_retains_every_supporting_document() -> None:
    db = MagicMock()
    responses = {
        "clinical_facts": [],
        "care_plan_items": [{"id": "item-1", "source_fact_id": "fact-1"}],
        "evidence_citations": [
            {
                "fact_id": "fact-1",
                "provenance_id": "source-1",
                "excerpt": "first",
                "location": {"page": 1},
            },
            {
                "fact_id": "fact-1",
                "provenance_id": "source-2",
                "excerpt": "second",
                "location": {"page": 2},
            },
            {
                "fact_id": "fact-1",
                "provenance_id": "source-1",
                "excerpt": "first",
                "location": {"page": 1},
            },
        ],
        "source_provenances": [
            {"id": "source-1", "document_id": "document-1", "document_location": {}},
            {"id": "source-2", "document_id": "document-2", "document_location": {}},
        ],
        "documents": [
            {
                "id": "document-1",
                "file_name": "first.pdf",
                "display_title": {
                    "en-US": "Walking instructions",
                    "es-MX": "Indicaciones para caminar",
                },
            },
            {"id": "document-2", "file_name": "second.pdf"},
        ],
    }

    def table(name: str) -> MagicMock:
        query = MagicMock()
        query.select.return_value = query
        query.eq.return_value = query
        query.in_.return_value = query
        query.order.return_value = query
        query.execute.return_value.data = responses[name]
        return query

    db.table.side_effect = table
    plan = CarePlanService(db)._hydrate_plan({"id": str(PATIENT_ID)})

    assert [source["file_name"] for source in plan["items"][0]["sources"]] == [
        "first.pdf",
        "second.pdf",
    ]
    assert plan["items"][0]["source"]["excerpt"] == "first"
    assert plan["items"][0]["source"]["display_title"] == {
        "en-US": "Walking instructions",
        "es-MX": "Indicaciones para caminar",
    }
    assert plan["items"][0]["sources"][1]["display_title"] is None


def test_medication_decision_requires_explicit_match_or_new_name() -> None:
    active = [{"id": "med-1", "name": "Metformin", "dosage": "500 mg", "care_plan_item_id": "own"}]
    validate = CarePlanService._validate_medication_decision

    with pytest.raises(ValidationError, match="already exists"):
        validate({"decision": "create", "name": "metformin"}, active, own_items={"own"})
    # Another plan's (or the shared list's) medication is a cross-plan conflict for the
    # database to resolve at publication, not an inline rejection.
    validate({"decision": "create", "name": "metformin"}, active, own_items=set())
    with pytest.raises(ValidationError, match="belongs to another care plan"):
        validate(
            {"decision": "update", "target_id": "med-1", "name": "Metformin"},
            active,
            own_items={"other-item"},
        )
    with pytest.raises(ValidationError, match="Choose an active matching"):
        validate({"decision": "update", "target_id": "someone-else", "name": "Metformin"}, active)
    with pytest.raises(ValidationError, match="Choose an active matching"):
        validate({"decision": "update", "target_id": "med-1", "name": "Different"}, active)
    validate(
        {"decision": "update", "target_id": "med-1", "name": "metformin"}, active, own_items={"own"}
    )
    validate({"decision": "create", "name": "Loratadine"}, active)


@pytest.mark.parametrize(
    "change,message",
    [
        ({"wording_verified": False}, "Check the English and Spanish wording"),
        ({"wording": {"en-US": verified_wording()["wording"]["en-US"]}}, "Add English and Spanish"),
        ({"source_locale": None}, "Add English and Spanish"),
        ({"title": "Changed after translation"}, "Add English and Spanish"),
    ],
)
def test_approval_denies_unverified_bilingual_wording_before_rpc(change, message) -> None:
    db = MagicMock()
    service = CarePlanService(db)
    service._latest_generation = MagicMock(return_value={"status": "completed"})
    stub_ownership(service)
    service._draft = MagicMock(return_value={"id": str(PATIENT_ID)})  # type: ignore[method-assign]
    service._patient_locale = MagicMock(return_value="en-US")  # type: ignore[method-assign]
    service._active_medications = MagicMock(return_value=[])  # type: ignore[method-assign]
    service._items = MagicMock(  # type: ignore[method-assign]
        return_value=[{"category": "movement", "is_removed": False, **verified_wording(), **change}]
    )

    with pytest.raises(ValidationError, match=message):
        service.approve(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, "reviewed")

    db.rpc.assert_not_called()


def test_approval_denies_unmatched_medication_before_rpc() -> None:
    db = MagicMock()
    service = CarePlanService(db)
    service._latest_generation = MagicMock(return_value={"status": "completed"})
    stub_ownership(service)
    service._draft = MagicMock(return_value={"id": str(PATIENT_ID)})  # type: ignore[method-assign]
    service._patient_locale = MagicMock(return_value="en-US")  # type: ignore[method-assign]
    service._active_medications = MagicMock(  # type: ignore[method-assign]
        return_value=[{"id": "med-1", "name": "Metformin", "care_plan_item_id": "own"}]
    )
    service._own_plan_item_ids = MagicMock(return_value={"own"})  # type: ignore[method-assign]
    service._items = MagicMock(  # type: ignore[method-assign]
        return_value=[
            {
                "category": "medication",
                "is_removed": False,
                **verified_wording(),
                "medication": {"decision": "create", "name": "Metformin"},
            }
        ]
    )

    with pytest.raises(ValidationError, match="already exists"):
        service.approve(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, "reviewed")

    db.rpc.assert_not_called()


def test_approval_calls_transaction_for_reviewed_matching_medication(monkeypatch) -> None:
    monkeypatch.setattr(
        "app.services.care_plan_service.eligible_fact_ids", lambda *args: {str(PATIENT_ID)}
    )
    db = MagicMock()
    service = CarePlanService(db)
    service._latest_generation = MagicMock(return_value={"status": "completed"})
    stub_ownership(service)
    service._draft = MagicMock(return_value={"id": str(PATIENT_ID)})  # type: ignore[method-assign]
    service._patient_locale = MagicMock(return_value="en-US")  # type: ignore[method-assign]
    service._active_medications = MagicMock(  # type: ignore[method-assign]
        return_value=[{"id": "med-1", "name": "Metformin"}]
    )
    service._items = MagicMock(  # type: ignore[method-assign]
        return_value=[
            {
                "category": "medication",
                "is_removed": False,
                **verified_wording("Metformin 500 mg", "Take with breakfast", "daily"),
                "id": str(PATIENT_ID),
                "medication": {
                    "decision": "update",
                    "target_id": "med-1",
                    "name": "Metformin",
                    "frequency": "daily",
                },
            }
        ]
    )
    db.rpc.return_value.execute.return_value.data = {"status": "approved"}
    db.table.return_value.select.return_value.eq.return_value.in_.return_value.in_.return_value.execute.return_value.data = [
        {"id": str(PATIENT_ID), "fact_type": "medication", "value": {}}
    ]
    service._items.return_value[0]["source_fact_id"] = str(PATIENT_ID)

    result = service.approve(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, "Reviewed source")

    assert result["status"] == "approved"
    name, params = db.rpc.call_args.args
    assert name == "publish_care_plan_version"
    assert params["p_plan_version_id"] == str(PATIENT_ID)
    assert params["p_reviewer_id"] == str(CLINICIAN_ID)
    assert params["p_note"] == "Reviewed source"
    assert params["p_excluded_item_ids"] == [] and params["p_idempotency_key"]

    db.rpc.reset_mock()
    service._items.return_value[0]["frequency"] = "twice daily"
    service._items.return_value[0]["wording"]["en-US"]["frequency"] = "twice daily"
    with pytest.raises(ValidationError, match="frequency must match"):
        service.approve(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, "Reviewed source")
    db.rpc.assert_not_called()


@pytest.mark.parametrize("cause", ["missing", "rejected", "foreign_patient"])
def test_publication_preflight_denies_ineligible_fact_before_rpc(monkeypatch, cause):
    monkeypatch.setattr("app.services.care_plan_service.eligible_fact_ids", lambda *args: {"fact"})
    db = MagicMock()
    chain = db.table.return_value.select.return_value.eq.return_value.in_.return_value.in_
    chain.execute.return_value.data = []
    service = CarePlanService(db)
    stub_ownership(service)
    service._draft = MagicMock(return_value={"id": str(PATIENT_ID)})
    service._latest_generation = MagicMock(return_value={"status": "completed"})
    service._patient_locale = MagicMock(return_value="en-US")
    service._active_medications = MagicMock(return_value=[])
    service._items = MagicMock(
        return_value=[
            {
                "id": "item",
                "source_fact_id": "fact",
                "category": "movement",
                **verified_wording(),
            }
        ]
    )
    with pytest.raises(ValidationError, match="missing or rejected source facts"):
        service.approve(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, cause)
    db.table.return_value.select.return_value.eq.assert_called_with("patient_id", str(PATIENT_ID))
    db.table.return_value.select.return_value.eq.return_value.in_.return_value.in_.assert_called_with(
        "review_state", ["pending_review", "approved"]
    )
    db.rpc.assert_not_called()


def _draft_save_service(original: dict) -> tuple[MagicMock, CarePlanService]:
    db = MagicMock()
    service = CarePlanService(db)
    stub_ownership(service)
    service._draft = MagicMock(return_value={"id": str(PATIENT_ID)})  # type: ignore[method-assign]
    service._items = MagicMock(return_value=[original])  # type: ignore[method-assign]
    service._active_medications = MagicMock(return_value=[])  # type: ignore[method-assign]
    service._audit = MagicMock()  # type: ignore[method-assign]
    service._plan = MagicMock(return_value={"id": str(PATIENT_ID)})  # type: ignore[method-assign]
    service._hydrate_plan = MagicMock(return_value={})  # type: ignore[method-assign]
    return db, service


def test_draft_save_records_bilingual_review_and_edited_language() -> None:
    original = {
        "id": str(PATIENT_ID),
        "category": "movement",
        "confidence_score": 0.95,
        **verified_wording(),
        "wording_verified": False,
    }
    db, service = _draft_save_service(original)
    wording = original["wording"]
    update = CarePlanDraftUpdate.model_validate(
        {
            "items": [
                {
                    "id": str(PATIENT_ID),
                    "title": "Walk",
                    "instructions": "Walk 20 minutes",
                    "frequency": "daily",
                    "wording": {
                        "en-US": wording["en-US"],
                        "es-MX": {**wording["es-MX"], "title": "Caminar"},
                    },
                    "wording_verified": True,
                }
            ]
        }
    )

    service.update_draft(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, update)

    payload = db.table.return_value.update.call_args.args[0]
    assert payload["wording_verified"] is True
    assert payload["wording"]["es-MX"]["title"] == "Caminar"
    assert payload["wording_origin"] == {"en-US": "source", "es-MX": "clinician_edited"}
    assert "reviewed_locale" not in payload


def test_source_language_edit_updates_the_compared_copy() -> None:
    original = {"id": str(PATIENT_ID), "category": "movement", **verified_wording()}
    db, service = _draft_save_service(original)
    wording = original["wording"]
    update = CarePlanDraftUpdate.model_validate(
        {
            "items": [
                {
                    "id": str(PATIENT_ID),
                    "title": "Walk",
                    "instructions": "Walk 20 minutes",
                    "frequency": "daily",
                    "wording": {
                        "en-US": {**wording["en-US"], "instructions": "Walk 30 minutes"},
                        "es-MX": wording["es-MX"],
                    },
                }
            ]
        }
    )

    service.update_draft(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, update)

    payload = db.table.return_value.update.call_args.args[0]
    assert payload["instructions"] == "Walk 30 minutes"
    assert payload["wording_origin"]["en-US"] == "clinician_edited"
    assert payload["wording_verified"] is False


def test_verification_is_not_recorded_for_missing_language() -> None:
    original = {
        "id": str(PATIENT_ID),
        "category": "movement",
        "title": "Walk",
        "instructions": "Walk 20 minutes",
        "frequency": "daily",
    }
    db, service = _draft_save_service(original)
    update = CarePlanDraftUpdate.model_validate(
        {
            "items": [
                {
                    "id": str(PATIENT_ID),
                    "title": "Walk",
                    "instructions": "Walk 20 minutes",
                    "frequency": "daily",
                    "source_locale": "en-US",
                    "wording": {
                        "en-US": {
                            "title": "Walk",
                            "instructions": "Walk 20 minutes",
                            "frequency": "daily",
                        }
                    },
                    "wording_verified": True,
                }
            ]
        }
    )

    service.update_draft(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, update)

    payload = db.table.return_value.update.call_args.args[0]
    assert payload["source_locale"] == "en-US"
    assert payload["wording_origin"] == {"en-US": "source"}
    assert payload["wording_verified"] is False


@pytest.mark.parametrize("edited,removed", [(False, False), (True, False), (False, True)])
def test_abbreviated_source_title_requires_edit_or_removal(edited: bool, removed: bool) -> None:
    from app.services.care_plan_service import _SOURCE_TITLE_REVIEW

    db = MagicMock()
    service = CarePlanService(db)
    stub_ownership(service)
    service._draft = MagicMock(return_value={"id": str(PATIENT_ID)})
    service._items = MagicMock(
        return_value=[
            {
                "id": str(PATIENT_ID),
                "category": "movement",
                "title": "x" * 299 + "…",
                "uncertainty": [_SOURCE_TITLE_REVIEW, "Retain this other uncertainty"],
                "confidence_score": 0.95,
            }
        ]
    )
    service._patient_locale = MagicMock(return_value="en-US")
    service._active_medications = MagicMock(return_value=[])
    service._audit = MagicMock()
    service._plan = MagicMock(return_value={})
    service._hydrate_plan = MagicMock(return_value={})
    update = CarePlanDraftUpdate.model_validate(
        {
            "items": [
                {
                    "id": str(PATIENT_ID),
                    "title": "Reviewed activity" if edited else "x" * 299 + "…",
                    "instructions": "Reviewed source instruction",
                    "frequency": "daily",
                    "clinician_confirmed": True,
                    "is_removed": removed,
                }
            ]
        }
    )
    service.update_draft(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, update)
    payload = db.table.return_value.update.call_args.args[0]
    assert bool(payload["blocker_reason"]) is (not edited and not removed)
    assert (_SOURCE_TITLE_REVIEW in payload["uncertainty"]) is (not edited)
    assert "Retain this other uncertainty" in payload["uncertainty"]
    assert service._audit.call_args.args[3]["removed_item_ids"] == (
        [str(PATIENT_ID)] if removed else []
    )


@pytest.mark.parametrize(
    ("spanish", "message"),
    [
        ({"instructions": "Camina 30 minutos (es)"}, "numbers"),
        ({"instructions": "No camines 20 minutos (es)"}, "negation"),
    ],
)
def test_verifying_wording_that_fails_the_safety_checks_is_rejected(spanish, message) -> None:
    original = {
        "id": str(PATIENT_ID),
        "category": "movement",
        "confidence_score": 0.95,
        **verified_wording(),
        "wording_verified": False,
    }
    db, service = _draft_save_service(original)
    wording = original["wording"]
    update = CarePlanDraftUpdate.model_validate(
        {
            "items": [
                {
                    "id": str(PATIENT_ID),
                    "title": "Walk",
                    "instructions": "Walk 20 minutes",
                    "frequency": "daily",
                    "wording": {
                        "en-US": wording["en-US"],
                        "es-MX": {**wording["es-MX"], **spanish},
                    },
                    "wording_verified": True,
                }
            ]
        }
    )
    with pytest.raises(ValidationError, match=message):
        service.update_draft(CLINICIAN_ID, PATIENT_ID, PATIENT_ID, update)
    db.table.return_value.update.assert_not_called()


def test_approval_preflight_rejects_stored_verified_wording_that_fails_the_checks() -> None:
    service = CarePlanService(MagicMock())
    item = {
        "id": str(PATIENT_ID),
        "category": "movement",
        "is_removed": False,
        **verified_wording(),
    }
    item["wording"]["es-MX"]["instructions"] = "Camina 30 minutos (es)"
    stub_ownership(service)
    service._draft = MagicMock(return_value={"id": str(PATIENT_ID)})  # type: ignore[method-assign]
    service._require_generation_complete = MagicMock()  # type: ignore[method-assign]
    service._active_medications = MagicMock(return_value=[])  # type: ignore[method-assign]
    service._items = MagicMock(return_value=[item])  # type: ignore[method-assign]
    with pytest.raises(ValidationError, match="numbers"):
        service.publication_snapshot(CLINICIAN_ID, PATIENT_ID, PATIENT_ID)
