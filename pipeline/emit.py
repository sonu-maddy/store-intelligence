"""
emit.py — Event schema validation and emission to JSONL output.
"""

import json
import logging
from typing import Optional

log = logging.getLogger(__name__)

VALID_EVENT_TYPES = {
    "ENTRY", "EXIT", "ZONE_ENTER", "ZONE_EXIT",
    "ZONE_DWELL", "BILLING_QUEUE_JOIN", "BILLING_QUEUE_ABANDON", "REENTRY"
}

REQUIRED_FIELDS = [
    "event_id", "store_id", "camera_id", "visitor_id",
    "event_type", "timestamp", "is_staff", "confidence"
]


def validate_event(event: dict) -> tuple[bool, str]:
    for field in REQUIRED_FIELDS:
        if field not in event:
            return False, f"Missing required field: {field}"
    if event["event_type"] not in VALID_EVENT_TYPES:
        return False, f"Invalid event_type: {event['event_type']}"
    if not isinstance(event["confidence"], (int, float)):
        return False, "confidence must be numeric"
    if not isinstance(event["is_staff"], bool):
        return False, "is_staff must be boolean"
    return True, ""


class EventEmitter:
    def __init__(self, store_id: str, camera_id: str, output_path: str):
        self.store_id = store_id
        self.camera_id = camera_id
        self.output_path = output_path
        self.count = 0
        self._fh = open(output_path, "a", encoding="utf-8")

    def emit(self, event: dict):
        valid, reason = validate_event(event)
        if not valid:
            log.warning(f"Invalid event dropped: {reason} | event={event}")
            return
        self._fh.write(json.dumps(event) + "\n")
        self._fh.flush()
        self.count += 1

    def close(self):
        self._fh.close()
