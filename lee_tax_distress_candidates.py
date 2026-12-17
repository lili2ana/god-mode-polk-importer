"""Build held review candidates from an observed older-year native Lee tax CSV.

No output verifies financial distress, an active certificate, release absence,
deed vesting, or signatory authority. April 1 is only the ordinary statutory
earliest candidate baseline: Florida 197.333 permits a later original-notice
deadline, which the CSV does not establish. No event/issuance date is invented.
"""
from __future__ import annotations

import argparse
import calendar
from collections import Counter, defaultdict
import csv
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re

from lee_tax_native import HEADERS, parse_native
from lee_tax_collector_report_worker import normalize_strap

SOURCE_URL = 'https://county-taxes.net/fl-lee/reports/real-estate'
STATUTE_URL = ('https://www.leg.state.fl.us/Statutes/index.cfm?App_mode=Display_Statute&'
               'URL=0100-0199/0197/Sections/0197.333.html')
OWNER_SOURCE_MAX_AGE_DAYS = 45
LEAD_REVIEW_CAPTURE_MAX_AGE = timedelta(hours=26)
VACANT_LAND_USE_CODES = {'00': 'VACANT_RESIDENTIAL', '10': 'VACANT_COMMERCIAL'}
REQUIRED_CURRENT_EVIDENCE = [
    'CURRENT_OFFICIAL_ACCOUNT_AND_PAYMENT_RECONCILIATION',
    'CURRENT_CERTIFICATE_STATUS_AND_ISSUANCE_RECORD',
    'CURRENT_REDEMPTION_RELEASE_AND_DEED_SEARCH',
    'ACTUAL_DELINQUENCY_DATE_OR_ORIGINAL_NOTICE_RECONCILIATION',
    'CURRENT_OWNER_AND_SIGNATORY_AUTHORITY_RECONCILIATION',
]


def _observed(value):
    value = datetime.fromisoformat(value) if isinstance(value,str) else value
    if not isinstance(value,datetime) or value.tzinfo is None:
        raise ValueError('Source observation requires an aware timestamp')
    return value.astimezone(timezone.utc)


