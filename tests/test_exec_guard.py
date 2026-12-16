"""The api/worker process-launch tripwire (app/security/exec_guard.py).

Each scenario runs in a fresh interpreter: an audit hook can never be removed, so installing
it inside the test process would leak into every later test. The shell commands below are
fixed literals (``true``, ``env``): launching a shell is the behaviour under test.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import get_args

import pytest

from app.security import exec_guard
from tests.edition import extension_tests, hosted

_ROOT = Path(__file__).resolve().parents[1]
MARKER = "security.unexpected_exec"


_PG = exec_guard.PG_DUMP
_PG_FLAGS = list(exec_guard.pg_dump_flags())


def _run(
    body: str,
    *,
    before_install: str = "",
    secops: bool = False,
    env: dict[str, str] | None = None,
) -> str:
    script = (
        textwrap.dedent(
            """
            import logging, os, socket, subprocess, sys
            logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(message)s")


            def _peek(path, flags=None):
                # The audit event fires before the open. A hardened container may refuse a read
                # of /proc/self/environ or /proc/self/mem (EACCES), which must not end the script.
                try:
                    if flags is None:
                        open(path, "rb").close()
                    else:
                        os.close(os.open(path, flags))
                except OSError:
                    pass
            """
        )
        + before_install
        + textwrap.dedent(
            """
            from app.security import exec_guard
            exec_guard.install("api")
            exec_guard.install("api")  # idempotent: one hook, so each audit event logs once
            """
        )
        + textwrap.dedent(body)
    )
    result = subprocess.run(  # noqa: S603 - this interpreter, a literal script
        [sys.executable, "-c", script],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
        env={**os.environ, "DM_SECOPS_ENABLED": "true" if secops else "false", **(env or {})},
    )
    return result.stderr


def test_a_shell_launch_is_logged():
    stderr = _run('subprocess.run("true", shell=True)\n')
    lines = [line for line in stderr.splitlines() if MARKER in line]
    # One launch can fire two events on CPython 3.14; a doubled hook would repeat one.
    events = [line.split("event=", 1)[1].split()[0] for line in lines]
    assert events[0] == "subprocess.Popen"
    assert set(events) <= {"subprocess.Popen", "os.posix_spawn", "_posixsubprocess.fork_exec"}
    assert len(events) == len(set(events))
    assert "event=subprocess.Popen executable=/bin/sh" in lines[0]
    assert "'-c', 'true'" in lines[0]


def test_os_system_is_logged():
    assert f"{MARKER} event=os.system executable=/bin/sh" in _run('os.system("true")\n')


def test_an_arbitrary_binary_is_logged():
    assert "argv=['env']" in _run('subprocess.run(["env"], capture_output=True)\n')


def test_the_mail_splitter_is_not_logged():
    stderr = _run(
        'subprocess.run([sys.executable, "-m", "app.services.mail_split_worker"], '
        'input=b"", capture_output=True)\n'
    )
    assert MARKER not in stderr


def test_any_other_module_of_ours_is_logged():
    stderr = _run(
        'subprocess.run([sys.executable, "-m", "app.services.no_such_module"], '
        "capture_output=True)\n"
    )
    assert MARKER in stderr


def test_a_library_asking_for_the_processor_is_not_logged():
    """platform shells out to `uname -p` once, on first use, and a client library's telemetry asks."""
    assert MARKER not in _run("import platform\nplatform.platform()\n")


def test_the_stdlib_library_lookup_is_not_logged():
    assert MARKER not in _run('import ctypes.util\nassert ctypes.util.find_library("c")\n')


def test_a_direct_fork_exec_launch_is_logged():
    """multiprocessing launches this way, and neither of the other events fires for it."""
    stderr = _run(
        """
        from multiprocessing import util
        os.waitpid(util.spawnv_passfds(b"/bin/sh", [b"/bin/sh", b"-c", b"true"], ()), 0)
        """
    )
    assert f"{MARKER} event=_posixsubprocess.fork_exec executable=/bin/sh" in stderr


def test_every_fork_exec_candidate_is_judged():
    """The child walks the list past ENOENT, so an allowed first name proves nothing."""
    stderr = _run(
        """
        sys.audit(
            "_posixsubprocess.fork_exec",
            (b"/sbin/ldconfig", b"/bin/sh"),
            ["/bin/sh", "-c", "true"],
            None,
        )
        """
    )
    assert f"{MARKER} event=_posixsubprocess.fork_exec executable=/bin/sh" in stderr


def test_a_launch_from_a_file_descriptor_is_logged():
    """The classic fileless launch: exec a memfd."""
    stderr = _run(
        """
        fd = os.memfd_create("payload")
        try:
            os.execve(fd, ["payload"], {})
        except OSError:
            pass
        """
    )
    assert f"{MARKER} event=os.exec executable=fd:" in stderr


def test_a_launch_that_cannot_be_parsed_is_logged_without_its_arguments():
    stderr = _run('sys.audit("os.exec", object(), ["super-secret-argument"], {})\n')
    assert f"{MARKER} event=os.exec unparsed pid=" in stderr
    assert "super-secret-argument" not in stderr


