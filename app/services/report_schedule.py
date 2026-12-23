"""Scheduled physician reports: re-send a saved report template by email on a cadence.

Each due run mints a fresh, password-protected, time-boxed ``ProfileShareLink`` from
the schedule's ``ReportTemplate`` under its stored password hash and EMAILS THE LINK to the
recipient — the report itself never rides the email, so a mailbox compromise exposes a
revocable, expiring capability rather than PHI. Minted links appear in the normal
report-link lists and are revocable there; send outcomes are audited
(``report_schedule_send``): the committed pre-email intent survives a rollback of
the separate delivery outcome. Driven by the
``send_report_schedules`` worker cron.
"""

from __future__ import annotations

import datetime
import logging
import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.log import record_audit
from app.models.audit import AuditAction
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.outward import OutwardBlob, ReportScheduleRun
from app.models.report import ProfileShareLink, ReportSchedule, ReportTemplate
from app.models.schedule import Notification
from app.models.user import User
from app.schemas import REPORT_CADENCES
from app.security.locks import FamilyKeyChangeRunning, acquire_family_crypto_lock
from app.security.principal import Principal
from app.security.tno_metadata import is_tno_v3_family
from app.services.email import (
    OUTWARD_SHARE_SUBJECT,
    MailIntent,
    capability_link,
    outward_share_intro,
    reserve_email,
    send_email,
    send_link_email,
)
from app.services.erasure.guard import SUBJECT_DELETING_STATUS, subject_erasure_pending
from app.services.feature_flags import (
    POLICY_DENIED,
    PolicyAction,
    PolicyActor,
    evaluate_target_policy,
)
from app.services.integration_authority import subject_live
from app.services.measurement_compaction import demo_family_ids
from app.services.outward import SEALING_V1, retire_schedule_runs
from app.services.private_egress import lock_source_egress_families
from app.services.report_sections import (
    REVIEW_REQUIRED_STATUS,
    stored_report_sections,
    template_schedulable,
)
from app.services.report_share import create_report_link

log = logging.getLogger(__name__)

SCHEDULE_PRINCIPAL = Principal.worker("report-schedule")
RECIPIENT_CHANGED_STATUS = "Recipient changed. Set a new password to resume sending."
PASSWORD_REQUIRED_STATUS = "Set a password to resume sending this schedule."  # noqa: S105 — UI copy
TEMPLATE_MISSING_STATUS = "template or person no longer exists"
DELIVERY_RETRY_STATUS = (
    "Email couldn't be delivered; no link was sent. The next run will try again."
)
DELIVERY_SKIPPED_STATUS = (
    "The mail server kept refusing this email, so this report was skipped. "
    "Check the address. If it's right, the server's email settings may need fixing."
)
#: Refusals of one run's email before the schedule moves to its next date.
MAX_DELIVERY_ATTEMPTS = 3

# The minted link outlives the next send slightly, so the recipient always holds one
# working link per cadence period (weekly → 14d, fortnightly → 21d, monthly → 40d).
LINK_LIFETIME_DAYS = {"weekly": 14, "fortnightly": 21, "monthly": 40}

# Device-sealed schedules (ADR-0061). The worker never mails a link that cannot be
# opened: with no fresh prepared run it tells the creator and the managers, retries each tick
# for 72 hours, then skips the occurrence.
NOT_PREPARED_STATUS = "not_prepared"
SKIPPED_NOT_PREPARED_STATUS = "skipped_not_prepared"
RESEAL_REQUIRED_STATUS = "reseal_required"
NOT_PREPARED_RETRY = datetime.timedelta(hours=72)
#: A prepared run is sent only when built within one cadence (plus grace) before its slot.
CADENCE_DAYS = {"weekly": 7, "fortnightly": 14, "monthly": 31}
SEND_GRACE = datetime.timedelta(days=3)
NOT_PREPARED_NOTICE = "schedule_unprepared"


def _now() -> datetime.datetime:
    return datetime.datetime.now(tz=datetime.UTC)


def _aware(dt: datetime.datetime) -> datetime.datetime:
    """SQLite round-trips DateTime(timezone=True) naive — pin to UTC before arithmetic
    (the resolve_active_report precedent)."""
    return dt.replace(tzinfo=datetime.UTC) if dt.tzinfo is None else dt


