"""The review that must precede new report sharing or schedule authority.

``POST …/report-preview`` assembles exactly what the doctor will see — the same egress assembler,
scope checks and creator timezone as the public read — and returns a ten-minute receipt. A link
mint or template review then repeats the scope, and ``require_review`` reassembles it at the
receipt's issued instant against CURRENT rows and authority: the digest must match. The receipt
is a purpose-separated HMAC over typed claims (no report content, label, recipient, password or
credential), bound to the validated session. It is not a session, not a link and is
never stored or put in a URL.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import hashlib
import hmac
import json
import math
import uuid
from typing import TYPE_CHECKING, Any, Literal

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.schemas import (
    REPORT_REVIEW_TOKEN_MAX,
    RenderPreferencesOut,
    ReportOut,
    ReportPreviewOut,
    ReportPreviewRequest,
)
from app.security.boundary import open_family_cipher
from app.services.report_sections import (
    DOCTOR_SELECTION_POLICY,
    ReportScope,
    ReviewedReport,
    ReviewIdentity,
    effective_report_sections,
    require_available_sections,
)
from app.services.report_share import (
    REPORT_UNAVAILABLE,
    ReportUnavailableError,
    assemble_egress_report,
    create_report_link,
    require_report_subject,
)

if TYPE_CHECKING:
    from app.deps import CurrentUser
    from app.models.report import ProfileShareLink
    from app.security.principal import Principal

REVIEW_TTL = datetime.timedelta(seconds=600)
# The policy a receipt is issued under. A server policy change makes every older receipt stale.
CURRENT_REVIEW_POLICY = DOCTOR_SELECTION_POLICY
_PURPOSE: Literal["report-review"] = "report-review"
_VERSION: Literal[1] = 1
_KEY_INFO = b"dossiermd:report-review:doctor-v1"

REVIEW_REQUIRED_MESSAGE = (
    "Review this report before sharing. Update the app if you cannot see a review step."
)
REPORT_CHANGED_MESSAGE = "This report changed. Review it again before sharing."


def review_now() -> datetime.datetime:
    """The review clock seam (tests patch this, never asyncio, PG or Redis time)."""
    return datetime.datetime.now(tz=datetime.UTC)


def request_format_preferences(
    current: CurrentUser, locale: str | None, timezone: str | None
) -> RenderPreferencesOut:
    """The reviewer's presentation snapshot: account fields, then validated X-Display-* hints."""
    from app.services.render_preferences import (
        render_preferences_for_user,
        validate_display_fallback,
    )

    try:
        fallback = validate_display_fallback(locale, timezone)
    except ValueError:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"code": "invalid_display_preferences", "message": "Invalid display preferences"},
        ) from None
    return render_preferences_for_user(current.user, fallback=fallback)


def review_required() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        {"code": "report_review_required", "message": REVIEW_REQUIRED_MESSAGE},
    )


def report_changed() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT, {"code": "report_changed", "message": REPORT_CHANGED_MESSAGE}
    )


def review_identity(current: CurrentUser) -> ReviewIdentity:
    """The validated session binding, captured at authentication. Identity-less callers
    (prepare tokens, PATs, workers, pre-session tokens) cannot hold a review."""
    if current.session_id is None:
        raise review_required()
    settings = get_settings()
    return ReviewIdentity(
        user_id=current.user_id,
        session_id=current.session_id,
        token_version=current.token_version,
        device_id=current.device_id,
        device_epoch=current.device_epoch,
        browser_context_id=current.browser_context_id,
        browser_epoch=current.browser_epoch,
        realm="user",
        issuer=settings.auth_user_issuer,
        audience=settings.auth_user_audience,
        deployment_epoch=str(settings.auth_deployment_epoch),
    )


