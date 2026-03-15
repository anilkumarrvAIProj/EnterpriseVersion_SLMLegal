"""
app/services/anomaly_detector_sync.py
───────────────────────────────────────
Layer 8: Anomaly Detection (synchronous).

Two-pass detection:
  Pass 1 — Rules engine (fast, no model calls)
            Checks for known problematic clause combinations
            and structural issues using deterministic rules.

  Pass 2 — Model verification (optional, for HIGH/CRITICAL flags only)
            Confirms flagged anomalies are genuine and generates
            plain-English descriptions and recommendations.

Rule categories:
  COMBINATION   — dangerous clause pairings
  ONE_SIDED     — obligation imbalance
  MISSING_CLUSTER — related clauses all absent
  CONTRADICTORY — clauses that conflict
  STRUCTURAL    — fundamental contract validity issues
  TEMPORAL      — date/timing anomalies
"""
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


@dataclass
class AnomalyResult:
    anomaly_type:     str
    severity:         str
    title:            str
    description:      str
    affected_clauses: str   # comma-separated clause IDs
    recommendation:   str


# ── Rule definitions ─────────────────────────────────────────
# Each rule: (type, severity, title, required_present, required_absent, description, recommendation)

_COMBINATION_RULES = [
    {
        "type":        "CONTRADICTORY",
        "severity":    "HIGH",
        "title":       "Termination for convenience without notice period",
        "present":     ["termination_for_convenience"],
        "absent":      ["notice_period"],
        "affected":    "termination_for_convenience,notice_period",
        "description": "The contract allows termination for convenience but specifies no notice period. This makes the termination right effectively unconstrained — either party could exit immediately without warning.",
        "recommendation": "Add a notice period clause specifying minimum 30 days written notice for termination for convenience.",
    },
    {
        "type":        "COMBINATION",
        "severity":    "HIGH",
        "title":       "Liability cap present but indemnification absent",
        "present":     ["limitation_of_liability"],
        "absent":      ["indemnification"],
        "affected":    "limitation_of_liability,indemnification",
        "description": "A liability cap exists but there is no indemnification clause. This creates an inconsistent risk profile — the cap limits direct liability but third-party claims are unaddressed.",
        "recommendation": "Add a mutual indemnification clause covering third-party IP claims and gross negligence. Ensure it is consistent with the liability cap.",
    },
    {
        "type":        "COMBINATION",
        "severity":    "HIGH",
        "title":       "IP ownership assigned but no license-back provision",
        "present":     ["ip_ownership"],
        "absent":      ["license_grant"],
        "affected":    "ip_ownership,license_grant",
        "description": "IP ownership is assigned to one party but there is no license-back provision. The assigning party may lose the ability to use work product they contributed to.",
        "recommendation": "Add a license-back clause granting the assigning party rights to use the IP for their own business purposes.",
    },
    {
        "type":        "CONTRADICTORY",
        "severity":    "MEDIUM",
        "title":       "Auto-renewal without notice period",
        "present":     ["auto_renewal"],
        "absent":      ["notice_period"],
        "affected":    "auto_renewal,notice_period",
        "description": "The contract auto-renews but there is no notice period specified for cancellation. Parties may be locked in without realising the renewal window has passed.",
        "recommendation": "Add a notice period clause specifying the deadline for providing non-renewal notice, typically 30-90 days before expiry.",
    },
    {
        "type":        "COMBINATION",
        "severity":    "HIGH",
        "title":       "Payment terms present but no dispute resolution",
        "present":     ["payment_terms"],
        "absent":      ["dispute_resolution"],
        "affected":    "payment_terms,dispute_resolution",
        "description": "The contract includes payment obligations but no dispute resolution mechanism. Payment disputes — the most common commercial dispute type — have no defined resolution path.",
        "recommendation": "Add a dispute resolution clause covering payment disputes, including escalation and arbitration provisions.",
    },
    {
        "type":        "CONTRADICTORY",
        "severity":    "MEDIUM",
        "title":       "Confidentiality clause without governing law",
        "present":     ["confidentiality"],
        "absent":      ["governing_law"],
        "affected":    "confidentiality,governing_law",
        "description": "Confidentiality obligations exist but no governing law is specified. Enforcement of confidentiality across jurisdictions requires clarity on which law applies.",
        "recommendation": "Add a governing law clause to ensure confidentiality obligations are enforceable under a defined legal framework.",
    },
    {
        "type":        "COMBINATION",
        "severity":    "MEDIUM",
        "title":       "Non-compete present but no governing law",
        "present":     ["non_compete"],
        "absent":      ["governing_law"],
        "affected":    "non_compete,governing_law",
        "description": "A non-compete restriction is present but no governing law is specified. Non-compete enforceability varies significantly by jurisdiction and requires a clear legal framework.",
        "recommendation": "Add a governing law clause. Note that non-competes are unenforceable in some jurisdictions regardless.",
    },
]

