"""Outward paths for a ``tno_v3`` family (device-held keys), as they behave TODAY.

KNOWN GAP, pinned on purpose: a report link, a scheduled report and an emergency (break-glass)
release are all READ by someone with no member device, so at that moment the server holds no
key for the family and cannot assemble the report. The design for this is
tracked as an issue. Until it lands these tests pin
exactly where each path fails, so a change shows up here: when the fix lands, flip the
``*_today`` assertions to the new behaviour.

What is NOT a gap and is pinned as a guard: the anonymous holder of a report link gets the
uniform "unavailable" answer (the same as an expired or revoked link), never the boundary's
428 ``vault_locked``, which would disclose the family's custody mode.

Also pinned: hereditary auto-share works between two device-held families once the people are
linked (the worker gets a sealed ticket), but the link itself cannot be confirmed through the
API today; and the operator ``export`` command takes the recovery phrase like ``archive``.
"""

from __future__ import annotations

import argparse
import datetime
import json
import time
import uuid

import pytest
from fastapi import HTTPException
from httpx import ASGITransport
from sqlalchemy import select

from app import db
from app.models.report import ProfileShareLink, ReportSchedule
from app.security.grant_context import EPOCH_STORE
from app.security.vault_grant import VaultKeyBundle, seal_vault_grant
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_share_links import DOC
from tests.test_tno_opaque_auth import _opaque_login_helper, _opaque_register_helper

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("enforced_mode")]


@pytest.fixture(autouse=True)
def _recovery_service_as_development_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """The recovery service here runs on a generated seed and token, but as the untouched
    development stack: no relay, so its warnings need not be delivered unless a test sets
    DM_ENVIRONMENT. The real-deployment rule is pinned in ``test_tno_recovery_service_client.py``."""
    monkeypatch.setattr("recovery_hsm.main._published_dev_pair", lambda _seed, _token: True)


PASSWORD = "Correct-Horse-Battery-99!"
TITLE = "Device-held asthma"
UNAVAILABLE = {"detail": {"code": "capability_unavailable"}}


def _bundle(reg: dict) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=reg["family_id"],
        key_epoch=1,
        dk_standard=bytearray(reg["dk_std"]),
        dk_private=bytearray(reg["dk_priv"]),
        priv_vault_seed=bytearray(reg["pv_seed"]),
        priv_vault_private_seed=bytearray(reg["pvp_seed"]),
    )


class Keyed:
    """A signed-in member whose device sends the family's keys with each request."""

    def __init__(self, client, reg: dict, access: str) -> None:
        self.client, self.reg, self.access = client, reg, access
        self.fid = reg["family_id"]

    def headers(self, method: str, path: str) -> dict[str, str]:
        grant = seal_vault_grant(
            epoch=EPOCH_STORE.current_epoch(),
            bundle=_bundle(self.reg),
            bearer_token=self.access,
            method=method,
            path=path,
            timestamp=int(time.time()),
        )
        return {"Authorization": f"Bearer {self.access}", "X-Vault-Grant": grant}

    async def post(self, path: str, body: dict | None = None):
        return await self.client.post(path, json=body, headers=self.headers("POST", path))

    async def get(self, path: str):
        return await self.client.get(path, headers=self.headers("GET", path))


async def _member(client, prefix: str) -> tuple[Keyed, str]:
    email = f"{prefix}-{uuid.uuid4().hex[:6]}@example.com"
    reg = await _opaque_register_helper(client, email=email, password=PASSWORD)
    code, out, _muk = await _opaque_login_helper(client, email=email, password=PASSWORD)
    assert code == 200, out
    keyed = Keyed(client, reg, out["access_token"])
    members = await keyed.get(f"/families/{keyed.fid}/members")
    assert members.status_code == 200, members.text
    mid = next(m for m in members.json() if m["is_self"])["id"]
    record = await keyed.post(
        f"/families/{keyed.fid}/records",
        {"member_id": mid, "record_type": "condition", "title": TITLE},
    )
    assert record.status_code == 201, record.text
    return keyed, mid


