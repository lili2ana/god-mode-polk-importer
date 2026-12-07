"""Bounded, read-only checks for held Lee geometry and invalid FEMA sources.

Exact current-source matches are observations, never a parcel replacement,
boundary certification, flood clearance, or authorization to contact a seller.
Only aggregate statuses and source fingerprints are written to the report file.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from run_lee_master_screening import staging_dsn_is_safe
from run_lee_nwi_local_postgis import open_staging_connection, read_database_dsn


FEMA_QUERY = 'https://hazards.fema.gov/arcgis/rest/services/public/NFHL/MapServer/28/query'
PARCEL_SOURCES = {
    'county_parcel_address': (
        'https://gismapserver.leegov.com/gisserver910/rest/services/Layers/ParcelAddress/MapServer/0/query', 'STRAP'),
    'county_data_explorer': (
        'https://gismapserver.leegov.com/gisserver910/rest/services/DataExplorer/Parcels/MapServer/0/query', 'STRAP'),
    'lcpa_parcel_fabric': (
        'https://gissvr.leepa.org/gissvr/rest/services/ParcelRoads2/MapServer/12/query', 'Name'),
}
MAX_UNRESOLVED = 1000
MAX_QUARANTINE = 32
BATCH_SIZE = 75


class SourceReconciliationError(ValueError):
    pass


def _validated_ids(values, pattern, maximum):
    if len(values) > maximum:
        raise SourceReconciliationError('Unexpected identifier count or duplicate identifier')
    if not all(isinstance(v, str) and re.fullmatch(pattern, v) for v in values):
        raise SourceReconciliationError('Unexpected identifier format')
    if len(values) != len(set(values)):
        raise SourceReconciliationError('Unexpected identifier count or duplicate identifier')
    return values


def read_scope(conn):
    """Read only the capped staging hold scope, then end the read transaction."""
    conn.set_session(readonly=True)
    with conn.cursor() as cur:
        cur.execute('''SELECT normalized_strap
          FROM god_mode_ops.lee_parcel_geometry_reconciliation
          WHERE status='GEOMETRY_UNRESOLVED' ORDER BY normalized_strap LIMIT %s''',
          (MAX_UNRESOLVED + 1,))
        straps = [r[0] for r in cur.fetchall()]
        cur.execute('''SELECT DISTINCT source_fld_ar_id
          FROM god_mode_ops.fema_nfhl_source_quarantine
          ORDER BY source_fld_ar_id LIMIT %s''', (MAX_QUARANTINE + 1,))
        feature_ids = [r[0] for r in cur.fetchall()]
    conn.rollback()
    return (_validated_ids(straps, r'[A-Z0-9]{17}', MAX_UNRESOLVED),
            _validated_ids(feature_ids, r'12071C_[A-Z0-9]+', MAX_QUARANTINE))


def _read_json(session, url, params, timeout=30):
    response = session.get(url, params=params, timeout=(12, timeout), allow_redirects=False)
    response.raise_for_status()
    if response.is_redirect:
        raise SourceReconciliationError('Source redirected; review required')
    # Bound payloads before JSON decoding, including absent/misleading Content-Length.
    if len(response.content) > 25_000_000:
        raise SourceReconciliationError('Source response exceeds read limit')
    obj = response.json()
    if not isinstance(obj, dict) or obj.get('error') or obj.get('exceededTransferLimit'):
        raise SourceReconciliationError('Source error or truncated result')
    if not isinstance(obj.get('features'), list):
        raise SourceReconciliationError('Missing feature collection')
    if not all(isinstance(feature, dict) for feature in obj['features']):
        raise SourceReconciliationError('Malformed feature collection')
    return obj, hashlib.sha256(response.content).hexdigest()


def check_exact_parcels(session, straps, source):
    straps = _validated_ids(straps, r'[A-Z0-9]{17}', MAX_UNRESOLVED)
    url, field = source
    if source not in PARCEL_SOURCES.values():
        raise SourceReconciliationError('Unapproved source')
    found = Counter()
    fingerprints = []
    for offset in range(0, len(straps), BATCH_SIZE):
        batch = straps[offset:offset + BATCH_SIZE]
        where = field + ' IN (' + ','.join("'" + s + "'" for s in batch) + ')'
        obj, digest = _read_json(session, url, {
            'where': where, 'outFields': field, 'returnGeometry': 'false',
            'f': 'json', 'resultRecordCount': '2000'})
        if len(obj['features']) >= 2000:
            raise SourceReconciliationError('Potential record-limit truncation')
        for feature in obj['features']:
            value = (feature.get('attributes') or {}).get(field)
            if value not in batch:
                raise SourceReconciliationError('Source returned a nonmatching identifier')
            found[value] += 1
        fingerprints.append(digest)
    return dict(source=url, requested=len(straps),
                exact_single_matches=sum(found[s] == 1 for s in straps),
                ambiguous_matches=sum(found[s] > 1 for s in straps),
                no_exact_match=sum(found[s] == 0 for s in straps),
                response_sha256=fingerprints,
                status='EXACT_SOURCE_COMPARISON_COMPLETE',
                replacement_parcel_inferred=False, release_authorized=False)


def check_fema_quarantine(session, feature_ids):
    from shapely.geometry import shape
    from shapely.validation import explain_validity
    feature_ids = _validated_ids(feature_ids, r'12071C_[A-Z0-9]+', MAX_QUARANTINE)
    if not feature_ids:
        return dict(source=FEMA_QUERY, requested=0, status='NO_QUARANTINE_IN_SCOPE',
                    clearance_authorized=False)
    where = 'FLD_AR_ID IN (' + ','.join("'" + s + "'" for s in feature_ids) + ')'
    obj, digest = _read_json(session, FEMA_QUERY, {
        'where': where, 'outFields': 'FLD_AR_ID,FLD_ZONE,ZONE_SUBTY,SFHA_TF,DFIRM_ID',
        'returnGeometry': 'true', 'outSR': '4326', 'f': 'geojson'})
    if obj.get('type') != 'FeatureCollection':
        raise SourceReconciliationError('Unexpected FEMA response type')
    seen = set()
    valid = 0
    reasons = Counter()
    for feature in obj['features']:
        identifier = (feature.get('properties') or {}).get('FLD_AR_ID')
        if identifier not in feature_ids or identifier in seen:
            raise SourceReconciliationError('Missing, mismatched or duplicate FEMA source identity')
        seen.add(identifier)
        try:
            geom = shape(feature.get('geometry'))
        except (TypeError, ValueError, AttributeError, KeyError) as exc:
            raise SourceReconciliationError('Unparseable FEMA source geometry') from exc
        if geom.geom_type not in ('Polygon', 'MultiPolygon') or geom.is_empty:
            reasons['EMPTY_OR_NONPOLYGON'] += 1
        elif geom.is_valid:
            valid += 1
        else:
            # Avoid coordinates in the aggregate report; retain the defect class.
            reasons[explain_validity(geom).split('[')[0].strip()] += 1
    missing = len(set(feature_ids) - seen)
    return dict(source=FEMA_QUERY, requested=len(feature_ids), returned=len(seen),
                valid_current_geometries=valid, invalid_current_geometries=sum(reasons.values()),
                missing_current_features=missing, invalidity_classes=dict(reasons),
                response_sha256=digest,
                status=('VALID_SOURCE_REPLACEMENT_REVIEW_REQUIRED'
                        if valid == len(feature_ids) and not missing
                        else 'UPSTREAM_SOURCE_DEFECT_OR_MISSING_FEATURE'),
                clearance_authorized=False)


def run_report(conn, session):
    straps, feature_ids = read_scope(conn)
    report = dict(checked_at=datetime.now(timezone.utc).isoformat(),
                  project='ltwqgkcblvtscgldxvjw', mode='READ_ONLY',
                  scope=dict(unresolved_parcels=len(straps), quarantined_fema_features=len(feature_ids)),
                  parcel_sources={}, clearance_authorized=False)
    for name, source in PARCEL_SOURCES.items():
        try:
            report['parcel_sources'][name] = check_exact_parcels(session, straps, source)
        except (requests.RequestException, SourceReconciliationError, ValueError) as exc:
            report['parcel_sources'][name] = dict(status='SOURCE_CHECK_FAILED', error_type=type(exc).__name__)
    try:
        report['fema_live_source'] = check_fema_quarantine(session, feature_ids)
    except (requests.RequestException, SourceReconciliationError, ValueError) as exc:
        report['fema_live_source'] = dict(status='SOURCE_CHECK_FAILED', error_type=type(exc).__name__)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args(argv)
    dsn = read_database_dsn()
    if not staging_dsn_is_safe(dsn):
        raise SourceReconciliationError('Approved staging DSN required')
    conn = open_staging_connection(dsn)
    retry = Retry(total=1, connect=1, read=0, backoff_factor=.5,
                  status_forcelist=[429, 502, 503, 504], allowed_methods=['GET'])
    try:
        with requests.Session() as session:
            session.headers['User-Agent'] = 'GodMode-LeeSourceReconciliation/1.0 (read-only)'
            session.mount('https://', HTTPAdapter(max_retries=retry))
            report = run_report(conn, session)
    finally:
        conn.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(report, indent=2))
    return 1 if any(v.get('status') == 'SOURCE_CHECK_FAILED'
                    for v in [*report['parcel_sources'].values(), report['fema_live_source']]) else 0


if __name__ == '__main__':
    raise SystemExit(main())
