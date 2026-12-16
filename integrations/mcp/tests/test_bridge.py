# ruff: noqa: S101
"""The stdio bridge against a local HTTP server standing in for the MCP endpoint.

Run: python -m pytest integrations/mcp/tests
"""

from __future__ import annotations

import importlib.util
import io
import json
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

BRIDGE_PATH = Path(__file__).resolve().parents[1] / "dossiermd_mcp_bridge.py"
_spec = importlib.util.spec_from_file_location("dossiermd_mcp_bridge", BRIDGE_PATH)
assert _spec is not None and _spec.loader is not None
bridge = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bridge)

TOKEN = "dmc_" + "S3cret-token_value" * 2  # noqa: S105 - a test token


@dataclass
class Reply:
    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    delay: float = 0.0
    claimed_length: int | None = None  # a Content-Length the body then falls short of
    cut_chunked: bool = False  # send the body as one chunk and close before it ends


@dataclass
class Seen:
    path: str
    headers: dict[str, str]
    body: bytes


class FakeServer:
    """Answers each POST with ``respond(seen)`` and records what arrived."""

    def __init__(self) -> None:
        self.seen: list[Seen] = []
        self.respond: Callable[[Seen], Reply] = self.echo

    @staticmethod
    def echo(seen: Seen) -> Reply:
        doc = json.loads(seen.body)
        if "id" not in doc:
            return Reply(202)
        result = {"echo": doc["method"]}
        if doc["method"] == "initialize":
            result = {"protocolVersion": "2025-06-18"}
        return Reply(
            200, json.dumps({"jsonrpc": "2.0", "id": doc["id"], "result": result}).encode()
        )


@pytest.fixture
def server() -> Iterator[tuple[FakeServer, str]]:
    fake = FakeServer()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            seen = Seen(
                self.path, {k.lower(): v for k, v in self.headers.items()}, self.rfile.read(length)
            )
            fake.seen.append(seen)
            reply = fake.respond(seen)
            if reply.delay:
                time.sleep(reply.delay)
            self.send_response(reply.status)
            for name, value in reply.headers.items():
                self.send_header(name, value)
            if reply.cut_chunked:
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.wfile.write(b"%x\r\n" % (len(reply.body) + 100) + reply.body)
                return
            self.send_header("Content-Length", str(reply.claimed_length or len(reply.body)))
            self.end_headers()
            self.wfile.write(reply.body)

        def do_GET(self) -> None:  # a followed redirect would arrive as a GET
            fake.seen.append(Seen(self.path, {k.lower(): v for k, v in self.headers.items()}, b""))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args: Any) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield fake, f"http://127.0.0.1:{httpd.server_address[1]}/api/v1/mcp"
    finally:
        httpd.shutdown()
        httpd.server_close()


def run(url: str, *lines: object, token: str = TOKEN) -> tuple[int, list[dict[str, Any]], str]:
    raw = b"".join(
        (line if isinstance(line, bytes) else json.dumps(line).encode()) + b"\n" for line in lines
    )
    stdout, stderr = io.StringIO(), io.StringIO()
    env = {bridge.URL_ENV: url, bridge.TOKEN_ENV: token}
    code = bridge.main(io.BytesIO(raw), stdout, stderr, env)
    out = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert len(out) == len(stdout.getvalue().splitlines())
    return code, out, stderr.getvalue()


def request(rid: object, method: str = "tools/list") -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": {}}


def json_reply(status: int, doc: dict[str, Any], **headers: str) -> Reply:
    return Reply(status, json.dumps(doc).encode(), {"Content-Type": "application/json", **headers})


# --- Forwarding -------------------------------------------------------------------------------


