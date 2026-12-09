-- Synthetic private-intake proof; every inserted row rolls back. No source fetches.
BEGIN ISOLATION LEVEL REPEATABLE READ;
SET LOCAL statement_timeout='60s';
SET LOCAL god_mode.writes_enabled='0';
SET LOCAL god_mode.intake_writes_enabled='0';
SET LOCAL god_mode.staging_project='';
CREATE TEMP TABLE qualification_intake_fixture ON COMMIT DROP AS
SELECT repeat('Z',15)||'QI' AS parcel_id,gen_random_uuid() AS appraiser_batch,
  now()-interval '2 minutes' AS capture_at;
DO $$
BEGIN
  IF EXISTS(SELECT 1 FROM god_mode_ops.lee_parcel_qualification_screening s
    JOIN qualification_intake_fixture f USING(parcel_id)) THEN
    RAISE EXCEPTION 'Fixture identity collision'; END IF;
END $$;
INSERT INTO god_mode_ops.lee_parcel_qualification_screening(parcel_id,county)
SELECT parcel_id,'Lee County' FROM qualification_intake_fixture;
INSERT INTO god_mode_ops.lee_appraiser_import_batches
  (batch_id,source_url,archive_sha256,row_count,validation_status,report_date,valuation_year)
SELECT appraiser_batch,'https://www.leepa.org/TaxRoll/ParcelData/LCPA_Parcel_Data_TXT.zip',
  md5(appraiser_batch::text)||md5(appraiser_batch::text),1,'VERIFIED_SOURCE',current_date,
  extract(year FROM current_date)::integer FROM qualification_intake_fixture;
INSERT INTO god_mode_ops.lee_verified_owner_valuation
  (parcel_id,owner_name,current_site_address,appraiser_just_value_usd,valuation_year,source_authority,
   source_url,source_checked_at,verification_status,verified_at,import_batch_id)
SELECT parcel_id,'SYNTHETIC ROLLBACK OWNER','SYNTHETIC LEHIGH ACRES',10000,
  extract(year FROM current_date)::integer,'LEE_PROPERTY_APPRAISER',
  'https://www.leepa.org/TaxRoll/ParcelData/LCPA_Parcel_Data_TXT.zip',
  now()-interval '1 day','VERIFIED_SOURCE',now(),appraiser_batch FROM qualification_intake_fixture;

-- A fixture helper isolates repeated inserts, never commits or changes release flags.
CREATE FUNCTION pg_temp.insert_candidate(record_hash text DEFAULT repeat('a',64),
  captured_shift interval DEFAULT interval '0 seconds',reported text DEFAULT 'SYNTHETIC ROLLBACK OWNER',
  payload jsonb DEFAULT '{"synthetic_rollback_only":true}'::jsonb)
RETURNS void LANGUAGE sql AS $$
  INSERT INTO god_mode_ops.lee_distress_candidates
    (parcel_id,source_name,source_record_id,source_url,source_sha256,record_sha256,
     source_capture_at,source_receipt,signal_type,reported_owner,evidence,
     owner_name_snapshot,owner_comparison)
  SELECT parcel_id,'official_tax_collector','SYNTHETIC OBSERVATION ONLY',
    'https://county-taxes.net/fl-lee/reports/real-estate',repeat('b',64),record_hash,
    capture_at+captured_shift,'{"mode":"SYNTHETIC_ROLLBACK_ONLY"}'::jsonb,
    'tax_unpaid_observation',reported,payload,'CALLER FORGED OWNER','EXACT_TAX_ROLL_NAME_MATCH'
  FROM qualification_intake_fixture ON CONFLICT DO NOTHING;
$$;
DO $$
DECLARE rejected boolean:=false;
BEGIN
  BEGIN PERFORM pg_temp.insert_candidate();
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM<>'Pinned staging intake project required' THEN RAISE; END IF;
    rejected:=true;
  END;
  IF NOT rejected THEN RAISE EXCEPTION 'Missing staging pin did not block intake'; END IF;
END $$;
SET LOCAL god_mode.staging_project='ltwqgkcblvtscgldxvjw';
DO $$
DECLARE rejected boolean:=false;
BEGIN
  BEGIN PERFORM pg_temp.insert_candidate();
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM<>'Review-only intake writes are disabled' THEN RAISE; END IF;
    rejected:=true;
  END;
  IF NOT rejected THEN RAISE EXCEPTION 'Disabled intake flag did not block intake'; END IF;
