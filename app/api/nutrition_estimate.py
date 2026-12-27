"""Estimate a meal from a photo or a description — propose, confirm, then save.

Endpoints (all family-scoped, so the demo write-deny and viewer-403 walkers cover them):

* ``GET  /food-estimate/status``  — what this deployment can actually do, so a client hides
  the camera instead of offering it and failing after an upload.
* ``POST/DELETE /food-estimate/consent`` — the acting user's consent to send a photo to an
  EXTERNAL inference provider. Per user, never per unit.
* ``POST/GET/DELETE /meal-photos`` — the encrypted plate itself.
* ``POST /food-estimate`` — a PROPOSAL. Writes nothing.

Saving is ``POST /food-entries/batch`` in ``app/api/nutrition.py``: one crypto/audit
definition, never a parallel write path. Confirm-before-save is mandatory here and is a
compliance control, not just UX — what persists is user-entered data
the model pre-filled.

**Egress.** The photo only leaves the deployment when the effective chat provider is external
AND the operator enabled external AI AND the uploader has consented. The guard classifies the
provider URL that is actually used (it is sent to the sidecar per request), not the sidecar's
own address — see :func:`_photo_egress`.
"""

from __future__ import annotations

import datetime
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.uploads import conditional_image_response, read_capped, scan_uploads_if_warm
from app.audit.log import record_audit
from app.config import get_settings
from app.db import get_session
from app.deps import (
    CurrentUser,
    get_redis,
    refresh_current_user,
    require_family_access,
    require_family_member,
    require_flag,
)
from app.models.audit import AuditAction
from app.models.family import FamilyMember
from app.models.nutrition import Meal, MealPhoto
from app.models.user import User
from app.schemas import (
    EstimatedItemOut,
    FoodEstimateOut,
    FoodEstimateRequest,
    FoodEstimateStatusOut,
    MealPhotoOut,
    Nutrients,
)
from app.schemas.quota import quota_responses
from app.security.locks import acquire_family_crypto_lock
from app.services.ai_egress import ai_service_client, egress_verdict
from app.services.feature_flags import (
    PolicyAction,
    PolicyActor,
    evaluate_target_policy,
    require_target_policy,
)
from app.services.idempotency import Replayed, form_endpoint, reserve
from app.services.instance_settings import get_ai_chat_config
from app.services.malware import MalwareScanner, get_scanner
from app.services.meal_photo import (
    ALLOWED_CONTENT_TYPES,
    MAX_MEAL_PHOTO_BYTES,
    ImageRejected,
    apply_prepared_meal_photo,
    delete_meal_photo,
    prepare_meal_photo,
    read_meal_photo,
)
from app.services.measurement import require_keys_to_replace
from app.services.members import get_member
from app.services.ratelimit import ai_rate_limit

if TYPE_CHECKING:  # the estimator is imported lazily inside the handler
    from app.services.food_estimate import EstimatedItem

router = APIRouter(prefix="/families/{family_id}", tags=["nutrition"])

#: Bumped when the consent copy materially changes, so a stored grant records WHAT was agreed.
CONSENT_VERSION = "1"

#: The EU AI Act Art. 50 disclosure. Rendered on the confirm card, the physician report's
#: nutrition legend and the offline viewer. Only ever attached when a generative model was
#: actually involved — the offline parser is not an AI model and must not claim to be.
AI_DISCLOSURE = (
    "These numbers were suggested by an AI model from your photo. They are a rough "
    "estimate, not a measurement — check and correct them before saving."
)


@dataclass(frozen=True)
class _Egress:
    base_url: str | None
    external: bool
    # The provider addresses the verdict checked; the call is pinned to them.
    pinned: tuple[str, ...] = ()

    @property
    def host(self) -> str | None:
        if not self.base_url:
            return None
        return urllib.parse.urlparse(self.base_url).hostname


async def _photo_egress(session: AsyncSession) -> _Egress:
    """Classify the provider the vision call will actually use.

    The vision tier requires an EXPLICITLY configured target: without one we cannot say where
    the sidecar would forward, so there is nothing to guard and the tier is unavailable. The
    resolved URL is handed to the sidecar per request, so the value guarded is the value used.
    """
    cfg = await get_ai_chat_config(session)
    base_url = (cfg.get("base_url") or "").strip() or None
    if base_url is None:
        return _Egress(base_url=None, external=False)
    verdict = await egress_verdict(base_url)
    if verdict.blocked:  # unresolvable, or an answer that is never a provider: no vision tier
        return _Egress(base_url=None, external=False)
    return _Egress(base_url=base_url, external=verdict.external, pinned=verdict.addresses)


