"""Tests for Feed service."""

from datetime import UTC, date, datetime
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest

from app.services.feed_service import FeedService


@pytest.mark.parametrize("target_type", ["medication", "obligation"])
@pytest.mark.parametrize(
    "frequency",
    [
        "Monday / Wednesday / Friday after dinner",
        "Monday, Wednesday, and Friday after dinner",
        "los lunes, miércoles y viernes",
        "lunes / miércoles / viernes después de cenar",
    ],
)
@pytest.mark.parametrize("day, expected", [(date(2026, 10, 8), 0), (date(2026, 10, 9), 1)])
def test_explicit_weekdays_apply_without_reminders(
    feed_service, target_type, frequency, day, expected
):
    target = {
        "id": "weekday-target",
        "name": "Synthetic item",
        "dosage": "test",
        "description": "Synthetic activity",
        "frequency": frequency,
    }
    renderer = (
        feed_service._medications_to_tasks
        if target_type == "medication"
        else feed_service._obligations_to_tasks
    )
    assert len(renderer([target], day)) == expected


@pytest.mark.parametrize("target_type", ["medication", "obligation"])
def test_invalid_reminder_cannot_bypass_prescribed_weekdays(feed_service, target_type):
    target = {
        "id": "weekday-target",
        "name": "Synthetic item",
        "dosage": "test",
        "description": "Synthetic activity",
        "frequency": "Monday / Wednesday / Friday after dinner",
    }
    schedule = {
        "timezone": "America/Los_Angeles",
        "times_of_day": ["18:00"],
        "days_of_week": ["thursday"],
        "is_enabled": True,
    }
    renderer = (
        feed_service._medications_to_tasks
        if target_type == "medication"
        else feed_service._obligations_to_tasks
    )
    assert renderer([target], date(2026, 10, 8), {(target_type, target["id"]): schedule}) == []


@pytest.mark.parametrize("target_type", ["medication", "obligation"])
@pytest.mark.parametrize(
    "frequency", ["as-needed", "as recorded", "once after each walking session", ""]
)
def test_unsafe_legacy_reminder_does_not_create_due_occurrences(
    feed_service, target_type, frequency
):
    target = {
        "id": "target",
        "name": "Synthetic item",
        "dosage": "test",
        "description": "Synthetic activity",
        "frequency": frequency,
    }
    schedule = {
        "timezone": "UTC",
        "times_of_day": ["08:00", "20:00"],
        "days_of_week": ["monday"],
        "is_enabled": True,
    }
    renderer = (
        feed_service._medications_to_tasks
        if target_type == "medication"
        else feed_service._obligations_to_tasks
    )
    tasks = renderer([target], date(2026, 9, 28), {(target_type, "target"): schedule})
    assert len(tasks) == 1
    assert tasks[0]["scheduled_at"] is None
    assert tasks[0]["requires_schedule_configuration"] is False


@pytest.mark.parametrize("value", ["08:00", "not-a-timestamp", "2026-10-01T08:00:00"])
def test_legacy_occurrence_keys_remain_exact(value):
    assert FeedService._occurrence_key(value) == value


def test_current_plan_projections_excludes_removed_unapproved_and_out_of_range_items(feed_service):
    today = date(2026, 9, 29)
    visible = feed_service._current_plan_projections(
        [
            {"id": "legacy", "care_plan_item_id": None},
            {"id": "approved", "care_plan_item_id": "current"},
            {"id": "expired", "care_plan_item_id": "expired"},
            {"id": "unapproved", "care_plan_item_id": "missing"},
        ],
        {
            "current": {
                "version_number": 2,
                "category": "monitoring",
                "schedule": {"start_date": "2026-09-01", "end_date": "2026-10-01"},
            },
            "expired": {
                "version_number": 1,
                "category": "movement",
                "schedule": {"end_date": "2026-09-28"},
            },
        },
        today,
    )

    assert [row["id"] for row in visible] == ["legacy", "approved"]
    assert visible[1]["care_plan"] == {
        "version_number": 2,
        "category": "monitoring",
        "effective_start_date": "2026-09-01",
        "effective_end_date": "2026-10-01",
    }


def test_current_plan_projections_excludes_malformed_effective_dates(feed_service):
    visible = feed_service._current_plan_projections(
        [{"id": "unsafe", "care_plan_item_id": "current"}],
        {
            "current": {
                "version_number": 1,
                "category": "other",
                "schedule": {"start_date": "not-a-date"},
            }
        },
        date(2026, 9, 29),
    )

    assert visible == []


