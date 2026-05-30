"""
metrics.py — GET /stores/{store_id}/metrics
Real-time store analytics: unique visitors, conversion rate, avg dwell, queue depth.
"""

import logging
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, HTTPException, Query
from models import StoreMetrics, ZoneDwell
from database import get_conn

log = logging.getLogger(__name__)
router = APIRouter()


@router.get("/stores/{store_id}/metrics", response_model=StoreMetrics)
def get_metrics(
    store_id: str,
    hours: int = Query(default=24, ge=1, le=168, description="Look-back window in hours"),
):
    now = datetime.now(timezone.utc)
    window_start = (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    window_end = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    with get_conn() as conn:
        # ── Unique customer visitors (exclude staff, exclude re-counted re-entries) ──
        unique_visitors_row = conn.execute(
            """
            SELECT COUNT(DISTINCT visitor_id) AS cnt
            FROM events
            WHERE store_id = ?
              AND event_type = 'ENTRY'
              AND is_staff = 0
              AND timestamp BETWEEN ? AND ?
            """,
            (store_id, window_start, window_end),
        ).fetchone()
        unique_visitors = unique_visitors_row["cnt"] if unique_visitors_row else 0

        # ── Conversion rate via billing zone presence + POS transaction window ──
        # A visitor who entered billing zone within 5 min before a POS transaction = converted
        converted_row = conn.execute(
            """
            WITH billing_visitors AS (
                SELECT DISTINCT e.visitor_id, e.timestamp as billing_ts
                FROM events e
                WHERE e.store_id = ?
                  AND e.event_type IN ('ZONE_ENTER', 'ZONE_DWELL')
                  AND e.zone_id LIKE '%BILLING%'
                  AND e.is_staff = 0
                  AND e.timestamp BETWEEN ? AND ?
            ),
            matched AS (
                SELECT DISTINCT bv.visitor_id
                FROM billing_visitors bv
                JOIN pos_transactions pt
                  ON pt.store_id = ?
                  AND pt.timestamp >= bv.billing_ts
                  AND pt.timestamp <= datetime(bv.billing_ts, '+5 minutes')
            )
            SELECT COUNT(*) AS cnt FROM matched
            """,
            (store_id, window_start, window_end, store_id),
        ).fetchone()
        converted = converted_row["cnt"] if converted_row else 0

        conversion_rate = round(converted / unique_visitors, 4) if unique_visitors > 0 else 0.0

        # ── Avg dwell per zone ──────────────────────────────────────────────
        zone_rows = conn.execute(
            """
            SELECT zone_id,
                   AVG(dwell_ms) / 1000.0 AS avg_dwell_sec,
                   COUNT(*) AS visit_count
            FROM events
            WHERE store_id = ?
              AND event_type = 'ZONE_DWELL'
              AND is_staff = 0
              AND zone_id IS NOT NULL
              AND timestamp BETWEEN ? AND ?
            GROUP BY zone_id
            ORDER BY avg_dwell_sec DESC
            """,
            (store_id, window_start, window_end),
        ).fetchall()

        avg_dwell_per_zone = [
            ZoneDwell(
                zone_id=row["zone_id"],
                avg_dwell_seconds=round(row["avg_dwell_sec"] or 0.0, 1),
                visit_count=row["visit_count"],
            )
            for row in zone_rows
            if row["zone_id"]
        ]

        # ── Current queue depth ─────────────────────────────────────────────
        queue_row = conn.execute(
            """
            SELECT MAX(queue_depth) AS depth
            FROM events
            WHERE store_id = ?
              AND event_type = 'BILLING_QUEUE_JOIN'
              AND timestamp >= ?
            """,
            (store_id, (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")),
        ).fetchone()
        queue_depth = int(queue_row["depth"] or 0)

        # ── Abandonment rate ────────────────────────────────────────────────
        abandon_row = conn.execute(
            """
            SELECT
                SUM(CASE WHEN event_type = 'BILLING_QUEUE_ABANDON' THEN 1 ELSE 0 END) AS abandoned,
                SUM(CASE WHEN event_type = 'BILLING_QUEUE_JOIN' THEN 1 ELSE 0 END) AS joined
            FROM events
            WHERE store_id = ?
              AND is_staff = 0
              AND timestamp BETWEEN ? AND ?
            """,
            (store_id, window_start, window_end),
        ).fetchone()
        joined = abandon_row["joined"] or 0
        abandoned = abandon_row["abandoned"] or 0
        abandonment_rate = round(abandoned / joined, 4) if joined > 0 else 0.0

    return StoreMetrics(
        store_id=store_id,
        unique_visitors=unique_visitors,
        conversion_rate=conversion_rate,
        avg_dwell_per_zone=avg_dwell_per_zone,
        queue_depth=queue_depth,
        abandonment_rate=abandonment_rate,
        window_start=window_start,
        window_end=window_end,
    )
