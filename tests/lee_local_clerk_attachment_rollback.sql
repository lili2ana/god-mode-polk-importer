-- Local attachment provenance regression. Every synthetic row rolls back.
-- This fixture never fetches an official source or attests a remote download.
BEGIN ISOLATION LEVEL REPEATABLE READ;
SET LOCAL statement_timeout='60s';
SET LOCAL god_mode.staging_project='ltwqgkcblvtscgldxvjw';
SET LOCAL god_mode.intake_writes_enabled='1';
SET LOCAL god_mode.writes_enabled='0';
CREATE TEMP TABLE local_attachment_fixture ON COMMIT DROP AS
SELECT repeat('Z',15)||'LA' AS parcel_id,now()-interval '2 minutes' AS reviewed_at;
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM god_mode_ops.lee_parcel_qualification_screening s
    JOIN local_attachment_fixture f USING(parcel_id)) THEN RAISE EXCEPTION 'Fixture identity collision'; END IF;
END $$;
CREATE TEMP TABLE local_attachment_baseline ON COMMIT DROP AS
SELECT (SELECT md5(coalesce(string_agg(id::text||':'||property_id::text||':'||status||':'||outreach_status,
  ',' ORDER BY id),'')) FROM public.leads) AS leads_hash,
  (SELECT md5(coalesce(string_agg(parcel_id||':'||eligible_for_contact::text||':'||
    evidence_screening_status||':'||evaluated_at::text,',' ORDER BY parcel_id),''))
    FROM god_mode_ops.lee_master_screening) AS master_hash,
  (SELECT pg_get_constraintdef(oid) FROM pg_constraint
    WHERE conrelid='god_mode_ops.lee_distress_candidates'::regclass
      AND conname='lee_distress_candidates_source_name_check') AS distress_source_constraint;
INSERT INTO god_mode_ops.lee_parcel_qualification_screening(parcel_id,county)
SELECT parcel_id,'Lee County' FROM local_attachment_fixture;

CREATE FUNCTION pg_temp.insert_local_attachment(
  kind text DEFAULT 'local_clerk_attachment',
  address text DEFAULT 'https://1leecountyclerkfl-govqa.s3.amazonaws.com/2cce34bd-21cc-11ed-a868-136f1fefb508.pdf',
  proof jsonb DEFAULT '{"synthetic_rollback_only":true,"provenance_status":"LOCAL_ATTACHMENT_UNVERIFIED","observed_official_download":false}'::jsonb,
  receipt jsonb DEFAULT '{"synthetic_rollback_only":true,"provenance_status":"LOCAL_ATTACHMENT_UNVERIFIED","observed_official_download":false}'::jsonb,
  titleflag boolean DEFAULT false, accessflag boolean DEFAULT false,
  frontageflag boolean DEFAULT false, ownerflag boolean DEFAULT false,
  reviewstatus text DEFAULT 'REVIEW_REQUIRED',
  extraction jsonb DEFAULT '[{"page":1,"candidate":"synthetic unapproved local extraction"}]'::jsonb)
RETURNS void LANGUAGE sql AS $$
  INSERT INTO god_mode_ops.lee_recorded_document_intake
    (parcel_id,source_name,source_url,instrument_reference,source_sha256,document_sha256,
     source_capture_at,source_receipt,evidence,evidence_candidates,title_verified,
     legal_access_verified,exact_frontage_verified,owner_match_verified,verification_status)
  SELECT parcel_id,kind,address,'SYNTHETIC LOCAL ATTACHMENT ONLY',repeat('a',64),repeat('b',64),
    reviewed_at,receipt,proof,extraction,titleflag,accessflag,frontageflag,ownerflag,reviewstatus
  FROM local_attachment_fixture ON CONFLICT DO NOTHING;
$$;
SELECT pg_temp.insert_local_attachment();
SELECT pg_temp.insert_local_attachment();
DO $$ BEGIN
  IF (SELECT count(*) FROM god_mode_ops.lee_recorded_document_intake d
    JOIN local_attachment_fixture f USING(parcel_id))<>1 THEN
    RAISE EXCEPTION 'Identical local attachment retry was not idempotent'; END IF;
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.lee_recorded_document_intake d
    JOIN local_attachment_fixture f USING(parcel_id)
    WHERE d.source_name='local_clerk_attachment' AND d.source_capture_at=f.reviewed_at
      AND d.source_receipt->'observed_official_download'='false'::jsonb
      AND d.evidence->>'provenance_status'='LOCAL_ATTACHMENT_UNVERIFIED'
      AND d.verification_status='REVIEW_REQUIRED' AND NOT d.title_verified
      AND NOT d.legal_access_verified AND NOT d.exact_frontage_verified AND NOT d.owner_match_verified
      AND d.owner_comparison='REVIEW_REQUIRED' AND d.owner_name_snapshot IS NULL
      AND d.source_capture_sha256 ~ '^[a-f0-9]{64}$' AND d.payload_sha256 ~ '^[a-f0-9]{64}$') THEN
    RAISE EXCEPTION 'Local intake lost its unverified capture or mandatory holds'; END IF;
