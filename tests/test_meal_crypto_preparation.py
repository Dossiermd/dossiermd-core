"""Meal image preparation ends before quota locks and encrypted persistence."""

import datetime
import io
import uuid

import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.requests import Request

from app.api.nutrition_estimate import upload_meal_photo
from app.deps import CurrentUser
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.nutrition import Meal, MealPhoto
from app.models.user import User
from app.security.locks import acquire_family_crypto_lock
from app.security.principal import Principal
from app.services import image_sanitize, meal_photo
from app.services.image_sanitize import SanitizedImage
from tests.crypto_write_cases import seed_crypto_family
from tests.file_safety_helpers import CORPUS

pytestmark = pytest.mark.security_foundation

ORIGINAL = b"original upload including metadata" * 20
PREPARED = SanitizedImage(jpeg=(CORPUS / "control.jpg").read_bytes(), width=1, height=1)


async def seed_upload(session):
    seed = await seed_crypto_family(session)
    user = User(
        id=uuid.uuid4(),
        email=f"meal-{uuid.uuid4()}@example.com",
        password_hash="unused",
        display_name="Synthetic",
    )
    session.add(user)
    await session.flush()
    session.add(Membership(family_id=seed.family_id, user_id=user.id, role=Role.owner))
    family = await session.get(Family, seed.family_id)
    family.storage_quota_bytes = 4096
    await session.commit()
    return seed, CurrentUser(user, Principal.user(str(user.id)))


class Scanner:
    async def scan_if_warm(self, data, filename):
        assert data == ORIGINAL
        return True


async def run_upload(session, seed, current, *, scanner=None):
    return await upload_meal_photo(
        request=Request({"type": "http", "headers": []}),
        family_id=seed.family_id,
        member_id=seed.member_id,
        logged_on=datetime.date(2026, 1, 15),
        meal="lunch",
        file=UploadFile(
            io.BytesIO(ORIGINAL),
            filename="meal.jpg",
            headers=Headers({"content-type": "image/jpeg"}),
        ),
        current=current,
        _flag=current,
        session=session,
        scanner=scanner or Scanner(),
        redis=None,
    )


async def test_finite_quota_upload_scans_and_sanitizes_outside_transaction(db_session, monkeypatch):
    seed, current = await seed_upload(db_session)
    phases = []

    class UnlockedScanner(Scanner):
        async def scan_if_warm(self, data, filename):
            assert not db_session.in_transaction()
            assert not db_session.info.get("family_crypto_locks")
            phases.append("scan")
            return await super().scan_if_warm(data, filename)

    async def sanitize(data, *, family_id):
        assert data == ORIGINAL
        assert not db_session.in_transaction()
        assert not db_session.info.get("family_crypto_locks")
        phases.append("sanitize")
        return PREPARED

    monkeypatch.setattr(image_sanitize, "sanitize_image_sandboxed_async", sanitize)
    result = await run_upload(db_session, seed, current, scanner=UnlockedScanner())
    assert phases == ["scan", "sanitize"]
    assert result.size_bytes == len(PREPARED.jpeg)
    photo = await db_session.get(MealPhoto, result.id)
    assert await meal_photo.read_meal_photo(db_session, photo, current.principal) == PREPARED.jpeg


async def test_quota_charges_prepared_jpeg_instead_of_original(db_session, monkeypatch):
    seed, current = await seed_upload(db_session)
    family = await db_session.get(Family, seed.family_id)
    family.storage_quota_bytes = len(PREPARED.jpeg)
    await db_session.commit()

    async def sanitize(data, *, family_id):
        return PREPARED

    monkeypatch.setattr(image_sanitize, "sanitize_image_sandboxed_async", sanitize)
    result = await run_upload(db_session, seed, current)
    assert result.size_bytes == len(PREPARED.jpeg)


