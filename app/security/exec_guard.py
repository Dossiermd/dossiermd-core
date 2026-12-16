"""Tripwire for signs of foreign code in the api and worker.

The api and worker start exactly three child processes: this interpreter running
``python -m app.services.mail_split_worker``, ``/sbin/ldconfig`` from
``ctypes.util.find_library``, and the worker's nightly regional backup ``pg_dump`` with its
fixed arguments (``app/backup/regional.py``). Parsing and OCR run in the parser runner, never
here. A shell, ``curl``, or anything else is the classic first move of remote code execution, so
it is logged under the stable marker ``security.unexpected_exec`` for log alerting to match, and
reaches the security console as a signal holding only closed names: never a path or an argument.

**Detection, not prevention.** A PEP 578 audit hook cannot be removed once added, but an attacker
with arbitrary Python can still reach the OS without passing through it (``ctypes``, a native
exploit). It catches the common payloads; it does not replace the parser sandbox or the key
service. It never blocks: a false positive must not take the product down.

**The wider tripwire** judges four more kinds of audit
event the same way, under the one marker ``security.tripwire``: an outbound lookup or connection
for a host outside ``outbound_hosts``, code built from text by a caller outside
``_CODE_BUILDERS``, a native library from outside the interpreter's own directories, and a read
of a file that holds secrets. uvicorn's event loop (uvloop) resolves and connects in native code,
so the api's own asynchronous connections raise no event at all; ordinary sockets, which a
payload uses, do.
"""

from __future__ import annotations

import functools
import ipaddress
import logging
import os
import platform
import re
import socket
import sys
import threading
import time
from collections.abc import Callable
from typing import Any, Literal

logger = logging.getLogger(__name__)

# The audit events that launch or replace a process (PEP 578 table, CPython 3.14).
_EVENTS = frozenset(
    {
        "subprocess.Popen",
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.spawn",
        "_posixsubprocess.fork_exec",
    }
)
_LDCONFIG = "/sbin/ldconfig"  # literal in ctypes.util
_MAIL_SPLIT_ARGS = ["-m", "app.services.mail_split_worker"]
_MAX_LOGGED = 300
# The regional backup capture's PostgreSQL 16 client (the image's /opt/pg16, Dockerfile) and
# its whole argument list; app/backup/regional.py builds the launch from these.
PG_DUMP = "/opt/pg16/bin/pg_dump"
_PG_DUMP_CORE_FLAGS = ("--format=custom", "--no-password")
PG_SNAPSHOT_ID = re.compile(r"[0-9A-F]+-[0-9A-F]+-[0-9]+")

Role = Literal["api", "worker"]
BinaryClass = Literal["shell", "fetcher", "interpreter", "other"]
_BINARY_CLASSES: dict[str, BinaryClass] = {
    **dict.fromkeys(("sh", "bash", "dash", "ash", "zsh", "ksh", "csh", "tcsh", "fish"), "shell"),
    **dict.fromkeys(
        ("curl", "wget", "nc", "ncat", "netcat", "socat", "ftp", "tftp", "scp", "ssh"), "fetcher"
    ),
    **dict.fromkeys(("python", "python3", "perl", "ruby", "php", "node", "lua"), "interpreter"),
}

# --- The wider tripwire: its closed names and its two short lists ---------------------------
WIDE_MARKER = "security.tripwire"
Sign = Literal["outbound", "code", "library", "secret_file"]
Detail = Literal[
    "name",  # outbound: a host name that is not on the list
    "loopback",  # outbound: an address no listed name resolved to, by kind
    "private",
    "public",
    "text",  # code
    "extension",  # library: an extension module from outside the interpreter's directories
    "ctypes",  # library: opened through ctypes
    "process",  # secret_file: a process's environment or memory under /proc
    "env_file",
    "mounted_secret",
    "credential_file",
]
# Modules that compile text while the service runs, by design: the import system, and the
# libraries that generate code. Matched on the top-level package of the function that called
# compile(), exec() or eval(). A new library that builds code joins this list or it alarms.
_CODE_BUILDERS = frozenset(
    {
        "importlib",
        "_frozen_importlib",
        "_frozen_importlib_external",
        "zipimport",
        # The standard library: annotations given as text, generated class methods, and
        # parsing to a syntax tree (which runs nothing).
        "annotationlib",
        "dataclasses",
        "collections",
        "ast",
        "multiprocessing",
        # Libraries that generate methods and expressions.
        "attr",
        "botocore",
        "sqlalchemy",
    }
)
# Libraries the product opens through ctypes after start-up, by file name.
_CTYPES_LIBRARIES: frozenset[str] = frozenset()
# Searched at the end of the path, so `/proc/self/root/proc/self/environ` is caught too.
_PROC_SECRET = re.compile(r"/proc/(?:self|thread-self|[0-9]+)(?:/task/[0-9]+)?/(?:environ|mem)$")
_PROC_ROOT = re.compile(r"^(?:/proc/[^/]+/root)+(?=/)")
_SECRET_DIRS = ("/run/secrets/", "/var/run/secrets/")
_CREDENTIAL_FILES = frozenset(
    {"shadow", ".pgpass", ".netrc", "credentials", "id_rsa", "id_ed25519"}
)
_REPEAT_S = 60.0  # one line per sign and subject in this window
_MAX_SUBJECTS = 512
_MAX_LINES = 120  # in any one window, however many subjects: a loop over hosts cannot flood
_MAX_ADDRESSES = 4096
_DECLARED_S = 600.0  # how long a declared free-form destination stays unjudged