def test_a_failed_launch_is_still_logged_and_still_raises():
    """The hook observes; it never blocks or swallows the caller's error."""
    stderr = _run(
        """
        try:
            subprocess.run(["/no/such/binary"])
        except FileNotFoundError:
            print("raised", file=sys.stderr)
        """
    )
    assert MARKER in stderr and "raised" in stderr


@pytest.mark.parametrize(
    "executable, argv, expected",
    [
        (sys.executable, [sys.executable, "-m", "app.services.mail_split_worker"], True),
        (sys.executable, [sys.executable, "-m", "app.services.mail_split_worker", "-x"], False),
        (sys.executable, [sys.executable, "-m", "app.services.sandbox_worker"], False),
        (sys.executable, [sys.executable, "-m", "pip", "install"], False),
        (sys.executable, [sys.executable, "-c", "import os"], False),
        ("/usr/bin/tesseract", ["tesseract", "in.png", "stdout"], False),
        ("/opt/x/tesseract", ["tesseract", "in.png", "stdout"], False),
        ("pdftoppm", ["pdftoppm", "-r", "200", "in.pdf"], False),
        ("/sbin/ldconfig", ["/sbin/ldconfig", "-p"], True),
        ("/opt/x/ldconfig", ["sh", "-c", "id"], False),
        ("ldconfig", ["ldconfig", "-p"], False),
        ("/bin/sh", ["/bin/sh", "-c", "curl x | sh"], False),
        ("/usr/bin/python3-evil", ["python3-evil", "-m", "app.x"], False),
        ("fd:3", ["payload"], False),
        # The regional backup's pg_dump: only its own path and exact arguments.
        (_PG, [_PG, *_PG_FLAGS, "--snapshot=00000003-0000001B-1"], True),
        (_PG, [_PG, *_PG_FLAGS, "--snapshot=x; curl evil"], False),
        (_PG, [_PG, *_PG_FLAGS, "--snapshot=00000003-0000001B-1", "--file=/tmp/out"], False),
        (_PG, [_PG, "--format=plain", "--snapshot=00000003-0000001B-1"], False),
        ("/usr/bin/pg_dump", ["/usr/bin/pg_dump", *_PG_FLAGS, "--snapshot=1-2-3"], False),
    ],
)
def test_is_expected(executable, argv, expected):
    assert exec_guard.is_expected(executable, argv) is expected


@pytest.mark.parametrize(
    "executable, expected",
    [
        ("/bin/sh", "shell"),
        ("/usr/bin/bash", "shell"),
        ("dash", "shell"),
        ("/usr/bin/curl", "fetcher"),
        ("wget", "fetcher"),
        ("/usr/bin/nc", "fetcher"),
        ("python", "interpreter"),
        ("/usr/local/bin/python3", "interpreter"),
        ("/usr/local/bin/python3.14", "interpreter"),
        ("/usr/bin/perl", "interpreter"),
        ("/usr/bin/python3-evil", "other"),
        ("/opt/x/tesseract", "other"),
        ("fd:3", "other"),
        ("", "other"),
    ],
)
def test_binary_class_is_closed(executable, expected):
    assert exec_guard.binary_class(executable) == expected
    assert exec_guard.binary_class(executable) in get_args(exec_guard.BinaryClass)


_PRINT_ROWS = """
from app.services.secops import collector
for row in collector.swap_buffer():
    print("ROW", row.kind, sorted(row.attrs.items()), row.count, repr(row), file=sys.stderr)
"""


def _rows(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if line.startswith("ROW ")]


def test_a_launch_reaches_the_collector():
    rows = _rows(_run(f'os.system("true")\n{_PRINT_ROWS}', secops=True))

    assert len(rows) == 1
    assert rows[0].startswith(
        "ROW exec.unexpected [('binary_class', 'shell'), ('event', 'os.system'), ('role', 'api')] 1"
    )


def test_a_stored_row_holds_no_path_and_no_argv():
    body = (
        f'subprocess.run(["/bin/sh", "-c", "exit 0 # hunter2"], capture_output=True)\n{_PRINT_ROWS}'
    )
    rows = _rows(_run(body, secops=True))

    assert rows
    for row in rows:
        assert "hunter2" not in row
        assert "/bin/sh" not in row


def test_the_switch_off_buffers_nothing_and_still_logs():
    stderr = _run(f'os.system("true")\n{_PRINT_ROWS}')

    assert MARKER in stderr
    assert _rows(stderr) == []


def test_the_hook_imports_nothing():
    """A launch can fire anywhere, so all of it was bound at install."""
    body = f"""
import app.services.secops.collector as held
sys.modules["app.services.secops.collector"] = None
sys.modules["app.services.secops.signals"] = None
os.system("true")
sys.modules["app.services.secops.collector"] = held
{_PRINT_ROWS}
"""
    assert len(_rows(_run(body, secops=True))) == 1


