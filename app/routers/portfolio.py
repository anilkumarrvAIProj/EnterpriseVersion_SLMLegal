"""
app/routers/portfolio.py
─────────────────────────
Portfolio intelligence endpoints.
All endpoints are synchronous DB queries — no model calls.

Endpoints:
  GET /portfolio/summary           overall portfolio stats
  GET /portfolio/risk-distribution risk score histogram
  GET /portfolio/clause-gaps       most commonly missing clauses
  GET /portfolio/benchmarks        per-contract risk comparison
  GET /portfolio/anomalies         outlier contracts
"""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, text
import asyncio
from concurrent.futures import ThreadPoolExecutor

from app.database import get_db
from app.routers.auth import get_current_user
from app.models.user import User

router = APIRouter(prefix="/portfolio", tags=["portfolio"])

# Thread pool for running sync DB queries from async endpoints
_executor = ThreadPoolExecutor(max_workers=4)


def _run_sync(fn, *args):
    """Run a synchronous function in a thread pool."""
    loop = asyncio.get_event_loop()
    return loop.run_in_executor(_executor, fn, *args)


@router.get("/summary")
async def portfolio_summary(
    current_user: User = Depends(get_current_user),
) -> dict:
    """Overall portfolio statistics across all completed contracts."""
    from app.worker.db import SyncSessionLocal
    from app.services.portfolio_service import get_portfolio_summary

    def _query():
        with SyncSessionLocal() as db:
            return get_portfolio_summary(db, current_user.tenant_id)

    return await _run_sync(_query)


@router.get("/risk-distribution")
async def risk_distribution(
    current_user: User = Depends(get_current_user),
) -> dict:
    """Risk score histogram across all contracts."""
    from app.worker.db import SyncSessionLocal
    from app.services.portfolio_service import get_risk_distribution

    def _query():
        with SyncSessionLocal() as db:
            return get_risk_distribution(db, current_user.tenant_id)

    return await _run_sync(_query)


@router.get("/clause-gaps")
async def clause_gaps(
    current_user: User = Depends(get_current_user),
) -> dict:
    """Most commonly missing clauses across the portfolio."""
    from app.worker.db import SyncSessionLocal
    from app.services.portfolio_service import get_clause_gaps

    def _query():
        with SyncSessionLocal() as db:
            return get_clause_gaps(db, current_user.tenant_id)

    return await _run_sync(_query)


@router.get("/benchmarks")
async def benchmarks(
    current_user: User = Depends(get_current_user),
) -> dict:
    """Per-contract risk comparison benchmarked against portfolio average."""
    from app.worker.db import SyncSessionLocal
    from app.services.portfolio_service import get_benchmarks

    def _query():
        with SyncSessionLocal() as db:
            return get_benchmarks(db, current_user.tenant_id)

    return await _run_sync(_query)


@router.get("/anomalies")
async def anomalies(
    current_user: User = Depends(get_current_user),
) -> dict:
    """Contracts with unusual risk profiles vs portfolio average."""
    from app.worker.db import SyncSessionLocal
    from app.services.portfolio_service import get_anomalies

    def _query():
        with SyncSessionLocal() as db:
            return get_anomalies(db, current_user.tenant_id)

    return await _run_sync(_query)
