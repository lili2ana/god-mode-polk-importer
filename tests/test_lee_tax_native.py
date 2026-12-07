import csv
from datetime import date
from pathlib import Path
import tempfile
import unittest

from lee_tax_native import HEADERS,parse_native,target_snapshot


class NativeTaxTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'native.csv'
        self.row=dict.fromkeys(HEADERS,'')
        self.row.update({'Tax Yr':'2025','Account Number':'01-43-20-00-00001.0000',
            'Balance Status':'Unpaid','Cert Status':'Redeemed','Deed Status':'-- None --','Balance Amount':'123.45'})
        self.write()

    def write(self):
        with self.path.open('w',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=HEADERS); writer.writeheader(); writer.writerow(self.row)

    def test_native_status_does_not_claim_redeemed_certificate_is_active(self):
        data,_=parse_native(self.path,2025,1,date(2026,12,6))
        r=next(iter(data.values()))
        self.assertEqual(r['reported_status'],'UNPAID')
        self.assertFalse(r['delinquent_claimed'])
        self.assertEqual(r['native_status']['certificate_status'],'Redeemed')

    def test_count_filter_and_status_drift_are_rejected(self):
        with self.assertRaises(ValueError):parse_native(self.path,2025,2,date(2026,12,6))
        for key,value in [('Tax Yr','2024'),('Balance Status','Paid In Full'),('Cert Status','NEW STATUS'),('Balance Amount','NaN')]:
            before=self.row[key]; self.row[key]=value; self.write()
            with self.assertRaises(ValueError):parse_native(self.path,2025,1,date(2026,12,6))
            self.row[key]=before

    def test_report_absence_is_unknown_not_paid_or_active_distress(self):
        data,_=parse_native(self.path,2025,1,date(2026,12,6))
        rows=target_snapshot(data,['01432000000010000','01432000000020000'],2025)
        self.assertEqual(rows[1]['reported_status'],'UNKNOWN')
        self.assertIsNone(rows[1]['amount_due'])
        self.assertFalse(rows[1]['native_status']['payment_verified'])

    def test_verified_zero_row_csv_produces_unknown_snapshot(self):
        with self.path.open('w',encoding='utf-8',newline='') as f:
            csv.writer(f).writerow(HEADERS)
        data,_=parse_native(self.path,2025,0,date(2026,12,6))
        rows=target_snapshot(data,['01432000000010000'],2025)
        self.assertEqual(rows[0]['reported_status'],'UNKNOWN')

    def test_multiple_bill_rows_are_quarantined_without_summing_or_choosing_one(self):
        with self.path.open('a',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=HEADERS)
            writer.writerow(dict(self.row,**{'Balance Amount':'456.78'}))
        data,_=parse_native(self.path,2025,2,date(2026,12,6))
        r=next(iter(data.values()))
        self.assertEqual(r['reported_status'],'UNKNOWN')
        self.assertIsNone(r['amount_due'])
        self.assertEqual(r['native_status']['source_row_count'],2)
        self.assertTrue(r['native_status']['needs_bill_component_reconciliation'])


if __name__=='__main__':unittest.main()
