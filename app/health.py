"""
health.py — GET /health
Service status, last event per store, STALE_FEED warning if >10 min lag.
"""

import logging
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter
from models import HealthResponse, StoreHealth
from database import get_conn, check_db_health

log = logging.getLogger(__name__)
router = APIRouter()

STALE_THRESHOLD_SECONDS = 600  # 10 minutes


@router.get("/health", response_model=HealthResponse)
def health():
    now = datetime.now(timezone.utc)
    now_str = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    db_ok = check_db_health()

    store_healths = []
    if db_ok:
        try:
            with get_conn() as conn:
                rows = conn.execute(
                    """
                    SELECT store_id, MAX(timestamp) as last_ts
                    FROM events
                    GROUP BY store_id
                    """
                ).fetchall()

            for row in rows:
                last_ts = row["last_ts"]
                lag = None
                is_stale = False
                if last_ts:
                    try:
                        last_dt = datetime.fromisoformat(last_ts.replace("Z", "+00:00"))
                        lag = (now - last_dt).total_seconds()
                        is_stale = lag > STALE_THRESHOLD_SECONDS
                    except Exception:
                        is_stale = True

                store_healths.append(StoreHealth(
                    store_id=row["store_id"],
                    status="STALE_FEED" if is_stale else "OK",
                    last_event_timestamp=last_ts,
                    lag_seconds=round(lag, 1) if lag is not None else None,
                    is_stale=is_stale,
                ))
        except Exception as e:
            log.error(f"Health check error: {e}")

    return HealthResponse(
        service="Store Intelligence API",
        status="degraded" if not db_ok else "ok",
        db_healthy=db_ok,
        stores=store_healths,
        checked_at=now_str,
    )
