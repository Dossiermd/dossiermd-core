"""Device-sealed emergency access (ADR-0061).

The owner's device makes one key epoch per grant: Share A wrapped to the contact family's
vault key, Share B (v5 frame) wrapped to the recovery service, and K_emergency sealed under the
family key. It keeps a snapshot sealed under K_emergency. On release the server rewraps Share B
to the contact and MOVES the snapshot to a released copy; the contact's device joins the shares.
The server never holds both shares and never mints a live link for the family.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import json
import os
import uuid
from urllib.parse import quote

import pytest
from httpx import ASGITransport
from pydantic import SecretStr
from sqlalchemy import select

from app import db
from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
from app.models.family_key import FamilyKey
from app.models.outward import (
    BLOB_DELETED,
    BLOB_RELEASED,
    EmergencySnapshot,
    OutwardBlob,
)
from app.models.report import ProfileShareLink
from app.models.user import User
from app.security import outward_seal as seal
from app.security.envelope import unwrap_key_from_xwing, wrap_key_to_xwing
from app.security.xwing import xwing_keygen_derand
from tests.outward_helpers import Device, device_member, open_handle
from tests.report_review_cases import enforced_mode  # noqa: F401

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]


@pytest.fixture(autouse=True)
def _recovery_service_as_development_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recovery service here runs on a generated seed and token, but as the untouched
    development stack: no relay, so its warnings need not be delivered unless a test sets
    DM_ENVIRONMENT. The real-deployment rule is pinned in ``test_tno_recovery_service_client.py``."""
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)


BODY = {"member_name": "", "sections": [], "note": "emergency snapshot"}


@pytest.fixture
async def hsm(monkeypatch):
    from app.config import get_settings
    from app.services.recovery_hsm_client import (
        RecoveryHsmClient,
        get_recovery_hsm_client,
        set_recovery_hsm_client_for_tests,
    )
    from recovery_hsm.main import RecoveryHsmState, create_recovery_hsm_app

    clock = [int(datetime.datetime.now(datetime.UTC).timestamp())]
    token = "hsm-service-token-" + "e" * 32
    # Patch the live Settings: clearing the cache would drop every other fixture's settings
    # patch (the per-test erasure ledger directory among them) for the rest of the test.
    monkeypatch.setattr(get_settings(), "recovery_hsm_token", SecretStr(token))
    app = create_recovery_hsm_app(
        RecoveryHsmState(
            seed=b"\x24" * 32, service_token=token, db_path=":memory:", clock=lambda: clock[0]
        )
    )
    previous = get_recovery_hsm_client()
    set_recovery_hsm_client_for_tests(RecoveryHsmClient(transport=ASGITransport(app=app)))
    try:
        yield clock
    finally:
        set_recovery_hsm_client_for_tests(previous)


