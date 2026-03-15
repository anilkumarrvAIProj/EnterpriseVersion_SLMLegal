"""
app/services/audit_service.py
──────────────────────────────
H8: Write-only audit trail helper.

Usage (in any router):
    from app.services.audit_service import audit

    await audit(db, request, current_user, "document.upload",
                resource_type="document", resource_id=str(doc.id))

All writes are fire-and-forget — failures are logged but never
propagate to the caller. The audit trail must never break the main flow.
"""
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Standard action constants — use these everywhere for consistent querying
class Actions:
    LOGIN            = "auth.login"
    LOGIN_FAILED     = "auth.login_failed"
    LOGOUT           = "auth.logout"
    TOKEN_REFRESH    = "auth.token_refresh"
    DOCUMENT_UPLOAD  = "document.upload"
    DOCUMENT_DEDUP   = "document.deduplicated"
    JOB_QUEUED       = "job.queued"
    JOB_COMPLETED    = "job.completed"
    JOB_FAILED       = "job.failed"
    PLAYBOOK_READ    = "playbook.read"
    PLAYBOOK_UPDATE  = "playbook.update"
    TRAINING_SAVE    = "training.save"
    SUGGEST_RUN      = "playbook.suggest"


def _get_ip(request: Request | None) -> str | None:
    if not request:
        return None
    # Respect X-Forwarded-For if behind a reverse proxy
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def audit(
    db:            AsyncSession,
    request:       Request | None,
    user_id:       str,
    user_email:    str,
    tenant_id:     str,
    action:        str,
    resource_type: str  | None = None,
    resource_id:   str  | None = None,
    detail:        dict | None = None,
    success:       bool        = True,
    error_msg:     str  | None = None,
) -> None:
    """
    Append an audit log entry. Never raises.
    """
    try:
        from app.models.audit_log import AuditLog
        entry = AuditLog(
            id=uuid.uuid4(),
            user_id=str(user_id),
            user_email=user_email,
            tenant_id=str(tenant_id),
            ip_address=_get_ip(request),
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            detail=json.dumps(detail) if detail else None,
            success=success,
            error_msg=error_msg,
        )
        db.add(entry)
        await db.flush()   # flush within caller's transaction — commit handled by get_db
    except Exception as e:
        logger.warning(f"Audit write failed (non-fatal): {e}")


async def audit_from_user(
    db:      AsyncSession,
    request: Request | None,
    user,                    # User ORM object
    action:  str,
    **kwargs: Any,
) -> None:
    """Convenience wrapper that extracts user fields automatically."""
    await audit(
        db=db,
        request=request,
        user_id=str(user.id),
        user_email=user.email,
        tenant_id=user.tenant_id,
        action=action,
        **kwargs,
    )
