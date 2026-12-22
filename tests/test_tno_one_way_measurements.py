"""The one-way measurement path is family-specific and explicit.

1. A grant for one family says nothing about another: a mirror into the person's second
   ``tno_v3`` family stays on the one-way path instead of failing ``vault_grant_family_mismatch``.
2. An interactive write with no keys is refused with 428 ``vault_locked``; only a request that
   carries ``X-DossierMD-Background-Write: 1`` (or a write-only API token, or a worker) is
   written keyless. A keyless overwrite of a custom series is refused, never duplicated.
"""

from __future__ import annotations

import time
import uuid

import pytest
from sqlalchemy import select

import app.db as _db
from app.models.family import Family, FamilyMember, Membership, Role
from app.models.measurement import Measurement
from app.models.user import User
from app.security.boundary import provision_tno_family_key
from app.security.envelope import ENVELOPE_V2_1, ENVELOPE_V3, envelope_version
from app.security.grant_context import (
    BACKGROUND_WRITE_HEADER,
    EPOCH_STORE,
    GrantRequestContext,
    _grant_ctx,
    has_active_vault_bundle_or_grant,
    keyless_write_permitted,
    with_vault_bundle,
)
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from app.security.xwing import xwing_keygen
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family

MARKER = {BACKGROUND_WRITE_HEADER: "1"}


def _grant(fid: uuid.UUID, dk_std: bytes, token: str, method: str, path: str, seed=None) -> str:
    return seal_vault_grant(
        epoch=EPOCH_STORE.current_epoch(),
        bundle=VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            priv_vault_seed=bytearray(seed) if seed is not None else None,
        ),
        bearer_token=token,
        method=method,
        path=path,
        timestamp=int(time.time()),
    )


def _reading(mid: uuid.UUID, at: str, **extra) -> dict:
    return {
        "member_id": str(mid),
        "metric_type": "heart_rate",
        "value": 68.0,
        "unit": "bpm",
        "measured_at": at,
    } | extra


async def _rows(fid: uuid.UUID) -> list[Measurement]:
    async with _db.SessionLocal() as s:
        return list(
            (await s.execute(select(Measurement).where(Measurement.family_id == fid))).scalars()
        )


async def _second_tno_family(user_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """A second ``tno_v3`` family the same login belongs to, with their own self person."""
    async with _db.SessionLocal() as s:
        fam = Family(name="Second unit")
        s.add(fam)
        await s.flush()
        member = FamilyMember(family_id=fam.id, user_id=user_id, display_name="Owner", is_self=True)
        s.add_all([member, Membership(user_id=user_id, family_id=fam.id, role=Role.owner)])
        await s.flush()
        await provision_tno_family_key(
            s,
            fam.id,
            owner_user_id=user_id,
            wrapped_vk=b"client-wrapped-vk-placeholder",
            pub_vault=xwing_keygen().public_key,
            pub_vault_private=xwing_keygen().public_key,
        )
        await s.commit()
        return fam.id, member.id


@pytest.mark.asyncio
async def test_mirror_into_a_second_tno_family_stays_one_way_under_the_first_familys_grant(
    client,
):
    uid, fid, mid, tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="two-families@example.com"
    )
    sib_fid, sib_mid = await _second_tno_family(uid)
    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/measurements"

    r = await client.post(
        path,
        headers={
            "Authorization": f"Bearer {token}",
            "X-Vault-Grant": _grant(fid, dk_std, token, "POST", path),
        },
        json=_reading(mid, "2026-06-01T10:00:00Z"),
    )
    # Before the fix: 403 vault_grant_family_mismatch (the sibling was opened with fid's grant).
    assert r.status_code == 201, r.text

    primary = await _rows(fid)
    mirror = await _rows(sib_fid)
    assert len(primary) == 1 and envelope_version(primary[0].value_ciphertext) == ENVELOPE_V2_1
    assert len(mirror) == 1 and mirror[0].member_id == sib_mid
    assert mirror[0].origin_id == primary[0].id
    # The sibling's keys were never presented: its copy is sealed one-way to its pub_vault.
    assert envelope_version(mirror[0].value_ciphertext) == ENVELOPE_V3


