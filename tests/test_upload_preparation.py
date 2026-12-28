"""Aggregate HTTP admission and release/recheck authority regressions."""

from __future__ import annotations

import datetime

import pytest
from starlette.requests import Request

from tests.upload_harness import (
    FIXED_NOW,
    archive_part,
    bad_crc_zip,
    encrypted_zip,
    unsupported_zip,
    zip_bytes,
)
from tests.upload_harness import pg_upload_harness as pg_upload_harness
from tests.upload_harness import sqlite_queued_upload_harness as sqlite_queued_upload_harness
from tests.upload_harness import upload_harness as upload_harness

pytestmark = [pytest.mark.asyncio, pytest.mark.security_foundation]


def parser_error(response):
    body = response.json()
    return body.get("detail", body.get("error"))


@pytest.mark.parametrize("private", [False, True])
async def test_keyed_upload_refuses_account_closed_before_storage(
    upload_harness, monkeypatch, private, *, mail
):
    """Real close between preparation and storage; PG covers lock contention separately."""
    from app.api import documents as document_api
    from app.models.user import User
    from tests.inbound_mail_helpers import add_co_member
    from tests.upload_harness import PASSWORD

    harness = upload_harness
    await add_co_member(
        harness.client,
        harness.token,
        str(harness.family_id),
        "upload-survivor@example.com",
        "owner",
        mail=mail,
    )
    async with harness.sessions() as session:
        version = (await session.get(User, harness.user_id)).token_version
    original = document_api.lock_source_egress_families
    after_cut = None

    async def close_before_storage(session, *args, **kwargs):
        nonlocal after_cut
        assert not session.in_transaction()
        closed = await harness.client.post(
            "/auth/close-account",
            json={"confirm": True, "password": PASSWORD},
            headers=harness.headers(),
        )
        assert closed.status_code == 202, closed.text
        assert closed.json()["families_erased"] == 0
        after_cut = await harness.stored_snapshot()
        return await original(session, *args, **kwargs)

    monkeypatch.setattr(document_api, "lock_source_egress_families", close_before_storage)
    response = await harness.client.post(
        f"/families/{harness.family_id}/documents",
        headers={**harness.headers(), "Idempotency-Key": "closed-upload"},
        data={
            "member_id": str(harness.member_id),
            "exclude_from_processing": str(private).lower(),
        },
        files={"file": ("synthetic.txt", b"Haemoglobin 135 g/L", "text/plain")},
    )
    assert response.status_code == 401, response.text
    assert response.json() == {
        "detail": {"code": "revoked", "message": "session expired, please sign in again"}
    }
    assert after_cut is not None
    assert await harness.stored_snapshot() == after_cut
    assert harness.effect_counts() == {"store": 0, "scan": 0, "parse": 0}
    async with harness.sessions() as session:
        user = await session.get(User, harness.user_id)
        assert not user.is_active and user.token_version == version + 1


@pytest.mark.parametrize("parts", ["two_zips", "zip_and_loose", "two_loose"])
@pytest.mark.parametrize("backend", ["db", "fs"])
async def test_collection_uses_one_expanded_budget_and_stores_nothing(
    upload_harness, monkeypatch, tmp_path, parts, backend
):
    harness = upload_harness
    monkeypatch.setattr(harness.settings, "max_unpacked_mb", 1)
    monkeypatch.setattr(harness.settings, "blob_backend", backend)
    monkeypatch.setattr(harness.settings, "blob_fs_root", str(tmp_path))
    payload = b"x" * (600 * 1024)
    first = archive_part(zip_bytes({"one.txt": payload}))
    second = archive_part(zip_bytes({"two.txt": payload}))
    if parts == "zip_and_loose":
        second = ("two.txt", payload, "text/plain")
    elif parts == "two_loose":
        first = ("one.txt", payload, "text/plain")
        second = ("two.txt", payload, "text/plain")
    before = await harness.stored_snapshot()
    response = await harness.collection([first, second])
    assert response.status_code == 413, response.text
    assert parser_error(response)["code"] == "input_limit_exceeded"
    assert await harness.stored_snapshot() == before
    assert harness.effect_counts() == {"store": 0, "scan": 0, "parse": 0}


