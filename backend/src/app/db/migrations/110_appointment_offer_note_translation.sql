-- A clinician's note on a visit offer is read by the patient, so it follows the same rule as a
-- care-team message: when the patient reads another language, the clinician confirms the
-- patient-language wording (with its back-translation) before the offer is sent, and the
-- patient sees that reviewed translation with the original one tap away.
--
-- 1. message_translations accepts a new source, 'appointment_offer', addressed by the offer's
--    proposal_group_id (one translation per offer, shared by its slots).
-- 2. public.propose_appointment_slots_translated saves the offer and its confirmed wording in
--    one transaction, so an offer never exists with half of that decision recorded.
-- 3. The retention purge treats an 'appointment_offer' translation as an orphan only when no
--    appointment row of that offer remains. A live offer's translation is never removed.
--
-- Additive and re-runnable. Offers made before this migration have no translation row and are
-- shown in their original wording with a label.

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_constraint
    WHERE conrelid = 'public.message_translations'::regclass
      AND conname = 'message_translations_source_table_check'
      AND pg_get_constraintdef(oid) LIKE '%appointment_offer%'
  ) THEN
    ALTER TABLE public.message_translations
      DROP CONSTRAINT IF EXISTS message_translations_source_table_check;
    ALTER TABLE public.message_translations
      ADD CONSTRAINT message_translations_source_table_check
      CHECK (source_table IN (
        'care_team_conversation_messages',
        'chat_messages',
        'evidence_excerpt',
        'appointment_offer'
      ));
  END IF;
END $$;

COMMENT ON COLUMN public.message_translations.source_table IS
  'What the stored translation belongs to: a care-team message, a Nora chat message, a piece '
  'of Spanish source evidence addressed by a UUIDv5 of its text, or (appointment_offer) the '
  'clinician''s note on a visit offer, addressed by the offer''s proposal_group_id. The '
  'original is always the record; a translation is a reading aid.';

CREATE OR REPLACE FUNCTION public.propose_appointment_slots_translated(
  p_actor_id uuid, p_care_team_id uuid, p_slots timestamptz[],
  p_duration_minutes integer, p_appointment_type text, p_location text, p_reason text,
  p_translation text, p_source_locale text, p_target_locale text, p_model_id text
) RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = public AS $$
DECLARE
  v_result jsonb;
  v_group uuid;
BEGIN
  v_result := public.propose_appointment_slots(
    p_actor_id, p_care_team_id, p_slots, p_duration_minutes, p_appointment_type,
    p_location, p_reason);
  IF v_result ? 'error' THEN
    RETURN v_result;
  END IF;
  v_group := (v_result->'appointments'->0->>'proposal_group_id')::uuid;
  IF v_group IS NULL OR nullif(btrim(coalesce(p_reason, '')), '') IS NULL
     OR nullif(btrim(coalesce(p_translation, '')), '') IS NULL
     OR p_source_locale IS NOT DISTINCT FROM p_target_locale THEN
    RAISE EXCEPTION USING ERRCODE = '22023', MESSAGE = 'Invalid confirmed offer wording';
  END IF;
  -- A failure here rolls the whole offer back with it.
  INSERT INTO public.message_translations(
    source_table, source_message_id, source_locale, target_locale, translated_text,
    guard_passed, model_id, clinician_confirmed)
  VALUES ('appointment_offer', v_group, p_source_locale, p_target_locale, btrim(p_translation),
    true, p_model_id, true);
  RETURN v_result;
END;
$$;

REVOKE ALL ON FUNCTION public.propose_appointment_slots_translated(
  uuid, uuid, timestamptz[], integer, text, text, text, text, text, text, text)
  FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.propose_appointment_slots_translated(
  uuid, uuid, timestamptz[], integer, text, text, text, text, text, text, text)
  TO service_role;

-- Same function as 080 plus one orphan rule for offers.
CREATE OR REPLACE FUNCTION public.purge_message_translations(
  p_failure_marker_max_age interval DEFAULT interval '7 days'
)
RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = ''
AS $$
DECLARE
  orphans integer;
  expired integer;
BEGIN
  WITH deleted AS (
    DELETE FROM public.message_translations mt
    WHERE (mt.source_table = 'care_team_conversation_messages'
           AND NOT EXISTS (SELECT 1 FROM public.care_conversation_messages m
                           WHERE m.id = mt.source_message_id))
       OR (mt.source_table = 'chat_messages'
           AND NOT EXISTS (SELECT 1 FROM public.chat_messages c
                           WHERE c.id = mt.source_message_id))
       OR (mt.source_table = 'appointment_offer'
           AND NOT EXISTS (SELECT 1 FROM public.appointments a
                           WHERE a.proposal_group_id = mt.source_message_id))
    RETURNING 1
  )
  SELECT count(*) INTO orphans FROM deleted;

  WITH deleted AS (
    DELETE FROM public.message_translations
    WHERE guard_failure_code = 'model_error'
      AND translated_at < clock_timestamp() - p_failure_marker_max_age
    RETURNING 1
  )
  SELECT count(*) INTO expired FROM deleted;

  RETURN jsonb_build_object(
    'orphans_removed', orphans,
    'expired_failure_markers_removed', expired
  );
END;
$$;

REVOKE ALL ON FUNCTION public.purge_message_translations(interval) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.purge_message_translations(interval) TO service_role;

-- Fail closed: the widened check is in place and no browser role can run either function.
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_catalog.pg_constraint
    WHERE conrelid = 'public.message_translations'::regclass
      AND conname = 'message_translations_source_table_check'
      AND pg_get_constraintdef(oid) LIKE '%appointment_offer%'
      AND pg_get_constraintdef(oid) LIKE '%evidence_excerpt%'
  ) THEN
    RAISE EXCEPTION 'message_translations must accept appointment_offer as a source_table';
  END IF;
  IF has_function_privilege('anon', 'public.propose_appointment_slots_translated(uuid,uuid,timestamptz[],integer,text,text,text,text,text,text,text)', 'EXECUTE')
     OR has_function_privilege('authenticated', 'public.propose_appointment_slots_translated(uuid,uuid,timestamptz[],integer,text,text,text,text,text,text,text)', 'EXECUTE')
     OR has_function_privilege('anon', 'public.purge_message_translations(interval)', 'EXECUTE')
     OR has_function_privilege('authenticated', 'public.purge_message_translations(interval)', 'EXECUTE') THEN
    RAISE EXCEPTION 'Offer wording and translation purge are for the service role only';
  END IF;
END $$;
