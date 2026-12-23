"""Zero-standing-key hardening regression tests.

Covers:
1. ``Settings.validate_for_production()`` requires ``tno_mode="enforce"`` and
   refuses ``kms_backend="local"`` under ``tno_mode="enforce"``.
2. ``.env.example`` exposes ``DM_TNO_MODE``, ``DM_RECOVERY_HSM_URL``, ``DM_RECOVERY_HSM_TOKEN``.
3. ``kms/main.py`` refuses the ``family`` namespace (family DEKs) with HTTP 403
   (``tno_enforce_forbids_family_dek``) when ``DM_TNO_MODE=enforce`` while 2FA secrets, Email-in
   address tokens, connector credentials and the sensor probe keep working, and generates
   independent random worker epoch seeds that are zeroized in-place when pruned.
4. ``app/security/worker_ticket.py`` fails closed when Redis is unavailable for admission/burn,
   and neither ``worker_ticket.py`` nor ``grant_context.py`` uses blocking ``httpx.Client``.
5. (Row-level security, now part of the core baseline, is proven by its own Postgres suite.)
6. ``PersonalAccessToken.write_only`` column drives write-only enforcement regardless of prefix.
7. Plain-then-mask prevention: ``create_panel`` and ``store_documents`` never emit
   plaintext Tier-0 discriminators/filenames in SQL ``INSERT`` parameters on ``tno_v3`` families.
8. A backup refuses missing ``recovery_wrapped_dek``; ``store_artifact`` never falls
   back to unencrypted bytes on ``tno_v3``; ``connector_ingest`` has no static fallback dedup key.
"""

from __future__ import annotations

import base64
import datetime
import importlib.util
import inspect
import secrets
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import event, select

import app.db as _appdb
from app.backup.archive import create_backup_archive
from app.config import Settings
from app.deps import _resolve_api_identity
from app.models.api_key import PersonalAccessToken
from app.models.document import DocumentType, ScanStatus
from app.models.export_job import ExportJob
from app.models.family import FamilyMember
from app.models.family_key import FamilyKey
from app.models.lab import ObservationSource
from app.security.grant_context import (
    GrantRequestContext,
    _grant_ctx,
    is_blind_ingest_request,
    with_vault_bundle,
)
from app.security.principal import Principal
from app.security.vault_grant import VaultKeyBundle
from app.security.worker_ticket import (
    WorkerTicketError,
    burn_worker_ticket_id_async,
    consume_ticket_slot_async,
    reset_worker_tickets_for_tests,
)
from app.services.api_key import hash_token
from app.services.documents import UploadedFile, store_documents
from app.services.export_jobs import store_artifact
from app.services.lab import PanelContent, ResultInput, create_panel
from tests.test_tno_opaque_auth import _opaque_register_helper


def _prod_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "environment": "production",
        "deployment_kind": "self_hosted",
        "tno_mode": "enforce",
        "kms_backend": "service",
        "master_key": SecretStr(""),
        "kms_service_url": "http://kms:8002",
        "kms_service_token": SecretStr("svc-prod-token-" + "x" * 32),
        "kms_probe_token": SecretStr("probe-prod-token-" + "y" * 32),
        "jwt_secret": SecretStr(secrets.token_urlsafe(48)),
        "auto_create_schema": False,
        "sql_echo": False,
        "redis_url": "redis://redis:6379/0",
        "session_mode": "enforce",
        "database_url": "postgresql+asyncpg://dossiermd:test-db-password@db:5432/dossiermd",
        "client_ip_mode": "direct",
        "web_base_url": "https://app.example.com",
        "email_backend": "smtp",
        "smtp_host": "smtp.example.com",
        "email_verification": True,
        "webauthn_rp_id": "example.com",
        "webauthn_origins": "https://app.example.com",
        "browser_user_origins": ["https://app.example.com"],
        "browser_admin_origins": ["https://admin.example.com"],
        "cors_origins": ["https://app.example.com", "https://admin.example.com"],
        "admin_console_origin": "https://admin.example.com",
        "auth_deployment_epoch": uuid.UUID("11111111-1111-4111-8111-111111111111"),
        "auth_region": "eu-west",
        "auth_user_issuer": "https://api.example.com",
        "auth_admin_issuer": "https://admin.example.com",  # must differ from the user realm
        "auth_user_audience": "dossiermd:eu-west:user",
        "auth_admin_audience": "dossiermd:eu-west:admin",
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)  # type: ignore[arg-type]


