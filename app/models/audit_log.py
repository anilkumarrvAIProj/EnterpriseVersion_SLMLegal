"""
app/models/audit_log.py
────────────────────────
H8: Immutable audit trail for all significant actions.

Every write operation — uploads, playbook changes, login, logout,
user management — appends a row here. Rows are NEVER deleted or updated.

Used for: SOC 2, GDPR data access logging, ISO 27001 audit trail.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, String, Text, Index
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    # Who
    user_id:   Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    user_email:Mapped[str] = mapped_column(String(255), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    ip_address:Mapped[str] = mapped_column(String(45),  nullable=True)   # IPv4/IPv6

    # What
    action:        Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(String(100), nullable=True)
    resource_id:   Mapped[str] = mapped_column(String(200), nullable=True)
    detail:        Mapped[str] = mapped_column(Text, nullable=True)       # free-form JSON string

    # Outcome
    success:   Mapped[bool] = mapped_column(nullable=False, default=True)
    error_msg: Mapped[str]  = mapped_column(Text, nullable=True)

    # When
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
        index=True,
    )

    __table_args__ = (
        Index("ix_audit_tenant_action", "tenant_id", "action"),
        Index("ix_audit_tenant_ts",     "tenant_id", "created_at"),
    )

    def __repr__(self) -> str:
        return f"<AuditLog {self.action} by {self.user_email} at {self.created_at}>"
