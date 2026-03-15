"""
app/services/negotiation_intel_sync.py
────────────────────────────────────────
Layer 9: Negotiation Intelligence (synchronous).

Generates a complete negotiation strategy for a contract based on
all prior layer outputs (L1-L8).

Strategy components per priority clause:
  opening_position   — what to ask for (best case)
  fallback_position  — what you will accept under pressure
  walk_away          — what you will not accept regardless
  their_likely_arg   — anticipated counterparty pushback
  leverage_points    — your strongest arguments for this clause

Overall strategy:
  AGGRESSIVE     — risk score >= 70 or 3+ CRITICAL/HIGH anomalies
  BALANCED       — risk score 40-69
  CONCILIATORY   — risk score < 40, low priority count

Negotiation sequence:
  Issues ordered by: priority 1 issues first, then by risk contribution.
  Rationale: tackle biggest issues first before goodwill is spent.
"""
import json
import logging
from dataclasses import dataclass, field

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

_NEGOTIATION_SYSTEM = """You are a senior commercial lawyer preparing negotiation strategy.
Write concise, practical positions in plain English.
Be specific — avoid generic legal advice.
Output only valid JSON, no preamble, no markdown fences."""


# ── Per-clause position templates ───────────────────────────
# Pre-built positions for the 15 playbook clauses.
# These are used directly for speed; model is called for unusual clauses.

