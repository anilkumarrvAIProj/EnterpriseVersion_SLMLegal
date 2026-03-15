"""
app/routers/anomalies.py
─────────────────────────
GET /jobs/{job_id}/anomalies — returns all anomaly flags for a job.
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.job import Job
from app.models.anomaly_flag import AnomalyFlag
from app.routers.auth import get_current_user
from app.models.user import User

router = APIRouter(prefix="/jobs", tags=["anomalies"])


@router.get("/{job_id}/anomalies")
async def get_anomalies(
    job_id:       str,
    db:           AsyncSession = Depends(get_db),
    current_user: User         = Depends(get_current_user),
) -> dict:
    """Returns all anomaly flags detected for a contract."""

    job_result = await db.execute(
        select(Job).where(
            Job.id == job_id,
            Job.tenant_id == current_user.tenant_id,
        )
    )
    job = job_result.scalar_one_or_none()
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if job.status.value != "completed":
        return {
            "status":  job.status.value,
            "message": "Job not yet completed",
        }

    flags_result = await db.execute(
        select(AnomalyFlag)
        .where(AnomalyFlag.job_id == job_id)
        .order_by(AnomalyFlag.severity, AnomalyFlag.anomaly_type)
    )
    rows = flags_result.scalars().all()

    severity_order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}
    rows_sorted    = sorted(rows, key=lambda r: severity_order.get(r.severity, 9))

    flags = [
        {
            "id":               str(row.id),
            "anomaly_type":     row.anomaly_type,
            "severity":         row.severity,
            "title":            row.title,
            "description":      row.description,
            "affected_clauses": row.affected_clauses,
            "recommendation":   row.recommendation,
        }
        for row in rows_sorted
    ]

    severity_counts: dict = {}
    for row in rows:
        s = row.severity
        severity_counts[s] = severity_counts.get(s, 0) + 1

    type_counts: dict = {}
    for row in rows:
        t = row.anomaly_type
        type_counts[t] = type_counts.get(t, 0) + 1

    return {
        "job_id":          job_id,
        "total_anomalies": len(flags),
        "severity_counts": severity_counts,
        "type_counts":     type_counts,
        "flags":           flags,
    }
