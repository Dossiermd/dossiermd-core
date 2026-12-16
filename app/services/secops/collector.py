"""The per-process signal buffer. Hook sites call it, so it does no I/O and never raises."""

from __future__ import annotations

import enum
import json
import threading
import uuid
from collections.abc import MutableMapping
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from starlette.requests import Request

from app.config import get_settings
from app.extensions import decoys as extension_decoys
from app.extensions import extension_secops_attr_values
from app.services.secops import pseudonym, threat_ranges
from app.services.secops.constants import (
    ACTIVE_NOTES_CAP,
    FANOUT_CAP,
    HIGH_PRIORITY_RESERVE,
    NEW_KEYS_PER_DAY,
    NEW_KEYS_PER_MINUTE,
)
from app.services.secops.route_class import classify_route
from app.services.secops.signals import SIGNALS, RouteClass, SignalKind, SignalSpec

Scope = MutableMapping[str, Any]

_THREAT_CATEGORIES = frozenset({"account", "operator"})
_COLLAPSE = ("target_hash", "subject_hash")
_JUNK_TOKEN = ("token_hash",)
# Applied in order and cumulatively. Only the last step's row is free of budget, because its
# key is drawn from closed sets: kind, route class and attrs.
_DEGRADE_STEPS = (
    ("target_hash",),
    ("subject_hash",),
    ("network_hash", "coarse_hash"),
    ("user_id", "token_hash", "threat_tag"),
)
# Rotating networks would otherwise mint one row each. What is left is one key per decoy row.
_DECOY_DEGRADE_STEPS = (("target_hash", "network_hash", "coarse_hash"),)
# Only a successful credential or token proof reaches these, so a sprayer cannot spend the budget
# and then erase the account from them, and their floor rows grow with accounts, not networks.
_PROVEN_KINDS = frozenset(
    {
        SignalKind.RECOVERY_USED.value,
        SignalKind.RESET_COMPLETED.value,
        SignalKind.SESSION_NETWORK_CHANGE.value,
        SignalKind.TWOFA_FAILED.value,
    }
)

_SCOPE: ContextVar[Scope | None] = ContextVar("secops_scope", default=None)


@dataclass(slots=True)
class PendingEvent:
    bucket: datetime
    dedupe_key: bytes
    kind: str
    category: str
    first_seen_at: datetime
    last_seen_at: datetime
    key_id: str
    user_id: uuid.UUID | None = None
    admin_id: uuid.UUID | None = None
    subject_hash: bytes | None = None
    network_hash: bytes | None = None
    coarse_hash: bytes | None = None
    token_hash: bytes | None = None
    target_hash: bytes | None = None
    route_class: str | None = None
    threat_tag: str | None = None
    attrs: dict[str, Any] = field(default_factory=dict)
    count: int = 1
    source_audit_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class ActiveNote:
    network_hash: bytes
    coarse_hash: bytes | None
    user_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class CollectorHealth:
    buffered: int
    notes: int
    dropped: int
    degraded: int
    blind: int
    notes_dropped: int


@dataclass
class _State:
    buffer: dict[bytes, PendingEvent] = field(default_factory=dict)
    notes: set[ActiveNote] = field(default_factory=set)
    # Charged keys and when their bucket closes. A flush empties the buffer, not the row.
    charged: dict[bytes, int] = field(default_factory=dict)
    fanout: dict[tuple[str, object], set[tuple[bytes | None, ...]]] = field(default_factory=dict)
    # A rejected token's hash is the caller's own choice, so its cap lasts the day, not the minute.
    junk_fanout: dict[tuple[str, object], set[tuple[bytes | None, ...]]] = field(
        default_factory=dict
    )
    # Tor rows wait here: written beside the sign-ins of their hour, they would name them.
    held: dict[bytes, PendingEvent] = field(default_factory=dict)
    swapped_at: datetime | None = None
    landed_at: datetime | None = None
    minute: int = 0
    minute_keys: int = 0
    day: int = 0
    day_keys: int = 0
    dropped: int = 0
    degraded: int = 0
    blind: int = 0
    notes_dropped: int = 0
    unreported_degraded: bool = False
    unreported_blind: bool = False


# Reentrant because the exec tripwire's audit hook can fire on a thread already inside this lock:
# a finalizer or a signal handler runs anywhere, and a plain lock would hang the process there.
_lock = threading.RLock()
_state = _State()


def _now() -> datetime:
    return datetime.now(UTC)


