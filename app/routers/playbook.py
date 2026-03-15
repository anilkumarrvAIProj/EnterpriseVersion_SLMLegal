"""
app/routers/playbook.py
────────────────────────
Playbook management — read, update, training, AI suggestions.

Changes vs Stage 12:
  M4  — RBAC enforced per endpoint:
         GET  (read)   → any authenticated user
         PATCH (write) → domain_admin or super_admin only
         POST examples → analyst or above
         POST suggest  → domain_admin or super_admin
         POST validate → team_lead or above
  H8  — audit_from_user() called on every write operation.
"""
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models.user import User, UserRole
from app.services.audit_service import audit_from_user, Actions
from app.services.auth_service import get_current_user, require_role

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/playbook", tags=["playbook"])

DOMAINS_DIR = Path("domains")
HISTORY_DIR = Path("domains/.history")

# Role sets
_READERS      = (UserRole.viewer, UserRole.analyst, UserRole.team_lead,
                 UserRole.domain_admin, UserRole.model_admin, UserRole.super_admin)
_WRITERS      = (UserRole.domain_admin, UserRole.model_admin, UserRole.super_admin)
_TRAINERS     = (UserRole.analyst, UserRole.team_lead,
                 UserRole.domain_admin, UserRole.model_admin, UserRole.super_admin)
_VALIDATORS   = (UserRole.team_lead, UserRole.domain_admin,
                 UserRole.model_admin, UserRole.super_admin)


# ── File helpers ──────────────────────────────────────────────
def _playbook_path(domain: str) -> Path:
    # Sanitise domain to prevent path traversal
    safe = "".join(c for c in domain if c.isalnum() or c in "-_")
    return DOMAINS_DIR / safe / "playbook.json"


def _load_playbook(domain: str) -> dict:
    p = _playbook_path(domain)
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"Playbook not found for domain '{domain}'")
    return json.loads(p.read_text())


def _save_playbook(domain: str, playbook: dict, changed_by: str, note: str = "") -> None:
    p = _playbook_path(domain)
    playbook["last_updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    p.write_text(json.dumps(playbook, indent=2))
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    history_file = HISTORY_DIR / f"{domain}.jsonl"
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "changed_by": changed_by,
        "note": note,
        "snapshot": playbook,
    }
    with history_file.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def _examples_path(domain: str) -> Path:
    safe = "".join(c for c in domain if c.isalnum() or c in "-_")
    p = DOMAINS_DIR / safe / "training_examples.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


# ── Schemas ───────────────────────────────────────────────────
class ClausePositionUpdate(BaseModel):
    preferred_position:    str | None = None
    acceptable_floor:      str | None = None
    red_lines:             list[str] | None = None
    keywords_favourable:   list[str] | None = None
    keywords_unfavourable: list[str] | None = None
    note:                  str = ""


class TrainingLabel(BaseModel):
    clause_id: str
    label:     str
    notes:     str = ""


class TrainingExampleIn(BaseModel):
    filename:        str
    counterparty:    str = ""
    outcome_overall: str = ""
    labels:          list[TrainingLabel]


# ── Endpoints ─────────────────────────────────────────────────

@router.get("/{domain}")
async def get_playbook(
    domain:       str,
    request:      Request,
    db:           AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(*_READERS)),
) -> dict:
    """Read-only. Any authenticated user."""
    playbook = _load_playbook(domain)
    await audit_from_user(db, request, current_user,
                          action=Actions.PLAYBOOK_READ,
                          resource_type="playbook", resource_id=domain)
    await db.commit()
    return playbook


@router.patch("/{domain}/{clause_id}")
async def update_clause_position(
    domain:       str,
    clause_id:    str,
    body:         ClausePositionUpdate,
    request:      Request,
    db:           AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(*_WRITERS)),   # M4
) -> dict:
    """Update one clause position. Requires domain_admin or super_admin."""
    playbook = _load_playbook(domain)
    clauses  = playbook.get("clauses", {})

    if clause_id not in clauses:
        raise HTTPException(status_code=404, detail=f"Clause '{clause_id}' not in playbook")

    clause = clauses[clause_id]
    changed_fields = []

    if body.preferred_position is not None:
        clause["preferred_position"] = body.preferred_position
        changed_fields.append("preferred_position")
    if body.acceptable_floor is not None:
        clause["acceptable_floor"] = body.acceptable_floor
        changed_fields.append("acceptable_floor")
    if body.red_lines is not None:
        clause["red_lines"] = body.red_lines
        changed_fields.append("red_lines")
    if body.keywords_favourable is not None:
        clause["keywords_favourable"] = body.keywords_favourable
        changed_fields.append("keywords_favourable")
    if body.keywords_unfavourable is not None:
        clause["keywords_unfavourable"] = body.keywords_unfavourable
        changed_fields.append("keywords_unfavourable")

    if not changed_fields:
        raise HTTPException(status_code=400, detail="No fields to update")

    playbook["clauses"][clause_id] = clause
    _save_playbook(domain, playbook,
                   changed_by=current_user.email,
                   note=body.note or f"Updated {', '.join(changed_fields)} for {clause_id}")

    # H8: audit
    await audit_from_user(db, request, current_user,
                          action=Actions.PLAYBOOK_UPDATE,
                          resource_type="playbook_clause",
                          resource_id=f"{domain}/{clause_id}",
                          detail={"changed_fields": changed_fields, "note": body.note})
    await db.commit()

    logger.info("Playbook clause updated", domain=domain, clause=clause_id,
                fields=changed_fields, user=current_user.email)
    return {
        "domain":    domain,
        "clause_id": clause_id,
        "updated":   changed_fields,
        "clause":    playbook["clauses"][clause_id],
    }