class ReportReviewClaims(BaseModel):
    """The typed receipt payload. Strict: an unknown field, type or version refuses."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    v: Literal[1]
    purpose: Literal["report-review"]
    policy: str
    uid: str
    sid: str
    tv: int
    did: str | None
    de: int | None
    bcid: str | None
    be: int | None
    realm: str
    iss: str
    aud: str
    av: str
    family_id: str
    member_id: str
    sections: list[str]
    effective_sections: list[str]
    condition_ids: list[str]
    hub_ref: str | None
    window_days: int | None
    expires_in_days: int
    iat_us: int
    exp_us: int
    digest: str

    def identity(self) -> ReviewIdentity:
        return ReviewIdentity(
            user_id=uuid.UUID(self.uid),
            session_id=uuid.UUID(self.sid),
            token_version=self.tv,
            device_id=uuid.UUID(self.did) if self.did else None,
            device_epoch=self.de,
            browser_context_id=uuid.UUID(self.bcid) if self.bcid else None,
            browser_epoch=self.be,
            realm=self.realm,
            issuer=self.iss,
            audience=self.aud,
            deployment_epoch=self.av,
        )

    def scope(self) -> ReportScope:
        return ReportScope(
            sections=tuple(self.sections),
            effective_sections=tuple(self.effective_sections),
            condition_ids=frozenset(uuid.UUID(c) for c in self.condition_ids),
            hub_ref=self.hub_ref,
            window_days=self.window_days,
            expires_in_days=self.expires_in_days,
        )

    @property
    def issued_at(self) -> datetime.datetime:
        return _from_us(self.iat_us)


def _us(at: datetime.datetime) -> int:
    delta = at.astimezone(datetime.UTC) - datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _from_us(value: int) -> datetime.datetime:
    return datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC) + datetime.timedelta(
        microseconds=value
    )


def _key() -> bytes:
    secret = get_settings().jwt_secret.get_secret_value().encode()
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_KEY_INFO).derive(secret)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(body: str) -> bytes:
    return hmac.new(
        _key(), _PURPOSE.encode() + b"\0" + body.encode("ascii"), hashlib.sha256
    ).digest()


def issue_review(claims: ReportReviewClaims) -> str:
    body = _b64(json.dumps(claims.model_dump(), sort_keys=True, separators=(",", ":")).encode())
    token = f"{body}.{_b64(_mac(body))}"
    if len(token) > REPORT_REVIEW_TOKEN_MAX:  # never true for a bounded scope
        raise ValueError("report review receipt too long")
    return token


def read_review(
    token: str, *, identity: ReviewIdentity, now: datetime.datetime
) -> ReportReviewClaims:
    """Verify MAC, purpose, version, expiry (``now == expires`` is expired) and the session
    binding. Any failure is 409 report_review_required; nothing in it is ever trusted first."""
    if not token or len(token) > REPORT_REVIEW_TOKEN_MAX or token.count(".") != 1:
        raise review_required()
    body, mac = token.split(".")
    try:
        presented = _unb64(mac)
        if not hmac.compare_digest(presented, _mac(body)):
            raise review_required()
        claims = ReportReviewClaims.model_validate(json.loads(_unb64(body)))
    except (ValueError, binascii.Error, ValidationError, UnicodeError):
        raise review_required() from None
    if _us(now) >= claims.exp_us or claims.identity() != identity:
        raise review_required()
    return claims


def _canonical(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("report digest needs finite numbers")
    if isinstance(value, dict):
        return {k: _canonical(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_canonical(v) for v in value]
    return value


def report_digest(report: ReportOut, format_preferences: RenderPreferencesOut) -> str:
    """SHA-256 over the whole ReportOut (summaries included) and the format snapshot,
    excluding only ``generated_at``/``expires_at``. Visible array order is kept; object keys
    are sorted."""
    payload = report.model_dump(mode="json", exclude={"generated_at", "expires_at"})
    doc = {"report": _canonical(payload), "format": format_preferences.model_dump(mode="json")}
    raw = json.dumps(
        doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def resolve_report_scope(
    session: AsyncSession,
    *,
    current: CurrentUser,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    request: ReportPreviewRequest,
) -> ReportScope:
    """Validate the person, hub, conditions and sections by the PATH family before any report
    is assembled. The caller holds the family freeze and has checked mint authority."""
    from app.services.members import get_member
    from app.services.private_egress import SourceRef, require_public_sources
    from app.services.report_sections import ReportSelectionError, selection_error_detail

    try:
        await require_report_subject(session, family_id=family_id, member_id=member_id)
    except ReportUnavailableError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, REPORT_UNAVAILABLE) from None
    await get_member(session, family_id, member_id)
    hub_ref = request.hub_ref
    if hub_ref is not None:
        from app.services.hubs.egress import hub_blocked, private_hub_refusal
        from app.services.hubs.store import get_view

        if await hub_blocked(session, family_id=family_id, hub_id=hub_ref, member_id=member_id):
            raise private_hub_refusal()
        async with open_family_cipher(
            session, family_id, current.principal, reason="validate hub share"
        ) as cipher:
            view = await get_view(session, cipher, family_id, hub_ref, exclude_private=True)
        hub_ref = view.id
        if view.member_id != member_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "hub not found")
        return ReportScope(
            (), (), frozenset(), hub_ref, request.window_days, request.expires_in_days
        )
    await require_public_sources(
        session,
        family_id=family_id,
        sources=tuple(
            SourceRef("medical_records", cid, member_id) for cid in request.condition_ids
        ),
        member_ids=frozenset({member_id}),
    )
    try:
        sections = await require_available_sections(
            session, user_id=current.user_id, family_id=family_id, sections=request.sections
        )
        effective = effective_report_sections(
            sections, condition_scoped=bool(request.condition_ids)
        )
    except ReportSelectionError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, selection_error_detail(exc)
        ) from None
    return ReportScope(
        tuple(sections),
        tuple(effective),
        frozenset(request.condition_ids),
        None,
        request.window_days,
        request.expires_in_days,
    )


async def _assemble(
    session: AsyncSession,
    *,
    current: CurrentUser,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    scope: ReportScope,
    as_of: datetime.datetime,
    reason: str,
) -> ReportOut:
    try:
        return await assemble_egress_report(
            session,
            family_id=family_id,
            member_id=member_id,
            scope=scope,
            principal=current.principal,
            reason=reason,
            as_of=as_of,
            created_by_user_id=current.user_id,
            expires_at=as_of + datetime.timedelta(days=scope.expires_in_days),
        )
    except ReportUnavailableError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, REPORT_UNAVAILABLE) from None


async def preview_report(
    session: AsyncSession,
    *,
    current: CurrentUser,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    scope: ReportScope,
    format_preferences: RenderPreferencesOut,
    now: datetime.datetime,
) -> ReportPreviewOut:
    """Owns no commit, mints nothing, counts no access. ``scope`` comes from
    ``resolve_report_scope`` under the caller's family freeze."""
    identity = review_identity(current)
    report = await _assemble(
        session,
        current=current,
        family_id=family_id,
        member_id=member_id,
        scope=scope,
        as_of=now,
        reason="report review preview",
    )
    expires = now + REVIEW_TTL
    claims = ReportReviewClaims(
        v=_VERSION,
        purpose=_PURPOSE,
        policy=CURRENT_REVIEW_POLICY,
        uid=str(identity.user_id),
        sid=str(identity.session_id),
        tv=identity.token_version,
        did=str(identity.device_id) if identity.device_id else None,
        de=identity.device_epoch,
        bcid=str(identity.browser_context_id) if identity.browser_context_id else None,
        be=identity.browser_epoch,
        realm=identity.realm,
        iss=identity.issuer,
        aud=identity.audience,
        av=identity.deployment_epoch,
        family_id=str(family_id),
        member_id=str(member_id),
        sections=list(scope.sections),
        effective_sections=list(scope.effective_sections),
        condition_ids=sorted(str(c) for c in scope.condition_ids),
        hub_ref=scope.hub_ref,
        window_days=scope.window_days,
        expires_in_days=scope.expires_in_days,
        iat_us=_us(now),
        exp_us=_us(expires),
        digest=report_digest(report, format_preferences),
    )
    return ReportPreviewOut(
        report=report, review_token=issue_review(claims), review_expires_at=expires
    )


