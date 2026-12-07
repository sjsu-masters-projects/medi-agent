-- Patients keep read access to messages their clinicians wrote to them, and lose everything else
-- on public.clinician_messages. The table also holds the notices that alerting writes for the
-- assigned clinicians (chat escalations, confirmed-symptom hand-offs, high-severity draft
-- answers, possible medication errors). Before this migration a signed-in patient calling the
-- API directly with the public key could read those notices about herself and, through
-- clinmsg_patient_update (002), rewrite the subject and body of any of her rows, including the
-- notices clinicians read.
--
--   1. clinmsg_patient_update is dropped. No patient path writes this table: the backend reads
--      and writes it with the service role, and neither portal queries it directly.
--   2. clinmsg_patient_select excludes clinician notices: rows linked to a symptom report (the
--      095 hand-off) and rows with a subject reserved for alerting (059, 060, 071, 091, 095,
--      097, 103, 104). A new notice subject must be added here and to the backend list.
--   3. anon loses every privilege; authenticated keeps only SELECT and INSERT, which the
--      patient and clinician policies need. clinmsg_clinician_select, clinmsg_clinician_insert
--      and the service role are not changed.
--
-- Idempotent and additive: no row is rewritten.

DROP POLICY IF EXISTS clinmsg_patient_update ON public.clinician_messages;

DROP POLICY IF EXISTS clinmsg_patient_select ON public.clinician_messages;
CREATE POLICY clinmsg_patient_select ON public.clinician_messages
  FOR SELECT TO authenticated
  USING (
    patient_id = auth.uid()
    AND symptom_report_id IS NULL
    AND coalesce(subject, '') <> ALL (ARRAY[
      'Urgent patient chat escalation',
      'Patient-confirmed symptom for review',
      'High-severity patient-confirmed symptom',
      'High-severity symptom answer for review',
      'Same-day review: possible patient medication error'
    ])
  );

REVOKE ALL ON public.clinician_messages FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT ON public.clinician_messages TO authenticated;

DO $$
BEGIN
  IF NOT (SELECT relrowsecurity FROM pg_class WHERE oid = 'public.clinician_messages'::regclass) THEN
    RAISE EXCEPTION '109: row level security must stay enabled on clinician_messages';
  END IF;
  IF has_table_privilege('anon', 'public.clinician_messages', 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')
     OR has_any_column_privilege('anon', 'public.clinician_messages', 'SELECT,INSERT,UPDATE') THEN
    RAISE EXCEPTION '109: anon must have no access to clinician_messages';
  END IF;
  IF has_table_privilege('authenticated', 'public.clinician_messages', 'UPDATE,DELETE,TRUNCATE')
     OR has_any_column_privilege('authenticated', 'public.clinician_messages', 'UPDATE')
     OR NOT has_table_privilege('authenticated', 'public.clinician_messages', 'SELECT')
     OR NOT has_table_privilege('authenticated', 'public.clinician_messages', 'INSERT') THEN
    RAISE EXCEPTION '109: authenticated must keep only SELECT and INSERT on clinician_messages';
  END IF;
  IF NOT has_table_privilege('service_role', 'public.clinician_messages', 'SELECT')
     OR NOT has_table_privilege('service_role', 'public.clinician_messages', 'INSERT') THEN
    RAISE EXCEPTION '109: the service role must keep reading and writing clinician_messages';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'public'
      AND tablename = 'clinician_messages' AND cmd IN ('UPDATE', 'DELETE', 'ALL')) THEN
    RAISE EXCEPTION '109: no browser policy may update or delete clinician_messages';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname = 'public'
      AND tablename = 'clinician_messages' AND policyname = 'clinmsg_patient_select'
      AND qual LIKE '%symptom_report_id IS NULL%'
      AND qual LIKE '%Same-day review: possible patient medication error%') THEN
    RAISE EXCEPTION '109: clinmsg_patient_select must exclude clinician notices';
  END IF;
END;
$$;
