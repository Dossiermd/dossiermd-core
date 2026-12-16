"""Bounded downloads for the catalogue importers (foods, supplements, clinical codes).

An operator names the URL, so the fetch is held to the same rules as any other server-side
fetch of a caller's URL: the host is resolved once, every answer must be public, and the
connection goes only to the address that was checked (a DNS answer that changes in between,
rebinding, never reaches an internal service). Redirects stay off.

Decompression is bounded too. A gzip stream is inflated at most ``CHUNK`` bytes at a time, so
a small compressed chunk that expands to gigabytes (a gzip bomb) never lands in memory at
once, a line without a newline is cut off at ``MAX_LINE_BYTES``, and no stream (a gzip
body, a zip member, a local ``.gz`` file) may inflate past ``MAX_INFLATED_BYTES`` in all.
"""

from __future__ import annotations

import io
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import IO, Any
from urllib.parse import urlparse

import httpcore
import httpx
from httpcore._backends.sync import SyncBackend

from app.services.net_guard import validate_public_url

CHUNK = 1 << 20
MAX_LINE_BYTES = 16 * 1024 * 1024
# The largest catalogue dump (Open Food Facts JSONL) inflates to well under this.
MAX_INFLATED_BYTES = 128 * 1024 * 1024 * 1024
_TIMEOUT = httpx.Timeout(30.0, read=300.0)


class _PinnedSyncBackend(httpcore.NetworkBackend):
    """Connects ``host:port`` to the checked address only (sync twin of ``PinnedBackend``)."""

    def __init__(self, address: str, *, host: str, port: int) -> None:
        self.address, self.host, self.port = address, host, port
        self.backend = SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        if host != self.host or port != self.port:
            raise ValueError("import fetch: unexpected destination")
        return self.backend.connect_tcp(
            self.address,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


@contextmanager
def public_get(url: str) -> Iterator[httpx.Response]:
    """Stream ``GET url`` from a public host, pinned to the address that was checked."""
    addresses = validate_public_url(url)
    parsed = urlparse(url)
    host = (parsed.hostname or "").encode("idna").decode("ascii").lower()
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    transport = httpx.HTTPTransport(retries=0)
    transport._pool = httpcore.ConnectionPool(
        ssl_context=httpx.create_ssl_context(),
        retries=0,
        network_backend=_PinnedSyncBackend(addresses[0], host=host, port=port),
    )
    with (
        httpx.Client(timeout=_TIMEOUT, follow_redirects=False, transport=transport) as client,
        client.stream("GET", url) as response,
    ):
        response.raise_for_status()
        yield response


def gunzip(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """Inflate a gzip stream, never more than ``CHUNK`` bytes per step."""
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    total = 0
    for chunk in chunks:
        data = chunk
        while data:
            out = dec.decompress(data, CHUNK)
            total += len(out)
            if total > MAX_INFLATED_BYTES:
                raise ValueError("import aborted: the data exceeds the size limit")
            if out:
                yield out
            data = dec.unconsumed_tail
    tail = dec.flush(CHUNK)
    while tail:
        total += len(tail)
        if total > MAX_INFLATED_BYTES:
            raise ValueError("import aborted: the data exceeds the size limit")
        yield tail
        tail = dec.flush(CHUNK)


def url_chunks(response: httpx.Response, *, gzipped: bool) -> Iterator[bytes]:
    """The body of a streamed response, inflated in bounded steps when ``gzipped``."""
    chunks = response.iter_bytes(CHUNK)
    return gunzip(chunks) if gzipped else chunks


def split_lines(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """Lines from a byte stream, in time linear in its size. Only the unfinished last line is
    carried over, and a line longer than ``MAX_LINE_BYTES`` aborts the import."""
    tail = b""
    for chunk in chunks:
        lines = (tail + chunk).split(b"\n")
        tail = lines.pop()
        yield from lines
        if len(tail) > MAX_LINE_BYTES:
            raise ValueError("import aborted: a single line exceeds the size limit")
    if tail:
        yield tail


def file_chunks(f: IO[bytes]) -> Iterator[bytes]:
    """A binary file (a zip member) in ``CHUNK`` reads."""
    while chunk := f.read(CHUNK):
        yield chunk


def copy_bounded(chunks: Iterable[bytes], dst: IO[bytes], limit: int) -> None:
    """Write ``chunks`` to ``dst``, aborting once more than ``limit`` bytes arrive."""
    written = 0
    for chunk in chunks:
        written += len(chunk)
        if written > limit:
            raise ValueError("import aborted: the data exceeds the size limit")
        dst.write(chunk)


class _Bounded(io.RawIOBase):
    """A readable binary stream that refuses to yield more than ``limit`` bytes."""

    def __init__(self, raw: IO[bytes] | io.BufferedIOBase, limit: int) -> None:
        self.raw, self.left = raw, limit

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        data = self.raw.read(len(b))
        self.left -= len(data)
        if self.left < 0:
            raise ValueError("import aborted: the data exceeds the size limit")
        b[: len(data)] = data
        return len(data)

    def close(self) -> None:
        self.raw.close()
        super().close()


def bounded(raw: IO[bytes] | io.BufferedIOBase, limit: int | None = None) -> IO[bytes]:
    """``raw`` (an opened zip member or gzip file), failing once it inflates past ``limit``."""
    return io.BufferedReader(_Bounded(raw, MAX_INFLATED_BYTES if limit is None else limit), CHUNK)


def open_bounded_text(path: str, *, errors: str = "strict") -> IO[str]:
    """A local dump as text; a ``.gz`` file is inflated through ``bounded``."""
    if path.endswith(".gz"):
        import gzip

        return io.TextIOWrapper(bounded(gzip.open(path, "rb")), encoding="utf-8", errors=errors)
    return open(path, encoding="utf-8", errors=errors)