@pytest.fixture
def mock_supabase_client():
    """Create a mock Supabase client."""
    client = MagicMock()
    client.table = MagicMock()
    return client


@pytest.fixture
def feed_service(mock_supabase_client):
    """Create FeedService instance with mocked client."""
    return FeedService(db=mock_supabase_client)


# ── Helper Data Fixtures ──────────────────────────────────────


@pytest.fixture
def sample_medication():
    """Sample medication data."""
    return {
        "id": str(uuid4()),
        "name": "Ibuprofen",
        "dosage": "200mg",
        "frequency": "twice daily",
        "instructions": "Take with food",
        "care_teams": {
            "id": str(uuid4()),
            "clinicians": {
                "id": str(uuid4()),
                "first_name": "Jane",
                "last_name": "Smith",
                "specialty": "Primary Care",
                "clinic_name": "Health Clinic",
            },
        },
    }


@pytest.fixture
def sample_obligation():
    """Sample obligation data."""
    return {
        "id": str(uuid4()),
        "description": "Morning walk",
        "frequency": "daily",
        "care_teams": {
            "id": str(uuid4()),
            "clinicians": {
                "id": str(uuid4()),
                "first_name": "John",
                "last_name": "Doe",
                "specialty": "Cardiology",
                "clinic_name": "Heart Center",
            },
        },
    }


@pytest.fixture
def sample_adherence_log():
    """Sample adherence log data."""
    return {
        "target_id": str(uuid4()),
        "target_type": "medication",
        "status": "completed",
        "logged_at": "2024-01-15T08:15:00Z",
        "scheduled_time": "08:00:00",
    }


# ── _build_adherence_map Tests ────────────────────────────────


def test_build_adherence_map_empty_logs(feed_service):
    """Test building adherence map with empty logs."""
    result = feed_service._build_adherence_map([])
    assert result == {}


@pytest.mark.parametrize(
    "timestamp",
    ["2026-10-01T15:00:00Z", "2026-10-01T15:00:00.000+00:00", "2026-10-01T08:00:00-07:00"],
)
def test_saved_scheduled_completion_survives_timestamp_serialization(feed_service, timestamp):
    logs = [
        {
            "target_type": "obligation",
            "target_id": "walk",
            "scheduled_time": timestamp,
            "logged_at": "2026-10-01T15:01:00+00:00",
            "status": "completed",
        }
    ]
    occurrences, _ = feed_service._build_adherence_maps(logs)
    tasks = feed_service._scheduled_tasks_for_item(
        target_type="obligation",
        target={"id": "walk", "description": "Walk", "frequency": "daily"},
        target_date=date(2026, 10, 1),
        schedule={
            "timezone": "America/Los_Angeles",
            "times_of_day": ["08:00"],
            "days_of_week": ["thursday"],
        },
        adherence_occurrence_map=occurrences,
    )
    assert tasks[0]["status"] == "completed"


def test_build_adherence_map_single_log(feed_service, sample_adherence_log):
    """Test building adherence map with single log."""
    result = feed_service._build_adherence_map([sample_adherence_log])

    key = (sample_adherence_log["target_type"], sample_adherence_log["target_id"])
    assert key in result
    assert result[key] == sample_adherence_log


def test_build_adherence_map_multiple_logs_same_target(feed_service):
    """Test building adherence map keeps most recent log for same target."""
    target_id = str(uuid4())
    older_log = {
        "target_id": target_id,
        "target_type": "medication",
        "status": "pending",
        "logged_at": "2024-01-15T08:00:00Z",
        "scheduled_time": "08:00:00",
    }
    newer_log = {
        "target_id": target_id,
        "target_type": "medication",
        "status": "completed",
        "logged_at": "2024-01-15T08:15:00Z",
        "scheduled_time": "08:00:00",
    }

    result = feed_service._build_adherence_map([older_log, newer_log])

    key = ("medication", target_id)
    assert result[key] == newer_log


def test_build_adherence_map_multiple_logs_same_target_reverse_order(feed_service):
    """Test adherence map uses most recent log even if newer log appears first."""
    target_id = str(uuid4())
    older_log = {
        "target_id": target_id,
        "target_type": "medication",
        "status": "pending",
        "logged_at": "2024-01-15T08:00:00Z",
        "scheduled_time": "08:00:00",
    }
    newer_log = {
        "target_id": target_id,
        "target_type": "medication",
        "status": "completed",
        "logged_at": "2024-01-15T08:15:00Z",
        "scheduled_time": "08:00:00",
    }
    result = feed_service._build_adherence_map([newer_log, older_log])
    key = ("medication", target_id)
    assert result[key] == newer_log