class Owner:
    """The owner's device: it alone ever holds both shares and K_emergency."""

    def __init__(self, dev: Device, mid: str, contact: Device, conn_id: str) -> None:
        self.dev, self.mid, self.contact, self.conn_id = dev, mid, contact, conn_id
        self.k: dict[int, bytes] = {}
        self.approvals: dict[int, bytes] = {}

    async def keys(
        self,
        grant_id: uuid.UUID,
        epoch: int,
        *,
        delay_hours: int = 0,
        private=False,
        owner_id: uuid.UUID | None = None,
        approval: bytes | None = None,
    ):
        from app.services.recovery_hsm_client import get_recovery_hsm_client

        async with db.SessionLocal() as session:
            contact_fk = await session.scalar(
                select(FamilyKey).where(FamilyKey.family_id == self.contact.fid)
            )
            owner = await session.get(User, self.dev.reg["user_id"])
            assert contact_fk is not None and owner is not None
            pub_vault, email = bytes(contact_fk.pub_vault), owner.email
        pub_recovery = await get_recovery_hsm_client().get_pub_recovery()
        share_a, share_b = os.urandom(32), os.urandom(32)
        k = seal.emergency_key(
            share_a, share_b, family_id=self.dev.fid, grant_id=grant_id, epoch=epoch
        )
        self.k[epoch] = k
        dk = self.dev.reg["dk_priv"] if private else self.dev.reg["dk_std"]
        slot = seal.SLOT_PRIVATE if private else seal.SLOT_STANDARD
        if approval is None:
            # The settings the person approved, sealed under the same family key.
            approval = seal.seal_approval(
                bytes(dk),
                slot=slot,
                family_id=uuid.UUID(str(self.dev.fid)),
                grant_id=grant_id,
                record=seal.approval_json(
                    seq=epoch,
                    grant_id=grant_id,
                    connection_id=uuid.UUID(self.conn_id),
                    contact_family_id=uuid.UUID(str(self.contact.fid)),
                    contact_pub_vault=pub_vault,
                    member_id=uuid.UUID(str(self.mid)),
                    delay_hours=delay_hours,
                    include_private=private,
                ),
            )
        self.approvals[epoch] = approval
        return {
            "epoch": epoch,
            "wrapped_share_a": seal.b64u(
                wrap_key_to_xwing(pub_vault, share_a, aad=seal.share_a_aad(grant_id, epoch))
            ),
            "wrapped_share_b": seal.b64u(
                wrap_key_to_xwing(
                    pub_recovery,
                    seal.share_b_frame_v5(
                        grant_id=grant_id,
                        owner_id=owner_id or uuid.UUID(str(self.dev.reg["user_id"])),
                        contact=seal.contact_hash(email),
                        delay_seconds=delay_hours * 3600,
                        epoch=epoch,
                        share_b=share_b,
                    ),
                    aad=seal.share_b_aad(grant_id, epoch),
                )
            ),
            "wrapped_emergency_key": seal.b64u(
                seal.wrap_under_family_key(
                    bytes(dk),
                    slot=seal.SLOT_PRIVATE if private else seal.SLOT_STANDARD,
                    secret=k,
                    aad=seal.emergency_key_aad(grant_id, epoch),
                )
            ),
            "approval": seal.b64u(approval),
        }

    async def grant(self, *, delay_hours: int = 0, sections=("records",)) -> str:
        """Create the grant (no keys yet: they bind its id), then set its first epoch."""
        made = await self.dev.post(
            f"/families/{self.dev.fid}/break-glass-grants",
            {
                "member_id": self.mid,
                "connection_id": self.conn_id,
                "sections": list(sections),
                "delay_hours": delay_hours,
            },
        )
        assert made.status_code == 201, made.text
        gid = made.json()["id"]
        assert made.json()["rekey_required"] is True and made.json()["key_epoch"] == 0
        keyed = await self.patch(
            gid, {"emergency_keys": await self.keys(uuid.UUID(gid), 1, delay_hours=delay_hours)}
        )
        assert keyed.status_code == 200, keyed.text
        assert keyed.json()["key_epoch"] == 1 and keyed.json()["rekey_required"] is False
        return gid

    async def patch(self, gid: str, body: dict):  # type: ignore[no-untyped-def]
        path = f"/families/{self.dev.fid}/break-glass-grants/{gid}"
        return await self.dev.client.patch(path, json=body, headers=self.dev.headers("PATCH", path))

    async def snapshot(self, gid: str) -> str:
        base = f"/families/{self.dev.fid}/breakglass/grants/{gid}/snapshot"
        prepared = await self.dev.post(f"{base}/prepare")
        assert prepared.status_code == 201, prepared.text
        out = prepared.json()
        epoch = out["epoch"]
        assert out["purpose"] == "emergency" and out["grant_id"] == gid
        assert out["member_id"] == self.mid and out["link_id"] is None
        # The device unwraps K_emergency with its family key: the same key it made.
        slot, k = seal.unwrap_under_family_key(
            bytes(self.dev.reg["dk_std"]),
            value=seal.b64u_decode(out["wrapped_key"]),
            aad=seal.emergency_key_aad(uuid.UUID(gid), epoch),
        )
        assert slot == seal.SLOT_STANDARD and k == self.k[epoch]
        body = json.dumps(out["report"]).encode()
        envelope = seal.seal(
            purpose="emergency",
            blob_id=uuid.UUID(out["blob_id"]),
            plaintext=seal.frame(
                seal.meta_json(
                    as_of=out["as_of"],
                    content_type="application/json",
                    filename=None,
                    subject_label=None,
                ),
                body,
            ),
            k_link=k,
        )
        put = await self.dev.put(
            f"/families/{self.dev.fid}/outward-blobs/{out['blob_id']}", envelope
        )
        assert put.status_code == 204, put.text
        done = await self.dev.post(f"{base}/activate", {"blob_id": out["blob_id"], "epoch": epoch})
        assert done.status_code == 204, done.text
        return out["blob_id"]


async def _pair(client) -> tuple[Owner, Device]:
    owner, mid = await device_member(client, "em-owner")
    contact, _ = await device_member(client, "em-contact")
    conn = await owner.post(
        f"/units/{owner.fid}/connections", {"target_family_id": str(contact.fid)}
    )
    assert conn.status_code == 201, conn.text
    accepted = await contact.post(f"/connections/{conn.json()['id']}/accept")
    assert accepted.status_code == 200, accepted.text
    return Owner(owner, mid, contact, conn.json()["id"]), contact


async def _request_and_release(owner: Owner, contact: Device, clock: list[int]) -> dict:
    made = await contact.post(f"/connections/{owner.conn_id}/break-glass", {"member_id": owner.mid})
    assert made.status_code == 201, made.text
    clock[0] += 120  # the recovery service holds every request at least a minute
    polled = await contact.get(f"/connections/{owner.conn_id}/break-glass")
    assert polled.status_code == 200, polled.text
    [row] = [r for r in polled.json() if r["id"] == made.json()["id"]]
    assert row["status"] == "released" and row["url"] is None
    return row


def _join(contact: Device, owner: Owner, gid: str, release: dict) -> bytes:
    """The contact's device: both shares unwrapped with its vault key, K_emergency derived."""
    kp = xwing_keygen_derand(bytes(contact.reg["pv_seed"]))
    epoch, rid = release["epoch"], uuid.UUID(release["request_id"])
    share_a = unwrap_key_from_xwing(
        kp,
        seal.b64u_decode(release["wrapped_share_a"]),
        aad=seal.share_a_aad(uuid.UUID(gid), epoch),
    )
    share_b = unwrap_key_from_xwing(
        kp,
        seal.b64u_decode(release["wrapped_share_b_release"]),
        aad=seal.share_b_release_aad(uuid.UUID(gid), rid, epoch),
    )
    return seal.emergency_key(
        share_a,
        share_b,
        family_id=uuid.UUID(str(owner.dev.fid)),
        grant_id=uuid.UUID(gid),
        epoch=epoch,
    )


