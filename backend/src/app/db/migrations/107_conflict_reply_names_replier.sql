-- PLAN-002 follow-up: "The other care team replied" names the care team that replied.
--
-- 085 copied the asker's review-item summary into the new conflict_reply row, so its `from`
-- (the owner snapshot the portal shows after "Replied by") named the asker, not the care team
-- that answered. The reply is addressed to the asker, so the asker read their own name beside
-- the other team's answer.
--
--   1. reply_care_plan_review_item is unchanged except that the reply's summary `from` is the
--      replying care team's display (private.care_team_display of the item's target team, the
--      team the actor was just checked to hold). The rest of the summary (the two instructions,
--      kind, severity) is still copied, so the reply keeps its context.
--   2. Replies written before this migration are repaired when they are provably wrong and the
--      replier can be identified exactly: the reply's `from` is its own recipient team, and one
--      resolved cross_plan_conflict item for the same patient, plan and conflict was answered by
--      the reply's author. Anything else is left as it is.
--
-- The function is replaced in place, so its ownership and EXECUTE grants from 085 stay as they
-- are. Re-running this file is harmless.

CREATE OR REPLACE FUNCTION public.reply_care_plan_review_item(
  p_item_id uuid, p_actor_id uuid, p_note text
) RETURNS jsonb LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE
  v_item public.care_plan_review_items%ROWTYPE;
  v_source public.care_plans%ROWTYPE;
BEGIN
  SELECT * INTO v_item FROM public.care_plan_review_items WHERE id = p_item_id;
  IF NOT FOUND OR v_item.target_care_team_id IS NULL
     OR NOT private.clinician_holds_link(p_actor_id, v_item.target_care_team_id)
     OR v_item.kind NOT IN ('cross_plan_conflict', 'conflict_acknowledged',
       'conflict_published_without') THEN
    RAISE EXCEPTION 'review item unavailable' USING ERRCODE = '42501';
  END IF;
  IF v_item.kind = 'cross_plan_conflict'
     AND (p_note IS NULL OR char_length(btrim(p_note)) NOT BETWEEN 1 AND 2000) THEN
    RAISE EXCEPTION 'a reply is required' USING ERRCODE = '22023';
  END IF;
  IF p_note IS NOT NULL AND char_length(btrim(p_note)) > 2000 THEN
    RAISE EXCEPTION 'a reply is required' USING ERRCODE = '22023';
  END IF;
  SELECT * INTO v_item FROM public.care_plan_review_items WHERE id = p_item_id FOR UPDATE;
  IF v_item.status <> 'open' THEN
    RETURN jsonb_build_object('id', p_item_id, 'status', v_item.status, 'replayed', true);
  END IF;
  UPDATE public.care_plan_review_items
     SET status = 'resolved', reply_note = NULLIF(btrim(p_note), ''), resolved_by = p_actor_id,
         resolved_at = clock_timestamp()
   WHERE id = p_item_id;
  SELECT * INTO v_source FROM public.care_plans WHERE id = v_item.source_care_plan_id;
  IF FOUND AND v_source.care_team_id IS NOT NULL AND v_item.kind = 'cross_plan_conflict' THEN
    INSERT INTO public.care_plan_review_items(patient_id, care_plan_id, kind, target_care_team_id,
      source_care_plan_id, conflict_fingerprint, summary, request_note, created_by)
    VALUES (v_item.patient_id, v_source.id, 'conflict_reply', v_source.care_team_id, v_source.id,
      v_item.conflict_fingerprint,
      -- The question's context, with the replying care team (not the asker) as the sender.
      COALESCE(v_item.summary, '{}'::jsonb) || jsonb_build_object('from',
        private.care_team_display(v_item.target_care_team_id)),
      NULLIF(btrim(p_note), ''), p_actor_id)
    ON CONFLICT DO NOTHING;
  END IF;
  RETURN jsonb_build_object('id', p_item_id, 'status', 'resolved', 'replayed', false);
END;
$$;

-- Repair replies written before this fix, only where the replier is identified exactly.
UPDATE public.care_plan_review_items r
   SET summary = r.summary || jsonb_build_object('from',
         private.care_team_display(found.replier_team))
  FROM (
    SELECT reply.id AS reply_id, min(asked.target_care_team_id::text)::uuid AS replier_team,
           count(DISTINCT asked.target_care_team_id) AS replier_teams
      FROM public.care_plan_review_items reply
      JOIN public.care_plan_review_items asked
        ON asked.kind = 'cross_plan_conflict'
       AND asked.patient_id = reply.patient_id
       AND asked.source_care_plan_id = reply.source_care_plan_id
       AND asked.conflict_fingerprint = reply.conflict_fingerprint
       AND asked.status = 'resolved'
       AND asked.resolved_by = reply.created_by
     WHERE reply.kind = 'conflict_reply'
       AND reply.summary -> 'from' ->> 'care_team_id' = reply.target_care_team_id::text
     GROUP BY reply.id
  ) found
 WHERE r.id = found.reply_id AND found.replier_teams = 1;