#: Cached ``/health`` answers as ``{service_url: (expires_at, (vision, provider))}``. The probe
#: is a 5s network round trip on a request the clients make at PAGE level — and both consent
#: handlers reuse it to build their response — so an unlucky sidecar made the camera button's
#: availability check the slowest thing on the page. It is advisory display data about the
#: operator's own configuration, so a minute of staleness costs nothing: newly configuring a
#: vision model shows up within the TTL.
_VISION_TTL_SECONDS = 60.0
_VISION_CACHE: dict[str, tuple[float, tuple[bool, str]]] = {}


async def _vision_available(base_url: str | None) -> tuple[bool, str]:
    """Ask the sidecar whether a VISION model is configured. Advisory display only —
    never an allow/deny input (``/health`` is an unauthenticated self-report)."""
    import time

    settings = get_settings()
    if not settings.ai_service_url:
        return False, ""
    cached = _VISION_CACHE.get(settings.ai_service_url)
    if cached is not None and cached[0] > time.monotonic():
        return cached[1]
    client = await ai_service_client(5)
    try:
        if client is None:
            raise RuntimeError("ai service refused by the egress check")
        async with client:
            resp = await client.get(f"{settings.ai_service_url.rstrip('/')}/health")
            resp.raise_for_status()
            health = resp.json()
    except Exception:  # noqa: BLE001 - unreachable is simply "no photo tier"
        # Cache the negative too: an unreachable sidecar is precisely the case that costs the
        # full 5s, and it is the one worth not paying per request. A sidecar that comes back
        # up is noticed within the TTL.
        _VISION_CACHE[settings.ai_service_url] = (
            time.monotonic() + _VISION_TTL_SECONDS,
            (False, ""),
        )
        return False, ""
    # Absence of vision is a MODEL fact, not a provider fact: the shipped compose stack runs a
    # reachable generative model with no vision head, so this must never be inferred from
    # provider/configured/reachable.
    answer = (bool(health.get("vision")), str(health.get("chat_provider") or ""))
    _VISION_CACHE[settings.ai_service_url] = (time.monotonic() + _VISION_TTL_SECONDS, answer)
    return answer


async def _require_photo(
    session: AsyncSession, family_id: uuid.UUID, photo_id: uuid.UUID
) -> MealPhoto:
    photo = await session.get(MealPhoto, photo_id)
    if photo is None or photo.family_id != family_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "meal photo not found")
    return photo


async def _uploader_consents(session: AsyncSession, photo: MealPhoto) -> bool:
    if photo.uploaded_by_user_id is None:
        return False
    consent = await session.scalar(
        select(User.ai_photo_consent_at).where(
            User.id == photo.uploaded_by_user_id, User.is_active.is_(True)
        )
    )
    return consent is not None


async def _require_member(
    session: AsyncSession, family_id: uuid.UUID, member_id: uuid.UUID
) -> FamilyMember:
    member = await get_member(session, family_id, member_id)
    return member


# --- capability probe ---------------------------------------------------------------------


async def _status_payload(
    session: AsyncSession, current: CurrentUser, *, family_id: uuid.UUID
) -> FoodEstimateStatusOut:
    """The probe's body as a plain function, so the consent handlers can reuse it.

    Deliberately NOT by calling the endpoint function: that one carries FastAPI
    ``Depends(...)`` defaults, and calling it directly would bind the session positionally
    onto the flag parameter.
    """
    if not (
        await evaluate_target_policy(
            session,
            PolicyActor(current.user.id),
            family_id,
            "food_estimate_photo",
            PolicyAction("read"),
        )
    ).allowed:
        return FoodEstimateStatusOut(
            text=True,
            photo=False,
            provider="",
            external=False,
            provider_host=None,
            consent_required=False,
            consent_granted=current.user.ai_photo_consent_at is not None,
        )
    egress = await _photo_egress(session)
    vision, provider = await _vision_available(egress.base_url)
    # Never offer a photo that POST /food-estimate is certain to 503: no explicit provider URL
    # in the admin AI settings, or an external provider while external AI is disabled.
    if egress.base_url is None or (egress.external and not get_settings().ai_external_enabled):
        vision = False
    return FoodEstimateStatusOut(
        text=True,
        photo=vision,
        provider=provider,
        external=egress.external,
        # The registrable hostname only: an operator's base_url is stored verbatim and
        # OpenAI-compatible gateways routinely carry a key in userinfo.
        provider_host=egress.host if egress.external else None,
        consent_required=bool(vision and egress.external),
        consent_granted=current.user.ai_photo_consent_at is not None,
    )


