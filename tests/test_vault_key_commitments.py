"""Every tno_v3 bundle is checked against the family's stored
key commitments. The device that makes a family's keys sends their commitments at sign-up, and
nothing records them later; a family missing one may read but never write.
"""

from __future__ import annotations

import time
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

import app.db as _db
from app.models.family import Membership, Role
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord, RecordType
from app.models.user import User
from app.security.boundary import open_family_cipher
from app.security.envelope import generate_dek
from app.security.grant_context import EPOCH_STORE, with_vault_bundle
from app.security.key_commitment import commit_private, commit_standard
from app.security.principal import Principal
from app.security.tokens import create_token
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from tests.test_tno_grants_and_lazy_batches import _seed_tno_family


def _bundle(fid, dk_std, dk_priv=None, *, epoch: int = 1) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=fid,
        key_epoch=epoch,
        dk_standard=bytearray(dk_std),
        dk_private=bytearray(dk_priv) if dk_priv is not None else None,
    )


def _clone(bundle: VaultKeyBundle) -> VaultKeyBundle:
    return _bundle(bundle.family_id, bundle.dk_standard, bundle.dk_private, epoch=bundle.key_epoch)


def _headers(token: str, path: str, bundle: VaultKeyBundle, method: str = "GET") -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "X-Vault-Grant": seal_vault_grant(
            epoch=EPOCH_STORE.current_epoch(),
            bundle=bundle,
            bearer_token=token,
            method=method,
            path=path,
            timestamp=int(time.time()),
        ),
    }


async def _family(email: str):
    uid, fid, mid, tv, dk_std, dk_priv, _vkp, _vpkp = await _seed_tno_family(
        email=email, commitments=False
    )
    return uid, fid, mid, create_token(str(uid), "access", token_version=tv), dk_std, dk_priv


async def _record(fid, mid, uid, dk_std, dk_priv, *, private: bool) -> None:
    """One stored v2.1 record title, in the private slot when ``private``."""
    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, dk_std, dk_priv)):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="seed") as c:
                rec = MedicalRecord(
                    family_id=fid,
                    member_id=mid,
                    record_type=RecordType.note,
                    title_ciphertext=b"",
                    exclude_from_processing=private,
                )
                s.add(rec)
                await s.flush()
                rec.title_ciphertext = c.encrypt(
                    b"Seeded", context=rec.aad_context("title_ciphertext"), private=private
                )
        await s.commit()


async def _stored(fid) -> tuple[bytes | None, bytes | None]:
    async with _db.SessionLocal() as s:
        row = (await s.execute(select(FamilyKey).where(FamilyKey.family_id == fid))).scalar_one()
        return row.kc_std, row.kc_priv


async def _set_commitments(fid, dk_std, dk_priv) -> None:
    async with _db.SessionLocal() as s:
        row = (await s.execute(select(FamilyKey).where(FamilyKey.family_id == fid))).scalar_one()
        row.kc_std = commit_standard(dk_std, fid, row.key_epoch)
        row.kc_priv = commit_private(dk_priv, fid, row.key_epoch)
        await s.commit()


async def _member_login(fid, email: str) -> str:
    async with _db.SessionLocal() as s:
        user = User(email=email, display_name="Member", is_active=True)
        s.add(user)
        await s.flush()
        s.add(Membership(user_id=user.id, family_id=fid, role=Role.member))
        await s.commit()
        return create_token(str(user.id), "access", token_version=user.token_version)


def _code(r) -> str | None:
    detail = r.json().get("detail")
    return detail.get("code") if isinstance(detail, dict) else None


def _record_body(mid) -> dict:
    return {"member_id": str(mid), "record_type": "note", "title": "Written"}


