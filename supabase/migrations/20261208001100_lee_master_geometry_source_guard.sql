-- Change only the geometry-presence atom in the existing source view. Existing
-- columns, type signatures, evidence flags and screening precedence are retained.
-- A durable adverse source status or a proof for another geometry version holds
-- the parcel even when an older polygon and environmental results remain cached.
DO $master_geometry_source_guard$
DECLARE
  original_definition text;
  patched_definition text;
  original_columns jsonb;
  patched_columns jsonb;
  needle constant text := 'g.parcel_id IS NOT NULL';
  replacement constant text := $geometry_guard$(g.parcel_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM god_mode_ops.lee_geometry_source_refresh geometry_refresh_guard
    WHERE geometry_refresh_guard.parcel_id=g.parcel_id
      AND (geometry_refresh_guard.status IN ('SOURCE_CHANGED_REVIEW','NO_CURRENT_MATCH')
        OR geometry_refresh_guard.attempted_geometry_version_at IS DISTINCT FROM g.source_checked_at
        OR (geometry_refresh_guard.verified_geometry_version_at IS NOT NULL
          AND geometry_refresh_guard.verified_geometry_version_at IS DISTINCT FROM g.source_checked_at))
  ))$geometry_guard$;
BEGIN
  IF to_regclass('god_mode_ops.lee_geometry_source_refresh') IS NULL THEN
    RAISE EXCEPTION 'Geometry refresh schema must be applied before the master guard';
  END IF;
  SELECT pg_get_viewdef('god_mode_ops.v_lee_master_screening_source'::regclass,true)
    INTO original_definition;
  IF position('geometry_refresh_guard' IN original_definition)>0 THEN
    IF position('geometry_refresh_guard.attempted_geometry_version_at' IN original_definition)>0
       AND position('geometry_refresh_guard.verified_geometry_version_at' IN original_definition)>0
       AND position('SOURCE_CHANGED_REVIEW' IN original_definition)>0
       AND position('NO_CURRENT_MATCH' IN original_definition)>0 THEN
      RETURN;
    END IF;
    RAISE EXCEPTION 'Existing geometry source guard has an unexpected definition';
  END IF;
  IF position('lee_geometry_source_refresh' IN original_definition)>0 THEN
    RAISE EXCEPTION 'Unexpected existing geometry source-refresh integration';
  END IF;
  IF length(original_definition)-length(replace(original_definition,needle,''))<>length(needle) THEN
    RAISE EXCEPTION 'Expected exactly one geometry-presence atom; inspect the current view';
  END IF;
  SELECT jsonb_agg(jsonb_build_array(attname,atttypid,atttypmod,attcollation) ORDER BY attnum)
    INTO original_columns FROM pg_attribute
    WHERE attrelid='god_mode_ops.v_lee_master_screening_source'::regclass
      AND attnum>0 AND NOT attisdropped;
  patched_definition := replace(original_definition,needle,replacement);
  EXECUTE 'CREATE OR REPLACE VIEW god_mode_ops.v_lee_master_screening_source '
    || 'WITH (security_invoker=true) AS ' || patched_definition;
  SELECT jsonb_agg(jsonb_build_array(attname,atttypid,atttypmod,attcollation) ORDER BY attnum)
    INTO patched_columns FROM pg_attribute
    WHERE attrelid='god_mode_ops.v_lee_master_screening_source'::regclass
      AND attnum>0 AND NOT attisdropped;
  IF patched_columns IS DISTINCT FROM original_columns THEN
    RAISE EXCEPTION 'Geometry source guard changed the existing view column contract';
  END IF;
END $master_geometry_source_guard$;
REVOKE ALL ON god_mode_ops.v_lee_master_screening_source FROM PUBLIC,anon,authenticated;
