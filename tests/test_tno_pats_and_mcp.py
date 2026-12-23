"""Regression tests for single-token HKDF PATs (`dmk_` and write-only `dmk_wo_`)
and Patient MCP static (`dmc_`) + OAuth 2.1 (`code -> dma_ / dmr_` rotation) capability wraps."""

from __future__ import annotations

import base64
import datetime
import hashlib
import secrets
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import HTTPException
from sqlalchemy import select, update

import app.db as _appdb
from app.main import app
from app.models.api_key import PersonalAccessToken
from app.models.document import Document
from app.models.family import Family, FamilyMember
from app.models.mcp_connector import McpClient, McpToken
from app.models.measurement import Measurement, MetricType
from app.security.boundary import open_family_cipher, open_public_family_cipher
from app.security.envelope import (
    ENVELOPE_V3,
    PrivateSlotUnavailableError,
    envelope_version,
)
from app.security.grant_context import (
    GrantRequestContext,
    _grant_ctx,
    resolve_vault_bundle_for_family,
    with_vault_bundle,
)
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle
from app.services.api_key import (
    TOKEN_PREFIX,
    TOKEN_WRITE_ONLY_PREFIX,
    hash_token,
    mint_token,
    revoke_token,
)
from app.services.mcp_connector import oauth, tokens
from app.services.measurement import (
    MeasurementValue,
    create_measurement,
    decrypt_measurement,
    write_measurement_value,
)
from tests.hub_helpers import enable_flag
from tests.test_mcp_tokens import McpStore
from tests.test_tno_opaque_auth import _opaque_register_helper

pytestmark = pytest.mark.asyncio


def _bundle(reg: dict[str, object]) -> VaultKeyBundle:
    return VaultKeyBundle(
        family_id=reg["family_id"],  # type: ignore[arg-type]
        key_epoch=1,
        dk_standard=bytearray(reg["dk_std"]),  # type: ignore[arg-type]
        dk_private=bytearray(reg["dk_priv"]),  # type: ignore[arg-type]
        priv_vault_seed=bytearray(reg["pv_seed"]),  # type: ignore[arg-type]
        priv_vault_private_seed=bytearray(reg["pvp_seed"]),  # type: ignore[arg-type]
    )


