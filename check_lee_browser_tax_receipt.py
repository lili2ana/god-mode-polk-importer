"""Read-only proof that ordinary-browser tax ingestion supplied a fresh snapshot."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

from run_lee_nwi_local_postgis import open_staging_connection, read_database_dsn

PORTAL='https://county-taxes.net/fl-lee/reports/real-estate'
REPORT='Delinquent Real Property'


def validate_receipt(batch, coverage, now=None, max_age_hours=26):
    now=now or datetime.now(timezone.utc)
    if not batch:
        raise ValueError('No verified ordinary-browser source receipt')
    manifest=batch['source_manifest']
    expected={'mode':'GOVHUB_PUBLIC_UI_V1','execution_host':'codex_app_browser',
              'portal':PORTAL,'report_name':REPORT,'balance_filter':'Unpaid',
              'certificate_filter':'Any','deed_filter':'Any'}
    if not isinstance(manifest,dict) or any(manifest.get(k)!=v for k,v in expected.items()):
        raise ValueError('Collector receipt provenance does not match the approved source')
    try:
        captured=datetime.fromisoformat(manifest['completed_at'])
    except (KeyError,TypeError,ValueError) as exc:
        raise ValueError('Collector capture timestamp missing or invalid') from exc
    if captured.tzinfo is None or not now-timedelta(hours=max_age_hours)<=captured<=now:
        raise ValueError('Collector capture is stale or in the future')
    if str(batch['report_generated_date'])!=str(captured.date()):
        raise ValueError('Collector report date differs from its capture date')
    if manifest.get('tax_year')!=now.year-1 or manifest.get('raw_sha256')!=batch['archive_sha256']:
        raise ValueError('Collector year or source checksum does not reconcile')
    if (isinstance(batch['row_count'],bool) or not isinstance(batch['row_count'],int)
        or not 0<=batch['row_count']<=100000 or manifest.get('expected_rows')!=batch['row_count']):
        raise ValueError('Collector visible/export row counts do not reconcile')
    if (coverage['targets']<=0 or coverage['matched']!=coverage['targets'] or coverage['unsafe']!=0
        or coverage['wrong_year']!=0 or coverage['identity_mismatches']!=0):
        raise ValueError('Collector snapshot is incomplete or contains an unauthorized distress claim')
    return dict(execution_status='CONFIRMED_FRESH_BROWSER_INGESTION',
        batch_id=str(batch['batch_id']),captured_at=captured.isoformat(),
        source_sha256=batch['archive_sha256'],source_rows=batch['row_count'],
        targets=coverage['targets'],unpaid=coverage['unpaid'],unknown=coverage['unknown'],
        active_distress_verified=0,outreach_sent=0,crm_exports=0)


def check(conn,now=None):
    conn.set_session(readonly=True)
    try:
        with conn.cursor() as cur:
            cur.execute("""SELECT batch_id,report_generated_date,archive_sha256,row_count,source_manifest
              FROM god_mode_ops.lee_tax_report_import_batches
              WHERE validation_status='VERIFIED_SOURCE'
                AND source_manifest->>'mode'='GOVHUB_PUBLIC_UI_V1'
                AND source_manifest->>'execution_host'='codex_app_browser'
              ORDER BY loaded_at DESC LIMIT 1""")
            row=cur.fetchone()
            if row is None:
                raise ValueError('No verified ordinary-browser tax snapshot')
            batch=dict(zip(('batch_id','report_generated_date','archive_sha256','row_count','source_manifest'),row))
            cur.execute("""SELECT (SELECT count(*) FROM god_mode_ops.lee_parcel_qualification_screening
                                     WHERE county='Lee County'),count(o.parcel_id),
              count(*) FILTER(WHERE o.delinquent_claimed OR o.reported_status NOT IN ('UNPAID','UNKNOWN')),
              count(*) FILTER(WHERE o.reported_status='UNPAID'),
              count(*) FILTER(WHERE o.reported_status='UNKNOWN'),
              (SELECT count(*) FROM god_mode_ops.lee_tax_report_import_observations a
                WHERE a.batch_id=%s AND a.tax_year IS DISTINCT FROM %s),
              (SELECT count(*) FROM god_mode_ops.lee_tax_report_import_observations a
                WHERE a.batch_id=%s AND a.normalized_strap IS DISTINCT FROM
                  regexp_replace(upper(a.parcel_id),'[-.[:space:]]','','g'))
              FROM god_mode_ops.lee_parcel_qualification_screening s
              LEFT JOIN god_mode_ops.lee_tax_report_import_observations o
                ON o.parcel_id=s.parcel_id AND o.batch_id=%s AND o.tax_year=%s
              WHERE s.county='Lee County'""",(batch['batch_id'],batch['source_manifest'].get('tax_year'),
                batch['batch_id'],batch['batch_id'],batch['source_manifest'].get('tax_year')))
            coverage=dict(zip(('targets','matched','unsafe','unpaid','unknown','wrong_year','identity_mismatches'),cur.fetchone()))
        return validate_receipt(batch,coverage,now)
    finally:
        conn.rollback()


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv)
    conn=None
    try:
        conn=open_staging_connection(read_database_dsn())
        result=check(conn)
        code=0
    except Exception as exc:
        result=dict(execution_status='BLOCKED_BROWSER_INGESTION_MISSING_OR_STALE',
                    error_type=type(exc).__name__,outreach_sent=0,crm_exports=0)
        code=1
    finally:
        if conn is not None:conn.close()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,indent=2))
    return code


if __name__=='__main__':
    raise SystemExit(main())
