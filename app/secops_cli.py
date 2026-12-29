"""``python -m app.cli secops``: the security console's actions from a shell.

The console depends on what an attack exhausts, so every action runs over the console's own service
functions, audited as ``worker:cli``. Output names records by id only: never an email, a raw address
or a hash. A console action refuses on a disabled instance as its route does, because a block made
there would refuse nobody and a test alert would mail on some later enable. ``after-restore`` is a
runbook step every install follows, so it runs either way.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Callable, Coroutine
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from functools import wraps
from http import HTTPStatus
from typing import Any, cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from redis.asyncio import Redis
from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import db
from app.audit.log import record_audit
from app.config import get_settings
from app.models.api_key import PersonalAccessToken
from app.models.audit import ActorType, AuditAction
from app.models.secops import SecopsAlert, SecopsEvent, SecopsMute, SecopsUnwrapHourly
from app.models.user import User
from app.schemas import normalize_email
from app.services.email import drain_spawned_emails
from app.services.secops import blocks, deadman, pseudonym, queries, response, state, views
from app.services.secops.actors import CLI_ACTOR
from app.services.secops.constants import BLOCK_DURATIONS, RESTORE_PAUSE_S
from app.services.secops.mutes import as_utc
from app.services.secops.response import NoticeOutcome
from app.services.secops.rules import TEST_RULE

Command = Callable[[argparse.Namespace], Coroutine[Any, Any, None]]

_HEX_KEY = re.compile(r"[0-9a-f]{64}")
_HASHED_ENTITIES = ("subject", "token")
_NOTICE_DRAIN_S = 30


def _refusals(command: Command) -> Command:
    """A service refusal prints its code, exit 1."""

    @wraps(command)
    async def run(args: argparse.Namespace) -> None:
        try:
            await command(args)
        except HTTPException as exc:
            print(f"error: {exc.detail}", file=sys.stderr)
            raise SystemExit(1) from None

    return run


def _action(command: Command) -> Command:
    """A console action: refuses while disabled."""

    @wraps(command)
    async def gated(args: argparse.Namespace) -> None:
        if not get_settings().secops_enabled:
            raise HTTPException(HTTPStatus.CONFLICT, "secops_disabled")
        await command(args)

    return _refusals(gated)


async def _finish_notice(outcome: NoticeOutcome) -> None:
    # `pending` leaves the send spawned, and asyncio.run would cancel it with the command's loop.
    await drain_spawned_emails(timeout=_NOTICE_DRAIN_S)
    if outcome != "pending":
        print(f"notice: {outcome}")
        return
    # The drain does not say how the send ended, and `pending` would outlive the only process
    # that could finish it.
    print("notice: unconfirmed")
    print("warning: the send's result is unknown; check delivery", file=sys.stderr)


async def status(args: argparse.Namespace) -> None:
    now = datetime.now(UTC)
    async with db.SessionLocal() as session:
        health = await queries.health(session, now=now)
        sensors = await queries.list_sensors(session, now=now)
        # No process_started: this process is seconds old, so a grace would hide the outage cron
        # is asking about.
        tick = await deadman.tick_status(session, now) if health.enabled else None
    stale = tick is not None and tick.stale

    if args.json:
        report = {
            "enabled": health.enabled,
            "tick_at": tick.tick_at.isoformat() if tick and tick.tick_at else None,
            "tick_age_seconds": tick.age_seconds if tick else None,
            "tick_stale": stale,
            "open_critical": health.open_critical,
            "open_high": health.open_high,
            "sensors": [
                {
                    "id": sensor.id,
                    "state": sensor.state,
                    "since": sensor.since.isoformat() if sensor.since else None,
                }
                for sensor in sensors.items
            ],
        }
        print(json.dumps(report, indent=2))
    else:
        print(f"enabled: {'yes' if health.enabled else 'no'}")
        if tick is not None:
            age = "never" if tick.age_seconds is None else f"{tick.age_seconds}s"
            print(f"tick age: {age}{' (stale)' if stale else ''}")
        print(f"open critical: {health.open_critical}")
        print(f"open high: {health.open_high}")
        for sensor in sensors.items:
            print(f"sensor {sensor.id}: {sensor.state}")
    if stale:
        raise SystemExit(1)


@_action
async def test_alert(args: argparse.Namespace) -> None:
    now = datetime.now(UTC)
    row = SecopsAlert(
        id=uuid4(),
        rule_id=TEST_RULE.id,
        category=TEST_RULE.category,
        severity=args.severity,
        mode=TEST_RULE.mode,
        state="open",
        entity_type="instance",
        entity_key="instance",
        occurrences=1,
        first_seen_at=now.replace(microsecond=0),
        last_seen_at=now,
        evidence={"observed": 1, "threshold": 1, "window_seconds": 0},
        notify_state="pending",
        key_id=pseudonym.key_id(),
    )
    alert_id = row.id
    async with db.SessionLocal() as session:
        session.add(row)
        await record_audit(
            session,
            actor_type=CLI_ACTOR.actor_type,
            actor_id=CLI_ACTOR.actor_id,
            action=AuditAction.secops_test_alert,
            resource=str(alert_id),
            reason=CLI_ACTOR.via,
        )
        try:
            await session.commit()
        except IntegrityError:
            # One active row per rule and key, so an unresolved test alert holds the slot.
            raise HTTPException(HTTPStatus.CONFLICT, "test_alert_active") from None
    print(f"test alert {alert_id} pending")


def _network_hash(args: argparse.Namespace) -> bytes:
    if args.network_key is not None:
        return bytes.fromhex(args.network_key)
    network, coarse = pseudonym.network_keys(args.ip)
    value = network if args.level == "network" else coarse
    if value is None:
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_ip")
    return value


@_action
async def block(args: argparse.Namespace) -> None:
    now = datetime.now(UTC)
    async with db.SessionLocal() as session:
        if args.alert_id is not None and await session.get(SecopsAlert, args.alert_id) is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, "alert_not_found")
        row = await blocks.create_block(
            session,
            level=args.level,
            network_hash=_network_hash(args),
            duration=args.duration,
            actor=CLI_ACTOR,
            alert_id=args.alert_id,
            now=now,
        )
        await session.commit()
        out = views.block_out(row, now)
    print(f"block {out.id} {out.level} {out.label} until {out.expires_at.isoformat()}")


@_action
async def unblock(args: argparse.Namespace) -> None:
    async with db.SessionLocal() as session:
        await blocks.lift_block(session, args.id, actor=CLI_ACTOR, now=datetime.now(UTC))
        await session.commit()
    print(f"block {args.id} lifted")


async def _user_id_for(session: AsyncSession, args: argparse.Namespace) -> UUID:
    if args.user_id is not None:
        return cast(UUID, args.user_id)
    user_id = await session.scalar(select(User.id).where(User.email == normalize_email(args.email)))
    if user_id is None:
        raise HTTPException(HTTPStatus.NOT_FOUND, "account_not_found")
    return user_id


@_action
async def secure_account(args: argparse.Namespace) -> None:
    now = datetime.now(UTC)
    async with db.SessionLocal() as session:
        user = await response.lock_user_for_response(session, await _user_id_for(session, args))
        secured = await response.secure_account_locked(
            session, user, actor=CLI_ACTOR, alert_id=None, now=now
        )
        await session.commit()
    print(
        f"account {secured.user_id} secured: {secured.tokens_revoked} tokens revoked, "
        f"{secured.passkeys_removed} passkeys removed"
    )
    # The same bounded client the mail budgets use: a shell has no pool, and an outage here is
    # swallowed by `after_secure` because the epoch comparison stays authoritative.
    async with Redis.from_url(
        get_settings().redis_url, socket_connect_timeout=0.5, socket_timeout=0.5
    ) as redis:
        planted = await response.after_secure(redis, secured)
    ended = {k: v for k, v in asdict(planted).items() if type(v) is int and v}
    print("also ended: " + (", ".join(f"{v} {k}" for k, v in ended.items()) or "nothing"))
    if planted.failed:
        print("warning: some links, schedules or grants could not be ended; check the account")
    if planted.emergency_changes is None:
        print("warning: could not list emergency access of other admins that this account changed")
    for change in planted.emergency_changes or ():
        print(
            f"left in place: emergency access {change.grant_id} of family {change.family_id}, "
            f"set up by another admin, changed {change.changed_at.isoformat()}, now {change.state}"
        )
    outcome = await response.send_notice(
        "secured_partial" if planted.failed else "secured",
        secured.email,
        user_id=secured.user_id,
        dedupe_id=f"secops-secured:{secured.user_id}:{now.isoformat()}",
    )
    await _finish_notice(outcome)


@_action
async def revoke_token(args: argparse.Namespace) -> None:
    async with db.SessionLocal() as session:
        row = await response.revoke_token_locked(
            session, args.token_id, actor=CLI_ACTOR, now=datetime.now(UTC)
        )
        user_id = row.user_id
        # The service locks only the token, so the owner's address is read here.
        email = await session.scalar(select(User.email).where(User.id == user_id))
        await session.commit()
    print(f"token {args.token_id} revoked")
    if email is None:
        return
    outcome = await response.send_notice(
        "token_revoked", email, user_id=user_id, dedupe_id=f"secops-token:{args.token_id}"
    )
    await _finish_notice(outcome)


async def _subject_of(
    session: AsyncSession, args: argparse.Namespace
) -> tuple[UUID | None, str | None]:
    """An address with no account is still a subject: failed sign-ins hash it."""
    if args.user_id is not None:
        email = await session.scalar(select(User.email).where(User.id == args.user_id))
        return args.user_id, normalize_email(email) if email else None
    email = normalize_email(args.email)
    if not email:
        # No term would match, and no term means every row in the table.
        raise HTTPException(HTTPStatus.UNPROCESSABLE_ENTITY, "invalid_email")
    return await session.scalar(select(User.id).where(User.email == email)), email


def _write_private(path: str, text: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        # An existing file would keep its own mode.
        raise HTTPException(HTTPStatus.CONFLICT, "out_exists") from None
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


async def _count(
    session: AsyncSession,
    model: type[SecopsEvent | SecopsAlert | SecopsMute | SecopsUnwrapHourly],
    *terms: ColumnElement[bool],
) -> int:
    return await session.scalar(select(func.count()).select_from(model).where(*terms)) or 0


def _naming(
    model: type[SecopsAlert | SecopsMute], keys: dict[str, list[str]]
) -> ColumnElement[bool]:
    return or_(
        *(
            and_(model.entity_type == entity_type, model.entity_key.in_(entity_keys))
            for entity_type, entity_keys in keys.items()
        )
    )


@_refusals
async def subject_report(args: argparse.Namespace) -> None:
    now = datetime.now(UTC)
    if os.path.lexists(args.out):
        raise HTTPException(HTTPStatus.CONFLICT, "out_exists")
    async with db.SessionLocal() as session:
        user_id, email = await _subject_of(session, args)
        subject = pseudonym.subject_hash(email) if email else None

        event_terms: list[ColumnElement[bool]] = []
        entity_keys: dict[str, list[str]] = {}
        if user_id is not None:
            event_terms.append(SecopsEvent.user_id == user_id)
            entity_keys["account"] = [str(user_id)]
            token_ids = await session.scalars(
                select(PersonalAccessToken.id).where(PersonalAccessToken.user_id == user_id)
            )
            entity_keys["token"] = [
                pseudonym.token_hash(str(token_id)).hex() for token_id in token_ids
            ]
        if subject is not None:
            event_terms.append(SecopsEvent.subject_hash == subject)
            entity_keys["subject"] = [subject.hex()]

        # The month is cut here and not in SQL, so both dialects agree on it.
        rows = await session.execute(
            select(SecopsEvent.bucket, SecopsEvent.kind, func.sum(SecopsEvent.count))
            .where(or_(*event_terms))
            .group_by(SecopsEvent.bucket, SecopsEvent.kind)
        )
        counts: Counter[tuple[str, str]] = Counter()
        for bucket, kind, total in rows:
            counts[as_utc(bucket).strftime("%Y-%m"), kind] += int(total)
        alerts = await _count(session, SecopsAlert, _naming(SecopsAlert, entity_keys))
        # Ended mutes count too: the row is held until the prune, and erasure deletes it.
        muted = await _count(session, SecopsMute, _naming(SecopsMute, entity_keys))
        unwrap_rows = (
            0
            if user_id is None
            else await _count(
                session,
                SecopsUnwrapHourly,
                SecopsUnwrapHourly.actor_type == ActorType.user.value,
                SecopsUnwrapHourly.actor_id == str(user_id),
            )
        )
        # A rotated secret changes every hash, so these cannot be matched to anyone. They are
        # counted for the whole instance: an empty report must not read as nothing being held.
        key = pseudonym.key_id()
        older = (
            await _count(
                session,
                SecopsEvent,
                SecopsEvent.key_id != key,
                SecopsEvent.subject_hash.is_not(None),
            )
            + await _count(
                session,
                SecopsAlert,
                SecopsAlert.key_id != key,
                SecopsAlert.entity_type.in_(_HASHED_ENTITIES),
            )
            + await _count(
                session,
                SecopsMute,
                SecopsMute.key_id != key,
                SecopsMute.entity_type.in_(_HASHED_ENTITIES),
            )
        )
        # Before the file: a view nobody recorded must not happen. No alert names this view and the
        # address stays out, so the resource is the account or nothing.
        await record_audit(
            session,
            actor_type=CLI_ACTOR.actor_type,
            actor_id=CLI_ACTOR.actor_id,
            action=AuditAction.secops_entity_view,
            resource=str(user_id) if user_id else None,
            reason="lookup_legal_request",
        )
        await session.commit()

    report: dict[str, Any] = {
        "generated_at": now.isoformat(),
        "events": [
            {"month": month, "kind": kind, "count": counts[month, kind]}
            for month, kind in sorted(counts)
        ],
        "alerts": alerts,
        "unwrap_rows": unwrap_rows,
        "mutes": muted,
        "rows_under_older_keys": older,
    }
    _write_private(args.out, json.dumps(report, indent=2))
    print(f"wrote {args.out}", file=sys.stderr)


async def mark_after_restore(session: AsyncSession, now: datetime) -> tuple[Any, datetime]:
    """Mark the restore and pause notifications; commits. Returns (last tick, paused until).
    Shared by ``after-restore`` and ``regional-restore``."""
    paused_until = now + timedelta(seconds=RESTORE_PAUSE_S)
    snapshot = (await state.read_tick(session)).get("last_tick_at")
    await state.write_restore(
        session, {"restored_at": now.isoformat(), "paused_until": paused_until.isoformat()}
    )
    await record_audit(
        session,
        actor_type=CLI_ACTOR.actor_type,
        actor_id=CLI_ACTOR.actor_id,
        action=AuditAction.secops_after_restore,
        reason="marked",
    )
    await session.commit()
    return snapshot, paused_until


async def after_restore(_args: argparse.Namespace) -> None:
    now = datetime.now(UTC)
    async with db.SessionLocal() as session:
        snapshot, paused_until = await mark_after_restore(session, now)
        live_blocks = await queries.response_view(session, now=now)
        rules = await queries.list_rules(session, now=now)

    print(f"snapshot: {snapshot or 'unknown'}")
    print(f"notifications paused until {paused_until.isoformat()}")
    print(f"active blocks: {len(live_blocks.items)}")
    for row in live_blocks.items:
        print(
            f"block {row.id} {row.level} {row.label} until {row.expires_at.isoformat()} "
            f"enforced={'yes' if row.enforced else 'no'}"
        )
    live_mutes = [mute for rule in rules.items for mute in rule.mutes]
    print(f"active mutes: {len(live_mutes)}")
    for mute in live_mutes:
        scope = (
            "whole rule"
            if mute.entity_key is None
            else views.entity_label(mute.entity_type or "instance", mute.entity_key)
        )
        print(
            f"mute {mute.id} {mute.rule_id} {scope} until {mute.expires_at.isoformat()} "
            f"enforced={'yes' if mute.enforced else 'no'}"
        )


def _network_key(value: str) -> str:
    key = value.lower()
    if not _HEX_KEY.fullmatch(key):
        raise argparse.ArgumentTypeError("must be 64 hex characters")
    return key


def _add_subject(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--email", help="hashed for matching, never printed")
    group.add_argument("--user-id", type=UUID, help="the account's UUID")


def add_parsers(sub: Any) -> None:
    parser = sub.add_parser(
        "secops", help="security operations, for when the console is out of reach"
    )
    commands = parser.add_subparsers(dest="secops_command", required=True)

    show = commands.add_parser(
        "status", help="exits 1 when enabled and the tick is stale or has never run"
    )
    show.add_argument("--json", action="store_true")

    test = commands.add_parser("test-alert", help="raise an alert to prove delivery works")
    test.add_argument("--severity", choices=["critical", "high"], default="critical")

    create = commands.add_parser("block", help="refuse a network for a limited time")
    create.add_argument("--level", required=True, choices=["network", "coarse"])
    target = create.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--network-key",
        type=_network_key,
        help="from an entity panel of this same level: a key does not carry across levels",
    )
    target.add_argument("--ip", help="hashed at --level and dropped")
    create.add_argument("--duration", required=True, choices=list(BLOCK_DURATIONS))
    create.add_argument("--alert-id", type=UUID, help="the alert that led to this block")

    lift = commands.add_parser("unblock", help="lift a block")
    lift.add_argument("--id", required=True, type=UUID)

    secure = commands.add_parser(
        "secure-account",
        help="end every session, token and passkey and invalidate the password",
    )
    _add_subject(secure)

    revoke = commands.add_parser("revoke-token", help="revoke one API token")
    revoke.add_argument("--token-id", required=True, type=UUID)

    report = commands.add_parser(
        "subject-report", help="write what monitoring holds on one person, as counts only"
    )
    _add_subject(report)
    report.add_argument(
        "--out", required=True, help="created private to you (mode 0600), never overwritten"
    )

    commands.add_parser(
        "after-restore",
        help="after a database restore: pause notifications and list active blocks and mutes",
    )


COMMANDS: dict[str, Command] = {
    "status": status,
    "test-alert": test_alert,
    "block": block,
    "unblock": unblock,
    "secure-account": secure_account,
    "revoke-token": revoke_token,
    "subject-report": subject_report,
    "after-restore": after_restore,
}
