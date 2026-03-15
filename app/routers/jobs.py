"""
app/routers/jobs.py
────────────────────
GET /jobs/{id}/status   — poll job progress
GET /jobs/{id}/results  — fetch results (stub — filled Stage 1+)
GET /jobs/              — list jobs for tenant
"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.job import Job, JobStatus
from app.models.user import User
from app.services.auth_service import get_current_user

router = APIRouter(prefix="/jobs", tags=["jobs"])


# ── Schemas ──────────────────────────────────────────────────
class JobStatus_Response(BaseModel):
    job_id:           str
    document_id:      str
    domain:           str
    status:           str
    progress_pct:     int
    current_layer:    str | None
    risk_score:       float | None
    clauses_found:    int | None
    clauses_missing:  int | None
    error_message:    str | None
    executive_summary:str | None = None
    created_at:       str
    started_at:       str | None
    completed_at:     str | None
    duration_seconds: float | None


# ── Endpoints ────────────────────────────────────────────────
@router.get("/{job_id}/status", response_model=JobStatus_Response)
async def get_job_status(
    job_id:       str,
    db:           AsyncSession = Depends(get_db),
    current_user: User         = Depends(get_current_user),
) -> JobStatus_Response:
    """Poll this endpoint every 1–2 seconds to track analysis progress."""

    result = await db.execute(
        select(Job).where(
            Job.id == job_id,
            Job.tenant_id == current_user.tenant_id,
        )
    )
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    return JobStatus_Response(
        job_id=str(job.id),
        document_id=str(job.document_id),
        domain=job.domain,
        status=job.status.value,
        progress_pct=job.progress_pct,
        current_layer=job.current_layer,
        risk_score=job.risk_score,
        clauses_found=job.clauses_found,
        clauses_missing=job.clauses_missing,
        error_message=job.error_message,
        executive_summary=job.executive_summary,
        created_at=job.created_at.isoformat(),
        started_at=job.started_at.isoformat() if job.started_at else None,
        completed_at=job.completed_at.isoformat() if job.completed_at else None,
        duration_seconds=job.duration_seconds,
    )


@router.get("/{job_id}/results")
async def get_job_results(
    job_id:       str,
    db:           AsyncSession = Depends(get_db),
    current_user: User         = Depends(get_current_user),
) -> dict:
    """
    Returns full analysis results including all clause detection results.
    Stage 1: L1 clause detection (41 clauses).
    Stage 2+: adds extraction, risk scores, etc.
    """
    from app.models.clause_result import ClauseResult

    result = await db.execute(
        select(Job).where(
            Job.id == job_id,
            Job.tenant_id == current_user.tenant_id,
        )
    )
    job = result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if job.status == JobStatus.queued:
        return {"status": "queued", "message": "Job queued, not yet started."}
    if job.status == JobStatus.processing:
        return {
            "status": "processing",
            "progress_pct": job.progress_pct,
            "current_layer": job.current_layer,
        }
    if job.status == JobStatus.failed:
        return {"status": "failed", "error": job.error_message}

    # Fetch clause results
    cr_result = await db.execute(
        select(ClauseResult)
        .where(ClauseResult.job_id == job_id)
        .order_by(ClauseResult.category, ClauseResult.clause_name)
    )
    clause_rows = cr_result.scalars().all()

    # Build category breakdown
    by_category: dict = {}
    for row in clause_rows:
        cat = row.category
        if cat not in by_category:
            by_category[cat] = {"found": 0, "missing": 0, "risk": 0.0, "clauses": []}
        if row.found:
            by_category[cat]["found"] += 1
        else:
            by_category[cat]["missing"] += 1
            by_category[cat]["risk"] += row.risk_contribution or 0.0
        by_category[cat]["clauses"].append({
            "clause_id":             row.clause_id,
            "clause_name":           row.clause_name,
            "found":                 row.found,
            "confidence":            round(row.confidence or 0.0, 2),
            "risk_weight":           row.risk_weight,
            "risk_contribution":     round(row.risk_contribution or 0.0, 1),
            # L2
            "extracted_text":        row.extracted_text,
            "section_reference":     row.section_reference,
            "page_number":           row.page_number,
            "char_start":            row.char_start,
            "char_end":              row.char_end,
            # L3
            "risk_score":            round(row.risk_score or 0.0, 1),
            "risk_rationale":        row.risk_rationale,
            "exposure_amount":       row.exposure_amount,
            # L4
            "playbook_verdict":      row.playbook_verdict,
            "deviation_summary":     row.deviation_summary,
            "negotiation_priority":  row.negotiation_priority,
            # L5
            "redline_instruction":   row.redline_instruction,
            "suggested_text":        row.suggested_text,
            "redline_status":        row.redline_status,
        })

    # Determine risk level
    score = job.risk_score or 0
    if score >= 80:   risk_level = "Critical Risk"
    elif score >= 60: risk_level = "High Risk"
    elif score >= 30: risk_level = "Medium Risk"
    else:             risk_level = "Low Risk"

    # Top 5 highest risk clauses across all categories
    all_clauses_flat = [
        c for cat in by_category.values() for c in cat["clauses"]
    ]
    top_risks = sorted(
        all_clauses_flat, key=lambda x: x["risk_score"], reverse=True
    )[:5]

    # Negotiation priority breakdown
    priority_1 = [c for c in all_clauses_flat if c.get("negotiation_priority") == 1]
    priority_2 = [c for c in all_clauses_flat if c.get("negotiation_priority") == 2]

    # Verdict counts
    verdict_counts: dict = {}
    for c in all_clauses_flat:
        v = c.get("playbook_verdict") or "UNKNOWN"
        verdict_counts[v] = verdict_counts.get(v, 0) + 1

    # Redlines — only SUGGESTED ones for the summary view
    redlines_suggested = [
        c for c in all_clauses_flat
        if c.get("redline_status") == "SUGGESTED"
    ]
    redlines_sorted = sorted(
        redlines_suggested,
        key=lambda x: x.get("negotiation_priority") or 3
    )

    return {
        "job_id":               str(job.id),
        "document_id":          str(job.document_id),
        "domain":               job.domain,
        "status":               "completed",
        "layers_completed":     [
            "L1_detection", "L2_extraction",
            "L3_risk_scoring", "L4_playbook",
            "L5_redlining", "L6_obligations",
            "L8_anomalies", "L9_negotiation"
        ],
        "risk_score":           job.risk_score,
        "risk_level":           risk_level,
        "clauses_found":        job.clauses_found,
        "clauses_missing":      job.clauses_missing,
        "duration_seconds":     job.duration_seconds,
        "completed_at":         job.completed_at.isoformat() if job.completed_at else None,
        "executive_summary":    job.executive_summary,
        "negotiation_summary":  job.negotiation_summary,
        "redline_summary":      job.redline_summary,
        "verdict_counts":       verdict_counts,
        "priority_1_count":     len(priority_1),
        "priority_2_count":     len(priority_2),
        "redlines_count":       len(redlines_suggested),
        "obligations_count":    job.obligations_count,
        "anomalies_count":      job.anomalies_count,
        "top_risks":            top_risks,
        "priority_1_issues":    priority_1[:10],
        "redlines":             redlines_sorted[:15],
        "L1_detection": {
            "total_clauses": len(clause_rows),
            "by_category":   by_category,
        },
    }


@router.get("/", response_model=list[JobStatus_Response])
async def list_jobs(
    db:           AsyncSession = Depends(get_db),
    current_user: User         = Depends(get_current_user),
    limit:        int = 20,
    offset:       int = 0,
) -> list[JobStatus_Response]:
    """List all jobs for the current tenant, most recent first."""

    result = await db.execute(
        select(Job)
        .where(Job.tenant_id == current_user.tenant_id)
        .order_by(Job.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    jobs = result.scalars().all()
    return [
        JobStatus_Response(
            job_id=str(j.id),
            document_id=str(j.document_id),
            domain=j.domain,
            status=j.status.value,
            progress_pct=j.progress_pct,
            current_layer=j.current_layer,
            risk_score=j.risk_score,
            clauses_found=j.clauses_found,
            clauses_missing=j.clauses_missing,
            error_message=j.error_message,
            created_at=j.created_at.isoformat(),
            started_at=j.started_at.isoformat() if j.started_at else None,
            completed_at=j.completed_at.isoformat() if j.completed_at else None,
            duration_seconds=j.duration_seconds,
        )
        for j in jobs
    ]
