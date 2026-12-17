import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import MagicMock, Mock, patch

from shapely.geometry import Polygon, mapping
import requests

import lee_source_reconciliation as reconcile


STRAP = '014426L1010030020'
OTHER = '014426L1010030030'
FEATURE_ID = '12071C_12599'
VALID = Polygon([(-81.7,26.5),(-81.6,26.5),(-81.6,26.6),(-81.7,26.6),(-81.7,26.5)])
INVALID = Polygon([(-81.7,26.5),(-81.6,26.6),(-81.7,26.6),(-81.6,26.5),(-81.7,26.5)])
NOW = datetime(2026, 12, 10, 16, tzinfo=timezone.utc)


def county_authority():
    return [
        dict(id=reconcile.COUNTY_PARCEL_ITEM_ID, owner=reconcile.COUNTY_ITEM_OWNER,
             type='Feature Service', access='public', url=reconcile.COUNTY_PARCEL_SERVICE),
        dict(id=reconcile.COUNTY_WEBMAP_ITEM_ID, owner=reconcile.COUNTY_ITEM_OWNER,
             type='Web Map', access='public'),
        dict(operationalLayers=[dict(title='Official parcel group', layers=[
            dict(title='Parcels', url=reconcile.COUNTY_PARCEL_SERVICE+'/0')])]),
        dict(name='Parcels', type='Feature Layer', geometryType='esriGeometryPolygon',
             capabilities='Query,Extract', maxRecordCount=2000,
             fields=[dict(name='STRAP', type='esriFieldTypeString', length=25)],
             editingInfo=dict(dataLastEditDate=int((NOW-timedelta(hours=1)).timestamp()*1000))),
    ]


def session_for(*payloads):
    responses = []
    for payload in payloads:
        response = Mock()
        response.content = json.dumps(payload).encode()
        response.json.return_value = payload
        response.is_redirect = False
        responses.append(response)
    return Mock(get=Mock(side_effect=responses))


def fema_feature(identifier=FEATURE_ID, geom=VALID):
    return {'type': 'Feature', 'properties': {'FLD_AR_ID': identifier},
            'geometry': mapping(geom)}


