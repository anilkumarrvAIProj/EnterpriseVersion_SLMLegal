"""
app/models/obligation.py
─────────────────────────
Stores individual obligations extracted from a contract.

One contract produces many obligations — typically 10-50 per contract.
Each obligation is tied to a job, document, and optionally a clause.

Obligation types:
  PAYMENT     — money owed, invoicing, fee obligations
  REPORTING   — reports, notifications, disclosures required
  COMPLIANCE  — regulatory, policy, standard compliance
  PERFORMANCE — service delivery, SLA, quality obligations
  NOTICE      — notice requirements (termination, change, etc.)
  RESTRICTION — non-compete, non-solicitation, exclusivity
  OTHER       — anything that doesn't fit above categories

Parties:
  PARTY_A  — typically the customer / buyer
  PARTY_B  — typically the vendor / supplier / service provider
  BOTH     — mutual obligation
  UNCLEAR  — cannot determine from context

Severity:
  CRITICAL — breach triggers immediate termination or heavy penalties
  HIGH     — significant financial or legal consequence
  MEDIUM   — standard commercial obligation
  LOW      — administrative or minor obligation
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Obligation(Base):
    __tablename__ = "obligations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    # ── Foreign keys ─────────────────────────────────────────
    job_id:      Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    tenant_id:   Mapped[str] = mapped_column(
        String(100), nullable=False, default="default", index=True
    )
    clause_id:   Mapped[str] = mapped_column(
        String(100), nullable=True, index=True
    )

    # ── Obligation content ────────────────────────────────────
    obligation_text:   Mapped[str] = mapped_column(Text,       nullable=False)
    obligation_type:   Mapped[str] = mapped_column(String(30), nullable=False)
    obligated_party:   Mapped[str] = mapped_column(String(20), nullable=False)
    due_date:          Mapped[str] = mapped_column(String(200),nullable=True)
    trigger_condition: Mapped[str] = mapped_column(String(300),nullable=True)
    severity:          Mapped[str] = mapped_column(String(20), nullable=False,
                                                   default="MEDIUM")
    is_recurring:      Mapped[bool]= mapped_column(Boolean,    nullable=False,
                                                   default=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def __repr__(self) -> str:
        return (
            f"<Obligation {self.obligation_type} "
            f"party={self.obligated_party} sev={self.severity}>"
        )
