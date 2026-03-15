"""
app/main.py
────────────
FastAPI application entry point.

Changes vs Stage 12:
  L4  — CORS allow_origins now reads from settings.cors_origins_list
         instead of hardcoded "*" in debug mode.
  L7  — RequestIDMiddleware mounted; X-Request-ID echoed on all responses.
  M8  — Global exception handler returns consistent error schema with
         request_id, error_code, and message fields.
  M5  — docs/redoc disabled in non-debug environments (security hardening).
"""
import uuid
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
        cors_origins=settings.cors_origins_list,
    )
    yield
    logger.info("NeuralDock shutting down")


# ── App instance ──────────────────────────────────────────────
app = FastAPI(
    title=settings.app_name,
    description="AI-powered legal contract analysis platform",
    version=settings.app_version,
    # M5: disable interactive docs in production
    docs_url="/docs"        if settings.debug else None,
    redoc_url="/redoc"      if settings.debug else None,
    openapi_url="/openapi.json" if settings.debug else None,
    lifespan=lifespan,
)

# ── Middleware (outermost first) ──────────────────────────────

# L7: Request ID — must be first so all downstream middleware/handlers
# can read request.state.request_id
if settings.request_id_enabled:
    from app.middleware.request_id import RequestIDMiddleware
    app.add_middleware(RequestIDMiddleware)

# L4: CORS — origins from config.
# When CORS_ORIGINS=* (dev default), allow_origins_regex covers everything.
# When specific origins are set (production), allow_credentials=True is safe.
_cors_origins = settings.cors_origins_list
_allow_all = _cors_origins == ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=[] if _allow_all else _cors_origins,
    allow_origin_regex=".*" if _allow_all else None,
    allow_credentials=not _allow_all,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)

# Prometheus metrics (pure ASGI)
if settings.metrics_enabled:
    try:
        from app.middleware.metrics import MetricsMiddleware
        app.add_middleware(MetricsMiddleware)
    except Exception:
        pass

# Rate limiting (pure ASGI)
if settings.rate_limit_enabled:
    from app.middleware.rate_limit import RateLimitMiddleware
    app.add_middleware(RateLimitMiddleware)


# ── Metrics endpoint ──────────────────────────────────────────
@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    if not settings.metrics_enabled:
        return Response(content="# metrics disabled\n", media_type="text/plain")
    try:
        from app.middleware.metrics import metrics_endpoint
        return metrics_endpoint()
    except Exception:
        return Response(content="# metrics unavailable\n", media_type="text/plain")


# ── Global exception handler (M8) ────────────────────────────
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    M8: All unhandled exceptions return a consistent schema:
        { error_code, message, request_id }
    The request_id allows correlating this response with server logs.
    """
    request_id = getattr(request.state, "request_id", str(uuid.uuid4()))
    logger.error(
        "Unhandled exception",
        path=request.url.path,
        method=request.method,
        request_id=request_id,
        error=str(exc),
        exc_info=True,
    )
    return JSONResponse(
        status_code=500,
        content={
            "error_code": "INTERNAL_SERVER_ERROR",
            "message":    "An unexpected error occurred. Quote the request_id when contacting support.",
            "request_id": request_id,
        },
        headers={"X-Request-ID": request_id},
    )


# ── Routers ───────────────────────────────────────────────────
app.include_router(health.router)
app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(jobs.router)
app.include_router(obligations.router)
app.include_router(anomalies.router)
app.include_router(negotiation.router)
app.include_router(portfolio.router)
app.include_router(playbook.router)
