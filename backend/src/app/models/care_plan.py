"""Contracts for the clinician-approved care-plan lifecycle."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.feed import TodayFeedResponse


class CarePlanStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"
    GENERATION_FAILED = "generation_failed"


class CarePlanCategory(StrEnum):
    MEDICATION = "medication"
    MOVEMENT = "movement"
    NUTRITION = "nutrition"
    HYDRATION = "hydration"
    MONITORING = "monitoring"
    FOLLOW_UP = "follow_up"
    OTHER = "other"


class ScheduleKind(StrEnum):
    """How an item is followed; stored as ``schedule.kind`` on the care-plan item.

    routine: scheduled daily tasks and reminders (the default when absent).
    as_needed: taken or done only when needed (PRN); never counted as missed.
    ongoing: a standing instruction such as "avoid ibuprofen"; nothing to check off.
    """

    ROUTINE = "routine"
    AS_NEEDED = "as_needed"
    ONGOING = "ongoing"


def schedule_kind(schedule: dict[str, Any] | None) -> ScheduleKind:
    """The stored kind of a care-plan item's schedule; routine when absent or unknown."""
    value = (schedule or {}).get("kind")
    try:
        return ScheduleKind(str(value)) if value else ScheduleKind.ROUTINE
    except ValueError:
        return ScheduleKind.ROUTINE


class CarePlanDraftSelection(BaseModel):
    """A model-selected category for one already-grounded source fact.

    The model may classify a supplied fact, but it cannot author patient-facing
    content. The service copies wording only from the evidence-backed fact.
    """

    source_fact_id: UUID
    category: CarePlanCategory
    # Optional so older or partial responses still validate; absent means routine.
    schedule_kind: ScheduleKind = ScheduleKind.ROUTINE


class CarePlanDraftProposal(BaseModel):
    items: list[CarePlanDraftSelection] = Field(min_length=1, max_length=100)


PatientLocale = Literal["en-US", "es-MX"]
PATIENT_LOCALES: tuple[PatientLocale, ...] = ("en-US", "es-MX")


class CarePlanWording(BaseModel):
    """Patient-facing wording in one locale; both locales are reviewed together."""

    title: str = Field(max_length=300)
    instructions: str = Field(max_length=2000)
    frequency: str = Field(max_length=200)


class CarePlanItemUpdate(BaseModel):
    id: UUID
    title: str = Field(min_length=1, max_length=300)
    # Incomplete evidence remains editable/removable in drafts. Publication,
    # not review submission, owns the complete-instruction requirement.
    instructions: str = Field(max_length=2000)
    frequency: str = Field(max_length=200)
    schedule: dict[str, Any] = Field(default_factory=dict)
    medication: dict[str, Any] = Field(default_factory=dict)
    is_removed: bool = False
    clinician_confirmed: bool = False
    # Both languages as reviewed. Title, instructions and frequency above remain the
    # source-language copy that reconciliation and continuity compare.
    wording: dict[PatientLocale, CarePlanWording] = Field(default_factory=dict)
    wording_verified: bool = False
    # Needed only when an item has no recorded source language yet (translation failed
    # and the clinician writes the other language); ignored once one is recorded.
    source_locale: PatientLocale | None = None

    @field_validator("schedule")
    @classmethod
    def _known_schedule_kind(cls, schedule: dict[str, Any]) -> dict[str, Any]:
        if "kind" in schedule and schedule["kind"] not in {kind.value for kind in ScheduleKind}:
            raise ValueError("schedule.kind must be routine, as_needed or ongoing")
        return schedule


class CarePlanTranslationRequest(BaseModel):
    """Redraft the other language from the wording the clinician kept in this one."""

    from_locale: PatientLocale


class CarePlanDraftUpdate(BaseModel):
    items: list[CarePlanItemUpdate] = Field(min_length=1, max_length=100)


class CarePlanApprovalRequest(BaseModel):
    note: str = Field(min_length=1, max_length=5000)
    # One key per publish attempt: a retry with the same key, draft and exclusions returns
    # the same result and publishes once. Omitted, the call is safe but not retry-idempotent.
    idempotency_key: UUID | None = None
    # "Publish without this item": these items stay pending in the next draft.
    excluded_item_ids: list[UUID] = Field(default_factory=list, max_length=100)


class CrossPlanResolutionRequest(BaseModel):
    """Keep both (a current written reason) or ask the other care team (the question)."""

    resolution: Literal["keep_both", "ask_other_team"]
    reason: str = Field(min_length=1, max_length=2000)


