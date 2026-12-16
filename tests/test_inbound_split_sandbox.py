"""Email in: MIME splitting stays in a secret-free child, with redacted failures."""

from __future__ import annotations

import io
import json
import pathlib
import subprocess
import sys

import pytest

from app.config import get_settings
from app.services.inbound_mail import split_sandbox
from app.services.inbound_mail.mime_split import split_message
from app.services.inbound_mail.split_sandbox import SplitFailed, split_isolated
from tests import inbound_mail_fixtures as fx

_ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("include_data", [True, False])
async def test_sandboxed_split_matches_the_in_process_split(monkeypatch, include_data) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    raw = fx.forward_as_attachment_nested()
    result = await split_isolated(raw, include_data=include_data)
    assert result == split_message(raw, include_data=include_data)
    kept = [part for part in result.parts if part.kind == "attachment"]
    assert len(kept) == 1
    assert kept[0].content_type == "application/pdf"
    assert (kept[0].data is not None) == include_data


@pytest.mark.asyncio
@pytest.mark.parametrize("include_data", [True, False])
async def test_no_split_when_parsing_is_off(monkeypatch, include_data) -> None:
    """DM_PARSER_SANDBOX=false disables parsing: it never splits mail in-process instead."""
    monkeypatch.setattr(get_settings(), "parser_sandbox", False)

    def forbidden(*_a, **_kw):
        raise AssertionError("no split may run while parsing is off")

    monkeypatch.setattr(split_sandbox, "_split_in_child", forbidden)
    monkeypatch.setattr(split_sandbox, "split_message", forbidden, raising=False)
    with pytest.raises(SplitFailed, match="turned off"):
        await split_isolated(fx.gmail_inline_forward(), include_data=include_data)


def _completed(returncode: int, stdout: bytes) -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess(args=["x"], returncode=returncode, stdout=stdout, stderr=b"")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [
        _completed(-9, b""),
        _completed(0, b"not json"),
        _completed(0, b"\xff"),
        _completed(0, b"[]"),
        _completed(0, b'{"ok": false, "error": "RecursionError"}'),
        _completed(0, b'{"ok": true}'),
        _completed(0, b'{"ok": true, "result": null}'),
        _completed(0, b'{"ok": true, "result": {"parts": [null]}}'),
        _completed(0, b'{"ok": "true", "result": {}}'),
        _completed(0, b"[" * 2000 + b"]" * 2000),
    ],
    ids=[
        "killed",
        "not-json",
        "not-utf8",
        "not-object",
        "declined",
        "missing-result",
        "null-result",
        "invalid-part",
        "invalid-ok",
        "recursive-json",
    ],
)
async def test_a_failed_child_raises_split_failed(monkeypatch, outcome) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *a, **k: outcome)
    with pytest.raises(SplitFailed):
        await split_isolated(b"x", include_data=True)


@pytest.mark.asyncio
async def test_a_timed_out_child_raises_split_failed(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="mail_split_worker", timeout=1)

    monkeypatch.setattr(split_sandbox, "_run_child", slow)
    with pytest.raises(SplitFailed, match="timeout"):
        await split_isolated(b"x", include_data=False)


@pytest.mark.asyncio
async def test_child_launcher_scrubs_secrets_and_uses_stdin(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    monkeypatch.setattr(get_settings(), "parser_sandbox_timeout_seconds", 7)
    monkeypatch.setenv("DM_MASTER_KEY", "fake-secret-sentinel")
    raw = fx.forward_as_attachment_nested()
    result = split_message(raw, include_data=False)

    real_popen = subprocess.Popen
    real_run_child = split_sandbox._run_child

    def transport(request, **kwargs):
        assert request == b'{"include_data": false}\n' + raw
        assert kwargs["timeout"] == 7
        assert kwargs["output_limit"] == 8 * len(raw) + 256 * 1024
        return real_run_child(request, **kwargs)

    def launch(argv, **kwargs):
        assert argv == [sys.executable, "-m", "app.services.mail_split_worker"]
        assert kwargs["stdin"] == subprocess.PIPE
        assert kwargs["stdout"] == subprocess.PIPE
        assert kwargs["stderr"] == subprocess.PIPE
        assert kwargs["preexec_fn"] is split_sandbox._apply_limits
        assert "DM_MASTER_KEY" not in kwargs["env"]
        assert kwargs["env"]["DM_KMS_BACKEND"] == "none"
        return real_popen(argv, **kwargs)  # noqa: S603 - fixed argv verified above

    monkeypatch.setattr(split_sandbox.subprocess, "Popen", launch)
    monkeypatch.setattr(split_sandbox, "_run_child", transport)
    assert await split_isolated(raw, include_data=False) == result


@pytest.mark.asyncio
async def test_failure_messages_and_logs_do_not_quote_input(monkeypatch, caplog) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    marker = "fake-sensitive-sentinel"

    def fail(*args, **kwargs):
        raise RuntimeError(marker)

    monkeypatch.setattr(split_sandbox, "_run_child", fail)
    with pytest.raises(SplitFailed) as caught:
        await split_isolated(marker.encode(), include_data=True)
    assert marker not in str(caught.value)
    assert marker not in caplog.text
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.asyncio
async def test_child_diagnostics_do_not_escape_into_errors_or_logs(monkeypatch, caplog) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    marker = "fake-sensitive-sentinel"
    outcome = _completed(0, json.dumps({"ok": False, "error": marker}).encode())
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *a, **k: outcome)
    with pytest.raises(SplitFailed) as caught:
        await split_isolated(b"x", include_data=True)
    assert marker not in str(caught.value)
    assert marker not in caplog.text