END $$;
-- Changing extraction retains a distinct immutable payload rather than overwriting.
SELECT pg_temp.insert_local_attachment(extraction=>'[{"page":1,"candidate":"different held extraction"}]'::jsonb);
DO $$ BEGIN
  IF (SELECT count(DISTINCT payload_sha256) FROM god_mode_ops.lee_recorded_document_intake d
    JOIN local_attachment_fixture f USING(parcel_id))<>2 THEN
    RAISE EXCEPTION 'Conflicting local extraction was overwritten'; END IF;
END $$;

-- Reject signed URLs and every alteration to the pinned unsigned URL class.
DO $$
DECLARE address text; rejected boolean;
BEGIN
  FOR address IN SELECT unnest(ARRAY[
    'https://1leecountyclerkfl-govqa.s3.amazonaws.com/2cce34bd-21cc-11ed-a868-136f1fefb508.pdf?X-Amz-Signature=SYNTHETIC',
    'https://1leecountyclerkfl-govqa.s3.amazonaws.com/2cce34bd-21cc-11ed-a868-136f1fefb508.pdf#fragment',
    'https://1leecountyclerkfl-govqa.s3.amazonaws.com.evil.invalid/2cce34bd-21cc-11ed-a868-136f1fefb508.pdf',
    'https://1leecountyclerkfl-govqa.s3.amazonaws.com:443/2cce34bd-21cc-11ed-a868-136f1fefb508.pdf',
    'https://user@1leecountyclerkfl-govqa.s3.amazonaws.com/2cce34bd-21cc-11ed-a868-136f1fefb508.pdf',
    'https://1leecountyclerkfl-govqa.s3.amazonaws.com/subdir/2cce34bd-21cc-11ed-a868-136f1fefb508.pdf',
    'http://1leecountyclerkfl-govqa.s3.amazonaws.com/2cce34bd-21cc-11ed-a868-136f1fefb508.pdf',
    'https://or.leeclerk.org/synthetic-local-attachment']) LOOP
    rejected:=false;
    BEGIN PERFORM pg_temp.insert_local_attachment(address=>address);
    EXCEPTION WHEN OTHERS THEN
      IF SQLERRM<>'Local Clerk attachment requires the pinned unsigned GovQA PDF URL' THEN RAISE; END IF;
      rejected:=true;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'Invalid local attachment URL was accepted'; END IF;
  END LOOP;
END $$;

-- Both independently hashed provenance objects must explicitly retain the limitation.
DO $$
DECLARE broken jsonb; rejected boolean;
BEGIN
  FOR broken IN SELECT value FROM jsonb_array_elements('[
    {},
    {"provenance_status":"LOCAL_ATTACHMENT_UNVERIFIED"},
    {"observed_official_download":false},
    {"provenance_status":"OFFICIAL_DOWNLOAD","observed_official_download":false},
    {"provenance_status":"LOCAL_ATTACHMENT_UNVERIFIED","observed_official_download":true},
    {"provenance_status":"LOCAL_ATTACHMENT_UNVERIFIED","observed_official_download":"false"},
    {"provenance_status":"LOCAL_ATTACHMENT_UNVERIFIED","observed_official_download":null}
  ]'::jsonb) LOOP
    rejected:=false;
    BEGIN PERFORM pg_temp.insert_local_attachment(proof=>broken);
    EXCEPTION WHEN OTHERS THEN
      IF SQLERRM<>'Local attachment must retain unverified provenance and no witnessed official download' THEN RAISE; END IF;
      rejected:=true;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'Missing or false evidence provenance was accepted'; END IF;
    rejected:=false;
    BEGIN PERFORM pg_temp.insert_local_attachment(receipt=>broken);
    EXCEPTION WHEN OTHERS THEN
      IF SQLERRM<>'Local attachment must retain unverified provenance and no witnessed official download' THEN RAISE; END IF;
      rejected:=true;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'Missing or false receipt provenance was accepted'; END IF;
  END LOOP;
END $$;