def test_forwards_each_line_with_the_bearer_and_writes_one_answer_line(server):
    fake, url = server
    code, out, err = run(url, request(1, "initialize"), request("b", "tools/list"))
    assert code == 0
    assert out == [
        {"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "id": "b", "result": {"echo": "tools/list"}},
    ]
    assert [s.path for s in fake.seen] == ["/api/v1/mcp", "/api/v1/mcp"]
    for seen in fake.seen:
        assert seen.headers["authorization"] == f"Bearer {TOKEN}"
        assert seen.headers["content-type"] == "application/json"
        assert "application/json" in seen.headers["accept"]
    assert json.loads(fake.seen[1].body) == request("b", "tools/list")
    # The version initialize agreed on rides every later request.
    assert "mcp-protocol-version" not in fake.seen[0].headers
    assert fake.seen[1].headers["mcp-protocol-version"] == "2025-06-18"
    assert err == ""


def test_blank_lines_are_skipped(server):
    fake, url = server
    code, out, _ = run(url, b"", b"   ", request(7))
    assert code == 0 and [o["id"] for o in out] == [7] and len(fake.seen) == 1


# --- Notifications and 202 --------------------------------------------------------------------


def test_a_notification_is_sent_and_202_writes_nothing(server):
    fake, url = server
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    code, out, err = run(url, note)
    assert code == 0 and out == [] and err == ""
    assert json.loads(fake.seen[0].body) == note


def test_a_failed_notification_writes_nothing_to_stdout(server):
    fake, url = server
    fake.respond = lambda seen: Reply(500, b"oops")
    code, out, err = run(url, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert code == 0 and out == []
    assert "HTTP 500" in err


def test_a_202_for_a_request_still_answers_that_id(server):
    fake, url = server
    fake.respond = lambda seen: Reply(202)
    _, out, _ = run(url, request(3))
    assert out[0]["id"] == 3 and out[0]["error"]["code"] == bridge.BRIDGE_ERROR


# --- Errors from the server -------------------------------------------------------------------


def test_a_json_rpc_error_body_on_non_2xx_passes_through_with_the_request_id(server):
    fake, url = server
    error = {"code": -32600, "message": "Request body too large"}
    fake.respond = lambda seen: json_reply(413, {"jsonrpc": "2.0", "id": None, "error": error})
    _, out, err = run(url, request(9))
    assert out == [{"jsonrpc": "2.0", "id": 9, "error": error}]
    assert "HTTP 413" in err


def test_a_200_json_rpc_error_passes_through_unchanged(server):
    fake, url = server
    doc = {"jsonrpc": "2.0", "id": 4, "error": {"code": -32601, "message": "Unknown tool"}}
    fake.respond = lambda seen: json_reply(200, doc)
    _, out, _ = run(url, request(4))
    assert out == [doc]


def test_a_non_json_rpc_error_body_is_replaced_by_an_error_for_the_id(server):
    fake, url = server
    fake.respond = lambda seen: json_reply(503, {"detail": "security_store_unavailable"})
    _, out, err = run(url, request("x"))
    assert out[0]["id"] == "x"
    assert out[0]["error"]["code"] == bridge.BRIDGE_ERROR
    assert out[0]["error"]["data"] == {"http_status": 503}
    assert "HTTP 503" in err


def test_unreadable_2xx_answers_with_an_error(server):
    fake, url = server
    fake.respond = lambda seen: Reply(200, b"<html>not json</html>")
    _, out, err = run(url, request(5))
    assert out[0]["id"] == 5 and "error" in out[0]
    assert "not JSON" in err


def test_401_says_so_on_stderr_and_answers_with_an_error(server):
    fake, url = server
    challenge = 'Bearer resource_metadata="https://app.example/.well-known/oauth-protected-resource/api/v1/mcp"'
    fake.respond = lambda seen: json_reply(
        401,
        {"error": "invalid_token", "error_description": "invalid, expired or revoked token"},
        **{"WWW-Authenticate": challenge},
    )
    code, out, err = run(url, request(1), request(2))
    assert code == 0  # the loop carries on
    assert [o["id"] for o in out] == [1, 2]
    assert out[0]["error"]["data"] == {"http_status": 401}
    assert "401" in err and "invalid, expired or revoked" in err
    assert "sign in again" in err
    assert TOKEN not in err


def test_429_carries_retry_after(server):
    fake, url = server
    fake.respond = lambda seen: json_reply(429, {"detail": "slow down"}, **{"Retry-After": "17"})
    _, out, err = run(url, request(1))
    assert out[0]["error"]["data"] == {"http_status": 429, "retry_after_seconds": 17}
    assert "17 seconds" in out[0]["error"]["message"]
    assert "17 seconds" in err


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_a_redirect_is_not_followed_and_the_token_goes_nowhere_else(server, status):
    fake, url = server

    def respond(seen: Seen) -> Reply:
        if seen.path == "/elsewhere":
            return Reply(200, b"{}")
        return Reply(status, b"", {"Location": "/elsewhere"})

    fake.respond = respond
    _, out, err = run(url, request(1))
    # urllib would resend the Authorization header (as a GET for 301-303) to the new place.
    assert [s.path for s in fake.seen] == ["/api/v1/mcp"]
    assert out[0]["id"] == 1 and out[0]["error"]["data"] == {"http_status": status}
    assert "redirect" in err


def test_404_points_at_the_url_and_the_switch(server):
    fake, url = server
    fake.respond = lambda seen: json_reply(404, {"detail": "Not Found"})
    _, out, err = run(url, request(1))
    assert out[0]["error"]["data"] == {"http_status": 404}
    assert bridge.URL_ENV in err and "switched off" in err


# --- Network failures, timeouts and size ------------------------------------------------------


def _closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_an_unreachable_server_answers_each_id_and_keeps_going():
    url = f"http://127.0.0.1:{_closed_port()}/api/v1/mcp"
    code, out, err = run(url, request(1), {"jsonrpc": "2.0", "method": "n"}, request(2))
    assert code == 0
    assert [o["id"] for o in out] == [1, 2]
    assert all(o["error"]["code"] == bridge.BRIDGE_ERROR for o in out)
    assert "could not reach DossierMD" in err
    assert TOKEN not in err


@pytest.mark.parametrize(
    "cut",
    [
        Reply(200, b'{"jsonrpc":', claimed_length=500),  # shorter than its Content-Length
        Reply(200, b'{"jsonrpc":', cut_chunked=True),  # http.client raises IncompleteRead
    ],
    ids=["content-length", "chunked"],
)
def test_a_connection_cut_mid_answer_answers_that_id_and_keeps_going(server, cut):
    fake, url = server
    replies = iter([cut, None])
    fake.respond = lambda seen: next(replies) or FakeServer.echo(seen)
    code, out, err = run(url, request(1), request(2))
    assert code == 0
    assert out[0]["id"] == 1 and out[0]["error"]["code"] == bridge.BRIDGE_ERROR
    assert out[1] == {"jsonrpc": "2.0", "id": 2, "result": {"echo": "tools/list"}}
    assert err and TOKEN not in err


def test_a_slow_server_times_out_for_that_id(server, monkeypatch):
    fake, url = server
    monkeypatch.setattr(bridge, "TIMEOUT_SECONDS", 0.3)
    fake.respond = lambda seen: Reply(200, b"{}", delay=1.5)
    _, out, err = run(url, request(1))
    assert out[0]["id"] == 1 and "error" in out[0]
    assert "could not reach DossierMD" in err


def test_an_oversized_answer_is_refused(server, monkeypatch):
    fake, url = server
    monkeypatch.setattr(bridge, "MAX_RESPONSE_BYTES", 64)
    big = {"jsonrpc": "2.0", "id": 1, "result": {"pad": "x" * 200}}
    fake.respond = lambda seen: json_reply(200, big)
    _, out, err = run(url, request(1))
    assert out[0]["id"] == 1 and "too large" in out[0]["error"]["message"]
    assert "larger than 64 bytes" in err


def test_an_unparsable_line_is_forwarded_and_the_server_parse_error_returned(server):
    fake, url = server
    parse_error = {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "Parse error"},
    }
    fake.respond = lambda seen: json_reply(400, parse_error)
    _, out, _ = run(url, b"{not json")
    assert out == [parse_error]
    assert fake.seen[0].body == b"{not json"


# --- Starting up ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"DOSSIERMD_MCP_URL": "https://app.example/api/v1/mcp"},
        {"DOSSIERMD_MCP_TOKEN": TOKEN},
        {"DOSSIERMD_MCP_URL": "https://app.example/api/v1/mcp", "DOSSIERMD_MCP_TOKEN": "  "},
    ],
)
def test_refuses_to_start_without_both_variables(env):
    stdout, stderr = io.StringIO(), io.StringIO()
    assert (
        bridge.main(io.BytesIO(json.dumps(request(1)).encode() + b"\n"), stdout, stderr, env) == 2
    )
    assert stdout.getvalue() == ""
    assert "set DOSSIERMD_MCP_" in stderr.getvalue()
    assert TOKEN not in stderr.getvalue()