_CLAUSE_POSITIONS = {
    "limitation_of_liability": {
        "opening":  "Mutual cap at 12 months fees. Carve-outs only for death/PI and wilful misconduct.",
        "fallback": "Accept 6 months fees if carve-outs for IP infringement and confidentiality breach added.",
        "walk_away": "Unlimited liability on our side with no corresponding cap on theirs.",
        "their_arg": "They will argue 3-month cap is standard and limits their risk exposure.",
        "leverage":  "Market standard is 12 months. Reference comparable vendor contracts.",
    },
    "indemnification": {
        "opening":  "Mutual indemnification, limited to gross negligence and wilful misconduct.",
        "fallback": "Accept one-sided if scope is limited to IP infringement only.",
        "walk_away": "Broad indemnification for any breach without financial cap.",
        "their_arg": "They will push for broad indemnification to cover all consequential losses.",
        "leverage":  "Unlimited indemnity without liability cap creates uninsurable exposure.",
    },
    "governing_law": {
        "opening":  "England and Wales. LCIA arbitration in London.",
        "fallback": "Accept neutral jurisdiction (Singapore, New York) with ICC arbitration.",
        "walk_away": "Counterparty's home jurisdiction with local courts only.",
        "their_arg": "They will prefer their local jurisdiction for cost and convenience.",
        "leverage":  "Neutral jurisdiction protects both parties. London is globally accepted.",
    },
    "confidentiality": {
        "opening":  "Mutual, 3 years post-termination, standard exclusions.",
        "fallback": "Accept 2 years if mutual and carve-outs are symmetric.",
        "walk_away": "One-sided obligation on us only with no reciprocal protection.",
        "their_arg": "They may argue perpetual confidentiality for trade secrets.",
        "leverage":  "3 years is market standard. Perpetual obligations are unenforceable in many jurisdictions.",
    },
    "ip_ownership": {
        "opening":  "We retain all pre-existing IP. Newly created IP: we own, they get licence.",
        "fallback": "Accept joint ownership of newly created IP with mutual licence.",
        "walk_away": "Assignment of our pre-existing IP or background IP to counterparty.",
        "their_arg": "They will claim ownership of anything created during the engagement.",
        "leverage":  "Pre-existing IP is non-negotiable. Custom work-for-hire must be scoped precisely.",
    },
    "termination_for_cause": {
        "opening":  "30-day cure period for material breach before termination right arises.",
        "fallback": "Accept 14-day cure for payment breach if 30-day maintained for others.",
        "walk_away": "Immediate termination right for any breach without cure period.",
        "their_arg": "They will want immediate termination rights for payment default.",
        "leverage":  "Cure periods are standard commercial practice and reduce dispute risk.",
    },
    "termination_for_convenience": {
        "opening":  "30-day written notice, no fees for early termination.",
        "fallback": "Accept 60-day notice if no termination fees and transition support included.",
        "walk_away": "Termination fees equal to remaining contract value.",
        "their_arg": "They will argue for long notice periods or break fees to protect revenue.",
        "leverage":  "No break fees is market standard for services contracts under 2 years.",
    },
    "payment_terms": {
        "opening":  "30 days from valid invoice. Interest on late payment at base rate + 2%.",
        "fallback": "Accept 45 days if milestone-based payments clearly defined.",
        "walk_away": "Payment on delivery with no dispute rights or set-off provisions.",
        "their_arg": "They will push for longer payment terms (60-90 days) to manage cash flow.",
        "leverage":  "30 days is statutory default in most jurisdictions. Late payment interest is enforceable.",
    },
    "dispute_resolution": {
        "opening":  "Escalation to senior management, then LCIA arbitration London.",
        "fallback": "Accept ICC arbitration in neutral seat with English law.",
        "walk_away": "Exclusive jurisdiction of counterparty's home courts only.",
        "their_arg": "They will prefer their local courts as cheaper and more familiar.",
        "leverage":  "Arbitration awards are globally enforceable under New York Convention.",
    },
    "assignment": {
        "opening":  "No assignment without consent. Consent not unreasonably withheld.",
        "fallback": "Accept assignment to affiliates without consent; third parties require consent.",
        "walk_away": "Unrestricted assignment rights with no consent requirement.",
        "their_arg": "They need flexibility to assign on corporate restructuring or M&A.",
        "leverage":  "Consent protects against unknown counterparties taking on obligations.",
    },
    "warranties": {
        "opening":  "Mutual: authority to contract, no IP infringement, compliance with laws.",
        "fallback": "Accept reduced warranties if backed by adequate indemnification.",
        "walk_away": "Warranties excluded entirely or limited to title only.",
        "their_arg": "They will try to exclude implied warranties and limit express ones.",
        "leverage":  "Authority and IP warranties are non-negotiable minimums for any commercial contract.",
    },
    "data_protection": {
        "opening":  "Full GDPR-compliant DPA. We are data controller; they are processor.",
        "fallback": "Accept shared controller model if processing purposes are clearly defined.",
        "walk_away": "No DPA, or DPA that makes us processor for their purposes.",
        "their_arg": "They may resist detailed DPA obligations as operationally burdensome.",
        "leverage":  "GDPR compliance is a legal requirement, not a commercial preference.",
    },
    "auto_renewal": {
        "opening":  "No auto-renewal. Express written renewal required.",
        "fallback": "Accept auto-renewal with 90-day cancellation window and written reminder.",
        "walk_away": "Auto-renewal with less than 30-day cancellation window.",
        "their_arg": "They prefer auto-renewal to ensure continuity and reduce admin.",
        "leverage":  "Auto-renewal without adequate notice locks parties into unreviewed terms.",
    },
    "notice_period": {
        "opening":  "30 days written notice. Email acceptable for operational notices.",
        "fallback": "Accept 14 days for routine notices; 30 days for termination.",
        "walk_away": "Postal notice only to registered office with no email alternative.",
        "their_arg": "They may insist on formal postal notice only for legal certainty.",
        "leverage":  "Email notice is universally accepted in commercial contracts post-2020.",
    },
    "confidentiality_term": {
        "opening":  "3 years post-termination for all confidential information.",
        "fallback": "Accept 2 years general + perpetual for specifically identified trade secrets.",
        "walk_away": "Less than 12 months or no post-termination obligation.",
        "their_arg": "They may push for perpetual obligations on all confidential information.",
        "leverage":  "3-year standard balances protection with enforceability.",
    },
}

_STRATEGY_LEVELS = {
    "AGGRESSIVE":   "Adopt an assertive stance. Open with maximum positions on all priority issues. Concede slowly and only on lower-priority items. Be prepared to walk away on P1 issues.",
    "BALANCED":     "Adopt a collaborative approach. Seek mutual improvements on priority clauses. Show flexibility on P2/P3 issues to build goodwill for P1 wins.",
    "CONCILIATORY": "Adopt a cooperative tone. Focus on resolving the key gaps (missing clauses) rather than challenging existing terms. Build the relationship while securing minimum protections.",
}


@dataclass
class NegotiationPosition:
    clause_id:         str
    clause_name:       str
    priority:          int
    playbook_verdict:  str
    opening_position:  str
    fallback_position: str
    walk_away:         str
    their_likely_arg:  str
    leverage_points:   str


