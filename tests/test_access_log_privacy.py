"""Access events contain registered templates and opaque server-generated request ids."""

import json
import logging
import re
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.main import create_app


@pytest.fixture(autouse=True)
def capture_access_events(caplog):
    logger = logging.getLogger("dossiermd.access")
    logger.addHandler(caplog.handler)
    yield
    logger.removeHandler(caplog.handler)


async def test_capability_and_search_sentinels_never_enter_server_logs(caplog):
    app = create_app()
    secret = "LOGSENTINEL" + uuid4().hex

    @app.get("/__privacy/{token}")
    async def ok(token: str):
        return {"ok": True}

    @app.post("/__privacy/boom/{token}")
    async def boom(token: str):
        raise ValueError(secret)

    @app.get("/__privacy/denied/{token}")
    async def denied(token: str):
        raise HTTPException(400, "unavailable")

    @app.get("/__privacy/validation/{number}")
    async def validation(number: int):
        return number

    with caplog.at_level(logging.INFO):
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t"
        ) as client:
            for path in (
                f"/__privacy/{secret}",
                f"/__privacy/denied/{secret}",
                f"/__privacy/validation/{secret}",
                f"/unknown/{secret}",
                "/verify-email",
                "/accept-invite",
                "/healthz",
            ):
                await client.get(
                    path,
                    params={"token": secret, "q": secret},
                    headers={"referer": secret, "authorization": secret, "x-request-id": secret},
                )
            await client.post(
                f"/__privacy/boom/{secret}", content=secret, headers={"cookie": secret}
            )
    records = [r for r in caplog.records if r.name == "dossiermd.access"]
    assert len(records) == 8
    for record in records:
        event = json.loads(record.getMessage())
        assert set(event) == {
            "method",
            "route_template",
            "status",
            "duration_ms",
            "request_id",
            "started_at_utc",
            "finished_at_utc",
            "content_type",
            "query_shape",
        }
        assert event["request_id"] != secret
        assert event["duration_ms"] >= 0
        assert record.exc_info is None
    assert secret not in caplog.text
    assert any(json.loads(r.message)["route_template"] == "<unmatched>" for r in records)
    assert any(json.loads(r.message)["status"] == 500 for r in records)
    errors = [r for r in caplog.records if r.name == "dossiermd.errors"]
    assert len(errors) == 1
    assert errors[0].levelno == logging.ERROR
    assert "ValueError" in errors[0].getMessage()
    assert f"{Path(__file__)}:" in errors[0].getMessage()
    assert " in boom" in errors[0].getMessage()
    assert errors[0].exc_info is None


