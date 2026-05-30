"""
ingestion.py — POST /events/ingest
Idempotent by event_id. Batch up to 500 events. Partial success on malformed.
"""

import logging
from fastapi import APIRouter, Request
from models import IngestRequest, IngestResponse, StoreEvent
from database import get_conn

log = logging.getLogger(__name__)
router = APIRouter()


@router.post("/events/ingest", response_model=IngestResponse)
async def ingest_events(payload: IngestRequest, request: Request):
    accepted = 0
    rejected = 0
    duplicate = 0
    errors = []

    with get_conn() as conn:
        # Fetch existing event_ids for dedup check
        ids = [e.event_id for e in payload.events]
        placeholders = ",".join("?" * len(ids))
        existing = set(
            row[0] for row in
            conn.execute(f"SELECT event_id FROM events WHERE event_id IN ({placeholders})", ids)
        )

        for event in payload.events:
            if event.event_id in existing:
                duplicate += 1
                continue

            try:
                conn.execute(
                    """
                    INSERT INTO events (
                        event_id, store_id, camera_id, visitor_id,
                        event_type, timestamp, zone_id, dwell_ms,
                        is_staff, confidence, queue_depth, sku_zone, session_seq
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        event.event_id,
                        event.store_id,
                        event.camera_id,
                        event.visitor_id,
                        event.event_type.value,
                        event.timestamp,
                        event.zone_id,
                        event.dwell_ms,
                        int(event.is_staff),
                        event.confidence,
                        event.metadata.queue_depth,
                        event.metadata.sku_zone,
                        event.metadata.session_seq,
                    ),
                )
                existing.add(event.event_id)
                accepted += 1
            except Exception as e:
                rejected += 1
                errors.append({"event_id": event.event_id, "error": str(e)})
                log.warning(f"Failed to insert event {event.event_id}: {e}")

    # Attach event_count for structured logging middleware
    request.state.event_count = accepted

    return IngestResponse(
        accepted=accepted,
        rejected=rejected,
        duplicate=duplicate,
        errors=errors,
    )
