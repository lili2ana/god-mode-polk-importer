"""Read-only staging identity and write-guard checks for GitHub Actions."""

import os
import re
import ssl
import sys

import psycopg2
from psycopg2.extensions import parse_dsn

from run_lee_master_screening import PROJECT


POOLER_HOST = 'aws-0-us-east-1.pooler.supabase.com'
BACKEND_ROLE = 'postgres'
CONNECTION_KEYS = {'host', 'port', 'dbname', 'user', 'password', 'sslmode'}
PROHIBITED_FLAGS = ('rolsuper', 'rolbypassrls', 'rolcreaterole', 'rolcreatedb')
SESSION_SQL = """
    SELECT pg_catalog.current_database(), current_user, session_user,
           pg_catalog.current_setting('transaction_isolation'),
           pg_catalog.current_setting('transaction_read_only'),
           pg_catalog.current_setting('god_mode.writes_enabled', true),
           pg_catalog.pg_backend_pid(), pg_catalog.pg_current_snapshot()::text
"""
ROLE_SQL = """
    SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb
    FROM pg_catalog.pg_roles
    WHERE rolname IN (current_user, session_user)
"""
GUARD_SQL = """
    SELECT target.signature, proc.prosrc, pg_catalog.has_function_privilege(proc.oid, 'EXECUTE')
    FROM pg_catalog.unnest(%s::text[]) WITH ORDINALITY AS target(signature, position)
    LEFT JOIN pg_catalog.pg_proc proc ON proc.oid = pg_catalog.to_regprocedure(target.signature)
    ORDER BY target.position
"""
GUARD_SIGNATURES = (
    'god_mode_ops.require_db_writes_enabled()',
    'god_mode_ops.run_lee_gis_queue(integer,boolean)',
    'god_mode_ops.run_county_automation(integer,boolean)',
    'god_mode_ops.run_county_gis_queue(text,integer,boolean)',
    'god_mode_ops.refresh_county_qualification()',
    'god_mode_ops.materialize_county_qualified_leads()',
)
GUARD_BODY = """
    BEGIN
        IF current_setting('god_mode.writes_enabled', true) IS DISTINCT FROM '1' THEN
            RAISE EXCEPTION 'Database writes are currently disabled' USING ERRCODE = '55000';
        END IF;
    END;
"""
GUARD_ENTRY = re.compile(
    r'\bbegin\s+perform\s+god_mode_ops\.require_db_writes_enabled\s*\(\s*\)\s*;',
    re.IGNORECASE,
)


class PreflightError(Exception):
    """A credential-free diagnostic that can be printed in Actions."""


def validate_dsn(dsn):
    if not dsn.startswith(('postgresql://', 'postgres://')):
        raise PreflightError('missing or invalid staging database URL')
    try:
        fields = parse_dsn(dsn)
    except psycopg2.Error:
        raise PreflightError('invalid staging database URL') from None
    if (
        fields.keys() - CONNECTION_KEYS
        or fields.get('host') != POOLER_HOST
        or fields.get('port', '5432') not in {'5432', '6543'}
        or fields.get('dbname') != 'postgres'
        or fields.get('user') != f'{BACKEND_ROLE}.{PROJECT}'
        or not fields.get('password')
        or fields.get('sslmode', 'require') not in {'require', 'verify-full'}
    ):
        raise PreflightError('staging pooler identity or connection options rejected')
    return fields.get('port', '5432')


def check_transaction(conn):
    # Use explicit transaction commands. In autocommit mode psycopg2 does not
    # prepend an implicit BEGIN or change the isolation sent to the pooler.
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute('BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
        try:
            cur.execute(SESSION_SQL)
            session = cur.fetchone()
            if not session or session[:3] != ('postgres', BACKEND_ROLE, BACKEND_ROLE):
                raise PreflightError('unexpected database, effective role, or session role')
            if session[3:5] != ('repeatable read', 'on'):
                raise PreflightError('pooler did not honor repeatable-read, read-only transaction')
            if session[5] == '1':
                raise PreflightError('database write guard was already enabled in this session')

            cur.execute(ROLE_SQL)
            roles = cur.fetchall()
            if len(roles) != 1 or roles[0][0] != BACKEND_ROLE:
                raise PreflightError('authenticated database role missing from pg_roles')
            excessive = [flag for flag, enabled in zip(PROHIBITED_FLAGS, roles[0][1:]) if enabled]
            if excessive:
                raise PreflightError('prohibited database role attributes: ' + ', '.join(excessive))

            cur.execute(SESSION_SQL)
            if cur.fetchone() != session:
                raise PreflightError('pooler did not preserve the transaction session and snapshot')

            # Check GIS and automation routines in catalogs only. A missing
            # guard could otherwise let them make external requests before DML.
            cur.execute(GUARD_SQL, (list(GUARD_SIGNATURES),))
            routines = cur.fetchall()
            if (
                tuple(row[0] for row in routines) != GUARD_SIGNATURES
                or any(not body or not executable for _, body, executable in routines)
            ):
                raise PreflightError('required staging guard routine missing or inaccessible')
            if ''.join(routines[0][1].split()) != ''.join(GUARD_BODY.split()):
                raise PreflightError('deployed write guard helper definition is unexpected')
            if any(not GUARD_ENTRY.search(body) for _, body, _ in routines[1:]):
                raise PreflightError('a deployed routine lacks the expected write guard entry')

            try:
                cur.execute('SELECT god_mode_ops.require_db_writes_enabled()')
            except psycopg2.Error as exc:
                if exc.pgcode != '55000' or exc.diag.message_primary != 'Database writes are currently disabled':
                    raise PreflightError('write guard helper returned an unexpected result') from None
            else:
                raise PreflightError('write guard helper did not block execution')
        finally:
            cur.execute('ROLLBACK')


def main():
    dsn = os.environ.get('STAGING_SUPABASE_DB_URL', '')
    try:
        port = validate_dsn(dsn)
        # libpq may take connection settings from a named service even when they
        # were absent from the URL. Require a self-contained connection target.
        if os.environ.get('PGSERVICE') or os.environ.get('PGSERVICEFILE'):
            raise PreflightError('libpq service overrides are prohibited')
        ca = os.environ.get('PGSSLROOTCERT') or ssl.get_default_verify_paths().cafile
        if not ca:
            raise PreflightError('trusted TLS root certificate is unavailable')
        try:
            conn = psycopg2.connect(
                dsn, port=port, hostaddr='', options='', sslmode='verify-full', sslrootcert=ca,
                gssencmode='disable', connect_timeout=12,
            )
        except psycopg2.Error:
            raise PreflightError('staging authentication or TLS connection failed') from None
        try:
            if not conn.info.ssl_in_use:
                raise PreflightError('staging TLS is not active')
            check_transaction(conn)
        finally:
            conn.close()
    except PreflightError as exc:
        print(f'BLOCKED: {exc}', file=sys.stderr)
        return 2
    except (psycopg2.Error, OSError):
        print('BLOCKED: staging read-only preflight could not complete', file=sys.stderr)
        return 2

    print('PASS: staging pooler authenticated; session roles, privilege limits, and read-only isolation verified')
    print('PASS: write guard helper blocked execution; five guarded routine definitions verified; transaction rolled back')
    return 0


if __name__ == '__main__':
    sys.exit(main())
