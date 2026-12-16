import httpx
import pytest

from app.services.bounded_http import (
    DATA_MAX_BYTES,
    BoundedBodyError,
    decode_strict_json,
    read_bounded_body,
)


@pytest.mark.parametrize(
    ("make_response", "code"),
    [
        (
            lambda: httpx.Response(
                200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"{}")
            ),
            "unsupported_encoding",
        ),
        (
            lambda: httpx.Response(200, headers={"Content-Length": "bad"}, content=b"{}"),
            "malformed_headers",
        ),
        (
            lambda: httpx.Response(200, headers={"Content-Length": "-1"}, content=b"{}"),
            "malformed_headers",
        ),
        (lambda: httpx.Response(200, headers={"Content-Length": "5"}, content=b"{}"), "too_large"),
        (lambda: httpx.Response(200, content=b"12345"), "too_large"),
    ],
)
async def test_bounded_body_rejects_invalid_responses(make_response, code):
    with pytest.raises(BoundedBodyError) as error:
        await read_bounded_body(make_response(), limit=4)
    assert error.value.code == code


def test_data_reads_have_a_larger_explicit_cap():
    assert DATA_MAX_BYTES == 16 * 1024 * 1024


async def test_bounded_body_accepts_limit_and_empty():
    assert await read_bounded_body(httpx.Response(200, content=b"1234"), limit=4) == b"1234"
    assert await read_bounded_body(httpx.Response(204), limit=4) == b""


async def test_stream_without_length_is_bounded():
    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"123"
            yield b"45"

    response = httpx.Response(200, stream=Stream())
    with pytest.raises(BoundedBodyError, match="too_large"):
        await read_bounded_body(response, limit=4)
    await response.aclose()


def test_strict_json_decoder():
    assert decode_strict_json(b'{"a": 1}') == {"a": 1}
    with pytest.raises(ValueError, match="duplicate JSON key"):
        decode_strict_json(b'{"a": 1, "a": 2}')
