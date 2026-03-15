"""
app/services/clause_detector.py
─────────────────────────────────
Layer 1: Clause Detection.

For each of 41 clauses in domain.json:
1. Splits contract into chunks if longer than context window
2. Runs detection prompt against each chunk
3. Aggregates chunk results (clause FOUND if any chunk confirms it)
4. Calculates confidence score
5. Returns structured ClauseDetectionResult per clause

Risk scoring:
- Required clauses that are MISSING contribute their risk_weight to overall score
- Score normalised to 0-100
"""
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from app.config import settings
from app.services.document_parser import ParsedDocument, TextChunk
from app.services.ollama_service import complete, parse_yes_no

logger = logging.getLogger(__name__)

# ── System prompt ─────────────────────────────────────────────
_SYSTEM_PROMPT = """You are a precise legal contract analyst. 
Your task is to determine whether a specific clause type is present in the contract text provided.
Always begin your response with YES or NO.
Be conservative — only answer YES if the clause is clearly and explicitly present.
Keep your explanation to one sentence."""


@dataclass
class ClauseDetectionResult:
    clause_id:       str
    clause_name:     str
    category:        str
    risk_weight:     int
    required:        bool
    found:           bool
    confidence:      float
    chunks_checked:  int
    chunks_confirmed:int
    risk_contribution: float
    raw_response:    str   # last chunk response for debugging


@dataclass
class DetectionSummary:
    clauses:         list[ClauseDetectionResult]
    risk_score:      float
    clauses_found:   int
    clauses_missing: int
    by_category:     dict
    risk_level:      str


def load_domain_config(domain: str = "legal") -> dict:
    """Load domain.json for the given domain."""
    domain_path = Path(settings.domains_dir) / domain / "domain.json"
    if not domain_path.exists():
        raise FileNotFoundError(
            f"Domain config not found: {domain_path}. "
            f"Ensure DOMAINS_DIR is set correctly in .env"
        )
    with open(domain_path, "r", encoding="utf-8") as f:
        return json.load(f)


async def detect_clauses(
    parsed_doc: ParsedDocument,
    domain:     str = "legal",
    model:      str | None = None,
    job_id:     str | None = None,
    progress_callback=None,
) -> DetectionSummary:
    """
    Run L1 clause detection across all clauses in the domain config.

    Args:
        parsed_doc:        Output from document_parser.parse_document()
        domain:            Domain name (default: "legal")
        model:             Override model (default from domain config)
        job_id:            For logging only
        progress_callback: async callable(pct: int, layer: str) for job progress updates

    Returns:
        DetectionSummary with all 41 clause results + overall risk score
    """
    config = load_domain_config(domain)
    clauses = config["clauses"]
    model = model or config.get("default_model", settings.ollama_default_model)

    logger.info(
        f"[{job_id}] Starting L1 detection: "
        f"{len(clauses)} clauses, {len(parsed_doc.chunks)} chunks, model={model}"
    )

    results = []
    total = len(clauses)

    for i, clause_config in enumerate(clauses):
        # Update progress (5% base + up to 85% for clause detection)
        pct = 5 + int((i / total) * 85)
        if progress_callback:
            await progress_callback(pct, f"L1_detecting_{clause_config['id']}")

        result = await _detect_single_clause(
            clause_config=clause_config,
            chunks=parsed_doc.chunks,
            model=model,
            job_id=job_id,
        )
        results.append(result)
        logger.debug(
            f"[{job_id}] {clause_config['id']}: "
            f"found={result.found} conf={result.confidence:.2f}"
        )

    # Calculate overall risk score
    summary = _calculate_risk(results, config)

    if progress_callback:
        await progress_callback(95, "L1_calculating_risk")

    logger.info(
        f"[{job_id}] L1 complete: "
        f"found={summary.clauses_found} missing={summary.clauses_missing} "
        f"risk={summary.risk_score:.1f}"
    )
    return summary


