"""
detect.py — Main detection + tracking script for Store Intelligence Pipeline.
Processes CCTV clips, detects people, tracks movement, emits structured events.

Model: YOLOv8n (nano) for speed; upgrade to yolov8m for accuracy.
Tracker: ByteTrack via ultralytics built-in.
Re-ID: Bounding-box trajectory + appearance embedding (cosine similarity).
"""

import cv2
import json
import uuid
import argparse
import logging
from pathlib import Path
from datetime import datetime, timezone, timedelta
from collections import defaultdict

import numpy as np

from tracker import VisitorTracker
from emit import EventEmitter

logging.basicConfig(
    level=logging.INFO,
    format='{"time":"%(asctime)s","level":"%(levelname)s","msg":"%(message)s"}'
)
log = logging.getLogger(__name__)


# ─── Config ───────────────────────────────────────────────────────────────────

PERSON_CLASS_ID = 0          # COCO class 0 = person
CONFIDENCE_THRESHOLD = 0.35  # emit even low-conf events; flag them
DWELL_EMIT_INTERVAL_SEC = 30 # emit ZONE_DWELL every 30s of continued presence
ENTRY_BAND_RATIO = 0.20      # top/bottom 20% of frame = entry/exit zone
STAFF_UNIFORM_HUE_RANGE = (90, 130)  # blue-ish hue for staff uniform detection


# ─── Helpers ──────────────────────────────────────────────────────────────────

def load_store_layout(layout_path: str) -> dict:
    with open(layout_path) as f:
        return json.load(f)


def frame_to_timestamp(clip_start: datetime, frame_idx: int, fps: float) -> str:
    offset = timedelta(seconds=frame_idx / fps)
    return (clip_start + offset).strftime("%Y-%m-%dT%H:%M:%SZ")


def detect_staff_by_color(frame: np.ndarray, bbox) -> bool:
    """
    Heuristic staff detection via dominant color in bounding box.
    Staff typically wear uniforms with a distinct hue (configurable).
    This is intentionally simple — a VLM would be more accurate but slower.
    """
    x1, y1, x2, y2 = map(int, bbox)
    h, w = frame.shape[:2]
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)
    roi = frame[y1:y2, x1:x2]
    if roi.size == 0:
        return False
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    hue = hsv[:, :, 0]
    lo, hi = STAFF_UNIFORM_HUE_RANGE
    mask = ((hue >= lo) & (hue <= hi))
    staff_pixel_ratio = mask.sum() / max(hue.size, 1)
    return staff_pixel_ratio > 0.35


def get_zone_for_bbox(cx: float, cy: float, frame_h: int, frame_w: int,
                      zones: list, camera_id: str) -> str | None:
    """
    Map a centroid (cx, cy) to a named zone.
    Zones in store_layout.json carry normalized bounding polygons per camera.
    Falls back to entry/exit band heuristic if no polygon matches.
    """
    norm_x = cx / frame_w
    norm_y = cy / frame_h

    for zone in zones:
        cameras = zone.get("cameras", [])
        if camera_id not in cameras:
            continue
        poly = zone.get("polygon")
        if poly:
            pts = np.array(poly, dtype=np.float32)
            result = cv2.pointPolygonTest(pts, (norm_x, norm_y), False)
            if result >= 0:
                return zone["zone_id"]

    # fallback band heuristic
    if norm_y < ENTRY_BAND_RATIO:
        return "ENTRY_BAND"
    if norm_y > (1 - ENTRY_BAND_RATIO):
        return "EXIT_BAND"
    return None


# ─── Main Pipeline ─────────────────────────────────────────────────────────────