@pytest.mark.parametrize(
    "url",
    [
        "http://app.example/api/v1/mcp",
        "http://10.0.0.5/api/v1/mcp",
        "ftp://app.example/mcp",
        "app.example/api/v1/mcp",
        "https://user:pw@app.example/api/v1/mcp",
        "https:///api/v1/mcp",
    ],
)
def test_refuses_non_https_urls(url):
    stderr = io.StringIO()
    env = {bridge.URL_ENV: url, bridge.TOKEN_ENV: TOKEN}
    assert bridge.main(io.BytesIO(b""), io.StringIO(), stderr, env) == 2
    assert bridge.URL_ENV in stderr.getvalue()
    assert TOKEN not in stderr.getvalue()


@pytest.mark.parametrize(
    "url",
    [
        "https://app.example/api/v1/mcp",
        "https://records.example.org/api/v1/mcp",
        "http://localhost:7400/api/v1/mcp",
        "http://127.0.0.1:7400/api/v1/mcp",
        "http://127.8.9.10/api/v1/mcp",
        "http://[::1]:7400/api/v1/mcp",
    ],
)
def test_accepts_https_and_loopback_http(url):
    assert bridge.check_url(url) is None


def test_refuses_a_token_that_could_split_a_header():
    stderr = io.StringIO()
    env = {bridge.URL_ENV: "https://app.example/api/v1/mcp", bridge.TOKEN_ENV: "dmc_a\r\nX-Evil: 1"}
    assert bridge.main(io.BytesIO(b""), io.StringIO(), stderr, env) == 2
    assert "X-Evil" not in stderr.getvalue()


