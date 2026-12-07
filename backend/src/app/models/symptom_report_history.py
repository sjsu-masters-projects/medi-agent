"""Read models for the confirmed-symptom history (PAT-002-C). Only confirmed reports exist here."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

ReportStatus = Literal["reported", "not_sent", "shared", "reviewed"]
EventKind = Literal[
    "reported", "shared_with_care_team", "not_sent_no_care_team", "flagged_urgent", "reviewed"
]
Handoff = Literal["sent", "not_sent", "unrecorded"]


class ReportEvent(BaseModel):
    """One thing that actually happened to the report, read from a recorded row."""

    kind: EventKind
    at: datetime
    actor_name: str | None = None
    team_label: str | None = None


AnswerProvenance = Literal[
    "patient_typed",
    "patient_spoken",
    "patient_selected",
    "patient_message_confirmed",
    "record_confirmed",
]


class ReportAnswer(BaseModel):
    """An answer exactly as the patient confirmed it, in the language they used."""

    question_id: str
    label: str
    state: Literal["answered", "unknown", "declined"]
    display: str
    wording: str | None = None
    captured_at: datetime | None = None
    provenance: AnswerProvenance | None = None
    patient_added: bool = False


class SymptomReportListItem(BaseModel):
    id: UUID
    symptom: str
    severity: int | None = None
    onset: str | None = None
    duration: str | None = None
    confirmed_at: datetime
    locale: Literal["en-US", "es-MX"]
    status: ReportStatus
    handoff: Handoff
    events: list[ReportEvent]


class SymptomReportList(BaseModel):
    items: list[SymptomReportListItem]
    has_more: bool = False
    timezone: str = "UTC"


class SymptomReportDetail(SymptomReportListItem):
    body_area: str | None = None
    timezone: str | None = None
    answers: list[ReportAnswer] = Field(default_factory=list)
    summary: str | None = None


class ReportProvenance(BaseModel):
    report_id: UUID
    intake_id: UUID | None = None
    source_message_id: UUID | None = None
    session_id: str | None = None
    schema_version: str | None = None
    library_version: str | None = None
    submitted_status: str | None = None
    confirmed_at: datetime
    confirmed_by: UUID | None = None
    language: Literal["en-US", "es-MX"]
    timezone: str | None = None
    consent_recorded: bool


class TeamReview(BaseModel):
    """One care team's review. Each team owns its own follow-up."""

    care_team_id: UUID
    team_label: str | None = None
    reviewed_by_name: str | None = None
    reviewed_at: datetime
    mine: bool = False


class ReportTriage(BaseModel):
    """What the deterministic gate recorded, never a clinical triage conclusion."""

    safety_rule_version: str | None = None
    safety_result: str | None = None
    escalation_urgency: Literal["urgent", "emergency"] | None = None
    escalation_delivery: str | None = None
    escalation_at: datetime | None = None


class ClinicianSymptomReport(SymptomReportDetail):
    patient_id: UUID
    flagged_for_adr: bool = False
    related_medication_name: str | None = None
    provenance: ReportProvenance
    triage: ReportTriage
    your_care_team_ids: list[UUID] = Field(default_factory=list)
    reviews: list[TeamReview] = Field(default_factory=list)
    reviewed_by_your_team: bool = False
    acting_care_team_id: UUID | None = None
    already_reviewed: bool | None = None


class SymptomReportReview(BaseModel):
    """Which of the caller's own care teams is reviewing; optional with a single link."""

    model_config = ConfigDict(extra="forbid")
    care_team_id: UUID | None = None


class ReportTextTranslation(BaseModel):
    """An English reading aid for one piece of a report's Spanish; the original is the record."""

    key: str  # "symptom", "summary" or a question id
    status: Literal["translated", "unavailable"]
    translation: str | None = None
    model_id: str | None = None


class SymptomReportTranslations(BaseModel):
    """LOC-003: English beside a Spanish report. Empty for an English report."""

    report_id: UUID
    target_locale: Literal["en-US"] = "en-US"
    items: list[ReportTextTranslation] = Field(default_factory=list)