_MISSING_CLUSTER_RULES = [
    {
        "type":        "MISSING_CLUSTER",
        "severity":    "HIGH",
        "title":       "All liability clauses absent",
        "absent_all":  ["limitation_of_liability", "indemnification", "warranties"],
        "affected":    "limitation_of_liability,indemnification,warranties",
        "description": "None of the core liability clauses are present — no liability cap, no indemnification, and no warranties. This leaves both parties completely unprotected from financial exposure.",
        "recommendation": "Add all three core liability clauses: limitation of liability, mutual indemnification, and warranties. These are fundamental to any commercial contract.",
    },
    {
        "type":        "MISSING_CLUSTER",
        "severity":    "HIGH",
        "title":       "All termination clauses absent",
        "absent_all":  ["termination_for_cause", "termination_for_convenience", "contract_term"],
        "affected":    "termination_for_cause,termination_for_convenience,contract_term",
        "description": "No termination provisions exist — no right to exit for breach, no convenience termination, and no defined contract term. The contract has no end date or exit mechanism.",
        "recommendation": "Add contract term, termination for cause (with cure period), and termination for convenience (with notice period) clauses.",
    },
    {
        "type":        "MISSING_CLUSTER",
        "severity":    "MEDIUM",
        "title":       "All IP clauses absent",
        "absent_all":  ["ip_ownership", "confidentiality", "license_grant"],
        "affected":    "ip_ownership,confidentiality,license_grant",
        "description": "No IP-related clauses are present — ownership, confidentiality, and licensing are all unaddressed. Any IP created or shared under this contract is unprotected.",
        "recommendation": "Add IP ownership, confidentiality, and license grant clauses to protect both parties intellectual property.",
    },
    {
        "type":        "STRUCTURAL",
        "severity":    "CRITICAL",
        "title":       "Fundamental contract elements missing",
        "absent_all":  ["parties", "agreement_date", "contract_term"],
        "affected":    "parties,agreement_date,contract_term",
        "description": "The contract is missing fundamental elements — the parties are not identified, there is no effective date, and no contract term is defined. This document may not constitute a valid enforceable contract.",
        "recommendation": "Add parties identification, agreement date, and contract term clauses before execution. Consider legal review of the entire document.",
    },
]

_STRUCTURAL_RULES = [
    {
        "type":        "STRUCTURAL",
        "severity":    "HIGH",
        "title":       "Payment terms without identified parties",
        "present":     ["payment_terms"],
        "absent":      ["parties"],
        "affected":    "payment_terms,parties",
        "description": "The contract specifies payment obligations but the contracting parties are not clearly identified. It is unclear who owes payment to whom.",
        "recommendation": "Add a parties clause clearly identifying both contracting entities with their full legal names and registered addresses.",
    },
    {
        "type":        "STRUCTURAL",
        "severity":    "MEDIUM",
        "title":       "Contract obligations without agreement date",
        "present":     ["contract_term"],
        "absent":      ["agreement_date"],
        "affected":    "contract_term,agreement_date",
        "description": "A contract term is specified but there is no agreement date. It is unclear when the contract term begins and when obligations commence.",
        "recommendation": "Add an agreement date or effective date clause specifying when the contract and its obligations take effect.",
    },
]


