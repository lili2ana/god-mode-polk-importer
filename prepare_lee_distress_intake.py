"""Prepare immutable review-only Lee tax intake SQL; never connect to a database.

The caller must actually observe the official UI export and its filter/count.
Run the numbered files only through pinned staging. The server binds the current
appraiser name independently; no tax, title, account or outreach approval occurs.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys

from lee_tax_collector_report_worker import normalize_strap
from lee_tax_distress_candidates import SOURCE_URL, parse_candidates
from prepare_lee_browser_tax_import import PROJECT, _begin, _clock_guard, _json_sql, sql_literal

MODE = 'GOVHUB_OLDER_TAX_CERTIFICATE_CANDIDATES_V1'
MAX_AGE_SECONDS = 3600
CHUNK_SIZE = 150
MAX_SQL_BYTES = 950_000
MAX_OWNER_SNAPSHOT_BYTES = 25_000_000
FALSE_FLAGS = ('qualifying_distress', 'active_distress_verified',
               'current_account_reconciled', 'current_certificate_status_verified',
               'release_search_complete', 'owner_match_verified')


def timestamp(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError('An aware source observation timestamp is required')
    return value.astimezone(timezone.utc)


def _fresh_file(path, now, label, minimum, maximum):
    path = Path(path).resolve(strict=True)
    stat = path.stat()
    modified = datetime.fromtimestamp(stat.st_mtime, timezone.utc)
    if not path.is_file() or not minimum <= stat.st_size <= maximum:
        raise ValueError(label + ' is missing or exceeds its size cap')
    if not 0 <= (now-modified).total_seconds() <= MAX_AGE_SECONDS or modified.date() != now.date():
        raise ValueError(label + ' must be captured today in UTC within the last 60 minutes')
    return path, stat, modified


def read_owner_snapshot(path, now):
    """Every exact snapshot row is a target, including missing owner proof."""
    now = timestamp(now)
    in_memory = isinstance(path,dict)
    if in_memory:
        try:
            raw = json.dumps(path,sort_keys=True,separators=(',',':'),ensure_ascii=True,
                             allow_nan=False).encode('utf-8')
        except (ValueError,TypeError) as exc:
            raise ValueError('In-memory owner/target snapshot must be finite JSON data') from exc
        if not 2<=len(raw)<=MAX_OWNER_SNAPSHOT_BYTES:
            raise ValueError('In-memory owner/target snapshot exceeds its size cap')
        data = json.loads(raw)
        if data.get('project_id')!=PROJECT or data.get('county')!='Lee County':
            raise ValueError('In-memory owner/target snapshot must explicitly identify pinned staging and Lee County')
        checked = timestamp(data.get('checked_at'))
        if not 0 <= (now-checked).total_seconds() <= MAX_AGE_SECONDS or checked.date()!=now.date():
            raise ValueError('In-memory owner/target snapshot must be observed today in UTC within 60 minutes')
    else:
        path, before, _ = _fresh_file(path, now, 'Current owner/target snapshot', 2, MAX_OWNER_SNAPSHOT_BYTES)
        raw = path.read_bytes()
        data = json.loads(raw.decode('utf-8-sig'))
    if isinstance(data, dict):
        if data.get('project_id', PROJECT) != PROJECT or data.get('county', 'Lee County') != 'Lee County':
            raise ValueError('Owner/target snapshot identifies another project or county')
        data = data.get('rows')
    if not isinstance(data, list) or not 1 <= len(data) <= 100000:
        raise ValueError('Current owner/target snapshot must contain 1..100000 rows')
    targets = []
    for row in data:
        if not isinstance(row, dict) or row.get('county', 'Lee County') != 'Lee County':
            raise ValueError('Exact current Lee snapshot rows required')
        parcel = row.get('parcel_id')
        if not isinstance(parcel, str) or not re.fullmatch(r'[A-Za-z0-9 .-]{17,100}', parcel):
            raise ValueError('Exact target parcel identity is invalid')
        normalize_strap(parcel)
        targets.append(parcel)
    if len(set(targets)) != len(targets) or len({normalize_strap(p) for p in targets}) != len(targets):
        raise ValueError('Current target identities are duplicated or ambiguous')
    if not in_memory:
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or path.read_bytes() != raw:
            raise ValueError('Current owner/target snapshot changed during validation')
    return sorted(targets), data, hashlib.sha256(raw).hexdigest()


def scope_sha256(targets):
    """Bytewise exact ID order, with newline separators and no trailing newline."""
    return hashlib.sha256('\n'.join(sorted(targets)).encode('utf-8')).hexdigest()


def _scope_guard(targets):
    return ("DO $lee_intake_scope$ DECLARE actual_count bigint; actual_sha text; BEGIN\n"
        " SELECT count(*),pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(\n"
        "  COALESCE(string_agg(parcel_id,E'\\n' ORDER BY parcel_id COLLATE \"C\"),''),'UTF8')),'hex')\n"
        " INTO actual_count,actual_sha FROM god_mode_ops.lee_parcel_qualification_screening\n"
        " WHERE county='Lee County';\n"
        " IF actual_count<>" + str(len(targets)) + " OR actual_sha<>" + sql_literal(scope_sha256(targets)) + " THEN\n"
        "  RAISE EXCEPTION 'Current staging target scope changed'; END IF;\n"
        "END $lee_intake_scope$;\n")


def _prefix(captured, targets):
    # Lock before the first MVCC read in REPEATABLE READ, so scope cannot move
    # between the guard and the INSERT. Each separate chunk checks it again.
    return (_begin() + "SET LOCAL god_mode.intake_writes_enabled='1';\n"
        "LOCK TABLE god_mode_ops.lee_parcel_qualification_screening IN SHARE MODE;\n" +
        _clock_guard(captured) + _scope_guard(targets))


def _receipt(raw_sha, captured, tax_year, count, targets):
    return dict(schema_version=1, project_id=PROJECT, mode=MODE,
        execution_host='codex_app_browser', source_url=SOURCE_URL, portal=SOURCE_URL,
        report_name='Delinquent Real Property', certificate_status='-- Any --',
        deed_status='-- Any --', balance_status='Unpaid', certificate_filter='Any',
        deed_filter='Any', balance_filter='Unpaid', tax_year=tax_year,
        expected_rows=count, visible_count=count, raw_sha256=raw_sha,
        captured_at=captured, checked_at=captured, completed_at=captured,
        observed_official_ui=True, target_count=len(targets), target_sha256=scope_sha256(targets),
        target_scope_sha256=hashlib.sha256(json.dumps(targets,separators=(',', ':')).encode()).hexdigest())


def _intake_record(record):
    evidence = dict(record)
    for flag in FALSE_FLAGS:
        if evidence.get(flag) is not False:
            raise ValueError('Candidate evidence contains an approval claim')
    if evidence.get('active') is not None or evidence.get('released') is not None:
        raise ValueError('Active/released state must remain unknown')
    if (evidence.get('verification_status') != 'REVIEW_REQUIRED' or evidence.get('schema_version') != 1
            or evidence.get('reported_status') not in ('UNPAID', 'UNKNOWN')
            or evidence.get('actual_age_verified') is not False):
        raise ValueError('Only unapproved native tax observations can be staged')
    reported_owner = record.get('reported_owner')
    if reported_owner is not None and (not isinstance(reported_owner, str) or len(reported_owner)>500):
        raise ValueError('Reported owner exceeds intake schema bounds')
    year, strap = record['tax_year'], record['normalized_strap']
    cert = record.get('certificate_number')
    count = record['source_row_count']
    valid_cert = isinstance(cert, str) and bool(re.fullmatch(r'[0-9]{1,290}', cert)) and int(cert)>0
    if count == 1 and valid_cert:
        source_id = f'{year}:{cert}'
        kind = 'OFFICIAL_REPORT_CERTIFICATE_REFERENCE'
    elif count == 0:
        source_id = f'{year}:ABSENT_FROM_SELECTED_REPORT:{strap}'
        kind = 'SYNTHETIC_ABSENT_REPORT_OBSERVATION'
    elif count > 1:
        source_id = f'{year}:AMBIGUOUS_REPORT_ROWS:{strap}:{record["record_sha256"]}'
        kind = 'SYNTHETIC_AMBIGUOUS_REPORT_OBSERVATION'
    else:
        source_id = f'{year}:REPORTED_TAX_ROW:{strap}:{record["record_sha256"]}'
        kind = 'SYNTHETIC_NATIVE_REPORT_ROW_OBSERVATION'
    signal = 'tax_certificate_delinquency' if record['candidate_rules_passed'] else 'tax_unpaid_observation'
    evidence.update(source_record_id=source_id, source_record_id_kind=kind,
        synthetic_observation_key=kind.startswith('SYNTHETIC_'), signal_type=signal,
        ownership_binding='SERVER_REBINDS_CURRENT_APPRAISER_EXACT_NAME_ONLY')
    return evidence


def _value(evidence, receipt):
    return '(' + ','.join((sql_literal(evidence['parcel_id']), "'official_tax_collector'",
        sql_literal(evidence['source_record_id']), sql_literal(SOURCE_URL),
        sql_literal(evidence['source_sha256']), sql_literal(evidence['record_sha256']),
        sql_literal(evidence['source_capture_at'])+'::timestamptz', '1', _json_sql(receipt),
        sql_literal(evidence['signal_type']), sql_literal(evidence.get('reported_owner')), _json_sql(evidence),
        "'REVIEW_REQUIRED'", *('false' for _ in FALSE_FLAGS), 'NULL', 'NULL')) + ')'


def _chunk_sql(prefix, values):
    return (prefix + "INSERT INTO god_mode_ops.lee_distress_candidates\n"
        " (parcel_id,source_name,source_record_id,source_url,source_sha256,record_sha256,source_capture_at,\n"
        " source_capture_version,source_receipt,signal_type,reported_owner,evidence,verification_status,\n"
        + ','.join(FALSE_FLAGS) + ",active,released)\nVALUES\n" + ',\n'.join(values) +
        "\nON CONFLICT DO NOTHING;\nCOMMIT;\n")


def _capture_where(receipt):
    return ("c.source_name='official_tax_collector' AND c.source_sha256=" + sql_literal(receipt['raw_sha256']) +
        " AND c.source_capture_at=" + sql_literal(receipt['captured_at']) + "::timestamptz AND c.source_receipt=" +
        _json_sql(receipt) + " AND s.county='Lee County'")


def _final_sql(prefix, receipt):
    where = _capture_where(receipt)
    flags = ' OR '.join('c.'+flag for flag in FALSE_FLAGS)
    bad = "c.verification_status<>'REVIEW_REQUIRED' OR " + flags + " OR c.active IS NOT NULL OR c.released IS NOT NULL"
    joins = (" FROM god_mode_ops.lee_distress_candidates c JOIN god_mode_ops.lee_parcel_qualification_screening s\n"
             " ON s.parcel_id=c.parcel_id WHERE " + where)
    return (prefix + "DO $lee_intake_complete$ DECLARE actual_rows bigint; actual_targets bigint; bad_rows bigint; BEGIN\n"
        " SELECT count(*),count(DISTINCT c.parcel_id),count(*) FILTER(WHERE " + bad + ")\n"
        " INTO actual_rows,actual_targets,bad_rows" + joins + ";\n"
        " IF actual_rows<>" + str(receipt['target_count']) + " OR actual_targets<>" + str(receipt['target_count']) +
        " OR bad_rows<>0 THEN RAISE EXCEPTION 'Incomplete current-scope review intake or unsupported approval'; END IF;\n"
        "END $lee_intake_complete$;\nCOMMIT;\n"
        "SELECT jsonb_build_object('status','CONFIRMED_REVIEW_ONLY_INTAKE','mode'," + sql_literal(MODE) +
        ",'source_sha256'," + sql_literal(receipt['raw_sha256']) + ",'captured_at'," + sql_literal(receipt['captured_at']) +
        ",'current_targets',count(DISTINCT c.parcel_id),'captured_rows',count(*),\n"
        " 'exact_tax_roll_name_comparisons',count(*) FILTER(WHERE c.owner_comparison='EXACT_TAX_ROLL_NAME_MATCH'),\n"
        " 'unsupported_approvals',count(*) FILTER(WHERE " + bad + "),'source_receipt'," + _json_sql(receipt) + ") AS receipt" +
        joins + ";\n")


def prepare_plan(csv_path, visible_count, tax_year, observed_at, owner_snapshot_json,
                 output_dir, observed_official_ui=False, project_id=PROJECT, now=None):
    if project_id != PROJECT:
        raise ValueError('Only the explicitly pinned staging project is supported')
    if observed_official_ui is not True:
        raise ValueError('Actual official UI filter and count observation must be attested')
    now = timestamp(now or datetime.now(timezone.utc))
    captured = timestamp(observed_at)
    if not 0 <= (now-captured).total_seconds() <= MAX_AGE_SECONDS or captured.date() != now.date():
        raise ValueError('An actual same-UTC-day capture within 60 minutes is required')
    if isinstance(tax_year, bool) or not isinstance(tax_year, int) or not 2000 <= tax_year < now.year-1:
        raise ValueError('An older selected tax year must precede last year')
    if isinstance(visible_count, bool) or not isinstance(visible_count, int) or not 1 <= visible_count <= 100000:
        raise ValueError('Visible physical source count must be 1..100000')
    csv_path, before, modified = _fresh_file(csv_path, now, 'Native CSV', 100, 25_000_000)
    if abs((modified-captured).total_seconds())>5:
        raise ValueError('Capture observation must agree with the actual downloaded file timestamp')
    targets, owner_rows, owner_sha = read_owner_snapshot(owner_snapshot_json, now)
    original_hash = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    parsed = parse_candidates(csv_path, tax_year, visible_count, captured, targets, owner_rows)
    after = csv_path.stat()
    if (parsed['source_manifest']['raw_sha256'] != original_hash
            or hashlib.sha256(csv_path.read_bytes()).hexdigest() != original_hash
            or (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns)):
        raise ValueError('Original CSV changed during plan preparation')
    if sorted(record['parcel_id'] for record in parsed['records']) != targets:
        raise ValueError('Native parser did not cover the exact current target snapshot')
    capture_text = captured.isoformat()
    receipt = _receipt(original_hash, capture_text, tax_year, visible_count, targets)
    prefix = _prefix(capture_text, targets)
    files = {}
    values = []
    for record in parsed['records']:
        value = _value(_intake_record(record), receipt)
        candidate = _chunk_sql(prefix, values+[value])
        if values and (len(values)>=CHUNK_SIZE or len(candidate.encode('utf-8'))>MAX_SQL_BYTES):
            files[f'{len(files)+1:03d}_review_intake.sql'] = _chunk_sql(prefix, values)
            values = []
        if len(_chunk_sql(prefix, [value]).encode('utf-8'))>MAX_SQL_BYTES:
            raise ValueError('A native observation exceeds the bounded SQL chunk size; no evidence was truncated')
        values.append(value)
    if values:
        files[f'{len(files)+1:03d}_review_intake.sql'] = _chunk_sql(prefix, values)
    files['999_validate_intake.sql'] = _final_sql(prefix, receipt)
    if any(len(sql.encode('utf-8'))>MAX_SQL_BYTES for sql in files.values()):
        raise ValueError('SQL plan exceeds its per-file size cap')
    output = Path(output_dir)
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError('Output directory must be new or empty')
    output.mkdir(parents=True,exist_ok=True)
    file_manifest = []
    for name, sql in files.items():
        raw = sql.encode('utf-8')
        (output/name).write_bytes(raw)
        file_manifest.append(dict(name=name,sha256=hashlib.sha256(raw).hexdigest(),bytes=len(raw)))
    manifest = dict(schema_version=1, status='PREPARED_REVIEW_ONLY_PLAN', project_id=PROJECT,
        prepared_at=now.isoformat(), source_receipt=receipt, owner_snapshot_sha256=owner_sha,
        owner_snapshot_integrity_hash_kind='CANONICAL_JSON_SHA256' if isinstance(owner_snapshot_json,dict) else 'SOURCE_FILE_BYTES_SHA256',
        summary=parsed['summary'], files=file_manifest, max_rows_per_chunk=CHUNK_SIZE,
        qualifying_distress=0, active_distress_verified=0, title_or_access_approved=0, outreach_sent=0)
    (output/'plan_manifest.json').write_text(json.dumps(manifest,indent=2,sort_keys=True)+'\n',encoding='utf-8',newline='\n')
    return manifest


def _owner_snapshot_stdin():
    """Read a bounded JSON envelope; the existing dict path validates its scope."""
    stream = getattr(sys.stdin,'buffer',sys.stdin)
    raw = stream.read(MAX_OWNER_SNAPSHOT_BYTES+1)
    raw = raw.encode('utf-8') if isinstance(raw,str) else raw
    if not 2<=len(raw)<=MAX_OWNER_SNAPSHOT_BYTES:
        raise ValueError('Stdin owner/target snapshot is empty or exceeds its size cap')
    def unique(pairs):
        result = {}
        for key,value in pairs:
            if key in result: raise ValueError('Stdin owner snapshot contains a duplicate JSON field')
            result[key] = value
        return result
    data = json.loads(raw.decode('utf-8-sig'),object_pairs_hook=unique)
    if not isinstance(data,dict): raise ValueError('Stdin owner snapshot must be a pinned JSON envelope')
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv',type=Path,required=True)
    parser.add_argument('--visible-count',type=int,required=True)
    parser.add_argument('--tax-year',type=int,required=True)
    parser.add_argument('--observed-at',required=True)
    parser.add_argument('--owner-snapshot-json',type=Path,required=True,
                        help='Fresh snapshot file, or - for a bounded JSON envelope on stdin')
    parser.add_argument('--output-dir',type=Path,required=True)
    parser.add_argument('--project-id',default=PROJECT)
    parser.add_argument('--observed-official-ui',action='store_true')
    args = parser.parse_args(argv)
    owners = _owner_snapshot_stdin() if args.owner_snapshot_json==Path('-') else args.owner_snapshot_json
    result = prepare_plan(args.csv,args.visible_count,args.tax_year,args.observed_at,
        owners,args.output_dir,args.observed_official_ui,args.project_id)
    print(json.dumps(result,sort_keys=True))


if __name__=='__main__':
    main()