async def test_collection_combined_count_is_bounded_before_storage(upload_harness):
    harness = upload_harness
    first = archive_part(zip_bytes({f"first-{i}.txt": b"a" for i in range(100)}))
    second = archive_part(zip_bytes({f"second-{i}.txt": b"b" for i in range(101)}))
    before = await harness.stored_snapshot()
    response = await harness.collection([first, second])
    assert response.status_code == 413, response.text
    assert parser_error(response)["code"] == "input_limit_exceeded"
    assert await harness.stored_snapshot() == before
    assert harness.effect_counts() == {"store": 0, "scan": 0, "parse": 0}


@pytest.mark.parametrize("parts", ["two_zips", "zip_and_loose", "two_loose"])
async def test_collection_exact_aggregate_limit_is_accepted(upload_harness, monkeypatch, parts):
    harness = upload_harness
    monkeypatch.setattr(harness.settings, "max_unpacked_mb", 1)
    payload = b"x" * (512 * 1024)
    first = archive_part(zip_bytes({"one.txt": payload}))
    second = archive_part(zip_bytes({"two.txt": payload}))
    if parts == "zip_and_loose":
        second = ("two.txt", payload, "text/plain")
    elif parts == "two_loose":
        first = ("one.txt", payload, "text/plain")
        second = ("two.txt", payload, "text/plain")
    response = await harness.collection([first, second])
    assert response.status_code == 201, response.text
    assert len(response.json()["documents"]) == 2
    assert harness.effect_counts() == {"store": 1, "scan": 0, "parse": 2}


@pytest.mark.parametrize("entry", ["session", "pat"])
@pytest.mark.parametrize("failure", ["codec", "crc", "size", "password"])
async def test_preparation_refusals_are_identical_and_store_nothing(upload_harness, entry, failure):
    harness = upload_harness
    part = archive_part(
        {
            "codec": unsupported_zip,
            "crc": bad_crc_zip,
            "size": lambda: zip_bytes({"large.txt": b"x" * (25 * 1024**2 + 1)}),
            "password": encrypted_zip,
        }[failure]()
    )
    before = await harness.stored_snapshot()
    response = await harness.upload(
        part, entry=entry, password="wrong" if failure == "password" else None
    )
    code = {
        "codec": "invalid_archive",
        "crc": "invalid_archive",
        "size": "input_limit_exceeded",
        "password": "zip_password_invalid",
    }[failure]
    assert response.status_code == (413 if failure == "size" else 400), response.text
    assert parser_error(response)["code"] == code
    assert parser_error(response)["message"] == (
        "Incorrect password — please try again."
        if failure == "password"
        else "We could not read this file safely. Try a supported format or a smaller file."
    )
    assert await harness.stored_snapshot() == before
    assert harness.effect_counts() == {"store": 0, "scan": 0, "parse": 0}


@pytest.mark.parametrize("failure", ["crc", "password", "transport"])
async def test_late_preparation_failure_keeps_collection_atomic(
    upload_harness, monkeypatch, failure
):
    import httpx

    from app.services import parser_client

    harness = upload_harness
    transport = None
    if failure == "transport":
        original = parser_client.get_parser_client()

        class LateFailureTransport(httpx.AsyncBaseTransport):
            executed = False

            async def handle_async_request(self, request):
                response = await original.transport.handle_async_request(request)
                if request.method == "POST" and "/jobs/" in request.url.path:
                    await response.aread()
                    await response.aclose()
                    self.executed = True
                    raise httpx.ReadError("synthetic interrupted result transport")
                return response

        transport = LateFailureTransport()
        client = parser_client.ParserClient(original.url, original.token, transport=transport)
        monkeypatch.setattr(parser_client, "get_parser_client", lambda: client)
    second = archive_part(
        encrypted_zip()
        if failure == "password"
        else zip_bytes({"second.txt": b"second"})
        if failure == "transport"
        else bad_crc_zip()
    )
    before = await harness.stored_snapshot()
    response = await harness.collection([("first.txt", b"first", "text/plain"), second])
    assert response.status_code == {"crc": 400, "password": 422, "transport": 503}[failure], (
        response.text
    )
    if transport is not None:
        assert transport.executed, "transport must fail after actual preparation execution"
        assert response.headers["Retry-After"]
    assert await harness.stored_snapshot() == before
    assert harness.effect_counts() == {"store": 0, "scan": 0, "parse": 0}