async def _open(client, token: str, k: bytes) -> dict:
    handle = await open_handle(client, "report", token)
    meta = await client.post("/capabilities/report/meta", json={}, headers=handle)
    assert meta.status_code == 200, meta.text
    assert meta.json()["sealed"] is True and meta.json()["needs_link_key"] is True
    got = await client.post("/capabilities/report/sealed", json={}, headers=handle)
    assert got.status_code == 200, got.text
    assert "no-store" in got.headers["cache-control"]
    _meta, body = seal.unframe(seal.open_envelope(got.content, k_link=k))
    return json.loads(body)


# --- tests ----------------------------------------------------------------------------------


async def test_emergency_round_trip_moves_the_snapshot_and_closes_the_epoch(client, hsm):
    owner, contact = await _pair(client)
    gid = await owner.grant()
    blob_id = await owner.snapshot(gid)
    listed = await owner.dev.get(f"/families/{owner.dev.fid}/break-glass-grants")
    [g] = listed.json()
    assert g["snapshot_as_of"] is not None
    release = await _request_and_release(owner, contact, hsm)
    em = release["emergency"]
    assert em is not None and em["epoch"] == 1 and em["snapshot"] is not None
    # K_emergency's info names the owner family: the server says which one.
    assert em["owner_family_id"] == str(owner.dev.fid)
    snap = em["snapshot"]
    assert snap["url"].endswith("/report#token=" + quote(snap["token"], safe=""))
    k = _join(contact, owner, gid, em)
    assert k == owner.k[1]
    report = await _open(client, em["snapshot"]["token"], k)
    assert "sections" in report
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(blob_id))
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        link = await session.scalar(
            select(ProfileShareLink).where(ProfileShareLink.blob_id == uuid.UUID(blob_id))
        )
        assert blob is not None and grant is not None and link is not None
        # MOVED, not copied: the same blob row, now released, and no snapshot pointer left.
        assert blob.state == BLOB_RELEASED
        assert await session.get(EmergencySnapshot, grant.id) is None
        assert grant.epoch_released is True
        assert link.password_hash is None and link.sealing == "v1"
        assert link.expires_at == blob.expires_at
        assert (
            await session.scalar(
                select(BreakGlassRequest.release_epoch).where(
                    BreakGlassRequest.id == uuid.UUID(em["request_id"])
                )
            )
            == 1
        )
    # The epoch is closed: no further snapshot until the device sets a new one.
    base = f"/families/{owner.dev.fid}/breakglass/grants/{gid}/snapshot"
    closed = await owner.dev.post(f"{base}/prepare")
    assert (
        closed.status_code == 409 and closed.json()["detail"]["code"] == "emergency_rekey_required"
    )
    listed = await owner.dev.get(f"/families/{owner.dev.fid}/break-glass-grants")
    assert listed.json()[0]["rekey_required"] is True
    pending = await owner.dev.get(f"/families/{owner.dev.fid}/outward/pending")
    assert pending.json()["emergency"] == [{"grant_id": gid, "reason": "rekey_required"}]
    # A new epoch reopens it, and the released copy stays readable meanwhile.
    rekeyed = await owner.patch(gid, {"emergency_keys": await owner.keys(uuid.UUID(gid), 2)})
    assert rekeyed.status_code == 200, rekeyed.text
    await owner.snapshot(gid)
    assert "sections" in await _open(client, em["snapshot"]["token"], k)


async def test_the_recovery_service_clock_holds_a_backdated_veto_deadline(client, hsm):
    """A database writer who backdates ``veto_deadline`` still cannot release early: Share B
    is held by the recovery service on its own clock until the grant's delay has passed."""
    owner, contact = await _pair(client)
    gid = await owner.grant(delay_hours=24)
    await owner.snapshot(gid)
    made = await contact.post(f"/connections/{owner.conn_id}/break-glass", {"member_id": owner.mid})
    assert made.status_code == 201, made.text
    rid = uuid.UUID(made.json()["id"])
    async with db.SessionLocal() as session:
        req = await session.get(BreakGlassRequest, rid)
        assert req is not None
        req.veto_deadline = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
        await session.commit()

    hsm[0] += 3600
    early = await contact.get(f"/connections/{owner.conn_id}/break-glass")
    [row] = [r for r in early.json() if r["id"] == str(rid)]
    assert row["status"] == "pending" and row["emergency"] is None
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None and grant.epoch_released is False
        assert await session.get(EmergencySnapshot, grant.id) is not None

    hsm[0] += 24 * 3600
    late = await contact.get(f"/connections/{owner.conn_id}/break-glass")
    [row] = [r for r in late.json() if r["id"] == str(rid)]
    assert row["status"] == "released" and row["emergency"] is not None
    k = _join(contact, owner, gid, row["emergency"])
    assert k == owner.k[1]


