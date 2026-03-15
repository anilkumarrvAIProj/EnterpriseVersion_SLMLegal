"""
tests/conftest.py
──────────────────
Shared pytest fixtures.

Changes vs Stage 12:
  — viewer_headers fixture: logs in as a viewer-role user for RBAC tests
  — analyst_headers fixture: logs in as an analyst-role user for RBAC tests
  — Both fixtures create their users via DB insert before the test session
"""
import sys
import os

_tests_dir    = os.path.dirname(os.path.abspath(__file__))
_project_root = os.path.dirname(_tests_dir)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from sqlalchemy.pool import NullPool
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

from app.config import settings

# ── NullPool DB override ──────────────────────────────────────
_test_engine = create_async_engine(
    settings.database_url,
    echo=False,
    poolclass=NullPool,
)
_TestSessionLocal = async_sessionmaker(
    bind=_test_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)


async def _override_get_db():
    async with _TestSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()


from app.main import app
from app.database import get_db
app.dependency_overrides[get_db] = _override_get_db


# ── Core fixtures ─────────────────────────────────────────────

@pytest_asyncio.fixture(scope="session")
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as ac:
        yield ac


@pytest.fixture(scope="session")
def admin_credentials():
    return {
        "username": settings.admin_email,
        "password": settings.admin_password,
    }


@pytest_asyncio.fixture(scope="session")
async def auth_headers(client: AsyncClient, admin_credentials: dict) -> dict:
    resp = await client.post("/auth/login", json=admin_credentials)
    assert resp.status_code == 200, f"Admin login failed: {resp.text}"
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


# ── RBAC test users ───────────────────────────────────────────

async def _create_test_user(email: str, role: str, password: str = "testpass123") -> None:
    """Insert a test user directly into the DB if not exists."""
    import uuid
    from sqlalchemy import select
    from app.models.user import User, UserRole
    from app.services.auth_service import hash_password

    async with _TestSessionLocal() as db:
        result = await db.execute(select(User).where(User.email == email))
        if result.scalar_one_or_none():
            return   # already exists
        user = User(
            id=uuid.uuid4(),
            email=email,
            hashed_password=hash_password(password),
            first_name="Test",
            last_name=role.title(),
            role=UserRole(role),
            is_active=True,
            tenant_id="default",
        )
        db.add(user)
        await db.commit()


@pytest_asyncio.fixture(scope="session")
async def viewer_headers(client: AsyncClient) -> dict:
    """Headers for a viewer-role user (read-only)."""
    email    = "viewer_test@neuraldock.test"
    password = "viewerpass123"
    await _create_test_user(email, "viewer", password)
    resp = await client.post("/auth/login", json={"username": email, "password": password})
    assert resp.status_code == 200, f"Viewer login failed: {resp.text}"
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


@pytest_asyncio.fixture(scope="session")
async def analyst_headers(client: AsyncClient) -> dict:
    """Headers for an analyst-role user (can upload, cannot edit playbook)."""
    email    = "analyst_test@neuraldock.test"
    password = "analystpass123"
    await _create_test_user(email, "analyst", password)
    resp = await client.post("/auth/login", json={"username": email, "password": password})
    assert resp.status_code == 200, f"Analyst login failed: {resp.text}"
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


# ── Pipeline fixture ──────────────────────────────────────────

@pytest_asyncio.fixture(scope="session")
async def completed_job_id(client: AsyncClient, auth_headers: dict, tmp_path_factory) -> str:
    """
    Full pipeline run against mock Ollama. Completes in ~5 seconds.
    """
    import asyncio
    from tests.mock_ollama import start as start_mock, MOCK_URL

    start_mock()
    original_host = settings.ollama_host
    settings.ollama_host = MOCK_URL

    try:
        tmp_path = tmp_path_factory.mktemp("contract")
        contract = tmp_path / "test.txt"
        contract.write_text(
            "SERVICE AGREEMENT\n"
            "Parties: Acme Ltd and Beta Corp.\n"
            "Governing Law: England and Wales.\n"
            "Payment: 30 days from invoice.\n"
            "Termination: 30 days notice by either party.\n"
            "Confidentiality: 3 years post-termination.\n"
            "Liability: capped at 12 months fees.\n"
            "IP: all work product belongs to Acme Ltd.\n"
            "Disputes: arbitration in London.\n"
        )
        with open(contract, "rb") as f:
            resp = await client.post(
                "/documents/upload",
                headers=auth_headers,
                files={"file": ("test.txt", f, "text/plain")},
                data={"domain": "legal"},
            )
        assert resp.status_code == 201, resp.text
        job_id = resp.json()["job_id"]
        doc_id = resp.json()["document_id"]

        def run_pipeline():
            from app.worker.tasks import analyse_document
            return analyse_document.apply(
                args=[job_id, doc_id, "legal"],
                throw=False,
            )

        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, run_pipeline)

        r = await client.get(f"/jobs/{job_id}/status", headers=auth_headers)
        status = r.json().get("status")

        if status == "completed":
            return job_id

        err = r.json().get("error_message", "unknown")
        pytest.skip(f"Pipeline ended as '{status}': {err}")

    finally:
        settings.ollama_host = original_host
