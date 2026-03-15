"""
app/worker/db.py
─────────────────
Synchronous SQLAlchemy session for use inside Celery tasks.

WHY: Celery workers are synchronous. Using the async engine with
asyncio.new_event_loop() per task causes "Future attached to a
different loop" errors with asyncpg.

This module provides a plain psycopg2-based sync engine that works
reliably inside Celery tasks. The async engine in database.py is
still used by FastAPI.
"""
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session

from app.config import settings

# Convert asyncpg URL to psycopg2 URL
# postgresql+asyncpg://... → postgresql+psycopg2://...
_sync_url = settings.database_url.replace(
    "postgresql+asyncpg://",
    "postgresql+psycopg2://"
)

_sync_engine = create_engine(
    _sync_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)

SyncSessionLocal = sessionmaker(
    bind=_sync_engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


@contextmanager
def get_sync_db() -> Session:
    """
    Context manager for sync DB sessions in Celery tasks.

    Usage:
        with get_sync_db() as db:
            db.query(Job).filter(Job.id == job_id).first()
    """
    session = SyncSessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
