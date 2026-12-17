"""Refresh documented official source evidence in pinned staging. No outreach."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import requests

from lee_appraiser_native import MONTHLY_URL, download_source, download_latest_final_roll, reconcile_sources
from lee_tax_native import parse_native, target_snapshot
from run_lee_nwi_local_postgis import open_staging_connection, read_database_dsn


def read_targets(conn):
    with conn.cursor() as cur:
        cur.execute("SELECT parcel_id FROM god_mode_ops.lee_parcel_qualification_screening WHERE county='Lee County' ORDER BY parcel_id")
        targets = [r[0] for r in cur.fetchall()]
    conn.rollback()
    if not 1 <= len(targets) <= 100000:
        raise ValueError('Unexpected staging target count')
    return targets


def store_tax(conn, records, manifest, targets):
    from psycopg2.extras import execute_values, Json
    snapshot = target_snapshot(records,targets,manifest['tax_year'])
    observed = datetime.fromisoformat(manifest['completed_at']).date()
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO god_mode_ops.lee_tax_report_import_batches
          (source_url,report_generated_date,archive_sha256,row_count,validation_status,source_manifest)
          VALUES ('https://county-taxes.net/fl-lee/reports',%s,%s,%s,'VERIFIED_SOURCE',%s)
          ON CONFLICT(archive_sha256) DO UPDATE SET source_manifest=EXCLUDED.source_manifest,
            report_generated_date=EXCLUDED.report_generated_date,validation_status='VERIFIED_SOURCE',loaded_at=now()
          WHERE god_mode_ops.lee_tax_report_import_batches.source_manifest->>'mode'='GOVHUB_PUBLIC_UI_V1'
          RETURNING batch_id""",(observed,manifest['raw_sha256'],manifest['expected_rows'],Json(manifest)))
        batch_row=cur.fetchone()
        if batch_row is None:
            raise ValueError('Existing tax batch is under separate review ownership')
        batch=batch_row[0]
        values=[(batch,r['parcel_id'],r['normalized_strap'],r['tax_year'],r['reported_status'],
                 r['amount_due'],Json(r['native_status'])) for r in snapshot]
        execute_values(cur,"""INSERT INTO god_mode_ops.lee_tax_report_import_observations
          (batch_id,parcel_id,normalized_strap,tax_year,reported_status,amount_due,delinquent_claimed,native_status)
          VALUES %s ON CONFLICT(batch_id,parcel_id,tax_year) DO UPDATE SET
          reported_status=EXCLUDED.reported_status,amount_due=EXCLUDED.amount_due,
          delinquent_claimed=false,native_status=EXCLUDED.native_status,imported_at=now()""",
          values,template='(%s::uuid,%s,%s,%s,%s,%s::numeric,false,%s::jsonb)')
    conn.commit()
    return dict(target_observations=len(snapshot),matched_unpaid=sum(r['reported_status']=='UNPAID' for r in snapshot),
                absent_unknown=sum(r['native_status'].get('present_in_report') is False for r in snapshot),
                ambiguous_bill_groups=sum(bool(r['native_status'].get('needs_bill_component_reconciliation')) for r in snapshot),
                active_distress_verified=0)


