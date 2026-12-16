"""Regression tests for the shared upload-size guard.

Every import/upload endpoint must reject an oversized body without buffering it whole into
memory. This exercises the shared helper the endpoints use.
"""

from __future__ import annotations

import io

import pytest
from fastapi import HTTPException, UploadFile

from app.api.uploads import read_capped


def _upload(data: bytes) -> UploadFile:
    return UploadFile(filename="f.bin", file=io.BytesIO(data))


@pytest.mark.asyncio
async def test_read_capped_returns_bytes_under_limit():
    payload = b"x" * 1000
    out = await read_capped(_upload(payload), max_bytes=4096)
    assert out == payload


@pytest.mark.asyncio
async def test_read_capped_rejects_over_limit_with_413():
    # 3 MB payload against a 1 MB cap — must 413 mid-stream, never buffer the whole thing.
    payload = b"y" * (3 * 1024 * 1024)
    with pytest.raises(HTTPException) as exc:
        await read_capped(_upload(payload), max_bytes=1024 * 1024)
    assert exc.value.status_code == 413
