"""
database.py — SQLite database setup and connection management.
"""

import sqlite3
import logging
import os
from contextlib import contextmanager

log = logging.getLogger(__name__)

DB_PATH = os.environ.get("DB_PATH", "/data/store_intelligence.db")


def init_db():
    """Create tables if they don't exist."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS events (
                event_id     TEXT PRIMARY KEY,
                store_id     TEXT NOT NULL,
                camera_id    TEXT NOT NULL,
                visitor_id   TEXT NOT NULL,
                event_type   TEXT NOT NULL,
                timestamp    TEXT NOT NULL,
                zone_id      TEXT,
                dwell_ms     INTEGER DEFAULT 0,
                is_staff     INTEGER DEFAULT 0,
                confidence   REAL DEFAULT 1.0,
                queue_depth  INTEGER,
                sku_zone     TEXT,
                session_seq  INTEGER DEFAULT 0,
                ingested_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE INDEX IF NOT EXISTS idx_events_store_ts
                ON events(store_id, timestamp);
            CREATE INDEX IF NOT EXISTS idx_events_visitor
                ON events(visitor_id, store_id);
            CREATE INDEX IF NOT EXISTS idx_events_type
                ON events(event_type, store_id);
            CREATE INDEX IF NOT EXISTS idx_events_zone
                ON events(zone_id, store_id);

            CREATE TABLE IF NOT EXISTS pos_transactions (
                transaction_id  TEXT PRIMARY KEY,
                store_id        TEXT NOT NULL,
                timestamp       TEXT NOT NULL,
                basket_value    REAL DEFAULT 0.0
            );

            CREATE INDEX IF NOT EXISTS idx_pos_store_ts
                ON pos_transactions(store_id, timestamp);
        """)
    log.info(f"Database initialised at {DB_PATH}")


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def check_db_health() -> bool:
    try:
        with get_conn() as conn:
            conn.execute("SELECT 1")
        return True
    except Exception as e:
        log.error(f"DB health check failed: {e}")
        return False