END $$;
SET LOCAL god_mode.intake_writes_enabled='1';
SELECT pg_temp.insert_candidate();
SELECT pg_temp.insert_candidate();
DO $$
BEGIN
  IF (SELECT count(*) FROM god_mode_ops.lee_distress_candidates c
    JOIN qualification_intake_fixture f USING(parcel_id))<>1 THEN
    RAISE EXCEPTION 'Identical candidate retry was not idempotent'; END IF;
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.lee_distress_candidates c
    JOIN qualification_intake_fixture f USING(parcel_id)
    WHERE c.owner_name_snapshot='SYNTHETIC ROLLBACK OWNER'
      AND c.owner_source_batch_id=f.appraiser_batch
      AND c.owner_comparison='EXACT_TAX_ROLL_NAME_MATCH'
      AND c.verification_status='REVIEW_REQUIRED' AND NOT c.qualifying_distress
      AND NOT c.active_distress_verified AND NOT c.current_account_reconciled
      AND NOT c.current_certificate_status_verified AND NOT c.release_search_complete
      AND NOT c.owner_match_verified AND c.active IS NULL AND c.released IS NULL) THEN
    RAISE EXCEPTION 'Server owner binding or mandatory holds failed'; END IF;
END $$;
SELECT pg_temp.insert_candidate(repeat('c',64));
SELECT pg_temp.insert_candidate(repeat('a',64),interval '1 second');
SELECT pg_temp.insert_candidate(repeat('a',64),interval '0 seconds',
  'SYNTHETIC ROLLBACK OWNER','{"synthetic_rollback_only":true,"conflicting_annotation":true}'::jsonb);
DO $$
BEGIN
  IF (SELECT count(*) FROM god_mode_ops.lee_distress_candidates c
    JOIN qualification_intake_fixture f USING(parcel_id))<>4 THEN
    RAISE EXCEPTION 'Conflicting record, capture or payload was overwritten'; END IF;
END $$;

-- Direct approval payloads and source/target mismatches cannot enter intake.
DO $$
DECLARE rejected boolean;
BEGIN
  rejected:=false;
  BEGIN
    INSERT INTO god_mode_ops.lee_distress_candidates
      (parcel_id,source_name,source_record_id,source_url,source_sha256,record_sha256,
       source_capture_at,source_receipt,signal_type,evidence,qualifying_distress)
    SELECT parcel_id,'official_tax_collector','INVALID APPROVAL',
      'https://county-taxes.net/fl-lee/reports',repeat('b',64),repeat('d',64),capture_at,
      '{}'::jsonb,'tax_unpaid_observation','{}'::jsonb,true FROM qualification_intake_fixture;
  EXCEPTION WHEN check_violation THEN rejected:=true;
  END;
  IF NOT rejected THEN RAISE EXCEPTION 'Positive distress approval was accepted'; END IF;
  rejected:=false;
  BEGIN
    UPDATE god_mode_ops.lee_distress_candidates c SET record_sha256=repeat('e',64)
    FROM qualification_intake_fixture f WHERE c.parcel_id=f.parcel_id;
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM<>'Qualification intake evidence is immutable' THEN RAISE; END IF;
    rejected:=true;
  END;
  IF NOT rejected THEN RAISE EXCEPTION 'Candidate hash mutation succeeded'; END IF;
  rejected:=false;
  BEGIN
    DELETE FROM god_mode_ops.lee_distress_candidates c USING qualification_intake_fixture f
    WHERE c.parcel_id=f.parcel_id;
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM<>'Qualification intake evidence is immutable' THEN RAISE; END IF;
    rejected:=true;
  END;
  IF NOT rejected THEN RAISE EXCEPTION 'Candidate evidence deletion succeeded'; END IF;
END $$;

-- A stale appraiser cannot support even a name-only comparison.
UPDATE god_mode_ops.lee_verified_owner_valuation o SET source_checked_at=now()-interval '46 days'
FROM qualification_intake_fixture f WHERE o.parcel_id=f.parcel_id;
SELECT pg_temp.insert_candidate(repeat('f',64));
DO $$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.lee_distress_candidates c
    JOIN qualification_intake_fixture f USING(parcel_id)
    WHERE c.record_sha256=repeat('f',64) AND c.owner_comparison='REVIEW_REQUIRED'
      AND c.owner_name_snapshot IS NULL AND c.owner_source_batch_id IS NULL) THEN
    RAISE EXCEPTION 'Stale owner source was bound as current'; END IF;