async def test_the_server_never_joins_the_shares(client, hsm):
    """Release and reissue work with the server unable to derive K_emergency or to open any
    share: both shares only ever leave wrapped to the contact's vault key."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    await owner.snapshot(gid)

    def forbidden(*_a, **_k):
        raise AssertionError("the server must not open a share or derive K_emergency")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(seal, "emergency_key", forbidden)
        mp.setattr("app.security.envelope.unwrap_key_from_xwing", forbidden)
        release = await _request_and_release(owner, contact, hsm)
        em = release["emergency"]
        reissued = await contact.post(
            f"/connections/{owner.conn_id}/break-glass/{release['id']}/reissue"
        )
        assert reissued.status_code == 200, reissued.text
        again = reissued.json()["emergency"]
    # The grant stores only wrapped values; nothing the server holds opens Share A.
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None and grant.wrapped_vault_bundle is None
        assert len(grant.wrapped_share_a or b"") == 1180
    k = _join(contact, owner, gid, again)
    assert k == owner.k[1]
    # Reissue: same copy, same expiry, a new token; the old token stops working.
    assert again["snapshot"]["expires_at"] == em["snapshot"]["expires_at"]
    assert again["snapshot"]["token"] != em["snapshot"]["token"]
    assert "sections" in await _open(client, again["snapshot"]["token"], k)
    await _assert_gone(client, em["snapshot"]["token"])


async def _assert_gone(client, token: str) -> None:
    opened = await client.post("/capabilities/open", json={"purpose": "report", "token": token})
    if opened.status_code == 404:
        return
    assert opened.status_code == 200, opened.text
    gone = await client.post(
        "/capabilities/report/sealed",
        json={},
        headers={"X-Capability-Handle": opened.json()["handle"]},
    )
    assert gone.status_code == 404, gone.text


async def test_release_without_a_snapshot_still_completes(client, hsm):
    owner, contact = await _pair(client)
    await owner.grant()
    release = await _request_and_release(owner, contact, hsm)
    assert release["emergency"]["snapshot"] is None
    assert release["emergency"]["wrapped_share_b_release"]


@pytest.mark.parametrize("sections", ["future_domain", "records,future_domain"])
@pytest.mark.parametrize("with_snapshot", [True, False])
async def test_an_unknown_stored_scope_cancels_the_release(client, hsm, sections, with_snapshot):
    """A stored scope this server no longer knows releases nothing: no copy, no shares. The
    contact's next check says so instead of failing."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    if with_snapshot:
        await owner.snapshot(gid)
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None
        grant.sections = sections
        await session.commit()
    path = f"/connections/{owner.conn_id}/break-glass"
    made = await contact.post(path, {"member_id": owner.mid})
    assert made.status_code == 201, made.text
    hsm[0] += 120  # the recovery service holds every request at least a minute
    got = await contact.get(path)
    assert got.status_code == 200, got.text
    [row] = got.json()
    assert row["status"] == "cancelled" and row["emergency"] is None
    async with db.SessionLocal() as session:
        assert (await session.scalars(select(ProfileShareLink))).all() == []
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None and not grant.epoch_released


async def test_key_rules(client, hsm):
    owner, contact = await _pair(client)
    gid = await owner.grant(delay_hours=24)
    # Older or equal epochs are refused.
    stale = await owner.patch(
        gid, {"emergency_keys": await owner.keys(uuid.UUID(gid), 1, delay_hours=24)}
    )
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "emergency_epoch_stale"
    # The key must be sealed under the slot the grant covers.
    wrong = await owner.keys(uuid.UUID(gid), 2, delay_hours=24, private=True)
    slot = await owner.patch(gid, {"emergency_keys": wrong})
    assert slot.status_code == 422 and slot.json()["detail"]["code"] == "emergency_key_slot"
    # Changing the delay (bound in the HSM frame) needs a new epoch.
    bare = await owner.patch(gid, {"delay_hours": 12})
    assert bare.status_code == 409
    assert bare.json()["detail"]["code"] == "emergency_keys_required"
    # Keys can't change while a request waits on the current epoch's Share B.
    made = await contact.post(f"/connections/{owner.conn_id}/break-glass", {"member_id": owner.mid})
    assert made.status_code == 201, made.text
    busy = await owner.patch(
        gid, {"emergency_keys": await owner.keys(uuid.UUID(gid), 3, delay_hours=24)}
    )
    assert busy.status_code == 409
    assert busy.json()["detail"]["code"] == "emergency_request_pending"
    # A new grant takes no keys: they bind an id it doesn't have yet.
    early = await owner.dev.post(
        f"/families/{owner.dev.fid}/break-glass-grants",
        {
            "member_id": owner.mid,
            "connection_id": owner.conn_id,
            "emergency_keys": await owner.keys(uuid.uuid4(), 1),
        },
    )
    assert early.status_code in (200, 201, 409)


