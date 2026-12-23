"""Operator provisioning and offline recovery for the CLI.

The only ways to create an operator or mint an enrollment capability. Every command:

* hashes the password (password policy screening first) BEFORE any lock;
* creates the private enrollment file (exclusive, no-follow, 0600, in a private parent
  directory) BEFORE the transaction, writes and fsyncs the one-use capability before the
  commit, and removes the file on any failure, so a secret is never printed or logged;
* never prints an email address, password or capability.

``create-admin`` is the first-operator bootstrap (one-shot marker); later operators need
``--offline-recovery --reason-code operator_recovery``. ``issue-admin-enrollment`` serves an
existing factorless operator (self-hosted upgrade). ``reset-admin-factor`` is the audited
offline factor reset: it removes the passkey, revokes every session, challenge, capability
and receipt, advances the operator's version and mints a fresh capability. There is no
email, TOTP or password-only operator recovery.
"""

from __future__ import annotations

import argparse
import getpass
import os
import stat
import sys
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

import app.db as appdb
from app.audit.log import record_audit
from app.models.admin_security import AdminWebauthnCredential
from app.models.admin_user import AdminRole, AdminUser
from app.models.audit import ActorType, AuditAction
from app.security.password_policy import PasswordPolicyError, validate_new_password
from app.security.passwords import hash_password_async
from app.services.admin_bootstrap import provision_admin_locked
from app.services.admin_factors import CAPABILITY_SECONDS, issue_enrollment_locked
from app.services.admin_sessions import (
    lock_operator,
    record_operator_notice_locked,
    revoke_operator_sessions_locked,
)

_PASSWORD_FILE_LIMIT = 4096
_CLI_ACTOR = "operator-cli"


class OperatorCliError(Exception):
    """A fixed, secret-free refusal printed to stderr (exit 1)."""


def _fail(message: str) -> OperatorCliError:
    return OperatorCliError(message)


def _private_parent(path: Path) -> None:
    parent = path.parent if str(path.parent) else Path(".")
    try:
        info = parent.stat()
    except OSError:
        raise _fail("the enrollment file's directory does not exist") from None
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    ):
        raise _fail("the enrollment file's directory must be private to this user")