END $$;

INSERT INTO god_mode_ops.lee_recorded_document_intake
  (parcel_id,source_name,source_url,instrument_reference,source_sha256,document_sha256,
   source_capture_at,source_receipt,reported_owner,evidence_candidates)
SELECT parcel_id,'official_clerk','https://or.leeclerk.org/synthetic-rollback-only',
  'SYNTHETIC INSTRUMENT ONLY',repeat('a',64),repeat('b',64),capture_at,
  '{"mode":"SYNTHETIC_ROLLBACK_ONLY"}'::jsonb,'SYNTHETIC ROLLBACK OWNER',
  '[{"page":1,"candidate":"synthetic unapproved extraction"}]'::jsonb
FROM qualification_intake_fixture ON CONFLICT DO NOTHING;
-- Same document/capture with different OCR is preserved as a distinct payload.
INSERT INTO god_mode_ops.lee_recorded_document_intake
  (parcel_id,source_name,source_url,instrument_reference,source_sha256,document_sha256,
   source_capture_at,source_receipt,reported_owner,evidence_candidates)
SELECT parcel_id,'official_clerk','https://or.leeclerk.org/synthetic-rollback-only',
  'SYNTHETIC INSTRUMENT ONLY',repeat('a',64),repeat('b',64),capture_at,
  '{"mode":"SYNTHETIC_ROLLBACK_ONLY"}'::jsonb,'SYNTHETIC ROLLBACK OWNER',
  '[{"page":1,"candidate":"different synthetic extraction"}]'::jsonb
FROM qualification_intake_fixture ON CONFLICT DO NOTHING;
DO $$
DECLARE rejected boolean:=false;
BEGIN
  IF (SELECT count(*) FROM god_mode_ops.lee_recorded_document_intake d
    JOIN qualification_intake_fixture f USING(parcel_id))<>2 THEN
    RAISE EXCEPTION 'Conflicting OCR candidates were overwritten'; END IF;
  IF EXISTS(SELECT 1 FROM god_mode_ops.lee_recorded_document_intake d
    JOIN qualification_intake_fixture f USING(parcel_id)
    WHERE d.verification_status<>'REVIEW_REQUIRED' OR d.title_verified
      OR d.legal_access_verified OR d.exact_frontage_verified OR d.owner_match_verified) THEN
    RAISE EXCEPTION 'Document intake approved legal evidence'; END IF;
  BEGIN
    INSERT INTO god_mode_ops.lee_recorded_document_intake
      (parcel_id,source_name,source_url,instrument_reference,source_sha256,document_sha256,
       source_capture_at,source_receipt,legal_access_verified)
    SELECT parcel_id,'official_clerk','https://or.leeclerk.org/synthetic-rollback-only',
      'INVALID APPROVAL',repeat('a',64),repeat('c',64),capture_at,'{}'::jsonb,true
    FROM qualification_intake_fixture;
  EXCEPTION WHEN check_violation THEN rejected:=true;
  END;
  IF NOT rejected THEN RAISE EXCEPTION 'Positive document approval was accepted'; END IF;
  IF has_table_privilege('anon','god_mode_ops.lee_distress_candidates','SELECT')
    OR has_table_privilege('authenticated','god_mode_ops.lee_recorded_document_intake','SELECT')
    OR has_table_privilege('service_role','god_mode_ops.lee_distress_candidates','UPDATE')
    OR has_table_privilege('service_role','god_mode_ops.lee_recorded_document_intake','DELETE') THEN
    RAISE EXCEPTION 'Private immutable intake privileges are too broad'; END IF;
  IF current_setting('god_mode.writes_enabled',true) IS DISTINCT FROM '0' THEN
    RAISE EXCEPTION 'Intake enabled general pipeline writes'; END IF;
END $$;
ROLLBACK;
SELECT 'PASS: review-only intake, isolated flags, exact fresh owner binding, immutable provenance, retry/conflict preservation and no approvals; all fixtures rolled back' AS result;