def next_run_after(after: datetime.datetime, cadence: str) -> datetime.datetime:
    """The next send time one cadence period after ``after``. Monthly adds a calendar
    month (day clamped, so Jan 31 → Feb 28)."""
    if cadence == "weekly":
        return after + datetime.timedelta(days=7)
    if cadence == "fortnightly":
        return after + datetime.timedelta(days=14)
    if cadence != "monthly":
        raise ValueError(f"unknown cadence {cadence!r} (expected one of {REPORT_CADENCES})")
    year, month = after.year, after.month + 1
    if month > 12:
        year, month = year + 1, 1
    # Clamp the day into the target month (Feb 30 doesn't exist).
    last_day = (
        datetime.date(year + (month == 12), (month % 12) + 1, 1) - datetime.timedelta(days=1)
    ).day
    return after.replace(year=year, month=month, day=min(after.day, last_day))


def template_sections(template: ReportTemplate) -> list[str]:
    """A template's stored scope, never re-defaulted; ``[]`` = nothing sendable."""
    return stored_report_sections(
        template.sections, legacy=template.selection_policy_version is None, hub_ref=None
    )


def sealed_send_window(cadence: str) -> datetime.timedelta:
    """How old a prepared run may be at its slot: one cadence plus a 3-day grace."""
    return datetime.timedelta(days=CADENCE_DAYS.get(cadence, 7)) + SEND_GRACE


async def prepared_run(
    session: AsyncSession, sched: ReportSchedule, run_at: datetime.datetime
) -> tuple[ReportScheduleRun, OutwardBlob] | None:
    """The newest prepared run of a sealed schedule that may be sent at ``run_at``: uploaded
    and activated, fresh enough for its slot, and every source in its manifest still
    eligible. A run whose sources changed is retired here (fail closed)."""
    from app.services import outward

    runs = list(
        await session.scalars(
            select(ReportScheduleRun)
            .where(
                ReportScheduleRun.schedule_id == sched.id,
                ReportScheduleRun.family_id == sched.family_id,
                ReportScheduleRun.state == "prepared",
            )
            .order_by(ReportScheduleRun.created_at.desc())
        )
    )
    oldest = run_at - sealed_send_window(sched.cadence)
    for run in runs:
        blob = await session.get(OutwardBlob, run.blob_id) if run.blob_id else None
        if (
            blob is None
            or blob.purpose != outward.PURPOSE_SCHEDULE
            or not outward.blob_servable(blob, sched.family_id)
            or _aware(blob.as_of) < oldest
        ):
            continue
        if not await outward.manifest_eligible(session, blob):
            await outward.retire_blobs(
                session, [blob.id], reason="source retired", family_id=sched.family_id
            )
            continue
        return run, blob
    return None


async def _schedule_notice_targets(
    session: AsyncSession, sched: ReportSchedule
) -> list[tuple[uuid.UUID, str]]:
    """The schedule's creator and the family's managers (owners/admins with no pending role):
    ``(user_id, email)`` for each active login, creator first."""
    rows = (
        await session.execute(
            select(User.id, User.email, Membership.role)
            .join(Membership, Membership.user_id == User.id)
            .where(
                Membership.family_id == sched.family_id,
                Membership.pending_role.is_(None),
                User.is_active.is_(True),
            )
        )
    ).all()
    out: list[tuple[uuid.UUID, str]] = []
    for user_id, email, role in sorted(rows, key=lambda r: r[0] != sched.created_by_user_id):
        if user_id == sched.created_by_user_id or role in (Role.owner, Role.admin):
            out.append((user_id, email))
    return out


NOT_PREPARED_SUBJECT = "A scheduled report hasn't been sent yet"
SKIPPED_SUBJECT = "A scheduled report was skipped"


def _not_prepared_text(*, skipped: bool, next_at: datetime.datetime) -> str:
    """Neutral copy: no person, template or recipient."""
    if skipped:
        when = f"{next_at.day} {next_at.strftime('%B %Y')}"
        return (
            "A scheduled health report was skipped because no device prepared it in time. "
            f"The next one is due on {when}. Open DossierMD on a signed-in device before then "
            "so it can be prepared."
        )
    return (
        "A scheduled health report could not be sent because no device has prepared it. "
        "Open DossierMD on a signed-in device to prepare it. We'll keep trying for 72 hours."
    )