@pytest.mark.asyncio
async def test_sign_up_stores_the_commitments_the_device_sent(client):
    """A commitment recorded from a later request could be a
    wrong key (a client bug, a second owner) and lock the family out; the device that made the
    keys sends both commitments when it creates the family, for both slots."""
    from tests.test_tno_opaque_auth import _opaque_register_helper

    reg = await _opaque_register_helper(
        client, email="kc-signup@example.com", password="Correct-Horse-Battery-77!"
    )
    fid = reg["family_id"]
    assert await _stored(fid) == (
        commit_standard(reg["dk_std"], fid, 1),
        commit_private(reg["dk_priv"], fid, 1),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("kc_std", None),
        ("kc_priv", None),
        ("kc_std", b"\x01" * 31),
        ("kc_priv", b"\x01" * 33),
        # Only the canonical unpadded spelling, nothing skipped.
        ("kc_std", "noisy"),
        ("kc_priv", "padded"),
    ],
)
async def test_sign_up_without_both_commitments_creates_nothing(client, field, value):
    from app.models.family import Family
    from app.security.opaque import b64u_encode
    from tests.test_tno_account_support import register_finish_body, register_start

    email = f"kc-signup-{field}-{value if isinstance(value, str) else value is None}@example.com"
    started, blind = await register_start(client, email=email, password="Correct-Horse-77!")
    assert started.status_code == 200, started.text
    body, _ = register_finish_body(started.json(), blind, email=email, password="Correct-Horse-77!")
    if value is None:
        del body[field]
    elif value == "noisy":
        body[field] = "!*" + body[field] + " \n"
    elif value == "padded":
        body[field] = body[field] + "="
    else:
        body[field] = b64u_encode(value)

    r = await client.post("/auth/opaque/register/finish", json=body)

    assert r.status_code == 422, r.text
    fid = uuid.UUID(started.json()["family_id"])
    async with _db.SessionLocal() as s:
        assert await s.get(Family, fid) is None
        assert (await s.scalar(select(FamilyKey.id).where(FamilyKey.family_id == fid))) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["owner", "member"])
async def test_a_family_missing_its_commitments_may_read_but_never_write(client, who):
    """Defence in depth: should a family ever lack its commitments (a database edit, a broken
    restore), no request records them and no key writes, so no key can become the family's."""
    _uid, fid, mid, owner_token, dk_std, dk_priv = await _family(f"kc-gap-{who}@example.com")
    token = (
        owner_token if who == "owner" else await _member_login(fid, f"kc-gap-{who}-2@example.com")
    )
    path = f"/families/{fid}/records"
    fake = _bundle(fid, generate_dek(), generate_dek())

    r = await client.get(path, headers=_headers(token, path, _clone(fake)))
    assert r.status_code == 200, r.text
    r = await client.post(
        path,
        json=_record_body(mid),
        headers=_headers(token, path, _clone(fake), method="POST"),
    )
    assert r.status_code == 409, r.text
    assert _code(r) == "vault_keys_not_recorded"
    assert await _stored(fid) == (None, None)
    async with _db.SessionLocal() as s:
        assert (
            await s.scalar(select(MedicalRecord.id).where(MedicalRecord.family_id == fid))
        ) is None

    # Even the real keys write nothing until the commitments exist.
    r = await client.post(
        path,
        json=_record_body(mid),
        headers=_headers(token, path, _bundle(fid, dk_std, dk_priv), method="POST"),
    )
    assert r.status_code == 409, r.text
    assert await _stored(fid) == (None, None)


@pytest.mark.asyncio
async def test_a_members_full_bundle_writes_once_the_commitments_exist(client):
    """With both commitments stored from sign-up, a member's bundle that
    carries the private key writes, whatever the owner's own requests carried."""
    _uid, fid, mid, _owner_token, dk_std, dk_priv = await _family("kc-full-member@example.com")
    await _set_commitments(fid, dk_std, dk_priv)
    token = await _member_login(fid, "kc-full-member-2@example.com")
    path = f"/families/{fid}/records"

    r = await client.post(
        path,
        json=_record_body(mid),
        headers=_headers(token, path, _bundle(fid, dk_std, dk_priv), method="POST"),
    )
    assert r.status_code == 201, r.text


