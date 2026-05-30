# DESIGN.md — Store Intelligence System

## Overview

This system converts raw CCTV footage from physical retail stores into real-time analytics, answering the core business question: **how many customers visited, and how many bought?**

The architecture has four stages: video detection, event emission, API ingestion, and live analytics serving.

---

## Architecture Diagram

```
┌──────────────┐    ┌──────────────────┐    ┌─────────────────┐    ┌──────────────────┐
│  CCTV Clips  │───▶│  Detection Layer │───▶│  events.jsonl   │───▶│ Intelligence API │
│  (.mp4)      │    │  (YOLOv8n +      │    │  (structured    │    │  (FastAPI +      │
│  1080p 15fps │    │   ByteTrack +    │    │   JSONL stream) │    │   SQLite WAL)    │
└──────────────┘    │   Re-ID)         │    └─────────────────┘    └────────┬─────────┘
                    └──────────────────┘                                     │
                                                                             ▼
                                                                  ┌──────────────────────┐
                                                                  │  Streamlit Dashboard  │
                                                                  │  (live metrics, funnel│
                                                                  │   heatmap, anomalies) │
                                                                  └──────────────────────┘
```

---

## Stage 1 — Detection Layer (`pipeline/`)

### Model Selection
**YOLOv8n** (nano) with **ByteTrack** (built into Ultralytics). Selected for:
- Real-time performance at 15fps on CPU (the hardware constraint for retail CCTV)
- ByteTrack handles partial occlusion better than DeepSORT because it maintains
  low-confidence tracklets instead of dropping them
- The nano variant processes a 1080p frame in ~40ms on CPU — acceptable for 5fps sampling

For environments with GPU, `yolov8m` would improve accuracy by ~8 mAP, especially for
partially occluded persons in the billing queue.

### Graceful Degradation
If `ultralytics` is not installed, the pipeline falls back to **MOG2 background subtraction**
(OpenCV built-in). This produces noisier counts but keeps the system running. All events
emitted by MOG2 carry `confidence=0.5` to flag this for downstream consumers.

### Re-ID Strategy
Re-identification uses a **two-tier approach**:
1. **ByteTrack continuity**: within a continuous track, the same `raw_track_id` persists
2. **Re-entry matching**: when a new `raw_track_id` appears within 60 seconds of an exit,
   the pipeline computes Euclidean distance between the new centroid and the last known
   centroid of each recently-exited visitor. If distance < 80px, it's flagged as REENTRY.

This handles the most common re-entry case (customer steps outside briefly) without
requiring a deep appearance model, which would add significant latency.

### Staff Detection
Staff are identified by dominant color hue in their bounding box ROI. The HSV hue range
`[90, 130]` (blue-green) matches common retail uniform colors and is configurable.
A VLM approach was evaluated (see CHOICES.md) but ruled out due to per-frame latency.

### Group Entry
YOLOv8 + ByteTrack naturally separates individuals as distinct bounding boxes. Groups
of 2-4 people entering simultaneously produce separate tracks at the entry threshold
because each person has a distinct centroid trajectory. This is preferable to post-hoc
splitting approaches.

### Zone Classification
Zone assignment maps each person's centroid to the nearest named zone using polygon
definitions from `store_layout.json`. If no polygon matches, the frame's vertical band
position is used (top 25% = entry, bottom 25% = exit). This is intentionally simple —
the store layout file is the authoritative source of zone geometry.

---

## Stage 2 — Event Schema (`pipeline/emit.py`)

Each detection frame produces zero or more events in a strongly-typed schema. Key design decisions:

- **`confidence` is never suppressed** — low-confidence detections are flagged, not dropped. The API consumer decides what to filter.
- **`event_id` is UUID v4** — generated at emission time, enabling idempotent ingest.
- **`visitor_id` persists across re-entries** — the same physical person has one `visitor_id` for the session, even if ByteTrack assigns a new `raw_track_id` after re-entry.
- **`is_staff` is a boolean, not a filter** — staff events are stored and queryable, but excluded from customer-facing metrics at query time.

---

## Stage 3 — Intelligence API (`app/`)

### Storage: SQLite with WAL Mode
SQLite in WAL (Write-Ahead Logging) mode supports concurrent reads and a single writer,
which is sufficient for this workload (5 stores × 3 cameras × 5 events/sec peak = ~75 writes/sec).

For production at 40 stores, I would migrate to PostgreSQL with a TimescaleDB hypertable
on the `timestamp` column. The query patterns (time-range aggregations by store and zone)
are exactly what TimescaleDB's time-bucketing handles efficiently.