def test_deployed_logging_emits_access_events_to_stderr():
    result = subprocess.run(  # noqa: S603 — fixed interpreter and test script
        [
            sys.executable,
            "-c",
            "import asyncio\n"
            "from uvicorn import Config\n"
            "Config('app.main:app').configure_logging()\n"
            "import logging\n"
            "logging.getLogger().addHandler(logging.StreamHandler())\n"
            "from app.main import create_app\n"
            "from httpx import ASGITransport, AsyncClient\n"
            "async def request():\n"
            "    async with AsyncClient(transport=ASGITransport(app=create_app()), "
            "base_url='http://t') as client:\n"
            "        await client.get('/healthz')\n"
            "asyncio.run(request())\n",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    events = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
    assert len(events) == 1
    assert events[0]["route_template"] == "/healthz"


def test_every_server_launcher_disables_raw_access_logs():
    launchers = {
        path
        for pattern in (
            "**/Dockerfile*",
            "**/*compose*.yml",
            "**/*compose*.yaml",
            "**/Procfile*",
            "**/*.service",
        )
        for path in Path().glob(pattern)
        if not {"node_modules", ".git", ".worktrees"}.intersection(path.parts) and path.is_file()
    }
    # A launch names the ASGI target ("uvicorn app.main:app", ["uvicorn", "ai.main:app", ...]);
    # a line that only mentions the package (a dependency list, an import check) is not one.
    launch = re.compile(r"\buvicorn\b[\"',\s]+[\w.]+:\w+")
    commands = [
        (path, line)
        for path in sorted(launchers)
        for line in path.read_text().splitlines()
        if launch.search(line) and not line.lstrip().startswith("#")
    ]
    launched = {str(path) for path, _ in commands}
    # The hosted launchers and the edge configs are checked by the hosted suite.
    assert {"Dockerfile", "ai/Dockerfile", "kms/Dockerfile"} <= launched, launched
    for path, command in commands:
        assert "--no-access-log" in command, f"{path}: {command}"
        assert "--no-proxy-headers" in command, path


async def test_mounted_routes_keep_only_registered_template_prefixes(caplog):
    from fastapi import FastAPI

    app = create_app()
    child = FastAPI()

    @child.get("/item/{token}")
    async def item(token: str):
        return {"ok": True}

    app.mount("/__mount/{group}", child)
    secret = "mount-" + uuid4().hex
    with caplog.at_level(logging.INFO, logger="dossiermd.access"):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            await client.get(f"/__mount/{secret}/item/{secret}")
            await client.get(f"/__mount/{secret}/unmatched/{secret}")
    events = [json.loads(r.getMessage()) for r in caplog.records if r.name == "dossiermd.access"]
    assert [event["route_template"] for event in events] == [
        "/__mount/{group}/item/{token}",
        "<unmatched>",
    ]
    assert secret not in caplog.text


def test_script_workflow_and_operator_launchers_disable_peer_rewriting():
    """The hosted operator documents are checked by the hosted suite."""
    paths = [
        *Path(".github/workflows").glob("*.y*ml"),
        *map(
            Path,
            (
                "README.md",
                "AGENTS.md",
                "CLAUDE.md",
            ),
        ),
    ]
    starts = [
        (path, line)
        for path in paths
        for line in path.read_text().splitlines()
        if re.search(r"\buvicorn [\w.]+:app\b", line)
    ]
    assert starts
    for path, line in starts:
        assert "--no-proxy-headers" in line, path
        assert "--no-access-log" in line, path


def test_compose_services_inherit_the_hardened_image_command():
    """The hosted platform's services are checked by the hosted suite."""
    import yaml

    class ComposeLoader(yaml.SafeLoader):
        """Compose's merge tags (``!override``, ``!reset``) keep their plain value."""

    for tag in ("!override", "!reset"):
        ComposeLoader.add_constructor(
            tag,
            lambda loader, node: (
                loader.construct_sequence(node)
                if isinstance(node, yaml.SequenceNode)
                else loader.construct_mapping(node)
                if isinstance(node, yaml.MappingNode)
                else loader.construct_scalar(node)
            ),
        )

    base = yaml.safe_load(Path("docker-compose.yml").read_text())
    for name in ("api", "ai", "kms"):
        assert "command" not in base["services"][name], name
    for path in Path().rglob("*compose*.y*ml"):
        if "node_modules" in path.parts:
            continue
        spec = yaml.load(path.read_text(), Loader=ComposeLoader)  # noqa: S506 — SafeLoader subclass
        for name, service in spec.get("services", {}).items():
            if name in ("api", "ai", "kms"):
                if (path.as_posix(), name) == ("web/e2e/docker-compose.clinical.yml", "api"):
                    # The isolated clinical stack runs the test-only clinical_server:app.
                    # Its one reviewed override keeps every hardening flag of the image command.
                    command = service["command"]
                    assert command[:2] == ["uvicorn", "clinical_server:app"], command
                    for flag in ("--no-access-log", "--no-server-header", "--no-proxy-headers"):
                        assert flag in command, (str(path), flag)
                    continue
                assert "command" not in service, (str(path), name)
                # Overrides/extends inherit the base image command as well.


# The URL-free diagnostic boundary beyond the access event itself.
ACCESS_FIELDS = {
    "method",
    "route_template",
    "status",
    "duration_ms",
    "request_id",
    "started_at_utc",
    "finished_at_utc",
    "content_type",
    "query_shape",
}


def assert_private_events(records, sentinel):
    events = [json.loads(r.getMessage()) for r in records if r.name == "dossiermd.access"]
    assert events
    for event in events:
        assert set(event) == ACCESS_FIELDS
        assert sentinel not in json.dumps(event)
        assert "?" not in event["route_template"]
    assert all(sentinel not in r.getMessage() for r in records)
    assert all(r.exc_info is None and r.exc_text is None for r in records)
    return events


async def test_legacy_templates_methods_validation_and_failures_stay_private(caplog):
    from fastapi import Request
    from fastapi.responses import StreamingResponse

    app = create_app()
    secret = "P05SENTINEL" + uuid4().hex

    class RequestBearingError(RuntimeError):
        def __init__(self, request):
            super().__init__(f"{request.url} {request.headers.get('x-share-password')}")
            self.request = request

    @app.post("/__privacy/request/{token}")
    async def request_bearing(token: str, request: Request):
        raise RequestBearingError(request)

    @app.post("/__privacy/group/{token}")
    async def grouped(token: str):
        raise ExceptionGroup(
            secret, [ValueError(secret), ExceptionGroup(secret, [KeyError(secret)])]
        )

    @app.post("/__privacy/number")
    async def number(body: dict[str, int]):
        return body

    @app.get("/__privacy/stream/{token}")
    async def stream(token: str):
        async def chunks():
            yield b"first"
            raise ValueError(secret)

        return StreamingResponse(chunks(), media_type="text/plain")

    headers = {"x-share-password": secret, "authorization": secret, "referer": secret}
    with caplog.at_level(logging.INFO):
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t"
        ) as client:
            # Legacy capability templates stay registered during the dual-read release.
            await client.get(f"/shared/report/{secret}", params={"pw": secret}, headers=headers)
            await client.get(f"/shared/{secret}/meta", headers=headers)
            await client.get(f"/invitations/lookup?token={secret}")
            await client.request("PROPFIND", f"/shared/{secret}", headers=headers)
            await client.get(f"/unknown/%2F{secret}%3Ftoken%3D{secret}")
            await client.post("/__privacy/number", json={"n": secret}, headers=headers)
            await client.post(f"/__privacy/request/{secret}", content=secret, headers=headers)
            await client.post(f"/__privacy/group/{secret}", headers=headers)
            try:
                await client.get(f"/__privacy/stream/{secret}")
            except Exception as exc:  # noqa: BLE001 — the transport may surface the cut stream
                assert secret not in repr(type(exc))
    events = assert_private_events(caplog.records, secret)
    assert secret not in caplog.text
    templates = {event["route_template"] for event in events}
    assert {
        "/shared/report/{token}",
        "/shared/{token}/meta",
        "/invitations/lookup",
        "/__privacy/request/{token}",
        "/__privacy/stream/{token}",
        "<unmatched>",
    } <= templates
    assert any(event["method"] == "OTHER" for event in events)
    errors = [r.getMessage() for r in caplog.records if r.name == "dossiermd.errors"]
    assert any("RequestBearingError" in message for message in errors)
    assert any(
        "ExceptionGroup[ValueError, ExceptionGroup[KeyError]]" in message for message in errors
    )
    # The stream failed after its headers: the boundary records the class, never the text.
    assert any(" in chunks" in message and "ValueError" in message for message in errors)


def test_output_filter_rewrites_exception_records_before_formatting():
    import io

    import httpx
    from starlette.requests import Request as StarletteRequest

    from app.observability.private_logging import PrivateDiagnosticsFilter

    secret = "FILTERSENTINEL" + uuid4().hex
    stream = io.StringIO()
    output = logging.StreamHandler(stream)
    output.addFilter(PrivateDiagnosticsFilter())
    output.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    seen = []

    class Keep(logging.Handler):
        def emit(self, record):
            seen.append(record)

    logger = logging.getLogger("tests.private_logging." + uuid4().hex)
    logger.propagate = False
    logger.addHandler(output)
    logger.addHandler(Keep())
    request = StarletteRequest(
        {
            "type": "http",
            "method": "GET",
            "path": f"/shared/{secret}",
            "query_string": f"token={secret}".encode(),
            "headers": [(b"x-share-password", secret.encode())],
        }
    )
    try:
        raise ExceptionGroup(secret, [ValueError(secret), KeyError(secret)])
    except ExceptionGroup:
        logger.exception("failed request=%s url=%s", request, httpx.URL(f"https://x/{secret}"))
    logger.warning(ValueError(secret))
    logger.error("plain failure %(error)s", {"error": RuntimeError(secret)})
    logger.warning("stack", stack_info=True)
    text = stream.getvalue()
    assert secret not in text
    assert "Traceback" not in text and "Stack (most recent call last)" not in text
    assert "ExceptionGroup[ValueError, KeyError] frames=" in text
    assert "request=<Request> url=<URL>" in text
    assert "WARNING ValueError" in text and "plain failure RuntimeError" in text
    # Other handlers (for example a test capture) still receive the original record.
    assert seen[0].exc_info is not None


def test_a_rotating_file_handler_gets_the_private_filter(tmp_path):
    """A self-hoster's own logging config often uses the rotating or watched file handlers,
    which are subclasses of the plain ones."""
    from logging.handlers import RotatingFileHandler, WatchedFileHandler

    from app.observability.private_logging import PrivateDiagnosticsFilter, install_private_logging

    root = logging.getLogger()
    rotating = RotatingFileHandler(tmp_path / "a.log")
    watched = WatchedFileHandler(tmp_path / "b.log")
    root.addHandler(rotating)
    root.addHandler(watched)
    try:
        install_private_logging()
        for handler in (rotating, watched):
            assert any(isinstance(f, PrivateDiagnosticsFilter) for f in handler.filters)
    finally:
        root.removeHandler(rotating)
        root.removeHandler(watched)
        rotating.close()
        watched.close()


def test_dependency_url_and_sql_emitters_are_disabled_on_every_output_handler():
    from app.observability.private_logging import PrivateDiagnosticsFilter

    root = logging.getLogger()
    plain = logging.StreamHandler()
    root.addHandler(plain)
    try:
        create_app()
        for name in ("uvicorn.access", "httpx", "httpcore"):
            assert logging.getLogger(name).disabled
        for name in ("sqlalchemy.engine", "sqlalchemy.engine.Engine", "sqlalchemy.pool"):
            assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING
        access = logging.getLogger("dossiermd.access")
        outputs = [h for h in access.handlers if type(h) is logging.StreamHandler]
        assert outputs
        for handler in (plain, *outputs):
            assert any(isinstance(f, PrivateDiagnosticsFilter) for f in handler.filters)
    finally:
        root.removeHandler(plain)


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_real_uvicorn_process_emits_only_private_diagnostics(tmp_path):
    import os
    import time

    import httpx

    secret = "UVICORNSENTINEL" + uuid4().hex
    port = _free_port()
    # The same hardened flags every launcher must carry, on the real uvicorn CLI.
    argv = [
        sys.executable,
        "-m",
        "uvicorn",
        "tests.private_logging_app:create",
        "--factory",
        "--lifespan",
        "off",
        "--no-access-log",
        "--no-proxy-headers",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    log = (tmp_path / "uvicorn.log").open("w")
    process = subprocess.Popen(  # noqa: S603 — fixed interpreter and literal argv
        argv,
        # A file, not a pipe: an unread pipe fills and blocks the server's log writes.
        stdout=log,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, "DM_PRIVATE_LOG_SENTINEL": secret},
    )
    try:
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 60
        while True:
            try:
                httpx.get(base + "/__ready", timeout=1)
                break
            except httpx.TransportError:
                assert process.poll() is None, "uvicorn exited before serving"
                assert time.monotonic() < deadline, "uvicorn did not start"
                time.sleep(0.2)
        headers = {"x-share-password": secret, "authorization": secret, "referer": secret}
        with httpx.Client(base_url=base, timeout=10) as client:
            client.get(f"/shared/report/{secret}", params={"token": secret}, headers=headers)
            client.request("PROPFIND", f"/shared/{secret}", headers=headers)
            client.post(f"/__privacy/request/{secret}", content=secret, headers=headers)
            client.post(f"/__privacy/group/{secret}", headers=headers)
            try:
                client.get(f"/__privacy/stream/{secret}")
            except httpx.HTTPError:
                pass  # the server cut the stream after its headers
    finally:
        process.terminate()
        process.communicate(timeout=30)
        log.close()
    output = (tmp_path / "uvicorn.log").read_text()
    assert secret not in output
    assert "Traceback" not in output
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    assert len(events) >= 6
    for event in events:
        assert set(event) == ACCESS_FIELDS
    assert {"/shared/report/{token}", "/__privacy/request/{token}"} <= {
        event["route_template"] for event in events
    }
    assert "RequestBearingError" in output
    assert "ExceptionGroup[ValueError, ExceptionGroup[KeyError]]" in output


def test_handlerless_app_loggers_never_reach_the_unfiltered_last_resort():
    """An ``app.*`` logger with no handler anywhere in its hierarchy is written by
    ``logging.lastResort`` (a private ``_StderrHandler``), which no ``_OUTPUT_HANDLERS``
    exact-type check matched. A raw capability token in exception text, in a logged
    exception argument or in a request object must still never reach stderr."""
    import os

    secret = "LASTRESORTSENTINEL" + uuid4().hex
    script = (
        "import logging, os\n"
        "from uvicorn import Config\n"
        # The deployed shape: uvicorn configures only its own loggers; root has none.
        "Config('app.main:app').configure_logging()\n"
        "from app.main import create_app\n"
        "create_app()\n"
        "assert not logging.getLogger().handlers\n"
        "from starlette.requests import Request\n"
        "secret = os.environ['DM_PRIVATE_LOG_SENTINEL']\n"
        "request = Request({'type': 'http', 'method': 'POST', 'path': '/capabilities/open',"
        " 'query_string': ('token=' + secret).encode(), 'headers': []})\n"
        "log = logging.getLogger('app.services.capabilities')\n"
        "assert not log.handlers\n"
        "try:\n"
        "    raise ValueError('token=' + secret)\n"
        "except ValueError as exc:\n"
        "    log.exception('open failed')\n"
        "    log.error('open failed %s for %s', exc, request)\n"
        "detached = logging.getLogger('app.detached')\n"
        "detached.propagate = False\n"
        "try:\n"
        "    raise ExceptionGroup(secret, [KeyError(secret)])\n"
        "except ExceptionGroup:\n"
        "    detached.critical('detached failure', stack_info=True, exc_info=True)\n"
    )
    result = subprocess.run(  # noqa: S603 — fixed interpreter and test script
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "DM_PRIVATE_LOG_SENTINEL": secret},
    )
    assert result.returncode == 0, result.stderr[-2000:]
    output = result.stdout + result.stderr
    assert secret not in output
    assert "Traceback" not in output and "Stack (most recent call last)" not in output
    # The records still arrive, as class names and frame locations.
    assert "open failed error=ValueError frames=" in output
    assert "open failed ValueError for <Request>" in output
    assert "detached failure error=ExceptionGroup[KeyError] frames=" in output


