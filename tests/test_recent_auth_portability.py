# ruff: noqa: F811
"""HTTP proof changes admission only; portable recovery and operator cores remain independent."""

import argparse
import io
import json
import zipfile
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from app import db
from app.security.principal import Principal
from app.services.feature_flags import PolicyActor
from tests.recent_auth_cases import clock, egress_actor, mint_receipt, receipt_store  # noqa: F401
from tests.restore_helpers import replay_restored, restore_in_scope
from tests.test_scaling_backup import DOC_BYTES, SECRET_TITLE, _seed

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("host_restore_runner")]


async def test_http_archive_is_still_a_portable_offline_copy(client, egress_actor, receipt_store):
    await _seed(client, egress_actor.token, egress_actor.family_id, egress_actor.self_id)
    headers = await mint_receipt(client, egress_actor)
    response = await client.get(f"/families/{egress_actor.family_id}/archive", headers=headers)
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        assert {"index.html", "viewer/app.js", "fhir/bundle.json", "manifest.json"} <= set(names)
        assert SECRET_TITLE in archive.read("data/records.json").decode()
        assert any(
            archive.read(name) == DOC_BYTES for name in names if name.startswith("documents/")
        )
        for name in names:
            assert headers["X-Step-Up-Token"].encode() not in archive.read(name)
            assert b"request_credential_fingerprint" not in archive.read(name)


async def test_http_backup_restores_under_a_new_master_and_exports(
    client, egress_actor, receipt_store, db_session, monkeypatch
):
    from app.backup.archive import restore_backup_archive
    from app.export.exporter import export_family
    from app.export.portable import build_portable_archive
    from app.security import boundary
    from app.security.kms import LocalKMS

    await _seed(client, egress_actor.token, egress_actor.family_id, egress_actor.self_id)
    response = await client.get(
        f"/families/{egress_actor.family_id}/backup",
        headers=await mint_receipt(client, egress_actor),
    )
    assert response.status_code == 200
    assert SECRET_TITLE.encode() not in response.content and DOC_BYTES not in response.content
    monkeypatch.setattr(boundary, "get_kms", lambda: LocalKMS(b"\x93" * 32))
    family = await restore_in_scope(
        restore_backup_archive,
        db_session,
        response.content,
        egress_actor.recovery_phrase,
        Principal.worker("restore"),
    )
    await db_session.commit()
    await replay_restored(db_session)  # A restored family serves only after replay
    for fmt in ["json", "fhir"]:
        result = await export_family(db_session, family, Principal.worker("verify"), fmt=fmt)
        assert SECRET_TITLE in json.dumps(result)
        await db_session.commit()  # preserve each successful readable-export audit
    spool, _ = await build_portable_archive(
        db_session,
        family,
        Principal.worker("verify"),
        export_actor=PolicyActor(None, export_mode="operator"),
    )
    with spool, zipfile.ZipFile(spool) as archive:
        assert "index.html" in archive.namelist()
        assert SECRET_TITLE in archive.read("data/records.json").decode()
        assert any(
            archive.read(name) == DOC_BYTES
            for name in archive.namelist()
            if name.startswith("documents/")
        )


async def test_operator_paths_need_no_receipt_store(
    client, egress_actor, db_session, tmp_path, monkeypatch
):
    from app import cli
    from app.security import boundary
    from app.security.kms import LocalKMS
    from app.services import recent_auth

    await _seed(client, egress_actor.token, egress_actor.family_id, egress_actor.self_id)
    monkeypatch.setattr(cli, "SessionLocal", db.SessionLocal)
    forbidden = AsyncMock(side_effect=AssertionError("operator path requested HTTP proof"))
    monkeypatch.setattr(recent_auth, "require_recent_auth", forbidden)
    monkeypatch.setattr(recent_auth, "store_receipt", forbidden)
    backup, archive, readable = [
        tmp_path / name for name in ["backup.zip", "archive.zip", "record.json"]
    ]
    await cli._backup(argparse.Namespace(family=egress_actor.family_id, out=str(backup)))
    await cli._archive(argparse.Namespace(family=egress_actor.family_id, out=str(archive)))
    assert backup.is_file() and archive.is_file()
    restored = async_sessionmaker(db_session.bind, expire_on_commit=False)
    monkeypatch.setattr(cli, "SessionLocal", restored)
    monkeypatch.setattr(db, "SessionLocal", restored)
    monkeypatch.setattr(boundary, "get_kms", lambda: LocalKMS(b"\x73" * 32))
    await cli._restore(
        cli.build_parser().parse_args(
            ["restore", "--in", str(backup), "--recovery-code", egress_actor.recovery_phrase]
        )
    )
    await cli._export(
        argparse.Namespace(family=egress_actor.family_id, format="json", out=str(readable))
    )
    assert SECRET_TITLE in readable.read_text()
    from app.models.user import User

    # People the archive creates spend a REAL active login's daily budget. A restore
    # carries family data, not logins, so the operator names one that exists here.
    actor_email = "operator-import@example.com"
    async with restored() as session:
        session.add(
            User(email=actor_email, password_hash="synthetic-unused-hash", display_name="Op")
        )
        await session.commit()
    await cli._import_archive(
        argparse.Namespace(
            **{"family": egress_actor.family_id, "in": str(archive), "actor_email": actor_email}
        )
    )
    await cli._archive(argparse.Namespace(family=egress_actor.family_id, out=str(archive)))
    with zipfile.ZipFile(archive) as result:
        assert len(json.loads(result.read("data/records.json"))) == 2
    forbidden.assert_not_called()
