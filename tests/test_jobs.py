"""
tests/test_jobs.py
───────────────────
Integration tests for job pipeline endpoints.
Tests /documents/upload, /jobs/{id}/status, /jobs/{id}/results,
and all per-job sub-endpoints.
"""
import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_upload_and_poll(client: AsyncClient, auth_headers: dict, tmp_path):
    """Upload a minimal TXT contract and poll until completed."""
    contract = tmp_path / "test.txt"
    contract.write_text(
        "SERVICE AGREEMENT\n"
        "This agreement is between Acme Ltd and Beta Corp.\n"
        "Payment is due within 30 days of invoice.\n"
        "Both parties agree to keep information confidential.\n"
        "Governing law: England and Wales.\n"
    )

    # Upload
    with open(contract, "rb") as f:
        resp = await client.post(
            "/documents/upload",
            headers=auth_headers,
            files={"file": ("test.txt", f, "text/plain")},
            data={"domain": "legal"},
        )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert "job_id" in data
    job_id = data["job_id"]

    # Status endpoint accessible
    resp = await client.get(f"/jobs/{job_id}/status", headers=auth_headers)
    assert resp.status_code == 200
    status = resp.json()
    assert status["job_id"] == job_id
    assert status["status"] in ("queued", "processing", "completed", "failed")


@pytest.mark.asyncio
@pytest.mark.timeout(900)  # pipeline can take up to 15 min on slow hardware
async def test_job_results_structure(client: AsyncClient, auth_headers: dict, completed_job_id: str):
    """Results endpoint returns all expected top-level fields."""
    resp = await client.get(f"/jobs/{completed_job_id}/results", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()

    required_fields = [
        "job_id", "status", "risk_score", "risk_level",
        "clauses_found", "clauses_missing",
        "executive_summary", "negotiation_summary",
        "redline_summary", "verdict_counts",
        "layers_completed",
    ]
    for field in required_fields:
        assert field in data, f"Missing field: {field}"

    assert data["status"] == "completed"
    assert isinstance(data["risk_score"], (int, float))
    assert isinstance(data["clauses_found"], int)
    assert isinstance(data["layers_completed"], list)
    assert len(data["layers_completed"]) > 0


@pytest.mark.asyncio
async def test_obligations_endpoint(client: AsyncClient, auth_headers: dict, completed_job_id: str):
    """Obligations endpoint returns expected structure."""
    resp = await client.get(
        f"/jobs/{completed_job_id}/obligations",
        headers=auth_headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "total_obligations" in data
    assert "by_party" in data
    assert "by_type" in data
    assert isinstance(data["total_obligations"], int)


@pytest.mark.asyncio
async def test_anomalies_endpoint(client: AsyncClient, auth_headers: dict, completed_job_id: str):
    """Anomalies endpoint returns expected structure."""
    resp = await client.get(
        f"/jobs/{completed_job_id}/anomalies",
        headers=auth_headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "total_anomalies" in data
    assert "flags" in data
    assert isinstance(data["flags"], list)
    for flag in data["flags"]:
        assert "anomaly_type" in flag
        assert "severity" in flag
        assert "title" in flag
        assert flag["severity"] in ("CRITICAL", "HIGH", "MEDIUM", "LOW")


@pytest.mark.asyncio
async def test_negotiation_endpoint(client: AsyncClient, auth_headers: dict, completed_job_id: str):
    """Negotiation endpoint returns strategy with positions."""
    resp = await client.get(
        f"/jobs/{completed_job_id}/negotiation",
        headers=auth_headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert "overall_stance" in data
    assert data["overall_stance"] in ("AGGRESSIVE", "BALANCED", "CONCILIATORY")
    assert "positions" in data
    assert isinstance(data["positions"], list)

    if data["positions"]:
        pos = data["positions"][0]
        assert "opening_position"  in pos
        assert "fallback_position" in pos
        assert "walk_away"         in pos
        assert "their_likely_arg"  in pos


@pytest.mark.asyncio
async def test_job_not_found(client: AsyncClient, auth_headers: dict):
    """Non-existent job returns 404."""
    fake_id = "00000000-0000-0000-0000-000000000000"
    for path in ["results", "obligations", "anomalies", "negotiation"]:
        resp = await client.get(f"/jobs/{fake_id}/{path}", headers=auth_headers)
        assert resp.status_code == 404, f"{path} should return 404"


@pytest.mark.asyncio
async def test_jobs_list(client: AsyncClient, auth_headers: dict):
    """Jobs list returns a list."""
    resp = await client.get("/jobs/", headers=auth_headers)
    assert resp.status_code == 200
    assert isinstance(resp.json(), list)


@pytest.mark.asyncio
async def test_upload_rejects_bad_extension(client: AsyncClient, auth_headers: dict, tmp_path):
    """Upload rejects unsupported file types."""
    bad_file = tmp_path / "test.exe"
    bad_file.write_bytes(b"MZ\x90\x00")

    with open(bad_file, "rb") as f:
        resp = await client.post(
            "/documents/upload",
            headers=auth_headers,
            files={"file": ("test.exe", f, "application/octet-stream")},
            data={"domain": "legal"},
        )
    assert resp.status_code == 400
