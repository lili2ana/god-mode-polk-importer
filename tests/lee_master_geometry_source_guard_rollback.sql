-- Synthetic source-view and cached-master proof. Apply the geometry source
-- refresh schema/master guard first; execute only in pinned private staging.
-- Every synthetic source and every materialized refresh rolls back. No HTTP,
-- CRM export, held-lead bridge, contact enrichment, or outreach is invoked.
BEGIN ISOLATION LEVEL REPEATABLE READ;
SET LOCAL statement_timeout='60s';
SET LOCAL lock_timeout='5s';
SET LOCAL god_mode.staging_project='ltwqgkcblvtscgldxvjw';
SET LOCAL god_mode.writes_enabled='0';
DO $$ BEGIN
  IF current_database()<>'postgres' THEN RAISE EXCEPTION 'Unexpected staging database'; END IF;
END $$;

CREATE TEMP TABLE master_geometry_fixture ON COMMIT DROP AS
SELECT 'Z'||upper(substr(replace(gen_random_uuid()::text,'-',''),1,16)) AS parcel_id,
       now()-interval '1 day' AS original_version,
       gen_random_uuid() AS fema_id,gen_random_uuid() AS nwi_id,gen_random_uuid() AS tax_id;
DO $$ BEGIN
  IF EXISTS(SELECT 1 FROM god_mode_ops.lee_parcel_qualification_screening s
      JOIN master_geometry_fixture f USING(parcel_id)) THEN
    RAISE EXCEPTION 'Synthetic geometry identity collision';
  END IF;
END $$;
INSERT INTO god_mode_ops.lee_parcel_qualification_screening(parcel_id,county)
SELECT parcel_id,'Lee County' FROM master_geometry_fixture;
INSERT INTO god_mode_ops.lee_parcel_geometry_evidence
  (parcel_id,source_strap,source_objectid,polygon_geojson,source_url,source_checked_at)
SELECT parcel_id,parcel_id,999999999,
  '{"type":"Polygon","coordinates":[[[-81.65,26.60],[-81.6499,26.60],[-81.6499,26.6001],[-81.65,26.6001],[-81.65,26.60]]]}'::jsonb,
  'https://gismapserver.leegov.com/synthetic-geometry-rollback-only',original_version
FROM master_geometry_fixture;
INSERT INTO god_mode_ops.fema_nfhl_static_datasets
  (dataset_id,product_id,source_url,archive_sha256,feature_count,load_status)
SELECT fema_id,'NFHL_12071C','https://msc.fema.gov/portal/downloadProduct?productID=NFHL_12071C',
  md5(fema_id::text)||md5(fema_id::text),1,'VALIDATED' FROM master_geometry_fixture;
INSERT INTO god_mode_ops.nwi_static_datasets
  (dataset_id,source_url,archive_sha256,feature_count,load_status,validated_at,import_scope)
SELECT nwi_id,'https://documentst.ecosphere.fws.gov/wetlands/data/State-Downloads/FL_geopackage_wetlands.zip',
  md5(nwi_id::text)||md5(nwi_id::text),1,'VALIDATED',now(),
  extensions.ST_MakeEnvelope(-81.66,26.59,-81.64,26.61,4326) FROM master_geometry_fixture;
INSERT INTO god_mode_ops.lee_parcel_fema_intersections
  (parcel_id,local_dataset_id,fema_flood_zone,fema_flood_category,sfha_overlap_pct,mixed_zones,
   review_status,overlap_breakdown,source_feature_count,source_url,fema_coverage_pct)
SELECT parcel_id,fema_id,'X','Low (X-Unshaded)',0,false,'EVIDENCE_CAPTURED','[]'::jsonb,1,
  'https://msc.fema.gov/portal/downloadProduct?productID=NFHL_12071C',100 FROM master_geometry_fixture;
INSERT INTO god_mode_ops.lee_parcel_nwi_intersections
  (parcel_id,dataset_id,nwi_wetland_pct,nwi_mapped_coverage_pct,matched_wetland_features,
   matched_total_features,review_status,source_url,computed_at)
SELECT parcel_id,nwi_id,0,0,0,0,'REVIEW_REQUIRED',
  'https://documentst.ecosphere.fws.gov/wetlands/data/State-Downloads/FL_geopackage_wetlands.zip',now()