def test_the_child_imports_nothing_privileged() -> None:
    code = (
        "import json, sys\n"
        "import app.services.mail_split_worker\n"
        "bad = sorted(m for m in sys.modules if m.startswith("
        "('app.config', 'app.db', 'app.security', 'app.models')))\n"
        "print(json.dumps(bad))\n"
    )
    out = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-c", code], cwd=_ROOT, capture_output=True, text=True, check=True
    )
    assert json.loads(out.stdout) == []


@pytest.mark.parametrize(
    "frame",
    [
        b"no header line",
        b"invalid\nx",
        b"[]\nx",
        b"null\nx",
        b"{}\nx",
        b'{"include_data": "false"}\nx',
        b'{"include_data": 0}\nx',
        b"\xff\nx",
        b"[" * 2000 + b"]" * 2000 + b"\nx",
    ],
    ids=[
        "no-newline",
        "not-json",
        "array",
        "null",
        "missing-flag",
        "string-flag",
        "number-flag",
        "not-utf8",
        "recursive-header",
    ],
)
def test_the_child_rejects_a_malformed_request(frame) -> None:
    proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-m", "app.services.mail_split_worker"],
        input=frame,
        capture_output=True,
        cwd=_ROOT,
        check=False,
    )
    assert proc.returncode == 2
    assert json.loads(proc.stdout) == {"ok": False, "error": "malformed request"}
    assert proc.stderr == b""


def test_child_parse_failure_reports_only_the_exception_class(monkeypatch) -> None:
    from app.services import mail_split_worker

    def fail(*args, **kwargs):
        raise ValueError("fake-sensitive-sentinel")

    class Stdin:
        buffer = io.BytesIO(b'{"include_data": true}\nx')

    out = io.StringIO()
    monkeypatch.setattr(mail_split_worker.sys, "stdin", Stdin())
    monkeypatch.setattr(mail_split_worker.sys, "stdout", out)
    monkeypatch.setattr(mail_split_worker, "split_message", fail)
    assert mail_split_worker.main() == 0
    assert json.loads(out.getvalue()) == {"ok": False, "error": "ValueError"}


def _valid_result() -> dict:
    """Hand-written protocol fixture, independent of the production decoder."""
    return {
        "from_address": None,
        "subject": "",
        "subject_undecodable": False,
        "sent_at": None,
        "message_id": None,
        "original_from": None,
        "original_sent_at": None,
        "body_text": "",
        "parts": [
            {
                "part_id": "1.2",
                "filename": "opaque.txt",
                "content_type": "text/plain",
                "size": 1,
                "kind": "attachment",
                "drop_reason": None,
                "data": "eA==",
            }
        ],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "value", "include_data"),
    [
        ((), {}, True),
        (("subject",), None, True),
        (("from_address",), 1, True),
        (("sent_at",), 1, True),
        (("sent_at",), "invalid", True),
        (("body_text",), [], True),
        (("parts",), {}, True),
        (("parts", 0, "data"), "!!!", True),
        (("parts", 0, "data"), "eA==", False),
        (("parts", 0, "data"), None, True),
        (("parts", 0, "size"), 2, True),
        (("parts", 0, "size"), True, True),
        (("parts", 0, "size"), -1, True),
        (("parts", 0, "part_id"), "0.1", True),
        (("parts", 0, "part_id"), "1..2", True),
        (("parts", 0, "part_id"), 1, True),
        (("parts", 0, "kind"), "unknown", True),
        (("parts", 0, "drop_reason"), "logo", True),
        (("parts", 0, "filename"), "", True),
        (("parts", 0, "content_type"), None, True),
    ],
    ids=[
        "empty-result",
        "null-subject",
        "numeric-address",
        "numeric-date",
        "invalid-date",
        "array-body",
        "object-parts",
        "corrupt-base64",
        "unexpected-data",
        "missing-data",
        "wrong-size",
        "boolean-size",
        "negative-size",
        "zero-id",
        "invalid-id",
        "numeric-id",
        "invalid-kind",
        "unexpected-drop-reason",
        "empty-name",
        "null-content-type",
    ],
)
async def test_invalid_success_frames_are_rejected(monkeypatch, path, value, include_data) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    result = _valid_result()
    if path:
        target = result
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
    else:
        result = value
    outcome = _completed(0, json.dumps({"ok": True, "result": result}).encode())
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *a, **k: outcome)
    with pytest.raises(SplitFailed):
        await split_isolated(b"x", include_data=include_data)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", list(_valid_result()))
