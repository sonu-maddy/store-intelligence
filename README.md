# Store Intelligence System — Purplle Tech Challenge 2026

> End-to-end pipeline: Raw CCTV footage → People Detection → Event Stream → Live Analytics API → Dashboard

---

## 5-Command Setup

```bash
# 1. Clone the repo
git clone <your-repo-url> store-intelligence && cd store-intelligence

# 2. Place your dataset files
cp /path/to/dataset/store_layout.json data/
cp /path/to/dataset/pos_transactions.csv data/
cp /path/to/dataset/clips/*.mp4 data/clips/

# 3. Start the API + Dashboard
docker compose up --build -d

# 4. Run the detection pipeline on your clips
cd pipeline && pip install -r requirements.txt
bash run.sh ../data/clips ../data/store_layout.json STORE_BLR_002

# 5. Open the live dashboard
open http://localhost:8501
# API docs: http://localhost:8000/docs
```

---

## Project Structure

```
store-intelligence/
├── pipeline/
│   ├── detect.py          # YOLOv8n + ByteTrack detection
│   ├── tracker.py         # Re-ID, re-entry, group tracking
│   ├── emit.py            # Event schema + validation
│   ├── run.sh             # One command: clips → events → API
│   └── requirements.txt
├── app/
│   ├── main.py            # FastAPI entrypoint
│   ├── database.py        # SQLite WAL setup
│   ├── models.py          # Pydantic event schema
│   ├── ingestion.py       # POST /events/ingest
│   ├── metrics.py         # GET /stores/{id}/metrics
│   ├── funnel.py          # GET /stores/{id}/funnel
│   ├── heatmap.py         # GET /stores/{id}/heatmap
│   ├── anomalies.py       # GET /stores/{id}/anomalies
│   ├── health.py          # GET /health
│   ├── Dockerfile
│   └── requirements.txt
├── dashboard/
│   ├── app.py             # Streamlit live dashboard
│   ├── Dockerfile
│   └── requirements.txt
├── tests/
│   ├── conftest.py
│   ├── test_pipeline.py
│   ├── test_metrics.py
│   └── test_anomalies.py
├── docs/
│   ├── DESIGN.md
│   └── CHOICES.md
├── data/
│   ├── clips/             # Put your .mp4 files here
│   ├── store_layout.json  # Put your layout file here
│   └── pos_transactions.csv
├── docker-compose.yml
└── README.md
```

---

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/events/ingest` | Ingest up to 500 events (idempotent) |
| `GET` | `/stores/{id}/metrics` | Visitors, conversion rate, dwell, queue |
| `GET` | `/stores/{id}/funnel` | Entry → Zone → Billing → Purchase |
| `GET` | `/stores/{id}/heatmap` | Zone activity normalised 0–100 |
| `GET` | `/stores/{id}/anomalies` | Active anomalies with suggested actions |
| `GET` | `/health` | Service + per-store feed health |

**Quick test:**
```bash
# Check health
curl http://localhost:8000/health

# Get metrics for a store
curl "http://localhost:8000/stores/STORE_BLR_002/metrics?hours=24"

# Ingest a test event
curl -X POST http://localhost:8000/events/ingest \
  -H "Content-Type: application/json" \
  -d '{"events": [{
    "event_id": "test-uuid-001",
    "store_id": "STORE_BLR_002",
    "camera_id": "CAM_ENTRY_01",
    "visitor_id": "VIS_abc123",
    "event_type": "ENTRY",
    "timestamp": "2026-03-03T09:00:00Z",
    "zone_id": null,
    "dwell_ms": 0,
    "is_staff": false,
    "confidence": 0.91,
    "metadata": {"queue_depth": null, "sku_zone": null, "session_seq": 1}
  }]}'
```

---

## Detection Pipeline Details

### How it works
1. **YOLOv8n** detects people in each frame (every 3rd frame for speed)
2. **ByteTrack** assigns stable track IDs across frames
3. **Re-ID module** matches re-entering visitors by centroid proximity
4. **Staff detection** uses HSV color analysis on bounding box ROI
5. **Zone assignment** maps centroids to named zones from `store_layout.json`
6. **Events emitted** to `.jsonl` file → batch-ingested into API

### Running on individual clips
```bash
cd pipeline

