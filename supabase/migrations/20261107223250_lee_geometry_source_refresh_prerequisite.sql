-- Create the geometry-refresh relation before the Lee master and NWI scope views.
-- The idempotent 20261208001000 migration on main remains valid for existing histories.
-- Reverify existing county geometry without changing its version or overlays.
CREATE TABLE IF NOT EXISTS god_mode_ops.lee_geometry_source_refresh (
  parcel_id text PRIMARY KEY REFERENCES god_mode_ops.lee_parcel_geometry_evidence(parcel_id),
  last_attempt_at timestamptz NOT NULL DEFAULT now(),
  status text NOT NULL CHECK(status IN
    ('VERIFIED_CURRENT','SOURCE_CHANGED_REVIEW','NO_CURRENT_MATCH','SOURCE_ERROR')),
  last_attempt_status text NOT NULL CHECK(last_attempt_status IN
    ('VERIFIED_CURRENT','SOURCE_CHANGED_REVIEW','NO_CURRENT_MATCH','SOURCE_ERROR')),
  attempted_geometry_version_at timestamptz NOT NULL,
  last_verified_at timestamptz,
  verified_geometry_version_at timestamptz,
  current_source_url text CHECK(current_source_url IS NULL OR
    current_source_url LIKE 'https://gismapserver.leegov.com/%'),
  observed_geometry_sha256 text CHECK(observed_geometry_sha256 IS NULL OR
    observed_geometry_sha256 ~ '^[a-f0-9]{64}$'),
  error_category text,
  CHECK((last_verified_at IS NULL)=(verified_geometry_version_at IS NULL)),
  CHECK(status<>'VERIFIED_CURRENT' OR (last_verified_at IS NOT NULL
    AND verified_geometry_version_at=attempted_geometry_version_at)),
  CHECK(status NOT IN ('SOURCE_CHANGED_REVIEW','NO_CURRENT_MATCH') OR last_verified_at IS NULL)
);
ALTER TABLE god_mode_ops.lee_geometry_source_refresh ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON god_mode_ops.lee_geometry_source_refresh FROM PUBLIC,anon,authenticated;
GRANT SELECT,INSERT,UPDATE ON god_mode_ops.lee_geometry_source_refresh TO service_role;
CREATE INDEX IF NOT EXISTS lee_geometry_source_refresh_attempt_idx
  ON god_mode_ops.lee_geometry_source_refresh(last_attempt_at);
