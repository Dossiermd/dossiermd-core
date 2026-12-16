"""Real connector/import entry points honor current destination policy before effects."""

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select

from app import db
from app.config import get_settings
from app.models.feature_flag import FeatureFlag
from app.models.integration import Integration
from app.security.principal import Principal
from app.services import oauth_health
from tests.policy_assertions import no_policy_effects
from tests.target_policy_helpers import PLAN_OFF, make_policy_case, restore_billing  # noqa: F401
from tests.test_measurements import _auth
from tests.test_oauth_sync import _make_integration


@pytest.fixture(autouse=True)
def configured_provider(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "polar_client_id", "synthetic-client")
    monkeypatch.setattr(settings, "polar_client_secret", SecretStr("synthetic-secret"))


async def prepare_connector(client):
    case = await make_policy_case(client)
    case.prepared_feature = "integration_polar"
    async with db.SessionLocal() as session:
        from app.models.family import Membership, Role

        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == case.denied_family_id, Membership.user_id == case.user_id
            )
        )
        membership.role = Role.admin
        session.add(FeatureFlag(key=case.prepared_feature, default_enabled=True))
        await session.commit()
    iid = await _make_integration(
        str(case.denied_family_id),
        str(case.denied_member_id),
        {"access_token": "synthetic", "x_user_id": 42, "polar_registered_user_id": 42},
        provider="polar",
        connected_by_user_id=case.user_id,
    )
    return case, iid


@pytest.fixture
def vendor_requests(monkeypatch):
    requests = []

    async def transport(self, request):
        requests.append(request)
        return httpx.Response(204)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    return requests


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize("entry", ["provider", "manual", "worker", "inline"])
@pytest.mark.parametrize(
    "reason",
    [
        "flag_off",
        PLAN_OFF,
        "missing_off_row",
        "misconfigured",
        "departed_actor",
        "demoted_actor",
        "unknown_actor",
    ],
)
async def test_connector_policy_denial_precedes_credential_open(
    client, monkeypatch, reason, entry, vendor_requests
):
    case, iid = await prepare_connector(client)
    if reason == "misconfigured":
        monkeypatch.setattr(get_settings(), "polar_client_id", None)
    elif reason == "unknown_actor":
        async with db.SessionLocal() as session:
            (await session.get(Integration, iid)).connected_by_user_id = None
            await session.commit()
    else:
        await case.set_denial("viewer" if reason == "demoted_actor" else reason)
    with no_policy_effects(monkeypatch) as effects:
        if entry == "manual":
            response = await client.post(
                f"/families/{case.denied_family_id}/integrations/{iid}/sync",
                headers=_auth(case.token),
            )
            assert (
                response.status_code == 404 and response.json()["detail"] == "feature not available"
            )
        elif entry == "worker":
            from app.worker import main as worker

            monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
            assert await worker.sync_one_integration({}, str(iid)) == 0
        else:
            from app.services.integrations import sync_integration

            sync = oauth_health.sync_oauth_integration if entry == "provider" else sync_integration
            async with db.SessionLocal() as session:
                row = await session.get(Integration, iid)
                assert await sync(session, row, Principal.worker("test")) == 0
                await session.commit()
    effects.assert_zero()
    assert vendor_requests == []
    if entry != "manual":
        async with db.SessionLocal() as session:
            row = await session.get(Integration, iid)
            assert row.status == "disabled"
            assert row.last_error == "policy_denied"


@pytest.mark.asyncio
async def test_usage_archive_import_is_target_family_scoped(client, monkeypatch):
    case = await make_policy_case(client)
    case.prepared_feature = "archive_import"
    monkeypatch.setattr(get_settings(), "archive_import_enabled", True)
    await case.set_denial("flag_off")
    for family, enabled in [
        (case.allowed_family_id, True),
        (case.denied_family_id, False),
        (case.allowed_family_id, True),
    ]:
        response = await client.get(f"/families/{family}/usage", headers=_auth(case.token))
        assert response.status_code == 200, response.text
        assert response.json()["archive_import_enabled"] is enabled
        flags = await client.get(f"/feature-flags?family_id={family}", headers=_auth(case.token))
        assert flags.json()["archive_import"] is enabled
    monkeypatch.setattr(get_settings(), "archive_import_enabled", False)
    for family in (case.allowed_family_id, case.denied_family_id):
        response = await client.get(f"/families/{family}/usage", headers=_auth(case.token))
        assert response.json()["archive_import_enabled"] is False


