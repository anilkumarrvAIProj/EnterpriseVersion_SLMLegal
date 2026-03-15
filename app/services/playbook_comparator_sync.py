"""
app/services/playbook_comparator_sync.py
──────────────────────────────────────────
Layer 4: Playbook Comparison (synchronous).

For each clause:
1. Loads the organisation playbook from domains/legal/playbook.json
2. Compares extracted text (or absence) against preferred position
3. Assigns verdict: FAVOURABLE / ACCEPTABLE / UNFAVOURABLE / MISSING / NON_STANDARD
4. Generates one-sentence deviation summary
5. Assigns negotiation priority: 1=must fix, 2=should fix, 3=nice to fix

For clauses with extracted text: uses model to compare against playbook position.
For missing required clauses: MISSING + priority 1 automatically.
For missing optional clauses: ACCEPTABLE + priority 3 automatically.
For clauses not in playbook: ACCEPTABLE + priority 3 (no standard position defined).

Verdicts:
  FAVOURABLE    Better than our standard position
  ACCEPTABLE    Within normal tolerance — no action needed
  UNFAVOURABLE  Worse than standard — push back in negotiation
  MISSING       Clause absent — must be added
  NON_STANDARD  Unusual language — legal review needed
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

logger = logging.getLogger(__name__)

_RETRY_EXCEPTIONS = (
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
)

_VERDICTS = {"FAVOURABLE", "ACCEPTABLE", "UNFAVOURABLE", "NON_STANDARD"}

_COMPARISON_SYSTEM = """You are a senior legal negotiator reviewing contract clauses against your organisation's standard playbook positions.

Compare the CONTRACT CLAUSE TEXT against the PLAYBOOK POSITION and respond in exactly this format:
VERDICT: [FAVOURABLE or ACCEPTABLE or UNFAVOURABLE or NON_STANDARD]
DEVIATION: [one sentence explaining what differs, or 'Clause matches playbook position' if acceptable]