def test_arq_configured_worker_logging_keeps_exception_text_out():
    import os

    secret = "WORKERSENTINEL" + uuid4().hex
    script = (
        "import logging, logging.config, os\n"
        "import app.worker.main\n"
        "from arq.logs import default_log_config\n"
        "logging.config.dictConfig(default_log_config(False))\n"
        "from app.observability.private_logging import install_private_logging\n"
        "install_private_logging()\n"
        "secret = os.environ['DM_PRIVATE_LOG_SENTINEL']\n"
        "log = logging.getLogger('arq.worker')\n"
        "try:\n"
        "    raise ValueError(secret)\n"
        "except ValueError as e:\n"
        "    log.exception('%6.2fs ! %s failed, %s: %s', 1.0, 'job:digest', 'ValueError', e)\n"
        "try:\n"
        "    raise ExceptionGroup(secret, [KeyError(secret)])\n"
        "except ExceptionGroup:\n"
        "    logging.getLogger('arq.jobs').exception('digest failed family=%s', 'fid')\n"
    )
    result = subprocess.run(  # noqa: S603 — fixed interpreter and test script
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "DM_PRIVATE_LOG_SENTINEL": secret},
    )
    assert result.returncode == 0, result.stderr[-2000:]
    output = result.stdout + result.stderr
    assert secret not in output
    assert "Traceback" not in output
    assert "job:digest failed, ValueError: ValueError error=ValueError frames=" in output
    assert "digest failed family=fid error=ExceptionGroup[KeyError] frames=" in output


