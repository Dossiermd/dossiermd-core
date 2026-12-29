"""Target-policy transaction witnesses. Run only against the migrated disposable PG lane."""

import asyncio
import datetime
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, func, select

from app import db
from app.api import units
from app.config import get_settings
from app.deps import CurrentUser
from app.models.audit import AuditAction, AuditLog
from app.models.export_job import ExportJob
from app.models.family import FamilyMember, Membership, Role
from app.models.feature_flag import FeatureFlag
from app.models.integration import Integration
from app.models.measurement import Measurement
from app.models.user import User
from app.schemas import MembershipUpdate
from app.security.principal import Principal
from app.services import oauth_health
from app.services.export_jobs import create_export_job
from tests.archive_helpers import archive_manifest
from tests.device_transport import _family_devices
from tests.policy_assertions import no_policy_effects
from tests.test_oauth_sync import _make_integration
from tests.test_profile_sync_permissions import mirror_case
from tests.test_profile_sync_pg import _lock_gates, _locked_admin, _manager, _run_blocked

pytestmark = [pytest.mark.pg, pytest.mark.pg_race, pytest.mark.asyncio]
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("change_first", [False, True])
@pytest.mark.parametrize("change", ["departure", "demotion"])
@pytest.mark.parametrize("entry", ["manual", "manual_retry", "worker", "inline"])
async def test_connector_policy_serializes_with_actor_change(
    pg_race, pg_client, monkeypatch, frozen_app_clock, change_first, change, entry
):
    from app.api.integrations import sync_now
    from app.worker import main as worker

    _, family, member, destination, actor = await mirror_case(pg_client)
    manager = await _manager(pg_client, family, actor)
    monkeypatch.setattr(get_settings(), "oura_client_id", "synthetic")
    monkeypatch.setattr(get_settings(), "oura_client_secret", SecretStr("synthetic"))
    iid = await _make_integration(
        str(family), str(member), {"access_token": "synthetic"}, connected_by_user_id=actor
    )
    if entry == "manual_retry":
        async with db.SessionLocal() as session:
            row = await session.get(Integration, iid)
            row.status, row.last_error = "disabled", "policy_denied"
            await session.commit()
    winner = "change" if change_first else "write"
    gate, pids, arrived, _ = _lock_gates(
        pg_race, monkeypatch, winner=winner, write_families={family, destination}, target=family
    )
    calls = []

    async def fresh(client, provider, bundle):
        calls.append("refresh")
        return bundle

    async def fetch(*args, **kwargs):
        calls.append("fetch")
        return oauth_health.FetchResult([], [])

    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)

    async def execute():
        if entry == "worker":
            await worker.sync_one_integration({}, str(iid))
            return
        async with pg_race.participant("connector-policy") as participant:
            session = participant.session
            if entry in {"manual", "manual_retry"}:
                from fastapi import HTTPException

                current = CurrentUser(
                    await session.get(User, manager), Principal.user(str(manager))
                )
                try:
                    await sync_now(family, iid, current, session, None)
                except HTTPException as exc:
                    assert exc.status_code == 404 and exc.detail == "feature not available"
            else:
                from app.services.integrations import sync_integration

                row = await session.get(Integration, iid)
                await sync_integration(session, row, Principal.worker("inline"))
            await session.commit()

    async def revoke():
        async with pg_race.participant("connector-actor-change") as participant:
            session = participant.session
            current = CurrentUser(await session.get(User, manager), Principal.user(str(manager)))
            await _locked_admin(family, current, session)
            if change == "demotion":
                await units.update_membership(
                    family, actor, MembershipUpdate(role=Role.viewer), current, session
                )
            else:
                await units.remove_membership(family, actor, current, session)

    with no_policy_effects(monkeypatch) as effects:
        await _run_blocked(
            pg_race, gate, pids, arrived, winner=winner, write=execute, change=revoke
        )
    if change_first:
        effects.assert_zero()
        assert calls == []
    else:
        # The credentials are sealed to the server's key service, not to the family's keys.
        assert effects.kms_unwraps >= 1 and effects.boundary_opens == 0
    async with pg_race.observer() as observer:
        role = await observer.scalar(
            select(Membership.role).where(
                Membership.family_id == family, Membership.user_id == actor
            )
        )
        assert role == (Role.viewer if change == "demotion" else None)
        row = await observer.get(Integration, iid)
        if change == "departure":
            assert row is None
        else:
            assert row.connected_by_user_id == actor