@pytest.mark.asyncio
async def test_queued_import_policy_denies_before_source_load_and_survives_restart(
    client, monkeypatch
):
    from app.models.export_job import ExportJob
    from app.services import export_jobs

    case = await make_policy_case(client)
    case.prepared_feature = "archive_import"
    monkeypatch.setattr(get_settings(), "archive_import_enabled", True)
    async with db.SessionLocal() as session:
        from app.models.family import Membership, Role

        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == case.denied_family_id, Membership.user_id == case.user_id
            )
        )
        membership.role = Role.admin
        job = await export_jobs.create_export_job(
            session,
            family_id=case.denied_family_id,
            requested_by=case.user_id,
            kind="import",
            source=b"source-must-not-load",
        )
        job_id = job.id
        await session.commit()
    await case.set_denial("flag_off")
    calls = []

    async def forbidden(job):
        calls.append(job.id)
        raise AssertionError("denied source opened")

    monkeypatch.setattr(export_jobs, "load_artifact", forbidden)
    async with db.SessionLocal() as session:
        await export_jobs.run_export_job(session, job_id)
    assert calls == []
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, job_id)
        assert (job.status, job.error) == ("failed", "policy_denied")
        await session.execute(delete(FeatureFlag).where(FeatureFlag.key == "archive_import"))
        await session.commit()
    async with db.SessionLocal() as restarted_session:
        await export_jobs.run_export_job(restarted_session, job_id)
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("boundary", ["decrypt_commit", "refresh_return", "fetch_return"])
@pytest.mark.parametrize("reason", ["flag_off", PLAN_OFF, "departed_actor"])
async def test_connector_policy_rechecks_after_transaction_and_vendor_boundaries(
    client, monkeypatch, boundary, reason
):
    from app.services import integrations

    case, iid = await prepare_connector(client)
    events = []
    original = integrations.read_sync_grant

    async def read(*args, **kwargs):
        result = await original(*args, **kwargs)
        if boundary == "decrypt_commit":
            await case.set_denial(reason)
        return result

    async def fresh(client, provider, bundle):
        events.append("refresh")
        if boundary == "refresh_return":
            await case.set_denial(reason)
        return bundle

    async def fetch(*args, **kwargs):
        events.append("fetch")
        if boundary == "fetch_return":
            await case.set_denial(reason)
        return oauth_health.FetchResult([], [])

    monkeypatch.setattr(integrations, "read_sync_grant", read)
    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert (
            await oauth_health.sync_oauth_integration(session, row, Principal.worker("test")) == 0
        )
        await session.commit()
    assert (
        events
        == {
            "decrypt_commit": [],
            "refresh_return": ["refresh"],
            "fetch_return": ["refresh", "fetch"],
        }[boundary]
    )
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert (row.status, row.last_error) == ("disabled", "policy_denied")


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["provider", "manual", "worker", "inline"])
async def test_connector_allowed_reaches_real_credentials_and_provider(
    client, monkeypatch, entry, vendor_requests
):
    case, iid = await prepare_connector(client)
    if entry == "manual":
        response = await client.post(
            f"/families/{case.denied_family_id}/integrations/{iid}/sync",
            headers=_auth(case.token),
        )
        assert response.status_code == 200, response.text
    elif entry == "worker":
        from app.worker import main as worker

        monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
        assert await worker.sync_one_integration({}, str(iid)) == 0
    else:
        from app.services.integrations import sync_integration

        sync = oauth_health.sync_oauth_integration if entry == "provider" else sync_integration
        async with db.SessionLocal() as session:
            row = await session.get(Integration, iid)
            await sync(session, row, Principal.worker("test"))
            await session.commit()
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert row.status == "active" and row.last_error is None
    assert vendor_requests
    assert all(
        request.headers["Authorization"] == "Bearer synthetic" for request in vendor_requests
    )