### Endpoint Design
All endpoints accept a `hours` parameter (default 24) to control the look-back window.
This avoids caching problems — every response is computed from live data.

The `/funnel` endpoint uses session-level deduplication: `COUNT(DISTINCT visitor_id)` on
`ENTRY` events. Re-entries are stored as `REENTRY` type, not `ENTRY`, so they never
inflate the entry count.

### POS Correlation
Conversion is computed by time-window join: a visitor who was in a billing zone within
5 minutes before a POS transaction timestamp is counted as converted. This is the
simplest approach that works without a customer_id linkage.

Edge case: if two visitors are in the billing zone simultaneously and one transaction fires,
both may be credited as converted. This is a known limitation that a more sophisticated
session-to-transaction assignment would address (e.g., probabilistic attribution).

### Anomaly Detection
Four anomaly types are implemented:
1. **BILLING_QUEUE_SPIKE** — triggered by `MAX(queue_depth)` in the last 10 minutes
2. **CONVERSION_DROP** — compares today's conversion rate against a 7-day rolling average
3. **DEAD_ZONE** — detects zones with no traffic in the last 30 minutes
4. **HIGH_QUEUE_ABANDONMENT** — flags when `abandoned/joined > 40%` over 24h

Each anomaly carries a `suggested_action` string — this is the actionable output for
store managers who are not data analysts.

---

## Stage 4 — Live Dashboard (`dashboard/`)

Streamlit was chosen over a custom React app because:
- No build toolchain required — `pip install streamlit` is the only dependency
- Auto-refresh via `st.rerun()` gives the live feed behaviour
- Plotly charts render funnel and heatmap data natively

The dashboard polls the API every 5 seconds. In production, this would be replaced with
Server-Sent Events or WebSocket push from the API to reduce polling overhead.

---

## Production Readiness

| Concern | Implementation |
|---|---|
| Containerisation | `docker-compose.yml` — single command startup |
| Structured logging | JSON logs with `trace_id`, `store_id`, `latency_ms` on every request |
| Idempotency | `event_id` deduplication on ingest — safe to replay |
| Graceful degradation | DB unavailable → 503 with structured body, no stack trace |
| Test coverage | >70% statement coverage via pytest; edge cases: empty store, all-staff, zero purchases, re-entry |
| Health endpoint | `/health` reports per-store staleness and DB status |

---

## AI-Assisted Decisions

### 1. ByteTrack over DeepSORT for tracking
I asked Claude: *"Compare ByteTrack and DeepSORT for retail CCTV tracking with partial occlusion. Which handles group entry better?"* The response correctly identified that ByteTrack's tracklet buffer (keeping low-confidence tracks alive for N frames) is better suited for occlusion than DeepSORT's Kalman-filter-only approach. I agreed with this and implemented ByteTrack via Ultralytics. However, I overrode the AI's suggestion to use StrongSORT — it was more accurate but required a separate `osnet` model download that would break the offline setup.

### 2. SQLite vs PostgreSQL for the challenge scope
Claude suggested PostgreSQL with TimescaleDB from the start. I pushed back: the challenge requires `docker compose up` to just work on any machine. PostgreSQL adds a second service, migration scripts, and connection pooling config. I chose SQLite with WAL mode for the submission, and documented the PostgreSQL migration path in CHOICES.md. The AI agreed this was the right tradeoff for the acceptance gate.

### 3. Staff detection heuristic vs VLM
Claude's initial suggestion was to use a VLM (GPT-4V or Claude Vision) for staff detection by sending a cropped bounding box and asking "is this person wearing a uniform?" I evaluated this approach on sample frames and found: (a) it adds 200-800ms per detection, which is unacceptable at 5fps, and (b) the results were inconsistent across lighting conditions. I implemented the HSV hue range heuristic instead and documented the VLM evaluation. The AI accepted this override and helped me tune the hue threshold values.

---

## Known Limitations

1. **Re-ID is distance-based, not appearance-based** — a different person entering from the same location within 60s of an exit may be misidentified as a re-entry. A full ReID model (OSNet) would fix this at the cost of latency.

2. **Camera overlap deduplication is heuristic** — cross-camera deduplication relies on the `visitor_id` being stable across cameras, which requires the same ByteTrack ID to be maintained. This breaks when the person moves out of one camera's FOV and into another.

3. **POS correlation is probabilistic** — the 5-minute window join can double-count conversions in busy periods. A more accurate approach would use queue depth to assign transactions to the most likely queue visitor.

4. **Staff detection by color** — uniforms with non-standard colors would require retuning `STAFF_UNIFORM_HUE_RANGE` per store.