async def test_worker_startup_installs_private_logging_before_dependencies(monkeypatch):
    import app.worker.main as worker

    class Installed(Exception):
        pass

    def install():
        raise Installed

    def forbidden():
        raise AssertionError("dependency start-up ran before private logging")

    monkeypatch.setattr(worker, "install_private_logging", install)
    monkeypatch.setattr("app.process_guard.assert_parent_protected", forbidden)
    with pytest.raises(Installed):
        await worker.on_startup({})


# --- The one-use SSE ticket never enters a diagnostic stream ---------------------


def assert_sse_sentinel_absent(sentinel, outputs):
    from urllib.parse import quote

    __tracebackhide__ = True
    encoded = "".join(f"%{ord(char):02X}" for char in sentinel)
    variants = {sentinel, encoded, encoded.lower(), quote(encoded, safe="")}
    leaked = any(value in output for value in variants for output in outputs)
    assert not leaked, "SSE capability entered a diagnostic stream"


def _sse_sentinel() -> str:
    import base64
    import secrets

    # A canonical ticket shape, so the admission path reaches its lookup and store.
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")


def _sse_requests(sentinel):
    from urllib.parse import quote

    encoded = "".join(f"%{ord(char):02X}" for char in sentinel)
    headers = {"referer": f"https://app.test/?ticket={sentinel}", "x-request-id": sentinel}
    return [
        f"/events?ticket={sentinel}",
        f"/events?ticket={encoded}",
        f"/events?ticket={quote(encoded, safe='')}",
        f"/events?ticket={sentinel}&ticket={sentinel}",
        f"/events?token={sentinel}",
        f"/events?ticket={sentinel}&token={sentinel}",
        f"/events?ticket={sentinel[:42]}",
    ], headers


