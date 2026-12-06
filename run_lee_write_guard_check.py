"""Test deployed staging guards with rollback, using the established staging DSN."""
import os
from pathlib import Path
import subprocess

from run_lee_master_screening import staging_dsn_is_safe


def check(env=None, run=subprocess.run):
    env = dict(os.environ if env is None else env)
    dsn = env.get('STAGING_SUPABASE_DB_URL', '')
    if not staging_dsn_is_safe(dsn):
        raise ValueError('Approved staging DSN required')
    # libpq accepts a URI through PGDATABASE; keep it out of command arguments/logs.
    child = {k: v for k, v in env.items() if not k.startswith('PG')}
    child['PGDATABASE'] = dsn
    child['PGSSLMODE'] = 'verify-full' if env.get('PGSSLROOTCERT') else 'require'
    if env.get('PGSSLROOTCERT'):
        child['PGSSLROOTCERT'] = env['PGSSLROOTCERT']
    child['PGCONNECT_TIMEOUT'] = '12'
    result = run(['psql', '-X', '-v', 'ON_ERROR_STOP=1', '-Atqc',
                  'SELECT current_database()'], env=child, check=True,
                 capture_output=True, text=True)
    if result.stdout.strip() != 'postgres':
        raise ValueError('Unexpected staging database')
    script = Path(__file__).parent / 'tests/lee_county_write_guard_negative.sql'
    # Exercise deployed definitions; never overwrite routines on a daily check.
    run(['psql', '-X', '-v', 'ON_ERROR_STOP=1', '-v', 'guard_test_isolated=1',
         '-v', 'guard_test_project_ref=ltwqgkcblvtscgldxvjw', '-f', str(script)],
        env=child, check=True)


if __name__ == '__main__':
    check()
