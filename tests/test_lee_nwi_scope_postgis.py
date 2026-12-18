"""Execute the production scope predicate against disposable synthetic geometries."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def regression_query():
    migration = (ROOT/'supabase/migrations/20261208000100_nwi_import_scope.sql').read_text()
    predicate = migration.split('SELECT n.* FROM ', 1)[1].split(';', 1)[0]
    for real, fixture in (
        ('god_mode_ops.lee_parcel_nwi_intersections', 'observations'),
        ('god_mode_ops.nwi_static_datasets', 'datasets'),
        ('god_mode_ops.lee_parcel_geometry_postgis', 'parcels'),
    ):
        predicate = predicate.replace(real, fixture)
    return '''WITH cases(parcel_id,shape,scope_ok,load_status,fresh,hash_ok,url_ok) AS (
      VALUES ('inside','inside',true,'VALIDATED',true,true,true),
        ('boundary','boundary',true,'VALIDATED',true,true,true),
        ('outside','outside',true,'VALIDATED',true,true,true),
        ('partial','partial',true,'VALIDATED',true,true,true),
        ('legacy','inside',false,'VALIDATED',true,true,true),
        ('loading','inside',true,'LOADING',true,true,true),
        ('stale','inside',true,'VALIDATED',false,true,true),
        ('stale_geom','inside',true,'VALIDATED',true,true,true),
        ('bad_hash','inside',true,'VALIDATED',true,false,true),
        ('bad_url','inside',true,'VALIDATED',true,true,false)
    ), parcels AS (
      SELECT parcel_id, CASE WHEN parcel_id='stale_geom'
        THEN '2026-12-08T00:02:00Z'::timestamptz
        ELSE '2026-12-08T00:00:00Z'::timestamptz END AS source_checked_at, CASE shape
        WHEN 'inside' THEN extensions.ST_MakeEnvelope(-81.69,26.51,-81.61,26.59,4326)
        WHEN 'boundary' THEN extensions.ST_MakeEnvelope(-81.7,26.5,-81.6,26.6,4326)
        WHEN 'partial' THEN extensions.ST_MakeEnvelope(-81.65,26.55,-81.55,26.65,4326)
        ELSE extensions.ST_MakeEnvelope(-81.5,26.5,-81.4,26.6,4326) END geom
      FROM cases
    ), datasets AS (
      SELECT parcel_id dataset_id,load_status,1 feature_count,
        '2026-12-08T00:00:00Z'::timestamptz validated_at,
        CASE WHEN scope_ok THEN extensions.ST_MakeEnvelope(-81.7,26.5,-81.6,26.6,4326) END import_scope,
        CASE WHEN hash_ok THEN repeat('a',64) ELSE 'bad' END archive_sha256,
        'https://official.example/snapshot' source_url FROM cases
    ), observations AS (
      SELECT parcel_id,parcel_id dataset_id,
        CASE WHEN fresh THEN '2026-12-08T00:01:00Z'::timestamptz
             ELSE '2026-12-07T00:00:00Z'::timestamptz END computed_at,
        CASE WHEN url_ok THEN 'https://official.example/snapshot' ELSE 'https://other.example' END source_url
      FROM cases
    ), accepted AS (SELECT n.* FROM ''' + predicate + ''')
    SELECT array_agg(parcel_id ORDER BY parcel_id) FROM accepted'''


class NWIScopePostGISTests(unittest.TestCase):
    def test_geometry_refresh_guard_in_replacement_view(self):
        migration = (ROOT/'supabase/migrations/20261107223300_lee_master_screening_sources.sql').read_text()
        predicate = migration.split('g.parcel_id IS NOT NULL', 1)[1].split(') IS TRUE AS geometry_verified', 1)[0]
        predicate = 'g.parcel_id IS NOT NULL' + predicate
        predicate = predicate.replace('god_mode_ops.lee_geometry_source_refresh', 'refresh')
        dsn = os.getenv('POLK_TEST_DB_URL', '')
        if not dsn:
            self.skipTest('Disposable database not configured')
        if urlsplit(dsn).hostname not in ('localhost', '127.0.0.1', '::1'):
            self.fail('This integration test accepts only a disposable local database')
        import psycopg2
        query = """WITH cases(parcel_id,status,attempted,verified) AS (
          VALUES ('clean', 'VERIFIED', 1, 1),
                 ('changed', 'SOURCE_CHANGED_REVIEW', 1, 1),
                 ('missing', 'NO_CURRENT_MATCH', 1, 1),
                 ('attempt_stale', 'VERIFIED', 0, 1),
                 ('verified_stale', 'VERIFIED', 1, 0),
                 ('attempt_null', 'VERIFIED', NULL, 1),
                 ('no_refresh', NULL, NULL, NULL)
        ), refresh AS (
          SELECT parcel_id,status,attempted AS attempted_geometry_version_at,
                 verified AS verified_geometry_version_at FROM cases WHERE status IS NOT NULL
        ), geometries AS (
          SELECT parcel_id,1 AS source_checked_at,1 AS source_objectid,
                 'https://gismapserver.leegov.com/test' AS source_url,
                 '{"type":"Polygon"}'::jsonb AS polygon_geojson FROM cases
        ) SELECT array_agg(g.parcel_id ORDER BY g.parcel_id)
          FROM geometries g WHERE """ + predicate
        with psycopg2.connect(dsn) as conn:
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                cur.execute(query)
                self.assertEqual(cur.fetchone()[0], ['clean', 'no_refresh'])
            conn.rollback()

    def test_production_scope_filter_on_postgis(self):
        dsn = os.getenv('POLK_TEST_DB_URL', '')
        if not dsn:
            self.skipTest('Disposable PostGIS database not configured')
        if urlsplit(dsn).hostname not in ('localhost', '127.0.0.1', '::1'):
            self.fail('This integration test accepts only a disposable local database')
        import psycopg2
        with psycopg2.connect(dsn) as conn:
            conn.set_session(readonly=True)
            with conn.cursor() as cur:
                cur.execute("SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace WHERE e.extname='postgis'")
                row = cur.fetchone()
                if not row:
                    self.skipTest('PostGIS is absent; the dedicated scope CI job requires it')
                from psycopg2.extensions import quote_ident
                query = regression_query().replace('extensions.', quote_ident(row[0], conn)+'.')
                cur.execute(query)
                self.assertEqual(cur.fetchone()[0], ['boundary', 'inside'])
            conn.rollback()


if __name__ == '__main__':
    unittest.main()
