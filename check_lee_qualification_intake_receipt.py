"""Verify a fresh, complete review-only source capture through pinned staging.

Confirmation applies to evidence intake. It never approves distress or title.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

from lee_tax_collector_report_worker import normalize_strap
from run_lee_nwi_local_postgis import open_staging_connection, read_database_dsn

MODE = 'GOVHUB_OLDER_TAX_CERTIFICATE_CANDIDATES_V1'
PROJECT = 'ltwqgkcblvtscgldxvjw'
FALSE_FLAGS = ('qualifying_distress','active_distress_verified','current_account_reconciled',
               'current_certificate_status_verified','release_search_complete','owner_match_verified')


def timestamp(value):
    value = datetime.fromisoformat(value) if isinstance(value,str) else value
    if not isinstance(value,datetime) or value.tzinfo is None:
        raise ValueError('An aware evidence timestamp is required')
    return value.astimezone(timezone.utc)


def validate_capture(receipt, rows, targets, now=None):
    now = timestamp(now or datetime.now(timezone.utc))
    if not isinstance(receipt,dict) or not isinstance(rows,list) or not rows:
        raise ValueError('A complete source capture is required')
    targets = sorted(targets)
    if not 1<=len(targets)<=100000 or len(set(targets))!=len(targets):
        raise ValueError('Current target scope is invalid')
    capture = timestamp(receipt.get('captured_at'))
    if not now-timedelta(hours=26)<=capture<=now:
        raise ValueError('Older-year source capture is stale or in the future')
    tax_year = receipt.get('tax_year')
    if isinstance(tax_year,bool) or not isinstance(tax_year,int) or not 2000<=tax_year<now.year-1:
        raise ValueError('Selected older tax year is invalid')
    if (receipt.get('mode')!=MODE or receipt.get('project_id')!=PROJECT
        or receipt.get('observed_official_ui') is not True
        or receipt.get('report_name')!='Delinquent Real Property'
        or receipt.get('source_url')!='https://county-taxes.net/fl-lee/reports/real-estate'
        or receipt.get('certificate_status')!='-- Any --'
        or receipt.get('deed_status')!='-- Any --' or receipt.get('balance_status')!='Unpaid'):
        raise ValueError('Official source observation and filter receipt is incomplete')
    source_hash = receipt.get('raw_sha256','')
    if not isinstance(source_hash,str) or not re.fullmatch('[a-f0-9]{64}',source_hash):
        raise ValueError('Original source hash is missing')
    if (type(receipt.get('expected_rows')) is not int or not 1<=receipt['expected_rows']<=100000
        or receipt.get('target_count')!=len(targets)
        or receipt.get('target_scope_sha256')!=hashlib.sha256(
            json.dumps(targets,separators=(',',':')).encode()).hexdigest()):
        raise ValueError('Source count or current scope receipt differs')
    if sorted(row.get('parcel_id','') for row in rows)!=targets:
        raise ValueError('Capture does not cover current targets exactly once')
    owner_matches = preliminary = 0
    for row in rows:
        evidence = row.get('evidence',{})
        if (row.get('source_name')!='official_tax_collector'
            or row.get('source_url')!=receipt['source_url']
            or row.get('source_sha256')!=source_hash or row.get('source_receipt')!=receipt
            or timestamp(row.get('source_capture_at'))!=capture
            or not re.fullmatch('[a-f0-9]{64}',row.get('record_sha256',''))
            or row.get('verification_status')!='REVIEW_REQUIRED'
            or any(row.get(flag) is not False for flag in FALSE_FLAGS)
            or row.get('active') is not None or row.get('released') is not None):
            raise ValueError('Stored intake provenance or approval hold is invalid')
        if (not isinstance(evidence,dict) or evidence.get('tax_year')!=tax_year
            or evidence.get('normalized_strap')!=normalize_strap(row['parcel_id'])
            or evidence.get('source_sha256')!=source_hash
            or evidence.get('record_sha256')!=row['record_sha256']
            or timestamp(evidence.get('checked_at'))!=capture
            or evidence.get('verification_status')!='REVIEW_REQUIRED'
            or any(evidence.get(flag) is not False for flag in FALSE_FLAGS)
            or evidence.get('actual_age_verified') is not False
            or evidence.get('reported_status') not in ('UNPAID','UNKNOWN')):
            raise ValueError('Stored candidate evidence conflicts with source receipt')
        owner_matches += row.get('owner_binding_current') is True
        preliminary += evidence.get('candidate_rules_passed') is True and row.get('owner_binding_current') is True
    return dict(status='CONFIRMED_FRESH_REVIEW_INTAKE',checked_at=now.isoformat(),
                project_id=PROJECT,tax_year=tax_year,captured_at=capture.isoformat(),
                source_sha256=source_hash,source_rows=receipt['expected_rows'],
                current_targets=len(targets),captured_targets=len(rows),
                current_exact_tax_roll_name_comparisons=owner_matches,
                preliminary_review_candidates=preliminary,qualifying_distress=0,
                title_or_access_approved=0,outreach_sent=0)


def collect(conn):
    conn.set_session(readonly=True)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT parcel_id FROM god_mode_ops.lee_parcel_qualification_screening WHERE county='Lee County' ORDER BY parcel_id")
            targets=[row[0] for row in cur.fetchall()]
            cur.execute("""SELECT source_capture_at,source_receipt FROM god_mode_ops.lee_distress_candidates
                WHERE source_name='official_tax_collector' AND source_receipt->>'mode'=%s
                ORDER BY source_capture_at DESC LIMIT 1""",(MODE,))
            latest=cur.fetchone()
            if latest is None:raise ValueError('No older-year intake capture has been committed')
            cur.execute("""SELECT to_jsonb(c)||jsonb_build_object('owner_binding_current',
                COALESCE(q.owner_binding_current,false))
                FROM god_mode_ops.lee_distress_candidates c
                LEFT JOIN god_mode_ops.v_lee_qualification_review_queue q USING(candidate_id)
                WHERE c.source_name='official_tax_collector' AND c.source_capture_at=%s
                AND c.source_receipt->>'mode'=%s""",(latest[0],MODE))
            rows=[row[0] for row in cur.fetchall()]
        return validate_capture(latest[1],rows,targets)
    finally:
        conn.rollback()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    conn=open_staging_connection(read_database_dsn())
    try:result=collect(conn)
    finally:conn.close()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(result,sort_keys=True))


if __name__=='__main__':main()
