"""
heatmap.py — GET /stores/{store_id}/heatmap
Zone visit frequency + avg dwell, normalised 0-100.
"""

import logging
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Query
from models import StoreHeatmap, ZoneHeatmap
from database import get_conn

log = logging.getLogger(__name__)
router = APIRouter()


@router.get("/stores/{store_id}/heatmap", response_model=StoreHeatmap)
def get_heatmap(
    store_id: str,
    hours: int = Query(default=24, ge=1, le=168),
):
    now = datetime.now(timezone.utc)
    window_start = (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    window_end = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    with get_conn() as conn:
        # Count unique sessions per zone + avg dwell
        rows = conn.execute(
            """
            SELECT
                zone_id,
                COUNT(DISTINCT visitor_id) AS session_count,
                AVG(dwell_ms) / 1000.0 AS avg_dwell_sec
            FROM events
            WHERE store_id = ?
              AND event_type IN ('ZONE_ENTER', 'ZONE_DWELL')
              AND is_staff = 0
              AND zone_id IS NOT NULL
              AND zone_id NOT IN ('ENTRY_BAND', 'EXIT_BAND', 'EXITED')
              AND timestamp BETWEEN ? AND ?
            GROUP BY zone_id
            ORDER BY session_count DESC
            """,
            (store_id, window_start, window_end),
        ).fetchall()

    if not rows:
        return StoreHeatmap(
            store_id=store_id,
            zones=[],
            window_start=window_start,
            window_end=window_end,
        )

    max_count = max(r["session_count"] for r in rows) or 1
    max_dwell = max(r["avg_dwell_sec"] or 0 for r in rows) or 1

    zones = []
    for row in rows:
        count = row["session_count"]
        dwell = row["avg_dwell_sec"] or 0.0
        # Combined score: 70% visit frequency + 30% dwell time
        score = (count / max_count * 0.7 + dwell / max_dwell * 0.3) * 100
        zones.append(ZoneHeatmap(
            zone_id=row["zone_id"],
            visit_count=count,
            avg_dwell_seconds=round(dwell, 1),
            normalised_score=round(score, 1),
            data_confidence=count >= 20,
        ))

    return StoreHeatmap(
        store_id=store_id,
        zones=zones,
        window_start=window_start,
        window_end=window_end,
    )