@pytest.mark.asyncio
async def test_an_overwrite_of_a_mirrored_copy_never_files_a_second_reading(client):
    """The reading was logged in the other family. Without keys a re-import finds the copy
    stored and adds nothing; with keys it leaves the equal copy alone."""
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _vpkp = await _seed_tno_family(
        email="mirrored-overwrite@example.com"
    )
    other_fid, other_mid = await _second_tno_family(uid)
    token = create_token(str(uid), "access", token_version=tv)
    auth = {"Authorization": f"Bearer {token}"}
    at = "2026-06-01T10:00:00Z"
    other = f"/families/{other_fid}/measurements/batch"
    r = await client.post(
        other, headers={**auth, **MARKER}, json={"measurements": [_reading(other_mid, at)]}
    )
    assert r.status_code == 201, r.text
    [primary] = await _rows(other_fid)
    [mirror] = await _rows(fid)
    assert mirror.origin_id == primary.id

    batch = f"/families/{fid}/measurements/batch"
    single = f"/families/{fid}/measurements"
    r = await client.post(
        batch,
        headers={**auth, **MARKER},
        json={"measurements": [_reading(mid, at, overwrite=True)]},
    )
    assert (r.status_code, r.json()) == (201, [])
    r = await client.post(
        single, headers={**auth, **MARKER}, json=_reading(mid, at, overwrite=True, source="device")
    )
    assert r.json() == {"id": str(mirror.id), "idempotent_replay": True}

    # The first request with keys folds the waiting batch, which re-seals its rows once.
    previous = None
    for _ in range(2):
        r = await client.post(
            batch,
            headers={
                **auth,
                "X-Vault-Grant": _grant(fid, dk_std, token, "POST", batch, seed=vault_kp.seed),
            },
            json={"measurements": [_reading(mid, at, overwrite=True)]},
        )
        assert r.status_code == 201, r.text
        assert [(m["id"], m["value"]) for m in r.json()] == [(str(mirror.id), 68.0)]
        [stored] = await _rows(fid)
        assert previous in (None, stored.value_ciphertext)
        previous = stored.value_ciphertext
        assert stored.origin_id == primary.id
        [kept] = await _rows(other_fid)
        assert (kept.id, kept.value_ciphertext) == (primary.id, primary.value_ciphertext)

    # The original loses its writer (as when a connector or an erased login wrote it): the
    # keyed overwrite above stamped the copy, so a keyless re-import still finds it.
    async with _db.SessionLocal() as session:
        (await session.get(Measurement, primary.id)).written_by_user_id = None
        await session.commit()
    r = await client.post(
        batch,
        headers={**auth, **MARKER},
        json={"measurements": [_reading(mid, at, overwrite=True)]},
    )
    assert (r.status_code, r.json()) == (201, [])
    assert [m.id for m in await _rows(fid)] == [mirror.id]


@pytest.mark.asyncio
async def test_a_mixed_overwrite_batch_keeps_a_new_custom_readings_name(client):
    """One item lands on a mirrored copy, the other is new: refreshing the copy's day must not
    turn the new reading's name into its blind token for the answer and the mirrors."""
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _vpkp = await _seed_tno_family(
        email="mixed-custom@example.com"
    )
    other_fid, other_mid = await _second_tno_family(uid)
    token = create_token(str(uid), "access", token_version=tv)
    auth = {"Authorization": f"Bearer {token}"}
    mood = {"metric_type": "other", "custom_metric": "mood", "unit": None, "value": 5.0}
    r = await client.post(
        f"/families/{other_fid}/measurements/batch",
        headers={**auth, **MARKER},
        json={"measurements": [_reading(other_mid, "2026-06-01T10:00:00Z", **mood)]},
    )
    assert r.status_code == 201, r.text
    batch = f"/families/{fid}/measurements/batch"
    r = await client.post(
        batch,
        headers={
            **auth,
            "X-Vault-Grant": _grant(fid, dk_std, token, "POST", batch, seed=vault_kp.seed),
        },
        json={
            "measurements": [
                _reading(mid, f"2026-06-01T{hour}:00:00Z", overwrite=True, **mood)
                for hour in (10, 11)
            ]
        },
    )
    assert r.status_code == 201, r.text
    assert [m["custom_metric"] for m in r.json()] == ["mood", "mood"]
    assert len(await _rows(fid)) == 2


