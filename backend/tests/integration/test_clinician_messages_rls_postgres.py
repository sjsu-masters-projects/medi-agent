"""Browser-role access to clinician_messages (109) on a disposable PostgreSQL 16.

A signed-in patient reads the messages her clinicians wrote to her, never the notices alerting
writes for them, and cannot change any row. Clinician policies and the service role are
unchanged. The whole ledger is applied under hosted default grants, so the confirmed-symptom
hand-off is the real one. Opt-in: ``CARE_TEAM_PLANS_TEST_POSTGRES_DOCKER=1``. Synthetic only.
"""

# ruff: noqa: F811 -- the harness fixtures are imported (not a plugin); see
# test_symptom_review_notifications_postgres.py.

from __future__ import annotations

import json
import os

import pytest

from tests.integration.care_team_plan_harness import (
    CLINIC,
    CLINICIAN,
    MIGRATIONS,
    OTHER,
    OTHER_CLINIC,
    OTHER_TEAM,
    PATIENT,
    SECOND_PATIENT,
    TEAM,
    link,
    postgres,  # noqa: F401
    seed_people,
    sql,  # noqa: F401
)
from tests.integration.test_symptom_intake_postgres import call_sql, confirmation, ready

pytestmark = [
    pytest.mark.timeout(600),
    pytest.mark.skipif(
        os.environ.get("CARE_TEAM_PLANS_TEST_POSTGRES_DOCKER") != "1",
        reason="explicit opt-in disposable Docker PostgreSQL contract check",
    ),
]

MIGRATION = (MIGRATIONS / "109_clinician_messages_patient_rls.sql").read_text()
# Every subject alerting writes for clinicians (059, 060, 071, 091, 095, 097, 103, 104).
NOTICES = (
    ("Urgent patient chat escalation", "Chat escalation flagged (urgent/general). Latest: x"),
    ("Patient-confirmed symptom for review", "Patient confirmed: headache. Severity: 3/10."),
    ("High-severity patient-confirmed symptom", "Patient confirmed: chest pain. Severity: 9/10."),
    ("High-severity symptom answer for review", "A patient provided a high-severity answer."),
    ("Same-day review: possible patient medication error", "Possible medication error (urgent)."),
)


def as_user(user: str, statement: str, role: str = "authenticated") -> str:
    claims = json.dumps({"sub": user, "role": role})
    return (
        f"SET ROLE {role}; SET request.jwt.claims='{claims}'; "
        f"SET request.jwt.claim.sub='{user}'; {statement}"
    )


def world(sql) -> None:
    """One patient linked to two clinicians; a real hand-off, notices and genuine messages."""
    seed_people(sql)
    link(sql, TEAM, CLINICIAN, CLINIC)
    link(sql, OTHER_TEAM, OTHER, OTHER_CLINIC)
    sql(call_sql("confirm", confirmation(ready(sql))))
    values = ",".join(
        f"('{CLINICIAN}','{PATIENT}','in_app','{subject}','{body}')" for subject, body in NOTICES
    )
    sql(f"""INSERT INTO clinician_messages(clinician_id,patient_id,channel,subject,body) VALUES
      {values},
      ('{CLINICIAN}','{PATIENT}','in_app',NULL,'Please take the new dose with food.'),
      ('{OTHER}','{PATIENT}','in_app','Lab follow-up','Your results are ready to discuss.'),
      ('{CLINICIAN}','{SECOND_PATIENT}','in_app',NULL,'A message for someone else.');""")


def bodies(sql, user: str) -> list[str]:
    out = sql(as_user(user, "SELECT body FROM clinician_messages ORDER BY body;"))
    return out.splitlines() if out else []


def test_patient_reads_clinician_messages_but_no_clinician_notice(sql):
    world(sql)
    # The real hand-off names its report; one per linked clinician.
    assert (
        int(sql("SELECT count(*) FROM clinician_messages WHERE symptom_report_id IS NOT NULL")) == 2
    )

    assert bodies(sql, PATIENT) == [
        "Please take the new dose with food.",
        "Your results are ready to discuss.",
    ]
    hidden = sql(
        as_user(
            PATIENT,
            "SELECT count(*) FROM clinician_messages WHERE symptom_report_id IS NOT NULL "
            "OR subject LIKE '%review%' OR subject LIKE 'Urgent%' OR subject LIKE 'High-severity%';",
        )
    )
    assert hidden == "0"
    # Another patient sees only her own message.
    assert bodies(sql, SECOND_PATIENT) == ["A message for someone else."]