@dataclass
class NegotiationStrategy:
    overall_stance:       str   # AGGRESSIVE / BALANCED / CONCILIATORY
    stance_rationale:     str
    stance_guidance:      str
    sequence_rationale:   str
    positions:            list[NegotiationPosition] = field(default_factory=list)
    opening_statement:    str = ""


def build_negotiation_strategy(
    clauses:          list[ClauseDetectionResult],
    comparisons:      list[dict],
    anomaly_results:  list,
    risk_score:       float,
    model:            str,
    job_id:           str | None = None,
    progress_callback=None,
) -> tuple[NegotiationStrategy, str]:
    """
    Builds a complete negotiation strategy for a contract.

    Returns:
        (NegotiationStrategy, strategy_json_string)
    """
    if progress_callback:
        progress_callback(97, "L9_negotiation")

    comparisons_by_id = {c["clause_id"]: c for c in comparisons}

    # Determine overall stance
    high_anomalies = sum(
        1 for a in anomaly_results
        if getattr(a, "severity", "") in ("CRITICAL", "HIGH")
    )
    if risk_score >= 70 or high_anomalies >= 3:
        stance = "AGGRESSIVE"
    elif risk_score >= 40:
        stance = "BALANCED"
    else:
        stance = "CONCILIATORY"

    stance_rationale = (
        f"Risk score {risk_score:.1f} with {high_anomalies} high/critical anomalies. "
        f"{stance.capitalize()} stance recommended."
    )

    # Build positions for priority clauses only (P1 + P2)
    priority_clauses = [
        c for c in clauses
        if comparisons_by_id.get(c.clause_id, {}).get("negotiation_priority") in (1, 2)
        or comparisons_by_id.get(c.clause_id, {}).get("playbook_verdict") in ("MISSING", "UNFAVOURABLE")
    ]

    # Sort: P1 first, then P2, then by risk_weight desc
    def sort_key(c):
        comp     = comparisons_by_id.get(c.clause_id, {})
        priority = comp.get("negotiation_priority") or 3
        return (priority, -(c.risk_weight or 0))

    priority_clauses.sort(key=sort_key)

    positions = []
    for clause in priority_clauses[:12]:  # cap at 12 issues
        comp    = comparisons_by_id.get(clause.clause_id, {})
        verdict = comp.get("playbook_verdict", "MISSING")
        prio    = comp.get("negotiation_priority", 3)

        template = _CLAUSE_POSITIONS.get(clause.clause_id)

        if template:
            positions.append(NegotiationPosition(
                clause_id=clause.clause_id,
                clause_name=clause.clause_name,
                priority=prio,
                playbook_verdict=verdict,
                opening_position=template["opening"],
                fallback_position=template["fallback"],
                walk_away=template["walk_away"],
                their_likely_arg=template["their_arg"],
                leverage_points=template["leverage"],
            ))
        else:
            # Model-generated position for non-playbook clauses
            pos = _generate_position_with_model(
                clause=clause,
                verdict=verdict,
                deviation=comp.get("deviation_summary", ""),
                model=model,
                job_id=job_id,
            )
            if pos:
                positions.append(NegotiationPosition(
                    clause_id=clause.clause_id,
                    clause_name=clause.clause_name,
                    priority=prio,
                    playbook_verdict=verdict,
                    **pos,
                ))

    # Generate opening statement
    opening_statement = _build_opening_statement(
        stance=stance,
        risk_score=risk_score,
        p1_count=sum(1 for p in positions if p.priority == 1),
        missing_count=sum(1 for c in comparisons if c.get("playbook_verdict") == "MISSING"),
        model=model,
        job_id=job_id,
    )

    sequence_rationale = (
        f"Tackle {sum(1 for p in positions if p.priority == 1)} priority-1 issues first "
        f"(highest risk / must-fix). Then {sum(1 for p in positions if p.priority == 2)} "
        f"priority-2 improvements. Reserve commercial goodwill for P1 wins."
    )

    strategy = NegotiationStrategy(
        overall_stance=stance,
        stance_rationale=stance_rationale,
        stance_guidance=_STRATEGY_LEVELS[stance],
        sequence_rationale=sequence_rationale,
        positions=positions,
        opening_statement=opening_statement,
    )

    strategy_json = _serialise(strategy)
    logger.info(
        f"[{job_id}] L9 complete: {stance} strategy, "
        f"{len(positions)} clause positions"
    )
    return strategy, strategy_json