def test_the_key_check_is_family_specific():
    EPOCH_STORE.reset_for_tests()
    fid, other = uuid.uuid4(), uuid.uuid4()
    header = _grant(fid, b"\x01" * 32, "bearer", "POST", "/x")
    ctx = GrantRequestContext(
        bearer_token="bearer",  # noqa: S106 - a test AAD value
        grant_header=header,
        method="POST",
        path="/x",
        received_at=int(time.time()),
    )
    tok = _grant_ctx.set(ctx)
    try:
        assert has_active_vault_bundle_or_grant(other) is False
        assert has_active_vault_bundle_or_grant(fid) is True
        assert has_active_vault_bundle_or_grant(other) is False  # cached, not re-opened
        assert ctx.grant_family_id == fid
        # An unopenable grant is "present": the keyed path must raise its own typed error.
        ctx2 = GrantRequestContext(bearer_token="bearer", grant_header="AAAA", method="POST")  # noqa: S106
        _grant_ctx.set(ctx2)
        assert has_active_vault_bundle_or_grant(fid) is True
    finally:
        ctx.clear()
        _grant_ctx.reset(tok)


def test_keyless_writes_are_permitted_only_outside_a_request_or_when_marked():
    assert keyless_write_permitted() is True  # worker / cron / CLI: no request at all
    bundle = VaultKeyBundle(family_id=uuid.uuid4(), key_epoch=1, dk_standard=bytearray(32))
    with with_vault_bundle(bundle):
        assert keyless_write_permitted() is True  # a worker ticket context has no method
    tok = _grant_ctx.set(GrantRequestContext(method="POST", path="/x"))
    try:
        assert keyless_write_permitted() is False  # an ordinary interactive request
    finally:
        _grant_ctx.reset(tok)
    tok = _grant_ctx.set(GrantRequestContext(method="POST", path="/x", blind_ingest_only=True))
    try:
        assert keyless_write_permitted() is True  # write-only token / accepted background write
    finally:
        _grant_ctx.reset(tok)


@pytest.mark.asyncio
async def test_interactive_write_without_keys_is_refused_and_only_the_marker_goes_one_way(
    client,
):
    uid, fid, mid, tv, _dk, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="marker@example.com", mask_member_name=True
    )
    auth = {"Authorization": f"Bearer {create_token(str(uid), 'access', token_version=tv)}"}
    single = f"/families/{fid}/measurements"
    batch = f"/families/{fid}/measurements/batch"

    # No keys and no marker: the ordinary 428, on both endpoints. Before the fix both were 201
    # and silently written one-way.
    r = await client.post(single, headers=auth, json=_reading(mid, "2026-06-01T10:00:00Z"))
    assert r.status_code == 428, r.text
    assert r.json()["detail"]["code"] == "vault_locked"
    r = await client.post(
        batch, headers=auth, json={"measurements": [_reading(mid, "2026-06-01T11:00:00Z")]}
    )
    assert r.status_code == 428, r.text
    assert r.json()["detail"]["code"] == "vault_locked"
    # A marker with any other value is not the marker.
    r = await client.post(
        single,
        headers={**auth, BACKGROUND_WRITE_HEADER: "true"},
        json=_reading(mid, "2026-06-01T10:00:00Z"),
    )
    assert r.status_code == 428, r.text
    assert await _rows(fid) == []

    # The explicit background write is taken keyless.
    r = await client.post(
        single, headers={**auth, **MARKER}, json=_reading(mid, "2026-06-01T10:00:00Z")
    )
    assert r.status_code == 201, r.text
    r = await client.post(
        batch,
        headers={**auth, **MARKER},
        json={"measurements": [_reading(mid, "2026-06-01T11:00:00Z", overwrite=True)]},
    )
    assert r.status_code == 201, r.text
    rows = await _rows(fid)
    assert len(rows) == 2
    assert all(envelope_version(m.value_ciphertext) == ENVELOPE_V3 for m in rows)


