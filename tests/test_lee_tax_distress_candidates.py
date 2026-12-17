import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from lee_tax_native import HEADERS
from lee_tax_distress_candidates import parse_candidates

ONE = '014426L1010030020'
TWO = '014426L1010030030'
OBSERVED = datetime(2026,12,8,15,17,tzinfo=timezone.utc)


def row(strap=ONE, **changes):
    data = dict.fromkeys(HEADERS,'')
    data.update({'Tax Yr':'2024','Account Number':strap,'Cert Status':'Issued',
        'Deed Status':'-- None --','Cert #':'0012345','Balance Status':'Unpaid',
        'Balance Amount':'$432.15','Owner Name':'SYNTHETIC OWNER LLC',
        'Property Address':'SYNTHETIC TEST ADDRESS','Use Code':'00'})
    data.update(changes)
    return data


def proof(strap=ONE, **changes):
    data = dict(parcel_id=strap,owner_name='SYNTHETIC OWNER LLC',verification_status='VERIFIED_SOURCE',
                source_checked_at='2026-12-01T00:00:00+00:00',verified_at='2026-12-07T15:00:00+00:00',
                import_batch_id='00000000-0000-0000-0000-000000000001')
    data.update(changes)
    return data


class OlderNativeDistressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/'older.csv'
        self.rows = [row()]
        self.write()

    def write(self):
        with self.path.open('w',encoding='utf-8-sig',newline='') as f:
            w = csv.DictWriter(f,fieldnames=HEADERS)
            w.writeheader(); w.writerows(self.rows)

    def parse(self, **changes):
        args = dict(path=self.path,tax_year=2024,expected_count=len(self.rows),observed_at=OBSERVED,
                    targets=[ONE],appraiser_rows=[proof()])
        args.update(changes)
        return parse_candidates(**args)

    def test_positive_older_certificate_remains_candidate_without_inventing_dates_or_authority(self):
        result = self.parse()
        self.assertEqual(len(result['candidates']),1)
        r = result['candidates'][0]
        self.assertEqual(r['certificate_number'],'0012345')
        self.assertEqual(r['source_record_id'],'2024:0012345')
        self.assertEqual(r['amount_due'],'432.15')
        self.assertEqual(r['verification_status'],'REVIEW_REQUIRED')
        self.assertTrue(r['owner_exact_match'])
        self.assertEqual(r['owner_comparison'],'EXACT_APPRAISER_NAME')
        self.assertEqual(r['statutory_earliest_candidate_date'],'2025-04-01')
        self.assertNotIn('delinquent_since',r)
        for key in ('actual_delinquency_date','certificate_issued_at','event_date','released','active'):
            self.assertIsNone(r[key])
        for key in ('qualifying_distress','active_distress_verified','release_search_complete',
                    'owner_match_verified','deed_vesting_verified','signatory_authority_verified',
                    'current_account_reconciled','current_certificate_status_verified',
                    'later_notice_exception_checked','actual_age_verified'):
            self.assertFalse(r[key])
        self.assertIn('CURRENT_REDEMPTION_RELEASE_AND_DEED_SEARCH',r['required_current_evidence'])
        self.assertEqual(result['source_manifest']['raw_sha256'],hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_exact_twelve_months_and_recent_year_fail_the_candidate_baseline_rule(self):
        owner = proof(source_checked_at='2026-03-01T00:00:00+00:00',verified_at='2026-03-01T00:00:00+00:00')
        result = self.parse(observed_at=datetime(2026,4,1,tzinfo=timezone.utc),appraiser_rows=[owner])
        self.assertEqual(result['candidates'],[])
        self.assertIn('STATUTORY_EARLIEST_BASELINE_NOT_OVER_12_MONTHS',result['records'][0]['hold_reasons'])
        result = self.parse(observed_at=datetime(2026,4,2,tzinfo=timezone.utc),appraiser_rows=[owner])
        self.assertEqual(len(result['candidates']),1)
        self.rows[0]['Tax Yr']='2025'; self.write()
        result = self.parse(tax_year=2025)
        self.assertEqual(result['candidates'],[])
        self.assertFalse(result['records'][0]['statutory_candidate_over_12_months'])

    def test_redeemed_or_other_nonissued_certificates_are_held_even_with_unpaid_balance(self):
        for status in ('Redeemed','Canceled','Deleted','Expired','Purchased','Transferred'):
            self.rows[0]['Cert Status']=status; self.write()
            result = self.parse()
            self.assertEqual(result['candidates'],[])
            self.assertEqual(result['holds'][0]['certificate_status'],status)
            self.assertIn('CERTIFICATE_NOT_ISSUED',result['holds'][0]['hold_reasons'])
            self.assertFalse(result['holds'][0]['qualifying_distress'])

    def test_deed_status_balance_and_certificate_identity_are_not_overridden(self):
        for changes, reason in [({'Deed Status':'Applied'},'DEED_STATUS_REQUIRES_CURRENT_DOCUMENT_REVIEW'),
                                ({'Balance Amount':'0'},'NO_POSITIVE_UNPAID_BALANCE'),
                                ({'Cert #':''},'MISSING_OR_INVALID_CERTIFICATE_NUMBER'),
                                ({'Cert #':'１２３'},'MISSING_OR_INVALID_CERTIFICATE_NUMBER')]:
            self.rows=[row(**changes)]; self.write()
            result = self.parse()
            self.assertEqual(result['candidates'],[])
            self.assertIn(reason,result['holds'][0]['hold_reasons'])

    def test_owner_match_is_exact_case_whitespace_and_punctuation_sensitive(self):
        for owner in ('synthetic owner llc','SYNTHETIC OWNER LLC ','SYNTHETIC OWNER, LLC',
                      'SYNTHETIC OWNER LLC & SOMEONE ELSE'):
            result = self.parse(appraiser_rows=[proof(owner_name=owner)])
            self.assertEqual(result['candidates'],[])
            self.assertFalse(result['records'][0]['owner_exact_match'])
            self.assertEqual(result['records'][0]['owner_comparison'],'OWNER_NAME_MISMATCH')
        original = self.parse()['candidates'][0]
        self.assertEqual(original['reported_owner_name_sha256'],original['appraiser_owner_name_sha256'])

    def test_unverified_stale_future_or_ambiguous_appraiser_source_never_binds_owner(self):
        cases = [[],[proof(verification_status='REVIEW_REQUIRED')],
                 [proof(source_checked_at=(OBSERVED-timedelta(days=46)).isoformat())],
                 [proof(source_checked_at=(OBSERVED-timedelta(days=91)).isoformat())],
                 [proof(verified_at=(OBSERVED+timedelta(seconds=1)).isoformat())],
                 [proof(source_checked_at='2026-12-01')],[proof(county='Polk')],[proof(),proof()]]
        for appraisers in cases:
            result = self.parse(appraiser_rows=appraisers)
            self.assertEqual(result['candidates'],[])
            self.assertFalse(result['records'][0]['owner_exact_match'])

    def test_owner_source_age_44_days_passes_and_46_days_is_held(self):
        for days, expected in ((44,True),(46,False)):
            timestamp = (OBSERVED-timedelta(days=days)).isoformat()
            result = self.parse(appraiser_rows=[proof(source_checked_at=timestamp,verified_at=timestamp)])
            self.assertEqual(result['records'][0]['owner_exact_match'],expected)
            self.assertEqual(bool(result['candidates']),expected)

    def test_duplicate_bill_rows_preserve_all_certificates_as_unknown_without_summing(self):
        self.rows.append(row(**{'Cert #':'0099999','Balance Amount':'999.00','Cert Status':'Redeemed'})); self.write()
        result = self.parse()
        r = result['holds'][0]
        self.assertEqual(result['candidates'],[])
        self.assertEqual(r['reported_status'],'UNKNOWN')
        self.assertIsNone(r['amount_due'])
        self.assertIsNone(r['certificate_number'])
        self.assertEqual(r['source_row_count'],2)
        self.assertEqual({s['certificate_number'] for s in r['source_rows']},{'0012345','0099999'})
        self.assertEqual({s['certificate_status'] for s in r['source_rows']},{'Issued','Redeemed'})
        self.assertFalse(r['owner_exact_match'])
        self.assertEqual(result['source_manifest']['source_rows'],2)
        self.assertEqual(result['source_manifest']['source_unique_straps'],1)
        self.assertEqual(result['source_manifest']['source_duplicate_parcel_groups'],1)

    def test_absent_targets_and_unrequested_parcels_are_never_inferred_paid_or_active(self):
        self.rows.append(row(TWO,**{'Owner Name':'DO NOT COPY UNREQUESTED OWNER'})); self.write()
        result = self.parse(targets=[ONE,'014426L1010030040'])
        absent = next(r for r in result['records'] if r['source_row_count']==0)
        self.assertEqual(absent['reported_status'],'UNKNOWN')
        self.assertFalse(absent['qualifying_distress'])
        self.assertIsNone(absent['amount_due'])
        self.assertNotIn('DO NOT COPY UNREQUESTED OWNER',json.dumps(result))
        self.assertNotIn('SYNTHETIC OWNER LLC',json.dumps(result['summary']))

    def test_count_layout_selected_year_and_filter_fail_closed(self):
        for changes in (dict(expected_count=2),dict(expected_count=True),dict(tax_year=True),
                        dict(observed_at=datetime(2026,12,8)),dict(targets=[ONE,ONE])):
            with self.assertRaises(ValueError):
                self.parse(**changes)
        for changes in ({'Tax Yr':'2023'},{'Balance Status':'Paid'},{'Cert Status':'UNKNOWN NEW STATUS'},
                        {'Balance Amount':'NaN'}):
            self.rows=[row(**changes)]; self.write()
            with self.assertRaises(ValueError):
                self.parse()


if __name__=='__main__':
    unittest.main()
