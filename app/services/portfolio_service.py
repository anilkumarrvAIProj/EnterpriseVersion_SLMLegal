"""
app/services/portfolio_service.py
───────────────────────────────────
Layer 7: Portfolio Intelligence.

Pure analytics on existing data — no new DB tables, no model calls.
All queries run against jobs, clause_results, and obligations tables.

Functions:
  get_portfolio_summary()     — overall stats across all contracts
  get_risk_distribution()     — risk score histogram
  get_clause_gaps()           — most commonly missing clauses
  get_benchmarks()            — per-document risk comparison
  get_anomalies()             — outlier contracts vs portfolio average
"""
import logging
import statistics
from datetime import datetime, timezone

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def get_portfolio_summary(db: Session, tenant_id: str) -> dict:
    """Overall portfolio statistics across all completed contracts."""
    from app.models.job import Job, JobStatus
    from app.models.clause_result import ClauseResult
    from app.models.obligation import Obligation

    jobs = (
        db.query(Job)
        .filter(
            Job.tenant_id == tenant_id,
            Job.status == JobStatus.completed,
            Job.risk_score.isnot(None),
        )
        .order_by(Job.created_at.desc())
        .all()
    )

    if not jobs:
        return {
            "total_contracts":    0,
            "message":            "No completed contracts in portfolio yet.",
        }

    risk_scores     = [j.risk_score for j in jobs if j.risk_score is not None]
    clauses_found   = [j.clauses_found or 0 for j in jobs]
    obligations     = [j.obligations_count or 0 for j in jobs]

    avg_risk        = round(statistics.mean(risk_scores), 1) if risk_scores else 0
    median_risk     = round(statistics.median(risk_scores), 1) if risk_scores else 0
    stdev_risk      = round(statistics.stdev(risk_scores), 1) if len(risk_scores) > 1 else 0

    # Risk level distribution
    distribution = {"Low Risk": 0, "Medium Risk": 0, "High Risk": 0, "Critical Risk": 0}
    for score in risk_scores:
        if score >= 80:   distribution["Critical Risk"] += 1
        elif score >= 60: distribution["High Risk"]     += 1
        elif score >= 30: distribution["Medium Risk"]   += 1
        else:             distribution["Low Risk"]      += 1

    # Most recent contract
    latest = jobs[0]

    return {
        "total_contracts":      len(jobs),
        "avg_risk_score":       avg_risk,
        "median_risk_score":    median_risk,
        "risk_stdev":           stdev_risk,
        "min_risk_score":       round(min(risk_scores), 1) if risk_scores else 0,
        "max_risk_score":       round(max(risk_scores), 1) if risk_scores else 0,
        "risk_distribution":    distribution,
        "avg_clauses_found":    round(statistics.mean(clauses_found), 1) if clauses_found else 0,
        "total_obligations":    sum(obligations),
        "avg_obligations":      round(statistics.mean(obligations), 1) if obligations else 0,
        "latest_contract_date": latest.created_at.isoformat() if latest.created_at else None,
        "latest_risk_score":    latest.risk_score,
    }


