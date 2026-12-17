import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unittest

from lee_tax_native import HEADERS
from prepare_lee_browser_tax_import import PROJECT, prepare_plan, read_targets, sql_literal

TODAY = datetime(2026,12,8,17,30,tzinfo=timezone.utc)
ONE = '01432000000010000'
TWO = '01432000000020000'
ABSENT = '01432000000030000'


def native_row(strap, amount='100.00'):
    row = {name:'' for name in HEADERS}
    row.update({'Tax Yr':'2025','Account Number':strap,'Deed Status':'-- None --',
                'Cert Status':'Issued','Cert #':'SYNTHETIC','Property Address':'DO NOT COPY ADDRESS',
                'Owner Name':'DO NOT COPY OWNER','Balance Status':'Unpaid','Use Code':'00',
                'Total Tax':amount,'Balance Amount':amount})
    return row


class BrowserTaxPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.csv = self.base/'source.csv'
        self.targets = self.base/'targets.json'
        self.out = self.base/'plan'
        self.rows = [native_row(ONE),native_row(TWO,'20'),native_row(TWO,'30')]
        self.targets.write_text(json.dumps([ONE,TWO,ABSENT]))
        self.write_csv()

    def write_csv(self):
        with self.csv.open('w',encoding='utf-8-sig',newline='') as f:
            writer = csv.DictWriter(f,fieldnames=HEADERS)
            writer.writeheader()
            writer.writerows(self.rows)
        stamp = (TODAY-timedelta(minutes=5)).timestamp()
        os.utime(self.csv,(stamp,stamp))

    def prepare(self, **changes):
        args = dict(csv_path=self.csv,visible_count=len(self.rows),tax_year=2025,
                    targets_json=self.targets,output_dir=self.out,observed_official_ui=True,now=TODAY)
        args.update(changes)
        return prepare_plan(**args)

    def all_sql(self):
        return '\n'.join(p.read_text(encoding='utf-8') for p in sorted(self.out.glob('*.sql')))

    def test_literals_escape_apostrophes_and_backslashes_without_trusting_session_defaults(self):
        value = "x'); DROP TABLE public.leads; --\\path\nline"
        encoded = sql_literal(value)
        self.assertTrue(encoded.startswith("E'"))
        self.assertEqual(encoded,"E'x''); DROP TABLE public.leads; --\\\\path\nline'")
        self.assertEqual(sql_literal(None),'NULL')
        with self.assertRaises(ValueError):
            sql_literal('bad\0value')

    def test_pending_chunks_then_atomic_current_scope_verification_preserve_unknowns(self):
        report = self.prepare()
        self.assertEqual(report['source_count'],3)  # physical CSV rows, not unique parcels
        self.assertEqual(report['source_unique_straps'],2)
        self.assertEqual(report['source_duplicate_groups'],1)
        self.assertEqual(report['matched_unpaid'],1)
        self.assertEqual(report['ambiguous_target_groups'],1)
        self.assertEqual(report['absent_unknown'],1)
        self.assertEqual(report['unknown_targets'],2)
        self.assertEqual(report['active_distress_claims'],0)
        pending = (self.out/'000_pending_batch.sql').read_text()
        chunk = (self.out/'001_observations.sql').read_text()
        final = (self.out/'999_verify_refresh.sql').read_text()
        self.assertIn("'PENDING_PROVENANCE_REVIEW'",pending)
        self.assertIn("existing.source_manifest->>'mode'=E'GOVHUB_PUBLIC_UI_V1'",pending)
        self.assertNotIn("validation_status='VERIFIED_SOURCE'",pending+chunk)
        self.assertIn("validation_status='VERIFIED_SOURCE'",final)
        self.assertIn('Current staging target scope changed',final)
        self.assertIn('tax_year=2025 AND parcel_id=ANY(',final)
        self.assertIn('REPEATABLE READ',final)
        self.assertIn('SET LOCAL god_mode.staging_project=',final)
        self.assertIn("SET LOCAL god_mode.writes_enabled='1'",final)
        self.assertIn('refresh_lee_master_screening()',final)
        self.assertIn('bridge_lee_master_to_held_leads(1000)',final)
        self.assertLess(final.index('COMMIT;'),final.index('SELECT jsonb_build_object('))
        self.assertIn("'validation_status',max(b.validation_status)",final)
        self.assertIn("b.source_manifest->>'capture_id'=",final)
        self.assertFalse(final.rstrip().endswith('COMMIT;'))
        self.assertIn('"needs_bill_component_reconciliation":true',chunk)
        self.assertIn('"present_in_report":false',chunk)
        self.assertIn("E'UNKNOWN',NULL::numeric,false",chunk)
        self.assertIn("E'UNPAID',E'100.00'::numeric,false",chunk)
        self.assertIn('Pending native capture is missing or superseded',chunk)
        self.assertIn("interval '60 minutes'",pending+chunk+final)
        self.assertIn('clock_timestamp() AT TIME ZONE',final)

    def test_only_private_source_tables_receive_direct_mutations_and_history_is_preserved(self):
        self.prepare()
        sql = self.all_sql()
        mutations = set(re.findall(r'\b(?:INSERT INTO|UPDATE)\s+(god_mode_ops\.\w+)',sql))
        self.assertEqual(mutations,{'god_mode_ops.lee_tax_report_import_batches',
                                    'god_mode_ops.lee_tax_report_import_observations'})
        for forbidden in ('DELETE FROM','TRUNCATE','DROP TABLE','public.leads','public.properties',
                          'http_post','net.http','crm_contact','ALLOW_SELLER_OUTREACH'):
            self.assertNotIn(forbidden,sql)
        self.assertNotIn("E'DELINQUENT'",sql)
        self.assertIn('OR o.delinquent_claimed',sql)
        self.assertIn('active_distress_verified',sql)

    def test_manifest_contains_no_owner_contact_or_target_ids_and_hashes_actual_sql_bytes(self):
        report = self.prepare()
        encoded = json.dumps(report)
        for forbidden in ('DO NOT COPY OWNER','DO NOT COPY ADDRESS',ONE,TWO,ABSENT,'source.csv'):
            self.assertNotIn(forbidden,encoded)
            if forbidden.startswith('DO NOT'):
                self.assertNotIn(forbidden,self.all_sql())
        self.assertEqual(report['raw_sha256'],hashlib.sha256(self.csv.read_bytes()).hexdigest())
        for item in report['sql_files']:
            self.assertEqual(item['sha256'],hashlib.sha256((self.out/item['name']).read_bytes()).hexdigest())
        self.assertEqual(report['execution_host'],'codex_app_browser')
        self.assertEqual(report['portal'],'https://county-taxes.net/fl-lee/reports/real-estate')
        self.assertEqual(report['report_name'],'Delinquent Real Property')
        self.assertEqual(report['balance_filter'],'Unpaid')
        self.assertEqual(report['certificate_filter'],'Any')
        self.assertEqual(report['deed_filter'],'Any')
        self.assertEqual(report['expected_rows'],3)
        self.assertEqual(report['tax_year'],2025)
        self.assertIsNotNone(datetime.fromisoformat(report['completed_at']).tzinfo)
        self.assertEqual(report['remote_calls'],0)
        self.assertEqual(report['outreach_sent'],0)

    def test_freshness_and_explicit_observation_are_required_before_writing_files(self):
        with self.assertRaises(ValueError):
            self.prepare(observed_official_ui=False)
        for stamp in (TODAY-timedelta(minutes=61),TODAY+timedelta(minutes=1),
                      TODAY.replace(hour=0,minute=10)-timedelta(minutes=20)):
            os.utime(self.csv,(stamp.timestamp(),stamp.timestamp()))
            with self.assertRaises(ValueError):
                self.prepare()
        self.assertFalse(self.out.exists())

    def test_visible_count_layout_year_and_balance_filter_cannot_be_relaxed(self):
        for changes in (dict(visible_count=2),dict(visible_count=4),dict(visible_count=True),
                        dict(visible_count=0),dict(tax_year=2026),dict(tax_year=True)):
            with self.assertRaises(ValueError):
                self.prepare(**changes)
        self.rows[0]['Balance Status']='Paid'
        self.write_csv()
        with self.assertRaises(ValueError):
            self.prepare()
        self.rows[0]['Balance Status']='Unpaid'
        self.rows[0]['Tax Yr']='2024'
        self.write_csv()
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_targets_accept_mcp_parcel_rows_but_reject_wrong_project_and_identity_ambiguity(self):
        self.targets.write_text(json.dumps({'project_id':PROJECT,'county':'Lee County',
                                            'targets':[{'parcel_id':ONE},{'parcel_id':TWO}]}))
        self.assertEqual(read_targets(self.targets),[ONE,TWO])
        for data in ([ONE,ONE],[ONE,'01-43-20-0000001.0000'],
                     {'project_id':'other','targets':[ONE]},
                     {'county':'Polk','targets':[ONE]},
                     [{'parcel_id':ONE,'owner':'unexpected'}],[],["x'); DROP TABLE public.leads; --"]):
            self.targets.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                read_targets(self.targets)

    def test_same_hash_new_capture_remains_idempotent_without_mixing_plan_files(self):
        first = self.prepare()
        with self.assertRaises(ValueError):
            self.prepare()
        second = self.prepare(output_dir=self.base/'second')
        self.assertEqual(first['raw_sha256'],second['raw_sha256'])
        self.assertEqual(first['target_scope_sha256'],second['target_scope_sha256'])
        self.assertNotEqual(first['capture_id'],second['capture_id'])
        sql = (self.base/'second'/'001_observations.sql').read_text()
        self.assertIn('ON CONFLICT(batch_id,parcel_id,tax_year) DO UPDATE',sql)
        self.assertIn(second['capture_id'],sql)
        self.assertNotIn(first['capture_id'],sql)

    def test_observation_chunks_are_bounded_to_500_requested_targets(self):
        targets = [str(i).zfill(17) for i in range(1,1002)]
        self.targets.write_text(json.dumps(targets))
        report = self.prepare()
        chunks = sorted(self.out.glob('*_observations.sql'))
        self.assertEqual(len(chunks),3)
        sizes = [p.read_text().split('FROM (VALUES\n',1)[1].split(') v(parcel_id',1)[0].count('::jsonb)') for p in chunks]
        self.assertEqual(sizes,[500,500,1])
        self.assertEqual(report['target_observations'],1001)


if __name__=='__main__':
    unittest.main()
