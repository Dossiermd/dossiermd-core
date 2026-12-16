"""Password hashing using Argon2id."""

from __future__ import annotations

from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.services.cost_admission import run_kdf

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


async def hash_password_async(
    password: str, *, family_id: UUID | None = None, family_engine: AsyncEngine | None = None
) -> str:
    """Argon2id hash off the event loop (argon2-cffi releases the GIL).

    Use this in async request handlers — a 64 MiB KDF inline on the loop stalls
    every other in-flight request for its full duration."""
    return await run_kdf(
        lambda: hash_password(password), family_id=family_id, family_engine=family_engine
    )


async def verify_password_async(
    password: str,
    stored_hash: str,
    *,
    family_id: UUID | None = None,
    family_engine: AsyncEngine | None = None,
) -> bool:
    """Argon2id verify off the event loop — see :func:`hash_password_async`."""
    return await run_kdf(
        lambda: verify_password(password, stored_hash),
        family_id=family_id,
        family_engine=family_engine,
    )


def needs_rehash(stored_hash: str) -> bool:
    """True if the hash was made with outdated parameters and should be upgraded."""
    return _hasher.check_needs_rehash(stored_hash)