def test_build_adherence_map_different_target_types(feed_service):
    """Test building adherence map with different target types."""
    med_id = str(uuid4())
    obl_id = str(uuid4())

    med_log = {
        "target_id": med_id,
        "target_type": "medication",
        "status": "completed",
        "logged_at": "2024-01-15T08:15:00Z",
        "scheduled_time": "08:00:00",
    }
    obl_log = {
        "target_id": obl_id,
        "target_type": "obligation",
        "status": "pending",
        "logged_at": "2024-01-15T07:00:00Z",
        "scheduled_time": "07:00:00",
    }

    result = feed_service._build_adherence_map([med_log, obl_log])

    assert ("medication", med_id) in result
    assert ("obligation", obl_id) in result
    assert len(result) == 2


# ── _determine_status Tests ───────────────────────────────────


def test_determine_status_no_adherence(feed_service):
    """Test status determination with no adherence log."""
    result = feed_service._determine_status(None)
    assert result == "pending"


def test_determine_status_completed(feed_service):
    """Test status determination with completed status."""
    adherence = {"status": "completed"}
    result = feed_service._determine_status(adherence)
    assert result == "completed"


def test_determine_status_taken(feed_service):
    """Test status determination with taken status."""
    adherence = {"status": "taken"}
    result = feed_service._determine_status(adherence)
    assert result == "completed"


def test_determine_status_skipped(feed_service):
    """Test status determination with skipped status."""
    adherence = {"status": "skipped"}
    result = feed_service._determine_status(adherence)
    assert result == "skipped"


def test_determine_status_other(feed_service):
    """Test status determination with other status."""
    adherence = {"status": "unknown"}
    result = feed_service._determine_status(adherence)
    assert result == "pending"


# ── _extract_provider Tests ───────────────────────────────────


def test_extract_provider_none(feed_service):
    """Test provider extraction with None care_teams."""
    result = feed_service._extract_provider(None)
    assert result is None


def test_extract_provider_no_clinician(feed_service):
    """Test provider extraction with care_teams but no clinician."""
    care_teams = {"id": str(uuid4())}
    result = feed_service._extract_provider(care_teams)
    assert result is None


def test_extract_provider_complete_data(feed_service):
    """Test provider extraction with complete data."""
    clinician_id = str(uuid4())
    care_teams = {
        "id": str(uuid4()),
        "clinicians": {
            "id": clinician_id,
            "first_name": "Jane",
            "last_name": "Smith",
            "specialty": "Primary Care",
            # The clinician's default clinic is ignored; the link's clinic is the one shown.
            "clinic_name": "Default Clinic",
        },
        "clinics": {"display_name": "Health Clinic"},
    }

    result = feed_service._extract_provider(care_teams)

    assert result is not None
    assert result["id"] == clinician_id
    assert result["name"] == "Dr. Jane Smith"
    assert result["specialty"] == "Primary Care"
    assert result["clinic_name"] == "Health Clinic"


# ── _medications_to_tasks Tests ───────────────────────────────


def test_medications_to_tasks_no_adherence(feed_service, sample_medication):
    """Test medication transformation with no adherence."""
    result = feed_service._medications_to_tasks([sample_medication], {})

    assert len(result) == 1
    task = result[0]
    assert task["type"] == "medication"
    assert task["target_id"] == sample_medication["id"]
    assert task["name"] == "Ibuprofen 200mg"
    assert task["description"] == "Take with food"
    assert task["frequency"] == "twice daily"
    assert task["status"] == "pending"
    assert task["completed_at"] is None
    assert task["scheduled_time"] is None
    assert task["provider"] is not None
    assert task["provider"]["name"] == "Dr. Jane Smith"


def test_medications_to_tasks_with_completed_adherence(feed_service, sample_medication):
    """Test medication transformation with completed adherence."""
    adherence_log = {
        "target_id": sample_medication["id"],
        "target_type": "medication",
        "status": "completed",
        "logged_at": "2024-01-15T08:15:00Z",
        "scheduled_time": "08:00:00",
    }
    adherence_map = {("medication", sample_medication["id"]): adherence_log}

    result = feed_service._medications_to_tasks([sample_medication], adherence_map)

    assert len(result) == 1
    task = result[0]
    assert task["status"] == "completed"
    assert task["completed_at"] == "2024-01-15T08:15:00Z"
    assert task["scheduled_time"] == "08:00:00"


