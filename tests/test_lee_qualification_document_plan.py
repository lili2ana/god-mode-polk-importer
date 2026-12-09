from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch
import zlib

from prepare_lee_qualification_intake import (PROJECT, inspect_document, prepare_plan,
                                            validate_record_url)

NOW = datetime(2026, 12, 8, 20, 0, tzinfo=timezone.utc)
PARCEL = '01432000000010000'
URL = 'https://or.leeclerk.org/LandMarkWeb/Document/ShowImage?docid=123456'
REFERENCE = 'SYNTHETIC INSTRUMENT 123456'


def png_bytes(extra=b''):
    def chunk(kind, value):
        return (struct.pack('>I', len(value)) + kind + value
                + struct.pack('>I', zlib.crc32(kind + value) & 0xffffffff))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 0, 0, 0, 0))
            + extra + chunk(b'IDAT', zlib.compress(b'\x00\x00')) + chunk(b'IEND', b''))


class QualificationDocumentPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.doc = self.base / 'synthetic-record.png'
        self.review = self.base / 'review.json'
        self.targets = self.base / 'targets.json'
        self.out = self.base / 'plan'
        self.doc.write_bytes(png_bytes())
        self.targets.write_text(json.dumps({'project_id': PROJECT, 'county': 'Lee County',
                                            'targets': [PARCEL]}))
        self.data = dict(schema_version=1, parcel_id=PARCEL, instrument_reference=REFERENCE,
                         document_url=URL, document_sha256=hashlib.sha256(self.doc.read_bytes()).hexdigest(),
                         page_count=1, status='REVIEW_REQUIRED', extraction_status='TEXT_EXTRACTED',
                         parcel_id_found_in_text=True, reference_found_in_text=True,
                         evidence_candidates=[dict(page=1, excerpt="SYNTHETIC access candidate; owner's easement")],
                         exact_frontage_verified=False, legal_access_verified=False,
                         current_restrictions_checked=False,
                         review_notes='SYNTHETIC fixture. Not legal approval.')
        self.write_review()

    def write_review(self):
        self.review.write_text(json.dumps(self.data))

    def prepare(self, **changes):
        options = dict(document_path=self.doc, review_json=self.review, source_url=URL,
                       captured_at=(NOW-timedelta(minutes=10)).isoformat(),
                       instrument_reference=REFERENCE, parcel_id=PARCEL,
                       targets_json=self.targets, output_dir=self.out,
                       observed_official_record=True, now=NOW)
        options.update(changes)
        return prepare_plan(**options)

    def test_append_only_private_plan_binds_original_bytes_and_source_receipt(self):
        result = self.prepare()
        sql = (self.out / '000_recorded_document_intake.sql').read_text()
        self.assertEqual(result['original_document_sha256'], hashlib.sha256(self.doc.read_bytes()).hexdigest())
        self.assertEqual(result['extracted_review_sha256'], hashlib.sha256(self.review.read_bytes()).hexdigest())
        self.assertEqual(result['original_page_count'], 1)
        self.assertEqual(result['document_mime'], 'image/png')
        self.assertEqual(result['database_writes'], 0)
        self.assertEqual(result['remote_calls'], 0)
        self.assertEqual(result['outreach_sent'], 0)
        for flag in ('title_verified', 'legal_access_verified', 'exact_frontage_verified', 'owner_match_verified'):
            self.assertIs(result[flag], False)
        self.assertIn('INSERT INTO god_mode_ops.lee_recorded_document_intake', sql)
        self.assertIn('ON CONFLICT DO NOTHING', sql)
        self.assertIn("god_mode.staging_project='"+PROJECT+"'", sql)
        self.assertIn("god_mode.intake_writes_enabled='1'", sql)
        self.assertIn("god_mode.writes_enabled='0'", sql)
        self.assertIn('Exact current Lee target required', sql)
        self.assertTrue(sql.rstrip().endswith('COMMIT;'))
        self.assertEqual(result['sql_files'][0]['sha256'],
                         hashlib.sha256((self.out / result['sql_files'][0]['name']).read_bytes()).hexdigest())
        for forbidden in ('DO UPDATE', 'UPDATE god_mode_ops', 'DELETE FROM', 'TRUNCATE',
                          'public.properties', 'public.leads', 'bridge_lee', 'refresh_lee', 'net.http'):
            self.assertNotIn(forbidden, sql)

    def test_exact_scope_and_explicit_actual_source_observation_are_required(self):
        for kwargs in (dict(observed_official_record=False), dict(parcel_id='01432000000020000')):
            with self.assertRaises(ValueError):
                self.prepare(**kwargs)
        self.targets.write_text(json.dumps({'project_id': 'production', 'targets': [PARCEL]}))
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.out.exists())

    def test_only_specific_official_record_urls_are_accepted(self):
        for url in ('http://or.leeclerk.org/documents/123.pdf',
                    'https://or.leeclerk.org.evil.test/documents/123.pdf',
                    'https://user:pass@or.leeclerk.org/documents/123.pdf',
                    'https://or.leeclerk.org/LandMarkWeb/Home/Index',
                    'https://or.leeclerk.org/LandMarkWeb/Search/Index?id=123',
                    'https://or.leeclerk.org/LandMarkWeb/Document/ShowImage',
                    URL+'&token=secret', URL+'#fragment',
                    'https://or.leeclerk.org/../documents/123.pdf'):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    validate_record_url(url)
        self.assertEqual(validate_record_url(URL), URL)

    def test_changed_document_hash_or_mismatched_review_metadata_is_rejected(self):
        for key, value in (('document_sha256', 'a'*64), ('document_url', URL+'&id=2'),
                           ('parcel_id', '01432000000020000'),
                           ('instrument_reference', 'OTHER INSTRUMENT')):
            old = self.data[key]
            self.data[key] = value
            self.write_review()
            with self.assertRaises(ValueError):
                self.prepare()
            self.data[key] = old
        self.assertFalse(self.out.exists())

    def test_preapproved_claims_and_invalid_page_references_never_create_a_plan(self):
        cases = [dict(status='VERIFIED'), dict(legal_access_verified=True),
                 dict(title_verified=True), dict(current_restrictions_checked=True),
                 dict(schema_version=True), dict(page_count=True), dict(page_count=1.0),
                 dict(page_count=2), dict(evidence_candidates=[dict(page=0, excerpt='x')]),
                 dict(evidence_candidates=[dict(page=2, excerpt='x')]),
                 dict(evidence_candidates=[dict(page=True, excerpt='x')]),
                 dict(evidence_candidates=[dict(page=1, excerpt='x', title_approved=True)])]
        original = dict(self.data)
        for changes in cases:
            with self.subTest(changes=changes):
                self.data = dict(original, **changes)
                self.write_review()
                with self.assertRaises(ValueError):
                    self.prepare()
        self.assertFalse(self.out.exists())

    def test_aware_capture_clock_must_not_be_future_and_output_is_not_overwritten(self):
        for stamp in ('2026-12-08T19:00:00', (NOW+timedelta(seconds=1)).isoformat()):
            with self.assertRaises(ValueError):
                self.prepare(captured_at=stamp)
        with self.assertRaises(ValueError):
            self.prepare(now=NOW.replace(tzinfo=None))
        self.prepare()
        before = (self.out/'source_receipt.json').read_bytes()
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual((self.out/'source_receipt.json').read_bytes(), before)

    def test_sql_candidate_text_is_escaped_and_cannot_modify_approval_columns(self):
        attack = "'); UPDATE public.leads SET status='approved'; --\\path"
        self.data['evidence_candidates'] = [dict(page=1, excerpt=attack)]
        self.write_review()
        self.prepare()
        sql = (self.out/'000_recorded_document_intake.sql').read_text()
        self.assertIn("status=''approved''", sql)
        self.assertIn('ON CONFLICT DO NOTHING', sql)
        # The candidate remains within the escaped JSON SQL literal; only the
        # fixed INSERT names actual columns, and none are approval fields.
        column_sql = sql.split('INSERT INTO god_mode_ops.lee_recorded_document_intake', 1)[1].split('VALUES', 1)[0]
        self.assertNotIn('title_verified', column_sql)
        self.assertNotIn('legal_access_verified', column_sql)
        self.assertNotIn('exact_frontage_verified', column_sql)

    def test_original_png_crc_animation_and_review_size_limits_are_enforced(self):
        raw = self.doc.read_bytes()
        self.doc.write_bytes(raw[:-1]+bytes([raw[-1]^1]))
        with self.assertRaises(ValueError):
            self.prepare()
        with self.assertRaises(ValueError):
            inspect_document(self.doc, png_bytes(b'\x00\x00\x00\x08acTL'+struct.pack('>II', 2, 0)
                +struct.pack('>I', zlib.crc32(b'acTL'+struct.pack('>II',2,0)) & 0xffffffff)))
        self.doc.write_bytes(raw)
        self.review.write_text(' '*1_000_001)
        with self.assertRaises(ValueError):
            self.prepare()

    def test_pdf_page_count_is_taken_from_inspector_not_the_json_claim(self):
        response = Mock(stdout='Pages: 3\n')
        with patch('prepare_lee_qualification_intake.subprocess.run', return_value=response) as run:
            pages, mime = inspect_document(self.doc, b'%PDF-1.7\nSYNTHETIC')
        self.assertEqual((pages, mime), (3, 'application/pdf'))
        self.assertEqual(run.call_args.args[0][0], 'pdfinfo')
        self.assertFalse(run.call_args.kwargs.get('shell', False))
        with patch('prepare_lee_qualification_intake.subprocess.run', side_effect=FileNotFoundError):
            with self.assertRaises(ValueError):
                inspect_document(self.doc, b'%PDF-1.7\nSYNTHETIC')

    def test_review_duplicate_keys_cannot_hide_preapproval(self):
        encoded = json.dumps(self.data)
        self.review.write_text(encoded[:-1]+',"legal_access_verified":true}')
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()
