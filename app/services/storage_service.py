"""
app/services/storage_service.py
────────────────────────────────
Handles saving, retrieving, and deleting uploaded contract files.

Changes vs Stage 12:
  H5 — Magic-byte validation: content is inspected before saving.
       PDF must start with %PDF, DOCX must start with PK (ZIP header),
       TXT must be valid UTF-8 with no binary null bytes.
       Extension mismatch between claimed name and actual content → 400.
  H6 — Path traversal guard in get_file_path():
       Resolved path must be a child of settings.upload_dir.
  M6 — Duplicate upload detection: if a completed job already exists for
       this tenant + content_hash, return existing job_id immediately.
"""
import hashlib
import os
import uuid
from pathlib import Path

import pdfplumber
from fastapi import HTTPException, UploadFile

from app.config import settings


# ── Magic byte signatures ─────────────────────────────────────
_MAGIC: dict[str, list[bytes]] = {
    "pdf":  [b"%PDF"],
    "docx": [b"PK\x03\x04", b"PK\x05\x06"],   # ZIP/OOXML header
    "txt":  [],   # no magic bytes; validated separately
}


def _validate_content(contents: bytes, ext: str, filename: str) -> None:
    """
    H5: Verify file contents match claimed extension.
    Raises HTTPException 400 on mismatch or malformed content.
    """
    if ext == "txt":
        # Must be valid UTF-8 with no binary null bytes
        try:
            text = contents.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(
                status_code=400,
                detail=f"'{filename}' claims to be a text file but contains non-UTF-8 bytes.",
            )
        if b"\x00" in contents:
            raise HTTPException(
                status_code=400,
                detail=f"'{filename}' contains binary null bytes — not a valid text file.",
            )
        return

    magic_list = _MAGIC.get(ext, [])
    if not magic_list:
        return   # no signature defined for this ext — skip

    if not any(contents[:16].startswith(m) for m in magic_list):
        raise HTTPException(
            status_code=400,
            detail=(
                f"'{filename}' does not appear to be a valid {ext.upper()} file. "
                f"The file content does not match its extension. "
                f"Please verify the file is not corrupted or misnamed."
            ),
        )


def _upload_path(tenant_id: str) -> Path:
    """Per-tenant upload directory."""
    p = Path(settings.upload_dir) / tenant_id
    p.mkdir(parents=True, exist_ok=True)
    return p


def _compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def save_upload(file: UploadFile, tenant_id: str) -> dict:
    """
    Validates and saves uploaded file to disk.
    Returns metadata dict for the Document model.
    Raises HTTPException on: invalid extension, magic-byte mismatch,
    oversized file, or read error.
    """
    # Validate extension
    ext = Path(file.filename or "").suffix.lstrip(".").lower()
    if ext not in settings.allowed_extensions_list:
        raise HTTPException(
            status_code=400,
            detail=f"File type '.{ext}' not allowed. "
                   f"Accepted: {settings.allowed_extensions_list}",
        )

    # Read into memory (size limit enforced after read)
    contents = await file.read()
    if len(contents) > settings.max_upload_size_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum size of {settings.max_upload_size_mb} MB.",
        )

    if len(contents) == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    # H5: Validate content against extension
    _validate_content(contents, ext, file.filename or f"upload.{ext}")

    # Store with UUID filename to prevent collisions / path injection
    unique_name = f"{uuid.uuid4()}.{ext}"
    dest_path   = _upload_path(tenant_id) / unique_name
    dest_path.write_bytes(contents)

    pages = _count_pages(dest_path, ext)

    return {
        "filename":          unique_name,
        "original_filename": file.filename or unique_name,
        "file_path":         str(dest_path),
        "file_extension":    ext,
        "size_bytes":        len(contents),
        "size_kb":           round(len(contents) / 1024, 2),  # L2 fix
        "pages":             pages,
        "content_hash":      _compute_sha256(contents),
    }


def _count_pages(path: Path, ext: str) -> int | None:
    try:
        if ext == "pdf":
            with pdfplumber.open(path) as pdf:
                return len(pdf.pages)
    except Exception:
        pass
    return None


def get_file_path(file_path: str) -> Path:
    """
    H6: Resolves path and asserts it is inside settings.upload_dir.
    Prevents path traversal attacks on stored file_path values.
    """
    upload_root = Path(settings.upload_dir).resolve()
    p = Path(file_path).resolve()

    # Must be a descendant of the upload root
    try:
        p.relative_to(upload_root)
    except ValueError:
        raise HTTPException(
            status_code=403,
            detail="Access to the requested file path is not permitted.",
        )

    if not p.exists():
        raise HTTPException(status_code=404, detail="File not found on disk.")
    return p


def delete_file(file_path: str) -> None:
    """Deletes a stored file. Silent if already gone."""
    try:
        p = get_file_path(file_path)
        os.remove(p)
    except (FileNotFoundError, HTTPException):
        pass


async def find_duplicate(content_hash: str, tenant_id: str) -> str | None:
    """
    M6: Returns the job_id of an existing completed analysis for this
    content hash + tenant, or None if not found.
    Called before queueing a new job.
    """
    try:
        from sqlalchemy import select
        from app.database import AsyncSessionLocal
        from app.models.document import Document
        from app.models.job import Job, JobStatus

        async with AsyncSessionLocal() as db:
            # Find document with same hash for this tenant
            doc_result = await db.execute(
                select(Document).where(
                    Document.content_hash == content_hash,
                    Document.tenant_id    == tenant_id,
                )
            )
            doc = doc_result.scalar_one_or_none()
            if not doc:
                return None

            # Find a completed job for that document
            job_result = await db.execute(
                select(Job).where(
                    Job.document_id == doc.id,
                    Job.tenant_id   == tenant_id,
                    Job.status      == JobStatus.completed,
                ).order_by(Job.completed_at.desc())
            )
            job = job_result.scalar_one_or_none()
            return str(job.id) if job else None
    except Exception:
        return None  # fail open — let the job queue normally
