import csv
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from lee_appraiser_native import MONTHLY_URL
from lee_clerk_lookup_queue import PROJECT, _snapshot, build_queue, monthly_reference_sha256

NOW = datetime(2026,12,9,11,tzinfo=timezone.utc)
ONE = '014426L1010080120'
TWO = '024426L3121180030'
OTHER = '174427L305020013A'
FIELDS = ['FolioID','Strap','OwnerName','OwnerOthers','SiteAddress','SiteCity','SiteZip','Just','ShortLegal'] + [
    f'Sale{n}{suffix}' for n in range(1,5) for suffix in ('Date','Amount','VI','TC','TOC','ORlocator')]
LAYOUT = ('Tab Delimited\nField Names Are In The First Row\nALL VALUES ARE FROM THE MOST RECENT TAX ROLL\n'
          'Most Current Sale Date > $100.00\nOriginal Record (Lee County Clerk)\n'+
          '\n'.join(FIELDS).replace('ShortLegal','Legal ShortLEGAL Abbreviated Legal Description'))


def target(parcel=ONE, **changes):
    row = dict(parcel_id=parcel,owner_name='SYNTHETIC OWNER LLC',verification_status='VERIFIED_SOURCE',
        source_checked_at='2026-12-01T00:00:00+00:00',verified_at='2026-12-08T00:00:00+00:00',
        import_batch_id='00000000-0000-0000-0000-000000000001',master_status='HOLD_NO_VERIFIED_DISTRESS')
    row.update(changes)
    return row


def source(parcel=ONE, **changes):
    row = dict.fromkeys(FIELDS,'')
    row.update(FolioID='10000001',Strap=parcel,OwnerName='SYNTHETIC OWNER LLC',SiteAddress='TEST ADDRESS',
        SiteCity='LEHIGH ACRES',SiteZip='33971',Just='10000',
        ShortLegal='LEHIGH ACRES UNIT 1 BLK 8 PB 15 PG 58 LOT 12',
        Sale1Date='20210812',Sale1Amount='25000',Sale1VI='V',Sale1TC='05',Sale1TOC='05',
        Sale1ORlocator='2021000291946',Sale2Date='20040816',Sale2ORlocator='-B4423-P0310-',Sale2TC='06')
    row.update(changes)
    return row


def capture(parcel=ONE, pages=None, captured=None, **changes):
    stamp = (captured or NOW-timedelta(minutes=5)).isoformat()
    sha = 'a'*64
    pages = pages or [1]
    url = ('https://or.leeclerk.org/LandMarkWeb//Document/GetDocumentImage/'
        '?documentId=12345&index=0&pageNum='+str(0 if pages[0]==1 else pages[0])+
        '&type=normal&time=12/9/2026 5:35:42 AM&rotate=0')
    flags = dict.fromkeys(('title_verified','legal_access_verified','exact_frontage_verified','owner_match_verified'),False)
    metadata = dict(source_document_id='12345',source_document_total_pages=2,source_page_numbers=pages,
        clerk_document_type='DEED',lookup_monthly_references_sha256=monthly_reference_sha256(source(parcel)))
    receipt = dict(mode='LEE_RECORDED_DOCUMENT_REVIEW_V1',project_id=PROJECT,
        version=1,source_name='official_clerk',
        source_url=url,source_capture_at=stamp,instrument_reference='2021000291946',
        original_document_sha256=sha,observed_official_record=True,
        extracted_review_sha256='b'*64,
        original_page_count=1,original_document_bytes=500,document_mime='image/png',
        **metadata,**flags)
    evidence = dict(schema_version=1,status='REVIEW_REQUIRED',extraction_status='NO_TEXT',page_count=1,
        parcel_id_found_in_text=False,reference_found_in_text=False,current_restrictions_checked=False,
        **metadata,**flags)
    row = dict(parcel_id=parcel,source_name='official_clerk',source_url=url,source_capture_at=stamp,
        instrument_reference='2021000291946',document_sha256=sha,source_sha256=sha,source_receipt=receipt,
        source_capture_version=1,verification_status='REVIEW_REQUIRED',evidence=evidence,evidence_candidates=[],
        source_capture_sha256='c'*64,payload_sha256='d'*64,
        document_type='DEED',owner_source_batch_id=target(parcel)['import_batch_id'],
        owner_source_checked_at=target(parcel)['source_checked_at'],owner_name_snapshot='SYNTHETIC OWNER LLC',**flags)
    row.update(changes)
    return row


def capture_rows(parcel=ONE, **changes):
    return [capture(parcel,pages=[page],**changes) for page in (1,2)]


class ClerkLookupQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.archive = self.base/'monthly.zip'
        self.manifest = self.base/'manifest.json'
        self.snapshot = self.base/'targets.json'
        self.intake = self.base/'intake.json'
        self.rows = [source()]
        self.targets = [target()]
        self.write_sources()
        self.write_targets()

    def write_targets(self, **changes):
        data = dict(project_id=PROJECT,county='Lee County',checked_at=NOW.isoformat(),rows=self.targets)
        data.update(changes)
        self.snapshot.write_text(json.dumps(data),encoding='utf-8')

    def write_sources(self, **changes):
        buf = io.StringIO(newline='')
        writer = csv.DictWriter(buf,fieldnames=FIELDS,delimiter='\t')
        writer.writeheader(); writer.writerows(self.rows)
        with zipfile.ZipFile(self.archive,'w') as archive:
            for name,text in [('LCPA2611.txt',buf.getvalue()),('Field List.txt',LAYOUT)]:
                archive.writestr(zipfile.ZipInfo(name,date_time=(2026,12,1,7,6,26)),text)
        manifest = dict(source_url=MONTHLY_URL,archive_sha256=hashlib.sha256(self.archive.read_bytes()).hexdigest(),
            data_member='LCPA2611.txt',source_export_date='2026-12-01',
            layout_sha256=hashlib.sha256(LAYOUT.encode()).hexdigest(),source_rows=len(self.rows))
        manifest.update(changes)
        self.manifest.write_text(json.dumps(dict(monthly=manifest)),encoding='utf-8')

    def build(self, **changes):
        args = dict(targets_owners_json=self.snapshot,monthly_archive=self.archive,
            source_manifest_json=self.manifest,now=NOW)
        args.update(changes)
        return build_queue(**args)

    def test_exact_recording_and_plat_hints_remain_unapproved_and_bundle_price_is_not_per_parcel(self):
        result = self.build()
        item = result['queue'][0]
        self.assertEqual(item['collection_status'],'READY_FOR_BOUNDED_CLERK_LOOKUP')
        self.assertEqual(item['normalized_strap'],ONE)
        self.assertEqual(item['source_legal'],self.rows[0]['ShortLegal'])
        self.assertEqual(item['plat_hints'],[dict(book='15',page='58',reference_type='PLAT_BOOK_PAGE_HINT')])
        self.assertEqual(item['recording_hints'][0]['document_number'],'2021000291946')
        self.assertEqual(item['recording_hints'][1]['book'],'4423')
        self.assertTrue(item['recording_hints'][0]['sales'][0]['multiple_parcel_transaction'])
        self.assertEqual(item['recording_hints'][0]['sales'][0]['sale_date'],'2021-08-12')
        self.assertNotIn('recorded_at',item['recording_hints'][0])
        self.assertNotIn('25000',json.dumps(result))
        for hint in item['recording_hints']:
            self.assertIsNone(hint['individual_parcel_sale_price'])
            self.assertIsNone(hint['clerk_document_url'])
        for flag in ('deed_vesting_verified','owner_match_verified','title_verified',
                     'legal_access_verified','exact_frontage_verified','qualifying_distress'):
            self.assertIs(item[flag],False)
        self.assertEqual(result['summary']['database_writes'],0)
        self.assertEqual(result['summary']['remote_calls'],0)

    def test_master_hold_and_verified_owner_have_priority_with_exact_owner_comparison(self):
        self.targets = [target(master_status='OTHER_HOLD'),target(TWO)]
        self.rows = [source(),source(TWO)]
        self.write_targets(); self.write_sources()
        self.assertEqual(self.build()['queue'][0]['parcel_id'],TWO)
        self.targets[1]['owner_name'] = 'synthetic owner llc'
        self.write_targets()
        result = self.build(limit=2)
        self.assertEqual(result['queue'][0]['parcel_id'],ONE)
        held = next(item for item in result['queue'] if item['parcel_id']==TWO)
        self.assertIn('EXACT_APPRAISER_OWNER_RECONCILIATION_REQUIRED',held['hold_reasons'])

    def test_same_instrument_in_two_sale_slots_is_one_hint_with_both_source_dates(self):
        self.rows[0].update(Sale2ORlocator='2021000291946',Sale2Date='20210812')
        self.write_sources()
        hints = self.build()['queue'][0]['recording_hints']
        self.assertEqual(len(hints),1)
        self.assertEqual([sale['sale_rank'] for sale in hints[0]['sales']],[1,2])

    def test_only_complete_current_scoped_clerk_capture_suppresses_collection(self):
        self.intake.write_text(json.dumps([capture(pages=[1])]))
        self.assertEqual(self.build(existing_intake_json=self.intake)['summary']['selected'],1)
        self.intake.write_text(json.dumps([capture(pages=[1]),capture(pages=[2])]))
        result = self.build(existing_intake_json=self.intake)
        self.assertEqual(result['queue'],[])
        self.assertEqual(result['summary']['skipped_current_complete_clerk_capture'],1)
        for rows in (capture_rows(captured=NOW-timedelta(hours=27)),
                     capture_rows(TWO),capture_rows(source_name='official_tax_collector')):
            self.intake.write_text(json.dumps(rows))
            self.assertEqual(self.build(existing_intake_json=self.intake)['summary']['selected'],1)

    def test_receipt_wrong_hash_project_time_or_generic_search_cannot_suppress(self):
        for kind in ('hash','project','time','url'):
            row = capture(pages=[1])
            if kind=='hash': row['document_sha256']='b'*64
            if kind=='project': row['source_receipt']['project_id']='wrong'
            if kind=='time': row['source_receipt']['source_capture_at']=(NOW-timedelta(days=1)).isoformat()
            if kind=='url': row['source_url']='https://or.leeclerk.org/Search'
            self.intake.write_text(json.dumps([row]))
            result = self.build(existing_intake_json=self.intake)
            self.assertEqual(result['summary']['selected'],1)
            self.assertEqual(result['summary']['ignored_clerk_receipt_rows'],1)

    def test_wrong_strap_or_missing_source_fields_remain_explicit_holds_without_fuzzy_match(self):
        self.rows = [source(TWO,OwnerName='UNREQUESTED OWNER')]
        self.write_sources()
        result = self.build()
        self.assertEqual(result['queue'][0]['recording_hints'],[])
        self.assertIn('EXACT_MONTHLY_PARCEL_MISSING',result['queue'][0]['hold_reasons'])
        self.assertNotIn('UNREQUESTED OWNER',json.dumps(result))
        self.rows = [source(ShortLegal='',Sale1ORlocator='not a Clerk reference')]
        self.targets = [target(master_status=None,verification_status='REVIEW_REQUIRED')]
        self.write_sources(); self.write_targets()
        holds = self.build()['queue'][0]['hold_reasons']
        for reason in ('SOURCE_LEGAL_DESCRIPTION_MISSING','CURRENT_MASTER_STATUS_NOT_PROVIDED',
                       'CURRENT_VERIFIED_OWNER_SOURCE_MISSING','RECORDING_REFERENCE_MISSING_OR_UNRECOGNIZED'):
            self.assertIn(reason,holds)

    def test_duplicate_target_or_exact_source_parcel_is_rejected(self):
        self.targets.append(target('01-44-26-L1-01008.0120'))
        self.write_targets()
        with self.assertRaisesRegex(ValueError,'Duplicate'): self.build()
        self.targets = [target()]; self.write_targets()
        self.rows.append(source()); self.write_sources()
        with self.assertRaisesRegex(ValueError,'Duplicate'): self.build()

    def test_wrong_project_snapshot_age_limit_and_source_year_count_hash_fail_closed(self):
        for changes in (dict(limit=0),dict(limit=11),dict(limit=True),dict(project_id='wrong')):
            with self.assertRaises(ValueError): self.build(**changes)
        self.write_targets(project_id='wrong')
        with self.assertRaises(ValueError): self.build()
        self.write_targets(checked_at=(NOW-timedelta(hours=27)).isoformat())
        with self.assertRaises(ValueError): self.build()
        self.write_targets()
        for changes in (dict(source_export_date='2025-12-01'),dict(source_export_date='2026-12-02'),
                        dict(source_rows=2),dict(source_rows=True),dict(archive_sha256='0'*64),
                        dict(layout_sha256='0'*64),dict(source_url=MONTHLY_URL+'?token=x'),
                        dict(data_member='LCPA2511.txt')):
            self.write_sources(**changes)
            with self.assertRaises(ValueError): self.build()

    def test_verified_owner_age_46_days_or_future_is_held(self):
        for checked in (NOW-timedelta(days=46),NOW+timedelta(seconds=1)):
            self.targets = [target(source_checked_at=checked.isoformat())]
            self.write_targets()
            self.assertIn('CURRENT_VERIFIED_OWNER_SOURCE_MISSING',self.build()['queue'][0]['hold_reasons'])

    def test_never_captured_targets_outrank_old_capture_refresh_to_prevent_starvation(self):
        self.targets = [target(),target(TWO,master_status='OTHER_HOLD')]
        self.rows = [source(),source(TWO)]
        self.write_targets(); self.write_sources()
        self.intake.write_text(json.dumps(capture_rows(captured=NOW-timedelta(days=2))))
        result = self.build(existing_intake_json=self.intake,limit=2)
        self.assertEqual([row['parcel_id'] for row in result['queue']],[TWO,ONE])
        self.assertEqual(result['queue'][0]['collection_priority'],'NEVER_CAPTURED')
        self.assertEqual(result['queue'][1]['collection_priority'],'OLDEST_MATCHING_DEED_CAPTURE_REFRESH')
        self.assertEqual(result['summary']['never_captured_waiting'],1)

    def test_partial_plat_and_changed_owner_or_reference_are_followup_not_completed_title(self):
        for change in ('plat','owner','reference','unbound'):
            rows = capture_rows()
            for row in rows:
                if change=='plat':
                    for obj in (row['source_receipt'],row['evidence']): obj['clerk_document_type']='PLAT'
                if change=='owner': row['owner_source_batch_id']='different-batch'
                if change=='reference':
                    for obj in (row['source_receipt'],row['evidence']): obj['lookup_monthly_references_sha256']='b'*64
                if change=='unbound': row.pop('owner_source_checked_at')
            self.intake.write_text(json.dumps(rows))
            result = self.build(existing_intake_json=self.intake)
            self.assertEqual(result['summary']['selected'],1)
            self.assertEqual(result['summary']['skipped_current_complete_clerk_capture'],0)
            self.assertFalse(result['queue'][0]['title_verified'])
            self.assertIn(result['queue'][0]['collection_priority'],
                ('INCOMPLETE_OR_NON_DEED_CAPTURE','OWNER_OR_SOURCE_CHANGED_OR_UNBOUND'))

    def test_in_memory_snapshot_is_validated_and_hashes_canonical_json_without_file_access(self):
        data = dict(project_id=PROJECT,county='Lee County',checked_at=NOW.isoformat(),rows=[target()])
        with patch('lee_clerk_lookup_queue._json',side_effect=AssertionError('Filesystem access')):
            rows,proof = _snapshot(data,NOW,PROJECT)
        expected = hashlib.sha256(json.dumps(data,sort_keys=True,separators=(',',':'),
            ensure_ascii=True,allow_nan=False).encode()).hexdigest()
        self.assertEqual(proof['sha256'],expected)
        self.assertEqual(proof['integrity_hash_kind'],'CANONICAL_JSON_SHA256')
        self.assertEqual(proof['target_count'],1)
        self.assertEqual(set(rows),{ONE})
        self.assertEqual(self.build(targets_owners_json=data)['queue'][0]['parcel_id'],ONE)
        for changes in (dict(project_id='wrong'),dict(county='Polk County'),dict(county=None),
                        dict(checked_at=None),dict(checked_at='2026-12-09T11:00:00'),
                        dict(checked_at=(NOW-timedelta(hours=27)).isoformat()),
                        dict(rows=[target(),target('01-44-26-L1-01008.0120')]),dict(rows=[])):
            with self.assertRaises(ValueError): _snapshot(dict(data,**changes),NOW,PROJECT)

    def test_ten_held_no_hint_targets_cannot_fill_slots_ahead_of_ready_target_or_refresh(self):
        blocked = [f'014426L101008{n:04d}' for n in range(1,11)]
        self.targets = [target(parcel) for parcel in blocked]+[target(),target(TWO)]
        empty_sales = {f'Sale{n}{suffix}':'' for n in range(1,5)
                       for suffix in ('Date','Amount','VI','TC','TOC','ORlocator')}
        self.rows = [source(parcel,**empty_sales) for parcel in blocked]+[source(),source(TWO)]
        self.write_sources(); self.write_targets()
        result = self.build(limit=1)
        self.assertEqual(result['queue'][0]['parcel_id'],ONE)
        self.assertEqual(result['summary']['held_waiting'],10)
        self.assertEqual(result['summary']['held_waiting_reasons']['NO_DOCUMENTED_RECORDING_HINT'],10)
        self.assertEqual(result['summary']['ready_lookup_waiting'],2)
        # Once the first ready target is captured, an old actionable capture can
        # refresh even while the ten unresolvable first-look holds remain.
        self.intake.write_text(json.dumps(capture_rows()+capture_rows(TWO,captured=NOW-timedelta(days=2))))
        result = self.build(existing_intake_json=self.intake,limit=1)
        self.assertEqual(result['queue'][0]['parcel_id'],TWO)
        self.assertEqual(result['queue'][0]['collection_priority'],'OLDEST_MATCHING_DEED_CAPTURE_REFRESH')
        self.assertEqual(result['summary']['held_waiting'],10)
        self.assertEqual(result['summary']['skipped_current_complete_clerk_capture'],1)

    def test_canonical_preparer_clerk_document_type_takes_precedence_and_complete_deed_skips(self):
        rows = capture_rows()
        for row in rows:
            row['document_type'] = 'PLAT'  # Legacy alias cannot override canonical metadata.
            row['source_receipt']['clerk_document_type'] = 'QUITCLAIM DEED'
            row['evidence']['clerk_document_type'] = 'QUITCLAIM DEED'
        self.intake.write_text(json.dumps(rows))
        result = self.build(existing_intake_json=self.intake)
        self.assertEqual(result['queue'],[])
        self.assertEqual(result['summary']['skipped_current_complete_clerk_capture'],1)

    def test_one_image_cannot_claim_multiple_pages_or_another_source_parent(self):
        rows = [capture(pages=[1,2])]
        for field,value in [('source_document_id','99999'),('source_page_numbers',[2])]:
            row = capture()
            for obj in (row['source_receipt'],row['evidence']): obj[field]=value
            rows.append(row)
        row = capture(); row['source_receipt']['original_page_count']=2; rows.append(row)
        row = capture(); row['evidence']['source_document_total_pages']=3; rows.append(row)
        for row in rows:
            self.intake.write_text(json.dumps([row]))
            result = self.build(existing_intake_json=self.intake)
            self.assertEqual(result['summary']['skipped_current_complete_clerk_capture'],0)
            self.assertEqual(result['summary']['ignored_clerk_receipt_rows'],1)
            self.assertEqual(result['summary']['selected'],1)

    def test_unapproved_consistent_hold_fields_are_required_before_deduplication(self):
        for location in ('row','source_receipt','evidence'):
            for field in ('title_verified','legal_access_verified','exact_frontage_verified','owner_match_verified'):
                rows = capture_rows()
                obj = rows[0] if location=='row' else rows[0][location]
                obj[field] = True
                self.intake.write_text(json.dumps(rows))
                result = self.build(existing_intake_json=self.intake)
                self.assertEqual(result['summary']['skipped_current_complete_clerk_capture'],0)
                self.assertEqual(result['summary']['ignored_clerk_receipt_rows'],1)
        for field in ('verification_status','evidence'):
            rows = capture_rows()
            rows[0][field] = 'VERIFIED_SOURCE' if field=='verification_status' else {}
            self.intake.write_text(json.dumps(rows))
            self.assertEqual(self.build(existing_intake_json=self.intake)['summary']['skipped_current_complete_clerk_capture'],0)

    def test_actual_latest_page_metadata_and_ties_cannot_reuse_an_older_complete_group(self):
        old = capture_rows(captured=NOW-timedelta(minutes=10))
        for kind in ('total','type','tie'):
            newest = capture(pages=[1])
            if kind=='total':
                for obj in (newest['source_receipt'],newest['evidence']): obj['source_document_total_pages']=3
            if kind=='type':
                for obj in (newest['source_receipt'],newest['evidence']): obj['clerk_document_type']='PLAT'
            rows = old+[newest]+([capture(pages=[1])] if kind=='tie' else [])
            self.intake.write_text(json.dumps(rows))
            result = self.build(existing_intake_json=self.intake)
            self.assertEqual(result['summary']['skipped_current_complete_clerk_capture'],0)
            self.assertEqual(result['summary']['selected'],1)

    def test_one_fresh_page_does_not_renew_the_complete_deed_collection_lease(self):
        rows = [capture(pages=[1],captured=NOW-timedelta(hours=27)),capture(pages=[2])]
        self.intake.write_text(json.dumps(rows))
        result = self.build(existing_intake_json=self.intake)
        self.assertEqual(result['summary']['skipped_current_complete_clerk_capture'],0)
        self.assertEqual(result['queue'][0]['collection_priority'],'OLDEST_MATCHING_DEED_CAPTURE_REFRESH')

    def test_unbound_legacy_type_alias_does_not_suppress_collection(self):
        rows = capture_rows()
        for row in rows:
            for obj in (row['source_receipt'],row['evidence']): obj.pop('clerk_document_type')
            row['document_type']='DEED'
        self.intake.write_text(json.dumps(rows))
        result = self.build(existing_intake_json=self.intake)
        self.assertEqual(result['summary']['skipped_current_complete_clerk_capture'],0)
        self.assertEqual(result['queue'][0]['collection_priority'],'INCOMPLETE_OR_NON_DEED_CAPTURE')


if __name__=='__main__': unittest.main()