@pytest.mark.asyncio
async def test_matching_keys_are_served_once_commitments_are_stored(client):
    uid, fid, mid, token, dk_std, dk_priv = await _family("kc-match@example.com")
    await _set_commitments(fid, dk_std, dk_priv)
    await _record(fid, mid, uid, dk_std, dk_priv, private=False)
    path = f"/families/{fid}/records"

    r = await client.get(path, headers=_headers(token, path, _bundle(fid, dk_std, dk_priv)))

    assert r.status_code == 200, r.text
    assert [row["title"] for row in r.json()] == ["Seeded"]


def _spy_signals(monkeypatch) -> list[dict]:
    import app.services.secops.collector as collector

    seen: list[dict] = []

    def spy(kind, **kwargs) -> None:
        seen.append({"kind": kind, **kwargs})

    monkeypatch.setattr(collector, "emit", spy)
    return seen


@pytest.mark.asyncio
async def test_a_grant_with_the_right_epoch_and_wrong_keys_is_refused_with_no_data(
    client, monkeypatch
):
    """With commitments stored, another key at the family's epoch is refused where the
    handler needs keys, whatever data the family holds, and raises one signal naming the
    member who sent it."""
    from app.services.secops.signals import SignalKind

    uid, fid, mid, token, dk_std, dk_priv = await _family("kc-stored-wrong@example.com")
    await _set_commitments(fid, dk_std, dk_priv)
    await _record(fid, mid, uid, dk_std, dk_priv, private=False)
    path = f"/families/{fid}/records"
    seen = _spy_signals(monkeypatch)

    r = await client.get(path, headers=_headers(token, path, _bundle(fid, generate_dek())))

    assert r.status_code == 403, r.text
    assert _code(r) == "vault_keys_unrecognised"
    mismatches = [e for e in seen if e["kind"] == SignalKind.VAULT_KEY_COMMITMENT_MISMATCH]
    assert mismatches == [
        {
            "kind": SignalKind.VAULT_KEY_COMMITMENT_MISMATCH,
            "user_id": uid,
            "target_ref": str(fid),
        }
    ]


@pytest.mark.asyncio
async def test_an_outsider_cannot_raise_the_key_alert_against_a_family(client, monkeypatch):
    """The sign-in pre-check runs before any membership check, so a
    signed-in user outside a family who sends wrong keys for it must raise no signal against
    it, whatever route the request names."""
    from app.services.secops.signals import SignalKind

    _uid, fid, _mid, _token, dk_std, dk_priv = await _family("kc-alert-victim@example.com")
    await _set_commitments(fid, dk_std, dk_priv)
    _uid2, fid2, _mid2, token2, _std2, _priv2 = await _family("kc-alert-outsider@example.com")
    seen = _spy_signals(monkeypatch)

    for path in ("/me", f"/families/{fid2}/records", f"/families/{fid}/records"):
        for _ in range(3):
            await client.get(path, headers=_headers(token2, path, _bundle(fid, generate_dek())))

    assert [e for e in seen if e["kind"] == SignalKind.VAULT_KEY_COMMITMENT_MISMATCH] == []