async def require_review(
    session: AsyncSession,
    *,
    current: CurrentUser,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    scope: ReportScope,
    review_token: str | None,
    format_preferences: RenderPreferencesOut,
    now: datetime.datetime,
    template: bool = False,
) -> ReviewedReport:
    """A current receipt for exactly this scope, reassembled at its issued instant against
    current rows and authority, must still digest the same. Missing/expired/foreign → 409
    report_review_required; any changed scope, policy, data or format → 409 report_changed.
    A template review compares person/sections/window only (it has no expiry of its own) and
    refuses a condition- or hub-scoped receipt, which cannot bless a broader definition."""
    identity = review_identity(current)
    if not review_token:
        raise review_required()
    claims = read_review(review_token, identity=identity, now=now)
    if claims.family_id != str(family_id) or claims.member_id != str(member_id):
        raise review_required()
    reviewed_scope = claims.scope()
    if template:
        if reviewed_scope.condition_ids or reviewed_scope.hub_ref is not None:
            raise report_changed()
        scope = ReportScope(
            scope.sections,
            scope.effective_sections,
            scope.condition_ids,
            scope.hub_ref,
            scope.window_days,
            reviewed_scope.expires_in_days,
        )
    if claims.policy != CURRENT_REVIEW_POLICY or reviewed_scope != scope:
        raise report_changed()
    report = await _assemble(
        session,
        current=current,
        family_id=family_id,
        member_id=member_id,
        scope=scope,
        as_of=claims.issued_at,
        reason="report review check",
    )
    digest = report_digest(report, format_preferences)
    if not hmac.compare_digest(digest, claims.digest):
        raise report_changed()
    return ReviewedReport(
        family_id=family_id,
        member_id=member_id,
        identity=identity,
        scope=scope,
        as_of=claims.issued_at,
        digest=digest,
        format_preferences=format_preferences,
    )


async def create_reviewed_report_link(
    session: AsyncSession,
    reviewed: ReviewedReport,
    *,
    created_by_user_id: uuid.UUID,
    principal: Principal,
    label: str | None,
) -> ProfileShareLink:
    """Mint the doctor-link row for a device-sealed share from a review proof. The link has
    no server password and no token yet: the sealed activate sets its authentication and the
    device makes the token, so the raw token here is discarded."""
    link, _unused = await create_report_link(
        session,
        family_id=reviewed.family_id,
        member_id=reviewed.member_id,
        sections=list(reviewed.scope.effective_sections),
        expires_in_days=reviewed.scope.expires_in_days,
        created_by_user_id=created_by_user_id,
        principal=principal,
        condition_ids=sorted(reviewed.scope.condition_ids, key=str),
        window_days=reviewed.scope.window_days,
        hub_ref=reviewed.scope.hub_ref,
        selection_policy_version=DOCTOR_SELECTION_POLICY,
        label=label,
        format_preferences=reviewed.format_preferences.model_dump(mode="json"),
    )
    return link
