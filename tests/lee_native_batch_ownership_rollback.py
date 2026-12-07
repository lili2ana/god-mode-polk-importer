"""Live staging-only rollback proof for native appraiser batch/row ownership.

Run directly after the native-source manifest migration. Every parcel, source
batch and row below is synthetic and remains in one rollback-only transaction.
No HTTP requests or outbound actions are performed.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from lee_appraiser_native import MONTHLY_URL
from run_lee_master_screening import staging_dsn_is_safe
from run_lee_native_sources import store_appraiser
from run_lee_nwi_local_postgis import open_staging_connection, read_database_dsn

NATIVE_MODE = 'LEE_APPRAISER_NATIVE_DUAL_ROLL_V1'


class RollbackOnlyConnection:
    """Let the real importer execute SQL while suppressing its final commit."""
    def __init__(self, connection):
        self.connection = connection
        self.commit_attempts = 0

    def cursor(self, *args, **kwargs):
        return self.connection.cursor(*args,**kwargs)

    def commit(self):
        self.commit_attempts += 1


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def scalar(cur, sql, params=()):
    cur.execute(sql,params)
    return cur.fetchone()[0]


def row(cur, parcel_id):
    cur.execute('SELECT to_jsonb(o) FROM god_mode_ops.lee_verified_owner_valuation o WHERE parcel_id=%s',
                (parcel_id,))
    found = cur.fetchone()
    return found[0] if found else None


def batch(cur, batch_id):
    cur.execute('SELECT to_jsonb(b) FROM god_mode_ops.lee_appraiser_import_batches b WHERE batch_id=%s',
                (batch_id,))
    return cur.fetchone()[0]


def record(parcel_id, owner='SYNTHETIC NATIVE OWNER', value='20000.00'):
    return dict(normalized_strap=parcel_id,owner_name=owner,site_address='SYNTHETIC LEHIGH ACRES',
                just_value=value,valuation_year=datetime.now(timezone.utc).year,
                appraiser_source_reconciled=True)


def manifest(digest):
    now = datetime.now(timezone.utc)
    return dict(monthly=dict(archive_sha256=digest,source_export_date=now.date().isoformat(),
                             source_rows=4),annual=dict(valuation_year=now.year),
                synthetic_rollback_fixture=True)


def run_checks(conn):
    """Real SQL calls and assertions; caller must roll back the whole transaction."""
    proxy = RollbackOnlyConnection(conn)
    ids = {kind:'Z'+uuid4().hex[:16].upper() for kind in ('manual','legacy','native','keeper')}
    digests = {kind:hashlib.sha256(uuid4().bytes).hexdigest() for kind in ('manual','legacy','native','replacement')}
    batch_ids = {}
    now = datetime.now(timezone.utc)
    with conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout='60s'")
        cur.execute("SET LOCAL lock_timeout='5s'")
        cur.execute("SET LOCAL god_mode.staging_project='ltwqgkcblvtscgldxvjw'")
        cur.execute("SET LOCAL god_mode.writes_enabled='0'")
        require(scalar(cur,'SELECT current_database()')=='postgres','Unexpected staging database')
        require(scalar(cur,'SELECT count(*) FROM god_mode_ops.lee_parcel_qualification_screening WHERE parcel_id=ANY(%s)',
                       (list(ids.values()),))==0,'Synthetic parcel identity collision')
        require(scalar(cur,'SELECT count(*) FROM god_mode_ops.lee_appraiser_import_batches WHERE archive_sha256=ANY(%s)',
                       (list(digests.values()),))==0,'Synthetic source hash collision')
        for parcel_id in ids.values():
            cur.execute("INSERT INTO god_mode_ops.lee_parcel_qualification_screening(parcel_id,county) VALUES(%s,'Lee County')",
                        (parcel_id,))
        for kind in ('manual','legacy'):
            source_manifest = {'mode':'OPERATOR_APPROVED_SOURCE','reviewer':'SYNTHETIC'} if kind=='manual' else {}
            cur.execute('''INSERT INTO god_mode_ops.lee_appraiser_import_batches
              (source_url,archive_sha256,report_date,valuation_year,row_count,validation_status,source_manifest)
              VALUES(%s,%s,%s,%s,1,%s,%s::jsonb) RETURNING batch_id''',
              (MONTHLY_URL,digests[kind],now.date(),now.year,
               'VERIFIED_SOURCE' if kind=='manual' else 'PENDING_PROVENANCE_REVIEW',json.dumps(source_manifest)))
            batch_ids[kind] = cur.fetchone()[0]
            cur.execute('''INSERT INTO god_mode_ops.lee_verified_owner_valuation
              (parcel_id,owner_name,current_site_address,appraiser_just_value_usd,valuation_year,
               source_authority,source_url,source_checked_at,verification_status,verified_at,import_batch_id)
              VALUES(%s,%s,'SYNTHETIC LEHIGH ACRES',10000,%s,'LEE_PROPERTY_APPRAISER',%s,%s,%s,%s,%s)''',
              (ids[kind],'SYNTHETIC '+kind.upper()+' OWNER',now.year,MONTHLY_URL,now,
               'VERIFIED_SOURCE' if kind=='manual' else 'REVIEW_REQUIRED',
               now if kind=='manual' else None,batch_ids[kind]))
        protected_rows = {kind:row(cur,ids[kind]) for kind in ('manual','legacy')}
        protected_batches = {kind:batch(cur,batch_ids[kind]) for kind in ('manual','legacy')}

        # Both explicit manual ownership and a legacy empty manifest block a
        # same-hash import before its owner row or batch metadata can change.
        for kind in ('manual','legacy'):
            try:
                store_appraiser(proxy,[record(ids[kind])],manifest(digests[kind]),[ids[kind]])
            except ValueError as exc:
                require('separate review ownership' in str(exc),'Unexpected same-hash denial')
            else:
                raise AssertionError('Same-hash separate ownership was taken over')
            require(row(cur,ids[kind])==protected_rows[kind],'Protected owner row changed after same-hash denial')
            require(batch(cur,batch_ids[kind])==protected_batches[kind],'Protected source batch metadata changed')

        targets = list(ids.values())
        native_records = [record(ids['native']),record(ids['keeper']),record(ids['manual']),record(ids['legacy'])]
        result = store_appraiser(proxy,native_records,manifest(digests['native']),targets)
        require(result['stored_verified']==2,'Native import did not preserve separately owned owner rows')
        native_before = row(cur,ids['native'])
        keeper_before = row(cur,ids['keeper'])
        require(native_before['verification_status']=='VERIFIED_SOURCE','Native row failed initial verification')
        for _ in range(2):
            store_appraiser(proxy,[record(ids['native'],'SYNTHETIC UPDATED OWNER','25000.00'),
                                    record(ids['keeper'])],manifest(digests['native']),targets)
        require(scalar(cur,'SELECT count(*) FROM god_mode_ops.lee_appraiser_import_batches WHERE archive_sha256=%s',
                       (digests['native'],))==1,'Repeated native import created duplicate batches')
        require(scalar(cur,'SELECT count(*) FROM god_mode_ops.lee_verified_owner_valuation WHERE parcel_id=ANY(%s)',
                       (targets,))==4,'Repeated native import duplicated or removed owner rows')
        native_after = row(cur,ids['native'])
        require(native_after['owner_name']=='SYNTHETIC UPDATED OWNER' and
                str(native_after['appraiser_just_value_usd']) in ('25000.0','25000.00','25000'),
                'Native-owned row did not update')
        require(native_after['import_batch_id']==native_before['import_batch_id'],'Native idempotency changed its batch identity')

        # A complete new source still verifies one target but no longer matches
        # another. Only the managed missing row may lose source verification.
        result = store_appraiser(proxy,[record(ids['keeper'])],manifest(digests['replacement']),targets)
        require(result['stored_verified']==1,'Replacement snapshot lost its surviving native target')
        require(row(cur,ids['native'])['verification_status']=='REJECTED_SOURCE','Missing native row stayed verified')
        require(row(cur,ids['native'])['verified_at'] is None,'Missing native row kept its verification timestamp')
        require(row(cur,ids['keeper'])['verification_status']=='VERIFIED_SOURCE','Surviving native row was not restored')

        # Complete source validation with zero reconciled targets must revoke all
        # native rows, rather than leave yesterday's verified records active.
        result = store_appraiser(proxy,[],manifest(digests['replacement']),targets)
        require(result['stored_verified']==0,'All-missing snapshot retained a current native verification')
        require(row(cur,ids['keeper'])['verification_status']=='REJECTED_SOURCE','All-missing snapshot did not revoke managed rows')
        for kind in ('manual','legacy'):
            require(row(cur,ids[kind])==protected_rows[kind],'Native refresh changed a protected owner row')
            require(batch(cur,batch_ids[kind])==protected_batches[kind],'Native refresh changed a protected source batch')
    require(proxy.commit_attempts==5,'Unexpected native commit invocation count')
    return ids,digests,dict(same_hash_ownership_denials=2,native_updates_idempotent=True,
                           missing_native_rows_revoked=True,all_missing_native_rows_revoked=True,
                           separate_owner_rows_preserved=2)


def main():
    dsn = read_database_dsn()
    if not staging_dsn_is_safe(dsn):
        raise ValueError('Strict approved staging DSN required')
    conn = open_staging_connection(dsn)
    ids = digests = None
    try:
        conn.set_session(isolation_level='REPEATABLE READ',readonly=False,autocommit=False)
        try:
            ids,digests,result = run_checks(conn)
        finally:
            conn.rollback()
        with conn.cursor() as cur:
            require(scalar(cur,'SELECT count(*) FROM god_mode_ops.lee_parcel_qualification_screening WHERE parcel_id=ANY(%s)',
                           (list(ids.values()),))==0,'Rollback left synthetic parcel fixtures behind')
            require(scalar(cur,'SELECT count(*) FROM god_mode_ops.lee_appraiser_import_batches WHERE archive_sha256=ANY(%s)',
                           (list(digests.values()),))==0,'Rollback left synthetic batch fixtures behind')
            require(scalar(cur,'SELECT count(*) FROM god_mode_ops.lee_verified_owner_valuation WHERE parcel_id=ANY(%s)',
                           (list(ids.values()),))==0,'Rollback left synthetic owner fixtures behind')
        conn.rollback()
        print(json.dumps(dict(result,rollback_verified=True,outreach_sent=0),sort_keys=True))
    finally:
        conn.rollback()
        conn.close()


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        # No DSNs, SQL parameters, actual owner rows or server exception text.
        print('Native batch rollback regression failed: '+type(exc).__name__,file=sys.stderr)
        raise SystemExit(1)