def _name_hash(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest() if value else None


def _targets(targets):
    if not isinstance(targets,(list,tuple,set)) or not 1 <= len(targets) <= 100000:
        raise ValueError('Current target scope must contain 1..100000 parcel IDs')
    if not all(isinstance(p,str) and len(p)<=100 for p in targets):
        raise ValueError('Current target parcel identities must be strings')
    result = {normalize_strap(p):p for p in targets}
    if len(result) != len(targets):
        raise ValueError('Current target identities are ambiguous')
    return result


def _appraiser_index(rows):
    if not isinstance(rows,list) or len(rows)>100000:
        raise ValueError('Appraiser proof must be a bounded list of exact parcel rows')
    indexed = defaultdict(list)
    for row in rows:
        if not isinstance(row,dict) or not isinstance(row.get('parcel_id'),str):
            raise ValueError('Appraiser proof lacks an exact parcel ID')
        indexed[normalize_strap(row['parcel_id'])].append(row)
    return indexed


def compare_owner(reported_owner, rows, observed_at):
    """Compare original names exactly; do not normalize spelling or assert vesting."""
    observed_at = _observed(observed_at)
    base = dict(owner_exact_match=False,owner_match_verified=False,
                reported_owner_name_sha256=_name_hash(reported_owner),
                appraiser_owner_name_sha256=None,appraiser_import_batch_id=None,
                appraiser_source_checked_at=None,appraiser_verified_at=None)
    if not rows:
        return dict(base,owner_comparison='APPRAISER_SOURCE_MISSING')
    if len(rows)!=1:
        return dict(base,owner_comparison='APPRAISER_SOURCE_AMBIGUOUS')
    row = rows[0]
    owner = row.get('owner_name')
    base.update(appraiser_owner_name_sha256=_name_hash(owner) if isinstance(owner,str) else None,
                appraiser_import_batch_id=row.get('import_batch_id'))
    if (row.get('verification_status')!='VERIFIED_SOURCE' or not isinstance(owner,str) or not owner
            or row.get('county','Lee County')!='Lee County'):
        return dict(base,owner_comparison='APPRAISER_SOURCE_NOT_VERIFIED')
    try:
        checked, verified = _observed(row.get('source_checked_at')), _observed(row.get('verified_at'))
    except (ValueError,TypeError):
        return dict(base,owner_comparison='APPRAISER_SOURCE_DATE_UNVERIFIED')
    if not (observed_at-timedelta(days=OWNER_SOURCE_MAX_AGE_DAYS) <= checked <= observed_at
            and observed_at-timedelta(days=OWNER_SOURCE_MAX_AGE_DAYS) <= verified <= observed_at):
        return dict(base,owner_comparison='APPRAISER_SOURCE_STALE_OR_FUTURE')
    base.update(appraiser_source_checked_at=checked.isoformat(),appraiser_verified_at=verified.isoformat())
    exact = bool(reported_owner) and reported_owner==owner
    return dict(base,owner_exact_match=exact,
                owner_comparison='EXACT_APPRAISER_NAME' if exact else 'OWNER_NAME_MISMATCH')


def _candidate_baseline(tax_year, observed_at):
    date = observed_at.date()
    baseline = date.replace(year=tax_year+1,month=4,day=1)
    previous_year_cutoff = date.replace(year=date.year-1,
        day=min(date.day,calendar.monthrange(date.year-1,date.month)[1]))
    return dict(statutory_earliest_candidate_date=baseline.isoformat(),
                statutory_candidate_over_12_months=baseline<previous_year_cutoff,
                statutory_candidate_rule='APRIL_1_AFTER_TAX_YEAR_STRICTLY_BEFORE_OBSERVATION_MINUS_12_MONTHS',
                statutory_candidate_rule_source=STATUTE_URL,
                actual_delinquency_date=None,original_notice_mailing_date=None,
                later_notice_exception_checked=False,actual_age_verified=False)


def parse_candidates(path, tax_year, expected_count, observed_at, targets, appraiser_rows):
    """Validate original CSV bytes and return current-target candidates plus holds.

    candidates pass only preliminary report/age/name checks. They still require
    every current evidence item listed below and cannot be auto-promoted.
    """
    observed_at = _observed(observed_at)
    if isinstance(tax_year,bool) or not isinstance(tax_year,int):
        raise ValueError('Selected tax year must be an integer')
    if isinstance(expected_count,bool) or not isinstance(expected_count,int):
        raise ValueError('Visible physical source count must be an integer')
    target_map = _targets(targets)
    appraisers = _appraiser_index(appraiser_rows)
    path = Path(path)
    # The existing mapper enforces all 20 headers, the selected tax year, Unpaid
    # filter, known certificate/deed enums, bounded balances and physical count.
    native, source_sha = parse_native(path,tax_year,expected_count,observed_at.date())
    grouped = defaultdict(list)
    physical = 0
    with path.open(encoding='utf-8-sig',newline='') as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != HEADERS:
            raise ValueError('Native certificate source layout changed')
        for row in reader:
            physical += 1
            if physical>expected_count or None in row or any(v is None for v in row.values()):
                raise ValueError('Native certificate source changed during parsing')
            strap = normalize_strap(row['Account Number'])
            if strap not in target_map:
                continue
            row_hash = hashlib.sha256(json.dumps([row[k] for k in HEADERS],
                ensure_ascii=False,separators=(',',':')).encode('utf-8')).hexdigest()
            grouped[strap].append(dict(source_record_sha256=row_hash,
                certificate_number=row['Cert #'],certificate_status=row['Cert Status'],
                deed_status=row['Deed Status'],balance_status=row['Balance Status'],
                reported_balance=row['Balance Amount'],reported_owner=row['Owner Name'],
                site_address=row['Property Address'],use_code=row['Use Code'],
                source_account_number=row['Account Number']))
    if physical!=expected_count or hashlib.sha256(path.read_bytes()).hexdigest()!=source_sha:
        raise ValueError('Native certificate source bytes changed during parsing')
    baseline = _candidate_baseline(tax_year,observed_at)
    records = []
    for strap, parcel_id in sorted(target_map.items()):
        rows = grouped.get(strap,[])
        n = native.get(strap)
        unique = len(rows)==1
        source = rows[0] if unique else {}
        reasons = []
        if not rows:
            reasons.append('ABSENT_FROM_SELECTED_REPORT')
        elif not unique:
            reasons.append('AMBIGUOUS_MULTIPLE_REPORT_ROWS')
        if unique:
            if source['certificate_status']!='Issued':
                reasons.append('CERTIFICATE_NOT_ISSUED')
            if source['deed_status']!='-- None --':
                reasons.append('DEED_STATUS_REQUIRES_CURRENT_DOCUMENT_REVIEW')
            cert = source['certificate_number']
            if not re.fullmatch(r'[0-9]+',cert) or int(cert)<=0:
                reasons.append('MISSING_OR_INVALID_CERTIFICATE_NUMBER')
            if not n or n['amount_due'] is None or Decimal(n['amount_due'])<=0:
                reasons.append('NO_POSITIVE_UNPAID_BALANCE')
        if not baseline['statutory_candidate_over_12_months']:
            reasons.append('STATUTORY_EARLIEST_BASELINE_NOT_OVER_12_MONTHS')
        owner = compare_owner(source.get('reported_owner'),appraisers.get(strap,[]),observed_at)
        if not unique:
            owner.update(owner_exact_match=False,owner_comparison='AMBIGUOUS_OR_ABSENT_REPORT_OWNER')
        if not owner['owner_exact_match']:
            reasons.append(owner['owner_comparison'])
        fingerprints = [r['source_record_sha256'] for r in rows]
        group_hash = (fingerprints[0] if unique else
            hashlib.sha256(json.dumps(fingerprints,separators=(',',':')).encode()).hexdigest())
        record = dict(schema_version=1,parcel_id=parcel_id,normalized_strap=strap,county='Lee County',
            source_name='official_tax_collector',source_url=SOURCE_URL,checked_at=observed_at.isoformat(),
            source_capture_at=observed_at.isoformat(),
            source_sha256=source_sha,record_sha256=group_hash,tax_year=tax_year,
            source_row_count=len(rows),source_rows=rows,
            source_record_id=(f"{tax_year}:{source['certificate_number']}" if unique else None),
            certificate_number=source.get('certificate_number'),certificate_status=source.get('certificate_status'),
            deed_status=source.get('deed_status'),reported_owner=source.get('reported_owner'),
            site_address=source.get('site_address'),amount_due=n['amount_due'] if unique and n else None,
            reported_status=n['reported_status'] if n else 'UNKNOWN',
            signal_type='tax_certificate_delinquency',candidate_rules_passed=not reasons,
            candidate_status='REVIEW_REQUIRED' if not reasons else 'HELD',hold_reasons=reasons,
            verification_status='REVIEW_REQUIRED',qualifying_distress=False,active_distress_verified=False,
            deed_vesting_verified=False,signatory_authority_verified=False,
            current_account_reconciled=False,current_certificate_status_verified=False,
            release_search_complete=False,released=None,active=None,certificate_issued_at=None,event_date=None,
            required_current_evidence=list(REQUIRED_CURRENT_EVIDENCE),**baseline,**owner)
        records.append(record)
    candidates = [r for r in records if r['candidate_rules_passed']]
    holds = [r for r in records if not r['candidate_rules_passed']]
    return dict(records=records,candidates=candidates,holds=holds,
        source_manifest=dict(mode='GOVHUB_OLDER_TAX_CERTIFICATE_CANDIDATES_V1',source_url=SOURCE_URL,
            tax_year=tax_year,expected_rows=expected_count,source_rows=physical,raw_sha256=source_sha,
            checked_at=observed_at.isoformat(),source_unique_straps=len(native),
            source_duplicate_parcel_groups=sum(bool(r['native_status'].get('needs_bill_component_reconciliation'))
                                               for r in native.values())),
        summary=dict(source_rows=physical,source_unique_straps=len(native),current_targets=len(target_map),
            candidates=len(candidates),held=len(holds),absent_targets=sum(r['source_row_count']==0 for r in records),
            ambiguous_target_groups=sum(r['source_row_count']>1 for r in records),
            owner_exact_name_matches=sum(r['owner_exact_match'] for r in records),
            hold_reasons=dict(Counter(reason for r in holds for reason in r['hold_reasons'])),
            qualifying_distress=0,active_distress_verified=0,current_release_search_complete=0,
            outreach_sent=0))


def build_lead_review(records, observed_at, now):
    """Screen a current report for preliminary 60-day review without altering intake."""
    observed_at = _observed(observed_at)
    now = _observed(now)
    capture_current = now - LEAD_REVIEW_CAPTURE_MAX_AGE <= observed_at <= now
    candidates = []
    if capture_current:
        for record in records:
            if (record['source_row_count'] != 1 or record['reported_status'] != 'UNPAID'
                    or record['amount_due'] is None or Decimal(record['amount_due']) <= 0):
                continue
            use_code = record['source_rows'][0]['use_code'].strip()
            land_use = VACANT_LAND_USE_CODES.get(use_code)
            earliest = date.fromisoformat(record['statutory_earliest_candidate_date'])
            elapsed = (observed_at.date() - earliest).days
            if land_use and elapsed > 60:
                candidates.append(dict(parcel_id=record['parcel_id'], tax_year=record['tax_year'],
                    use_code=use_code, land_use_hint=land_use, reported_unpaid_balance=record['amount_due'],
                    certificate_status=record['certificate_status'],
                    owner_exact_match=record['owner_exact_match'],
                    statutory_earliest_candidate_date=earliest.isoformat(),
                    days_since_statutory_earliest_candidate_date=elapsed,
                    verification_status='REVIEW_REQUIRED', actual_age_verified=False,
                    active_distress_verified=False,
                    required_current_evidence=record['required_current_evidence']))
    candidates.sort(key=lambda row: (not row['owner_exact_match'], row['parcel_id']))
    return dict(source_capture_current=capture_current, source_capture_at=observed_at.isoformat(),
                candidates=candidates)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv',type=Path,required=True)
    parser.add_argument('--tax-year',type=int,required=True)
    parser.add_argument('--visible-count',type=int,required=True)
    parser.add_argument('--observed-at',required=True)
    parser.add_argument('--targets-json',type=Path,required=True)
    parser.add_argument('--appraisers-json',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args(argv)
    from prepare_lee_browser_tax_import import read_targets
    if not args.appraisers_json.is_file() or args.appraisers_json.stat().st_size>25_000_000:
        raise ValueError('Appraiser source snapshot is missing or excessive')
    result = parse_candidates(args.csv,args.tax_year,args.visible_count,args.observed_at,
        read_targets(args.targets_json),json.loads(args.appraisers_json.read_text(encoding='utf-8-sig')))
    result['lead_review'] = build_lead_review(result['records'], args.observed_at, datetime.now(timezone.utc))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8',newline='\n')
    print(json.dumps(dict(result['summary'],source_sha256=result['source_manifest']['raw_sha256'],
        lead_review_count=len(result['lead_review']['candidates']),
        lead_review_capture_current=result['lead_review']['source_capture_current']),sort_keys=True))


if __name__=='__main__':
    main()
