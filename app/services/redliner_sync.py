"""
app/services/redliner_sync.py
──────────────────────────────
Layer 5: Automated Redlining (synchronous).

For every clause with playbook_verdict UNFAVOURABLE, MISSING, or NON_STANDARD:
1. Generates a concrete redline_instruction (brief, e.g. "Delete X replace with Y")
2. Generates full suggested_text — the replacement clause in plain legal English
3. Marks redline_status = SUGGESTED

For ACCEPTABLE and FAVOURABLE clauses:
- redline_status = SKIPPED
- No suggested text generated (saves time)

Two redline strategies:
  MISSING clause    → generate from scratch using playbook preferred position
  UNFAVOURABLE/NON_STANDARD → rewrite existing text to conform to playbook

Fallback: if model call fails, uses playbook preferred_position text directly
as the suggested text with a generic instruction.
"""
import json
import logging
import re
from pathlib import Path

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings
from app.services.clause_detector import ClauseDetectionResult
from app.services.playbook_comparator_sync import load_playbook

logger = logging.getLogger(__name__)

_RETRY_EXCEPTIONS = (
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
)

# Redline statuses
STATUS_SUGGESTED = "SUGGESTED"
STATUS_SKIPPED   = "SKIPPED"
STATUS_FAILED    = "FAILED"

_REDLINE_SYSTEM = """You are a senior legal drafter producing contract redlines.
Write precise, professional legal English suitable for a commercial contract.
Be concise — one clause, one purpose. No preamble, no explanation.
Output only the clause text itself."""

_INSTRUCTION_SYSTEM = """You are a senior legal negotiator.
Write a brief redline instruction (maximum 20 words) describing what change to make.
Format: action verb + specific change. Examples:
- "Delete '3 months' and replace with '12 months fees paid'"
- "Insert new governing law clause after definitions section"
- "Add mutual indemnification obligations limited to gross negligence"
Output only the instruction, no explanation."""


def generate_redlines(
    clauses:      list[ClauseDetectionResult],
    comparisons:  list[dict],
    extractions:  dict,
    domain:       str,
    model:        str,
    job_id:       str | None = None,
    progress_callback=None,
) -> tuple[list[dict], str]:
    """
    Generates redlines for all clauses needing changes.

    Args:
        clauses:     L1 detection results
        comparisons: L4 playbook comparison results
        extractions: L2 extraction results
        domain:      Domain name
        model:       Ollama model
        job_id:      For logging
        progress_callback: sync callable(pct, layer)

    Returns:
        (redlines_list, redline_summary)
        redlines_list: list of dicts with clause_id, suggested_text,
                       redline_instruction, redline_status
    """
    playbook         = load_playbook(domain)
    playbook_clauses = playbook.get("clauses", {})
    comparisons_by_id = {c["clause_id"]: c for c in comparisons}

    redlines = []
    # Only process clauses that need redlines
    needs_redline = [
        c for c in clauses
        if comparisons_by_id.get(c.clause_id, {}).get("playbook_verdict")
           in ("UNFAVOURABLE", "MISSING", "NON_STANDARD")
    ]
    skip_clauses = [
        c for c in clauses
        if comparisons_by_id.get(c.clause_id, {}).get("playbook_verdict")
           not in ("UNFAVOURABLE", "MISSING", "NON_STANDARD")
    ]

    logger.info(
        f"[{job_id}] L5: generating redlines for "
        f"{len(needs_redline)} clauses, skipping {len(skip_clauses)}"
    )

    total = len(clauses)
    processed = 0

    # Generate redlines for clauses that need them
    for clause in needs_redline:
        pct = 94 + int((processed / max(len(needs_redline), 1)) * 4)
        if progress_callback:
            progress_callback(pct, f"L5_{clause.clause_id}")

        comp       = comparisons_by_id.get(clause.clause_id, {})
        verdict    = comp.get("playbook_verdict", "MISSING")
        pb_config  = playbook_clauses.get(clause.clause_id, {})
        extraction = extractions.get(clause.clause_id, {})
        extracted  = extraction.get("extracted_text")

        redline = _generate_single_redline(
            clause=clause,
            verdict=verdict,
            pb_config=pb_config,
            extracted_text=extracted,
            deviation_summary=comp.get("deviation_summary", ""),
            model=model,
            job_id=job_id,
        )
        redlines.append(redline)
        logger.info(
            f"[{job_id}] L5 {clause.clause_id}: "
            f"status={redline['redline_status']}"
        )
        processed += 1

    # Mark skipped clauses
    for clause in skip_clauses:
        redlines.append({
            "clause_id":          clause.clause_id,
            "suggested_text":     None,
            "redline_instruction": None,
            "redline_status":     STATUS_SKIPPED,
        })

    redline_summary = _build_redline_summary(clauses, redlines, comparisons_by_id)

    suggested_count = sum(1 for r in redlines if r["redline_status"] == STATUS_SUGGESTED)
    logger.info(f"[{job_id}] L5 complete: {suggested_count} redlines generated")

    return redlines, redline_summary