@pytest.mark.asyncio
async def test_a_server_installed_bundle_with_wrong_keys_is_refused_at_the_cipher_open(
    client, monkeypatch
):
    """Worker tickets, API keys, MCP tokens and emergency releases all install their bundle
    through ``with_vault_bundle`` / ``install_request_vault_bundle``: the open checks it too, and
    a mismatch there raises the signal with no user (the server unwrapped those keys itself)."""
    from app.services.secops.signals import SignalKind

    uid, fid, _mid, _token, dk_std, dk_priv = await _family("kc-installed@example.com")
    await _set_commitments(fid, dk_std, dk_priv)
    seen = _spy_signals(monkeypatch)

    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, generate_dek())):
            with pytest.raises(HTTPException) as err:
                async with open_family_cipher(s, fid, Principal.worker("test"), reason="t"):
                    pass
    assert err.value.status_code == 403
    assert err.value.detail["code"] == "vault_keys_unrecognised"
    assert [e for e in seen if e["kind"] == SignalKind.VAULT_KEY_COMMITMENT_MISMATCH] == [
        {"kind": SignalKind.VAULT_KEY_COMMITMENT_MISMATCH, "user_id": None, "target_ref": str(fid)}
    ]

    async with _db.SessionLocal() as s:
        with with_vault_bundle(_bundle(fid, dk_std, dk_priv)):
            async with open_family_cipher(s, fid, Principal.user(str(uid)), reason="t") as c:
                assert c.has_private_key


@pytest.mark.asyncio
async def test_a_wrong_epoch_is_still_todays_428(client):
    uid, fid, mid, token, dk_std, dk_priv = await _family("kc-epoch@example.com")
    await _set_commitments(fid, dk_std, dk_priv)
    await _record(fid, mid, uid, dk_std, dk_priv, private=False)
    path = f"/families/{fid}/records"

    r = await client.get(path, headers=_headers(token, path, _bundle(fid, dk_std, epoch=2)))

    assert r.status_code == 428, r.text
    assert _code(r) == "vault_key_epoch_mismatch"


@pytest.mark.asyncio
async def test_a_bundle_for_another_family_records_nothing(client):
    _uid, fid, _mid, token, dk_std, _dk_priv = await _family("kc-other@example.com")
    other = uuid.uuid4()
    path = f"/families/{fid}/records"

    r = await client.get(path, headers=_headers(token, path, _bundle(other, dk_std)))

    # An empty family reads without keys, so the mismatch may never surface here.
    assert r.status_code in (200, 403, 404), r.text
    assert await _stored(fid) == (None, None)


@pytest.mark.asyncio
async def test_a_login_outside_the_family_cannot_record_for_it(client):
    _uid, fid, _mid, _token, dk_std, dk_priv = await _family("kc-outsider@example.com")
    uid2, fid2, _mid2, token2, _std2, _priv2 = await _family("kc-outsider-2@example.com")
    path = f"/families/{fid2}/records"

    # A grant sealed for the first family, sent by the second family's owner.
    r = await client.get(path, headers=_headers(token2, path, _bundle(fid, dk_std, dk_priv)))

    assert r.status_code in (200, 403), r.text
    assert await _stored(fid) == (None, None)


@pytest.mark.asyncio
async def test_the_sign_in_check_never_writes_or_locks(client, monkeypatch):
    """The check at sign-in only reads, for
    an owner too, so it can neither record a wrong key nor wait on (or lose to) a family lock."""
    import app.security.locks as locks
    from app.security.grant_context import GrantRequestContext, _grant_ctx, check_request_grant

    uid, fid, _mid, token, _dk_std, _dk_priv = await _family("kc-prelude@example.com")
    calls: list[bool] = []

    async def spy(session, family_id, *, blocking: bool = False) -> bool:
        calls.append(blocking)
        return True

    monkeypatch.setattr(locks, "acquire_family_crypto_lock", spy)
    path = f"/families/{fid}/records"
    ctx = GrantRequestContext(
        bearer_token=token,
        grant_header=_headers(token, path, _bundle(fid, generate_dek(), generate_dek()))[
            "X-Vault-Grant"
        ],
        method="GET",
        path=path,
        raw_path=path,
        received_at=int(time.time()),
    )
    reset = _grant_ctx.set(ctx)
    try:
        async with _db.SessionLocal() as s:
            await s.get(User, uid)
            await check_request_grant(s, uid)
            assert not s.sync_session.dirty and not s.sync_session.new
            assert fid in ctx.checked and fid in ctx.unrecorded
    finally:
        ctx.clear()
        _grant_ctx.reset(reset)
    assert calls == []
    assert await _stored(fid) == (None, None)