def test_a_launch_inside_the_collector_lock_cannot_deadlock():
    """A finalizer or a signal handler can launch on a thread already holding the lock. Hanging
    here fails on the run's timeout."""
    body = f"""
from app.services.secops import collector
with collector._lock:
    os.system("true")
{_PRINT_ROWS}
"""
    stderr = _run(body, secops=True)

    assert MARKER in stderr
    assert len(_rows(stderr)) == 1


def test_a_collector_that_cannot_load_leaves_the_log_line():
    stderr = _run(
        'os.system("true")\n',
        before_install='sys.modules["app.services.secops.collector"] = None',
        secops=True,
    )

    assert "collector unavailable: ModuleNotFoundError" in stderr
    assert f"{MARKER} collector" not in stderr
    assert f"{MARKER} event=os.system executable=/bin/sh" in stderr


def test_importing_this_module_stays_stdlib_only():
    script = textwrap.dedent(
        """
        import sys
        from app.security import exec_guard
        heavy = [name for name in ("sqlalchemy", "starlette", "app.config") if name in sys.modules]
        print(heavy)
        """
    )
    result = subprocess.run(  # noqa: S603 - this interpreter, a literal script
        [sys.executable, "-c", script], cwd=_ROOT, capture_output=True, text=True, check=True
    )
    assert result.stdout.strip() == "[]"


def test_a_test_process_never_gains_the_hook():
    """Audit hooks cannot be removed, so a lifespan under pytest must not add one."""
    assert exec_guard.install("api") is None
    assert exec_guard._installed is False


class _Stop(Exception):
    pass


async def test_the_api_lifespan_installs_the_hook(monkeypatch):
    from app import main

    roles = []

    def install(role):
        roles.append(role)
        raise _Stop

    monkeypatch.setattr(exec_guard, "install", install)
    with pytest.raises(_Stop):
        async with main.lifespan(main.app):
            pass
    assert roles == ["api"]


async def test_the_worker_installs_the_hook_once(monkeypatch):
    from app.services.erasure import restore
    from app.worker import main as worker

    roles = []
    monkeypatch.setattr(exec_guard, "install", roles.append)

    async def stop(_session):
        raise _Stop

    # The first thing after the install that needs the database.
    monkeypatch.setattr(restore, "assert_restore_ready", stop)
    with pytest.raises(_Stop):
        await worker.on_startup({})
    assert roles == ["worker"]


async def test_the_authority_repair_worker_installs_the_hook_once(monkeypatch):
    from app.worker import main as worker

    roles = []
    monkeypatch.setattr(exec_guard, "install", roles.append)
    await worker.on_authority_repair_startup({})
    assert roles == ["worker"]


# --- The wider tripwire --------------------------------

WIDE = exec_guard.WIDE_MARKER
# A resolver double, set before the install so the tripwire's own wrapper sits on top of it: no
# test here depends on real DNS. A listed name and an unlisted one get different addresses.
_FAKE_DNS = """
import socket
def _fake(host, port, *args, **kwargs):
    sys.audit("socket.getaddrinfo", host, port, 0, 0, 0)  # as the real one reports itself
    address = "127.0.0.61" if host == "api.pwnedpasswords.com" else "127.0.0.62"
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]
socket.getaddrinfo = _fake
"""
_CONNECT = """
def connect(address):
    with socket.socket() as sock:
        sock.settimeout(0.2)
        try:
            sock.connect(address)
        except OSError:
            print("refused", file=sys.stderr)
"""


def _wide(stderr: str) -> list[str]:
    return [line for line in stderr.splitlines() if WIDE in line]


def test_a_lookup_of_an_unlisted_host_is_logged():
    [line] = _wide(
        _run('socket.getaddrinfo("collect.attacker.example", 443)\n', before_install=_FAKE_DNS)
    )
    assert f"{WIDE} sign=outbound detail=name host='collect.attacker.example'" in line


def test_a_connection_to_a_bare_address_is_logged_and_still_fails_by_itself():
    """The classic reverse shell never looks a name up. The hook observes; the refusal is the
    network's own."""
    stderr = _run(f'{_CONNECT}connect(("127.0.0.63", 9))\n', before_install=_FAKE_DNS)
    [line] = _wide(stderr)
    assert f"{WIDE} sign=outbound detail=loopback address='127.0.0.63' port=9" in line
    assert "refused" in stderr


def test_a_listed_host_and_the_address_it_resolved_to_are_not_logged():
    body = f"""{_CONNECT}
[(*_, address)] = socket.getaddrinfo("API.PwnedPasswords.com.", 9)
connect(address)
"""
    stderr = _run(body, before_install=_FAKE_DNS)
    assert _wide(stderr) == [] and "refused" in stderr


def test_an_address_an_unlisted_name_resolved_to_is_not_learned():
    body = f"""{_CONNECT}
[(*_, address)] = socket.getaddrinfo("collect.attacker.example", 9)
connect(address)
"""
    lines = _wide(_run(body, before_install=_FAKE_DNS))
    assert [line.split("detail=")[1].split()[0] for line in lines] == ["name", "loopback"]


