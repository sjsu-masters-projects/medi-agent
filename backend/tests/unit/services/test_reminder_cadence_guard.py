from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.exceptions import ValidationError
from app.models.care_plan import ScheduleKind
from app.services.reminder_schedule_service import (
    DAY_ORDER,
    ReminderScheduleService,
    guidance_for,
    infer_frequency_guidance,
    schedule_matches_frequency,
)


@pytest.mark.parametrize(
    "frequency,times",
    [
        ("Each day before breakfast", ["08:00"]),
        ("with breakfast and dinner", ["08:00", "18:00"]),
    ],
)
def test_explicit_daily_routines_support_matching_reminders(frequency, times):
    assert schedule_matches_frequency({"times_of_day": times, "days_of_week": DAY_ORDER}, frequency)


@pytest.mark.parametrize(
    "frequency",
    ["Twice daily with meals", "twice a day with food", "Dos veces al día con las comidas"],
)
def test_twice_daily_with_food_supports_two_reminders(frequency):
    guidance = infer_frequency_guidance(frequency)
    assert guidance == infer_frequency_guidance("twice daily")
    assert guidance["supports_automatic_reminders"] is True
    assert schedule_matches_frequency(
        {"times_of_day": ["08:00", "18:00"], "days_of_week": DAY_ORDER}, frequency
    )


def test_explicit_weekdays_cannot_be_replaced_with_other_three_days():
    frequency = "Monday, Wednesday, and Friday after dinner"
    schedule = {"times_of_day": ["18:00"], "days_of_week": ["monday", "wednesday", "friday"]}
    assert schedule_matches_frequency(schedule, frequency)
    schedule["days_of_week"] = ["tuesday", "thursday", "saturday"]
    assert not schedule_matches_frequency(schedule, frequency)


@pytest.mark.parametrize(
    "frequency,english",
    [
        ("todos los días", "daily"),
        ("Dos veces al día", "twice daily"),
        ("tres veces al día", "three times daily"),
        ("todos los días antes del desayuno", "each day before breakfast"),
        ("con el desayuno y la cena", "with breakfast and dinner"),
        ("los lunes, miércoles y viernes", "Monday, Wednesday, and Friday"),
        (
            "lunes / miércoles / viernes después de cenar",
            "Monday / Wednesday / Friday after dinner",
        ),
    ],
)
def test_supported_spanish_cadence_matches_english_semantics(frequency, english):
    assert infer_frequency_guidance(frequency) == infer_frequency_guidance(english)


@pytest.mark.parametrize(
    "frequency",
    [
        "diariamente si hay sintomas",
        "después de cada sesión de ejercicio",
        "cada dos semanas",
        "cuatro veces al día",
        "lunes o viernes",
        "según sea necesario",
    ],
)
def test_ambiguous_spanish_is_not_silently_scheduled(frequency):
    assert not infer_frequency_guidance(frequency)["supports_automatic_reminders"]


def test_spanish_interval_still_requires_even_spacing():
    assert schedule_matches_frequency(
        {"times_of_day": ["06:00", "14:00", "22:00"], "days_of_week": DAY_ORDER},
        "cada 8 horas",
    )
    assert not schedule_matches_frequency(
        {"times_of_day": ["08:00", "12:00", "20:00"], "days_of_week": DAY_ORDER},
        "cada 8 horas",
    )


@pytest.mark.parametrize(
    "frequency",
    [
        "biweekly",
        "twice weekly",
        "four times daily",
        "daily after each exercise session",
        "as-needed",
        "as recorded",
    ],
)
def test_unclear_or_event_frequency_is_not_a_routine(frequency):
    assert infer_frequency_guidance(frequency)["supports_automatic_reminders"] is False


@pytest.mark.parametrize(
    "times,valid", [(["06:00", "14:00", "22:00"], True), (["08:00", "12:00", "20:00"], False)]
)
def test_interval_reminders_preserve_the_eight_hour_interval(times, valid):
    assert (
        schedule_matches_frequency(
            {"times_of_day": times, "days_of_week": DAY_ORDER}, "every 8 hours"
        )
        is valid
    )


