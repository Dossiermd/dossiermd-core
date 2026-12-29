"""Smaller regressions in the boundary and ticket producers.

- ``peek_vault_bundle_for_family`` read a stale grant as "no keys", so a producer queued keyless
  work (a job with no ticket) instead of telling the client to retry with the current epoch.
- The document upload sealed its deferred-parse ticket without first making sure a worker
  epoch key exists (``ensure_sealing_key``), unlike every other ticket producer.
- The overwrite lookup's metadata open was attributed to the bearer token's login (or a fixed
  system actor), not to the writer's own principal.
"""

from __future__ import annotations

import datetime
import time
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

import app.db as _db
from app.api import documents as documents_api
from app.models.audit import AuditAction, AuditLog
from app.models.measurement import MetricType
from app.security import worker_ticket
from app.security.grant_context import (
    EPOCH_STORE,
    GrantRequestContext,
    _grant_ctx,
    peek_vault_bundle_for_family,
    with_vault_bundle,
)
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.services.measurement import (
    MeasurementValue,
    Overwrite,
    create_measurement,
    find_overwrite_measurements,
)
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family


def _ctx_with_grant(fid: uuid.UUID, timestamp: int, *, rotate: bool = False) -> GrantRequestContext:
    EPOCH_STORE.reset_for_tests()
    grant = seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(b"\x01" * 32)),
        bearer_token="bearer",  # noqa: S106 - the grant's AAD in a test
        method="POST",
        path="/x",
        timestamp=timestamp,
    )
    if rotate:
        # The grant's epoch is no longer known: the grant is stale.
        EPOCH_STORE.reset_for_tests()
    return GrantRequestContext(
        bearer_token="bearer",  # noqa: S106
        grant_header=grant,
        method="POST",
        path="/x",
        received_at=int(time.time()),
    )


def test_peek_surfaces_a_stale_grant_instead_of_reading_it_as_locked():
    fid = uuid.uuid4()
    ctx = _ctx_with_grant(fid, int(time.time()), rotate=True)
    tok = _grant_ctx.set(ctx)
    try:
        # Before the fix: None, and the caller queued a job with no ticket.
        with pytest.raises(HTTPException) as caught:
            peek_vault_bundle_for_family(fid)
        assert caught.value.status_code == 428
        assert caught.value.detail["code"] == "vault_grant_stale"
    finally:
        ctx.clear()
        _grant_ctx.reset(tok)

    # No grant at all, or a grant for another family: still "not unlocked here".
    tok = _grant_ctx.set(GrantRequestContext(method="POST", path="/x"))
    try:
        assert peek_vault_bundle_for_family(fid) is None
    finally:
        _grant_ctx.reset(tok)
    ctx = _ctx_with_grant(fid, int(time.time()))
    tok = _grant_ctx.set(ctx)
    try:
        assert peek_vault_bundle_for_family(uuid.uuid4()) is None
    finally:
        ctx.clear()
        _grant_ctx.reset(tok)


async def test_document_upload_ensures_a_sealing_key_before_sealing(monkeypatch):
    calls: list[int] = []

    async def spy(**_kw):
        calls.append(1)

    monkeypatch.setattr(worker_ticket, "ensure_sealing_key", spy)
    fid = uuid.uuid4()
    bundle = VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(b"\x02" * 32))
    with with_vault_bundle(bundle):
        await documents_api._ensure_parse_ticket_key(fid, exclude_from_processing=False)
        assert calls == [1]
        # A private upload seals no parse ticket.
        await documents_api._ensure_parse_ticket_key(fid, exclude_from_processing=True)
        assert calls == [1]
    # No keys in this request: nothing is sealed, nothing to ensure.
    await documents_api._ensure_parse_ticket_key(fid, exclude_from_processing=False)
    assert calls == [1]


@pytest.mark.asyncio
async def test_overwrite_lookup_audits_the_writers_principal(client):
    uid, fid, mid, _tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="tno-attribution@example.com"
    )
    at = datetime.datetime(2026, 6, 1, 10, tzinfo=datetime.UTC)

    def bundle() -> VaultKeyBundle:
        return VaultKeyBundle(family_id=fid, key_epoch=1, dk_standard=bytearray(dk_std))

    async with _db.SessionLocal() as s:
        with with_vault_bundle(bundle()):
            await create_measurement(
                s,
                family_id=fid,
                member_id=mid,
                metric_type=MetricType.other,
                custom_metric="screen_time",
                unit="min",
                measured_at=at,
                reading=MeasurementValue(90.0, None, None),
                principal=Principal.user(str(uid)),
            )
            await s.commit()
        async with _db.SessionLocal() as s2:
            before = set((await s2.scalars(select(AuditLog.id))).all())
        with with_vault_bundle(bundle()):
            [found] = await find_overwrite_measurements(
                s,
                family_id=fid,
                overwrites=[
                    Overwrite(
                        member_id=mid,
                        metric_type=MetricType.other,
                        custom_metric="screen_time",
                        measured_at=at,
                    )
                ],
                principal=Principal.worker("tno-writer"),
            )
            await s.commit()
    assert len(found) == 1
    async with _db.SessionLocal() as s:
        actors = set(
            (
                await s.scalars(
                    select(AuditLog.actor_id).where(
                        AuditLog.id.not_in(before),
                        AuditLog.family_id == fid,
                        AuditLog.action == AuditAction.key_unwrap,
                    )
                )
            ).all()
        )
    # Before the fix: the fixed system actor "tno-metadata" (no request bearer here).
    assert actors == {"tno-writer"}
