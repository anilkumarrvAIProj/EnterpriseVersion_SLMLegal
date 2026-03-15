"""
tests/test_auth.py
───────────────────
Verifies login, refresh, and /me endpoints.
Requires the admin user to exist in the database (created by seed_admin).
"""
import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_login_success(client: AsyncClient, admin_credentials):
    resp = await client.post("/auth/login", json=admin_credentials)
    assert resp.status_code == 200
    data = resp.json()
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["token_type"] == "bearer"


@pytest.mark.asyncio
async def test_login_wrong_password(client: AsyncClient, admin_credentials):
    creds = {**admin_credentials, "password": "wrong_password"}
    resp = await client.post("/auth/login", json=creds)
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_login_unknown_user(client: AsyncClient):
    resp = await client.post("/auth/login",
                             json={"username": "nobody@example.com", "password": "x"})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_me_requires_auth(client: AsyncClient):
    resp = await client.get("/auth/me")
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_me_returns_profile(client: AsyncClient, admin_credentials):
    # Login first
    login = await client.post("/auth/login", json=admin_credentials)
    token = login.json()["access_token"]

    # Call /me
    resp = await client.get("/auth/me",
                            headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200
    data = resp.json()
    assert data["email"] == admin_credentials["username"].lower()
    assert data["role"] == "super_admin"


@pytest.mark.asyncio
async def test_refresh_token(client: AsyncClient, admin_credentials):
    login = await client.post("/auth/login", json=admin_credentials)
    refresh_token = login.json()["refresh_token"]

    resp = await client.post("/auth/refresh",
                             json={"refresh_token": refresh_token})
    assert resp.status_code == 200
    assert "access_token" in resp.json()
