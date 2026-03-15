"""
app/routers/obligations.py
───────────────────────────
GET /jobs/{job_id}/obligations  — returns all obligations for a job
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.job import Job
from app.models.obligation import Obligation
from app.routers.auth import get_current_user
from app.models.user import User

router = APIRouter(prefix="/jobs", tags=["obligations"])


@router.get("/{job_id}/obligations")
async def get_obligations(
    job_id:       str,
    db:           AsyncSession = Depends(get_db),
    current_user: User         = Depends(get_current_user),
) -> dict:
    """
    Returns all obligations extracted from a contract.
    Grouped by party and type.
    """
    # Verify job belongs to tenant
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

    # Fetch all obligations
    ob_result = await db.execute(
        select(Obligation)
        .where(Obligation.job_id == job_id)
        .order_by(Obligation.severity, Obligation.obligation_type)
    )
    rows = ob_result.scalars().all()

    if not rows:
        return {
            "job_id":             job_id,
            "total_obligations":  0,
            "message":            "No obligations extracted yet or none found.",
            "by_party":           {},
            "by_type":            {},
            "critical":           [],
        }

    # Group by party
    by_party: dict = {}
    by_type:  dict = {}
    critical        = []

    for row in rows:
        ob_dict = {
            "id":                str(row.id),
            "clause_id":         row.clause_id,
            "obligation_text":   row.obligation_text,
            "obligation_type":   row.obligation_type,
            "obligated_party":   row.obligated_party,
            "due_date":          row.due_date,
            "trigger_condition": row.trigger_condition,
            "severity":          row.severity,
            "is_recurring":      row.is_recurring,
        }

        party   = row.obligated_party
        ob_type = row.obligation_type

        if party not in by_party:
            by_party[party] = []
        by_party[party].append(ob_dict)

        if ob_type not in by_type:
            by_type[ob_type] = []
        by_type[ob_type].append(ob_dict)

        if row.severity == "CRITICAL":
            critical.append(ob_dict)

    # Severity counts
    severity_counts: dict = {}
    for row in rows:
        s = row.severity
        severity_counts[s] = severity_counts.get(s, 0) + 1

    return {
        "job_id":            job_id,
        "total_obligations": len(rows),
        "severity_counts":   severity_counts,
        "party_counts":      {k: len(v) for k, v in by_party.items()},
        "type_counts":       {k: len(v) for k, v in by_type.items()},
        "critical":          critical,
        "by_party":          by_party,
        "by_type":           by_type,
    }
