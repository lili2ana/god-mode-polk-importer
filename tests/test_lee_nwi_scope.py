"""Coverage regressions: missing coverage must never become a zero-wetland result."""
import unittest
from unittest.mock import MagicMock, patch

import run_lee_nwi_local_postgis as nwi


class NWIScopeTests(unittest.TestCase):
    def connection(self):
        conn = MagicMock()
        return conn, conn.cursor.return_value.__enter__.return_value

    def test_legacy_cache_without_scope_is_rejected(self):
        conn, cur = self.connection()
        cur.fetchone.return_value = None
        with self.assertRaisesRegex(nwi.NWIError, 'verified coverage'):
            nwi.validated_dataset(conn)
        conn.commit.assert_not_called()

    def test_outside_or_incomplete_source_never_persists_zero_coverage(self):
        conn, cur = self.connection()
        cur.fetchall.return_value = [('parcel',)]
        cur.fetchone.side_effect = [('dataset',), None]
        with self.assertRaisesRegex(nwi.NWIError, 'outside verified'):
            nwi.intersect_parcels(conn, 'dataset', nwi.NWI_SOURCE_URL, 1, write=True)
        conn.commit.assert_not_called()
        self.assertFalse(any('INSERT INTO' in c.args[0] for c in cur.execute.call_args_list))

    def test_contained_zero_mapping_is_saved_as_review_required(self):
        conn, cur = self.connection()
        cur.fetchall.return_value = [('parcel',)]
        cur.fetchone.side_effect = [('dataset',), (0, 0, 0, 0)]
        self.assertEqual(nwi.intersect_parcels(conn, 'dataset', nwi.NWI_SOURCE_URL, 1, write=True), 1)
        insert = next(c for c in cur.execute.call_args_list if 'INSERT INTO' in c.args[0])
        self.assertEqual(insert.args[1][2:7], (0, 0, 0, 0, 'REVIEW_REQUIRED'))
        # Source/geometry row locks and computation remain in one transaction.
        lock = next(c for c in cur.execute.call_args_list if 'FOR SHARE' in c.args[0])
        self.assertEqual(lock.args[1], ('dataset', 'parcel', nwi.NWI_SOURCE_URL))
        conn.commit.assert_called()

    def import_source(self, conn, features, refresh=False):
        with patch.object(nwi, 'unpack_geopackage', return_value='fixture.gpkg'), \
             patch.object(nwi, 'select_wetlands_layer', return_value=('wetlands', 'EPSG:4326', 'type', 'attr')), \
             patch.object(nwi, 'read_lee_bbox', return_value=(-81.8, 26.4, -81.5, 26.7)), \
             patch.object(nwi, 'read_bbox_features', side_effect=features), \
             patch('psycopg2.extras.execute_values'):
            return nwi.import_dataset(conn, 'source.zip', 'unpacked', 'a'*64, refresh=refresh)

    def test_legacy_or_expanded_queue_rebuilds_same_archive(self):
        for covers in (False, None):
            conn, cur = self.connection()
            cur.fetchone.return_value = ('dataset', 'VALIDATED', covers)
            result = self.import_source(conn, lambda *args: iter([('hash','code','type','WETLAND','wkt')]))
            self.assertEqual(result, ('dataset', 1))
            statements = [c.args[0] for c in cur.execute.call_args_list]
            self.assertTrue(any("import_scope=NULL" in s for s in statements))
            final = cur.execute.call_args_list[-1]
            self.assertIn('import_scope=extensions.ST_MakeEnvelope', final.args[0])
            self.assertEqual(final.args[1], ('dataset', -81.8, 26.4, -81.5, 26.7, 'dataset'))

    def test_scoped_unchanged_cache_can_be_reused_without_writes(self):
        conn, cur = self.connection()
        cur.fetchone.return_value = ('dataset', 'VALIDATED', True)
        self.assertEqual(self.import_source(conn, lambda *args: self.fail('cache reloaded')), ('dataset', 0))
        conn.commit.assert_not_called()

    def test_interrupted_refresh_cannot_publish_coverage(self):
        conn, cur = self.connection()
        cur.fetchone.return_value = ('dataset', 'VALIDATED', True)
        def broken(*args):
            raise nwi.NWIError('incomplete archive read')
        with self.assertRaises(nwi.NWIError):
            self.import_source(conn, broken, refresh=True)
        statements = [c.args[0] for c in cur.execute.call_args_list]
        self.assertTrue(any("load_status='LOADING'" in s for s in statements))
        self.assertFalse(any("load_status='VALIDATED',retrieved_at" in s for s in statements))


if __name__ == '__main__':
    unittest.main()
