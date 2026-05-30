"""
load_pos.py — Load POS transactions CSV into the database.
Run this after docker compose up, before checking conversion metrics.

Usage:
    python load_pos.py --csv ../data/pos_transactions.csv
"""

import csv
import sys
import os
import argparse
import logging

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger(__name__)

sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("DB_PATH", "/data/store_intelligence.db")


def load_pos(csv_path: str):
    from database import get_conn, init_db
    init_db()

    loaded = 0
    skipped = 0

    with open(csv_path, newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    with get_conn() as conn:
        for row in rows:
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO pos_transactions "
                    "(transaction_id, store_id, timestamp, basket_value) VALUES (?,?,?,?)",
                    (
                        row["transaction_id"].strip(),
                        row["store_id"].strip(),
                        row["timestamp"].strip(),
                        float(row["basket_value_inr"]),
                    ),
                )
                loaded += 1
            except Exception as e:
                log.warning(f"Skipped row {row}: {e}")
                skipped += 1

    log.info(f"POS load complete: {loaded} loaded, {skipped} skipped")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", default="../data/pos_transactions.csv")
    args = parser.parse_args()
    load_pos(args.csv)
