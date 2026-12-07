"""FHIR R4-compatible validation, persistence, and candidate-fact mapping."""

from __future__ import annotations

import hashlib
import html
import json
import re
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import UUID

from fhir.resources.R4B.allergyintolerance import AllergyIntolerance
from fhir.resources.R4B.bundle import Bundle
from fhir.resources.R4B.careplan import CarePlan
from fhir.resources.R4B.condition import Condition
from fhir.resources.R4B.diagnosticreport import DiagnosticReport
from fhir.resources.R4B.documentreference import DocumentReference
from fhir.resources.R4B.encounter import Encounter
from fhir.resources.R4B.medicationrequest import MedicationRequest
from fhir.resources.R4B.medicationstatement import MedicationStatement
from fhir.resources.R4B.observation import Observation
from fhir.resources.R4B.patient import Patient
from fhir.resources.R4B.procedure import Procedure
from supabase import Client

from app.core.exceptions import ValidationError
from app.models.clinical_fact import (
    ClinicalFactCreate,
    ConfidenceBand,
    EvidenceCitationCreate,
    SourceArtifactType,
    SourceProvenanceCreate,
)
from app.services.clinical_fact_service import ClinicalFactService
from app.services.fhir_identifiers import source_identifiers
from app.services.fhir_import_limits import MAX_BUNDLE_DEPTH, MAX_IMPORT_BYTES, MAX_IMPORT_RESOURCES

# ``clinical_source_provenance.source_system`` holds at most this many characters (model and
# database CHECK agree). The full issuer stays in the import envelope.
SOURCE_SYSTEM_MAX_LENGTH = 100


def source_system_label(issuer: str) -> str:
    """A stable label for an issuer that fits ``source_system``.

    A short issuer is kept as it is. A longer one (the public SMART sandbox's standalone issuer
    carries a launch code and is 114 characters) is reduced to its origin, ``scheme://host``,
    which stays a valid system URL and names the same source for every launch. The complete
    issuer remains in the stored envelope and in ``external_source_key``.
    """
    system = issuer.strip().rstrip("/")
    if len(system) <= SOURCE_SYSTEM_MAX_LENGTH:
        return system
    parts = urlsplit(system)
    origin = f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else system
    return origin[:SOURCE_SYSTEM_MAX_LENGTH]


SUPPORTED_RESOURCE_TYPES = frozenset(
    {
        "Patient",
        "Encounter",
        "Condition",
        "AllergyIntolerance",
        "MedicationRequest",
        "MedicationStatement",
        "Observation",
        "DiagnosticReport",
        "Procedure",
        "CarePlan",
        "DocumentReference",
        "Bundle",
    }
)

_FHIR_MODELS: dict[str, Any] = {
    "Patient": Patient,
    "Encounter": Encounter,
    "Condition": Condition,
    "AllergyIntolerance": AllergyIntolerance,
    "MedicationRequest": MedicationRequest,
    "MedicationStatement": MedicationStatement,
    "Observation": Observation,
    "DiagnosticReport": DiagnosticReport,
    "Procedure": Procedure,
    "CarePlan": CarePlan,
    "DocumentReference": DocumentReference,
    "Bundle": Bundle,
}


