"""Export Lee vacant-land review CSVs from local snapshots without a database.

Input county JSON is the list of ArcGIS feature attributes for the cohort.
An optional GovHub Delinquent Real Property CSV uses its visible 2025 Unpaid
report count and capture date. An optional local Clerk lookup queue supplies
estate-document hints. Output flags are preliminary review signals.

crm_import.csv uses crm_external_id as its text upsert key. Import STRAP,
parcel_id, and DORCODE as text. CRM_READY requires supported vacancy, positive
GIS frontage, and a unique GovHub row showing Issued and positive unpaid tax
past the 60-day review threshold. Every row carries outreach_allowed=false.
A blank probate flag means no estate hint was available for that parcel.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date
from decimal import Decimal
import json
import math
from pathlib import Path

from lee_appraiser_native import read_annual
from lee_clerk_lookup_queue import ESTATE_DOCUMENT_TYPES, MODE as CLERK_QUEUE_MODE
from lee_tax_collector_report_worker import normalize_strap
from lee_tax_native import parse_native

ROLL_YEAR = 2026
TAX_YEAR = 2025
EARLIEST_DELINQUENCY = date(TAX_YEAR + 1, 4, 1)
VACANT_LANES = {
    '00': ('vacant_residential', 'VACANT RESIDENTIAL'),
    '10': ('vacant_commercial', 'COMMERCIAL, VACANT'),
}
CONFLICTS = 'classification_review'
TAX_AGE_FIELD = 'tax_2025_unpaid_over_60_earliest_date_review'
TAX_FIELDS = (
    'tax_2025_source_match', 'tax_2025_report_captured_on', 'tax_2025_report_status',
    'tax_2025_reported_balance', 'tax_2025_reported_certificate',
    'tax_2025_reported_deed_status', TAX_AGE_FIELD,
)
CSV_FIELDS = (
    'rank', 'strap', 'review_status', 'classification_issue', 'county_dor_code',
    'county_land_use', 'roll_dor_code', 'roll_building_count', 'county_building_value',
    'gis_frontage_ft', 'gis_acres', *TAX_FIELDS,
)
CRM_FIELDS = (
    'rank', 'crm_external_id', 'STRAP', 'parcel_id', 'crm_bucket', 'DORCODE', 'vacancy_flag',
    'gis_frontage_ft', *TAX_FIELDS, 'probate_will_flag', 'review_status',
    'review_required_reason', 'outreach_allowed',
)


def review_rows(county, annual, tax, captured_on):
    lanes = {name: [] for name, _ in VACANT_LANES.values()}
    lanes[CONFLICTS] = []
    for strap, parcel in county.items():
        code = parcel['DORCODE']
        if code not in VACANT_LANES:
            continue
        lane, description = VACANT_LANES[code]
        roll = annual[strap]
        issue = ''
        if parcel['LANDUSEDES'] != description:
            issue = 'COUNTY_USE_DESCRIPTION_CONFLICT'
        elif roll['dor_code'] not in (code, code.zfill(3)):
            issue = 'ROLL_DOR_CODE_CONFLICT'
        elif (roll['building_count'] != '0' or parcel['BUILDING'] != 0
              or any(parcel[field] not in (None, 0) for field in ('BLDGCOUNT', 'NBLDGCOUNT'))):
            issue = 'BUILDING_EVIDENCE_REVIEW'

        reported = tax.get(strap, {})
        native = reported.get('native_status', {})
        amount = reported.get('amount_due')
        if captured_on is None:
            source_match = 'REPORT_UNAVAILABLE'
        elif not reported:
            source_match = 'ABSENT_FROM_REPORT'
        elif native.get('needs_bill_component_reconciliation'):
            source_match = 'MULTIPLE_REPORT_ROWS'
        else:
            source_match = 'MATCHED_REPORT_ROW'

        over_60 = None
        if amount is not None:
            over_60 = Decimal(amount) > 0 and (captured_on - EARLIEST_DELINQUENCY).days > 60
        lanes[CONFLICTS if issue else lane].append({
            'strap': strap, 'review_status': 'REVIEW_REQUIRED', 'classification_issue': issue,
            'county_dor_code': code, 'county_land_use': parcel['LANDUSEDES'],
            'roll_dor_code': roll['dor_code'], 'roll_building_count': roll['building_count'],
            'county_building_value': parcel['BUILDING'], 'gis_frontage_ft': parcel['FRONTAGE'],
            'gis_acres': parcel['GISACRES'], 'tax_2025_source_match': source_match,
            'tax_2025_report_captured_on': captured_on, 'tax_2025_report_status': reported.get('reported_status'),
            'tax_2025_reported_balance': amount, 'tax_2025_reported_certificate': native.get('certificate_status'),
            'tax_2025_reported_deed_status': native.get('deed_status'),
            TAX_AGE_FIELD: over_60,
        })
    return lanes


def priority(row):
    return (
        row['tax_2025_reported_certificate'] != 'Issued',
        row[TAX_AGE_FIELD] is not True,
        not ((row['gis_frontage_ft'] or 0) > 0),
        row['strap'],
    )


def read_estate_hints(path, today):
    if path is None:
        return set()
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if (not isinstance(data, dict) or data.get('mode') != CLERK_QUEUE_MODE
            or not isinstance(data.get('estate_review_queue'), list)):
        raise ValueError('Clerk JSON must be a local Lee Clerk lookup queue')
    hints = set()
    for hint in data['estate_review_queue']:
        if (hint.get('document_type') not in ESTATE_DOCUMENT_TYPES
                or hint.get('verification_status') != 'REVIEW_REQUIRED'):
            raise ValueError('Clerk queue must contain only supported estate review hints')
        recorded_on = hint.get('record_date')
        if not recorded_on or date.fromisoformat(recorded_on) <= today:
            hints.add(normalize_strap(hint['parcel_id']))
    return hints


def crm_rows(lanes, estate_hints):
    ready, held = [], []
    for row in sorted((row for lane in lanes.values() for row in lane), key=priority):
        strap = row['strap']
        frontage = row['gis_frontage_ft']
        tax_match = row['tax_2025_source_match']
        tax_age = row[TAX_AGE_FIELD]

        reasons = []
        if row['classification_issue']:
            reasons.append(row['classification_issue'])
        if tax_match != 'MATCHED_REPORT_ROW':
            reasons.append(f'TAX_2025_{tax_match}')
        else:
            if row['tax_2025_reported_certificate'] != 'Issued':
                reasons.append('TAX_2025_ISSUED_CERTIFICATE_NOT_SHOWN')
            if tax_age is not True:
                reasons.append('TAX_2025_POSITIVE_UNPAID_OVER_60_NOT_SHOWN')
        if not frontage:
            reasons.append('POSITIVE_GIS_FRONTAGE_NOT_SHOWN')

        record = {field: row[field] for field in TAX_FIELDS}
        record[TAX_AGE_FIELD] = '' if tax_age is None else str(tax_age).lower()
        record.update(
            crm_external_id=f'US:FL:LEE:{strap}', STRAP=strap, parcel_id=strap,
            crm_bucket='CRM_HOLD_REVIEW' if reasons else 'CRM_READY',
            DORCODE=row['county_dor_code'], vacancy_flag=str(not row['classification_issue']).lower(),
            gis_frontage_ft=frontage, probate_will_flag='true' if strap in estate_hints else '',
            review_status='REVIEW_REQUIRED',
            review_required_reason='|'.join(reasons) or 'VERIFY_CURRENT_DISTRESS_TITLE_AND_ACCESS',
            outreach_allowed='false',
        )
        (held if reasons else ready).append(record)
    return ready + held


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cohort', type=Path, required=True, help='One Lee parcel ID per line')
    parser.add_argument('--county-json', type=Path, required=True, help='JSON array of county feature attributes')
    parser.add_argument('--annual-roll', type=Path, required=True, help='LeePA final 2026 NAL12D8 ZIP')
    parser.add_argument('--tax-report', type=Path, help='Optional official 2025 Unpaid GovHub CSV')
    parser.add_argument('--tax-report-count', type=int, help='Visible row count for that report')
    parser.add_argument('--tax-captured-on', type=date.fromisoformat, help='Observed report date (YYYY-MM-DD)')
    parser.add_argument('--clerk-queue-json', type=Path, help='Optional local Lee Clerk lookup queue JSON')
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args(argv)

    tax_args = (args.tax_report, args.tax_report_count, args.tax_captured_on)
    if any(value is not None for value in tax_args) and any(value is None for value in tax_args):
        parser.error('The three tax report options must be supplied together')
    today = date.today()
    if args.tax_captured_on and args.tax_captured_on > today:
        parser.error('Tax capture date cannot be in the future')

    ids = [normalize_strap(line) for line in args.cohort.read_text().splitlines()]
    features = json.loads(args.county_json.read_text())
    county = {normalize_strap(row['STRAP']): row for row in features}
    if not ids or len(ids) != len(set(ids)) or len(county) != len(features) or county.keys() != set(ids):
        parser.error('County snapshot and roster must match one-to-one on normalized STRAP')
    for parcel in county.values():
        frontage = parcel['FRONTAGE']
        if frontage is not None and (type(frontage) not in (int, float)
                                     or not math.isfinite(frontage) or frontage < 0):
            parser.error('County frontage must be blank or a finite, nonnegative number')
    annual, _ = read_annual(args.annual_roll, set(ids), ROLL_YEAR, today, include_land_attributes=True)
    if annual.keys() != county.keys():
        parser.error('Final roll must match every cohort parcel')
    tax = {}
    if args.tax_report is not None:
        tax, _ = parse_native(args.tax_report, TAX_YEAR, args.tax_report_count, args.tax_captured_on)
    lanes = review_rows(county, annual, tax, args.tax_captured_on)

    estate_hints = read_estate_hints(args.clerk_queue_json, today)
    crm = crm_rows(lanes, estate_hints)
    outputs = {f'{lane}.csv': (CSV_FIELDS, sorted(rows, key=priority)) for lane, rows in lanes.items()}
    outputs['crm_import.csv'] = (CRM_FIELDS, crm)
    args.output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any((args.output_dir / name).exists() for name in outputs):
        parser.error('Output would overwrite an existing review CSV')
    for name, (fields, rows) in outputs.items():
        with (args.output_dir / name).open('x', encoding='utf-8', newline='') as dest:
            writer = csv.DictWriter(dest, fieldnames=fields)
            writer.writeheader()
            for rank, row in enumerate(rows, start=1):
                writer.writerow(dict(row, rank=rank))
    ready = sum(row['crm_bucket'] == 'CRM_READY' for row in crm)
    print(json.dumps(dict(cohort=len(ids), tax_report_supplied=bool(args.tax_report), write=False,
                          crm_ready=ready, crm_hold_review=len(crm) - ready,
                          **{lane: len(rows) for lane, rows in lanes.items()})))


if __name__ == '__main__':
    main()
