-- Store the actual EPSG:4326 query envelope only after a complete official import.
-- Legacy rows deliberately retain NULL scope; polygon extents cannot prove coverage.
ALTER TABLE god_mode_ops.nwi_static_datasets
  ADD COLUMN IF NOT EXISTS import_scope extensions.geometry(Polygon,4326);
ALTER TABLE god_mode_ops.nwi_static_datasets
  ADD CONSTRAINT nwi_import_scope_valid CHECK (import_scope IS NULL OR (
    extensions.ST_IsValid(import_scope) AND NOT extensions.ST_IsEmpty(import_scope)
    AND extensions.ST_Equals(import_scope,extensions.ST_Envelope(import_scope))
    AND extensions.ST_XMin(import_scope)>-83 AND extensions.ST_XMax(import_scope)<-80
    AND extensions.ST_YMin(import_scope)>25 AND extensions.ST_YMax(import_scope)<28
  ));

CREATE OR REPLACE VIEW god_mode_ops.v_lee_scoped_nwi_intersections
WITH (security_invoker=true) AS
SELECT n.* FROM god_mode_ops.lee_parcel_nwi_intersections n
JOIN god_mode_ops.nwi_static_datasets d USING(dataset_id)
JOIN god_mode_ops.lee_parcel_geometry_postgis p USING(parcel_id)
WHERE d.load_status='VALIDATED' AND d.feature_count>0
  AND d.validated_at IS NOT NULL AND d.import_scope IS NOT NULL
  AND d.archive_sha256 ~ '^[a-f0-9]{64}$' AND n.source_url=d.source_url
  AND n.computed_at>=d.validated_at
  AND extensions.ST_Covers(d.import_scope,p.geom);
REVOKE ALL ON god_mode_ops.v_lee_scoped_nwi_intersections FROM PUBLIC,anon,authenticated;
GRANT SELECT ON god_mode_ops.v_lee_scoped_nwi_intersections TO service_role;

