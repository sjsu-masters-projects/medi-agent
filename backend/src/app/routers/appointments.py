"""Appointment routes."""

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from supabase import Client

from app.core.security import get_current_user
from app.db.connection import get_db
from app.models import (
    AppointmentCreate,
    AppointmentProposal,
    AppointmentRead,
    AppointmentResponse,
    AppointmentUpdate,
)
from app.models.appointment import (
    AppointmentCalendarExport,
    AppointmentCancel,
    AppointmentOfferPreview,
    BusyInterval,
    ScheduleRead,
)
from app.models.auth import CurrentUser
from app.models.care_conversation import ConversationPreviewResult
from app.services.appointment_calendar import CalendarLocale
from app.services.appointment_schedule_service import AppointmentScheduleService
from app.services.appointment_service import AppointmentService

router = APIRouter()


@router.get("/schedule", response_model=ScheduleRead)
async def my_schedule(
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    clinic_id: UUID | None = Query(default=None),
    include_cancelled: bool = Query(default=False),
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    """The caller's own visits in [from, to), what needs action, and the next visit."""
    return await AppointmentScheduleService(db).schedule(
        user_id=current_user.id,
        role=current_user.role,
        start=start,
        end=end,
        clinic_id=clinic_id,
        include_cancelled=include_cancelled,
    )


@router.get("/busy", response_model=list[BusyInterval])
async def my_busy_times(
    start: datetime = Query(alias="from"),
    end: datetime = Query(alias="to"),
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    """The caller's booked intervals in [from, to) at every clinic: no patient data."""
    return await AppointmentScheduleService(db).busy(
        user_id=current_user.id, role=current_user.role, start=start, end=end
    )


@router.get("/{appointment_id}/calendar", response_model=AppointmentCalendarExport)
async def export_appointment_calendar(
    appointment_id: UUID,
    response: Response,
    locale: CalendarLocale = "en-US",
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> AppointmentCalendarExport:
    response.headers["Cache-Control"] = "private, no-store"
    return await AppointmentService(db).export_calendar_for_user(
        user_id=current_user.id,
        role=current_user.role,
        appointment_id=appointment_id,
        locale=locale,
    )


@router.get("/", response_model=list[AppointmentRead])
async def list_appointments(
    clinic_id: UUID | None = Query(default=None),
    patient_id: UUID | None = Query(default=None),
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    return await AppointmentService(db).list_for_user(
        user_id=current_user.id,
        role=current_user.role,
        clinic_id=clinic_id,
        patient_id=patient_id,
    )


@router.post("/", response_model=AppointmentRead, status_code=201)
async def create_appointment(
    data: AppointmentCreate,
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    return await AppointmentService(db).create_for_user(
        user_id=current_user.id,
        role=current_user.role,
        data=data.model_dump(mode="json"),
    )


@router.post("/propose", response_model=list[AppointmentRead], status_code=201)
async def propose_appointments(
    data: AppointmentProposal,
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    return await AppointmentService(db).propose_for_user(
        user_id=current_user.id, role=current_user.role, data=data.model_dump(mode="json")
    )


@router.post("/propose/preview", response_model=ConversationPreviewResult)
async def preview_offer_note(
    data: AppointmentOfferPreview,
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    return await AppointmentService(db).preview_offer_note(
        user_id=current_user.id,
        role=current_user.role,
        care_team_id=data.care_team_id,
        reason=data.reason,
    )


@router.post("/{appointment_id}/respond", response_model=AppointmentRead)
async def respond_to_appointment(
    appointment_id: UUID,
    data: AppointmentResponse,
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    return await AppointmentService(db).respond_to_appointment(
        user_id=current_user.id,
        role=current_user.role,
        appointment_id=appointment_id,
        action=data.action,
        note=data.note,
    )


@router.post("/{appointment_id}/cancel", response_model=AppointmentRead)
async def cancel_appointment(
    appointment_id: UUID,
    data: AppointmentCancel,
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    """A clinician cancels a confirmed or scheduled visit, with a reason; the patient is told."""
    return await AppointmentService(db).manage_for_user(
        user_id=current_user.id,
        role=current_user.role,
        appointment_id=appointment_id,
        action="cancel",
        reason_code=data.reason_code,
        reason=data.reason,
    )


@router.post("/{appointment_id}/complete", response_model=AppointmentRead)
async def complete_appointment(
    appointment_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    return await AppointmentService(db).manage_for_user(
        user_id=current_user.id,
        role=current_user.role,
        appointment_id=appointment_id,
        action="complete",
    )


@router.post("/{appointment_id}/no-show", response_model=AppointmentRead)
async def mark_appointment_no_show(
    appointment_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    return await AppointmentService(db).manage_for_user(
        user_id=current_user.id,
        role=current_user.role,
        appointment_id=appointment_id,
        action="no_show",
    )


@router.put("/{appointment_id}", response_model=AppointmentRead)
async def update_appointment(
    appointment_id: UUID,
    data: AppointmentUpdate,
    current_user: CurrentUser = Depends(get_current_user),
    db: Client = Depends(get_db),
) -> Any:
    return await AppointmentService(db).update_for_user(
        user_id=current_user.id,
        role=current_user.role,
        appointment_id=appointment_id,
        data=data.model_dump(mode="json", exclude_unset=True),
    )
