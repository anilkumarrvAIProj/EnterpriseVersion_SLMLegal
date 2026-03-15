"""
tests/test_health.py
─────────────────────
Verifies the /health endpoint returns correct structure.

Response shape (Stage 10):
{
  "status": "ok",
  "version": "...",
  "env": "...",
  "llm_backend": "...",
  "total_ms": 45.2,
  "dependencies": {
    "postgres": {"status": "connected ...", "latency_ms": 3.1},
    "redis":    {"status": "connected ...", "latency_ms": 1.8},
    "ollama":   {"status": "connected ...", "latency_ms": 38.0},
    "celery":   {"status": "connected ...", "latency_ms": 2.1}
  }
}
"""
import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_health_returns_ok(client: AsyncClient):
    resp = await client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "version" in data
    assert "dependencies" in data
    deps = data["dependencies"]
    assert "postgres" in deps
    assert "redis"    in deps
    assert "ollama"   in deps
    assert "celery"   in deps


@pytest.mark.asyncio
async def test_health_dependency_structure(client: AsyncClient):
    resp = await client.get("/health")
    data = resp.json()
    deps = data["dependencies"]
    for name, dep in deps.items():
        assert "status"     in dep, f"{name} missing 'status'"
        assert "latency_ms" in dep, f"{name} missing 'latency_ms'"


@pytest.mark.asyncio
async def test_health_postgres_connected(client: AsyncClient):
    resp = await client.get("/health")
    data = resp.json()
    pg_status = data["dependencies"]["postgres"]["status"]
    assert pg_status.startswith("connected"), f"Postgres not connected: {pg_status}"


@pytest.mark.asyncio
async def test_health_has_version(client: AsyncClient):
    resp = await client.get("/health")
    data = resp.json()
    assert "version" in data
    assert data["version"]  # non-empty


@pytest.mark.asyncio
async def test_ready_probe(client: AsyncClient):
    resp = await client.get("/ready")
    assert resp.status_code == 200
    data = resp.json()
    assert "ready" in data


@pytest.mark.asyncio
async def test_live_probe(client: AsyncClient):
    resp = await client.get("/live")
    assert resp.status_code == 200
    assert resp.json()["alive"] is True
