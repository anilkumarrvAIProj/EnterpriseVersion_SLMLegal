"""
app/services/risk_scorer_sync.py
──────────────────────────────────
Layer 3: Per-Clause Risk Scoring (synchronous).

For every clause (found AND missing):
1. Found clauses:   model reads extracted text → rates risk 1-10 + rationale
2. Missing required: score = risk_weight, rationale explains why absence matters
3. Missing optional: score = 1-3, rationale notes low impact

Also generates a 3-sentence executive summary across all clause scores.

Risk score scale:
  1-3:  Low    — present and standard / absent but low impact
  4-6:  Medium — present but with concerns / absent with moderate impact
  7-8:  High   — present with unfavourable terms / absent with serious impact
  9-10: Critical — severely unfavourable / absent with critical impact
"""
import logging
import re

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings
from app.services.cache import cached_llm_call
from app.services.clause_detector import ClauseDetectionResult

logger = logging.getLogger(__name__)

_RETRY_EXCEPTIONS = (
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
)

_RISK_SYSTEM = """You are a senior legal risk analyst reviewing contract clauses.
Rate risk on a scale of 1-10 where:
1-3 = Low risk (clause is present and standard / absent but unimportant)
4-6 = Medium risk (present with minor concerns / absent with moderate impact)
7-8 = High risk (present with unfavourable terms / absent with serious impact)
9-10 = Critical risk (severely unfavourable terms / absent with critical impact)

Respond in exactly this format:
SCORE: [number 1-10]
RATIONALE: [one sentence plain English explanation for a business person]"""

_SUMMARY_SYSTEM = """You are a senior legal risk analyst.
Write a 3-sentence executive summary of the contract risk assessment for a business stakeholder.
Focus on: overall risk level, the most critical issues, and recommended actions.
Use plain English. No legal jargon. Be specific about the issues found."""


def score_clauses(
    clauses:   list[ClauseDetectionResult],
    extractions: dict,
    domain:    str,
    model:     str,
    job_id:    str | None = None,
    progress_callback=None,
) -> tuple[list[dict], str]:
    from concurrent.futures import ThreadPoolExecutor, as_completed as _as_completed

    scores     = {}
    total      = len(clauses)
    done_count = 0

    def _score_one(clause):
        extraction = extractions.get(clause.clause_id, {})
        return clause.clause_id, _score_single_clause(
            clause=clause,
            extracted_text=extraction.get("extracted_text"),
            model=model,
            job_id=job_id,
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(_score_one, c): c for c in clauses}
        for f in _as_completed(futures):
            clause      = futures[f]
            done_count += 1
            pct = 79 + int((done_count / total) * 5)
            if progress_callback:
                progress_callback(pct, f"L3_{clause.clause_id}")
            try:
                cid, result = f.result()
                scores[cid] = result
                logger.info(f"[{job_id}] L3 {cid}: risk={result['risk_score']} found={clause.found}")
            except Exception as exc:
                logger.warning(f"[{job_id}] L3 score failed {clause.clause_id}: {exc}")
                scores[clause.clause_id] = {
                    "clause_id": clause.clause_id,
                    "risk_score": 3.0,
                    "risk_rationale": "Assessment unavailable.",
                    "exposure_amount": None,
                }

    # Restore original order
    scores_list = [scores[c.clause_id] for c in clauses if c.clause_id in scores]

    if progress_callback:
        progress_callback(84, "L3_executive_summary")

    summary = _generate_executive_summary(clauses, scores_list, model, job_id)
    return scores_list, summary


def _score_single_clause(
    clause:         ClauseDetectionResult,
    extracted_text: str | None,
    model:          str,
    job_id:         str | None,
) -> dict:
    """Score a single clause — uses rules for missing clauses, model for found ones."""

    # Missing required clause — rule-based, no model call needed
    if not clause.found and clause.required:
        return {
            "clause_id":      clause.clause_id,
            "risk_score":     float(clause.risk_weight),
            "risk_rationale": _missing_required_rationale(clause),
            "exposure_amount": None,
        }

    # Missing optional clause — low risk, rule-based
    if not clause.found and not clause.required:
        return {
            "clause_id":      clause.clause_id,
            "risk_score":     2.0,
            "risk_rationale": f"{clause.clause_name} is not present. "
                              f"This is an optional clause with low impact for most contracts.",
            "exposure_amount": None,
        }

    # Found clause — use model to assess quality
    if not extracted_text:
        # Found but extraction failed — moderate score, note limitation
        return {
            "clause_id":      clause.clause_id,
            "risk_score":     4.0,
            "risk_rationale": f"{clause.clause_name} is present but could not be "
                              f"extracted for detailed review. Manual review recommended.",
            "exposure_amount": None,
        }

    # Found with extracted text — ask model to rate it
    try:
        score, rationale = _model_score_clause(
            clause_name=clause.clause_name,
            extracted_text=extracted_text,
            model=model,
        )
        return {
            "clause_id":      clause.clause_id,
            "risk_score":     score,
            "risk_rationale": rationale,
            "exposure_amount": None,
        }
    except Exception as exc:
        logger.warning(f"[{job_id}] Risk scoring failed for {clause.clause_id}: {exc}")
        return {
            "clause_id":      clause.clause_id,
            "risk_score":     3.0,
            "risk_rationale": f"{clause.clause_name} is present. "
                              f"Automated risk assessment unavailable — manual review recommended.",
            "exposure_amount": None,
        }


