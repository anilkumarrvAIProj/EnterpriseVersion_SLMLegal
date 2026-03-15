"""
app/routers/negotiation.py
───────────────────────────
GET /jobs/{job_id}/negotiation — returns full negotiation strategy.
"""
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.job import Job
from app.routers.auth import get_current_user
from app.models.user import User

router = APIRouter(prefix="/jobs", tags=["negotiation"])


@router.get("/{job_id}/negotiation")
async def get_negotiation_strategy(
    job_id:       str,
    db:           AsyncSession = Depends(get_db),
    current_user: User         = Depends(get_current_user),
) -> dict:
    """Returns the full negotiation strategy for a contract."""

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

    if not job.negotiation_strategy:
        return {
            "job_id":  job_id,
            "message": "Negotiation strategy not yet generated.",
        }

    try:
        strategy = json.loads(job.negotiation_strategy)
    except (json.JSONDecodeError, TypeError):
        raise HTTPException(
            status_code=500,
            detail="Negotiation strategy data is malformed."
        )

    return {
        "job_id":            job_id,
        "risk_score":        job.risk_score,
        "overall_stance":    strategy.get("overall_stance"),
        "stance_rationale":  strategy.get("stance_rationale"),
        "stance_guidance":   strategy.get("stance_guidance"),
        "opening_statement": strategy.get("opening_statement"),
        "sequence_rationale":strategy.get("sequence_rationale"),
        "total_positions":   len(strategy.get("positions", [])),
        "p1_count":          sum(
            1 for p in strategy.get("positions", []) if p.get("priority") == 1
        ),
        "p2_count":          sum(
            1 for p in strategy.get("positions", []) if p.get("priority") == 2
        ),
        "positions":         strategy.get("positions", []),
    }
