-- Renew geometry freshness only through exact unchanged-source proof.
-- Overlay lineage continues to reference the original geometry version timestamp.
-- Known source changes/no-matches and mismatched versions remain held.
CREATE OR REPLACE VIEW god_mode_ops.v_lee_held_lead_source
WITH (security_invoker=true) AS
SELECT s.parcel_id,s.county,
  CASE
    WHEN r.status IN ('SOURCE_CHANGED_REVIEW','NO_CURRENT_MATCH')
      THEN 'HOLD_GEOMETRY_SOURCE_REVIEW'
    WHEN r.parcel_id IS NOT NULL AND (
      r.attempted_geometry_version_at IS DISTINCT FROM g.source_checked_at
      OR (r.verified_geometry_version_at IS NOT NULL AND
        r.verified_geometry_version_at IS DISTINCT FROM g.source_checked_at)
      OR r.last_verified_at>now()) THEN 'HOLD_GEOMETRY_SOURCE_VERSION'
    WHEN s.evidence_screening_status IS DISTINCT FROM 'QUALIFIED_FOR_CONTACT_ENRICHMENT'
      THEN s.evidence_screening_status
    WHEN NOT COALESCE(s.geometry_verified AND s.fema_verified AND s.nwi_verified
      AND s.current_tax_verified AND s.current_delinquency_verified
      AND s.owner_value_verified AND s.title_access_verified,false)
      THEN 'HOLD_SOURCE_VERIFICATION'
    WHEN NOT COALESCE(coalesce(
      CASE WHEN r.status IN ('VERIFIED_CURRENT','SOURCE_ERROR')
        AND r.verified_geometry_version_at=g.source_checked_at
        AND r.last_verified_at BETWEEN g.source_checked_at AND now()
        THEN r.last_verified_at END,g.source_checked_at)
      BETWEEN now()-interval '90 days' AND now()
      AND p.parcel_id IS NOT NULL AND p.source_checked_at=g.source_checked_at
      AND f.source_checked_at BETWEEN g.source_checked_at AND now()
      AND fd.retrieved_at BETWEEN now()-interval '90 days' AND now()
      AND fd.product_id='NFHL_12071C'
      AND fd.source_url='https://msc.fema.gov/portal/downloadProduct?productID=NFHL_12071C'
      AND fd.layer_name='S_Fld_Haz_Ar'
      AND f.fema_coverage_pct>=99.5 AND NOT f.mixed_zones
      AND f.review_status='EVIDENCE_CAPTURED',false)
      THEN 'HOLD_FRESH_FEMA_GEOMETRY'
    WHEN EXISTS(SELECT 1 FROM god_mode_ops.fema_nfhl_source_quarantine q
      WHERE q.dataset_id=f.local_dataset_id AND extensions.ST_Intersects(p.geom,q.envelope))
      THEN 'HOLD_FEMA_SOURCE_QUARANTINE'
    WHEN NOT COALESCE(n.computed_at BETWEEN g.source_checked_at AND now()
      AND nd.retrieved_at BETWEEN now()-interval '90 days' AND now()
      AND nd.validated_at BETWEEN nd.retrieved_at-interval '1 day' AND now()
      AND nd.source_url='https://documentst.ecosphere.fws.gov/wetlands/data/State-Downloads/FL_geopackage_wetlands.zip'
      AND nd.spatial_scope='LEE_QUEUE_BBOX',false)
      THEN 'HOLD_FRESH_NWI'
    WHEN NOT COALESCE(s.tax_amount_due>0
      AND tx.report_generated_date BETWEEN current_date-90 AND current_date
      AND tx.loaded_at<=now(),false) THEN 'HOLD_POSITIVE_CURRENT_TAX_DEBT'
    WHEN NOT COALESCE(ov.source_checked_at BETWEEN now()-interval '90 days' AND now()
      AND ov.verified_at BETWEEN ov.source_checked_at AND now()
      AND ab.validation_status='VERIFIED_SOURCE'
      AND ab.source_url=ov.source_url AND ab.archive_sha256 ~ '^[a-f0-9]{64}$'
      AND ab.report_date BETWEEN current_date-90 AND current_date
      AND ab.valuation_year=ov.valuation_year,false)
      THEN 'HOLD_APPRAISER_BATCH_PROVENANCE'
    WHEN NOT COALESCE(ta.source_checked_at BETWEEN now()-interval '90 days' AND now()
      AND ta.verified_at BETWEEN ta.source_checked_at AND now(),false)
      THEN 'HOLD_FRESH_TITLE_ACCESS'
    ELSE 'READY_FOR_HELD_REVIEW'
  END AS bridge_reason
FROM god_mode_ops.v_lee_master_screening_source s
LEFT JOIN god_mode_ops.lee_parcel_geometry_evidence g USING(parcel_id)
LEFT JOIN god_mode_ops.lee_geometry_source_refresh r USING(parcel_id)
LEFT JOIN god_mode_ops.lee_parcel_geometry_postgis p USING(parcel_id)
LEFT JOIN god_mode_ops.lee_parcel_fema_intersections f USING(parcel_id)
LEFT JOIN god_mode_ops.fema_nfhl_static_datasets fd ON fd.dataset_id=f.local_dataset_id
LEFT JOIN god_mode_ops.lee_parcel_nwi_intersections n USING(parcel_id)
LEFT JOIN god_mode_ops.nwi_static_datasets nd ON nd.dataset_id=n.dataset_id
LEFT JOIN god_mode_ops.lee_verified_owner_valuation ov USING(parcel_id)
LEFT JOIN god_mode_ops.lee_appraiser_import_batches ab ON ab.batch_id=ov.import_batch_id
LEFT JOIN god_mode_ops.lee_verified_title_access ta USING(parcel_id)
LEFT JOIN LATERAL (
  SELECT b.report_generated_date,b.loaded_at
  FROM god_mode_ops.lee_tax_report_import_observations o
  JOIN god_mode_ops.lee_tax_report_import_batches b USING(batch_id)
  WHERE o.parcel_id=s.parcel_id AND b.validation_status='VERIFIED_SOURCE'
  ORDER BY b.report_generated_date DESC,o.imported_at DESC LIMIT 1
) tx ON true;
REVOKE ALL ON god_mode_ops.v_lee_held_lead_source FROM PUBLIC,anon,authenticated;
GRANT SELECT ON god_mode_ops.v_lee_held_lead_source TO service_role;
