"""
app/models/document.py
──────────────────────
Stores metadata for every uploaded contract file.
The file itself lives on the Docker volume at file_path.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    filename: Mapped[str]   = mapped_column(String(512), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(512), nullable=False)
    file_path: Mapped[str]  = mapped_column(Text, nullable=False)
    file_extension: Mapped[str] = mapped_column(String(10), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pages: Mapped[int]      = mapped_column(Integer, nullable=True)
    content_hash: Mapped[str] = mapped_column(
        String(64), nullable=True, index=True
    )  # SHA-256 for dedup detection

    # Ownership
    uploaded_by: Mapped[uuid.UUID] = mapped_column(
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

    @property
    def size_kb(self) -> float:
        return round(self.size_bytes / 1024, 1)

    def __repr__(self) -> str:
        return f"<Document {self.filename} pages={self.pages}>"