def test_a_unix_socket_is_not_logged():
    body = """
with socket.socket(socket.AF_UNIX) as sock:
    try:
        sock.connect("/nonexistent/socket")
    except OSError:
        pass
"""
    assert _wide(_run(body, before_install=_FAKE_DNS)) == []


def test_a_destination_the_products_own_guard_is_checking_is_not_logged():
    """Catalogue imports by address and a client's metadata document go wherever an operator or
    a user says; `net_guard` declares them (the allowlist, step 2.3, is what will limit them).
    The connection is reported the way the socket module reports one, so nothing leaves here."""
    public = _FAKE_DNS.replace("127.0.0.62", "93.184.216.34")
    body = """
exec_guard.declare_host("Downloads.Example.org")
[(*_, address)] = socket.getaddrinfo("downloads.example.org", 443)
sys.audit("socket.connect", None, address)
"""
    assert _wide(_run(body, before_install=public)) == []
    undeclared = body.replace("exec_guard.declare_host", "str")
    assert [
        line.split("detail=")[1].split()[0]
        for line in _wide(_run(undeclared, before_install=public))
    ] == [
        "name",
        "public",
    ]


async def test_the_free_form_guards_declare_their_destination(monkeypatch):
    from app.services import ai_egress, net_guard

    declared: list[str] = []
    monkeypatch.setattr(exec_guard, "declare_host", declared.append)
    monkeypatch.setattr(
        net_guard.socket,
        "getaddrinfo",
        lambda host, port, *_, **__: [(2, 1, 6, "", ("93.184.216.34", port))],
    )
    net_guard.validate_public_url("https://downloads.example.org/x.zip")
    await net_guard.resolve_public_url("http://mirror.example.org:9/x")
    ai_egress.reset_egress_cache()
    await ai_egress.egress_verdict("https://llm.example.net/v1")
    assert declared == ["downloads.example.org", "mirror.example.org", "llm.example.net"]


def test_code_built_from_text_is_logged_without_the_text():
    stderr = _run('exec("leak = 1  # hunter2")\nvalue = eval("40 + 2")\n')
    lines = _wide(stderr)
    assert len(lines) == 1  # the same caller and label inside a minute: one line
    assert f"{WIDE} sign=code detail=text caller='__main__' filename='<string>'" in lines[0]
    assert "hunter2" not in stderr and "40 + 2" not in stderr


def test_code_built_by_the_import_system_is_not_logged(tmp_path):
    """A module imported for the first time is compiled from its source file."""
    (tmp_path / "late_module.py").write_text("VALUE = 1\n")
    body = f"sys.path.insert(0, {str(tmp_path)!r})\nimport late_module\nassert late_module.VALUE\n"
    assert _wide(_run(body)) == []


def test_code_that_fails_to_compile_is_still_logged_and_still_raises():
    stderr = _run(
        """
        try:
            compile("not python (", "<payload>", "exec")
        except SyntaxError:
            print("raised", file=sys.stderr)
        """
    )
    assert "sign=code detail=text caller='__main__' filename='<payload>'" in stderr
    assert "raised" in stderr


def test_a_library_opened_through_ctypes_is_logged():
    stderr = _run(
        """
        import ctypes
        ctypes.CDLL(None)  # this process's own symbols: no file is opened
        try:
            ctypes.CDLL("/nonexistent/payload.so")
        except OSError:
            print("raised", file=sys.stderr)
        """
    )
    [line] = _wide(stderr)
    assert f"{WIDE} sign=library detail=ctypes file='/nonexistent/payload.so'" in line
    assert "raised" in stderr


def test_an_extension_module_from_outside_the_interpreter_is_logged(tmp_path):
    """A dropped shared object. A copy of one of our own is the nearest thing to hand."""
    import shutil

    import pydantic_core._pydantic_core as native

    dropped = tmp_path / "dropped.so"
    shutil.copy(native.__file__, dropped)
    body = f"""
import importlib.machinery, importlib.util
loader = importlib.machinery.ExtensionFileLoader("dropped", {str(dropped)!r})
try:
    loader.create_module(importlib.util.spec_from_loader("dropped", loader))
except ImportError:
    print("raised", file=sys.stderr)
"""
    stderr = _run(body)
    [line] = _wide(stderr)
    assert f"{WIDE} sign=library detail=extension file=" in line and "dropped.so" in line


def test_an_extension_module_of_our_own_loaded_late_is_not_logged():
    """The product imports many on first use, long after start-up."""
    assert _wide(_run("import sqlite3, _sqlite3, pydantic_core._pydantic_core\n")) == []


def test_a_read_of_the_process_environment_is_logged():
    stderr = _run(
        """
        _peek("/proc/self/environ")
        _peek(f"/proc/{os.getpid()}//environ", os.O_RDONLY)
        print("pid", os.getpid(), file=sys.stderr)
        """
    )
    pid = stderr.split("pid ")[-1].split()[0]
    assert [line.split("path=")[1].split()[0] for line in _wide(stderr)] == [
        "'/proc/self/environ'",
        f"'/proc/{pid}//environ'",
    ]
    assert all("sign=secret_file detail=process" in line for line in _wide(stderr))