@pytest.mark.parametrize(
    "change", ["membership", "viewer", "member", "quota", "user", "token", "flag"]
)
async def test_upload_rechecks_state_changed_during_preparation(db_session, monkeypatch, change):
    seed, current = await seed_upload(db_session)
    user_id = current.user.id

    async def sanitize(data, *, family_id):
        async with AsyncSession(db_session.bind, expire_on_commit=False) as competitor:
            if change == "membership":
                membership = await competitor.scalar(
                    select(Membership).where(Membership.family_id == seed.family_id)
                )
                await competitor.delete(membership)
            elif change == "viewer":
                await competitor.execute(
                    update(Membership)
                    .where(Membership.family_id == seed.family_id)
                    .values(role=Role.viewer)
                )
            elif change == "member":
                await competitor.execute(
                    update(FamilyMember)
                    .where(FamilyMember.id == seed.member_id)
                    .values(erasure_requested_at=datetime.datetime(2026, 1, 15))
                )
            elif change == "quota":
                await competitor.execute(
                    update(Family).where(Family.id == seed.family_id).values(storage_quota_bytes=0)
                )
            elif change == "flag":
                competitor.add(FeatureFlag(key="food_estimate_photo", default_enabled=False))
            else:
                values = {"is_active": False} if change == "user" else {"token_version": 1}
                await competitor.execute(update(User).where(User.id == user_id).values(**values))
            await competitor.commit()
        return PREPARED

    monkeypatch.setattr(image_sanitize, "sanitize_image_sandboxed_async", sanitize)
    expected = {"member": 404, "flag": 404, "quota": 413, "user": 401, "token": 401}.get(
        change, 403
    )
    with pytest.raises(HTTPException) as caught:
        await run_upload(db_session, seed, current)
    assert caught.value.status_code == expected
    await db_session.rollback()
    assert await db_session.scalar(select(func.count()).select_from(MealPhoto)) == 0


async def test_prepared_photo_apply_does_not_decode_or_flush_before_family_lock(
    db_session, monkeypatch
):
    seed, current = await seed_upload(db_session)

    async def reject_decode(*args, **kwargs):
        pytest.fail("prepared JPEG was decoded again")

    monkeypatch.setattr(image_sanitize, "sanitize_image_sandboxed_async", reject_decode)
    real_flush = db_session.flush

    async def guarded_flush(*args, **kwargs):
        assert seed.family_id in db_session.info.get("family_crypto_locks", {})
        return await real_flush(*args, **kwargs)

    monkeypatch.setattr(db_session, "flush", guarded_flush)
    photo = await meal_photo.apply_prepared_meal_photo(
        db_session,
        family_id=seed.family_id,
        member_id=seed.member_id,
        logged_on=datetime.date(2026, 1, 15),
        meal=Meal.lunch,
        prepared=PREPARED,
        principal=current.principal,
    )
    await db_session.commit()
    assert photo.id is not None
    assert await meal_photo.read_meal_photo(db_session, photo, current.principal) == PREPARED.jpeg


@pytest.mark.parametrize("state", ["lock", "dirty", "transaction"])
async def test_compatibility_wrapper_refuses_preparation_after_locks_or_mutation(
    db_session, monkeypatch, state
):
    seed, current = await seed_upload(db_session)
    if state == "lock":
        await acquire_family_crypto_lock(db_session, seed.family_id, blocking=True)
    elif state == "dirty":
        family = await db_session.get(Family, seed.family_id)
        family.name = "Uncommitted change"
    else:
        await db_session.begin()

    async def sanitize(data, *, family_id):
        pytest.fail("must reject locked preparation before invoking the decoder")

    monkeypatch.setattr(image_sanitize, "sanitize_image_sandboxed_async", sanitize)
    with pytest.raises(RuntimeError, match="prepare meal photo before locks or mutations"):
        await meal_photo.create_meal_photo(
            db_session,
            family_id=seed.family_id,
            member_id=seed.member_id,
            logged_on=datetime.date(2026, 1, 15),
            meal=Meal.lunch,
            data=ORIGINAL,
            principal=current.principal,
        )