@router.get("/food-estimate/status", response_model=FoodEstimateStatusOut)
async def estimate_status(
    family_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("food_estimate")),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> FoodEstimateStatusOut:
    """What this deployment can do. ``text`` is always true — the offline parser needs
    nothing. Clients fetch this at PAGE level and cache it; it must never block the
    description box."""
    return await _status_payload(session, current, family_id=family_id)


# --- consent ------------------------------------------------------------------------------


@router.post("/food-estimate/consent", response_model=FoodEstimateStatusOut)
async def grant_consent(
    family_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("food_estimate_photo", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
) -> FoodEstimateStatusOut:
    """Record THIS user's consent to send their meal photos to an external provider.

    Per acting user, not per unit: a family-scoped grant would let one member permanently
    authorise transmitting photographs of every other member — including managed children
    with no login — to a third party.
    """
    current.user.ai_photo_consent_at = datetime.datetime.now(datetime.UTC)
    current.user.ai_photo_consent_version = CONSENT_VERSION
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=current.principal.actor_id,
        action=AuditAction.ai_photo_consent_grant,
        family_id=family_id,
        reason=f"version {CONSENT_VERSION}",
    )
    await session.commit()
    return await _status_payload(session, current, family_id=family_id)


@router.delete("/food-estimate/consent", response_model=FoodEstimateStatusOut)
async def withdraw_consent(
    family_id: uuid.UUID,
    _flag: CurrentUser = Depends(
        require_flag("food_estimate_photo", action=PolicyAction("revoke"))
    ),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
) -> FoodEstimateStatusOut:
    current.user.ai_photo_consent_at = None
    current.user.ai_photo_consent_version = None
    await record_audit(
        session,
        actor_type=current.principal.actor_type,
        actor_id=current.principal.actor_id,
        action=AuditAction.ai_photo_consent_withdraw,
        family_id=family_id,
    )
    await session.commit()
    return await _status_payload(session, current, family_id=family_id)


# --- the photo ------------------------------------------------------------------------------


def _meal_photo_out(photo: MealPhoto) -> MealPhotoOut:
    return MealPhotoOut(
        id=photo.id,
        member_id=photo.member_id,
        logged_on=photo.logged_on,
        meal=photo.meal.value if isinstance(photo.meal, Meal) else str(photo.meal),
        content_type=photo.image_content_type,
        size_bytes=photo.image_size_bytes,
    )


