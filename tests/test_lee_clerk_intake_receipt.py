from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from check_lee_clerk_intake_receipt import FALSE_FLAGS, MODE, PROJECT, collect, main, validate_captures

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
PARCEL = '01-44-26-L1-01008.0120'


def capture(reference='SYNTHETIC DEED', document=12583346, page=1, total=1, captured=None):
    captured = captured or NOW-timedelta(minutes=5)
    url = ('https://or.leeclerk.org/LandMarkWeb//Document/GetDocumentImage/'
           '?documentId='+str(document)+'&index=0&pageNum='+str(0 if page == 1 else page)
           +'&type=normal&time=12/9/2026 5:35:42 AM&rotate=0')
    digest = hashlib.sha256((str(document)+':'+str(page)).encode()).hexdigest()
    metadata = dict(source_document_id=document, source_document_total_pages=total,
                    source_page_numbers=[page], clerk_instrument_number='SYNTHETIC '+str(document),
                    record_date='2005-01-01', index_verified_through='2026-11-29',
                    candidate_extraction_method='VISUAL_TRANSCRIPTION_UNVERIFIED')
    flags = dict.fromkeys(FALSE_FLAGS, False)
    receipt = dict(mode=MODE, version=1, project_id=PROJECT, source_name='official_clerk',
                   source_url=url, instrument_reference=reference, source_capture_at=captured.isoformat(),
                   observed_official_record=True, original_document_sha256=digest,
                   extracted_review_sha256='f'*64, original_document_bytes=500,
                   original_page_count=1, document_mime='image/png', **metadata, **flags)
    evidence = dict(schema_version=1, page_count=1, status='REVIEW_REQUIRED', extraction_status='NO_TEXT',
                    parcel_id_found_in_text=False, reference_found_in_text=False,
                    review_notes='SYNTHETIC ROLLBACK OWNER MUST NEVER APPEAR IN REPORT',
                    current_restrictions_checked=False, **metadata, **flags)
    return dict(parcel_id=PARCEL, source_name='official_clerk', source_url=url,
                instrument_reference=reference, source_sha256=digest, document_sha256=digest,
                source_capture_at=captured, source_capture_version=1, source_receipt=receipt,
                source_capture_sha256='a'*64, payload_sha256='b'*64,
                capture_hash_valid=True, payload_hash_valid=True,
                evidence=evidence, evidence_candidates=[], verification_status='REVIEW_REQUIRED', **flags)


