"""Save aggregate staging execution evidence; never expose parcel or contact data."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from run_lee_nwi_local_postgis import open_staging_connection, read_database_dsn

RELATIONS = (
    'lee_parcel_geometry_postgis', 'lee_parcel_geometry_reconciliation',
    'fema_nfhl_static_datasets', 'fema_nfhl_hazard_polygons', 'fema_nfhl_source_quarantine',
    'lee_parcel_fema_intersections', 'nwi_static_datasets',
    'nwi_wetlands_polygons', 'lee_parcel_nwi_intersections',
    'lee_tax_report_import_observations', 'lee_verified_owner_valuation',
    'lee_verified_title_access', 'lee_master_screening',
    'lee_tax_report_import_batches', 'lee_appraiser_import_batches', 'lee_held_lead_bridge',
    'lee_geometry_source_refresh',
    'lee_distress_candidates', 'lee_recorded_document_intake',
)


def collect(conn):
    conn.set_session(readonly=True)
    with conn.cursor() as cur:
        counts = {}
        for name in RELATIONS:
            cur.execute('SELECT count(*) FROM god_mode_ops.' + name)
            counts[name] = cur.fetchone()[0]
        cur.execute('''SELECT evidence_screening_status,count(*),
            count(*) FILTER (WHERE eligible_for_contact)
            FROM god_mode_ops.lee_master_screening GROUP BY 1 ORDER BY 1''')
        holds = [dict(status=s, parcels=n, eligible=e) for s, n, e in cur.fetchall()]
        cur.execute('''SELECT count(*) FROM god_mode_ops.lee_parcel_geometry_postgis p
            LEFT JOIN god_mode_ops.lee_parcel_fema_intersections f USING(parcel_id)
            LEFT JOIN god_mode_ops.fema_nfhl_static_datasets d ON d.dataset_id=f.local_dataset_id
            WHERE f.parcel_id IS NULL OR d.load_status IS DISTINCT FROM 'VALIDATED' ''')
        missing_fema = cur.fetchone()[0]
        cur.execute('''SELECT count(*) FROM god_mode_ops.lee_parcel_geometry_postgis p
            LEFT JOIN god_mode_ops.v_lee_scoped_nwi_intersections n USING(parcel_id)
            LEFT JOIN god_mode_ops.nwi_static_datasets d ON d.dataset_id=n.dataset_id
            WHERE n.parcel_id IS NULL OR d.load_status IS DISTINCT FROM 'VALIDATED' ''')
        missing_nwi = cur.fetchone()[0]
    conn.rollback()
    complete = counts['lee_parcel_geometry_postgis'] > 0 and missing_fema == missing_nwi == 0
    return dict(checked_at=datetime.now(timezone.utc).isoformat(),
                project='ltwqgkcblvtscgldxvjw', counts=counts, screening=holds,
                missing_fema=missing_fema, missing_nwi=missing_nwi,
                spatial_execution='COMPLETE' if complete else 'BLOCKED_INCOMPLETE_EVIDENCE',
                outreach_authorized=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    conn = open_staging_connection(read_database_dsn())
    try:
        result = collect(conn)
    finally:
        conn.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
