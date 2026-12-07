"""Active medicines a patient may tap to answer the product and concomitant questions.

The list is offered for the patient to confirm; it never becomes an answer by itself. A
tapped answer is rebuilt here from the current active record, so the browser cannot supply
the value, and an id that is no longer the patient's active medicine is rejected.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

import httpx
from postgrest.exceptions import APIError
from supabase import Client

from app.core.exceptions import ValidationError
from app.services.frequency_labels import localized_frequency

LIST_LIMIT = 8
_COLUMNS = "id,name,dosage,frequency,route,patient_wording"
_ROUTES = {
    "oral": ("By mouth", "Por la boca"),
    "topical": ("On the skin", "Sobre la piel"),
    "inhaled": ("Inhaled", "Inhalado"),
    "iv": ("Into a vein (IV)", "En la vena (IV)"),
    "im": ("Injection into a muscle", "Inyección en el músculo"),
    "subcutaneous": ("Injection under the skin", "Inyección debajo de la piel"),
}
_ROUTES_EN = {spanish: english for english, spanish in _ROUTES.values()}


async def active_medications(
    db: Client, patient_id: str, ids: list[str] | None = None
) -> list[dict[str, Any]]:
    """The patient's own active medicines by name: the first eight, or exactly ``ids``."""
    query = (
        db.table("medications")
        .select(_COLUMNS)
        .eq("patient_id", patient_id)
        .eq("is_active", True)
        .order("name")
    )
    query = query.in_("id", ids) if ids is not None else query.limit(LIST_LIMIT)
    try:
        result = await asyncio.wait_for(asyncio.to_thread(query.execute), timeout=8)
    except (TimeoutError, OSError, httpx.TransportError, APIError):
        raise ValidationError(
            "Medication list unavailable", code="INTAKE_PERSISTENCE_UNAVAILABLE"
        ) from None
    return cast(list[dict[str, Any]], result.data or [])


def display_frequency(medication: dict[str, Any], locale: str) -> str:
    """Reviewed wording for the locale, else a recognised phrase translated, else the record."""
    wording = cast(dict[str, Any], medication.get("patient_wording") or {}).get(locale) or {}
    raw = str(medication.get("frequency") or "").strip()
    return str(wording.get("frequency") or "").strip() or (
        localized_frequency(raw, locale) or raw if raw else ""
    )


def _parts(medication: dict[str, Any], locale: str) -> dict[str, str]:
    spanish = locale == "es-MX"
    frequency = display_frequency(medication, locale)
    route = _ROUTES.get(str(medication.get("route") or ""))
    parts = {
        "name": str(medication.get("name") or "").strip(),
        "strength": str(medication.get("dosage") or "").strip(),
        "dose": frequency,
        "route": route[1 if spanish else 0] if route else "",
    }
    return {key: value for key, value in parts.items() if value}


def english_part(part: str) -> str:
    """The en-US wording of a route or cadence label built here for es-MX, else ``part``.

    Only an exact label this module would have written maps; anything else stays as recorded.
    """
    if part in _ROUTES_EN:
        return _ROUTES_EN[part]
    if localized_frequency(part, "es-MX") == part:
        return localized_frequency(part, "en-US") or part
    return part


def label(medication: dict[str, Any], locale: str) -> str:
    """Name, dosage, frequency and route joined by " · ", leaving out unknown parts."""
    return " · ".join(_parts(medication, locale).values())


def listed(medications: list[dict[str, Any]], locale: str) -> list[dict[str, str]]:
    return [
        {"id": str(m["id"]), "name": str(m.get("name") or ""), "label": label(m, locale)}
        for m in medications
    ]


def record_value(
    question_id: str,
    medication_ids: list[str],
    addition: str,
    medications: list[dict[str, Any]],
    locale: str,
) -> Any:
    """Rebuild the answer from current records; stale or foreign ids are one error."""
    by_id = {str(m["id"]): m for m in medications}
    if any(medication_id not in by_id for medication_id in medication_ids):
        raise ValidationError(
            "That medicine is no longer on your list", code="INTAKE_CANDIDATE_STALE"
        )
    chosen = [by_id[medication_id] for medication_id in medication_ids]
    added = addition.strip()
    if question_id == "product" and len(chosen) == 1 and not added:
        return {"concern": True, **_parts(chosen[0], locale)}
    if question_id == "concomitant" and (chosen or added):
        return "; ".join([label(m, locale) for m in chosen] + ([added] if added else []))
    raise ValidationError("Invalid answer", code="INTAKE_ANSWER_INVALID")