async def test_emergency_keys_carry_a_sealed_approval_the_owner_family_gets_back(client, hsm):
    """every key epoch carries the device-sealed approval of the grant settings.
    The server stores it unopened and returns it to the owner family only."""
    owner, contact = await _pair(client)
    gid = await owner.grant(delay_hours=24)
    gid_u = uuid.UUID(gid)
    listed = await owner.dev.get(f"/families/{owner.dev.fid}/break-glass-grants")
    [g] = listed.json()
    assert g["sealed_approval"] == seal.b64u(owner.approvals[1])
    # The owner's device opens it with its family key and finds what was approved.
    record = seal.open_approval(
        bytes(owner.dev.reg["dk_std"]),
        family_id=uuid.UUID(str(owner.dev.fid)),
        grant_id=gid_u,
        value=seal.b64u_decode(g["sealed_approval"]),
    )
    async with db.SessionLocal() as session:
        contact_fk = await session.scalar(
            select(FamilyKey).where(FamilyKey.family_id == contact.fid)
        )
        assert contact_fk is not None
        contact_key = bytes(contact_fk.pub_vault)
    assert record == {
        "v": 1,
        "seq": 1,
        "grant_id": gid,
        "connection_id": owner.conn_id,
        "contact_family_id": str(contact.fid),
        "contact_key_sha256": hashlib.sha256(contact_key).hexdigest(),
        "member_id": str(owner.mid),
        "delay_hours": 24,
        "include_private": False,
    }
    # The grantee's list of what it may request never carries the owner's approval.
    theirs = await contact.get(f"/connections/{owner.conn_id}/break-glass-grants")
    assert theirs.status_code == 200, theirs.text
    [row] = theirs.json()
    assert row["id"] == gid and row["sealed_approval"] is None
    # A new epoch replaces it.
    rekeyed = await owner.patch(gid, {"emergency_keys": await owner.keys(gid_u, 2, delay_hours=24)})
    assert rekeyed.status_code == 200, rekeyed.text
    assert rekeyed.json()["sealed_approval"] == seal.b64u(owner.approvals[2])
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, gid_u)
        assert grant is not None and grant.sealed_approval == owner.approvals[2]


async def test_emergency_keys_without_a_valid_approval_are_refused(client, hsm):
    owner, _ = await _pair(client)
    gid = await owner.grant(delay_hours=24)
    gid_u = uuid.UUID(gid)
    keys = await owner.keys(gid_u, 2, delay_hours=24)
    missing = {k: v for k, v in keys.items() if k != "approval"}
    refused = await owner.patch(gid, {"emergency_keys": missing})
    assert refused.status_code == 422, refused.text
    # Bounded: at most 1,024 bytes.
    big = await owner.keys(gid_u, 2, delay_hours=24, approval=b"\x01" + b"p" * 1024)
    refused = await owner.patch(gid, {"emergency_keys": big})
    assert refused.status_code == 422, refused.text
    # Sealed under the family key the grant covers, like the emergency key itself.
    wrong_slot = await owner.keys(gid_u, 2, delay_hours=24, approval=b"\x02" + b"p" * 60)
    refused = await owner.patch(gid, {"emergency_keys": wrong_slot})
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "emergency_key_slot"
    too_short = await owner.keys(gid_u, 2, delay_hours=24, approval=b"\x01")
    refused = await owner.patch(gid, {"emergency_keys": too_short})
    assert refused.status_code == 422, refused.text
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, gid_u)
        assert grant is not None and grant.key_epoch == 1
        assert grant.sealed_approval == owner.approvals[1]
    # The largest allowed approval is stored as sent.
    edge = await owner.keys(gid_u, 2, delay_hours=24, approval=b"\x01" + b"p" * 1023)
    stored = await owner.patch(gid, {"emergency_keys": edge})
    assert stored.status_code == 200, stored.text


async def test_the_approval_never_rides_a_backup(client, hsm):
    """Grants (and so their key material, the approval among it) are left out of the
    encrypted backup: a restore brings back no grant."""
    from app.backup.archive import BackupLimits, preflight_backup

    owner, _ = await _pair(client)
    await owner.grant()
    async with db.SessionLocal() as session:
        with await preflight_backup(
            session, uuid.UUID(str(owner.dev.fid)), limits=BackupLimits()
        ) as plan:
            manifest = plan.manifest.read()
    value = json.loads(manifest)
    assert value["tables"] and "break_glass_grants" not in value["tables"]
    approval = owner.approvals[1]
    text = manifest.decode()
    for encoded in (seal.b64u(approval), approval.hex(), base64.b64encode(approval).decode()):
        assert encoded not in text


async def test_server_custody_family_takes_no_emergency_keys(client, hsm):
    from tests.test_breakglass import _setup

    owner_tok, owner_fid, owner_self, _, _, conn_id = await _setup(client, "em-legacy")
    made = await client.post(
        f"/families/{owner_fid}/break-glass-grants",
        json={
            "member_id": owner_self,
            "connection_id": conn_id,
            "emergency_keys": {
                "epoch": 1,
                "wrapped_share_a": seal.b64u(b"a" * 1180),
                "wrapped_share_b": seal.b64u(b"b" * 1258),
                "wrapped_emergency_key": seal.b64u(b"\x01" + b"k" * 60),
                "approval": seal.b64u(b"\x01" + b"p" * 60),
            },
        },
        headers={"Authorization": f"Bearer {owner_tok}"},
    )
    assert made.status_code == 409 and made.json()["detail"]["code"] == "sealing_not_available"