class FhirImportService:
    """Store raw resources and create only pending, provenance-backed facts."""

    def __init__(self, db: Client) -> None:
        self.db = db
        self.facts = ClinicalFactService(db)

    def import_resources(
        self,
        *,
        import_id: UUID,
        patient_id: UUID,
        actor_id: UUID,
        issuer: str,
        resources: list[dict[str, Any]],
        care_team_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Validate and persist resources; unsupported types stay visible as warnings.

        ``care_team_id`` is the importing clinician's link; the candidates' provenance carries
        it so facts from this import stay with that team.
        """
        warnings: list[str] = []
        persisted_count = 0
        candidate_count = 0
        duplicate_count = 0
        for resource in self.expand_bundles(resources):
            resource_type = str(resource.get("resourceType", ""))
            validation_errors = self.validate_resource(resource)
            if validation_errors:
                warnings.append(
                    f"{resource_type or 'Unknown'} resource was not mapped: validation failed."
                )

            mapping_warnings: list[str] = []
            if resource_type not in SUPPORTED_RESOURCE_TYPES:
                mapping_warnings.append(
                    f"Unsupported FHIR resource type: {resource_type or 'missing'}."
                )
                warnings.extend(mapping_warnings)

            stored, is_new = self._store_resource(
                import_id=import_id,
                issuer=issuer,
                resource=resource,
                validation_errors=validation_errors,
                mapping_warnings=mapping_warnings,
            )
            if not is_new:
                duplicate_count += 1
                continue
            persisted_count += 1
            if validation_errors or mapping_warnings:
                continue
            for candidate in self._map_candidates(
                patient_id=patient_id,
                issuer=issuer,
                stored_resource=stored,
                resource=resource,
                care_team_id=care_team_id,
            ):
                self.facts.create_candidate(candidate, actor_id=actor_id)
                candidate_count += 1

        if resources and persisted_count == 0 and duplicate_count:
            warnings.append(
                "No new source resources were imported because this sandbox record was already imported."
            )

        return {
            "resources_persisted": persisted_count,
            "candidate_facts_created": candidate_count,
            "warnings": sorted(set(warnings)),
        }

    @staticmethod
    def expand_bundles(resources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Bound the complete expansion before any source/candidate is persisted."""
        try:
            encoded = json.dumps(resources, allow_nan=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            raise ValidationError(
                "FHIR import must contain finite, acyclic JSON resources"
            ) from None
        if len(encoded) > MAX_IMPORT_BYTES:
            raise ValidationError("FHIR import byte limit exceeded")
        flattened: list[dict[str, Any]] = []
        pending = [(resource, 0) for resource in reversed(resources)]
        while pending:
            resource, depth = pending.pop()
            if not isinstance(resource, dict):
                raise ValidationError("FHIR import entries must be JSON objects")
            if depth > MAX_BUNDLE_DEPTH:
                raise ValidationError("FHIR Bundle nesting limit exceeded")
            flattened.append(resource)
            if len(flattened) > MAX_IMPORT_RESOURCES:
                raise ValidationError("FHIR import resource limit exceeded")
            if resource.get("resourceType") != "Bundle":
                continue
            entries = resource.get("entry", [])
            if not isinstance(entries, list):
                raise ValidationError("FHIR Bundle entries must be an array")
            for entry in reversed(entries):
                nested = entry.get("resource") if isinstance(entry, dict) else None
                if not isinstance(nested, dict):
                    raise ValidationError("FHIR Bundle entries must contain resource objects")
                pending.append((nested, depth + 1))
        return flattened

    @staticmethod
    def validate_resource(resource: dict[str, Any]) -> list[str]:
        """Validate supported JSON with the maintained R4B model boundary."""
        resource_type = resource.get("resourceType")
        if not isinstance(resource_type, str) or not resource_type:
            return ["resourceType is required"]
        model = _FHIR_MODELS.get(resource_type)
        if model is None:
            return []
        try:
            model.model_validate(resource)
        except Exception as exc:
            return [str(exc)]
        return []

    def _store_resource(
        self,
        *,
        import_id: UUID,
        issuer: str,
        resource: dict[str, Any],
        validation_errors: list[str],
        mapping_warnings: list[str],
    ) -> tuple[dict[str, Any], bool]:
        resource_type = str(resource.get("resourceType", "Unknown"))
        external_id = str(resource.get("id")) if resource.get("id") else None
        version_id = self._nested_string(resource, "meta", "versionId")
        content_hash = hashlib.sha256(
            json.dumps(resource, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        dedupe_key = f"{issuer.rstrip('/')}/{resource_type}/{external_id or content_hash}/{version_id or content_hash}"
        existing = (
            self.db.table("fhir_import_resources")
            .select("*")
            .eq("dedupe_key", dedupe_key)
            .execute()
        )
        rows = cast(list[dict[str, Any]], existing.data or [])
        if rows:
            return rows[0], False
        result = (
            self.db.table("fhir_import_resources")
            .insert(
                {
                    "import_id": str(import_id),
                    "issuer": issuer.rstrip("/"),
                    "resource_type": resource_type,
                    "external_resource_id": external_id,
                    "version_id": version_id,
                    "dedupe_key": dedupe_key,
                    "content_hash": content_hash,
                    "raw_resource": resource,
                    "validation_errors": validation_errors,
                    "mapping_warnings": mapping_warnings,
                }
            )
            .execute()
        )
        rows = cast(list[dict[str, Any]], result.data or [])
        if not rows:
            raise ValidationError("Could not persist FHIR resource")
        return rows[0], True

    def _map_candidates(
        self,
        *,
        patient_id: UUID,
        issuer: str,
        stored_resource: dict[str, Any],
        resource: dict[str, Any],
        care_team_id: UUID | None = None,
    ) -> list[ClinicalFactCreate]:
        mapped = self._map_resource(resource)
        if mapped is None:
            return []
        resource_id = str(stored_resource["id"])
        resource_type = str(resource["resourceType"])
        external_id = stored_resource.get("external_resource_id")
        version_id = stored_resource.get("version_id") or stored_resource.get("content_hash")
        return [
            ClinicalFactCreate(
                patient_id=patient_id,
                fact_type=mapped["fact_type"],
                subject_type=resource_type,
                value=mapped["value"],
                # Direct FHIR transport preserves the source faithfully, but it
                # does not establish clinical certainty or approval locally.
                confidence_band=ConfidenceBand.UNKNOWN,
                uncertainty=["Imported data requires clinician review before clinical use."],
                external_source_key=(
                    f"{issuer.rstrip('/')}/{resource_type}/{external_id}" if external_id else None
                ),
                external_source_version=str(version_id) if version_id else None,
                provenance=SourceProvenanceCreate(
                    artifact_type=SourceArtifactType.FHIR_RESOURCE,
                    source_system=source_system_label(issuer),
                    source_reference=f"fhir_import_resources/{resource_id}",
                    document_location={
                        "resource_type": resource_type,
                        "resource_id": resource.get("id"),
                        # Source metadata, not clinician-editable clinical fields.
                        **source_identifiers(resource),
                    },
                    extractor_version="fhir-r4-import/2",
                    care_team_id=care_team_id,
                ),
                citations=[
                    EvidenceCitationCreate(
                        excerpt=self._citation_excerpt(resource),
                        location={"resource_id": resource.get("id"), "json_path": "$"},
                    )
                ],
            )
        ]

    @staticmethod
    def _map_resource(resource: dict[str, Any]) -> dict[str, Any] | None:
        resource_type = resource.get("resourceType")
        code = FhirImportService._code_text(resource.get("code"))
        if resource_type == "Patient":
            name = (resource.get("name") or [{}])[0]
            return {
                "fact_type": "patient_demographics",
                "value": {
                    "name": FhirImportService._human_name(name),
                    "birthDate": resource.get("birthDate"),
                    "gender": resource.get("gender"),
                },
            }
        if resource_type == "Encounter":
            return {
                "fact_type": "encounter",
                "value": {
                    "class": FhirImportService._code_text(resource.get("class")),
                    "type": FhirImportService._code_texts(resource.get("type")),
                    "period": resource.get("period", {}),
                    "status": resource.get("status"),
                },
            }
        if resource_type == "Condition":
            return {
                "fact_type": "condition",
                "value": {
                    "name": code,
                    "icd10_code": FhirImportService._icd10_code(resource.get("code")),
                    "clinical_status": FhirImportService._code_text(resource.get("clinicalStatus")),
                    "verification_status": FhirImportService._code_text(
                        resource.get("verificationStatus")
                    ),
                    "onset": resource.get("onsetDateTime") or resource.get("onsetPeriod"),
                    "recorded": resource.get("recordedDate"),
                },
            }
        if resource_type == "AllergyIntolerance":
            return {
                "fact_type": "allergy",
                "value": {
                    "allergen": code,
                    "clinical_status": FhirImportService._code_text(resource.get("clinicalStatus")),
                    "criticality": resource.get("criticality"),
                    "reactions": FhirImportService._reaction_summaries(resource.get("reaction")),
                    "reaction": FhirImportService._first_reaction(resource.get("reaction")),
                    "severity": FhirImportService._reaction_severity(resource.get("reaction")),
                },
            }
        if resource_type in {"MedicationRequest", "MedicationStatement"}:
            medication = (
                resource.get("medicationCodeableConcept")
                or resource.get("medicationReference")
                or {}
            )
            return {
                "fact_type": "medication",
                "value": {
                    "name": FhirImportService._code_text(medication),
                    "rxcui": FhirImportService._rxcui(medication),
                    "status": resource.get("status"),
                    "intent": resource.get("intent"),
                    "dosage": FhirImportService._dosage_summary(
                        resource.get("dosageInstruction") or resource.get("dosage")
                    ),
                    "frequency": FhirImportService._dosage_frequency(
                        resource.get("dosageInstruction") or resource.get("dosage")
                    ),
                    "route": FhirImportService._dosage_route(
                        resource.get("dosageInstruction") or resource.get("dosage")
                    ),
                    "instructions": FhirImportService._dosage_instruction(
                        resource.get("dosageInstruction") or resource.get("dosage")
                    ),
                    "start_date": FhirImportService._fhir_date(
                        resource.get("authoredOn")
                        or resource.get("dateAsserted")
                        or resource.get("effectiveDateTime")
                        or FhirImportService._period_part(resource.get("effectivePeriod"), "start")
                    ),
                    "end_date": FhirImportService._fhir_date(
                        FhirImportService._period_part(resource.get("effectivePeriod"), "end")
                    ),
                    "is_active": FhirImportService._medication_active(resource.get("status")),
                    "authored": resource.get("authoredOn")
                    or resource.get("dateAsserted")
                    or resource.get("effectiveDateTime")
                    or resource.get("effectivePeriod"),
                },
            }
        if resource_type == "Observation":
            return {
                "fact_type": "observation",
                "value": {
                    "code": code,
                    "value": FhirImportService._observation_value(resource),
                    "effective": resource.get("effectiveDateTime")
                    or resource.get("effectivePeriod"),
                    "status": resource.get("status"),
                    "interpretation": FhirImportService._code_texts(resource.get("interpretation")),
                    "reference_range": FhirImportService._reference_range_summary(
                        resource.get("referenceRange")
                    ),
                },
            }
        if resource_type == "DiagnosticReport":
            return {
                "fact_type": "diagnostic_report",
                "value": {
                    "code": code,
                    "conclusion": resource.get("conclusion"),
                    "status": resource.get("status"),
                    "effective": resource.get("effectiveDateTime")
                    or resource.get("effectivePeriod"),
                    "issued": resource.get("issued"),
                    "result_count": len(resource.get("result", []))
                    if isinstance(resource.get("result"), list)
                    else None,
                },
            }
        if resource_type == "Procedure":
            return {
                "fact_type": "procedure",
                "value": {
                    "code": code,
                    "status": resource.get("status"),
                    "performed": resource.get("performedDateTime")
                    or resource.get("performedPeriod"),
                    "reason": FhirImportService._code_texts(resource.get("reasonCode")),
                    "body_site": FhirImportService._code_texts(resource.get("bodySite")),
                },
            }
        if resource_type == "CarePlan":
            return {
                "fact_type": "care_plan",
                "value": {
                    "title": resource.get("title")
                    or FhirImportService._code_text((resource.get("category") or [{}])[0]),
                    "description": resource.get("description")
                    or FhirImportService._narrative_text(resource.get("text")),
                    "status": resource.get("status"),
                    "intent": resource.get("intent"),
                    "period": resource.get("period"),
                    "category": FhirImportService._code_texts(resource.get("category")),
                    "activities": FhirImportService._care_plan_activities(resource.get("activity")),
                    "addresses": FhirImportService._references(resource.get("addresses")),
                },
            }
        if resource_type == "DocumentReference":
            return {
                "fact_type": "document_reference",
                "value": {
                    "type": FhirImportService._code_text(resource.get("type")),
                    "description": resource.get("description"),
                    "status": resource.get("status"),
                    "date": resource.get("date"),
                    "authors": FhirImportService._references(resource.get("author")),
                    "content_types": FhirImportService._document_content_types(
                        resource.get("content")
                    ),
                },
            }
        return None

    @staticmethod
    def _code_text(value: Any) -> str | None:
        if not isinstance(value, dict):
            return None
        text = value.get("text")
        if isinstance(text, str) and text.strip():
            return text
        display = value.get("display")
        if isinstance(display, str) and display.strip():
            return display
        code = value.get("code")
        if isinstance(code, str) and code.strip():
            return code
        coding = value.get("coding")
        if isinstance(coding, list) and coding and isinstance(coding[0], dict):
            return cast(str | None, coding[0].get("display") or coding[0].get("code"))
        return None

    @staticmethod
    def _icd10_code(value: Any) -> str | None:
        if not isinstance(value, dict):
            return None
        codings = value.get("coding")
        if not isinstance(codings, list):
            return None
        for coding in codings:
            if not isinstance(coding, dict):
                continue
            system = str(coding.get("system") or "").lower()
            code = coding.get("code")
            if isinstance(code, str) and code and "icd-10" in system:
                return code
        return None

    @staticmethod
    def _rxcui(value: Any) -> str | None:
        if not isinstance(value, dict):
            return None
        codings = value.get("coding")
        if not isinstance(codings, list):
            return None
        for coding in codings:
            if not isinstance(coding, dict):
                continue
            system = str(coding.get("system") or "").lower()
            code = coding.get("code")
            if isinstance(code, str) and code and ("rxnorm" in system or "rxcui" in system):
                return code
        return None

    @staticmethod
    def _period_part(value: Any, part: str) -> str | None:
        if not isinstance(value, dict):
            return None
        candidate = value.get(part)
        return candidate if isinstance(candidate, str) else None

    @staticmethod
    def _code_texts(value: Any) -> list[str]:
        """Return readable text for one or more CodeableConcept/Coding values."""
        values = value if isinstance(value, list) else [value]
        return [text for item in values if (text := FhirImportService._code_text(item))]

    @staticmethod
    def _human_name(value: Any) -> str | None:
        if not isinstance(value, dict):
            return None
        parts = [
            *value.get("prefix", []),
            *value.get("given", []),
            value.get("family"),
            *value.get("suffix", []),
        ]
        readable = [part.strip() for part in parts if isinstance(part, str) and part.strip()]
        if readable:
            return " ".join(readable)
        text = value.get("text")
        return text if isinstance(text, str) and text.strip() else None

    @staticmethod
    def _references(value: Any) -> list[str]:
        values = value if isinstance(value, list) else [value]
        result: list[str] = []
        for item in values:
            if not isinstance(item, dict):
                continue
            reference = item.get("display") or item.get("reference")
            if isinstance(reference, str) and reference:
                result.append(reference)
        return result

    @staticmethod
    def _reaction_summaries(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        summaries: list[str] = []
        for reaction in value:
            if not isinstance(reaction, dict):
                continue
            manifestations = FhirImportService._code_texts(reaction.get("manifestation"))
            severity = reaction.get("severity")
            label = ", ".join(manifestations) or "Reaction recorded"
            summaries.append(f"{label} ({severity})" if isinstance(severity, str) else label)
        return summaries

    @staticmethod
    def _first_reaction(value: Any) -> str | None:
        if not isinstance(value, list):
            return None
        for reaction in value:
            if not isinstance(reaction, dict):
                continue
            manifestations = FhirImportService._code_texts(reaction.get("manifestation"))
            if manifestations:
                return "; ".join(manifestations)
        return None

    @staticmethod
    def _reaction_severity(value: Any) -> str | None:
        if not isinstance(value, list):
            return None
        for reaction in value:
            if not isinstance(reaction, dict):
                continue
            severity = reaction.get("severity")
            if severity in {"mild", "moderate", "severe"}:
                return str(severity)
        return None

    @staticmethod
    def _dosage_summary(value: Any) -> list[str]:
        values = value if isinstance(value, list) else [value]
        summaries: list[str] = []
        for dosage in values:
            if not isinstance(dosage, dict):
                continue
            text = dosage.get("text")
            if isinstance(text, str) and text.strip():
                summaries.append(text.strip())
                continue
            timing = dosage.get("timing")
            dose_and_rate = dosage.get("doseAndRate")
            dose = None
            if (
                isinstance(dose_and_rate, list)
                and dose_and_rate
                and isinstance(dose_and_rate[0], dict)
            ):
                quantity = dose_and_rate[0].get("doseQuantity")
                if isinstance(quantity, dict):
                    dose = FhirImportService._quantity_text(quantity)
            frequency = None
            if isinstance(timing, dict) and isinstance(timing.get("code"), dict):
                frequency = FhirImportService._code_text(timing.get("code"))
            route = FhirImportService._code_text(dosage.get("route"))
            summary = " ".join(part for part in [dose, frequency, route] if part)
            if summary:
                summaries.append(summary)
        return summaries

    @staticmethod
    def _first_dosage(value: Any) -> dict[str, Any] | None:
        values = value if isinstance(value, list) else [value]
        return next((item for item in values if isinstance(item, dict)), None)

    @staticmethod
    def _dosage_frequency(value: Any) -> str | None:
        dosage = FhirImportService._first_dosage(value)
        if not dosage:
            return None
        timing = dosage.get("timing")
        if not isinstance(timing, dict):
            return None
        repeat = timing.get("repeat")
        if isinstance(repeat, dict) and isinstance(repeat.get("frequency"), int | float):
            period = repeat.get("period")
            unit = repeat.get("periodUnit")
            if period and unit:
                return f"{repeat['frequency']} per {period} {unit}"
            return str(repeat["frequency"])
        return FhirImportService._code_text(timing.get("code"))

    @staticmethod
    def _dosage_route(value: Any) -> str | None:
        dosage = FhirImportService._first_dosage(value)
        if not dosage:
            return None
        route = FhirImportService._code_text(dosage.get("route"))
        if not route:
            return None
        normalized = route.strip().lower()
        return (
            normalized
            if normalized in {"oral", "topical", "iv", "im", "subcutaneous", "inhaled", "other"}
            else "other"
        )

    @staticmethod
    def _dosage_instruction(value: Any) -> str | None:
        dosage = FhirImportService._first_dosage(value)
        if not dosage:
            return None
        text = dosage.get("patientInstruction") or dosage.get("text")
        return text.strip() if isinstance(text, str) and text.strip() else None

    @staticmethod
    def _fhir_date(value: Any) -> str | None:
        if not isinstance(value, str) or not re.match(r"^\d{4}-\d{2}-\d{2}", value):
            return None
        return value[:10]

    @staticmethod
    def _medication_active(value: Any) -> bool | None:
        if not isinstance(value, str):
            return None
        if value in {"active", "intended", "on-hold"}:
            return True
        if value in {"completed", "stopped", "cancelled", "entered-in-error"}:
            return False
        return None

    @staticmethod
    def _quantity_text(value: dict[str, Any]) -> str | None:
        number = value.get("value")
        unit = value.get("unit") or value.get("code")
        if number is None:
            return None
        return " ".join(str(part) for part in (number, unit) if part not in (None, ""))

    @staticmethod
    def _observation_value(resource: dict[str, Any]) -> Any:
        for key, value in resource.items():
            if key.startswith("value"):
                if key == "valueQuantity" and isinstance(value, dict):
                    return FhirImportService._quantity_text(value)
                if key == "valueCodeableConcept":
                    return FhirImportService._code_text(value)
                return value
        return None

    @staticmethod
    def _reference_range_summary(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        ranges: list[str] = []
        for reference_range in value:
            if not isinstance(reference_range, dict):
                continue
            low = reference_range.get("low")
            high = reference_range.get("high")
            text = reference_range.get("text")
            if isinstance(text, str) and text:
                ranges.append(text)
                continue
            parts = [
                FhirImportService._quantity_text(item)
                for item in (low, high)
                if isinstance(item, dict)
            ]
            readable_parts = [part for part in parts if part]
            if readable_parts:
                ranges.append(" to ".join(readable_parts))
        return ranges

    @staticmethod
    def _narrative_text(value: Any) -> str | None:
        if not isinstance(value, dict) or not isinstance(value.get("div"), str):
            return None
        text = re.sub(r"<[^>]+>", " ", value["div"])
        normalized = " ".join(html.unescape(text).split())
        return normalized or None

    @staticmethod
    def _care_plan_activities(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        activities: list[str] = []
        for activity in value:
            if not isinstance(activity, dict):
                continue
            detail = activity.get("detail")
            if not isinstance(detail, dict):
                continue
            label = FhirImportService._code_text(detail.get("code")) or detail.get("description")
            status = detail.get("status")
            if isinstance(label, str) and label:
                activities.append(f"{label} ({status})" if isinstance(status, str) else label)
        return activities

    @staticmethod
    def _document_content_types(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        content_types: list[str] = []
        for content in value:
            if not isinstance(content, dict):
                continue
            attachment = content.get("attachment")
            if isinstance(attachment, dict) and isinstance(attachment.get("contentType"), str):
                content_types.append(attachment["contentType"])
        return content_types

    @staticmethod
    def _citation_excerpt(resource: dict[str, Any]) -> str:
        return f"FHIR {resource.get('resourceType', 'resource')} {resource.get('id', '')}".strip()

    @staticmethod
    def _nested_string(data: dict[str, Any], *keys: str) -> str | None:
        value: Any = data
        for key in keys:
            if not isinstance(value, dict):
                return None
            value = value.get(key)
        return value if isinstance(value, str) else None