DO $$
DECLARE rejected boolean; kind text;
BEGIN
  -- Changing only the source kind cannot turn the local attachment into official evidence.
  FOR kind IN SELECT unnest(ARRAY['official_clerk','official_tax_collector']) LOOP
    rejected:=false;
    BEGIN PERFORM pg_temp.insert_local_attachment(kind=>kind,address=>
      CASE kind WHEN 'official_clerk' THEN 'https://or.leeclerk.org/synthetic-rollback-only'
      ELSE 'https://county-taxes.net/fl-lee/reports/synthetic-rollback-only' END);
    EXCEPTION WHEN OTHERS THEN
      IF SQLERRM<>'Local attachment provenance cannot use an official source kind' THEN RAISE; END IF;
      rejected:=true;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'Local provenance masqueraded as an official source'; END IF;
  END LOOP;
  -- Every existing release flag remains independently guarded.
  FOR kind IN SELECT unnest(ARRAY['title','access','frontage','owner','status']) LOOP
    rejected:=false;
    BEGIN PERFORM pg_temp.insert_local_attachment(titleflag=>(kind='title'),accessflag=>(kind='access'),
      frontageflag=>(kind='frontage'),ownerflag=>(kind='owner'),
      reviewstatus=>CASE kind WHEN 'status' THEN 'VERIFIED_SOURCE' ELSE 'REVIEW_REQUIRED' END);
    EXCEPTION WHEN check_violation THEN rejected:=true;
    END;
    IF NOT rejected THEN RAISE EXCEPTION 'Local attachment approval was accepted: %',kind; END IF;
  END LOOP;
  rejected:=false;
  BEGIN
    UPDATE god_mode_ops.lee_recorded_document_intake d SET document_sha256=repeat('c',64)
    FROM local_attachment_fixture f WHERE d.parcel_id=f.parcel_id;
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM<>'Qualification intake evidence is immutable' THEN RAISE; END IF;
    rejected:=true;
  END;
  IF NOT rejected THEN RAISE EXCEPTION 'Local file hash mutation succeeded'; END IF;
  rejected:=false;
  BEGIN
    INSERT INTO god_mode_ops.lee_distress_candidates
      (parcel_id,source_name,source_record_id,source_url,source_sha256,record_sha256,
       source_capture_at,source_receipt,signal_type,evidence)
    SELECT parcel_id,'local_clerk_attachment','SYNTHETIC LOCAL DISTRESS INVALID',
      'https://1leecountyclerkfl-govqa.s3.amazonaws.com/2cce34bd-21cc-11ed-a868-136f1fefb508.pdf',
      repeat('a',64),repeat('b',64),reviewed_at,
      '{"provenance_status":"LOCAL_ATTACHMENT_UNVERIFIED","observed_official_download":false}'::jsonb,
      'tax_unpaid_observation',
      '{"provenance_status":"LOCAL_ATTACHMENT_UNVERIFIED","observed_official_download":false}'::jsonb
    FROM local_attachment_fixture;
  EXCEPTION WHEN OTHERS THEN
    IF SQLERRM<>'Local Clerk attachment requires the pinned unsigned GovQA PDF URL' THEN RAISE; END IF;
    rejected:=true;
  END;
  IF NOT rejected THEN RAISE EXCEPTION 'Local document source entered distress intake'; END IF;
END $$;
-- Prior official intake shape still works without claiming the local file was downloaded.
SELECT pg_temp.insert_local_attachment(kind=>'official_clerk',
  address=>'https://or.leeclerk.org/synthetic-rollback-only',
  proof=>'{"synthetic_rollback_only":true}'::jsonb,receipt=>'{"synthetic_rollback_only":true}'::jsonb);

DO $$ BEGIN
  IF (SELECT distress_source_constraint FROM local_attachment_baseline) IS DISTINCT FROM
    (SELECT pg_get_constraintdef(oid) FROM pg_constraint
      WHERE conrelid='god_mode_ops.lee_distress_candidates'::regclass
        AND conname='lee_distress_candidates_source_name_check') THEN
    RAISE EXCEPTION 'Distress source policy changed'; END IF;
  IF (SELECT master_hash FROM local_attachment_baseline) IS DISTINCT FROM
    (SELECT md5(coalesce(string_agg(parcel_id||':'||eligible_for_contact::text||':'||
      evidence_screening_status||':'||evaluated_at::text,',' ORDER BY parcel_id),''))
      FROM god_mode_ops.lee_master_screening) THEN RAISE EXCEPTION 'Master screening changed'; END IF;
  IF (SELECT leads_hash FROM local_attachment_baseline) IS DISTINCT FROM
    (SELECT md5(coalesce(string_agg(id::text||':'||property_id::text||':'||status||':'||outreach_status,
      ',' ORDER BY id),'')) FROM public.leads) THEN RAISE EXCEPTION 'Lead/outreach state changed'; END IF;
  IF current_setting('god_mode.writes_enabled',true) IS DISTINCT FROM '0' THEN
    RAISE EXCEPTION 'Local intake enabled general pipeline writes'; END IF;
  IF has_table_privilege('anon','god_mode_ops.lee_recorded_document_intake','SELECT')
    OR has_table_privilege('authenticated','god_mode_ops.lee_recorded_document_intake','INSERT')
    OR has_table_privilege('service_role','god_mode_ops.lee_recorded_document_intake','UPDATE') THEN
    RAISE EXCEPTION 'Private immutable document privileges are too broad'; END IF;
END $$;
ROLLBACK;
SELECT 'PASS: local attachment provenance retained; signed URLs, official masquerading, distress intake and approvals rejected; all fixtures rolled back' AS result;
