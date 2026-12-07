import json
import unittest
from unittest.mock import MagicMock, Mock, patch

from shapely.geometry import Polygon, mapping

import lee_source_reconciliation as reconcile


STRAP = '014426L1010030020'
OTHER = '014426L1010030030'
FEATURE_ID = '12071C_12599'
VALID = Polygon([(-81.7,26.5),(-81.6,26.5),(-81.6,26.6),(-81.7,26.6),(-81.7,26.5)])
INVALID = Polygon([(-81.7,26.5),(-81.6,26.6),(-81.7,26.6),(-81.6,26.5),(-81.7,26.5)])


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
    def test_exact_source_does_not_substitute_another_parcel(self):
        session = session_for({'features': [{'attributes': {'STRAP': OTHER}}]})
        with self.assertRaises(reconcile.SourceReconciliationError):
            reconcile.check_exact_parcels(session, [STRAP],
                                         reconcile.PARCEL_SOURCES['county_parcel_address'])

    def test_missing_and_duplicate_matches_remain_separate_from_single_matches(self):
        session = session_for({'features': [{'attributes': {'STRAP': STRAP}},
                                           {'attributes': {'STRAP': STRAP}}]})
        result = reconcile.check_exact_parcels(
            session, [STRAP, OTHER], reconcile.PARCEL_SOURCES['county_parcel_address'])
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
                        session, ids, reconcile.PARCEL_SOURCES['county_parcel_address'])
        session.get.assert_not_called()

    def test_truncated_or_error_source_cannot_report_absent_parcels(self):
        for obj in ({'features': [], 'exceededTransferLimit': True},
                    {'error': {'message': 'backend failed'}}, {'notFeatures': []},
                    {'features': [None]}):
            with self.subTest(obj=obj):
                session = session_for(obj)
                with self.assertRaises(reconcile.SourceReconciliationError):
                    reconcile.check_exact_parcels(
                        session, [STRAP], reconcile.PARCEL_SOURCES['county_parcel_address'])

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
        with patch.object(reconcile, 'check_exact_parcels', side_effect=[
                reconcile.SourceReconciliationError('secret-url-token'),
                {'status': 'EXACT_SOURCE_COMPARISON_COMPLETE'},
                {'status': 'EXACT_SOURCE_COMPARISON_COMPLETE'}]), \
             patch.object(reconcile, 'check_fema_quarantine', return_value={
                 'status': 'UPSTREAM_SOURCE_DEFECT_OR_MISSING_FEATURE'}):
            result = reconcile.run_report(conn, Mock())
        self.assertEqual(result['parcel_sources']['county_parcel_address']['status'],
                         'SOURCE_CHECK_FAILED')
        self.assertEqual(result['parcel_sources']['lcpa_parcel_fabric']['status'],
                         'EXACT_SOURCE_COMPARISON_COMPLETE')
        self.assertNotIn('secret-url-token', json.dumps(result))
        self.assertEqual(result['mode'], 'READ_ONLY')
        self.assertFalse(result['clearance_authorized'])
        conn.commit.assert_not_called()


if __name__ == '__main__':
    unittest.main()
