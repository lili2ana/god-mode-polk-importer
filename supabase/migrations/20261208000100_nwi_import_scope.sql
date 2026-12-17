-- The canonical scope and geometry-refresh relations are created before the master view.
-- This PR migration must preserve the existing master view and its other guards.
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
  AND n.computed_at>=GREATEST(d.validated_at,p.source_checked_at)
  AND extensions.ST_Covers(d.import_scope,p.geom);
REVOKE ALL ON god_mode_ops.v_lee_scoped_nwi_intersections FROM PUBLIC,anon,authenticated;
GRANT SELECT ON god_mode_ops.v_lee_scoped_nwi_intersections TO service_role;
