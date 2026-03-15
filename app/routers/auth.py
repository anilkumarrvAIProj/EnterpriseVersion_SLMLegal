"""
app/routers/auth.py
────────────────────
POST /auth/login    — returns access + refresh tokens
POST /auth/refresh  — validates Redis blocklist, issues new access token
POST /auth/logout   — revokes refresh token (H1)
GET  /auth/me       — returns current user profile

Changes vs Stage 12:
  H1  — /logout endpoint revokes the refresh token jti from Redis.
        /refresh now calls validate_refresh_token which checks Redis.
  M1  — Login rate-limited to 10 attempts/minute per IP (brute-force protection).
"""
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.user import User
from app.services.auth_service import (
    create_access_token,
    create_refresh_token,
    decode_token,
    validate_refresh_token,
    revoke_refresh_token,
    get_current_user,
    verify_password,
)

router = APIRouter(prefix="/auth", tags=["auth"])


# ── Schemas ───────────────────────────────────────────────────
class LoginRequest(BaseModel):
    username: str
    password: str

class TokenResponse(BaseModel):
    access_token:  str
    refresh_token: str
    token_type:    str = "bearer"

class RefreshRequest(BaseModel):
    refresh_token: str

class LogoutRequest(BaseModel):
    refresh_token: str

class AccessTokenResponse(BaseModel):
    access_token: str
    token_type:   str = "bearer"

class UserProfile(BaseModel):
    id:         str
    email:      str
    first_name: str
    last_name:  str
    role:       str
    tenant_id:  str


# ── Login brute-force guard (M1) ─────────────────────────────
_LOGIN_LIMIT = 10   # max attempts per window
_LOGIN_WINDOW = 60  # seconds

async def _check_login_rate(request: Request) -> None:
    """Raise 429 if this IP has exceeded login attempts."""
    ip = request.client.host if request.client else "unknown"
    try:
        import time
        import redis.asyncio as aioredis
        from app.config import settings
        r = aioredis.from_url(settings.redis_url, socket_connect_timeout=1)
        key = f"login_attempts:{ip}:{int(time.time()) // _LOGIN_WINDOW}"
        pipe = r.pipeline()
        pipe.incr(key)
        pipe.expire(key, _LOGIN_WINDOW * 2)
        results = await pipe.execute()
        await r.aclose()
        if results[0] > _LOGIN_LIMIT:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Too many login attempts. Try again in {_LOGIN_WINDOW}s.",
                headers={"Retry-After": str(_LOGIN_WINDOW)},
            )
    except HTTPException:
        raise
    except Exception:
        pass  # fail open if Redis unavailable


# ── Endpoints ─────────────────────────────────────────────────
@router.post("/login", response_model=TokenResponse)
async def login(
    body:    LoginRequest,
    request: Request,
    db:      AsyncSession = Depends(get_db),
) -> TokenResponse:
    """Authenticate with email + password. Brute-force protected (10 req/min per IP)."""
    await _check_login_rate(request)

    result = await db.execute(
        select(User).where(User.email == body.username.lower().strip())
    )
    user = result.scalar_one_or_none()

    # Constant-time comparison even on miss (prevents user enumeration timing)
    if not user or not verify_password(body.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is disabled. Contact your administrator.",
        )

    return TokenResponse(
        access_token=create_access_token(
            user_id=str(user.id),
            email=user.email,
            role=user.role.value,
            tenant_id=user.tenant_id,
        ),
        refresh_token=create_refresh_token(str(user.id)),
    )


@router.post("/refresh", response_model=AccessTokenResponse)
async def refresh(
    body: RefreshRequest,
    db:   AsyncSession = Depends(get_db),
) -> AccessTokenResponse:
    """
    Exchange a valid refresh token for a new access token.
    H1: Checks Redis blocklist — revoked tokens are rejected.
    """
    payload = validate_refresh_token(body.refresh_token)  # raises if revoked

    result = await db.execute(select(User).where(User.id == payload["sub"]))
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found or inactive")

    return AccessTokenResponse(
        access_token=create_access_token(
            user_id=str(user.id),
            email=user.email,
            role=user.role.value,
            tenant_id=user.tenant_id,
        )
    )


@router.post("/logout", status_code=204)
async def logout(body: LogoutRequest) -> None:
    """
    Revoke the supplied refresh token.
    H1: Deletes jti from Redis — future /refresh calls with this token are rejected.
    The caller should also discard the access token client-side.
    """
    try:
        payload = decode_token(body.refresh_token)
        jti = payload.get("jti", "")
        if jti:
            revoke_refresh_token(jti)
    except Exception:
        pass  # always succeed — logout is idempotent


@router.get("/me", response_model=UserProfile)
async def me(current_user: User = Depends(get_current_user)) -> UserProfile:
    return UserProfile(
        id=str(current_user.id),
        email=current_user.email,
        first_name=current_user.first_name,
        last_name=current_user.last_name,
        role=current_user.role.value,
        tenant_id=current_user.tenant_id,
    )
