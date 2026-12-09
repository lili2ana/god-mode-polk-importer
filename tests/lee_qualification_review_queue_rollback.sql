-- Actual private review-queue regression. All synthetic changes roll back.
BEGIN ISOLATION LEVEL REPEATABLE READ;
SET LOCAL statement_timeout='60s';
SET LOCAL god_mode.staging_project='ltwqgkcblvtscgldxvjw';
SET LOCAL god_mode.intake_writes_enabled='1';
SET LOCAL god_mode.writes_enabled='0';
CREATE TEMP TABLE review_queue_fixture ON COMMIT DROP AS
SELECT repeat('Z',15)||suffix AS parcel_id,scenario,gen_random_uuid() AS owner_batch,
  gen_random_uuid() AS replacement_batch,now()-interval '2 minutes' AS captured,
  now()-interval '1 day' AS owner_source_time,now()-interval '1 hour' AS owner_verified_time
FROM (VALUES('QR','current'),('QS','stale')) t(suffix,scenario);
DO $$
BEGIN
  IF EXISTS(SELECT 1 FROM god_mode_ops.lee_parcel_qualification_screening s
    JOIN review_queue_fixture f USING(parcel_id)) THEN RAISE EXCEPTION 'Fixture identity collision'; END IF;
END $$;
CREATE TEMP TABLE review_queue_baseline ON COMMIT DROP AS
SELECT (SELECT md5(coalesce(string_agg(id::text||':'||property_id::text||':'||status||':'||outreach_status,
  ',' ORDER BY id),'')) FROM public.leads) AS leads_hash,
  (SELECT md5(coalesce(string_agg(parcel_id||':'||eligible_for_contact::text||':'||
    evidence_screening_status||':'||evaluated_at::text,',' ORDER BY parcel_id),''))
    FROM god_mode_ops.lee_master_screening) AS master_hash;
INSERT INTO god_mode_ops.lee_parcel_qualification_screening(parcel_id,county)
SELECT parcel_id,'Lee County' FROM review_queue_fixture;
INSERT INTO god_mode_ops.lee_appraiser_import_batches
  (batch_id,source_url,archive_sha256,row_count,validation_status,report_date,valuation_year)
SELECT batch_id,'https://www.leepa.org/TaxRoll/ParcelData/LCPA_Parcel_Data_TXT.zip',
  md5(batch_id::text)||md5(batch_id::text),1,'VERIFIED_SOURCE',current_date,
  extract(year FROM current_date)::integer
FROM (SELECT owner_batch AS batch_id FROM review_queue_fixture
  UNION ALL SELECT replacement_batch FROM review_queue_fixture) b;
INSERT INTO god_mode_ops.lee_verified_owner_valuation
  (parcel_id,owner_name,current_site_address,appraiser_just_value_usd,valuation_year,source_authority,
   source_url,source_checked_at,verification_status,verified_at,import_batch_id)
SELECT parcel_id,'SYNTHETIC REVIEW OWNER','SYNTHETIC LEHIGH ACRES',10000,
  extract(year FROM current_date)::integer,'LEE_PROPERTY_APPRAISER',
  'https://www.leepa.org/TaxRoll/ParcelData/LCPA_Parcel_Data_TXT.zip',owner_source_time,
  'VERIFIED_SOURCE',owner_verified_time,owner_batch FROM review_queue_fixture;

CREATE FUNCTION pg_temp.insert_review(scenario_name text,capture_shift interval,
  annotation text DEFAULT 'first') RETURNS void LANGUAGE sql AS $$
  INSERT INTO god_mode_ops.lee_distress_candidates
    (parcel_id,source_name,source_record_id,source_url,source_sha256,record_sha256,
     source_capture_at,source_receipt,signal_type,reported_owner,evidence)
  SELECT parcel_id,'official_tax_collector','SYNTHETIC REVIEW OBSERVATION',
    'https://county-taxes.net/fl-lee/reports/real-estate',repeat('a',64),repeat('b',64),
    captured+capture_shift,'{"mode":"SYNTHETIC_ROLLBACK_ONLY"}'::jsonb,
    'tax_unpaid_observation','SYNTHETIC REVIEW OWNER',
    jsonb_build_object('synthetic_rollback_only',true,'candidate_rules_passed',true,'annotation',annotation)
  FROM review_queue_fixture WHERE scenario=scenario_name ON CONFLICT DO NOTHING;
