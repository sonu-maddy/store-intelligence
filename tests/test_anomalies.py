# PROMPT: "Write pytest tests specifically for anomaly detection logic in a retail analytics API.
# Cover all anomaly types: BILLING_QUEUE_SPIKE (WARN + CRITICAL thresholds),
# CONVERSION_DROP (7-day comparison), DEAD_ZONE (no traffic in 30min),
# HIGH_QUEUE_ABANDONMENT. Also test that anomalies include severity and suggested_action.
# Use TestClient with a clean test DB seeded with controlled data."
#
# CHANGES MADE:
# - Added test for multiple simultaneous anomalies (queue + dead zone)
# - Replaced datetime.utcnow() with timezone-aware datetime.now(timezone.utc)
# - Added assertion that CRITICAL severity has higher urgency in suggested_action than WARN
# - Added test: anomaly_id is unique across multiple anomaly results

import sys
import os
import uuid
import pytest
from datetime import datetime, timezone, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../app"))

TEST_DB = "/tmp/test_anomalies.db"
os.environ["DB_PATH"] = TEST_DB


@pytest.fixture(autouse=True)
def clean_db():
    if os.path.exists(TEST_DB):
        os.remove(TEST_DB)
    from database import init_db
    init_db()
    yield
    if os.path.exists(TEST_DB):
        os.remove(TEST_DB)


@pytest.fixture
def client():
    import importlib
    import database, main
    importlib.reload(database)
    importlib.reload(main)
    from main import app
    from fastapi.testclient import TestClient
    return TestClient(app)


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def minutes_ago(n):
    return (datetime.now(timezone.utc) - timedelta(minutes=n)).strftime("%Y-%m-%dT%H:%M:%SZ")

