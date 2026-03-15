"""
app/models/anomaly_flag.py
───────────────────────────
Stores semantic anomaly flags detected in a contract.

Anomaly types:
  COMBINATION   — unusual clause combination (e.g. liability cap + no indemnity)
  ONE_SIDED     — obligations skewed heavily to one party
  MISSING_CLUSTER — related clauses all absent together
  CONTRADICTORY — clauses that contradict each other
  STRUCTURAL    — fundamental structural issues (no parties, no date)
  TEMPORAL      — date/timing issues (past date, no retroactive clause)
  IMBALANCE     — risk profile heavily skewed vs portfolio norm
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AnomalyFlag(Base):
    __tablename__ = "anomaly_flags"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    job_id:      Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    tenant_id:   Mapped[str] = mapped_column(
        String(100), nullable=False, default="default"
    )

    anomaly_type:     Mapped[str] = mapped_column(String(50),  nullable=False, index=True)
    severity:         Mapped[str] = mapped_column(String(20),  nullable=False,
                                                  default="MEDIUM", index=True)
    title:            Mapped[str] = mapped_column(String(200), nullable=False)
    description:      Mapped[str] = mapped_column(Text,        nullable=True)
    affected_clauses: Mapped[str] = mapped_column(Text,        nullable=True)
    recommendation:   Mapped[str] = mapped_column(Text,        nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def __repr__(self) -> str:
        return f"<AnomalyFlag {self.anomaly_type} sev={self.severity}: {self.title[:40]}>"
