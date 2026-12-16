"""Split MIME in a spawned, secret-free child with the document sandbox's limits.

``DM_PARSER_SANDBOX=false`` turns splitting off (fails closed); there is no in-process
mode. A failed child never falls back to parsing in the parent. All failures become ``SplitFailed``;
diagnostics contain only statuses/counts or exception classes, never mail content.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import json
import logging
import os
import re
import selectors
import signal
import subprocess
import sys
import time

from app.config import get_settings
from app.services.inbound_mail.constants import ICS_MAX_BYTES, MAX_MIME_PARTS
from app.services.inbound_mail.ics import proposals_from_json
from app.services.inbound_mail.mime_split import result_from_json
from app.services.inbound_mail.types import Proposal, SplitResult
from app.services.sandbox import _apply_limits, _child_env

logger = logging.getLogger("mm.inbound_mail")

# JSON can escape each Unicode character to six bytes, plus base64 and part metadata.
# The input-derived stdout budget allows that overhead; stderr is diagnostics only.
_STDOUT_OVERHEAD_BYTES = 256 * 1024
_STDERR_LIMIT_BYTES = 64 * 1024
_IO_CHUNK_BYTES = 64 * 1024


class SplitFailed(Exception):
    """The email could not be split, or the sandbox failed."""


def _run_child(
    request: bytes, *, timeout: float, output_limit: int
) -> subprocess.CompletedProcess[bytes]:
    argv = [sys.executable, "-m", "app.services.mail_split_worker"]
    with subprocess.Popen(  # noqa: S603 - static argv, mail bytes only on stdin
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        env=_child_env(),
        preexec_fn=_apply_limits,  # noqa: PLW1509 - limits must apply pre-exec
    ) as proc:
        # PIPE above guarantees all three handles; this also narrows their optional types.
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None  # noqa: S101
        pipes = {"stdin": proc.stdin, "stdout": proc.stdout, "stderr": proc.stderr}
        buffers = {"stdout": bytearray(), "stderr": bytearray()}
        pending = memoryview(request)
        deadline = time.monotonic() + timeout
        try:
            with selectors.DefaultSelector() as streams:
                for name, pipe in pipes.items():
                    os.set_blocking(pipe.fileno(), False)
                    streams.register(
                        pipe,
                        selectors.EVENT_WRITE if name == "stdin" else selectors.EVENT_READ,
                        name,
                    )
                # Writing stdin and draining both output pipes concurrently avoids pipe deadlocks.
                while streams.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    for key, _ in streams.select(remaining):
                        pipe = pipes[key.data]
                        if key.data == "stdin":
                            try:
                                pending = pending[os.write(key.fd, pending[:_IO_CHUNK_BYTES]) :]
                            except BrokenPipeError:
                                pending = pending[len(pending) :]
                            if not pending:
                                streams.unregister(pipe)
                                pipe.close()
                            continue
                        buf = buffers[key.data]
                        cap = output_limit if key.data == "stdout" else _STDERR_LIMIT_BYTES
                        chunk = os.read(key.fd, min(_IO_CHUNK_BYTES, cap - len(buf) + 1))
                        if not chunk:
                            streams.unregister(pipe)
                            pipe.close()
                        elif len(buf) + len(chunk) > cap:
                            raise SplitFailed("output limit")
                        else:
                            buf.extend(chunk)
            returncode = proc.wait(timeout=max(0, deadline - time.monotonic()))
        except BaseException:
            # _apply_limits gives the child its own group. Kill/reap on overflow or timeout,
            # even when a descendant holds a pipe open after the original child has exited.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            raise
        return subprocess.CompletedProcess(
            argv, returncode, bytes(buffers["stdout"]), bytes(buffers["stderr"])
        )


def _validate_result(result: object, *, include_data: bool) -> None:
    nullable = ("from_address", "sent_at", "message_id", "original_from", "original_sent_at")
    required = {*nullable, "subject", "subject_undecodable", "body_text", "parts"}
    if not isinstance(result, dict) or not required <= result.keys():
        raise ValueError
    if type(result["subject_undecodable"]) is not bool:
        raise ValueError
    if not include_data and result["body_text"] != "":
        raise ValueError
    for key in (*nullable, "subject", "body_text"):
        value = result[key]
        if value is None and key in nullable:
            continue
        if not isinstance(value, str):
            raise ValueError
        value.encode("utf-8")  # Reject invalid Unicode rather than handing it to callers.
    for key in ("sent_at", "original_sent_at"):
        if result[key] is not None:
            datetime.datetime.fromisoformat(result[key])
    if not isinstance(result["parts"], list) or len(result["parts"]) > MAX_MIME_PARTS + 1:
        raise ValueError
    seen: set[str] = set()
    for part in result["parts"]:
        fields = {"part_id", "filename", "content_type", "size", "kind", "drop_reason", "data"}
        if not isinstance(part, dict) or not fields <= part.keys():
            raise ValueError
        for key in ("part_id", "filename", "content_type", "kind"):
            if not isinstance(part[key], str) or not part[key]:
                raise ValueError
            part[key].encode("utf-8")
        if (
            not re.fullmatch(r"[1-9][0-9]*(?:\.[1-9][0-9]*)*", part["part_id"])
            or part["part_id"] in seen
        ):
            raise ValueError
        seen.add(part["part_id"])
        if type(part["size"]) is not int or part["size"] < 0:
            raise ValueError
        if not re.fullmatch(
            r"[a-z0-9!#$%&'*+.^_`|~-]+/[a-z0-9!#$%&'*+.^_`|~-]+", part["content_type"]
        ):
            raise ValueError
        if part["kind"] not in ("attachment", "ics", "dropped"):
            raise ValueError
        if part["kind"] == "dropped":
            if part["drop_reason"] not in (
                "logo",
                "tracking_pixel",
                "signature",
                "vcard",
                "too_many_parts",
                "infected",
                "blocked_type",
                "blocked_container",
            ):
                raise ValueError
        elif part["drop_reason"] is not None:
            raise ValueError
        if not include_data or part["kind"] == "dropped":
            if part["data"] is not None:
                raise ValueError
        elif (
            not isinstance(part["data"], str)
            or len(base64.b64decode(part["data"], validate=True)) != part["size"]
        ):
            raise ValueError


def _split_in_child(raw: bytes, include_data: bool, timeout: float) -> SplitResult:
    header = json.dumps({"include_data": include_data}).encode() + b"\n"
    try:
        proc = _run_child(
            header + raw,
            timeout=timeout,
            output_limit=8 * len(raw) + _STDOUT_OVERHEAD_BYTES,
        )
    except SplitFailed:
        raise
    except subprocess.TimeoutExpired:
        logger.warning("mail split timed out after %ss (%d bytes in)", timeout, len(raw))
        raise SplitFailed("timeout") from None
    except Exception as exc:  # noqa: BLE001 - fail closed; exception messages may quote PHI
        logger.warning("mail split sandbox unavailable (%s)", type(exc).__name__)
        raise SplitFailed("sandbox unavailable") from None
    if proc.returncode != 0:
        # Never log stderr content: parsers can quote mail bytes in their diagnostics.
        logger.warning(
            "mail split exited %s (%d bytes in, %d bytes on stderr)",
            proc.returncode,
            len(raw),
            len(proc.stderr or b""),
        )
        raise SplitFailed(f"exit {proc.returncode}")
    try:
        payload = json.loads(proc.stdout or b"{}")
    except (ValueError, RecursionError):
        raise SplitFailed("unparseable output") from None
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        # Do not trust even the child's error field to be safe diagnostic text.
        raise SplitFailed("declined")
    try:
        _validate_result(payload["result"], include_data=include_data)
        return result_from_json(payload["result"])
    except Exception:  # noqa: BLE001 - every unusable frame is a failed split
        raise SplitFailed("unusable frame") from None


def _split_blocking(raw: bytes, include_data: bool) -> SplitResult:
    settings = get_settings()
    return _split_in_child(raw, include_data, settings.parser_sandbox_timeout_seconds)


_mail_split_transport_for_tests: object | None = None


def set_mail_split_transport_for_tests(transport: object | None) -> None:
    global _mail_split_transport_for_tests
    _mail_split_transport_for_tests = transport


async def _post_mail_split(body: dict[str, object], *, timeout: float) -> dict[str, object]:
    import httpx

    from app.services.net_guard import resolve_private_service_url
    from app.services.pinned_http import pinned_client

    settings = get_settings()
    base = settings.mail_split_url.rstrip("/")
    token = settings.mail_split_token.get_secret_value()
    # A fixed private service, like the parser runner: an origin on a private network, and
    # the connection goes to the address checked here (the message is decrypted mail).
    try:
        addresses = await resolve_private_service_url(
            base, allow_loopback=settings.environment.lower() == "development"
        )
    except ValueError:
        raise SplitFailed("mail-split service address refused") from None
    client = (
        httpx.AsyncClient(
            base_url=base,
            timeout=timeout,
            transport=_mail_split_transport_for_tests,  # type: ignore[arg-type]
        )
        if _mail_split_transport_for_tests is not None
        else pinned_client(base, addresses, base_url=base, timeout=timeout)
    )
    async with client:
        resp = await client.post(
            "/mail-split",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
    if resp.status_code != 200:
        raise SplitFailed(f"mail-split status {resp.status_code}")
    data = resp.json()
    if not isinstance(data, dict) or data.get("ok") is not True:
        raise SplitFailed("mail-split declined")
    return data


async def split_isolated(raw: bytes, *, include_data: bool) -> SplitResult:
    settings = get_settings()
    # DM_PARSER_SANDBOX=false disables parsing; it never enables an in-process fallback.
    if not settings.parser_sandbox:
        raise SplitFailed("parsing is turned off")
    if settings.mail_split_url.strip():
        try:
            payload = await _post_mail_split(
                {
                    "kind": "mime",
                    "payload_b64": base64.b64encode(raw).decode("ascii"),
                    "include_data": include_data,
                    "timeout_seconds": min(120.0, settings.parser_sandbox_timeout_seconds),
                },
                timeout=settings.parser_sandbox_timeout_seconds,
            )
            _validate_result(payload["result"], include_data=include_data)
            return result_from_json(payload["result"])
        except SplitFailed:
            raise
        except Exception:  # noqa: BLE001 - fail closed; never fall back to local parsing
            raise SplitFailed("mail-split failed") from None

    # A cancelled caller waits for the split to end, so a caller's work bound (the Inbox
    # attachment slots) is never released while a child still runs.
    from app.services.cost_admission import thread_work_to_completion

    return await thread_work_to_completion(lambda: _split_blocking(raw, include_data))


# Ten proposals of short, clipped fields; anything larger is not a parse_ics frame.
_ICS_OUTPUT_LIMIT = 64 * 1024


def _ics_in_child(data: bytes, meta: dict[str, object], timeout: float) -> list[Proposal]:
    header = json.dumps({"ics": meta}).encode() + b"\n"
    proc = _run_child(header + data, timeout=timeout, output_limit=_ICS_OUTPUT_LIMIT)
    if proc.returncode != 0:
        raise SplitFailed(f"exit {proc.returncode}")
    payload = json.loads(proc.stdout or b"{}")
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise SplitFailed("declined")
    return proposals_from_json(payload.get("proposals"), str(meta["part_id"]))


async def parse_ics_isolated(
    data: bytes,
    default_tz: str | None,
    *,
    part_id: str,
    forwarded_at: datetime.datetime | None = None,
) -> list[Proposal]:
    """Calendar invite → proposals off the event loop, in the split child under its limits. An
    oversized invite is never parsed; any failure yields no proposals, and the
    invite is still filed as an attachment."""
    if len(data) > ICS_MAX_BYTES:
        return []
    settings = get_settings()
    if not settings.parser_sandbox:
        return []  # parsing is turned off; the invite is still filed as an attachment
    meta: dict[str, object] = {
        "tz": default_tz,
        "part_id": part_id,
        "forwarded_at": forwarded_at.isoformat() if forwarded_at is not None else None,
    }
    if settings.mail_split_url.strip():
        try:
            payload = await _post_mail_split(
                {
                    "kind": "ics",
                    "payload_b64": base64.b64encode(data).decode("ascii"),
                    "ics_meta": meta,
                    "timeout_seconds": min(120.0, settings.parser_sandbox_timeout_seconds),
                },
                timeout=settings.parser_sandbox_timeout_seconds,
            )
            return proposals_from_json(payload.get("proposals"), part_id)
        except Exception as exc:  # noqa: BLE001 - fail closed; never fall back to local parsing
            logger.warning(
                "mail-split ics parse failed (%s, %d bytes in)", type(exc).__name__, len(data)
            )
            return []
    try:
        return await asyncio.to_thread(
            _ics_in_child, data, meta, settings.parser_sandbox_timeout_seconds
        )
    except Exception as exc:  # noqa: BLE001 - fail closed; messages may quote mail content
        logger.warning("ics parse failed (%s, %d bytes in)", type(exc).__name__, len(data))
        return []