CREATE OR REPLACE VIEW god_mode_ops.v_lee_master_screening_source
WITH (security_invoker=true)
AS
WITH intake AS (
  SELECT DISTINCT ON (parcel_id) parcel_id, raw_row->>5 AS historical_site_address
  FROM god_mode_ops.lee_tax_report_intake
  ORDER BY parcel_id,source_checked_at DESC,id DESC
),
tax AS (
  SELECT DISTINCT ON (o.parcel_id)
    o.parcel_id,o.tax_year,o.reported_status,o.delinquent_claimed,
    o.amount_due,b.report_generated_date,b.source_url,
    b.validation_status,b.archive_sha256
  FROM god_mode_ops.lee_tax_report_import_observations o
  JOIN god_mode_ops.lee_tax_report_import_batches b ON b.batch_id=o.batch_id
  WHERE b.validation_status='VERIFIED_SOURCE'
  ORDER BY o.parcel_id,b.report_generated_date DESC,o.imported_at DESC
),
base AS (
SELECT
  s.parcel_id,s.county,i.historical_site_address,
  g.source_url AS geometry_source_url,g.source_checked_at AS geometry_checked_at,
  (
    g.parcel_id IS NOT NULL
    AND NOT EXISTS (
      SELECT 1 FROM god_mode_ops.lee_geometry_source_refresh geometry_refresh_guard
      WHERE geometry_refresh_guard.parcel_id=g.parcel_id
        AND (
          geometry_refresh_guard.status IN ('SOURCE_CHANGED_REVIEW','NO_CURRENT_MATCH')
          OR geometry_refresh_guard.attempted_geometry_version_at IS DISTINCT FROM g.source_checked_at
          OR (geometry_refresh_guard.verified_geometry_version_at IS NOT NULL
              AND geometry_refresh_guard.verified_geometry_version_at IS DISTINCT FROM g.source_checked_at)
        )
    )
    AND g.source_url LIKE 'https://gismapserver.leegov.com/%'
    AND g.source_objectid>0
    AND g.polygon_geojson->>'type' IN ('Polygon','MultiPolygon')
  ) AS geometry_verified,
  f.fema_flood_zone,f.fema_flood_category,f.sfha_overlap_pct,
  f.fema_coverage_pct,f.source_url AS fema_source_url,
  (
    f.parcel_id IS NOT NULL AND f.local_dataset_id IS NOT NULL
    AND fd.load_status='VALIDATED' AND fd.feature_count>0
    AND fd.archive_sha256 ~ '^[a-f0-9]{64}$'
    AND f.source_url=fd.source_url
  ) AS fema_verified,
  (
    f.parcel_id IS NOT NULL AND f.local_dataset_id IS NOT NULL
    AND fd.load_status='VALIDATED' AND fd.feature_count>0
    AND f.source_url=fd.source_url
    AND f.fema_flood_category='Low (X-Unshaded)'
    AND f.review_status='EVIDENCE_CAPTURED'
    AND f.mixed_zones=false
    AND f.sfha_overlap_pct=0
    AND COALESCE(f.fema_coverage_pct,0)>=99
  ) AS fema_clear,
  n.nwi_wetland_pct,n.nwi_mapped_coverage_pct,n.source_url AS nwi_source_url,
  (
    n.parcel_id IS NOT NULL AND nd.load_status='VALIDATED'
    AND nd.feature_count>0 AND nd.validated_at IS NOT NULL
    AND nd.archive_sha256 ~ '^[a-f0-9]{64}$'
    AND n.source_url=nd.source_url
    AND (n.nwi_wetland_pct > 0 OR (n.review_status='EVIDENCE_CAPTURED' AND n.nwi_mapped_coverage_pct>0))
  ) AS nwi_verified,
  tax.tax_year AS verified_tax_year,tax.reported_status AS tax_reported_status,
  tax.amount_due AS tax_amount_due,tax.source_url AS tax_source_url,
  (
    tax.parcel_id IS NOT NULL
    AND tax.report_generated_date >= CURRENT_DATE-90
    AND tax.archive_sha256 ~ '^[a-f0-9]{64}$'
  ) AS current_tax_verified,
  (
    tax.parcel_id IS NOT NULL AND tax.report_generated_date>=CURRENT_DATE-90
    AND tax.reported_status='DELINQUENT' AND tax.delinquent_claimed
    AND tax.tax_year<EXTRACT(year FROM CURRENT_DATE)::integer
    AND tax.report_generated_date >= make_date(tax.tax_year+1,4,1)
  ) AS current_delinquency_verified,
  ov.owner_name,ov.current_site_address,ov.appraiser_just_value_usd,
  ov.source_url AS appraiser_source_url,
  (
    ov.parcel_id IS NOT NULL AND ov.verification_status='VERIFIED_SOURCE'
    AND ov.verified_at IS NOT NULL
    AND ov.source_checked_at>=now()-interval '90 days'
    AND ov.valuation_year>=EXTRACT(year FROM CURRENT_DATE)::integer-1
    AND ov.current_site_address ILIKE '%LEHIGH ACRES%'
  ) AS owner_value_verified,
  (
    ta.parcel_id IS NOT NULL AND ta.verification_status='VERIFIED_SOURCE'
    AND ta.verified_at IS NOT NULL
    AND ta.recorded_title_cleared AND ta.recorded_legal_access_verified
    AND ta.paved_road_verified
    AND ta.source_checked_at>=now()-interval '90 days'
  ) AS title_access_verified,
  COALESCE(r.status='GEOMETRY_UNRESOLVED',false) AS geometry_reconciliation_hold
FROM god_mode_ops.lee_parcel_qualification_screening s
LEFT JOIN intake i ON i.parcel_id=s.parcel_id
LEFT JOIN god_mode_ops.lee_parcel_geometry_evidence g ON g.parcel_id=s.parcel_id
LEFT JOIN god_mode_ops.lee_parcel_geometry_reconciliation r ON r.parcel_id=s.parcel_id
LEFT JOIN god_mode_ops.lee_parcel_fema_intersections f ON f.parcel_id=s.parcel_id
LEFT JOIN god_mode_ops.fema_nfhl_static_datasets fd ON fd.dataset_id=f.local_dataset_id
LEFT JOIN god_mode_ops.v_lee_scoped_nwi_intersections n ON n.parcel_id=s.parcel_id
LEFT JOIN god_mode_ops.nwi_static_datasets nd ON nd.dataset_id=n.dataset_id
LEFT JOIN tax ON tax.parcel_id=s.parcel_id
LEFT JOIN god_mode_ops.lee_verified_owner_valuation ov ON ov.parcel_id=s.parcel_id
LEFT JOIN god_mode_ops.lee_verified_title_access ta ON ta.parcel_id=s.parcel_id
WHERE s.county='Lee County'
)
SELECT b.*,
 CASE
  WHEN NOT b.geometry_verified OR b.geometry_reconciliation_hold
    THEN 'HOLD_GEOMETRY_RECONCILIATION'
  WHEN NOT b.fema_verified THEN 'HOLD_FEMA_EVIDENCE'
  WHEN NOT b.fema_clear THEN 'HOLD_FLOOD_REVIEW'
  WHEN NOT b.nwi_verified THEN 'HOLD_NWI_EVIDENCE'
  WHEN b.nwi_wetland_pct>=30 THEN 'REJECT_WETLANDS_THRESHOLD'
  WHEN b.nwi_wetland_pct>0 THEN 'HOLD_WETLAND_REVIEW'
  WHEN NOT b.current_tax_verified THEN 'HOLD_CURRENT_TAX_EVIDENCE'
  WHEN NOT b.current_delinquency_verified THEN 'HOLD_NO_VERIFIED_DISTRESS'
  WHEN NOT b.owner_value_verified THEN 'HOLD_OWNERSHIP_VALUATION'
  WHEN NOT b.title_access_verified THEN 'HOLD_TITLE_ACCESS'
  ELSE 'QUALIFIED_FOR_CONTACT_ENRICHMENT'
 END AS evidence_screening_status
FROM base b;
REVOKE ALL ON god_mode_ops.v_lee_master_screening_source FROM PUBLIC,anon,authenticated;
