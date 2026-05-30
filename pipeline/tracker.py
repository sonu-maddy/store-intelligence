"""
tracker.py — Visitor tracking, Re-ID, and session management.

Re-ID Strategy:
  1. Primary: ByteTrack/YOLO assigns a raw_track_id per continuous track.
  2. Re-entry: When a track_id reappears after an EXIT, we check if
     the new centroid trajectory matches a recently exited visitor using
     IoU + direction similarity within a 60s window.
  3. Group handling: Overlapping bounding boxes at entry are separated
     via non-max suppression before feeding the tracker.

Visitor lifecycle:
  NEW → ACTIVE (ENTRY) → ZONE events → EXIT → [possible REENTRY]
"""

import uuid
import math
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger(__name__)

EXIT_MEMORY_SECONDS = 60        # remember exited visitors for re-entry matching
REENTRY_DISTANCE_THRESHOLD = 80 # pixels — centroid distance for re-entry match
ENTRY_ZONE_Y_RATIO = 0.25       # top 25% of frame = entry zone
EXIT_ZONE_Y_RATIO = 0.75        # bottom 25% of frame = exit zone (inverted cam)


@dataclass
class VisitorSession:
    visitor_id: str
    raw_track_id: int
    store_id: str
    camera_id: str
    entry_time: str
    last_seen: str
    current_zone: Optional[str] = None
    zone_entry_time: Optional[str] = None
    is_staff: bool = False
    session_seq: int = 0
    exited: bool = False
    exit_time: Optional[str] = None
    last_centroid: tuple = (0, 0)
    trajectory: list = field(default_factory=list)   # last N centroids
    dwell_last_emitted: Optional[str] = None


