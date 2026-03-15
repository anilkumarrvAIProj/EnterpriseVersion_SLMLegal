"""
app/services/cache.py
──────────────────────
Redis-backed LLM response cache.

Key design:
  - Cache key = MD5(model + prompt_fingerprint)
  - TTL = 7 days (contracts rarely change)
  - Miss = call Ollama, store result
  - Hit  = return instantly, 0 LLM calls

Also provides a simple keyword pre-filter so we skip LLM calls
for chunks that clearly don't contain a clause.
"""
import hashlib
import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

# Redis client — lazy singleton so import never fails if Redis is down
_redis = None


def _get_redis():
    global _redis
    if _redis is not None:
        return _redis
    try:
        import redis as redis_lib
        from app.config import settings
        _redis = redis_lib.Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        _redis.ping()
        logger.info("Cache: Redis connected")
    except Exception as e:
        logger.warning(f"Cache: Redis unavailable ({e}) — caching disabled")
        _redis = None
    return _redis


def _cache_key(model: str, prompt: str) -> str:
    """Stable cache key from model + first 800 chars of prompt."""
    fingerprint = f"{model}::{prompt[:800]}"
    return "llm:" + hashlib.md5(fingerprint.encode()).hexdigest()


def cache_get(model: str, prompt: str) -> str | None:
    """Return cached LLM response or None."""
    r = _get_redis()
    if not r:
        return None
    try:
        key = _cache_key(model, prompt)
        val = r.get(key)
        if val:
            logger.debug(f"Cache HIT: {key[:20]}...")
        return val
    except Exception as e:
        logger.warning(f"Cache get error: {e}")
        return None


def cache_set(model: str, prompt: str, response: str, ttl: int = 604800) -> None:
    """Store LLM response. TTL default = 7 days."""
    r = _get_redis()
    if not r:
        return
    try:
        key = _cache_key(model, prompt)
        r.setex(key, ttl, response)
        logger.debug(f"Cache SET: {key[:20]}...")
    except Exception as e:
        logger.warning(f"Cache set error: {e}")


def cache_stats() -> dict:
    """Return cache hit/miss stats stored in Redis."""
    r = _get_redis()
    if not r:
        return {"status": "disabled"}
    try:
        hits   = int(r.get("cache:hits")   or 0)
        misses = int(r.get("cache:misses") or 0)
        total  = hits + misses
        return {
            "status":    "enabled",
            "hits":      hits,
            "misses":    misses,
            "hit_rate":  f"{(hits/total*100):.1f}%" if total else "0%",
            "total":     total,
        }
    except Exception:
        return {"status": "error"}


def _inc(key: str) -> None:
    r = _get_redis()
    if r:
        try:
            r.incr(key)
        except Exception:
            pass


# ── Keyword pre-filter ────────────────────────────────────────
# Maps clause_id → keywords that must appear in a chunk
# for the LLM call to be worthwhile.
# If NONE of these keywords appear, we skip the LLM call entirely.
# This cuts ~40% of LLM calls on typical contracts.

_CLAUSE_KEYWORDS: dict[str, list[str]] = {
    "limitation_of_liability": ["liabilit", "liable", "cap", "limit", "damages", "loss"],
    "indemnification":         ["indemnif", "indemnit", "hold harmless", "defend"],
    "ip_ownership":            ["intellectu", "ip", "propriet", "copyright", "invent", "work product"],
    "confidentiality":         ["confidential", "non-disclosure", "nda", "secret", "proprietary"],
    "governing_law":           ["govern", "law of", "jurisdiction", "courts of", "england", "california"],
    "termination":             ["terminat", "cancel", "end this agreement", "notice period"],
    "payment_terms":           ["payment", "invoice", "pay within", "net 30", "net 60", "fee"],
    "warranty":                ["warrant", "represent", "guarantee", "fitness", "merchantab"],
    "data_protection":         ["data", "gdpr", "personal information", "privacy", "dpa"],
    "dispute_resolution":      ["dispute", "arbitrat", "mediat", "escalat", "resolve"],
    "assignment":              ["assign", "transfer", "novat", "subcontract"],
    "force_majeure":           ["force majeure", "act of god", "pandemic", "beyond control"],
    "non_compete":             ["non-compete", "non compete", "compet", "restrict", "solicitat"],
    "audit_rights":            ["audit", "inspect", "review records", "access to books"],
    "insurance":               ["insurance", "insure", "cover", "policy", "liability insurance"],
    # HR domain
    "salary":                  ["salary", "wage", "remuneration", "pay", "£", "$", "per annum"],
    "notice_period":           ["notice", "weeks notice", "months notice", "termination notice"],
    "holiday_entitlement":     ["holiday", "annual leave", "vacation", "days leave", "pto"],
    "non_compete":             ["non-compete", "compet", "restrict", "solicitat", "poach"],
    "ip_assignment":           ["intellectu", "ip", "work product", "invent", "creat"],
}

_MIN_CHUNK_WORDS = 30   # chunks shorter than this are skipped


def should_call_llm(clause_id: str, chunk_text: str) -> bool:
    """
    Returns True if this chunk is worth sending to the LLM for this clause.
    Returns False to skip the call entirely.

    Two fast checks:
    1. Chunk too short to contain meaningful clause text → skip
    2. No relevant keywords found → skip
    """
    # Too short
    if len(chunk_text.split()) < _MIN_CHUNK_WORDS:
        return False

    keywords = _CLAUSE_KEYWORDS.get(clause_id)
    if not keywords:
        return True   # no filter defined → always call

    text_lower = chunk_text.lower()
    return any(kw in text_lower for kw in keywords)


def cached_llm_call(
    call_fn,          # callable: (prompt, ...) -> str
    model: str,
    prompt: str,
    *args,
    **kwargs,
) -> tuple[str, bool]:
    """
    Wrapper: check cache first, call LLM on miss, store result.
    Returns (response_text, was_cached).
    """
    cached = cache_get(model, prompt)
    if cached is not None:
        _inc("cache:hits")
        return cached, True

    _inc("cache:misses")
    response = call_fn(prompt, *args, **kwargs)
    cache_set(model, prompt, response)
    return response, False