Verdict guide:
FAVOURABLE   = Better than our standard position (e.g. longer liability cap, shorter notice period)
ACCEPTABLE   = Within normal tolerance, no significant deviation
UNFAVOURABLE = Worse than our standard position, should be pushed back in negotiation
NON_STANDARD = Unusual or ambiguous language that does not clearly fit our playbook"""


def load_playbook(domain: str = "legal") -> dict:
    """Load playbook.json for the given domain."""
    playbook_path = Path(settings.domains_dir) / domain / "playbook.json"
    if not playbook_path.exists():
        logger.warning(f"Playbook not found at {playbook_path} — skipping L4")
        return {}
    with open(playbook_path, "r", encoding="utf-8") as f:
        return json.load(f)


def compare_clauses(
    clauses:     list[ClauseDetectionResult],
    extractions: dict,
    domain:      str,
    model:       str,
    job_id:      str | None = None,
    progress_callback=None,
) -> tuple[list[dict], str]:
    """
    Runs playbook comparison for all 41 clauses.

    Returns:
        (comparisons_list, negotiation_summary)
        comparisons_list: list of dicts with clause_id, playbook_verdict,
                          deviation_summary, negotiation_priority
    """
    playbook = load_playbook(domain)
    if not playbook:
        # No playbook — return ACCEPTABLE for everything
        return _default_comparisons(clauses), "No playbook configured for this domain."

    playbook_clauses = playbook.get("clauses", {})
    priority_rules   = playbook.get("priority_rules", {})
    comparisons      = []
    total            = len(clauses)

    for i, clause in enumerate(clauses):
        pct = 92 + int((i / total) * 6)   # 92-98%
        if progress_callback:
            progress_callback(pct, f"L4_{clause.clause_id}")

        pb_config    = playbook_clauses.get(clause.clause_id)
        extraction   = extractions.get(clause.clause_id, {})
        extracted    = extraction.get("extracted_text")

        comparison = _compare_single(
            clause=clause,
            pb_config=pb_config,
            extracted_text=extracted,
            model=model,
            priority_rules=priority_rules,
            job_id=job_id,
        )
        comparisons.append(comparison)
        logger.info(
            f"[{job_id}] {clause.clause_id}: "
            f"verdict={comparison['playbook_verdict']} "
            f"priority={comparison['negotiation_priority']}"
        )

    if progress_callback:
        progress_callback(98, "L4_negotiation_summary")

    negotiation_summary = _build_negotiation_summary(clauses, comparisons)

    return comparisons, negotiation_summary


def _compare_single(
    clause:         ClauseDetectionResult,
    pb_config:      dict | None,
    extracted_text: str | None,
    model:          str,
    priority_rules: dict,
    job_id:         str | None,
) -> dict:
    """Compare a single clause against the playbook."""

    # Clause not in playbook — no standard position
    if not pb_config:
        return {
            "clause_id":           clause.clause_id,
            "playbook_verdict":    "ACCEPTABLE",
            "deviation_summary":   "No playbook position defined for this clause.",
            "negotiation_priority": 3,
        }

    # Missing clause
    if not clause.found:
        required = pb_config.get("required", clause.required)
        verdict  = pb_config.get("verdict_if_missing", "MISSING" if required else "ACCEPTABLE")
        priority = priority_rules.get("MISSING_required", 1) if required else \
                   priority_rules.get("MISSING_optional", 3)

        if verdict == "MISSING":
            deviation = (
                f"Clause is absent. Playbook requires: "
                f"{pb_config.get('preferred_position', 'standard clause')[:150]}"
            )
        else:
            deviation = f"{clause.clause_name} not present — optional per playbook."

        return {
            "clause_id":            clause.clause_id,
            "playbook_verdict":     verdict,
            "deviation_summary":    deviation,
            "negotiation_priority": priority,
        }

    # Found but no extracted text — can only do keyword check
    if not extracted_text:
        return {
            "clause_id":            clause.clause_id,
            "playbook_verdict":     "NON_STANDARD",
            "deviation_summary":    "Clause present but text could not be extracted for comparison. Manual review required.",
            "negotiation_priority": priority_rules.get("NON_STANDARD", 2),
        }

    # Found with extracted text — first try keyword matching (fast, no LLM call)
    keyword_result = _keyword_verdict(extracted_text, pb_config)
    if keyword_result:
        verdict, deviation = keyword_result
        priority = _priority_for_verdict(verdict, clause.risk_weight, priority_rules)
        return {
            "clause_id":            clause.clause_id,
            "playbook_verdict":     verdict,
            "deviation_summary":    deviation,
            "negotiation_priority": priority,
        }

    # No keyword signal — use model for nuanced comparison
    try:
        verdict, deviation = _model_compare(
            clause_name=clause.clause_name,
            extracted_text=extracted_text,
            pb_config=pb_config,
            model=model,
        )
    except Exception as exc:
        logger.warning(f"[{job_id}] Playbook model compare failed for {clause.clause_id}: {exc}")
        verdict   = "ACCEPTABLE"
        deviation = "Automated comparison unavailable. Manual review recommended."

    priority = _priority_for_verdict(verdict, clause.risk_weight, priority_rules)

    return {
        "clause_id":            clause.clause_id,
        "playbook_verdict":     verdict,
        "deviation_summary":    deviation,
        "negotiation_priority": priority,
    }


def _keyword_verdict(extracted: str, pb_config: dict) -> tuple[str, str] | None:
    """
    Fast keyword-based verdict before calling the model.
    Returns (verdict, deviation) or None if no clear signal.
    """
    lower = extracted.lower()

    # Check red lines first — always UNFAVOURABLE
    for red_line in pb_config.get("red_lines", []):
        if red_line.lower() in lower:
            return (
                "UNFAVOURABLE",
                f"Red line detected: '{red_line}'. "
                f"Playbook position: {pb_config.get('preferred_position','')[:100]}"
            )

    # Check favourable keywords
    fav_count = sum(
        1 for kw in pb_config.get("keywords_favourable", [])
        if kw.lower() in lower
    )
    # Check unfavourable keywords
    unfav_count = sum(
        1 for kw in pb_config.get("keywords_unfavourable", [])
        if kw.lower() in lower
    )

    if fav_count > 0 and unfav_count == 0:
        return ("FAVOURABLE", "Clause contains favourable terms exceeding our standard position.")
    if unfav_count > 0:
        return (
            "UNFAVOURABLE",
            f"Clause contains terms below our standard position. "
            f"Playbook requires: {pb_config.get('preferred_position','')[:100]}"
        )

    return None  # No clear signal — pass to model


@retry(
    retry=retry_if_exception_type(_RETRY_EXCEPTIONS),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
def _model_compare(
    clause_name:    str,
    extracted_text: str,
    pb_config:      dict,
    model:          str,
) -> tuple[str, str]:
    """Use model to compare extracted clause against playbook position."""
    prompt = f"""CLAUSE NAME: {clause_name}

CONTRACT CLAUSE TEXT:
{extracted_text[:600]}

