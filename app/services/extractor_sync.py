"""
app/services/extractor_sync.py
───────────────────────────────
Layer 2: Clause Extraction (synchronous).

For each clause that was FOUND in Layer 1:
1. Sends extraction prompt asking the model to quote the exact text
2. Validates the quote exists verbatim in the original document
   (hallucination guard — if model invented text, we discard it)
3. Maps the quote to character offsets in the full document
4. Maps character offsets to page number
5. Attempts to detect section reference (e.g. "Section 14.2")

Design principle:
  Never trust the model quote blindly.
  Always verify with string matching against the original text.
  A failed extraction keeps found=True but leaves extracted_text=None.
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

logger = logging.getLogger(__name__)

_RETRY_EXCEPTIONS = (
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
)

_EXTRACTION_SYSTEM = """You are a precise legal contract analyst.
Your task is to extract the exact verbatim text from a contract that constitutes a specific clause.
Rules:
- Quote ONLY text that appears word-for-word in the contract
- Do NOT paraphrase or summarise
- Do NOT add words not in the original
- If the clause spans multiple sentences, include all of them
- If you cannot find the exact text, respond with: NOT_FOUND
- Do not include any explanation, just the quoted text or NOT_FOUND"""


def extract_clause(
    clause_id:     str,
    clause_name:   str,
    full_text:     str,
    model:         str,
    page_map:      list,
) -> dict:
    """
    Extracts verbatim text for a found clause.

    Returns dict with:
        extracted_text, section_reference, page_number,
        char_start, char_end, extraction_confidence, extraction_status
    """
    empty = {
        "extracted_text":        None,
        "section_reference":     None,
        "page_number":           None,
        "char_start":            None,
        "char_end":              None,
        "extraction_confidence": 0.0,
        "extraction_status":     "not_found",
    }

    context = full_text[:12000] if len(full_text) > 12000 else full_text

    prompt = f"""CONTRACT TEXT:
───────────────────────────────────────────────────
{context}
───────────────────────────────────────────────────

TASK: Extract the exact verbatim text from the contract above that constitutes the "{clause_name}" clause.

Quote only the sentence(s) that directly define or establish this clause.
If not present, respond with: NOT_FOUND"""

    try:
        def _call(p, _model=model):
            return _complete_extraction(p, _model)
        response, _ = cached_llm_call(_call, model, prompt)
    except Exception as exc:
        logger.warning(f"Extraction call failed for {clause_id}: {exc}")
        empty["extraction_status"] = "error"
        return empty

    if not response or response.strip().upper().startswith("NOT_FOUND"):
        empty["extraction_status"] = "not_found"
        return empty

    extracted = _clean_extraction(response)

    if not extracted or len(extracted) < 10:
        empty["extraction_status"] = "not_found"
        return empty

    # Hallucination guard — verify text exists in document
    char_start, char_end = _find_in_document(extracted, full_text)

    if char_start is None:
        # Try fuzzy match with first 60 chars
        char_start, char_end = _fuzzy_find(extracted, full_text)
        if char_start is None:
            logger.info(f"[{clause_id}] Hallucination detected — text not in document")
            empty["extraction_status"] = "hallucination"
            return empty
        extraction_confidence = 0.72
    else:
        extraction_confidence = 0.95

    page_number  = _offset_to_page(char_start, page_map)
    section_ref  = _detect_section(full_text, char_start)

    logger.info(
        f"[{clause_id}] Extracted {len(extracted)} chars "
        f"page={page_number} section={section_ref} "
        f"conf={extraction_confidence}"
    )

    return {
        "extracted_text":        extracted[:2000],
        "section_reference":     section_ref,
        "page_number":           page_number,
        "char_start":            char_start,
        "char_end":              char_end,
        "extraction_confidence": extraction_confidence,
        "extraction_status":     "success",
    }


@retry(
    retry=retry_if_exception_type(_RETRY_EXCEPTIONS),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=10),
    reraise=True,
)
def _complete_extraction(prompt: str, model: str) -> str:
    """Synchronous Ollama call for extraction — zero temperature."""
    payload = {
        "model":    model,
        "messages": [
            {"role": "system", "content": _EXTRACTION_SYSTEM},
            {"role": "user",   "content": prompt},
        ],
        "stream":  False,
        "options": {
            "temperature": 0.0,
            "num_predict": 300,
        },
    }
    with httpx.Client(timeout=settings.ollama_timeout_seconds) as client:
        resp = client.post(
            f"{settings.ollama_host}/api/chat",
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()["message"]["content"].strip()


def _clean_extraction(text: str) -> str:
    """Remove surrounding quotes and model-added prefixes."""
    text = text.strip()
    if (text.startswith('"') and text.endswith('"')) or \
       (text.startswith("'") and text.endswith("'")):
        text = text[1:-1].strip()
    prefixes = [
        "the clause states:", "the text reads:", "extracted text:",
        "clause text:", "relevant text:", "quote:",
    ]
    lower = text.lower()
    for prefix in prefixes:
        if lower.startswith(prefix):
            text = text[len(prefix):].strip()
            break
    return text.strip()


def _find_in_document(extracted: str, full_text: str):
    """Exact normalised substring search. Returns (start, end) or (None, None)."""
    norm_ext  = re.sub(r'\s+', ' ', extracted.lower().strip())
    norm_full = re.sub(r'\s+', ' ', full_text.lower())
    idx = norm_full.find(norm_ext)
    if idx == -1:
        return None, None
    return idx, idx + len(extracted)


def _fuzzy_find(extracted: str, full_text: str):
    """Fallback: find first 60 chars of extraction in document."""
    snippet = re.sub(r'\s+', ' ', extracted[:60].lower().strip())
    if len(snippet) < 20:
        return None, None
    norm_full = re.sub(r'\s+', ' ', full_text.lower())
    idx = norm_full.find(snippet)
    if idx == -1:
        idx = norm_full.find(snippet[:40])
    if idx == -1:
        return None, None
    return idx, idx + len(extracted)


def _offset_to_page(char_offset: int, page_map: list) -> int | None:
    """Converts character offset to 1-indexed page number."""
    if not page_map:
        return None
    page = 1
    for i, boundary in enumerate(page_map):
        if char_offset >= boundary:
            page = i + 1
        else:
            break
    return page


def _detect_section(full_text: str, char_start: int) -> str | None:
    """Looks back 500 chars from the clause to find nearest section heading."""
    if char_start is None:
        return None
    lookback = max(0, char_start - 500)
    context = full_text[lookback:char_start]
    patterns = [
        r'(?i)(Section\s+\d+[\.\d]*)',
        r'(?i)(Article\s+[IVXLCDM\d]+)',
        r'(?i)(Clause\s+\d+[\.\d]*)',
        r'(\d{1,2}\.\d{1,2}(?:\.\d{1,2})?)',
    ]
    last_match = None
    for pattern in patterns:
        matches = list(re.finditer(pattern, context))
        if matches:
            last_match = matches[-1].group(1)
    return last_match


def build_page_map(full_text: str, page_count: int | None) -> list:
    """
    Builds estimated page map for TXT/DOCX files.
    PDFs get a real page map from pdfplumber during parsing.
    """
    if not page_count or page_count <= 1:
        return [0]
    chars_per_page = max(1, len(full_text) // page_count)
    return [i * chars_per_page for i in range(page_count)]
