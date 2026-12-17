"""Bounded re-verification of existing Lee polygons, without rewriting evidence.

Exact STRAP matching and source polygon validation are shared with acquisition.
Topological equality uses no tolerance and never repairs a polygon. Source
changes and true no-matches remain explicit review holds until a later successful
verification; transient errors cannot erase those contradictory observations.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

import requests
from shapely.geometry import shape

from run_lee_parcel_geometry_worker import (
    GIS_LAYER, GeometryError, _validate_geojson, build_session, fetch_lee_geometry,
    normalize_strap, open_staging_connection,
)
from run_lee_nwi_local_postgis import read_database_dsn

STATUSES=('VERIFIED_CURRENT','SOURCE_CHANGED_REVIEW','NO_CURRENT_MATCH','SOURCE_ERROR')
SELECT_SQL='''SELECT g.parcel_id,g.source_strap,g.source_checked_at,g.polygon_geojson
  FROM god_mode_ops.lee_parcel_geometry_evidence g
  JOIN god_mode_ops.lee_parcel_qualification_screening s USING(parcel_id)
  LEFT JOIN god_mode_ops.lee_geometry_source_refresh r USING(parcel_id)
  WHERE s.county='Lee County'
    AND (r.last_attempt_at IS NULL OR r.last_attempt_at<now()-interval '1 day')
    AND ((r.parcel_id IS NOT NULL AND r.attempted_geometry_version_at<>g.source_checked_at)
      OR r.status IN ('SOURCE_CHANGED_REVIEW','NO_CURRENT_MATCH','SOURCE_ERROR')
      OR coalesce(r.last_verified_at,g.source_checked_at)<now()-%s*interval '1 day')
  ORDER BY r.last_attempt_at ASC NULLS FIRST,g.source_checked_at,g.parcel_id
  LIMIT %s'''

STORE_SQL='''INSERT INTO god_mode_ops.lee_geometry_source_refresh AS prior
  (parcel_id,last_attempt_at,status,last_attempt_status,attempted_geometry_version_at,
   last_verified_at,verified_geometry_version_at,current_source_url,observed_geometry_sha256,error_category)
  VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
  ON CONFLICT(parcel_id) DO UPDATE SET
    last_attempt_at=EXCLUDED.last_attempt_at,
    last_attempt_status=EXCLUDED.last_attempt_status,
    attempted_geometry_version_at=EXCLUDED.attempted_geometry_version_at,
    status=CASE WHEN EXCLUDED.last_attempt_status='SOURCE_ERROR'
      AND prior.status IN ('SOURCE_CHANGED_REVIEW','NO_CURRENT_MATCH')
      THEN prior.status ELSE EXCLUDED.status END,
    last_verified_at=CASE WHEN EXCLUDED.last_attempt_status='SOURCE_ERROR'
      THEN prior.last_verified_at ELSE EXCLUDED.last_verified_at END,
    verified_geometry_version_at=CASE WHEN EXCLUDED.last_attempt_status='SOURCE_ERROR'
      THEN prior.verified_geometry_version_at ELSE EXCLUDED.verified_geometry_version_at END,
    current_source_url=CASE WHEN EXCLUDED.last_attempt_status='SOURCE_ERROR'
      THEN prior.current_source_url ELSE EXCLUDED.current_source_url END,
    observed_geometry_sha256=CASE WHEN EXCLUDED.last_attempt_status='SOURCE_ERROR'
      THEN prior.observed_geometry_sha256 ELSE EXCLUDED.observed_geometry_sha256 END,
    error_category=EXCLUDED.error_category'''


def select_candidates(conn,limit,stale_days):
    if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=1000:
        raise ValueError('limit must be 1..1000')
    if isinstance(stale_days,bool) or not isinstance(stale_days,int) or not 0<=stale_days<=89:
        raise ValueError('stale-days must be 0..89')
    with conn.cursor() as cur:
        cur.execute(SELECT_SQL,(stale_days,limit))
        rows=[dict(zip(('parcel_id','source_strap','geometry_version_at','polygon_geojson'),r))
              for r in cur.fetchall()]
    conn.rollback()  # No database transaction is held open across HTTP.
    return rows


def verify_candidate(session,candidate,fetch=fetch_lee_geometry):
    """Return a source observation; only a current valid equal polygon renews proof."""
    if normalize_strap(candidate['parcel_id'])!=candidate['source_strap']:
        raise GeometryError('Stored source identity is inconsistent')
    _validate_geojson(candidate['polygon_geojson'])
    evidence=fetch(session,candidate['parcel_id'])
    if evidence is None:
        return dict(status='NO_CURRENT_MATCH',source_url=GIS_LAYER+'/query',geometry_hash=None)
    # Do not let an unexpected redirect establish official source provenance.
    parsed=urlsplit(evidence['source_url'])
    if (parsed.scheme!='https' or parsed.hostname!='gismapserver.leegov.com'
        or parsed.port not in (None,443) or parsed.username or parsed.password
        or parsed.path!=urlsplit(GIS_LAYER).path+'/query'):
        raise GeometryError('Current source URL is not the pinned official Lee query')
    if evidence.get('source_strap')!=candidate['source_strap']:
        raise GeometryError('Current source identity is inconsistent')
    _validate_geojson(evidence['polygon_geojson'])
    current=shape(evidence['polygon_geojson'])
    unchanged=shape(candidate['polygon_geojson']).equals(current)
    return dict(status='VERIFIED_CURRENT' if unchanged else 'SOURCE_CHANGED_REVIEW',
                source_url=evidence['source_url'],geometry_hash=hashlib.sha256(current.wkb).hexdigest())


def error_observation(exc):
    if isinstance(exc,requests.Timeout):category='source_timeout'
    elif isinstance(exc,requests.RequestException):category='source_transport'
    elif isinstance(exc,(GeometryError,ValueError)):category='source_validation'
    else:raise exc
    return dict(status='SOURCE_ERROR',source_url=None,geometry_hash=None,error_category=category)


def store_observation(conn,candidate,observation,checked_at=None):
    checked_at=checked_at or datetime.now(timezone.utc)
    status=observation['status']
    if status not in STATUSES:
        raise ValueError('Unknown geometry source observation')
    try:
        with conn.cursor() as cur:
            cur.execute('''SELECT source_checked_at FROM god_mode_ops.lee_parcel_geometry_evidence
                WHERE parcel_id=%s FOR SHARE''',(candidate['parcel_id'],))
            version=cur.fetchone()
            if not version or version[0]!=candidate['geometry_version_at']:
                # Do not attach a comparison made against an obsolete geometry.
                conn.rollback()
                raise GeometryError('Stored geometry version changed during verification')
            verified=status=='VERIFIED_CURRENT'
            cur.execute(STORE_SQL,(candidate['parcel_id'],checked_at,status,status,
                candidate['geometry_version_at'],checked_at if verified else None,
                candidate['geometry_version_at'] if verified else None,
                observation.get('source_url'),observation.get('geometry_hash'),
                observation.get('error_category')))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def run(conn,session,limit=1000,stale_days=45,write=False,delay=.25):
    if delay<0 or delay>10:
        raise ValueError('delay must be 0..10 seconds')
    candidates=select_candidates(conn,limit,stale_days)
    counts=dict.fromkeys(STATUSES,0)
    persisted=0
    for candidate in candidates:
        try:
            observation=verify_candidate(session,candidate)
        except (requests.RequestException,GeometryError,ValueError) as exc:
            observation=error_observation(exc)
        counts[observation['status']]+=1
        if write:
            store_observation(conn,candidate,observation)
            persisted+=1
        if delay:
            time.sleep(delay)
    return dict(project='ltwqgkcblvtscgldxvjw',checked_at=datetime.now(timezone.utc).isoformat(),
        attempted=len(candidates),persisted=persisted,dry_run=not write,counts=counts,
        original_geometry_rewritten=0,overlay_versions_changed=0,outreach_sent=0,crm_exports=0,
        execution_status='COMPLETED' if counts['SOURCE_ERROR']==0 else 'BLOCKED_SOURCE_ERRORS')


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write',action='store_true')
    parser.add_argument('--limit',type=int,default=1000)
    parser.add_argument('--stale-days',type=int,default=45)
    parser.add_argument('--delay',type=float,default=.25)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv)
    conn=None
    try:
        conn=open_staging_connection(read_database_dsn())
        if not args.write:
            conn.set_session(readonly=True)
        with build_session() as session:
            report=run(conn,session,args.limit,args.stale_days,args.write,args.delay)
        code=0 if report['execution_status']=='COMPLETED' else 1
    except Exception as exc:
        report=dict(execution_status='BLOCKED_GEOMETRY_SOURCE_REFRESH',error_type=type(exc).__name__,
            original_geometry_rewritten=0,overlay_versions_changed=0,outreach_sent=0,crm_exports=0)
        code=1
    finally:
        if conn is not None:conn.close()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report,indent=2))
    return code


if __name__=='__main__':
    raise SystemExit(main())
