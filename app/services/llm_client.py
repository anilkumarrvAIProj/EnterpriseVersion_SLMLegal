"""
app/services/llm_client.py
───────────────────────────
Unified LLM client — abstracts Ollama and vLLM behind one interface.

Set LLM_BACKEND=ollama (default) or LLM_BACKEND=vllm in .env.

Ollama:  POST /api/chat  — used in development
vLLM:    POST /v1/chat/completions  — OpenAI-compatible, used in production

Both sync and async variants provided:
  call_llm_sync()   — for Celery tasks
  call_llm_async()  — for FastAPI routes (not currently needed but available)

Usage:
    from app.services.llm_client import call_llm_sync
    response = call_llm_sync(
        prompt="Summarise this clause",
        system="You are a legal analyst",
        model="qwen2.5:1.5b",
        max_tokens=200,
    )
"""
import logging

import httpx
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings

logger = logging.getLogger(__name__)

_RETRY_EXCEPTIONS = (
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.RemoteProtocolError,
)


@retry(
    retry=retry_if_exception_type(_RETRY_EXCEPTIONS),
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=2, max=15),
    reraise=True,
)
def call_llm_sync(
    prompt:     str,
    system:     str  = "You are a helpful assistant.",
    model:      str  = "",
    max_tokens: int  = 500,
    temperature:float = 0.1,
) -> str:
    """
    Synchronous LLM call. Routes to Ollama or vLLM based on LLM_BACKEND.

    Returns the model's text response.
    Raises httpx.HTTPError on non-retryable failures.
    """
    effective_model = model or settings.ollama_default_model

    if settings.llm_backend == "vllm":
        return _call_vllm_sync(
            prompt=prompt, system=system,
            model=settings.vllm_model,
            max_tokens=max_tokens, temperature=temperature,
        )
    return _call_ollama_sync(
        prompt=prompt, system=system,
        model=effective_model,
        max_tokens=max_tokens, temperature=temperature,
    )


def _call_ollama_sync(
    prompt: str, system: str, model: str,
    max_tokens: int, temperature: float,
) -> str:
    payload = {
        "model":    model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": prompt},
        ],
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


def _call_vllm_sync(
    prompt: str, system: str, model: str,
    max_tokens: int, temperature: float,
) -> str:
    """OpenAI-compatible vLLM call."""
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": prompt},
        ],
        "max_tokens":  max_tokens,
        "temperature": temperature,
        "stream":      False,
    }
    with httpx.Client(timeout=settings.ollama_timeout_seconds) as client:
        resp = client.post(
            f"{settings.vllm_host}/v1/chat/completions",
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"].strip()


async def call_llm_async(
    prompt:     str,
    system:     str   = "You are a helpful assistant.",
    model:      str   = "",
    max_tokens: int   = 500,
    temperature:float = 0.1,
) -> str:
    """
    Async LLM call for FastAPI routes. Routes to Ollama or vLLM.
    """
    effective_model = model or settings.ollama_default_model

    if settings.llm_backend == "vllm":
        return await _call_vllm_async(
            prompt=prompt, system=system,
            model=settings.vllm_model,
            max_tokens=max_tokens, temperature=temperature,
        )
    return await _call_ollama_async(
        prompt=prompt, system=system,
        model=effective_model,
        max_tokens=max_tokens, temperature=temperature,
    )


async def _call_ollama_async(
    prompt: str, system: str, model: str,
    max_tokens: int, temperature: float,
) -> str:
    payload = {
        "model":    model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": prompt},
        ],
        "stream":  False,
        "options": {"temperature": temperature, "num_predict": max_tokens},
    }
    async with httpx.AsyncClient(timeout=settings.ollama_timeout_seconds) as client:
        resp = await client.post(
            f"{settings.ollama_host}/api/chat",
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()["message"]["content"].strip()


async def _call_vllm_async(
    prompt: str, system: str, model: str,
    max_tokens: int, temperature: float,
) -> str:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user",   "content": prompt},
        ],
        "max_tokens":  max_tokens,
        "temperature": temperature,
    }
    async with httpx.AsyncClient(timeout=settings.ollama_timeout_seconds) as client:
        resp = await client.post(
            f"{settings.vllm_host}/v1/chat/completions",
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"].strip()
