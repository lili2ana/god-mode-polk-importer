"""Stage held review leads from current source evidence. No CRM export or outreach."""
import argparse
import json
import os
import sys

from run_lee_master_screening import PROJECT, staging_dsn_is_safe


def execute(conn, write=False, limit=100):
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValueError('limit must be 1..1000')
    conn.set_session(isolation_level='REPEATABLE READ', readonly=not write)
    try:
        with conn.cursor() as cur:
            if write:
                cur.execute("SELECT set_config('god_mode.staging_project',%s,true)", (PROJECT,))
                cur.execute("SELECT set_config('god_mode.writes_enabled','1',true)")
                cur.execute('SELECT god_mode_ops.bridge_lee_master_to_held_leads(%s)', (limit,))
                result = cur.fetchone()[0]
            else:
                cur.execute('''SELECT bridge_reason,count(*) FROM god_mode_ops.v_lee_held_lead_source
                    GROUP BY bridge_reason ORDER BY bridge_reason''')
                result = dict(dry_run=True, reasons=dict(cur.fetchall()), outreach_sent=0, crm_exports=0)
        if write:
            conn.commit()
        else:
            conn.rollback()
        return result
    except Exception:
        conn.rollback()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true')
    parser.add_argument('--limit', type=int, default=100)
    args = parser.parse_args()
    dsn = os.getenv('STAGING_SUPABASE_DB_URL','')
    if not staging_dsn_is_safe(dsn):
        raise ValueError('Approved staging-only database URL required')
    import psycopg2
    conn = psycopg2.connect(dsn, connect_timeout=12,
        sslmode='verify-full' if os.getenv('PGSSLROOTCERT') else 'require')
    try:
        print(json.dumps(execute(conn,args.write,args.limit),sort_keys=True))
    finally:
        conn.close()


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Held-lead bridge blocked: '+type(exc).__name__, file=sys.stderr)
        sys.exit(1)