class SourceReconciliationTests(unittest.TestCase):
    def test_current_county_authority_requires_publisher_webmap_and_exact_strap_schema(self):
        session = session_for(*county_authority())
        result = reconcile.check_county_authority(session, NOW)
        self.assertEqual(result['status'], 'OFFICIAL_COUNTY_PUBLISHED_SOURCE_VERIFIED')
        self.assertEqual(result['publisher'], 'LeeCountyFLGIS')
        self.assertEqual(result['source_data_last_edit_at'], (NOW-timedelta(hours=1)).isoformat())
        self.assertEqual(result['source_data_max_age_hours'], 26)
        self.assertEqual(result['source_data_age_hours'], 1)
        self.assertEqual(result['freshness_basis'], 'DATA_LAST_EDIT_WITHIN_26_HOURS')
        self.assertFalse(result['source_refresh_attested'])
        self.assertEqual(set(result['response_sha256']), {'item', 'webmap', 'webmap_data', 'layer'})
        self.assertEqual(len(reconcile.PARCEL_SOURCES), 2)  # One county feed plus independent LCPA.
        self.assertNotIn('county_parcel_address', reconcile.PARCEL_SOURCES)
        self.assertNotIn('county_data_explorer', reconcile.PARCEL_SOURCES)
        for call in session.get.call_args_list:
            self.assertFalse(call.kwargs['allow_redirects'])
            self.assertNotIn('where', call.kwargs['params'])

    def test_changed_county_authority_or_schema_is_not_an_absent_parcel_result(self):
        cases = [(0, 'owner', 'OTHER'), (0, 'url', 'https://evil.invalid/FeatureServer'),
                 (0, 'access', 'private'), (1, 'owner', 'OTHER'), (1, 'type', 'Web Mapping Application'),
                 (2, 'operationalLayers', []),
                 (2, 'operationalLayers', [dict(title='Parcels', url=reconcile.LEGACY_COUNTY_QUERIES[0])]),
                 (3, 'fields', [dict(name='OTHER', type='esriFieldTypeString', length=25)]),
                 (3, 'fields', [dict(name='STRAP', type='esriFieldTypeInteger', length=25)]),
                 (3, 'maxRecordCount', 1000), (3, 'capabilities', 'Extract'),
                 (3, 'editingInfo', dict(dataLastEditDate=True)),
                 (3, 'editingInfo', dict(dataLastEditDate=int((NOW+timedelta(seconds=1)).timestamp()*1000)))]
        for index, field, value in cases:
            payloads = deepcopy(county_authority())
            payloads[index][field] = value
            session = session_for(*payloads)
            with self.subTest(index=index, field=field), self.assertRaises(reconcile.SourceReconciliationError):
                reconcile.check_county_authority(session, NOW)
            self.assertFalse(any(call.args[0].endswith('/query') for call in session.get.call_args_list))

    def test_stale_data_edit_cannot_be_renewed_by_current_get_or_schema_edit(self):
        for old in (NOW-timedelta(hours=26, seconds=1), datetime(2000, 1, 1, tzinfo=timezone.utc)):
            payloads = county_authority()
            payloads[3]['editingInfo'].update(dataLastEditDate=int(old.timestamp()*1000),
                lastEditDate=int(NOW.timestamp()*1000), schemaLastEditDate=int(NOW.timestamp()*1000))
            session = session_for(*payloads)
            with self.subTest(old=old), self.assertRaises(reconcile.CountySourceFreshnessError) as caught:
                reconcile.check_county_authority(session, NOW)
            failure = reconcile.source_failure(reconcile.PARCEL_SOURCES['county_hosted_parcels'][0], caught.exception)
            self.assertEqual(failure['status'], 'SOURCE_CHECK_FAILED')
            self.assertEqual(failure['source_freshness'], 'STALE_DATA_EDIT_REFRESH_UNPROVEN')
            self.assertEqual(failure['source_data_last_edit_at'], old.isoformat())
            self.assertNotIn('no_exact_match', failure)
        payloads = county_authority()
        payloads[3]['editingInfo']['dataLastEditDate'] = int((NOW-timedelta(hours=26)).timestamp()*1000)
        self.assertEqual(reconcile.check_county_authority(session_for(*payloads), NOW)['source_data_age_hours'], 26)

    def test_source_http_failure_exposes_status_and_effective_path_without_private_query(self):
        response = requests.Response()
        response.status_code = 500
        response.url = reconcile.PARCEL_SOURCES['county_hosted_parcels'][0]+'?where=PRIVATE_ID&token=SECRET'
        result = reconcile.source_failure(reconcile.PARCEL_SOURCES['county_hosted_parcels'][0],
                                          requests.HTTPError('PRIVATE_ID SECRET', response=response))
        self.assertEqual(result['status'], 'SOURCE_CHECK_FAILED')
        self.assertEqual(result['http_status'], 500)
        self.assertEqual(result['effective_source'], reconcile.PARCEL_SOURCES['county_hosted_parcels'][0])
        self.assertNotIn('PRIVATE_ID', json.dumps(result))
        self.assertNotIn('SECRET', json.dumps(result))

    def test_failed_county_authority_preserves_independent_checks_and_no_clearance(self):
        conn = MagicMock()
        conn.cursor.return_value.__enter__.return_value.fetchall.side_effect = [[(STRAP,)], [(FEATURE_ID,)]]
        with patch.object(reconcile, 'check_county_authority', side_effect=reconcile.SourceReconciliationError('changed publisher')), \
             patch.object(reconcile, 'check_exact_parcels', return_value={'status': 'EXACT_SOURCE_COMPARISON_COMPLETE'}) as exact, \
             patch.object(reconcile, 'check_fema_quarantine', return_value={'status': 'UPSTREAM_SOURCE_DEFECT_OR_MISSING_FEATURE', 'clearance_authorized': False}):
            result = reconcile.run_report(conn, Mock())
        self.assertEqual(result['parcel_sources']['county_hosted_parcels']['status'], 'SOURCE_CHECK_FAILED')
        exact.assert_called_once()
        self.assertEqual(exact.call_args.args[2], reconcile.PARCEL_SOURCES['lcpa_parcel_fabric'])
        self.assertFalse(result['county_source_migration']['previous_routes_checked'])
        self.assertFalse(result['clearance_authorized'])
        conn.commit.assert_not_called()

    def test_exact_source_does_not_substitute_another_parcel(self):
        session = session_for({'features': [{'attributes': {'STRAP': OTHER}}]})
        with self.assertRaises(reconcile.SourceReconciliationError):
            reconcile.check_exact_parcels(session, [STRAP],
                                         reconcile.PARCEL_SOURCES['county_hosted_parcels'])

    def test_malformed_attributes_and_identity_types_are_source_errors(self):
        for attributes in ([1], None, 'STRAP', 3, {'STRAP': [STRAP]}, {'STRAP': 123}, {'STRAP': True}, {}):
            session = session_for({'features': [{'attributes': attributes}]})
            with self.subTest(attributes=attributes), self.assertRaises(reconcile.SourceReconciliationError):
                reconcile.check_exact_parcels(session, [STRAP], reconcile.PARCEL_SOURCES['county_hosted_parcels'])

    def test_malformed_county_attributes_do_not_abort_lcpa_or_fema_checks(self):
        conn = MagicMock()
        conn.cursor.return_value.__enter__.return_value.fetchall.side_effect = [[(STRAP,)], [(FEATURE_ID,)]]
        session = session_for({'features': [{'attributes': [1]}]},
                              {'features': [{'attributes': {'Name': STRAP}}]},
                              {'type': 'FeatureCollection', 'features': [fema_feature(geom=INVALID)]})
        with patch.object(reconcile, 'check_county_authority', return_value={'status': 'OFFICIAL_COUNTY_PUBLISHED_SOURCE_VERIFIED'}):
            result = reconcile.run_report(conn, session)
        self.assertEqual(result['parcel_sources']['county_hosted_parcels']['status'], 'SOURCE_CHECK_FAILED')
        self.assertEqual(result['parcel_sources']['lcpa_parcel_fabric']['exact_single_matches'], 1)
        self.assertEqual(result['fema_live_source']['invalid_current_geometries'], 1)
        self.assertFalse(result['clearance_authorized'])
        conn.commit.assert_not_called()

    def test_missing_and_duplicate_matches_remain_separate_from_single_matches(self):
        session = session_for({'features': [{'attributes': {'STRAP': STRAP}},
                                           {'attributes': {'STRAP': STRAP}}]})
        result = reconcile.check_exact_parcels(
            session, [STRAP, OTHER], reconcile.PARCEL_SOURCES['county_hosted_parcels'])
        self.assertEqual(result['exact_single_matches'], 0)
        self.assertEqual(result['ambiguous_matches'], 1)
        self.assertEqual(result['no_exact_match'], 1)
        self.assertFalse(result['replacement_parcel_inferred'])
        self.assertFalse(result['release_authorized'])
        params = session.get.call_args.kwargs['params']
        self.assertEqual(params['returnGeometry'], 'false')
        self.assertNotIn('LIKE', params['where'])
        self.assertEqual(params['where'], "STRAP IN ('"+STRAP+"','"+OTHER+"')")

    def test_identity_format_and_scope_limit_reject_before_any_network_call(self):
        session = Mock()
        cases = [["x' OR 1=1--"], [STRAP, STRAP], ['A'*17] * 1001, [{}]]
        for ids in cases:
            with self.subTest(ids_count=len(ids)):
                with self.assertRaises(reconcile.SourceReconciliationError):
                    reconcile.check_exact_parcels(
                        session, ids, reconcile.PARCEL_SOURCES['county_hosted_parcels'])
        session.get.assert_not_called()

    def test_truncated_or_error_source_cannot_report_absent_parcels(self):
        for obj in ({'features': [], 'exceededTransferLimit': True},
                    {'error': {'message': 'backend failed'}}, {'notFeatures': []},
                    {'features': [None]}):
            with self.subTest(obj=obj):
                session = session_for(obj)
                with self.assertRaises(reconcile.SourceReconciliationError):
                    reconcile.check_exact_parcels(
                        session, [STRAP], reconcile.PARCEL_SOURCES['county_hosted_parcels'])

    def test_fema_live_invalidity_is_reported_without_geometry_repair_or_clearance(self):
        original = INVALID.wkb
        session = session_for({'type': 'FeatureCollection', 'features': [fema_feature(geom=INVALID)]})
        result = reconcile.check_fema_quarantine(session, [FEATURE_ID])
        self.assertEqual(result['invalid_current_geometries'], 1)
        self.assertEqual(result['valid_current_geometries'], 0)
        self.assertEqual(result['status'], 'UPSTREAM_SOURCE_DEFECT_OR_MISSING_FEATURE')
        self.assertFalse(result['clearance_authorized'])
        self.assertEqual(INVALID.wkb, original)
        self.assertEqual(len(result['response_sha256']), 64)
        self.assertNotIn('-81.', json.dumps(result))

    def test_fema_missing_feature_remains_unresolved(self):
        session = session_for({'type': 'FeatureCollection', 'features': []})
        result = reconcile.check_fema_quarantine(session, [FEATURE_ID])
        self.assertEqual(result['missing_current_features'], 1)
        self.assertNotEqual(result['status'], 'VALID_SOURCE_REPLACEMENT_REVIEW_REQUIRED')
        self.assertFalse(result['clearance_authorized'])

    def test_fema_duplicate_wrong_identity_and_bad_shape_are_rejected(self):
        malformed = fema_feature()
        malformed['geometry'] = None
        for features in ([fema_feature(), fema_feature()],
                         [fema_feature('12071C_WRONG')], [malformed]):
            with self.subTest(features_count=len(features)):
                session = session_for({'type': 'FeatureCollection', 'features': features})
                with self.assertRaises(reconcile.SourceReconciliationError):
                    reconcile.check_fema_quarantine(session, [FEATURE_ID])

    def test_even_valid_source_replacement_needs_review(self):
        session = session_for({'type': 'FeatureCollection', 'features': [fema_feature()]})
        result = reconcile.check_fema_quarantine(session, [FEATURE_ID])
        self.assertEqual(result['valid_current_geometries'], 1)
        self.assertEqual(result['status'], 'VALID_SOURCE_REPLACEMENT_REVIEW_REQUIRED')
        self.assertFalse(result['clearance_authorized'])

    def test_database_scope_is_read_only_bounded_and_rolled_back(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchall.side_effect = [[(STRAP,)], [(FEATURE_ID,)]]
        straps, ids = reconcile.read_scope(conn)
        self.assertEqual(straps, [STRAP])
        self.assertEqual(ids, [FEATURE_ID])
        conn.set_session.assert_called_once_with(readonly=True)
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()
        self.assertEqual(cur.execute.call_count, 2)
        for call in cur.execute.call_args_list:
            self.assertTrue(call.args[0].lstrip().upper().startswith('SELECT'))
            self.assertIn('LIMIT %s', call.args[0])

    def test_failed_source_does_not_hide_other_sources_or_expose_error_payload(self):
        conn = MagicMock()
        cur = conn.cursor.return_value.__enter__.return_value
        cur.fetchall.side_effect = [[(STRAP,)], [(FEATURE_ID,)]]
        with patch.object(reconcile, 'check_county_authority', return_value={'status': 'OFFICIAL_COUNTY_PUBLISHED_SOURCE_VERIFIED'}), \
             patch.object(reconcile, 'check_exact_parcels', side_effect=[
                reconcile.SourceReconciliationError('secret-url-token'),
                {'status': 'EXACT_SOURCE_COMPARISON_COMPLETE'}]), \
             patch.object(reconcile, 'check_fema_quarantine', return_value={
                 'status': 'UPSTREAM_SOURCE_DEFECT_OR_MISSING_FEATURE'}):
            result = reconcile.run_report(conn, Mock())
        self.assertEqual(result['parcel_sources']['county_hosted_parcels']['status'],
                         'SOURCE_CHECK_FAILED')
        self.assertEqual(result['parcel_sources']['lcpa_parcel_fabric']['status'],
                         'EXACT_SOURCE_COMPARISON_COMPLETE')
        self.assertNotIn('secret-url-token', json.dumps(result))
        self.assertEqual(result['mode'], 'READ_ONLY')
        self.assertFalse(result['clearance_authorized'])
        conn.commit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
