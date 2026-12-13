"""Seed the five local demo users (`viewer`, `engineer`, `approver1`, `approver2`, `admin`).

Run via `make seed` or:

    uv run --frozen python scripts/seed_users.py
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from datapulse_api.auth import UserRole, hash_password
from datapulse_core.db.session import create_db_engine, create_session_factory, session_scope
from datapulse_core.db.tables import User
from datapulse_core.settings import load_settings


@dataclass(frozen=True, slots=True)
class DemoUserSpec:
    """Definition of one local demo account."""

    username: str
    email: str
    display_name: str
    role: UserRole
    password: str


DEMO_USERS: tuple[DemoUserSpec, ...] = (
    DemoUserSpec("viewer", "viewer@datapulse.local", "Demo Viewer", "viewer", "viewer-demo-pass"),
    DemoUserSpec(
        "engineer", "engineer@datapulse.local", "Demo Engineer", "engineer", "engineer-demo-pass"
    ),
    DemoUserSpec(
        "approver1",
        "approver1@datapulse.local",
        "Demo Approver 1",
        "approver",
        "approver1-demo-pass",
    ),
    DemoUserSpec(
        "approver2",
        "approver2@datapulse.local",
        "Demo Approver 2",
        "approver",
        "approver2-demo-pass",
    ),
    DemoUserSpec("admin", "admin@datapulse.local", "Demo Admin", "admin", "admin-demo-pass"),
)


def seed_demo_users(session: Session) -> list[str]:
    """Idempotently create or update the five demo users and return their emails."""
    emails: list[str] = []
    for spec in DEMO_USERS:
        existing = session.scalar(select(User).where(User.email == spec.email))
        if existing is None:
            session.add(
                User(
                    email=spec.email,
                    display_name=spec.display_name,
                    role=spec.role,
                    password_hash=hash_password(spec.password),
                    is_active=True,
                )
            )
        else:
            existing.display_name = spec.display_name
            existing.role = spec.role
            existing.is_active = True
        emails.append(spec.email)
    session.flush()
    return emails


def main() -> int:
    settings = load_settings()
    engine = create_db_engine(settings.db_url)
    try:
        factory = create_session_factory(engine)
        with session_scope(factory) as session:
            emails = seed_demo_users(session)
        print(f"Seeded {len(emails)} demo users: {', '.join(emails)}")
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