def _is_decoy(row: PendingEvent) -> bool:
    # The decoys sit above this module and this runs under the lock, so nothing may be imported
    # or derived here. The flusher loads them, and a process with no flusher writes no rows.
    decoys = extension_decoys()
    if decoys is None or not decoys.loaded():
        return False
    return row.subject_hash in decoys.subject_hashes() or row.token_hash in decoys.token_hashes()


def _degrade_steps(row: PendingEvent) -> tuple[tuple[str, ...], ...]:
    # `db.decoy_credential` reads these hashes, and a replayed dump is what spends the budget.
    if _is_decoy(row):
        return _DECOY_DEGRADE_STEPS
    return _DEGRADE_STEPS[:-1] if row.kind in _PROVEN_KINDS else _DEGRADE_STEPS


def _floor(row: PendingEvent) -> tuple[str, ...]:
    return tuple(name for step in _degrade_steps(row) for name in step)


def _dedupe_key(row: PendingEvent) -> bytes:
    # Keyed because erasure nulls `user_id` and keeps this: a plain digest of the row would let
    # a database-only reader test a candidate account against it.
    parts = (
        row.kind,
        row.bucket.isoformat(),
        row.user_id,
        row.subject_hash,
        row.network_hash,
        row.coarse_hash,
        row.token_hash,
        row.target_hash,
        row.route_class,
        row.threat_tag,
        json.dumps(row.attrs, sort_keys=True),
    )
    message = bytearray(b"event-key\0")
    for part in parts:
        text = part.hex() if isinstance(part, bytes) else "" if part is None else str(part)
        message += text.encode() + b"\0"
    return pseudonym.mac(bytes(message))


def _bucket(now: datetime, seconds: int) -> datetime:
    stamp = int(now.timestamp())
    return datetime.fromtimestamp(stamp - stamp % seconds, UTC)


def _new_row(spec: SignalSpec, now: datetime, **identity: Any) -> PendingEvent:
    row = PendingEvent(
        bucket=_bucket(now, spec.bucket_seconds),
        dedupe_key=b"",
        kind=spec.kind.value,
        category=spec.category,
        first_seen_at=now.replace(microsecond=0),
        last_seen_at=now,
        key_id=pseudonym.key_id(),
        **identity,
    )
    row.dedupe_key = _dedupe_key(row)
    return row


def _clean_attrs(spec: SignalSpec, attrs: Any) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for name, supplied in (attrs or {}).items():
        allowed = spec.attrs.get(name)
        value = supplied.value if isinstance(supplied, enum.Enum) else supplied
        if allowed == "flag":
            if value in (0, 1):
                clean[name] = int(value)
        elif allowed is not None and isinstance(value, str) and value in allowed:
            clean[name] = value
        elif allowed is not None and isinstance(value, str):
            if value in extension_secops_attr_values(spec.kind.value, name):
                clean[name] = value
    return clean


def _client_ip(scope: Scope | None) -> tuple[str | None, bool]:
    """The verified address, and whether a request arrived without one."""
    if scope is None:
        return None, False
    # Imported here because ratelimit loads app.schemas, and hook sites must stay import-light.
    from app.services.ratelimit import client_identity

    identity = client_identity(Request(scope))
    return (identity.ip, False) if identity.verified else (None, True)


def _carries_capability(scope: Scope | None, route_class: str | None) -> bool:
    if route_class == RouteClass.public_link.value:
        return True
    if scope is None:
        return False
    return classify_route("GET", scope.get("path", "")) is RouteClass.public_link


def _known(key: bytes) -> bool:
    return key in _state.buffer or key in _state.charged


def _merge(row: PendingEvent, store: dict[bytes, PendingEvent] | None = None) -> None:
    store = _state.buffer if store is None else store
    held = store.get(row.dedupe_key)
    if held is None:
        store[row.dedupe_key] = row
        return
    held.count += row.count
    held.first_seen_at = min(held.first_seen_at, row.first_seen_at)
    held.last_seen_at = max(held.last_seen_at, row.last_seen_at)


def _strip(row: PendingEvent, names: tuple[str, ...]) -> bool:
    lost = [name for name in names if getattr(row, name) is not None]
    for name in lost:
        setattr(row, name, None)
    if lost:
        row.dedupe_key = _dedupe_key(row)
    return bool(lost)


def _charge(row: PendingEvent, spec: SignalSpec) -> None:
    _state.charged[row.dedupe_key] = int(row.bucket.timestamp()) + spec.bucket_seconds


def _note_degraded() -> None:
    _state.degraded += 1
    _state.unreported_degraded = True


