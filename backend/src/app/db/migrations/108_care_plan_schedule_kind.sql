-- Care-plan items carry a stored schedule type in `care_plan_items.schedule->>'kind'`:
-- routine, as_needed or ongoing (absent means routine). The clinician sets it in the draft
-- and plan generation proposes it. This migration replaces two functions in place, so their
-- ownership and grants stay as they are, and re-running it is harmless:
--
-- 1. private.notification_reminder_active (051): a reminder for a medication or obligation
--    whose linked plan item is as_needed or ongoing is no longer actionable. The existing
--    frequency-text check still covers records without a plan item.
-- 2. private.complete_care_plan_generation (083): generated items keep their schedule.

CREATE OR REPLACE FUNCTION private.notification_reminder_active(s jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY INVOKER SET search_path='' AS $$
DECLARE m jsonb:=s->'metadata'; v_target uuid; v_when timestamptz; v_schedule public.reminder_schedules;
  v_frequency text; v_timezone text; v_day text; v_kind text;
BEGIN
 IF nullif(m->>'target_id','') IS NULL OR nullif(m->>'scheduled_at','') IS NULL THEN RETURN false; END IF;
 v_target:=(m->>'target_id')::uuid; v_when:=(m->>'scheduled_at')::timestamptz;
 SELECT * INTO v_schedule FROM public.reminder_schedules WHERE patient_id=(s->>'patient_id')::uuid
   AND target_id=v_target AND target_type::text=m->>'target_type' AND is_enabled;
 IF NOT FOUND THEN RETURN false; END IF;
 SELECT private.notification_zone(timezone) INTO v_timezone FROM public.patients
   WHERE id=(s->>'patient_id')::uuid;
 IF (v_when AT TIME ZONE v_timezone)::date<>(clock_timestamp() AT TIME ZONE v_timezone)::date THEN RETURN false; END IF;
 v_day:=lower(trim(to_char(v_when AT TIME ZONE v_schedule.timezone,'Day')));
 IF NOT v_schedule.days_of_week ? v_day OR NOT EXISTS(SELECT 1 FROM jsonb_array_elements_text(v_schedule.times_of_day) x
   WHERE x::time=(v_when AT TIME ZONE v_schedule.timezone)::time) THEN RETURN false; END IF;
 IF m->>'target_type'='medication' THEN
   SELECT frequency INTO v_frequency FROM public.medications WHERE id=v_target AND patient_id=(s->>'patient_id')::uuid
     AND is_active AND (start_date IS NULL OR start_date<=(v_when AT TIME ZONE v_timezone)::date)
     AND (end_date IS NULL OR end_date>=(v_when AT TIME ZONE v_timezone)::date);
 ELSE
   SELECT frequency INTO v_frequency FROM public.obligations WHERE id=v_target AND patient_id=(s->>'patient_id')::uuid AND is_active;
 END IF;
 IF v_frequency IS NULL OR lower(v_frequency) ~ '(as needed|as directed|prn|unknown|activity)' THEN RETURN false; END IF;
 SELECT i.schedule->>'kind' INTO v_kind FROM public.care_plan_items i WHERE i.id=CASE
   WHEN m->>'target_type'='medication' THEN (SELECT care_plan_item_id FROM public.medications WHERE id=v_target)
   ELSE (SELECT care_plan_item_id FROM public.obligations WHERE id=v_target) END;
 IF v_kind IN ('as_needed','ongoing') THEN RETURN false; END IF;
 RETURN NOT EXISTS(SELECT 1 FROM public.adherence_logs a WHERE a.patient_id=(s->>'patient_id')::uuid
   AND a.target_id=v_target AND a.target_type::text=m->>'target_type' AND a.status IN ('taken','completed','skipped')
   AND (a.scheduled_time=v_when OR (a.scheduled_time IS NULL AND
     (a.logged_at AT TIME ZONE v_timezone)::date=(v_when AT TIME ZONE v_timezone)::date)));
EXCEPTION WHEN invalid_text_representation OR invalid_datetime_format OR datetime_field_overflow
  OR invalid_parameter_value THEN RETURN false;
END;
$$;

-- Generated drafts keep the proposed schedule type. complete_care_plan_generation (last
-- defined in 083) inserted items without their schedule, so a generated kind was dropped.
-- Identical to 083's definition except that the item INSERT now stores
-- COALESCE(v_item->'schedule', '{}'). Replaced in place, so ownership and grants stay.

CREATE OR REPLACE FUNCTION private.complete_care_plan_generation(
  p_plan_version_id uuid, p_request_id uuid, p_source_watermark timestamptz, p_items jsonb
) RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
  v_plan public.care_plan_versions%ROWTYPE;
  v_request public.care_plan_generation_requests%ROWTYPE;
  v_item jsonb;
BEGIN
  SELECT * INTO v_plan FROM public.care_plan_versions WHERE id = p_plan_version_id FOR UPDATE;
  IF NOT FOUND OR v_plan.status <> 'draft' THEN
    RAISE EXCEPTION 'care plan is not an open draft';
  END IF;
  SELECT * INTO v_request FROM public.care_plan_generation_requests
    WHERE id = p_request_id FOR UPDATE;
  IF NOT FOUND OR v_request.care_plan_id IS DISTINCT FROM v_plan.care_plan_id
    OR v_request.patient_id <> v_plan.patient_id
    OR v_request.status <> 'processing'
    OR v_request.source_watermark IS DISTINCT FROM p_source_watermark THEN
    RAISE EXCEPTION 'generation claim is no longer current';
  END IF;
  IF jsonb_typeof(p_items) IS DISTINCT FROM 'array'
    OR jsonb_array_length(p_items) NOT BETWEEN 1 AND 100 THEN
    RAISE EXCEPTION 'invalid care plan item batch';
  END IF;
  INSERT INTO public.care_plan_items(plan_version_id, source_fact_id, category, title,
    instructions, frequency, schedule, medication, confidence_score, uncertainty,
    conflict, blocker_reason, source_locale, wording, wording_origin)
  SELECT v_plan.id, i.source_fact_id, i.category, i.title, i.instructions,
    i.frequency, i.schedule, i.medication, i.confidence_score, i.uncertainty,
    i.conflict, i.blocker_reason, i.source_locale, i.wording, i.wording_origin
  FROM public.care_plan_items i JOIN public.care_plan_versions v ON v.id = i.plan_version_id
  WHERE v.care_plan_id = v_plan.care_plan_id AND v.status = 'approved' AND NOT i.is_removed
    AND NOT EXISTS (SELECT 1 FROM public.care_plan_items d
      WHERE d.plan_version_id = v_plan.id AND d.source_fact_id IS NOT DISTINCT FROM i.source_fact_id);
  FOR v_item IN SELECT value FROM jsonb_array_elements(p_items) LOOP
    IF NOT EXISTS (SELECT 1 FROM public.clinical_facts
      WHERE id = (v_item->>'source_fact_id')::uuid AND patient_id = v_plan.patient_id
        AND review_state IN ('pending_review', 'approved')) THEN
      RAISE EXCEPTION 'source fact is not eligible patient evidence';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.care_plan_items
      WHERE plan_version_id = v_plan.id
        AND source_fact_id = (v_item->>'source_fact_id')::uuid) THEN
      INSERT INTO public.care_plan_items(plan_version_id, source_fact_id, category,
        title, instructions, frequency, schedule, medication, confidence_score, uncertainty,
        conflict, blocker_reason)
      VALUES (v_plan.id, (v_item->>'source_fact_id')::uuid, v_item->>'category',
        v_item->>'title', v_item->>'instructions', v_item->>'frequency',
        COALESCE(v_item->'schedule', '{}'::jsonb),
        COALESCE(v_item->'medication', '{}'::jsonb),
        (v_item->>'confidence_score')::numeric,
        COALESCE(v_item->'uncertainty', '[]'::jsonb),
        COALESCE(v_item->'conflict', '{}'::jsonb), v_item->>'blocker_reason');
    END IF;
  END LOOP;
  UPDATE public.care_plan_versions SET source_watermark = p_source_watermark,
    generated_at = now(), generation_error_code = NULL WHERE id = v_plan.id;
  INSERT INTO public.care_plan_audit_events(plan_version_id, event_type, event_data)
    VALUES (v_plan.id, 'generated', jsonb_build_object('fact_count', jsonb_array_length(p_items),
      'request_id', p_request_id));
  UPDATE public.care_plan_generation_requests SET status = 'completed',
    plan_version_id = v_plan.id, completed_at = now(), failure_code = NULL,
    claimed_at = NULL WHERE id = v_request.id;
  RETURN jsonb_build_object('plan_version_id', v_plan.id, 'status', 'completed');
END;
$$;
