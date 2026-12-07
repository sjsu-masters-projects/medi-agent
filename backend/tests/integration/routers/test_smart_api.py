"""Route contracts for locally authorized SMART imports."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import pytest

from app.core.exceptions import ValidationError
from app.main import app
from app.models.auth import CurrentUser
from app.routers.smart import (
    _clinician_dep,
    _fhir_audit_export_service,
    _fhir_import_review_service,
    _fhir_record_export_service,
    _service,
)
from app.services.smart_launch_service import SmartProviderAuthorizationError


@pytest.fixture
def smart_service() -> MagicMock:
    service = MagicMock()
    app.dependency_overrides[_service] = lambda: service
    yield service
    app.dependency_overrides.clear()


@pytest.fixture
def clinician() -> CurrentUser:
    user = CurrentUser(id=uuid4(), email="clinician@example.test", role="clinician", aal="aal2")
    app.dependency_overrides[_clinician_dep] = lambda: user
    yield user
    app.dependency_overrides.clear()


@pytest.fixture
def fhir_audit_export_service() -> MagicMock:
    service = MagicMock()
    app.dependency_overrides[_fhir_audit_export_service] = lambda: service
    yield service
    app.dependency_overrides.clear()


@pytest.fixture
def fhir_import_review_service() -> MagicMock:
    service = MagicMock()
    app.dependency_overrides[_fhir_import_review_service] = lambda: service
    yield service
    app.dependency_overrides.clear()


def test_start_launch_requires_local_clinician_and_returns_redirect_url(
    client, smart_service, clinician
) -> None:
    patient_id = uuid4()
    smart_service.start_launch.return_value = {
        "authorization_url": "https://sandbox.example/authorize?state=opaque",
        "expires_at": datetime.now(UTC) + timedelta(minutes=10),
    }

    response = client.post(
        "/api/v1/smart/launch",
        json={"patient_id": str(patient_id), "issuer": "https://sandbox.example/fhir"},
    )

    assert response.status_code == 200
    authorization_url = urlparse(response.json()["authorization_url"])
    assert authorization_url.scheme == "https"
    assert authorization_url.netloc == "sandbox.example"
    assert authorization_url.path == "/authorize"
    smart_service.start_launch.assert_called_once_with(
        clinician_id=clinician.id,
        patient_id=patient_id,
        issuer="https://sandbox.example/fhir",
        launch_context=None,
        care_team_id=None,
    )


def test_record_export_is_an_authenticated_noncacheable_fhir_download(client, clinician):
    service = MagicMock()
    service.export.return_value = {"resourceType": "Bundle", "type": "collection", "entry": []}
    app.dependency_overrides[_fhir_record_export_service] = lambda: service
    patient_id = uuid4()
    response = client.get(f"/api/v1/smart/patients/{patient_id}/record-export")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/fhir+json"
    assert response.headers["cache-control"] == "no-store"
    assert "attachment" in response.headers["content-disposition"]
    service.export.assert_called_once_with(clinician_id=clinician.id, patient_id=patient_id)


def test_record_export_propagates_current_assignment_denial(client, clinician):
    from app.core.exceptions import AuthorizationError

    service = MagicMock()
    service.export.side_effect = AuthorizationError("unassigned")
    app.dependency_overrides[_fhir_record_export_service] = lambda: service
    response = client.get(f"/api/v1/smart/patients/{uuid4()}/record-export")
    assert response.status_code == 403
    assert "entry" not in response.json()


def test_record_export_requires_login(client):
    response = client.get(f"/api/v1/smart/patients/{uuid4()}/record-export")
    assert response.status_code in {401, 403}


def test_start_launch_passes_the_chosen_care_team_to_the_service(
    client, smart_service, clinician
) -> None:
    patient_id, team_id = uuid4(), uuid4()
    smart_service.start_launch.return_value = {
        "authorization_url": "https://sandbox.example/authorize?state=opaque",
        "expires_at": datetime.now(UTC) + timedelta(minutes=10),
    }

    response = client.post(
        "/api/v1/smart/launch",
        json={
            "patient_id": str(patient_id),
            "issuer": "https://sandbox.example/fhir",
            "care_team_id": str(team_id),
        },
    )

    assert response.status_code == 200
    assert smart_service.start_launch.call_args.kwargs["care_team_id"] == team_id


def test_start_launch_binds_ehr_launch_context_to_local_clinician_and_patient(
    client, smart_service, clinician
) -> None:
    patient_id = uuid4()
    smart_service.start_launch.return_value = {
        "authorization_url": "https://sandbox.example/authorize?state=opaque",
        "expires_at": datetime.now(UTC) + timedelta(minutes=10),
    }

    response = client.post(
        "/api/v1/smart/launch",
        json={
            "patient_id": str(patient_id),
            "issuer": "https://sandbox.example/fhir",
            "launch_context": "opaque-ehr-handle",
        },
    )

    assert response.status_code == 200
    smart_service.start_launch.assert_called_once_with(
        clinician_id=clinician.id,
        patient_id=patient_id,
        issuer="https://sandbox.example/fhir",
        launch_context="opaque-ehr-handle",
        care_team_id=None,
    )


def test_callback_redirects_with_one_time_handoff_only(client, smart_service) -> None:
    import_id = uuid4()
    smart_service.handle_callback.return_value = {"import_id": str(import_id), "ticket": "x" * 48}

    response = client.get(
        "/api/v1/smart/callback?state=" + "s" * 32 + "&code=authorization-code",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert "ticket=" + "x" * 48 in response.headers["location"]
    assert "authorization-code" not in response.headers["location"]


def test_callback_returns_a_safe_portal_error_for_provider_failure(client, smart_service) -> None:
    smart_service.handle_callback.side_effect = ValidationError(
        "SMART authorization failed: invalid_request"
    )

    response = client.get(
        "/api/v1/smart/callback?state=" + "s" * 32 + "&error=invalid_request",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("/smart-import?smart_error=authorization_failed")
    assert "invalid_request" not in response.headers["location"]


def test_callback_returns_to_the_portal_when_a_model_check_fails(client, smart_service) -> None:
    """F6: a Pydantic error used to reach the clinician as raw JSON on the API host."""
    from pydantic import BaseModel, Field
    from pydantic import ValidationError as PydanticValidationError

    class Limited(BaseModel):
        value: str = Field(max_length=3)

    with pytest.raises(PydanticValidationError) as caught:
        Limited(value="too long")
    smart_service.handle_callback.side_effect = caught.value

    response = client.get(
        "/api/v1/smart/callback?state=" + "s" * 32 + "&code=authorization-code",
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"].endswith("/smart-import?smart_error=authorization_failed")
    assert "too long" not in response.headers["location"]
    assert "characters" not in response.headers["location"]


def test_standalone_launch_may_omit_issuer_for_server_configuration(
    client, smart_service, clinician
) -> None:
    patient_id = uuid4()
    smart_service.start_launch.return_value = {
        "authorization_url": "https://sandbox.example/authorize?state=opaque",
        "expires_at": datetime.now(UTC) + timedelta(minutes=10),
    }

    response = client.post("/api/v1/smart/launch", json={"patient_id": str(patient_id)})

    assert response.status_code == 200
    smart_service.start_launch.assert_called_once_with(
        clinician_id=clinician.id,
        patient_id=patient_id,
        issuer=None,
        launch_context=None,
        care_team_id=None,
    )


def test_ehr_launch_context_without_issuer_is_rejected(client, smart_service, clinician) -> None:
    response = client.post(
        "/api/v1/smart/launch",
        json={"patient_id": str(uuid4()), "launch_context": "opaque-ehr-handle"},
    )

    assert response.status_code == 422
    smart_service.start_launch.assert_not_called()


def test_callback_surfaces_sanitized_provider_error_detail(client, smart_service) -> None:
    detail = "invalid_request: Invalid launch options: SyntaxError: Unexpected end of JSON input"
    smart_service.handle_callback.side_effect = SmartProviderAuthorizationError(detail)

    response = client.get(
        "/api/v1/smart/callback",
        params={
            "state": "s" * 32,
            "error": "invalid_request",
            "error_description": "Invalid launch options: SyntaxError: Unexpected end of JSON input",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    location = urlparse(response.headers["location"])
    assert location.path == "/smart-import"
    assert parse_qs(location.query) == {
        "smart_error": ["authorization_failed"],
        "smart_error_detail": [detail],
    }
    smart_service.handle_callback.assert_called_once_with(
        state="s" * 32,
        code=None,
        error="invalid_request",
        error_description="Invalid launch options: SyntaxError: Unexpected end of JSON input",
    )


def test_fact_fhir_audit_requires_assignment_and_returns_generated_resources(
    client, smart_service, fhir_audit_export_service, clinician
) -> None:
    patient_id = uuid4()
    fact_id = uuid4()
    fhir_audit_export_service.export_for_fact.return_value = {
        "provenance": {"resourceType": "Provenance"},
        "audit_events": [{"resourceType": "AuditEvent"}],
    }

    response = client.get(f"/api/v1/smart/patients/{patient_id}/facts/{fact_id}/fhir-audit")

    assert response.status_code == 200
    assert response.json()["provenance"]["resourceType"] == "Provenance"
    smart_service.ensure_assignment.assert_called_once_with(
        clinician_id=clinician.id, patient_id=patient_id
    )
    fhir_audit_export_service.export_for_fact.assert_called_once_with(
        clinician_id=clinician.id, fact_id=fact_id, patient_id=patient_id
    )


def test_fact_review_and_source_routes_require_assignment_and_keep_raw_source_explicit(
    client, smart_service, fhir_import_review_service, clinician
) -> None:
    patient_id = uuid4()
    fact_id = uuid4()
    fhir_import_review_service.list_facts.return_value = {
        "patient_id": str(patient_id),
        "review_state": "pending_review",
        "facts": [
            {
                "id": str(fact_id),
                "patient_id": str(patient_id),
                "fact_type": "medication",
                "subject_type": "medication",
                "value": {"name": "Metformin"},
                "confidence_band": "unknown",
                "review_state": "pending_review",
                "created_at": "2026-08-28T00:00:00Z",
                "updated_at": "2026-08-28T00:00:00Z",
                "source": {
                    "issuer": "https://sandbox.example/fhir",
                    "resource_type": "MedicationRequest",
                    "mapping_warnings": [],
                    "validation_errors": [],
                },
            }
        ],
        "total_count": 1,
        "state_counts": {"pending_review": 1},
        "fact_type_counts": {"medication": 1},
        "offset": 0,
        "limit": 25,
    }
    fhir_import_review_service.get_source.return_value = {
        "issuer": "https://sandbox.example/fhir",
        "resource_type": "MedicationRequest",
        "mapping_warnings": [],
        "validation_errors": [],
        "raw_resource": {"resourceType": "MedicationRequest", "id": "med-1"},
    }

    review_response = client.get(f"/api/v1/smart/patients/{patient_id}/facts")

    assert review_response.status_code == 200
    assert "raw_resource" not in review_response.json()["facts"][0]["source"]
    fhir_import_review_service.list_facts.assert_called_once()
    smart_service.ensure_assignment.assert_called_once_with(
        clinician_id=clinician.id, patient_id=patient_id
    )

    source_response = client.get(f"/api/v1/smart/patients/{patient_id}/facts/{fact_id}/source")

    assert source_response.status_code == 200
    assert source_response.json()["raw_resource"]["id"] == "med-1"
    fhir_import_review_service.get_source.assert_called_once_with(
        clinician_id=clinician.id, fact_id=fact_id, patient_id=patient_id
    )
