"""Prepare a private staging SQL plan from a freshly observed official UI CSV.

This tool never connects to a database, sends a message, or enables outreach.
Execute its numbered files only against Supabase project ltwqgkcblvtscgldxvjw.
The local --observed-official-ui flag records the caller's actual UI observation;
neither a filename nor this tool establishes that observation by itself.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from lee_tax_native import parse_native, target_snapshot
from lee_tax_collector_report_worker import normalize_strap

PROJECT = 'ltwqgkcblvtscgldxvjw'
MODE = 'GOVHUB_PUBLIC_UI_V1'
SOURCE_URL = 'https://county-taxes.net/fl-lee/reports'
CHUNK_SIZE = 500
MAX_AGE_SECONDS = 60 * 60


def sql_literal(value):
    """Use explicit escape-string syntax, independent of session string settings."""
    if value is None:
        return 'NULL'
    if not isinstance(value,str) or '\x00' in value:
        raise ValueError('SQL text must be a NUL-free string')
    return "E'" + value.replace('\\','\\\\').replace("'","''") + "'"


def _json_sql(value):
    return sql_literal(json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True)) + '::jsonb'


def read_targets(path):
    path = Path(path)
    if not path.is_file() or not 2 <= path.stat().st_size <= 10_000_000:
        raise ValueError('Current staging targets JSON is missing or excessive')
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if isinstance(data,dict):
        if data.get('project_id',PROJECT) != PROJECT or data.get('county','Lee County') != 'Lee County':
            raise ValueError('Target snapshot identifies another project or county')
        if 'targets' not in data:
            raise ValueError('Targets envelope must contain targets')
        data = data['targets']
    if not isinstance(data,list) or not 1 <= len(data) <= 100000:
        raise ValueError('Current staging target count must be 1..100000')
    if all(isinstance(row,dict) and set(row)=={'parcel_id'} for row in data):
        data = [row['parcel_id'] for row in data]
    if not all(isinstance(row,str) and len(row) <= 100 and '\x00' not in row for row in data):
        raise ValueError('Targets must contain only parcel ID strings or parcel_id-only rows')
    normalized = [normalize_strap(row) for row in data]
    if len(set(data)) != len(data) or len(set(normalized)) != len(data):
        raise ValueError('Target snapshot contains duplicate or ambiguous parcel identities')
    return sorted(data)


def _begin():
    return ("-- Execute exclusively through the pinned staging project " + PROJECT + ".\n"
            "-- A database name alone does not independently identify a Supabase project.\n"
            "BEGIN ISOLATION LEVEL REPEATABLE READ;\n"
            "SET LOCAL statement_timeout='60s';\n"
            "SET LOCAL lock_timeout='10s';\n"
            "SET LOCAL standard_conforming_strings=on;\n"
            "SET LOCAL god_mode.staging_project='" + PROJECT + "';\n"
            "SET LOCAL god_mode.writes_enabled='0';\n")


def _clock_guard(captured):
    capture = sql_literal(captured) + '::timestamptz'
    return ("DO $lee_tax_clock$ BEGIN\n"
            " IF current_database()<>'postgres' THEN RAISE EXCEPTION 'Unexpected staging database'; END IF;\n"
            " IF current_setting('god_mode.staging_project',true)<>'" + PROJECT + "' THEN\n"
            "  RAISE EXCEPTION 'Pinned staging project setting required'; END IF;\n"
            " IF clock_timestamp()-" + capture + ">interval '60 minutes'\n"
            "  OR " + capture + "-clock_timestamp()>interval '5 seconds'\n"
            "  OR (" + capture + " AT TIME ZONE 'UTC')::date<>(clock_timestamp() AT TIME ZONE 'UTC')::date THEN\n"
            "  RAISE EXCEPTION 'Fresh same-UTC-day observed source required'; END IF;\n"
            "END $lee_tax_clock$;\n")


def _batch_condition(raw_sha, capture_id):
    return ("b.archive_sha256=" + sql_literal(raw_sha) + " AND b.validation_status='PENDING_PROVENANCE_REVIEW'"
            " AND b.source_manifest->>'mode'=" + sql_literal(MODE) +
            " AND b.source_manifest->>'capture_id'=" + sql_literal(capture_id))


def _lock_capture(raw_sha,capture_id):
    return ("DO $lee_tax_capture$ BEGIN\n"
            " PERFORM 1 FROM god_mode_ops.lee_tax_report_import_batches b WHERE " +
            _batch_condition(raw_sha,capture_id) + " FOR UPDATE;\n"
            " IF NOT FOUND THEN RAISE EXCEPTION 'Pending native capture is missing or superseded'; END IF;\n"
            "END $lee_tax_capture$;\n")


def _source_manifest(raw_sha, captured, prepared, count, records, targets, capture_id):
    target_digest = hashlib.sha256(json.dumps(targets,separators=(',',':')).encode()).hexdigest()
    return dict(mode=MODE,execution_host='codex_app_browser',capture_id=capture_id,
                source_url=SOURCE_URL,selected_report='Delinquent Real Property',
                portal=SOURCE_URL+'/real-estate',report_name='Delinquent Real Property',
                balance_filter='Unpaid',certificate_filter='Any',deed_filter='Any',
                balance_status='Unpaid',source_count=count,visible_count=count,expected_rows=count,
                raw_sha256=raw_sha,captured_at=captured,completed_at=captured,prepared_at=prepared,
                observed_official_ui=True,source_unique_straps=len(records),
                source_duplicate_groups=sum(bool(r['native_status'].get('needs_bill_component_reconciliation'))
                                            for r in records.values()),
                target_count=len(targets),target_scope_sha256=target_digest,
                active_distress_verified=False,payment_verified=False)


def prepare_plan(csv_path, visible_count, tax_year, targets_json, output_dir,
                 observed_official_ui=False, now=None):
    if observed_official_ui is not True:
        raise ValueError('Actual official public UI observation must be explicitly attested')
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError('An aware UTC observation clock is required')
    now = now.astimezone(timezone.utc)
    if (isinstance(visible_count,bool) or not isinstance(visible_count,int)
            or not 1 <= visible_count <= 100000):
        raise ValueError('Visible physical source row count must be 1..100000')
    if isinstance(tax_year,bool) or not isinstance(tax_year,int) or not 2000 <= tax_year < now.year:
        raise ValueError('Selected tax year must precede the actual UTC year')
    csv_path = Path(csv_path).resolve(strict=True)
    before = csv_path.stat()
    if not csv_path.is_file() or not 100 <= before.st_size <= 25_000_000:
        raise ValueError('Native CSV is missing or exceeds its size cap')
    modified = datetime.fromtimestamp(before.st_mtime,timezone.utc)
    age = (now-modified).total_seconds()
    if not -5 <= age <= MAX_AGE_SECONDS or modified.date() != now.date():
        raise ValueError('CSV must be downloaded today in UTC and no more than 60 minutes ago')
    before_hash = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    targets = read_targets(targets_json)
    records, raw_sha = parse_native(csv_path,tax_year,visible_count,now.date())
    after = csv_path.stat()
    if raw_sha != before_hash or (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):
        raise ValueError('CSV changed during source validation')
    snapshot = target_snapshot(records,targets,tax_year)
    if len(snapshot) != len(targets) or any(r['delinquent_claimed'] or
            r['reported_status'] not in ('UNPAID','UNKNOWN') or
            r['native_status'].get('active_distress_verified') is not False for r in snapshot):
        raise ValueError('Native target mapping contains an unsupported active-distress claim')
    captured, prepared = modified.isoformat(), now.isoformat()
    capture_id = str(uuid4())
    manifest = _source_manifest(raw_sha,captured,prepared,visible_count,records,targets,capture_id)
    manifest['tax_year'] = tax_year
    prefix = _begin()+_clock_guard(captured)
    pending = (prefix + "INSERT INTO god_mode_ops.lee_tax_report_import_batches AS existing\n"
        " (source_url,report_generated_date,archive_sha256,row_count,validation_status,source_manifest)\n"
        "VALUES (" + sql_literal(SOURCE_URL) + ',' + sql_literal(modified.date().isoformat()) + '::date,' +
        sql_literal(raw_sha) + ',' + str(visible_count) + ",'PENDING_PROVENANCE_REVIEW'," + _json_sql(manifest) + ")\n"
        "ON CONFLICT(archive_sha256) DO UPDATE SET\n"
        " report_generated_date=EXCLUDED.report_generated_date,row_count=EXCLUDED.row_count,\n"
        " validation_status='PENDING_PROVENANCE_REVIEW',source_manifest=EXCLUDED.source_manifest,loaded_at=now()\n"
        "WHERE existing.source_manifest->>'mode'=" + sql_literal(MODE) + ';\n' +
        _lock_capture(raw_sha,capture_id) + 'COMMIT;\n')
    files = {'000_pending_batch.sql':pending}
    for index, start in enumerate(range(0,len(snapshot),CHUNK_SIZE),start=1):
        values = []
        for r in snapshot[start:start+CHUNK_SIZE]:
            values.append('(' + ','.join((sql_literal(r['parcel_id']),sql_literal(r['normalized_strap']),
                str(tax_year),sql_literal(r['reported_status']),sql_literal(r['amount_due'])+'::numeric',
                'false',_json_sql(r['native_status']))) + ')')
        files[f'{index:03d}_observations.sql'] = (prefix + _lock_capture(raw_sha,capture_id) +
            "INSERT INTO god_mode_ops.lee_tax_report_import_observations\n"
            " (batch_id,parcel_id,normalized_strap,tax_year,reported_status,amount_due,delinquent_claimed,native_status)\n"
            "SELECT b.batch_id,v.parcel_id,v.normalized_strap,v.tax_year,v.reported_status,v.amount_due,false,v.native_status\n"
            "FROM (VALUES\n" + ',\n'.join(values) +
            ") v(parcel_id,normalized_strap,tax_year,reported_status,amount_due,delinquent_claimed,native_status)\n"
            "CROSS JOIN god_mode_ops.lee_tax_report_import_batches b WHERE " + _batch_condition(raw_sha,capture_id) + '\n'
            "ON CONFLICT(batch_id,parcel_id,tax_year) DO UPDATE SET\n"
            " normalized_strap=EXCLUDED.normalized_strap,reported_status=EXCLUDED.reported_status,\n"
            " amount_due=EXCLUDED.amount_due,delinquent_claimed=false,native_status=EXCLUDED.native_status,\n"
            " review_status='REVIEW_REQUIRED',imported_at=now();\nCOMMIT;\n")
    target_array = 'ARRAY[' + ','.join(sql_literal(t) for t in targets) + ']::text[]'
    target_count = str(len(targets))
    final = (prefix + _lock_capture(raw_sha,capture_id) +
        "LOCK TABLE god_mode_ops.lee_parcel_qualification_screening IN SHARE MODE;\n"
        "LOCK TABLE god_mode_ops.lee_tax_report_import_observations IN SHARE MODE;\n"
        "DO $lee_tax_complete$ DECLARE batch uuid; BEGIN\n"
        " SELECT b.batch_id INTO STRICT batch FROM god_mode_ops.lee_tax_report_import_batches b WHERE " +
        _batch_condition(raw_sha,capture_id) + ';\n'
        " IF (SELECT count(*) FROM god_mode_ops.lee_parcel_qualification_screening WHERE county='Lee County')<>" + target_count +
        " OR (SELECT count(*) FROM god_mode_ops.lee_parcel_qualification_screening WHERE county='Lee County' AND parcel_id=ANY(" +
        target_array + '))<>' + target_count + " THEN RAISE EXCEPTION 'Current staging target scope changed'; END IF;\n"
        " IF (SELECT count(*) FROM god_mode_ops.lee_tax_report_import_observations WHERE batch_id=batch AND tax_year=" + str(tax_year) + " AND parcel_id=ANY(" + target_array + "))<>" + target_count +
        " OR EXISTS(SELECT 1 FROM god_mode_ops.lee_tax_report_import_observations o WHERE o.batch_id=batch AND o.tax_year=" + str(tax_year) + " AND o.parcel_id=ANY(" + target_array + ") AND (\n"
        "  o.normalized_strap<>regexp_replace(upper(o.parcel_id),'[-.[:space:]]','','g')\n"
        "  OR o.reported_status NOT IN ('UNPAID','UNKNOWN') OR o.delinquent_claimed\n"
        "  OR o.native_status->>'active_distress_verified' IS DISTINCT FROM 'false'\n"
        "  OR (o.reported_status='UNPAID' AND (o.amount_due IS NULL OR o.amount_due<0))\n"
        "  OR (o.reported_status='UNKNOWN' AND o.amount_due IS NOT NULL)\n"
        "  OR ((o.native_status->>'present_in_report'='false' OR o.native_status->>'needs_bill_component_reconciliation'='true')\n"
        "      AND o.reported_status<>'UNKNOWN'))) THEN\n"
        "  RAISE EXCEPTION 'Incomplete target observations or unsupported native distress claim'; END IF;\n"
        " UPDATE god_mode_ops.lee_tax_report_import_batches SET validation_status='VERIFIED_SOURCE',loaded_at=now()\n"
        " WHERE batch_id=batch;\nEND $lee_tax_complete$;\n"
        "SELECT god_mode_ops.refresh_lee_master_screening();\n"
        "SET LOCAL god_mode.writes_enabled='1';\n"
        "SELECT god_mode_ops.bridge_lee_master_to_held_leads(1000);\n"
        "COMMIT;\n"
        "SELECT jsonb_build_object('source_sha256'," + sql_literal(raw_sha) +
        ",'capture_id',max(b.source_manifest->>'capture_id'),'validation_status',max(b.validation_status),'source_rows'," + str(visible_count) +
        ",'target_observations',count(*),'unpaid',count(*) FILTER(WHERE o.reported_status='UNPAID'),\n"
        " 'unknown',count(*) FILTER(WHERE o.reported_status='UNKNOWN'),\n"
        " 'active_distress_claims',count(*) FILTER(WHERE o.delinquent_claimed),'outreach_sent',0,'crm_exports',0,\n"
        " 'screening',(SELECT jsonb_agg(x) FROM (SELECT evidence_screening_status,count(*) AS parcels\n"
        " FROM god_mode_ops.lee_master_screening GROUP BY 1 ORDER BY 1) x)) AS aggregate_outcome\n"
        "FROM god_mode_ops.lee_tax_report_import_observations o JOIN god_mode_ops.lee_tax_report_import_batches b USING(batch_id)\n"
        "WHERE b.archive_sha256=" + sql_literal(raw_sha) + " AND b.source_manifest->>'capture_id'=" +
        sql_literal(capture_id) + " AND b.validation_status='VERIFIED_SOURCE' AND o.tax_year=" + str(tax_year) +
        " AND EXISTS(SELECT 1 FROM god_mode_ops.lee_parcel_qualification_screening s WHERE s.parcel_id=o.parcel_id AND s.county='Lee County');\n")
    files['999_verify_refresh.sql'] = final
    result = dict(manifest,
        target_observations=len(snapshot),matched_unpaid=sum(r['reported_status']=='UNPAID' for r in snapshot),
        absent_unknown=sum(r['native_status'].get('present_in_report') is False for r in snapshot),
        ambiguous_target_groups=sum(bool(r['native_status'].get('needs_bill_component_reconciliation')) for r in snapshot),
        unknown_targets=sum(r['reported_status']=='UNKNOWN' for r in snapshot),active_distress_claims=0,
        project_id=PROJECT,prepared_only=True,remote_calls=0,outreach_sent=0,crm_exports=0,
        sql_files=[dict(name=name,sha256=hashlib.sha256(body.encode('utf-8')).hexdigest()) for name,body in sorted(files.items())])
    output_dir = Path(output_dir)
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError('Use an empty output directory to avoid mixing import captures')
    output_dir.mkdir(parents=True,exist_ok=True)
    for name, body in files.items():
        (output_dir/name).write_text(body,encoding='utf-8',newline='\n')
    (output_dir/'plan-manifest.json').write_text(json.dumps(result,indent=2,sort_keys=True)+'\n',encoding='utf-8',newline='\n')
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv',type=Path,required=True)
    parser.add_argument('--visible-count',type=int,required=True)
    parser.add_argument('--tax-year',type=int,required=True)
    parser.add_argument('--targets-json',type=Path,required=True)
    parser.add_argument('--output-dir',type=Path,required=True)
    parser.add_argument('--observed-official-ui',action='store_true')
    args = parser.parse_args(argv)
    print(json.dumps(prepare_plan(args.csv,args.visible_count,args.tax_year,args.targets_json,args.output_dir,
                                  args.observed_official_ui),indent=2,sort_keys=True))


if __name__=='__main__':
    main()