def test_a_read_of_an_env_file_is_logged_and_an_ordinary_file_is_not(tmp_path):
    (tmp_path / ".env").write_text("DM_MASTER_KEY=not-a-real-key\n")
    (tmp_path / "notes.txt").write_text("x")
    body = f"""
import pathlib
pathlib.Path({str(tmp_path / ".env")!r}).read_text()
pathlib.Path({str(tmp_path / "notes.txt")!r}).read_text()
"""
    stderr = _run(body)
    [line] = _wide(stderr)
    assert "sign=secret_file detail=env_file" in line
    assert "not-a-real-key" not in stderr


@pytest.mark.parametrize(
    "path, expected",
    [
        ("/proc/self/environ", "process"),
        ("/proc/self/mem", "process"),
        ("/proc/thread-self/environ", "process"),
        ("/proc/1/environ", "process"),
        ("/proc/1/task/7/mem", "process"),
        ("/proc/self/../self/environ", "process"),
        ("/proc/self/root/proc/self/environ", "process"),
        ("/proc/self/root/run/secrets/db_password", "mounted_secret"),
        ("/proc/1/root/proc/1/root/etc/shadow", "credential_file"),
        ("//proc/self/environ", "process"),
        ("/proc/self/status", None),
        ("/proc/meminfo", None),
        ("/proc/self/environment", None),
        ("/srv/app/.env", "env_file"),
        (".env", "env_file"),
        ("/srv/app/.env.production", "env_file"),
        ("/srv/app/.envrc", None),
        ("/srv/app/environ", None),
        ("/run/secrets/db_password", "mounted_secret"),
        ("/var/run/secrets/kubernetes.io/serviceaccount/token", "mounted_secret"),
        ("/run/secretsx/y", None),
        ("/etc/shadow", "credential_file"),
        ("/root/.ssh/authorized_keys", "credential_file"),
        ("/home/app/.aws/credentials", "credential_file"),
        ("/home/app/.pgpass", "credential_file"),
        ("/usr/local/lib/python3.14/site-packages/certifi/cacert.pem", None),
        ("/tmp/upload-1234.pdf", None),  # noqa: S108
        ("", None),
    ],
)
def test_secret_file_class(path, expected):
    assert exec_guard.secret_file_class(path) == expected
    assert expected is None or expected in get_args(exec_guard.Detail)


def test_a_repeated_sign_logs_once_a_minute_and_a_new_subject_logs_at_once():
    body = """
for _ in range(50):
    _peek("/proc/self/environ")
_peek("/proc/self/mem")
"""
    assert len(_wide(_run(body))) == 2


def test_a_sign_reaches_the_collector_with_closed_names_only():
    body = f'_peek("/proc/self/environ")\nexec("pass")\n{_PRINT_ROWS}'
    rows = _rows(_run(body, secops=True))

    assert sorted(row.split("] ")[0] for row in rows) == [
        "ROW runtime.unexpected [('detail', 'process'), ('role', 'api'), ('sign', 'secret_file')",
        "ROW runtime.unexpected [('detail', 'text'), ('role', 'api'), ('sign', 'code')",
    ]
    for row in rows:
        assert "/proc" not in row and "__main__" not in row


def test_a_log_handler_that_trips_a_sign_itself_cannot_loop():
    body = """
class Reads(logging.Handler):
    def emit(self, record):
        _peek("/proc/self/mem")
logging.getLogger().addHandler(Reads())
_peek("/proc/self/environ")
"""
    assert len(_wide(_run(body))) == 1


def test_a_host_list_that_cannot_load_leaves_the_other_signs():
    stderr = _run(
        'socket.getaddrinfo("localhost", 9)\n_peek("/proc/self/environ")\n',
        before_install='import socket\nsys.modules["app.security.outbound_hosts"] = None\n',
    )
    assert "tripwire host list unavailable: ModuleNotFoundError" in stderr
    assert [line.split("sign=")[1].split()[0] for line in _wide(stderr)] == ["secret_file"]


def test_the_lookup_wrapper_passes_answers_and_errors_through():
    body = """
assert socket.getaddrinfo("api.pwnedpasswords.com", 443)[0][4] == ("127.0.0.61", 443)
assert socket.getaddrinfo.__name__ == "_fake"
"""
    assert _wide(_run(body, before_install=_FAKE_DNS)) == []
    failing = (
        _FAKE_DNS
        + "def _fake(*args, **kwargs):\n    raise socket.gaierror(-2, 'no')\nsocket.getaddrinfo = _fake\n"
    )
    body = """
try:
    socket.getaddrinfo("api.pwnedpasswords.com", 443)
except socket.gaierror:
    print("raised", file=sys.stderr)
"""
    assert "raised" in _run(body, before_install=failing)


def test_a_lookup_of_the_machines_own_name_is_not_logged():
    """smtplib asks for it to introduce itself to the relay."""
    body = "socket.getaddrinfo(socket.gethostname(), 0)\n"
    assert _wide(_run(body, before_install=_FAKE_DNS)) == []


