"""Contract tests shared by the worker and synthetic preflight."""

from __future__ import annotations

import json

import pytest

from app.services.care_plan_classification import (
    CarePlanClassificationError,
    prompt_for_facts,
    response_schema,
    validate_response,
    validate_selections,
)

FACTS = [
    {"id": "10000000-0000-4000-8000-000000000001", "fact_type": "medication"},
    {"id": "10000000-0000-4000-8000-000000000002", "fact_type": "obligation"},
]


def test_validator_accepts_exact_fact_mapping() -> None:
    categories = validate_response(
        json.dumps(
            {
                "items": [
                    {"source_fact_id": FACTS[0]["id"], "category": "medication"},
                    {"source_fact_id": FACTS[1]["id"], "category": "monitoring"},
                ]
            }
        ),
        FACTS,
    )

    assert categories == {FACTS[0]["id"]: "medication", FACTS[1]["id"]: "monitoring"}


def test_validator_reports_safe_selection_counts_without_ids() -> None:
    with pytest.raises(CarePlanClassificationError) as raised:
        validate_response(
            json.dumps({"items": [{"source_fact_id": FACTS[0]["id"], "category": "medication"}]}),
            FACTS,
        )

    assert raised.value.code == "fact_selection_mismatch"
    assert raised.value.diagnostics == {
        "expected_fact_count": 2,
        "returned_item_count": 1,
        "missing_fact_count": 1,
        "unknown_fact_count": 0,
        "duplicate_fact_count": 0,
    }
    assert FACTS[1]["id"] not in str(raised.value.diagnostics)


def test_validator_rejects_wrong_fact_type_category() -> None:
    with pytest.raises(CarePlanClassificationError, match="category_type_mismatch"):
        validate_response(
            json.dumps(
                {
                    "items": [
                        {"source_fact_id": FACTS[0]["id"], "category": "movement"},
                        {"source_fact_id": FACTS[1]["id"], "category": "monitoring"},
                    ]
                }
            ),
            FACTS,
        )


def test_repair_prompt_is_explicit_but_reuses_the_evidence_contract() -> None:
    prompt = prompt_for_facts(FACTS, repair=True)

    assert "final schema-repair attempt" in prompt
    assert FACTS[0]["id"] in prompt


def test_native_schema_uses_the_supported_inline_dialect() -> None:
    schema = response_schema()

    assert "$defs" not in schema
    assert schema["properties"]["items"]["items"]["required"] == [
        "source_fact_id",
        "category",
    ]


def _response(**second: str) -> str:
    return json.dumps(
        {
            "items": [
                {"source_fact_id": FACTS[0]["id"], "category": "medication", **second},
                {"source_fact_id": FACTS[1]["id"], "category": "monitoring"},
            ]
        }
    )


def test_schedule_kind_is_read_and_defaults_to_routine_when_missing() -> None:
    selections = validate_selections(_response(schedule_kind="as_needed"), FACTS)

    assert selections[FACTS[0]["id"]].schedule_kind == "as_needed"
    assert selections[FACTS[1]["id"]].schedule_kind == "routine"
    assert validate_response(_response(schedule_kind="as_needed"), FACTS) == {
        FACTS[0]["id"]: "medication",
        FACTS[1]["id"]: "monitoring",
    }


def test_unknown_schedule_kind_is_a_schema_failure() -> None:
    with pytest.raises(CarePlanClassificationError, match="schema_invalid"):
        validate_selections(_response(schedule_kind="sometimes"), FACTS)


def test_schema_offers_schedule_kind_but_does_not_require_it() -> None:
    item = response_schema()["properties"]["items"]["items"]

    assert item["properties"]["schedule_kind"]["enum"] == ["routine", "as_needed", "ongoing"]
    assert "schedule_kind" not in item["required"]