async def _detect_single_clause(
    clause_config: dict,
    chunks:        list[TextChunk],
    model:         str,
    job_id:        str | None,
) -> ClauseDetectionResult:
    """
    Detect one clause across all chunks.
    Clause is FOUND if ANY chunk confirms it.
    """
    clause_id   = clause_config["id"]
    clause_name = clause_config["name"]
    prompt_text = clause_config["prompt"]

    chunks_checked   = 0
    chunks_confirmed = 0
    last_response    = ""
    all_confidences  = []

    for chunk in chunks:
        chunks_checked += 1

        # Build detection prompt with contract excerpt
        prompt = _build_prompt(prompt_text, chunk.text, clause_name)

        try:
            response = await complete(
                prompt=prompt,
                model=model,
                temperature=0.05,   # very low temp for deterministic YES/NO
                max_tokens=150,
                system=_SYSTEM_PROMPT,
            )
            last_response = response
            found_in_chunk, confidence = parse_yes_no(response)

            if found_in_chunk:
                chunks_confirmed += 1
                all_confidences.append(confidence)

                # Early exit — found in this chunk, no need to check others
                # unless we want to find the best/most confident occurrence
                if chunks_confirmed >= 1:
                    # Check remaining chunks only for short docs
                    # For long docs (many chunks), stop at first confirmation
                    if len(chunks) > 5:
                        break

        except Exception as exc:
            logger.warning(
                f"[{job_id}] Error detecting {clause_id} in chunk "
                f"{chunk.chunk_index}: {exc}"
            )
            last_response = f"ERROR: {str(exc)}"

    # Aggregate results
    found = chunks_confirmed > 0
    if all_confidences:
        confidence = max(all_confidences)  # take highest confidence
    else:
        # Not found — estimate confidence in the "not found" determination
        # Based on how many chunks we checked
        confidence = min(0.5 + (chunks_checked * 0.08), 0.90)

    # Risk contribution: only missing REQUIRED clauses contribute
    required = clause_config.get("required", False)
    risk_contribution = clause_config["risk_weight"] if (required and not found) else 0.0

    return ClauseDetectionResult(
        clause_id=clause_id,
        clause_name=clause_name,
        category=clause_config["category"],
        risk_weight=clause_config["risk_weight"],
        required=required,
        found=found,
        confidence=confidence,
        chunks_checked=chunks_checked,
        chunks_confirmed=chunks_confirmed,
        risk_contribution=risk_contribution,
        raw_response=last_response[:500],  # truncate for DB storage
    )


def _build_prompt(clause_prompt: str, contract_text: str, clause_name: str) -> str:
    """Builds the full prompt with contract text embedded."""
    # Truncate contract text if very long to fit in context
    max_contract_chars = 6000
    if len(contract_text) > max_contract_chars:
        contract_text = contract_text[:max_contract_chars] + "\n[... text truncated ...]"

    return f"""CONTRACT TEXT:
───────────────────────────────────────────────────
{contract_text}
───────────────────────────────────────────────────

QUESTION ABOUT "{clause_name.upper()}":
{clause_prompt}

Remember: Begin your response with YES or NO."""


def _calculate_risk(
    results: list[ClauseDetectionResult],
    config:  dict,
) -> DetectionSummary:
    """
    Calculates overall risk score and category breakdown.

    Risk score method: sum of risk_weights for missing required clauses,
    normalised to 0-100.
    """
    # Max possible score = sum of all required clause risk weights
    required_clauses = [r for r in results if r.required]
    max_possible = sum(r.risk_weight for r in required_clauses) or 1

    # Actual risk = sum of weights for missing required clauses
    total_risk = sum(r.risk_contribution for r in results)
    risk_score = min(100.0, (total_risk / max_possible) * 100)

    # Determine risk level
    thresholds = config["risk_scoring"]["thresholds"]
    risk_level = "Low Risk"
    for level_key, level_data in thresholds.items():
        if level_data["min"] <= risk_score < level_data["max"]:
            risk_level = level_data["label"]
            break
    if risk_score >= 80:
        risk_level = thresholds["critical"]["label"]

    # Category breakdown
    categories = {}
    for result in results:
        cat = result.category
        if cat not in categories:
            categories[cat] = {"found": 0, "missing": 0, "risk": 0.0}
        if result.found:
            categories[cat]["found"] += 1
        else:
            categories[cat]["missing"] += 1
            categories[cat]["risk"] += result.risk_contribution

    return DetectionSummary(
        clauses=results,
        risk_score=round(risk_score, 1),
        clauses_found=sum(1 for r in results if r.found),
        clauses_missing=sum(1 for r in results if not r.found),
        by_category=categories,
        risk_level=risk_level,
    )
