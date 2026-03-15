"""
app/routers/documents.py
─────────────────────────
POST /documents/upload  — upload contract, create job, queue analysis
GET  /documents/{id}    — document metadata
GET  /documents/        — list documents for tenant

Changes vs Stage 12:
  H8  — audit_from_user() called on every upload (success and failure).
  M4  — upload requires analyst role or above (viewers cannot upload).
  M6  — Duplicate upload detection: if identical content already analysed,
         returns the existing job_id immediately without requeueing.
  L2  — size_kb computed correctly (bytes / 1024).
"""
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File, Form
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.document import Document
from app.models.job import Job, JobStatus
from app.models.user import User, UserRole
from app.services.audit_service import audit_from_user, Actions
from app.services.auth_service import get_current_user, require_role
from app.services.storage_service import save_upload, find_duplicate
from app.worker.tasks import analyse_document

router = APIRouter(prefix="/documents", tags=["documents"])

# Roles that may upload contracts (viewer cannot)
_CAN_UPLOAD = (UserRole.analyst, UserRole.team_lead,
               UserRole.domain_admin, UserRole.model_admin, UserRole.super_admin)


# ── Schemas ───────────────────────────────────────────────────
class UploadResponse(BaseModel):
    document_id:  str
    filename:     str
    pages:        int | None
    size_kb:      float
    job_id:       str
    status:       str
    deduplicated: bool = False
    message:      str

class DocumentDetail(BaseModel):
    document_id:       str
    filename:          str
    original_filename: str
    pages:             int | None
    size_kb:           float
    file_extension:    str
    uploaded_by:       str
    created_at:        str


# ── Endpoints ─────────────────────────────────────────────────
@router.post("/upload", response_model=UploadResponse, status_code=201)
async def upload_document(
    request:      Request,
    file:         UploadFile = File(...),
    domain:       str        = Form(default="legal"),
    model:        str        = Form(default=""),
    db:           AsyncSession = Depends(get_db),
    current_user: User         = Depends(require_role(*_CAN_UPLOAD)),
) -> UploadResponse:
    """
    Upload a contract for analysis.
    - Validates file type and content (magic bytes)
    - Deduplicates: identical content already analysed → returns existing job
    - Saves file, creates Document + Job records, queues Celery task
    - Requires analyst role or above
    """
    try:
        meta = await save_upload(file, tenant_id=current_user.tenant_id)
    except HTTPException as exc:
        await audit_from_user(
            db, request, current_user,
            action=Actions.DOCUMENT_UPLOAD,
            success=False,
            error_msg=exc.detail,
        )
        raise

    # M6: Check for duplicate — same content already completed for this tenant
    existing_job_id = await find_duplicate(
        content_hash=meta["content_hash"],
        tenant_id=current_user.tenant_id,
    )
    if existing_job_id:
        await audit_from_user(
            db, request, current_user,
            action=Actions.DOCUMENT_DEDUP,
            resource_type="job",
            resource_id=existing_job_id,
            detail={"content_hash": meta["content_hash"]},
        )
        return UploadResponse(
            document_id="",
            filename=meta["filename"],
            pages=meta.get("pages"),
            size_kb=meta["size_kb"],
            job_id=existing_job_id,
            status="completed",
            deduplicated=True,
            message="Identical contract already analysed. Returning existing results.",
        )

    # Persist Document record
    doc = Document(
        id=uuid.uuid4(),
        uploaded_by=current_user.id,
        tenant_id=current_user.tenant_id,
        **{k: v for k, v in meta.items() if k != "size_kb"},
    )
    db.add(doc)
    await db.flush()

    # Persist Job record
    job = Job(
        id=uuid.uuid4(),
        document_id=doc.id,
        domain=domain,
        model_id=model or None,
        status=JobStatus.queued,
        created_by=current_user.id,
        tenant_id=current_user.tenant_id,
    )
    db.add(job)
    await db.commit()

    # H8: Audit successful upload
    await audit_from_user(
        db, request, current_user,
        action=Actions.DOCUMENT_UPLOAD,
        resource_type="document",
        resource_id=str(doc.id),
        detail={"domain": domain, "filename": meta["original_filename"],
                "size_kb": meta["size_kb"], "job_id": str(job.id)},
    )
    await db.commit()

    # Queue analysis task
    analyse_document.apply_async(
        args=[str(job.id), str(doc.id), domain],
        queue="analysis",
        task_id=str(job.id),
    )

    return UploadResponse(
        document_id=str(doc.id),
        filename=doc.filename,
        pages=doc.pages,
        size_kb=meta["size_kb"],
        job_id=str(job.id),
        status=job.status.value,
        message="Document uploaded. Analysis queued. Poll /jobs/{job_id}/status for progress.",
    )


@router.get("/{document_id}", response_model=DocumentDetail)
async def get_document(
    document_id:  str,
    db:           AsyncSession = Depends(get_db),
    current_user: User         = Depends(get_current_user),
) -> DocumentDetail:
    result = await db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.tenant_id == current_user.tenant_id,
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    return DocumentDetail(
        document_id=str(doc.id),
        filename=doc.filename,
        original_filename=doc.original_filename,
        pages=doc.pages,
        size_kb=round((doc.size_bytes or 0) / 1024, 2),   # L2: bytes → KB
        file_extension=doc.file_extension,
        uploaded_by=str(doc.uploaded_by),
        created_at=doc.created_at.isoformat(),
    )


@router.get("/", response_model=list[DocumentDetail])
async def list_documents(
    db:           AsyncSession = Depends(get_db),
    current_user: User         = Depends(get_current_user),
    limit:        int = 20,
    offset:       int = 0,
) -> list[DocumentDetail]:
    result = await db.execute(
        select(Document)
        .where(Document.tenant_id == current_user.tenant_id)
        .order_by(Document.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    docs = result.scalars().all()
    return [
        DocumentDetail(
            document_id=str(d.id),
            filename=d.filename,
            original_filename=d.original_filename,
            pages=d.pages,
            size_kb=round((d.size_bytes or 0) / 1024, 2),
            file_extension=d.file_extension,
            uploaded_by=str(d.uploaded_by),
            created_at=d.created_at.isoformat(),
        )
        for d in docs
    ]
