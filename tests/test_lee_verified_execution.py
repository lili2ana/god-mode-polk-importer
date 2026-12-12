import json
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import run_lee_execution_status as status
import run_lee_fema_static_postgis as fema
from run_lee_write_guard_check import check

DSN = 'postgresql://postgres:fixture@db.ltwqgkcblvtscgldxvjw.supabase.co/postgres'


class VerifiedExecutionTests(unittest.TestCase):
    def test_guard_rejects_production_before_subprocess(self):
        run = Mock()
        with self.assertRaises(ValueError):
            check({'STAGING_SUPABASE_DB_URL': 'postgresql://postgres@db.other.supabase.co/postgres'}, run)
        run.assert_not_called()

    def test_guard_uses_existing_dsn_without_logging_it_or_rewriting_functions(self):
        run = Mock(return_value=SimpleNamespace(stdout='postgres\n'))
        check({'STAGING_SUPABASE_DB_URL': DSN, 'PGPASSWORD': 'obsolete',
               'PGHOST': 'production.invalid'}, run)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            self.assertNotIn(DSN, call.args[0])
            self.assertEqual(call.kwargs['env']['PGPASSWORD'], 'fixture')
            self.assertEqual(call.kwargs['env']['PGHOST'], 'db.ltwqgkcblvtscgldxvjw.supabase.co')
            self.assertEqual(call.kwargs['env']['PGDATABASE'], 'postgres')
            self.assertFalse(any('migrations' in a for a in call.args[0]))

    def test_wrong_database_prevents_assertion_execution(self):
        run = Mock(return_value=SimpleNamespace(stdout='production\n'))
        with self.assertRaises(ValueError):
            check({'STAGING_SUPABASE_DB_URL': DSN}, run)
        self.assertEqual(run.call_count, 1)

    def test_fema_incomplete_batch_advances_to_later_parcels(self):
        conn = MagicMock()
        conn.cursor.return_value.__enter__.return_value.fetchone.side_effect = [('dataset',), (500,)]
        with patch.dict('os.environ', {'STAGING_SUPABASE_DB_URL': DSN}), \
             patch.object(fema, 'open_staging_connection', return_value=conn), \
             patch.object(fema, 'run_local_intersection', side_effect=[
                 (500, 0, 500, 'p500'), (1, 1, 0, 'p501')]) as intersect:
            result = fema.main(['--intersect-only', '--write', '--scan-all', '--intersect-limit', '500'])
        self.assertEqual(result, 1)  # partial evidence remains a failure, even after later success
        self.assertEqual(intersect.call_args_list[1].kwargs['after'], 'p500')
        self.assertEqual(intersect.call_count, 2)

    def test_fema_scan_rejects_repeated_or_backward_cursor(self):
        for bad_cursor in ('p500', 'p499'):
            with self.subTest(cursor=bad_cursor):
                conn = MagicMock()
                conn.cursor.return_value.__enter__.return_value.fetchone.side_effect = [('dataset',), (0,)]
                with patch.dict('os.environ', {'STAGING_SUPABASE_DB_URL': DSN}), \
                     patch.object(fema, 'open_staging_connection', return_value=conn), \
                     patch.object(fema, 'run_local_intersection', side_effect=[
                         (500, 0, 500, 'p500'), (500, 0, 500, bad_cursor),
                         (0, 0, 0, bad_cursor)]) as intersect:
                    with self.assertRaisesRegex(fema.NFHLInputError, 'cursor'):
                        fema.main(['--intersect-only', '--write', '--scan-all', '--intersect-limit', '500'])
                self.assertEqual(intersect.call_count, 2)
                conn.close.assert_called_once()

    def test_source_quarantine_keeps_invalid_rings_unmodified(self):
        from shapely.geometry import Polygon, Point
        from shapely import wkt
        poly = Polygon([(-81.7,26.5),(-81.6,26.6),(-81.7,26.6),(-81.6,26.5),(-81.7,26.5)])
        before = poly.wkb
        digest, reason, bounds = fema.source_quarantine(poly)
        self.assertEqual(poly.wkb, before)
        self.assertEqual(len(digest),64)
        self.assertIn('intersection',reason.lower())
        envelope = wkt.loads(bounds)
        self.assertTrue(envelope.is_valid)
        self.assertEqual(envelope.bounds, poly.bounds)
        self.assertTrue(all(envelope.covers(Point(x,y)) for x,y in poly.exterior.coords))
        with self.assertRaises(fema.NFHLInputError):
            fema._checked(poly)

    def test_unbounded_or_wrong_region_geometry_still_blocks_entire_import(self):
        from shapely.geometry import Polygon, LineString
        for poly in (None, Polygon(), LineString([(0,0),(1,1)]),
                     Polygon([(0,0),(1,0),(1,1),(0,0)])):
            with self.assertRaises(fema.NFHLInputError):
                fema.source_quarantine(poly)

    def test_report_does_not_confuse_zero_work_with_complete_evidence(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect = [(0,)] * len(status.RELATIONS) + [(0,), (0,)]
        cur.fetchall.return_value = []
        result = status.collect(conn)
        self.assertEqual(result['spatial_execution'], 'BLOCKED_INCOMPLETE_EVIDENCE')
        self.assertFalse(result['outreach_authorized'])
        conn.set_session.assert_called_once_with(readonly=True)
        conn.commit.assert_not_called()

    def test_report_exposes_missing_layer_despite_positive_row_counts(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect = [(2710,)] * len(status.RELATIONS) + [(10,), (0,)]
        cur.fetchall.return_value = [('HOLD_FEMA_EVIDENCE', 10, 0)]
        result = status.collect(conn)
        self.assertEqual(result['missing_fema'], 10)
        self.assertEqual(result['spatial_execution'], 'BLOCKED_INCOMPLETE_EVIDENCE')
        json.dumps(result)


if __name__ == '__main__':
    unittest.main()