def _generate_single_redline(
    clause:            ClauseDetectionResult,
    verdict:           str,
    pb_config:         dict,
    extracted_text:    str | None,
    deviation_summary: str,
    model:             str,
    job_id:            str | None,
) -> dict:
    """Generate redline instruction + suggested text for one clause."""

    preferred = pb_config.get("preferred_position", "")
    clause_name = clause.clause_name

    # Strategy A: MISSING clause — generate from scratch
    if verdict == "MISSING" or not extracted_text:
        return _redline_missing(
            clause_id=clause.clause_id,
            clause_name=clause_name,
            preferred_position=preferred,
            model=model,
            job_id=job_id,
        )

    # Strategy B: UNFAVOURABLE or NON_STANDARD — rewrite existing text
    return _redline_existing(
        clause_id=clause.clause_id,
        clause_name=clause_name,
        extracted_text=extracted_text,
        preferred_position=preferred,
        deviation_summary=deviation_summary,
        model=model,
        job_id=job_id,
    )


def _redline_missing(
    clause_id:          str,
    clause_name:        str,
    preferred_position: str,
    model:              str,
    job_id:             str | None,
) -> dict:
    """Generate a new clause from scratch."""
    prompt = (
        f"Draft a {clause_name} clause for a commercial B2B services contract.\n"
        f"The clause must achieve: {preferred_position}\n"
        f"Write a complete, self-contained clause of 2-4 sentences."
    )

    try:
        suggested = _call_model(prompt, model, max_tokens=200)
        instruction = _generate_instruction(
            f"Insert new {clause_name} clause", clause_name, model
        )
        return {
            "clause_id":           clause_id,
            "suggested_text":      suggested,
            "redline_instruction": instruction,
            "redline_status":      STATUS_SUGGESTED,
        }
    except Exception as exc:
        logger.warning(f"[{job_id}] Redline generation failed for {clause_id}: {exc}")
        # Fallback — use preferred position text directly
        if preferred_position:
            return {
                "clause_id":           clause_id,
                "suggested_text":      preferred_position,
                "redline_instruction": f"Insert new {clause_name} clause per standard playbook.",
                "redline_status":      STATUS_SUGGESTED,
            }
        return {
            "clause_id":           clause_id,
            "suggested_text":      None,
            "redline_instruction": None,
            "redline_status":      STATUS_FAILED,
        }