async def test_snapshot_prepare_refuses_the_private_slot_for_a_standard_grant(client, hsm):
    owner, _ = await _pair(client)
    gid = await owner.grant()
    owner.dev.standard_only = False
    wide = await owner.dev.post(
        f"/families/{owner.dev.fid}/breakglass/grants/{gid}/snapshot/prepare"
    )
    assert wide.status_code == 400 and wide.json()["detail"]["code"] == "grant_scope_too_wide"


async def test_switch_off_retires_the_snapshot_and_the_released_copy(client, hsm):
    owner, contact = await _pair(client)
    gid = await owner.grant()
    blob_id = await owner.snapshot(gid)
    release = await _request_and_release(owner, contact, hsm)
    token = release["emergency"]["snapshot"]["token"]
    off = await owner.patch(gid, {"active": False})
    assert off.status_code == 200, off.text
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(blob_id))
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert blob is not None and blob.state == BLOB_DELETED
        assert grant is not None and grant.wrapped_emergency_key is None
        assert grant.wrapped_share_a is None and grant.wrapped_share_b is None
        assert grant.sealed_approval is None
    await _assert_gone(client, token)


async def test_a_snapshot_whose_source_turns_private_is_not_released(client, hsm):
    owner, contact = await _pair(client)
    gid = await owner.grant()
    blob_id = await owner.snapshot(gid)
    records = await owner.dev.get(f"/families/{owner.dev.fid}/records?member_id={owner.mid}")
    [record] = records.json()
    path = f"/families/{owner.dev.fid}/records/{record['id']}"
    owner.dev.standard_only = False  # making a record private needs the private key
    hidden = await owner.dev.client.patch(
        path, json={"exclude_from_processing": True}, headers=owner.dev.headers("PATCH", path)
    )
    assert hidden.status_code == 200, hidden.text
    release = await _request_and_release(owner, contact, hsm)
    assert release["emergency"]["snapshot"] is None
    async with db.SessionLocal() as session:
        blob = await session.get(OutwardBlob, uuid.UUID(blob_id))
        assert blob is not None and blob.state == BLOB_DELETED


async def _privatise(gid: str, *, creator=None, subject_user=None, member_id=None) -> None:
    """Make the grant private in the database, optionally owned by another login, and
    optionally give its person a login of their own."""
    from app.models.family import FamilyMember

    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None
        grant.include_private = True
        if creator is not None:
            grant.created_by_user_id = uuid.UUID(str(creator))
        if subject_user is not None:
            member = await session.get(FamilyMember, uuid.UUID(str(member_id)))
            assert member is not None
            member.user_id = uuid.UUID(str(subject_user))
        await session.commit()


async def test_a_private_grant_reads_as_not_found_before_its_scope_is_checked(client, hsm):
    """A caller who may not manage a private grant learns nothing about its scope: the
    standard-only device gets 404, never the 400 that would say "this grant is private"."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    await _privatise(gid, creator=contact.reg["user_id"])
    got = await owner.dev.post(
        f"/families/{owner.dev.fid}/breakglass/grants/{gid}/snapshot/prepare"
    )
    assert got.status_code == 404, got.text


async def test_a_private_snapshot_rechecks_that_only_the_subject_may_seal_it(client, hsm):
    """Once the covered person has a login of their own, a creator who is not them may no
    longer prepare a private snapshot of their records."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    await _privatise(gid, subject_user=contact.reg["user_id"], member_id=owner.mid)
    owner.dev.standard_only = False  # a private snapshot needs the private key
    got = await owner.dev.post(
        f"/families/{owner.dev.fid}/breakglass/grants/{gid}/snapshot/prepare"
    )
    assert got.status_code == 403, got.text
    assert got.json()["detail"]["code"] == "include_private_subject_only"


async def test_a_private_snapshot_asks_for_the_private_slot_with_the_typed_428(client, hsm):
    """A private snapshot prepared with the standard slot only gets the same 428
    ``vault_private_key_required`` (naming the family) as every other private-slot refusal, so
    the device's grant interceptor re-sends once with DK_Private; with it the prepare lands."""
    owner, _ = await _pair(client)
    gid = await owner.grant()
    await _privatise(gid)
    path = f"/families/{owner.dev.fid}/breakglass/grants/{gid}/snapshot/prepare"
    narrow = await owner.dev.post(path)
    assert narrow.status_code == 428, narrow.text
    detail = narrow.json()["detail"]
    assert detail["code"] == "vault_private_key_required"
    assert detail["family_id"] == str(owner.dev.fid)
    owner.dev.standard_only = False
    wide = await owner.dev.post(path)
    assert wide.status_code == 201, wide.text