@router.get("/{domain}/history")
async def get_playbook_history(
    domain:       str,
    limit:        int = 20,
    current_user: User = Depends(require_role(*_READERS)),
) -> dict:
    """Version history. Any authenticated user."""
    history_file = HISTORY_DIR / f"{domain}.jsonl"
    if not history_file.exists():
        return {"domain": domain, "entries": []}
    lines = history_file.read_text().strip().split("\n")
    entries = []
    for line in reversed(lines[-limit:]):
        try:
            e = json.loads(line)
            entries.append({"ts": e["ts"], "changed_by": e["changed_by"], "note": e["note"]})
        except Exception:
            continue
    return {"domain": domain, "total": len(lines), "entries": entries}


@router.post("/{domain}/examples")
async def add_training_example(
    domain:       str,
    body:         TrainingExampleIn,
    request:      Request,
    db:           AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(*_TRAINERS)),   # M4
) -> dict:
    """Save labelled training contract. Requires analyst role or above."""
    example = {
        "id":             str(uuid.uuid4()),
        "ts":             datetime.now(timezone.utc).isoformat(),
        "added_by":       current_user.email,
        "domain":         domain,
        "filename":       body.filename,
        "counterparty":   body.counterparty,
        "outcome_overall":body.outcome_overall,
        "labels":         [l.model_dump() for l in body.labels],
    }
    p = _examples_path(domain)
    with p.open("a") as f:
        f.write(json.dumps(example) + "\n")

    await audit_from_user(db, request, current_user,
                          action=Actions.TRAINING_SAVE,
                          resource_type="training_example",
                          resource_id=example["id"],
                          detail={"domain": domain, "labels": len(body.labels)})
    await db.commit()

    logger.info("Training example saved", domain=domain, labels=len(body.labels),
                user=current_user.email)
    return {"id": example["id"], "labels_saved": len(body.labels)}


@router.get("/{domain}/examples")
async def list_training_examples(
    domain:       str,
    limit:        int = 50,
    current_user: User = Depends(require_role(*_READERS)),
) -> dict:
    p = _examples_path(domain)
    if not p.exists():
        return {"domain": domain, "total": 0, "examples": []}
    lines = p.read_text().strip().split("\n")
    examples = []
    for line in reversed(lines[-limit:]):
        try:
            e = json.loads(line)
            examples.append({
                "id": e["id"], "ts": e["ts"], "filename": e["filename"],
                "counterparty": e["counterparty"],
                "label_count": len(e.get("labels", [])),
                "added_by": e["added_by"],
            })
        except Exception:
            continue
    return {"domain": domain, "total": len(lines), "examples": examples}


