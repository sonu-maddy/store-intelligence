"""
funnel.py — GET /stores/{store_id}/funnel
Conversion funnel: Entry → Zone Visit → Billing Queue → Purchase
Session is the unit. Re-entries do not double-count a visitor.
"""

import logging
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Query
from models import StoreFunnel, FunnelStage
from database import get_conn

log = logging.getLogger(__name__)
router = APIRouter()


@router.get("/stores/{store_id}/funnel", response_model=StoreFunnel)
def get_funnel(
    store_id: str,
    hours: int = Query(default=24, ge=1, le=168),
):
    now = datetime.now(timezone.utc)
    window_start = (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    window_end = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    with get_conn() as conn:
        # Stage 1: Unique customer entries (REENTRY does not add a new session)
        entry_row = conn.execute(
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
        total_entries = entry_row["cnt"] or 0

        # Stage 2: Visitors who visited at least one non-entry zone
        zone_row = conn.execute(
            """
            SELECT COUNT(DISTINCT visitor_id) AS cnt
            FROM events
            WHERE store_id = ?
              AND event_type = 'ZONE_ENTER'
              AND is_staff = 0
              AND zone_id NOT IN ('ENTRY_BAND', 'EXIT_BAND')
              AND zone_id IS NOT NULL
              AND timestamp BETWEEN ? AND ?
            """,
            (store_id, window_start, window_end),
        ).fetchone()
        zone_visitors = zone_row["cnt"] or 0

        # Stage 3: Visitors who entered billing queue
        billing_row = conn.execute(
            """
            SELECT COUNT(DISTINCT visitor_id) AS cnt
            FROM events
            WHERE store_id = ?
              AND event_type IN ('ZONE_ENTER', 'BILLING_QUEUE_JOIN')
              AND zone_id LIKE '%BILLING%'
              AND is_staff = 0
              AND timestamp BETWEEN ? AND ?
            """,
            (store_id, window_start, window_end),
        ).fetchone()
        billing_visitors = billing_row["cnt"] or 0

        # Stage 4: Visitors who completed a purchase (POS correlation)
        purchased_row = conn.execute(
            """
            WITH billing_ts AS (
                SELECT DISTINCT e.visitor_id, MIN(e.timestamp) as first_billing
                FROM events e
                WHERE e.store_id = ?
                  AND e.event_type IN ('ZONE_ENTER', 'BILLING_QUEUE_JOIN')
                  AND e.zone_id LIKE '%BILLING%'
                  AND e.is_staff = 0
                  AND e.timestamp BETWEEN ? AND ?
                GROUP BY e.visitor_id
            )
            SELECT COUNT(DISTINCT bt.visitor_id) AS cnt
            FROM billing_ts bt
            JOIN pos_transactions pt
              ON pt.store_id = ?
              AND pt.timestamp >= bt.first_billing
              AND pt.timestamp <= datetime(bt.first_billing, '+5 minutes')
            """,
            (store_id, window_start, window_end, store_id),
        ).fetchone()
        purchased = purchased_row["cnt"] or 0

    def drop_off(current, previous):
        if previous == 0:
            return 0.0
        return round((1 - current / previous) * 100, 1)

    stages = [
        FunnelStage(stage="ENTRY", count=total_entries, drop_off_pct=0.0),
        FunnelStage(stage="ZONE_VISIT", count=zone_visitors,
                    drop_off_pct=drop_off(zone_visitors, total_entries)),
        FunnelStage(stage="BILLING_QUEUE", count=billing_visitors,
                    drop_off_pct=drop_off(billing_visitors, zone_visitors)),
        FunnelStage(stage="PURCHASE", count=purchased,
                    drop_off_pct=drop_off(purchased, billing_visitors)),
    ]

    return StoreFunnel(
        store_id=store_id,
        stages=stages,
        window_start=window_start,
        window_end=window_end,
    )
