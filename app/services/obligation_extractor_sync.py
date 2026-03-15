"""
app/services/obligation_extractor_sync.py
──────────────────────────────────────────
Layer 6: Obligation Extraction (synchronous).

Scans the full contract text and extracts every obligation,
deadline, and commitment.

Strategy:
1. Split contract into chunks (same as L1)
2. For each chunk run an extraction prompt asking for all obligations
3. Model returns structured JSON list of obligations
4. Deduplicate across chunks (same obligation may appear in overlap)
5. Classify each obligation by type, party, severity
6. Extract due dates and trigger conditions

Obligation types detected:
  PAYMENT     keywords: pay, invoice, fee, cost, price, reimburse
  REPORTING   keywords: report, notify, disclose, inform, provide notice
  COMPLIANCE  keywords: comply, ensure, maintain, adhere, conform
  PERFORMANCE keywords: deliver, provide, perform, complete, achieve
  NOTICE      keywords: give notice, written notice, notify within
  RESTRICTION keywords: shall not, must not, prohibited, restricted
  OTHER       everything else

Severity rules:
  CRITICAL  — triggers termination, penalty, immediate payment
  HIGH      — financial obligation, IP obligation, data breach
  MEDIUM    — standard service delivery, reporting
  LOW       — administrative, notification only
"""
import json
import logging
import re
import uuid

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings
from app.services.document_parser import ParsedDocument

logger = logging.getLogger(__name__)

_RETRY_EXCEPTIONS = (
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
)

_OBLIGATION_SYSTEM = """You are a legal analyst extracting obligations from contracts.
Extract every obligation, duty, requirement, and commitment from the text.
Focus on: payments, reporting duties, compliance requirements, performance standards,
notice requirements, and restrictions.

Respond ONLY with a JSON array. Each item must have exactly these fields:
{
  "obligation_text": "exact or near-exact text of the obligation",
  "obligation_type": "PAYMENT|REPORTING|COMPLIANCE|PERFORMANCE|NOTICE|RESTRICTION|OTHER",
  "obligated_party": "PARTY_A|PARTY_B|BOTH|UNCLEAR",
  "due_date": "date or timeframe string or null",
  "trigger_condition": "what triggers this obligation or null",
  "severity": "CRITICAL|HIGH|MEDIUM|LOW",
  "is_recurring": true or false
}

Rules:
- PARTY_A = customer/buyer/client
- PARTY_B = vendor/supplier/service provider
- If unclear which party, use BOTH or UNCLEAR
- Only include genuine obligations (shall, must, will, agrees to)
- Do not include optional or conditional items as obligations
- Return [] if no obligations found in this text
- Return ONLY the JSON array, no other text"""


def extract_obligations(
    parsed_doc:        ParsedDocument,
    model:             str,
    job_id:            str | None = None,
    progress_callback=None,
) -> list[dict]:
    """
    Extracts all obligations from the contract.

    Returns list of obligation dicts ready for DB insertion.
    """
    logger.info(
        f"[{job_id}] L6: extracting obligations from "
        f"{len(parsed_doc.chunks)} chunks"
    )

    all_obligations = []
    seen_texts      = set()   # deduplication set
    total_chunks    = len(parsed_doc.chunks)

    for i, chunk in enumerate(parsed_doc.chunks):
        pct = 96 + int((i / max(total_chunks, 1)) * 2)
        if progress_callback:
            progress_callback(pct, f"L6_chunk_{i}")

        chunk_obligations = _extract_from_chunk(
            text=chunk.text,
            chunk_index=i,
            model=model,
            job_id=job_id,
        )

        # Deduplicate by normalised obligation text
        for ob in chunk_obligations:
            norm = re.sub(r'\s+', ' ', ob.get("obligation_text", "").lower().strip())
            if norm and norm not in seen_texts and len(norm) > 15:
                seen_texts.add(norm)
                all_obligations.append(ob)

    logger.info(
        f"[{job_id}] L6: extracted {len(all_obligations)} "
        f"unique obligations"
    )
    return all_obligations


