import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from run_lee_nwi_local_postgis import (
    NWIError,
    NWI_SOURCE_URL,
    WETLAND_TYPES,
    WATERS_TYPES,
    source_url_allowed,
    validate_archive,
    classify_type,
    validate_results,
    SELECT_INTERSECTIONS_SQL,
    read_database_dsn,
    intersect_parcels,
    import_dataset,
    main,
)

class NWIWorkerTests(unittest.TestCase):
    def test_official_florida_source_only(self):
        self.assertTrue(source_url_allowed(NWI_SOURCE_URL))
        self.assertFalse(source_url_allowed('http://documentst.ecosphere.fws.gov/wetlands/data/State-Downloads/FL_geopackage_wetlands.zip'))
        self.assertFalse(source_url_allowed('https://fake.fws.gov.evil.test/FL_geopackage_wetlands.zip'))
        self.assertFalse(source_url_allowed('https://documentst.ecosphere.fws.gov/wetlands/data/State-Downloads/GA_geopackage_wetlands.zip'))

    def test_zips_fail_closed_without_single_geopackage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'nwi.zip'
            with zipfile.ZipFile(path,'w') as z:
                z.writestr('readme.txt','not GIS')
            with self.assertRaises(NWIError): validate_archive(path)
            with zipfile.ZipFile(path,'w') as z:
                z.writestr('../evil.gpkg','bad')
            with self.assertRaises(NWIError): validate_archive(path)
            with zipfile.ZipFile(path,'w') as z:
                z.writestr('FL_Wetlands.gpkg','sqlite data')
                z.writestr('FL_Duplicate.gpkg','sqlite data')
            with self.assertRaises(NWIError): validate_archive(path)

    def test_classification_distinguishes_wetlands_water(self):
        for item in WETLAND_TYPES:
            self.assertEqual(classify_type(item), 'WETLAND')
        for item in WATERS_TYPES:
            self.assertEqual(classify_type(item), 'AQUATIC_OTHER')
        self.assertRaises(NWIError,classify_type,'Wetland Unknown Category')

    def test_local_intersection_uses_postgis_and_union(self):
        sql = SELECT_INTERSECTIONS_SQL.lower()
        for token in ('st_intersects', 'st_intersection', 'st_unaryunion', 'st_collect', 'st_transform','st_area'):
            self.assertIn(token,sql)
        self.assertIn('god_mode_ops.lee_parcel_geometry_postgis',sql)
        self.assertIn('god_mode_ops.nwi_wetlands_polygons',sql)
        self.assertNotIn('md5(parcel_id)',sql)

    def test_scope_checked_in_queue_and_again_before_storing_zero_coverage(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchall.side_effect = [[('moved',), ('within',)], []]
        cur.fetchone.side_effect = [(1,), None, (1,), (0, 0, 0, 0)]

        self.assertEqual(intersect_parcels(conn, 'dataset', NWI_SOURCE_URL, 2, write=True), 1)

        calls = cur.execute.call_args_list
        self.assertIn('extensions.ST_CoveredBy(p.geom,d.import_scope)', calls[0].args[0])
        self.assertIn('extensions.ST_CoveredBy(p.geom,d.import_scope)', calls[2].args[0])
        self.assertIn('FOR SHARE OF d,p', calls[1].args[0])
        writes = [call.args[1] for call in calls if 'INSERT INTO' in call.args[0]]
        self.assertEqual(writes, [
            ('within', 'dataset', 0, 0, 0, 0, 'REVIEW_REQUIRED', NWI_SOURCE_URL)
        ])

    def test_source_refresh_invalidates_before_loading_and_does_not_publish_on_failure(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchone.side_effect = [('dataset', True), (1,)]
        with patch('run_lee_nwi_local_postgis.unpack_geopackage'), \
             patch('run_lee_nwi_local_postgis.select_wetlands_layer', return_value=('wetlands', 'crs', 't', 'a')), \
             patch('run_lee_nwi_local_postgis.read_lee_bbox', return_value=(-82, 26, -81, 27)), \
             patch('run_lee_nwi_local_postgis.read_bbox_features', side_effect=NWIError('incomplete archive')), \
             self.assertRaisesRegex(NWIError, 'incomplete archive'):
            import_dataset(conn, 'fixture.zip', 'unpacked', 'a' * 64, refresh=True)
        statements = [call.args[0] for call in cur.execute.call_args_list]
        self.assertTrue(any("load_status='LOADING',validated_at=NULL,import_scope=NULL" in sql for sql in statements))
        self.assertFalse(any("SET\n          load_status='VALIDATED'" in sql for sql in statements))
        conn.commit.assert_called_once()

    def test_preview_uses_read_only_session_and_no_row_locks(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value = [('parcel',)]
        cur.fetchone.side_effect = [('dataset', NWI_SOURCE_URL), (0, 0, 0, 0)]
        with patch('run_lee_nwi_local_postgis.read_database_dsn'), \
             patch('run_lee_nwi_local_postgis.open_staging_connection', return_value=conn):
            self.assertEqual(main(['--intersect-only', '--limit', '1']), 0)
        conn.set_session.assert_called_once_with(readonly=True)
        conn.commit.assert_not_called()
        self.assertFalse(any('FOR SHARE' in call.args[0] for call in cur.execute.call_args_list))

    def test_partial_and_empty_mapping_fail_closed(self):
        self.assertEqual(validate_results(0, 0, 0, 0)['review_status'],'REVIEW_REQUIRED')
        self.assertEqual(validate_results(0, 0, 0, 0)['nwi_mapped_coverage_pct'],0)
        self.assertEqual(validate_results(18.1, 22.3, 1, 2)['review_status'],'REVIEW_REQUIRED')
        self.assertRaises(NWIError,validate_results,120,150,1,3)
        self.assertRaises(NWIError,validate_results,33,21,1,2)
        self.assertRaises(NWIError,validate_results,-1,1,1,1)

    def test_no_ambient_production_database_dsn(self):
        self.assertRaises(NWIError,read_database_dsn,{})
        self.assertRaises(NWIError,read_database_dsn,{'STAGING_SUPABASE_DB_URL':'postgresql://postgres:secret@db.production.supabase.co/postgres'})

if __name__=='__main__': unittest.main()