def create_enrollment_file(raw: str) -> tuple[Path, int]:
    """Exclusive, no-follow, 0600 creation in a private directory. Never overwrites."""
    path = Path(raw)
    _private_parent(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        raise _fail("the enrollment file already exists; choose a new path") from None
    except OSError:
        raise _fail("the enrollment file could not be created") from None
    return path, fd


def _discard(path: Path, fd: int | None) -> None:
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    try:
        path.unlink()
    except OSError:
        pass


def read_password(args: argparse.Namespace) -> str:
    """Interactive prompt (confirmed) or a private ``--password-file``; never argv/env."""
    if args.password_file:
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(args.password_file, flags)
        except OSError:
            raise _fail("the password file could not be opened") from None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise _fail("the password file must be a regular file private to this user")
            data = os.read(fd, _PASSWORD_FILE_LIMIT + 1)
        finally:
            os.close(fd)
        if len(data) > _PASSWORD_FILE_LIMIT:
            raise _fail("the password file is too large")
        try:
            return data.decode("utf-8").removesuffix("\n").removesuffix("\r")
        except UnicodeDecodeError:
            raise _fail("the password file is not UTF-8 text") from None
    first = getpass.getpass("Operator password (min 12 chars): ")
    if getpass.getpass("Repeat the password: ") != first:
        raise _fail("the passwords do not match")
    return first


async def _with_enrollment_file(
    raw_path: str, work: Callable[[AsyncSession], Awaitable[str | None]]
) -> bool:
    """Run ``work`` in one transaction; write its capability (if any) before the commit."""
    path, fd = create_enrollment_file(raw_path)
    try:
        async with appdb.SessionLocal() as session:  # late-bound, like the worker jobs
            capability = await work(session)
            if capability is not None:
                os.write(fd, (capability + "\n").encode())
                os.fsync(fd)
            await session.commit()
    except BaseException:
        _discard(path, fd)
        raise
    os.close(fd)
    if capability is None:
        _discard(path, None)
        return False
    return True


async def create_admin(args: argparse.Namespace) -> None:
    email = args.email.strip().lower()
    # Recovery keeps the stored role, activation and name unless they are passed.
    requested_role = AdminRole(args.role) if args.role else None
    activate = bool(getattr(args, "activate", False))
    display_name = (args.name or email).strip() or email
    if args.offline_recovery and args.reason_code != "operator_recovery":
        raise _fail("--offline-recovery requires --reason-code operator_recovery")
    password = read_password(args)
    try:
        validate_new_password(password, email=email, display_name=display_name)
    except PasswordPolicyError as exc:
        raise _fail(f"the password does not meet the policy ({exc})") from None
    password_hash = await hash_password_async(password)
    now = datetime.now(UTC)

    outcome: dict[str, str] = {}

    async def work(session: AsyncSession) -> str | None:
        existing = await session.scalar(select(AdminUser.id).where(AdminUser.email == email))
        if existing is None:
            if requested_role is None and args.offline_recovery:
                raise _fail("--role is required to create a new operator")
            role = requested_role or AdminRole.super_admin  # the first operator's only role
            try:
                admin = await provision_admin_locked(
                    session,
                    email=email,
                    password_hash=password_hash,
                    display_name=display_name,
                    role=role,
                    now=now,
                    require_first=not args.offline_recovery,
                )
            except ValueError as exc:
                raise _fail(_PROVISION_REFUSALS.get(str(exc), "operator not created")) from None
            outcome["role"] = admin.role.value
            return await issue_enrollment_locked(session, admin=admin, now=now)
        if not args.offline_recovery:
            raise _fail(
                "an operator already exists; deliberate recovery needs "
                "--offline-recovery --reason-code operator_recovery"
            )
        recovered = await lock_operator(session, existing)
        if recovered is None:
            raise _fail("the operator changed during recovery; run the command again")
        admin = recovered
        role_changed = requested_role is not None and requested_role != admin.role
        admin.password_hash = password_hash
        if requested_role is not None:
            admin.role = requested_role
        if activate:
            admin.is_active = True
        if args.name:
            admin.display_name = display_name
        await revoke_operator_sessions_locked(
            session, admin=admin, now=now, reason="offline_recovery", bump_version=True
        )
        if role_changed:
            await record_operator_notice_locked(
                session,
                admin_id=admin.id,
                session_id=None,
                kind="role_change",
                event_key=f"role_change:{uuid.uuid4()}",
                now=now,
            )
        await record_audit(
            session,
            actor_type=ActorType.system,
            actor_id=_CLI_ACTOR,
            action=AuditAction.admin_account_update,
            resource=str(admin.id),
            reason=(
                "offline_operator_recovery_role_change"
                if role_changed
                else "offline_operator_recovery"
            ),
        )
        outcome["role"] = admin.role.value
        if not admin.is_active:
            outcome["inactive"] = "1"
        enrolled = await session.scalar(
            select(AdminWebauthnCredential.id).where(
                AdminWebauthnCredential.admin_user_id == admin.id
            )
        )
        if enrolled or not admin.is_active:
            return None
        return await issue_enrollment_locked(session, admin=admin, now=now)

    wrote = await _with_enrollment_file(args.enrollment_file, work)
    if outcome.get("inactive"):
        print(
            "done; the password was reset, but the operator is still deactivated, so no "
            "enrollment code was issued (pass --activate to re-enable them).",
            file=sys.stderr,
        )
    else:
        _report(wrote)
    print(f"The operator's role is {outcome['role']}.", file=sys.stderr)


async def issue_admin_enrollment(args: argparse.Namespace) -> None:
    admin_id = _admin_id(args.admin_id)
    now = datetime.now(UTC)

    async def work(session: AsyncSession) -> str | None:
        admin = await lock_operator(session, admin_id)
        if admin is None:
            raise _fail("no such operator")
        try:
            return await issue_enrollment_locked(session, admin=admin, now=now)
        except ValueError:
            raise _fail(
                "this operator is inactive or already has a passkey "
                "(use reset-admin-factor for a lost passkey)"
            ) from None

    _report(await _with_enrollment_file(args.enrollment_file, work))


async def reset_operator_factor_locked(
    session: AsyncSession, *, admin_id: uuid.UUID, now: datetime
) -> str:
    """The audited offline factor reset in the caller's transaction (no commit): under the
    operator lock, delete the passkeys, revoke every chain and pending proof with one
    version bump, write the notice and audit row, and mint a fresh enrollment capability."""
    admin = await lock_operator(session, admin_id)
    if admin is None or not admin.is_active:
        raise _fail("no such active operator")
    await session.execute(
        delete(AdminWebauthnCredential).where(AdminWebauthnCredential.admin_user_id == admin.id)
    )
    await revoke_operator_sessions_locked(
        session, admin=admin, now=now, reason="factor_reset", bump_version=True
    )
    await record_operator_notice_locked(
        session,
        admin_id=admin.id,
        session_id=None,
        kind="factor_reset",
        event_key=f"factor_reset:{uuid.uuid4()}",
        now=now,
    )
    await record_audit(
        session,
        actor_type=ActorType.system,
        actor_id=_CLI_ACTOR,
        action=AuditAction.admin_account_update,
        resource=str(admin.id),
        reason="offline_factor_reset",
    )
    return await issue_enrollment_locked(session, admin=admin, now=now)


async def reset_admin_factor(args: argparse.Namespace) -> None:
    admin_id = _admin_id(args.admin_id)
    now = datetime.now(UTC)

    async def work(session: AsyncSession) -> str | None:
        return await reset_operator_factor_locked(session, admin_id=admin_id, now=now)

    _report(await _with_enrollment_file(args.enrollment_file, work))


async def invalidate_operator_auth(args: argparse.Namespace) -> None:
    """After a whole-database restore only: revoke restored operator sessions, receipts,
    challenges and capabilities, and unpair phones (passkeys are kept). Idempotent;
    prints counts only."""
    if not args.after_db_restore:
        raise _fail("this command runs only with --after-db-restore")
    from app.services.admin_sessions import invalidate_restored_operator_auth_locked

    async with appdb.SessionLocal() as session:
        count = await invalidate_restored_operator_auth_locked(session, now=datetime.now(UTC))
    print(
        f"done; invalidated restored operator authority for {count} operator(s).",
        file=sys.stderr,
    )


_PROVISION_REFUSALS = {
    "bootstrap_consumed": (
        "the first operator was already created; a later operator needs "
        "--offline-recovery --reason-code operator_recovery"
    ),
    "first_operator_role": "the first operator must be a super_admin",
    "bootstrap_marker_invalid": "the operator bootstrap marker is unreadable; refusing",
    "operator_exists": "an operator with this email already exists",
}


def _admin_id(raw: str) -> uuid.UUID:
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise _fail("--admin-id must be an operator UUID") from None


def _report(wrote: bool) -> None:
    minutes = CAPABILITY_SECONDS // 60
    if wrote:
        print(
            f"done; a one-use enrollment code was written to the enrollment file "
            f"(valid {minutes} minutes). Enter it in the operator console, then destroy the file.",
            file=sys.stderr,
        )
    else:
        print(
            "done; the operator already has a passkey, so no enrollment code was issued.",
            file=sys.stderr,
        )


def add_parsers(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Register create-admin, issue-admin-enrollment and reset-admin-factor."""
    file_help = (
        "file holding the password (a private regular file, mode 0600); "
        "otherwise an interactive prompt. Never pass a password as an argument."
    )
    enrollment_help = (
        "path of a NEW file to receive the one-use enrollment code: created exclusively "
        "(mode 0600, never overwritten, symlinks refused) in a directory private to you"
    )
    create = sub.add_parser(
        "create-admin",
        help="create the first operator (one-shot), or a later one with --offline-recovery",
    )
    create.add_argument("--email", required=True)
    create.add_argument("--name", help="display name (default: email)")
    create.add_argument(
        "--role",
        choices=[r.value for r in AdminRole],
        default=None,
        help="operator role: required for a new operator under --offline-recovery; the first "
        "operator is always super_admin; recovery keeps the stored role unless this is passed",
    )
    create.add_argument(
        "--activate",
        action="store_true",
        help="with --offline-recovery: re-enable a deactivated operator (kept as is otherwise)",
    )
    create.add_argument("--password-file", help=file_help)
    create.add_argument("--enrollment-file", required=True, help=enrollment_help)
    create.add_argument(
        "--offline-recovery",
        action="store_true",
        help="deliberate audited provisioning/recovery after the first operator exists",
    )
    create.add_argument("--reason-code", choices=["operator_recovery"])

    issue = sub.add_parser(
        "issue-admin-enrollment",
        help="mint a one-use passkey enrollment code for an existing operator without one",
    )
    issue.add_argument("--admin-id", required=True, help="the operator's UUID")
    issue.add_argument("--enrollment-file", required=True, help=enrollment_help)

    reset = sub.add_parser(
        "reset-admin-factor",
        help="offline factor reset: remove the operator's passkey, end every session, "
        "and mint a new one-use enrollment code",
    )
    reset.add_argument("--admin-id", required=True, help="the operator's UUID")
    reset.add_argument("--enrollment-file", required=True, help=enrollment_help)
    reset.add_argument("--reason-code", required=True, choices=["lost_factor"])

    invalidate = sub.add_parser(
        "invalidate-operator-auth",
        help="after a whole-database restore: revoke restored operator sessions, step-up "
        "receipts, challenges and enrollment codes (run before reapply-erasures)",
    )
    invalidate.add_argument(
        "--after-db-restore",
        action="store_true",
        required=True,
        help="required: confirms this follows a database restore",
    )


COMMANDS = {
    "create-admin": create_admin,
    "issue-admin-enrollment": issue_admin_enrollment,
    "reset-admin-factor": reset_admin_factor,
    "invalidate-operator-auth": invalidate_operator_auth,
}