def note_fault() -> None:
    """A wrapper around this module failed, where `emit`'s own guard cannot see it."""
    with _lock:
        _note_degraded()


def _roll_windows(now: datetime) -> None:
    stamp = int(now.timestamp())
    minute, day = stamp // 60, stamp // 86400
    if minute != _state.minute:
        _state.minute, _state.minute_keys = minute, 0
        _state.charged = {key: ends for key, ends in _state.charged.items() if ends > stamp}
        _state.fanout.clear()
    if day != _state.day:
        _state.day, _state.day_keys = day, 0
        _state.junk_fanout.clear()


def _has_budget(priority: str) -> bool:
    def room(limit: int, spent: int) -> bool:
        reserve = 0 if priority == "high" else int(limit * HIGH_PRIORITY_RESERVE)
        return spent < limit - reserve

    return room(NEW_KEYS_PER_MINUTE, _state.minute_keys) and room(NEW_KEYS_PER_DAY, _state.day_keys)


def _fanout_members(row: PendingEvent) -> tuple[str, ...]:
    # A rejected token's hash is the caller's own choice, so each one would be a new key.
    return _JUNK_TOKEN if row.kind == SignalKind.PAT_INVALID.value else _COLLAPSE


def _fanout_group(row: PendingEvent) -> tuple[str, object]:
    if row.kind == SignalKind.PAT_INVALID.value:
        return row.kind, row.network_hash
    return row.kind, row.user_id or row.token_hash or row.network_hash


def _fanout_value(row: PendingEvent) -> tuple[bytes | None, ...] | None:
    value = tuple(getattr(row, name) for name in _fanout_members(row))
    return None if all(part is None for part in value) else value


def _fanout_store(row: PendingEvent) -> dict[tuple[str, object], set[tuple[bytes | None, ...]]]:
    return _state.junk_fanout if row.kind == SignalKind.PAT_INVALID.value else _state.fanout


def _over_fanout(row: PendingEvent) -> bool:
    if _fanout_value(row) is None:
        return False
    if len(_fanout_store(row).get(_fanout_group(row), ())) < FANOUT_CAP:
        return False
    return not _is_decoy(row)


def _degrade_and_place(row: PendingEvent, spec: SignalSpec) -> None:
    lost = False
    for names in _degrade_steps(row):
        if _strip(row, names):
            lost = True
            if _known(row.dedupe_key):
                break
    if lost:
        _note_degraded()
    _charge(row, spec)
    _merge(row)


def _admit(row: PendingEvent, spec: SignalSpec) -> None:
    if _known(row.dedupe_key):
        _merge(row)
        return
    if spec.kind is not SignalKind.LOGIN_SUCCESS:
        if _over_fanout(row):
            _strip(row, _fanout_members(row))
            if _known(row.dedupe_key):
                _merge(row)
                return
        if not _has_budget(spec.priority):
            _degrade_and_place(row, spec)
            return
    _state.minute_keys += 1
    _state.day_keys += 1
    _charge(row, spec)
    _merge(row)
    if (value := _fanout_value(row)) is not None:
        _fanout_store(row).setdefault(_fanout_group(row), set()).add(value)


def _capture(
    kind: Any,
    request: Any,
    user_id: Any,
    subject: Any,
    token_ref: Any,
    target_ref: Any,
    route_class: Any,
    attrs: Any,
    threat_match: bool,
) -> None:
    spec = SIGNALS[SignalKind(kind)]
    scope = request.scope if request is not None else _SCOPE.get()
    ip, blind = _client_ip(scope) if spec.stores_network else (None, False)
    network, coarse = pseudonym.network_keys(ip)
    tag, is_tor = threat_ranges.match(ip) if spec.category in _THREAT_CATEGORIES else (None, False)
    klass = RouteClass(route_class).value if route_class is not None else None
    owner = uuid.UUID(str(user_id)) if user_id is not None else None
    now = _now()
    rows = [
        (
            _new_row(
                spec,
                now,
                user_id=owner,
                subject_hash=(
                    pseudonym.subject_hash(subject)
                    if subject is not None and owner is None
                    else None
                ),
                network_hash=network,
                coarse_hash=coarse,
                token_hash=pseudonym.token_hash(token_ref) if token_ref is not None else None,
                target_hash=(
                    pseudonym.target_hash(target_ref)
                    if target_ref is not None and not _carries_capability(scope, klass)
                    else None
                ),
                route_class=klass,
                threat_tag=tag if threat_match else None,
                attrs=_clean_attrs(spec, attrs),
            ),
            spec,
        )
    ]
    tor_spec = SIGNALS[SignalKind.FEED_TOR_SEEN]
    # Stamped at its bucket's start: a time shared with the account row would name the user.
    tor = _new_row(tor_spec, _bucket(now, tor_spec.bucket_seconds)) if is_tor else None
    with _lock:
        if blind:
            _state.blind += 1
            _state.unreported_blind = True
        _roll_windows(now)
        for row, row_spec in rows:
            _admit(row, row_spec)
        if tor is not None:
            # Outside the budget: one row an hour, whatever arrives.
            _merge(tor, _state.held)