@pytest.mark.parametrize(
    "times,days",
    [
        (["08:00", "20:00"], DAY_ORDER),
        (["08:00", "08:00"], DAY_ORDER),
        (["08:00"], ["monday"]),
        (["bad"], DAY_ORDER),
    ],
)
def test_legacy_daily_schedule_with_wrong_cadence_is_not_effective(times, days):
    assert (
        schedule_matches_frequency({"times_of_day": times, "days_of_week": days}, "daily") is False
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frequency,days,times",
    [
        ("three times per week", ["monday", "wednesday"], ["08:00"]),
        ("three times per week", ["monday", "wednesday", "friday"], ["08:00", "20:00"]),
        ("twice daily", ["monday"], ["08:00", "20:00"]),
        (
            "twice daily",
            ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"],
            ["08:00"],
        ),
        ("as needed", ["monday"], ["08:00"]),
        ("as-needed rescue use", ["monday"], ["08:00"]),
        ("as recorded", ["monday"], ["08:00"]),
        ("", ["monday"], ["08:00"]),
        ("once after each walking session", ["monday"], ["08:00"]),
        ("after walking daily", ["monday"], ["08:00"]),
    ],
)
async def test_reminder_preferences_cannot_reduce_or_increase_known_cadence(frequency, days, times):
    db = MagicMock()
    service = ReminderScheduleService(db)
    service._assert_target_belongs_to_patient = AsyncMock(
        return_value={"id": "target", "frequency": frequency}
    )
    with pytest.raises(ValidationError):
        await service.upsert_schedule(
            "patient",
            "obligation",
            "target",
            {"timezone": "America/Los_Angeles", "days_of_week": days, "times_of_day": times},
        )
    db.table.assert_not_called()


@pytest.mark.asyncio
async def test_matching_three_day_schedule_is_saved(monkeypatch):
    service = ReminderScheduleService(MagicMock())
    service._assert_target_belongs_to_patient = AsyncMock(
        return_value={"id": "target", "frequency": "three times per week"}
    )
    service.get_schedule_map_for_patient = AsyncMock(return_value={})
    execute = AsyncMock(return_value=MagicMock(data=[{"id": "schedule"}]))
    monkeypatch.setattr("app.services.reminder_schedule_service.execute_async", execute)
    result = await service.upsert_schedule(
        "patient",
        "obligation",
        "target",
        {
            "timezone": "America/Los_Angeles",
            "days_of_week": ["monday", "wednesday", "friday"],
            "times_of_day": ["08:00"],
        },
    )
    assert result["id"] == "schedule"
    execute.assert_awaited_once()


@pytest.mark.parametrize(
    "frequency,canonical",
    [
        ("at bedtime", "before bed"),
        ("Nightly", "before bed"),
        ("once daily at bedtime", "before bed"),
        ("every night", "before bed"),
        ("al acostarte", "before bed"),
        ("todas las noches", "before bed"),
        ("every morning", "every morning"),
        ("each morning", "every morning"),
        ("cada mañana", "every morning"),
    ],
)
def test_a_named_time_of_day_is_a_once_daily_routine(frequency, canonical):
    guidance = infer_frequency_guidance(frequency)
    assert guidance == infer_frequency_guidance(canonical)
    assert guidance["supports_automatic_reminders"] is True
    assert guidance["recommended_times_per_day"] == 1
    assert guidance["recommended_days_per_week"] == 7
    assert schedule_matches_frequency(
        {"times_of_day": ["21:30"], "days_of_week": DAY_ORDER}, frequency
    )
    assert not schedule_matches_frequency(
        {"times_of_day": ["08:00", "21:30"], "days_of_week": DAY_ORDER}, frequency
    )


@pytest.mark.parametrize(
    "frequency", ["morning and night", "every other night", "at night as needed"]
)
def test_time_of_day_phrases_that_are_not_once_daily_stay_unclear(frequency):
    assert infer_frequency_guidance(frequency)["supports_automatic_reminders"] is False


@pytest.mark.parametrize(
    "frequency",
    [
        "Every 6 hours as needed for pain",
        "PRN",
        "take prn",
        "Según sea necesario",
        "segun sea necesario",
    ],
)
def test_is_as_needed_true(frequency):
    from app.services.reminder_schedule_service import is_as_needed

    assert is_as_needed(frequency) is True


@pytest.mark.parametrize(
    "frequency", ["", "twice daily", "Dos veces al día", "every 8 hours", "improved"]
)
def test_is_as_needed_false(frequency):
    from app.services.reminder_schedule_service import is_as_needed

    assert is_as_needed(frequency) is False