async def test_pat_dmk_reads_v2_1_and_v3_offline_excludes_private_and_dmk_wo_writes_blindly(
    client, monkeypatch
):
    cache = McpStore()
    monkeypatch.setattr(app.state, "redis", cache, raising=False)
    await enable_flag("public_api")
    await enable_flag("measurements")

    reg = await _opaque_register_helper(
        client, email="pat-tno@example.com", password="Pat-Single-Token-Wrap-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]

    base_t = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(hours=3)
    t1 = base_t
    t2 = base_t + datetime.timedelta(hours=1)

    async with _appdb.SessionLocal() as session:
        member_id = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == fid)
        )
        assert member_id is not None

        # 1. Seed one Envelope v2.1 measurement + one Private ciphertext while unlocked
        with with_vault_bundle(_bundle(reg)):
            await create_measurement(
                session,
                family_id=fid,
                member_id=member_id,
                metric_type=MetricType.heart_rate,
                unit="bpm",
                measured_at=t1,
                reading=MeasurementValue(64.0, None, None),
                principal=Principal.user(str(uid)),
            )
            async with open_family_cipher(
                session, fid, Principal.user(str(uid)), reason="seed private blob"
            ) as c:
                priv_blob = c.encrypt(b"top-secret-private-note", context=b"test", private=True)
            await session.commit()

            # Mint standard PAT (dmk_) and write-only PAT (dmk_wo_)
            pat_row, raw_dmk = await mint_token(
                session,
                user_id=uid,
                family_id=fid,
                name="Home Assistant",
                requested_scopes={"measurements:read", "measurements:write"},
                read_only=False,
                expires_in="90d",
                owner_can_write=True,
                principal=Principal.user(str(uid)),
            )
            await session.commit()
            wo_row, raw_wo = await mint_token(
                session,
                user_id=uid,
                family_id=fid,
                name="CGM Bridge",
                requested_scopes={"measurements:read", "measurements:write"},
                read_only=False,
                expires_in="90d",
                owner_can_write=True,
                principal=Principal.user(str(uid)),
                write_only=True,
            )
            assert raw_dmk.startswith(TOKEN_PREFIX) and not raw_dmk.startswith(
                TOKEN_WRITE_ONLY_PREFIX
            )
            assert raw_wo.startswith(TOKEN_WRITE_ONLY_PREFIX)
            assert pat_row.wrapped_dk_standard is not None
            assert wo_row.wrapped_dk_standard is None
            pat_id = pat_row.id
            await session.commit()

    # 2. Seed an un-folded Envelope v3 measurement while user is OFFLINE
    async with _appdb.SessionLocal() as blind_session:
        async with open_public_family_cipher(blind_session, fid, member_id=member_id) as pub_c:
            m_v3 = Measurement(
                id=uuid.uuid4(),
                family_id=fid,
                member_id=member_id,
                metric_type=MetricType.heart_rate,
                unit="bpm",
                measured_at=t2,
                value_ciphertext=b"",
            )
            write_measurement_value(
                pub_c,  # type: ignore[arg-type]
                m_v3,
                reading=MeasurementValue(68.0, None, None),
                mode="ingest",
            )
            blind_session.add(m_v3)
        await blind_session.commit()

    # 3. User is OFFLINE (no X-Vault-Grant!): dmk_ PAT reads BOTH v2.1 and v3 rows!
    r_list = await client.get(
        "/api/v1/measurements",
        headers={"Authorization": f"Bearer {raw_dmk}"},
    )
    assert r_list.status_code == 200, r_list.text
    vals = sorted(item["value"] for item in r_list.json())
    assert vals == [64.0, 68.0]

    # 4. Verify PAT bundle NEVER holds DK_Private (cannot decrypt SLOT_PRIVATE!)
    async with _appdb.SessionLocal() as check_session:
        from app.deps import _resolve_api_identity

        ctx = GrantRequestContext()
        tok = _grant_ctx.set(ctx)
        try:
            await _resolve_api_identity(f"Bearer {raw_dmk}", check_session)
            pat_bundle = resolve_vault_bundle_for_family(fid)
            assert pat_bundle.dk_private is None
            assert pat_bundle.priv_vault_private_seed is None
            async with open_family_cipher(
                check_session, fid, Principal.user(str(uid)), reason="try private", for_write=False
            ) as pat_cipher:
                with pytest.raises(PrivateSlotUnavailableError):
                    pat_cipher.decrypt(priv_blob, context=b"test")
        finally:
            ctx.clear()
            _grant_ctx.reset(tok)

    # 5. Write-only PAT (dmk_wo_) CANNOT read (403), CAN write Envelope v3 blindly while offline!
    r_wo_get = await client.get(
        "/api/v1/measurements",
        headers={"Authorization": f"Bearer {raw_wo}"},
    )
    assert r_wo_get.status_code == 403

    t3 = base_t + datetime.timedelta(hours=2)
    r_wo_post = await client.post(
        "/api/v1/measurements",
        headers={"Authorization": f"Bearer {raw_wo}"},
        json={
            "member_id": str(member_id),
            "metric_type": "heart_rate",
            "value": 72.0,
            "unit": "bpm",
            "measured_at": t3.isoformat(),
        },
    )
    assert r_wo_post.status_code == 201, r_wo_post.text
    created_id = uuid.UUID(r_wo_post.json()["id"])

    # Re-sending it with overwrite cannot replace anything without keys: it is acknowledged.
    r_wo_again = await client.post(
        "/api/v1/measurements",
        headers={"Authorization": f"Bearer {raw_wo}"},
        json={
            "member_id": str(member_id),
            "metric_type": "heart_rate",
            "value": 72.0,
            "unit": "bpm",
            "measured_at": t3.isoformat(),
            "overwrite": True,
        },
    )
    assert r_wo_again.status_code == 201, r_wo_again.text
    assert r_wo_again.json() == {"id": str(created_id), "idempotent_replay": True}

    async with _appdb.SessionLocal() as verify_session:
        m_wo = await verify_session.get(Measurement, created_id)
        assert m_wo is not None
        assert envelope_version(m_wo.value_ciphertext) == ENVELOPE_V3
        with with_vault_bundle(_bundle(reg)):
            async with open_family_cipher(
                verify_session, fid, Principal.user(str(uid)), reason="read wo", for_write=False
            ) as c:
                assert decrypt_measurement(c, m_wo).value == 72.0

        # Revoking PAT wipes wrapped_dk_standard
        p_row = await verify_session.get(PersonalAccessToken, pat_id)
        assert p_row is not None
        await revoke_token(verify_session, p_row, principal=Principal.user(str(uid)))
        await verify_session.commit()
        assert p_row.wrapped_dk_standard is None