@router.post(
    "/meal-photos",
    response_description="Original create result or previously committed acknowledgement",
    response_model=MealPhotoOut,
    status_code=status.HTTP_201_CREATED,
    responses=quota_responses("storage_limit_reached", conflicts=(413,)),
)
async def upload_meal_photo(
    request: Request,
    family_id: uuid.UUID,
    member_id: uuid.UUID = Form(...),
    logged_on: datetime.date = Form(...),
    meal: str = Form("snack"),
    file: UploadFile = File(...),
    _flag: CurrentUser = Depends(require_flag("food_estimate_photo", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description=(
            "Optional opaque create key; the same key replays the original "
            "acknowledgement within the supported retry horizon."
        ),
    ),
    session: AsyncSession = Depends(get_session),
    scanner: MalwareScanner = Depends(get_scanner),
    redis=Depends(get_redis),
) -> MealPhotoOut:
    await ai_rate_limit(redis, current.user.id)
    await _require_member(session, family_id, member_id)
    content_type = (file.content_type or "").lower()
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(415, "the photo must be a JPEG, PNG or WebP image")
    data = await read_capped(file, MAX_MEAL_PHOTO_BYTES)
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "empty file")
    # End the authorization read before scanner/decoder work; neither phase needs a key.
    await session.commit()
    # Scan the ORIGINAL bytes, before any decode: an image can be a malware polyglot, and
    # re-encoding first would launder it past the scanner. Warm-only: the
    # sanitiser's re-encode is the real protection, so a cold scanner never delays this.
    await scan_uploads_if_warm(
        scanner, [(file.filename or "meal.jpg", data)], session, family_id, current.user_id
    )
    try:
        meal_enum = Meal(meal)
    except ValueError:
        meal_enum = Meal.snack

    try:
        prepared = await prepare_meal_photo(data, family_id=family_id)
    except ImageRejected as exc:
        # Undecodable, a pixel bomb, or a sandbox that could not run: the sanitiser fails
        # closed, so nothing is stored and the client falls back to describing the meal.
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, f"image_unreadable: {exc}"
        ) from exc

    # Family first, then fresh authority/target, then the finite quota's family row lock.
    await acquire_family_crypto_lock(session, family_id, blocking=True)
    await refresh_current_user(session, current)
    await require_family_member(family_id, current, session)
    await require_target_policy(
        session,
        PolicyActor(current.user.id),
        family_id,
        "food_estimate_photo",
        PolicyAction("write"),
    )
    await _require_member(session, family_id, member_id)
    # A retry after a lost answer replays the stored photo's metadata — never a
    # second blob or quota charge. After the family lock and the fresh authority/policy/member
    # checks; before the quota. Its own key, separate from the later batch confirmation's.
    reservation = await reserve(
        session,
        request,
        current.user.id,
        form_endpoint("meal_photo", family_id),
        resource=MealPhoto,
        subject={MealPhoto.member_id: member_id},
    )
    if isinstance(reservation, Replayed):
        stored = await session.get(MealPhoto, reservation.resource_id, populate_existing=True)
        if stored is None or stored.family_id != family_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "meal photo not found")
        result = _meal_photo_out(stored)
        await session.commit()
        return result
    # Storage admission on the sanitized JPEG is inside apply_prepared_meal_photo.
    photo = await apply_prepared_meal_photo(
        session,
        family_id=family_id,
        member_id=member_id,
        logged_on=logged_on,
        meal=meal_enum,
        prepared=prepared,
        principal=current.principal,
        uploaded_by_user_id=current.user_id,
    )
    if reservation is not None:
        reservation.resource_id = photo.id
    await session.commit()
    return _meal_photo_out(photo)


@router.get("/meal-photos/{photo_id}")
async def get_meal_photo(
    request: Request,
    family_id: uuid.UUID,
    photo_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("food_estimate_photo")),
    current: CurrentUser = Depends(require_family_access),
    session: AsyncSession = Depends(get_session),
) -> Response:
    # The family-scoped lookup happens FIRST and the ETag comparison second, so a 304 for a
    # row the caller may not see is impossible by construction: a foreign or unknown id 404s
    # regardless of If-None-Match, and the endpoint is never an existence oracle.
    photo = await _require_photo(session, family_id, photo_id)
    try:
        data = await read_meal_photo(session, photo, current.principal)
    except ImageRejected as exc:
        from app.services.file_safety import FILE_SECURITY_HEADERS

        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "no image for this photo", headers=FILE_SECURITY_HEADERS
        ) from exc
    from app.services.file_safety import SIGNATURE_BYTES, classify_file, file_response_headers

    safety = classify_file("photo.jpg", "image/jpeg", data[:SIGNATURE_BYTES])
    version = photo.updated_at
    if version.tzinfo is None:
        version = version.replace(tzinfo=datetime.UTC)
    headers = file_response_headers(photo_id, safety, download=False)
    headers["etag"] = f'"{version.timestamp()}"'
    await session.commit()  # persist the audit row before conditional publication
    not_modified = conditional_image_response(request, version, headers=headers)
    if not_modified is not None:
        return not_modified
    return Response(content=data, media_type=safety.content_type, headers=headers)


