"""One-time CLI to bootstrap an initial administrator from environment variables."""

import asyncio
import re
import sys

from pydantic import EmailStr, TypeAdapter, ValidationError

from app.core.config import get_settings
from app.core.security import hash_password
from app.db.session import build_async_engine, build_session_factory
from app.models.user import UserRole
from app.repositories.user_repository import UserRepository


async def bootstrap_admin() -> int:
    """Create the initial administrator using INITIAL_ADMIN_* environment variables."""
    settings = get_settings()
    raw_email = (settings.initial_admin_email or "").strip().lower()
    raw_full_name = " ".join((settings.initial_admin_full_name or "Platform Administrator").split())
    raw_password = (
        settings.initial_admin_password.get_secret_value()
        if settings.initial_admin_password
        else ""
    )

    if not raw_email or not raw_password:
        print(
            "ERROR: INITIAL_ADMIN_EMAIL and INITIAL_ADMIN_PASSWORD must be set in environment.",
            file=sys.stderr,
        )
        return 1

    try:
        email = str(TypeAdapter(EmailStr).validate_python(raw_email))
    except ValidationError:
        print("ERROR: INITIAL_ADMIN_EMAIL is not a valid email address.", file=sys.stderr)
        return 1

    if "CHANGE_ME" in raw_password or len(raw_password) < 8:
        print(
            "ERROR: INITIAL_ADMIN_PASSWORD must be at least 8 characters and not a placeholder.",
            file=sys.stderr,
        )
        return 1

    if not re.search(r"[A-Za-z]", raw_password) or not re.search(r"\d", raw_password):
        print(
            "ERROR: INITIAL_ADMIN_PASSWORD must contain at least one letter and one digit.",
            file=sys.stderr,
        )
        return 1

    engine = build_async_engine(settings)
    session_factory = build_session_factory(engine)
    try:
        async with session_factory() as db:
            repo = UserRepository(db)
            existing = await repo.get_by_email(email)
            if existing is not None:
                if existing.role == UserRole.ADMIN:
                    print(f"Administrator already exists for {email}; no changes made.")
                    return 0
                print(
                    f"ERROR: Account {email} already exists with role '{existing.role.value}'. "
                    "Refusing automatic role escalation.",
                    file=sys.stderr,
                )
                return 1

            user = await repo.create(
                email=email,
                full_name=raw_full_name,
                hashed_password=hash_password(raw_password),
                role=UserRole.ADMIN,
                is_active=True,
            )
            await db.commit()
            print(f"Created initial administrator account: {user.email} (id={user.id})")
            return 0
    finally:
        await engine.dispose()


def main() -> None:
    """CLI entrypoint."""
    raise SystemExit(asyncio.run(bootstrap_admin()))


if __name__ == "__main__":
    main()
