"""
app/services/clause_detector_sync.py
──────────────────────────────────────
Synchronous version of clause_detector.py for use in Celery workers.
Uses httpx.Client (sync) instead of httpx.AsyncClient.

Identical logic to clause_detector.py — just no async/await.
"""
import json
import logging
from pathlib import Path

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.config import settings
from app.services.clause_detector import (
    ClauseDetectionResult,
    DetectionSummary,
    load_domain_config,
    _calculate_risk,
    _build_prompt,
    _SYSTEM_PROMPT,
)
from app.services.document_parser import ParsedDocument, TextChunk
from app.services.ollama_service import parse_yes_no

logger = logging.getLogger(__name__)

_RETRY_EXCEPTIONS = (
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
)


@retry(
    retry=retry_if_exception_type(_RETRY_EXCEPTIONS),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
def _complete_sync(
    prompt: str,
    model: str,
    temperature: float = 0.05,
    max_tokens: int = 150,
    system: str | None = None,
) -> str:
    """Synchronous Ollama call using httpx.Client."""
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    payload = {
        "model":   model,
        "messages": messages,
        "stream":  False,
        "options": {
            "temperature": temperature,
            "num_predict": max_tokens,
        },
    }

    with httpx.Client(timeout=settings.ollama_timeout_seconds) as client:
        resp = client.post(
            f"{settings.ollama_host}/api/chat",
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()["message"]["content"].strip()


def detect_clauses_sync(
    parsed_doc: ParsedDocument,
    domain:     str = "legal",
    model:      str | None = None,
    job_id:     str | None = None,
    progress_callback=None,
) -> DetectionSummary:
    """
    Synchronous clause detection — runs in Celery worker.
    Same logic as detect_clauses() but fully synchronous.
    """
    config = load_domain_config(domain)
    clauses = config["clauses"]
    model = model or config.get("default_model", settings.ollama_default_model)

    logger.info(
        f"[{job_id}] L1 sync detection: "
        f"{len(clauses)} clauses, {len(parsed_doc.chunks)} chunks, model={model}"
    )

    results = []
    total = len(clauses)

    for i, clause_config in enumerate(clauses):
        pct = 10 + int((i / total) * 80)
        if progress_callback:
            progress_callback(pct, f"L1_{clause_config['id']}")

        result = _detect_single_clause_sync(
            clause_config=clause_config,
            chunks=parsed_doc.chunks,
            model=model,
            job_id=job_id,
        )
        results.append(result)
        logger.info(
            f"[{job_id}] {clause_config['id']}: "
            f"found={result.found} conf={result.confidence:.2f}"
        )

    if progress_callback:
        progress_callback(95, "L1_risk_scoring")

    summary = _calculate_risk(results, config)

    logger.info(
        f"[{job_id}] L1 complete: found={summary.clauses_found} "
        f"missing={summary.clauses_missing} risk={summary.risk_score}"
    )
    return summary


def _detect_single_clause_sync(
    clause_config: dict,
    chunks:        list[TextChunk],
    model:         str,
    job_id:        str | None,
) -> ClauseDetectionResult:
    """Detect one clause across all chunks — synchronous."""
    clause_id   = clause_config["id"]
    clause_name = clause_config["name"]
    prompt_text = clause_config["prompt"]

    chunks_checked   = 0
    chunks_confirmed = 0
    last_response    = ""
    all_confidences  = []

    for chunk in chunks:
        chunks_checked += 1
        prompt = _build_prompt(prompt_text, chunk.text, clause_name)

        try:
            response = _complete_sync(
                prompt=prompt,
                model=model,
                temperature=0.05,
                max_tokens=150,
                system=_SYSTEM_PROMPT,
            )
            last_response = response
            found_in_chunk, confidence = parse_yes_no(response)

            if found_in_chunk:
                chunks_confirmed += 1
                all_confidences.append(confidence)
                if len(chunks) > 5:
                    break

        except Exception as exc:
            logger.warning(
                f"[{job_id}] Error on {clause_id} chunk "
                f"{chunk.chunk_index}: {exc}"
            )
            last_response = f"ERROR: {str(exc)[:200]}"

    found = chunks_confirmed > 0
    if all_confidences:
        confidence = max(all_confidences)
    else:
        confidence = min(0.5 + (chunks_checked * 0.08), 0.90)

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
        raw_response=last_response[:500],
    )