$$;
CREATE FUNCTION pg_temp.assert_current_owner(expected boolean) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  IF (SELECT count(*) FROM god_mode_ops.v_lee_qualification_review_queue q
    JOIN review_queue_fixture f USING(parcel_id) WHERE f.scenario='current')<>1 THEN
    RAISE EXCEPTION 'Expected exactly one current synthetic review record'; END IF;
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.v_lee_qualification_review_queue q
    JOIN review_queue_fixture f USING(parcel_id) WHERE f.scenario='current'
      AND q.owner_binding_current=expected) THEN
    RAISE EXCEPTION 'Dynamic owner binding expected %',expected; END IF;
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.lee_distress_candidates c
    JOIN review_queue_fixture f USING(parcel_id) WHERE f.scenario='current'
      AND c.owner_comparison='EXACT_TAX_ROLL_NAME_MATCH'
      AND c.owner_name_snapshot='SYNTHETIC REVIEW OWNER' AND c.owner_source_batch_id=f.owner_batch) THEN
    RAISE EXCEPTION 'Historical exact owner snapshot changed'; END IF;
END $$;
SELECT pg_temp.insert_review('current',interval '0 seconds');
SELECT pg_temp.insert_review('stale',interval '-27 hours');
SELECT pg_temp.assert_current_owner(true);

-- Changing the live owner name must not change immutable history or remain current.
UPDATE god_mode_ops.lee_verified_owner_valuation o SET owner_name='DIFFERENT SYNTHETIC OWNER'
FROM review_queue_fixture f WHERE o.parcel_id=f.parcel_id AND f.scenario='current';
SELECT pg_temp.assert_current_owner(false);
UPDATE god_mode_ops.lee_verified_owner_valuation o SET owner_name='SYNTHETIC REVIEW OWNER'
FROM review_queue_fixture f WHERE o.parcel_id=f.parcel_id AND f.scenario='current';
SELECT pg_temp.assert_current_owner(true);

UPDATE god_mode_ops.lee_verified_owner_valuation o SET import_batch_id=f.replacement_batch
FROM review_queue_fixture f WHERE o.parcel_id=f.parcel_id AND f.scenario='current';
SELECT pg_temp.assert_current_owner(false);
UPDATE god_mode_ops.lee_verified_owner_valuation o SET import_batch_id=f.owner_batch
FROM review_queue_fixture f WHERE o.parcel_id=f.parcel_id AND f.scenario='current';
SELECT pg_temp.assert_current_owner(true);

UPDATE god_mode_ops.lee_verified_owner_valuation o SET verification_status='REJECTED_SOURCE'
FROM review_queue_fixture f WHERE o.parcel_id=f.parcel_id AND f.scenario='current';
SELECT pg_temp.assert_current_owner(false);
UPDATE god_mode_ops.lee_verified_owner_valuation o SET verification_status='VERIFIED_SOURCE'
FROM review_queue_fixture f WHERE o.parcel_id=f.parcel_id AND f.scenario='current';
SELECT pg_temp.assert_current_owner(true);

UPDATE god_mode_ops.lee_verified_owner_valuation o SET source_checked_at=f.owner_source_time+interval '1 hour'
FROM review_queue_fixture f WHERE o.parcel_id=f.parcel_id AND f.scenario='current';
SELECT pg_temp.assert_current_owner(false);
UPDATE god_mode_ops.lee_verified_owner_valuation o SET source_checked_at=f.owner_source_time
FROM review_queue_fixture f WHERE o.parcel_id=f.parcel_id AND f.scenario='current';
SELECT pg_temp.assert_current_owner(true);