async def test_success_frame_requires_every_result_field(monkeypatch, field) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    result = _valid_result()
    del result[field]
    outcome = _completed(0, json.dumps({"ok": True, "result": result}).encode())
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *a, **k: outcome)
    with pytest.raises(SplitFailed):
        await split_isolated(b"x", include_data=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [1, 2], ids=["stdout", "stderr"])
async def test_child_output_overflow_is_stopped_while_reading(monkeypatch, stream) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    monkeypatch.setattr(get_settings(), "parser_sandbox_timeout_seconds", 1)
    real_popen = subprocess.Popen
    children = []
    code = (
        "import os, sys, time\n"
        "sys.stdin.buffer.read()\n"
        f"os.write({stream}, b'x' * (2 * 1024 * 1024))\n"
        "time.sleep(10)\n"
    )

    def launch(argv, **kwargs):
        child = real_popen([sys.executable, "-c", code], **kwargs)  # noqa: S603
        children.append(child)
        return child

    monkeypatch.setattr(split_sandbox.subprocess, "Popen", launch)
    with pytest.raises(SplitFailed, match="output limit"):
        await split_isolated(b"x", include_data=True)
    assert len(children) == 1
    assert children[0].poll() is not None
    assert children[0].returncode < 0


@pytest.mark.asyncio
@pytest.mark.parametrize("field", list(_valid_result()["parts"][0]))
async def test_success_frame_requires_every_part_field(monkeypatch, field) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    result = _valid_result()
    del result["parts"][0][field]
    outcome = _completed(0, json.dumps({"ok": True, "result": result}).encode())
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *a, **k: outcome)
    with pytest.raises(SplitFailed):
        await split_isolated(b"x", include_data=True)


@pytest.mark.asyncio
async def test_success_frame_rejects_duplicate_part_ids(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    result = _valid_result()
    result["parts"].append(dict(result["parts"][0]))
    outcome = _completed(0, json.dumps({"ok": True, "result": result}).encode())
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *a, **k: outcome)
    with pytest.raises(SplitFailed):
        await split_isolated(b"x", include_data=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode", ["metadata", "dropped", "blocked_type", "blocked_container", "empty", "ics"]
)
async def test_strict_validation_keeps_valid_part_modes(monkeypatch, mode) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    result = _valid_result()
    part = result["parts"][0]
    if mode == "metadata":
        part["data"] = None
    elif mode == "dropped":
        part.update(kind="dropped", drop_reason="signature", data=None)
    elif mode in ("blocked_type", "blocked_container"):
        part.update(kind="dropped", drop_reason=mode, data=None)
    elif mode == "empty":
        part.update(size=0, data="")
    elif mode == "ics":
        part.update(kind="ics", content_type="text/calendar")
    outcome = _completed(0, json.dumps({"ok": True, "result": result}).encode())
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *a, **k: outcome)
    split = await split_isolated(b"x", include_data=mode != "metadata")
    assert len(split.parts) == 1
    assert split.parts[0].kind == part["kind"]
    assert split.parts[0].drop_reason == part["drop_reason"]
    assert split.parts[0].size == part["size"]
    assert split.parts[0].data == (
        None
        if mode in ("metadata", "dropped", "blocked_type", "blocked_container")
        else b""
        if mode == "empty"
        else b"x"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason,data",
    [
        ("unscanned", None),
        ("unknown", None),
        ("blocked_type", "eA=="),
        ("blocked_container", "eA=="),
    ],
)
async def test_dropped_frames_reject_parent_scan_reasons_and_payloads(monkeypatch, reason, data):
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    result = _valid_result()
    result["parts"][0].update(kind="dropped", drop_reason=reason, data=data)
    outcome = _completed(0, json.dumps({"ok": True, "result": result}).encode())
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *a, **k: outcome)
    with pytest.raises(SplitFailed):
        await split_isolated(b"x", include_data=True)


@pytest.mark.asyncio
async def test_bounded_transport_handles_input_larger_than_a_pipe(monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    raw = b"Content-Type: text/plain\r\n\r\n" + b"x" * (128 * 1024)
    assert await split_isolated(raw, include_data=True) == split_message(raw, include_data=True)


@pytest.mark.asyncio
async def test_structural_split_response_contains_no_body(monkeypatch):
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    result = await split_isolated(fx.gmail_inline_forward(), include_data=False)
    assert result.body_text == ""
    assert result.original_from is None
    assert all(part.data is None for part in result.parts)


@pytest.mark.asyncio
async def test_structural_success_frame_rejects_body_content(monkeypatch):
    monkeypatch.setattr(get_settings(), "parser_sandbox", True)
    result = _valid_result()
    result["parts"][0]["data"] = None
    result["body_text"] = "synthetic body"
    outcome = _completed(0, json.dumps({"ok": True, "result": result}).encode())
    monkeypatch.setattr(split_sandbox, "_run_child", lambda *a, **k: outcome)
    with pytest.raises(SplitFailed):
        await split_isolated(b"x", include_data=False)
