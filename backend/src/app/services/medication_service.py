"""Medication service — CRUD for patient medications.

Medications can be created by:
    - AI ingestion agent (from parsed documents)
    - Clinicians (manual entry)
    - Patients (self-reported)

All operations are scoped to a patient_id.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from supabase import Client

logger = logging.getLogger(__name__)


class MedicationService:
    """Patient-scoped medication operations."""

    def __init__(self, db: Client) -> None:
        self.db = db

    async def list_medications(self, patient_id: UUID, active_only: bool = True) -> Any:
        """List medications for a patient, optionally filtered to active only."""
        query = (
            self.db.table("medications")
            .select("*")
            .eq("patient_id", str(patient_id))
            .order("created_at", desc=True)
        )
        if active_only:
            query = query.eq("is_active", True)
        result = query.execute()
        return result.data or []
