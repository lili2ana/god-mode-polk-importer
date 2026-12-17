"""Read-only proof of archived Clerk page captures; never confirms current title.

Saved historical instruments have no automatic renewal or freshness lease. This
checks provenance, immutable page scope and review holds, and prints aggregates.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from prepare_lee_qualification_intake import (
    CLERK_IMAGE_PATH, MAX_DOCUMENT_BYTES, MODE, PROJECT, _reject_approval_claims,
    validate_record_url, validate_review, validate_source_metadata,
)
from run_lee_nwi_local_postgis import open_staging_connection, read_database_dsn
from urllib.parse import urlsplit

FALSE_FLAGS = ('title_verified', 'legal_access_verified', 'exact_frontage_verified', 'owner_match_verified')


def timestamp(value):
    try:
        value = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError as exc:
        raise ValueError('Invalid aware Clerk capture timestamp') from exc
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('An aware Clerk capture timestamp is required')
    return value.astimezone(timezone.utc)


def _hash(value):
    return isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value) is not None


def _base(now):
    return dict(project_id=PROJECT, checked_at=now.isoformat(), recorded_document_rows=0,
                captured_parcels=0, captured_instruments=0, captured_source_pages=0,
                complete_instrument_captures=0, partial_plat_captures=0,
                partial_instrument_captures=0, oldest_capture_at=None, newest_capture_at=None,
                page_coverage=[], current_title_confirmed=0, title_or_access_approved=0,
                owner_authority_approved=0, database_writes=0, master_updates=0,
                outreach_sent=0, crm_exports=0)


def _validate_row(row, targets, now):
    if not isinstance(row, dict) or row.get('parcel_id') not in targets:
        raise ValueError('Clerk evidence does not match an exact current Lee target')
    receipt, evidence = row.get('source_receipt'), row.get('evidence')
    if not isinstance(receipt, dict) or not isinstance(evidence, dict):
        raise ValueError('Clerk receipt and evidence must be objects')
    capture = timestamp(row.get('source_capture_at'))
    if capture > now:
        raise ValueError('Clerk capture cannot be in the future')
    url = validate_record_url(row.get('source_url'))
    if urlsplit(url).path != CLERK_IMAGE_PATH:
        raise ValueError('A scoped observed Clerk page-image capture is required')
    reference = row.get('instrument_reference')
    if (not isinstance(reference, str) or not 1 <= len(reference) <= 300
            or reference != reference.strip() or any(ord(char) < 32 for char in reference)):
        raise ValueError('Invalid exact Clerk instrument reference')
    if (row.get('source_name') != 'official_clerk' or receipt.get('source_name') != 'official_clerk'
            or receipt.get('mode') != MODE or receipt.get('project_id') != PROJECT
            or type(receipt.get('version')) is not int or receipt['version'] != 1
            or type(row.get('source_capture_version')) is not int or row['source_capture_version'] != 1
            or receipt.get('observed_official_record') is not True
            or receipt.get('source_url') != url or receipt.get('instrument_reference') != reference
            or timestamp(receipt.get('source_capture_at')) != capture):
        raise ValueError('Clerk source observation and capture receipt disagree')
    digest = row.get('document_sha256')
    if (not _hash(digest) or row.get('source_sha256') != digest
            or receipt.get('original_document_sha256') != digest
            or not _hash(receipt.get('extracted_review_sha256'))
            or not _hash(row.get('source_capture_sha256')) or not _hash(row.get('payload_sha256'))
            or row.get('capture_hash_valid') is not True or row.get('payload_hash_valid') is not True):
        raise ValueError('Original document or immutable evidence hashes disagree')
    if (type(receipt.get('original_document_bytes')) is not int
            or not 10 <= receipt['original_document_bytes'] <= MAX_DOCUMENT_BYTES
            or receipt.get('document_mime') not in {'image/png', 'image/jpeg', 'image/tiff', 'application/pdf'}
            or type(receipt.get('original_page_count')) is not int or receipt['original_page_count'] != 1
            or row.get('verification_status') != 'REVIEW_REQUIRED'
            or any(container.get(flag) is not False for container in (row, receipt, evidence) for flag in FALSE_FLAGS)
            or evidence.get('current_restrictions_checked') is not False):
        raise ValueError('Page capture or mandatory document review holds are invalid')
    _reject_approval_claims(receipt)
    review = dict(evidence, parcel_id=row['parcel_id'], instrument_reference=reference,
                  document_url=url, document_sha256=digest,
                  evidence_candidates=row.get('evidence_candidates'))
    validate_review(review, row['parcel_id'], reference, url, digest, 1)
    scope = validate_source_metadata(evidence, url, 1)
    if scope != validate_source_metadata(receipt, url, 1):
        raise ValueError('Receipt and extracted evidence source-page metadata disagree')
    if (receipt.get('observed_official_download') is False
            or receipt.get('provenance_status') == 'LOCAL_ATTACHMENT_UNVERIFIED'
            or evidence.get('provenance_status') == 'LOCAL_ATTACHMENT_UNVERIFIED'):
        raise ValueError('Unverified local attachment cannot confirm an official capture')
    return capture, scope


def validate_captures(rows, targets, now=None):
    now = timestamp(now or datetime.now(timezone.utc))
    result = _base(now)
    if (not isinstance(targets, (list, tuple, set)) or not 1 <= len(targets) <= 100000
            or any(not isinstance(value, str) or not value for value in targets)
            or len(set(targets)) != len(targets)):
        raise ValueError('Exact current Lee target scope is invalid')
    if not isinstance(rows, list) or len(rows) > 100000:
        raise ValueError('Invalid Clerk archive row count')
    if not rows:
        return dict(result, status='NO_RECORDED_DOCUMENT_CAPTURE')
    targets = set(targets)
    selected, latest_counts, captures, parents, references = {}, {}, [], {}, {}
    for row in rows:
        capture, scope = _validate_row(row, targets, now)
        captures.append(capture)
        parent = (row['parcel_id'], row['instrument_reference'])
        document = int(scope['source_document_id'])
        if parent in parents and parents[parent] != document:
            raise ValueError('One instrument reference has conflicting source document parents')
        parents[parent] = document
        source_parent = (row['parcel_id'], document)
        if source_parent in references and references[source_parent] != row['instrument_reference']:
            raise ValueError('One source document parent has conflicting instrument references')
        references[source_parent] = row['instrument_reference']
        key = parent + (document, scope['source_page_numbers'][0])
        if key not in selected or capture > selected[key][0]:
            selected[key] = (capture, row, scope)
            latest_counts[key] = 1
        elif capture == selected[key][0]:
            latest_counts[key] += 1
    if any(count > 1 for count in latest_counts.values()):
        raise ValueError('Conflicting latest captures for the same source page require review')
    groups = {}
    for key, item in selected.items():
        groups.setdefault(key[:3], []).append(item)
    coverage = []
    for (_, reference, _), pages in groups.items():
        totals = {item[2]['source_document_total_pages'] for item in pages}
        if len(totals) != 1:
            raise ValueError('Source pages disagree on their parent document total')
        for field in ('clerk_instrument_number', 'record_date', 'clerk_document_type'):
            if len({item[2][field] for item in pages if field in item[2]}) > 1:
                raise ValueError('Source pages disagree on instrument identity metadata')
        total = totals.pop()
        numbers = sorted(item[2]['source_page_numbers'][0] for item in pages)
        complete = numbers == list(range(1, total + 1))
        document_types = {item[2]['clerk_document_type'] for item in pages if 'clerk_document_type' in item[2]}
        # Old immutable receipts may have no observed type. Keep their generic
        # classification unless the reference itself explicitly identifies a plat.
        plat = (re.search(r'\bPLAT\b', next(iter(document_types)), re.I) is not None if document_types
                else re.search(r'\bPLAT\b|\bPB\s*\d', reference, re.I) is not None)
        kind = ('COMPLETE_INSTRUMENT_PAGE_CAPTURE' if complete else
                'PARTIAL_PLAT_PAGE_CAPTURE' if plat else 'PARTIAL_INSTRUMENT_PAGE_CAPTURE')
        coverage.append(dict(capture_type=kind, captured_source_pages=len(numbers),
                             source_document_total_pages=total, source_page_numbers=numbers))
    result.update(status='CONFIRMED_REVIEW_ONLY_CLERK_CAPTURE_ARCHIVE',
                  recorded_document_rows=len(rows), captured_parcels=len({key[0] for key in groups}),
                  captured_instruments=len(groups), captured_source_pages=len(selected),
                  complete_instrument_captures=sum(item['capture_type'] == 'COMPLETE_INSTRUMENT_PAGE_CAPTURE' for item in coverage),
                  partial_plat_captures=sum(item['capture_type'] == 'PARTIAL_PLAT_PAGE_CAPTURE' for item in coverage),
                  partial_instrument_captures=sum(item['capture_type'] == 'PARTIAL_INSTRUMENT_PAGE_CAPTURE' for item in coverage),
                  oldest_capture_at=min(captures).isoformat(), newest_capture_at=max(captures).isoformat(),
                  page_coverage=sorted(coverage, key=lambda item: (item['source_document_total_pages'], item['source_page_numbers'])))
    return result


def collect(conn, now=None):
    try:
        conn.set_session(readonly=True, isolation_level='REPEATABLE READ')
        with conn.cursor() as cur:
            cur.execute("SELECT parcel_id FROM god_mode_ops.lee_parcel_qualification_screening WHERE county='Lee County' ORDER BY parcel_id")
            targets = [row[0] for row in cur.fetchall()]
            cur.execute("""SELECT jsonb_build_object(
              'parcel_id',d.parcel_id,'source_name',d.source_name,'source_url',d.source_url,
              'instrument_reference',d.instrument_reference,'source_sha256',d.source_sha256,
              'document_sha256',d.document_sha256,'source_capture_at',d.source_capture_at,
              'source_capture_version',d.source_capture_version,'source_receipt',d.source_receipt,
              'source_capture_sha256',d.source_capture_sha256,'payload_sha256',d.payload_sha256,
              'evidence',d.evidence,'evidence_candidates',d.evidence_candidates,
              'verification_status',d.verification_status,'title_verified',d.title_verified,
              'legal_access_verified',d.legal_access_verified,'exact_frontage_verified',d.exact_frontage_verified,
              'owner_match_verified',d.owner_match_verified,
              'capture_hash_valid',d.source_capture_sha256=encode(sha256(convert_to(
                jsonb_build_object('version',d.source_capture_version,'source',d.source_name,
                  'source_sha256',d.source_sha256,'captured_epoch',extract(epoch FROM d.source_capture_at),
                  'receipt',d.source_receipt)::text,'UTF8')),'hex'),
              'payload_hash_valid',d.payload_sha256=encode(sha256(convert_to(
                jsonb_build_object('evidence',d.evidence,'evidence_candidates',d.evidence_candidates,
                  'reported_owner',d.reported_owner,'source_url',d.source_url)::text,'UTF8')),'hex'))
              FROM god_mode_ops.lee_recorded_document_intake d WHERE source_name='official_clerk'
              ORDER BY source_capture_at,intake_id LIMIT 100001""")
            rows = [row[0] for row in cur.fetchall()]
        return validate_captures(rows, targets, now)
    finally:
        conn.rollback()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--allow-empty', action='store_true', help='Report an empty initial archive without a failing exit code')
    args = parser.parse_args(argv)
    conn = None
    try:
        conn = open_staging_connection(read_database_dsn())
        result = collect(conn)
        code = 0 if result['recorded_document_rows'] or args.allow_empty else 1
    except Exception as exc:
        result = dict(_base(datetime.now(timezone.utc)), status='BLOCKED_CLERK_CAPTURE_ARCHIVE', error_type=type(exc).__name__)
        if isinstance(exc, ValueError):
            result['validation_error'] = str(exc)  # Validators report field names, never source values.
        code = 1
    finally:
        if conn is not None:
            conn.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(result, sort_keys=True))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