def observe_pat_admission(monkeypatch):
    from app.services import api_key

    counts = {"rate": 0, "usage": 0, "last_used": 0}
    rate, usage, last_used = (
        api_key.enforce_rate_limit,
        api_key.record_usage,
        api_key.maybe_bump_last_used,
    )

    async def counted_rate(*args, **kwargs):
        counts["rate"] += 1
        return await rate(*args, **kwargs)

    async def counted_usage(*args, **kwargs):
        counts["usage"] += 1
        return await usage(*args, **kwargs)

    async def counted_last_used(*args, **kwargs):
        counts["last_used"] += 1
        return await last_used(*args, **kwargs)

    monkeypatch.setattr(api_key, "enforce_rate_limit", counted_rate)
    monkeypatch.setattr(api_key, "record_usage", counted_usage)
    monkeypatch.setattr(api_key, "maybe_bump_last_used", counted_last_used)
    return counts


async def test_pat_http_upload_admits_once_and_persists_last_used(upload_harness, monkeypatch):
    from app.models.api_key import PersonalAccessToken

    harness = upload_harness
    counts = observe_pat_admission(monkeypatch)
    response = await harness.upload(("synthetic.txt", b"synthetic", "text/plain"), entry="pat")
    assert response.status_code == 201, response.text
    assert counts == {"rate": 1, "usage": 1, "last_used": 1}
    async with harness.sessions() as observer:
        assert (await observer.get(PersonalAccessToken, harness.pat_id)).last_used_at is not None


async def test_refused_pat_upload_discards_staged_last_used(upload_harness):
    from app.models.api_key import PersonalAccessToken

    harness = upload_harness
    response = await harness.upload(archive_part(bad_crc_zip()), entry="pat")
    assert response.status_code == 400, response.text
    async with harness.sessions() as observer:
        assert (await observer.get(PersonalAccessToken, harness.pat_id)).last_used_at is None


@pytest.mark.parametrize("refused", [False, True], ids=["stored", "parser-refused"])
async def test_pat_last_used_sql_waits_for_final_authority_recheck(
    upload_harness, monkeypatch, refused
):
    from sqlalchemy import event

    from app.api import documents as documents_api

    harness = upload_harness
    statements = []
    release = documents_api.release_upload_authority
    recheck = documents_api.recheck_upload_authority

    async def released(*args, **kwargs):
        authority = await release(*args, **kwargs)
        statements.append("authority released")
        return authority

    async def rechecked(*args, **kwargs):
        current = await recheck(*args, **kwargs)
        statements.append("authority rechecked")
        return current

    def record_sql(conn, cursor, statement, parameters, context, executemany):
        statements.append(" ".join(statement.lower().split()))

    monkeypatch.setattr(documents_api, "release_upload_authority", released)
    monkeypatch.setattr(documents_api, "recheck_upload_authority", rechecked)
    engine = harness.sessions.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", record_sql)
    try:
        response = await harness.upload(
            archive_part(bad_crc_zip()) if refused else ("one.txt", b"one", "text/plain"),
            entry="pat",
        )
    finally:
        event.remove(engine, "before_cursor_execute", record_sql)
    assert response.status_code == (400 if refused else 201), response.text
    updates = [
        index
        for index, statement in enumerate(statements)
        if statement.startswith("update personal_access_tokens ")
    ]
    assert "authority released" in statements
    if refused:
        assert "authority rechecked" not in statements
        assert updates == [], statements
    else:
        assert len(updates) == 1, statements
        assert statements.index("authority released") < statements.index("authority rechecked")
        assert updates[0] > statements.index("authority rechecked"), statements


@pytest.mark.parametrize(
    "entry", ["session", "pat", "collection", "route", "health_legacy", "bad_format"]
)
async def test_upload_that_ends_early_keeps_its_key_use_entry(upload_harness, entry):
    """Checking the person opens the family key. The release drops everything else the
    request staged, but the log says that the key was used even when the file is refused."""
    from sqlalchemy import select

    from app.models.audit import AuditAction, AuditLog

    async def key_uses():
        async with upload_harness.sessions() as session:
            return (
                await session.execute(
                    select(AuditLog.id, AuditLog.reason, AuditLog.actor_id).where(
                        AuditLog.family_id == upload_harness.family_id,
                        AuditLog.action == AuditAction.key_unwrap,
                    )
                )
            ).all()

    before = await key_uses()
    if entry == "collection":
        refused = await upload_harness.collection([archive_part(bad_crc_zip())])
    elif entry == "bad_format":  # refused after the person check, before the release
        refused = await upload_harness.client.post(
            f"/families/{upload_harness.family_id}/measurements/import",
            headers=upload_harness.headers(),
            data={"member_id": str(upload_harness.member_id), "fmt": "unknown"},
            files={"file": ("readings.csv", b"x", "text/csv")},
        )
    elif entry in {"route", "health_legacy"}:
        refused = await upload_harness.upload(("empty.csv", b"", "text/csv"), entry=entry)
    else:
        refused = await upload_harness.upload(archive_part(bad_crc_zip()), entry=entry)
    assert refused.status_code in {400, 422}, refused.text
    kept = [row for row in await key_uses() if row not in before]
    # An API token's use is named after its owner, as a session's is.
    assert [(row.reason, row.actor_id) for row in kept] == [
        ("1 key unwrap", str(upload_harness.user_id))
    ]


