#!/bin/bash
# run.sh — Process all CCTV clips and feed events into the API
# Usage: ./run.sh [CLIPS_DIR] [LAYOUT_FILE] [STORE_ID]
# Example: ./run.sh ../data/clips ../data/store_layout.json STORE_BLR_002

set -e

CLIPS_DIR="${1:-../data/clips}"
LAYOUT="${2:-../data/store_layout.json}"
STORE_ID="${3:-STORE_BLR_002}"
OUTPUT_DIR="${4:-../data/events}"
API_URL="${5:-http://localhost:8000}"
CLIP_START="${6:-2026-03-03T09:00:00Z}"

mkdir -p "$OUTPUT_DIR"

echo "======================================="
echo "  Store Intelligence Detection Pipeline"
echo "======================================="
echo "CLIPS_DIR : $CLIPS_DIR"
echo "STORE_ID  : $STORE_ID"
echo "OUTPUT_DIR: $OUTPUT_DIR"
echo "API_URL   : $API_URL"
echo ""

# Map filenames to camera IDs
declare -A CAM_MAP=(
  ["CAM_1"]="CAM_ENTRY_01"
  ["CAM_2"]="CAM_FLOOR_01"
  ["CAM_3"]="CAM_BILLING_01"
  ["entry"]="CAM_ENTRY_01"
  ["floor"]="CAM_FLOOR_01"
  ["billing"]="CAM_BILLING_01"
)

for video_file in "$CLIPS_DIR"/*.mp4; do
  if [ ! -f "$video_file" ]; then
    echo "No .mp4 files found in $CLIPS_DIR"
    break
  fi

  filename=$(basename "$video_file" .mp4)
  # Try to match camera ID from filename
  CAMERA_ID="${CAM_MAP[$filename]:-CAM_${filename^^}_01}"
  OUTPUT_FILE="$OUTPUT_DIR/${STORE_ID}_${CAMERA_ID}_events.jsonl"

  echo "→ Processing: $video_file"
  echo "  Camera : $CAMERA_ID"
  echo "  Output : $OUTPUT_FILE"

  python3 detect.py \
    --video "$video_file" \
    --store-id "$STORE_ID" \
    --camera-id "$CAMERA_ID" \
    --layout "$LAYOUT" \
    --clip-start "$CLIP_START" \
    --output "$OUTPUT_FILE"

  echo "  ✓ Detection complete, ingesting events..."

  # Ingest events into API in batches of 500
  python3 - <<PYEOF
import json, requests, sys

events = []
with open("$OUTPUT_FILE") as f:
    for line in f:
        line = line.strip()
        if line:
            events.append(json.loads(line))

batch_size = 500
total = 0
for i in range(0, len(events), batch_size):
    batch = events[i:i+batch_size]
    try:
        r = requests.post(
            "$API_URL/events/ingest",
            json={"events": batch},
            timeout=30
        )
        if r.status_code == 200:
            total += len(batch)
            print(f"  Ingested batch {i//batch_size + 1}: {len(batch)} events (status={r.status_code})")
        else:
            print(f"  Warning: batch {i//batch_size + 1} returned {r.status_code}: {r.text[:200]}")
    except Exception as e:
        print(f"  Error ingesting batch: {e}")

print(f"  ✓ Total ingested: {total}/{len(events)} events")
PYEOF

  echo ""
done

echo "======================================="
echo "  Pipeline complete!"
echo "  Check metrics: $API_URL/stores/$STORE_ID/metrics"
echo "======================================="