async def _record_not_prepared(
    session: AsyncSession,
    sched: ReportSchedule,
    template: ReportTemplate,
    *,
    now: datetime.datetime,
    nxt: datetime.datetime,
) -> list[tuple[uuid.UUID, str, str, str]]:
    """No fresh prepared run at the slot: mark it, or skip it after 72 hours. Returns the
    notices to email after commit (``(user_id, email, subject, text)``); none on a quiet
    retry tick. Nothing goes to the recipient."""
    skipped = False
    if sched.not_prepared_since is None:
        sched.not_prepared_since = now
        sched.last_status = NOT_PREPARED_STATUS
    elif now - _aware(sched.not_prepared_since) >= NOT_PREPARED_RETRY:
        skipped = True
        sched.next_run_at = nxt
        sched.delivery_failures = 0
        sched.not_prepared_since = None
        sched.last_status = SKIPPED_NOT_PREPARED_STATUS
    else:
        return []
    await record_audit(
        session,
        actor_type=SCHEDULE_PRINCIPAL.actor_type,
        actor_id=SCHEDULE_PRINCIPAL.actor_id,
        action=AuditAction.report_schedule_not_prepared,
        family_id=sched.family_id,
        resource=str(sched.id),
        reason="skipped" if skipped else "not prepared",
    )
    targets = await _schedule_notice_targets(session, sched)
    for user_id, _ in targets:
        session.add(
            Notification(
                family_id=sched.family_id,
                member_id=template.member_id,
                user_id=user_id,
                kind=NOT_PREPARED_NOTICE,
                source_record_id=sched.id,
                due_on=now.date(),
            )
        )
    subject = SKIPPED_SUBJECT if skipped else NOT_PREPARED_SUBJECT
    text = _not_prepared_text(skipped=skipped, next_at=nxt)
    return [(user_id, email, subject, text) for user_id, email in targets]


async def _send_notices(
    notices: list[tuple[uuid.UUID, str, str, str]], *, family_id: uuid.UUID, key: str
) -> None:
    for user_id, email, subject, text in notices:
        try:
            await send_email(
                MailIntent("ordinary", email, f"{key}:{user_id}", user_id, family_id),
                subject=subject,
                text=text,
            )
        except Exception as exc:  # noqa: BLE001 — advisory mail never fails the cron
            log.warning("mail purpose=ordinary outcome=failed error=%s", type(exc).__name__)


