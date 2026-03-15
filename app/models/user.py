"""
app/models/user.py
──────────────────
User and Tenant ORM models.

Roles:
  viewer      — read results only
  analyst     — upload + analyse
  team_lead   — analyst + see team results
  domain_admin— configure domains/clauses
  model_admin — manage models/routing
  super_admin — everything
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Enum, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
import enum

from app.database import Base


class UserRole(str, enum.Enum):
    viewer       = "viewer"
    analyst      = "analyst"
    team_lead    = "team_lead"
    domain_admin = "domain_admin"
    model_admin  = "model_admin"
    super_admin  = "super_admin"


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False, index=True
    )
    hashed_password: Mapped[str] = mapped_column(Text, nullable=False)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str]  = mapped_column(String(100), nullable=False)
    role: Mapped[UserRole]  = mapped_column(
        Enum(UserRole), nullable=False, default=UserRole.analyst
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    tenant_id: Mapped[str]  = mapped_column(
        String(100), nullable=False, default="default", index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def __repr__(self) -> str:
        return f"<User {self.email} role={self.role}>"