async def _review_token(keyed: Keyed, mid: str, scope: dict) -> str:
    preview = await keyed.post(f"/families/{keyed.fid}/members/{mid}/report-preview", scope)
    assert preview.status_code == 200, preview.text
    return preview.json()["review_token"]


async def _assert_uniform_unavailable(response) -> None:
    """The anonymous answer for a device-held family: the expired/revoked shape, no-store."""
    assert response.status_code == 404, response.text
    assert response.json() == UNAVAILABLE
    assert "no-store" in response.headers["cache-control"]
    assert "vault" not in response.text and "x-vault-epoch" not in response.headers


async def _build_report_today(link_id: uuid.UUID) -> HTTPException:
    """Where the gap sits: the report needs the family's key, which no member is holding."""
    from app.services.report_share import build_report

    async with db.SessionLocal() as session:
        link = await session.get(ProfileShareLink, link_id)
        assert link is not None
        with pytest.raises(HTTPException) as caught:
            await build_report(session, link)
        await session.rollback()
    return caught.value


# --- doctor share link -------------------------------------------------------------------


async def test_doctor_link_legacy_mint_is_refused_in_a_device_held_family(client):
    """Fixed by device-sealed sharing (ADR-0061): the server can't build the report a doctor
    reads, so the legacy mint is refused and the app seals the copy instead
    (``tests/test_outward_links.py`` covers the sealed round trip)."""
    keyed, mid = await _member(client, "tno-link")
    scope = {"sections": ["records"], "expires_in_days": 7}
    minted = await keyed.post(
        f"/families/{keyed.fid}/members/{mid}/report-links",
        {
            **scope,
            "password_protect": False,
            "review_token": await _review_token(keyed, mid, scope),
        },
    )
    assert minted.status_code == 409, minted.text
    assert minted.json()["detail"]["code"] == "sealed_mint_required"
    async with db.SessionLocal() as session:
        links = await session.scalars(
            select(ProfileShareLink.id).where(ProfileShareLink.family_id == keyed.fid)
        )
        assert links.all() == []


# --- scheduled report --------------------------------------------------------------------


async def test_schedule_in_a_device_held_family_waits_for_device_keys(client, mail, monkeypatch):
    """Fixed by device-sealed sharing: a schedule in a device-held family never gets a server
    password. Its keys are bound to its id, so it is created sealed and password-required and
    mails nothing until the app sets them (``tests/test_outward_schedules.py`` covers the
    runs)."""
    from app.services.report_schedule import send_due_report_schedules

    monkeypatch.setattr("app.services.email.get_email_sender", lambda: mail)
    keyed, mid = await _member(client, "tno-sched")
    scope = {"sections": ["records"]}
    template = await keyed.post(
        f"/families/{keyed.fid}/report-templates",
        {
            "member_id": mid,
            "name": "Weekly",
            **scope,
            "review_token": await _review_token(keyed, mid, scope),
        },
    )
    assert template.status_code == 201, template.text
    created = await keyed.post(
        f"/families/{keyed.fid}/report-schedules",
        {
            "template_id": template.json()["id"],
            "recipient_email": "recipient@example.com",
            "cadence": "weekly",
            "shows_password": True,
        },
    )
    assert created.status_code == 201, created.text
    assert created.json()["password"] is None and created.json()["password_set"] is False
    async with db.SessionLocal() as session:
        [schedule] = (
            await session.scalars(
                select(ReportSchedule).where(ReportSchedule.family_id == keyed.fid)
            )
        ).all()
        assert schedule.password_hash is None and schedule.auth_verifier is None
        assert schedule.sealing is not None
        schedule.next_run_at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
        await session.commit()
        assert await send_due_report_schedules(session) == 0
        await session.commit()
    await mail.flush()
    assert mail.to("recipient@example.com") == []


# --- emergency (break-glass) release -----------------------------------------------------