def test_validate_for_production_requires_tno_enforce_and_forbids_local_kms() -> None:
    # Valid enforce + service passes
    _prod_settings().validate_for_production()

    # compat in production is refused
    with pytest.raises(RuntimeError, match="DM_TNO_MODE must be 'enforce'"):
        _prod_settings(tno_mode="compat").validate_for_production()

    # compat in staging is also refused
    with pytest.raises(RuntimeError, match="DM_TNO_MODE must be 'enforce'"):
        _prod_settings(environment="staging", tno_mode="compat").validate_for_production()

    # enforce + local KMS is refused by default in production/staging
    with pytest.raises(
        RuntimeError, match="DM_KMS_BACKEND=local cannot run with DM_TNO_MODE=enforce"
    ):
        _prod_settings(
            tno_mode="enforce",
            kms_backend="local",
            allow_local_kms_in_prod=False,
            master_key=SecretStr(base64.b64encode(b"\x11" * 32).decode()),
        ).validate_for_production()


def test_env_example_documents_tno_and_recovery_hsm_vars() -> None:
    env_text = Path(".env.example").read_text(encoding="utf-8")
    for var in ("DM_TNO_MODE=", "DM_RECOVERY_HSM_URL=", "DM_RECOVERY_HSM_TOKEN="):
        assert var in env_text, f"{var} missing from .env.example"