PLAYBOOK POSITION (our standard):
Preferred: {pb_config.get('preferred_position', 'N/A')}
Acceptable floor: {pb_config.get('acceptable_floor', 'N/A')}
Red lines (never accept): {', '.join(pb_config.get('red_lines', []))}"""

    payload = {
        "model":    model,
        "messages": [
            {"role": "system", "content": _COMPARISON_SYSTEM},
            {"role": "user",   "content": prompt},
        ],
        "stream":  False,
        "options": {"temperature": 0.05, "num_predict": 120},
    }

    with httpx.Client(timeout=settings.ollama_timeout_seconds) as client:
        resp = client.post(
            f"{settings.ollama_host}/api/chat",
            json=payload,
        )
        resp.raise_for_status()
        response = resp.json()["message"]["content"].strip()

    return _parse_comparison_response(response, clause_name)


def _parse_comparison_response(response: str, clause_name: str) -> tuple[str, str]:
    """Parse VERDICT: X / DEVIATION: Y from model response."""
    verdict   = "ACCEPTABLE"
    deviation = f"{clause_name} reviewed — no significant deviation detected."

    verdict_match = re.search(
        r'VERDICT:\s*(FAVOURABLE|ACCEPTABLE|UNFAVOURABLE|NON_STANDARD)',
        response, re.IGNORECASE
    )
    if verdict_match:
        verdict = verdict_match.group(1).upper()

    deviation_match = re.search(r'DEVIATION:\s*(.+)', response, re.IGNORECASE | re.DOTALL)
    if deviation_match:
        raw = deviation_match.group(1).strip()
        # First sentence only
        sentences = re.split(r'(?<=[.!?])\s+', raw)
        deviation = sentences[0].strip() if sentences else raw
        deviation = deviation[:300]

    return verdict, deviation


def _priority_for_verdict(verdict: str, risk_weight: int, priority_rules: dict) -> int:
    """Assign negotiation priority based on verdict and risk weight."""
    if verdict == "UNFAVOURABLE":
        if risk_weight >= 7:
            return priority_rules.get("UNFAVOURABLE_high",   1)
        else:
            return priority_rules.get("UNFAVOURABLE_medium", 2)
    elif verdict == "NON_STANDARD":
        return priority_rules.get("NON_STANDARD", 2)
    elif verdict == "FAVOURABLE":
        return priority_rules.get("FAVOURABLE", 3)
    else:
        return priority_rules.get("ACCEPTABLE", 3)


def _default_comparisons(clauses: list[ClauseDetectionResult]) -> list[dict]:
    """Returns ACCEPTABLE for all clauses when no playbook is available."""
    return [
        {
            "clause_id":            c.clause_id,
            "playbook_verdict":     "MISSING" if (not c.found and c.required) else "ACCEPTABLE",
            "deviation_summary":    "No playbook configured.",
            "negotiation_priority": 1 if (not c.found and c.required) else 3,
        }
        for c in clauses
    ]


def _build_negotiation_summary(
    clauses:     list[ClauseDetectionResult],
    comparisons: list[dict],
) -> str:
    """Builds a prioritised negotiation action list."""
    by_id = {c["clause_id"]: c for c in comparisons}

    p1 = [c for c in comparisons if c["negotiation_priority"] == 1]
    p2 = [c for c in comparisons if c["negotiation_priority"] == 2]

    unfavourable = [c for c in comparisons if c["playbook_verdict"] == "UNFAVOURABLE"]
    missing_req  = [c for c in comparisons if c["playbook_verdict"] == "MISSING"]

    lines = [
        f"NEGOTIATION PRIORITIES",
        f"Priority 1 (Must Fix): {len(p1)} issues",
        f"Priority 2 (Should Fix): {len(p2)} issues",
        "",
        f"MISSING REQUIRED CLAUSES ({len(missing_req)}):",
    ]
    for c in missing_req[:5]:
        clause = next((cl for cl in clauses if cl.clause_id == c["clause_id"]), None)
        name   = clause.clause_name if clause else c["clause_id"]
        lines.append(f"  - {name}: {c['deviation_summary'][:80]}")

    if unfavourable:
        lines.append(f"\nUNFAVOURABLE TERMS ({len(unfavourable)}):")
        for c in unfavourable[:5]:
            clause = next((cl for cl in clauses if cl.clause_id == c["clause_id"]), None)
            name   = clause.clause_name if clause else c["clause_id"]
            lines.append(f"  - {name}: {c['deviation_summary'][:80]}")

    return "\n".join(lines)