@pytest.mark.asyncio
async def test_a_family_created_by_the_server_starts_with_its_commitments():
    # The server makes a new family's keys, so it records their commitments at once: no gap a
    # member could fill with another key before the owner's first request (piece 1a review).
    from app.security.rotation import build_tno_family_key

    fid = uuid.uuid4()
    key, _member_key, bundle, _phrase = await build_tno_family_key(
        fid, owner_user_id=uuid.uuid4(), owner_pub_kem=None
    )
    try:
        assert key.kc_std == commit_standard(bundle.dk_standard, fid, 1)
        assert bundle.dk_private is not None
        assert key.kc_priv == commit_private(bundle.dk_private, fid, 1)
    finally:
        bundle.zeroize()


@pytest.mark.asyncio
async def test_a_family_not_under_device_keys_records_nothing(client):
    """Only a ``tno_v3`` family has commitments: another kind of key row is never marked as
    missing them, and nothing is recorded on it."""
    from app.security.grant_context import GrantRequestContext, _grant_ctx, check_request_grant

    uid, fid, _mid, token, dk_std, dk_priv = await _family("kc-legacy@example.com")
    async with _db.SessionLocal() as s:
        row = (await s.execute(select(FamilyKey).where(FamilyKey.family_id == fid))).scalar_one()
        row.custody_mode = "legacy_kms"
        await s.commit()
    path = f"/families/{fid}/records"
    ctx = GrantRequestContext(
        bearer_token=token,
        grant_header=_headers(token, path, _bundle(fid, dk_std, dk_priv))["X-Vault-Grant"],
        method="GET",
        path=path,
        raw_path=path,
        received_at=int(time.time()),
    )
    reset = _grant_ctx.set(ctx)
    try:
        async with _db.SessionLocal() as s:
            await s.get(User, uid)
            await s.commit()
            await check_request_grant(s, uid)
            assert fid not in ctx.unrecorded
    finally:
        ctx.clear()
        _grant_ctx.reset(reset)
    assert await _stored(fid) == (None, None)


@pytest.mark.asyncio
async def test_a_demo_family_starts_with_its_commitments(client):
    from app.models.family import Family
    from app.security.boundary import (
        deterministic_demo_vault_bundle,
        provision_demo_tno_family_key,
    )

    async with _db.SessionLocal() as s:
        user = User(email="kc-demo@example.com", display_name="Demo", is_active=True)
        fam = Family(name="Demo Unit")
        s.add_all([user, fam])
        await s.flush()
        s.add(Membership(user_id=user.id, family_id=fam.id, role=Role.owner))
        await s.flush()
        key, _code_unused = await provision_demo_tno_family_key(s, fam.id, owner_user_id=user.id)
        await s.commit()
        fid = fam.id
    bundle = deterministic_demo_vault_bundle(fid, key_epoch=1)
    try:
        assert bundle.dk_private is not None
        assert await _stored(fid) == (
            commit_standard(bundle.dk_standard, fid, 1),
            commit_private(bundle.dk_private, fid, 1),
        )
    finally:
        bundle.zeroize()


