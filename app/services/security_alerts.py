"""New-sign-in detection: the device registry upsert + the security bell notification.

Called from every path that mints a session token pair (password login, 2FA verify,
passkey login, register, register-and-accept). Password reset and account recovery
revoke sessions without minting one. The rules (see app/models/device.py):

- A request with a valid ``X-Device-Id`` upserts that install's row; a KNOWN, active
  device is silent (last_seen/ip refreshed).
- A NEW device — or no device id at all (old clients, scripts, or an attacker
  stripping the header; treating "absent" as unknown means the header can't be
  omitted to dodge the alert) — is what triggers the alert email + bell row.
- Registration seeds the registering install as known WITHOUT alerting (your first
  login on the device you just signed up from is not news).
- The demo account is excluded everywhere.

The bell row is USER-scoped (co-members never see your sign-in alerts), one unread row
per device replaced with a fresh id (the Android poller remembers posted ids, so a reused
id would never notify again). No text is stored; the
clients compose the copy and deep-link to Settings → Security.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import logging
import re
import secrets
import uuid
from typing import Any, Literal, NamedTuple, cast
from uuid import uuid4

from sqlalchemy import Table, delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.auth_session import AuthSession
from app.models.device import UserDevice
from app.models.family import FamilyMember, Membership, Role
from app.models.schedule import Notification
from app.models.user import User
from app.observability.metrics import METRICS
from app.realtime import publish_change
from app.services.email import MailIntent, send_email, spawn_email
from app.services.proxy_peers import _canonical_ip
from app.services.ratelimit import ClientIdentity
from app.services.secops import SignalKind, emit, note_active, pseudonym

logger = logging.getLogger(__name__)

# Client install ids are random tokens, not fingerprints — reject anything else.
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_PLATFORMS = frozenset({"web", "android", "ios"})


def _clean_label(raw: str) -> str:
    """One printable line, bounded — the label renders in the devices list and email."""
    cleaned = "".join(ch for ch in raw if ch.isprintable()).strip()
    return cleaned[:120]


def device_software(user_agent: str) -> tuple[str | None, str | None]:
    """Bound the observation before probing; retain only fixed coarse software labels."""
    ua = user_agent[:2048].lower()
    browser = next(
        (
            b
            for probe, b in (
                ("edg", "Edge"),
                ("firefox", "Firefox"),
                ("chrome", "Chrome"),
                ("safari", "Safari"),
            )
            if probe in ua
        ),
        None,
    )
    os_name = next(
        (
            o
            for probe, o in (
                ("android", "Android"),
                ("iphone", "iPhone"),
                ("ipad", "iPad"),
                ("mac os", "macOS"),
                ("windows", "Windows"),
                ("linux", "Linux"),
            )
            if probe in ua
        ),
        None,
    )
    return os_name, browser


def derive_label(*, device_name: str, platform: str | None, user_agent: str) -> str:
    """The display label for a device row: the client-sent name wins, then a coarse
    guess from the user agent, then the bare platform."""
    name = _clean_label(device_name)
    if name:
        return name
    os_name, browser = device_software(user_agent)
    if browser and os_name:
        return f"{browser} on {os_name}"
    if browser or os_name:
        return browser or os_name  # type: ignore[return-value]
    if platform:
        return {"web": "Web browser", "android": "Android device", "ios": "iPhone or iPad"}[
            platform
        ]
    return "Unknown device"


async def _stamp_device_identity(
    session: AsyncSession,
    device: UserDevice,
    identity: ClientIdentity,
    now: datetime.datetime,
    user_agent: str,
) -> None:
    """Replace the whole observation even when the session loaded stale equal values."""
    address = _canonical_ip(identity.ip) if identity.ip else None
    ip: str | None
    source: str
    if (
        identity.verified
        and address is not None
        and identity.source in ("direct", "caddy", "app_platform", "tailnet")
    ):
        ip, source = str(address), identity.source
    else:
        ip, source = None, "unavailable"
    os_name, browser_name = device_software(user_agent)
    await session.flush()
    await session.execute(
        update(cast(Table, UserDevice.__table__))
        .where(UserDevice.id == device.id)
        .values(
            last_ip=ip,
            ip_source=source,
            last_seen_at=now,
            os_name=os_name,
            browser_name=browser_name,
        )
    )
    await session.refresh(device)


class SigninDevice(NamedTuple):
    device: UserDevice | None
    # The owner's notice: a row created now, or any revoked row signing in again.
    is_new: bool
    # The detector's `new_device`: a row created now, or one something other than its own
    # logout ended. Re-signing in after signing out on the same install is routine.
    unfamiliar: bool


async def resolve_device(
    session: AsyncSession,
    user: User,
    *,
    device_id: str,
    device_name: str = "",
    platform: str = "",
    user_agent: str = "",
    identity: ClientIdentity,
) -> tuple[UserDevice | None, bool]:
    """Upsert the calling install's device row at token issuance.

    Returns ``(device, is_new)``. ``device`` is None (and ``is_new`` True) when no
    valid device id was presented — the session gets no ``did`` claim (so it can't
    be individually revoked, exactly like a pre-feature token) but the caller still
    alerts. A revoked row that logs in again re-activates and counts as new (it was
    explicitly signed out — a fresh sign-in there is worth an alert). Flushes; the
    caller commits."""
    found = await resolve_signin_device(
        session,
        user,
        device_id=device_id,
        device_name=device_name,
        platform=platform,
        user_agent=user_agent,
        identity=identity,
    )
    return found.device, found.is_new


async def resolve_signin_device(
    session: AsyncSession,
    user: User,
    *,
    device_id: str,
    device_name: str = "",
    platform: str = "",
    user_agent: str = "",
    identity: ClientIdentity,
) -> SigninDevice:
    """`resolve_device`, also telling the detector whether the install is unfamiliar."""
    device_id = device_id.strip()
    if not _DEVICE_ID_RE.fullmatch(device_id):
        return SigninDevice(None, True, True)
    plat = platform.strip().lower()
    label = derive_label(
        device_name=device_name,
        platform=plat if plat in _PLATFORMS else None,
        user_agent=user_agent,
    )
    now = datetime.datetime.now(tz=datetime.UTC)
    device = (
        await session.execute(
            select(UserDevice).where(
                UserDevice.user_id == user.id, UserDevice.client_device_id == device_id
            )
        )
    ).scalar_one_or_none()
    if device is not None:
        is_new = device.revoked_at is not None
        # Only the install's own logout stamps both from one clock, and any later cut re-stamps
        # revoked_at (sessions._revoke_device_locked, sessions._cut_at).
        unfamiliar = is_new and device.last_seen_at != device.revoked_at
        if is_new:
            device.reactivated_at = now  # the new-device hold counts from here
        device.revoked_at = None
        device.label = label  # a renamed browser/OS or client-sent name refreshes
        if plat in _PLATFORMS:
            device.platform = plat
        await _stamp_device_identity(session, device, identity, now, user_agent)
        return SigninDevice(device, is_new, unfamiliar)
    device = UserDevice(
        user_id=user.id,
        client_device_id=device_id,
        label=label,
        platform=plat if plat in _PLATFORMS else None,
        last_seen_at=now,
        legacy_refresh_allowed=True,
    )
    session.add(device)
    await _stamp_device_identity(session, device, identity, now, user_agent)
    return SigninDevice(device, True, True)


async def unknown_device(session: AsyncSession, user: User) -> UserDevice:
    """Prepare-mode twin of the enforce path's row for a sign-in with no usable device id. A
    session bound to nothing would skip the new-device hold by dropping one header."""
    device = UserDevice(
        user_id=user.id,
        client_device_id=secrets.token_urlsafe(32),
        label="Unknown device",
        last_seen_at=datetime.datetime.now(tz=datetime.UTC),
        legacy_refresh_allowed=True,
    )
    session.add(device)
    await session.flush()
    return device


class SessionNoticeUnavailable(Exception):
    def __init__(self) -> None:
        super().__init__("session notice unavailable")


REFRESH_REUSE_COPY = (
    "We signed out this session because its sign-in credential was used again. "
    "Sign in again and review Settings → Security if this wasn't you."
)


async def notify_refresh_reuse(
    session: AsyncSession, chain: AuthSession, now: datetime.datetime
) -> None:
    """Patient sink, in a separate transaction after reuse revocation commits.

    The revocation already committed the chain's durable account notice
    (app/services/auth_security_notices.py); this delivers that pending intent to the
    bell through the one shared projector, so the cron never inserts a second row.
    No account/device/session row lock precedes the projector's family locks. A missing
    target fails this delivery only: the notice stays pending for the minute cron and
    the access cut is already durable. Clients render REFRESH_REUSE_COPY.
    """
    from app.services import auth_security_notices as notices

    if chain.realm != "user" or chain.user_id is None:
        raise SessionNoticeUnavailable
    notice_id = await notices.pending_notice_id(session, notices.reuse_event_key(chain.id))
    if notice_id is None:
        return
    try:
        await notices.project_security_notice(session, notice_id, now=now)
    except notices.NoticeTargetUnavailable:
        raise SessionNoticeUnavailable from None


async def touch_device_on_refresh(
    session: AsyncSession, device_id: uuid.UUID, *, identity: ClientIdentity, user_agent: str = ""
) -> UserDevice | None:
    """Load the refresh token's device (``did`` claim) and stamp activity.

    Returns None when the row is gone or revoked — the caller must reject the
    refresh (this is what makes per-device sign-out effective)."""
    device = await session.get(UserDevice, device_id)
    if device is None or device.revoked_at is not None:
        return None
    previous = device.last_ip
    await _stamp_device_identity(
        session, device, identity, datetime.datetime.now(tz=datetime.UTC), user_agent
    )
    await _note_refresh_network(session, device, previous, identity)
    return device


async def _note_refresh_network(
    session: AsyncSession, device: UserDevice, previous: str | None, identity: ClientIdentity
) -> None:
    if not identity.verified or not get_settings().secops_enabled:
        return
    # Each demo visitor has a device row, and the shared account is never a signal.
    if await session.scalar(select(User.is_demo).where(User.id == device.user_id)):
        return
    # The stamped address, not the identity's: only it has passed the stamp's checks.
    before, after = (pseudonym.network_keys(ip)[0] for ip in (previous, device.last_ip))
    if before is not None and after is not None and before != after:
        emit(SignalKind.SESSION_NETWORK_CHANGE, user_id=device.user_id, token_ref=str(device.id))
    note_active(user_id=device.user_id, ip=identity.ip)


async def notify_new_device_login(
    session: AsyncSession, user: User, device: UserDevice | None
) -> uuid.UUID | None:
    """Create the user-scoped ``security`` bell row for a new-device sign-in.

    One unread row per device, replaced with a fresh id, so the replacement reads as
    unread on every client. For a
    device-less sign-in (no header) the dedup key is the user id itself, so
    header-less scripts can't flood the bell. Returns the family id to publish a
    ``notifications`` realtime event for, or None when the user has no
    membership/self person to hang the row on. Caller commits."""
    source_id = device.id if device is not None else user.id
    return await _notify_security_event(session, user, source_id, kind="security")


async def notify_api_token_created(
    session: AsyncSession, user: User, token_id: uuid.UUID
) -> uuid.UUID | None:
    """A user-scoped bell notice for each PAT, with no credential or user-entered name."""
    return await _notify_security_event(session, user, token_id, kind="security_api_token")


async def notify_reset_hold(session: AsyncSession, user: User) -> uuid.UUID | None:
    """The one unread ``security_reset_hold`` bell row for a waiting password reset."""
    return await _notify_security_event(session, user, user.id, kind="security_reset_hold")


async def _notify_security_event(
    session: AsyncSession, user: User, source_id: uuid.UUID, *, kind: str
) -> uuid.UUID | None:
    membership = (
        await session.execute(select(Membership).where(Membership.user_id == user.id).limit(1))
    ).scalar_one_or_none()
    if membership is None:
        return None
    member_id = (
        await session.execute(
            select(FamilyMember.id)
            .where(
                FamilyMember.family_id == membership.family_id,
                FamilyMember.user_id == user.id,
            )
            .limit(1)
        )
    ).scalar_one_or_none()
    if member_id is None:
        return None
    stale = (
        (
            await session.execute(
                select(Notification).where(
                    Notification.kind == kind,
                    Notification.user_id == user.id,
                    Notification.source_record_id == source_id,
                    Notification.read_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for row in stale:
        await session.delete(row)
    await session.flush()  # the replacement may share a unique slot with the row it replaces
    session.add(
        Notification(
            family_id=membership.family_id,
            kind=kind,
            user_id=user.id,
            source_record_id=source_id,  # opaque ref (device row), no content
            member_id=member_id,
            due_on=datetime.datetime.now(tz=datetime.UTC).date(),
        )
    )
    return membership.family_id


# Older than this, an unread row is replaced, or it could leave the bell's 30-day window while
# the link goes on being opened and nobody would hear about it.
_SHARE_USED_REARM = datetime.timedelta(days=7)
_SHARE_USED_TIMEOUT_S = 2.0


async def notify_share_used(
    session: AsyncSession, creator_id: uuid.UUID, link_id: uuid.UUID
) -> uuid.UUID | None:
    """The one unread ``share_used`` bell row for a link, with a fresh id each time it is armed.
    One indexed read decides everything, so a burst of opens costs one read each: a live unread
    row, a deleted creator and the demo account all stop here. Caller commits."""
    today = datetime.datetime.now(tz=datetime.UTC).date()
    user = await session.scalar(
        select(User).where(
            User.id == creator_id,
            User.is_active.is_(True),
            User.is_demo.is_(False),
            ~select(Notification.id)
            .where(
                Notification.kind == "share_used",
                Notification.user_id == creator_id,
                Notification.source_record_id == link_id,
                Notification.read_at.is_(None),
                Notification.due_on >= today - _SHARE_USED_REARM,
            )
            .exists(),
        )
    )
    if user is None:
        return None
    return await _notify_security_event(session, user, link_id, kind="share_used")


async def record_share_used(redis: Any, link_id: uuid.UUID, creator_id: uuid.UUID | None) -> None:
    """A public read's background task, after its bytes left, in its own short transaction.
    Nothing here reaches the reader: a failure is counted, never raised."""
    from app import db

    if creator_id is None:
        return
    try:
        async with asyncio.timeout(_SHARE_USED_TIMEOUT_S), db.SessionLocal() as session:
            family_id = await notify_share_used(session, creator_id, link_id)
            await session.commit()
    except IntegrityError:
        return  # a concurrent open armed the same bell
    except Exception as exc:  # noqa: BLE001 - the bell must not reach the public read
        METRICS.incr("share_used_bell_failed")
        logger.warning("share-used bell not written: %s", type(exc).__name__)
        return
    if family_id is not None:
        with contextlib.suppress(Exception):  # realtime is best-effort
            await publish_change(redis, family_id, "notifications")


def spawn_credential_alert(
    user: User,
    event: Literal[
        "twofa_failed",
        "passkey_added",
        "passkey_removed",
        "api_token_created",
        "login_failures",
        "sensitive_on_new_device",
    ],
) -> None:
    """Best-effort security mail; callers commit first and never include credential content."""
    subject, text = {
        "twofa_failed": (
            "Two-factor sign-in attempts to DossierMD",
            "Someone entered your password or used a passkey, then entered wrong two-factor codes. "
            "That sign-in challenge has been blocked. If this was you, sign in again. "
            "If not, change your password and review your signed-in devices "
            "in Settings → Security.",
        ),
        "passkey_added": (
            "Passkey added to DossierMD",
            "A passkey was added to your account. If this was you, no action is needed. "
            "If not, change your password and review your passkeys in Settings → Security.",
        ),
        "passkey_removed": (
            "Passkey removed from DossierMD",
            "A passkey was removed from your account. If this was you, no action is needed. "
            "If not, change your password and review your passkeys in Settings → Security.",
        ),
        "api_token_created": (
            "API token added to DossierMD",
            "An API token was added to your account. If this was you, no action is needed. "
            "If not, revoke it in Settings → Advanced → Developer on web or "
            "Settings → Advanced → API keys on Android and iOS, change your password, "
            "and review your signed-in devices in Settings → Security.",
        ),
        "login_failures": (
            "Repeated sign-in attempts to DossierMD",
            "Someone tried to sign in to your account several times with the wrong password. "
            "If this was you, no action is needed. If not, change your password "
            "and review your signed-in devices in Settings → Security.",
        ),
        "sensitive_on_new_device": (
            "A security change was refused on DossierMD",
            "A security change to your account was tried from a new device and refused. "
            "If this was you, try again later. If not, change your password "
            "and review your signed-in devices in Settings → Security.",
        ),
    }[event]
    spawn_email(
        send_email(
            MailIntent("security", user.email, str(uuid4()), user.id, None),
            subject=subject,
            text=text,
        ),
        label=f"security alert {event} for user {user.id}",
    )


# Fixed text, the same whoever asked and whatever was exported: the mail says nothing about
# the people in the family or what the copy holds.
EXPORT_ORDERED_SUBJECT = "A copy of your family's data was requested on DossierMD"
EXPORT_ORDERED_TEXT = (
    "Someone signed in to a family you own on DossierMD asked for a full copy of its data. "
    "If this was you or someone you trust, no action is needed. If not, change your password "
    "and review your signed-in devices in Settings → Security."
)


async def notify_export_ordered(
    session: AsyncSession, family_id: uuid.UUID
) -> list[tuple[uuid.UUID, str]]:
    """A user-scoped ``security_export`` bell row for every owner login of the family, the
    requester included (a taken-over owner account is the case this exists for). One unread
    row each, replaced with a fresh id. Returns the owners for ``announce_export_ordered``.
    The demo account and inactive logins are never told. Caller commits, so an export whose
    rows cannot be written does not go out."""
    owners = [
        (user_id, email)
        for user_id, email in await session.execute(
            select(User.id, User.email)
            .join(Membership, Membership.user_id == User.id)
            .where(
                Membership.family_id == family_id,
                Membership.role == Role.owner,
                User.is_active.is_(True),
                User.is_demo.is_(False),
            )
            .order_by(User.id)
        )
    ]
    if not owners:
        return []
    people = list(
        await session.scalars(
            select(FamilyMember)
            .where(FamilyMember.family_id == family_id)
            # A person being erased takes their rows with them: hang the notice on one last.
            .order_by(
                FamilyMember.erasure_requested_at.is_not(None),
                FamilyMember.is_self.desc(),
                FamilyMember.id,
            )
        )
    )
    if not people:
        return owners  # nobody to hang a row on (the column is required): mail only
    await session.execute(
        delete(Notification).where(
            Notification.family_id == family_id,
            Notification.kind == "security_export",
            Notification.read_at.is_(None),
        )
    )
    today = datetime.datetime.now(tz=datetime.UTC).date()
    for user_id, _ in owners:
        person = next(
            (p for p in people if p.user_id == user_id and p.erasure_requested_at is None),
            people[0],
        )
        session.add(
            Notification(
                family_id=family_id,
                kind="security_export",
                user_id=user_id,
                source_record_id=family_id,  # opaque ref, no content
                member_id=person.id,
                due_on=today,
            )
        )
    return owners


def _export_notice_day() -> str:
    return datetime.datetime.now(tz=datetime.UTC).strftime("%Y%m%d")


async def announce_export_ordered(
    redis: Any,
    family_id: uuid.UUID,
    owners: list[tuple[uuid.UUID, str]],
    requester_id: uuid.UUID,
) -> None:
    """After the commit: the realtime nudge and one notice mail per owner, best effort.

    The mail's dedupe id is fixed per owner, family, requesting login and UTC day: each login's
    first export of the day mails every owner, so a stolen login is still announced after a
    co-member's export, and its repeats charge nothing. The mail is charged to its own
    ``export_notice`` allowance (10 a day per owner), never the ``security`` one, so exports
    cannot silence the new sign-in or reset mail however many logins order them. The bell row
    still marks every export."""
    if not owners:
        return
    with contextlib.suppress(Exception):  # realtime is best-effort
        await publish_change(redis, family_id, "notifications")
    day = _export_notice_day()
    for user_id, email in owners:
        spawn_email(
            send_email(
                MailIntent(
                    "export_notice",
                    email,
                    f"export-ordered:{family_id}:{user_id}:{requester_id}:{day}",
                    user_id,
                    None,
                ),
                subject=EXPORT_ORDERED_SUBJECT,
                text=EXPORT_ORDERED_TEXT,
            ),
            label="security alert export_ordered",
        )
