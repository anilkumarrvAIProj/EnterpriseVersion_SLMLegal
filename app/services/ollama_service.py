"""
app/services/ollama_service.py
───────────────────────────────
Handles all communication with the Ollama API.
- Single completion call
- Retry on timeout/connection error
- Structured response parsing
- Model availability check
"""
import json
import re

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings


# ── Retry config ─────────────────────────────────────────────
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
async def complete(
    prompt:      str,
    model:       str | None = None,
    temperature: float = 0.1,
    max_tokens:  int   = 512,
    system:      str | None = None,
) -> str:
    """
    Send a prompt to Ollama and return the response text.
    Retries up to 3 times on network errors with exponential backoff.

    Args:
        prompt:      The user prompt
        model:       Model name (defaults to settings.ollama_default_model)
        temperature: Lower = more deterministic (0.1 for clause detection)
        max_tokens:  Max response length
        system:      Optional system prompt

    Returns:
        Response text string

    Raises:
        httpx.HTTPStatusError: On non-200 responses after retries
        httpx.TimeoutException: If Ollama doesn't respond in time
    """
    model = model or settings.ollama_default_model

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

    async with httpx.AsyncClient(
        timeout=settings.ollama_timeout_seconds
    ) as client:
        resp = await client.post(
            f"{settings.ollama_host}/api/chat",
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        return data["message"]["content"].strip()


async def is_model_available(model: str) -> bool:
    """Check if a model is pulled and available in Ollama."""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{settings.ollama_host}/api/tags")
            if resp.status_code == 200:
                models = [m["name"] for m in resp.json().get("models", [])]
                # Match exact or with :latest suffix
                return model in models or f"{model}:latest" in models or \
                       any(m.startswith(model) for m in models)
    except Exception:
        pass
    return False


# ── Response parsers ─────────────────────────────────────────
def parse_yes_no(response: str) -> tuple[bool, float]:
    """
    Extracts YES/NO answer and confidence from model response.

    Returns:
        (found: bool, confidence: float 0.0-1.0)

    The model is prompted to start with YES or NO.
    Confidence is estimated from response certainty language.
    """
    text = response.upper().strip()

    # Primary signal: first word
    if text.startswith("YES"):
        found = True
    elif text.startswith("NO"):
        found = False
    else:
        # Fallback: scan for YES/NO anywhere in first 50 chars
        snippet = text[:50]
        if "YES" in snippet:
            found = True
        elif "NO" in snippet:
            found = False
        else:
            # Cannot determine — treat as not found, low confidence
            return False, 0.3

    # Estimate confidence from hedging language
    lower = response.lower()
    high_confidence_signals = [
        "clearly", "explicitly", "specifically", "clearly states",
        "contains", "includes", "provides for", "sets out"
    ]
    low_confidence_signals = [
        "appears", "seems", "possibly", "might", "unclear",
        "not clear", "ambiguous", "could be interpreted"
    ]

    high_count = sum(1 for s in high_confidence_signals if s in lower)
    low_count  = sum(1 for s in low_confidence_signals  if s in lower)

    if high_count > 0 and low_count == 0:
        confidence = 0.92
    elif low_count > 0:
        confidence = 0.65
    else:
        confidence = 0.80

    return found, confidence
