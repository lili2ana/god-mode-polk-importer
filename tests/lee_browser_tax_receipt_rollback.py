"""Real staging regression: every source fixture is rolled back, never published.

Run from the repository root with a pinned STAGING_SUPABASE_DB_URL:
  python tests/lee_browser_tax_receipt_rollback.py
This intentionally supplies synthetic provenance only inside one rollback-only
transaction; it never refreshes master screening or invokes lead creation.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from check_lee_browser_tax_receipt import PORTAL, REPORT, check
from run_lee_nwi_local_postgis import open_staging_connection, read_database_dsn


class FixtureReadProxy:
    """Let check() see fixture writes without changing or ending their transaction."""
    def __init__(self,conn):
        self.conn=conn

    def set_session(self,**kwargs):
        if kwargs!={'readonly':True}:
            raise AssertionError('Checker requested unexpected session behavior')

    def cursor(self):
        return self.conn.cursor()

    def rollback(self):
        pass  # The outer fixture owns its only rollback.

    def commit(self):
        raise AssertionError('Read-only checker attempted to commit')


def must_reject(proxy,now,label):
    try:
        check(proxy,now)
    except ValueError:
        return
    raise AssertionError(label+' unexpectedly confirmed ingestion')


def run_fixture(conn,now=None):
    from psycopg2.extras import Json
    if conn.get_transaction_status()!=0:
        raise ValueError('A new idle staging connection is required')
    now=now or datetime.now(timezone.utc)
    year=now.year-1
    batch_id=uuid.uuid4()
    former='Z'*17
    proxy=FixtureReadProxy(conn)
    conn.set_session(isolation_level='REPEATABLE READ',readonly=False)
    try:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout='60s'")
            cur.execute("SELECT parcel_id FROM god_mode_ops.lee_parcel_qualification_screening WHERE county='Lee County' ORDER BY parcel_id")
            targets=[r[0] for r in cur.fetchall()]
            if not targets:
                raise ValueError('Current Lee targets are required for this regression')
            cur.execute('SELECT EXISTS(SELECT 1 FROM god_mode_ops.lee_parcel_qualification_screening WHERE parcel_id=%s)',(former,))
            if cur.fetchone()[0]:
                raise ValueError('Former-scope fixture identity collision')
            digest=hashlib.sha256(batch_id.bytes).hexdigest()
            manifest=dict(mode='GOVHUB_PUBLIC_UI_V1',execution_host='codex_app_browser',portal=PORTAL,
                report_name=REPORT,balance_filter='Unpaid',certificate_filter='Any',deed_filter='Any',
                tax_year=year,completed_at=(now-timedelta(seconds=1)).isoformat(),raw_sha256=digest,
                expected_rows=0,fixture='ROLLBACK_ONLY_NOT_A_REAL_SOURCE')
            cur.execute('''INSERT INTO god_mode_ops.lee_tax_report_import_batches
                (batch_id,source_url,report_generated_date,archive_sha256,row_count,validation_status,source_manifest,loaded_at)
                VALUES(%s::uuid,'https://county-taxes.net/fl-lee/reports',%s,%s,0,'VERIFIED_SOURCE',%s,clock_timestamp())''',
                (str(batch_id),(now-timedelta(seconds=1)).date(),digest,Json(manifest)))
            cur.execute('''INSERT INTO god_mode_ops.lee_tax_report_import_observations
                (batch_id,parcel_id,normalized_strap,tax_year,reported_status,amount_due,delinquent_claimed)
                SELECT %s::uuid,parcel_id,regexp_replace(upper(parcel_id),'[-.[:space:]]','','g'),
                  %s,'UNKNOWN',NULL,false FROM god_mode_ops.lee_parcel_qualification_screening
                WHERE county='Lee County' ''',(str(batch_id),year-1))
        must_reject(proxy,now,'Wrong-year-only target coverage')
        with conn.cursor() as cur:
            cur.execute('UPDATE god_mode_ops.lee_tax_report_import_observations SET tax_year=%s WHERE batch_id=%s::uuid',
                        (year,str(batch_id)))
        result=check(proxy,now)
        if result['targets']!=len(targets) or result['unknown']!=len(targets):
            raise AssertionError('Current-year snapshot failed exact target reconciliation')
        with conn.cursor() as cur:
            cur.execute('''UPDATE god_mode_ops.lee_tax_report_import_observations
                SET normalized_strap=%s WHERE batch_id=%s::uuid AND parcel_id=%s''',
                (former,str(batch_id),targets[0]))
        must_reject(proxy,now,'Normalized STRAP mismatch')
        with conn.cursor() as cur:
            cur.execute('''UPDATE god_mode_ops.lee_tax_report_import_observations
                SET normalized_strap=regexp_replace(upper(parcel_id),'[-.[:space:]]','','g')
                WHERE batch_id=%s::uuid AND parcel_id=%s''',(str(batch_id),targets[0]))
            cur.execute('''INSERT INTO god_mode_ops.lee_tax_report_import_observations
                (batch_id,parcel_id,normalized_strap,tax_year,reported_status,amount_due,delinquent_claimed)
                SELECT batch_id,parcel_id,normalized_strap,%s,'UNKNOWN',NULL,false
                FROM god_mode_ops.lee_tax_report_import_observations
                WHERE batch_id=%s::uuid AND parcel_id=%s AND tax_year=%s''',
                (year-1,str(batch_id),targets[0],year))
        must_reject(proxy,now,'Mixed-year observation for a current target')
        with conn.cursor() as cur:
            cur.execute('DELETE FROM god_mode_ops.lee_tax_report_import_observations WHERE batch_id=%s::uuid AND tax_year<>%s',
                        (str(batch_id),year))
            # A selected batch can retain observations after targets leave scope.
            # The integrity check must inspect these as well, outside the Lee join.
            cur.execute("INSERT INTO god_mode_ops.lee_parcel_qualification_screening(parcel_id,county) VALUES(%s,'Former Scope')",(former,))
            cur.execute('''INSERT INTO god_mode_ops.lee_tax_report_import_observations
                (batch_id,parcel_id,normalized_strap,tax_year,reported_status,delinquent_claimed)
                VALUES(%s::uuid,%s,%s,%s,'UNKNOWN',false)''',(str(batch_id),former,former,year-1))
        must_reject(proxy,now,'Mixed-year observation outside current Lee scope')
        with conn.cursor() as cur:
            cur.execute('UPDATE god_mode_ops.lee_tax_report_import_observations SET tax_year=%s,normalized_strap=%s WHERE batch_id=%s::uuid AND parcel_id=%s',
                        (year,'Y'*17,str(batch_id),former))
        must_reject(proxy,now,'Identity mismatch outside current Lee scope')
    finally:
        conn.rollback()
    conn.set_session(readonly=True)
    try:
        with conn.cursor() as cur:
            cur.execute('''SELECT
                (SELECT count(*) FROM god_mode_ops.lee_tax_report_import_batches WHERE batch_id=%s::uuid),
                (SELECT count(*) FROM god_mode_ops.lee_tax_report_import_observations WHERE batch_id=%s::uuid),
                (SELECT count(*) FROM god_mode_ops.lee_parcel_qualification_screening WHERE parcel_id=%s)''',
                (str(batch_id),str(batch_id),former))
            if cur.fetchone()!=(0,0,0):
                raise AssertionError('Receipt fixture records survived rollback')
    finally:
        conn.rollback()
    return dict(result='PASS',cases=6,targets=len(targets),fixture_batches_remaining=0,
                fixture_observations_remaining=0,fixture_targets_remaining=0,
                outreach_sent=0,crm_exports=0)


if __name__=='__main__':
    conn=None
    try:
        conn=open_staging_connection(read_database_dsn())
        print(json.dumps(run_fixture(conn),sort_keys=True))
    except Exception as exc:
        print('Browser tax receipt regression blocked: '+type(exc).__name__,file=sys.stderr)
        raise SystemExit(1)
    finally:
        if conn is not None:conn.close()
