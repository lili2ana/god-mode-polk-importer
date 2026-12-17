-- Immutable, review-only Lee intake. No qualification, title or outreach release.
CREATE TABLE IF NOT EXISTS god_mode_ops.lee_distress_candidates (
  candidate_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  parcel_id text NOT NULL REFERENCES god_mode_ops.lee_parcel_qualification_screening(parcel_id),
  source_name text NOT NULL CHECK(source_name IN ('official_tax_collector','official_clerk')),
  source_record_id text NOT NULL CHECK(length(trim(source_record_id)) BETWEEN 1 AND 300),
  source_url text NOT NULL CHECK(source_url ~ '^https://(county-taxes[.]net/fl-lee/|lee[.]county-taxes[.]com/|or[.]leeclerk[.]org/|www[.]leeclerk[.]org/)'),
  source_sha256 text NOT NULL CHECK(source_sha256 ~ '^[a-f0-9]{64}$'),
  record_sha256 text NOT NULL CHECK(record_sha256 ~ '^[a-f0-9]{64}$'),
  source_capture_at timestamptz NOT NULL CHECK(source_capture_at<=now()),
  source_capture_version integer NOT NULL DEFAULT 1 CHECK(source_capture_version=1),
  source_receipt jsonb NOT NULL CHECK(jsonb_typeof(source_receipt)='object'),
  source_capture_sha256 text NOT NULL CHECK(source_capture_sha256 ~ '^[a-f0-9]{64}$'),
  signal_type text NOT NULL CHECK(signal_type IN ('tax_unpaid_observation','tax_certificate_delinquency','lis_pendens','notice_of_default')),
  reported_owner text CHECK(reported_owner IS NULL OR length(reported_owner)<=500),
  owner_name_snapshot text,
  owner_name_sha256 text CHECK(owner_name_sha256 IS NULL OR owner_name_sha256 ~ '^[a-f0-9]{64}$'),
  owner_source_batch_id uuid REFERENCES god_mode_ops.lee_appraiser_import_batches(batch_id),
  owner_source_checked_at timestamptz,
  owner_verified_at timestamptz,
  owner_binding_checked_at timestamptz NOT NULL DEFAULT now(),
  owner_comparison text NOT NULL DEFAULT 'REVIEW_REQUIRED'
    CHECK(owner_comparison IN ('REVIEW_REQUIRED','EXACT_TAX_ROLL_NAME_MATCH')),
  evidence jsonb NOT NULL CHECK(jsonb_typeof(evidence)='object'),
  payload_sha256 text NOT NULL CHECK(payload_sha256 ~ '^[a-f0-9]{64}$'),
  verification_status text NOT NULL DEFAULT 'REVIEW_REQUIRED' CHECK(verification_status='REVIEW_REQUIRED'),
  qualifying_distress boolean NOT NULL DEFAULT false CHECK(NOT qualifying_distress),
  active_distress_verified boolean NOT NULL DEFAULT false CHECK(NOT active_distress_verified),
  current_account_reconciled boolean NOT NULL DEFAULT false CHECK(NOT current_account_reconciled),
  current_certificate_status_verified boolean NOT NULL DEFAULT false CHECK(NOT current_certificate_status_verified),
  release_search_complete boolean NOT NULL DEFAULT false CHECK(NOT release_search_complete),
  owner_match_verified boolean NOT NULL DEFAULT false CHECK(NOT owner_match_verified),
  active boolean CHECK(active IS NULL),
  released boolean CHECK(released IS NULL),
  staged_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(parcel_id,source_name,source_record_id,record_sha256,source_capture_sha256,payload_sha256),
  CHECK(owner_comparison<>'EXACT_TAX_ROLL_NAME_MATCH' OR
    (owner_name_snapshot IS NOT NULL AND owner_source_batch_id IS NOT NULL
      AND owner_source_checked_at IS NOT NULL AND owner_verified_at IS NOT NULL
      AND reported_owner=owner_name_snapshot))
);

