"""
tests/test_documents.py
────────────────────────
Verifies document upload and retrieval.
"""
import io
import pytest
from httpx import AsyncClient


async def _get_token(client, admin_credentials) -> str:
    resp = await client.post("/auth/login", json=admin_credentials)
    return resp.json()["access_token"]


@pytest.mark.asyncio
async def test_upload_requires_auth(client: AsyncClient):
    resp = await client.post("/documents/upload")
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_upload_invalid_extension(client: AsyncClient, admin_credentials):
    token = await _get_token(client, admin_credentials)
    resp = await client.post(
        "/documents/upload",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("test.exe", b"fake content", "application/octet-stream")},
    )
    assert resp.status_code == 400
    assert "not allowed" in resp.json()["detail"].lower()


@pytest.mark.asyncio
async def test_upload_txt_succeeds(client: AsyncClient, admin_credentials):
    token = await _get_token(client, admin_credentials)

    fake_contract = b"This is a test contract. Limitation of Liability: capped at 3 months."
    resp = await client.post(
        "/documents/upload",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("contract.txt", fake_contract, "text/plain")},
        data={"domain": "legal"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert "document_id" in data
    assert "job_id" in data
    assert data["status"] == "queued"
    return data


@pytest.mark.asyncio
async def test_get_document(client: AsyncClient, admin_credentials):
    token = await _get_token(client, admin_credentials)

    # Upload first
    fake_contract = b"Test contract content for retrieval test."
    upload_resp = await client.post(
        "/documents/upload",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": ("test_contract.txt", fake_contract, "text/plain")},
        data={"domain": "legal"},
    )
    doc_id = upload_resp.json()["document_id"]

    # Retrieve
    resp = await client.get(
        f"/documents/{doc_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["document_id"] == doc_id
    assert data["original_filename"] == "test_contract.txt"


@pytest.mark.asyncio
async def test_get_document_not_found(client: AsyncClient, admin_credentials):
    token = await _get_token(client, admin_credentials)
    resp = await client.get(
        "/documents/00000000-0000-0000-0000-000000000000",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 404
