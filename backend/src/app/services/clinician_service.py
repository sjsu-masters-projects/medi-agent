"""Clinician service — profile, patient list, dashboard, patient deep dive.

Handles:
    - Get own clinician profile
    - List assigned patients (via care_teams junction)
    - Get full detail for a specific patient
    - Generate invite codes for patients to join
    - Dashboard risk aggregation (delegates to RiskScoreService)
    - Patient deep dive (all sub-resources for the deep dive view)
    - Clinician obligations for patients
    - Document annotations
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from postgrest.exceptions import APIError
from supabase import Client

from app.core import authorization_reasons as reasons
from app.core.exceptions import (
    AuthorizationError,
    ConflictError,
    ExternalServiceError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationError,
)
from app.db.repositories import CareTeamRepository, ClinicianRepository, ClinicRepository
from app.db.supabase_execute import execute_async
from app.intake.preview import testimony_only
from app.models.adr import (
    ADRClinicianAnswer,
    ADRClinicianAnswersRequest,
    ADRReviewDecisionRequest,
)
from app.models.clinic_membership import ClinicMembership
from app.models.dashboard import DashboardSortBy, DashboardSortOrder, RiskLevel
from app.models.enums import ADRStatus, MessageChannel, NotificationType
from app.pharmacovigilance import (
    PATIENT_ANSWERABLE_NARANJO_QUESTIONS,
    NaranjoQuestion,
    score_naranjo,
)
from app.safety.triage_copy import reviewed_english_for
from app.services.acting_care_team import acting_care_team
from app.services.care_plan_activity_scope import ActivityScope, plan_owner_by_target, visible_to
from app.services.care_team_access import CareTeamAccessService, ClinicianAccess, PatientAccess
from app.services.clinic_membership_service import ClinicMembershipService
from app.services.clinician_document_workflow_service import ClinicianDocumentWorkflowService
from app.services.notification_service import NotificationService
from app.services.patient_wording import patient_text
from app.services.reminder_schedule_service import ReminderScheduleService

# The clinician portal is English; patient-facing wording is shown in that language.
CLINICIAN_LOCALE = "en-US"
#: Shown instead of a model id for a fixed reply whose English wording is itself reviewed.
REVIEWED_COPY_MODEL_ID = "reviewed-fixed-copy"
#: ``message_translations.source_table`` for Nora transcript turns (migration 068).
_CHAT_SOURCE_TABLE = "chat_messages"


def _with_transcript_translation(result: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    """Fill a transcript translation result from a stored row. A failed guard is not shown."""
    guard_passed = bool(row.get("guard_passed", True))
    result["translation_guard_passed"] = guard_passed
    if guard_passed:
        result["translation"] = row.get("translated_text")
        result["translation_model_id"] = row.get("model_id")
    return result


# One read and save, then one repeat when a concurrent answer changed the assessment.
_ADR_ANSWER_ATTEMPTS = 2


def _already_recorded(assessment: dict[str, Any], item: ADRClinicianAnswer) -> bool:
    """True when this answer and its basis are already the clinician's latest on the case."""
    stored = cast(dict[str, str], assessment.get("naranjo_answers") or {})
    if stored.get(item.question.value) != item.answer.value:
        return False
    entries = cast(list[dict[str, Any]], assessment.get("evidence") or [])
    latest = next(
        (
            entry
            for entry in reversed(entries)
            if entry.get("source") == "clinician_entry"
            and entry.get("question") == item.question.value
        ),
        None,
    )
    # An answer that came from the patient or extraction still needs the clinician's own basis.
    return latest is not None and (latest.get("evidence") or None) == item.basis


def _adr_answer_error(code: str | None, assessment_id: UUID) -> Exception:
    """The service error for a refused clinician-answer save, from its SQLSTATE only."""
    if code in {"P0002", "42501"}:
        # Unknown, or taken up by another team: the same answer as an unknown id.
        return NotFoundError("ADR assessment", str(assessment_id))
    if code == "23514":
        return ValidationError("ADR assessment review has already been completed")
    if code == "22023":
        return ValidationError("These answers could not be accepted")
    if code == "PGRST202":
        # The database migration that adds the function has not been applied yet.
        return ServiceUnavailableError("Recording clinician answers is not available yet")
    return ExternalServiceError("Supabase", "Clinician answers could not be saved")


logger = logging.getLogger(__name__)