IMPORT_WORKER = r"""
import asyncio, json, os, sys, uuid
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.services import export_jobs
from app.models.export_job import ExportJob
from app.security.grant_context import with_vault_bundle
from app.security.vault_grant import VaultKeyBundle

def keys():
    sent = json.loads(os.environ['TEST_FAMILY_KEYS'])
    return VaultKeyBundle(
        family_id=uuid.UUID(sent['family_id']), key_epoch=sent['key_epoch'],
        **{k: bytearray.fromhex(v) for k, v in sent['keys'].items()},
    )

async def main():
    engine = create_async_engine(os.environ['DM_TEST_DATABASE_URL'])
    loaded = []
    original = export_jobs.load_artifact
    async def observed(job):
        loaded.append(job.id)
        return await original(job)
    export_jobs.load_artifact = observed
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            with with_vault_bundle(keys()):
                await export_jobs.run_export_job(session, uuid.UUID(sys.argv[1]))
            row = await session.get(ExportJob, uuid.UUID(sys.argv[1]))
            print(f'committed {row.status} {row.error} {len(loaded)}', flush=True)
            await asyncio.Event().wait()
    finally:
        await engine.dispose()
asyncio.run(main())
"""


async def test_import_policy_denial_survives_worker_process_restart(
    pg_race, pg_client, monkeypatch
):
    _, family, _, _, actor = await mirror_case(pg_client)
    monkeypatch.setattr(get_settings(), "archive_import_enabled", True)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as source:
        source.writestr(
            "manifest.json",
            json.dumps(archive_manifest(family)),
        )
        source.writestr(
            "data/members.json",
            json.dumps([{"id": str(family), "display_name": "Synthetic imported person"}]),
        )
    payload = archive.getvalue()
    bundle = _family_devices[family].bundle(family)
    family_keys = json.dumps(
        {
            "family_id": str(family),
            "key_epoch": bundle.key_epoch,
            "keys": {
                name: bytes(value).hex()
                for name in (
                    "dk_standard",
                    "dk_private",
                    "priv_vault_seed",
                    "priv_vault_private_seed",
                )
                if (value := getattr(bundle, name)) is not None
            },
        }
    )
    people = select(func.count()).select_from(FamilyMember).where(FamilyMember.family_id == family)
    async with pg_race.observer() as session:
        people_before = await session.scalar(people)
    async with pg_race.observer() as session:
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == "archive_import"))
        if flag is None:
            flag = FeatureFlag(key="archive_import", default_enabled=True)
            session.add(flag)
        original_rules = flag.rules or {}
        flag.rules = {
            **original_rules,
            "deny": {
                **original_rules.get("deny", {}),
                "families": [*original_rules.get("deny", {}).get("families", []), str(family)],
            },
        }
        job = await create_export_job(
            session, family_id=family, requested_by=actor, kind="import", source=io.BytesIO(payload)
        )
        job_id = job.id
        await session.commit()
    for stage in ("denied", "reenabled", "departed_retry", "authorized_retry", "completed_restart"):
        if stage == "reenabled":
            async with pg_race.observer() as session:
                flag = await session.scalar(
                    select(FeatureFlag).where(FeatureFlag.key == "archive_import")
                )
                flag.rules = {
                    **original_rules,
                    "allow": {
                        **original_rules.get("allow", {}),
                        "families": [
                            *original_rules.get("allow", {}).get("families", []),
                            str(family),
                        ],
                    },
                }
                await session.commit()
        if stage in ("departed_retry", "authorized_retry"):
            async with pg_race.observer() as session:
                if stage == "departed_retry":
                    await session.execute(
                        delete(Membership).where(
                            Membership.family_id == family, Membership.user_id == actor
                        )
                    )
                else:
                    session.add(Membership(family_id=family, user_id=actor, role=Role.owner))
                # Explicitly submit a new upload; failed jobs are never reset or replayed.
                job = await create_export_job(
                    session,
                    family_id=family,
                    requested_by=actor,
                    kind="import",
                    source=io.BytesIO(payload),
                )
                job_id = job.id
                await session.commit()
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            IMPORT_WORKER,
            str(job_id),
            cwd=ROOT,
            env={
                **os.environ,
                "PYTHONPATH": str(ROOT),
                "DM_ARCHIVE_IMPORT_ENABLED": "true",
                "TEST_FAMILY_KEYS": family_keys,
            },
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            receipt = await asyncio.wait_for(process.stdout.readline(), 60)
            expected = {
                "authorized_retry": b"committed ready None 1\n",
                "completed_restart": b"committed ready None 0\n",
            }.get(stage, b"committed failed policy_denied 0\n")
            assert receipt == expected
        finally:
            if process.returncode is None:
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 60)
            except TimeoutError:
                process.kill()
                await process.wait()
                raise
        assert process.returncode is not None

    async with pg_race.observer() as observer:
        job = await observer.get(ExportJob, job_id)
        assert job.status == "ready" and job.result["members"] == 1
        assert await observer.scalar(people) == people_before + 1