class ReviewItemReplyRequest(BaseModel):
    note: str | None = Field(default=None, max_length=2000)


class ResolveConflictReplyRequest(BaseModel):
    """Accept the other team's answer, or keep both instructions with a written reason."""

    action: Literal["accept", "keep_both"]
    reason: str | None = Field(default=None, max_length=2000)


class AdoptPlanRequest(BaseModel):
    care_team_id: UUID
    note: str = Field(min_length=1, max_length=2000)


class RetireItemsRequest(BaseModel):
    care_team_id: UUID
    item_ids: list[UUID] = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=2000)


class CareTeamPlanScopeRead(BaseModel):
    """Only the acting clinician's active exact links, not another team's plan detail."""

    care_team_id: UUID
    patient_id: UUID
    clinician_id: UUID
    clinic_id: UUID
    clinic_name: str | None = None
    specialty: str | None = None


class CarePlanTodayPreviewRead(BaseModel):
    """Current-record snapshot, not a reservation or publication result."""

    plan_id: UUID
    version_number: int = Field(ge=1)
    generated_at: datetime
    feed: TodayFeedResponse


class CarePlanItemRead(BaseModel):
    id: UUID
    source_fact_id: UUID | None = None
    category: CarePlanCategory
    title: str
    instructions: str
    frequency: str
    schedule: dict[str, Any] = Field(default_factory=dict)
    medication: dict[str, Any] = Field(default_factory=dict)
    confidence_score: float | None = None
    uncertainty: list[str] = Field(default_factory=list)
    conflict: dict[str, Any] = Field(default_factory=dict)
    blocker_reason: str | None = None
    reviewed_locale: str | None = None
    source_locale: PatientLocale | None = None
    # DV-004: language of the source evidence (the fact/document), not the authored wording.
    # Drives the "Source" label and the "Translated from Spanish" marker in the clinician UI.
    source_evidence_locale: PatientLocale | None = None
    wording: dict[str, CarePlanWording] = Field(default_factory=dict)
    wording_origin: dict[str, str] = Field(default_factory=dict)
    wording_verified: bool = False
    # LOC-003 item 5: the model that drafted the second language, so the clinician can see
    # that machine wording is machine wording and read its caveat.
    translation_model_id: str | None = None
    is_removed: bool = False
    projection_type: str | None = None
    projection_id: UUID | None = None
    source: dict[str, Any] | None = None


class CarePlanVersionRead(BaseModel):
    id: UUID
    patient_id: UUID
    version_number: int
    status: CarePlanStatus
    source_watermark: datetime
    generated_at: datetime | None = None
    generation_error_code: str | None = None
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    items: list[CarePlanItemRead] = Field(default_factory=list)


class CarePlanGenerationRead(BaseModel):
    id: UUID
    patient_id: UUID
    source_watermark: datetime
    status: str
    attempts: int
    requested_at: datetime
    next_attempt_at: datetime | None = None
    completed_at: datetime | None = None
    failure_code: str | None = None
    plan_version_id: UUID | None = None


class PatientCarePlanRead(BaseModel):
    id: UUID
    version_number: int
    approved_at: datetime
    items: list[CarePlanItemRead]


class BarrierCode(StrEnum):
    SIDE_EFFECTS = "side_effects"
    COST = "cost"
    ACCESS = "access"
    SCHEDULE = "schedule"
    CONFUSION = "confusion"
    OTHER = "other"


class CarePlanAdherenceCreate(BaseModel):
    target_type: str = Field(pattern="^(medication|obligation)$")
    target_id: UUID
    scheduled_time: datetime | None = None
    barrier_code: BarrierCode | None = None
    note: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def other_requires_note(self) -> CarePlanAdherenceCreate:
        if self.barrier_code is BarrierCode.OTHER and not (self.note or "").strip():
            raise ValueError("A note is required when the barrier is other")
        return self


# ── LOC-003: Back-translation for clinician verification ──────────────────


class BackTranslationGuards(BaseModel):
    """Automated safety checks on the back-translated text."""

    numbers_match: bool
    medication_names_match: bool


class BackTranslationWording(BaseModel):
    """English back-translation of the Spanish wording."""

    title: str
    instructions: str
    frequency: str


class BackTranslationResponse(BaseModel):
    """What the clinician sees beside the Spanish card."""

    back_translation: BackTranslationWording
    guards: BackTranslationGuards


class TakeRecordRequest(BaseModel):
    care_team_id: UUID