async def test_sse_ticket_sentinels_stay_out_of_application_logs(caplog):
    """Refusals, a missing Redis and an unreachable store: only template access events."""
    app = create_app()
    sentinel = _sse_sentinel()
    paths, headers = _sse_requests(sentinel)
    with caplog.at_level(logging.DEBUG):
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://t"
        ) as client:
            for path in paths:
                await client.get(path, headers=headers)
            # Redis present: the canonical ticket reaches the (unconfigured) store -> 503.
            app.state.redis = object()
            for path in paths:
                response = await client.get(path, headers=headers)
                assert response.status_code in (401, 503)
                assert_sse_sentinel_absent(sentinel, [response.text])
    events = assert_private_events(
        [r for r in caplog.records if r.name == "dossiermd.access"], sentinel
    )
    assert {event["route_template"] for event in events} == {"/events"}
    assert_sse_sentinel_absent(sentinel, [caplog.text, *(r.getMessage() for r in caplog.records)])


def test_real_uvicorn_keeps_sse_ticket_sentinels_out_of_its_output(tmp_path):
    import os
    import time

    import httpx

    sentinel = _sse_sentinel()
    port = _free_port()
    argv = [
        sys.executable,
        "-m",
        "uvicorn",
        "tests.private_logging_app:create",
        "--factory",
        "--lifespan",
        "off",
        "--no-access-log",
        "--no-proxy-headers",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
    ]
    log = (tmp_path / "uvicorn.log").open("w")
    process = subprocess.Popen(  # noqa: S603 — fixed interpreter and literal argv
        argv,
        stdout=log,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, "DM_PRIVATE_LOG_SENTINEL": "UNUSED" + uuid4().hex},
    )
    try:
        base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 60
        while True:
            try:
                httpx.get(base + "/__ready", timeout=1)
                break
            except httpx.TransportError:
                assert process.poll() is None, "uvicorn exited before serving"
                assert time.monotonic() < deadline, "uvicorn did not start"
                time.sleep(0.2)
        paths, headers = _sse_requests(sentinel)
        with httpx.Client(base_url=base, timeout=10) as client:
            for path in paths:
                assert client.get(path, headers=headers).status_code in (401, 503)
    finally:
        process.terminate()
        process.communicate(timeout=30)
        log.close()
    output = (tmp_path / "uvicorn.log").read_text()
    assert_sse_sentinel_absent(sentinel, [output])
    assert "Traceback" not in output
    events = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    assert len(events) >= len(paths)
    assert {event["route_template"] for event in events} >= {"/events"}