class ClerkReceiptTests(unittest.TestCase):
    def test_pilot_reports_partial_plat_and_complete_deeds_without_pii_or_approval(self):
        rows = [capture('PLAT BOOK 15 PAGE 58', 3991210, 58, 101)]
        for document, total in [(19000004, 4), (17267085, 2), (17624683, 3), (12583346, 1)]:
            rows.extend(capture('SYNTHETIC DEED '+str(document), document, page, total)
                        for page in range(1, total+1))
        result = validate_captures(rows, [PARCEL], NOW)
        self.assertEqual(result['status'], 'CONFIRMED_REVIEW_ONLY_CLERK_CAPTURE_ARCHIVE')
        self.assertEqual(result['recorded_document_rows'], 11)
        self.assertEqual(result['captured_source_pages'], 11)
        self.assertEqual(result['captured_instruments'], 5)
        self.assertEqual(result['captured_parcels'], 1)
        self.assertEqual(result['complete_instrument_captures'], 4)
        self.assertEqual(result['partial_plat_captures'], 1)
        plat = next(item for item in result['page_coverage'] if item['source_document_total_pages'] == 101)
        self.assertEqual(plat, dict(capture_type='PARTIAL_PLAT_PAGE_CAPTURE', captured_source_pages=1,
                                   source_document_total_pages=101, source_page_numbers=[58]))
        serialized = json.dumps(result)
        for private in (PARCEL, 'SYNTHETIC DEED', 'SYNTHETIC ROLLBACK OWNER', 'or.leeclerk.org', '12583346'):
            self.assertNotIn(private, serialized)
        for key in ('current_title_confirmed', 'title_or_access_approved', 'owner_authority_approved',
                    'database_writes', 'master_updates', 'outreach_sent', 'crm_exports'):
            self.assertEqual(result[key], 0)

    def test_static_archive_age_does_not_renew_capture_or_claim_fresh_title(self):
        old = NOW-timedelta(minutes=5)
        row = capture(captured=old)
        result = validate_captures([row], [PARCEL], NOW+timedelta(days=365))
        self.assertEqual(result['oldest_capture_at'], old.isoformat())
        self.assertEqual(result['newest_capture_at'], old.isoformat())
        self.assertEqual(result['current_title_confirmed'], 0)
        self.assertNotIn('fresh', result['status'].lower())

    def test_current_scope_observation_hash_capture_and_receipt_tampering_fail(self):
        cases = [('row', 'parcel_id', '014426L1010080120'),
                 ('row', 'source_name', 'local_clerk_attachment'),
                 ('row', 'source_sha256', 'c'*64), ('row', 'document_sha256', 'c'*64),
                 ('row', 'capture_hash_valid', False), ('row', 'payload_hash_valid', False),
                 ('row', 'source_capture_at', NOW+timedelta(seconds=1)),
                 ('receipt', 'project_id', 'production'), ('receipt', 'mode', 'OTHER'),
                 ('receipt', 'version', True), ('receipt', 'observed_official_record', False),
                 ('receipt', 'original_document_sha256', 'c'*64),
                 ('receipt', 'source_capture_at', NOW.isoformat()),
                 ('receipt', 'source_url', 'https://or.leeclerk.org/documents/other.pdf'),
                 ('receipt', 'instrument_reference', 'OTHER'),
                 ('receipt', 'original_page_count', 2), ('receipt', 'original_document_bytes', True),
                 ('receipt', 'provenance_status', 'LOCAL_ATTACHMENT_UNVERIFIED')]
        for location, key, value in cases:
            row = capture()
            target = row['source_receipt'] if location == 'receipt' else row
            target[key] = value
            with self.subTest(location=location, key=key), self.assertRaises(ValueError):
                validate_captures([row], [PARCEL], NOW)

    def test_every_approval_hold_is_required_in_row_receipt_and_evidence(self):
        for location in ('row', 'source_receipt', 'evidence'):
            for flag in FALSE_FLAGS:
                for value in (True, 0, None):
                    row = capture()
                    (row if location == 'row' else row[location])[flag] = value
                    with self.subTest(location=location, flag=flag, value=value), self.assertRaises(ValueError):
                        validate_captures([row], [PARCEL], NOW)
        row = capture()
        row['evidence']['current_restrictions_checked'] = True
        with self.assertRaises(ValueError):
            validate_captures([row], [PARCEL], NOW)

    def test_wrong_page_scope_and_inconsistent_parent_total_fail(self):
        for key, value in [('source_document_id', 2), ('source_page_numbers', [2]),
                           ('source_document_total_pages', True)]:
            row = capture()
            for part in ('evidence', 'source_receipt'):
                row[part][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_captures([row], [PARCEL], NOW)
        rows = [capture(page=1, total=2), capture(page=2, total=3)]
        with self.assertRaisesRegex(ValueError, 'parent document total'):
            validate_captures(rows, [PARCEL], NOW)
        row = capture()
        row['source_receipt']['candidate_extraction_method'] = 'DIFFERENT'
        with self.assertRaisesRegex(ValueError, 'metadata disagree'):
            validate_captures([row], [PARCEL], NOW)

    def test_duplicate_or_auth_url_queries_and_generic_search_are_rejected(self):
        original = capture()['source_url']
        for url in (original+'&documentId=2', original+'&token=SYNTHETIC',
                    original+'&X-Amz-Signature=SYNTHETIC',
                    'https://or.leeclerk.org/LandMarkWeb/Search/Index?id=1'):
            row = capture()
            row['source_url'] = row['source_receipt']['source_url'] = url
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_captures([row], [PARCEL], NOW)

    def test_missing_source_page_remains_partial_and_never_claims_whole_document(self):
        result = validate_captures([capture(total=2)], [PARCEL], NOW)
        self.assertEqual(result['complete_instrument_captures'], 0)
        self.assertEqual(result['partial_instrument_captures'], 1)
        self.assertEqual(result['page_coverage'][0]['captured_source_pages'], 1)
        self.assertEqual(result['page_coverage'][0]['source_document_total_pages'], 2)

    def test_optional_observed_document_type_classifies_plat_without_backfilling_history(self):
        historical = capture('260793', 3991210, 58, 101)
        result = validate_captures([historical], [PARCEL], NOW)
        self.assertEqual(result['partial_plat_captures'], 0)
        self.assertEqual(result['partial_instrument_captures'], 1)
        self.assertNotIn('clerk_document_type', historical['source_receipt'])
        typed = deepcopy(historical)
        for part in ('evidence', 'source_receipt'):
            typed[part]['clerk_document_type'] = 'SUBDIVISION PLAT-PLAT'
        result = validate_captures([typed], [PARCEL], NOW)
        self.assertEqual(result['partial_plat_captures'], 1)
        self.assertEqual(result['partial_instrument_captures'], 0)
        self.assertEqual(result['current_title_confirmed'], 0)
        for part in ('evidence', 'source_receipt'):
            typed[part]['clerk_document_type'] = 'DEED'
        typed['instrument_reference'] = typed['source_receipt']['instrument_reference'] = 'PLAT REFERENCE'
        result = validate_captures([typed], [PARCEL], NOW)
        self.assertEqual(result['partial_plat_captures'], 0)  # Explicit UI type takes precedence.

    def test_conflicting_or_unbound_document_type_requires_review(self):
        row = capture()
        row['source_receipt']['clerk_document_type'] = 'DEED'
        with self.assertRaisesRegex(ValueError, 'metadata disagree'):
            validate_captures([row], [PARCEL], NOW)
        rows = [capture(page=1, total=2), capture(page=2, total=2)]
        for row, kind in zip(rows, ('DEED', 'SUBDIVISION PLAT-PLAT')):
            for part in ('evidence', 'source_receipt'):
                row[part]['clerk_document_type'] = kind
        with self.assertRaisesRegex(ValueError, 'identity metadata'):
            validate_captures(rows, [PARCEL], NOW)

    def test_optional_monthly_lookup_hash_requires_exact_receipt_evidence_binding(self):
        row = capture()
        for part in ('evidence', 'source_receipt'):
            row[part]['lookup_monthly_references_sha256'] = 'a'*64
        self.assertEqual(validate_captures([row], [PARCEL], NOW)['captured_source_pages'], 1)
        row['evidence']['lookup_monthly_references_sha256'] = 'b'*64
        with self.assertRaisesRegex(ValueError, 'metadata disagree'):
            validate_captures([row], [PARCEL], NOW)
        for part in ('evidence', 'source_receipt'):
            row[part]['lookup_monthly_references_sha256'] = 'A'*64
        with self.assertRaisesRegex(ValueError, 'Invalid lookup_monthly'):
            validate_captures([row], [PARCEL], NOW)

    def test_latest_page_capture_keeps_archive_history_and_rejects_unresolved_ties(self):
        old = capture(captured=NOW-timedelta(days=2))
        newer = capture()
        result = validate_captures([old, deepcopy(old), newer], [PARCEL], NOW)
        self.assertEqual(result['recorded_document_rows'], 3)
        self.assertEqual(result['captured_source_pages'], 1)
        self.assertEqual(result['oldest_capture_at'], (NOW-timedelta(days=2)).isoformat())
        with self.assertRaisesRegex(ValueError, 'Conflicting latest'):
            validate_captures([newer, deepcopy(newer)], [PARCEL], NOW)
        with self.assertRaisesRegex(ValueError, 'conflicting source document parents'):
            validate_captures([capture(document=1), capture(document=2)], [PARCEL], NOW)
        with self.assertRaisesRegex(ValueError, 'conflicting instrument references'):
            validate_captures([capture('SYNTHETIC REFERENCE ONE'), capture('SYNTHETIC REFERENCE TWO')], [PARCEL], NOW)

    def test_connection_is_repeatable_read_readonly_and_always_rolls_back(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchall.side_effect = [[(PARCEL,)], [(capture(),)]]
        result = collect(conn, NOW)
        self.assertEqual(result['captured_source_pages'], 1)
        conn.set_session.assert_called_once_with(readonly=True, isolation_level='REPEATABLE READ')
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()
        sql = '\n'.join(call.args[0] for call in cur.execute.call_args_list)
        for statement in ('INSERT ', 'UPDATE ', 'DELETE ', 'TRUNCATE ', 'CREATE '):
            self.assertNotIn(statement, sql)
        self.assertIn('capture_hash_valid', sql)
        self.assertIn('payload_hash_valid', sql)
        cur.fetchall.side_effect = [[(PARCEL,)], [(dict(capture(), title_verified=True),)]]
        conn.reset_mock()
        with self.assertRaises(ValueError):
            collect(conn, NOW)
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()

    def test_empty_capture_is_explicit_and_cli_fails_closed_unless_initially_allowed(self):
        result = validate_captures([], [PARCEL], NOW)
        self.assertEqual(result['status'], 'NO_RECORDED_DOCUMENT_CAPTURE')
        self.assertEqual(result['captured_source_pages'], 0)
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)/'report.json'
            with patch('check_lee_clerk_intake_receipt.read_database_dsn', return_value='PINNED'), \
                 patch('check_lee_clerk_intake_receipt.open_staging_connection'), \
                 patch('check_lee_clerk_intake_receipt.collect', return_value=result), \
                 patch('builtins.print'):
                self.assertEqual(main(['--output', str(out)]), 1)
                self.assertEqual(main(['--output', str(out), '--allow-empty']), 0)
            self.assertEqual(json.loads(out.read_text())['status'], 'NO_RECORDED_DOCUMENT_CAPTURE')

    def test_cli_validation_failure_reports_safe_reason_without_private_source_values(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)/'blocked.json'
            with patch('check_lee_clerk_intake_receipt.read_database_dsn', return_value='PINNED'), \
                 patch('check_lee_clerk_intake_receipt.open_staging_connection') as connection, \
                 patch('check_lee_clerk_intake_receipt.collect', side_effect=ValueError('Receipt and extracted evidence source-page metadata disagree')), \
                 patch('builtins.print'):
                self.assertEqual(main(['--output', str(out)]), 1)
            result = json.loads(out.read_text())
            self.assertEqual(result['status'], 'BLOCKED_CLERK_CAPTURE_ARCHIVE')
            self.assertEqual(result['validation_error'], 'Receipt and extracted evidence source-page metadata disagree')
            self.assertNotIn(PARCEL, json.dumps(result))
            connection.return_value.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