CREATE TABLE IF NOT EXISTS god_mode_ops.lee_recorded_document_intake (
  intake_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  parcel_id text NOT NULL REFERENCES god_mode_ops.lee_parcel_qualification_screening(parcel_id),
  source_name text NOT NULL CHECK(source_name IN ('official_tax_collector','official_clerk')),
  source_url text NOT NULL CHECK(source_url ~ '^https://(county-taxes[.]net/fl-lee/|lee[.]county-taxes[.]com/|or[.]leeclerk[.]org/|www[.]leeclerk[.]org/)'),
  instrument_reference text NOT NULL CHECK(length(trim(instrument_reference)) BETWEEN 1 AND 300),
  source_sha256 text NOT NULL CHECK(source_sha256 ~ '^[a-f0-9]{64}$'),
  document_sha256 text NOT NULL CHECK(document_sha256 ~ '^[a-f0-9]{64}$'),
  source_capture_at timestamptz NOT NULL CHECK(source_capture_at<=now()),
  source_capture_version integer NOT NULL DEFAULT 1 CHECK(source_capture_version=1),
  source_receipt jsonb NOT NULL CHECK(jsonb_typeof(source_receipt)='object'),
  source_capture_sha256 text NOT NULL CHECK(source_capture_sha256 ~ '^[a-f0-9]{64}$'),
  reported_owner text CHECK(reported_owner IS NULL OR length(reported_owner)<=500),
  owner_name_snapshot text,
  owner_name_sha256 text CHECK(owner_name_sha256 IS NULL OR owner_name_sha256 ~ '^[a-f0-9]{64}$'),
  owner_source_batch_id uuid REFERENCES god_mode_ops.lee_appraiser_import_batches(batch_id),
  owner_source_checked_at timestamptz,
  owner_verified_at timestamptz,
  owner_binding_checked_at timestamptz NOT NULL DEFAULT now(),
  owner_comparison text NOT NULL DEFAULT 'REVIEW_REQUIRED'
    CHECK(owner_comparison IN ('REVIEW_REQUIRED','EXACT_TAX_ROLL_NAME_MATCH')),
  evidence jsonb NOT NULL DEFAULT '{}'::jsonb CHECK(jsonb_typeof(evidence)='object'),
  evidence_candidates jsonb NOT NULL DEFAULT '[]'::jsonb CHECK(jsonb_typeof(evidence_candidates)='array'),
  payload_sha256 text NOT NULL CHECK(payload_sha256 ~ '^[a-f0-9]{64}$'),
  verification_status text NOT NULL DEFAULT 'REVIEW_REQUIRED' CHECK(verification_status='REVIEW_REQUIRED'),
  title_verified boolean NOT NULL DEFAULT false CHECK(NOT title_verified),
  legal_access_verified boolean NOT NULL DEFAULT false CHECK(NOT legal_access_verified),
  exact_frontage_verified boolean NOT NULL DEFAULT false CHECK(NOT exact_frontage_verified),
  owner_match_verified boolean NOT NULL DEFAULT false CHECK(NOT owner_match_verified),
  staged_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(parcel_id,source_name,instrument_reference,document_sha256,source_capture_sha256,payload_sha256),
  CHECK(owner_comparison<>'EXACT_TAX_ROLL_NAME_MATCH' OR
    (owner_name_snapshot IS NOT NULL AND owner_source_batch_id IS NOT NULL
      AND owner_source_checked_at IS NOT NULL AND owner_verified_at IS NOT NULL
      AND reported_owner=owner_name_snapshot))
);

