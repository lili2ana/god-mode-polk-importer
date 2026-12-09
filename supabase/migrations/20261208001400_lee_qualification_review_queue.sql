-- Read current review work from immutable captures. No approval route is exposed.
CREATE INDEX IF NOT EXISTS lee_distress_capture_idx
  ON god_mode_ops.lee_distress_candidates(source_name,source_capture_at DESC);
CREATE INDEX IF NOT EXISTS lee_distress_parcel_capture_idx
  ON god_mode_ops.lee_distress_candidates(parcel_id,source_capture_at DESC);
CREATE INDEX IF NOT EXISTS lee_document_parcel_capture_idx
  ON god_mode_ops.lee_recorded_document_intake(parcel_id,source_capture_at DESC);

CREATE OR REPLACE VIEW god_mode_ops.v_lee_qualification_review_queue
WITH (security_invoker=true) AS
WITH captures AS (
  SELECT c.*,max(source_capture_at) OVER(PARTITION BY parcel_id) AS latest_capture_at
  FROM god_mode_ops.lee_distress_candidates c
), current_capture AS (
  SELECT c.*,count(*) OVER(PARTITION BY parcel_id) AS conflicting_latest_records
  FROM captures c WHERE source_capture_at=latest_capture_at
), compared AS (
  SELECT c.*,
    COALESCE(c.owner_comparison='EXACT_TAX_ROLL_NAME_MATCH'
      AND o.import_batch_id=c.owner_source_batch_id
      AND o.owner_name=c.owner_name_snapshot AND o.owner_name=c.reported_owner
      AND o.source_checked_at=c.owner_source_checked_at
      AND o.verified_at>=c.owner_verified_at
      AND o.verification_status='VERIFIED_SOURCE'
      AND o.source_authority='LEE_PROPERTY_APPRAISER'
      AND o.source_checked_at BETWEEN now()-interval '45 days' AND now()
      AND o.verified_at BETWEEN o.source_checked_at AND now()
      AND b.validation_status='VERIFIED_SOURCE' AND b.source_url=o.source_url
      AND b.valuation_year=o.valuation_year
      AND b.report_date BETWEEN current_date-45 AND current_date,false) AS owner_binding_current,
    c.source_capture_at BETWEEN now()-interval '26 hours' AND now() AS source_capture_current
  FROM current_capture c
  JOIN god_mode_ops.lee_parcel_qualification_screening s USING(parcel_id)
  LEFT JOIN god_mode_ops.lee_verified_owner_valuation o USING(parcel_id)
  LEFT JOIN god_mode_ops.lee_appraiser_import_batches b ON b.batch_id=o.import_batch_id
  WHERE s.county='Lee County'
)
SELECT candidate_id,parcel_id,source_name,source_record_id,source_url,source_sha256,
  record_sha256,source_capture_at,source_capture_sha256,source_receipt,
  conflicting_latest_records,source_capture_current,owner_binding_current,
  COALESCE(evidence->'candidate_rules_passed'='true'::jsonb,false) AS historical_preliminary_checks_passed,
  CASE
    WHEN conflicting_latest_records<>1 THEN 'SOURCE_CONFLICT_REVIEW'
    WHEN NOT source_capture_current THEN 'SOURCE_REFRESH_REQUIRED'
    WHEN NOT owner_binding_current THEN 'OWNER_RECONCILIATION_REQUIRED'
    WHEN evidence->'candidate_rules_passed'='true'::jsonb THEN 'CURRENT_ACCOUNT_CERTIFICATE_AND_RELEASE_REVIEW'
    ELSE 'SOURCE_STATUS_RECONCILIATION_REQUIRED'
  END AS review_next_step,
  verification_status,qualifying_distress,active_distress_verified,
  current_account_reconciled,current_certificate_status_verified,release_search_complete,
  owner_match_verified,active,released,evidence,staged_at
FROM compared;
REVOKE ALL ON god_mode_ops.v_lee_qualification_review_queue FROM PUBLIC,anon,authenticated;
GRANT SELECT ON god_mode_ops.v_lee_qualification_review_queue TO service_role;
