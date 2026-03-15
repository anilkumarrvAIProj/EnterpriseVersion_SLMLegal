"""
app/scripts/seed_admin.py
──────────────────────────
Creates the admin user on first startup if they don't exist.
Reads credentials from .env (ADMIN_EMAIL, ADMIN_PASSWORD).
Run via: python -m app.scripts.seed_admin
"""
import asyncio
import sys

from sqlalchemy import select

from app.config import settings
from app.database import AsyncSessionLocal
from app.models.user import User, UserRole
from app.services.auth_service import hash_password


async def seed() -> None:
    async with AsyncSessionLocal() as db:
        # Check if admin already exists
        result = await db.execute(
            select(User).where(User.email == settings.admin_email.lower())
        )
        existing = result.scalar_one_or_none()

        if existing:
            print(f"[seed_admin] Admin user already exists: {settings.admin_email}")
            return

        admin = User(
            email=settings.admin_email.lower(),
            hashed_password=hash_password(settings.admin_password),
            first_name=settings.admin_first_name,
            last_name=settings.admin_last_name,
            role=UserRole.super_admin,
            is_active=True,
            tenant_id="default",
        )
        db.add(admin)
        await db.commit()
        print(f"[seed_admin] Created admin user: {settings.admin_email}")


if __name__ == "__main__":
    asyncio.run(seed())
