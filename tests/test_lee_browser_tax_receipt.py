from datetime import date,datetime,timedelta,timezone
import unittest
from unittest.mock import MagicMock

from check_lee_browser_tax_receipt import PORTAL,REPORT,check,validate_receipt

NOW=datetime(2026,12,8,13,0,tzinfo=timezone.utc)


class BrowserTaxReceiptTests(unittest.TestCase):
    def setUp(self):
        self.batch=dict(batch_id='synthetic',report_generated_date=date(2026,12,8),
          archive_sha256='a'*64,row_count=17000,source_manifest=dict(mode='GOVHUB_PUBLIC_UI_V1',
          execution_host='codex_app_browser',portal=PORTAL,report_name=REPORT,
          balance_filter='Unpaid',certificate_filter='Any',deed_filter='Any',tax_year=2025,
          completed_at=(NOW-timedelta(minutes=5)).isoformat(),raw_sha256='a'*64,expected_rows=17000))
        self.coverage=dict(targets=3376,matched=3376,unsafe=0,unpaid=2365,unknown=1011,
                           wrong_year=0,identity_mismatches=0)

    def test_fresh_complete_source_confirms_ingestion_without_distress_clearance(self):
        result=validate_receipt(self.batch,self.coverage,NOW)
        self.assertEqual(result['execution_status'],'CONFIRMED_FRESH_BROWSER_INGESTION')
        self.assertEqual(result['active_distress_verified'],0)
        self.assertEqual(result['outreach_sent'],0)

    def test_stale_future_or_unzoned_capture_is_rejected(self):
        for captured in (NOW-timedelta(hours=27),NOW+timedelta(seconds=1),NOW.replace(tzinfo=None)):
            self.batch['source_manifest']['completed_at']=captured.isoformat()
            with self.assertRaises(ValueError):validate_receipt(self.batch,self.coverage,NOW)

    def test_partial_scope_or_unapproved_claim_never_confirms(self):
        for change in ({'targets':0,'matched':0},{'matched':3375},{'unsafe':1},
                       {'wrong_year':1},{'identity_mismatches':1}):
            with self.assertRaises(ValueError):validate_receipt(self.batch,dict(self.coverage,**change),NOW)

    def test_wrong_host_filter_year_checksum_or_count_is_rejected(self):
        for key,value in (('execution_host','github_headless'),('portal','https://example.test'),
                          ('tax_year',2026),('raw_sha256','b'*64),('expected_rows',16999)):
            previous=self.batch['source_manifest'][key]
            self.batch['source_manifest'][key]=value
            with self.assertRaises(ValueError):validate_receipt(self.batch,self.coverage,NOW)
            self.batch['source_manifest'][key]=previous

    def test_database_check_is_read_only_and_always_rolls_back(self):
        conn=MagicMock(); cur=conn.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect=[tuple(self.batch[k] for k in ('batch_id','report_generated_date','archive_sha256','row_count','source_manifest')),
                                 (3376,3376,0,2365,1011,0,0)]
        self.assertEqual(check(conn,NOW)['targets'],3376)
        conn.set_session.assert_called_once_with(readonly=True)
        conn.commit.assert_not_called(); conn.rollback.assert_called_once()

    def test_missing_receipt_still_rolls_back(self):
        conn=MagicMock(); conn.cursor.return_value.__enter__.return_value.fetchone.return_value=None
        with self.assertRaises(ValueError):check(conn,NOW)
        conn.rollback.assert_called_once(); conn.commit.assert_not_called()


if __name__=='__main__':unittest.main()