def test_medications_to_tasks_null_provider(feed_service):
    """Test medication transformation with null provider."""
    medication = {
        "id": str(uuid4()),
        "name": "Aspirin",
        "dosage": "81mg",
        "frequency": "daily",
        "instructions": None,
        "care_teams": None,
    }

    result = feed_service._medications_to_tasks([medication], {})

    assert len(result) == 1
    task = result[0]
    assert task["provider"] is None


# ── _obligations_to_tasks Tests ───────────────────────────────


def test_obligations_to_tasks_no_adherence(feed_service, sample_obligation):
    """Test obligation transformation with no adherence."""
    result = feed_service._obligations_to_tasks([sample_obligation], {})

    assert len(result) == 1
    task = result[0]
    assert task["type"] == "obligation"
    assert task["target_id"] == sample_obligation["id"]
    assert task["name"] == "Morning walk"
    assert task["description"] is None
    assert task["frequency"] == "daily"
    assert task["status"] == "pending"
    assert task["provider"] is not None
    assert task["provider"]["name"] == "Dr. John Doe"


def test_obligations_to_tasks_with_skipped_adherence(feed_service, sample_obligation):
    """Test obligation transformation with skipped adherence."""
    adherence_log = {
        "target_id": sample_obligation["id"],
        "target_type": "obligation",
        "status": "skipped",
        "logged_at": "2024-01-15T07:00:00Z",
        "scheduled_time": "07:00:00",
    }
    adherence_map = {("obligation", sample_obligation["id"]): adherence_log}

    result = feed_service._obligations_to_tasks([sample_obligation], adherence_map)

    assert len(result) == 1
    task = result[0]
    assert task["status"] == "skipped"


# ── _calculate_summary Tests ──────────────────────────────────


def test_calculate_summary_empty_tasks(feed_service):
    """Test summary calculation with empty tasks."""
    result = feed_service._calculate_summary([])

    assert result["total"] == 0
    assert result["completed"] == 0
    assert result["pending"] == 0
    assert result["skipped"] == 0
    assert result["missed"] == 0


def test_calculate_summary_mixed_statuses(feed_service):
    """Test summary calculation with various task statuses."""
    tasks = [
        {"status": "completed"},
        {"status": "completed"},
        {"status": "pending"},
        {"status": "pending"},
        {"status": "skipped"},
        {"status": "missed"},
    ]

    result = feed_service._calculate_summary(tasks)

    assert result["total"] == 6
    assert result["completed"] == 2
    assert result["pending"] == 2
    assert result["skipped"] == 1
    assert result["missed"] == 1


def test_calculate_summary_all_completed(feed_service):
    """Test summary calculation with all completed tasks."""
    tasks = [
        {"status": "completed"},
        {"status": "completed"},
        {"status": "completed"},
    ]

    result = feed_service._calculate_summary(tasks)

    assert result["total"] == 3
    assert result["completed"] == 3
    assert result["pending"] == 0
    assert result["skipped"] == 0
    assert result["missed"] == 0


# ── get_today Integration Tests ───────────────────────────────


@pytest.mark.asyncio
async def test_get_today_empty_feed(feed_service, mock_supabase_client):
    """Test get_today with no medications or obligations."""
    # Mock empty responses
    mock_result = Mock()
    mock_result.data = []

    mock_table = Mock()
    mock_table.select.return_value = mock_table
    mock_table.eq.return_value = mock_table
    mock_table.gte.return_value = mock_table
    mock_table.lt.return_value = mock_table
    mock_table.execute.return_value = mock_result

    mock_supabase_client.table.return_value = mock_table

    patient_id = uuid4()
    result = await feed_service.get_today(patient_id)

    assert result["date"] == datetime.now(UTC).date().isoformat()
    assert result["timezone"] == "UTC"
    assert result["tasks"] == []
    assert result["summary"]["total"] == 0

    # The feed also checks plan-item approval/effective state before returning projections.
    assert mock_supabase_client.table.call_count == 6
    assert mock_table.select.call_count == 6
    mock_table.eq.assert_any_call("patient_id", str(patient_id))
    assert mock_table.gte.call_count == 1
    assert mock_table.lt.call_count == 1


