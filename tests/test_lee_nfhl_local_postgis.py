import hashlib
import pathlib
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import MagicMock, call, patch

from shapely import wkt
from shapely.geometry import Polygon, box

from run_lee_fema_static_postgis import (
    FEMA_SOURCE_URL,
    download_url_allowed,
    fema_category,
    extract_safe_zip,
    interpret_local_intersections,
    LOCAL_INTERSECTION_SQL,
    NFHLInputError,
    main,
    run_local_intersection,
    source_quarantine,
)

SQUARE = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])

class LocalFEMATests(unittest.TestCase):
    def test_reject_nonofficial_download_urls(self):
        self.assertTrue(download_url_allowed(FEMA_SOURCE_URL))
        for url in ['http://msc.fema.gov/portal/downloadProduct?productID=NFHL_12071C',
                    'https://msc.fema.gov.evil.com/portal/downloadProduct?productID=NFHL_12071C',
                    'https://example.com/file.zip',
                    'https://msc.fema.gov/portal/downloadProduct?productID=NFHL_99999C']:
            self.assertFalse(download_url_allowed(url), url)

    def test_zip_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as d:
            z=pathlib.Path(d)/'bad.zip'
            with zipfile.ZipFile(z,'w') as f:
                f.writestr('../evil.txt', 'no')
            with self.assertRaises(NFHLInputError):
                extract_safe_zip(z, pathlib.Path(d)/'out')

    def test_zip_rejects_non_geospatial_archive(self):
        with tempfile.TemporaryDirectory() as d:
            z=pathlib.Path(d)/'bad.zip'
            with zipfile.ZipFile(z,'w') as f:
                f.writestr('readme.txt','not FEMA spatial data')
            with self.assertRaises(NFHLInputError):
                extract_safe_zip(z, pathlib.Path(d)/'out')

    def test_flood_category(self):
        self.assertEqual(fema_category('AE', '', 'T'),'High Risk (A/V)')
        self.assertEqual(fema_category('X', '0.2 PCT ANNUAL CHANCE FLOOD HAZARD','F'),'Moderate (X-Shaded)')
        self.assertEqual(fema_category('X', 'AREA OF MINIMAL FLOOD HAZARD','F'),'Low (X-Unshaded)')
        self.assertEqual(fema_category('D','','F'),'Undetermined (D)')
        with self.assertRaises(NFHLInputError):
            fema_category('AE','','F')
        with self.assertRaises(NFHLInputError):
            fema_category('??','','F')

    def test_no_intersections_not_classified(self):
        self.assertIsNone(interpret_local_intersections(SQUARE, []))

    def test_partial_unshaded_not_classified(self):
        half = Polygon([(0,0),(5,0),(5,10),(0,10)])
        self.assertIsNone(interpret_local_intersections(SQUARE,[('X','AREA OF MINIMAL FLOOD HAZARD','F',half)]))

    def test_partial_highrisk_requires_review(self):
        half = Polygon([(0,0),(5,0),(5,10),(0,10)])
        obj=interpret_local_intersections(SQUARE,[('AE','','T',half)])
        self.assertEqual(obj['fema_flood_category'],'High Risk (A/V)')
        self.assertEqual(obj['review_status'],'REVIEW_REQUIRED')
        self.assertAlmostEqual(obj['fema_coverage_pct'],50,delta=1)

    def test_full_low_risk_only_when_covered(self):
        obj=interpret_local_intersections(SQUARE,[('X','AREA OF MINIMAL FLOOD HAZARD','F',SQUARE)])
        self.assertEqual(obj['review_status'],'EVIDENCE_CAPTURED')
        self.assertAlmostEqual(obj['fema_coverage_pct'],100,delta=.01)

    def test_mixed_highlow_requires_review(self):
        west = Polygon([(0,0),(5,0),(5,10),(0,10)])
        east = Polygon([(5,0),(10,0),(10,10),(5,10)])
        obj=interpret_local_intersections(SQUARE,[('AE','','T',west),('X','AREA OF MINIMAL FLOOD HAZARD','F',east)])
        self.assertTrue(obj['mixed_zones'])
        self.assertEqual(obj['fema_flood_category'],'High Risk (A/V)')
        self.assertEqual(obj['review_status'],'REVIEW_REQUIRED')
        self.assertAlmostEqual(obj['sfha_overlap_pct'],50,delta=1)

    def test_incomplete_only_batch_returns_last_attempted_id_without_writing(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = (FEMA_SOURCE_URL, 'VALIDATED')
        parcel = box(-81.7, 26.6, -81.69, 26.61)
        cur.fetchall.side_effect = [
            [('a', parcel.wkb), ('b', parcel.wkb)],
            [],
            [],
        ]
        with patch('psycopg2.extras.execute_values') as insert:
            result = run_local_intersection(conn, 'dataset', limit=2, return_cursor=True)

        self.assertEqual(result, (2, 0, 2, 'b'))
        insert.assert_not_called()
        self.assertEqual(len(cur.execute.call_args_list), 4)

    def test_scan_advances_past_incomplete_batches_and_saves_later_evidence(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect = [
            ('dataset',),
            (FEMA_SOURCE_URL, 'VALIDATED'),
            (FEMA_SOURCE_URL, 'VALIDATED'),
            (FEMA_SOURCE_URL, 'VALIDATED'),
            (3,),
        ]
        parcel = box(-81.7, 26.6, -81.69, 26.61)
        partial = box(-81.7, 26.6, -81.696, 26.61)
        cur.fetchall.side_effect = [
            [('a', parcel.wkb), ('b', parcel.wkb)],
            [],
            [('X', '', 'F', partial.wkb), ('X', '', 'F', partial.wkb)],
            [('c', parcel.wkb), ('d', parcel.wkb)],
            [('X', '', 'F', parcel.wkb)],
            [],
            [],
        ]
        output = StringIO()
        with patch('run_lee_fema_static_postgis.staging_dsn_is_safe', return_value=True), \
             patch('run_lee_fema_static_postgis.open_staging_connection', return_value=conn), \
             patch('psycopg2.extras.execute_values') as insert, redirect_stdout(output):
            status = main(['--intersect-only', '--write', '--scan-all', '--intersect-limit', '2'])

        self.assertEqual(status, 1)
        candidate_params = [
            call.args[1] for call in cur.execute.call_args_list
            if 'SELECT parcel_id,extensions.ST_AsBinary(geom)' in call.args[0]
        ]
        self.assertEqual(candidate_params, [
            (cursor, 'dataset', 'dataset', 2) for cursor in ('', 'b', 'd')
        ])
        insert.assert_called_once()
        rows = insert.call_args.args[2]
        self.assertEqual([row[0] for row in rows], ['c'])
        self.assertEqual(rows[0][1:3], ('X', 'Low (X-Unshaded)'))
        self.assertEqual(rows[0][-1], 100)
        self.assertIn(
            'Local PostGIS ST_Intersects attempted=4, verified=1, incomplete_coverage=3',
            output.getvalue().splitlines(),
        )
        self.assertIn(
            'Parcels still missing current FEMA evidence (including source quarantine): 3',
            output.getvalue().splitlines(),
        )
        conn.close.assert_called_once()

    def test_empty_batch_preserves_input_cursor(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value = (FEMA_SOURCE_URL, 'VALIDATED')
        cur.fetchall.return_value = []

        with patch('psycopg2.extras.execute_values') as insert:
            result = run_local_intersection(conn, 'dataset', limit=500, after='prior', return_cursor=True)

        self.assertEqual(result, (0, 0, 0, 'prior'))
        sql, params = cur.execute.call_args_list[0].args
        self.assertEqual(params, ('prior', 'dataset', 'dataset', 500))
        self.assertIn('p.parcel_id > %s', sql)
        self.assertIn('ORDER BY parcel_id LIMIT %s', sql)
        self.assertIn('e.local_dataset_id=%s', sql)
        self.assertIn('extensions.ST_Intersects(p.geom,q.envelope)', sql)
        cur.fetchall.assert_called_once()
        insert.assert_not_called()

    def test_cli_termination_and_exit_status_at_batch_boundaries(self):
        cases = (
            ('empty queue', ['--scan-all'], 1, [(0, 0, 0, '')], [''], (0, 0, 0), 0, 0),
            ('parcels held outside the scanned queue', ['--scan-all'], 500,
             [(0, 0, 0, '')], [''], (0, 0, 0), 1, 1),
            ('exact limit with full coverage', ['--scan-all'], 1,
             [(1, 1, 0, 'a'), (0, 0, 0, 'a')], ['', 'a'], (1, 1, 0), 0, 0),
            ('mixed batch then short fully covered tail', ['--scan-all'], 2,
             [(2, 1, 1, 'b'), (1, 1, 0, 'c')], ['', 'b'], (3, 2, 1), 1, 1),
            ('mixed full batch without scan-all', [], 2, [(2, 1, 1, 'b')], [''], (2, 1, 1), 1, 1),
        )
        for name, flags, limit, batches, cursors, counts, missing, expected_status in cases:
            with self.subTest(name=name):
                conn = MagicMock()
                conn.cursor.return_value.__enter__.return_value.fetchone.side_effect = [('dataset',), (missing,)]
                output = StringIO()
                with (
                    patch('run_lee_fema_static_postgis.staging_dsn_is_safe', return_value=True),
                    patch('run_lee_fema_static_postgis.open_staging_connection', return_value=conn),
                    patch('run_lee_fema_static_postgis.run_local_intersection', side_effect=batches) as run,
                    redirect_stdout(output),
                ):
                    status = main(['--intersect-only', '--write', '--intersect-limit', str(limit), *flags])

                self.assertEqual(status, expected_status)
                self.assertEqual(run.call_args_list, [
                    call(conn, 'dataset', limit, after=cursor, return_cursor=True) for cursor in cursors
                ])
                attempted, saved, incomplete = counts
                self.assertIn(
                    f'Local PostGIS ST_Intersects attempted={attempted}, verified={saved}, '
                    f'incomplete_coverage={incomplete}',
                    output.getvalue().splitlines(),
                )
                conn.close.assert_called_once()

    def test_scan_refuses_a_nonadvancing_cursor(self):
        conn = MagicMock()
        conn.cursor.return_value.__enter__.return_value.fetchone.return_value = ('dataset',)
        with (
            patch('run_lee_fema_static_postgis.staging_dsn_is_safe', return_value=True),
            patch('run_lee_fema_static_postgis.open_staging_connection', return_value=conn),
            patch('run_lee_fema_static_postgis.run_local_intersection',
                  side_effect=[(1, 1, 0, 'a'), (1, 0, 1, 'a')]) as run,
        ):
            with self.assertRaisesRegex(NFHLInputError, 'cursor did not advance'):
                main(['--intersect-only', '--write', '--scan-all', '--intersect-limit', '1'])

        self.assertEqual(run.call_args_list, [
            call(conn, 'dataset', 1, after='', return_cursor=True),
            call(conn, 'dataset', 1, after='a', return_cursor=True),
        ])
        conn.close.assert_called_once()

    def test_dry_run_sets_read_only_before_examining_source_data(self):
        for flags in ([], ['--intersect-only']):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as directory:
                conn = MagicMock()
                conn.cursor.return_value.__enter__.return_value.fetchone.return_value = (
                    ('dataset',) if flags else (-81.7, 26.6, -81.69, 26.61)
                )
                output = StringIO()
                with (
                    patch('run_lee_fema_static_postgis.staging_dsn_is_safe', return_value=True),
                    patch('run_lee_fema_static_postgis.open_staging_connection', return_value=conn),
                    patch('run_lee_fema_static_postgis.download_archive', return_value='fixture-digest'),
                    patch('run_lee_fema_static_postgis.extract_safe_zip'),
                    patch('run_lee_fema_static_postgis.read_fema_layer', return_value=([object()], {})),
                    patch('run_lee_fema_static_postgis.load_dataset') as load,
                    patch('run_lee_fema_static_postgis.run_local_intersection') as intersect,
                    redirect_stdout(output),
                ):
                    status = main(['--download-dir', directory, *flags])

                self.assertEqual(status, 0)
                self.assertIn('DRY RUN ONLY:', output.getvalue())
                self.assertEqual(conn.mock_calls[0], call.set_session(readonly=True))
                load.assert_not_called()
                intersect.assert_not_called()
                conn.commit.assert_not_called()
                conn.close.assert_called_once()

    def test_invalid_source_geometry_records_fingerprint_and_conservative_envelope(self):
        ring = Polygon([
            (-81.7, 26.60), (-81.69, 26.61), (-81.69, 26.60), (-81.7, 26.61), (-81.7, 26.60)
        ])
        digest, reason, envelope = source_quarantine(ring)

        self.assertEqual(digest, hashlib.sha256(ring.wkb).hexdigest())
        self.assertIn('Self-intersection', reason)
        self.assertTrue(wkt.loads(envelope).equals(box(-81.7, 26.60, -81.69, 26.61)))
        self.assertIsNone(source_quarantine(box(-81.7, 26.60, -81.69, 26.61)))
        with self.assertRaisesRegex(NFHLInputError, 'outside expected southwest Florida area'):
            source_quarantine(SQUARE)

    def test_cli_rejects_out_of_bounds_batch_size_before_connecting(self):
        for limit in ('0', '501'):
            with self.subTest(limit=limit), redirect_stderr(StringIO()) as stderr, \
                 patch('run_lee_fema_static_postgis.open_staging_connection') as connect:
                with self.assertRaises(SystemExit) as error:
                    main(['--intersect-only', '--write', '--intersect-limit', limit])
                self.assertEqual(error.exception.code, 2)
                self.assertIn('--intersect-limit must be 1..500', stderr.getvalue())
                connect.assert_not_called()

    def test_sql_uses_local_postgis_and_dedicated_dataset(self):
        self.assertIn('extensions.ST_Intersects',LOCAL_INTERSECTION_SQL)
        self.assertIn('fema_nfhl_hazard_polygons',LOCAL_INTERSECTION_SQL)
        self.assertNotIn('hash(',LOCAL_INTERSECTION_SQL)

if __name__=='__main__':unittest.main()