@router.delete("/meal-photos/{photo_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_meal_photo(
    family_id: uuid.UUID,
    photo_id: uuid.UUID,
    _flag: CurrentUser = Depends(require_flag("food_estimate_photo", action=PolicyAction("erase"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
) -> None:
    """The cancel path: the user abandoned the confirm card. (A cron sweep catches the rest.)"""
    # Without this family's keys a stored row is never deleted (428 ``vault_locked``).
    await require_keys_to_replace(session, family_id)
    photo = await _require_photo(session, family_id, photo_id)
    await delete_meal_photo(session, photo, current.principal)
    await session.commit()


# --- the proposal ---------------------------------------------------------------------------


@router.post("/food-estimate", response_model=FoodEstimateOut)
async def estimate_food(
    family_id: uuid.UUID,
    req: FoodEstimateRequest,
    _flag: CurrentUser = Depends(require_flag("food_estimate", action=PolicyAction("write"))),
    current: CurrentUser = Depends(require_family_member),
    session: AsyncSession = Depends(get_session),
    redis=Depends(get_redis),
) -> FoodEstimateOut:
    """Propose diary rows from a description or a photo. **Writes nothing.**"""
    from app.services.food_estimate import (
        estimate_from_description,
        resolve_vision_items,
        vision_items,
    )

    await ai_rate_limit(redis, current.user.id)
    await _require_member(session, family_id, req.member_id)
    if bool(req.description and req.description.strip()) == bool(req.meal_photo_id):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "provide exactly one of description or meal_photo_id",
        )

    if req.meal_photo_id is None:
        items = await estimate_from_description(
            session, family_id, req.member_id, req.description or ""
        )
        # The offline parser is not a model; no AI disclosure is attached.
        return FoodEstimateOut(items=[_item_out(i) for i in items], ai_disclosure="")

    await _require_photo_policy(session, current, family_id)
    photo = await _require_photo(session, family_id, req.meal_photo_id)
    if photo.member_id != req.member_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "meal photo not found")

    settings = get_settings()
    if not settings.ai_service_url:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "photo estimation is unavailable")
    egress = await _photo_egress(session)
    if egress.base_url is None:
        # Nothing explicitly configured ⇒ we cannot say where the sidecar would forward.
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "photo estimation is unavailable")
    # The egress guard runs BEFORE consent: a refused provider is a 503, and consent is
    # never consulted (asking someone to consent to something we will not do is nonsense).
    if egress.external and not settings.ai_external_enabled:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "sending photos to an external AI provider is disabled on this deployment",
        )
    if egress.external and current.user.ai_photo_consent_at is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "ai_photo_consent_required")
    if egress.external and not await _uploader_consents(session, photo):
        # The photo's own uploader decides whether it may leave; an unknown
        # uploader (an older photo, a restore, an import) never consented.
        raise HTTPException(status.HTTP_409_CONFLICT, "ai_photo_uploader_consent_required")

    # Decrypt, CLOSE the boundary, commit the key_unwrap row, and only THEN call the model:
    # never hold an unwrapped DEK or a pooled connection across a slow inference call.
    image = await read_meal_photo(session, photo, current.principal)
    await session.commit()
    await _require_photo_policy(session, current, family_id)

    if egress.external:
        await record_audit(
            session,
            actor_type=current.principal.actor_type,
            actor_id=current.principal.actor_id,
            action=AuditAction.meal_photo_estimate_external,
            family_id=family_id,
            resource=str(photo.id),
        )
        await session.commit()
        await _require_photo_policy(session, current, family_id)

    await session.commit()  # release the fresh metadata admission read before inference
    try:
        raw_items = await vision_items(
            image, base_url=egress.base_url, note=None, pinned=egress.pinned
        )
    except Exception as exc:  # noqa: BLE001 - degrade to the describe-it path, never 500
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "photo estimation is unavailable"
        ) from exc
    if not raw_items:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "could not read that photo")
    items = await resolve_vision_items(session, family_id, req.member_id, raw_items)
    return FoodEstimateOut(
        meal_photo_id=photo.id,
        items=[_item_out(i) for i in items],
        ai_disclosure=AI_DISCLOSURE,
    )


async def _require_photo_policy(
    session: AsyncSession, current: CurrentUser, family_id: uuid.UUID
) -> None:
    for feature in ("food_estimate", "food_estimate_photo"):
        await require_target_policy(
            session, PolicyActor(current.user.id), family_id, feature, PolicyAction("execute")
        )


def _item_out(item: EstimatedItem) -> EstimatedItemOut:
    return EstimatedItemOut(
        name=item.name,
        quantity=item.quantity,
        serving_unit=item.serving_unit,
        nutrients=Nutrients(**item.nutrients) if item.nutrients is not None else None,
        confidence=item.confidence,
        source=item.source,
        raw_text=item.raw_text,
    )
