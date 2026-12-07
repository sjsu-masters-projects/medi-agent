"""Appointment schemas."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, field_validator, model_validator

from app.models.care_conversation import ConfirmedTranslation
from app.models.clinic_membership import ClinicTag
from app.models.enums import AppointmentResponseAction, AppointmentStatus, AppointmentType


class AppointmentCreate(BaseModel):
    care_team_id: UUID
    scheduled_at: AwareDatetime
    duration_minutes: int = Field(default=30, ge=5, le=480)
    appointment_type: AppointmentType = AppointmentType.FOLLOW_UP
    location: str | None = Field(default=None, examples=["Room 302", "Telehealth"])
    reason: str | None = None
    notes: str | None = None


class AppointmentProposal(BaseModel):
    care_team_id: UUID
    slots: list[AwareDatetime] = Field(min_length=2, max_length=4)
    duration_minutes: int = Field(default=30, ge=5, le=480)
    appointment_type: AppointmentType = AppointmentType.FOLLOW_UP
    location: str | None = None
    reason: str | None = None
    # The patient-language wording of ``reason`` the clinician previewed and confirmed.
    confirmed_reason_translation: ConfirmedTranslation | None = None

    @field_validator("slots")
    @classmethod
    def validate_slots(cls, slots: list[datetime]) -> list[datetime]:
        if len(set(slots)) != len(slots):
            raise ValueError("Offer distinct appointment times")
        return sorted(slots)


class AppointmentOfferPreview(BaseModel):
    """Ask what the patient will read for an offer note, before the offer is sent."""

    care_team_id: UUID
    reason: str = Field(min_length=1, max_length=1000)


class AppointmentUpdate(BaseModel):
    scheduled_at: AwareDatetime | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=480)
    appointment_type: AppointmentType | None = None
    location: str | None = None
    reason: str | None = None
    notes: str | None = None
    status: AppointmentStatus | None = None


CancelReasonCode = Literal[
    "clinician_unavailable", "clinic_closed", "patient_request", "scheduling_error", "other"
]


class AppointmentCancel(BaseModel):
    """A clinician cancels a booked visit: a reason from the list, plus text for "other"."""

    reason_code: CancelReasonCode
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def other_needs_text(self) -> "AppointmentCancel":
        self.reason = (self.reason or "").strip() or None
        if self.reason_code == "other" and not self.reason:
            raise ValueError("Say why the visit is cancelled")
        return self


class AppointmentResponse(BaseModel):
    action: AppointmentResponseAction
    note: str | None = Field(default=None, max_length=1000)


class AppointmentCalendarExport(BaseModel):
    filename: str
    content: str


class AppointmentRead(ClinicTag):
    id: UUID
    patient_id: UUID
    care_team_id: UUID
    clinician_name: str | None = None  # denormalized
    scheduled_at: datetime
    duration_minutes: int = 30
    appointment_type: AppointmentType
    location: str | None = None
    reason: str | None = None
    # Patient reads only: the confirmed wording of ``reason`` in their language, if there is one.
    reason_translation: str | None = None
    reason_translation_locale: str | None = None
    reason_translation_model_id: str | None = None
    reason_locale: str | None = None
    notes: str | None = None
    status: AppointmentStatus = AppointmentStatus.SCHEDULED
    patient_note: str | None = None
    proposal_group_id: UUID | None = None
    proposal_expires_at: datetime | None = None
    source_document_id: UUID | None = None  # parsed from "return in 2 weeks"
    # Set when the visit was cancelled; a patient's own cancel leaves cancelled_by empty.
    cancelled_by: Literal["patient", "clinician"] | None = None
    cancel_reason_code: CancelReasonCode | None = None
    cancel_reason: str | None = None
    cancelled_at: datetime | None = None
    created_at: str


class ScheduleVisit(AppointmentRead):
    """A visit on the clinician's own schedule, with the patient's name."""

    patient_name: str | None = None
    # Times are shown in the patient's timezone (the one the offer was made in).
    patient_timezone: str | None = None


class ScheduleNeedsAction(ClinicTag):
    """One offer (or change request) that needs the clinician's attention."""

    kind: Literal["awaiting_reply", "change_request", "expired"]
    appointment_id: UUID  # the first slot of the offer; opens the offer in the visit panel
    proposal_group_id: UUID | None = None
    patient_id: UUID
    patient_name: str | None = None
    slot_count: int
    first_slot_at: datetime
    expires_at: datetime | None = None
    expiring_soon: bool = False


class ScheduleRead(BaseModel):
    """The caller's own schedule in a date range, plus what needs action (UX-006)."""

    visits: list[ScheduleVisit]
    needs_action: list[ScheduleNeedsAction]
    next_visit: ScheduleVisit | None = None


class BusyInterval(ClinicTag):
    """One booked interval of the caller's own: the time and the clinic, never a patient."""

    starts_at: datetime
    ends_at: datetime