@pytest.mark.asyncio
async def test_the_marker_is_ignored_when_the_familys_keys_are_present(client):
    uid, fid, mid, tv, dk_std, _dkp, _vkp, _vpkp = await _seed_tno_family(
        email="marker-keys@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/measurements"
    r = await client.post(
        path,
        headers={
            "Authorization": f"Bearer {token}",
            "X-Vault-Grant": _grant(fid, dk_std, token, "POST", path),
            **MARKER,
        },
        json=_reading(mid, "2026-06-01T10:00:00Z"),
    )
    assert r.status_code == 201, r.text
    rows = await _rows(fid)
    assert [envelope_version(m.value_ciphertext) for m in rows] == [ENVELOPE_V2_1]


@pytest.mark.asyncio
async def test_keyless_overwrite_of_a_custom_series_is_refused_not_duplicated(client):
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _vpkp = await _seed_tno_family(
        email="custom-overwrite@example.com", mask_member_name=True
    )
    token = create_token(str(uid), "access", token_version=tv)
    auth = {"Authorization": f"Bearer {token}"}
    path = f"/families/{fid}/measurements"
    custom = {
        "member_id": str(mid),
        "metric_type": "other",
        "custom_metric": "screen_time",
        "unit": "min",
        "measured_at": "2026-06-01T00:00:00Z",
    }
    r = await client.post(path, headers={**auth, **MARKER}, json={**custom, "value": 90.0})
    assert r.status_code == 201, r.text

    # The stored name is a keyed blind index: without keys nothing can be matched. Before the
    # fix this answered 201 and filed a second reading beside the first.
    r = await client.post(
        path, headers={**auth, **MARKER}, json={**custom, "value": 120.0, "overwrite": True}
    )
    assert r.status_code == 428, r.text
    assert r.json()["detail"]["code"] == "vault_locked"
    assert len(await _rows(fid)) == 1

    # With the family's keys (and the ingest seed for the one-way row) the overwrite replaces it.
    r = await client.post(
        path,
        headers={
            **auth,
            "X-Vault-Grant": _grant(fid, dk_std, token, "POST", path, seed=vault_kp.seed),
        },
        json={**custom, "value": 120.0, "overwrite": True},
    )
    assert r.status_code == 201, r.text
    rows = await _rows(fid)
    assert len(rows) == 1
    assert envelope_version(rows[0].value_ciphertext) == ENVELOPE_V2_1


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["single", "batch"])
async def test_an_overwrite_with_a_spelling_variant_replaces_a_sealed_reading(client, via):
    """The stored names are blind indexes here, so the variant is matched on the decrypted name
    and the new reading keeps the stored spelling. A device's name is still matched as sent."""
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _vpkp = await _seed_tno_family(
        email=f"sealed-variant-{via}@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/measurements" + ("/batch" if via == "batch" else "")

    async def send(name: str, value: float, source: str) -> dict:
        body = _reading(
            mid,
            "2026-06-01T10:00:00Z",
            metric_type="other",
            custom_metric=name,
            unit="mmol/L",
            value=value,
            overwrite=True,
            source=source,
        )
        r = await client.post(
            path,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Vault-Grant": _grant(fid, dk_std, token, "POST", path, seed=vault_kp.seed),
            },
            json={"measurements": [body]} if via == "batch" else body,
        )
        assert r.status_code == 201, r.text
        return r.json()[0] if via == "batch" else r.json()

    await send("Ketones", 0.4, "manual")
    stored = await send("ketones", 0.9, "manual")
    assert (stored["custom_metric"], stored["value"]) == ("Ketones", 0.9)
    assert len(await _rows(fid)) == 1
    await send("KETONES", 0.7, "device")
    assert len(await _rows(fid)) == 2