ONGOING_TEXT = "This is an ongoing instruction. It doesn't need a reminder."


@pytest.mark.parametrize("frequency", ["", "twice daily", "Always", "as needed"])
def test_guidance_for_ongoing_ignores_frequency_text(frequency):
    guidance = guidance_for(frequency, ScheduleKind.ONGOING)
    assert guidance == {
        "supports_automatic_reminders": False,
        "recommended_times_per_day": 0,
        "recommended_days_per_week": None,
        "guidance_text": ONGOING_TEXT,
    }


@pytest.mark.parametrize("frequency", ["", "twice daily", "Always"])
def test_guidance_for_as_needed_ignores_frequency_text(frequency):
    guidance = guidance_for(frequency, ScheduleKind.AS_NEEDED)
    assert guidance["supports_automatic_reminders"] is False
    assert guidance["recommended_times_per_day"] == 0
    assert guidance["guidance_text"] == infer_frequency_guidance("as needed")["guidance_text"]


@pytest.mark.parametrize("frequency", ["twice daily", "Always", "as needed", ""])
def test_guidance_for_routine_is_the_frequency_guidance(frequency):
    assert guidance_for(frequency) == infer_frequency_guidance(frequency)
    assert guidance_for(frequency, ScheduleKind.ROUTINE) == infer_frequency_guidance(frequency)


def test_a_stored_reminder_does_not_match_an_ongoing_or_as_needed_item():
    schedule = {"times_of_day": ["08:00", "20:00"], "days_of_week": DAY_ORDER}
    assert schedule_matches_frequency(schedule, "twice daily")
    assert not schedule_matches_frequency(schedule, "twice daily", ScheduleKind.ONGOING)
    assert not schedule_matches_frequency(schedule, "twice daily", ScheduleKind.AS_NEEDED)


def _service_with_kinds(monkeypatch, rows):
    service = ReminderScheduleService(MagicMock())
    execute = AsyncMock(return_value=MagicMock(data=rows))
    monkeypatch.setattr("app.services.reminder_schedule_service.execute_async", execute)
    return service, execute


@pytest.mark.asyncio
async def test_list_targets_uses_stored_kind_in_one_item_query(monkeypatch):
    meds = [
        {
            "id": "m1",
            "name": "A",
            "dosage": "1",
            "frequency": "twice daily",
            "care_plan_item_id": "i1",
        },
        {
            "id": "m2",
            "name": "B",
            "dosage": "1",
            "frequency": "twice daily",
            "care_plan_item_id": None,
        },
    ]
    obls = [
        {
            "id": "o1",
            "description": "Avoid ibuprofen",
            "frequency": "daily",
            "care_plan_item_id": "i2",
        }
    ]
    service, execute = _service_with_kinds(
        monkeypatch,
        [
            {"id": "i1", "schedule": {"kind": "ongoing"}},
            {"id": "i2", "schedule": {"kind": "bogus"}},
        ],
    )
    service._get_patient = AsyncMock(return_value={"preferred_language": "en-US"})
    service.get_schedule_map_for_patient = AsyncMock(return_value={})
    service._get_provider_name_map = AsyncMock(return_value={})
    service._get_active_targets = AsyncMock(return_value=(meds, obls))
    targets = {t["target_id"]: t for t in await service.list_targets_for_patient("p")}
    assert targets["m1"]["guidance"]["guidance_text"] == ONGOING_TEXT
    assert targets["m2"]["guidance"]["supports_automatic_reminders"] is True
    assert targets["o1"]["guidance"]["supports_automatic_reminders"] is True
    execute.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ongoing", "as_needed"])
async def test_saving_a_reminder_for_a_non_routine_item_is_rejected(monkeypatch, kind):
    service, execute = _service_with_kinds(monkeypatch, [{"id": "i1", "schedule": {"kind": kind}}])
    service._assert_target_belongs_to_patient = AsyncMock(
        return_value={"id": "t", "frequency": "twice daily", "care_plan_item_id": "i1"}
    )
    with pytest.raises(ValidationError):
        await service.upsert_schedule(
            "p",
            "obligation",
            "t",
            {"timezone": "UTC", "days_of_week": DAY_ORDER, "times_of_day": ["08:00", "20:00"]},
        )
    execute.assert_awaited_once()
