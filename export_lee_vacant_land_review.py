"""Export Lee vacant-land review CSVs from local snapshots without a database.

Input county JSON is the list of ArcGIS feature attributes for the cohort.
An optional GovHub Delinquent Real Property CSV uses its visible 2025 Unpaid
report count and capture date. Output flags are preliminary review signals.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date
from decimal import Decimal
import json
from pathlib import Path

from lee_appraiser_native import read_annual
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
CSV_FIELDS = (
    'rank', 'strap', 'review_status', 'classification_issue', 'county_dor_code',
    'county_land_use', 'roll_dor_code', 'roll_building_count', 'county_building_value',
    'gis_frontage_ft', 'gis_acres', 'tax_2025_source_match', 'tax_2025_report_captured_on',
    'tax_2025_report_status', 'tax_2025_reported_balance', 'tax_2025_reported_certificate',
    'tax_2025_reported_deed_status', 'tax_2025_unpaid_over_60_earliest_date_review',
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
            'tax_2025_unpaid_over_60_earliest_date_review': over_60,
        })
    return lanes


def priority(row):
    return (
        row['tax_2025_reported_certificate'] != 'Issued',
        row['tax_2025_unpaid_over_60_earliest_date_review'] is not True,
        not ((row['gis_frontage_ft'] or 0) > 0),
        row['strap'],
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cohort', type=Path, required=True, help='One Lee parcel ID per line')
    parser.add_argument('--county-json', type=Path, required=True, help='JSON array of county feature attributes')
    parser.add_argument('--annual-roll', type=Path, required=True, help='LeePA final 2026 NAL12D8 ZIP')
    parser.add_argument('--tax-report', type=Path, help='Optional official 2025 Unpaid GovHub CSV')
    parser.add_argument('--tax-report-count', type=int, help='Visible row count for that report')
    parser.add_argument('--tax-captured-on', type=date.fromisoformat, help='Observed report date (YYYY-MM-DD)')
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args(argv)

    tax_args = (args.tax_report, args.tax_report_count, args.tax_captured_on)
    if any(value is not None for value in tax_args) and any(value is None for value in tax_args):
        parser.error('The three tax report options must be supplied together')
    if args.tax_captured_on and args.tax_captured_on > date.today():
        parser.error('Tax capture date cannot be in the future')

    ids = [normalize_strap(line) for line in args.cohort.read_text().splitlines()]
    features = json.loads(args.county_json.read_text())
    county = {normalize_strap(row['STRAP']): row for row in features}
    if not ids or len(ids) != len(set(ids)) or len(county) != len(features) or county.keys() != set(ids):
        parser.error('County snapshot and roster must match one-to-one on normalized STRAP')
    annual, _ = read_annual(args.annual_roll, set(ids), ROLL_YEAR, include_land_attributes=True)
    if annual.keys() != county.keys():
        parser.error('Final roll must match every cohort parcel')
    tax = {}
    if args.tax_report is not None:
        tax, _ = parse_native(args.tax_report, TAX_YEAR, args.tax_report_count, args.tax_captured_on)
    lanes = review_rows(county, annual, tax, args.tax_captured_on)

    args.output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any((args.output_dir / f'{lane}.csv').exists() for lane in lanes):
        parser.error('Output would overwrite an existing review CSV')
    for lane, rows in lanes.items():
        with (args.output_dir / f'{lane}.csv').open('x', encoding='utf-8', newline='') as dest:
            writer = csv.DictWriter(dest, fieldnames=CSV_FIELDS)
            writer.writeheader()
            for rank, row in enumerate(sorted(rows, key=priority), start=1):
                writer.writerow(dict(row, rank=rank))
    print(json.dumps(dict(cohort=len(ids), tax_report_supplied=bool(args.tax_report),
                          **{lane: len(rows) for lane, rows in lanes.items()})))


if __name__ == '__main__':
    main()