@pytest.mark.asyncio
async def test_two_sealed_spellings_in_one_overwrite_batch_are_both_kept(client):
    """The stored names cannot be read before matching, so neither item may stand in for the
    other: the one on file is replaced and the other is added."""
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _vpkp = await _seed_tno_family(
        email="sealed-pair@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/measurements/batch"

    async def send(*pairs: tuple[str, float]) -> list[tuple[str, float]]:
        r = await client.post(
            path,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Vault-Grant": _grant(fid, dk_std, token, "POST", path, seed=vault_kp.seed),
            },
            json={
                "source": "manual",
                "measurements": [
                    _reading(
                        mid,
                        "2026-06-01T10:00:00Z",
                        metric_type="other",
                        custom_metric=name,
                        unit="mmol/L",
                        value=value,
                        overwrite=True,
                        source="manual",
                    )
                    for name, value in pairs
                ],
            },
        )
        assert r.status_code == 201, r.text
        return [(m["custom_metric"], m["value"]) for m in r.json()]

    await send(("Ketones", 0.1))
    assert await send(("ketones", 0.9), ("Ketones", 0.4)) == [("ketones", 0.9), ("Ketones", 0.4)]
    assert len(await _rows(fid)) == 2
    assert await send(("ketones", 0.8), ("Ketones", 0.3)) == [("ketones", 0.8), ("Ketones", 0.3)]
    assert len(await _rows(fid)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", [None, "KETONES"])
async def test_one_sealed_overwrite_batch_keeps_one_spelling(client, stored):
    """The readings are at different instants, so they are one series with one name: the one
    already on file when a reading in the batch replaces it, else the first one sent."""
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _vpkp = await _seed_tno_family(
        email=f"sealed-one-{stored}@example.com"
    )
    token = create_token(str(uid), "access", token_version=tv)
    path = f"/families/{fid}/measurements/batch"

    async def send(*items: tuple[str, int, bool]) -> set[str]:
        r = await client.post(
            path,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Vault-Grant": _grant(fid, dk_std, token, "POST", path, seed=vault_kp.seed),
            },
            json={
                "source": "manual",
                "measurements": [
                    _reading(
                        mid,
                        f"2026-06-01T{hour}:00:00Z",
                        metric_type="other",
                        custom_metric=name,
                        unit="mmol/L",
                        value=0.4,
                        overwrite=overwrite,
                        source="manual",
                    )
                    for name, hour, overwrite in items
                ],
            },
        )
        assert r.status_code == 201, r.text
        return {m["custom_metric"] for m in r.json()}

    if stored:
        await send((stored, 12, True))
    names = await send(("Ketones", 10, True), ("ketones", 11, False), ("kEtones", 12, True))
    assert names == {stored or "Ketones"}
    assert len(await _rows(fid)) == 3


@pytest.mark.asyncio
async def test_a_renamed_batch_overwrite_never_reaches_a_reading_it_was_not_checked_for(client):
    """An editor of one unit cannot delete a reading mirrored to a unit they have no part in. The
    name they send matches nothing, and taking the batch's other spelling must not change that."""
    uid, fid, mid, tv, dk_std, _dkp, vault_kp, _vpkp = await _seed_tno_family(
        email="mirror-owner@example.com"
    )
    other_fid, _ = await _second_tno_family(uid)
    async with _db.SessionLocal() as s:
        editor = User(email="mirror-editor@example.com", display_name="Editor", is_active=True)
        s.add(editor)
        await s.flush()
        s.add(Membership(user_id=editor.id, family_id=fid, role=Role.member))
        await s.commit()
        editor_id, editor_tv = editor.id, editor.token_version
    path = f"/families/{fid}/measurements/batch"

    async def send(user_id, token_version, *items: tuple[str, int, bool]):
        token = create_token(str(user_id), "access", token_version=token_version)
        return await client.post(
            path,
            headers={
                "Authorization": f"Bearer {token}",
                "X-Vault-Grant": _grant(fid, dk_std, token, "POST", path, seed=vault_kp.seed),
            },
            json={
                "source": "manual",
                "measurements": [
                    _reading(
                        mid,
                        f"2026-06-01T{hour}:00:00Z",
                        metric_type="other",
                        custom_metric=name,
                        unit="mmol/L",
                        value=0.4,
                        overwrite=overwrite,
                        source="manual",
                    )
                    for name, hour, overwrite in items
                ],
            },
        )

    r = await send(uid, tv, ("Blood ketones", 10, False))
    assert r.status_code == 201, r.text
    [original] = await _rows(fid)
    [copy] = await _rows(other_fid)
    assert copy.origin_id == original.id

    refused = await send(editor_id, editor_tv, ("Blood ketones", 10, True))
    assert refused.status_code == 409, refused.text
    r = await send(editor_id, editor_tv, ("Blood ketones", 12, False), ("Blood  ketones", 10, True))
    assert r.status_code == 201, r.text
    assert original.id in {m.id for m in await _rows(fid)}
    assert [m.id for m in await _rows(other_fid)] == [copy.id]
