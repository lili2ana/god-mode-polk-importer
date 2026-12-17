"""Replay Lee migrations with the app-owned queue and job prerequisites."""
import os
from pathlib import Path
import unittest

import psycopg2
from psycopg2.extensions import parse_dsn


MIGRATIONS = Path(__file__).resolve().parents[1] / 'supabase' / 'migrations'
DSN = os.getenv('POLK_TEST_DB_URL', '')
MASTER_VIEW = 'god_mode_ops.v_lee_master_screening_source'
MASTER_PREREQUISITES = (
    'god_mode_ops.lee_tax_report_import_batches',
    'god_mode_ops.lee_tax_report_import_observations',
)
GEOMETRY_PREREQUISITE = 'god_mode_ops.lee_geometry_source_refresh'


@unittest.skipUnless(DSN, 'requires disposable PostGIS database')
class LeeMigrationReplayTests(unittest.TestCase):
    def setUp(self):
        parts = parse_dsn(DSN)
        if (
            parts.get('host') not in ('localhost', '127.0.0.1')
            or parts.get('port') not in ('55432', '55433')
            or parts.get('dbname') != 'postgres'
            or parts.get('hostaddr')
            or parts.get('service')
        ):
            self.fail('Migration replay requires a disposable loopback database')
        self.conn = psycopg2.connect(DSN)
        self.addCleanup(self.conn.close)
        self.addCleanup(self.conn.rollback)
        self.cur = self.conn.cursor()
        self.addCleanup(self.cur.close)
        self.cur.execute("SELECT 1 FROM pg_available_extensions WHERE name='postgis'")
        if not self.cur.fetchone():
            self.skipTest('PostGIS is unavailable')
        # All schema changes, including replacing fixtures left by other
        # integration tests, stay in this transaction.
        self.cur.execute("""
            DROP SCHEMA IF EXISTS god_mode_ops CASCADE;
            DROP EXTENSION IF EXISTS postgis CASCADE;
            CREATE SCHEMA god_mode_ops;
            CREATE SCHEMA IF NOT EXISTS extensions;
            DO $roles$
            BEGIN
              IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') THEN CREATE ROLE anon; END IF;
              IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='authenticated') THEN CREATE ROLE authenticated; END IF;
              IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='service_role') THEN CREATE ROLE service_role; END IF;
            END $roles$;
            CREATE TABLE god_mode_ops.lee_parcel_qualification_screening (
              parcel_id text PRIMARY KEY, county text NOT NULL,
              qualification_status text NOT NULL DEFAULT 'PENDING_SCREENING'
            );
            CREATE TABLE god_mode_ops.lee_parcel_api_jobs (
              source_name text PRIMARY KEY, job_status text, endpoint_url text,
              endpoint_verified boolean, parcels_processed int, block_reason text, updated_at timestamptz
            );
            DROP TABLE IF EXISTS public.leads CASCADE;
            DROP TABLE IF EXISTS public.properties CASCADE;
            CREATE TABLE public.properties (id uuid PRIMARY KEY, parcel_id text, county text);
            CREATE TABLE public.leads (id uuid PRIMARY KEY, property_id uuid);
        """)

    def assert_relations_exist(self, *names):
        for name in names:
            self.cur.execute('SELECT to_regclass(%s)', (name,))
            self.assertIsNotNone(self.cur.fetchone()[0], name)

    def master_view_contract(self):
        self.cur.execute("""
            SELECT c.oid,c.relacl,c.reloptions,
                   array_agg((a.attname,a.atttypid,a.atttypmod,a.attcollation)::text ORDER BY a.attnum)
            FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
            WHERE c.oid=%s::regclass AND a.attnum>0 AND NOT a.attisdropped
            GROUP BY c.oid
        """, (MASTER_VIEW,))
        return self.cur.fetchone()

    def test_lee_prerequisites_and_view_contract(self):
        migrations = sorted([
            *MIGRATIONS.glob('20261107*.sql'),
            *MIGRATIONS.glob('202612*.sql'),
        ])
        for migration in migrations:
            with self.subTest(migration=migration.name):
                version = migration.name.split('_')[0]
                if version == '20261107002700':
                    self.assert_relations_exist(*MASTER_PREREQUISITES)
                if version == '20261208000100':
                    self.assert_relations_exist(GEOMETRY_PREREQUISITE)
                    self.cur.execute(f'GRANT SELECT ON {MASTER_VIEW} TO service_role')
                    contract = self.master_view_contract()
                self.cur.execute(migration.read_text())
                if version in ('20261208000100', '20261208001100', '20261213000100'):
                    self.assertEqual(self.master_view_contract(), contract)
                if version == '20261213000100':
                    self.cur.execute(migration.read_text())
                    self.assertEqual(self.master_view_contract(), contract)

        self.assert_relations_exist('god_mode_ops.v_lee_scoped_nwi_intersections',
                                    'god_mode_ops.v_lee_held_lead_source',
                                    'god_mode_ops.v_lee_qualification_review_queue')
        self.cur.execute('SELECT god_mode_ops.refresh_lee_master_screening()')
        self.assertEqual(self.cur.fetchone(), (0,))