-- Reconfirming the same owner/version does not invalidate an earlier valid binding.
UPDATE god_mode_ops.lee_verified_owner_valuation o SET verified_at=now()-interval '1 minute'
FROM review_queue_fixture f WHERE o.parcel_id=f.parcel_id AND f.scenario='current';
SELECT pg_temp.assert_current_owner(true);
DO $$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.v_lee_qualification_review_queue q
    JOIN review_queue_fixture f USING(parcel_id) WHERE f.scenario='stale'
      AND q.owner_binding_current AND NOT q.source_capture_current
      AND q.review_next_step='SOURCE_REFRESH_REQUIRED') THEN
    RAISE EXCEPTION 'A 27-hour-old source capture was not held for refresh'; END IF;
END $$;

-- A different payload at the same latest capture creates a visible conflict;
-- neither row may be silently chosen as the sole actionable record.
SELECT pg_temp.insert_review('current',interval '0 seconds','conflicting interpretation');
DO $$
BEGIN
  IF (SELECT count(*) FROM god_mode_ops.v_lee_qualification_review_queue q
    JOIN review_queue_fixture f USING(parcel_id) WHERE f.scenario='current'
      AND q.conflicting_latest_records=2 AND q.review_next_step='SOURCE_CONFLICT_REVIEW')<>2 THEN
    RAISE EXCEPTION 'Latest conflicting payloads were silently selected or discarded'; END IF;
END $$;

-- A newer single capture becomes the current queue entry while all three
-- immutable source records remain available in history.
SELECT pg_temp.insert_review('current',interval '1 second','newer capture');
DO $$
BEGIN
  IF (SELECT count(*) FROM god_mode_ops.v_lee_qualification_review_queue q
    JOIN review_queue_fixture f USING(parcel_id) WHERE f.scenario='current'
      AND q.conflicting_latest_records=1 AND q.source_capture_at=f.captured+interval '1 second'
      AND q.review_next_step='CURRENT_ACCOUNT_CERTIFICATE_AND_RELEASE_REVIEW')<>1 THEN
    RAISE EXCEPTION 'Newer capture did not become the sole current review entry'; END IF;
  IF (SELECT count(*) FROM god_mode_ops.lee_distress_candidates c
    JOIN review_queue_fixture f USING(parcel_id) WHERE f.scenario='current')<>3 THEN
    RAISE EXCEPTION 'New capture removed immutable source history'; END IF;
  IF EXISTS(SELECT 1 FROM god_mode_ops.v_lee_qualification_review_queue q
    JOIN review_queue_fixture f USING(parcel_id)
    WHERE q.verification_status<>'REVIEW_REQUIRED' OR q.qualifying_distress
      OR q.active_distress_verified OR q.current_account_reconciled
      OR q.current_certificate_status_verified OR q.release_search_complete
      OR q.owner_match_verified OR q.active IS NOT NULL OR q.released IS NOT NULL) THEN
    RAISE EXCEPTION 'Review queue promoted evidence or resolved unknown activity'; END IF;
  IF (SELECT leads_hash FROM review_queue_baseline) IS DISTINCT FROM
    (SELECT md5(coalesce(string_agg(id::text||':'||property_id::text||':'||status||':'||outreach_status,
      ',' ORDER BY id),'')) FROM public.leads) THEN
    RAISE EXCEPTION 'Review queue changed leads or outreach'; END IF;
  IF (SELECT master_hash FROM review_queue_baseline) IS DISTINCT FROM
    (SELECT md5(coalesce(string_agg(parcel_id||':'||eligible_for_contact::text||':'||
      evidence_screening_status||':'||evaluated_at::text,',' ORDER BY parcel_id),''))
      FROM god_mode_ops.lee_master_screening) THEN
    RAISE EXCEPTION 'Review queue changed master screening'; END IF;
END $$;
ROLLBACK;
SELECT 'PASS: dynamic owner/name/batch/status/version guards, renewal, source expiry, conflicts, latest capture and immutable history; master/outreach unchanged; all fixtures rolled back' AS result;
