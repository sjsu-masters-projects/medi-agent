"""LOC-003: the clinician's note on a visit offer, in the patient's language.

An offer note is clinician-written text the patient reads, so it follows the care-team
message rule: when the patient reads another language the clinician previews the patient's
wording with an English back-translation and confirms it before the offer is sent. The
confirmed wording is stored with the offer (``message_translations``, source
``appointment_offer``, keyed by the offer's ``proposal_group_id``). Nothing is translated on
a read, and the original note stays the record.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, cast

from supabase import Client

from app.core.exceptions import ValidationError
from app.models.care_conversation import ConfirmedTranslation
from app.models.enums import Language, coerce_locale
from app.services.message_translation import (
    back_translate_message,
    is_failure_marker,
    translate_message,
)
from app.services.translation_guards import guard_failure, same_language_negation_changed
from app.utils.localization import detect_locale

logger = logging.getLogger(__name__)

SOURCE_TABLE = "appointment_offer"
_STUB_MODEL = "offline-translation-stub"


class AppointmentOfferTranslation:
    def __init__(self, db: Client) -> None:
        self.db = db

    async def _patient_context(self, patient_id: str) -> tuple[str, list[str]]:
        """The patient's language and active medication names (a translation must keep them)."""

        def read() -> tuple[str, list[str]]:
            patients = cast(
                list[dict[str, Any]],
                self.db.table("patients")
                .select("preferred_language")
                .eq("id", patient_id)
                .limit(1)
                .execute()
                .data
                or [],
            )
            locale = coerce_locale(patients[0].get("preferred_language") if patients else None)
            meds = cast(
                list[dict[str, Any]],
                self.db.table("medications")
                .select("name")
                .eq("patient_id", patient_id)
                .eq("is_active", True)
                .execute()
                .data
                or [],
            )
            return locale.value, [str(row["name"]) for row in meds if row.get("name")]

        try:
            return await asyncio.to_thread(read)
        except Exception:
            logger.warning("Could not read the patient's language for an offer", exc_info=False)
            return Language.EN.value, []

    async def preview(self, patient_id: str, reason: str) -> dict[str, Any]:
        """The wording the patient will read, with its back-translation. Nothing is stored."""
        target_locale, protected = await self._patient_context(patient_id)
        text = reason.strip()
        result: dict[str, Any] = {
            "needed": False,
            "target_locale": target_locale,
            "translation": None,
            "back_translation": None,
            "guard_passed": None,
            "guard_failure_code": None,
            "model_id": None,
        }
        source_locale = detect_locale(text) or Language.EN.value
        if not text or source_locale == target_locale:
            return result
        result["needed"] = True
        try:
            translation, guard_passed, failure_code, model_id = await translate_message(
                text, source_locale, target_locale, protected
            )
        except Exception:
            logger.warning("Offer note preview translation failed", exc_info=False)
            return result
        result.update(
            translation=translation,
            guard_passed=guard_passed,
            guard_failure_code=failure_code,
            model_id=model_id,
        )
        if not guard_passed:
            return result
        try:
            result["back_translation"] = await back_translate_message(
                translation, target_locale, source_locale, protected
            )
            if source_locale == "en-US" and same_language_negation_changed(
                text, result["back_translation"]
            ):
                result.update(
                    back_translation=None, guard_passed=False, guard_failure_code="negation_changed"
                )
        except Exception:
            logger.warning("Offer note back-translation failed", exc_info=False)
        return result

    async def validate_confirmed(
        self, patient_id: str, reason: str, confirmed: ConfirmedTranslation
    ) -> str:
        """Re-run the guards on the exact wording; return the note's source locale."""
        if confirmed.model_id == _STUB_MODEL:
            raise ValidationError(
                "Offline stub wording cannot be sent as confirmed patient wording"
            )
        source_locale = detect_locale(reason) or Language.EN.value
        patient_locale, protected = await self._patient_context(patient_id)
        if confirmed.locale == source_locale or confirmed.locale.value != patient_locale:
            raise ValidationError("A confirmed translation must be in the patient's language")
        if guard_failure(reason, confirmed.text, protected):
            raise ValidationError(
                "The confirmed translation no longer matches the note. Preview it again."
            )
        return source_locale

    async def attach_for_patient(self, rows: list[dict[str, Any]], patient_id: str) -> None:
        """Add the stored wording in the patient's language to their own offer rows."""
        wanted = [r for r in rows if r.get("reason") and r.get("proposal_group_id")]
        for row in rows:
            row["reason_locale"] = detect_locale(str(row["reason"])) if row.get("reason") else None
        if not wanted:
            return
        locale, _ = await self._patient_context(patient_id)
        groups = sorted({str(r["proposal_group_id"]) for r in wanted})

        def read() -> list[dict[str, Any]]:
            return cast(
                list[dict[str, Any]],
                self.db.table("message_translations")
                .select(
                    "source_message_id, translated_text, guard_passed, guard_failure_code, "
                    "model_id, target_locale"
                )
                .eq("source_table", SOURCE_TABLE)
                .in_("source_message_id", groups)
                .eq("target_locale", locale)
                .execute()
                .data
                or [],
            )

        try:
            stored = await asyncio.to_thread(read)
        except Exception:
            logger.warning("Offer note translations unavailable", exc_info=False)
            return
        shown = {
            str(t["source_message_id"]): t
            for t in stored
            if t.get("guard_passed") and not is_failure_marker(t)
        }
        for row in wanted:
            found = shown.get(str(row["proposal_group_id"]))
            if found:
                row["reason_translation"] = found["translated_text"]
                row["reason_translation_locale"] = found["target_locale"]
                row["reason_translation_model_id"] = found.get("model_id")

    async def forget(self, proposal_group_id: str) -> None:
        """Drop an offer's stored wording, because the note it translates was edited."""

        def delete() -> Any:
            return (
                self.db.table("message_translations")
                .delete()
                .eq("source_table", SOURCE_TABLE)
                .eq("source_message_id", proposal_group_id)
                .execute()
            )

        await asyncio.to_thread(delete)
