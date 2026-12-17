-- Run after the Lee migrations on the disposable lee_master_test database.
BEGIN;
DO $$
DECLARE
  parcel constant text := '00000000000000001';
  fema_url constant text := 'https://msc.fema.gov/portal/downloadProduct?productID=NFHL_12071C';
  nwi_url constant text := 'https://documentst.ecosphere.fws.gov/wetlands/data/State-Downloads/FL_geopackage_wetlands.zip';
  checked_at constant timestamptz := now()-interval '1 day';
  fema_id uuid;
  nwi_id uuid;
  result record;
BEGIN
  IF current_database() <> 'lee_master_test' THEN
    RAISE EXCEPTION 'This fixture requires the disposable lee_master_test database';
  END IF;

  INSERT INTO god_mode_ops.lee_parcel_qualification_screening(parcel_id,county,qualification_status)
  VALUES (parcel,'Lee County','PENDING_SCREENING');
  INSERT INTO god_mode_ops.lee_parcel_geometry_evidence
    (parcel_id,source_strap,source_objectid,polygon_geojson,source_url,source_checked_at)
  VALUES (parcel,parcel,1,'{"type":"Polygon","coordinates":[[[-82,26],[-81.9,26],[-81.9,26.1],[-82,26.1],[-82,26]]]}',
    'https://gismapserver.leegov.com/fixture',checked_at);
  INSERT INTO god_mode_ops.fema_nfhl_static_datasets
    (product_id,source_url,archive_sha256,load_status,feature_count)
  VALUES ('NFHL_12071C',fema_url,repeat('a',64),'VALIDATED',1) RETURNING dataset_id INTO fema_id;
  INSERT INTO god_mode_ops.lee_parcel_fema_intersections
    (parcel_id,fema_flood_zone,fema_flood_category,sfha_overlap_pct,mixed_zones,
     review_status,overlap_breakdown,source_feature_count,source_url,local_dataset_id,fema_coverage_pct)
  VALUES (parcel,'X','Low (X-Unshaded)',0,false,'EVIDENCE_CAPTURED','[]',1,fema_url,fema_id,100);
  INSERT INTO god_mode_ops.nwi_static_datasets (source_url,archive_sha256,load_status,feature_count,validated_at)
  VALUES (nwi_url,repeat('b',64),'VALIDATED',1,checked_at) RETURNING dataset_id INTO nwi_id;
  INSERT INTO god_mode_ops.lee_parcel_nwi_intersections
    (parcel_id,dataset_id,nwi_wetland_pct,nwi_mapped_coverage_pct,matched_wetland_features,
     matched_total_features,review_status,source_url)
  VALUES (parcel,nwi_id,10,10,1,1,'REVIEW_REQUIRED',nwi_url);

  SELECT * INTO STRICT result FROM god_mode_ops.v_lee_master_screening_source WHERE parcel_id=parcel;
  ASSERT result.historical_site_address IS NULL, 'missing historical intake must be optional';
  ASSERT NOT result.current_tax_verified, 'missing official tax must not be verified';
  ASSERT result.evidence_screening_status='HOLD_NWI_EVIDENCE', 'legacy unknown crop must hold';

  UPDATE god_mode_ops.nwi_static_datasets SET import_scope=extensions.ST_MakeEnvelope(-82,26,-81.95,26.1,4326)
  WHERE dataset_id=nwi_id;
  ASSERT (SELECT NOT nwi_verified FROM god_mode_ops.v_lee_master_screening_source WHERE parcel_id=parcel),
    'a partially contained parcel must hold';

  UPDATE god_mode_ops.nwi_static_datasets SET import_scope=extensions.ST_MakeEnvelope(-82,26,-81.9,26.1,4326)
  WHERE dataset_id=nwi_id;
  ASSERT (SELECT nwi_verified AND evidence_screening_status='HOLD_WETLAND_REVIEW'
          FROM god_mode_ops.v_lee_master_screening_source WHERE parcel_id=parcel),
    'boundary-inclusive containment must retain mapped wetlands for review';
  ASSERT EXISTS (SELECT 1 FROM god_mode_ops.v_lee_scoped_nwi_intersections WHERE parcel_id=parcel),
    'the PR scope view must retain the same contained observation';

  UPDATE god_mode_ops.lee_parcel_nwi_intersections SET computed_at=checked_at-interval '1 second'
  WHERE parcel_id=parcel;
  ASSERT (SELECT NOT nwi_verified FROM god_mode_ops.v_lee_master_screening_source WHERE parcel_id=parcel),
    'intersection older than the crop must hold';

  UPDATE god_mode_ops.lee_parcel_nwi_intersections SET computed_at=checked_at WHERE parcel_id=parcel;
  UPDATE god_mode_ops.lee_parcel_geometry_evidence SET source_checked_at=now() WHERE parcel_id=parcel;
  ASSERT (SELECT NOT nwi_verified FROM god_mode_ops.v_lee_master_screening_source WHERE parcel_id=parcel),
    'intersection older than the parcel geometry must hold';
  ASSERT NOT EXISTS (SELECT 1 FROM god_mode_ops.v_lee_scoped_nwi_intersections WHERE parcel_id=parcel),
    'the PR scope view must also reject an intersection for an older parcel geometry';

  UPDATE god_mode_ops.lee_parcel_nwi_intersections
  SET computed_at=now(),nwi_wetland_pct=0,nwi_mapped_coverage_pct=0,
      matched_wetland_features=0,matched_total_features=0 WHERE parcel_id=parcel;
  ASSERT god_mode_ops.refresh_lee_master_screening()=1, 'private refresh must materialize the fixture row';
  ASSERT (SELECT evidence_screening_status='HOLD_NWI_EVIDENCE' AND NOT eligible_for_contact
          FROM god_mode_ops.lee_master_screening WHERE parcel_id=parcel),
    'zero wetlands awaiting review must not clear screening';
  INSERT INTO god_mode_ops.lee_geometry_source_refresh
    (parcel_id,status,last_attempt_status,attempted_geometry_version_at)
  VALUES (parcel,'NO_CURRENT_MATCH','NO_CURRENT_MATCH',now());
  ASSERT (SELECT NOT geometry_verified AND evidence_screening_status='HOLD_GEOMETRY_RECONCILIATION'
          FROM god_mode_ops.v_lee_master_screening_source WHERE parcel_id=parcel),
    'cached geometry cannot clear an adverse current source check';
  RAISE NOTICE 'Lee master NWI scope, geometry source guard, and private refresh checks passed';
END $$;
ROLLBACK;
