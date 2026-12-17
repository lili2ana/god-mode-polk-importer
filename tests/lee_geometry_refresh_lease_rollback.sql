-- Synthetic authorized-path proof. Run only through the pinned staging runner.
-- Every fixture and every bridge mutation rolls back; no HTTP or outreach occurs.
BEGIN ISOLATION LEVEL REPEATABLE READ;
SET LOCAL statement_timeout='60s';
SET LOCAL god_mode.staging_project='ltwqgkcblvtscgldxvjw';
SET LOCAL god_mode.writes_enabled='0';
DO $$
BEGIN
  BEGIN
    PERFORM god_mode_ops.bridge_lee_master_to_held_leads(10);
    RAISE EXCEPTION 'Disabled bridge unexpectedly succeeded';
  EXCEPTION WHEN SQLSTATE '55000' THEN NULL;
  END;
END $$;
SET LOCAL god_mode.writes_enabled='1';

CREATE TEMP TABLE bridge_fixture_ids ON COMMIT DROP AS
SELECT repeat('0',16)||i::text AS parcel_id,
  CASE i WHEN 1 THEN 'human' WHEN 2 THEN 'county_conflict'
    WHEN 3 THEN 'managed' ELSE 'stale_cache' END AS scenario
FROM generate_series(1,4) i;
DO $$
BEGIN
  IF EXISTS(SELECT 1 FROM god_mode_ops.lee_parcel_qualification_screening s
    JOIN bridge_fixture_ids f USING(parcel_id)) THEN
    RAISE EXCEPTION 'Fixture identity collision; refusing to touch existing data';
  END IF;
END $$;
INSERT INTO god_mode_ops.lee_parcel_qualification_screening(parcel_id,county)
SELECT parcel_id,'Lee County' FROM bridge_fixture_ids;

CREATE TEMP TABLE bridge_fixture_sources ON COMMIT DROP AS
SELECT gen_random_uuid() AS fema,gen_random_uuid() AS nwi,
  gen_random_uuid() AS tax,gen_random_uuid() AS appraiser;
INSERT INTO god_mode_ops.fema_nfhl_static_datasets
  (dataset_id,product_id,source_url,archive_sha256,feature_count,load_status)
SELECT fema,'NFHL_12071C','https://msc.fema.gov/portal/downloadProduct?productID=NFHL_12071C',
  md5(fema::text)||md5(fema::text),1,'VALIDATED' FROM bridge_fixture_sources;
INSERT INTO god_mode_ops.nwi_static_datasets
  (dataset_id,source_url,archive_sha256,feature_count,load_status,validated_at,import_scope)
SELECT nwi,'https://documentst.ecosphere.fws.gov/wetlands/data/State-Downloads/FL_geopackage_wetlands.zip',
  md5(nwi::text)||md5(nwi::text),1,'VALIDATED',now(),
  extensions.ST_MakeEnvelope(-81.66,26.59,-81.63,26.61,4326) FROM bridge_fixture_sources;
INSERT INTO god_mode_ops.lee_tax_report_import_batches
  (batch_id,source_url,archive_sha256,row_count,validation_status,report_generated_date)
SELECT tax,'https://county-taxes.net/fl-lee/reports',md5(tax::text)||md5(tax::text),3,
  'VERIFIED_SOURCE',current_date FROM bridge_fixture_sources;
INSERT INTO god_mode_ops.lee_appraiser_import_batches
  (batch_id,source_url,archive_sha256,row_count,validation_status,report_date,valuation_year)
SELECT appraiser,'https://www.leepa.org/TaxRoll/ParcelData/LCPA_Parcel_Data_TXT.zip',
  md5(appraiser::text)||md5(appraiser::text),3,'VERIFIED_SOURCE',current_date,
  extract(year from current_date)::integer FROM bridge_fixture_sources;

INSERT INTO god_mode_ops.lee_parcel_geometry_evidence
  (parcel_id,source_strap,source_objectid,polygon_geojson,source_url)
SELECT parcel_id,parcel_id,999999999,
  '{"type":"Polygon","coordinates":[[[-81.65,26.60],[-81.6499,26.60],[-81.6499,26.6001],[-81.65,26.6001],[-81.65,26.60]]]}'::jsonb,
  'https://gismapserver.leegov.com/synthetic-rollback-test-only'
FROM bridge_fixture_ids WHERE scenario<>'stale_cache';
-- A current unchanged-source proof renews freshness without changing the
-- older geometry version or overlay lineage.
UPDATE god_mode_ops.lee_parcel_geometry_evidence g
  SET source_checked_at=now()-interval '100 days'
  FROM bridge_fixture_ids f WHERE f.parcel_id=g.parcel_id;
INSERT INTO god_mode_ops.lee_geometry_source_refresh
  (parcel_id,status,last_attempt_status,attempted_geometry_version_at,last_verified_at,verified_geometry_version_at)