FROM master_geometry_fixture;
INSERT INTO god_mode_ops.lee_tax_report_import_batches
  (batch_id,source_url,archive_sha256,row_count,validation_status,report_generated_date)
SELECT tax_id,'https://county-taxes.net/fl-lee/reports',md5(tax_id::text)||md5(tax_id::text),1,
  'VERIFIED_SOURCE',current_date FROM master_geometry_fixture;
INSERT INTO god_mode_ops.lee_tax_report_import_observations
  (batch_id,parcel_id,normalized_strap,tax_year,reported_status,amount_due,delinquent_claimed)
SELECT tax_id,parcel_id,parcel_id,extract(year FROM current_date)::integer-2,'DELINQUENT',100,true
FROM master_geometry_fixture;
INSERT INTO god_mode_ops.lee_verified_owner_valuation
  (parcel_id,owner_name,current_site_address,appraiser_just_value_usd,valuation_year,
   source_authority,source_url,source_checked_at,verification_status,verified_at)
SELECT parcel_id,'SYNTHETIC GEOMETRY TEST OWNER','SYNTHETIC LEHIGH ACRES',10000,
  extract(year FROM current_date)::integer,'LEE_PROPERTY_APPRAISER',
  'https://www.leepa.org/TaxRoll/ParcelData/LCPA_Parcel_Data_TXT.zip',now(),'VERIFIED_SOURCE',now()
FROM master_geometry_fixture;
INSERT INTO god_mode_ops.lee_verified_title_access
  (parcel_id,recorded_title_cleared,recorded_legal_access_verified,paved_road_verified,
   source_url,source_checked_at,verification_status,verified_at)
SELECT parcel_id,true,true,true,'https://or.leeclerk.org/synthetic-geometry-rollback-only',
  now(),'VERIFIED_SOURCE',now() FROM master_geometry_fixture;

DO $$ BEGIN
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.v_lee_master_screening_source s
      JOIN master_geometry_fixture f USING(parcel_id)
      WHERE s.geometry_verified AND s.evidence_screening_status='HOLD_NWI_EVIDENCE') THEN
    RAISE EXCEPTION 'Legacy source fixture did not establish the positive geometry baseline';
  END IF;
END $$;
CREATE TEMP TABLE master_geometry_unchanged_flags ON COMMIT DROP AS
SELECT to_jsonb(s)-'geometry_verified'-'evidence_screening_status'-'geometry_checked_at' AS snapshot
FROM god_mode_ops.v_lee_master_screening_source s JOIN master_geometry_fixture f USING(parcel_id);

INSERT INTO god_mode_ops.lee_geometry_source_refresh
  (parcel_id,last_attempt_at,last_attempt_status,status,attempted_geometry_version_at,
   last_verified_at,verified_geometry_version_at,current_source_url,observed_geometry_sha256)
SELECT parcel_id,now(),'VERIFIED_CURRENT','VERIFIED_CURRENT',original_version,now(),original_version,
  'https://gismapserver.leegov.com/synthetic-geometry-rollback-only',repeat('a',64)
FROM master_geometry_fixture;

CREATE FUNCTION pg_temp.assert_geometry_state(expect_verified boolean)
RETURNS void LANGUAGE plpgsql AS $$
DECLARE source_row record; cached_row record;
BEGIN
  SELECT s.* INTO STRICT source_row FROM god_mode_ops.v_lee_master_screening_source s
    JOIN master_geometry_fixture f USING(parcel_id);
  IF source_row.geometry_verified IS DISTINCT FROM expect_verified THEN
    RAISE EXCEPTION 'Source geometry status did not match expected proof state';
  END IF;
  IF (to_jsonb(source_row)-'geometry_verified'-'evidence_screening_status'-'geometry_checked_at')
      IS DISTINCT FROM (SELECT snapshot FROM master_geometry_unchanged_flags) THEN
    RAISE EXCEPTION 'Geometry refresh changed an unrelated source-view evidence flag or value';
  END IF;
  IF NOT expect_verified AND source_row.evidence_screening_status<>'HOLD_GEOMETRY_RECONCILIATION' THEN
    RAISE EXCEPTION 'Adverse geometry proof did not receive first-priority geometry hold';
  END IF;
  PERFORM god_mode_ops.refresh_lee_master_screening();
  SELECT m.* INTO STRICT cached_row FROM god_mode_ops.lee_master_screening m
    JOIN master_geometry_fixture f USING(parcel_id);
  IF cached_row.geometry_verified IS DISTINCT FROM expect_verified
     OR cached_row.eligible_for_contact THEN
    RAISE EXCEPTION 'Cached master did not preserve the geometry proof and independent wetland hold';
  END IF;