@pytest.mark.asyncio
@pytest.mark.security_foundation
async def test_policy_paused_connector_needs_explicit_authorized_retry(
    client, monkeypatch, vendor_requests
):
    from app.worker import main as worker

    case, iid = await prepare_connector(client)
    monkeypatch.setattr(worker, "SessionLocal", db.SessionLocal)
    await case.set_denial("flag_off")
    assert await worker.sync_one_integration({}, str(iid)) == 0
    url = f"/families/{case.denied_family_id}/integrations/{iid}/sync"
    with no_policy_effects(monkeypatch) as effects:
        assert (await client.post(url, headers=_auth(case.token))).status_code == 404
    effects.assert_zero()
    assert vendor_requests == []
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert (row.status, row.last_error) == ("disabled", "policy_denied")
        actor, credentials, connected_at = (
            row.connected_by_user_id,
            row.credentials_ciphertext,
            row.connected_at,
        )
        flag = await session.scalar(
            select(FeatureFlag).where(FeatureFlag.key == case.prepared_feature)
        )
        flag.rules = {}
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        assert await worker.sync_one_integration({}, str(iid)) == 0
    effects.assert_zero()
    assert vendor_requests == []
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert row.status == "disabled" and row.credentials_ciphertext == credentials
    response = await client.post(url, headers=_auth(case.token))
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "active"
    assert vendor_requests
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert row.last_error is None
        assert (row.connected_by_user_id, row.connected_at) == (actor, connected_at)
        # A successful sync may re-seal refreshed credentials; it must retain the grant.
        bundle = await oauth_health._load_bundle(session, row, Principal.user(str(case.user_id)))
        assert bundle["access_token"] == "synthetic"


@pytest.mark.asyncio
@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "state", ["actorless", "restored", "disabled", "departed_actor", "viewer", "inactive_actor"]
)
async def test_sync_retry_cannot_reactivate_ineligible_connector(
    client, monkeypatch, vendor_requests, state
):
    from app.models.family import Membership, Role
    from app.models.user import User
    from tests.test_measurements import _ctx

    case, iid = await prepare_connector(client)
    manager_token, _, _ = await _ctx(client, "retry-manager@example.com")
    manager_id = (await client.get("/me", headers=_auth(manager_token))).json()["id"]
    async with db.SessionLocal() as session:
        import uuid

        session.add(
            Membership(
                user_id=uuid.UUID(manager_id), family_id=case.denied_family_id, role=Role.admin
            )
        )
        row = await session.get(Integration, iid)
        row.status, row.last_error = "disabled", "policy_denied"
        if state in {"actorless", "restored"}:
            row.connected_by_user_id = None
        if state in {"restored", "disabled"}:
            row.last_error = None
        if state in {"departed_actor", "viewer"}:
            membership = await session.scalar(
                select(Membership).where(
                    Membership.family_id == case.denied_family_id,
                    Membership.user_id == case.user_id,
                )
            )
            if state == "departed_actor":
                await session.delete(membership)
            else:
                membership.role = Role.viewer
        if state == "inactive_actor":
            (await session.get(User, case.user_id)).is_active = False
        credentials = row.credentials_ciphertext
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        response = await client.post(
            f"/families/{case.denied_family_id}/integrations/{iid}/sync",
            headers=_auth(manager_token),
        )
    assert response.status_code == 404, response.text
    effects.assert_zero()
    assert vendor_requests == []
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert row.status == "disabled" and row.credentials_ciphertext == credentials


@pytest.mark.asyncio
@pytest.mark.parametrize("feature", ["measurements", "integration_polar"])
async def test_connector_mirror_denied_destination_opens_nothing(
    client, monkeypatch, frozen_app_clock, feature
):
    import datetime

    from app.services.connector_ingest import persist_pulled_samples
    from tests.test_connector_ingest import sample
    from tests.test_profile_sync_permissions import measurement_count, mirror_case, track_opens

    _, fid, mid, destination, actor = await mirror_case(client)
    async with db.SessionLocal() as session:
        session.add(
            FeatureFlag(
                key="integration_polar",
                default_enabled=True,
                rules={"deny": {"families": [str(destination)]}}
                if feature == "integration_polar"
                else {},
            )
        )
        if feature == "measurements":
            session.add(
                FeatureFlag(
                    key=feature,
                    default_enabled=True,
                    rules={"deny": {"families": [str(destination)]}},
                )
            )
        await session.commit()
    iid = await _make_integration(
        str(fid),
        str(mid),
        {"access_token": "synthetic"},
        provider="polar",
        connected_by_user_id=actor,
    )
    opened = track_opens(monkeypatch)
    async with db.SessionLocal() as session:
        result = await persist_pulled_samples(
            session,
            integration=await session.get(Integration, iid),
            principal=Principal.worker("test"),
            provider="polar",
            samples=[sample(frozen_app_clock - datetime.timedelta(days=1), 61)],
        )
        assert result.created == 1
        await session.commit()
    assert await measurement_count(fid) == 1
    assert await measurement_count(destination) == 0
    assert destination not in opened


