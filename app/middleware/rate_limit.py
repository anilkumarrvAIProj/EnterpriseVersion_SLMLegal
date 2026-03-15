"""
app/middleware/rate_limit.py
─────────────────────────────
Per-tenant sliding-window rate limiter using Redis.
Pure ASGI middleware (no BaseHTTPMiddleware).

Changes vs Stage 12:
  H10 — Module-level Redis connection pool replaces per-request
         aioredis.from_url() which created and closed a connection on
         every single HTTP request.  Pool is created once on first use
         and shared for the process lifetime.
  L10 — Uses decode_access_token alias (now exists in auth_service).
"""
import time
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.config import settings

_EXEMPT = {"/health", "/ready", "/live", "/docs", "/redoc", "/openapi.json", "/metrics"}

# ── Module-level Redis pool (H10) ─────────────────────────────
# Created once on first request, reused for all subsequent requests.
_redis_pool = None


def _get_pool():
    global _redis_pool
    if _redis_pool is None:
        import redis.asyncio as aioredis
        _redis_pool = aioredis.ConnectionPool.from_url(
            settings.redis_url,
            max_connections=20,
            socket_connect_timeout=1,
            socket_timeout=1,
            decode_responses=True,
        )
    return _redis_pool


class RateLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not settings.rate_limit_enabled:
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        if request.url.path in _EXEMPT:
            await self.app(scope, receive, send)
            return

        key = _extract_rate_key(request)
        if key:
            allowed, retry_after = await _check_rate_limit(key)
            if not allowed:
                response = JSONResponse(
                    status_code=429,
                    content={
                        "error_code": "RATE_LIMIT_EXCEEDED",
                        "message":    "Too many requests.",
                        "retry_after_seconds": retry_after,
                    },
                    headers={"Retry-After": str(retry_after)},
                )
                await response(scope, receive, send)
                return

        await self.app(scope, receive, send)


def _extract_rate_key(request: Request) -> str | None:
    """Return tenant_id from Bearer token, or ip:<addr> for unauthenticated."""
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        try:
            from app.services.auth_service import decode_access_token
            payload = decode_access_token(auth.split(" ", 1)[1])
            return f"tenant:{payload.get('tenant_id', 'default')}"
        except Exception:
            pass
    ip = request.client.host if request.client else "unknown"
    return f"ip:{ip}"


async def _check_rate_limit(key: str) -> tuple[bool, int]:
    """Sliding-window counter using shared pool (H10)."""
    try:
        import redis.asyncio as aioredis
        window = settings.rate_limit_window_seconds
        limit  = settings.rate_limit_requests
        rkey   = f"ratelimit:{key}:{int(time.time()) // window}"

        client = aioredis.Redis(connection_pool=_get_pool())
        pipe   = client.pipeline()
        pipe.incr(rkey)
        pipe.expire(rkey, window * 2)
        results = await pipe.execute()

        return (results[0] <= limit), window
    except Exception:
        return True, 0  # fail open — never block on Redis outage