def emit(
    kind: SignalKind,
    *,
    request: Any = None,
    user_id: uuid.UUID | None = None,
    subject: str | None = None,
    token_ref: str | None = None,
    target_ref: str | None = None,
    route_class: RouteClass | None = None,
    attrs: dict[str, Any] | None = None,
    threat_match: bool = True,
) -> None:
    if not get_settings().secops_enabled:
        return
    try:
        _capture(
            kind, request, user_id, subject, token_ref, target_ref, route_class, attrs, threat_match
        )
    except Exception:  # noqa: BLE001 - a sensor must never fail the request it watches
        with _lock:
            _state.dropped += 1
            _state.unreported_degraded = True


def note_active(*, user_id: uuid.UUID, ip: str | None) -> None:
    if not get_settings().secops_enabled:
        return
    try:
        network, coarse = pseudonym.network_keys(ip)
        if network is None:
            return
        note = ActiveNote(network, coarse, user_id)
        with _lock:
            if len(_state.notes) < ACTIVE_NOTES_CAP or note in _state.notes:
                _state.notes.add(note)
            else:
                _state.notes_dropped += 1
    except Exception:  # noqa: BLE001 - the same promise as emit
        with _lock:
            _state.notes_dropped += 1


def bind_scope(scope: Scope) -> Token[Scope | None]:
    return _SCOPE.set(scope)


def unbind_scope(token: Token[Scope | None]) -> None:
    _SCOPE.reset(token)


def swap_buffer() -> list[PendingEvent]:
    with _lock:
        rows = list(_state.buffer.values())
        _state.buffer = {}
        _state.swapped_at = _now()
    return rows


def _closes(row: PendingEvent) -> datetime:
    return row.bucket + timedelta(seconds=SIGNALS[SignalKind(row.kind)].bucket_seconds)


def release_held() -> list[PendingEvent]:
    """Call once the last swap's rows have landed. The held rows whose bucket closed before the
    swap ahead of it: every sign-in of their hour was then written by an earlier transaction."""
    with _lock:
        before, _state.landed_at = _state.landed_at, _state.swapped_at
        if before is None:
            return []
        rows = [row for row in _state.held.values() if _closes(row) <= before]
        for row in rows:
            del _state.held[row.dedupe_key]
    return rows


def hold(rows: list[PendingEvent]) -> None:
    """Take back released rows whose write failed."""
    with _lock:
        for row in rows:
            _merge(row, _state.held)


def swap_notes() -> list[ActiveNote]:
    with _lock:
        notes = list(_state.notes)
        _state.notes = set()
    return notes


def requeue(rows: list[PendingEvent]) -> None:
    """Take back an unwritten swap. Past the budget a row folds to its floor, keeping its count."""
    high_first = sorted(rows, key=lambda row: SIGNALS[SignalKind(row.kind)].priority != "high")
    with _lock:
        for row in high_first:
            over = len(_state.buffer) >= NEW_KEYS_PER_MINUTE
            if (
                over
                and row.dedupe_key not in _state.buffer
                and row.kind != SignalKind.LOGIN_SUCCESS.value
                and _strip(row, _floor(row))
            ):
                _note_degraded()
            _merge(row)


def take_unreported() -> tuple[bool, bool]:
    """Whether the collector degraded, and whether identity went blind, since the last call."""
    with _lock:
        flags = _state.unreported_degraded, _state.unreported_blind
        _state.unreported_degraded = _state.unreported_blind = False
    return flags


def health() -> CollectorHealth:
    with _lock:
        return CollectorHealth(
            buffered=len(_state.buffer),
            notes=len(_state.notes),
            dropped=_state.dropped,
            degraded=_state.degraded,
            blind=_state.blind,
            notes_dropped=_state.notes_dropped,
        )


def reset() -> None:
    global _state  # noqa: PLW0603 - tests replace the whole singleton
    with _lock:
        _state = _State()