async def plant_pre_adr_grant(session, grant, grantee_family_id) -> None:  # type: ignore[no-untyped-def]
    """Give ``grant`` the shape the pre-ADR 2-of-2 sealer left (ADR-0061 removed it): Share A
    wrapped to the grantee's vault key, a real v4-framed Share B for the recovery service, and
    a vault bundle. The bundle stays opaque: the tests pin that nothing ever opens it."""
    import hashlib
    import os
    import struct
    import unicodedata

    from app.models.family_key import FamilyKey
    from app.models.user import User
    from app.security.envelope import wrap_key_to_xwing
    from app.services.recovery_hsm_client import get_recovery_hsm_client

    grantee = await session.scalar(
        select(FamilyKey).where(FamilyKey.family_id == grantee_family_id)
    )
    owner = await session.get(User, grant.created_by_user_id)
    pub_recovery = await get_recovery_hsm_client().get_pub_recovery()
    email = unicodedata.normalize("NFKC", owner.email.strip().lower()).encode("utf-8")
    contact_hash = hashlib.sha256(b"dm-recovery-contact-v1|" + email).digest()
    share_b = (
        b"DMBG\x04\x00"
        + grant.id.bytes
        + owner.id.bytes
        + contact_hash
        + struct.pack(">I", grant.delay_hours * 3600)
        + os.urandom(32)
    )
    grant.wrapped_share_a = wrap_key_to_xwing(
        grantee.pub_vault, os.urandom(32), aad=f"dm-bg-share-a-v3|{grant.id}".encode("ascii")
    )
    grant.wrapped_share_b = wrap_key_to_xwing(
        pub_recovery, share_b, aad=f"dm-bg-share-b-v4|{grant.id}".encode("ascii")
    )
    grant.wrapped_vault_bundle = os.urandom(140)


async def test_break_glass_never_rebuilds_the_vault_on_the_server(client, monkeypatch):
    """ADR-0061: a device-held family's release never joins the shares on the server. A grant
    still carrying a pre-ADR bundle and no sealed snapshot is released with no copy and no
    link, and the grant asks the owner's device for new keys."""
    from app.config import get_settings
    from app.models.breakglass import BreakGlassGrant, BreakGlassRequest
    from app.models.connection import ConnectionStatus, UnitConnection
    from app.models.family import FamilyMember
    from app.security.grant_context import with_vault_bundle
    from app.services.breakglass import create_request, resolve_request
    from app.services.recovery_hsm_client import (
        RecoveryHsmClient,
        get_recovery_hsm_client,
        set_recovery_hsm_client_for_tests,
    )
    from recovery_hsm.main import RecoveryHsmState, create_recovery_hsm_app

    clock = [1_750_000_000]
    hsm_token = "hsm-service-token-" + "z" * 32
    monkeypatch.setenv("DM_RECOVERY_HSM_TOKEN", hsm_token)
    get_settings.cache_clear()
    hsm = create_recovery_hsm_app(
        RecoveryHsmState(
            seed=b"\x42" * 32, service_token=hsm_token, db_path=":memory:", clock=lambda: clock[0]
        )
    )
    previous = get_recovery_hsm_client()
    set_recovery_hsm_client_for_tests(RecoveryHsmClient(transport=ASGITransport(app=hsm)))
    try:
        owner, _ = await _member(client, "tno-bg-owner")
        grantee, _ = await _member(client, "tno-bg-grantee")
        async with db.SessionLocal() as session:
            subject = await session.scalar(
                select(FamilyMember.id).where(FamilyMember.family_id == owner.fid)
            )
            connection = UnitConnection(
                requester_family_id=owner.fid,
                addressee_family_id=grantee.fid,
                requested_by_user_id=owner.reg["user_id"],
                responded_by_user_id=grantee.reg["user_id"],
                status=ConnectionStatus.accepted,
            )
            session.add(connection)
            await session.flush()
            grant = BreakGlassGrant(
                family_id=owner.fid,
                member_id=subject,
                connection_id=connection.id,
                sections="records",
                delay_hours=24,
                include_private=False,
                link_expires_days=7,
                active=True,
                created_by_user_id=owner.reg["user_id"],
            )
            session.add(grant)
            await session.flush()
            await plant_pre_adr_grant(session, grant, grantee.fid)
            await session.commit()
            grant_id, connection_id = grant.id, connection.id
        async with db.SessionLocal() as session:
            g = await session.get(BreakGlassGrant, grant_id)
            c = await session.get(UnitConnection, connection_id)
            request = await create_request(
                session,
                grant=g,
                connection=c,
                requested_by_user_id=grantee.reg["user_id"],
                reason="ICU",
            )
            request.veto_deadline = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
                hours=1
            )
            await session.commit()
            request_id = request.id
        clock[0] += 25 * 3600
        async with db.SessionLocal() as session:
            row = await session.get(BreakGlassRequest, request_id)
            with with_vault_bundle(_bundle(grantee.reg)):
                released, raw = await resolve_request(session, req=row)
            await session.commit()
        # The release completes, but there is no sealed copy to hand over and the server
        # builds none: no token, no link, and nothing opened the pre-ADR bundle.
        assert released.status == "released" and raw is None
        assert released.released_link_id is None
        async with db.SessionLocal() as session:
            links = await session.scalars(
                select(ProfileShareLink.id).where(ProfileShareLink.family_id == owner.fid)
            )
            assert links.all() == []
            g = await session.get(BreakGlassGrant, grant_id)
            assert g is not None and g.wrapped_emergency_key is None
    finally:
        set_recovery_hsm_client_for_tests(previous)
        get_settings.cache_clear()


