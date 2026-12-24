"""ADR-0061: the closed admission budgets of the device-sealed outward operations.

Every sealed operation charges a closed per-login budget after the caller's authority check and
before any lookup, lock, assembly or body read; the three report assemblies also charge the
family's report-work budget. ``test_outward_route_admission`` is the reviewed rows' evidence: the
real script on real Redis through the real route on PostgreSQL (the strict lane). Its SQLite twin
runs the same cases against the in-memory store in every ordinary run.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import Request

from app.security import outward_seal as seal
from app.services import cost_admission as costs
from tests.outward_helpers import Device, device_member, sealed_report
from tests.recovery_service import hsm  # noqa: F401
from tests.report_review_cases import enforced_mode  # noqa: F401
from tests.test_outward_emergency import Owner, _pair
from tests.test_outward_links import SCOPE, _upload_doc
from tests.test_outward_schedules import _schedule
from tests.test_share_links import DOC
from tests.test_tno_outward_reports import _review_token

# The recovery service fixture and enforced_mode both patch the live settings.
pytestmark = [pytest.mark.usefixtures("hsm", "enforced_mode")]

HOUR = costs.OUTWARD_HOUR_SECONDS
# case → (key namespace, ceiling, window seconds)
BUDGETS = {
    "report-prepare": ("outward-link-prepare", costs.OUTWARD_LINK_PREPARE_LIMIT, HOUR),
    "doc-prepare": ("outward-link-prepare", costs.OUTWARD_LINK_PREPARE_LIMIT, HOUR),
    "collection-prepare": ("outward-link-prepare", costs.OUTWARD_LINK_PREPARE_LIMIT, HOUR),
    "report-activate": ("outward-link-activate", costs.OUTWARD_LINK_ACTIVATE_LIMIT, HOUR),
    "doc-activate": ("outward-link-activate", costs.OUTWARD_LINK_ACTIVATE_LIMIT, HOUR),
    "upload": ("outward-upload", costs.OUTWARD_UPLOAD_LIMIT, HOUR),
    "pending": ("outward-pending", costs.OUTWARD_READ_LIMIT, 60),
    "run-prepare": ("outward-schedule", costs.OUTWARD_SCHEDULE_LIMIT, HOUR),
    "run-activate": ("outward-schedule", costs.OUTWARD_SCHEDULE_LIMIT, HOUR),
    "snapshot-prepare": ("outward-snapshot", costs.OUTWARD_SNAPSHOT_LIMIT, HOUR),
    "snapshot-activate": ("outward-snapshot", costs.OUTWARD_SNAPSHOT_LIMIT, HOUR),
    "contact-key": ("breakglass-contact-key", costs.OUTWARD_READ_LIMIT, 60),
}
ASSEMBLIES = {"report-prepare", "run-prepare", "snapshot-prepare"}


def _outward(path: str) -> bool:
    from tests.conftest import _is_outward_admission

    class _Url:
        def __init__(self, path: str) -> None:
            self.path = path

    class _Req:
        url = _Url(path)

    return _is_outward_admission(_Req())


async def _count(store: Any, key: str) -> int | None:
    if hasattr(store, "hget"):
        raw = await store.hget(key, "count")
        return None if raw is None else int(raw)
    state = store.values.get(key)
    return None if state is None else state["count"]


async def _saturate(store: Any, key: str, count: int) -> None:
    if hasattr(store, "hset"):
        await store.hset(key, "count", count)
    else:
        store.values[key]["count"] = count


def _forbid(monkeypatch, target: Any, name: str) -> None:
    async def forbidden(*_args, **_kwargs):
        pytest.fail(f"{name} ran after admission refused")

    monkeypatch.setattr(target, name, forbidden)


async def _report_link(dev: Device, mid: str) -> dict:
    token = await _review_token(dev, mid, SCOPE)
    prepared = await dev.post(
        f"/families/{dev.fid}/members/{mid}/report-links/prepare",
        {**SCOPE, "password": False, "review_token": token},
    )
    assert prepared.status_code == 201, prepared.text
    return prepared.json()


async def _upload(dev: Device, prepared: dict, purpose: str = "report") -> None:
    body = DOC if purpose == "document" else json.dumps(prepared["report"]).encode()
    envelope, _k, _keys, _salt = sealed_report(
        prepared["blob_id"], body, password=False, purpose=purpose
    )
    put = await dev.put(f"/families/{dev.fid}/outward-blobs/{prepared['blob_id']}", envelope)
    assert put.status_code == 204, put.text


async def _doc_link(dev: Device, doc_id: str) -> dict:
    prepared = await dev.post(
        f"/families/{dev.fid}/documents/{doc_id}/share-links/prepare",
        {"expires_in_days": 7, "password": False},
    )
    assert prepared.status_code == 201, prepared.text
    return prepared.json()


async def _run_prepare(dev: Device, schedule_id: str):  # type: ignore[no-untyped-def]
    return await dev.post(f"/families/{dev.fid}/report-schedules/{schedule_id}/runs/prepare")


async def _run_case(client: Any, store: Any, monkeypatch, case: str) -> None:
    """One success that charges the case's budget, then a saturated budget that refuses the
    next request (429, the window's Retry-After) before the route's own work."""
    import app.api.breakglass as breakglass_api
    import app.api.documents as documents_api
    import app.api.outward as outward_api
    from app.services import outward, report_review

    owner: Owner | None = None
    if case.startswith("snapshot") or case == "contact-key":
        owner, _contact = await _pair(client)
        dev, mid = owner.dev, owner.mid
    else:
        dev, mid = await device_member(client, f"admit-{case}")
    namespace, ceiling, window = BUDGETS[case]
    key = f"rl:{namespace}:user:{dev.reg['user_id']}"
    work_key = f"rl:report-work:family:{dev.fid}"
    fid = dev.fid

    async def again() -> Any:
        raise AssertionError  # replaced per case

    if case == "report-prepare":
        await _report_link(dev, mid)
        token = await _review_token(dev, mid, SCOPE)

        async def again() -> Any:
            return await dev.post(
                f"/families/{fid}/members/{mid}/report-links/prepare",
                {**SCOPE, "password": False, "review_token": token},
            )

        forbidden = [(report_review, "require_review")]
    elif case == "doc-prepare":
        doc_id = await _upload_doc(dev, mid)
        await _doc_link(dev, doc_id)

        async def again() -> Any:
            return await dev.post(
                f"/families/{fid}/documents/{doc_id}/share-links/prepare",
                {"expires_in_days": 7, "password": False},
            )

        forbidden = [(documents_api, "_get_document")]
    elif case == "collection-prepare":
        path = f"/families/{fid}/collections"
        made = await dev.client.post(
            path,
            data={"member_id": mid, "name": "Study", "document_type": "lab_report"},
            files=[("files", ("a.pdf", DOC, "application/pdf"))],
            headers=dev.headers("POST", path),
        )
        assert made.status_code == 201, made.text
        cid = made.json()["id"]
        prepare = f"/families/{fid}/collections/{cid}/share-links/prepare"
        first = await dev.post(prepare, {"expires_in_days": 7, "password": False})
        assert first.status_code == 201, first.text

        async def again() -> Any:
            return await dev.post(prepare, {"expires_in_days": 7, "password": False})

        forbidden = [(documents_api, "_get_collection")]
    elif case in ("report-activate", "doc-activate"):
        if case == "report-activate":
            one, two = await _report_link(dev, mid), await _report_link(dev, mid)
            purpose, kind = "report", "report-links"
        else:
            doc_id = await _upload_doc(dev, mid)
            one, two = await _doc_link(dev, doc_id), await _doc_link(dev, doc_id)
            purpose, kind = "document", "share-links"
        for prepared in (one, two):
            await _upload(dev, prepared, purpose)
        done = await dev.post(f"/families/{fid}/{kind}/{one['link_id']}/activate", {})
        assert done.status_code == 200, done.text

        async def again() -> Any:
            return await dev.post(f"/families/{fid}/{kind}/{two['link_id']}/activate", {})

        forbidden = [(outward_api, "lock_source_egress_families"), (outward, "claim_blob")]
    elif case == "upload":
        one, two = await _report_link(dev, mid), await _report_link(dev, mid)
        await _upload(dev, one)
        envelope, _k, _keys, _salt = sealed_report(two["blob_id"], b"{}", password=False)

        async def again() -> Any:
            return await dev.put(f"/families/{fid}/outward-blobs/{two['blob_id']}", envelope)

        forbidden = [(outward, "refuse_released_epoch"), (outward, "lock_reserved_blob")]
    elif case == "pending":
        first = await dev.get(f"/families/{fid}/outward/pending")
        assert first.status_code == 200, first.text

        async def again() -> Any:
            return await dev.get(f"/families/{fid}/outward/pending")

        forbidden = [(outward, "pending_work")]
    elif case in ("run-prepare", "run-activate"):
        schedule, keys = await _schedule(dev, mid)
        sid = schedule["id"]
        prepared = await _run_prepare(dev, sid)
        assert prepared.status_code == 201, prepared.text
        p = prepared.json()
        if case == "run-prepare":

            async def again() -> Any:
                return await _run_prepare(dev, sid)

        else:
            envelope = seal.seal(
                purpose="schedule",
                blob_id=uuid.UUID(p["blob_id"]),
                plaintext=seal.frame(
                    seal.meta_json(
                        as_of=p["as_of"],
                        content_type="application/json",
                        filename=None,
                        subject_label=None,
                    ),
                    json.dumps(p["report"]).encode(),
                ),
                pw_root=keys.pw_root,
            )
            put = await dev.put(f"/families/{fid}/outward-blobs/{p['blob_id']}", envelope)
            assert put.status_code == 204, put.text
            activate = f"/families/{fid}/report-schedules/{sid}/runs/{p['run_id']}/activate"
            done = await dev.post(activate)
            assert done.status_code == 204, done.text

            async def again() -> Any:
                return await dev.post(activate)

        forbidden = [(outward_api, "lock_source_egress_families")]
    elif case in ("snapshot-prepare", "snapshot-activate"):
        assert owner is not None
        gid = await owner.grant()
        base = f"/families/{fid}/breakglass/grants/{gid}/snapshot"
        if case == "snapshot-prepare":
            first = await dev.post(f"{base}/prepare")
            assert first.status_code == 201, first.text

            async def again() -> Any:
                return await dev.post(f"{base}/prepare")

        else:
            blob_id = await owner.snapshot(gid)

            async def again() -> Any:
                return await dev.post(f"{base}/activate", {"blob_id": blob_id, "epoch": 1})

        forbidden = [(outward_api, "_snapshot_grant")]
    elif case == "contact-key":
        assert owner is not None
        path = f"/families/{fid}/break-glass-contacts/{owner.conn_id}/key"
        first = await dev.get(path)
        assert first.status_code == 200, first.text

        async def again() -> Any:
            return await dev.get(path)

        forbidden = [(breakglass_api, "_require_break_glass")]
    else:  # pragma: no cover - the parametrisation is closed
        raise AssertionError(case)

    charged = await _count(store, key)
    assert charged is not None and 1 <= charged < ceiling
    if case in ASSEMBLIES:
        assert await _count(store, work_key)
    if hasattr(store, "pttl"):
        assert 0 < await store.pttl(key) <= window * 1000
    await _saturate(store, key, ceiling)
    work = await _count(store, work_key)
    for target, name in forbidden:
        _forbid(monkeypatch, target, name)
    refused = await again()
    assert refused.status_code == 429, refused.text
    assert refused.headers["Retry-After"] == str(window)
    assert await _count(store, key) == ceiling
    # Refused before the family's report-work budget: nothing else was charged.
    assert await _count(store, work_key) == work


def _route(store: Any, previous: Any):  # type: ignore[no-untyped-def]
    def chosen(request: Request):  # type: ignore[no-untyped-def]
        if _outward(request.url.path):
            return store
        return previous(request) if previous is not None else None

    return chosen


@pytest.mark.pg
@pytest.mark.pg_race
@pytest.mark.foundation_redis
@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(BUDGETS))
async def test_outward_route_admission(pg_client, monkeypatch, case):
    """The reviewed rows' evidence: each sealed operation through the real router on PostgreSQL
    with the real admission script on real Redis, admitted once and then refused."""
    from redis.asyncio import Redis

    from app.deps import get_redis
    from app.main import app

    redis_url = os.environ.get("DM_TEST_REDIS_URL")
    if not redis_url:
        pytest.fail("Explicit scratch Redis DM_TEST_REDIS_URL is required")
    previous = app.dependency_overrides.get(get_redis)
    async with Redis.from_url(redis_url) as redis:
        app.dependency_overrides[get_redis] = _route(redis, previous)
        try:
            await _run_case(pg_client, redis, monkeypatch, case)
        finally:
            if previous is None:
                app.dependency_overrides.pop(get_redis, None)
            else:
                app.dependency_overrides[get_redis] = previous


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(BUDGETS))
async def test_outward_route_admission_in_memory(client, monkeypatch, case):
    """The same cases on SQLite against the in-memory admission store."""
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    store = MemoryRedis()
    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = _route(store, previous)
    await _run_case(client, store, monkeypatch, case)


@pytest.mark.asyncio
async def test_outward_admission_follows_authority(client):
    """A caller without authority in the path family is refused before any outward budget is
    charged: a stranger's prepare, activate, upload, pending read or contact-key read spends
    nothing of their own budget."""
    from app.deps import get_redis
    from app.main import app
    from tests.test_auth_step_up import MemoryRedis

    store = MemoryRedis()
    previous = app.dependency_overrides.get(get_redis)
    app.dependency_overrides[get_redis] = _route(store, previous)
    owner, _contact = await _pair(client)
    dev, mid = owner.dev, owner.mid
    gid = await owner.grant()
    prepared = await _report_link(dev, mid)
    stranger, _ = await device_member(client, "admit-stranger")
    fid = dev.fid
    attempts = [
        ("POST", f"/families/{fid}/members/{mid}/report-links/prepare", {**SCOPE}),
        ("POST", f"/families/{fid}/report-links/{prepared['link_id']}/activate", {}),
        ("POST", f"/families/{fid}/share-links/{prepared['link_id']}/activate", {}),
        ("GET", f"/families/{fid}/outward/pending", None),
        ("POST", f"/families/{fid}/report-schedules/{uuid.uuid4()}/runs/prepare", None),
        ("POST", f"/families/{fid}/breakglass/grants/{gid}/snapshot/prepare", None),
        ("POST", f"/families/{fid}/breakglass/grants/{gid}/snapshot/activate", None),
        ("GET", f"/families/{fid}/break-glass-contacts/{owner.conn_id}/key", None),
    ]
    for method, path, body in attempts:
        if method == "GET":
            response = await stranger.get(path)
        else:
            response = await stranger.post(path, body)
        assert 400 <= response.status_code < 500 and response.status_code != 429, (
            path,
            response.text,
        )
    put = await stranger.put(f"/families/{fid}/outward-blobs/{prepared['blob_id']}", b"x")
    assert 400 <= put.status_code < 500 and put.status_code != 429, put.text
    assert not [key for key in store.values if str(stranger.reg["user_id"]) in key]


@pytest.fixture
def sealed_evidence(request, monkeypatch):
    """test_parser_callsites' local recorder: the strict lane keeps its own session recorder."""
    if request.config.getoption("--require-security-foundation"):
        return None
    from tests.route_policy_evidence import AdmissionEvidence

    evidence = AdmissionEvidence()
    evidence.install(monkeypatch)
    return evidence


@pytest.mark.security_foundation
@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["sealed-report", "sealed-run", "sealed-snapshot"])
async def test_sealed_postcommit_parser_admission(
    client, monkeypatch, sealed_evidence, request, action
):
    """The three sealed report assemblies commit through the shared drain, which must admit a
    parse a producer staged in the same transaction (the parser.admission binding and its
    bounds). The parse intent is staged for a document of a server-custody family, after the
    prepare's final locks, inside its own transaction."""
    from app.models.document import Document, ParseStatus
    from app.services import outward
    from app.tasks import InlineDispatcher
    from scripts.route_policy import OperationKey
    from tests.test_documents import _ctx, _upload_bytes

    token, family, member = await _ctx(client, f"sealed-followup-{action}@example.com")
    uploaded = await _upload_bytes(
        client, token, family, member, "followup.txt", b"BP 128/82 mmHg", "text/plain"
    )
    assert uploaded.status_code == 201, uploaded.text
    document_id = uuid.UUID(uploaded.json()[0]["id"])
    owner, _contact = await _pair(client)
    dev, mid = owner.dev, owner.mid
    fid = dev.fid
    if action == "sealed-report":
        review = await _review_token(dev, mid, SCOPE)
        path = f"/families/{fid}/members/{mid}/report-links/prepare"
        body: dict | None = {**SCOPE, "password": False, "review_token": review}
    elif action == "sealed-run":
        schedule, _keys = await _schedule(dev, mid)
        path = f"/families/{fid}/report-schedules/{schedule['id']}/runs/prepare"
        body = None
    else:
        gid = await owner.grant()
        path = f"/families/{fid}/breakglass/grants/{gid}/snapshot/prepare"
        body = None
    reserve = outward.reserve_blob

    async def producing_reserve(session, **kwargs):  # type: ignore[no-untyped-def]
        blob = await reserve(session, **kwargs)
        document = await session.get(Document, document_id)
        document.parse_status = ParseStatus.pending
        document.text_ciphertext = None
        await InlineDispatcher().parse_document(session, document)
        return blob

    monkeypatch.setattr(outward, "reserve_blob", producing_reserve)
    if sealed_evidence is not None:
        sealed_evidence.observations[request.node.nodeid].clear()
    response = await dev.post(path, body)
    assert response.status_code == 201, response.text
    evidence = sealed_evidence
    if evidence is not None:
        seen = evidence.observations[request.node.nodeid]
        controls = {id for service, id, key in seen if service == "api" and key.method == "POST"}
        assert {"parser.admission", "body-limit", "decoded-limit"} <= controls
        assert not evidence.violations
        key = next(
            key for service, id, key in seen if service == "api" and id == "parser.admission"
        )
        review_rows = json.loads(
            (Path(__file__).parent / "snapshots/route-policy-review.json").read_text()
        )
        row = next(row for row in review_rows["operations"] if OperationKey(**row["key"]) == key)
        assert "parser" in row["cost"] and "parser.admission" in row["limiter_ids"]
