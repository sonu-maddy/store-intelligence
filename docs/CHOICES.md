# CHOICES.md — Engineering Decisions

Three key architectural decisions with full reasoning: what I considered, what AI suggested, what I chose and why.

---

## Decision 1 — Detection Model: YOLOv8n + ByteTrack

### Options Considered

| Option | Pros | Cons |
|---|---|---|
| **YOLOv8n + ByteTrack** | Fast, runs on CPU, Ultralytics ecosystem handles tracking | Lower mAP than medium/large models |
| **YOLOv8m + ByteTrack** | ~8 mAP improvement over nano | 3× slower on CPU; needs GPU for real-time |
| **RT-DETR** | State-of-the-art detection accuracy | No built-in tracking; requires separate tracker integration |
| **MediaPipe Pose** | Good for person detection + skeleton | Not designed for multi-person tracking; no built-in Re-ID |
| **MOG2 Background Subtraction** | Zero dependencies, always works | Very noisy; cannot separate individuals in groups |

### What AI Suggested
Claude recommended starting with **YOLOv8m** for better accuracy and integrating **StrongSORT** from the `boxmot` library for superior Re-ID. The reasoning was sound: StrongSORT uses an OSNet appearance model that dramatically improves re-identification accuracy across camera angles.

### What I Chose and Why
**YOLOv8n + ByteTrack (Ultralytics built-in)**

The challenge requires `docker compose up` to work on a clean machine with no GPU assumption. YOLOv8m + StrongSORT requires:
- A GPU or ~15 minutes per clip on CPU (unusable for demo)
- Downloading an OSNet model at runtime (network dependency)
- The `boxmot` library which has version conflicts with recent Ultralytics

YOLOv8n processes a 1080p frame in ~40ms on CPU at 5fps sampling — acceptable. ByteTrack is built into Ultralytics with no extra dependencies. For the billing queue partial occlusion problem, ByteTrack's low-confidence tracklet buffer handles it better than I initially expected.

**Production recommendation**: upgrade to YOLOv8m + StrongSORT with a GPU node. The event schema and API are model-agnostic — swapping the detection model requires changing only `detect.py`.

### Why Not a VLM for Detection?
GPT-4V and Claude Vision were evaluated for the detection stage. Results:
- **Latency**: 300-900ms per frame at 15fps = completely impractical
- **Cost**: $0.003/frame × 15fps × 1200sec/clip = ~$54/clip
- **Accuracy**: Good at zone classification but poor at counting individuals in groups

VLMs are useful for **classification tasks** (is this person staff? which product zone is this?) but not for per-frame detection at video speed.

---

## Decision 2 — Event Schema Design

### Options Considered

**Option A: Minimal schema** — just `(store_id, visitor_id, event_type, timestamp)`. Simple, small payloads.

**Option B: Rich schema with metadata envelope** — full schema as specified in the challenge, including `confidence`, `is_staff`, `dwell_ms`, and a `metadata` object.

**Option C: Separate tables per event type** — `entry_events`, `zone_events`, `billing_events` — each with type-specific columns.

### What AI Suggested
Claude initially suggested Option C (separate tables) for query performance, arguing that `JOIN`-free queries on narrow tables would be faster for the heatmap and funnel endpoints.

### What I Chose and Why
**Option B — Rich unified schema**

The unified schema wins for this use case because:

1. **The analytics queries are time-range aggregations, not type-specific joins.** The most expensive query (funnel) does `COUNT(DISTINCT visitor_id)` with a `WHERE event_type = 'ENTRY'` filter. With an index on `(store_id, timestamp)` and `(event_type, store_id)`, this is fast enough.

2. **The `confidence` field is critical for production.** It allows downstream consumers to filter low-confidence events without losing them at ingestion time. A system that silently drops low-confidence detections is lying about its accuracy.

3. **The `metadata` envelope is future-proof.** New event types (e.g., `PRODUCT_INTERACTION` from shelf cameras) can add fields to `metadata` without a schema migration.

4. **Idempotency via `event_id`** — a UUID primary key on a single table is simpler to reason about than deduplication across 8 tables.

**Override of AI suggestion**: I disagreed with separate tables because they complicate the ingest endpoint (8 INSERT paths instead of 1) and add no meaningful query benefit given SQLite's query optimizer and the index strategy I chose.

### Key Schema Decisions Within Option B

- `is_staff` is stored as a boolean, not used as an ingest filter — staff events are stored but excluded at query time. This enables retrospective audits.
- `dwell_ms` is 0 for instantaneous events (ENTRY, EXIT, ZONE_ENTER) — not null. Null in analytics aggregations causes silent bugs.
- `confidence` range is [0, 1] inclusive — we do not suppress events below a threshold. The caller decides.

---

## Decision 3 — API Architecture: Synchronous FastAPI + SQLite vs Async Event Queue

### Options Considered

**Option A: Synchronous FastAPI + SQLite**
Simple, self-contained, no additional services. Ingest is a direct `INSERT`. Queries are synchronous SQL.

**Option B: FastAPI + Redis Streams + SQLite**
Events are pushed to a Redis stream on ingest. A background worker consumes the stream and writes to SQLite. Analytics queries read from SQLite.

**Option C: FastAPI + PostgreSQL + TimescaleDB**
Production-grade time-series storage. `time_bucket()` aggregations are efficient at scale. Requires Docker Compose with two services.

### What AI Suggested
Claude strongly recommended **Option C** — PostgreSQL + TimescaleDB — citing:
- The challenge explicitly mentions 40 stores at scale
- TimescaleDB's time-bucketing is the natural fit for CCTV event aggregation
- SQLite has write serialisation issues at high throughput

### What I Chose and Why
**Option A (SQLite WAL) for the submission, with Option C documented as the production path**

My reasoning:

**For the challenge acceptance gate**: The scoring harness runs `docker compose up` on a clean machine. A single-service stack (just the API container with an embedded SQLite file) is more reliable than a two-service stack where the API must wait for PostgreSQL to be healthy. Every extra service is a failure point for a reviewer running this for the first time.

**SQLite WAL is sufficient for the load**: 5 stores × 3 cameras × 5 events/sec = 75 writes/sec peak. SQLite in WAL mode supports ~5,000 writes/sec on modern hardware. We're at 1.5% of that limit.

**The migration path is clean**: The database layer is isolated in `database.py` behind a `get_conn()` context manager. Switching to PostgreSQL requires changing `get_conn()` to use `psycopg2` and updating the `CREATE TABLE` DDL — no changes to any endpoint logic.

**Where I disagreed with AI**: Claude presented TimescaleDB as "obviously the right choice" without accounting for the ops overhead of a second Docker service in a take-home challenge context. The follow-up question "at 40 live stores, what breaks first?" is exactly where I'd say "the SQLite write lock at ~200 concurrent ingest calls — here's the migration plan."

### Production Migration Plan

```
SQLite → PostgreSQL (psycopg2, same schema, connection pooling via pgbouncer)
           ↓
       + TimescaleDB (hypertable on events.timestamp, chunk_time_interval='1 day')
           ↓
       + Redis Streams (for real-time fan-out to dashboard WebSocket)
           ↓
       + Read replicas for analytics queries (don't block ingest writes)
```

This is a gradual migration, not a rewrite. Each step is independently deployable.