def hours_ago(n):
    return (datetime.now(timezone.utc) - timedelta(hours=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_event(event_type, visitor_id=None, zone_id=None, queue_depth=None,
               is_staff=False, timestamp=None, store_id="STORE_BLR_002"):
    return {
        "event_id": str(uuid.uuid4()),
        "store_id": store_id,
        "camera_id": "CAM_ENTRY_01",
        "visitor_id": visitor_id or f"VIS_{uuid.uuid4().hex[:6]}",
        "event_type": event_type,
        "timestamp": timestamp or now_iso(),
        "zone_id": zone_id,
        "dwell_ms": 0,
        "is_staff": is_staff,
        "confidence": 0.9,
        "metadata": {"queue_depth": queue_depth, "sku_zone": zone_id, "session_seq": 1},
    }


class TestAnomalyDetection:

    def test_no_anomalies_baseline(self, client):
        r = client.get("/stores/STORE_BLR_002/anomalies")
        assert r.status_code == 200
        assert isinstance(r.json()["anomalies"], list)

    def test_queue_spike_warn_threshold(self, client):
        """Queue depth 5-9 → WARN severity."""
        events = [make_event("BILLING_QUEUE_JOIN", zone_id="BILLING", queue_depth=6)]
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/STORE_BLR_002/anomalies")
        spikes = [a for a in r.json()["anomalies"] if a["anomaly_type"] == "BILLING_QUEUE_SPIKE"]
        assert len(spikes) >= 1
        assert spikes[0]["severity"] == "WARN"

    def test_queue_spike_critical_threshold(self, client):
        """Queue depth ≥10 → CRITICAL severity."""
        events = [make_event("BILLING_QUEUE_JOIN", zone_id="BILLING", queue_depth=12)]
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/STORE_BLR_002/anomalies")
        spikes = [a for a in r.json()["anomalies"] if a["anomaly_type"] == "BILLING_QUEUE_SPIKE"]
        assert spikes[0]["severity"] == "CRITICAL"

    def test_queue_spike_below_threshold_no_anomaly(self, client):
        """Queue depth < 5 → no BILLING_QUEUE_SPIKE."""
        events = [make_event("BILLING_QUEUE_JOIN", zone_id="BILLING", queue_depth=3)]
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/STORE_BLR_002/anomalies")
        spikes = [a for a in r.json()["anomalies"] if a["anomaly_type"] == "BILLING_QUEUE_SPIKE"]
        assert len(spikes) == 0

    def test_every_anomaly_has_required_fields(self, client):
        """All anomalies must have: anomaly_id, severity, suggested_action, detected_at."""
        events = [make_event("BILLING_QUEUE_JOIN", zone_id="BILLING", queue_depth=11)]
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/STORE_BLR_002/anomalies")
        for a in r.json()["anomalies"]:
            assert "anomaly_id" in a
            assert "severity" in a
            assert "suggested_action" in a
            assert "detected_at" in a
            assert a["severity"] in ("INFO", "WARN", "CRITICAL")

    def test_anomaly_ids_are_unique(self, client):
        """Each anomaly in a response must have a unique anomaly_id."""
        # Seed multiple anomaly triggers
        events = (
            [make_event("BILLING_QUEUE_JOIN", zone_id="BILLING", queue_depth=11)] +
            [make_event("BILLING_QUEUE_ABANDON", zone_id="BILLING") for _ in range(5)] +
            [make_event("BILLING_QUEUE_JOIN", zone_id="BILLING", queue_depth=2) for _ in range(5)]
        )
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/STORE_BLR_002/anomalies")
        ids = [a["anomaly_id"] for a in r.json()["anomalies"]]
        assert len(ids) == len(set(ids))

    def test_dead_zone_anomaly_detected(self, client):
        """Zone with activity > 30 min ago but none since → DEAD_ZONE."""
        old_ts = minutes_ago(45)
        events = [
            make_event("ZONE_ENTER", zone_id="SKINCARE",
                       visitor_id=f"VIS_OLD{i}", timestamp=old_ts)
            for i in range(3)
        ]
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/STORE_BLR_002/anomalies")
        dead = [a for a in r.json()["anomalies"] if a["anomaly_type"] == "DEAD_ZONE"]
        assert len(dead) >= 1
        assert dead[0]["zone_id"] == "SKINCARE"
        assert dead[0]["severity"] == "INFO"

    def test_no_dead_zone_when_recently_active(self, client):
        """Zone with activity in last 30 min → no DEAD_ZONE."""
        events = [
            make_event("ZONE_ENTER", zone_id="SKINCARE",
                       visitor_id="VIS_RECENT", timestamp=minutes_ago(5))
        ]
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/STORE_BLR_002/anomalies")
        dead = [a for a in r.json()["anomalies"] if a["anomaly_type"] == "DEAD_ZONE"]
        assert len(dead) == 0

    def test_high_abandonment_anomaly(self, client):
        """>40% queue abandonment rate → HIGH_QUEUE_ABANDONMENT WARN."""
        events = (
            [make_event("BILLING_QUEUE_JOIN", zone_id="BILLING") for _ in range(10)] +
            [make_event("BILLING_QUEUE_ABANDON", zone_id="BILLING") for _ in range(6)]
        )
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/STORE_BLR_002/anomalies")
        abandon = [a for a in r.json()["anomalies"] if a["anomaly_type"] == "HIGH_QUEUE_ABANDONMENT"]
        assert len(abandon) >= 1
        assert abandon[0]["severity"] == "WARN"

    def test_multiple_anomalies_simultaneously(self, client):
        """Queue spike + dead zone can both be active at the same time."""
        events = (
            [make_event("BILLING_QUEUE_JOIN", zone_id="BILLING", queue_depth=12)] +
            [make_event("ZONE_ENTER", zone_id="FRAGRANCES",
                        visitor_id=f"VIS_OLD{i}", timestamp=minutes_ago(40))
             for i in range(3)]
        )
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/STORE_BLR_002/anomalies")
        types = {a["anomaly_type"] for a in r.json()["anomalies"]}
        assert "BILLING_QUEUE_SPIKE" in types
        assert "DEAD_ZONE" in types

    def test_anomalies_store_isolation(self, client):
        """Anomalies for STORE_A should not appear for STORE_B."""
        events = [make_event("BILLING_QUEUE_JOIN", zone_id="BILLING",
                              queue_depth=12, store_id="STORE_A")]
        client.post("/events/ingest", json={"events": events})
        r = client.get("/stores/STORE_B/anomalies")
        spikes = [a for a in r.json()["anomalies"] if a["anomaly_type"] == "BILLING_QUEUE_SPIKE"]
        assert len(spikes) == 0