async def send_due_report_schedules(
    session: AsyncSession, *, now: datetime.datetime | None = None
) -> int:
    """Send every active schedule whose ``next_run_at`` has passed; returns the number
    sent. Each link commits before email, with the outcome written afterwards.
    A definitely failed email is retried on the next sweeps. Once the relay has refused it
    ``MAX_DELIVERY_ATTEMPTS`` times the schedule moves to its next date (surfaced in
    ``last_status``) — a broken address must not be retried, minting a link each time, forever.
    An outage or a temporary (4xx) answer is not a refusal and keeps retrying."""
    now = now or _now()
    demo_ids = await demo_family_ids(session)
    due = list(
        (
            await session.execute(
                select(ReportSchedule.id, ReportSchedule.family_id).where(
                    ReportSchedule.active.is_(True),
                    ReportSchedule.next_run_at <= now,
                )
            )
        ).all()
    )
    # Discovery holds no row locks; every schedule gets its own transaction.
    await session.commit()
    sent = 0
    for schedule_id, family_id in due:
        try:
            # Minting reuses this complete freeze after the cadence mutation. Take
            # connected/profile families together, before the schedule row lock.
            try:
                await lock_source_egress_families(session, family_id=family_id, sources=())
            except HTTPException as exc:
                # The shared freeze maps lock timeouts/access-set changes to 409, and answers
                # 503 while the family's keys change.
                # Leave this occurrence due, as for the DB lock errors below.
                if exc.status_code != 409 and not isinstance(exc, FamilyKeyChangeRunning):
                    raise
                await session.rollback()
                log.warning("Report schedule lock failed; skipping %s", schedule_id)
                continue
            sched = (
                await session.execute(
                    select(ReportSchedule)
                    .where(ReportSchedule.id == schedule_id)
                    .with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if (
                sched is None
                or sched.family_id != family_id
                or not sched.active
                or _aware(sched.next_run_at) > now
                or sched.family_id in demo_ids
            ):
                # Demo schedules keep their status and cadence unchanged, including
                # hashless schedules that would otherwise acquire a password prompt.
                await session.commit()
                continue
            template = await session.get(ReportTemplate, sched.template_id, populate_existing=True)
            member = (
                (
                    await session.execute(
                        select(FamilyMember)
                        .where(FamilyMember.id == template.member_id)
                        .with_for_update(read=True, key_share=True)
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one_or_none()
                if template
                else None
            )
            if (
                template is None
                or template.family_id != sched.family_id
                or member is None
                or member.family_id != sched.family_id
            ):
                # The template/person is gone — deactivate rather than erroring forever.
                sched.active = False
                sched.last_status = TEMPLATE_MISSING_STATUS
                await session.commit()
                continue
            # Row locks follow the family advisory lock. They also refresh committed
            # markers written by callers outside the family transaction protocol.
            family = (
                await session.execute(
                    select(Family)
                    .where(Family.id == sched.family_id)
                    # SHARE fences non-key marker writes; the advisory lock above also
                    # fences the earlier capability deletes in the family cut.
                    .with_for_update(read=True)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if family is None or family.erasure_requested_at:
                sched.active = False
                sched.last_status = POLICY_DENIED
                await session.commit()
                continue
            decision = await evaluate_target_policy(
                session,
                PolicyActor(sched.created_by_user_id),
                sched.family_id,
                "reports",
                PolicyAction("execute", "report"),
            )
            pending_role = await session.scalar(
                select(Membership.pending_role).where(
                    Membership.family_id == sched.family_id,
                    Membership.user_id == sched.created_by_user_id,
                )
            )
            if not decision.allowed or pending_role is not None:
                sched.active = False
                sched.last_status = POLICY_DENIED
                await session.commit()
                continue
            if await subject_erasure_pending(
                session, family_id=sched.family_id, member_id=template.member_id
            ):
                sched.active = False
                sched.last_status = SUBJECT_DELETING_STATUS
                await session.commit()
                continue
            sections = template_sections(template)
            if not sections:
                # An unknown-only stored scope is never broadened to defaults:
                # pause before any reservation, password or link.
                sched.active = False
                sched.last_status = REVIEW_REQUIRED_STATUS
                await session.commit()
                continue
            if not template_schedulable(template, manual=False):
                # An unreviewed (null) or unknown definition never sends, and
                # legacy-safe only while its stored list stays safe — before any reservation,
                # password or link.
                sched.active = False
                sched.last_status = REVIEW_REQUIRED_STATUS
                await session.commit()
                continue
            frozen = (
                template.member_id,
                template.sections,
                template.window_days,
                template.selection_policy_version,
            )

            # Advance from the SCHEDULED time (no drift); if the worker was down across
            # several periods, catch up to the future without sending a burst.
            nxt = next_run_after(_aware(sched.next_run_at), sched.cadence)
            while nxt <= now:
                nxt = next_run_after(nxt, sched.cadence)
            sealed_run: tuple[ReportScheduleRun, OutwardBlob] | None = None
            if sched.sealing is not None:
                if sched.auth_verifier is None:
                    sched.next_run_at = nxt
                    if sched.last_status not in (
                        RECIPIENT_CHANGED_STATUS,
                        RESEAL_REQUIRED_STATUS,
                    ):
                        sched.last_status = PASSWORD_REQUIRED_STATUS
                    await session.commit()
                    continue
                sealed_run = await prepared_run(session, sched, _aware(sched.next_run_at))
                if sealed_run is None:
                    notice_key = f"schedule-unprepared:{sched.id}:{_aware(sched.next_run_at)}"
                    notice_family = sched.family_id
                    notices = await _record_not_prepared(session, sched, template, now=now, nxt=nxt)
                    await session.commit()
                    await _send_notices(notices, family_id=notice_family, key=notice_key)
                    continue
            elif await is_tno_v3_family(session, sched.family_id):
                # A schedule from before sealing: its password was never on a device, so it
                # can never be sealed. It waits for a device-made password.
                sched.active = False
                sched.last_status = RESEAL_REQUIRED_STATUS
                await session.commit()
                continue
            elif not sched.password_hash:
                sched.next_run_at = nxt
                if sched.last_status != RECIPIENT_CHANGED_STATUS:
                    sched.last_status = PASSWORD_REQUIRED_STATUS
                await session.commit()
                continue

            run_at = _aware(sched.next_run_at)
            try:
                reservation = await reserve_email(
                    MailIntent(
                        "sharing",
                        sched.recipient_email,
                        f"schedule:{sched.id}:{_aware(sched.next_run_at).isoformat()}",
                        family_id=sched.family_id,
                    )
                )
            except HTTPException:
                # Keep the cadence anchor. Shared admission determines retry eligibility
                # on the next sweep without minting links or shifting the schedule.
                sched.last_status = "Email could not be sent yet. Retrying later."
                await session.commit()
                continue

            if reservation.state in {"body", "uncertain", "accepted"}:
                sched.next_run_at = nxt
                sched.delivery_failures = 0
                sched.last_status = (
                    "sent"
                    if reservation.state == "accepted"
                    else "Link created; email delivery unconfirmed."
                )
                await session.commit()
                continue
            sched.next_run_at = nxt
            refusals, sched.delivery_failures = sched.delivery_failures, 0
            link, raw_token = await create_report_link(
                session,
                family_id=sched.family_id,
                member_id=template.member_id,
                sections=sections,
                expires_in_days=LINK_LIFETIME_DAYS.get(sched.cadence, 14),
                created_by_user_id=sched.created_by_user_id,
                principal=SCHEDULE_PRINCIPAL,
                password_hash=sched.password_hash if sealed_run is None else None,
                window_days=template.window_days,
                selection_policy_version=template.selection_policy_version,
            )
            await session.flush()
            if sealed_run is not None:
                # The prepared copy becomes this occurrence's link: the recipient proves the
                # schedule's password (verifier) and opens the envelope in the browser.
                run, blob = sealed_run
                link.sealing = SEALING_V1
                link.blob_id = blob.id
                link.auth_salt = sched.kdf_salt
                link.auth_verifier = sched.auth_verifier
                link.activated_at = now
                blob.expires_at = link.expires_at
                run.state = "sent"
                run.link_id = link.id
                run.sent_at = now
                sched.not_prepared_since = None
            url = capability_link("report", raw_token)
            # Capture mail inputs before committing, and release the schedule lock before
            # SMTP. Both replacement paths take that same row lock before any audit writes.
            recipient = sched.recipient_email
            sender = (
                await session.scalar(
                    select(User.display_name).where(User.id == sched.created_by_user_id)
                )
                if sched.created_by_user_id is not None
                else None
            )
            subject = OUTWARD_SHARE_SUBJECT
            intro = outward_share_intro(sender, link.expires_at, password=True)
            password_hash = sched.password_hash or sched.auth_verifier
            sealed_run_id = sealed_run[0].id if sealed_run is not None else None
            creator_id = sched.created_by_user_id
            family_id, member_id = sched.family_id, template.member_id
            sched.last_run_at = now
            sched.last_status = "Link created; email delivery unconfirmed."
            await session.flush()  # link.id must exist before the send audit is built
            link_id = link.id
            await record_audit(
                session,
                actor_type=SCHEDULE_PRINCIPAL.actor_type,
                actor_id=SCHEDULE_PRINCIPAL.actor_id,
                action=AuditAction.report_schedule_send,
                family_id=family_id,
                resource=str(member_id),
                reason=f"schedule {schedule_id} → link {link_id} ({sched.last_status})",
            )
            await session.commit()
            # The mint commit ended the authority transaction. Freeze and re-read
            # before dispatch; a newly denied occurrence must never be replayed.
            await acquire_family_crypto_lock(session, family_id, blocking=True)
            sched = await session.scalar(
                select(ReportSchedule)
                .where(ReportSchedule.id == schedule_id)
                .execution_options(populate_existing=True)
            )
            live_link = await session.get(ProfileShareLink, link_id, populate_existing=True)
            live_template = (
                await session.get(ReportTemplate, sched.template_id, populate_existing=True)
                if sched is not None
                else None
            )
            allowed = (
                sched is not None
                and sched.active
                # The definition this occurrence was minted from, unchanged.
                and live_template is not None
                and (
                    live_template.member_id,
                    live_template.sections,
                    live_template.window_days,
                    live_template.selection_policy_version,
                )
                == frozen
                and sched.created_by_user_id == creator_id
                and (
                    await evaluate_target_policy(
                        session,
                        PolicyActor(sched.created_by_user_id),
                        family_id,
                        "reports",
                        PolicyAction("execute", "report"),
                    )
                ).allowed
            )
            pending_role = await session.scalar(
                select(Membership.pending_role).where(
                    Membership.family_id == family_id, Membership.user_id == creator_id
                )
            )
            allowed = (
                allowed
                and pending_role is None
                and await subject_live(session, family_id=family_id, member_id=member_id)
            )
            if not allowed or live_link is None or live_link.revoked_at is not None:
                if sched is not None:
                    if sched.active:  # a cut's earlier pause keeps its own status
                        sched.active = False
                        sched.last_status = POLICY_DENIED
                    sched.next_run_at = run_at
                if live_link is not None:
                    live_link.revoked_at = now
                await session.commit()
                continue
            from app.services.private_egress import capability_egress_guard

            guard = capability_egress_guard(
                kind="report",
                link_id=link_id,
                family_id=family_id,
                creator_id=creator_id,
                schedule_id=schedule_id,
            )
            await session.commit()
            ok = await send_link_email(
                to=recipient,
                subject=subject,
                intro=intro,
                url=url,
                password_protected=True,
                reservation=reservation,
                egress_guard=guard,
            )
            if ok:
                sent += 1  # Delivery already succeeded even if its outcome write hits a lock error.
            uncertain = reservation.outcome == "uncertain"
            refusals += reservation.refused
            outcome = (
                "sent"
                if ok
                else "Link created; email delivery unconfirmed."
                if uncertain
                else DELIVERY_RETRY_STATUS
                if refusals < MAX_DELIVERY_ATTEMPTS
                else DELIVERY_SKIPPED_STATUS
            )
            await acquire_family_crypto_lock(session, family_id, blocking=True)
            sched = (
                await session.execute(
                    select(ReportSchedule)
                    .where(ReportSchedule.id == schedule_id)
                    .with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            # The sweep can remove the family while SMTP is unlocked. SHARE keeps
            # this bookkeeping within a surviving family through commit.
            outcome_family = await session.scalar(
                select(Family.id).where(Family.id == family_id).with_for_update(read=True)
            )
            if outcome_family is None:
                await session.commit()
                continue
            # A replacement may have committed or still hold the row during SMTP. Preserve
            # its status; a skipped outcome write keeps the accurate unconfirmed status.
            if (
                sched is not None
                and sched.active
                and (sched.password_hash or sched.auth_verifier) == password_hash
                and sched.last_run_at is not None
                and _aware(sched.last_run_at) == _aware(now)
                and sched.last_status == "Link created; email delivery unconfirmed."
            ):
                sched.last_status = outcome
                if not ok and not uncertain:
                    # Definite non-delivery: retry the same occurrence/event, with a
                    # new capability (the original raw token was never stored). After the
                    # last attempt the schedule keeps the next date it already moved to, and
                    # a cadence edited during SMTP keeps the date the edit set.
                    retrying = outcome == DELIVERY_RETRY_STATUS and _aware(sched.next_run_at) == nxt
                    if retrying:
                        sched.next_run_at = run_at
                        sched.delivery_failures = refusals
                    unsent_link = await session.get(ProfileShareLink, link_id)
                    if unsent_link is not None:
                        unsent_link.revoked_at = now
                        if sealed_run_id is not None:
                            # The sealed copy was never delivered: it stays this
                            # occurrence's prepared run for the retry, under a new link.
                            unsent_link.blob_id = None
                            unsent_run = await session.get(ReportScheduleRun, sealed_run_id)
                            if unsent_run is not None and unsent_run.state == "sent":
                                unsent_run.state = "prepared"
                                unsent_run.link_id = None
                                unsent_run.sent_at = None
                            if not retrying:
                                # A copy made for a skipped date never goes out on a later
                                # one: a device prepares a new run.
                                await retire_schedule_runs(session, sched, reason="run skipped")
            await record_audit(
                session,
                actor_type=SCHEDULE_PRINCIPAL.actor_type,
                actor_id=SCHEDULE_PRINCIPAL.actor_id,
                action=AuditAction.report_schedule_send,
                family_id=family_id,
                resource=str(member_id),
                reason=f"schedule {schedule_id} → link {link_id} ({outcome})",
            )
            await session.commit()
        except DBAPIError as exc:
            # PostgreSQL deadlock / lock_not_available (including lock_timeout).
            if getattr(exc.orig, "sqlstate", None) not in {"40P01", "55P03"}:
                raise
            await session.rollback()
            log.warning("Report schedule lock failed; skipping %s", schedule_id)
    return sent


def first_run_at(cadence: str, *, now: datetime.datetime | None = None) -> datetime.datetime:
    """A new schedule first fires one full cadence period from creation (the user can
    always print/share immediately by hand)."""
    return next_run_after(now or _now(), cadence)