def _generate_position_with_model(
    clause:    ClauseDetectionResult,
    verdict:   str,
    deviation: str,
    model:     str,
    job_id:    str | None,
) -> dict | None:
    """Generate negotiation positions for non-playbook clauses via model."""
    prompt = (
        f"Generate negotiation positions for this clause:\n"
        f"Clause: {clause.clause_name}\n"
        f"Status: {verdict}\n"
        f"Issue: {deviation or 'Clause is missing'}\n\n"
        f"Return JSON with exactly these keys:\n"
        f"opening, fallback, walk_away, their_arg, leverage\n"
        f"Each value: one sentence max. Return only JSON."
    )
    try:
        response = _call_model(prompt, model, max_tokens=300)
        clean = response.replace("```json", "").replace("```", "").strip()
        data  = json.loads(clean)
        return {
            "opening_position":  str(data.get("opening",    "Negotiate to standard position.")),
            "fallback_position": str(data.get("fallback",   "Accept reasonable compromise.")),
            "walk_away":         str(data.get("walk_away",  "Unacceptable unlimited exposure.")),
            "their_likely_arg":  str(data.get("their_arg",  "Counterparty will defend current terms.")),
            "leverage_points":   str(data.get("leverage",   "Reference market standard.")),
        }
    except Exception as exc:
        logger.warning(f"[{job_id}] Model position generation failed for {clause.clause_id}: {exc}")
        return None


def _build_opening_statement(
    stance:       str,
    risk_score:   float,
    p1_count:     int,
    missing_count: int,
    model:        str,
    job_id:       str | None,
) -> str:
    """Generate an opening negotiation statement using the model."""
    prompt = (
        f"Write a 3-sentence opening statement for a contract negotiation call.\n"
        f"Context: Risk score {risk_score:.0f}/100. "
        f"{p1_count} must-fix issues. {missing_count} missing clauses.\n"
        f"Tone: {stance.lower()}. Professional, direct, commercial.\n"
        f"Do not mention specific clause names. Focus on overall position."
    )
    try:
        return _call_model(prompt, model, max_tokens=120)
    except Exception as exc:
        logger.warning(f"[{job_id}] Opening statement generation failed: {exc}")
        if stance == "AGGRESSIVE":
            return (
                f"We have reviewed the contract and identified {p1_count} issues "
                f"requiring resolution before we can proceed. "
                f"Our risk assessment scores this contract at {risk_score:.0f}/100 — "
                f"above our acceptable threshold. "
                f"We propose to address the priority items today."
            )
        return (
            f"Thank you for sharing the contract. "
            f"We have completed our review and have {p1_count} items to discuss. "
            f"We look forward to reaching agreement on these points."
        )


@retry(
    retry=retry_if_exception_type(_RETRY_EXCEPTIONS),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
def _call_model(prompt: str, model: str, max_tokens: int = 200) -> str:
    payload = {
        "model":    model,
        "messages": [
            {"role": "system", "content": _NEGOTIATION_SYSTEM},
            {"role": "user",   "content": prompt},
        ],
        "stream":  False,
        "options": {"temperature": 0.1, "num_predict": max_tokens},
    }
    with httpx.Client(timeout=settings.ollama_timeout_seconds) as client:
        resp = client.post(
            f"{settings.ollama_host}/api/chat",
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()["message"]["content"].strip()


def _serialise(strategy: NegotiationStrategy) -> str:
    """Serialise strategy to JSON string for DB storage."""
    return json.dumps({
        "overall_stance":     strategy.overall_stance,
        "stance_rationale":   strategy.stance_rationale,
        "stance_guidance":    strategy.stance_guidance,
        "sequence_rationale": strategy.sequence_rationale,
        "opening_statement":  strategy.opening_statement,
        "positions": [
            {
                "clause_id":        p.clause_id,
                "clause_name":      p.clause_name,
                "priority":         p.priority,
                "playbook_verdict": p.playbook_verdict,
                "opening_position": p.opening_position,
                "fallback_position":p.fallback_position,
                "walk_away":        p.walk_away,
                "their_likely_arg": p.their_likely_arg,
                "leverage_points":  p.leverage_points,
            }
            for p in strategy.positions
        ],
    }, indent=2)
