"""PostgreSQL Row-Level Security (RLS) policy helpers and transaction-local tenant binding.

Defence in depth against a query that forgets its family filter, and nothing more:

* RLS is enabled but NOT forced, so the table owner (``dossiermd_app``, the role migrations
  and the regional backup's ``pg_dump`` run as) is never restricted. Forcing it made
  ``pg_dump`` fail for that owner while isolating nothing.
* A non-owner role without ``BYPASSRLS`` (``dossiermd_runtime``, which
  the database bootstrap script creates only when given ``DM_PG_RUNTIME_PASSWORD``) sees a
  row only when its ``family_id`` is in the transaction's ``app.allowed_family_ids``. With no
  list it sees nothing. There is no setting that turns the policy off.
* No shipped stack runs the api or worker as that role yet, so today the policy restricts
  nobody. And any role may set ``app.allowed_family_ids`` for itself, so the policy does not
  contain someone who can run SQL of their own choosing.

When ``app.db`` starts a PostgreSQL transaction with active family context (explicit
``with_rls_families(...)`` or unwrapped ``VaultKeyBundle``s on ``GrantRequestContext``), it
executes ``SELECT set_config('app.allowed_family_ids', :csv, true)`` scoped strictly to that
transaction (``is_local = true``).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import Session

TENANT_RLS_TABLES: tuple[str, ...] = (
    "measurements",
    "measurement_chunks",
    "documents",
    "lab_panels",
    "immunizations",
    "assessments",
    "inbound_messages",
    "vault_batches",
    "integration_dedup_ledger",
    "break_glass_grants",
)

_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_rls_families: ContextVar[frozenset[uuid.UUID] | None] = ContextVar("rls_families", default=None)


def _quote_ident(name: str) -> str:
    if not _IDENT_RE.fullmatch(name):
        raise ValueError(f"invalid SQL identifier: {name!r}")
    return f'"{name}"'


def build_rls_policy_sql(table_name: str, *, runtime_role: str = "PUBLIC") -> list[str]:
    """Return idempotent PostgreSQL DDL enabling (never forcing) RLS on ``table_name``.

    The policy denies unless the row's family is in ``app.allowed_family_ids``; an unset or
    empty list matches no row. It applies to every role except the table owner and roles
    with ``BYPASSRLS``. The table name is unqualified, resolved through ``search_path`` like
    every other migration statement, so the migrations also run in a non-``public`` schema.
    """
    tbl = _quote_ident(table_name)
    role = "PUBLIC" if runtime_role.upper() == "PUBLIC" else _quote_ident(runtime_role)
    policy_expr = (
        "(family_id::text = ANY(string_to_array("
        "COALESCE(current_setting('app.allowed_family_ids', true), ''), ',')))"
    )
    return [
        f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY",
        # The owner must keep reading every row: pg_dump runs as it (app/backup/regional.py).
        f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY",
        f"DROP POLICY IF EXISTS tenant_family_isolation ON {tbl}",
        (
            f"CREATE POLICY tenant_family_isolation ON {tbl} "
            f"AS PERMISSIVE FOR ALL TO {role} "
            f"USING {policy_expr} WITH CHECK {policy_expr}"
        ),
    ]


@contextmanager
def with_rls_families(family_ids: Iterable[uuid.UUID]) -> Iterator[None]:
    """Explicitly bind allowed family UUIDs for PostgreSQL ``SET LOCAL app.allowed_family_ids``."""
    frozen = frozenset(family_ids)
    tok = _rls_families.set(frozen)
    try:
        yield
    finally:
        _rls_families.reset(tok)


def active_rls_family_ids() -> frozenset[uuid.UUID]:
    """Return active family IDs from explicit RLS scope or this request's VERIFIED bundles.

    A bundle counts only once the server unwrapped it itself or the key-commitment check passed
    it, and never after a refusal: an ``X-Vault-Grant`` is opened before any membership check,
    so its family id alone is the caller's claim, not scope.
    """
    explicit = _rls_families.get()
    if explicit is not None:
        return explicit
    from app.security.grant_context import _grant_ctx

    ctx = _grant_ctx.get()
    if ctx is None:
        return frozenset()
    return frozenset(
        fid
        for fid in ctx.bundles
        if (fid in ctx.installed or fid in ctx.checked) and fid not in ctx.rejected
    )


def bind_session_rls_context(session: Session, connection: Connection) -> None:
    """Stamp ``app.allowed_family_ids`` on a PostgreSQL transaction when tenant scope is active."""
    if connection.dialect.name != "postgresql":
        return
    fams = active_rls_family_ids() | set(session.info.get("rls_granted_families", ()))
    if not fams:
        return
    csv = ",".join(str(fid) for fid in sorted(fams))
    connection.execute(
        text("SELECT set_config('app.allowed_family_ids', :csv, true)"),
        {"csv": csv},
    )
    session.info["rls_allowed_family_ids"] = csv


async def grant_session_rls_family(session: AsyncSession, family_id: uuid.UUID) -> None:
    """Stamp ``app.allowed_family_ids`` mid-transaction on PostgreSQL."""
    granted: set[uuid.UUID] = set(session.info.get("rls_granted_families", ()))
    granted.add(family_id)
    session.info["rls_granted_families"] = granted
    bind = session.bind
    engine = bind.engine if isinstance(bind, AsyncConnection) else bind
    if engine is not None:
        if engine.dialect.name != "postgresql":
            return
    else:
        conn = await session.connection()
        if conn.dialect.name != "postgresql":
            return
    fams = active_rls_family_ids() | granted
    csv = ",".join(str(fid) for fid in sorted(fams))
    with session.no_autoflush:
        await session.execute(
            text("SELECT set_config('app.allowed_family_ids', :csv, true)"),
            {"csv": csv},
        )
    session.info["rls_allowed_family_ids"] = csv
