"""A long file sealed in pieces (app/security/artifact_stream.py)."""

from __future__ import annotations

import io
import os

import pytest
from cryptography.exceptions import InvalidTag

from app.security import artifact_stream
from app.security.artifact_stream import MAGIC, open_stream, seal_stream

KEY = bytes(range(32))
CONTEXT = b"family|job"
FRAME = 64
HEADER = len(MAGIC) + 16
SEALED = FRAME + 16


@pytest.fixture(autouse=True)
def small_frames(monkeypatch):
    monkeypatch.setattr(artifact_stream, "FRAME", FRAME)


def _seal(plain: bytes, *, key=KEY, context=CONTEXT) -> bytes:
    sink = io.BytesIO()
    seal_stream(key, io.BytesIO(plain), sink, context=context)
    return sink.getvalue()


def _open(sealed: bytes, *, key=KEY, context=CONTEXT) -> bytes:
    sink = io.BytesIO()
    open_stream(key, io.BytesIO(sealed), sink, context=context)
    return sink.getvalue()


@pytest.mark.parametrize("size", [0, 1, FRAME - 1, FRAME, FRAME + 1, 3 * FRAME, 3 * FRAME + 5])
def test_what_is_sealed_opens_again(size):
    plain = os.urandom(size)
    sealed = _seal(plain)
    frames = max(1, -(-size // FRAME))
    assert len(sealed) == HEADER + size + 16 * frames
    assert _open(sealed) == plain
    assert _seal(plain) != sealed  # a new salt, so a new key, every time


def test_every_altered_byte_is_refused():
    sealed = _seal(os.urandom(2 * FRAME + 5))
    for at in range(len(sealed)):
        with pytest.raises(InvalidTag):
            _open(sealed[:at] + bytes([sealed[at] ^ 1]) + sealed[at + 1 :])


def test_every_shorter_file_is_refused():
    sealed = _seal(os.urandom(2 * FRAME + 5))
    for size in range(len(sealed)):
        with pytest.raises(InvalidTag):
            _open(sealed[:size])


@pytest.mark.parametrize("size", [3 * FRAME, 3 * FRAME + 5])
def test_moved_repeated_missing_and_added_frames_are_refused(size):
    sealed = _seal(os.urandom(size))
    header, body = sealed[:HEADER], sealed[HEADER:]
    frames = [body[i : i + SEALED] for i in range(0, len(body), SEALED)]
    first, second, *rest = frames
    for changed in (
        [second, first, *rest],
        [first, first, second, *rest],
        [first, *rest],
        frames[:-1],
        [*frames, frames[-1]],
        [*frames, b"x"],
        [*frames, os.urandom(SEALED)],
    ):
        with pytest.raises(InvalidTag):
            _open(header + b"".join(changed))


def test_a_frame_of_another_file_is_refused():
    one, two = _seal(b"a" * 3 * FRAME), _seal(b"b" * 3 * FRAME)
    at = HEADER + SEALED
    with pytest.raises(InvalidTag):
        _open(one[:at] + two[at : at + SEALED] + one[at + SEALED :])


def test_another_context_or_key_is_refused():
    sealed = _seal(b"archive")
    with pytest.raises(InvalidTag):
        _open(sealed, context=b"family|other job")
    with pytest.raises(InvalidTag):
        _open(sealed, key=bytes(32))