def _extract_from_chunk(
    text:        str,
    chunk_index: int,
    model:       str,
    job_id:      str | None,
) -> list[dict]:
    """Extract obligations from a single text chunk."""
    # Truncate chunk if very long
    context = text[:6000] if len(text) > 6000 else text

    prompt = f"""Extract all obligations from this contract text:

{context}

Remember: Return ONLY a JSON array of obligations. Return [] if none found."""

    try:
        response = _call_model(prompt, model)
        return _parse_obligations_response(response, job_id)
    except Exception as exc:
        logger.warning(
            f"[{job_id}] Obligation extraction failed on chunk "
            f"{chunk_index}: {exc}"
        )
        return []


@retry(
    retry=retry_if_exception_type(_RETRY_EXCEPTIONS),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
def _call_model(prompt: str, model: str) -> str:
    """Synchronous Ollama call for obligation extraction."""
    payload = {
        "model":    model,
        "messages": [
            {"role": "system", "content": _OBLIGATION_SYSTEM},
            {"role": "user",   "content": prompt},
        ],
        "stream":  False,
        "options": {
            "temperature": 0.05,
            "num_predict": 1500,
        },
    }
    with httpx.Client(timeout=settings.ollama_timeout_seconds) as client:
        resp = client.post(
            f"{settings.ollama_host}/api/chat",
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()["message"]["content"].strip()


def _parse_obligations_response(response: str, job_id: str | None) -> list[dict]:
    """
    Parses the model's JSON response into a list of obligation dicts.
    Handles common model formatting issues (markdown fences, extra text).
    """
    if not response:
        return []

    # Strip markdown code fences if present
    clean = re.sub(r'```(?:json)?\s*', '', response).strip()
    clean = re.sub(r'```\s*$', '', clean).strip()

    # Find JSON array in response
    array_match = re.search(r'\[.*\]', clean, re.DOTALL)
    if not array_match:
        logger.debug(f"[{job_id}] No JSON array found in obligation response")
        return []

    try:
        raw_list = json.loads(array_match.group(0))
    except json.JSONDecodeError as e:
        logger.debug(f"[{job_id}] JSON parse error in obligation response: {e}")
        return []

    obligations = []
    valid_types    = {"PAYMENT","REPORTING","COMPLIANCE","PERFORMANCE",
                      "NOTICE","RESTRICTION","OTHER"}
    valid_parties  = {"PARTY_A","PARTY_B","BOTH","UNCLEAR"}
    valid_severity = {"CRITICAL","HIGH","MEDIUM","LOW"}

    for item in raw_list:
        if not isinstance(item, dict):
            continue

        ob_text = str(item.get("obligation_text", "")).strip()
        if not ob_text or len(ob_text) < 10:
            continue

        # Validate and normalise enum fields
        ob_type  = str(item.get("obligation_type", "OTHER")).upper()
        ob_party = str(item.get("obligated_party", "UNCLEAR")).upper()
        severity = str(item.get("severity", "MEDIUM")).upper()

        if ob_type  not in valid_types:    ob_type  = "OTHER"
        if ob_party not in valid_parties:  ob_party = "UNCLEAR"
        if severity not in valid_severity: severity = "MEDIUM"

        obligations.append({
            "obligation_text":   ob_text[:500],
            "obligation_type":   ob_type,
            "obligated_party":   ob_party,
            "due_date":          str(item.get("due_date", "") or "")[:200] or None,
            "trigger_condition": str(item.get("trigger_condition", "") or "")[:300] or None,
            "severity":          severity,
            "is_recurring":      bool(item.get("is_recurring", False)),
        })

    return obligations


def build_obligations_summary(obligations: list[dict]) -> dict:
    """
    Builds a summary dict of obligations by party and type.
    Used for the /obligations endpoint response.
    """
    by_party: dict = {}
    by_type:  dict = {}
    critical  = []

    for ob in obligations:
        party    = ob["obligated_party"]
        ob_type  = ob["obligation_type"]

        if party not in by_party:
            by_party[party] = []
        by_party[party].append(ob)

        if ob_type not in by_type:
            by_type[ob_type] = []
        by_type[ob_type].append(ob)

        if ob["severity"] == "CRITICAL":
            critical.append(ob)

    return {
        "total":    len(obligations),
        "by_party": {k: len(v) for k, v in by_party.items()},
        "by_type":  {k: len(v) for k, v in by_type.items()},
        "critical": len(critical),
    }