async def test_upload_without_keys_is_asked_for_them_before_its_file_is_read(
    upload_harness, monkeypatch
):
    from app.api import documents as documents_api

    async def file_read(*args, **kwargs):
        pytest.fail("the file was read before the keys were checked")

    monkeypatch.setattr(documents_api, "_read_capped", file_read)
    headers = upload_harness.headers()
    monkeypatch.setattr(upload_harness, "headers", lambda *_: {**headers, "X-Vault-Grant": ""})
    response = await upload_harness.upload(("one.txt", b"one", "text/plain"))
    assert response.status_code == 428, response.text


async def authority_context(harness, entry):
    from app.deps import CurrentUser
    from app.models.device import UserDevice
    from app.models.user import User
    from app.security.principal import Principal

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/documents",
            "headers": [(b"authorization", harness.headers(entry)["Authorization"].encode())],
        }
    )
    if entry == "pat":
        request.state.api_key_id = harness.pat_id
    session = harness.sessions()
    user = await session.get(User, harness.user_id)
    device = await session.get(UserDevice, harness.device_id) if entry != "pat" else None
    # As get_current_user builds it: the device, its epoch and the session.
    current = CurrentUser(
        user,
        Principal.user(str(harness.user_id)),
        device.id if device is not None else None,
        device_epoch=device.auth_epoch if device is not None else None,
        session_id=harness.session_id if device is not None else None,
    )
    return session, request, current


@pytest.mark.parametrize("entry", ["session", "pat"])
async def test_release_authority_snapshots_scalars_and_rolls_back_dependency_work(
    upload_harness, entry
):
    from app.models.api_key import PersonalAccessToken
    from app.services.upload_authority import release_upload_authority

    harness = upload_harness
    session, request, current = await authority_context(harness, entry)
    try:
        if entry == "pat":
            row = await session.get(PersonalAccessToken, harness.pat_id)
            row.last_used_at = FIXED_NOW
        snapshot = await release_upload_authority(
            session, request, current, family_id=harness.family_id, member_id=harness.member_id
        )
        assert not session.in_transaction()
        assert snapshot.user_id == harness.user_id
        assert snapshot.family_id == harness.family_id
        assert snapshot.member_id == harness.member_id
        assert snapshot.token_version == current.token_version
        assert snapshot.token_id == (harness.pat_id if entry == "pat" else None)
        if entry == "pat":
            assert snapshot.pat_last_used_at == FIXED_NOW
            async with harness.sessions() as observer:
                assert (
                    await observer.get(PersonalAccessToken, harness.pat_id)
                ).last_used_at is None
    finally:
        await session.close()


AUTHORITY_CASES = [
    (
        "session",
        "token_version",
        401,
        {"code": "revoked", "message": "session expired, please sign in again"},
    ),
    (
        "session",
        "device_revoked",
        401,
        {"code": "device_revoked", "message": "session expired, please sign in again"},
    ),
    (
        # Signed out and signed in again on the same install since the release.
        "session",
        "device_signed_out_and_in",
        401,
        {"code": "revoked", "message": "session expired, please sign in again"},
    ),
    (
        "session",
        "user_inactive",
        401,
        {"code": "revoked", "message": "session expired, please sign in again"},
    ),
    ("session", "user_demo", 403, "the demo account is read-only"),
    ("session", "role_downgraded", 403, "read-only access — needs member role or higher"),
    ("session", "membership_removed", 403, "not a member of this family"),
    ("collection", "member_removed", 404, "family member not found"),
    ("collection", "member_deleted", 404, "family member not found"),
    ("collection", "member_family_changed", 404, "family member not found"),
    ("pat", "pat_revoked", 401, "invalid, expired, or revoked API token"),
    ("pat", "pat_expired", 401, "invalid, expired, or revoked API token"),
    ("pat", "pat_family_changed", 401, "invalid, expired, or revoked API token"),
    ("pat", "pat_owner_changed", 401, "invalid, expired, or revoked API token"),
    ("pat", "user_inactive", 401, "invalid, expired, or revoked API token"),
    ("pat", "user_demo", 401, "invalid, expired, or revoked API token"),
    ("pat", "scope_removed", 403, "this token lacks the 'documents:write' scope"),
    ("pat", "read_only", 403, "this token lacks the 'documents:write' scope"),
    ("pat", "role_downgraded", 403, "this token lacks the 'documents:write' scope"),
    ("pat", "membership_removed", 403, "token owner is no longer in this family"),
    ("pat", "member_removed", 404, "family member not found"),
    ("pat", "member_family_changed", 404, "family member not found"),
]