def _model_score_clause(
    clause_name:    str,
    extracted_text: str,
    model:          str,
) -> tuple[float, str]:
    """Ask the model to rate the risk of a found clause. Cached."""
    prompt = f"""CONTRACT CLAUSE — "{clause_name}":
{extracted_text[:800]}

Rate the risk of this clause for the party receiving it.
Consider: Is the cap/limit favourable? Are the obligations reasonable?
Is the language standard or unusually burdensome?"""

    def _call(p, _model=model):
        payload = {
            "model":    _model,
            "messages": [
                {"role": "system", "content": _RISK_SYSTEM},
                {"role": "user",   "content": p},
            ],
            "stream":  False,
            "options": {"temperature": 0.1, "num_predict": 100},
        }
        with httpx.Client(timeout=settings.ollama_timeout_seconds) as client:
            resp = client.post(f"{settings.ollama_host}/api/chat", json=payload)
            resp.raise_for_status()
            return resp.json()["message"]["content"].strip()

    response, _ = cached_llm_call(_call, model, prompt)
    return _parse_score_response(response, clause_name)


def _parse_score_response(response: str, clause_name: str) -> tuple[float, str]:
    """Parse SCORE: X / RATIONALE: Y format from model response."""
    score     = 4.0   # default
    rationale = f"{clause_name} requires manual review."

    # Extract score
    score_match = re.search(r'SCORE:\s*(\d+(?:\.\d+)?)', response, re.IGNORECASE)
    if score_match:
        raw = float(score_match.group(1))
        score = max(1.0, min(10.0, raw))  # clamp 1-10

    # Extract rationale
    rat_match = re.search(r'RATIONALE:\s*(.+)', response, re.IGNORECASE | re.DOTALL)
    if rat_match:
        rationale = rat_match.group(1).strip()
        # Take only first sentence if multi-sentence
        first_sentence = re.split(r'(?<=[.!?])\s+', rationale)
        if first_sentence:
            rationale = first_sentence[0].strip()

    return score, rationale[:500]


def _missing_required_rationale(clause: ClauseDetectionResult) -> str:
    """Generates a rationale for a missing required clause."""
    rationales = {
        "governing_law":          "No governing law specified — jurisdiction disputes could be costly and unpredictable.",
        "limitation_of_liability":"No liability cap — exposure is potentially unlimited, which is a critical commercial risk.",
        "indemnification":        "No indemnification clause — unclear who bears losses from third-party claims.",
        "confidentiality":        "No confidentiality obligations — sensitive information shared under this contract is unprotected.",
        "ip_ownership":           "IP ownership not addressed — unclear who owns work product created under this agreement.",
        "termination_for_cause":  "No termination for cause — unable to exit the contract if the other party breaches.",
        "contract_term":          "Contract duration not specified — unclear when obligations end.",
        "parties":                "Contracting parties not clearly identified — fundamental contract validity risk.",
        "agreement_date":         "No effective date — unclear when obligations begin.",
        "dispute_resolution":     "No dispute resolution mechanism — costly litigation by default.",
        "payment_terms":          "Payment terms absent — amount and timing of payment unclear.",
        "assignment":             "Assignment not addressed — other party may transfer obligations to unknown third parties.",
        "warranties":             "No warranties — no representations about capability or quality of service.",
        "notice_period":          "Notice period not specified — unclear how much warning is required for key actions.",
    }
    default = (
        f"{clause.clause_name} is absent. "
        f"This is a required clause with risk weight {clause.risk_weight}/10 — "
        f"manual review strongly recommended."
    )
    return rationales.get(clause.clause_id, default)


def _generate_executive_summary(
    clauses: list[ClauseDetectionResult],
    scores:  list[dict],
    model:   str,
    job_id:  str | None,
) -> str:
    """Generates a 3-sentence plain-English executive summary."""

    # Build summary inputs
    found_count   = sum(1 for c in clauses if c.found)
    missing_count = sum(1 for c in clauses if not c.found)
    total_risk    = sum(s["risk_score"] for s in scores)
    avg_risk      = total_risk / len(scores) if scores else 0

    # Top 3 highest risk clauses
    top_risks = sorted(scores, key=lambda x: x["risk_score"], reverse=True)[:3]
    top_risk_names = []
    for tr in top_risks:
        clause = next((c for c in clauses if c.clause_id == tr["clause_id"]), None)
        if clause:
            top_risk_names.append(
                f"{clause.clause_name} (score: {tr['risk_score']:.0f}/10)"
            )

    prompt = f"""Contract analysis results:
- {found_count} of {len(clauses)} clauses present, {missing_count} missing
- Average risk score: {avg_risk:.1f}/10
- Top 3 risk areas: {', '.join(top_risk_names)}

Write a 3-sentence executive summary for a business stakeholder.
Sentence 1: Overall risk assessment.
Sentence 2: Most critical issues found.
Sentence 3: Recommended immediate actions."""

    try:
        payload = {
            "model":    model,
            "messages": [
                {"role": "system", "content": _SUMMARY_SYSTEM},
                {"role": "user",   "content": prompt},
            ],
            "stream":  False,
            "options": {"temperature": 0.2, "num_predict": 200},
        }
        with httpx.Client(timeout=settings.ollama_timeout_seconds) as client:
            resp = client.post(
                f"{settings.ollama_host}/api/chat",
                json=payload,
            )
            resp.raise_for_status()
            return resp.json()["message"]["content"].strip()
    except Exception as exc:
        logger.warning(f"[{job_id}] Executive summary generation failed: {exc}")
        return (
            f"This contract has {missing_count} missing clauses out of {len(clauses)} reviewed. "
            f"The highest risk areas are: {', '.join(top_risk_names[:2])}. "
            f"Legal review is recommended before signing."
        )