def test_patient_cannot_change_or_remove_any_row(sql):
    world(sql)
    before = sql("SELECT md5(string_agg(m::text, ',' ORDER BY id)) FROM clinician_messages m")
    for statement in (
        "UPDATE clinician_messages SET subject='Changed', body='Changed';",
        "UPDATE clinician_messages SET body='Changed' WHERE subject='Urgent patient chat escalation';",
        "UPDATE clinician_messages SET is_read=true;",
        "DELETE FROM clinician_messages;",
        "TRUNCATE clinician_messages;",
    ):
        error = sql(as_user(PATIENT, statement), succeeds=False)
        assert "permission denied" in error
    after = sql("SELECT md5(string_agg(m::text, ',' ORDER BY id)) FROM clinician_messages m")
    assert after == before


def test_anon_has_no_access(sql):
    world(sql)
    for statement in (
        "SELECT count(*) FROM clinician_messages;",
        f"INSERT INTO clinician_messages(clinician_id,patient_id,channel,body) "
        f"VALUES('{CLINICIAN}','{PATIENT}','in_app','x');",
    ):
        assert "permission denied" in sql(as_user("", statement, "anon"), succeeds=False)


def test_clinician_and_service_role_access_is_unchanged(sql):
    world(sql)
    # A clinician still sees what was addressed to them, notices included, and nothing else.
    # Their notices, their hand-off, and one message to each patient.
    count = "SELECT count(*) FROM clinician_messages;"
    assert sql(as_user(CLINICIAN, count)) == str(len(NOTICES) + 3)
    assert sql(as_user(OTHER, count)) == "2"
    # Sending to an assigned patient still works; to an unlinked patient it is refused.
    sql(
        as_user(
            CLINICIAN,
            f"INSERT INTO clinician_messages(clinician_id,patient_id,channel,body) "
            f"VALUES('{CLINICIAN}','{PATIENT}','in_app','Clinician follow-up.');",
        )
    )
    assert "row-level security" in sql(
        as_user(
            CLINICIAN,
            f"INSERT INTO clinician_messages(clinician_id,patient_id,channel,body) "
            f"VALUES('{CLINICIAN}','{SECOND_PATIENT}','in_app','Not linked.');",
        ),
        succeeds=False,
    )
    assert "Clinician follow-up." in bodies(sql, PATIENT)
    # Clinicians had no update policy before and have none now.
    assert "permission denied" in sql(
        as_user(CLINICIAN, "UPDATE clinician_messages SET body='Changed';"), succeeds=False
    )
    # The service role (the backend) reads every row and keeps writing.
    total = int(sql("SELECT count(*) FROM clinician_messages"))
    assert sql("SET ROLE service_role; SELECT count(*) FROM clinician_messages;") == str(total)
    sql(f"""SET ROLE service_role;
      INSERT INTO clinician_messages(clinician_id,patient_id,channel,body)
        VALUES('{CLINICIAN}','{PATIENT}','in_app','Service write.');
      UPDATE clinician_messages SET is_read=true WHERE body='Service write.';""")
    assert sql("SELECT is_read FROM clinician_messages WHERE body='Service write.'") == "t"


def test_reapplying_the_migration_changes_nothing(sql):
    world(sql)
    snapshot = (
        "SELECT string_agg(policyname||':'||cmd||':'||coalesce(qual,''), '|' ORDER BY policyname) "
        "FROM pg_policies WHERE tablename='clinician_messages'; "
        "SELECT relacl::text FROM pg_class WHERE oid='public.clinician_messages'::regclass;"
    )
    before = sql(snapshot)
    sql(MIGRATION)
    sql(MIGRATION)
    assert sql(snapshot) == before
    assert bodies(sql, PATIENT) == [
        "Please take the new dose with food.",
        "Your results are ready to discuss.",
    ]