@pytest.mark.parametrize("change_first", [False, True])
@pytest.mark.parametrize("feature", ["measurements", "integration_oura"])
async def test_connector_denied_destination_feature_keeps_mirror_race_closed(
    pg_race, pg_client, monkeypatch, frozen_app_clock, change_first, feature
):
    from app.services.connector_ingest import persist_pulled_samples
    from tests.test_connector_ingest import sample
    from tests.test_profile_sync_permissions import track_opens

    _, family, member, destination, actor = await mirror_case(pg_client)
    manager = await _manager(pg_client, destination, actor)
    monkeypatch.setattr(get_settings(), "oura_client_id", "synthetic")
    monkeypatch.setattr(get_settings(), "oura_client_secret", SecretStr("synthetic"))
    async with pg_race.observer() as session:
        flag = await session.scalar(select(FeatureFlag).where(FeatureFlag.key == feature))
        if flag is None:
            flag = FeatureFlag(key=feature, default_enabled=True)
            session.add(flag)
        rules = flag.rules or {}
        flag.rules = {
            **rules,
            "deny": {
                **rules.get("deny", {}),
                "families": [*rules.get("deny", {}).get("families", []), str(destination)],
            },
        }
        await session.commit()
    iid = await _make_integration(
        str(family), str(member), {"access_token": "synthetic"}, connected_by_user_id=actor
    )
    winner = "change" if change_first else "write"
    gate, pids, arrived, _ = _lock_gates(
        pg_race,
        monkeypatch,
        winner=winner,
        write_families={family, destination},
        target=destination,
    )
    opened = track_opens(monkeypatch)
    destination_unwraps = select(AuditLog.id).where(
        AuditLog.family_id == destination, AuditLog.action == AuditAction.key_unwrap
    )
    async with pg_race.observer() as observer:
        baseline_unwraps = set(await observer.scalars(destination_unwraps))

    async def ingest():
        async with pg_race.participant("connector-mirror-policy") as participant:
            session = participant.session
            result = await persist_pulled_samples(
                session,
                integration=await session.get(Integration, iid),
                principal=Principal.worker("test"),
                provider="oura",
                samples=[sample(frozen_app_clock - datetime.timedelta(days=1), 61)],
            )
            assert result.created == 1
            await session.commit()

    async def demote():
        async with pg_race.participant("mirror-destination-demotion") as participant:
            session = participant.session
            current = CurrentUser(await session.get(User, manager), Principal.user(str(manager)))
            await _locked_admin(destination, current, session)
            await units.update_membership(
                destination, actor, MembershipUpdate(role=Role.viewer), current, session
            )

    await _run_blocked(pg_race, gate, pids, arrived, winner=winner, write=ingest, change=demote)
    assert destination not in opened
    async with pg_race.observer() as observer:
        for target, expected in ((family, 1), (destination, 0)):
            assert (
                await observer.scalar(
                    select(func.count())
                    .select_from(Measurement)
                    .where(Measurement.family_id == target)
                )
                == expected
            )
        assert set(await observer.scalars(destination_unwraps)) == baseline_unwraps


async def test_connector_policy_rechecks_independent_commit_before_vendor(
    pg_race, pg_client, monkeypatch
):
    from app.services import integrations

    _, family, member, _, actor = await mirror_case(pg_client)
    monkeypatch.setattr(get_settings(), "oura_client_id", "synthetic")
    monkeypatch.setattr(get_settings(), "oura_client_secret", SecretStr("synthetic"))
    iid = await _make_integration(
        str(family), str(member), {"access_token": "synthetic"}, connected_by_user_id=actor
    )
    original = integrations.read_sync_grant
    calls = []

    async def after_decrypt_commit(*args, **kwargs):
        captured = await original(*args, **kwargs)
        assert captured is not None
        async with pg_race.observer() as session:
            flag = await session.scalar(
                select(FeatureFlag).where(FeatureFlag.key == "integration_oura")
            )
            if flag is None:
                flag = FeatureFlag(key="integration_oura", default_enabled=True)
                session.add(flag)
            rules = flag.rules or {}
            flag.rules = {
                **rules,
                "deny": {
                    **rules.get("deny", {}),
                    "families": [*rules.get("deny", {}).get("families", []), str(family)],
                },
            }
            await session.commit()
        return captured

    async def forbidden(*args, **kwargs):
        calls.append("vendor")
        raise AssertionError("vendor request after committed policy denial")

    monkeypatch.setattr(integrations, "read_sync_grant", after_decrypt_commit)
    monkeypatch.setattr(oauth_health, "ensure_fresh", forbidden)
    monkeypatch.setattr(oauth_health, "fetch_readings", forbidden)
    with no_policy_effects(monkeypatch) as effects:
        async with pg_race.participant("connector-policy-commit") as participant:
            session = participant.session
            row = await session.get(Integration, iid)
            assert (
                await oauth_health.sync_oauth_integration(session, row, Principal.worker("test"))
                == 0
            )
            await session.commit()
    assert effects.kms_unwraps == 1 and effects.boundary_opens == 0
    assert effects.vendor_calls == 0 and effects.email_sends == 0
    assert calls == []
    async with pg_race.observer() as observer:
        row = await observer.get(Integration, iid)
        assert (row.status, row.last_error) == ("disabled", "policy_denied")
