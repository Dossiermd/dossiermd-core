"""Download-effective names and loop-safe canary coordination."""

from __future__ import annotations

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

import app.db as _db
from app.config import get_settings
from app.models.document import Document, DocumentCollection
from app.models.inbound_mail import InboundStatus
from app.services import malware
from app.services.documents import safe_header_filename
from app.services.inbound_mail import type_policy
from app.services.inbound_mail.constants import SCAN_MAX_FILE_BYTES
from app.services.inbound_mail.split_sandbox import split_isolated
from tests.inbound_mail_helpers import auth, only_item, payload_of
from tests.inbound_mail_helpers import fake_clamd as fake_clamd
from tests.test_inbound_browser_names import _filename_mail
from tests.test_inbound_hardening import _mail, _zip
from tests.test_inbox_filing import _file, _ready

SCRIPT_NAME = '=?ut"f-8?q?launch.js?='
MESSAGE_NAME = '=?ut"f-8?q?forward.eml?='


@pytest.mark.parametrize(
    "raw,expected",
    [
        ('a"b.pdf', "ab.pdf"),
        ("a\\b.pdf", "ab.pdf"),
        ("a\x00\x1f\r\n\tb.pdf", "ab.pdf"),
        ("a\x7fb.pdf", "ab.pdf"),
        ('"\\\x00\x1f\x7f', "file"),
        ("", "file"),
        (None, "file"),
        ("résultats.pdf", "résultats.pdf"),
    ],
    ids=["quote", "backslash", "controls", "del", "empty-result", "empty", "none", "unicode"],
)
def test_download_copy_matches_the_serving_edge(raw, expected):
    download = getattr(type_policy, "_download_filename", None)
    assert download is not None
    assert download(raw) == expected
    assert safe_header_filename(raw) == expected


@pytest.mark.parametrize("layers", [0, 1, 2, 3])
def test_download_created_encoded_words_are_refused_after_rechecks(layers):
    name = SCRIPT_NAME
    for _ in range(layers):
        name = "=?utf-8?q?" + name.replace("=", "=3D").replace("?", "=3F") + "?="
    for _ in range(layers + 2):
        assert (
            type_policy.attachment_drop_reason(name, "application/pdf", b"synthetic")
            == "blocked_type"
        )
        assert type_policy.resolve_zip(_zip(name)).drop_reason == "blocked_type"
        name = type_policy.safe_filename(name, "2", "application/pdf")


def test_download_created_message_name_enters_the_container_walk():
    assert type_policy.is_message_container(MESSAGE_NAME, "application/pdf")
    nested = _mail("launch.js", b"synthetic")
    assert type_policy.blocked_container(nested)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("include_data", [False, True])
@pytest.mark.parametrize("container", [False, True], ids=["script", "message"])
async def test_download_names_are_refused_in_both_split_modes(
    monkeypatch, sandbox, include_data, container
):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    name = MESSAGE_NAME if container else SCRIPT_NAME
    data = _mail("launch.js", b"synthetic") if container else b"synthetic"
    [part] = (await split_isolated(_filename_mail(name, data), include_data=include_data)).parts
    expected = "blocked_container" if container else "blocked_type"
    assert (part.kind, part.drop_reason, part.data) == ("dropped", expected, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
async def test_clean_download_named_container_stays_kept(monkeypatch, sandbox):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    nested = _mail("report.pdf", b"synthetic")
    [part] = (await split_isolated(_filename_mail(MESSAGE_NAME, nested), include_data=True)).parts
    assert (part.kind, part.drop_reason, part.data) == ("attachment", None, nested)


@pytest.mark.asyncio
@pytest.mark.parametrize("sandbox", [True])
@pytest.mark.parametrize("container", [False, True], ids=["script", "message"])
@pytest.mark.parametrize("action", ["preview", "file"])
async def test_private_preview_and_filing_refuse_download_names(
    client, monkeypatch, sandbox, container, action
):
    monkeypatch.setattr(get_settings(), "parser_sandbox", sandbox)
    name = MESSAGE_NAME if container else SCRIPT_NAME
    data = _mail("launch.js", b"synthetic") if container else b"synthetic"
    raw = _filename_mail(name, data).replace(b"Subject: Synthetic attachment", b"Subject: #private")
    ctx, row = await _ready(client, monkeypatch, "download-policy@example.com", raw)
    assert row.is_private
    before = await payload_of(row.id)
    if action == "preview":
        response = await client.get(
            f"/families/{ctx.unit_id}/inbox/{row.id}/parts/2", headers=auth(ctx.token)
        )
        assert response.status_code == 404
    else:
        response = await _file(client, ctx, row, parts=[{"part_id": "2", "include": True}])
        assert response.status_code == 422
    assert (await only_item(ctx.user_id)).status == InboundStatus.ready
    assert await payload_of(row.id) == before
    async with _db.SessionLocal() as session:
        assert await session.scalar(select(Document.id)) is None
        assert await session.scalar(select(DocumentCollection.id)) is None


def test_canary_contention_after_expiry_uses_each_running_loop(monkeypatch, fake_clamd):
    now = [0.0]
    monkeypatch.setattr(malware, "monotonic", lambda: now[0])
    cache = malware._limits_cache

    async def delayed_canary(data):
        await asyncio.sleep(0.02)  # make the second verification contend on the lock
        return "stream: Heuristics.Limits.Exceeded.MaxFileSize FOUND\x00"

    fake_clamd.canary_response = delayed_canary
    scanner = malware.get_email_in_scanner()

    async def contend():
        results = await asyncio.gather(
            scanner._verify_limits(), scanner._verify_limits(), return_exceptions=True
        )
        assert results == [None, None]

    asyncio.run(contend())
    now[0] = 3600
    asyncio.run(contend())  # a new loop; deliberately do not clear the verdict cache
    assert malware._limits_cache is cache
    assert len(fake_clamd.requests) == 2
    assert cache[("synthetic-clamd", 3310, False)].verified is True
    assert cache[("synthetic-clamd", 3310, False)].next_probe == 7200
    now[0] = 3601
    asyncio.run(contend())
    assert len(fake_clamd.requests) == 2  # the third loop shares the process verdict


def test_concurrent_cold_canaries_are_compressed_once(monkeypatch):
    # Clear an older decorator only before this cold-start regression, not production.
    if hasattr(malware._limits_canary, "cache_clear"):
        malware._limits_canary.cache_clear()
    monkeypatch.setattr(malware, "_canary", None, raising=False)
    original = malware.gzip.compress
    entered, release = threading.Event(), threading.Event()
    start = threading.Barrier(2)
    calls = []

    def compress(data, *, mtime):
        calls.append(len(data))
        entered.set()
        assert release.wait(3)
        return original(data, mtime=mtime)

    def build():
        start.wait(3)
        return malware._limits_canary()

    monkeypatch.setattr(malware.gzip, "compress", compress)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(build) for _ in range(2)]
        try:
            assert entered.wait(3)
            time.sleep(0.05)  # both callers are cold while the first compression is held
        finally:
            release.set()
        results = [future.result(timeout=3) for future in futures]
    assert calls == [SCAN_MAX_FILE_BYTES + 1024 * 1024]
    assert results[0] is results[1]