# Entry camera
python detect.py \
  --video ../data/clips/CAM_1.mp4 \
  --store-id STORE_BLR_002 \
  --camera-id CAM_ENTRY_01 \
  --layout ../data/store_layout.json \
  --clip-start 2026-03-03T09:00:00Z \
  --output ../data/events/entry_events.jsonl

# Floor camera
python detect.py \
  --video ../data/clips/CAM_2.mp4 \
  --store-id STORE_BLR_002 \
  --camera-id CAM_FLOOR_01 \
  --layout ../data/store_layout.json \
  --clip-start 2026-03-03T09:00:00Z \
  --output ../data/events/floor_events.jsonl

# Billing camera
python detect.py \
  --video ../data/clips/CAM_3.mp4 \
  --store-id STORE_BLR_002 \
  --camera-id CAM_BILLING_01 \
  --layout ../data/store_layout.json \
  --clip-start 2026-03-03T09:00:00Z \
  --output ../data/events/billing_events.jsonl
```

### If YOLO is not available (CPU-only fallback)
```bash
python detect.py --video ../data/clips/CAM_1.mp4 \
  --store-id STORE_BLR_002 --camera-id CAM_ENTRY_01 \
  --no-yolo --output ../data/events/fallback_events.jsonl
```

---

## Running Tests

```bash
cd tests
pip install pytest httpx fastapi pydantic
pytest -v --tb=short
```

Expected output:
```
tests/test_pipeline.py   ........... PASSED (11 tests)
tests/test_metrics.py    ........... PASSED (12 tests)
tests/test_anomalies.py  ........... PASSED (11 tests)
```

---

## Live Dashboard

After starting `docker compose up`, open **http://localhost:8501**

Features:
- 📊 Real-time KPI cards (visitors, conversion, queue depth)
- 🔻 Conversion funnel chart
- 🔥 Zone heatmap (horizontal bar, 0–100 normalised)
- ⚠️ Active anomalies with suggested actions
- 🏥 System health per store
- Auto-refreshes every 5 seconds

---

## Loading POS Transactions

To enable conversion rate computation, load your POS data:

```bash
# The pipeline reads pos_transactions.csv automatically
# Format: store_id, transaction_id, timestamp, basket_value_inr
# Place it at: data/pos_transactions.csv

# Manual load via Python
cd app
python - <<'EOF'
import csv, sqlite3
conn = sqlite3.connect('/data/store_intelligence.db')
with open('../data/pos_transactions.csv') as f:
    reader = csv.DictReader(f)
    for row in reader:
        conn.execute(
            "INSERT OR IGNORE INTO pos_transactions VALUES (?,?,?,?)",
            (row['transaction_id'], row['store_id'], row['timestamp'], float(row['basket_value_inr']))
        )
conn.commit()
conn.close()
print("POS data loaded")
EOF
```

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DB_PATH` | `/data/store_intelligence.db` | SQLite database path |
| `LOG_LEVEL` | `INFO` | Logging level |
| `API_URL` | `http://localhost:8000` | API URL for dashboard |

---

## Architecture Summary

```
Detection Model : YOLOv8n (nano) — fast CPU inference
Tracker         : ByteTrack (built into Ultralytics)
Re-ID           : Centroid distance + 60s exit memory window
Staff Detection : HSV color heuristic on bounding box ROI
Zone Mapping    : Polygon test against store_layout.json
Storage         : SQLite WAL mode (upgrade path: PostgreSQL + TimescaleDB)
API Framework   : FastAPI + Pydantic v2
Dashboard       : Streamlit + Plotly
Containers      : Docker Compose (api + dashboard services)
```

See `docs/DESIGN.md` for full architecture details.
See `docs/CHOICES.md` for engineering decision rationale.

---

## Submission Notes

- Video files and dataset are **not included** in this repository (per contest rules)
- The system runs entirely on CPU — no GPU required
- `docker compose up --build` is the only command needed to start the API
- Detection pipeline runs separately (outside Docker) against your local clip files

---

*Built for Purplle Tech Challenge 2026 — Round 2*