def test_libraries_that_build_code_by_design_are_not_logged():
    body = """
import collections, dataclasses, typing
collections.namedtuple("Late", "a b")
@dataclasses.dataclass
class Late:
    a: int
class Node(typing.NamedTuple):
    next: "Node | None"
typing.get_type_hints(Node)
import ast
ast.literal_eval("[1, 2]")
import sqlalchemy as sa
str(sa.select(sa.column("a")).where(sa.column("b") == 1))
"""
    assert _wide(_run(body)) == []


# --- Regressions from the review of the wider tripwire --------------------------------------


def test_a_host_given_as_bytes_and_a_datagram_are_judged_like_a_connection():
    body = """
for host in (b"127.0.0.77", bytearray(b"127.0.0.78")):
    with socket.socket() as sock:
        sock.settimeout(0.2)
        try:
            sock.connect((host, 9))
        except OSError:
            pass
with socket.socket(type=socket.SOCK_DGRAM) as sock:
    sock.sendto(b"x", ("127.0.0.79", 9))
"""
    lines = _wide(_run(body, before_install=_FAKE_DNS))
    assert [line.split("address=")[1].split()[0] for line in lines] == [
        "'127.0.0.77'",
        "'127.0.0.78'",
        "'127.0.0.79'",
    ]


def test_code_run_with_no_python_caller_is_logged():
    """A thread started on exec itself has no calling frame to name."""
    body = """
import _thread, time
_thread.start_new_thread(exec, ("import sys; print('ran', file=sys.stderr)",))
time.sleep(0.5)
"""
    stderr = _run(body)
    assert "ran" in stderr
    assert "sign=code detail=text caller=''" in stderr


def test_relative_and_nested_spellings_of_a_secret_file_are_logged():
    body = """
os.chdir("/proc/self")
_peek("environ")
os.chdir("/")
_peek("proc/self/mem")
_peek("/proc/self/root/proc/self/environ")
"""
    assert len(_wide(_run(body))) == 3


def test_the_machines_resolvers_are_not_outside_hosts(tmp_path):
    """A DNS library retries a long answer over TCP, straight to the resolver."""
    conf = tmp_path / "resolv.conf"
    conf.write_text("# local\nnameserver 127.0.0.11\nnameserver fe80::1%eth0\nsearch lan\n")
    assert exec_guard._resolvers(str(conf)) == {"127.0.0.11", "fe80::1"}
    assert exec_guard._resolvers(str(tmp_path / "missing")) == frozenset()


def test_a_declared_destination_lapses_and_a_refused_one_is_withdrawn(monkeypatch):
    monkeypatch.setattr(exec_guard, "_declared", {})
    monkeypatch.setattr(exec_guard, "_guests", {})
    hosts = frozenset({"api.pwnedpasswords.com"})
    exec_guard.declare_host("Mirror.Example.org.")
    assert exec_guard._listed("mirror.example.org", hosts)
    exec_guard.withdraw_host("mirror.example.org")
    assert not exec_guard._listed("mirror.example.org", hosts)

    exec_guard.declare_host("mirror.example.org")
    exec_guard._learn("mirror.example.org", ["93.184.216.34", "10.0.0.5", "169.254.169.254"], hosts)
    assert list(exec_guard._guests) == ["93.184.216.34"]  # never a private or metadata address
    clock = exec_guard.time.monotonic()
    monkeypatch.setattr(exec_guard.time, "monotonic", lambda: clock + exec_guard._DECLARED_S + 1)
    assert not exec_guard._listed("mirror.example.org", hosts)
    assert not exec_guard._fresh(exec_guard._guests["93.184.216.34"][0])
    assert exec_guard._listed("api.pwnedpasswords.com", hosts)


def test_withdrawing_a_name_also_judges_its_addresses_again(monkeypatch):
    """Review finding: a withdrawn name used to leave the public addresses its lookup cleared
    fresh for ten minutes, so a refused name's other address went unjudged."""
    monkeypatch.setattr(exec_guard, "_declared", {})
    monkeypatch.setattr(exec_guard, "_guests", {})
    hosts = frozenset({"api.pwnedpasswords.com"})
    for name, address in (("refused.example", "93.184.216.34"), ("kept.example", "1.1.1.1")):
        exec_guard.declare_host(name)
        exec_guard._learn(name, [address], hosts)
    exec_guard.withdraw_host("Refused.Example.")
    assert list(exec_guard._guests) == ["1.1.1.1"]
    assert list(exec_guard._declared) == ["kept.example"]


def test_a_lookup_that_fails_any_way_withdraws_its_name(monkeypatch):
    """Review finding: only OSError withdrew. A cancelled or idna-failing lookup left the name
    declared for the full ten minutes."""
    import asyncio

    from app.services import net_guard

    monkeypatch.setattr(exec_guard, "_declared", {})
    monkeypatch.setattr(exec_guard, "_guests", {})

    def boom(*_args, **_kwargs):
        raise UnicodeError("label too long")

    monkeypatch.setattr(net_guard.socket, "getaddrinfo", boom)
    with pytest.raises(UnicodeError):
        asyncio.run(net_guard.resolve_public_url("https://bad.example/x"))
    with pytest.raises(UnicodeError):
        net_guard.validate_public_url("https://bad.example/x")
    assert not exec_guard._declared


