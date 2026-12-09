import csv
from datetime import datetime,timedelta,timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from lee_tax_native import HEADERS
from prepare_lee_distress_intake import prepare_plan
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


if __name__=='__main__':unittest.main()
