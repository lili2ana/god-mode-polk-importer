import csv
from datetime import date
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from lee_appraiser_native import (
    NativeAppraiserError, MONTHLY_URL, annual_url, download_source,
    read_monthly, read_annual, reconcile_sources, source_url_allowed,
    discover_annual_roll_candidates, download_latest_final_roll, ROLL_INDEX_URL,
)

STRAP = '01432000000010000'
OTHER = '01432000000020000'
TODAY = date(2026,12,6)
MONTHLY_FIELDS = ['Strap','OwnerName','OwnerOthers','SiteAddress','SiteCity','SiteZip','Just']
ANNUAL_FIELDS = ['CountyNumber','Strap','RollType','RollYear','JustValue','Confidential']
MONTHLY_LAYOUT = '''Tab Delimited
Field Names Are In The First Row
ALL VALUES ARE FROM THE MOST RECENT TAX ROLL
OwnerName OwnerOthers SiteAddress SiteCity Just
'''


def table(fields, rows, delimiter):
    buf = io.StringIO(newline='')
    writer = csv.writer(buf,delimiter=delimiter)
    writer.writerow(fields)
    writer.writerows(rows)
    return buf.getvalue()


def make_zip(path, entries):
    with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name,date_time=(2026,12,1,7,6,26))
            z.writestr(info,data)


class NativeAppraiserTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.monthly = self.base/'monthly.zip'
        self.annual = self.base/'annual.zip'
        self.monthly_rows = [[STRAP,'SYNTHETIC OWNER &','SYNTHETIC COOWNER','100 TEST ST','LEHIGH ACRES','33971','55000']]
        self.annual_rows = [['46',STRAP,'R','2026','55000.0','0']]
        self.write_sources()

    def write_sources(self, documented_count=None):
        make_zip(self.monthly,{'LCPA2611.txt':table(MONTHLY_FIELDS,self.monthly_rows,'\t'),
                               'Field List.txt':MONTHLY_LAYOUT})
        count = len(self.annual_rows) if documented_count is None else documented_count
        make_zip(self.annual,{'2026_NAL12D8.txt':table(ANNUAL_FIELDS,self.annual_rows,','),
                              'Field_List_NAL12D8_2026.txt':f'Field Names Are In The First Row\n2026 Final NAL12D8 = {count:,} Records'})

    def test_exact_official_source_urls_only(self):
        self.assertTrue(source_url_allowed(MONTHLY_URL))
        self.assertTrue(source_url_allowed(annual_url(2026)))
        for url in [MONTHLY_URL.replace('https:','http:'),MONTHLY_URL+'?token=abc',
                    MONTHLY_URL.replace('www.leepa.org','www.leepa.org.evil.test'),
                    MONTHLY_URL.replace('www.leepa.org','user:pass@www.leepa.org')]:
            self.assertFalse(source_url_allowed(url))

    def test_current_owner_and_explicit_year_value_reconcile_without_legal_claims(self):
        records, manifest = reconcile_sources(self.monthly,self.annual,{STRAP},2026,TODAY)
        self.assertEqual(manifest['reconciled'],1)
        r = records[0]
        self.assertEqual(r['owner_name'],'SYNTHETIC OWNER & SYNTHETIC COOWNER')
        self.assertIn('LEHIGH ACRES',r['site_address'])
        self.assertEqual(r['just_value'],'55000.00')
        self.assertEqual(r['valuation_year'],2026)
        self.assertEqual(r['source_report_date'],'2026-12-01')
        self.assertTrue(r['appraiser_source_reconciled'])
        self.assertFalse(r['deed_vesting_verified'])
        self.assertFalse(r['signatory_authority_verified'])

    def test_value_mismatch_is_review_required_and_never_chooses_a_year_by_filename(self):
        self.annual_rows[0][4] = '56000'
        self.write_sources()
        records, _ = reconcile_sources(self.monthly,self.annual,{STRAP},2026,TODAY)
        self.assertFalse(records[0]['appraiser_source_reconciled'])
        self.assertEqual(records[0]['review_reason'],'MONTHLY_ANNUAL_VALUE_MISMATCH')
        self.annual_rows[0][1] = OTHER
        self.write_sources()
        records, _ = reconcile_sources(self.monthly,self.annual,{STRAP},2026,TODAY)
        self.assertIsNone(records[0]['valuation_year'])
        self.assertEqual(records[0]['review_reason'],'ANNUAL_PARCEL_MATCH_MISSING')

    def test_county_year_and_documented_row_count_are_hard_gates(self):
        for index, value in [(0,'47'),(2,'P'),(3,'2025')]:
            original = self.annual_rows[0][index]
            self.annual_rows[0][index] = value
            self.write_sources()
            with self.assertRaises(NativeAppraiserError):
                read_annual(self.annual,{STRAP},2026,TODAY)
            self.annual_rows[0][index] = original
        self.write_sources(documented_count=2)
        with self.assertRaises(NativeAppraiserError):
            read_annual(self.annual,{STRAP},2026,TODAY)

    def test_zero_just_value_and_confidential_rows_do_not_reconcile(self):
        self.monthly_rows[0][-1] = '0'
        self.annual_rows[0][4] = '0'
        self.write_sources()
        records, _ = reconcile_sources(self.monthly,self.annual,{STRAP},2026,TODAY)
        self.assertEqual(records[0]['review_reason'],'NONPOSITIVE_JUST_VALUE')
        self.annual_rows[0][-1] = '1'
        self.write_sources()
        records, _ = reconcile_sources(self.monthly,self.annual,{STRAP},2026,TODAY)
        self.assertEqual(records[0]['review_reason'],'ANNUAL_PARCEL_MATCH_MISSING')

    def test_ambiguous_target_and_malformed_rows_stop_before_staging(self):
        self.monthly_rows.append(self.monthly_rows[0][:])
        self.write_sources()
        with self.assertRaises(NativeAppraiserError):
            read_monthly(self.monthly,{STRAP},TODAY)
        self.monthly_rows.pop()
        self.monthly_rows[0].pop()
        self.write_sources()
        with self.assertRaises(NativeAppraiserError):
            read_monthly(self.monthly,{STRAP},TODAY)

    def test_missing_native_layout_and_zip_traversal_are_rejected(self):
        make_zip(self.monthly,{'LCPA2611.txt':table(MONTHLY_FIELDS,self.monthly_rows,'\t'),
                               'Field List.txt':'unknown meaning'})
        with self.assertRaises(NativeAppraiserError):
            read_monthly(self.monthly,{STRAP},TODAY)
        make_zip(self.monthly,{'../LCPA2611.txt':'x','Field List.txt':MONTHLY_LAYOUT})
        with self.assertRaises(NativeAppraiserError):
            read_monthly(self.monthly,{STRAP},TODAY)

    def test_target_filter_does_not_return_unrequested_owner_information(self):
        self.monthly_rows.append([OTHER,'UNREQUESTED','','200 TEST ST','LEHIGH ACRES','33971','100'])
        self.write_sources()
        records, manifest = reconcile_sources(self.monthly,self.annual,{STRAP},2026,TODAY)
        self.assertEqual(len(records),1)
        self.assertEqual(manifest['monthly']['source_rows'],2)
        self.assertNotIn('UNREQUESTED',str(records))

    def test_download_requires_official_redirects_and_nonfuture_date(self):
        response = Mock(history=[],url=MONTHLY_URL,
                        headers={'Last-Modified':'Tue, 01 Dec 2026 12:07:27 GMT'})
        response.iter_content.return_value = [self.monthly.read_bytes()]
        session = Mock()
        session.get.return_value = response
        manifest = download_source(session,MONTHLY_URL,self.base/'download.zip',TODAY)
        self.assertEqual(manifest['http_publication_date'],'2026-12-01')
        response.url = 'https://evil.test/data.zip'
        with self.assertRaises(NativeAppraiserError):
            download_source(session,MONTHLY_URL,self.base/'bad.zip',TODAY)
        self.assertFalse((self.base/'bad.zip').exists())
        response.url = MONTHLY_URL
        response.headers = {'Last-Modified':'Tue, 01 Dec 2027 12:07:27 GMT'}
        with self.assertRaises(NativeAppraiserError):
            download_source(session,MONTHLY_URL,self.base/'future.zip',TODAY)

    def index_session(self, html):
        response = Mock(url=ROLL_INDEX_URL,is_redirect=False)
        response.iter_content.return_value = [html.encode()]
        session = Mock()
        session.get.return_value = response
        return session

    def test_year_rollover_uses_only_an_actual_linked_prior_roll(self):
        session = self.index_session('<a href="/TaxRoll/nalzip/2026%20Tax%20Roll%20NAL12D8.zip">2026 Roll</a>')
        result = discover_annual_roll_candidates(session,date(2027,1,1))
        self.assertEqual(result,[dict(valuation_year=2026,source_url=annual_url(2026))])
        session = self.index_session('<a href="/TaxRoll/nalzip/2025%20Tax%20Roll%20NAL12D8.zip">Old</a>')
        with self.assertRaises(NativeAppraiserError):
            discover_annual_roll_candidates(session,date(2027,1,1))

    def test_discovery_ignores_unlinked_future_and_foreign_sources(self):
        html = ''.join(f'<a href="{url}">Roll</a>' for url in [
            annual_url(2027),annual_url(2026),annual_url(2025),
            'https://evil.test/TaxRoll/nalzip/2026%20Tax%20Roll%20NAL12D8.zip',
            annual_url(2026)+'?untrusted=1'])
        result = discover_annual_roll_candidates(self.index_session(html),TODAY)
        self.assertEqual([r['valuation_year'] for r in result],[2026,2025])

    def test_documented_preliminary_current_roll_can_yield_to_linked_prior_final(self):
        candidates = [dict(valuation_year=y,source_url=annual_url(y)) for y in (2027,2026)]
        def download(session,url,dest,today):
            year = 2027 if '2027' in url else 2026
            status = 'Preliminary' if year==2027 else 'Final'
            make_zip(dest,{f'{year}_NAL12D8.txt':'source data',
                           f'Field_List_NAL12D8_{year}.txt':f'Field Names Are In The First Row\n{year} {status} NAL12D8 = 1 Records'})
            return dict(source_url=url,archive_sha256='a'*64)
        with patch('lee_appraiser_native.discover_annual_roll_candidates',return_value=candidates), \
             patch('lee_appraiser_native.download_source',side_effect=download) as loader:
            result = download_latest_final_roll(Mock(),self.base/'latest.zip',date(2027,7,1))
        self.assertEqual(result['valuation_year'],2026)
        self.assertEqual(loader.call_count,2)
        self.assertEqual(result['discovered_from'],ROLL_INDEX_URL)

    def test_connection_and_unknown_layout_errors_never_become_a_prior_year_fallback(self):
        candidates = [dict(valuation_year=y,source_url=annual_url(y)) for y in (2027,2026)]
        with patch('lee_appraiser_native.discover_annual_roll_candidates',return_value=candidates), \
             patch('lee_appraiser_native.download_source',side_effect=OSError('network')) as loader:
            with self.assertRaises(OSError):
                download_latest_final_roll(Mock(),self.base/'latest.zip',date(2027,7,1))
            self.assertEqual(loader.call_count,1)
        def unknown(session,url,dest,today):
            make_zip(dest,{'2027_NAL12D8.txt':'source data','Field_List_NAL12D8_2027.txt':'Unrecognized roll'})
            return dict(source_url=url)
        with patch('lee_appraiser_native.discover_annual_roll_candidates',return_value=candidates), \
             patch('lee_appraiser_native.download_source',side_effect=unknown) as loader:
            with self.assertRaises(NativeAppraiserError):
                download_latest_final_roll(Mock(),self.base/'latest.zip',date(2027,7,1))
            self.assertEqual(loader.call_count,1)


if __name__ == '__main__':
    unittest.main()
