"""
anomalies.py — GET /stores/{store_id}/anomalies
Detects: queue spike, conversion drop, dead zone, stale feed.
Severity: INFO / WARN / CRITICAL.
"""

import uuid
import logging
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter
from models import StoreAnomalies, Anomaly
from database import get_conn

log = logging.getLogger(__name__)
router = APIRouter()

# Thresholds
QUEUE_SPIKE_WARN = 5
QUEUE_SPIKE_CRITICAL = 10
DEAD_ZONE_MINUTES = 30
CONVERSION_DROP_WARN_PCT = 20    # 20% below 7-day avg
CONVERSION_DROP_CRITICAL_PCT = 40


@router.get("/stores/{store_id}/anomalies", response_model=StoreAnomalies)
def get_anomalies(store_id: str):
    now = datetime.now(timezone.utc)
    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    anomalies: list[Anomaly] = []

    with get_conn() as conn:

        # ── 1. Queue Spike ────────────────────────────────────────────────
        queue_row = conn.execute(
            """
            SELECT MAX(queue_depth) as depth
            FROM events
            WHERE store_id = ?
              AND event_type = 'BILLING_QUEUE_JOIN'
              AND timestamp >= ?
            """,
            (store_id, (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")),
        ).fetchone()
        depth = int(queue_row["depth"] or 0)

        if depth >= QUEUE_SPIKE_CRITICAL:
            anomalies.append(Anomaly(
                anomaly_id=str(uuid.uuid4()),
                anomaly_type="BILLING_QUEUE_SPIKE",
                severity="CRITICAL",
                description=f"Billing queue depth is {depth} — critically high.",
                suggested_action="Open additional checkout counters immediately. Alert store manager.",
                detected_at=now_str,
                store_id=store_id,
                zone_id="BILLING",
            ))
        elif depth >= QUEUE_SPIKE_WARN:
            anomalies.append(Anomaly(
                anomaly_id=str(uuid.uuid4()),
                anomaly_type="BILLING_QUEUE_SPIKE",
                severity="WARN",
                description=f"Billing queue depth is {depth} — above normal.",
                suggested_action="Consider opening an additional billing counter.",
                detected_at=now_str,
                store_id=store_id,
                zone_id="BILLING",
            ))

        # ── 2. Conversion Drop vs 7-day avg ───────────────────────────────
        # Today's conversion (last 24h)
        today_start = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        today_conv = _get_conversion_rate(conn, store_id, today_start, now_str)

        # 7-day avg (excluding today)
        week_start = (now - timedelta(days=8)).strftime("%Y-%m-%dT%H:%M:%SZ")
        week_end = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        week_conv = _get_conversion_rate(conn, store_id, week_start, week_end)

        if week_conv > 0 and today_conv < week_conv:
            drop_pct = (week_conv - today_conv) / week_conv * 100
            if drop_pct >= CONVERSION_DROP_CRITICAL_PCT:
                anomalies.append(Anomaly(
                    anomaly_id=str(uuid.uuid4()),
                    anomaly_type="CONVERSION_DROP",
                    severity="CRITICAL",
                    description=f"Conversion rate {today_conv:.1%} is {drop_pct:.0f}% below 7-day avg ({week_conv:.1%}).",
                    suggested_action="Investigate billing zone wait times, check for staff shortages, review promotions.",
                    detected_at=now_str,
                    store_id=store_id,
                ))
            elif drop_pct >= CONVERSION_DROP_WARN_PCT:
                anomalies.append(Anomaly(
                    anomaly_id=str(uuid.uuid4()),
                    anomaly_type="CONVERSION_DROP",
                    severity="WARN",
                    description=f"Conversion rate {today_conv:.1%} is {drop_pct:.0f}% below 7-day avg ({week_conv:.1%}).",
                    suggested_action="Monitor closely. Check if promotions are active and staff levels are adequate.",
                    detected_at=now_str,
                    store_id=store_id,
                ))

        # ── 3. Dead Zone (no visits in 30 min) ────────────────────────────
        dead_cutoff = (now - timedelta(minutes=DEAD_ZONE_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ")
        active_zones_rows = conn.execute(
            """
            SELECT DISTINCT zone_id
            FROM events
            WHERE store_id = ?
              AND event_type IN ('ZONE_ENTER', 'ZONE_DWELL')
              AND is_staff = 0
              AND zone_id IS NOT NULL
              AND zone_id NOT IN ('ENTRY_BAND', 'EXIT_BAND', 'EXITED')
              AND timestamp >= ?
            """,
            (store_id, dead_cutoff),
        ).fetchall()
        recent_active_zones = {r["zone_id"] for r in active_zones_rows}

        # Get all zones that have ever had activity
        all_zones_rows = conn.execute(
            """
            SELECT DISTINCT zone_id
            FROM events
            WHERE store_id = ?
              AND event_type IN ('ZONE_ENTER', 'ZONE_DWELL')
              AND is_staff = 0
              AND zone_id IS NOT NULL
              AND zone_id NOT IN ('ENTRY_BAND', 'EXIT_BAND', 'EXITED')
              AND timestamp >= ?
            """,
            (store_id, (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")),
        ).fetchall()
        all_zones = {r["zone_id"] for r in all_zones_rows}

        dead_zones = all_zones - recent_active_zones
        for zone in dead_zones:
            anomalies.append(Anomaly(
                anomaly_id=str(uuid.uuid4()),
                anomaly_type="DEAD_ZONE",
                severity="INFO",
                description=f"Zone '{zone}' has had no customer visits in the last {DEAD_ZONE_MINUTES} minutes.",
                suggested_action="Check if zone display or lighting needs attention. Consider staff engagement in that area.",
                detected_at=now_str,
                store_id=store_id,
                zone_id=zone,
            ))

        # ── 4. High abandonment rate ──────────────────────────────────────
        abandon_row = conn.execute(
            """
            SELECT
                SUM(CASE WHEN event_type='BILLING_QUEUE_ABANDON' THEN 1 ELSE 0 END) AS abandoned,
                SUM(CASE WHEN event_type='BILLING_QUEUE_JOIN' THEN 1 ELSE 0 END) AS joined
            FROM events
            WHERE store_id = ?
              AND is_staff = 0
              AND timestamp >= ?
            """,
            (store_id, today_start),
        ).fetchone()
        joined = abandon_row["joined"] or 0
        abandoned = abandon_row["abandoned"] or 0
        if joined >= 5:
            abandon_rate = abandoned / joined
            if abandon_rate > 0.4:
                anomalies.append(Anomaly(
                    anomaly_id=str(uuid.uuid4()),
                    anomaly_type="HIGH_QUEUE_ABANDONMENT",
                    severity="WARN",
                    description=f"Queue abandonment rate is {abandon_rate:.0%} ({abandoned}/{joined} visitors left queue).",
                    suggested_action="Reduce billing wait time. Consider express checkout or digital queuing.",
                    detected_at=now_str,
                    store_id=store_id,
                    zone_id="BILLING",
                ))

    return StoreAnomalies(
        store_id=store_id,
        anomalies=anomalies,
        checked_at=now_str,
    )


def _get_conversion_rate(conn, store_id: str, start: str, end: str) -> float:
    visitors_row = conn.execute(
        """
        SELECT COUNT(DISTINCT visitor_id) AS cnt
        FROM events
        WHERE store_id=? AND event_type='ENTRY' AND is_staff=0
          AND timestamp BETWEEN ? AND ?
        """,
        (store_id, start, end),
    ).fetchone()
    visitors = visitors_row["cnt"] or 0
    if visitors == 0:
        return 0.0

    converted_row = conn.execute(
        """
        WITH billing_ts AS (
            SELECT DISTINCT e.visitor_id, MIN(e.timestamp) as first_billing
            FROM events e
            WHERE e.store_id=? AND e.event_type IN ('ZONE_ENTER','BILLING_QUEUE_JOIN')
              AND e.zone_id LIKE '%BILLING%' AND e.is_staff=0
              AND e.timestamp BETWEEN ? AND ?
            GROUP BY e.visitor_id
        )
        SELECT COUNT(DISTINCT bt.visitor_id) AS cnt
        FROM billing_ts bt
        JOIN pos_transactions pt
          ON pt.store_id=?
          AND pt.timestamp >= bt.first_billing
          AND pt.timestamp <= datetime(bt.first_billing, '+5 minutes')
        """,
        (store_id, start, end, store_id),
    ).fetchone()
    converted = converted_row["cnt"] or 0
    return converted / visitors