async def test_only_the_creator_renews_a_private_grants_keys(client, hsm):
    """K_emergency of a private grant is sealed under the private key its creator's device
    holds; another admin may not replace it."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    await _privatise(gid, creator=contact.reg["user_id"])
    owner.dev.standard_only = False
    keys = await owner.keys(uuid.UUID(gid), 2, private=True)
    got = await owner.patch(gid, {"emergency_keys": keys})
    assert got.status_code == 403, got.text
    assert got.json()["detail"]["code"] == "private_keys_creator_only"
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None and grant.key_epoch == 1


async def test_only_the_creator_renews_a_standard_grants_keys(client, hsm):
    """emergency keys are creator-only for every grant, not just a private one: an
    admin who did not create a standard grant may not replace its key epoch."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None and not grant.include_private
        grant.created_by_user_id = uuid.UUID(str(contact.reg["user_id"]))
        await session.commit()
    got = await owner.patch(gid, {"emergency_keys": await owner.keys(uuid.UUID(gid), 2)})
    assert got.status_code == 403, got.text
    assert got.json()["detail"]["code"] == "private_keys_creator_only"
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None and grant.key_epoch == 1


async def _list_grant(owner: Owner, gid: str) -> dict:
    listed = await owner.dev.get(f"/families/{owner.dev.fid}/break-glass-grants")
    assert listed.status_code == 200, listed.text
    [row] = [g for g in listed.json() if g["id"] == gid]
    return row


async def test_a_creators_new_address_marks_their_grants_for_new_keys(client, hsm):
    """Share B names the creator's login and address as they were at keying time, so after a
    change of address the recovery service would refuse every hold. The grant must read
    "needs new keys" and refuse a request cleanly, then work again once the creator's device
    has made the next epoch."""
    from app.services.breakglass import mark_creator_grants_for_rekey

    owner, contact = await _pair(client)
    gid = await owner.grant()
    assert (await _list_grant(owner, gid))["rekey_required"] is False
    async with db.SessionLocal() as session:
        await mark_creator_grants_for_rekey(session, uuid.UUID(str(owner.dev.reg["user_id"])))
        await session.commit()
    row = await _list_grant(owner, gid)
    assert row["rekey_required"] is True and row["sealed_approval"]
    refused = await contact.post(
        f"/connections/{owner.conn_id}/break-glass", {"member_id": owner.mid}
    )
    assert refused.status_code == 404, refused.text
    renewed = await owner.patch(gid, {"emergency_keys": await owner.keys(uuid.UUID(gid), 2)})
    assert renewed.status_code == 200, renewed.text
    assert (await _list_grant(owner, gid))["rekey_required"] is False
    made = await contact.post(f"/connections/{owner.conn_id}/break-glass", {"member_id": owner.mid})
    assert made.status_code == 201, made.text


async def test_a_sealed_grant_whose_creator_is_gone_refuses_a_request(client, hsm):
    """With no creator there is no login whose address matches Share B: never fall back to
    another owner's address, refuse before a request or a bell exists."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None
        grant.created_by_user_id = None
        await session.commit()
    refused = await contact.post(
        f"/connections/{owner.conn_id}/break-glass", {"member_id": owner.mid}
    )
    assert refused.status_code == 404, refused.text


def test_every_address_change_marks_the_creators_grants():
    """The three places a login's address changes (start with verification off, verified
    completion, rescue restore) each mark that login's sealed grants."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1]
    for rel in ("app/api/auth.py", "app/api/auth_email.py", "app/services/account_rescue.py"):
        text = (root / rel).read_text()
        assert text.count("await mark_creator_grants_for_rekey(session, ") == 1, rel


async def test_only_the_creator_renews_keys_through_the_create_route(client, hsm):
    """The create route re-uses an existing (person, connection) row, so it carries the same
    creator-only rule as PATCH: another admin's POST with keys leaves the epoch untouched."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None
        grant.created_by_user_id = uuid.UUID(str(contact.reg["user_id"]))
        await session.commit()
    got = await owner.dev.post(
        f"/families/{owner.dev.fid}/break-glass-grants",
        {
            "member_id": owner.mid,
            "connection_id": owner.conn_id,
            "sections": ["records"],
            "delay_hours": 0,
            "emergency_keys": await owner.keys(uuid.UUID(gid), 2),
        },
    )
    assert got.status_code == 403, got.text
    assert got.json()["detail"]["code"] == "private_keys_creator_only"
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None and grant.key_epoch == 1


async def test_can_set_keys_is_true_only_for_the_callers_own_grant(client, hsm):
    """``BreakGlassGrantOut.can_set_keys``: true exactly when the caller created the grant;
    false for another login, for a grant whose creator is gone and on the grantee side. It
    never names the creator."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    path = f"/families/{owner.dev.fid}/break-glass-grants"

    async def mine() -> dict:
        listed = await owner.dev.get(path)
        assert listed.status_code == 200, listed.text
        [row] = listed.json()
        return row

    row = await mine()
    assert row["can_set_keys"] is True
    assert "created_by_user_id" not in row and "created_by" not in row
    edited = await owner.patch(gid, {"link_expires_days": 5})
    assert edited.status_code == 200, edited.text
    assert edited.json()["can_set_keys"] is True
    theirs = await contact.get(f"/connections/{owner.conn_id}/break-glass-grants")
    [other_side] = theirs.json()
    assert other_side["can_set_keys"] is False
    # Another login's grant (here: made by a login of the other family, standing in for any
    # login that is not the caller).
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None
        grant.created_by_user_id = uuid.UUID(str(contact.reg["user_id"]))
        await session.commit()
    assert (await mine())["can_set_keys"] is False
    # Its creator is gone.
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None
        grant.created_by_user_id = None
        await session.commit()
    assert (await mine())["can_set_keys"] is False