_installed = False
_role: Role | None = None
_report: Callable[[str, BinaryClass], None] | None = None
_report_sign: Callable[[Sign, Detail], None] | None = None
_armed = False
_hosts: frozenset[str] | None = None  # None: the outbound sign is off
_addresses: dict[str, None] = {}  # what listed names resolved to, oldest first
_declared: dict[str, float] = {}  # free-form destinations under check: when, oldest first
# The public addresses those resolved to: when, and the name that brought each, oldest first.
_guests: dict[str, tuple[float, str]] = {}
_window = [0.0, 0]  # when the current window began, and the lines written in it
_native_roots: tuple[str, ...] = ()
_logged: dict[tuple[str, str], float] = {}
_reentry = threading.local()
# The caches above are written from DNS executor threads, the request threadpool and the event
# loop. Every insert-and-evict holds this lock (never while logging), so an eviction cannot see a
# dict change size mid-iteration and drop the rest of a lookup or an alarm.
_state = threading.Lock()


def binary_class(executable: str) -> BinaryClass:
    """A closed name a signal can carry, because the basename itself is attacker-chosen."""
    name = os.path.basename(executable)
    return "interpreter" if name.startswith("python3.") else _BINARY_CLASSES.get(name, "other")


def _name(executable: Any) -> str:
    # os.execve takes a descriptor: a memfd launch has no path to decode.
    return f"fd:{executable}" if isinstance(executable, int) else os.fsdecode(executable)


def _launch(event: str, args: tuple[Any, ...]) -> tuple[list[str], list[str]]:
    """Return (candidate executables, argv) for one launch event, as strings."""
    if event == "os.system":
        command = os.fsdecode(args[0])
        return ["/bin/sh"], ["/bin/sh", "-c", command]
    if event == "os.spawn":
        executable, raw = args[1], args[2]
    else:  # subprocess.Popen, fork_exec, os.exec, os.posix_spawn: path first, then argv
        executable, raw = args[0], args[1]
    items = [raw] if isinstance(raw, (str, bytes, os.PathLike)) else list(raw or ())
    argv: list[str] = [os.fsdecode(a) for a in items]
    if event == "_posixsubprocess.fork_exec":
        # The child walks this list past ENOENT, so every entry is a possible launch.
        return [_name(candidate) for candidate in executable], argv
    return [_name(executable) if executable is not None else (argv[0] if argv else "")], argv


@functools.cache
def pg_dump_flags() -> tuple[str, ...]:
    """The pg_dump flags, ending with ``--exclude-table-data`` for the decoy table an extension
    registers (``app/extensions.py``): copying its rows would read it, which is the alarm.

    Settled at install, so the hook never imports while a launch is in flight."""
    from app.extensions import decoys

    registered = decoys()
    extra = (f"--exclude-table-data={registered.table}",) if registered is not None else ()
    return _PG_DUMP_CORE_FLAGS + extra


def is_expected(executable: str, argv: list[str]) -> bool:
    """True for the launches the api and worker make by design."""
    if executable == _LDCONFIG:
        return True
    if executable == PG_DUMP:
        flags = pg_dump_flags()
        return (
            len(argv) == len(flags) + 2
            and argv[0] == PG_DUMP
            and tuple(argv[1:-1]) == flags
            and argv[-1].startswith("--snapshot=")
            and PG_SNAPSHOT_ID.fullmatch(argv[-1].removeprefix("--snapshot=")) is not None
        )
    try:
        ours = os.path.realpath(executable) == os.path.realpath(sys.executable)
    except (OSError, ValueError):
        return False
    return ours and argv[1:] == _MAIL_SPLIT_ARGS


