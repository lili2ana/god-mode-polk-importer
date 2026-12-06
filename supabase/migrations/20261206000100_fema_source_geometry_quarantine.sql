-- Preserve invalid official source fingerprints without repairing hazard shapes.
-- Only parcels outside every quarantined feature envelope may be intersected.
CREATE TABLE IF NOT EXISTS god_mode_ops.fema_nfhl_source_quarantine (
  dataset_id uuid NOT NULL REFERENCES god_mode_ops.fema_nfhl_static_datasets(dataset_id),
  source_fld_ar_id text NOT NULL,
  source_geometry_sha256 text NOT NULL CHECK(source_geometry_sha256 ~ '^[a-f0-9]{64}$'),
  invalid_reason text NOT NULL,
  envelope extensions.geometry(Polygon,4326) NOT NULL,
  recorded_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY(dataset_id,source_fld_ar_id),
  CHECK(extensions.ST_IsValid(envelope) AND NOT extensions.ST_IsEmpty(envelope))
);
ALTER TABLE god_mode_ops.fema_nfhl_source_quarantine ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE god_mode_ops.fema_nfhl_source_quarantine FROM PUBLIC,anon,authenticated;
CREATE INDEX IF NOT EXISTS fema_source_quarantine_envelope_gix
  ON god_mode_ops.fema_nfhl_source_quarantine USING gist(envelope);