-- Identical retries are INSERT ... ON CONFLICT DO NOTHING. New captures and
-- conflicting source/document hashes create separate records, never overwrite.
CREATE OR REPLACE FUNCTION god_mode_ops.bind_lee_qualification_intake()
RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER SET search_path='' AS $$
DECLARE owner_row record;
BEGIN
  IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'Qualification intake evidence is immutable'; END IF;
  IF current_user NOT IN ('postgres','service_role') THEN RAISE EXCEPTION 'backend only'; END IF;
  IF current_setting('god_mode.staging_project',true) IS DISTINCT FROM 'ltwqgkcblvtscgldxvjw'
    THEN RAISE EXCEPTION 'Pinned staging intake project required'; END IF;
  IF current_setting('god_mode.intake_writes_enabled',true) IS DISTINCT FROM '1'
    THEN RAISE EXCEPTION 'Review-only intake writes are disabled'; END IF;
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.lee_parcel_qualification_screening s
      WHERE s.parcel_id=NEW.parcel_id AND s.county='Lee County') THEN
    RAISE EXCEPTION 'Exact current Lee target required'; END IF;
  IF (NEW.source_name='official_tax_collector' AND NEW.source_url !~ '^https://(county-taxes[.]net/fl-lee/|lee[.]county-taxes[.]com/)')
    OR (NEW.source_name='official_clerk' AND NEW.source_url !~ '^https://(or[.]leeclerk[.]org/|www[.]leeclerk[.]org/)') THEN
    RAISE EXCEPTION 'Source authority and official URL do not match'; END IF;
  NEW.source_capture_sha256:=pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
    pg_catalog.jsonb_build_object('version',NEW.source_capture_version,'source',NEW.source_name,
      'source_sha256',NEW.source_sha256,'captured_epoch',extract(epoch FROM NEW.source_capture_at),
      'receipt',NEW.source_receipt)::text,'UTF8')),'hex');
  IF TG_TABLE_NAME='lee_recorded_document_intake' THEN
    NEW.payload_sha256:=pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
      pg_catalog.jsonb_build_object('evidence',NEW.evidence,'evidence_candidates',NEW.evidence_candidates,
        'reported_owner',NEW.reported_owner,'source_url',NEW.source_url)::text,'UTF8')),'hex');
  ELSE
    NEW.payload_sha256:=pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
      pg_catalog.jsonb_build_object('evidence',NEW.evidence,'signal_type',NEW.signal_type,
        'reported_owner',NEW.reported_owner,'source_url',NEW.source_url)::text,'UTF8')),'hex');
  END IF;
  -- Never trust caller-supplied owner binding or silently treat an appraiser
  -- name comparison as deed vesting, signatory authority or approved distress.
  NEW.owner_name_snapshot:=NULL; NEW.owner_name_sha256:=NULL;
  NEW.owner_source_batch_id:=NULL; NEW.owner_source_checked_at:=NULL; NEW.owner_verified_at:=NULL;
  NEW.owner_binding_checked_at:=now(); NEW.owner_comparison:='REVIEW_REQUIRED';
  SELECT o.owner_name,o.import_batch_id,o.source_checked_at,o.verified_at INTO owner_row
    FROM god_mode_ops.lee_verified_owner_valuation o
    JOIN god_mode_ops.lee_appraiser_import_batches b ON b.batch_id=o.import_batch_id
    WHERE o.parcel_id=NEW.parcel_id AND o.verification_status='VERIFIED_SOURCE'
      AND length(trim(o.owner_name))>0
      AND o.source_authority='LEE_PROPERTY_APPRAISER' AND b.validation_status='VERIFIED_SOURCE'
      AND o.source_url=b.source_url AND o.valuation_year=b.valuation_year
      AND o.source_checked_at BETWEEN now()-interval '45 days' AND now()
      AND o.verified_at BETWEEN o.source_checked_at AND now()
      AND b.report_date BETWEEN current_date-45 AND current_date
      AND b.archive_sha256 ~ '^[a-f0-9]{64}$';
  IF FOUND THEN
    NEW.owner_name_snapshot:=owner_row.owner_name;
    NEW.owner_name_sha256:=pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(owner_row.owner_name,'UTF8')),'hex');
    NEW.owner_source_batch_id:=owner_row.import_batch_id;
    NEW.owner_source_checked_at:=owner_row.source_checked_at; NEW.owner_verified_at:=owner_row.verified_at;
    IF NEW.reported_owner=owner_row.owner_name THEN NEW.owner_comparison:='EXACT_TAX_ROLL_NAME_MATCH'; END IF;
  END IF;
  RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION god_mode_ops.bind_lee_qualification_intake() FROM PUBLIC,anon,authenticated;

CREATE OR REPLACE TRIGGER lee_distress_candidates_immutable_intake BEFORE INSERT OR UPDATE OR DELETE
  ON god_mode_ops.lee_distress_candidates FOR EACH ROW EXECUTE FUNCTION god_mode_ops.bind_lee_qualification_intake();
CREATE OR REPLACE TRIGGER lee_recorded_document_immutable_intake BEFORE INSERT OR UPDATE OR DELETE
  ON god_mode_ops.lee_recorded_document_intake FOR EACH ROW EXECUTE FUNCTION god_mode_ops.bind_lee_qualification_intake();
ALTER TABLE god_mode_ops.lee_distress_candidates ENABLE ROW LEVEL SECURITY;
ALTER TABLE god_mode_ops.lee_recorded_document_intake ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON god_mode_ops.lee_distress_candidates,god_mode_ops.lee_recorded_document_intake FROM PUBLIC,anon,authenticated,service_role;
GRANT SELECT,INSERT ON god_mode_ops.lee_distress_candidates,god_mode_ops.lee_recorded_document_intake TO service_role;
