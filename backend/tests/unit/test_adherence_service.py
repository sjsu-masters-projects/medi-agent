"""Test adherence scoring algorithm — the most complex logic in the backend."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.models.care_plan import ScheduleKind
from app.services.adherence_service import AdherenceService
from app.services.reminder_schedule_service import ReminderScheduleService


class TestStreakCalculation:
    """Tests for _calculate_streak — pure function, no DB."""

    def test_empty_logs_returns_zero(self):
        assert AdherenceService._calculate_streak([], daily_expected=2) == 0

    def test_zero_expected_returns_zero(self):
        logs = [{"status": "completed", "logged_at": "2025-01-15T10:00:00"}]
        assert AdherenceService._calculate_streak(logs, daily_expected=0) == 0

    def test_no_completed_logs_returns_zero(self):
        logs = [{"status": "skipped", "logged_at": "2025-01-15T10:00:00"}]
        assert AdherenceService._calculate_streak(logs, daily_expected=1) == 0


class TestEmptyStats:
    """Tests for _empty_stats — edge case when patient has no meds/obligations."""

    def test_all_scores_zero(self):
        from uuid import uuid4

        stats = AdherenceService._empty_stats(uuid4(), period_days=30)
        assert stats["overall_score"] == 0.0
        assert stats["medication_score"] == 0.0
        assert stats["obligation_score"] == 0.0
        assert stats["current_streak_days"] == 0
        assert stats["total_expected"] == 0
        assert stats["total_completed"] == 0
        assert stats["period_days"] == 30


class _Table:
    """Supabase query chain stub: every builder call returns itself."""

    def __init__(self, data):
        self._data = data

    def __getattr__(self, _name):
        return lambda *_a, **_k: self

    def execute(self):
        return MagicMock(data=self._data)


def _log(target_type, target_id, days_ago, status="taken"):
    day = datetime.now(UTC).date() - timedelta(days=days_ago)
    return {
        "target_type": target_type,
        "target_id": target_id,
        "status": status,
        "logged_at": f"{day.isoformat()}T12:00:00+00:00",
        "scheduled_time": None,
    }


async def _stats(logs, medications, kinds=None, obligations=None, period_days=3):
    tables = {
        "adherence_logs": logs,
        "medications": medications,
        "obligations": obligations or [],
    }
    db = MagicMock()
    db.table.side_effect = lambda name: _Table(tables[name])
    service = AdherenceService(db)
    with (
        patch.object(service, "_get_patient_timezone", AsyncMock(return_value="UTC")),
        patch.object(
            ReminderScheduleService,
            "get_schedule_map_for_patient",
            AsyncMock(return_value={}),
        ),
        patch.object(
            ReminderScheduleService,
            "get_schedule_kinds",
            AsyncMock(return_value=kinds or {}),
        ),
    ):
        return await service.get_stats(uuid4(), period_days=period_days)


ROUTINE = {"id": "m1", "care_plan_item_id": "i1"}
ONGOING = {"id": "m2", "care_plan_item_id": "i2"}
AS_NEEDED = {"id": "m3", "care_plan_item_id": "i3"}
KINDS = {"i2": ScheduleKind.ONGOING, "i3": ScheduleKind.AS_NEEDED}


@pytest.mark.asyncio
class TestUnscheduledKinds:
    async def test_ongoing_and_as_needed_are_not_expected(self):
        logs = [_log("medication", "m1", d) for d in (0, 1, 2)]
        stats = await _stats(logs, [ROUTINE, ONGOING, AS_NEEDED], KINDS)
        assert stats["total_expected"] == 3
        assert stats["total_completed"] == 3
        assert stats["overall_score"] == 1.0
        assert stats["current_streak_days"] == 3

    async def test_as_needed_log_does_not_count_toward_completion(self):
        logs = [_log("medication", "m1", 1), _log("medication", "m3", 0)]
        stats = await _stats(logs, [ROUTINE, AS_NEEDED], KINDS)
        assert stats["total_completed"] == 1
        # Today's only log is the as-needed one, so today is unfinished and skipped.
        assert stats["current_streak_days"] == 1


@pytest.mark.asyncio
class TestStreakRule:
    async def test_yesterday_complete_today_incomplete(self):
        stats = await _stats([_log("medication", "m1", 1)], [ROUTINE])
        assert stats["current_streak_days"] == 1

    async def test_today_and_yesterday_complete(self):
        logs = [_log("medication", "m1", 0), _log("medication", "m1", 1)]
        stats = await _stats(logs, [ROUTINE])
        assert stats["current_streak_days"] == 2

    async def test_yesterday_and_today_incomplete(self):
        stats = await _stats([_log("medication", "m1", 2)], [ROUTINE])
        assert stats["current_streak_days"] == 0

    async def test_today_complete_yesterday_incomplete(self):
        logs = [_log("medication", "m1", 0), _log("medication", "m1", 2)]
        stats = await _stats(logs, [ROUTINE])
        assert stats["current_streak_days"] == 1
