"""Bounded downloads for the catalogue importers (``app/services/import_fetch.py``)."""

from __future__ import annotations

import gzip
import io
import socket
import time
import zipfile

import httpcore
import httpx
import pytest

from app.services import import_fetch


def test_line_splitter_is_linear_and_keeps_lines_across_chunk_boundaries():
    """The URL reader used to slice the rest of its buffer off once per line — quadratic, so
    the full Open Food Facts export took over an hour of pure CPU. 200k lines in one chunk
    must split in well under a second, and a line cut by a chunk boundary must survive."""
    split = import_fetch.split_lines
    assert list(split([b"a\nbc", b"d\n", b"e"])) == [b"a", b"bcd", b"e"]
    assert list(split([b"", b"x\n\n"])) == [b"x", b""]

    big = b"0123456789abcdef0123456789abcdef\n" * 200_000
    started = time.perf_counter()
    assert sum(1 for _ in split([big])) == 200_000
    assert time.perf_counter() - started < 1.0


def test_line_splitter_refuses_an_unbounded_line(monkeypatch):
    monkeypatch.setattr(import_fetch, "MAX_LINE_BYTES", 8)
    with pytest.raises(ValueError, match="size limit"):
        list(import_fetch.split_lines([b"short\n", b"no newline for ages"]))


def test_a_gzip_bomb_is_inflated_in_bounded_steps(monkeypatch):
    """One small compressed chunk that inflates to 64 MiB never lands in memory at once."""
    monkeypatch.setattr(import_fetch, "CHUNK", 1 << 16)
    bomb = gzip.compress(b"\0" * (64 << 20))
    assert len(bomb) < 1 << 20
    total = 0
    for piece in import_fetch.gunzip([bomb]):
        assert len(piece) <= 1 << 16
        total += len(piece)
    assert total == 64 << 20


def test_a_gzip_bomb_without_newlines_aborts_on_the_line_limit(monkeypatch):
    monkeypatch.setattr(import_fetch, "MAX_LINE_BYTES", 1 << 20)
    bomb = gzip.compress(b"x" * (64 << 20))
    with pytest.raises(ValueError, match="size limit"):
        list(import_fetch.split_lines(import_fetch.gunzip([bomb])))


def test_an_oversized_zip_member_is_refused_before_it_fills_the_disk():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data.jsonl", b"\0" * (4 << 20))
    with zipfile.ZipFile(buf) as zf, zf.open("data.jsonl") as src:
        out = io.BytesIO()
        with pytest.raises(ValueError, match="size limit"):
            import_fetch.copy_bounded(import_fetch.file_chunks(src), out, 1 << 20)
    assert out.tell() <= 1 << 20


def test_the_gzip_stream_stops_at_the_inflated_total(monkeypatch):
    monkeypatch.setattr(import_fetch, "MAX_INFLATED_BYTES", 1 << 20)
    bomb = gzip.compress(b"\n" * (4 << 20))
    with pytest.raises(ValueError, match="size limit"):
        list(import_fetch.gunzip([bomb]))


def test_a_zip_member_read_through_bounded_stops_at_the_limit():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data.json", b"\0" * (4 << 20))
    with zipfile.ZipFile(buf) as zf, import_fetch.bounded(zf.open("data.json"), 1 << 20) as src:
        with pytest.raises(ValueError, match="size limit"):
            src.read()


def test_a_local_gz_dump_is_read_through_the_inflation_cap(monkeypatch, tmp_path):
    monkeypatch.setattr(import_fetch, "MAX_INFLATED_BYTES", 1 << 20)
    path = tmp_path / "dump.jsonl.gz"
    path.write_bytes(gzip.compress(b"{}\n" * (1 << 20)))
    with (
        import_fetch.open_bounded_text(str(path)) as f,
        pytest.raises(ValueError, match="size limit"),
    ):
        for _ in f:
            pass


def test_the_fetch_refuses_a_host_that_resolves_to_a_private_address(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))],
    )
    with pytest.raises(ValueError, match="non-public"):
        with import_fetch.public_get("https://catalogue.example/dump.jsonl.gz"):
            pass


def test_the_fetch_connects_only_to_the_checked_address(monkeypatch):
    """The host is resolved once. The connection goes to that address even if DNS would now
    answer differently (rebinding), and any other destination is refused."""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    dialled: list[tuple[str, int]] = []

    def connect(self, host, port, timeout=None, local_address=None, socket_options=None):
        dialled.append((host, port))
        raise httpcore.ConnectError("stop before any traffic")

    monkeypatch.setattr(import_fetch.SyncBackend, "connect_tcp", connect)
    with pytest.raises(httpx.ConnectError):
        with import_fetch.public_get("https://catalogue.example/dump.jsonl.gz"):
            pass
    assert dialled == [("93.184.216.34", 443)]

    backend = import_fetch._PinnedSyncBackend("93.184.216.34", host="catalogue.example", port=443)
    with pytest.raises(ValueError, match="unexpected destination"):
        backend.connect_tcp("internal.example", 443)
