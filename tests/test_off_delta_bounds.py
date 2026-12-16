"""The Open Food Facts delta sync bounds what the upstream host can make the worker hold."""

from __future__ import annotations

import gzip

import httpx
import pytest

from app.services import import_fetch
from app.worker import main as worker


def test_delta_lines_parse_and_junk_is_skipped() -> None:
    data = gzip.compress(b'{"code": "1"}\n\nnot json\n{"code": "2"}')
    assert [r["code"] for r in worker._gz_jsonl(data)] == ["1", "2"]


def test_one_huge_line_aborts_instead_of_filling_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(import_fetch, "MAX_LINE_BYTES", 1024)
    data = gzip.compress(b"a" * (64 * 1024))
    with pytest.raises(ValueError):
        list(worker._gz_jsonl(data))


def test_inflated_total_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "_OFF_DELTA_MAX_INFLATED", 1000)
    data = gzip.compress(b"{}\n" * 2000)
    with pytest.raises(ValueError):
        list(worker._gz_jsonl(data))


async def test_download_is_capped_and_errors_are_refused() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/missing":
            return httpx.Response(404)
        return httpx.Response(200, content=b"x" * 5000)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert len(await worker._bounded_body(client, "https://off.test/ok", 10_000)) == 5000
        with pytest.raises(ValueError):
            await worker._bounded_body(client, "https://off.test/ok", 1000)
        with pytest.raises(httpx.HTTPStatusError):
            await worker._bounded_body(client, "https://off.test/missing", 1000)
