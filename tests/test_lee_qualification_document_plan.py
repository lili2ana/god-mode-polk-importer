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
IMAGE_URL = ('https://or.leeclerk.org/LandMarkWeb//Document/GetDocumentImage/'
             '?documentId=3991210&index=0&pageNum=58&type=normal&time=12/9/2026 5:35:42 AM&rotate=0')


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

    def image_review(self, **changes):
        self.data.update(document_url=IMAGE_URL, source_document_id=3991210,
                         source_document_total_pages=101, source_page_numbers=[58],
                         clerk_instrument_number='SYNTHETIC 3991210', record_date='1955-01-01',
                         index_verified_through='2026-11-29',
                         candidate_extraction_method='VISUAL_TRANSCRIPTION_UNVERIFIED')
        self.data.update(changes)
        self.write_review()

    def test_observed_image_url_preserves_single_page_scope_in_receipt_and_evidence(self):
        self.assertEqual(validate_record_url(IMAGE_URL), IMAGE_URL)
        self.image_review()
        result = self.prepare(source_url=IMAGE_URL)
        self.assertEqual(result['original_page_count'], 1)
        self.assertEqual(result['source_document_total_pages'], 101)
        self.assertEqual(result['source_page_numbers'], [58])
        for key in ('source_document_id', 'clerk_instrument_number', 'record_date',
                    'index_verified_through', 'candidate_extraction_method'):
            self.assertEqual(result[key], self.data[key])
        sql = (self.out/'000_recorded_document_intake.sql').read_text()
        self.assertIn('/LandMarkWeb//Document/GetDocumentImage/', sql)
        for key, value in [('source_document_total_pages', '101'), ('source_page_numbers', '[58]'),
                           ('index_verified_through', '"2026-11-29"')]:
            self.assertEqual(sql.count('"'+key+'":'+value), 2)  # receipt and evidence
        for flag in ('title_verified', 'legal_access_verified', 'exact_frontage_verified', 'owner_match_verified'):
            self.assertIs(result[flag], False)

    def test_observed_image_page_zero_is_first_original_page(self):
        url = IMAGE_URL.replace('documentId=3991210', 'documentId=12583346').replace('pageNum=58', 'pageNum=0')
        self.image_review(document_url=url, source_document_id='12583346',
                          source_document_total_pages=1, source_page_numbers=[1])
        result = self.prepare(source_url=url)
        self.assertEqual(result['source_page_numbers'], [1])
        self.assertEqual(result['original_page_count'], 1)

    def test_later_deed_page_numbers_preserve_observed_one_based_scope(self):
        for number in (2, 3):
            url = IMAGE_URL.replace('documentId=3991210', 'documentId=17624683').replace('pageNum=58', 'pageNum='+str(number))
            self.image_review(document_url=url, source_document_id=17624683,
                              source_document_total_pages=3, source_page_numbers=[number])
            result = self.prepare(source_url=url, output_dir=self.base/('page-'+str(number)))
            self.assertEqual(result['source_page_numbers'], [number])
            self.assertEqual(result['original_page_count'], 1)

    def test_observed_image_route_requires_exact_public_query_and_ascii_parameters(self):
        invalid = [IMAGE_URL.replace('//Document/', '/Document/'),
                   IMAGE_URL.replace('/Document/', '/Search/'),
                   IMAGE_URL.replace('documentId=3991210', 'documentId=0'),
                   IMAGE_URL.replace('documentId=3991210', 'documentId=-1'),
                   IMAGE_URL.replace('index=0', 'index=1'),
                   IMAGE_URL.replace('pageNum=58', 'pageNum=10001'),
                   IMAGE_URL.replace('pageNum=58', 'pageNum=058'),
                   IMAGE_URL.replace('pageNum=58', 'pageNum=\u0665\u0668'),
                   IMAGE_URL.replace('type=normal', 'type=full'),
                   IMAGE_URL.replace('rotate=0', 'rotate=90'),
                   IMAGE_URL.replace('&rotate=0', ''), IMAGE_URL+'&extra=1',
                   IMAGE_URL+'&documentId=2', IMAGE_URL+'&DocumentId=2',
                   IMAGE_URL.replace('12/9/2026 5:35:42 AM', '2/30/2026 5:35:42 AM'),
                   IMAGE_URL.replace('12/9/2026 5:35:42 AM', '12/9/2026 17:35:42 AM'),
                   IMAGE_URL.replace('12/9/2026 5:35:42 AM', '2026-12-09T05:35:42Z')]
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_record_url(url)

    def test_global_url_security_rejects_ambiguous_host_duplicates_and_signed_parameters(self):
        invalid = [URL.replace('or.leeclerk.org', 'OR.LEECLERK.ORG'),
                   URL.replace('or.leeclerk.org', 'or.leeclerk.org:443'),
                   URL+'&docid=654321', URL+'&DOCID=654321',
                   URL+'&X-Amz-Signature=SYNTHETIC', URL+'&X-Goog-Credential=SYNTHETIC',
                   URL+'&signature=SYNTHETIC', URL+'&sig=SYNTHETIC',
                   URL+'&api_key=SYNTHETIC', URL+'&sessionid=SYNTHETIC',
                   URL+'&accessToken=SYNTHETIC', URL+'&Auth_Token=SYNTHETIC',
                   URL+'&token=SYNTHETIC', URL+'&broken', URL+'&title=%0A']
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_record_url(url)

    def test_image_scope_is_required_and_cannot_claim_other_or_uncaptured_pages(self):
        cases = [dict(source_document_id=2), dict(source_document_id=True),
                 dict(source_document_total_pages=57), dict(source_document_total_pages=True),
                 dict(source_page_numbers=[57]), dict(source_page_numbers=[58, 59]),
                 dict(source_page_numbers=[True]), dict(source_page_numbers='58')]
        for changes in cases:
            self.image_review(**changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.prepare(source_url=IMAGE_URL)
        self.image_review()
        for key in ('source_document_id', 'source_document_total_pages', 'source_page_numbers'):
            original = self.data.pop(key)
            self.write_review()
            with self.subTest(missing=key), self.assertRaises(ValueError):
                self.prepare(source_url=IMAGE_URL)
            self.data[key] = original
        self.assertFalse(self.out.exists())

    def test_optional_source_metadata_is_validated_without_changing_approval_holds(self):
        for changes in [dict(record_date='2026-02-30'), dict(record_date='12/09/2026'),
                        dict(index_verified_through=True), dict(index_verified_through='2999-99-99'),
                        dict(clerk_instrument_number=' '), dict(candidate_extraction_method=True),
                        dict(candidate_extraction_method='OCR\nAPPROVED')]:
            self.image_review(**changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.prepare(source_url=IMAGE_URL)
        self.assertFalse(self.out.exists())

    def test_observed_document_type_is_optional_validated_and_copied_without_approval(self):
        self.image_review(clerk_document_type='SUBDIVISION PLAT-PLAT')
        result = self.prepare(source_url=IMAGE_URL)
        self.assertEqual(result['clerk_document_type'], 'SUBDIVISION PLAT-PLAT')
        sql = (self.out/'000_recorded_document_intake.sql').read_text()
        self.assertEqual(sql.count('"clerk_document_type":"SUBDIVISION PLAT-PLAT"'), 2)
        self.assertIs(result['title_verified'], False)
        self.assertIs(result['legal_access_verified'], False)
        for value in ('', ' ', 'x'*101, True, 'DEED\nAPPROVED'):
            self.image_review(clerk_document_type=value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.prepare(source_url=IMAGE_URL, output_dir=self.base/'invalid-type')

    def test_optional_monthly_lookup_hash_is_strict_and_preserved_in_both_bindings(self):
        self.image_review(lookup_monthly_references_sha256='1a'*32)
        result = self.prepare(source_url=IMAGE_URL)
        self.assertEqual(result['lookup_monthly_references_sha256'], '1a'*32)
        sql = (self.out/'000_recorded_document_intake.sql').read_text()
        self.assertEqual(sql.count('"lookup_monthly_references_sha256":"'+'1a'*32+'"'), 2)
        for value in ('A'*64, 'a'*63, 'a'*65, 'x'*64, True, None, ['a'*64]):
            self.image_review(lookup_monthly_references_sha256=value)
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.prepare(source_url=IMAGE_URL, output_dir=self.base/'invalid-lookup')


if __name__ == '__main__':
    unittest.main()
