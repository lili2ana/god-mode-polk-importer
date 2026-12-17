from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import unittest
from unittest.mock import MagicMock

from check_lee_qualification_intake_receipt import FALSE_FLAGS,MODE,PROJECT,collect,validate_capture

NOW=datetime(2026,12,8,16,tzinfo=timezone.utc)
PARCEL='014426L1010030020'


def fixture():
    capture=(NOW-timedelta(minutes=5)).isoformat()
    receipt=dict(mode=MODE,project_id=PROJECT,observed_official_ui=True,
        report_name='Delinquent Real Property',source_url='https://county-taxes.net/fl-lee/reports/real-estate',
        certificate_status='-- Any --',deed_status='-- Any --',balance_status='Unpaid',
        captured_at=capture,tax_year=2024,expected_rows=10,raw_sha256='a'*64,target_count=1,
        target_scope_sha256=hashlib.sha256(json.dumps([PARCEL],separators=(',',':')).encode()).hexdigest())
    evidence=dict(tax_year=2024,normalized_strap=PARCEL,source_sha256='a'*64,record_sha256='b'*64,
        checked_at=capture,verification_status='REVIEW_REQUIRED',actual_age_verified=False,
        reported_status='UNPAID',candidate_rules_passed=True,**dict.fromkeys(FALSE_FLAGS,False))
    row=dict(parcel_id=PARCEL,source_name='official_tax_collector',source_url=receipt['source_url'],
        source_sha256='a'*64,record_sha256='b'*64,source_capture_at=capture,source_receipt=receipt,
        verification_status='REVIEW_REQUIRED',active=None,released=None,evidence=evidence,
        owner_binding_current=True,**dict.fromkeys(FALSE_FLAGS,False))
    return receipt,[row]


class QualificationReceiptTests(unittest.TestCase):
    def test_complete_review_intake_confirms_only_intake(self):
        receipt,rows=fixture(); result=validate_capture(receipt,rows,[PARCEL],NOW)
        self.assertEqual(result['status'],'CONFIRMED_FRESH_REVIEW_INTAKE')
        self.assertEqual(result['preliminary_review_candidates'],1)
        for key in ('qualifying_distress','title_or_access_approved','outreach_sent'):
            self.assertEqual(result[key],0)

    def test_changed_owner_binding_downgrades_candidate_without_faking_failed_ingestion(self):
        receipt,rows=fixture(); rows[0]['owner_binding_current']=False
        result=validate_capture(receipt,rows,[PARCEL],NOW)
        self.assertEqual(result['current_exact_tax_roll_name_comparisons'],0)
        self.assertEqual(result['preliminary_review_candidates'],0)

    def test_stale_future_unobserved_wrong_project_and_filter_receipts_block(self):
        for key,value in [('captured_at',(NOW-timedelta(hours=27)).isoformat()),
                          ('captured_at',(NOW+timedelta(seconds=1)).isoformat()),
                          ('observed_official_ui',False),('project_id','other'),
                          ('tax_year',2025),('tax_year',True),('balance_status','Paid In Full'),
                          ('certificate_status','Issued'),('target_count',2),('expected_rows',True)]:
            receipt,rows=fixture(); receipt[key]=value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError):
                validate_capture(receipt,rows,[PARCEL],NOW)

    def test_missing_duplicate_new_scope_and_bad_identity_cannot_confirm(self):
        receipt,rows=fixture()
        for changed,targets in [([], [PARCEL]),(rows+deepcopy(rows),[PARCEL]),
                               (rows,[PARCEL,'014426L1010030030'])]:
            with self.assertRaises(ValueError):validate_capture(receipt,changed,targets,NOW)
        rows[0]['evidence']['normalized_strap']='9'*17
        with self.assertRaises(ValueError):validate_capture(receipt,rows,[PARCEL],NOW)

    def test_corrupt_stored_evidence_or_any_approval_blocks(self):
        for location,key,value in [('row','qualifying_distress',True),('row','active',True),
                ('row','source_sha256','c'*64),('row','source_capture_at',NOW.isoformat()),
                ('evidence','tax_year',2023),('evidence','actual_age_verified',True),
                ('evidence','release_search_complete',True),('evidence','record_sha256','c'*64)]:
            receipt,rows=fixture(); target=rows[0] if location=='row' else rows[0]['evidence']
            target[key]=value
            with self.subTest(location=location,key=key),self.assertRaises(ValueError):
                validate_capture(receipt,rows,[PARCEL],NOW)

    def test_connection_is_readonly_and_rolled_back_when_capture_missing(self):
        conn=MagicMock(); cur=conn.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=[(PARCEL,)];cur.fetchone.return_value=None
        with self.assertRaises(ValueError):collect(conn)
        conn.set_session.assert_called_once_with(readonly=True)
        conn.rollback.assert_called_once();conn.commit.assert_not_called()


if __name__=='__main__':unittest.main()