# --- document share link -----------------------------------------------------------------


async def test_document_link_legacy_mint_is_refused_in_a_device_held_family(client):
    """Fixed by device-sealed sharing: the device seals the file; the legacy mint is refused."""
    keyed, mid = await _member(client, "tno-doc")
    path = f"/families/{keyed.fid}/documents"
    uploaded = await keyed.client.post(
        path,
        data={"member_id": mid, "document_type": "lab_report"},
        files={"file": ("labs.pdf", DOC, "application/pdf")},
        headers=keyed.headers("POST", path),
    )
    assert uploaded.status_code == 201, uploaded.text
    doc_id = uploaded.json()[0]["id"]
    minted = await keyed.post(
        f"/families/{keyed.fid}/documents/{doc_id}/share-links",
        {"expires_in_days": 7, "password_protect": False},
    )
    assert minted.status_code == 409, minted.text
    assert minted.json()["detail"]["code"] == "sealed_mint_required"


# --- hereditary auto-share between two device-held families ------------------------------


async def test_hereditary_auto_share_works_once_linked_between_device_held_families(client):

    amy, amy_self = await _member(client, "tno-amy")
    bob, bob_self = await _member(client, "tno-bob")
    added = await amy.post(f"/families/{amy.fid}/members", {"display_name": "Bob (brother)"})
    assert added.status_code == 201, added.text
    bob_in_amy = added.json()["id"]
    connection = await amy.post(f"/units/{amy.fid}/connections", {"target_family_id": str(bob.fid)})
    assert connection.status_code == 201, connection.text
    accepted = await bob.post(f"/connections/{connection.json()['id']}/accept")
    assert accepted.status_code == 200, accepted.text
    # The apps send no keys with either step: neither path names a family.
    proposed = await client.post(
        f"/connections/{connection.json()['id']}/links",
        json={"member_id": bob_in_amy},
        headers={"Authorization": f"Bearer {amy.access}"},
    )
    assert proposed.status_code == 201, proposed.text
    link_path = f"/links/{proposed.json()['id']}/confirm"
    # Both people are checked from Tier-0 columns, so their names come back empty.
    confirmed = await client.post(
        link_path,
        json={"member_id": bob_self},
        headers={"Authorization": f"Bearer {bob.access}"},
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    assert confirmed.json()["a_member_name"] == ""
    assert confirmed.json()["b_member_id"] == bob_self
    related = await amy.post(
        f"/families/{amy.fid}/relationships",
        {"from_member_id": amy_self, "to_member_id": bob_in_amy, "relation_type": "sibling"},
    )
    assert related.status_code == 201, related.text
    record = await amy.post(
        f"/families/{amy.fid}/records",
        {
            "member_id": amy_self,
            "record_type": "condition",
            "title": "Familial hypercholesterolaemia",
            "is_hereditary": True,
            "inheritance_pattern": "autosomal_dominant",
        },
    )
    assert record.status_code == 201, record.text
    # Works: the worker opened Amy's family through the request's sealed ticket and wrapped the
    # share to Bob's family's public vault key.
    history = await bob.get(f"/families/{bob.fid}/family-history")
    assert history.status_code == 200, history.text
    [entry] = history.json()["entries"]
    assert entry["title"] == "Familial hypercholesterolaemia" and entry["degree"] == 1
    # The share payload carries Amy's real name, read under her family's key at share time.
    assert entry["source_member_name"] == "Alice Patient"
    notifications = await bob.get(f"/families/{bob.fid}/notifications")
    assert any(n["kind"] == "family_history" for n in notifications.json())


# --- operator export (fixed: takes the recovery phrase, like ``archive``) ----------------


@pytest.fixture
def cli_db(monkeypatch):
    """The CLI binds ``SessionLocal`` at import; point it at the test database."""
    from app import cli

    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)


