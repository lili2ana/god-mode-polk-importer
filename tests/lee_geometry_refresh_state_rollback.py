"""Exercise the real geometry-proof upsert; every change rolls back."""
import json
from datetime import timedelta
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from run_lee_geometry_source_refresh import GeometryError,select_candidates,store_observation
from run_lee_nwi_local_postgis import open_staging_connection,read_database_dsn


class RollbackOnly:
    def __init__(self,conn):self.conn=conn
    def cursor(self):return self.conn.cursor()
    def commit(self):pass
    def rollback(self):pass


def require(value,message):
    if not value:raise AssertionError(message)


def read_state(conn,parcel):
    with conn.cursor() as cur:
        cur.execute('SELECT to_jsonb(r) FROM god_mode_ops.lee_geometry_source_refresh r WHERE parcel_id=%s',(parcel,))
        row=cur.fetchone()
        return row[0] if row else None


def fingerprints(conn,parcel):
    with conn.cursor() as cur:
        cur.execute('''SELECT
          (SELECT md5(to_jsonb(g)::text) FROM god_mode_ops.lee_parcel_geometry_evidence g WHERE parcel_id=%s),
          (SELECT md5(to_jsonb(p)::text) FROM god_mode_ops.lee_parcel_geometry_postgis p WHERE parcel_id=%s),
          (SELECT md5(to_jsonb(f)::text) FROM god_mode_ops.lee_parcel_fema_intersections f WHERE parcel_id=%s),
          (SELECT md5(to_jsonb(n)::text) FROM god_mode_ops.lee_parcel_nwi_intersections n WHERE parcel_id=%s)''',
          (parcel,parcel,parcel,parcel))
        return cur.fetchone()


def run(conn):
    proxy=RollbackOnly(conn)
    conn.set_session(isolation_level='REPEATABLE READ',readonly=False)
    try:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout='45s'")
            cur.execute("SET LOCAL lock_timeout='5s'")
            cur.execute('''SELECT parcel_id,source_strap,source_checked_at,polygon_geojson
              FROM god_mode_ops.lee_parcel_geometry_evidence ORDER BY parcel_id LIMIT 1''')
            row=cur.fetchone()
            require(row is not None,'Existing geometry required')
            candidate=dict(zip(('parcel_id','source_strap','geometry_version_at','polygon_geojson'),row))
            parcel=row[0]
            cur.execute('SELECT now()'); checked=cur.fetchone()[0]
        before=read_state(conn,parcel); original=fingerprints(conn,parcel)
        for status in ('VERIFIED_CURRENT','SOURCE_CHANGED_REVIEW','SOURCE_ERROR',
                       'NO_CURRENT_MATCH','SOURCE_ERROR','VERIFIED_CURRENT','SOURCE_ERROR'):
            store_observation(proxy,candidate,dict(status=status,
              source_url='https://gismapserver.leegov.com/synthetic-rollback-only',
              geometry_hash='a'*64,error_category='source_transport' if status=='SOURCE_ERROR' else None),checked)
            state=read_state(conn,parcel)
            if status=='SOURCE_ERROR':
                expected={'SOURCE_CHANGED_REVIEW':'SOURCE_CHANGED_REVIEW',
                          'NO_CURRENT_MATCH':'NO_CURRENT_MATCH','VERIFIED_CURRENT':'SOURCE_ERROR'}[previous]
                require(state['status']==expected,'Transient failure erased prior source state')
                require(state['last_attempt_status']=='SOURCE_ERROR','Failed attempt not recorded')
            else:
                require(state['status']==status,'Upsert status differs from observation')
            adverse=state['status'] in ('SOURCE_CHANGED_REVIEW','NO_CURRENT_MATCH')
            require((state['last_verified_at'] is None)==adverse,'Verification proof was revived or lost')
            with conn.cursor() as cur:
                cur.execute('SELECT geometry_verified FROM god_mode_ops.v_lee_master_screening_source WHERE parcel_id=%s',(parcel,))
                require(cur.fetchone()[0] is (not adverse),'Master view did not follow durable geometry hold')
            require(fingerprints(conn,parcel)==original,'Geometry or overlays changed during verification')
            previous=state['status'] if state['status']!='SOURCE_ERROR' else 'VERIFIED_CURRENT'
        preserved=read_state(conn,parcel)
        obsolete=dict(candidate,geometry_version_at=candidate['geometry_version_at']-timedelta(seconds=1))
        try:
            store_observation(proxy,obsolete,dict(status='VERIFIED_CURRENT'),checked)
        except GeometryError:pass
        else:raise AssertionError('A proof attached to an obsolete geometry version')
        require(read_state(conn,parcel)==preserved,'Version-race refusal changed source proof')
        require(parcel not in [r['parcel_id'] for r in select_candidates(proxy,1000,0)],
                'Recent attempt did not move out of the eligible batch')
    finally:
        conn.rollback()
    try:
        require(read_state(conn,parcel)==before,'Rollback did not restore the original refresh record')
        require(fingerprints(conn,parcel)==original,'Rollback did not preserve original geometry/overlays')
    finally:
        conn.rollback()
    return dict(result='PASS',durable_source_holds=True,version_race_rejected=True,
                recent_attempt_excluded=True,geometry_and_overlays_unchanged=True,
                rollback_verified=True,outreach_sent=0)


if __name__=='__main__':
    conn=None
    try:
        conn=open_staging_connection(read_database_dsn())
        print(json.dumps(run(conn),sort_keys=True))
    except Exception as exc:
        print('Geometry state regression blocked: '+type(exc).__name__,file=sys.stderr)
        raise SystemExit(1)
    finally:
        if conn is not None:conn.close()
