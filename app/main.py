"""
main.py — FastAPI entrypoint for Store Intelligence API.
"""

import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from database import init_db, check_db_health
from ingestion import router as ingest_router
from metrics import router as metrics_router
from funnel import router as funnel_router
from heatmap import router as heatmap_router
from anomalies import router as anomaly_router
from health import router as health_router

logging.basicConfig(
    level=logging.INFO,
    format='{"time":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","msg":"%(message)s"}'
)
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Starting up Store Intelligence API")
    init_db()
    log.info("Database initialised")
    yield
    log.info("Shutting down")


app = FastAPI(
    title="Store Intelligence API",
    description="Real-time retail analytics from CCTV events — Purplle Tech Challenge 2026",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


# ─── Structured request logging middleware ────────────────────────────────────

@app.middleware("http")
async def log_requests(request: Request, call_next):
    trace_id = str(uuid.uuid4())[:8]
    start = time.monotonic()
    request.state.trace_id = trace_id

    try:
        response = await call_next(request)
    except Exception as exc:
        log.error({
            "trace_id": trace_id,
            "endpoint": str(request.url.path),
            "error": str(exc),
        })
        return JSONResponse(
            status_code=500,
            content={"error": "internal_server_error", "trace_id": trace_id}
        )

    latency_ms = round((time.monotonic() - start) * 1000, 2)
    store_id = request.path_params.get("store_id", "")
    event_count = getattr(request.state, "event_count", None)

    log_entry = {
        "trace_id": trace_id,
        "store_id": store_id,
        "endpoint": request.url.path,
        "method": request.method,
        "latency_ms": latency_ms,
        "status_code": response.status_code,
    }
    if event_count is not None:
        log_entry["event_count"] = event_count

    log.info(log_entry)
    response.headers["X-Trace-Id"] = trace_id
    return response


# ─── Database health check for graceful degradation ──────────────────────────

@app.middleware("http")
async def db_health_gate(request: Request, call_next):
    # Always allow /health through
    if request.url.path in ("/health", "/docs", "/openapi.json"):
        return await call_next(request)
    if not check_db_health():
        return JSONResponse(
            status_code=503,
            content={
                "error": "database_unavailable",
                "message": "Storage backend is temporarily unavailable. Please retry.",
                "retry_after_seconds": 30,
            }
        )
    return await call_next(request)


# ─── Routers ──────────────────────────────────────────────────────────────────

app.include_router(ingest_router)
app.include_router(metrics_router)
app.include_router(funnel_router)
app.include_router(heatmap_router)
app.include_router(anomaly_router)
app.include_router(health_router)


@app.get("/")
def root():
    return {
        "service": "Store Intelligence API",
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/health",
    }