def _export_args(family_id, **extra) -> argparse.Namespace:
    return argparse.Namespace(family=str(family_id), format="json", out=None, **extra)


async def test_cli_export_needs_the_recovery_phrase_for_a_device_held_family(
    client, capsys, cli_db
):
    from app import cli

    keyed, _ = await _member(client, "tno-cli")
    capsys.readouterr()  # drop the sign-in notice the console mailer printed
    with pytest.raises(SystemExit) as stopped:
        await cli._export(_export_args(keyed.fid))
    assert stopped.value.code == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err == (
        "error: --recovery-code is required to build an export for a "
        "Zero-Standing-Key (tno_v3) family.\n"
    )


async def test_cli_export_refuses_a_wrong_recovery_phrase(client, capsys, cli_db):
    from app import cli

    keyed, _ = await _member(client, "tno-cli-wrong")
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        await cli._export(_export_args(keyed.fid, recovery_code="wrong words " * 12))
    assert stopped.value.code == 2
    out = capsys.readouterr()
    assert out.out == "" and out.err == "error: invalid recovery phrase.\n"


async def test_cli_export_reads_a_device_held_family_with_its_keys(
    client, capsys, monkeypatch, cli_db
):
    from app import cli
    from app.backup import archive

    keyed, _ = await _member(client, "tno-cli-ok")
    phrases = []

    def unwrap(family_id, phrase, *_rest):
        phrases.append((family_id, phrase))
        return _bundle(keyed.reg)

    # The recovery unwrap is covered by the restore/archive suites; here: its bundle is used.
    monkeypatch.setattr(archive, "_unwrap_v3_recovery_sync", unwrap)
    capsys.readouterr()
    await cli._export(_export_args(keyed.fid, recovery_code="the phrase"))
    assert phrases == [(keyed.fid, "the phrase")]
    payload = json.loads(capsys.readouterr().out)
    assert TITLE in [r["title"] for r in payload["records"]]


async def test_cli_export_of_a_legacy_family_needs_no_phrase(client, capsys, cli_db):
    from app import cli
    from tests.test_share_links import _ctx

    _token, fid, _mid = await _ctx(client, f"legacy-cli-{uuid.uuid4().hex[:6]}@example.com")
    capsys.readouterr()
    await cli._export(_export_args(fid))
    assert json.loads(capsys.readouterr().out)["records"] == []