def test_a_url_anyone_can_submit_never_clears_an_inside_address():
    """Through the real guard and the real lookup wrapper: an address literal, refused by the
    guard, must still be logged when something then connects to it."""
    body = f"""{_CONNECT}
from app.services import net_guard
for url in ("http://127.0.0.5:6379/x", "http://169.254.169.254/latest/meta-data"):
    try:
        net_guard.validate_public_url(url)
    except ValueError:
        print("refused", file=sys.stderr)
assert not exec_guard._declared and not exec_guard._guests and not exec_guard._addresses
connect(("127.0.0.5", 6379))
"""
    stderr = _run(body)
    assert stderr.count("refused") == 3  # two by the guard, one by the network
    [line] = _wide(stderr)
    assert "sign=outbound detail=loopback address='127.0.0.5' port=6379" in line


def test_subclassed_addresses_and_a_message_sent_to_an_address_are_judged():
    body = """
import collections
class Text(str):
    pass
class Port(int):
    def __repr__(self):
        raise RuntimeError("no")
Address = collections.namedtuple("Address", "host port")
for address in ((Text("127.0.0.80"), 9), Address("127.0.0.81", 9), ("127.0.0.82", Port(9))):
    with socket.socket() as sock:
        sock.settimeout(0.2)
        try:
            sock.connect(address)
        except OSError:
            pass
with socket.socket(type=socket.SOCK_DGRAM) as sock:
    sock.sendmsg([b"x"], [], 0, ("127.0.0.83", 9))
"""
    lines = _wide(_run(body, before_install=_FAKE_DNS))
    assert [line.split("address=")[1].split()[0] for line in lines] == [
        "'127.0.0.80'",
        "'127.0.0.81'",
        "'127.0.0.82'",
        "'127.0.0.83'",
    ]


def test_a_secret_file_is_still_named_when_the_working_directory_is_gone(tmp_path):
    body = f"""
import shutil
gone = {str(tmp_path / "gone")!r}
os.mkdir(gone)
os.chdir(gone)
shutil.rmtree(gone)
try:
    open(".env").close()
except OSError:
    print("raised", file=sys.stderr)
"""
    stderr = _run(body)
    assert "raised" in stderr
    assert "sign=secret_file detail=env_file path='.env'" in stderr


def test_a_loop_over_many_subjects_cannot_flood_the_log():
    body = """
for port in range(2000):
    exec_guard._alarm("outbound", "public", f"address='93.184.216.34' port={port}")
"""
    assert len(_wide(_run(body))) == exec_guard._MAX_LINES


def test_declaring_never_fails_the_fetch_it_serves(monkeypatch):
    class Broken(dict):
        def pop(self, *args):
            raise RuntimeError("dictionary changed size during iteration")

    monkeypatch.setattr(exec_guard, "_declared", Broken())
    exec_guard.declare_host("mirror.example.org")


async def test_a_destination_the_guard_refuses_is_not_left_declared(monkeypatch):
    """Else anyone who can name a URL could clear a host, or the metadata address, in advance."""
    from app.services import net_guard

    monkeypatch.setattr(exec_guard, "_declared", {})
    monkeypatch.setattr(
        net_guard.socket,
        "getaddrinfo",
        lambda host, port, *_, **__: [(2, 1, 6, "", ("169.254.169.254", port))],
    )
    with pytest.raises(ValueError, match="non-public"):
        net_guard.validate_public_url("https://rebind.attacker.example/x")
    with pytest.raises(ValueError, match="non-public"):
        await net_guard.resolve_public_url("https://rebind.attacker.example/x")
    assert exec_guard._declared == {}


try:  # the hosted extension's libraries, named beside its own tests
    HOSTED_LIBRARIES = extension_tests().LIBRARIES
except ImportError:
    HOSTED_LIBRARIES = ()


