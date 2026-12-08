from datetime import datetime, timezone
import unittest
from unittest.mock import MagicMock, Mock, patch

import requests
from run_lee_geometry_source_refresh import (
    GIS_LAYER, GeometryError, error_observation, run, select_candidates,
    store_observation, verify_candidate,
)

POLYGON={'type':'Polygon','coordinates':[[[-81.65,26.60],[-81.6499,26.60],
    [-81.6499,26.6001],[-81.65,26.6001],[-81.65,26.60]]]}


class GeometryRefreshTests(unittest.TestCase):
    def setUp(self):
        self.candidate=dict(parcel_id='014426L1010030020',source_strap='014426L1010030020',
            geometry_version_at=datetime(2026,11,7,tzinfo=timezone.utc),polygon_geojson=POLYGON)

    def evidence(self,polygon=POLYGON):
        return dict(source_strap=self.candidate['source_strap'],polygon_geojson=polygon,
                    source_url=GIS_LAYER+'/query?f=geojson')

    def test_ring_reordering_is_topologically_equal_without_source_mutation(self):
        reordered={'type':'Polygon','coordinates':[list(reversed(POLYGON['coordinates'][0]))]}
        before=repr(self.candidate)
        result=verify_candidate(Mock(),self.candidate,Mock(return_value=self.evidence(reordered)))
        self.assertEqual(result['status'],'VERIFIED_CURRENT')
        self.assertEqual(len(result['geometry_hash']),64)
        self.assertEqual(repr(self.candidate),before)

    def test_even_small_real_boundary_change_requires_review_without_tolerance(self):
        polygon={'type':'Polygon','coordinates':[[[-81.65,26.60],[-81.6498999999,26.60],
          [-81.6498999999,26.6001],[-81.65,26.6001],[-81.65,26.60]]]}
        result=verify_candidate(Mock(),self.candidate,Mock(return_value=self.evidence(polygon)))
        self.assertEqual(result['status'],'SOURCE_CHANGED_REVIEW')

    def test_genuine_no_match_is_an_explicit_hold(self):
        result=verify_candidate(Mock(),self.candidate,Mock(return_value=None))
        self.assertEqual(result['status'],'NO_CURRENT_MATCH')
        self.assertIsNone(result['geometry_hash'])

    def test_changed_source_identity_redirect_or_invalid_shape_cannot_renew(self):
        invalid=self.evidence({'type':'Point','coordinates':[-81.6,26.6]})
        redirect=dict(self.evidence(),source_url='https://example.test/query')
        wrong_id=dict(self.evidence(),source_strap='9'*17)
        for evidence in (invalid,redirect,wrong_id):
            with self.assertRaises(GeometryError):
                verify_candidate(Mock(),self.candidate,Mock(return_value=evidence))

    def test_bounded_selector_rejects_invalid_request_budgets(self):
        for limit,days in ((0,45),(1001,45),(True,45),(5,-1),(5,90)):
            conn=MagicMock()
            with self.assertRaises(ValueError):select_candidates(conn,limit,days)
            conn.cursor.assert_not_called()

    def test_fetch_transactions_end_before_network_calls_and_dry_run_never_writes(self):
        conn=MagicMock()
        conn.cursor.return_value.__enter__.return_value.fetchall.return_value=[tuple(self.candidate.values())]
        with patch('run_lee_geometry_source_refresh.verify_candidate',return_value=dict(status='VERIFIED_CURRENT')) as verify:
            verify.side_effect=lambda *args: (conn.rollback.assert_called_once() or dict(status='VERIFIED_CURRENT'))
            result=run(conn,Mock(),limit=1,stale_days=0,write=False,delay=0)
        self.assertEqual(result['attempted'],1)
        self.assertEqual(result['persisted'],0)
        conn.commit.assert_not_called()

    def test_source_error_reports_failure_and_does_not_count_as_renewed_proof(self):
        conn=MagicMock()
        conn.cursor.return_value.__enter__.return_value.fetchall.return_value=[tuple(self.candidate.values())]
        with patch('run_lee_geometry_source_refresh.verify_candidate',side_effect=requests.Timeout('private URL')):
            result=run(conn,Mock(),limit=1,stale_days=0,write=False,delay=0)
        self.assertEqual(result['execution_status'],'BLOCKED_SOURCE_ERRORS')
        self.assertEqual(result['counts']['VERIFIED_CURRENT'],0)
        self.assertEqual(error_observation(requests.Timeout('private URL'))['error_category'],'source_timeout')

    def test_version_race_cannot_attach_a_verification_to_new_geometry(self):
        conn=MagicMock()
        conn.cursor.return_value.__enter__.return_value.fetchone.return_value=(datetime(2026,12,8,tzinfo=timezone.utc),)
        with self.assertRaises(GeometryError):
            store_observation(conn,self.candidate,dict(status='VERIFIED_CURRENT'))
        conn.commit.assert_not_called()
        self.assertEqual(conn.cursor.return_value.__enter__.return_value.execute.call_count,1)


if __name__=='__main__':unittest.main()
