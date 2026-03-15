"""
app/models/job.py
─────────────────
Analysis job tracking.
Each upload creates a Job. The Celery worker updates status as it progresses.
Additional result tables (ClauseResult, Extraction, etc.) are added in Stage 1+.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Enum, Float, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column
import enum

from app.database import Base


class JobStatus(str, enum.Enum):
    queued      = "queued"
    processing  = "processing"
    completed   = "completed"
    failed      = "failed"
    cancelled   = "cancelled"


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    domain: Mapped[str] = mapped_column(
        String(50), nullable=False, default="legal"
    )
    model_id: Mapped[str] = mapped_column(
        String(100), nullable=True
    )  # e.g. "qwen2.5:1.5b"

    status: Mapped[JobStatus] = mapped_column(
        Enum(JobStatus), nullable=False, default=JobStatus.queued, index=True
    )
    progress_pct: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    current_layer: Mapped[str] = mapped_column(
        String(100), nullable=True
    )  # e.g. "L1_detection"

    # Results summary (populated on completion)
    risk_score:             Mapped[float] = mapped_column(Float,   nullable=True)
    clauses_found:          Mapped[int]   = mapped_column(Integer, nullable=True)
    clauses_missing:        Mapped[int]   = mapped_column(Integer, nullable=True)
    obligations_count:      Mapped[int]   = mapped_column(Integer, nullable=True)
    anomalies_count:        Mapped[int]   = mapped_column(Integer, nullable=True)
    error_message:          Mapped[str]   = mapped_column(Text,    nullable=True)
    executive_summary:      Mapped[str]   = mapped_column(Text,    nullable=True)
    negotiation_summary:    Mapped[str]   = mapped_column(Text,    nullable=True)
    redline_summary:        Mapped[str]   = mapped_column(Text,    nullable=True)
    negotiation_strategy:   Mapped[str]   = mapped_column(Text,    nullable=True)

    # Ownership
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    tenant_id: Mapped[str] = mapped_column(
        String(100), nullable=False, default="default", index=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    started_at: Mapped[datetime]   = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def duration_seconds(self) -> float | None:
        if self.started_at and self.completed_at:
            return (self.completed_at - self.started_at).total_seconds()
        return None

    def __repr__(self) -> str:
        return f"<Job {self.id} status={self.status} domain={self.domain}>"