@router.post("/{domain}/suggest")
async def suggest_playbook_updates(
    domain:       str,
    request:      Request,
    db:           AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(*_WRITERS)),    # M4
) -> dict:
    """AI suggest playbook updates. Requires domain_admin or above."""
    p = _examples_path(domain)
    if not p.exists() or not p.read_text().strip():
        raise HTTPException(status_code=400, detail="No training examples found.")

    lines    = p.read_text().strip().split("\n")
    examples = [json.loads(l) for l in lines if l.strip()]

    by_clause: dict[str, dict] = {}
    for ex in examples:
        for label in ex.get("labels", []):
            cid = label["clause_id"]
            lbl = label["label"]
            if cid not in by_clause:
                by_clause[cid] = {"FAVOURABLE": [], "ACCEPTABLE": [], "UNFAVOURABLE": []}
            by_clause[cid].setdefault(lbl, []).append(
                {"file": ex["filename"], "notes": label.get("notes", "")})

    playbook = _load_playbook(domain)
    clauses  = playbook.get("clauses", {})
    suggestions = []

    for clause_id, counts in by_clause.items():
        if clause_id not in clauses:
            continue
        total = sum(len(v) for v in counts.values())
        if total < 3:
            continue
        fav   = len(counts.get("FAVOURABLE", []))
        acc   = len(counts.get("ACCEPTABLE", []))
        unfav = len(counts.get("UNFAVOURABLE", []))
        current = clauses[clause_id]

        suggestion_text = None
        if fav / total > 0.6:
            suggestion_text = (
                f"Based on {fav}/{total} examples labelled FAVOURABLE, "
                f"your current position may be more conservative than actual outcomes."
            )
        elif unfav / total > 0.5:
            suggestion_text = (
                f"Based on {unfav}/{total} examples labelled UNFAVOURABLE, "
                f"consider tightening this position."
            )

        llm_suggestion = None
        try:
            import httpx
            fav_notes   = [e["notes"] for e in counts.get("FAVOURABLE", []) if e["notes"]]
            unfav_notes = [e["notes"] for e in counts.get("UNFAVOURABLE", []) if e["notes"]]
            prompt = (
                f"You are a legal playbook advisor. Clause: {clause_id.replace('_',' ')}. "
                f"Current position: {current.get('preferred_position','')}. "
                f"Red lines: {current.get('red_lines',[])}. "
                f"From {total} contracts: {fav} favourable, {acc} acceptable, {unfav} unfavourable. "
                + (f"Favourable notes: {'; '.join(fav_notes[:3])}. " if fav_notes else "")
                + (f"Unfavourable notes: {'; '.join(unfav_notes[:3])}. " if unfav_notes else "")
                + "Suggest a concise updated preferred_position (1-2 sentences). Reply with ONLY the text."
            )
            resp = httpx.post(
                f"{settings.ollama_host}/api/chat",
                json={"model": settings.ollama_default_model,
                      "messages": [{"role": "user", "content": prompt}],
                      "stream": False,
                      "options": {"temperature": 0.2, "num_predict": 120}},
                timeout=30,
            )
            if resp.status_code == 200:
                llm_suggestion = resp.json()["message"]["content"].strip()
        except Exception as e:
            logger.warning("LLM suggestion failed", clause=clause_id, error=str(e))

        suggestions.append({
            "clause_id":        clause_id,
            "examples_total":   total,
            "label_counts":     {"favourable": fav, "acceptable": acc, "unfavourable": unfav},
            "current_position": current.get("preferred_position"),
            "heuristic_note":   suggestion_text,
            "llm_suggestion":   llm_suggestion,
            "apply_endpoint":   f"PATCH /playbook/{domain}/{clause_id}",
        })

    await audit_from_user(db, request, current_user,
                          action=Actions.SUGGEST_RUN,
                          resource_type="playbook", resource_id=domain,
                          detail={"suggestions_count": len(suggestions)})
    await db.commit()

    return {
        "domain": domain,
        "examples_analysed": len(examples),
        "clauses_assessed":  len(by_clause),
        "suggestions":       suggestions,
        "note": "Review each suggestion and PATCH /playbook/{domain}/{clause_id} to apply.",
    }


@router.post("/{domain}/validate")
async def validate_playbook(
    domain:       str,
    limit:        int = 20,
    db:           AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role(*_VALIDATORS)),   # M4
) -> dict:
    """Validate playbook accuracy. Requires team_lead or above."""
    from app.models.job import Job, JobStatus
    from app.models.clause_result import ClauseResult

    p = _examples_path(domain)
    if not p.exists():
        return {"domain": domain, "message": "No training examples to validate against."}

    lines    = p.read_text().strip().split("\n")
    examples = [json.loads(l) for l in lines if l.strip()]
    label_map: dict[str, str] = {}
    for ex in examples:
        for label in ex.get("labels", []):
            label_map[label["clause_id"]] = label["label"]

    result = await db.execute(
        select(Job).where(
            Job.tenant_id == current_user.tenant_id,
            Job.domain    == domain,
            Job.status    == JobStatus.completed,
        ).order_by(Job.completed_at.desc()).limit(limit)
    )
    jobs = result.scalars().all()
    if not jobs:
        return {"domain": domain, "message": "No completed jobs found to validate against."}

    matched, mismatched, mismatch_detail = 0, 0, []
    verdict_map = {"FAVOURABLE": "FAVOURABLE", "ACCEPTABLE": "ACCEPTABLE",
                   "NON_STANDARD": "UNFAVOURABLE", "UNFAVOURABLE": "UNFAVOURABLE", "MISSING": "UNFAVOURABLE"}

    for job in jobs:
        cr_result = await db.execute(
            select(ClauseResult).where(ClauseResult.job_id == str(job.id))
        )
        for clause in cr_result.scalars().all():
            if clause.clause_id not in label_map:
                continue
            expected = label_map[clause.clause_id]
            actual   = verdict_map.get(clause.playbook_verdict or "", "UNKNOWN")
            if actual == expected:
                matched += 1
            else:
                mismatched += 1
                if len(mismatch_detail) < 10:
                    mismatch_detail.append({
                        "job_id": str(job.id), "clause_id": clause.clause_id,
                        "expected": expected, "actual": clause.playbook_verdict,
                    })

    total    = matched + mismatched
    accuracy = round(matched / total * 100, 1) if total else 0
    return {
        "domain": domain, "jobs_validated": len(jobs),
        "verdicts_checked": total, "matched": matched, "mismatched": mismatched,
        "accuracy_pct": accuracy, "mismatches": mismatch_detail,
        "verdict": "Good" if accuracy >= 75 else "Needs refinement",
    }