@pytest.mark.parametrize(("entry", "change", "status", "detail"), AUTHORITY_CASES)
async def test_authority_recheck_refuses_changed_credentials_or_target(
    upload_harness, entry, change, status, detail
):
    from fastapi import HTTPException

    from app.services.upload_authority import recheck_upload_authority, release_upload_authority

    harness = upload_harness
    session, request, current = await authority_context(harness, entry)
    try:
        snapshot = await release_upload_authority(
            session, request, current, family_id=harness.family_id, member_id=harness.member_id
        )
        await harness.revoke_authority(entry, change)
        with pytest.raises(HTTPException) as refused:
            await recheck_upload_authority(session, request, snapshot)
        assert refused.value.status_code == status
        assert refused.value.detail == detail
    finally:
        await session.close()


@pytest.mark.parametrize("later", [False, True])
async def test_pat_recheck_preserves_later_last_used_without_repeating_admission(
    upload_harness, monkeypatch, later
):
    from app.models.api_key import PersonalAccessToken
    from app.services import api_key
    from app.services.upload_authority import recheck_upload_authority, release_upload_authority

    harness = upload_harness
    session, request, current = await authority_context(harness, "pat")
    captured = datetime.datetime.now(datetime.UTC)
    loaded = captured + datetime.timedelta(seconds=30 if later else -30)
    try:
        row = await session.get(PersonalAccessToken, harness.pat_id)
        row.last_used_at = captured
        snapshot = await release_upload_authority(
            session, request, current, family_id=harness.family_id, member_id=harness.member_id
        )
        async with harness.sessions() as observer:
            row = await observer.get(PersonalAccessToken, harness.pat_id)
            row.last_used_at = loaded
            await observer.commit()

        async def admission_repeated(*args, **kwargs):
            pytest.fail("fresh upload authority must not repeat rate/last-used admission")

        monkeypatch.setattr(api_key, "enforce_rate_limit", admission_repeated)
        monkeypatch.setattr(api_key, "maybe_bump_last_used", admission_repeated)
        fresh = await recheck_upload_authority(session, request, snapshot)
        assert fresh is not current
        assert fresh.user.id == harness.user_id
        await session.commit()
        async with harness.sessions() as observer:
            value = (await observer.get(PersonalAccessToken, harness.pat_id)).last_used_at
            assert value.replace(tzinfo=datetime.UTC) == max(captured, loaded)
    finally:
        await session.close()


@pytest.mark.parametrize(
    ("entry", "change"),
    [("session", "device_revoked"), ("pat", "pat_revoked"), ("pat", "scope_removed")],
)
async def test_authority_recheck_refreshes_primed_identity_map(upload_harness, entry, change):
    from fastapi import HTTPException

    from app.models.api_key import PersonalAccessToken
    from app.models.device import UserDevice
    from app.services.upload_authority import recheck_upload_authority, release_upload_authority

    harness = upload_harness
    session, request, current = await authority_context(harness, entry)
    try:
        snapshot = await release_upload_authority(
            session, request, current, family_id=harness.family_id, member_id=harness.member_id
        )
        model, identity = (
            (PersonalAccessToken, harness.pat_id)
            if entry == "pat"
            else (UserDevice, harness.device_id)
        )
        primed = await session.get(model, identity)
        await session.commit()
        await harness.revoke_authority(entry, change)
        assert primed in session
        with pytest.raises(HTTPException) as refused:
            await recheck_upload_authority(session, request, snapshot)
        assert refused.value.status_code == (403 if change == "scope_removed" else 401)
    finally:
        await session.close()