@pytest.mark.asyncio
async def test_direct_file_import_commit_denies_before_staged_decrypt(
    client, monkeypatch, frozen_app_clock
):
    import datetime

    from fastapi import HTTPException

    from app.services.measurement_import import commit_import
    from tests.test_measurement_import_service import _limits, _samples, _stage

    case = await make_policy_case(client)
    case.prepared_feature = "integration_file_import"
    async with db.SessionLocal() as session:
        staged = await _stage(
            session,
            case.denied_family_id,
            case.denied_member_id,
            case.user_id,
            _samples(1, start=frozen_app_clock - datetime.timedelta(days=1)),
            [],
            _limits(),
            frozen_app_clock,
        )
        await session.commit()
    await case.set_denial("flag_off")
    with no_policy_effects(monkeypatch) as effects:
        async with db.SessionLocal() as session:
            with pytest.raises(HTTPException) as denied:
                await commit_import(
                    session,
                    family_id=case.denied_family_id,
                    run_id=staged.run_id,
                    principal=Principal.user(str(case.user_id)),
                    acting_user_id=case.user_id,
                    now=frozen_app_clock,
                )
            assert denied.value.status_code == 404
            assert denied.value.detail == "feature not available"
    effects.assert_zero()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint,role",
    [
        ("archive/import", "member"),
        ("exports/import", "member"),
        ("measurements/import/preview", "viewer"),
    ],
)
async def test_import_execution_role_denials_are_unavailable(client, monkeypatch, endpoint, role):
    from app.models.family import Membership, Role

    case = await make_policy_case(client)
    monkeypatch.setattr(get_settings(), "archive_import_enabled", True)
    async with db.SessionLocal() as session:
        member = await session.scalar(
            select(Membership).where(
                Membership.family_id == case.denied_family_id, Membership.user_id == case.user_id
            )
        )
        member.role = Role(role)
        await session.commit()
    with no_policy_effects(monkeypatch) as effects:
        response = await client.post(
            f"/families/{case.denied_family_id}/{endpoint}",
            headers=_auth(case.token),
            data={"member_id": str(case.denied_member_id)},
            files={"file": ("synthetic.csv", b"not-opened", "text/csv")},
        )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "feature not available"
    effects.assert_zero()


@pytest.mark.asyncio
async def test_file_import_mirror_uses_destination_file_policy(
    client, monkeypatch, frozen_app_clock
):
    import datetime

    from app.services.measurement_import import commit_import
    from tests.test_measurement_import_service import _limits, _samples, _stage
    from tests.test_profile_sync_permissions import measurement_count, mirror_case, track_opens

    _, family, member, destination, actor = await mirror_case(client)
    async with db.SessionLocal() as session:
        staged = await _stage(
            session,
            family,
            member,
            actor,
            _samples(1, start=frozen_app_clock - datetime.timedelta(days=1)),
            [],
            _limits(),
            frozen_app_clock,
        )
        session.add(
            FeatureFlag(
                key="integration_file_import",
                default_enabled=True,
                rules={"deny": {"families": [str(destination)]}},
            )
        )
        await session.commit()
    opened = track_opens(monkeypatch)
    async with db.SessionLocal() as session:
        await commit_import(
            session,
            family_id=family,
            run_id=staged.run_id,
            principal=Principal.user(str(actor)),
            acting_user_id=actor,
            now=frozen_app_clock,
        )
        await session.commit()
    assert await measurement_count(family) == 1
    assert await measurement_count(destination) == 0
    assert destination not in opened