def store_appraiser(conn, records, manifest, targets):
    from psycopg2.extras import execute_values, Json
    consistent=[r for r in records if r['appraiser_source_reconciled']]
    manifest=dict(manifest,mode='LEE_APPRAISER_NATIVE_DUAL_ROLL_V1',deed_vesting_verified=False,
                  signatory_authority_verified=False)
    report_date=manifest['monthly']['source_export_date']
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO god_mode_ops.lee_appraiser_import_batches
          (source_url,archive_sha256,report_date,valuation_year,row_count,validation_status,source_manifest)
          VALUES (%s,%s,%s,%s,%s,'VERIFIED_SOURCE',%s)
          ON CONFLICT(archive_sha256) DO UPDATE SET source_manifest=EXCLUDED.source_manifest,
            validation_status='VERIFIED_SOURCE'
          WHERE god_mode_ops.lee_appraiser_import_batches.source_manifest->>'mode'='LEE_APPRAISER_NATIVE_DUAL_ROLL_V1'
          RETURNING batch_id""",
          (MONTHLY_URL,manifest['monthly']['archive_sha256'],report_date,
           manifest['annual']['valuation_year'],manifest['monthly']['source_rows'],Json(manifest)))
        batch_row=cur.fetchone()
        if batch_row is None:
            raise ValueError('Existing appraiser batch is under separate review ownership')
        batch=batch_row[0]
        # Revoke only rows owned by this native process when a match disappears.
        cur.execute("""UPDATE god_mode_ops.lee_verified_owner_valuation o
          SET verification_status='REJECTED_SOURCE',verified_at=NULL
          FROM god_mode_ops.lee_appraiser_import_batches b
          WHERE b.batch_id=o.import_batch_id
            AND b.source_manifest->>'mode'='LEE_APPRAISER_NATIVE_DUAL_ROLL_V1'
            AND o.parcel_id=ANY(%s)""",(targets,))
        values=[(r['normalized_strap'],r['owner_name'],r['site_address'],r['just_value'],
                 r['valuation_year'],MONTHLY_URL,report_date,batch) for r in consistent]
        if values:
            execute_values(cur,"""INSERT INTO god_mode_ops.lee_verified_owner_valuation
              (parcel_id,owner_name,current_site_address,appraiser_just_value_usd,valuation_year,
               source_authority,source_url,source_checked_at,verification_status,verified_at,import_batch_id)
              SELECT s.parcel_id,v.owner_name,v.site_address,v.just_value,v.valuation_year,
                'LEE_PROPERTY_APPRAISER',v.source_url,v.checked_at,'VERIFIED_SOURCE',now(),v.batch_id
              FROM (VALUES %s) v(strap,owner_name,site_address,just_value,valuation_year,source_url,checked_at,batch_id)
              JOIN god_mode_ops.lee_parcel_qualification_screening s
                ON regexp_replace(upper(s.parcel_id),'[-.[:space:]]','','g')=v.strap AND s.county='Lee County'
              ON CONFLICT(parcel_id) DO UPDATE SET owner_name=EXCLUDED.owner_name,
                current_site_address=EXCLUDED.current_site_address,appraiser_just_value_usd=EXCLUDED.appraiser_just_value_usd,
                valuation_year=EXCLUDED.valuation_year,source_url=EXCLUDED.source_url,
                source_checked_at=EXCLUDED.source_checked_at,verification_status='VERIFIED_SOURCE',
                verified_at=now(),import_batch_id=EXCLUDED.import_batch_id
              WHERE EXISTS(SELECT 1 FROM god_mode_ops.lee_appraiser_import_batches old
                WHERE old.batch_id=god_mode_ops.lee_verified_owner_valuation.import_batch_id
                AND old.source_manifest->>'mode'='LEE_APPRAISER_NATIVE_DUAL_ROLL_V1')""",values,
              template='(%s,%s,%s,%s::numeric,%s::integer,%s,%s::timestamptz,%s::uuid)')
        cur.execute("SELECT count(*) FROM god_mode_ops.lee_verified_owner_valuation WHERE import_batch_id=%s AND verification_status='VERIFIED_SOURCE'",(batch,))
        verified=cur.fetchone()[0]
    conn.commit()
    return dict(reconciled_targets=len(consistent),stored_verified=verified,review_required=len(targets)-len(consistent),
                deed_vesting_verified=0,signatory_authority_verified=0)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',choices=['tax','appraiser'],required=True)
    parser.add_argument('--download-dir',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--write',action='store_true')
    args=parser.parse_args(argv)
    now=datetime.now(timezone.utc)
    conn=None
    try:
        conn=open_staging_connection(read_database_dsn())
        if not args.write:
            conn.set_session(readonly=True)
        targets=read_targets(conn)
        if args.source=='tax':
            from export_lee_tax_public_ui import export_report
            path=args.download_dir/'lee-tax-native.csv'
            manifest=export_report(path,now.year-1)
            records,digest=parse_native(path,manifest['tax_year'],manifest['expected_rows'],now.date())
            manifest['raw_sha256']=digest
            result=store_tax(conn,records,manifest,targets) if args.write else dict(dry_run=True,native_rows=len(records))
        else:
            monthly=args.download_dir/'monthly.zip'; annual=args.download_dir/'annual.zip'
            with requests.Session() as session:
                monthly_http=download_source(session,MONTHLY_URL,monthly)
                annual_http=download_latest_final_roll(session,annual)
            records,manifest=reconcile_sources(monthly,annual,set(targets),annual_http['valuation_year'])
            if manifest['monthly']['archive_sha256']!=monthly_http['archive_sha256'] or manifest['annual']['archive_sha256']!=annual_http['archive_sha256']:
                raise ValueError('Official appraiser files changed after download')
            manifest['monthly']['http']=monthly_http; manifest['annual']['http']=annual_http
            result=store_appraiser(conn,records,manifest,targets) if args.write else dict(dry_run=True,reconciled=manifest['reconciled'])
        report=dict(source=args.source,execution_status='EXECUTED' if args.write else 'DRY_RUN',
                    checked_at=now.isoformat(),result=result,manifest=manifest,
                    outreach_sent=0,crm_exports=0)
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(report,indent=2))
    except Exception as exc:
        if conn is not None:
            conn.rollback()
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(dict(source=args.source,execution_status='BLOCKED',
            checked_at=now.isoformat(),error_type=type(exc).__name__,outreach_sent=0,crm_exports=0),
            indent=2)+'\n',encoding='utf-8')
        raise
    finally:
        if conn is not None:
            conn.close()
    return 0


if __name__=='__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Database URLs, session tokens and source rows must never enter CI logs.
        print('Official source execution blocked: '+type(exc).__name__,file=sys.stderr)
        raise SystemExit(1)