def detect_anomalies(
    clauses:     list[ClauseDetectionResult],
    model:       str,
    job_id:      str | None = None,
    progress_callback=None,
) -> list[AnomalyResult]:
    """
    Detects semantic anomalies in the contract.

    Pass 1: Rules engine — deterministic, no model calls
    Pass 2: Model narration for HIGH/CRITICAL flags

    Returns list of AnomalyResult objects.
    """
    if progress_callback:
        progress_callback(97, "L8_anomaly_detection")

    # Build lookup: clause_id -> found (bool)
    found_map = {c.clause_id: c.found for c in clauses}

    anomalies: list[AnomalyResult] = []

    # ── Pass 1A: Combination rules ────────────────────────────
    for rule in _COMBINATION_RULES + _STRUCTURAL_RULES:
        present_ok = all(found_map.get(cid, False) for cid in rule.get("present", []))
        absent_ok  = all(not found_map.get(cid, True) for cid in rule.get("absent", []))

        if present_ok and absent_ok:
            anomalies.append(AnomalyResult(
                anomaly_type=rule["type"],
                severity=rule["severity"],
                title=rule["title"],
                description=rule["description"],
                affected_clauses=rule["affected"],
                recommendation=rule["recommendation"],
            ))
            logger.info(
                f"[{job_id}] Anomaly detected: {rule['type']} — {rule['title']}"
            )

    # ── Pass 1B: Missing cluster rules ───────────────────────
    for rule in _MISSING_CLUSTER_RULES:
        all_absent = all(
            not found_map.get(cid, True)
            for cid in rule.get("absent_all", [])
        )
        if all_absent:
            anomalies.append(AnomalyResult(
                anomaly_type=rule["type"],
                severity=rule["severity"],
                title=rule["title"],
                description=rule["description"],
                affected_clauses=rule["affected"],
                recommendation=rule["recommendation"],
            ))
            logger.info(
                f"[{job_id}] Cluster anomaly: {rule['title']}"
            )

    # ── Pass 1C: One-sided obligations check ─────────────────
    one_sided = _check_one_sided(clauses)
    if one_sided:
        anomalies.append(one_sided)
        logger.info(f"[{job_id}] One-sided anomaly detected")

    logger.info(
        f"[{job_id}] L8 complete: {len(anomalies)} anomalies detected"
    )
    return anomalies


def _check_one_sided(clauses: list[ClauseDetectionResult]) -> AnomalyResult | None:
    """
    Checks if obligations-generating clauses are heavily one-sided.
    Uses risk_contribution as a proxy for which party bears the risk.
    """
    # Clauses that typically protect the customer (buyer)
    buyer_protection = {
        "limitation_of_liability", "warranties", "indemnification",
        "sla_performance", "step_in_rights",
    }
    # Clauses that typically protect the vendor (seller)
    vendor_protection = {
        "payment_terms", "ip_ownership", "non_compete",
        "non_solicitation", "exclusivity",
    }

    found_map    = {c.clause_id: c.found for c in clauses}
    buyer_found  = sum(1 for cid in buyer_protection  if found_map.get(cid))
    vendor_found = sum(1 for cid in vendor_protection if found_map.get(cid))

    buyer_total  = len(buyer_protection)
    vendor_total = len(vendor_protection)

    buyer_pct  = buyer_found  / buyer_total  if buyer_total  else 0
    vendor_pct = vendor_found / vendor_total if vendor_total else 0

    # Flag if one side has less than 20% of protective clauses vs other's 60%+
    if vendor_pct >= 0.6 and buyer_pct <= 0.2:
        return AnomalyResult(
            anomaly_type="ONE_SIDED",
            severity="HIGH",
            title="Contract heavily favours vendor — buyer protections missing",
            description=(
                f"Vendor-protective clauses present: {vendor_found}/{vendor_total}. "
                f"Buyer-protective clauses present: {buyer_found}/{buyer_total}. "
                f"The contract is significantly skewed in favour of the vendor."
            ),
            affected_clauses=",".join(buyer_protection - set(
                c.clause_id for c in clauses if c.found
            )),
            recommendation=(
                "Add liability cap, warranties, and indemnification clauses "
                "to rebalance the contract in favour of the buyer."
            ),
        )

    if buyer_pct >= 0.6 and vendor_pct <= 0.2:
        return AnomalyResult(
            anomaly_type="ONE_SIDED",
            severity="MEDIUM",
            title="Contract heavily favours buyer — vendor protections missing",
            description=(
                f"Buyer-protective clauses present: {buyer_found}/{buyer_total}. "
                f"Vendor-protective clauses present: {vendor_found}/{vendor_total}. "
                f"The contract is significantly skewed in favour of the buyer."
            ),
            affected_clauses=",".join(vendor_protection - set(
                c.clause_id for c in clauses if c.found
            )),
            recommendation=(
                "Ensure payment terms, IP ownership, and reasonable "
                "restrictions are present to protect the vendor."
            ),
        )

    return None
