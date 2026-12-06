"""Test deployed staging guards with rollback, using the established staging DSN."""
import os
from pathlib import Path
import subprocess
from urllib.parse import unquote, urlsplit

from run_lee_master_screening import staging_dsn_is_safe


def check(env=None, run=subprocess.run):
    env = dict(os.environ if env is None else env)
    dsn = env.get('STAGING_SUPABASE_DB_URL', '')
    if not staging_dsn_is_safe(dsn):
        raise ValueError('Approved staging DSN required')
    # Supply explicit libpq fields; PGDATABASE alone does not expand URI defaults.
    parts = urlsplit(dsn)
    if unquote(parts.path.lstrip('/')) != 'postgres':
        raise ValueError('Unexpected staging database')
    child = {k: v for k, v in env.items() if not k.startswith('PG')}
    child.update(PGHOST=parts.hostname, PGPORT=str(parts.port or 5432),
                 PGDATABASE='postgres', PGUSER=unquote(parts.username or ''),
                 PGPASSWORD=unquote(parts.password or ''))
    child['PGSSLMODE'] = 'verify-full' if env.get('PGSSLROOTCERT') else 'require'
    if env.get('PGSSLROOTCERT'):
        child['PGSSLROOTCERT'] = env['PGSSLROOTCERT']
    child['PGCONNECT_TIMEOUT'] = '12'
    try:
        result = run(['psql', '-X', '-v', 'ON_ERROR_STOP=1', '-Atqc',
                      'SELECT current_database()'], env=child, check=True,
                     capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or '').lower()
        category = next((label for needle, label in (
            ('password authentication failed', 'authentication'),
            ('certificate', 'tls_certificate'), ('could not translate', 'dns'),
            ('timeout', 'timeout')) if needle in detail), 'connection')
        raise RuntimeError('Staging preflight failed: ' + category) from None
    if result.stdout.strip() != 'postgres':
        raise ValueError('Unexpected staging database')
    script = Path(__file__).parent / 'tests/lee_county_write_guard_negative.sql'
    # Exercise deployed definitions; never overwrite routines on a daily check.
    run(['psql', '-X', '-v', 'ON_ERROR_STOP=1', '-v', 'guard_test_isolated=1',
         '-v', 'guard_test_project_ref=ltwqgkcblvtscgldxvjw', '-f', str(script)],
        env=child, check=True)


if __name__ == '__main__':
    check()