async def test_a_private_upload_with_an_api_key_is_refused_with_the_reason(client, monkeypatch):
    monkeypatch.setattr(app.state, "redis", McpStore(), raising=False)
    await enable_flag("public_api")
    await enable_flag("documents")
    reg = await _opaque_register_helper(
        client, email="pat-private-upload@example.com", password="Pat-Private-Upload-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    async with _appdb.SessionLocal() as session:
        member_id = await session.scalar(
            select(FamilyMember.id).where(FamilyMember.family_id == fid)
        )
        await session.execute(update(Family).where(Family.id == fid).values(default_private=True))
        with with_vault_bundle(_bundle(reg)):
            _row, token = await mint_token(
                session,
                user_id=uid,
                family_id=fid,
                name="Scanner",
                requested_scopes={"documents:read", "documents:write"},
                read_only=False,
                expires_in="90d",
                owner_can_write=True,
                principal=Principal.user(str(uid)),
            )
            await session.commit()

    async def upload(**data):
        return await client.post(
            "/api/v1/documents",
            data={"member_id": str(member_id), "document_type": "other", **data},
            files={"file": ("report.txt", b"hello world", "text/plain")},
            headers={"Authorization": f"Bearer {token}"},
        )

    # The family's "Private by default" applies, and an API key holds no private key.
    refused = await upload()
    assert refused.status_code == 409, refused.text
    assert "exclude_from_processing=false" in refused.text
    async with _appdb.SessionLocal() as session:
        assert (await session.scalars(select(Document))).all() == []
    accepted = await upload(exclude_from_processing="false")
    assert accepted.status_code == 201, accepted.text


async def test_mcp_static_connector_and_oauth_code_to_refresh_rotation_and_strict_tno_block(
    client, monkeypatch
):
    cache = McpStore()
    monkeypatch.setattr(app.state, "redis", cache, raising=False)
    await enable_flag("public_api")
    await enable_flag("mcp_connector")

    reg = await _opaque_register_helper(
        client, email="mcp-tno@example.com", password="Mcp-OAuth-Rotation-Pass-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    now = datetime.datetime.now(tz=datetime.UTC)

    # 1. Static connector (dmc_) wraps Tier-1 keys only and resolves offline
    async with _appdb.SessionLocal() as s1:
        with with_vault_bundle(_bundle(reg)):
            _, tok_row, raw_dmc = await tokens.mint_connector(
                s1,
                user_id=uid,
                family_id=fid,
                name="Claude Desktop",
                scope="read",
                expires_in="90d",
                principal=Principal.user(str(uid)),
                now=now,
            )
            assert tok_row.wrapped_dk_standard is not None
            await s1.commit()

    async with _appdb.SessionLocal() as s2:
        ctx = GrantRequestContext()
        tok = _grant_ctx.set(ctx)
        try:
            resolved = await tokens.resolve(s2, raw_dmc, now=now)
            assert resolved.family_id == fid
            b = resolve_vault_bundle_for_family(fid)
            assert bytes(b.dk_standard) == reg["dk_std"]
            assert b.dk_private is None
        finally:
            ctx.clear()
            _grant_ctx.reset(tok)

    # 2. OAuth 2.1: approve (wraps under code) -> exchange_code -> (dma_1, dmr_1) -> refresh -> (dma_2, dmr_2)
    redirect_uri = "https://claude.ai/api/mcp/auth_callback"
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )

    async with _appdb.SessionLocal() as s3:
        mcp_client = McpClient(
            id=uuid.uuid4(),
            client_id="mcp_client_" + secrets.token_hex(8),
            kind="dcr",
            client_name="Claude Web",
            redirect_uris=[redirect_uri],
            redirect_host="claude.ai",
        )
        s3.add(mcp_client)
        await s3.flush()
        client_id_str = mcp_client.client_id
        pending = oauth.Pending(mcp_client.id, redirect_uri, "write", "st-1", challenge)

        with with_vault_bundle(_bundle(reg)):
            redirect_target = await oauth.approve(
                s3,
                cache,
                pending,
                user_id=uid,
                family_id=fid,
                scope="write",
                principal=Principal.user(str(uid)),
                now=now,
            )
        code = parse_qs(urlsplit(redirect_target).query)["code"][0]

    # Offline code exchange (no user X-Vault-Grant!)
    async with _appdb.SessionLocal() as s4:
        pair_1 = await oauth.exchange_code(
            s4,
            cache,
            {
                "code": [code],
                "code_verifier": [verifier],
                "client_id": [client_id_str],
                "redirect_uri": [redirect_uri],
            },
            now=now,
        )
        await s4.commit()
        dma_1 = pair_1["access_token"]
        dmr_1 = pair_1["refresh_token"]

    # Offline refresh rotation -> (dma_2, dmr_2), wiping dmr_1 and dma_1 wrapped_dk_standard!
    async with _appdb.SessionLocal() as s5:
        pair_2 = await oauth.refresh(
            s5,
            {
                "refresh_token": [dmr_1],
                "client_id": [client_id_str],
            },
            now=now + datetime.timedelta(minutes=5),
        )
        await s5.commit()
        dma_2 = pair_2["access_token"]

        spent_dmr1 = await s5.scalar(
            select(McpToken).where(McpToken.token_hash == hash_token(dmr_1))
        )
        spent_dma1 = await s5.scalar(
            select(McpToken).where(McpToken.token_hash == hash_token(dma_1))
        )
        assert spent_dmr1 is not None and spent_dmr1.wrapped_dk_standard is None
        assert spent_dma1 is not None and spent_dma1.wrapped_dk_standard is None

        ctx = GrantRequestContext()
        tok = _grant_ctx.set(ctx)
        try:
            await tokens.resolve(s5, dma_2, now=now + datetime.timedelta(minutes=6))
            b2 = resolve_vault_bundle_for_family(fid)
            assert bytes(b2.dk_standard) == reg["dk_std"]
            assert b2.dk_private is None
        finally:
            ctx.clear()
            _grant_ctx.reset(tok)

    # 3. Strict TNO family refuses hosted OAuth 2.1 approve!
    reg_strict = await _opaque_register_helper(
        client,
        email="mcp-strict@example.com",
        password="Mcp-Strict-No-OAuth-1!",
        strict_tno=True,
    )
    async with _appdb.SessionLocal() as s6:
        mcp_c = await s6.scalar(select(McpClient).where(McpClient.client_id == client_id_str))
        assert mcp_c is not None
        with with_vault_bundle(_bundle(reg_strict)):
            with pytest.raises(HTTPException) as exc_info:
                await oauth.approve(
                    s6,
                    cache,
                    oauth.Pending(mcp_c.id, redirect_uri, "read", "st-2", challenge),
                    user_id=reg_strict["user_id"],
                    family_id=reg_strict["family_id"],
                    scope="read",
                    principal=Principal.user(str(reg_strict["user_id"])),
                    now=now,
                )
            assert exc_info.value.status_code == 403
            assert exc_info.value.detail["code"] == "strict_tno_oauth_disabled"  # type: ignore[index]