def _bind(role: Role) -> Callable[[str, BinaryClass], None] | None:
    """Runs once, at install, so the hook imports nothing with a launch in flight. This module
    stays stdlib-only at import because `signals` reads its closed names."""
    try:
        from app.services.secops.collector import emit
        from app.services.secops.signals import SignalKind
    except Exception as exc:  # noqa: BLE001 - the log line must survive a broken collector
        logger.error("exec guard collector unavailable: %s", type(exc).__name__)
        return None

    def report(event: str, binary: BinaryClass) -> None:
        emit(
            SignalKind.EXEC_UNEXPECTED,
            attrs={"role": role, "event": event, "binary_class": binary},
        )

    return report


def _bind_signs(role: Role) -> Callable[[Sign, Detail], None] | None:
    """As `_bind`, for the wider tripwire's signal. `_bind` has already logged a failure."""
    try:
        from app.services.secops.collector import emit
        from app.services.secops.signals import SignalKind
    except Exception:  # noqa: BLE001 - the log line must survive a broken collector
        return None

    def report(sign: Sign, detail: Detail) -> None:
        emit(SignalKind.RUNTIME_UNEXPECTED, attrs={"role": role, "sign": sign, "detail": detail})

    return report


def _signal(event: str, binary: BinaryClass) -> None:
    if _report is not None:
        _report(event, binary)


def _on_launch(event: str, args: tuple[Any, ...]) -> None:
    try:
        candidates, argv = _launch(event, args)
        for executable in candidates:
            if not is_expected(executable, argv):
                logger.error(
                    "security.unexpected_exec event=%s executable=%s argv=%s pid=%d",
                    event,
                    executable[:_MAX_LOGGED],
                    repr(argv)[:_MAX_LOGGED],
                    os.getpid(),
                )
                _signal(event, binary_class(executable))
                return
    except Exception:  # noqa: BLE001 - an audit hook that raises would block the launch
        try:
            # A launch we cannot read errs towards an alert, and never quotes its arguments.
            logger.error("security.unexpected_exec event=%s unparsed pid=%d", event, os.getpid())
            _signal(event, "other")
        except Exception:  # noqa: BLE001, S110 - as above
            pass


def _alarm(sign: Sign, detail: Detail, subject: str) -> None:
    """Log one sign and signal it. `subject` (a host, a path, a module) stays in this host's log."""
    if getattr(_reentry, "busy", False):
        return  # a log handler that itself opens a file or a socket must not loop
    _reentry.busy = True
    try:
        now = time.monotonic()
        key = (sign, subject)
        last = _logged.get(key)
        if last is not None and now - last < _REPEAT_S:
            return
        if now - _window[0] >= _REPEAT_S:
            _window[:] = [now, 0]
        if _window[1] >= _MAX_LINES:
            return
        _window[1] += 1
        with _state:
            _logged.pop(key, None)
            _logged[key] = now
            while len(_logged) > _MAX_SUBJECTS:
                _logged.pop(next(iter(_logged)), None)
        logger.error(
            "%s sign=%s detail=%s %s pid=%d",
            WIDE_MARKER,
            sign,
            detail,
            subject[:_MAX_LOGGED],
            os.getpid(),
        )
        if _report_sign is not None:
            _report_sign(sign, detail)
    finally:
        _reentry.busy = False


def _host_name(host: Any) -> str:
    text = host.decode("ascii", "replace") if isinstance(host, (bytes, bytearray)) else str(host)
    return text.rstrip(".").lower()


def _loggable(host: str) -> str:
    """No host holds `@`. What a DSN parser leaves in front of one is the tail of a password, so
    it is cut from the line; the name is still judged whole."""
    return host.rpartition("@")[2]


def _listed(name: str, hosts: frozenset[str]) -> bool:
    if name in hosts:
        return True
    return _fresh(_declared.get(name))


def _fresh(declared: float | None) -> bool:
    return declared is not None and time.monotonic() - declared < _DECLARED_S


