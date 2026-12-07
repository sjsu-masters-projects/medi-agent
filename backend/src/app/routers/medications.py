"""Medication routes: a patient reads their medication list.

There is no write route. Medicines change only through clinician-approved care plans and
reviewed record imports, so a patient token cannot edit the approved list.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from supabase import Client

from app.core.security import get_current_user
from app.db.connection import get_db
from app.models.auth import CurrentUser
from app.models.medication import MedicationRead
from app.services.medication_service import MedicationService

router = APIRouter()


def _get_service(db: Client = Depends(get_db)) -> MedicationService:
    return MedicationService(db)


@router.get(
    "/",
    response_model=list[MedicationRead],
    summary="List my medications",
)
async def list_medications(
    active_only: bool = True,
    user: CurrentUser = Depends(get_current_user),
    service: MedicationService = Depends(_get_service),
) -> Any:
    return await service.list_medications(user.id, active_only)
