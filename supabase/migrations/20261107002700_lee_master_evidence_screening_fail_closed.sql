
-- Lee County God Mode: fail-closed evidence unification and screening.
-- Never promotes an applicant from static geometry, stale 2024 tax snapshots,
-- raw tax imports, unvalidated environmental datasets, or unchecked titles.
CREATE TABLE IF NOT EXISTS god_mode_ops.lee_verified_owner_valuation (
  parcel_id text PRIMARY KEY REFERENCES god_mode_ops.lee_parcel_qualification_screening(parcel_id),
  owner_name text NOT NULL CHECK (length(btrim(owner_name)) > 0),
  current_site_address text NOT NULL CHECK (length(btrim(current_site_address)) > 0),
  appraiser_just_value_usd numeric(14,2) NOT NULL CHECK (appraiser_just_value_usd > 0),
  valuation_year integer NOT NULL CHECK (valuation_year BETWEEN 2020 AND 2100),
  source_authority text NOT NULL CHECK (source_authority='LEE_PROPERTY_APPRAISER'),
  source_url text NOT NULL CHECK (source_url LIKE 'https://%'),
  source_checked_at timestamptz NOT NULL,
  verification_status text NOT NULL DEFAULT 'REVIEW_REQUIRED'
    CHECK (verification_status IN ('REVIEW_REQUIRED','VERIFIED_SOURCE','REJECTED_SOURCE')),
  verified_at timestamptz,
  CHECK (verification_status <> 'VERIFIED_SOURCE' OR verified_at IS NOT NULL)
);
ALTER TABLE god_mode_ops.lee_verified_owner_valuation ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON god_mode_ops.lee_verified_owner_valuation FROM PUBLIC,anon,authenticated;

CREATE TABLE IF NOT EXISTS god_mode_ops.lee_verified_title_access (
  parcel_id text PRIMARY KEY REFERENCES god_mode_ops.lee_parcel_qualification_screening(parcel_id),
  recorded_title_cleared boolean NOT NULL DEFAULT false,
  recorded_legal_access_verified boolean NOT NULL DEFAULT false,
  paved_road_verified boolean NOT NULL DEFAULT false,
  source_url text NOT NULL CHECK (source_url LIKE 'https://%'),
  source_checked_at timestamptz NOT NULL,
  verification_status text NOT NULL DEFAULT 'REVIEW_REQUIRED'
    CHECK(verification_status IN ('REVIEW_REQUIRED','VERIFIED_SOURCE','REJECTED_SOURCE')),
  verified_at timestamptz,
  CHECK(verification_status <> 'VERIFIED_SOURCE' OR verified_at IS NOT NULL)
);
ALTER TABLE god_mode_ops.lee_verified_title_access ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON god_mode_ops.lee_verified_title_access FROM PUBLIC,anon,authenticated;

CREATE TABLE IF NOT EXISTS god_mode_ops.lee_master_screening (
  parcel_id text PRIMARY KEY REFERENCES god_mode_ops.lee_parcel_qualification_screening(parcel_id),
  county text NOT NULL,
  historical_site_address text,
  geometry_verified boolean NOT NULL,
  geometry_source_url text,
  fema_verified boolean NOT NULL,
  fema_flood_zone text,
  fema_flood_category text,
  sfha_overlap_pct numeric,
  fema_source_url text,
  nwi_verified boolean NOT NULL,
  nwi_wetland_pct numeric,
  nwi_source_url text,
  current_tax_verified boolean NOT NULL,
  current_delinquency_verified boolean NOT NULL,
  verified_tax_year integer,
  tax_reported_status text,
  tax_source_url text,
  owner_value_verified boolean NOT NULL,
  owner_name text,
  appraiser_just_value_usd numeric,
  appraiser_source_url text,
  title_access_verified boolean NOT NULL,
  evidence_screening_status text NOT NULL,
  eligible_for_contact boolean NOT NULL DEFAULT false,
  evaluated_at timestamptz NOT NULL DEFAULT now(),
  CHECK(NOT eligible_for_contact OR evidence_screening_status='QUALIFIED_FOR_CONTACT_ENRICHMENT'),
  CHECK(NOT eligible_for_contact OR (
     geometry_verified AND fema_verified AND nwi_verified
     AND current_tax_verified AND current_delinquency_verified
     AND owner_value_verified AND title_access_verified
     AND fema_flood_category='Low (X-Unshaded)'
     AND sfha_overlap_pct=0 AND nwi_wetland_pct=0
  ))
);
ALTER TABLE god_mode_ops.lee_master_screening ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON god_mode_ops.lee_master_screening FROM PUBLIC,anon,authenticated;
CREATE INDEX IF NOT EXISTS lee_master_screening_status_idx ON god_mode_ops.lee_master_screening(evidence_screening_status);