def _load_isolated_kms(monkeypatch: pytest.MonkeyPatch, name: str, *, tno_mode: str = "compat"):
    api_tok = "api-token-secret-" + "a" * 32
    worker_tok = "worker-token-secret-" + "b" * 32
    # A key with varied bytes: the KMS refuses a degenerate one at startup.
    monkeypatch.setenv("DM_MASTER_KEY", bytes(range(32)).hex())
    monkeypatch.setenv("DM_KMS_SERVICE_TOKEN", api_tok)
    monkeypatch.setenv("DM_KMS_WORKER_TOKEN", worker_tok)
    monkeypatch.setenv("DM_KMS_PROBE_TOKEN", "probe-token-secret-" + "c" * 32)
    monkeypatch.setenv("DM_TNO_MODE", tno_mode)

    spec = importlib.util.spec_from_file_location(name, Path("kms/main.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, api_tok, worker_tok


@pytest.mark.asyncio
async def test_kms_refuses_only_family_deks_in_enforce_mode_and_uses_independent_worker_seeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kms_mod, api_tok, worker_tok = _load_isolated_kms(
        monkeypatch, "kms_main_wp13_enforce", tno_mode="enforce"
    )
    transport = ASGITransport(app=kms_mod.app)
    async with AsyncClient(transport=transport, base_url="http://kms") as kc:
        api_hdr = {"Authorization": f"Bearer {api_tok}"}
        key_b64 = base64.b64encode(b"\x07" * 32).decode("ascii")
        owner = str(uuid.uuid4())
        # Only family DEKs are refused under DM_TNO_MODE=enforce. A 2FA secret, an Email-in
        # address token and a connector credential are not family keys, and sign-in, mail
        # receipt and wearable sync need them: each must still wrap AND unwrap.
        for namespace in ("totp", "inbound_address", "integration_cred"):
            aad_b64 = base64.b64encode(f"{namespace}:{uuid.uuid4()}".encode("ascii")).decode()
            extra = {"owner_id": owner} if namespace == "inbound_address" else {}
            wrapped = await kc.post(
                "/wrap", json={"dek": key_b64, "aad": aad_b64, **extra}, headers=api_hdr
            )
            assert wrapped.status_code == 200, (namespace, wrapped.text)
            resp = await kc.post(
                "/unwrap",
                json={"wrapped": wrapped.json()["wrapped"], "aad": aad_b64, **extra},
                headers=api_hdr,
            )
            assert resp.status_code == 200, (namespace, resp.text)
            assert resp.json()["dek"] == key_b64
        # The secops sensor probe keeps working too.
        sensor_b64 = base64.b64encode(b"secops:sensor-probe").decode()
        probe = await kc.post("/wrap", json={"dek": key_b64, "aad": sensor_b64}, headers=api_hdr)
        assert probe.status_code == 200
        probe = await kc.post(
            "/unwrap",
            json={"wrapped": probe.json()["wrapped"], "aad": sensor_b64},
            headers=api_hdr,
        )
        assert probe.status_code == 200 and probe.json()["dek"] == key_b64

        # A family DEK is refused in both directions, for the api and the worker alike.
        family_b64 = base64.b64encode(f"family:{uuid.uuid4()}".encode("ascii")).decode("ascii")
        wrapped_b64 = base64.b64encode(b"\x00" * 60).decode("ascii")
        for token in (api_tok, worker_tok):
            hdr = {"Authorization": f"Bearer {token}"}
            resp = await kc.post(
                "/unwrap", json={"wrapped": wrapped_b64, "aad": family_b64}, headers=hdr
            )
            assert resp.status_code == 403
            assert resp.json()["detail"] == "tno_enforce_forbids_family_dek"
            resp = await kc.post("/wrap", json={"dek": key_b64, "aad": family_b64}, headers=hdr)
            assert resp.status_code == 403
            assert resp.json()["detail"] == "tno_enforce_forbids_family_dek"

        # Worker epoch seeds are independent random 32B values (not deterministically derived)
        r1 = await kc.get("/worker-epochs", headers={"Authorization": f"Bearer {worker_tok}"})
        assert r1.status_code == 200
        seed1_cur = base64.b64decode(r1.json()["current"]["seed"])
        seed1_prev = base64.b64decode(r1.json()["previous"]["seed"])
        assert len(seed1_cur) == 32 and len(seed1_prev) == 32
        assert seed1_cur != seed1_prev

    # A second KMS instance with the EXACT SAME DM_MASTER_KEY generates a different random seed
    kms_mod2, _, worker_tok2 = _load_isolated_kms(
        monkeypatch, "kms_main_wp13_instance2", tno_mode="enforce"
    )
    async with AsyncClient(transport=ASGITransport(app=kms_mod2.app), base_url="http://kms") as kc2:
        r2 = await kc2.get("/worker-epochs", headers={"Authorization": f"Bearer {worker_tok2}"})
        assert r2.status_code == 200
        seed2_cur = base64.b64decode(r2.json()["current"]["seed"])
        assert seed2_cur != seed1_cur

    # Pruning an expired worker epoch zeroizes its bytearray seed in-place
    old_bucket = 100
    kms_mod._worker_epoch_slot(old_bucket)
    old_buf = kms_mod._WORKER_SEED_CACHE[old_bucket]
    assert any(b != 0 for b in old_buf)
    kms_mod._worker_epoch_slot(old_bucket + 2)
    assert old_bucket not in kms_mod._WORKER_SEED_CACHE
    assert all(b == 0 for b in old_buf)


@pytest.mark.asyncio
async def test_worker_ticket_redis_fail_closed_and_no_blocking_http_clients() -> None:
    reset_worker_tickets_for_tests()
    tid = uuid.uuid4()

    class _BrokenRedis:
        async def get(self, _k: str):
            raise ConnectionError("redis down")

        async def incr(self, _k: str):
            raise ConnectionError("redis down")

        async def set(self, _k: str, _v: str, **_kw):
            raise ConnectionError("redis down")

    with pytest.raises(WorkerTicketError, match="redis unavailable"):
        await consume_ticket_slot_async(_BrokenRedis(), tid)

    with pytest.raises(WorkerTicketError, match="redis unavailable"):
        await burn_worker_ticket_id_async(_BrokenRedis(), tid)

    with pytest.raises(WorkerTicketError, match="redis unavailable"):
        await consume_ticket_slot_async(None, uuid.uuid4(), require_redis=True)

    # Verify working Redis SET NX burn blocks replay
    class _MemRedis:
        def __init__(self) -> None:
            self.kv: dict[str, str] = {}

        async def get(self, k: str):
            return self.kv.get(k)

        async def incr(self, k: str):
            val = int(self.kv.get(k, "0")) + 1
            self.kv[k] = str(val)
            return val

        async def expire(self, _k: str, _ttl: int):
            return True

        async def set(self, k: str, v: str, ex: int | None = None, nx: bool = False):
            if nx and k in self.kv:
                return False
            self.kv[k] = v
            return True

        async def delete(self, k: str):
            self.kv.pop(k, None)

    mem = _MemRedis()
    tid2 = uuid.uuid4()
    await consume_ticket_slot_async(mem, tid2)
    await burn_worker_ticket_id_async(mem, tid2)
    assert mem.kv.get(f"wt_burned:{tid2}") == "1"
    with pytest.raises(WorkerTicketError, match="burned"):
        await consume_ticket_slot_async(mem, tid2)

    # No blocking httpx.Client in grant_context.py or worker_ticket.py
    import app.security.grant_context as gc_mod
    import app.security.worker_ticket as wt_mod

    assert "httpx.Client" not in inspect.getsource(gc_mod)
    assert "httpx.Client" not in inspect.getsource(wt_mod)


@pytest.mark.asyncio
async def test_pat_write_only_column_drives_enforcement_regardless_of_prefix(client) -> None:
    reg = await _opaque_register_helper(
        client, email="pat-col@example.com", password="Pat-WriteOnly-Col-Pass-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]

    # Case 1: Normal "dmk_" prefix, but write_only=True in DB -> MUST enforce write-only!
    raw_wo_normal_prefix = "dmk_" + secrets.token_urlsafe(32)
    # Case 2: "dmk_wo_" prefix, but write_only=False in DB -> NOT write-only!
    raw_normal_wo_prefix = "dmk_wo_" + secrets.token_urlsafe(32)

    async with _appdb.SessionLocal() as session:
        session.add(
            PersonalAccessToken(
                user_id=uid,
                family_id=fid,
                name="wo-by-column",
                token_hash=hash_token(raw_wo_normal_prefix),
                last_four=raw_wo_normal_prefix[-4:],
                scopes=["measurements:read", "measurements:write"],
                read_only=False,
                write_only=True,
                wrapped_dk_standard=None,
            )
        )
        session.add(
            PersonalAccessToken(
                user_id=uid,
                family_id=fid,
                name="not-wo-despite-prefix",
                token_hash=hash_token(raw_normal_wo_prefix),
                last_four=raw_normal_wo_prefix[-4:],
                scopes=["measurements:read", "measurements:write"],
                read_only=False,
                write_only=False,
                wrapped_dk_standard=None,
            )
        )
        await session.commit()

    async with _appdb.SessionLocal() as session:
        ctx1 = GrantRequestContext()
        tok1 = _grant_ctx.set(ctx1)
        try:
            _, _, scopes1 = await _resolve_api_identity(f"Bearer {raw_wo_normal_prefix}", session)
            assert scopes1 == frozenset({"measurements:write"})
            assert is_blind_ingest_request() is True
        finally:
            _grant_ctx.reset(tok1)

        ctx2 = GrantRequestContext()
        tok2 = _grant_ctx.set(ctx2)
        try:
            _, _, scopes2 = await _resolve_api_identity(f"Bearer {raw_normal_wo_prefix}", session)
            assert scopes2 == frozenset({"measurements:read", "measurements:write"})
            assert is_blind_ingest_request() is False
        finally:
            _grant_ctx.reset(tok2)


@pytest.mark.asyncio
async def test_no_plain_then_mask_sql_inserts_for_labs_and_documents(client) -> None:
    reg = await _opaque_register_helper(
        client, email="nomask-sql@example.com", password="No-Plain-Then-Mask-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]
    bundle = VaultKeyBundle(
        family_id=fid,
        key_epoch=1,
        dk_standard=bytearray(reg["dk_std"]),
        dk_private=bytearray(reg["dk_priv"]),
        priv_vault_seed=bytearray(reg["pv_seed"]),
        priv_vault_private_seed=bytearray(reg["pvp_seed"]),
    )

    executed_params: list[str] = []

    def _capture(_conn, _cursor, statement, parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("INSERT"):
            executed_params.append(f"{statement} || {parameters!r}")

    event.listen(_appdb.engine.sync_engine, "before_cursor_execute", _capture)
    try:
        async with _appdb.SessionLocal() as session:
            member_id = await session.scalar(
                select(FamilyMember.id).where(FamilyMember.family_id == fid)
            )
            assert member_id is not None
            with with_vault_bundle(bundle):
                await create_panel(
                    session,
                    family_id=fid,
                    member_id=member_id,
                    panel_type="SENSITIVE_ONCOLOGY_PANEL",
                    collected_on=datetime.date(2026, 11, 1),
                    fasting=True,
                    source=ObservationSource.manual,
                    document_id=None,
                    content=PanelContent(panel_name="Oncology Markers", lab_name="Quest"),
                    results=[
                        ResultInput(analyte="CA125_SECRET_MARKER", value=12.0, unit="U/mL"),
                    ],
                    principal=Principal.user(str(uid)),
                )
                await store_documents(
                    session,
                    family_id=fid,
                    member_id=member_id,
                    files=[
                        UploadedFile(
                            "ultra-secret-hiv-diagnosis.pdf",
                            "application/pdf",
                            b"%PDF-1.4 test",
                        )
                    ],
                    document_type=DocumentType.lab_report,
                    document_date=None,
                    exclude_from_processing=False,
                    principal=Principal.user(str(uid)),
                    scan_status=ScanStatus.clean,
                )
                await session.commit()
    finally:
        event.remove(_appdb.engine.sync_engine, "before_cursor_execute", _capture)

    joined = "\n".join(executed_params)
    assert "SENSITIVE_ONCOLOGY_PANEL" not in joined
    assert "CA125_SECRET_MARKER" not in joined
    assert "ultra-secret-hiv-diagnosis.pdf" not in joined


@pytest.mark.asyncio
async def test_backup_refuses_missing_recovery_wrap_and_export_refuses_unencrypted_fallback(
    client,
) -> None:
    reg = await _opaque_register_helper(
        client, email="backup-guard@example.com", password="Backup-Guard-Pass-1!"
    )
    fid: uuid.UUID = reg["family_id"]
    uid: uuid.UUID = reg["user_id"]

    async with _appdb.SessionLocal() as session:
        fk = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == fid))
        assert fk is not None
        fk.recovery_wrapped_dek = None
        fk.pub_vault = None
        fk.pub_vault_private = None
        await session.flush()

        # A backup refuses a missing recovery_wrapped_dek
        with pytest.raises(ValueError, match="no recovery-wrapped key"):
            await create_backup_archive(session, fid, Principal.user(str(uid)))

        # store_artifact on tno_v3 with no pub_vault and no unlocked bundle MUST refuse (never store plaintext)
        job = ExportJob(
            family_id=fid,
            requested_by=uid,
            kind="archive",
            status="running",
            expires_at=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=1),
        )
        session.add(job)
        await session.flush()
        with pytest.raises(HTTPException) as exc_info:
            await store_artifact(session, job, b"plaintext-archive-bytes")
        assert exc_info.value.status_code == 428

    # connector_ingest must not contain the static public fallback key
    ci_src = Path("app/services/connector_ingest.py").read_text(encoding="utf-8")
    assert "dm-dedup-fallback" not in ci_src