@pytest.mark.asyncio
async def test_a_read_does_not_fold_batches_under_keys_not_yet_recorded(client):
    """Folding a pending batch rewrites rows under the family's keys, so a keyed read does not
    fold while those keys may not write; once the commitments are stored it does."""
    from app.security.boundary import _keyed_read_should_fold
    from app.security.grant_context import GrantRequestContext, _grant_ctx, check_request_grant

    uid, fid, _mid, _tv, dk_std, dk_priv, vkp, vpkp = await _seed_tno_family(
        email="kc-fold-owner@example.com", commitments=False, mask_member_name=True
    )
    async with _db.SessionLocal() as s:
        member = User(email="kc-fold-member@example.com", display_name="Member", is_active=True)
        s.add(member)
        await s.flush()
        s.add(Membership(user_id=member.id, family_id=fid, role=Role.member))
        await s.commit()
        member_id = member.id
    token = create_token(str(member_id), "access", token_version=0)
    path = f"/families/{fid}/records"

    async def should_fold() -> bool:
        bundle = VaultKeyBundle(
            family_id=fid,
            key_epoch=1,
            dk_standard=bytearray(dk_std),
            dk_private=bytearray(dk_priv),
            priv_vault_seed=bytearray(vkp.seed),
            priv_vault_private_seed=bytearray(vpkp.seed),
        )
        ctx = GrantRequestContext(
            bearer_token=token,
            grant_header=_headers(token, path, bundle)["X-Vault-Grant"],
            method="GET",
            path=path,
            raw_path=path,
            received_at=int(time.time()),
        )
        reset = _grant_ctx.set(ctx)
        try:
            async with _db.SessionLocal() as s:
                await check_request_grant(s, uid)
                return await _keyed_read_should_fold(s, fid, Principal.user(str(member_id)))
        finally:
            ctx.clear()
            _grant_ctx.reset(reset)

    assert await should_fold() is False
    assert await _stored(fid) == (None, None)
    await _set_commitments(fid, dk_std, dk_priv)
    assert await should_fold() is True


@pytest.mark.asyncio
async def test_a_public_link_holder_cannot_raise_the_key_alert(client, monkeypatch):
    """a public capability route runs no sign-in check, so an
    intake-link holder who adds a bearer and a grant with wrong keys for the family gets no
    keys and raises no signal against it, and the submit does not fail with a 500."""
    from app.services.secops.signals import SignalKind
    from tests.capability_client import handle_headers

    uid, fid, mid, tv, dk_std, dk_priv, vkp, vpkp = await _seed_tno_family(
        email="kc-intake@example.com", commitments=False, mask_member_name=True
    )
    full = _bundle(fid, dk_std, dk_priv)
    full.priv_vault_seed = bytearray(vkp.seed)
    full.priv_vault_private_seed = bytearray(vpkp.seed)
    await _set_commitments(fid, dk_std, dk_priv)
    token = create_token(str(uid), "access", token_version=tv)
    mint_path = f"/families/{fid}/members/{mid}/intake-links"
    link = await client.post(
        mint_path,
        json={"password_protect": True},
        headers=_headers(token, mint_path, full, "POST"),
    )
    assert link.status_code == 201, link.text
    opened = await handle_headers(client, "intake", link.json()["url"].rsplit("token=", 1)[-1])
    assert isinstance(opened, dict), opened.text
    seen = _spy_signals(monkeypatch)

    for path, body in (
        ("/capabilities/intake/meta", {}),
        (
            "/capabilities/intake/submit",
            {"answers": {"allergies": [{"type": "allergy", "substance": "Penicillin"}]}},
        ),
    ):
        for bearer in ("junk", token):
            r = await client.post(
                path,
                json=body,
                headers={
                    **opened,
                    **_headers(bearer, path, _bundle(fid, generate_dek()), "POST"),
                    "X-Share-Password": link.json()["password"],
                },
            )
            assert r.status_code < 500, (path, r.status_code, r.text)

    assert [e for e in seen if e["kind"] == SignalKind.VAULT_KEY_COMMITMENT_MISMATCH] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("password_protect", [False, True])