def declare_host(host: str) -> None:
    """Name a destination an operator or a user supplied, as the product's own guard checks it
    (`app/services/net_guard.py`). Catalogue imports by address, a client's metadata document and
    an outside assistant provider go to hosts no list can hold, so for the next ten minutes the
    tripwire judges neither the name nor the public addresses it resolves to. A private, loopback
    or metadata address is never cleared this way. The outbound allowlist is what will limit these
    destinations."""
    try:
        name = _host_name(host)
        with _state:
            _declared.pop(name, None)
            _declared[name] = time.monotonic()
            while len(_declared) > _MAX_SUBJECTS:
                _declared.pop(next(iter(_declared)), None)
    except Exception:  # noqa: BLE001, S110 - the fetch being checked must not fail on our account
        pass


def withdraw_host(host: str) -> None:
    """The guard refused the destination, or its one lookup is over: judge it again at once,
    together with every public address that lookup cleared."""
    try:
        name = _host_name(host)
        with _state:
            _declared.pop(name, None)
            for address in [a for a, (_, by) in _guests.items() if by == name]:
                _guests.pop(address, None)
    except Exception:  # noqa: BLE001, S110 - as above
        pass


def _address_class(host: str) -> Detail:
    try:
        address = ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        return "name"
    if address.is_loopback:
        return "loopback"
    return "public" if address.is_global else "private"


def _on_lookup(event: str, args: tuple[Any, ...]) -> None:
    hosts = _hosts
    if hosts is None or args[0] is None:
        return
    name = _host_name(args[0])
    # A bare address is judged when it is connected to, not here.
    if name and not _listed(name, hosts) and _address_class(name) == "name":
        _alarm("outbound", "name", f"host={_loggable(name)!r}")


def _on_connect(event: str, args: tuple[Any, ...]) -> None:
    """A connection, or a datagram sent without one."""
    hosts = _hosts
    address = args[1]
    # A Unix socket's address is a path; other families do not lead with a host.
    if hosts is None or not isinstance(address, tuple) or not address:
        return
    host = address[0]
    if isinstance(host, (bytes, bytearray)):
        host = host.decode("ascii", "replace")
    elif not isinstance(host, str):
        return
    host = str(host)
    guest = _guests.get(host)
    if host in _addresses or _fresh(guest and guest[0]) or _listed(_host_name(host), hosts):
        return
    host = _loggable(host)
    port = address[1] if len(address) > 1 and type(address[1]) is int else None
    _alarm("outbound", _address_class(host), f"address={host!r} port={port!r}")


def _on_compile(event: str, args: tuple[Any, ...]) -> None:
    if not _armed:
        return
    # Frame 0 is this function, 1 is _hook, 2 called compile(), exec() or eval().
    try:
        module = sys._getframe(2).f_globals.get("__name__")
    except ValueError:  # no Python caller at all, as when a thread is started on exec itself
        module = None
    name = module if isinstance(module, str) else ""
    if name.partition(".")[0] in _CODE_BUILDERS:
        return
    # Never the text: it can hold anything. The file name is the caller's own label for it.
    filename = args[1] if len(args) > 1 else None
    _alarm("code", "text", f"caller={name!r} filename={str(filename)[:80]!r}")


def _on_import(event: str, args: tuple[Any, ...]) -> None:
    filename = args[1]
    if filename is None or not _armed:  # None: not an extension module
        return
    path = os.path.realpath(os.fsdecode(filename))
    if not path.startswith(_native_roots):
        _alarm("library", "extension", f"file={path!r}")


def _on_dlopen(event: str, args: tuple[Any, ...]) -> None:
    name = args[0]
    if name is None or not _armed:  # None: this process's own symbols, opening no file
        return
    path = os.fsdecode(name)
    if os.path.basename(path) not in _CTYPES_LIBRARIES:
        _alarm("library", "ctypes", f"file={path!r}")


def secret_file_class(path: str) -> Detail | None:
    """The closed name for a path that holds secrets, or None for any other file. A symbolic
    link, or a path relative to an open directory, is not followed."""
    if not path.startswith("/"):
        try:
            path = os.path.abspath(path) if path else path
        except OSError:  # the working directory is gone: judge the name as given
            pass
    elif "//" in path or "/./" in path or "/../" in path:
        path = "/" + os.path.normpath(path).lstrip("/")
    if path.startswith("/proc/"):
        path = _PROC_ROOT.sub("", path)  # /proc/self/root is the root directory again
    if "/proc/" in path and _PROC_SECRET.search(path):
        return "process"
    name = path.rpartition("/")[2]
    if name == ".env" or name.startswith(".env."):
        return "env_file"
    if path.startswith(_SECRET_DIRS):
        return "mounted_secret"
    if name in _CREDENTIAL_FILES or "/.ssh/" in path:
        return "credential_file"
    return None