@pytest.mark.parametrize("entry", ["session", "collection", "pat"])
async def test_queued_upload_attributes_released_request_session(
    sqlite_queued_upload_harness, entry
):
    # Exercise the same dependency/pool hooks as PG; this is not lock/race proof.
    pending = await sqlite_queued_upload_harness.queue_upload(entry)
    assert pending.session_in_transaction is False
    assert pending.connection_balance == 0
    assert pending.read_calls == 0


@pytest.mark.pg_race
@pytest.mark.parametrize("entry", ["session", "collection", "pat"])
async def test_queued_upload_releases_dependency_connection(pg_upload_harness, monkeypatch, entry):
    from app.models.api_key import PersonalAccessToken

    harness = pg_upload_harness
    counts = observe_pat_admission(monkeypatch)
    pending = await harness.queue_upload(entry)
    assert pending.session_in_transaction is False
    assert pending.connection_balance == 0
    assert pending.read_calls == 0
    assert (await harness.unrelated_request()).status_code == 200
    assert pending.connection_balance == 0
    assert (await pending.finish()).status_code == 201
    if entry == "pat":
        assert counts == {"rate": 1, "usage": 1, "last_used": 1}
        async with harness.sessions() as observer:
            assert (
                await observer.get(PersonalAccessToken, harness.pat_id)
            ).last_used_at is not None


@pytest.mark.pg_race
@pytest.mark.parametrize(("entry", "change", "status", "detail"), AUTHORITY_CASES)
async def test_upload_rechecks_authority_after_queue(
    pg_upload_harness, monkeypatch, entry, change, status, detail
):
    harness = pg_upload_harness
    counts = observe_pat_admission(monkeypatch)
    before = await harness.stored_snapshot()
    pending = await harness.queue_upload(entry)
    await harness.revoke_authority(entry, change)
    response = await pending.finish()
    assert response.status_code == status, response.text
    body = response.json()
    if entry == "pat":
        assert (
            body["error"]["code"]
            == {401: "unauthorized", 403: "forbidden", 404: "not_found"}[status]
        )
        assert body["error"]["message"] == detail
        assert counts == {"rate": 1, "usage": 1, "last_used": 1}
    else:
        assert body["detail"] == detail
    assert await harness.stored_snapshot() == before
    assert harness.effect_counts() == {"store": 0, "scan": 0, "parse": 0}


@pytest.mark.pg_race
@pytest.mark.parametrize("entry", ["session", "collection", "pat"])
async def test_queued_preparation_allows_independent_family_writer(pg_upload_harness, entry):
    from app.security.locks import acquire_family_crypto_lock

    harness = pg_upload_harness
    pending = await harness.queue_upload(entry)
    async with harness.pg_race.participant("writer during queued preparation") as writer:
        await acquire_family_crypto_lock(writer.session, harness.family_id, blocking=True)
        await writer.session.commit()
    assert pending.connection_balance == 0
    assert pending.read_calls == 0
    assert (await pending.finish()).status_code == 201


@pytest.mark.pg_race
@pytest.mark.parametrize("entry", ["session", "collection", "pat"])
async def test_storage_waits_for_existing_family_writer_after_preparation(pg_upload_harness, entry):
    import asyncio

    from app.security.locks import acquire_family_crypto_lock

    harness = pg_upload_harness
    pending = await harness.queue_upload(entry)
    async with harness.pg_race.participant("writer before final storage") as writer:
        await acquire_family_crypto_lock(writer.session, harness.family_id, blocking=True)
        await pending.blocker.close()
        async with asyncio.timeout(5):
            await pending.storage_lock_requested.wait()
        assert pending.parser_jobs_at_storage == 0
        await harness.pg_race.assert_blocked(pending.storage_pid, writer.pid)
        assert harness.effect_counts() == {"store": 0, "scan": 0, "parse": 0}
        await writer.session.commit()
    assert (await pending.finish()).status_code == 201


@pytest.mark.pg_race
@pytest.mark.parametrize("entry", ["session", "collection", "pat"])
async def test_cancelled_queued_upload_releases_admission_and_stores_nothing(
    pg_upload_harness, entry
):
    harness = pg_upload_harness
    before = await harness.stored_snapshot()
    pending = await harness.queue_upload(entry)
    assert pending.read_calls == 0
    await pending.cancel()
    assert pending.connection_balance == 0
    assert harness.broker.state.scheduler.snapshot().pending == 0
    assert await harness.stored_snapshot() == before
    assert harness.effect_counts() == {"store": 0, "scan": 0, "parse": 0}
