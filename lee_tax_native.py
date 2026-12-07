"""Strict native GovHub report mapping. UNPAID is never an active lien claim."""
import csv
from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
from pathlib import Path

from lee_tax_collector_report_worker import normalize_strap

HEADERS = ['Tax Yr','Account Number','Deed Status','Cert Status','Cert #',
 'Property Address','Owner Name','Owner Address Line 1','Owner Address Line 2',
 'Owner Address Line 3','Owner Address City','Owner Address State','Owner Address ZIP',
 'Owner Address Country','Billing Address Name','Billing Address','Balance Status',
 'Use Code','Total Tax','Balance Amount']
CERT_STATUSES = {'-- None --','Canceled','Deleted','Expired','Issued','Pending',
                 'Purchased','Redeemed','Surrendered','Transferred'}
DEED_STATUSES = {'-- None --','Applied','Canceled','Canceled At Bid Rate','Certified',
                 'Escheated','Expired','LAS','Paid Off','Pending','Sold'}


def parse_native(path: Path, year: int, expected_count: int, observed: date):
    if not 2000 <= year < observed.year or not 0 <= expected_count <= 100000:
        raise ValueError('Invalid selected tax report scope')
    if not path.is_file() or not 100 <= path.stat().st_size <= 25_000_000:
        raise ValueError('Native CSV is missing or exceeds its size cap')
    result = {}; source_rows = 0
    with path.open(encoding='utf-8-sig',newline='') as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != HEADERS:
            raise ValueError('Native tax report layout changed')
        for row in reader:
            source_rows += 1
            if source_rows > expected_count or None in row or any(v is None for v in row.values()):
                raise ValueError('Malformed or excessive native tax report rows')
            strap = normalize_strap(row['Account Number'])
            if (row['Tax Yr'] != str(year) or row['Balance Status'] != 'Unpaid'
                or row['Cert Status'] not in CERT_STATUSES or row['Deed Status'] not in DEED_STATUSES):
                raise ValueError('Native report filter, status or identity mismatch')
            try:
                amount = Decimal(row['Balance Amount'].replace(',','').replace('$','').strip())
            except InvalidOperation as exc:
                raise ValueError('Invalid native balance') from exc
            if not amount.is_finite() or amount < 0 or amount.as_tuple().exponent < -2:
                raise ValueError('Invalid native balance')
            if strap in result:
                previous=result[strap]
                previous['reported_status']='UNKNOWN'
                previous['amount_due']=None
                previous['native_status']={
                    'selected_report':'Delinquent Real Property','present_in_report':True,
                    'source_row_count':previous['native_status'].get('source_row_count',1)+1,
                    'needs_bill_component_reconciliation':True,'active_distress_verified':False}
                continue
            result[strap] = dict(normalized_strap=strap,tax_year=year,reported_status='UNPAID',
                amount_due=str(amount),delinquent_claimed=False,
                native_status={'balance_status':row['Balance Status'],'certificate_status':row['Cert Status'],
                    'deed_status':row['Deed Status'],'selected_report':'Delinquent Real Property',
                    'active_distress_verified':False})
    if source_rows != expected_count:
        raise ValueError('CSV row count does not reconcile to the visible report count')
    return result, hashlib.sha256(path.read_bytes()).hexdigest()


def target_snapshot(records, targets, year):
    """Cover every target so report absence immediately replaces older source claims."""
    out = []
    for parcel_id in targets:
        strap = normalize_strap(parcel_id)
        record = records.get(strap)
        if record:
            out.append(dict(record,parcel_id=parcel_id))
        else:
            out.append(dict(parcel_id=parcel_id,normalized_strap=strap,tax_year=year,
                reported_status='UNKNOWN',amount_due=None,delinquent_claimed=False,
                native_status={'selected_report':'Delinquent Real Property','present_in_report':False,
                               'payment_verified':False,'active_distress_verified':False}))
    if len({r['normalized_strap'] for r in out}) != len(out):
        raise ValueError('Ambiguous target parcel identities')
    return out