def _on_open(event: str, args: tuple[Any, ...]) -> None:
    if not _armed:
        return
    path = args[0]
    if type(path) is not str:
        if path is None or isinstance(path, int):  # a descriptor names no file
            return
        path = os.fsdecode(path)
    detail = secret_file_class(path)
    if detail is not None:
        _alarm("secret_file", detail, f"path={path!r}")


_WIDE: dict[str, Callable[[str, tuple[Any, ...]], None]] = {
    "socket.getaddrinfo": _on_lookup,
    "socket.gethostbyname": _on_lookup,
    "socket.connect": _on_connect,
    "socket.sendto": _on_connect,
    "socket.sendmsg": _on_connect,
    "compile": _on_compile,
    "import": _on_import,
    "ctypes.dlopen": _on_dlopen,
    "open": _on_open,
}
_HANDLERS: dict[str, Callable[[str, tuple[Any, ...]], None]] = {
    **dict.fromkeys(_EVENTS, _on_launch),
    **_WIDE,
}


def _hook(event: str, args: tuple[Any, ...]) -> None:
    handler = _HANDLERS.get(event)
    if handler is None:
        return
    try:
        handler(event, args)
    except Exception:  # noqa: BLE001, S110 - an audit hook that raises would block the action
        pass


def _learning(real: Callable[..., Any]) -> Callable[..., Any]:
    """`socket.getaddrinfo`, also remembering what a listed name resolved to: a connection event
    holds an address and no name. It only records; the answer and any error pass through."""

    @functools.wraps(real)
    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        found = real(host, *args, **kwargs)
        try:
            if _hosts is not None and host is not None:
                _learn(_host_name(host), [entry[4][0] for entry in found], _hosts)
        except Exception:  # noqa: BLE001, S110 - a lookup must never fail on our account
            pass
        return found

    return getaddrinfo


def _learn(name: str, addresses: list[str], hosts: frozenset[str]) -> None:
    if name in hosts:
        with _state:
            for address in addresses:
                _addresses.pop(address, None)  # seen again: the newest, not the next forgotten
                _addresses[address] = None
            while len(_addresses) > _MAX_ADDRESSES:
                _addresses.pop(next(iter(_addresses)), None)
    elif _fresh(_declared.get(name)):
        # Only public addresses, and only for as long as the name: a name anyone can submit
        # must never clear the metadata address or a service inside the deployment.
        public = [address for address in addresses if _address_class(address) == "public"]
        now = time.monotonic()
        with _state:
            for address in public:
                _guests.pop(address, None)
                _guests[address] = (now, name)
            while len(_guests) > _MAX_SUBJECTS:
                _guests.pop(next(iter(_guests)), None)


def _resolvers(path: str = "/etc/resolv.conf") -> frozenset[str]:
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            lines = [line.split() for line in handle]
    except OSError:
        return frozenset()
    return frozenset(
        parts[1].partition("%")[0].lower()
        for parts in lines
        if len(parts) > 1 and parts[0] == "nameserver"
    )


def _arm() -> None:
    """Runs once, at install: the wider signs judge only what happens after start-up."""
    global _armed, _hosts, _native_roots
    try:
        import urllib.request

        from app.config import get_settings
        from app.security.outbound_hosts import allowed_hosts, proxy_hosts

        # Three things that are no outside service: the machine's own name, which the mail
        # client looks up; the resolvers the machine is told to use, which a DNS library talks
        # to; and a forward proxy from the environment, which every HTTP client of ours honours.
        _hosts = (
            allowed_hosts(get_settings())
            | {_host_name(socket.gethostname())}
            | _resolvers()
            | proxy_hosts(urllib.request.getproxies())
        )
        socket.getaddrinfo = _learning(socket.getaddrinfo)
    except Exception as exc:  # noqa: BLE001 - the other three signs must survive this
        _hosts = None
        logger.error("tripwire host list unavailable: %s", type(exc).__name__)
    prefixes = {sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix}
    _native_roots = tuple(sorted(os.path.realpath(prefix) + os.sep for prefix in prefixes))
    _armed = True


def install(role: Role) -> None:
    """Install the hook once per process. Audit hooks cannot be removed."""
    global _installed, _report, _report_sign, _role
    if _installed:
        return
    _role = role
    _report = _bind(role)
    _report_sign = _bind_signs(role)
    pg_dump_flags()
    # Caches `uname -p`, which a library's first platform.platform() would otherwise launch.
    platform.processor()
    _arm()
    sys.addaudithook(_hook)
    _installed = True