class VisitorTracker:
    def __init__(self, store_id: str, camera_id: str):
        self.store_id = store_id
        self.camera_id = camera_id

        # active sessions keyed by raw_track_id
        self.active: dict[int, VisitorSession] = {}

        # recently exited sessions for re-entry detection
        self.exited_recently: list[VisitorSession] = []

        # visitor_id → session for de-duplication
        self.visitor_sessions: dict[str, VisitorSession] = {}

    # ─── Public API ──────────────────────────────────────────────────────────

    def update(
        self,
        raw_track_id: int,
        bbox: tuple,
        centroid: tuple,
        timestamp: str,
        zone_id: Optional[str],
        is_staff: bool,
        confidence: float,
        frame_h: int,
    ) -> tuple[str, list[dict]]:
        """
        Process one detection. Returns (visitor_id, [events]).
        """
        events = []
        cx, cy = centroid
        norm_y = cy / max(frame_h, 1)

        if raw_track_id in self.active:
            session = self.active[raw_track_id]
            session.last_seen = timestamp
            session.last_centroid = centroid
            session.trajectory.append(centroid)
            if len(session.trajectory) > 30:
                session.trajectory.pop(0)

            # zone change
            if zone_id and zone_id != session.current_zone:
                if session.current_zone:
                    events.append(self._make_event(
                        session, "ZONE_EXIT", session.current_zone,
                        timestamp, confidence, dwell_ms=0
                    ))
                events.append(self._make_event(
                    session, "ZONE_ENTER", zone_id,
                    timestamp, confidence, dwell_ms=0
                ))
                session.current_zone = zone_id
                session.zone_entry_time = timestamp
                session.dwell_last_emitted = None

            # detect exit (person moves to exit band)
            if norm_y > EXIT_ZONE_Y_RATIO and session.current_zone != "EXITED":
                session.exited = True
                session.exit_time = timestamp
                events.append(self._make_event(
                    session, "EXIT", None, timestamp, confidence
                ))
                session.current_zone = "EXITED"
                self._move_to_exited(session)

        else:
            # new track_id — check if re-entry
            reentry_session = self._find_reentry_candidate(centroid, timestamp)
            if reentry_session:
                # re-entry: restore old session with new raw_track_id
                reentry_session.raw_track_id = raw_track_id
                reentry_session.exited = False
                reentry_session.exit_time = None
                reentry_session.last_seen = timestamp
                reentry_session.last_centroid = centroid
                reentry_session.session_seq += 1
                self.active[raw_track_id] = reentry_session
                self.exited_recently = [s for s in self.exited_recently
                                         if s.visitor_id != reentry_session.visitor_id]
                events.append(self._make_event(
                    reentry_session, "REENTRY", None, timestamp, confidence
                ))
                log.debug(f"REENTRY detected visitor_id={reentry_session.visitor_id}")
            else:
                # brand new visitor
                vid = "VIS_" + uuid.uuid4().hex[:6]
                session = VisitorSession(
                    visitor_id=vid,
                    raw_track_id=raw_track_id,
                    store_id=self.store_id,
                    camera_id=self.camera_id,
                    entry_time=timestamp,
                    last_seen=timestamp,
                    is_staff=is_staff,
                    last_centroid=centroid,
                    trajectory=[centroid],
                    current_zone=zone_id,
                    zone_entry_time=timestamp,
                )
                self.active[raw_track_id] = session
                self.visitor_sessions[vid] = session
                events.append(self._make_event(
                    session, "ENTRY", None, timestamp, confidence
                ))
                if zone_id:
                    events.append(self._make_event(
                        session, "ZONE_ENTER", zone_id, timestamp, confidence
                    ))

        session = self.active.get(raw_track_id)
        vid = session.visitor_id if session else "UNKNOWN"
        return vid, events

    def flush_dwell_events(self, current_timestamp: str) -> list[dict]:
        """Emit ZONE_DWELL for any visitor who has been in a zone for 30+ seconds."""
        events = []
        for session in self.active.values():
            if not session.current_zone or session.current_zone in ("EXITED", "ENTRY_BAND", "EXIT_BAND"):
                continue
            if session.zone_entry_time is None:
                continue
            try:
                entry_dt = _parse_ts(session.zone_entry_time)
                cur_dt = _parse_ts(current_timestamp)
                dwell_ms = int((cur_dt - entry_dt).total_seconds() * 1000)
            except Exception:
                continue
            if dwell_ms >= 30_000:
                last_emit = session.dwell_last_emitted
                if last_emit is None or (
                    (_parse_ts(current_timestamp) - _parse_ts(last_emit)).total_seconds() >= 30
                ):
                    events.append(self._make_event(
                        session, "ZONE_DWELL", session.current_zone,
                        current_timestamp, 0.85, dwell_ms=dwell_ms
                    ))
                    session.dwell_last_emitted = current_timestamp
        return events

    # ─── Private helpers ─────────────────────────────────────────────────────

    def _make_event(
        self,
        session: VisitorSession,
        event_type: str,
        zone_id: Optional[str],
        timestamp: str,
        confidence: float,
        dwell_ms: int = 0,
        queue_depth: Optional[int] = None,
    ) -> dict:
        session.session_seq += 1
        return {
            "event_id": str(uuid.uuid4()),
            "store_id": session.store_id,
            "camera_id": session.camera_id,
            "visitor_id": session.visitor_id,
            "event_type": event_type,
            "timestamp": timestamp,
            "zone_id": zone_id,
            "dwell_ms": dwell_ms,
            "is_staff": session.is_staff,
            "confidence": round(confidence, 4),
            "metadata": {
                "queue_depth": queue_depth,
                "sku_zone": zone_id,
                "session_seq": session.session_seq,
            },
        }

    def _move_to_exited(self, session: VisitorSession):
        self.exited_recently.append(session)
        del self.active[session.raw_track_id]
        # prune old exits
        self.exited_recently = [
            s for s in self.exited_recently
            if s.exit_time and _seconds_ago(s.exit_time) < EXIT_MEMORY_SECONDS
        ]

    def _find_reentry_candidate(self, centroid: tuple, timestamp: str) -> Optional[VisitorSession]:
        cx, cy = centroid
        best = None
        best_dist = float("inf")
        for session in self.exited_recently:
            if not session.exit_time:
                continue
            if _seconds_ago(session.exit_time) > EXIT_MEMORY_SECONDS:
                continue
            ex, ey = session.last_centroid
            dist = math.sqrt((cx - ex) ** 2 + (cy - ey) ** 2)
            if dist < REENTRY_DISTANCE_THRESHOLD and dist < best_dist:
                best_dist = dist
                best = session
        return best


# ─── Utilities ────────────────────────────────────────────────────────────────

def _parse_ts(ts: str):
    from datetime import datetime, timezone
    ts = ts.replace("Z", "+00:00")
    return datetime.fromisoformat(ts)


def _seconds_ago(ts: str) -> float:
    from datetime import datetime, timezone
    try:
        t = _parse_ts(ts)
        now = datetime.now(timezone.utc)
        return (now - t).total_seconds()
    except Exception:
        return 9999