def test_the_script_runs_as_a_process(server):
    fake, url = server
    env = {"DOSSIERMD_MCP_URL": url, "DOSSIERMD_MCP_TOKEN": TOKEN, "PATH": "/usr/bin:/bin"}
    lines = json.dumps(request(1)) + "\n" + json.dumps({"jsonrpc": "2.0", "method": "n"}) + "\n"
    done = subprocess.run(  # noqa: S603 - this interpreter and the bridge under test
        [sys.executable, str(BRIDGE_PATH)],
        input=lines.encode(),
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0
    assert [json.loads(line)["id"] for line in done.stdout.decode().splitlines()] == [1]
    assert len(fake.seen) == 2
    assert TOKEN.encode() not in done.stderr


def test_the_token_never_reaches_stderr_on_any_failure(server):
    fake, url = server
    replies = iter(
        [
            json_reply(401, {"error": "invalid_token"}, **{"WWW-Authenticate": "Bearer"}),
            json_reply(429, {}, **{"Retry-After": "5"}),
            Reply(500, TOKEN.encode()),
            Reply(302, b"", {"Location": "https://evil.example/"}),
            Reply(200, b"nope"),
        ]
    )
    fake.respond = lambda seen: next(replies)
    _, out, err = run(url, *(request(i) for i in range(5)))
    assert len(out) == 5
    assert TOKEN not in err
    assert "Bearer" not in err