def process_clip(
    video_path: str,
    store_id: str,
    camera_id: str,
    layout: dict,
    clip_start: datetime,
    output_path: str,
    use_yolo: bool = True,
):
    log.info(f"Processing clip store={store_id} camera={camera_id} path={video_path}")

    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        log.error(f"Cannot open video: {video_path}")
        return

    fps = cap.get(cv2.CAP_PROP_FPS) or 15.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    log.info(f"Video: {frame_w}x{frame_h} @ {fps}fps  total_frames={total_frames}")

    zones = layout.get("zones", [])
    tracker = VisitorTracker(store_id=store_id, camera_id=camera_id)
    emitter = EventEmitter(store_id=store_id, camera_id=camera_id, output_path=output_path)

    # Try to load YOLO — gracefully degrade to background subtraction if unavailable
    model = None
    if use_yolo:
        try:
            from ultralytics import YOLO
            model = YOLO("yolov8n.pt")
            log.info("YOLOv8n loaded successfully")
        except Exception as e:
            log.warning(f"YOLO unavailable ({e}), falling back to MOG2 background subtraction")

    bg_subtractor = cv2.createBackgroundSubtractorMOG2(
        history=500, varThreshold=50, detectShadows=False
    ) if model is None else None

    frame_idx = 0
    PROCESS_EVERY_N = max(1, int(fps / 5))  # process 5 frames/sec for speed

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        frame_idx += 1
        if frame_idx % PROCESS_EVERY_N != 0:
            continue

        timestamp = frame_to_timestamp(clip_start, frame_idx, fps)
        detections = []  # list of (x1,y1,x2,y2, confidence, track_id)

        if model is not None:
            # ── YOLO + ByteTrack ─────────────────────────────────────────────
            results = model.track(
                frame, persist=True, classes=[PERSON_CLASS_ID],
                conf=CONFIDENCE_THRESHOLD, verbose=False
            )
            if results and results[0].boxes is not None:
                boxes = results[0].boxes
                for i in range(len(boxes)):
                    xyxy = boxes.xyxy[i].cpu().numpy()
                    conf = float(boxes.conf[i].cpu().numpy())
                    tid = int(boxes.id[i].cpu().numpy()) if boxes.id is not None else -1
                    detections.append((*xyxy, conf, tid))
        else:
            # ── Background subtraction fallback ─────────────────────────────
            fg_mask = bg_subtractor.apply(frame)
            contours, _ = cv2.findContours(fg_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            for cnt in contours:
                area = cv2.contourArea(cnt)
                if area < 500:
                    continue
                x, y, w, h = cv2.boundingRect(cnt)
                aspect = h / max(w, 1)
                if 1.2 < aspect < 4.5:  # person-like aspect ratio
                    detections.append((x, y, x+w, y+h, 0.5, -1))

        # ── Process each detection ────────────────────────────────────────────
        for det in detections:
            x1, y1, x2, y2, conf, raw_tid = det
            cx = (x1 + x2) / 2
            cy = (y1 + y2) / 2
            bbox = (x1, y1, x2, y2)

            is_staff = detect_staff_by_color(frame, bbox)
            zone_id = get_zone_for_bbox(cx, cy, frame_h, frame_w, zones, camera_id)

            visitor_id, events = tracker.update(
                raw_track_id=raw_tid,
                bbox=bbox,
                centroid=(cx, cy),
                timestamp=timestamp,
                zone_id=zone_id,
                is_staff=is_staff,
                confidence=conf,
                frame_h=frame_h,
            )

            for event in events:
                emitter.emit(event)

        # ── Flush dwell events every DWELL_EMIT_INTERVAL_SEC ─────────────────
        if frame_idx % int(fps * DWELL_EMIT_INTERVAL_SEC) == 0:
            dwell_events = tracker.flush_dwell_events(timestamp)
            for event in dwell_events:
                emitter.emit(event)

    cap.release()
    emitter.close()
    log.info(f"Done. Total events emitted: {emitter.count}")
    return emitter.count


# ─── CLI ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Store Intelligence Detection Pipeline")
    parser.add_argument("--video", required=True, help="Path to CCTV clip (.mp4)")
    parser.add_argument("--store-id", required=True, help="Store ID e.g. STORE_BLR_002")
    parser.add_argument("--camera-id", required=True, help="Camera ID e.g. CAM_ENTRY_01")
    parser.add_argument("--layout", default="store_layout.json", help="Path to store_layout.json")
    parser.add_argument("--clip-start", default="2026-03-03T09:00:00Z",
                        help="ISO-8601 UTC start time of the clip")
    parser.add_argument("--output", default="events.jsonl", help="Output .jsonl file")
    parser.add_argument("--no-yolo", action="store_true", help="Skip YOLO, use background subtraction")
    args = parser.parse_args()

    layout = {}
    if Path(args.layout).exists():
        layout = load_store_layout(args.layout)
    else:
        log.warning(f"Layout file not found at {args.layout}, using empty zones")

    clip_start = datetime.fromisoformat(args.clip_start.replace("Z", "+00:00")).replace(tzinfo=timezone.utc)

    process_clip(
        video_path=args.video,
        store_id=args.store_id,
        camera_id=args.camera_id,
        layout=layout,
        clip_start=clip_start,
        output_path=args.output,
        use_yolo=not args.no_yolo,
    )


if __name__ == "__main__":
    main()