SELECT g.parcel_id,'VERIFIED_CURRENT','VERIFIED_CURRENT',g.source_checked_at,now(),g.source_checked_at
FROM god_mode_ops.lee_parcel_geometry_evidence g JOIN bridge_fixture_ids f USING(parcel_id);

-- The production trigger normally creates these cache rows. This explicit upsert
-- also makes the fixture portable to a clean staging schema with the same tables.
INSERT INTO god_mode_ops.lee_parcel_geometry_postgis(parcel_id,source_checked_at,geom)
SELECT parcel_id,source_checked_at,
  extensions.ST_Multi(extensions.ST_GeomFromGeoJSON(polygon_geojson::text))
FROM god_mode_ops.lee_parcel_geometry_evidence g
JOIN bridge_fixture_ids f USING(parcel_id)
ON CONFLICT(parcel_id) DO UPDATE SET source_checked_at=EXCLUDED.source_checked_at,geom=EXCLUDED.geom;
INSERT INTO god_mode_ops.fema_nfhl_hazard_polygons
  (dataset_id,source_fld_ar_id,fld_zone,zone_subty,sfha_tf,geom)
SELECT fema,'SYNTHETIC_ROLLBACK_ONLY','X','AREA OF MINIMAL FLOOD HAZARD','F',
  extensions.ST_Multi(extensions.ST_MakeEnvelope(-81.65,26.60,-81.6499,26.6001,4326))
FROM bridge_fixture_sources;
INSERT INTO god_mode_ops.nwi_wetlands_polygons
  (dataset_id,feature_hash,attribute_code,wetland_type,feature_class,geom)
SELECT nwi,md5(nwi::text)||md5(nwi::text),'SYNTHETIC','Freshwater Pond','WETLAND',
  extensions.ST_Multi(extensions.ST_MakeEnvelope(-81.64,26.60,-81.6399,26.6001,4326))
FROM bridge_fixture_sources;
INSERT INTO god_mode_ops.lee_parcel_fema_intersections
  (parcel_id,local_dataset_id,fema_flood_zone,fema_flood_category,sfha_overlap_pct,
   mixed_zones,review_status,overlap_breakdown,source_feature_count,source_url,fema_coverage_pct)
SELECT parcel_id,fema,'X','Low (X-Unshaded)',0,false,'EVIDENCE_CAPTURED','[]'::jsonb,1,
  'https://msc.fema.gov/portal/downloadProduct?productID=NFHL_12071C',100
FROM bridge_fixture_ids CROSS JOIN bridge_fixture_sources WHERE scenario<>'stale_cache';
INSERT INTO god_mode_ops.lee_parcel_nwi_intersections
  (parcel_id,dataset_id,nwi_wetland_pct,nwi_mapped_coverage_pct,matched_wetland_features,
   matched_total_features,review_status,source_url,computed_at)
SELECT parcel_id,nwi,0,0,0,0,'REVIEW_REQUIRED',
  'https://documentst.ecosphere.fws.gov/wetlands/data/State-Downloads/FL_geopackage_wetlands.zip',now()
FROM bridge_fixture_ids CROSS JOIN bridge_fixture_sources WHERE scenario<>'stale_cache';
INSERT INTO god_mode_ops.lee_tax_report_import_observations
  (batch_id,parcel_id,normalized_strap,tax_year,reported_status,amount_due,delinquent_claimed)
SELECT tax,parcel_id,parcel_id,extract(year from current_date)::integer-2,'DELINQUENT',100,true
FROM bridge_fixture_ids CROSS JOIN bridge_fixture_sources WHERE scenario<>'stale_cache';
INSERT INTO god_mode_ops.lee_verified_owner_valuation
  (parcel_id,owner_name,current_site_address,appraiser_just_value_usd,valuation_year,
   source_authority,source_url,source_checked_at,verification_status,verified_at,import_batch_id)
SELECT parcel_id,'SYNTHETIC ROLLBACK OWNER','SYNTHETIC LEHIGH ACRES',10000,
  extract(year from current_date)::integer,'LEE_PROPERTY_APPRAISER',
  'https://www.leepa.org/TaxRoll/ParcelData/LCPA_Parcel_Data_TXT.zip',now(),'VERIFIED_SOURCE',now(),appraiser
FROM bridge_fixture_ids CROSS JOIN bridge_fixture_sources WHERE scenario<>'stale_cache';
INSERT INTO god_mode_ops.lee_verified_title_access
  (parcel_id,recorded_title_cleared,recorded_legal_access_verified,paved_road_verified,
   source_url,source_checked_at,verification_status,verified_at)
SELECT parcel_id,true,true,true,'https://or.leeclerk.org/synthetic-rollback-test-only',
  now(),'VERIFIED_SOURCE',now() FROM bridge_fixture_ids WHERE scenario<>'stale_cache';

