"""
app/main.py
────────────
FastAPI application entry point — Stage 10 production hardened.
Mounts all routers, middleware, metrics endpoint.
"""
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response

from app.config import settings
from app.routers import (
    auth, documents, health, jobs,
    obligations, portfolio, anomalies, negotiation, playbook,
)

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "NeuralDock starting",
        version=settings.app_version,
        env=settings.app_env,
        llm_backend=settings.llm_backend,
    )
    yield
    logger.info("NeuralDock shutting down")


# ── App instance ─────────────────────────────────────────────
app = FastAPI(
    title="NeuralDock Enterprise",
    description="AI-powered legal contract analysis platform",
    version=settings.app_version,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json",
    lifespan=lifespan,
)

# ── Middleware ────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if settings.debug else ["https://your-frontend-domain.com"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Prometheus metrics middleware (pure ASGI — no BaseHTTPMiddleware)
if settings.metrics_enabled:
    try:
        from app.middleware.metrics import MetricsMiddleware
        app.add_middleware(MetricsMiddleware)
    except Exception:
        pass

# Rate limiting middleware (pure ASGI — no BaseHTTPMiddleware)
if settings.rate_limit_enabled:
    from app.middleware.rate_limit import RateLimitMiddleware
    app.add_middleware(RateLimitMiddleware)

# ── Metrics scrape endpoint ───────────────────────────────────
@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    if not settings.metrics_enabled:
        return Response(content="# metrics disabled\n", media_type="text/plain")
    try:
        from app.middleware.metrics import metrics_endpoint
        return metrics_endpoint()
    except Exception:
        return Response(content="# metrics unavailable\n", media_type="text/plain")

# ── Global exception handler ─────────────────────────────────
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error("Unhandled exception", path=request.url.path, error=str(exc))
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error. Check server logs."},
    )

# ── Routers ──────────────────────────────────────────────────
app.include_router(health.router)           # /health, /ready, /live
app.include_router(auth.router)             # /auth/*
app.include_router(documents.router)        # /documents/*
app.include_router(jobs.router)             # /jobs/*
app.include_router(obligations.router)      # /jobs/{id}/obligations
app.include_router(anomalies.router)        # /jobs/{id}/anomalies
app.include_router(negotiation.router)      # /jobs/{id}/negotiation
app.include_router(portfolio.router)
app.include_router(playbook.router)      # /playbook/*
