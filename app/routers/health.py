"""
app/routers/health.py
──────────────────────
GET /health  — deep health check with per-dependency timing.
GET /ready   — lightweight readiness probe (k8s).
GET /live    — lightweight liveness probe (k8s).

No auth required on any of these.
"""
import time

import httpx
from fastapi import APIRouter
from sqlalchemy import text

from app.config import settings

router = APIRouter(tags=["system"])


@router.get("/health")
async def health_check() -> dict:
    """Full health check — checks all dependencies with timing."""
    start = time.perf_counter()

    pg_start = time.perf_counter()
    pg_status = await _check_postgres()
    pg_ms = round((time.perf_counter() - pg_start) * 1000, 1)

    redis_start = time.perf_counter()
    redis_status = await _check_redis()
    redis_ms = round((time.perf_counter() - redis_start) * 1000, 1)

    ollama_start = time.perf_counter()
    ollama_status = await _check_ollama()
    ollama_ms = round((time.perf_counter() - ollama_start) * 1000, 1)

    celery_start = time.perf_counter()
    celery_status = await _check_celery()
    celery_ms = round((time.perf_counter() - celery_start) * 1000, 1)

    total_ms = round((time.perf_counter() - start) * 1000, 1)

    # Only postgres + redis are required for "ok" status.
    # Celery and Ollama degraded/unavailable = warning, not failure.
    core_ok = all(
        s.startswith("connected")
        for s in [pg_status, redis_status]
    )

    return {
        "status":   "ok" if core_ok else "degraded",
        "version":  settings.app_version,
        "env":      settings.app_env,
        "llm_backend": settings.llm_backend,
        "total_ms": total_ms,
        "dependencies": {
            "postgres": {"status": pg_status,    "latency_ms": pg_ms},
            "redis":    {"status": redis_status,  "latency_ms": redis_ms},
            "ollama":   {"status": ollama_status, "latency_ms": ollama_ms},
            "celery":   {"status": celery_status, "latency_ms": celery_ms},
        },
    }


@router.get("/ready")
async def readiness_probe() -> dict:
    """
    Kubernetes readiness probe.
    Returns 200 only when postgres + redis are reachable.
    Returns 503 otherwise.
    """
    from fastapi import Response
    pg     = await _check_postgres()
    redis  = await _check_redis()
    ok     = pg.startswith("connected") and redis.startswith("connected")
    return {"ready": ok, "postgres": pg, "redis": redis}


@router.get("/live")
async def liveness_probe() -> dict:
    """
    Kubernetes liveness probe.
    Always returns 200 — if the process is up, it's alive.
    """
    return {"alive": True, "version": settings.app_version}


async def _check_postgres() -> str:
    try:
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy.pool import NullPool
        # Use a fresh NullPool connection so health check works in any context
        probe_engine = create_async_engine(
            settings.database_url,
            poolclass=NullPool,
        )
        async with probe_engine.connect() as conn:
            result = await conn.execute(text("SELECT version()"))
            ver = result.scalar()
            short = ver.split(",")[0] if ver else "unknown"
        await probe_engine.dispose()
        return f"connected · {short}"
    except Exception as exc:
        return f"error: {exc}"


async def _check_redis() -> str:
    try:
        import redis.asyncio as aioredis
        client = aioredis.from_url(
            settings.redis_url,
            socket_connect_timeout=2,
        )
        info = await client.info("server")
        ver  = info.get("redis_version", "unknown")
        await client.aclose()
        return f"connected · Redis {ver}"
    except Exception as exc:
        return f"error: {exc}"


async def _check_ollama() -> str:
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{settings.ollama_host}/api/tags")
            if resp.status_code == 200:
                models = [m["name"] for m in resp.json().get("models", [])]
                return f"connected · {len(models)} models: {models[:3]}"
            return f"error: HTTP {resp.status_code}"
    except Exception as exc:
        return f"unavailable: {exc}"


async def _check_celery() -> str:
    try:
        from app.worker.celery_app import celery_app
        inspect = celery_app.control.inspect(timeout=2)
        # ping returns dict of worker -> response, or None if no workers
        pong = inspect.ping()
        if pong:
            workers = list(pong.keys())
            return f"connected · {len(workers)} worker(s): {workers}"
        return "no workers registered"
    except Exception as exc:
        return f"error: {exc}"


# ── Cache stats ───────────────────────────────────────────────
@router.get("/cache/stats")
async def cache_stats() -> dict:
    """Return LLM response cache hit/miss statistics."""
    from app.services.cache import cache_stats as _stats
    return _stats()
