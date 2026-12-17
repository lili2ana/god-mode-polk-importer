"""Prepare append-only, review-only SQL for an actually observed Lee clerk record.

No database/network connection is made. Original bytes, extracted review metadata,
exact scoped parcel identity and a capture receipt must agree before files exist.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
from urllib.parse import parse_qsl, unquote, urlsplit
import zlib

from prepare_lee_browser_tax_import import read_targets, sql_literal

PROJECT = 'ltwqgkcblvtscgldxvjw'
MODE = 'LEE_RECORDED_DOCUMENT_REVIEW_V1'
MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
MAX_REVIEW_BYTES = 1_000_000
CLERK_IMAGE_PATH = '/LandMarkWeb//Document/GetDocumentImage/'
CLERK_IMAGE_QUERY = {'documentId', 'index', 'pageNum', 'type', 'time', 'rotate'}
APPROVAL_FLAGS = ('exact_frontage_verified', 'legal_access_verified',
                  'current_restrictions_checked', 'title_verified', 'owner_match_verified')


def _text(value, limit, label):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or '\x00' in value):
        raise ValueError('Invalid ' + label)
    return value


def _record_query(parts):
    try:
        query = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise ValueError('Invalid clerk record query') from exc
    names = [key.lower() for key, _ in query]
    if len(set(names)) != len(names):
        raise ValueError('Duplicate clerk record query parameters are forbidden')
    forbidden = {'token', 'access_token', 'authorization', 'auth', 'password',
                 'session', 'sessionid', 'jsessionid', 'code', 'signature', 'sig',
                 'credential', 'awsaccesskeyid', 'key-pair-id', 'policy', 'api_key', 'apikey'}
    compact_forbidden = {name.replace('-', '').replace('_', '') for name in forbidden}
    if (any(name.replace('-', '').replace('_', '') in compact_forbidden
            or name.replace('-', '').replace('_', '').endswith('token')
            or name.startswith(('x-amz-', 'x-goog-')) for name in names)
            or any(ord(char) < 32 for key, value in query for char in key + value)):
        raise ValueError('Do not persist authentication, signatures or session URL parameters')
    return query


def _image_url_scope(parts, query):
    if parts.path != CLERK_IMAGE_PATH or set(dict(query)) != CLERK_IMAGE_QUERY:
        raise ValueError('Exact observed clerk image route and query are required')
    fields = dict(query)
    if (not re.fullmatch(r'[1-9][0-9]*', fields['documentId'])
            or fields['index'] != '0' or fields['type'] != 'normal' or fields['rotate'] != '0'
            or not re.fullmatch(r'0|[1-9][0-9]{0,4}', fields['pageNum'])
            or int(fields['pageNum']) > 10000):
        raise ValueError('Invalid observed clerk image document or page parameters')
    if not re.fullmatch(r'[0-9]{1,2}/[0-9]{1,2}/[0-9]{4} [0-9]{1,2}:[0-9]{2}:[0-9]{2} (AM|PM)', fields['time']):
        raise ValueError('Invalid observed clerk display time')
    try:
        datetime.strptime(fields['time'], '%m/%d/%Y %I:%M:%S %p')
    except ValueError as exc:
        raise ValueError('Invalid observed clerk display time') from exc
    return int(fields['documentId']), max(1, int(fields['pageNum']))


def validate_record_url(url):
    _text(url, 3000, 'record URL')
    try:
        parts = urlsplit(url)
        if (parts.scheme != 'https' or parts.netloc != 'or.leeclerk.org'
                or not url.startswith('https://or.leeclerk.org/') or parts.fragment):
            raise ValueError('Exact official HTTPS clerk record URL required')
    except (ValueError, TypeError) as exc:
        raise ValueError('Exact official HTTPS clerk record URL required') from exc
    path = unquote(parts.path)
    if (not path.startswith('/') or '\\' in path or any(ord(c) < 32 for c in url + path)
            or any(s in ('.', '..') for s in path.split('/'))):
        raise ValueError('Invalid clerk record path')
    segments = [s.lower() for s in path.split('/') if s]
    query = _record_query(parts)
    if 'getdocumentimage' in segments:
        _image_url_scope(parts, query)
        return url  # Preserve the actual doubled slash and public cache-time text.
    if not segments or any(s in {'home', 'search', 'searchresults', 'login', 'logout', 'account'} for s in segments):
        raise ValueError('Generic navigation/search pages are not record sources')
    record_id = any(k.lower() in {'id', 'documentid', 'docid', 'instrumentid', 'recordid'}
                    and bool(v.strip()) for k, v in query)
    record_path = any(s in {'document', 'documents', 'image', 'images', 'record', 'records'} for s in segments)
    file_path = bool(re.search(r'\.(pdf|png|jpe?g|tiff?)$', path, re.I))
    numeric_path = record_path and bool(re.search(r'/[A-Za-z0-9_-]*\d[A-Za-z0-9_-]*(?:/)?$', path))
    if not (file_path or numeric_path or (record_path and record_id)):
        raise ValueError('A specific official record/document URL is required')
    return url


def _png_pages(raw):
    position = 8
    first = True
    ended = False
    image_data = False
    while position + 12 <= len(raw):
        length = struct.unpack('>I', raw[position:position + 4])[0]
        kind = raw[position + 4:position + 8]
        end = position + 12 + length
        if end > len(raw):
            raise ValueError('Truncated PNG document')
        chunk = raw[position + 8:position + 8 + length]
        checksum = struct.unpack('>I', raw[position + 8 + length:end])[0]
        if zlib.crc32(kind + chunk) & 0xffffffff != checksum:
            raise ValueError('PNG chunk checksum mismatch')
        if first:
            if kind != b'IHDR' or length != 13:
                raise ValueError('PNG document lacks its header')
            width, height = struct.unpack('>II', chunk[:8])
            if width < 1 or height < 1 or width * height > 100_000_000:
                raise ValueError('PNG document dimensions exceed limits')
            first = False
        if kind == b'acTL':
            raise ValueError('Animated PNG documents require explicit frame extraction')
        image_data = image_data or kind == b'IDAT'
        if kind == b'IEND':
            if length or end != len(raw):
                raise ValueError('Invalid PNG document ending')
            ended = True
            break
        position = end
    if not ended or not image_data:
        raise ValueError('Incomplete PNG document')
    return 1


def inspect_document(path, raw):
    if raw.startswith(b'%PDF-'):
        try:
            completed = subprocess.run(['pdfinfo', str(path)], check=True, capture_output=True,
                                       text=True, timeout=20)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError('Original PDF page inspection failed; pdfinfo is required') from exc
        match = re.search(r'^Pages:\s+(\d+)\s*$', completed.stdout, re.M)
        if not match:
            raise ValueError('Original PDF page count could not be verified')
        pages = int(match[1])
        mime = 'application/pdf'
    elif raw.startswith(b'\x89PNG\r\n\x1a\n'):
        pages, mime = _png_pages(raw), 'image/png'
    elif raw.startswith((b'\xff\xd8\xff', b'II*\x00', b'MM\x00*')):
        try:
            from PIL import Image
            with Image.open(path) as image:
                if image.format not in {'JPEG', 'TIFF'}:
                    raise ValueError('Unsupported image document')
                pages = image.n_frames
                mime = 'image/jpeg' if image.format == 'JPEG' else 'image/tiff'
                image.verify()
        except (ImportError, OSError) as exc:
            raise ValueError('Original JPEG/TIFF inspection requires a working Pillow installation') from exc
    else:
        raise ValueError('Expected an original PDF or supported image document')
    if not 1 <= pages <= 100:
        raise ValueError('Original document must contain 1..100 pages/frames')
    return pages, mime


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError('Duplicate extracted-review JSON key')
        obj[key] = value
    return obj


def _reject_approval_claims(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if any(word in key.lower() for word in ('verified', 'approved', 'cleared', 'authorized')) and child is True:
                raise ValueError('Preapproved document claims are forbidden')
            _reject_approval_claims(child)
    elif isinstance(value, list):
        for child in value:
            _reject_approval_claims(child)


def validate_review(review, parcel, reference, source_url, digest, pages):
    if (not isinstance(review, dict) or isinstance(review.get('schema_version'), bool)
            or review.get('schema_version') != 1):
        raise ValueError('Expected recorded-document review schema version 1')
    _reject_approval_claims(review)
    for key, expected in (('parcel_id', parcel), ('instrument_reference', reference),
                          ('document_url', source_url), ('document_sha256', digest)):
        if review.get(key) != expected:
            raise ValueError('Original document and extracted review disagree: ' + key)
    if (isinstance(review.get('page_count'), bool) or not isinstance(review.get('page_count'), int)
            or review.get('page_count') != pages
            or review.get('status') != 'REVIEW_REQUIRED'):
        raise ValueError('Original page count and REVIEW_REQUIRED status must agree')
    for flag in APPROVAL_FLAGS:
        if review.get(flag, False) is not False:
            raise ValueError('Document approval fields must remain false')
    for flag in ('exact_frontage_verified', 'legal_access_verified', 'current_restrictions_checked'):
        if flag not in review:
            raise ValueError('Required review gate is missing')
    if review.get('extraction_status') not in {'TEXT_EXTRACTED', 'NO_TEXT'}:
        raise ValueError('Unknown extraction status')
    for flag in ('parcel_id_found_in_text', 'reference_found_in_text'):
        if not isinstance(review.get(flag), bool):
            raise ValueError('Extraction observations must be booleans')
    candidates = review.get('evidence_candidates')
    if not isinstance(candidates, list) or len(candidates) > 500:
        raise ValueError('Evidence candidate count exceeds 500')
    for candidate in candidates:
        if not isinstance(candidate, dict) or set(candidate) != {'page', 'excerpt'}:
            raise ValueError('Unexpected evidence candidate structure')
        page = candidate['page']
        if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= pages:
            raise ValueError('Evidence candidate page is outside the original document')
        _text(candidate['excerpt'], 500, 'candidate excerpt')
    if 'review_notes' in review:
        _text(review['review_notes'], 3000, 'review notes')
    return candidates


def validate_source_metadata(review, source_url, pages):
    """Bind selected source pages without treating one saved image as a full record."""
    metadata = {}
    scope_keys = {'source_document_id', 'source_document_total_pages', 'source_page_numbers'}
    present = scope_keys.intersection(review)
    parts = urlsplit(source_url)
    image_scope = (_image_url_scope(parts, _record_query(parts))
                   if parts.path == CLERK_IMAGE_PATH else None)
    if present or image_scope:
        if present != scope_keys:
            raise ValueError('Complete original source-document page scope is required')
        document_id = review['source_document_id']
        if isinstance(document_id, bool) or not isinstance(document_id, (str, int)) or not re.fullmatch(r'[1-9][0-9]*', str(document_id)):
            raise ValueError('Invalid source document ID')
        total = review['source_document_total_pages']
        numbers = review['source_page_numbers']
        if (isinstance(total, bool) or not isinstance(total, int) or not 1 <= total <= 10000
                or not isinstance(numbers, list) or len(numbers) != pages
                or any(isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= total for page in numbers)
                or len(set(numbers)) != len(numbers)):
            raise ValueError('Captured source-page scope disagrees with original document pages')
        if image_scope and (int(document_id) != image_scope[0] or pages != 1 or numbers != [image_scope[1]]):
            raise ValueError('Source document ID or page does not match the observed image URL')
        metadata.update(source_document_id=document_id, source_document_total_pages=total,
                        source_page_numbers=numbers)
    for key, limit in (('clerk_instrument_number', 300), ('candidate_extraction_method', 300),
                       ('clerk_document_type', 100)):
        if key in review:
            value = _text(review[key], limit, key)
            if value != value.strip() or any(ord(char) < 32 for char in value):
                raise ValueError('Invalid ' + key)
            metadata[key] = value
    lookup_hash = 'lookup_monthly_references_sha256'
    if lookup_hash in review:
        value = review[lookup_hash]
        if not isinstance(value, str) or not re.fullmatch(r'[a-f0-9]{64}', value):
            raise ValueError('Invalid ' + lookup_hash)
        metadata[lookup_hash] = value
    for key in ('record_date', 'index_verified_through'):
        if key in review:
            value = review[key]
            if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
                raise ValueError('Invalid ' + key)
            try:
                datetime.strptime(value, '%Y-%m-%d')
            except ValueError as exc:
                raise ValueError('Invalid ' + key) from exc
            metadata[key] = value
    return metadata


def _json_sql(value):
    return sql_literal(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)) + '::jsonb'


def prepare_plan(document_path, review_json, source_url, captured_at, instrument_reference,
                 parcel_id, targets_json, output_dir, observed_official_record=False, now=None):
    if observed_official_record is not True:
        raise ValueError('An actual authorized official record download must be explicitly observed')
    source_url = validate_record_url(source_url)
    _text(instrument_reference, 300, 'instrument reference')
    if instrument_reference != instrument_reference.strip() or any(ord(c) < 32 for c in instrument_reference):
        raise ValueError('Instrument reference must be a single exact nonempty value')
    targets = read_targets(targets_json)
    if parcel_id not in targets:
        raise ValueError('An exact currently scoped staging parcel is required')
    now = now or datetime.now(timezone.utc)
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('An aware preparation clock is required')
    capture = datetime.fromisoformat(captured_at.replace('Z', '+00:00')) if isinstance(captured_at, str) else captured_at
    if not isinstance(capture, datetime) or capture.tzinfo is None or capture.utcoffset() is None:
        raise ValueError('An aware exact source-capture timestamp is required')
    now, capture = now.astimezone(timezone.utc), capture.astimezone(timezone.utc)
    if capture > now:
        raise ValueError('Source capture cannot be in the future')
    document = Path(document_path).resolve(strict=True)
    before = document.stat()
    if not document.is_file() or not 10 <= before.st_size <= MAX_DOCUMENT_BYTES:
        raise ValueError('Original document missing or exceeds 50 MiB')
    raw = document.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    pages, mime = inspect_document(document, raw)
    review_path = Path(review_json).resolve(strict=True)
    if not review_path.is_file() or not 2 <= review_path.stat().st_size <= MAX_REVIEW_BYTES:
        raise ValueError('Extracted review JSON missing or excessive')
    review_raw = review_path.read_bytes()
    review = json.loads(review_raw.decode('utf-8-sig'), object_pairs_hook=_unique_object)
    candidates = validate_review(review, parcel_id, instrument_reference, source_url, digest, pages)
    source_metadata = validate_source_metadata(review, source_url, pages)
    after = document.stat()
    if ((before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
            or hashlib.sha256(document.read_bytes()).hexdigest() != digest):
        raise ValueError('Original document changed during preparation')
    receipt = dict(mode=MODE, version=1, project_id=PROJECT, source_name='official_clerk',
                   source_url=source_url, instrument_reference=instrument_reference,
                   source_capture_at=capture.isoformat(), observed_official_record=True,
                   original_document_sha256=digest, original_document_bytes=len(raw),
                   document_mime=mime, original_page_count=pages,
                   extracted_review_sha256=hashlib.sha256(review_raw).hexdigest(),
                   title_verified=False, legal_access_verified=False, exact_frontage_verified=False,
                   owner_match_verified=False)
    receipt.update(source_metadata)
    evidence = dict(schema_version=1, extraction_status=review['extraction_status'],
                    page_count=pages, parcel_id_found_in_text=review['parcel_id_found_in_text'],
                    reference_found_in_text=review['reference_found_in_text'],
                    review_notes=review.get('review_notes', ''), status='REVIEW_REQUIRED',
                    title_verified=False, legal_access_verified=False,
                    exact_frontage_verified=False, owner_match_verified=False,
                    current_restrictions_checked=False)
    evidence.update(source_metadata)
    sql = ("-- Execute only through Supabase project " + PROJECT + ".\n"
           "-- The session setting and database name do not independently prove remote project identity.\n"
           "BEGIN ISOLATION LEVEL REPEATABLE READ;\nSET LOCAL statement_timeout='60s';\n"
           "SET LOCAL lock_timeout='10s';\nSET LOCAL standard_conforming_strings=on;\n"
           "SET LOCAL god_mode.staging_project='" + PROJECT + "';\n"
           "SET LOCAL god_mode.writes_enabled='0';\n"
           "SET LOCAL god_mode.intake_writes_enabled='1';\n"
           "DO $lee_document_scope$ BEGIN\n"
           " IF current_database()<>'postgres' OR current_setting('god_mode.staging_project',true)<>'" + PROJECT + "' THEN\n"
           "  RAISE EXCEPTION 'Pinned staging connection required'; END IF;\n"
           " IF NOT EXISTS(SELECT 1 FROM god_mode_ops.lee_parcel_qualification_screening\n"
           "  WHERE county='Lee County' AND parcel_id=" + sql_literal(parcel_id) + ") THEN\n"
           "  RAISE EXCEPTION 'Exact current Lee target required'; END IF;\n"
           "END $lee_document_scope$;\n"
           "INSERT INTO god_mode_ops.lee_recorded_document_intake\n"
           " (parcel_id,source_name,source_url,instrument_reference,source_sha256,document_sha256,\n"
           "  source_capture_at,source_receipt,evidence,evidence_candidates)\n"
           "VALUES (" + ','.join((sql_literal(parcel_id), "'official_clerk'", sql_literal(source_url),
                                      sql_literal(instrument_reference), sql_literal(digest), sql_literal(digest),
                                      sql_literal(capture.isoformat()) + '::timestamptz', _json_sql(receipt),
                                      _json_sql(evidence), _json_sql(candidates))) + ")\n"
           "ON CONFLICT DO NOTHING;\nCOMMIT;\n")
    out = Path(output_dir)
    if out.exists():
        raise ValueError('Output directory already exists; never mix intake plans')
    out.mkdir(parents=True)
    plan_path = out / '000_recorded_document_intake.sql'
    plan_path.write_text(sql, encoding='utf-8', newline='\n')
    report = dict(receipt, prepared_at=now.isoformat(), status='PREPARED_REVIEW_REQUIRED',
                  evidence_candidate_count=len(candidates), remote_calls=0, database_writes=0,
                  outreach_sent=0, sql_files=[dict(name=plan_path.name,
                    sha256=hashlib.sha256(plan_path.read_bytes()).hexdigest())])
    (out / 'source_receipt.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--document', type=Path, required=True)
    parser.add_argument('--review-json', '--review', dest='review_json', type=Path, required=True)
    parser.add_argument('--source-url', required=True)
    parser.add_argument('--captured-at', required=True)
    parser.add_argument('--instrument-reference', required=True)
    parser.add_argument('--parcel-id', required=True)
    parser.add_argument('--targets-json', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--observed-official-record', action='store_true')
    args = parser.parse_args(argv)
    result = prepare_plan(document_path=args.document, review_json=args.review_json,
                          source_url=args.source_url, captured_at=args.captured_at,
                          instrument_reference=args.instrument_reference, parcel_id=args.parcel_id,
                          targets_json=args.targets_json, output_dir=args.output_dir,
                          observed_official_record=args.observed_official_record)
    print(json.dumps({k: result[k] for k in ('status', 'original_document_sha256',
                                           'original_page_count', 'evidence_candidate_count', 'remote_calls',
                                           'database_writes', 'outreach_sent')}))


if __name__ == '__main__':
    main()
