import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from prepare_lee_local_record_intake import HOST,PROVENANCE,parse_zone_origin,prepare_plan
from test_lee_qualification_document_plan import png_bytes

PARCEL='014426L1010030020'
ORIGIN='https://'+HOST+'/2cce34bd-21cc-11ed-a868-136f1fefb508.pdf'


class LocalRecordTests(unittest.TestCase):
    def test_signed_download_metadata_is_sanitized_and_never_authenticates_source(self):
        raw='[ZoneTransfer]\nZoneId=3\nHostUrl='+ORIGIN+'?X-Amz-Signature=PRIVATE&X-Amz-Credential=PRIVATE\n'
        origin,digest=parse_zone_origin(raw)
        self.assertEqual(origin,ORIGIN);self.assertEqual(digest,hashlib.sha256(raw.encode()).hexdigest())
        self.assertNotIn('PRIVATE',origin)

    def test_wrong_host_credentials_route_and_duplicate_source_are_rejected(self):
        for url in (ORIGIN.replace(HOST,'evil.test'),ORIGIN.replace('https://','https://user:password@'),
                    ORIGIN.replace('.pdf','/../other.pdf'),'http://'+HOST+'/record.pdf'):
            with self.assertRaises(ValueError):parse_zone_origin('HostUrl='+url)
        with self.assertRaises(ValueError):parse_zone_origin('HostUrl='+ORIGIN+'\nHostUrl='+ORIGIN)

    def test_existing_local_plan_cannot_claim_fresh_official_download_or_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);doc=root/'scan.png';doc.write_bytes(png_bytes())
            digest=hashlib.sha256(doc.read_bytes()).hexdigest()
            targets=root/'targets.json';targets.write_text(json.dumps([PARCEL]))
            review=dict(schema_version=1,parcel_id=PARCEL,instrument_reference='PB 15 PG 100',
                document_url=ORIGIN,document_sha256=digest,page_count=1,status='REVIEW_REQUIRED',
                extraction_status='NO_TEXT',parcel_id_found_in_text=False,reference_found_in_text=False,
                exact_frontage_verified=False,legal_access_verified=False,current_restrictions_checked=False,
                evidence_candidates=[dict(page=1,excerpt='Visual map candidate only')])
            review_path=root/'review.json';review_path.write_text(json.dumps(review))
            with patch('prepare_lee_local_record_intake.read_zone_origin',return_value=(ORIGIN,'b'*64)):
                r=prepare_plan(doc,review_path,PARCEL,'PB 15 PG 100',targets,root/'plan',True)
                self.assertEqual(r['provenance_status'],PROVENANCE)
                self.assertFalse(r['observed_official_download']);self.assertIsNone(r['remote_download_at'])
                sql=(root/'plan'/'000_local_attachment_intake.sql').read_text()
                self.assertIn("'local_clerk_attachment'",sql);self.assertIn('ON CONFLICT DO NOTHING',sql)
                self.assertNotIn('UPDATE ',sql);self.assertNotIn('DELETE ',sql)
                for key in ('qualifying_distress','title_or_access_approved','outreach_sent'):self.assertEqual(r[key],0)
                with self.assertRaises(ValueError):prepare_plan(doc,review_path,'9'*17,'PB 15 PG 100',targets,root/'bad',True)
                review['legal_access_verified']=True;review_path.write_text(json.dumps(review))
                with self.assertRaises(ValueError):prepare_plan(doc,review_path,PARCEL,'PB 15 PG 100',targets,root/'bad',True)


if __name__=='__main__':unittest.main()
