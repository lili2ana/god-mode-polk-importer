import csv
from datetime import datetime,timedelta,timezone
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lee_tax_native import HEADERS
from prepare_lee_distress_intake import PROJECT,main,prepare_plan,read_owner_snapshot
from test_lee_tax_distress_candidates import ONE,proof,row

NOW=datetime(2026,12,8,16,tzinfo=timezone.utc)
CAPTURE=NOW-timedelta(minutes=1)


class DistressPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.csv=self.root/'source.csv';self.owners=self.root/'owners.json'
        with self.csv.open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=HEADERS);w.writeheader();w.writerow(row())
        self.owners.write_text(json.dumps({'project_id':'ltwqgkcblvtscgldxvjw','county':'Lee County','rows':[proof()]}))
        for p in (self.csv,self.owners):os.utime(p,(CAPTURE.timestamp(),CAPTURE.timestamp()))

    def plan(self,**changes):
        args=dict(csv_path=self.csv,visible_count=1,tax_year=2024,observed_at=CAPTURE,
                  owner_snapshot_json=self.owners,output_dir=self.root/'plan',observed_official_ui=True,now=NOW)
        args.update(changes);return prepare_plan(**args)

    def test_replay_preserves_capture_and_payload_provenance_without_approval(self):
        first=self.plan();second=self.plan(output_dir=self.root/'again')
        self.assertEqual(first['source_receipt'],second['source_receipt'])
        self.assertEqual(first['files'],second['files'])
        self.assertEqual(first['summary']['current_targets'],1)
        for item in first['files']:
            raw=(self.root/'plan'/item['name']).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(),item['sha256'])
            sql=raw.decode();self.assertIn("god_mode.intake_writes_enabled='1'",sql)
            self.assertIn("god_mode.writes_enabled='0'",sql)
            self.assertIn('Current staging target scope changed',sql)
            self.assertNotIn('UPDATE ',sql);self.assertNotIn('DELETE ',sql)
        self.assertIn('ON CONFLICT DO NOTHING',(self.root/'plan'/first['files'][0]['name']).read_text())
        self.assertEqual(first['qualifying_distress'],0)

    def test_source_observation_project_year_and_count_fail_before_any_plan(self):
        for change in ({'observed_official_ui':False},{'project_id':'other'},{'tax_year':2025},
                       {'visible_count':2},{'visible_count':True}):
            with self.subTest(change=change),self.assertRaises(ValueError):self.plan(**change)
            self.assertFalse((self.root/'plan').exists())

    def test_stale_capture_and_old_owner_scope_snapshot_fail_closed(self):
        with self.assertRaises(ValueError):self.plan(now=NOW+timedelta(hours=2))
        os.utime(self.owners,((NOW-timedelta(hours=2)).timestamp(),)*2)
        with self.assertRaises(ValueError):self.plan()
        self.assertFalse((self.root/'plan').exists())

    def test_changed_scope_duplicate_identity_and_existing_output_are_rejected(self):
        self.plan()
        with self.assertRaises(ValueError):self.plan()
        data={'rows':[proof(),proof()]}
        self.owners.write_text(json.dumps(data));os.utime(self.owners,(CAPTURE.timestamp(),)*2)
        with self.assertRaises(ValueError):self.plan(output_dir=self.root/'new')

    def memory_snapshot(self,**changes):
        data=dict(project_id=PROJECT,county='Lee County',checked_at=CAPTURE.isoformat(),rows=[proof()])
        data.update(changes)
        return data

    def test_in_memory_snapshot_has_canonical_integrity_hash_and_never_reads_a_snapshot_file(self):
        data=self.memory_snapshot()
        with patch('prepare_lee_distress_intake._fresh_file',side_effect=AssertionError('Filesystem access')):
            targets,rows,digest=read_owner_snapshot(data,NOW)
        self.assertEqual(targets,[ONE]);self.assertEqual(rows,[proof()])
        canonical=json.dumps(data,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode()
        self.assertEqual(digest,hashlib.sha256(canonical).hexdigest())
        # Reordering JSON object keys cannot create a different snapshot identity.
        reversed_data=dict(reversed(list(data.items())))
        self.assertEqual(read_owner_snapshot(reversed_data,NOW)[2],digest)

    def test_in_memory_plan_preserves_existing_file_plan_sql_and_all_holds(self):
        file_plan=self.plan()
        memory_plan=self.plan(owner_snapshot_json=self.memory_snapshot(),output_dir=self.root/'memory-plan')
        self.assertEqual(file_plan['source_receipt'],memory_plan['source_receipt'])
        self.assertEqual(file_plan['files'],memory_plan['files'])
        self.assertEqual(file_plan['owner_snapshot_integrity_hash_kind'],'SOURCE_FILE_BYTES_SHA256')
        self.assertEqual(memory_plan['owner_snapshot_integrity_hash_kind'],'CANONICAL_JSON_SHA256')
        self.assertEqual(memory_plan['qualifying_distress'],0)
        self.assertFalse((self.root/'memory-owners.json').exists())

    def test_in_memory_project_county_clock_scope_and_json_integrity_fail_closed(self):
        for changes in (dict(project_id=None),dict(project_id='wrong'),dict(county=None),dict(county='Polk'),
                        dict(checked_at=None),dict(checked_at='2026-12-08T15:59:00'),
                        dict(checked_at=(NOW-timedelta(minutes=61)).isoformat()),
                        dict(checked_at=(NOW+timedelta(seconds=1)).isoformat()),
                        dict(checked_at=(NOW-timedelta(days=1)).isoformat()),dict(rows=[]),
                        dict(rows=[proof(),proof()]),dict(rows=[proof(),proof('01-44-26-L1-01003.0020')]),
                        dict(rows=[dict(proof(),county='Polk')]),dict(extra=float('nan'))):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                self.plan(owner_snapshot_json=self.memory_snapshot(**changes))
            self.assertFalse((self.root/'plan').exists())

    def test_in_memory_missing_owner_proof_stays_in_full_scope_as_unknown_not_dropped(self):
        missing='014426L1010030040'
        result=self.plan(owner_snapshot_json=self.memory_snapshot(rows=[proof(),dict(parcel_id=missing)]))
        self.assertEqual(result['source_receipt']['target_count'],2)
        self.assertEqual(result['summary']['current_targets'],2)
        self.assertEqual(result['summary']['absent_targets'],1)
        self.assertEqual(result['summary']['held'],1)
        self.assertEqual(result['qualifying_distress'],0)
        sql=(self.root/'plan'/'001_review_intake.sql').read_text()
        self.assertIn(missing,sql)
        self.assertIn('ABSENT_FROM_SELECTED_REPORT',sql)
        self.assertIn('Current staging target scope changed',sql)

    def cli_args(self,snapshot='-',output='cli-plan'):
        return ['--csv',str(self.csv),'--visible-count','1','--tax-year','2024',
                '--observed-at',CAPTURE.isoformat(),'--owner-snapshot-json',str(snapshot),
                '--output-dir',str(self.root/output),'--observed-official-ui']

    def test_cli_stdin_routes_full_envelope_through_existing_validation_without_snapshot_file(self):
        data=self.memory_snapshot()
        with patch('prepare_lee_distress_intake.sys.stdin',io.StringIO(json.dumps(data))), \
             patch('prepare_lee_distress_intake.sys.stdout',io.StringIO()) as stdout, \
             patch('prepare_lee_distress_intake.prepare_plan',side_effect=lambda *args:prepare_plan(*args,now=NOW)) as prepare:
            main(self.cli_args())
        self.assertEqual(prepare.call_args.args[4],data)
        result=json.loads(stdout.getvalue())
        self.assertEqual(result['source_receipt']['target_count'],1)
        self.assertEqual(result['owner_snapshot_integrity_hash_kind'],'CANONICAL_JSON_SHA256')
        self.assertFalse((self.root/'stdin-snapshot.json').exists())
        self.assertEqual(result['qualifying_distress'],0)

    def test_cli_file_input_stays_a_path_and_does_not_read_stdin(self):
        with patch('prepare_lee_distress_intake.sys.stdin') as stdin, \
             patch('prepare_lee_distress_intake.sys.stdout',io.StringIO()), \
             patch('prepare_lee_distress_intake.prepare_plan',side_effect=lambda *args:prepare_plan(*args,now=NOW)) as prepare:
            main(self.cli_args(self.owners))
        self.assertEqual(prepare.call_args.args[4],self.owners)
        stdin.read.assert_not_called();stdin.buffer.read.assert_not_called()

    def test_cli_stdin_rejects_non_envelope_duplicate_oversize_and_stale_inputs_without_plan(self):
        for payload in ('[]','not json','{"project_id":"one","project_id":"two"}',
                        json.dumps(self.memory_snapshot(checked_at=(NOW-timedelta(hours=2)).isoformat()))):
            with patch('prepare_lee_distress_intake.sys.stdin',io.StringIO(payload)), \
                 patch('prepare_lee_distress_intake.prepare_plan',side_effect=lambda *args:prepare_plan(*args,now=NOW)), \
                 self.assertRaises(ValueError):
                main(self.cli_args())
            self.assertFalse((self.root/'cli-plan').exists())
        with patch('prepare_lee_distress_intake.MAX_OWNER_SNAPSHOT_BYTES',20), \
             patch('prepare_lee_distress_intake.sys.stdin',io.StringIO(' '*21)), \
             self.assertRaises(ValueError):
            main(self.cli_args())
        self.assertFalse((self.root/'cli-plan').exists())


if __name__=='__main__':unittest.main()