async def test_a_grant_waiting_for_keys_is_pending_only_for_its_creator(client, hsm):
    """``outward/pending`` lists a ``rekey_required`` grant only to the login that
    can set its keys, its creator; another admin's device is never asked to rekey it."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    path = f"/families/{owner.dev.fid}/outward/pending"
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None
        grant.epoch_released = True  # the epoch was spent by a release
        await session.commit()
    mine = await owner.dev.get(path)
    assert mine.json()["emergency"] == [{"grant_id": gid, "reason": "rekey_required"}]
    async with db.SessionLocal() as session:
        grant = await session.get(BreakGlassGrant, uuid.UUID(gid))
        assert grant is not None
        grant.created_by_user_id = uuid.UUID(str(contact.reg["user_id"]))
        await session.commit()
    other = await owner.dev.get(path)
    assert other.status_code == 200, other.text
    assert other.json()["emergency"] == []


async def test_the_recovery_service_refuses_a_share_framed_for_another_owner(client, hsm):
    """Share B's frame names its owner; the service checks it against the login the api
    vouches for, so a share framed for someone else never starts a hold."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    wrong = await owner.keys(uuid.UUID(gid), 2, owner_id=uuid.UUID(str(contact.reg["user_id"])))
    keyed = await owner.patch(gid, {"emergency_keys": wrong})
    assert keyed.status_code == 200, keyed.text
    made = await contact.post(f"/connections/{owner.conn_id}/break-glass", {"member_id": owner.mid})
    assert made.status_code != 201, made.text
    async with db.SessionLocal() as session:
        rows = (await session.scalars(select(BreakGlassRequest))).all()
        assert all(r.status != "pending" for r in rows)


async def test_a_grant_without_keys_releases_an_explicit_empty_copy(client, hsm):
    """A grant whose keys no device has set yet still answers the grantee with an
    emergency block: no epoch, no shares, and no snapshot."""
    owner, contact = await _pair(client)
    made = await owner.dev.post(
        f"/families/{owner.dev.fid}/break-glass-grants",
        {
            "member_id": owner.mid,
            "connection_id": owner.conn_id,
            "sections": ["records"],
            "delay_hours": 0,
        },
    )
    assert made.status_code == 201, made.text
    release = await _request_and_release(owner, contact, hsm)
    em = release["emergency"]
    assert em is not None and em["request_id"] == release["id"]
    assert em["owner_family_id"] == str(owner.dev.fid)
    assert em["epoch"] is None and em["snapshot"] is None
    assert em["wrapped_share_a"] is None and em["wrapped_share_b_release"] is None


async def test_the_owner_reads_the_contact_familys_vault_key(client, hsm):
    """The owner's device wraps Share A to the contact family's vault key: it reads that key
    (and nothing else about the family) from an accepted connection."""
    owner, contact = await _pair(client)
    path = f"/families/{owner.dev.fid}/break-glass-contacts/{owner.conn_id}/key"
    got = await owner.dev.get(path)
    assert got.status_code == 200, got.text
    out = got.json()
    async with db.SessionLocal() as session:
        fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == contact.fid))
        assert fk is not None
        assert seal.b64u_decode(out["pub_vault"]) == bytes(fk.pub_vault)
        assert out["key_epoch"] == fk.key_epoch
    assert out["family_id"] == str(contact.fid)
    assert set(out) == {"family_id", "key_epoch", "pub_vault", "pub_vault_owner_sig"}
    # A connection this family is not part of, or an unknown one, reads as not found.
    stranger, _ = await device_member(client, "em-stranger")
    foreign = await stranger.get(
        f"/families/{stranger.fid}/break-glass-contacts/{owner.conn_id}/key"
    )
    assert foreign.status_code == 404, foreign.text
    unknown = await owner.dev.get(
        f"/families/{owner.dev.fid}/break-glass-contacts/{uuid.uuid4()}/key"
    )
    assert unknown.status_code == 404
    # An ended connection hands out no key.
    async with db.SessionLocal() as session:
        from app.models.connection import ConnectionStatus, UnitConnection

        conn = await session.get(UnitConnection, uuid.UUID(owner.conn_id))
        assert conn is not None
        conn.status = ConnectionStatus.revoked
        await session.commit()
    ended = await owner.dev.get(path)
    assert ended.status_code == 404


async def test_a_sealed_reissue_shows_the_contact_the_name_from_when_they_asked(client, hsm):
    """As every other grantee answer: the person's name as it was at request time, never a
    later rename by the owner."""
    owner, contact = await _pair(client)
    gid = await owner.grant()
    await owner.snapshot(gid)
    release = await _request_and_release(owner, contact, hsm)
    async with db.SessionLocal() as session:
        req = await session.get(BreakGlassRequest, uuid.UUID(release["id"]))
        assert req is not None
        req.member_name = "Name when asked"
        await session.commit()
    reissued = await contact.post(
        f"/connections/{owner.conn_id}/break-glass/{release['id']}/reissue"
    )
    assert reissued.status_code == 200, reissued.text
    assert reissued.json()["member_name"] == "Name when asked"