-- Existing operator work must not be claimed or changed by the bridge.
INSERT INTO public.properties(parcel_id,county)
SELECT parcel_id,CASE WHEN scenario='county_conflict' THEN 'Polk' ELSE 'Lee County' END
FROM bridge_fixture_ids WHERE scenario IN ('human','county_conflict');
INSERT INTO public.leads(property_id,status,priority,outreach_status,notes)
SELECT p.id,'operator_review',5,'do_not_contact','Synthetic operator work must remain unchanged'
FROM public.properties p JOIN bridge_fixture_ids f USING(parcel_id) WHERE scenario='human';

SELECT god_mode_ops.refresh_lee_master_screening();
-- Deliberately forge cached eligibility without any source evidence.
UPDATE god_mode_ops.lee_master_screening m SET geometry_verified=true,fema_verified=true,
  nwi_verified=true,current_tax_verified=true,current_delinquency_verified=true,
  owner_value_verified=true,title_access_verified=true,fema_flood_category='Low (X-Unshaded)',
  sfha_overlap_pct=0,nwi_wetland_pct=0,evidence_screening_status='QUALIFIED_FOR_CONTACT_ENRICHMENT',
  eligible_for_contact=true FROM bridge_fixture_ids f
WHERE m.parcel_id=f.parcel_id AND f.scenario='stale_cache';

-- A current geometry lease cannot clear the independent advisory NWI hold.
DO $$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.v_lee_master_screening_source s
      JOIN bridge_fixture_ids f USING(parcel_id) WHERE scenario='managed'
        AND s.geometry_verified AND s.evidence_screening_status='HOLD_NWI_EVIDENCE') THEN
    RAISE EXCEPTION 'Current geometry proof failed to preserve the independent NWI hold';
  END IF;
END $$;
SELECT god_mode_ops.bridge_lee_master_to_held_leads(1000);
DO $$
BEGIN
  IF EXISTS(SELECT 1 FROM god_mode_ops.lee_held_lead_bridge b JOIN bridge_fixture_ids f USING(parcel_id)) THEN
    RAISE EXCEPTION 'Advisory evidence or forged cached eligibility created a fixture lead';
  END IF;
END $$;

-- Seed a previously managed held lead to test revocation under the current gate.
INSERT INTO public.properties(parcel_id,county)
SELECT parcel_id,'Lee County' FROM bridge_fixture_ids WHERE scenario='managed';
INSERT INTO public.leads(property_id,status,priority,outreach_status,notes)
SELECT p.id,'evidence_review_hold',0,'held',
  'Managed Lee evidence review hold. No contact enrichment, CRM export, acquisition approval or outreach authorized.'
FROM public.properties p JOIN bridge_fixture_ids f USING(parcel_id) WHERE scenario='managed';
INSERT INTO god_mode_ops.lee_held_lead_bridge(parcel_id,property_id,lead_id,bridge_state,reason)
SELECT p.parcel_id,p.id,l.id,'ACTIVE_HELD','READY_FOR_HELD_REVIEW'
FROM public.properties p JOIN public.leads l ON l.property_id=p.id
JOIN bridge_fixture_ids f USING(parcel_id) WHERE scenario='managed';
SELECT god_mode_ops.bridge_lee_master_to_held_leads(1000);
DO $$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.lee_held_lead_bridge b
      JOIN bridge_fixture_ids f USING(parcel_id) JOIN public.leads l ON l.id=b.lead_id
      WHERE f.scenario='managed' AND b.bridge_state='REVOKED_HELD'
      AND l.status='evidence_expired_hold' AND l.outreach_status='held') THEN
    RAISE EXCEPTION 'Current evidence hold did not revoke the managed held lead'; END IF;
END $$;

UPDATE public.leads l SET status='operator_review',outreach_status='do_not_contact'
FROM god_mode_ops.lee_held_lead_bridge b JOIN bridge_fixture_ids f USING(parcel_id)
WHERE l.id=b.lead_id AND f.scenario='managed';
SELECT god_mode_ops.bridge_lee_master_to_held_leads(1000);
DO $$
BEGIN
  IF NOT EXISTS(SELECT 1 FROM god_mode_ops.lee_held_lead_bridge b
      JOIN bridge_fixture_ids f USING(parcel_id) JOIN public.leads l ON l.id=b.lead_id
      WHERE f.scenario='managed' AND b.bridge_state='MANUAL_CONTROL'
      AND l.status='operator_review' AND l.outreach_status='do_not_contact') THEN
    RAISE EXCEPTION 'Operator override was overwritten'; END IF;
  IF EXISTS(SELECT 1 FROM public.leads l JOIN public.properties p ON p.id=l.property_id
      JOIN bridge_fixture_ids f USING(parcel_id) WHERE l.outreach_status NOT IN ('held','do_not_contact')) THEN
    RAISE EXCEPTION 'Fixture lead escaped its outreach hold'; END IF;
END $$;
ROLLBACK;
SELECT 'Geometry freshness lease preserved old geometry/overlay versions and all held lifecycle assertions passed; all fixtures rolled back' AS result;