@pytest.mark.asyncio
async def test_connector_reconnected_during_refresh_stops_without_expired_row_access(
    client, monkeypatch
):
    import datetime

    case, iid = await prepare_connector(client)
    calls = []

    async def fresh(client, provider, bundle):
        async with db.SessionLocal() as session:
            row = await session.get(Integration, iid)
            row.connected_at += datetime.timedelta(seconds=1)
            await session.commit()
        return bundle

    async def fetch(*args, **kwargs):
        calls.append("fetch")
        return oauth_health.FetchResult([], [])

    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert (
            await oauth_health.sync_oauth_integration(session, row, Principal.worker("test")) == 0
        )
        await session.commit()
    assert calls == []


@pytest.mark.asyncio
async def test_queued_import_rechecks_policy_after_source_load_before_zip_parse(
    client, monkeypatch
):
    from app.models.export_job import ExportJob
    from app.models.family import Membership, Role
    from app.services import export_jobs

    case = await make_policy_case(client)
    case.prepared_feature = "archive_import"
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == case.denied_family_id, Membership.user_id == case.user_id
            )
        )
        membership.role = Role.admin
        job = await export_jobs.create_export_job(
            session,
            family_id=case.denied_family_id,
            requested_by=case.user_id,
            kind="import",
            source=b"not-to-be-parsed",
        )
        job_id = job.id
        await session.commit()
    original = export_jobs.load_artifact
    parsed = []

    async def load(job):
        source = await original(job)
        await case.set_denial("flag_off")
        return source

    async def prepare(*args):
        parsed.append(True)
        raise AssertionError("denied ZIP parse")

    monkeypatch.setattr(export_jobs, "load_artifact", load)
    monkeypatch.setattr(export_jobs, "prepare_portable_import", prepare)
    async with db.SessionLocal() as session:
        await export_jobs.run_export_job(session, job_id)
    assert parsed == []
    async with db.SessionLocal() as session:
        job = await session.get(ExportJob, job_id)
        assert (job.status, job.error) == ("failed", "policy_denied")


@pytest.mark.asyncio
async def test_connector_connect_role_denial_does_not_end_session(client):
    case = await make_policy_case(client)
    response = await client.get(
        f"/families/{case.denied_family_id}/integrations/oauth/polar/authorize",
        headers=_auth(case.token),
        params={"member_id": str(case.denied_member_id)},
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "feature not available"
    assert (await client.get("/me", headers=_auth(case.token))).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["flag_off", PLAN_OFF, "missing_off_row", "misconfigured"])
async def test_connector_policy_denial_keeps_disconnect_available(client, monkeypatch, reason):
    case, iid = await prepare_connector(client)
    if reason == "misconfigured":
        monkeypatch.setattr(get_settings(), "polar_client_id", None)
    else:
        await case.set_denial(reason)
    with no_policy_effects(monkeypatch) as effects:
        response = await client.delete(
            f"/families/{case.denied_family_id}/integrations/{iid}", headers=_auth(case.token)
        )
    assert response.status_code == 204, response.text
    effects.assert_zero()
    async with db.SessionLocal() as session:
        assert await session.get(Integration, iid) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["polar", "libreview"])
async def test_connector_rechecks_before_each_vendor_request(client, monkeypatch, provider):
    import httpx

    from app.services import libreview

    case, iid = await prepare_connector(client)
    if provider == "libreview":
        monkeypatch.setattr(get_settings(), "libreview_enabled", True)
        case.prepared_feature = "integration_libreview"
        iid = await _make_integration(
            str(case.denied_family_id),
            str(case.denied_member_id),
            {"email": "synthetic@example.com", "password": "synthetic"},
            provider=provider,
            connected_by_user_id=case.user_id,
        )
    requests = []

    async def transport(request):
        requests.append(request.url.path)
        await case.set_denial("flag_off")
        if request.url.path.endswith("login"):
            return httpx.Response(
                200, json={"data": {"authTicket": {"token": "synthetic"}, "user": {"id": "id"}}}
            )
        return httpx.Response(200, json={"data": [{"patientId": "synthetic"}]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(transport), **kwargs),
    )

    async def fresh(client, provider, bundle):
        return bundle

    async def fetch(client, *args, **kwargs):
        await client.get("https://synthetic.invalid/page-one")
        await client.get("https://synthetic.invalid/page-two")
        return oauth_health.FetchResult([], [])

    monkeypatch.setattr(oauth_health, "ensure_fresh", fresh)
    monkeypatch.setattr(oauth_health, "fetch_readings", fetch)
    sync = (
        libreview.sync_integration
        if provider == "libreview"
        else oauth_health.sync_oauth_integration
    )
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert await sync(session, row, Principal.worker("test")) == 0
        await session.commit()
    assert requests == (["/llu/auth/login"] if provider == "libreview" else ["/page-one"])
    async with db.SessionLocal() as session:
        row = await session.get(Integration, iid)
        assert (row.status, row.last_error) == ("disabled", "policy_denied")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["departed_actor", "viewer"])