def get_risk_distribution(db: Session, tenant_id: str) -> dict:
    """Risk score histogram — bucketed by 10-point ranges."""
    from app.models.job import Job, JobStatus

    jobs = (
        db.query(Job)
        .filter(
            Job.tenant_id == tenant_id,
            Job.status == JobStatus.completed,
            Job.risk_score.isnot(None),
        )
        .all()
    )

    if not jobs:
        return {"buckets": [], "total": 0}

    # 10-point buckets 0-100
    buckets = {f"{i}-{i+10}": 0 for i in range(0, 100, 10)}
    for job in jobs:
        score  = job.risk_score or 0
        bucket = min(int(score // 10) * 10, 90)
        key    = f"{bucket}-{bucket+10}"
        buckets[key] = buckets.get(key, 0) + 1

    # Build sorted list
    bucket_list = [
        {"range": k, "count": v, "pct": round(v / len(jobs) * 100, 1)}
        for k, v in buckets.items()
        if v > 0
    ]

    scores = [j.risk_score for j in jobs]
    return {
        "total":   len(jobs),
        "buckets": bucket_list,
        "avg":     round(statistics.mean(scores), 1),
        "median":  round(statistics.median(scores), 1),
    }


def get_clause_gaps(db: Session, tenant_id: str) -> dict:
    """
    Most commonly missing clauses across the portfolio.
    Shows which clauses your counterparties consistently omit.
    """
    from app.models.job import Job, JobStatus
    from app.models.clause_result import ClauseResult

    # Get all completed job IDs for this tenant
    job_rows = (
        db.query(Job.id)
        .filter(
            Job.tenant_id == tenant_id,
            Job.status == JobStatus.completed,
        )
        .all()
    )
    job_ids = [str(r.id) for r in job_rows]

    if not job_ids:
        return {"gaps": [], "total_contracts": 0}

    total_contracts = len(job_ids)

    # Fetch all clause results for these jobs
    all_results = (
        db.query(ClauseResult)
        .filter(ClauseResult.job_id.in_(job_ids))
        .all()
    )

    # Aggregate by clause_id in Python
    clause_stats: dict = {}
    for cr in all_results:
        cid = cr.clause_id
        if cid not in clause_stats:
            clause_stats[cid] = {
                "clause_id":   cid,
                "clause_name": cr.clause_name,
                "category":    cr.category,
                "risk_weight": cr.risk_weight,
                "total":       0,
                "missing":     0,
                "found":       0,
            }
        clause_stats[cid]["total"] += 1
        if cr.found:
            clause_stats[cid]["found"]   += 1
        else:
            clause_stats[cid]["missing"] += 1

    # Build gaps list — only clauses missing in at least one contract
    gaps = []
    for stat in clause_stats.values():
        if stat["missing"] > 0:
            gaps.append({
                "clause_id":       stat["clause_id"],
                "clause_name":     stat["clause_name"],
                "category":        stat["category"],
                "risk_weight":     stat["risk_weight"],
                "missing_in":      stat["missing"],
                "found_in":        stat["found"],
                "total_contracts": stat["total"],
                "missing_pct":     round(stat["missing"] / stat["total"] * 100, 1),
            })

    gaps.sort(key=lambda x: (x["missing_in"], x["risk_weight"]), reverse=True)

    return {
        "total_contracts": total_contracts,
        "gaps":            gaps[:20],
        "total_gap_types": len(gaps),
    }


def get_benchmarks(db: Session, tenant_id: str) -> dict:
    """
    Per-document risk comparison — benchmarks each contract
    against portfolio average.
    """
    from app.models.job import Job, JobStatus
    from app.models.document import Document

    jobs = (
        db.query(Job)
        .filter(
            Job.tenant_id == tenant_id,
            Job.status == JobStatus.completed,
            Job.risk_score.isnot(None),
        )
        .order_by(Job.risk_score.desc())
        .all()
    )

    if not jobs:
        return {"contracts": [], "total": 0}

    scores    = [j.risk_score for j in jobs if j.risk_score is not None]
    avg_score = statistics.mean(scores) if scores else 0

    contracts = []
    for job in jobs:
        score = job.risk_score or 0
        delta = round(score - avg_score, 1)

        # Risk level
        if score >= 80:   level = "Critical Risk"
        elif score >= 60: level = "High Risk"
        elif score >= 30: level = "Medium Risk"
        else:             level = "Low Risk"

        contracts.append({
            "job_id":          str(job.id),
            "document_id":     str(job.document_id),
            "risk_score":      score,
            "risk_level":      level,
            "vs_avg":          delta,
            "vs_avg_label":    f"+{delta}" if delta > 0 else str(delta),
            "clauses_found":   job.clauses_found,
            "clauses_missing": job.clauses_missing,
            "obligations":     job.obligations_count,
            "analysed_at":     job.completed_at.isoformat() if job.completed_at else None,
        })

    return {
        "total":          len(contracts),
        "avg_risk_score": round(avg_score, 1),
        "contracts":      contracts,
    }


def get_anomalies(db: Session, tenant_id: str) -> dict:
    """
    Identifies contracts that are statistical outliers vs portfolio average.
    Flags contracts with risk score > 1.5 standard deviations from mean.
    """
    from app.models.job import Job, JobStatus

    jobs = (
        db.query(Job)
        .filter(
            Job.tenant_id == tenant_id,
            Job.status == JobStatus.completed,
            Job.risk_score.isnot(None),
        )
        .all()
    )

    if len(jobs) < 3:
        return {
            "anomalies":  [],
            "message":    "Need at least 3 contracts to detect anomalies.",
            "total":      len(jobs),
        }

    scores    = [j.risk_score for j in jobs]
    avg       = statistics.mean(scores)
    stdev     = statistics.stdev(scores)
    threshold = 1.5  # standard deviations

    anomalies = []
    for job in jobs:
        score    = job.risk_score or 0
        z_score  = (score - avg) / stdev if stdev > 0 else 0

        if abs(z_score) >= threshold:
            direction = "HIGH" if z_score > 0 else "LOW"
            anomalies.append({
                "job_id":      str(job.id),
                "document_id": str(job.document_id),
                "risk_score":  score,
                "z_score":     round(z_score, 2),
                "direction":   direction,
                "deviation":   f"{abs(z_score):.1f} std devs {'above' if z_score > 0 else 'below'} average",
                "analysed_at": job.completed_at.isoformat() if job.completed_at else None,
            })

    anomalies.sort(key=lambda x: abs(x["z_score"]), reverse=True)

    return {
        "total_contracts": len(jobs),
        "portfolio_avg":   round(avg, 1),
        "portfolio_stdev": round(stdev, 1),
        "threshold":       f"±{threshold} std devs",
        "anomalies_found": len(anomalies),
        "anomalies":       anomalies,
    }