class ClinicianService:
    """Clinician-scoped operations. All methods require the clinician's user ID."""

    def __init__(self, db: Client) -> None:
        self.db = db
        self.clinic_repo = ClinicRepository(self)
        self.clinician_repo = ClinicianRepository(self)
        self.care_team_repo = CareTeamRepository(self)
        self.memberships = ClinicMembershipService(self)
        self.care_access = CareTeamAccessService(db)
        self.document_workflows = ClinicianDocumentWorkflowService(
            db=db,
            care_team_repo=self.care_team_repo,
            execute=self._execute,
        )

    # ── Profile ─────────────────────────────────────

    async def get_profile(self, clinician_id: UUID) -> Any:
        """Fetch the clinician's own profile."""
        result = await self._execute(
            self.db.table("clinicians").select("*").eq("id", str(clinician_id)).single()
        )
        if not result.data:
            raise NotFoundError("Clinician", str(clinician_id))
        return result.data

    async def update_profile(self, clinician_id: UUID, updates: dict[str, Any]) -> Any:
        """Partial update for the clinician's own profile."""
        clean = {key: value for key, value in updates.items() if value is not None}
        if not clean:
            return await self.get_profile(clinician_id)

        # A profile update never changes clinics: a clinic is added by clinic code or
        # invitation (CLN-003), and a free-text clinic name fed legacy peer matching.
        if "clinic_code" in clean or "clinic_name" in clean:
            raise ValidationError(
                "Clinics are not changed from the profile. Use Join a clinic with a clinic "
                "code, or accept an invitation.",
                code="CLINIC_CHANGE_NOT_SUPPORTED",
            )

        result = await self._execute(
            self.db.table("clinicians").update(clean).eq("id", str(clinician_id))
        )
        if not result.data:
            raise NotFoundError("Clinician", str(clinician_id))
        return result.data[0]

    # ── Patient List ────────────────────────────────────

    async def get_patients(self, clinician_id: UUID, clinic_id: UUID | None = None) -> Any:
        """List all patients assigned to this clinician via active care teams.

        Each patient carries the clinic of the clinician's link. ``clinic_id`` keeps one
        clinic's links; a clinic the clinician does not belong to gives an empty list.
        """
        scope = await self.memberships.link_scope(clinician_id, clinic_id)
        if not scope.links:
            return []
        result = await self._execute(
            self.db.table("care_teams")
            .select(
                "*, clinics(display_name),"
                " patients(id, email, first_name, last_name, date_of_birth, avatar_url)"
            )
            .eq("clinician_id", str(clinician_id))
            .eq("status", "active")
        )
        patients = []
        for row in cast(list[dict[str, Any]], result.data or []):
            patient = cast(dict[str, Any], row.pop("patients", {}) or {})
            if not patient or str(patient.get("id")) not in scope.links:
                continue
            # One entry per link (a patient shared by two of the caller's clinics has two, each
            # with its own care_team_id). With a clinic filter, a link at another clinic is not
            # in scope and must not be listed, or the list is longer than the roster.
            clinic = row.get("clinic_id")
            if clinic and (str(patient["id"]), str(clinic)) not in scope.pairs:
                continue
            patient["care_team_id"] = row["id"]
            patient["role"] = row.get("role", "")
            scope.annotate(patient, "id")
            if clinic:
                # The chip names the clinic of THIS link, not of the patient's first link.
                linked = row.get("clinics")
                patient["clinic_id"] = str(clinic)
                if isinstance(linked, dict):
                    patient["clinic_name"] = linked.get("display_name")
            patients.append(patient)
        return patients

    async def get_patient_detail(self, clinician_id: UUID, patient_id: UUID) -> Any:
        """Get full patient profile — only if clinician is assigned.

        Security: checks the care_teams junction table to ensure
        the clinician has an active relationship with this patient.
        """
        assignment_rows = await self.care_team_repo.find_active_assignment(
            str(clinician_id),
            str(patient_id),
        )
        if not assignment_rows:
            await self._raise_unassigned(clinician_id, patient_id)

        result = await self._execute(
            self.db.table("patients").select("*").eq("id", str(patient_id)).single()
        )
        if not result.data:
            raise NotFoundError("Patient", str(patient_id))
        return result.data

    async def get_patient_header(self, clinician_id: UUID, patient_id: UUID) -> dict[str, Any]:
        """Patient detail plus the clinic of this clinician's link (shown on the header)."""
        patient = dict(await self.get_patient_detail(clinician_id, patient_id))
        scope = await self.memberships.link_scope(clinician_id)
        patient.update(scope.tag(patient_id))
        return patient

    async def send_patient_message(
        self,
        clinician_id: UUID,
        patient_id: UUID,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        """Record a legacy in-app message; email notices use private conversations."""
        await self.get_patient_detail(clinician_id, patient_id)
        # The clinic of this clinician's link to the patient names the notice (CLN-003 slice F).
        clinic = (await self.memberships.link_scope(clinician_id)).tag(patient_id)

        channel = data.get("channel") or MessageChannel.IN_APP
        channel_value = channel.value if isinstance(channel, MessageChannel) else str(channel)
        if channel_value == "email":
            raise ValidationError(
                "Use care-team messages. Optional email notices are sent only to verified, opted-in recipients."
            )

        subject = data.get("subject")
        body = str(data.get("body", "")).strip()
        payload = {
            "clinician_id": str(clinician_id),
            "patient_id": str(patient_id),
            "channel": channel_value,
            "subject": subject,
            "body": body,
        }
        result = await self._execute(self.db.table("clinician_messages").insert(payload))
        rows = [row for row in (result.data or []) if isinstance(row, dict)]
        if not rows:
            raise ExternalServiceError("Supabase", "Failed to send patient message")

        message = rows[0]
        notification_body = subject if subject else body[:160]
        clinic_name = clinic.get("clinic_name")
        await NotificationService(self.db).create(
            str(patient_id),
            {
                "notification_type": NotificationType.DOCTOR_MESSAGE.value,
                "title": "New message from your care team",
                "body": f"{clinic_name} · {notification_body}"
                if clinic_name
                else notification_body,
                "action_url": "/chat",
                "metadata": {"clinic_id": clinic.get("clinic_id"), "clinic_name": clinic_name},
            },
        )
        return message

    async def list_patient_messages(
        self,
        clinician_id: UUID,
        patient_id: UUID,
    ) -> list[dict[str, Any]]:
        """List messages this clinician sent to an assigned patient, newest first."""
        await self.get_patient_detail(clinician_id, patient_id)

        result = await self._execute(
            self.db.table("clinician_messages")
            .select("*")
            .eq("clinician_id", str(clinician_id))
            .eq("patient_id", str(patient_id))
            .order("created_at", desc=True)
            .limit(50)
        )
        return cast(list[dict[str, Any]], result.data or [])

    async def list_all_sent_messages(
        self,
        clinician_id: UUID,
        clinic_id: UUID | None = None,
    ) -> list[dict[str, Any]]:
        """List all messages sent by this clinician across all assigned patients.

        Each message carries the clinic of the clinician's link to its patient;
        ``clinic_id`` keeps one clinic. Messages to patients no longer linked are not listed
        once a clinic is named.
        """
        scope = await self.memberships.link_scope(clinician_id, clinic_id)
        if clinic_id is not None and not scope.links:
            return []
        result = await self._execute(
            self.db.table("clinician_messages")
            .select("*, patients(first_name, last_name)")
            .eq("clinician_id", str(clinician_id))
            .order("created_at", desc=True)
            .limit(100)
        )
        rows = cast(list[dict[str, Any]], result.data or [])
        for row in rows:
            patient = cast(dict[str, Any] | None, row.pop("patients", None))
            if patient:
                row["patient_first_name"] = patient.get("first_name")
                row["patient_last_name"] = patient.get("last_name")
        if clinic_id is not None:
            return scope.keep(rows)
        return [scope.annotate(row) for row in rows]

    # ── Invite Codes ────────────────────────────────────

    async def _require_membership(
        self, clinician_id: UUID, clinic_id: UUID | None
    ) -> ClinicMembership:
        """The membership an invite-code action runs under; fails closed without one.

        Raises:
            AuthorizationError: no active membership (at the named clinic, if one is named).
            ValidationError: ``CLINIC_REQUIRED`` when no clinic is named and there are several.
        """
        membership = await self.memberships.acting_membership(clinician_id, clinic_id)
        if membership is None:
            raise AuthorizationError(
                "You are not an active member of any clinic.",
                reason_code=reasons.CLINIC_MEMBERSHIP_REQUIRED,
                actor_id=str(clinician_id),
                actor_role="clinician",
                target_type="clinic",
            )
        return membership

    async def _require_membership_any(self, clinician_id: UUID) -> None:
        if not await self.memberships.active_memberships(clinician_id):
            raise AuthorizationError(
                "You are not an active member of any clinic.",
                reason_code=reasons.CLINIC_MEMBERSHIP_REQUIRED,
                actor_id=str(clinician_id),
                actor_role="clinician",
                target_type="clinic",
            )

    async def generate_invite_code(self, clinician_id: UUID, clinic_id: UUID | None = None) -> Any:
        """Create a pending care_team row with a unique invite code.

        The patient uses this code via POST /patients/me/care-team/join.
        Codes are 8-char uppercase alphanumeric for easy sharing. The code records
        the clinic that issued it, and the care-team link the patient's join creates
        belongs to that clinic: the clinic named by the request (an active membership
        is required), or the clinician's only clinic.
        """
        code = secrets.token_hex(4).upper()
        expires_at = (datetime.now(UTC) + timedelta(days=7)).isoformat()
        membership = await self._require_membership(clinician_id, clinic_id)
        invite: dict[str, Any] = {
            "clinician_id": str(clinician_id),
            "clinic_id": str(membership.clinic_id),
            "invite_code": code,
            "invite_expires_at": expires_at,
            "status": "pending",
            "role": "provider",
        }

        result = await self._execute(self.db.table("care_teams").insert(invite))
        if not result.data:
            raise ExternalServiceError("Supabase", "Failed to generate invite code")

        return {
            "invite_code": code,
            "care_team_id": cast(list[dict[str, Any]], result.data)[0]["id"],
        }

    async def list_invite_codes(
        self, clinician_id: UUID, clinic_id: UUID | None = None
    ) -> dict[str, Any]:
        """List invite codes created by the clinician with lifecycle buckets.

        Lifecycle states:
            - active: pending + unclaimed + not expired
            - claimed: linked to a patient and active
            - inactive: revoked/expired/otherwise not actionable
        """
        membership = await self._require_membership(clinician_id, clinic_id)
        clinician_ids, admin_clinics = await self._get_invite_scope(membership)
        rows = await self.care_team_repo.list_invites_for_clinician_ids(clinician_ids)
        rows = [
            row
            for row in rows
            if self._invite_in_scope(row, str(clinician_id), membership.clinic_id, admin_clinics)
        ]

        now = datetime.now(UTC)
        expired_pending_ids: list[str] = []
        invites: list[dict[str, Any]] = []
        counts = {"active": 0, "claimed": 0, "inactive": 0}

        for row in rows:
            invite_id = str(row.get("id", ""))
            status = str(row.get("status") or "")
            patient_id = row.get("patient_id")
            is_expired = self._is_invite_expired(row.get("invite_expires_at"), now)

            if status == "pending" and not patient_id and is_expired and invite_id:
                expired_pending_ids.append(invite_id)
                status = "inactive"

            lifecycle_state = self._derive_invite_lifecycle_state(
                status=status,
                has_patient=bool(patient_id),
                is_expired=is_expired,
            )
            counts[lifecycle_state] += 1

            patient_data = cast(dict[str, Any], row.get("patients") or {})
            creator_data = cast(dict[str, Any], row.get("clinicians") or {})
            invites.append(
                {
                    "care_team_id": invite_id,
                    "clinic_id": row.get("clinic_id"),
                    "invite_code": row.get("invite_code"),
                    "status": status,
                    "role": row.get("role"),
                    "created_at": row.get("created_at"),
                    "invite_expires_at": row.get("invite_expires_at"),
                    "invite_claimed_at": row.get("invite_claimed_at"),
                    "is_expired": is_expired,
                    "lifecycle_state": lifecycle_state,
                    "patient": (
                        {
                            "id": patient_data.get("id"),
                            "first_name": patient_data.get("first_name"),
                            "last_name": patient_data.get("last_name"),
                            "email": patient_data.get("email"),
                        }
                        if patient_data
                        else None
                    ),
                    "created_by": (
                        {
                            "id": creator_data.get("id"),
                            "first_name": creator_data.get("first_name"),
                            "last_name": creator_data.get("last_name"),
                            "email": creator_data.get("email"),
                        }
                        if creator_data
                        else None
                    ),
                }
            )

        for invite_id in expired_pending_ids:
            await self.care_team_repo.deactivate_invite(invite_id)

        return {"invites": invites, "counts": counts}

    @staticmethod
    def _invite_in_scope(
        row: dict[str, Any],
        clinician_id: str,
        clinic_id: UUID | str,
        admin_clinics: set[str],
    ) -> bool:
        """The clinic's codes: the clinician's own, and everyone's when they administer it."""
        row_clinic = str(row.get("clinic_id") or "")
        if row_clinic != str(clinic_id):
            return False
        if str(row.get("clinician_id") or "") == clinician_id:
            return True
        return row_clinic in admin_clinics

    async def _get_invite_scope(self, membership: ClinicMembership) -> tuple[list[str], set[str]]:
        """Return the creators whose codes may be listed and the clinics where the clinician
        is an admin (only the clinic of ``membership``).

        The admin right is the role held in that membership, so an admin at one clinic never
        sees another clinic's codes, and two clinics with the same name share nothing.
        """
        clinician_ids: set[str] = {str(membership.clinician_id)}
        admin_clinics: set[str] = set()
        if membership.role.value == "admin":
            admin_clinics.add(str(membership.clinic_id))
            clinician_ids.update(await self.memberships.clinic_member_ids(membership.clinic_id))
        return sorted(clinician_ids), admin_clinics

    async def revoke_invite_code(self, clinician_id: UUID, care_team_id: UUID) -> dict[str, Any]:
        """Revoke a pending invite code created by this clinician (active member required)."""
        await self._require_membership_any(clinician_id)
        invite = await self.care_team_repo.find_invite_for_creator(
            str(care_team_id), str(clinician_id)
        )
        if not invite:
            raise NotFoundError("Invite code", str(care_team_id))

        if invite.get("status") != "pending" or invite.get("patient_id"):
            raise ValidationError("Only pending unclaimed invite codes can be revoked")

        updated_rows = await self.care_team_repo.deactivate_invite(
            str(care_team_id), str(clinician_id)
        )
        if not updated_rows:
            raise ValidationError("Failed to revoke invite code")

        return {
            "care_team_id": str(care_team_id),
            "invite_code": invite.get("invite_code"),
            "status": "inactive",
        }

    async def get_current_invite_code(
        self, clinician_id: UUID, clinic_id: UUID | None = None
    ) -> dict[str, str | None]:
        """Return the latest pending invite code for this clinician (at one clinic, if named).

        This is a read-only lookup used by settings screens so page load does
        not create additional pending invite rows.
        """
        now = datetime.now(UTC)
        membership = await self._require_membership(clinician_id, clinic_id)
        rows = await self.care_team_repo.list_pending_invites_for_clinician(str(clinician_id))
        rows = [row for row in rows if str(row.get("clinic_id") or "") == str(membership.clinic_id)]
        for row in rows:
            invite_code = row.get("invite_code")
            expires_at = row.get("invite_expires_at")
            if not invite_code:
                continue

            if isinstance(expires_at, str):
                normalized = expires_at.replace("Z", "+00:00")
                try:
                    if datetime.fromisoformat(normalized) <= now:
                        continue
                except ValueError:
                    logger.warning("Invalid invite_expires_at on care_teams row %s", row.get("id"))

            if invite_code:
                return {
                    "invite_code": str(invite_code),
                    "care_team_id": str(row.get("id")) if row.get("id") else None,
                }

        return {
            "invite_code": None,
            "care_team_id": None,
        }

    # ── Dashboard ────────────────────────────────────────

    async def get_dashboard_data(
        self,
        clinician_id: UUID,
        *,
        sort_by: DashboardSortBy = "risk",
        sort_order: DashboardSortOrder = "desc",
        risk_filter: RiskLevel | None = None,
        min_med_count: int | None = None,
        max_last_activity_days: int | None = None,
        page: int = 1,
        page_size: int = 50,
        clinic_id: UUID | None = None,
    ) -> Any:
        """Aggregate risk data for all assigned patients (or one clinic's, with ``clinic_id``).

        Delegates per-patient risk calculation to RiskScoreService.
        Returns DashboardResponse-compatible dict.
        """
        from app.services.risk_score_service import RiskScoreService

        risk_service = RiskScoreService(self.db)
        scope = await self.memberships.link_scope(clinician_id, clinic_id)
        patient_ids = [UUID(pid) for pid in scope.patient_ids]
        links = await asyncio.to_thread(self.care_access.for_clinician, clinician_id)
        pending_adr_reviews, medwatch_count = await asyncio.gather(
            self._get_pending_adr_review_count(patient_ids, links),
            self._get_pending_medwatch_count(patient_ids, links),
        )

        # Each patient's score is computed for this clinician: another team's owned data
        # (their plan activities) does not move it.
        risk_results = await asyncio.gather(
            *(
                risk_service.get_patient_risk(pid, access=links.for_patient(pid))
                for pid in patient_ids
            ),
            return_exceptions=True,
        )

        risk_data: list[dict[str, Any]] = []
        for _pid, result in zip(patient_ids, risk_results, strict=False):
            if isinstance(result, BaseException):
                logger.warning(
                    "Failed to compute risk for an assigned patient",
                    exc_info=result,
                )
                continue
            risk_data.append(scope.annotate(result.model_dump()))

        if risk_filter:
            risk_data = [p for p in risk_data if p["risk_level"] == risk_filter]

        if min_med_count is not None:
            risk_data = [p for p in risk_data if int(p.get("active_med_count", 0)) >= min_med_count]

        if max_last_activity_days is not None:
            risk_data = [
                p
                for p in risk_data
                if (age := self._last_activity_age_days(str(p.get("last_activity", ""))))
                is not None
                and age <= float(max_last_activity_days)
            ]

        reverse = sort_order.lower() != "asc"
        risk_rank = {"high": 3, "medium": 2, "unknown": 1, "low": 0}

        if sort_by == "adherence":
            risk_data.sort(key=lambda p: float(p.get("adherence_score", 0.0)), reverse=reverse)
        elif sort_by == "last_activity":
            # Smaller age means more recent activity.
            def _activity_sort_key(p: dict[str, Any]) -> float:
                age = self._last_activity_age_days(str(p.get("last_activity", "")))
                return age if age is not None else float("inf")

            risk_data.sort(key=_activity_sort_key, reverse=reverse)
        elif sort_by == "med_count":
            risk_data.sort(key=lambda p: int(p.get("active_med_count", 0)), reverse=reverse)
        else:
            risk_data.sort(
                key=lambda p: risk_rank.get(str(p.get("risk_level", "unknown")), 1), reverse=reverse
            )

        safe_page_size = max(1, min(page_size, 100))
        safe_page = max(1, page)
        total_count = len(risk_data)
        high = sum(1 for p in risk_data if p["risk_level"] == "high")
        medium = sum(1 for p in risk_data if p["risk_level"] == "medium")
        low_count = sum(1 for p in risk_data if p["risk_level"] == "low")
        start = (safe_page - 1) * safe_page_size
        end = start + safe_page_size
        risk_data = risk_data[start:end]

        return {
            "patients": risk_data,
            "total": total_count,
            "high_risk": high,
            "medium_risk": medium,
            "low_risk": low_count,
            "pending_adr_reviews": pending_adr_reviews,
            "medwatch_pending": medwatch_count,
        }

    _ADR_REVIEW_COLUMNS = (
        "id, patient_id, symptom_report_id, suspect_medication_id, "
        "suspect_medication_name, naranjo_score, causality, naranjo_answers, "
        "naranjo_assessment, evidence, status, last_review_action, review_note, "
        "requested_information, reviewed_by, reviewed_by_care_team_id, reviewed_at, created_at, "
        "patients(first_name, last_name), "
        "symptom_reports(symptom, severity, onset, created_at)"
    )

    async def list_adr_review_queue(
        self,
        clinician_id: UUID,
        *,
        status_filter: ADRStatus | Literal["all"] = ADRStatus.DRAFT,
        patient_id: UUID | None = None,
        limit: int = 100,
        clinic_id: UUID | None = None,
    ) -> dict[str, Any]:
        """Return evidence-backed ADR assessments for the clinician's assigned patients.

        ``status_filter="all"`` lists every status; ``patient_id`` narrows to one patient
        and, when that patient is not assigned, yields an empty list.
        """
        scope = await self.memberships.link_scope(clinician_id, clinic_id)
        patient_ids = [UUID(pid) for pid in scope.patient_ids]
        if patient_id is not None:
            patient_ids = [pid for pid in patient_ids if pid == patient_id]
        if not patient_ids:
            return {"items": [], "total": 0}

        query = (
            self.db.table("adr_assessments")
            .select(self._ADR_REVIEW_COLUMNS)
            .in_("patient_id", [str(pid) for pid in patient_ids])
        )
        if status_filter != "all":
            query = query.eq("status", ADRStatus(status_filter).value)
        result = await self._execute(
            query.order("created_at", desc=True).limit(max(1, min(limit, 200)))
        )

        links = await asyncio.to_thread(self.care_access.for_clinician, clinician_id)
        # A pending assessment is every team's safety item; a reviewed one is its team's.
        rows = links.keep(cast(list[dict[str, Any]], result.data or []), "adr")
        latest_requests = await self._latest_information_requests(rows)
        items = [
            scope.annotate(
                self._normalize_adr_review_item(
                    row,
                    latest_request=latest_requests.get(str(row["id"])),
                )
            )
            for row in rows
        ]
        return {"items": items, "total": len(items)}

    async def get_adr_review_item(self, clinician_id: UUID, assessment_id: UUID) -> dict[str, Any]:
        """One assessment of any status. Unknown and unassigned ids share one 404."""
        result = await self._execute(
            self.db.table("adr_assessments")
            .select(self._ADR_REVIEW_COLUMNS)
            .eq("id", str(assessment_id))
            .limit(1)
        )
        rows = cast(list[dict[str, Any]], result.data or [])
        if rows:
            access = await asyncio.to_thread(
                self.care_access.for_patient,
                clinician_id,
                rows[0]["patient_id"],
                require=False,
            )
            if not access.can_see_adr(rows[0]):
                rows = []
        if not rows:
            raise NotFoundError("ADR assessment", str(assessment_id))
        latest = await self._latest_information_requests(rows)
        return self._normalize_adr_review_item(
            rows[0], latest_request=latest.get(str(rows[0]["id"]))
        )

    async def _latest_information_requests(
        self, rows: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        latest_requests: dict[str, dict[str, Any]] = {}
        if rows:
            request_result = await self._execute(
                self.db.table("adr_information_requests")
                .select("id, adr_assessment_id, status, responses, responded_at, created_at")
                .in_("adr_assessment_id", [str(row["id"]) for row in rows])
                .order("created_at", desc=True)
            )
            for request in cast(list[dict[str, Any]], request_result.data or []):
                latest_requests.setdefault(str(request["adr_assessment_id"]), request)
        return latest_requests

    async def review_adr_assessment(
        self,
        clinician_id: UUID,
        assessment_id: UUID,
        decision: ADRReviewDecisionRequest,
    ) -> dict[str, Any]:
        """Apply an atomic, assignment-scoped clinician action to an ADR draft."""
        assessment, team_id = await self._open_adr_assessment(
            clinician_id,
            assessment_id,
            decision.care_team_id,
            "id, patient_id, status, naranjo_assessment, reviewed_by, reviewed_by_care_team_id",
        )

        if decision.action.value == "request_information":
            requested = set(decision.requested_information)
            if not requested or not requested.issubset(PATIENT_ANSWERABLE_NARANJO_QUESTIONS):
                raise ValidationError("Select at least one patient-answerable information request")
            assessment_snapshot = cast(dict[str, Any], assessment.get("naranjo_assessment") or {})
            missing = {
                NaranjoQuestion(question)
                for question in assessment_snapshot.get("missing_questions") or []
            }
            if not requested.issubset(missing):
                raise ValidationError("Request only information that is still missing")

        result = await self._execute(
            self.db.rpc(
                "review_adr_assessment",
                {
                    "p_assessment_id": str(assessment_id),
                    "p_actor_id": str(clinician_id),
                    "p_action": decision.action.value,
                    "p_note": decision.note,
                    "p_requested_information": [
                        item.value for item in decision.requested_information
                    ],
                    # The database writes the owner in the same transaction as the review.
                    "p_care_team_id": team_id,
                },
            )
        )
        rows = cast(list[dict[str, Any]], result.data or [])
        if not rows:
            raise ValidationError("ADR assessment review could not be saved")
        return rows[0]

    async def _open_adr_assessment(
        self,
        clinician_id: UUID,
        assessment_id: UUID,
        care_team_id: UUID | None,
        columns: str,
    ) -> tuple[dict[str, Any], str]:
        """An open assessment this clinician may act on, and the team they act for."""
        assessment_result = await self._execute(
            self.db.table("adr_assessments").select(columns).eq("id", str(assessment_id)).single()
        )
        assessment = cast(dict[str, Any] | None, assessment_result.data)
        if not assessment:
            raise NotFoundError("ADR assessment", str(assessment_id))

        patient_id = UUID(str(assessment["patient_id"]))
        await self._assert_patient_assignment(clinician_id, patient_id)
        access = await self._patient_access(clinician_id, patient_id)
        if not access.can_see_adr(assessment):
            # Another team already acted on it: the same answer as an unknown id.
            raise NotFoundError("ADR assessment", str(assessment_id))
        team_id = acting_care_team(access, care_team_id)
        if assessment.get("status") != ADRStatus.DRAFT.value:
            raise ValidationError("ADR assessment review has already been completed")
        return assessment, team_id

    async def record_adr_clinician_answers(
        self,
        clinician_id: UUID,
        assessment_id: UUID,
        request: ADRClinicianAnswersRequest,
    ) -> dict[str, Any]:
        """Record clinician Naranjo answers on an open assessment and rescore it atomically.

        The score is recalculated by the shared deterministic rules from the stored answers
        with the recorded questions replaced. An answer already recorded with the same basis is
        skipped, so a repeated or retried save adds no evidence. The database refuses a payload
        built on answers that changed after this read (40001); the read is repeated once before
        giving up.
        """
        for _ in range(_ADR_ANSWER_ATTEMPTS):
            saved = await self._record_adr_clinician_answers_once(
                clinician_id, assessment_id, request
            )
            if saved is not None:
                return saved
        raise ConflictError(
            "The ADR assessment changed while saving. Reload it and try again.",
            code="ADR_ASSESSMENT_CHANGED",
        )

    async def _record_adr_clinician_answers_once(
        self,
        clinician_id: UUID,
        assessment_id: UUID,
        request: ADRClinicianAnswersRequest,
    ) -> dict[str, Any] | None:
        """One read, rescore and save; None when the assessment changed in between."""
        assessment, team_id = await self._open_adr_assessment(
            clinician_id,
            assessment_id,
            request.care_team_id,
            "id, patient_id, status, naranjo_answers, naranjo_score, causality, "
            "naranjo_assessment, evidence, updated_at, reviewed_by, reviewed_by_care_team_id",
        )
        changed = [item for item in request.answers if not _already_recorded(assessment, item)]
        if not changed:
            return assessment
        merged = {
            **cast(dict[str, str], assessment.get("naranjo_answers") or {}),
            **{item.question.value: item.answer.value for item in changed},
        }
        rescored = score_naranjo(merged)
        try:
            result = await self._execute(
                self.db.rpc(
                    "record_adr_clinician_answers",
                    {
                        "p_assessment_id": str(assessment_id),
                        "p_actor_id": str(clinician_id),
                        "p_answers": [item.model_dump(mode="json") for item in changed],
                        "p_naranjo_answers": merged,
                        "p_naranjo_assessment": rescored.model_dump(mode="json"),
                        "p_score": rescored.score,
                        "p_causality": rescored.causality.value,
                        "p_care_team_id": team_id,
                    },
                )
            )
        except APIError as exc:
            if exc.code == "40001":
                return None
            # Map only the SQLSTATE. Never log PostgREST details: they can echo the basis.
            raise _adr_answer_error(exc.code, assessment_id) from None
        rows = cast(list[dict[str, Any]], result.data or [])
        if not rows:
            raise ValidationError("Clinician answers could not be saved")
        return rows[0]

    @staticmethod
    def _normalize_adr_review_item(
        row: dict[str, Any], *, latest_request: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        patient = cast(dict[str, Any], row.get("patients") or {})
        symptom = cast(dict[str, Any], row.get("symptom_reports") or {})
        return {
            **{
                key: value
                for key, value in row.items()
                if key not in {"patients", "symptom_reports"}
            },
            "patient_first_name": str(patient.get("first_name") or ""),
            "patient_last_name": str(patient.get("last_name") or ""),
            "symptom": str(symptom.get("symptom") or ""),
            "severity": symptom.get("severity"),
            "onset": symptom.get("onset"),
            "symptom_created_at": symptom.get("created_at"),
            "information_request_id": (latest_request.get("id") if latest_request else None),
            "information_request_status": (
                latest_request.get("status") if latest_request else None
            ),
            "patient_responses": (latest_request.get("responses") or [] if latest_request else []),
            "patient_responded_at": (
                latest_request.get("responded_at") if latest_request else None
            ),
        }

    async def get_patient_risk_snapshot(self, clinician_id: UUID, patient_id: UUID) -> Any:
        """Return the latest risk card payload for one assigned patient."""
        assignment_rows = await self.care_team_repo.find_active_assignment(
            str(clinician_id),
            str(patient_id),
        )
        if not assignment_rows:
            await self._raise_unassigned(clinician_id, patient_id)

        from app.services.risk_score_service import RiskScoreService

        risk_service = RiskScoreService(self.db)
        access = await self._patient_access(clinician_id, patient_id)
        risk = await risk_service.get_patient_risk(patient_id, access=access)
        return risk.model_dump()

    async def get_patient_timeline(self, clinician_id: UUID, patient_id: UUID) -> Any:
        """Read bounded source events after checking current patient assignment."""
        from app.services.patient_timeline_service import PatientTimelineService

        return await PatientTimelineService(self.db, self._assert_patient_assignment).get_timeline(
            clinician_id, patient_id
        )

    def _symptom_reports(self) -> Any:
        from app.services.symptom_report_history_service import SymptomReportHistoryService

        return SymptomReportHistoryService(self.db, self._assert_patient_assignment)

    async def get_symptom_report(
        self, clinician_id: UUID, patient_id: UUID, report_id: UUID
    ) -> Any:
        """Structured confirmed-report detail for an assigned clinician."""
        return await self._symptom_reports().detail_for_clinician(
            clinician_id, patient_id, report_id
        )

    async def translate_symptom_report(
        self, clinician_id: UUID, patient_id: UUID, report_id: UUID
    ) -> dict[str, Any]:
        """LOC-003: English beside a Spanish symptom report, on the clinician's request.

        Authorized exactly like reading the report. Glosses are the content-addressed evidence
        glosses (migration 082): guarded, labelled, never written into the report, and the
        same Spanish sentence is translated once. At most three model calls run at once.
        """
        from app.services.evidence_gloss import EvidenceGlossService, normalise
        from app.services.symptom_report_presenter import translation_texts

        card = await self._symptom_reports().clinician_card(clinician_id, patient_id, report_id)
        texts = translation_texts(card)
        result: dict[str, Any] = {"report_id": str(report_id), "items": []}
        if not texts:
            return result
        medications = await self._active_medication_names(patient_id)
        glosser = EvidenceGlossService(self.db)
        limit = asyncio.Semaphore(3)

        async def gloss(text: str) -> dict[str, dict[str, Any]]:
            async with limit:
                return await glosser.glosses_for([text], medications, known_spanish=True)

        distinct = list(dict.fromkeys(normalise(text) for text in texts.values()))
        found = {
            entry["excerpt"]: entry
            for batch in await asyncio.gather(*(gloss(text) for text in distinct))
            for entry in batch.values()
        }
        for key, text in texts.items():
            entry = found.get(normalise(text))
            result["items"].append(
                {
                    "key": key,
                    "status": "translated" if entry else "unavailable",
                    "translation": entry["gloss"] if entry else None,
                    "model_id": entry.get("model_id") if entry else None,
                }
            )
        return result

    async def review_symptom_report(
        self,
        clinician_id: UUID,
        patient_id: UUID,
        report_id: UUID,
        care_team_id: UUID | None = None,
    ) -> Any:
        """Idempotent per care team, audited; the database re-checks the caller's own link."""
        return await self._symptom_reports().mark_reviewed(
            clinician_id, patient_id, report_id, care_team_id
        )

    async def get_patient_deep_dive(self, clinician_id: UUID, patient_id: UUID) -> Any:
        """Aggregate all patient data for the Patient Deep Dive view.

        Security: verifies care_team assignment before fetching.
        """
        await self._assert_patient_assignment(clinician_id, patient_id)
        access = await self._patient_access(clinician_id, patient_id)
        activities = ActivityScope(self.db, patient_id, access)

        pid = str(patient_id)

        patient_row = await self._execute(
            self.db.table("patients").select("*").eq("id", pid).single()
        )
        if not patient_row.data:
            raise NotFoundError("Patient", pid)
        patient = cast(dict[str, Any], patient_row.data)

        meds = await self._execute(
            self.db.table("medications").select("*").eq("patient_id", pid).eq("is_active", True)
        )
        medications = cast(list[dict[str, Any]], meds.data or [])

        # The shared clinical summary: every team's active medications and allergies, the
        # patient's other care teams, and whether some conditions are withheld from this
        # clinician. One database function answers it so no reader shows a partial list.
        summary = await self._shared_summary(clinician_id, patient_id)

        care_teams = cast(list[dict[str, Any]], summary.get("care_teams") or [])
        provider_by_team: dict[str, str] = {}
        for team in care_teams:
            name = str(team.get("clinician_name") or "").strip()
            team_key = team.get("care_team_id") or team.get("id")
            if team_key and name:
                provider_by_team[str(team_key)] = name

        for med in medications:
            # Clinician controls are English: show approved English wording, keeping the
            # medication name and dose as recorded. Reconciliation reads raw rows elsewhere.
            text = patient_text("medication", med, CLINICIAN_LOCALE, include_dosage=False)
            med["frequency"] = text["frequency"]
            med["instructions"] = text["description"]
            team_id = med.get("prescribed_by_care_team_id")
            if team_id and str(team_id) in provider_by_team:
                med["prescribed_by_name"] = provider_by_team[str(team_id)]

        reminder_map = await ReminderScheduleService(self.db).get_schedule_map_for_patient(pid)
        for med in medications:
            med["reminder_schedule"] = reminder_map.get(("medication", str(med["id"])))

        adherence_series = await self._build_adherence_series(
            patient_id, activities, str(patient.get("timezone") or "UTC")
        )
        barriers_res = await self._execute(
            self.db.table("adherence_logs")
            .select("target_type, target_id, barrier_code, notes, logged_at")
            .eq("patient_id", pid)
            .not_.is_("barrier_code", "null")
            .order("logged_at", desc=True)
            .limit(100)
        )
        # Barriers about another team's plan activities are that team's to read.
        adherence_barriers = (
            await asyncio.to_thread(
                activities.keep, cast(list[dict[str, Any]], barriers_res.data or [])
            )
        )[:20]

        symptoms = await self._execute(
            self.db.table("symptom_reports")
            .select("*")
            .eq("patient_id", pid)
            .order("created_at", desc=True)
            .limit(50)
        )
        symptom_reports = [
            testimony_only(row) for row in cast(list[dict[str, Any]], symptoms.data or [])
        ]

        chats = await self._execute(
            self.db.table("chat_messages")
            .select("id, role, content, created_at, audio_url")
            .eq("patient_id", pid)
            .order("created_at", desc=True)
            .limit(30)
        )
        chat_messages = cast(list[dict[str, Any]], chats.data or [])
        # LOC-003: a clinician reads English, so a Spanish turn in the Nora transcript needs
        # a translation. Reading never calls the model: stored ones are attached and the rest
        # are marked pending, which the portal then asks for one at a time.
        await self._attach_transcript_translations(chat_messages)

        conds = await self._execute(self.db.table("conditions").select("*").eq("patient_id", pid))
        # A condition the patient marked sensitive reaches only the team that recorded it;
        # everyone else gets the explicit marker, never a quietly shorter list.
        conditions, some_conditions_private = access.split_conditions(
            cast(list[dict[str, Any]], conds.data or [])
        )

        allergies_res = await self._execute(
            self.db.table("allergies").select("*").eq("patient_id", pid)
        )
        allergies = cast(list[dict[str, Any]], allergies_res.data or [])

        documents = await self.document_workflows.fetch_patient_documents(
            patient_id, clinician_id=clinician_id
        )

        soap_res = await self._execute(
            self.db.table("soap_notes")
            .select("*")
            .eq("patient_id", pid)
            .order("generated_at", desc=True)
            .limit(50)
        )
        # A note is its team's; the latest one this clinician may read is shown.
        soap_rows = [
            row
            for row in cast(list[dict[str, Any]], soap_res.data or [])
            if access.can_see_soap_note(row)
        ]
        latest_soap_note = soap_rows[0] if soap_rows else None

        obligations_res = await self._execute(
            self.db.table("obligations")
            .select(
                "id, obligation_type, description, frequency, notes, patient_wording, "
                "is_active, created_at, care_plan_item_id"
            )
            .eq("patient_id", pid)
            .eq("is_active", True)
            .order("created_at", desc=True)
        )
        # An activity a plan created is that plan's team's; unowned ones stay shared.
        all_obligations = cast(list[dict[str, Any]], obligations_res.data or [])
        owners = await asyncio.to_thread(
            plan_owner_by_target,
            self.db,
            patient_id,
            [("obligation", row["id"]) for row in all_obligations],
        )
        obligations = [
            row for row in all_obligations if visible_to(access, owners.get(str(row["id"])))
        ]
        for obligation in obligations:
            text = patient_text("obligation", obligation, CLINICIAN_LOCALE)
            obligation["description"] = text["name"]
            obligation["notes"] = text["description"]
            obligation["frequency"] = text["frequency"]
            obligation["reminder_schedule"] = reminder_map.get(
                ("obligation", str(obligation["id"]))
            )

        # As-needed and ongoing items never get reminders; the portal says so instead of
        # showing them as unconfigured.
        reminders = ReminderScheduleService(self.db)
        kinds = await reminders.get_schedule_kinds([*medications, *obligations])
        for row in (*medications, *obligations):
            row["schedule_kind"] = reminders.kind_of(row, kinds).value
        for obligation in obligations:
            obligation.pop("care_plan_item_id", None)

        obligation_completion_rate = await self._compute_obligation_completion_rate(
            patient_id, activities
        )

        from app.services.risk_score_service import RiskScoreService

        risk_service = RiskScoreService(self.db)
        try:
            risk_data = await risk_service.get_patient_risk(patient_id, access=access)
            risk_level = risk_data.risk_level
            adherence_score = risk_data.adherence_score
        except Exception as exc:
            logger.warning(
                "Failed to compute risk during deep dive",
                exc_info=exc,
            )
            risk_level = "unknown"
            adherence_score = 0.0

        link = (await self.memberships.link_scope(clinician_id)).tag(patient_id)
        return {
            **link,
            "patient_id": pid,
            "first_name": patient.get("first_name", ""),
            "last_name": patient.get("last_name", ""),
            "email": patient.get("email", ""),
            "date_of_birth": patient.get("date_of_birth"),
            "avatar_url": patient.get("avatar_url"),
            "timezone": patient.get("timezone", "UTC"),
            "risk_level": risk_level,
            "adherence_score": adherence_score,
            "medications": medications,
            "adherence_series": adherence_series,
            "adherence_barriers": adherence_barriers,
            "symptom_reports": symptom_reports,
            "chat_messages": list(reversed(chat_messages)),
            "conditions": conditions,
            "some_conditions_private": some_conditions_private,
            "care_teams": care_teams,
            "allergies": allergies,
            "documents": documents,
            "latest_soap_note": latest_soap_note,
            "obligations": obligations,
            "obligation_completion_rate": obligation_completion_rate,
        }

    async def list_document_review_queue(
        self, clinician_id: UUID, clinic_id: UUID | None = None
    ) -> list[dict[str, Any]]:
        """List pending patient-uploaded documents for assigned patients.

        Each item carries the clinic of the clinician's link; ``clinic_id`` keeps one clinic.
        """
        scope = await self.memberships.link_scope(clinician_id, clinic_id)
        if not scope.links:
            return []
        items = await self.document_workflows.list_document_review_queue(clinician_id)
        return scope.keep(items)

    async def approve_document_review(
        self,
        clinician_id: UUID,
        patient_id: UUID,
        document_id: UUID,
    ) -> dict[str, Any]:
        """Approve a pending patient-uploaded document review."""
        return await self.document_workflows.approve_document_review(
            clinician_id,
            patient_id,
            document_id,
        )

    async def reject_document_review(
        self,
        clinician_id: UUID,
        patient_id: UUID,
        document_id: UUID,
        review_note: str | None = None,
    ) -> dict[str, Any]:
        """Reject a pending patient-uploaded document review with optional note."""
        return await self.document_workflows.reject_document_review(
            clinician_id,
            patient_id,
            document_id,
            review_note,
        )

    async def set_patient_obligation(
        self, clinician_id: UUID, patient_id: UUID, obligation_data: dict[str, Any]
    ) -> Any:
        """Stage a clinician-authored item in a reviewable plan draft.

        The legacy route is intentionally retained, but it can no longer create an
        active obligation.  Patient-visible projections are reserved for the
        atomic care-plan approval path.
        """
        from app.services.care_plan_service import CarePlanService

        return CarePlanService(self.db).add_clinician_authored_obligation(
            clinician_id, patient_id, obligation_data
        )

    async def save_document_annotation(
        self, clinician_id: UUID, patient_id: UUID, document_id: UUID, annotation_text: str
    ) -> Any:
        """Save clinician annotation on a document.

        Security: verifies both care_team assignment AND document belongs to patient.
        """
        return await self.document_workflows.save_document_annotation(
            clinician_id,
            patient_id,
            document_id,
            annotation_text,
        )

    async def get_document_facts(
        self, clinician_id: UUID, patient_id: UUID, document_id: UUID
    ) -> list[dict[str, Any]]:
        return await self.document_workflows.document_facts(clinician_id, patient_id, document_id)

    # ── LOC-003: Nora transcript translation ─────────────────────────────────

    async def _attach_transcript_translations(self, messages: list[dict[str, Any]]) -> None:
        """Attach stored English translations to Spanish transcript turns; never fail a read.

        No model call happens here, exactly as in a care-conversation read: a turn detected
        as Spanish with no usable stored translation is marked ``translation_pending`` and
        the portal requests it. A fresh failure marker is neither shown nor requested again.
        """
        from app.services.message_translation import (
            MessageTranslationService,
            failure_marker_is_recent,
            is_failure_marker,
        )

        try:
            spanish = {}
            for message in messages:
                if not message.get("id") or not self._transcript_needs_translation(message):
                    continue
                reviewed = reviewed_english_for(str(message.get("content") or ""))
                if reviewed:
                    message["translation"] = reviewed
                    message["translation_locale"] = CLINICIAN_LOCALE
                    message["translation_model_id"] = REVIEWED_COPY_MODEL_ID
                    message["translation_guard_passed"] = True
                else:
                    spanish[str(message["id"])] = message
            if not spanish:
                return
            stored = await MessageTranslationService(self.db).get_translations_for_messages(
                source_table=_CHAT_SOURCE_TABLE,
                message_ids=list(spanish),
                target_locale=CLINICIAN_LOCALE,
            )
            for message_id, message in spanish.items():
                row = stored.get(message_id)
                if row and not is_failure_marker(row):
                    if row.get("guard_passed", True):
                        message["translation"] = row.get("translated_text")
                        message["translation_locale"] = CLINICIAN_LOCALE
                        message["translation_model_id"] = row.get("model_id")
                    message["translation_guard_passed"] = row.get("guard_passed", True)
                    continue
                if row and failure_marker_is_recent(row):
                    continue
                message["translation_pending"] = True
        except Exception:
            # Translations are a reading aid; the transcript itself must always load.
            logger.warning("Attaching transcript translations failed", exc_info=False)

    @staticmethod
    def _transcript_needs_translation(message: dict[str, Any]) -> bool:
        """A Spanish turn the clinician cannot read. Nora's own English turns need nothing."""
        from app.utils.localization import detect_locale

        content = str(message.get("content") or "").strip()
        return bool(content) and detect_locale(content) == "es-MX"

    async def translate_transcript_message(
        self, clinician_id: UUID, patient_id: UUID, message_id: UUID
    ) -> dict[str, Any]:
        """Translate ONE Nora transcript turn into English, store it, and return it.

        Authorized as a read of this patient's record. Idempotent: a stored translation or a
        fresh failure marker is returned without a model call. A turn that is already English
        gets no translation, and nothing here can fail the clinician's reading.
        """
        from app.services.message_translation import (
            MessageTranslationService,
            failure_marker_is_recent,
            is_failure_marker,
        )

        await self._assert_patient_assignment(clinician_id, patient_id)
        message = await self._transcript_message(patient_id, message_id)
        result: dict[str, Any] = {
            "message_id": str(message_id),
            "translation": None,
            "translation_locale": CLINICIAN_LOCALE,
            "translation_guard_passed": None,
            "translation_pending": False,
            "translation_model_id": None,
        }
        if not self._transcript_needs_translation(message):
            return result  # already English: nothing to translate

        reviewed = reviewed_english_for(str(message["content"]))
        if reviewed:
            result.update(
                translation=reviewed,
                translation_guard_passed=True,
                translation_model_id=REVIEWED_COPY_MODEL_ID,
            )
            return result

        service = MessageTranslationService(self.db)
        try:
            stored = await service.get_translation(
                _CHAT_SOURCE_TABLE, str(message_id), CLINICIAN_LOCALE
            )
        except Exception:
            logger.warning("Stored transcript translation unavailable", exc_info=False)
            return result
        if stored and not is_failure_marker(stored):
            return _with_transcript_translation(result, stored)
        if stored and failure_marker_is_recent(stored):
            return result
        row = await service.translate_and_store(
            source_table=_CHAT_SOURCE_TABLE,
            source_message_id=str(message_id),
            text=str(message["content"]).strip(),
            source_locale="es-MX",
            target_locale=CLINICIAN_LOCALE,
            protected_terms=await self._active_medication_names(patient_id),
        )
        return _with_transcript_translation(result, row) if row else result

    async def _transcript_message(self, patient_id: UUID, message_id: UUID) -> dict[str, Any]:
        """One of this patient's transcript turns. Another patient's turn is "not found"."""
        result = await self._execute(
            self.db.table("chat_messages")
            .select("id, content")
            .eq("id", str(message_id))
            .eq("patient_id", str(patient_id))
            .limit(1)
        )
        rows = cast(list[dict[str, Any]], result.data or [])
        if not rows:
            raise NotFoundError("Chat message", str(message_id))
        return rows[0]

    async def gloss_evidence_excerpts(
        self, clinician_id: UUID, patient_id: UUID, excerpts: list[str]
    ) -> dict[str, Any]:
        """LOC-003 item 2: English glosses beside Spanish source evidence.

        Authorized as a read of this patient's record, which is what the clinician already
        did to see the excerpts. Glossing adds no disclosure: the Spanish is on their screen.
        The original is never replaced, here or in storage.
        """
        from app.services.evidence_gloss import EvidenceGlossService

        await self._assert_patient_assignment(clinician_id, patient_id)
        medications = await self._active_medication_names(patient_id)
        glosses = await EvidenceGlossService(self.db).glosses_for(excerpts, medications)
        return {
            "glosses": [
                {
                    "excerpt_id": address,
                    "excerpt": entry["excerpt"],
                    "gloss": entry["gloss"],
                    "model_id": entry.get("model_id"),
                }
                for address, entry in glosses.items()
            ]
        }

    async def _active_medication_names(self, patient_id: UUID) -> list[str]:
        """Medication names a gloss must not change; an unreadable list simply guards less."""
        try:
            result = await self._execute(
                self.db.table("medications")
                .select("name")
                .eq("patient_id", str(patient_id))
                .eq("is_active", True)
            )
            rows = cast(list[dict[str, Any]], result.data or [])
            return [str(row["name"]) for row in rows if row.get("name")]
        except Exception:
            logger.warning("Could not read medication names for the gloss guard", exc_info=False)
            return []

    async def get_patient_a2a_timeline(
        self,
        clinician_id: UUID,
        patient_id: UUID,
        *,
        session_id: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Return A2A lifecycle timeline for an assigned patient.

        Optional session_id scopes timeline to a chat session.
        """
        await self.get_patient_detail(clinician_id, patient_id)

        safe_limit = max(1, min(limit, 200))
        query = (
            self.db.table("a2a_tasks")
            .select("*")
            .eq("patient_id", str(patient_id))
            .order("created_at", desc=True)
            .limit(safe_limit)
        )
        if session_id:
            query = query.eq("conversation_session_id", session_id)

        result = await self._execute(query)
        tasks = [row for row in (result.data or []) if isinstance(row, dict)]

        return {
            "patient_id": str(patient_id),
            "session_id": session_id,
            "tasks": tasks,
        }

    # ── Private helpers ──────────────────────────────────────────────────────

    async def _get_assigned_patient_ids(self, clinician_id: UUID) -> list[UUID]:
        """Return list of patient UUIDs assigned to this clinician."""
        rows = await self.care_team_repo.list_assigned_patient_ids(str(clinician_id))
        return [UUID(row["patient_id"]) for row in rows if row.get("patient_id")]

    async def _raise_unassigned(self, clinician_id: UUID, patient_id: UUID) -> None:
        """Raise the care-team denial, classified for the audit trail.

        The message is identical for every care-team denial so the response reveals
        nothing about the patient, including whether the record exists. The audit writer
        refines `NO_CARE_TEAM_ASSIGNMENT` into the cross-clinic, same-clinic or
        other-assignments variant; that refinement never reaches the caller, and it costs
        no queries on the request path.
        """
        raise AuthorizationError(
            "You are not assigned to this patient",
            reason_code=reasons.NO_CARE_TEAM_ASSIGNMENT,
            actor_id=str(clinician_id),
            actor_role="clinician",
            target_type="patient",
            target_id=str(patient_id),
        )

    async def _assert_patient_assignment(self, clinician_id: UUID, patient_id: UUID) -> None:
        """Require an active care-team assignment before clinician access."""
        assignment_rows = await self.care_team_repo.find_active_assignment(
            str(clinician_id),
            str(patient_id),
        )
        if not assignment_rows:
            await self._raise_unassigned(clinician_id, patient_id)

    async def _patient_access(self, clinician_id: UUID, patient_id: UUID) -> PatientAccess:
        """The clinician's active links to the patient; none is the care-team denial."""
        access = await asyncio.to_thread(
            self.care_access.for_patient, clinician_id, patient_id, require=False
        )
        if not access:
            await self._raise_unassigned(clinician_id, patient_id)
        return access

    async def _shared_summary(self, clinician_id: UUID, patient_id: UUID) -> dict[str, Any]:
        """The database's shared clinical summary for this clinician and patient."""
        try:
            result = await self._execute(
                self.db.rpc(
                    "shared_clinical_summary",
                    {"p_clinician_id": str(clinician_id), "p_patient_id": str(patient_id)},
                )
            )
        except APIError as exc:
            if exc.code == "42501":
                await self._raise_unassigned(clinician_id, patient_id)
            raise
        return cast(dict[str, Any], result.data if isinstance(result.data, dict) else {})

    async def _get_pending_adr_review_count(
        self, patient_ids: list[UUID], links: ClinicianAccess
    ) -> int:
        """Count draft ADR assessments this clinician may see across their patients.

        A pending assessment is a safety item for every team. A draft one that a team already
        acted on (an information request) belongs to that team only.
        """
        if not patient_ids:
            return 0
        result = await self._execute(
            self.db.table("adr_assessments")
            .select("id, patient_id, reviewed_by, reviewed_by_care_team_id")
            .in_("patient_id", [str(pid) for pid in patient_ids])
            .in_("status", [ADRStatus.DRAFT.value])
        )
        return len(links.keep(cast(list[dict[str, Any]], result.data or []), "adr"))

    async def _get_pending_medwatch_count(
        self, patient_ids: list[UUID], links: ClinicianAccess
    ) -> int:
        """Count this clinician's unapproved, non-discarded MedWatch drafts."""
        if not patient_ids:
            return 0
        result = await self._execute(
            self.db.table("medwatch_drafts")
            .select("id, patient_id, care_team_id")
            .in_("patient_id", [str(pid) for pid in patient_ids])
            .in_("status", ["draft"])
            .is_("discarded_at", "null")
        )
        return len(links.keep(cast(list[dict[str, Any]], result.data or []), "medwatch_draft"))

    async def _build_adherence_series(
        self, patient_id: UUID, activities: ActivityScope, timezone_name: str = "UTC"
    ) -> list[dict[str, Any]]:
        """Build a 30-day daily adherence series, bucketed by the patient's local day."""
        try:
            zone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            zone = ZoneInfo("UTC")
        today = datetime.now(zone).date()
        cutoff = (
            datetime.combine(today - timedelta(days=29), datetime.min.time(), tzinfo=zone)
            .astimezone(UTC)
            .isoformat()
        )
        logs = await self._execute(
            self.db.table("adherence_logs")
            .select("status, target_type, target_id, logged_at")
            .eq("patient_id", str(patient_id))
            .gte("logged_at", cutoff)
        )
        log_data = await asyncio.to_thread(
            activities.keep, cast(list[dict[str, Any]], logs.data or [])
        )

        by_date: dict[str, dict[str, int]] = {}
        for log in log_data:
            try:
                day = (
                    datetime.fromisoformat(str(log["logged_at"]).replace("Z", "+00:00"))
                    .astimezone(zone)
                    .date()
                    .isoformat()
                )
            except (KeyError, TypeError, ValueError):
                continue
            if day not in by_date:
                by_date[day] = {"completed": 0, "total": 0}
            by_date[day]["total"] += 1
            if log.get("status") in {"completed", "taken"}:
                by_date[day]["completed"] += 1

        series = []
        for i in range(29, -1, -1):
            day = (today - timedelta(days=i)).isoformat()
            counts = by_date.get(day, {"completed": 0, "total": 0})
            total = counts["total"]
            completed = counts["completed"]
            score = completed / total if total > 0 else 0.0
            series.append(
                {
                    "date": day,
                    "score": round(score, 3),
                    "completed": completed,
                    "expected": total,
                }
            )

        return series

    async def _compute_obligation_completion_rate(
        self, patient_id: UUID, activities: ActivityScope
    ) -> float:
        """Return 30-day completion rate for obligation adherence logs."""
        cutoff = (datetime.now(UTC) - timedelta(days=30)).isoformat()
        logs = await self._execute(
            self.db.table("adherence_logs")
            .select("status, target_type, target_id")
            .eq("patient_id", str(patient_id))
            .eq("target_type", "obligation")
            .gte("logged_at", cutoff)
        )
        rows = await asyncio.to_thread(activities.keep, cast(list[dict[str, Any]], logs.data or []))
        if not rows:
            return 0.0

        completed = sum(1 for row in rows if row.get("status") == "completed")
        return completed / len(rows)

    def _is_invite_expired(self, expires_at: Any, now: datetime) -> bool:
        """Return True when invite expiry is in the past."""
        if not isinstance(expires_at, str):
            return False

        try:
            return datetime.fromisoformat(expires_at.replace("Z", "+00:00")) <= now
        except ValueError:
            logger.warning("Invalid invite_expires_at value on care_teams row")
            return False

    def _derive_invite_lifecycle_state(
        self,
        *,
        status: str,
        has_patient: bool,
        is_expired: bool,
    ) -> str:
        """Map invite row fields to clinician-facing lifecycle state labels."""
        if status == "pending" and not has_patient and not is_expired:
            return "active"
        if status == "active" and has_patient:
            return "claimed"
        if has_patient and status != "pending":
            return "claimed"
        return "inactive"

    def _last_activity_age_days(self, last_activity: str) -> float | None:
        """Parse an activity string like 'Logged medication 2h ago' into days."""
        match = re.search(r"(\d+)([mhd])\s+ago", last_activity)
        if not match:
            return None

        value = int(match.group(1))
        unit = match.group(2)
        if unit == "m":
            return value / (60 * 24)
        if unit == "h":
            return value / 24
        return float(value)

    async def _execute(
        self,
        query: Any,
        *,
        operation: str = "Supabase query",
        retry_transient: bool = False,
    ) -> Any:
        """Run blocking Supabase execute() off the event loop with shared retry semantics."""
        if callable(query) and not hasattr(query, "execute"):
            return await execute_async(
                self,
                query,
                operation=operation,
                retry_transient=retry_transient,
            )
        return await execute_async(
            self,
            lambda _db: query,
            operation=operation,
            retry_transient=False,
        )
