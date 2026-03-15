"""
app/services/auth_service.py
─────────────────────────────
JWT creation / validation / revocation.

Changes vs Stage 12:
  H1  — Refresh token jti stored in Redis on issue.
        Revoked (deleted from Redis) on logout.
        Every /auth/refresh call checks Redis before issuing a new access token.
        Disabled users: existing refresh tokens immediately stop working because
        get_current_user re-fetches the User row on every request.
  L10 — Renamed decode_access_token alias added so rate_limit.py import works.
  M4  — require_role now has clear docstring; wire-up done in each router.
"""
from datetime import datetime, timedelta, timezone
from typing import Any
import uuid

import bcrypt
from jose import JWTError, jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.user import User, UserRole

# ── Redis token store ─────────────────────────────────────────
# Stores valid refresh token jtis.  Key = "rt:<jti>", value = user_id.
# TTL = refresh token lifetime.  On logout, key is deleted.

def _get_redis():
    """Lazy Redis client — avoids import-time connection failures."""
    import redis as _redis
    return _redis.Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


def _store_refresh_jti(jti: str, user_id: str, ttl_days: int) -> None:
    try:
        r = _get_redis()
        r.setex(f"rt:{jti}", int(ttl_days * 86400), user_id)
    except Exception:
        pass  # fail open — token still works, just can't be revoked


def _refresh_jti_valid(jti: str) -> bool:
    """Returns True if the refresh jti exists in Redis (not revoked)."""
    try:
        r = _get_redis()
        return r.exists(f"rt:{jti}") == 1
    except Exception:
        return True  # fail open if Redis unavailable


def revoke_refresh_token(jti: str) -> None:
    """Delete the jti from Redis — token becomes permanently invalid."""
    try:
        r = _get_redis()
        r.delete(f"rt:{jti}")
    except Exception:
        pass


# ── Password hashing ──────────────────────────────────────────
def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))


# ── Token creation ────────────────────────────────────────────
def _create_token(data: dict[str, Any], expires_delta: timedelta) -> tuple[str, str]:
    """Returns (encoded_jwt, jti)."""
    payload = data.copy()
    jti = str(uuid.uuid4())
    payload["exp"] = datetime.now(timezone.utc) + expires_delta
    payload["iat"] = datetime.now(timezone.utc)
    payload["jti"] = jti
    return jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm), jti


def create_access_token(user_id: str, email: str, role: str, tenant_id: str) -> str:
    token, _ = _create_token(
        {"sub": user_id, "email": email, "role": role,
         "tenant_id": tenant_id, "type": "access"},
        timedelta(minutes=settings.jwt_access_token_expire_minutes),
    )
    return token


def create_refresh_token(user_id: str) -> str:
    """Create refresh token and register its jti in Redis."""
    token, jti = _create_token(
        {"sub": user_id, "type": "refresh"},
        timedelta(days=settings.jwt_refresh_token_expire_days),
    )
    _store_refresh_jti(jti, user_id, settings.jwt_refresh_token_expire_days)
    return token


# ── Token validation ──────────────────────────────────────────
def decode_token(token: str) -> dict[str, Any]:
    try:
        return jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.jwt_algorithm],
        )
    except JWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token invalid or expired",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


# Alias used by rate_limit.py (fixes L10)
decode_access_token = decode_token


def validate_refresh_token(token: str) -> dict[str, Any]:
    """
    Decode + verify this is a refresh token + check Redis blocklist.
    Raises 401 if revoked or not a refresh token.
    """
    payload = decode_token(token)
    if payload.get("type") != "refresh":
        raise HTTPException(status_code=401, detail="Not a refresh token")
    jti = payload.get("jti", "")
    if not _refresh_jti_valid(jti):
        raise HTTPException(status_code=401, detail="Refresh token has been revoked")
    return payload


# ── FastAPI dependency — get current user ─────────────────────
_bearer = HTTPBearer()


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> User:
    payload = decode_token(credentials.credentials)
    if payload.get("type") != "access":
        raise HTTPException(status_code=401, detail="Invalid token type")

    user_id = payload.get("sub")
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or inactive")
    return user


# ── Role enforcement ──────────────────────────────────────────
def require_role(*roles: UserRole):
    """
    Dependency factory — restricts endpoint to specific roles.

    Usage:
        @router.patch("/{domain}/{clause_id}")
        async def update_clause(
            current_user: User = Depends(require_role(UserRole.domain_admin, UserRole.super_admin))
        ): ...
    """
    async def _check(current_user: User = Depends(get_current_user)) -> User:
        if current_user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{current_user.role.value}' not permitted. "
                       f"Required: {[r.value for r in roles]}",
            )
        return current_user
    return _check
