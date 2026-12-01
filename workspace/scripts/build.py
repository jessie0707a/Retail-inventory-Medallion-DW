"""Build the PetHaven demo database from scratch.

Recreates the database pethaven_demo on the database server, creates the
three source schemas, the ETL layer and the warehouse, and loads the sample
data through the sources (so the ETL integrates it). Safe to rerun: it always
starts from an empty database.

Usage (from the repository root)
    docker compose exec python python /workspace/scripts/build.py
"""

from __future__ import annotations

import sys

import pethaven_db as db


def main() -> int:
    print(f"Building {db.DEMO_DATABASE} ...")
    db.build_database(db.DEMO_DATABASE)
    conn = db.connect()
    try:
        print()
        db.print_table(*db.query(conn, """
            SELECT 'stores' AS item, count(*) FROM store_ops.store
            UNION ALL SELECT 'items in store catalogue', count(*) FROM store_ops.product
            UNION ALL SELECT 'items on warehouse product list', count(*) FROM etl.item_list
            UNION ALL SELECT 'source records extracted to staging', count(*) FROM etl.v_staging
            UNION ALL SELECT 'stock events loaded into warehouse', count(*) FROM dw.fact_stock_event
            UNION ALL SELECT 'source records rejected by ETL', count(*) FROM etl.v_data_quality
            UNION ALL SELECT 'ETL runs', count(*) FROM etl.etl_run
            UNION ALL SELECT 'store/product pairs not reconciled', count(*) FROM dw.rpt_reconciliation WHERE status <> 'match'"""))
    finally:
        conn.close()
    print(f"\nDone. Try: python /workspace/scripts/demo.py report all")
    return 0


if __name__ == "__main__":
    sys.exit(main())