@pytest.mark.asyncio
async def test_get_today_with_custom_date(feed_service, mock_supabase_client):
    """Test get_today with custom date parameter."""
    # Mock empty responses
    mock_result = Mock()
    mock_result.data = []

    mock_table = Mock()
    mock_table.select.return_value = mock_table
    mock_table.eq.return_value = mock_table
    mock_table.gte.return_value = mock_table
    mock_table.lt.return_value = mock_table
    mock_table.execute.return_value = mock_result

    mock_supabase_client.table.return_value = mock_table

    patient_id = uuid4()
    target_date = date(2024, 1, 15)
    result = await feed_service.get_today(patient_id, target_date=target_date)

    assert result["date"] == "2024-01-15"


@pytest.mark.asyncio
async def test_get_today_with_timezone(feed_service, mock_supabase_client):
    """Test get_today with custom timezone."""
    # Mock empty responses
    mock_result = Mock()
    mock_result.data = []

    mock_table = Mock()
    mock_table.select.return_value = mock_table
    mock_table.eq.return_value = mock_table
    mock_table.gte.return_value = mock_table
    mock_table.lt.return_value = mock_table
    mock_table.execute.return_value = mock_result

    mock_supabase_client.table.return_value = mock_table

    patient_id = uuid4()
    result = await feed_service.get_today(patient_id, timezone="America/New_York")

    assert result["timezone"] == "America/New_York"

    # The patient's saved language is read even when the timezone is supplied.
    assert mock_supabase_client.table.call_count == 5
    assert mock_table.select.call_count == 5
    mock_table.eq.assert_any_call("patient_id", str(patient_id))
    assert mock_table.gte.call_count == 1
    assert mock_table.lt.call_count == 1


# ── schedule kind flags ───────────────────────────────────────


def _kind_snapshot(kinds):
    """One obligation per kind (None = no plan item); returns the snapshot and obligations."""
    from app.services.feed_service import FeedSnapshot

    plan_items = {}
    obligations = []
    for kind in kinds:
        row = {"id": str(uuid4()), "description": f"Item {kind}", "frequency": "daily"}
        if kind != "no_item":
            item_id = str(uuid4())
            schedule = {} if kind == "absent" else {"kind": kind}
            plan_items[item_id] = {
                "category": "activity",
                "version_number": 1,
                "schedule": schedule,
            }
            row["care_plan_item_id"] = item_id
        obligations.append(row)
    snapshot = FeedSnapshot(
        target_date=date(2026, 10, 8),
        timezone="UTC",
        medications=[],
        obligations=obligations,
        plan_items=plan_items,
        locale="en-US",
    )
    return snapshot, obligations


@pytest.mark.parametrize(
    ("kind", "as_needed", "standing"),
    [
        ("as_needed", True, False),
        ("ongoing", False, True),
        ("routine", False, False),
        ("absent", False, False),
        ("bogus", False, False),
        ("no_item", False, False),
    ],
)
def test_feed_flags_come_from_the_plan_item_kind(feed_service, kind, as_needed, standing):
    snapshot, obligations = _kind_snapshot([kind])
    task = feed_service.render_snapshot(snapshot)["tasks"][0]
    assert task["as_needed"] is as_needed
    assert task["standing_instruction"] is standing


def test_feed_ignores_frequency_wording_without_a_kind(feed_service):
    from app.services.feed_service import FeedSnapshot

    obligations = [
        {"id": str(uuid4()), "description": "Stretch", "frequency": "Every 6 hours as needed"},
        {"id": str(uuid4()), "description": "Avoid ibuprofen", "frequency": "Always"},
    ]
    snapshot = FeedSnapshot(
        target_date=date(2026, 10, 8),
        timezone="UTC",
        medications=[],
        obligations=obligations,
        plan_items={},
        locale="en-US",
    )
    for task in feed_service.render_snapshot(snapshot)["tasks"]:
        assert task["as_needed"] is False
        assert task["standing_instruction"] is False


def test_ongoing_item_with_a_stored_reminder_makes_no_scheduled_tasks(feed_service):
    snapshot, obligations = _kind_snapshot(["ongoing"])
    snapshot.reminders[("obligation", obligations[0]["id"])] = {
        "is_enabled": True,
        "timezone": "UTC",
        "times_of_day": ["08:00:00"],
        "days_of_week": [
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        ],
    }
    task = feed_service.render_snapshot(snapshot)["tasks"][0]
    assert task["id"].endswith(":unscheduled")
    assert task["requires_schedule_configuration"] is False