def _redline_existing(
    clause_id:          str,
    clause_name:        str,
    extracted_text:     str,
    preferred_position: str,
    deviation_summary:  str,
    model:              str,
    job_id:             str | None,
) -> dict:
    """Rewrite an existing unfavourable clause to conform to playbook."""
    prompt = (
        f"Rewrite this {clause_name} clause to conform to our standard position.\n\n"
        f"CURRENT TEXT:\n{extracted_text[:500]}\n\n"
        f"REQUIRED STANDARD:\n{preferred_position}\n\n"
        f"ISSUE TO FIX:\n{deviation_summary}\n\n"
        f"Write the improved clause text only. Keep the same general structure "
        f"but fix the identified issue."
    )

    try:
        suggested = _call_model(prompt, model, max_tokens=200)

        # Generate brief instruction
        instr_prompt = (
            f"Write a 15-word redline instruction for this change:\n"
            f"Original: {extracted_text[:100]}\n"
            f"Issue: {deviation_summary}"
        )
        instruction = _generate_instruction(instr_prompt, clause_name, model)

        return {
            "clause_id":           clause_id,
            "suggested_text":      suggested,
            "redline_instruction": instruction,
            "redline_status":      STATUS_SUGGESTED,
        }
    except Exception as exc:
        logger.warning(f"[{job_id}] Redline rewrite failed for {clause_id}: {exc}")
        if preferred_position:
            return {
                "clause_id":           clause_id,
                "suggested_text":      preferred_position,
                "redline_instruction": f"Revise {clause_name} to meet standard playbook position.",
                "redline_status":      STATUS_SUGGESTED,
            }
        return {
            "clause_id":           clause_id,
            "suggested_text":      None,
            "redline_instruction": None,
            "redline_status":      STATUS_FAILED,
        }


@retry(
    retry=retry_if_exception_type(_RETRY_EXCEPTIONS),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
def _call_model(prompt: str, model: str, max_tokens: int = 200) -> str:
    """Synchronous Ollama call for redline generation."""
    payload = {
        "model":    model,
        "messages": [
            {"role": "system", "content": _REDLINE_SYSTEM},
            {"role": "user",   "content": prompt},
        ],
        "stream":  False,
        "options": {"temperature": 0.15, "num_predict": max_tokens},
    }
    with httpx.Client(timeout=settings.ollama_timeout_seconds) as client:
        resp = client.post(
            f"{settings.ollama_host}/api/chat",
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()["message"]["content"].strip()


def _generate_instruction(prompt: str, clause_name: str, model: str) -> str:
    """Generate a brief redline instruction."""
    try:
        payload = {
            "model":    model,
            "messages": [
                {"role": "system", "content": _INSTRUCTION_SYSTEM},
                {"role": "user",   "content": prompt},
            ],
            "stream":  False,
            "options": {"temperature": 0.05, "num_predict": 40},
        }
        with httpx.Client(timeout=30) as client:
            resp = client.post(
                f"{settings.ollama_host}/api/chat",
                json=payload,
            )
            resp.raise_for_status()
            return resp.json()["message"]["content"].strip()[:200]
    except Exception:
        return f"Revise {clause_name} per standard playbook position."


def _build_redline_summary(
    clauses:          list[ClauseDetectionResult],
    redlines:         list[dict],
    comparisons_by_id: dict,
) -> str:
    """Builds a redline summary listing all suggested changes."""
    clauses_by_id = {c.clause_id: c for c in clauses}
    suggested = [r for r in redlines if r["redline_status"] == STATUS_SUGGESTED]

    # Sort by negotiation priority
    def priority_key(r):
        comp = comparisons_by_id.get(r["clause_id"], {})
        return comp.get("negotiation_priority", 3)

    suggested_sorted = sorted(suggested, key=priority_key)

    lines = [
        f"REDLINE SUMMARY — {len(suggested)} changes suggested",
        "=" * 50,
    ]

    for r in suggested_sorted:
        clause    = clauses_by_id.get(r["clause_id"])
        comp      = comparisons_by_id.get(r["clause_id"], {})
        name      = clause.clause_name if clause else r["clause_id"]
        priority  = comp.get("negotiation_priority", 3)
        verdict   = comp.get("playbook_verdict", "")
        instr     = r.get("redline_instruction") or "Review required"

        lines.append(
            f"[P{priority}] {name} ({verdict}): {instr[:80]}"
        )

    return "\n".join(lines)