async def test_a_public_intake_link_opens_without_the_family_keys(client, password_protect):
    """The person filling in the form has no account and no keys: the form opens without the
    sealed name, and the answers are stored for review."""
    from tests.capability_client import handle_headers

    uid, fid, mid, tv, dk_std, dk_priv, vkp, vpkp = await _seed_tno_family(
        email="intake-open@example.com", commitments=False, mask_member_name=True
    )
    full = _bundle(fid, dk_std, dk_priv)
    full.priv_vault_seed = bytearray(vkp.seed)
    full.priv_vault_private_seed = bytearray(vpkp.seed)
    await _set_commitments(fid, dk_std, dk_priv)
    mint_path = f"/families/{fid}/members/{mid}/intake-links"
    link = await client.post(
        mint_path,
        json={"password_protect": password_protect},
        headers=_headers(
            create_token(str(uid), "access", token_version=tv), mint_path, full, "POST"
        ),
    )
    assert link.status_code == 201, link.text
    opened = await handle_headers(client, "intake", link.json()["url"].rsplit("token=", 1)[-1])
    assert isinstance(opened, dict), opened.text
    if password_protect:
        opened["X-Share-Password"] = link.json()["password"]

    meta = await client.post("/capabilities/intake/meta", json={}, headers=opened)
    assert meta.status_code == 200, meta.text
    assert meta.json()["person_name"] == "this person"
    assert meta.json()["requires_password"] is password_protect
    form = await client.post("/capabilities/intake/catalog", json={}, headers=opened)
    assert form.status_code == 200, form.text
    sent = await client.post(
        "/capabilities/intake/submit",
        json={"answers": {"allergies": [{"type": "allergy", "substance": "Penicillin"}]}},
        headers=opened,
    )
    assert (sent.status_code, sent.json()) == (200, {"ok": True}), sent.text


@pytest.mark.asyncio
async def test_a_member_naming_another_family_raises_no_alert_against_it(client, monkeypatch):
    """the signal needs a member of the family the keys were sent for."""
    from app.services.secops.signals import SignalKind

    _uid, fid, _mid, _token, dk_std, dk_priv = await _family("kc-n2-victim@example.com")
    await _set_commitments(fid, dk_std, dk_priv)
    _uid2, fid2, _mid2, token2, _s2, _p2 = await _family("kc-n2-other@example.com")
    seen = _spy_signals(monkeypatch)

    from app.security.grant_context import (
        GrantRequestContext,
        _grant_ctx,
        ensure_vault_bundle_checked,
    )

    path = f"/families/{fid2}/records"
    ctx = GrantRequestContext(
        bearer_token=token2,
        grant_header=_headers(token2, path, _bundle(fid, generate_dek()))["X-Vault-Grant"],
        method="GET",
        path=path,
        raw_path=path,
        received_at=int(time.time()),
    )
    ctx.user_id = _uid2
    reset = _grant_ctx.set(ctx)
    try:
        async with _db.SessionLocal() as s:
            with pytest.raises(HTTPException) as err:
                await ensure_vault_bundle_checked(s, fid)
    finally:
        ctx.clear()
        _grant_ctx.reset(reset)
    assert err.value.detail["code"] == "vault_keys_unrecognised"
    assert [e for e in seen if e["kind"] == SignalKind.VAULT_KEY_COMMITMENT_MISMATCH] == []


@pytest.mark.asyncio
async def test_an_installed_bundle_keeps_and_restores_the_deferred_signal():
    """``with_vault_bundle`` saves and restores a deferred signal with the
    refusal it belongs to, and installing a new bundle drops both."""
    from app.security.grant_context import (
        GrantRequestContext,
        _grant_ctx,
        install_request_vault_bundle,
    )

    fid = uuid.uuid4()
    ctx = GrantRequestContext()
    ctx.rejected[fid] = HTTPException(403, detail={"code": "vault_keys_unrecognised"})
    ctx.unsignalled.add(fid)
    reset = _grant_ctx.set(ctx)
    try:
        with with_vault_bundle(_bundle(fid, generate_dek())):
            assert fid not in ctx.unsignalled and fid not in ctx.rejected
        assert fid in ctx.unsignalled and fid in ctx.rejected
        install_request_vault_bundle(_bundle(fid, generate_dek()))
        assert fid not in ctx.unsignalled and fid not in ctx.rejected
    finally:
        ctx.clear()
        _grant_ctx.reset(reset)
