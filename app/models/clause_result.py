"""
app/models/clause_result.py
────────────────────────────
Stores the result of Layer 1 clause detection for each clause
in a job. One row per clause per job = 41 rows per legal analysis.

Stage 2 adds: extracted_text, section, page, char_start, char_end
Stage 3 adds: risk_score, risk_rationale, exposure_amount
Stage 4 adds: playbook_verdict, deviation_summary
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ClauseResult(Base):
    __tablename__ = "clause_results"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )

    # ── Foreign keys ─────────────────────────────────────────
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), nullable=False, index=True
    )
    tenant_id: Mapped[str] = mapped_column(
        String(100), nullable=False, default="default", index=True
    )

    # ── Clause identity ───────────────────────────────────────
    clause_id: Mapped[str] = mapped_column(
        String(100), nullable=False, index=True
    )  # e.g. "limitation_of_liability"
    clause_name: Mapped[str] = mapped_column(
        String(255), nullable=False
    )  # e.g. "Limitation of Liability"
    category: Mapped[str] = mapped_column(
        String(50), nullable=False
    )  # e.g. "liability", "basics", "ip"
    risk_weight: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5
    )  # 1-10, from domain.json

    # ── L1 Detection results ──────────────────────────────────
    found: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    confidence: Mapped[float] = mapped_column(
        Float, nullable=True
    )  # 0.0 - 1.0

    # Chunks that confirmed/denied (for long contracts)
    chunks_checked: Mapped[int] = mapped_column(Integer, nullable=True)
    chunks_confirmed: Mapped[int] = mapped_column(Integer, nullable=True)

    # Risk contribution to overall score
    # = risk_weight if missing and required, else 0
    risk_contribution: Mapped[float] = mapped_column(Float, nullable=True)

    # Raw model response for debugging
    raw_response: Mapped[str] = mapped_column(Text, nullable=True)

    # ── Stage 2+ fields (null until those stages run) ─────────
    extracted_text: Mapped[str] = mapped_column(Text, nullable=True)
    section_reference: Mapped[str] = mapped_column(String(100), nullable=True)
    page_number: Mapped[int] = mapped_column(Integer, nullable=True)
    char_start: Mapped[int] = mapped_column(Integer, nullable=True)
    char_end: Mapped[int] = mapped_column(Integer, nullable=True)

    # ── Stage 3+ fields (null until Stage 3 runs) ─────────────
    risk_score:     Mapped[float] = mapped_column(Float, nullable=True)
    risk_rationale: Mapped[str]   = mapped_column(Text,  nullable=True)
    exposure_amount:Mapped[float] = mapped_column(Float, nullable=True)

    # ── Stage 4+ fields (null until Stage 4 runs) ─────────────
    playbook_verdict:     Mapped[str] = mapped_column(String(20), nullable=True)
    deviation_summary:    Mapped[str] = mapped_column(Text,       nullable=True)
    negotiation_priority: Mapped[int] = mapped_column(Integer,    nullable=True)

    # ── Stage 5+ fields (null until Stage 5 runs) ─────────────
    suggested_text:       Mapped[str] = mapped_column(Text,       nullable=True)
    redline_instruction:  Mapped[str] = mapped_column(Text,       nullable=True)
    redline_status:       Mapped[str] = mapped_column(String(20), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    def __repr__(self) -> str:
        return (
            f"<ClauseResult {self.clause_id} "
            f"found={self.found} conf={self.confidence}>"
        )
