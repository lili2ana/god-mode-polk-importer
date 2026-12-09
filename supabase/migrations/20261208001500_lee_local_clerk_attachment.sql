-- Add a distinct, review-only path for an already saved Clerk attachment.
-- No remote fetch is claimed: source_capture_at is the time the local file was
-- reviewed, not the download date or evidence of a current official record.
-- Distress sources, release gates, owner binding and immutable hashes are unchanged.
ALTER TABLE god_mode_ops.lee_recorded_document_intake
  DROP CONSTRAINT lee_recorded_document_intake_source_name_check,
  DROP CONSTRAINT lee_recorded_document_intake_source_url_check;
ALTER TABLE god_mode_ops.lee_recorded_document_intake
  ADD CONSTRAINT lee_recorded_document_intake_source_name_check
    CHECK(source_name IN ('official_tax_collector','official_clerk','local_clerk_attachment')),
  ADD CONSTRAINT lee_recorded_document_intake_source_url_check CHECK(
    (source_name='official_tax_collector' AND source_url ~ '^https://(county-taxes[.]net/fl-lee/|lee[.]county-taxes[.]com/)') OR
    (source_name='official_clerk' AND source_url ~ '^https://(or[.]leeclerk[.]org/|www[.]leeclerk[.]org/)') OR
    (source_name='local_clerk_attachment' AND source_url ~ '^https://1leecountyclerkfl-govqa[.]s3[.]amazonaws[.]com/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}[.]pdf$')),
  ADD CONSTRAINT lee_recorded_document_intake_local_provenance_check CHECK(
    (source_name='local_clerk_attachment' AND
      evidence->'provenance_status' IS NOT DISTINCT FROM '"LOCAL_ATTACHMENT_UNVERIFIED"'::jsonb AND
      source_receipt->'provenance_status' IS NOT DISTINCT FROM '"LOCAL_ATTACHMENT_UNVERIFIED"'::jsonb AND
      evidence->'observed_official_download' IS NOT DISTINCT FROM 'false'::jsonb AND
      source_receipt->'observed_official_download' IS NOT DISTINCT FROM 'false'::jsonb) OR
    (source_name<>'local_clerk_attachment' AND
      evidence->>'provenance_status' IS DISTINCT FROM 'LOCAL_ATTACHMENT_UNVERIFIED' AND
      source_receipt->>'provenance_status' IS DISTINCT FROM 'LOCAL_ATTACHMENT_UNVERIFIED' AND
      evidence->'observed_official_download' IS DISTINCT FROM 'false'::jsonb AND
      source_receipt->'observed_official_download' IS DISTINCT FROM 'false'::jsonb));
COMMENT ON CONSTRAINT lee_recorded_document_intake_local_provenance_check
  ON god_mode_ops.lee_recorded_document_intake IS
  'Local attachment capture time means local review only; origin, remote download and continuing official status remain unverified. Never approves title, access, frontage or owner authority.';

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
  -- A saved local attachment is not a witnessed official download. Preserve
  -- that limitation in both immutable evidence and its capture receipt.
  IF NEW.source_name='local_clerk_attachment' THEN
    IF TG_TABLE_NAME<>'lee_recorded_document_intake'
      OR NEW.source_url !~ '^https://1leecountyclerkfl-govqa[.]s3[.]amazonaws[.]com/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}[.]pdf$' THEN
      RAISE EXCEPTION 'Local Clerk attachment requires the pinned unsigned GovQA PDF URL'; END IF;
    IF NEW.evidence->'provenance_status' IS DISTINCT FROM '"LOCAL_ATTACHMENT_UNVERIFIED"'::jsonb
      OR NEW.source_receipt->'provenance_status' IS DISTINCT FROM '"LOCAL_ATTACHMENT_UNVERIFIED"'::jsonb
      OR NEW.evidence->'observed_official_download' IS DISTINCT FROM 'false'::jsonb
      OR NEW.source_receipt->'observed_official_download' IS DISTINCT FROM 'false'::jsonb THEN
      RAISE EXCEPTION 'Local attachment must retain unverified provenance and no witnessed official download'; END IF;
  ELSIF TG_TABLE_NAME='lee_recorded_document_intake' AND
    (NEW.evidence->>'provenance_status'='LOCAL_ATTACHMENT_UNVERIFIED'
      OR NEW.source_receipt->>'provenance_status'='LOCAL_ATTACHMENT_UNVERIFIED'
      OR NEW.evidence->'observed_official_download'='false'::jsonb
      OR NEW.source_receipt->'observed_official_download'='false'::jsonb) THEN
    RAISE EXCEPTION 'Local attachment provenance cannot use an official source kind';
  END IF;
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