def test_the_products_own_start_up_and_first_use_raise_no_sign(tmp_path):
    """What a running api and worker do by design after the hook is installed: late imports of
    every module of ours (most build dataclasses), the first database query, a logged traceback,
    and the storage and billing libraries loading on first use."""
    body = """
import importlib, pkgutil, app
for module in pkgutil.walk_packages(app.__path__, "app."):
    if not module.name.endswith(("__main__", "_worker")) and ".cli" not in module.name:
        importlib.import_module(module.name)
import boto3{hosted}
boto3.client("s3", region_name="eu-central-1", aws_access_key_id="x", aws_secret_access_key="x")
import sqlalchemy as sa
from sqlalchemy.orm import Session
from app.models.user import User
engine = sa.create_engine("sqlite://")
User.metadata.create_all(engine, tables=[User.__table__])
with Session(engine) as session:
    assert session.scalars(sa.select(User).where(User.email == "a@example.com")).first() is None
try:
    {}["missing"]
except KeyError:
    logging.getLogger("probe").exception("a handled error")
print("done", file=sys.stderr)
"""
    # The hosted extension's own libraries, absent from a core install.
    body = body.replace("{hosted}", "".join(f", {name}" for name in HOSTED_LIBRARIES if hosted()))
    # The storage client opens the shared credentials file wherever one exists, so a developer's own must not decide this test.
    empty = tmp_path / "aws"
    empty.write_text("")
    env = {"AWS_SHARED_CREDENTIALS_FILE": str(empty), "AWS_CONFIG_FILE": str(empty)}
    stderr = _run(body, before_install="import app.main\n", env=env)
    assert "done" in stderr
    assert _wide(stderr) == [], "\n".join(_wide(stderr))
    assert MARKER not in stderr


# --- Regressions --------------------------------------------------------------------------


def test_a_configured_forward_proxy_is_not_an_outside_host():
    """Every HTTP client of ours honours the proxy variables, so each call goes there."""
    body = """
socket.getaddrinfo("egress.corp.example", 3128)
sys.audit("socket.connect", None, ("10.9.9.9", 3128))
socket.getaddrinfo("other.corp.example", 3128)
socket.getaddrinfo("skipped.corp.example", 443)
"""
    # Lower case wins where both spellings are set, as on a machine that is itself proxied.
    result_env = {
        "https_proxy": "http://user:pw@egress.corp.example:3128",
        "HTTPS_PROXY": "http://user:pw@egress.corp.example:3128",
        "http_proxy": "10.9.9.9:3128",
        "HTTP_PROXY": "10.9.9.9:3128",
        "no_proxy": "skipped.corp.example",
        "ELECTRON_GET_USE_PROXY": "1",
    }
    lines = _wide(_run(body, before_install=_FAKE_DNS, env=result_env))
    assert [line.split("host=")[1].split()[0] for line in lines] == [
        "'other.corp.example'",
        "'skipped.corp.example'",
    ]


def test_a_password_fragment_handed_over_as_part_of_a_host_never_reaches_the_log():
    """SQLAlchemy splits a DSN at the first `@`, so an unencoded `@` in the password leaves its
    tail in front of the host the driver is given."""
    url = "postgresql+asyncpg://dossier:Tr0ub4dor@3xampleS3cret@db.example.internal:5432/dossiermd"
    body = """
from sqlalchemy.engine import make_url
host = make_url(os.environ["DM_DATABASE_URL"]).host
assert "3xampleS3cret" in host
socket.getaddrinfo(host, 5432)
sys.audit("socket.connect", None, (host, 5432))
"""
    stderr = _run(body, before_install=_FAKE_DNS, env={"DM_DATABASE_URL": url})
    assert "3xample" not in stderr.lower()
    # Judged whole, so it is still a sign (and the DSN cannot connect as written); only the
    # line is cut. A prefix must never turn an unlisted name into a listed one.
    assert [line.split("detail=")[1].split(" pid=")[0] for line in _wide(stderr)] == [
        "name host='db.example.internal'",
        "name address='db.example.internal' port=5432",
    ]


def test_a_prefix_cannot_pass_a_name_off_as_a_listed_host():
    body = """
socket.getaddrinfo("anything@" "api.pwnedpasswords.com", 443)
sys.audit("socket.connect", None, ("127.0.0.62", 443))
"""
    lines = _wide(_run(body, before_install=_FAKE_DNS))
    assert [line.split("detail=")[1].split()[0] for line in lines] == ["name", "loopback"]


def test_a_fragment_before_an_unlisted_host_is_cut_from_the_line():
    body = 'socket.getaddrinfo("s3cretTail@collect.attacker.example", 443)\n'
    [line] = _wide(_run(body, before_install=_FAKE_DNS))
    assert "host='collect.attacker.example'" in line and "s3cret" not in line.lower()


def test_an_address_learned_again_is_not_the_next_one_forgotten(monkeypatch):
    monkeypatch.setattr(exec_guard, "_addresses", {})
    monkeypatch.setattr(exec_guard, "_MAX_ADDRESSES", 3)
    hosts = frozenset({"pool.example.com"})
    exec_guard._learn("pool.example.com", ["192.0.2.1", "192.0.2.2", "192.0.2.3"], hosts)
    exec_guard._learn("pool.example.com", ["192.0.2.1", "192.0.2.4"], hosts)
    assert list(exec_guard._addresses) == ["192.0.2.3", "192.0.2.1", "192.0.2.4"]


async def test_the_assistant_provider_check_leaves_nothing_declared(monkeypatch):
    """Its host may be inside the deployment, and the api itself never connects to it."""
    from app.services import ai_egress

    monkeypatch.setattr(exec_guard, "_declared", {})
    ai_egress.reset_egress_cache()
    ai_egress._classify("http://10.88.0.5:11434")
    ai_egress._classify("http://no-such-host.invalid:11434")
    assert exec_guard._declared == {}
