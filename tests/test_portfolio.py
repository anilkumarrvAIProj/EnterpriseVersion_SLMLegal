"""
tests/test_portfolio.py
────────────────────────
Tests for all /portfolio/* endpoints.
"""
import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_portfolio_summary(client: AsyncClient, auth_headers: dict):
    """Portfolio summary returns expected structure."""
    resp = await client.get("/portfolio/summary", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    # Works even with 0 contracts
    assert "total_contracts" in data
    if data["total_contracts"] > 0:
        assert "avg_risk_score"    in data
        assert "risk_distribution" in data
        assert "total_obligations" in data


@pytest.mark.asyncio
async def test_risk_distribution(client: AsyncClient, auth_headers: dict):
    """Risk distribution returns buckets."""
    resp = await client.get("/portfolio/risk-distribution", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "total" in data
    assert "buckets" in data
    assert isinstance(data["buckets"], list)


@pytest.mark.asyncio
async def test_clause_gaps(client: AsyncClient, auth_headers: dict):
    """Clause gaps returns gaps list."""
    resp = await client.get("/portfolio/clause-gaps", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "total_contracts" in data
    assert "gaps" in data
    assert isinstance(data["gaps"], list)

    for gap in data["gaps"]:
        assert "clause_id"    in gap
        assert "missing_in"   in gap
        assert "missing_pct"  in gap
        assert 0 <= gap["missing_pct"] <= 100


@pytest.mark.asyncio
async def test_benchmarks(client: AsyncClient, auth_headers: dict):
    """Benchmarks returns contracts list."""
    resp = await client.get("/portfolio/benchmarks", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "total"     in data
    assert "contracts" in data
    assert isinstance(data["contracts"], list)

    for contract in data["contracts"]:
        assert "risk_score" in contract
        assert "risk_level" in contract
        assert "vs_avg"     in contract


@pytest.mark.asyncio
async def test_anomalies_portfolio(client: AsyncClient, auth_headers: dict):
    """Portfolio anomalies endpoint responds correctly."""
    resp = await client.get("/portfolio/anomalies", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert "anomalies" in data
    # With < 3 contracts returns message, with 3+ returns anomalies list
    if "message" not in data:
        assert "portfolio_avg"   in data
        assert "portfolio_stdev" in data


@pytest.mark.asyncio
async def test_portfolio_requires_auth(client: AsyncClient):
    """Portfolio endpoints require authentication."""
    for path in ["summary", "risk-distribution", "clause-gaps", "benchmarks", "anomalies"]:
        resp = await client.get(f"/portfolio/{path}")
        assert resp.status_code in (401, 403), \
            f"/portfolio/{path} should require auth"
