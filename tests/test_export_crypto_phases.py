"""Portable rendering consumes a committed, coherent decrypted snapshot."""

import uuid

import pytest
from sqlalchemy import select, update

from app import db
from app.export import portable
from app.models.document import DocumentType, ScanStatus
from app.security.principal import Principal
from app.services.documents import UploadedFile, store_documents
from app.services.feature_flags import PolicyActor
from tests.crypto_write_cases import seed_crypto_family
from tests.recent_auth_cases import proof_headers

pytestmark = pytest.mark.security_foundation


async def test_dicom_previews_run_after_the_export_read_phase_commits(client, monkeypatch):
    async with db.SessionLocal() as session:
        seed = await seed_crypto_family(session)
        await store_documents(
            session,
            family_id=seed.family_id,
            member_id=seed.member_id,
            files=[UploadedFile("synthetic.dcm", "application/dicom", b"\x00" * 128 + b"DICM")],
            document_type=DocumentType.imaging,
            document_date=None,
            exclude_from_processing=False,
            principal=Principal.worker("export-test"),
            scan_status=ScanStatus.not_scanned,
        )
        await session.commit()
        observed = []
        real_collect = portable._collect

        async def collect(read_session, *args, **kwargs):
            observed.append(read_session)
            return await real_collect(read_session, *args, **kwargs)

        async def emit(archive, batch, previews, *, family_id):
            assert not observed[-1].in_transaction()
            assert not observed[-1].info.get("family_crypto_locks")
            assert not observed[-1].info.get("family_crypto_leases")
            for document_id, _ in batch:
                previews[str(document_id)] = {"skipped": "synthetic preview"}
            batch.clear()

        monkeypatch.setattr(portable, "_collect", collect)
        monkeypatch.setattr(portable, "_emit_previews", emit)
        spool, _ = await portable.build_portable_archive(
            session,
            seed.family_id,
            Principal.worker("export-test"),
            export_actor=PolicyActor(None, export_mode="operator"),
        )
        spool.close()


@pytest.mark.parametrize("change", ["token", "device"])
async def test_archive_rechecks_original_session_after_identity_preflight(
    client, monkeypatch, change
):
    from app.models.device import UserDevice
    from app.models.record_explanation import RecordExplanation
    from app.models.user import User
    from app.security.tokens import TokenBindings, create_token
    from app.services.record_explanations import generation
    from tests.crypto_background_cases import prepare_explanation_request, write_explanation_result
    from tests.crypto_write_cases import CryptoSeed
    from tests.test_assistant import _auth, _ctx

    token, unit, member = await _ctx(client, "archive-original-proof@example.com")
    async with db.SessionLocal() as session:
        user = await session.scalar(
            select(User).where(User.email == "archive-original-proof@example.com")
        )
        user_id, version = user.id, user.token_version
        from tests.crypto_write_cases import CREATED_AT

        device = UserDevice(
            id=uuid.uuid4(),
            user_id=user_id,
            platform="web",
            label="Synthetic browser",
            client_device_id=uuid.uuid4().hex,
            last_seen_at=CREATED_AT,
        )
        session.add(device)
        await session.flush()
        device_id = device.id
        seed = CryptoSeed(uuid.UUID(unit), uuid.UUID(member), "unused")
        await prepare_explanation_request(session, seed)
        await write_explanation_result(session, seed)
        row = await session.get(RecordExplanation, seed.rows["background_explanation"])
        row.state = "ready"
        await session.commit()
    token = create_token(
        str(user_id),
        "access",
        token_version=version,
        bindings=TokenBindings(device_id=device_id, device_epoch=0),
    )
    observed = []

    async def identity(*args, **kwargs):
        async with db.SessionLocal() as mutation:
            if change == "token":
                await mutation.execute(
                    update(User).where(User.id == user_id).values(token_version=version + 1)
                )
            else:
                import datetime

                await mutation.execute(
                    update(UserDevice)
                    .where(UserDevice.id == device_id)
                    .values(revoked_at=datetime.datetime.now(datetime.UTC))
                )
            await mutation.commit()
        observed.append(True)
        return None

    monkeypatch.setattr(generation, "resolve_generation_identity", identity)
    response = await client.get(
        f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
    )
    assert observed
    assert response.status_code == 401, response.text[:200]