async def test_archive_import_rechecks_role_after_prepare_without_ending_session(
    client, monkeypatch, change
):
    import io
    import json
    import zipfile

    from app.api import data
    from app.models.family import Membership, Role

    case = await make_policy_case(client)
    monkeypatch.setattr(get_settings(), "archive_import_enabled", True)
    async with db.SessionLocal() as session:
        membership = await session.scalar(
            select(Membership).where(
                Membership.family_id == case.denied_family_id, Membership.user_id == case.user_id
            )
        )
        membership.role = Role.admin
        await session.commit()
    original = data.prepare_portable_import

    async def prepare(*args, **kwargs):
        prepared = await original(*args, **kwargs)
        await case.set_denial(change)
        return prepared

    monkeypatch.setattr(data, "prepare_portable_import", prepare)
    source = io.BytesIO()
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {"format": "dossiermd.archive.v1", "family": {"id": str(case.denied_family_id)}}
            ),
        )
    with no_policy_effects(monkeypatch) as effects:
        response = await client.post(
            f"/families/{case.denied_family_id}/archive/import",
            headers=_auth(case.token),
            files={"file": ("archive.zip", source.getvalue(), "application/zip")},
        )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "feature not available"
    effects.assert_zero()
    assert (await client.get("/me", headers=_auth(case.token))).status_code == 200


@pytest.mark.asyncio
async def test_oauth_complete_rechecks_admin_after_pre_exchange_commit(client, monkeypatch):
    from app.api import integrations

    case, _ = await prepare_connector(client)
    original = integrations.integration_enabled_for
    checks = 0
    calls = []

    async def policy(*args, **kwargs):
        nonlocal checks
        checks += 1
        if checks == 2:
            await case.set_denial("viewer")
        return await original(*args, **kwargs)

    async def exchange(*args, **kwargs):
        calls.append("exchange")
        return {"access_token": "synthetic"}

    monkeypatch.setattr(integrations, "integration_enabled_for", policy)
    monkeypatch.setattr(oauth_health, "exchange_code", exchange)
    state = oauth_health.sign_state("polar", case.denied_family_id, case.denied_member_id)
    response = await client.post(
        f"/families/{case.denied_family_id}/integrations/oauth/polar/complete",
        headers=_auth(case.token),
        json={"code": "synthetic", "state": state, "member_id": str(case.denied_member_id)},
    )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "feature not available"
    assert calls == []


@pytest.mark.asyncio
async def test_libreview_connect_rechecks_policy_after_family_lock(
    client, monkeypatch, vendor_requests
):
    from app.services import profile_sync

    case, _ = await prepare_connector(client)
    case.prepared_feature = "integration_libreview"
    monkeypatch.setattr(get_settings(), "libreview_enabled", True)
    original = profile_sync.lock_profile_families
    denied = False

    async def lock(*args, **kwargs):
        nonlocal denied
        result = await original(*args, **kwargs)
        if not denied:
            denied = True
            await case.set_denial("flag_off")
        return result

    monkeypatch.setattr(profile_sync, "lock_profile_families", lock)
    with no_policy_effects(monkeypatch) as effects:
        response = await client.post(
            f"/families/{case.denied_family_id}/integrations/libreview",
            headers=_auth(case.token),
            json={
                "member_id": str(case.denied_member_id),
                "email": "synthetic@example.com",
                "password": "synthetic",
            },
        )
    assert response.status_code == 404, response.text
    assert response.json()["detail"] == "feature not available"
    effects.assert_zero()
    assert vendor_requests == []