END $$;
SELECT pg_temp.assert_geometry_state(true);

-- Known changed geometry blocks the untouched source polygon and old results.
UPDATE god_mode_ops.lee_geometry_source_refresh r SET status='SOURCE_CHANGED_REVIEW',
  last_attempt_status='SOURCE_CHANGED_REVIEW',last_attempt_at=now(),
  last_verified_at=NULL,verified_geometry_version_at=NULL
FROM master_geometry_fixture f WHERE r.parcel_id=f.parcel_id;
SELECT pg_temp.assert_geometry_state(false);
-- An outage following an adverse observation records the failed attempt while
-- retaining the adverse state. It must never revive the original cached proof.
UPDATE god_mode_ops.lee_geometry_source_refresh r SET last_attempt_status='SOURCE_ERROR',
  error_category='SYNTHETIC_TRANSPORT_ERROR',last_attempt_at=now()
FROM master_geometry_fixture f WHERE r.parcel_id=f.parcel_id;
SELECT pg_temp.assert_geometry_state(false);
UPDATE god_mode_ops.lee_geometry_source_refresh r SET status='NO_CURRENT_MATCH',
  last_attempt_status='NO_CURRENT_MATCH',error_category=NULL,last_attempt_at=now()
FROM master_geometry_fixture f WHERE r.parcel_id=f.parcel_id;
SELECT pg_temp.assert_geometry_state(false);

-- A first transient error without prior adverse proof retains the existing
-- source evidence; the held-view lease separately enforces its original age.
-- Reset only this uncommitted synthetic refresh fixture to model a first attempt.
DELETE FROM god_mode_ops.lee_geometry_source_refresh r USING master_geometry_fixture f
WHERE r.parcel_id=f.parcel_id;
INSERT INTO god_mode_ops.lee_geometry_source_refresh
  (parcel_id,last_attempt_at,last_attempt_status,status,attempted_geometry_version_at,error_category)
SELECT parcel_id,now(),'SOURCE_ERROR','SOURCE_ERROR',original_version,'SYNTHETIC_TRANSPORT_ERROR'
FROM master_geometry_fixture;
SELECT pg_temp.assert_geometry_state(true);

-- Attempt/proof metadata for another version cannot validate current geometry.
UPDATE god_mode_ops.lee_geometry_source_refresh r SET
  attempted_geometry_version_at=f.original_version-interval '1 hour'
FROM master_geometry_fixture f WHERE r.parcel_id=f.parcel_id;
SELECT pg_temp.assert_geometry_state(false);
UPDATE god_mode_ops.lee_geometry_source_refresh r SET attempted_geometry_version_at=f.original_version,
  verified_geometry_version_at=f.original_version-interval '2 hours',last_verified_at=now()
FROM master_geometry_fixture f WHERE r.parcel_id=f.parcel_id;
SELECT pg_temp.assert_geometry_state(false);
UPDATE god_mode_ops.lee_geometry_source_refresh r SET verified_geometry_version_at=f.original_version
FROM master_geometry_fixture f WHERE r.parcel_id=f.parcel_id;
SELECT pg_temp.assert_geometry_state(true);

-- A newly imported geometry version needs a matching source refresh record.
UPDATE god_mode_ops.lee_parcel_geometry_evidence g SET source_checked_at=f.original_version+interval '1 hour'
FROM master_geometry_fixture f WHERE g.parcel_id=f.parcel_id;
SELECT pg_temp.assert_geometry_state(false);
UPDATE god_mode_ops.lee_geometry_source_refresh r SET status='VERIFIED_CURRENT',
  last_attempt_status='VERIFIED_CURRENT',attempted_geometry_version_at=f.original_version+interval '1 hour',
  last_verified_at=now(),verified_geometry_version_at=f.original_version+interval '1 hour',error_category=NULL
FROM master_geometry_fixture f WHERE r.parcel_id=f.parcel_id;
SELECT pg_temp.assert_geometry_state(true);
ROLLBACK;
SELECT 'PASS: source identity holds, version guards, unchanged evidence flags, cached eligibility, and recovery; all synthetic changes rolled back' AS result;
