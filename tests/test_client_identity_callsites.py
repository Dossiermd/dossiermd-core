"""The policy is the only patient request-identity reader; KMS retains DEK peer audits.

The literal rule folds local str/bytes additions, constant f-strings (including faithful
!s/!r/!a conversions), and same-module constants. Accepted limits of the
rule: no interprocedural tracking, call evaluation (including ''.join and str.format),
%-formatting, f-string format specs or nonconstant interpolations. Unresolved/cyclic
names and mixed-type additions remain unfolded; their literal children are still scanned.
"""

from __future__ import annotations

import ast
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = {
    "app.services.ratelimit:client_identity": "policy: sole verified request-identity reader",
    "kms.main:_refuse_family_key": "internal service peer in the audit of a refused family key; not request identity",
    "kms.main:wrap": "internal service peer for DEK audit; not request identity; KMS is never patient-facing",
    "kms.main:unwrap": "internal service peer for DEK audit; not request identity; KMS is never patient-facing",
}


@pytest.mark.parametrize(
    "body",
    [
        "return request.client.host",
        "r = request\nreturn r.client.host",
        "peer = request.client\nreturn peer.host",
        "peer = getattr(request, 'client')\nreturn getattr(peer, 'host')",
        "field = 'client'\nreturn getattr(request, field).host",
        "headers = request.headers\nreturn headers.get('X-Forwarded-For')",
        "read = request.headers.get\nreturn read('x-real-ip')",
        "name = 'X-Edge-Client-Ip'\nreturn request.headers.get(name)",
        "return getattr(request, 'headers').getlist('Forwarded')",
        "return request.headers['x-forwarded-for']",
        "scope = request.scope\nreturn scope['client'][0]",
        "scope = request.scope\nreturn dict(scope['headers']).get(b'x-forwarded-for')",
        "for name, value in request.scope['headers']:\n    if name.lower() == b'forwarded':\n        return value",
        "a, b = request, 'X-REAL-IP'\nreturn a.headers.get(b.lower())",
        "name = 'authorization'\nname = 'forwarded'\nreturn request.headers.get(name)",
        "return request.scope.get('client')",
        "return getattr(request, 'scope').get('headers').get_all('Forwarded')",
    ],
)
def test_gate_catches_honest_alias_and_getattr_bypasses(body):
    source = "def handler(request):\n" + textwrap.indent(body, "    ") + "\n"
    assert _identity_reads(source, "app.api.new_route") == {"app.api.new_route:handler"}


@pytest.mark.parametrize(
    "parameter",
    [
        "x_forwarded_for: str = H(None)",
        "value: str = H(None, alias='X-Edge-Client-Ip')",
        "forwarded: str = fastapi.Header(None)",
        "x_real_ip: Annotated[str, H()]",
        "value: str = H(None, alias='x_forwarded_for')",
        "value: str = H(None, alias='x_edge_client_ip')",
        "value: str = H(None, alias='x_real_ip')",
    ],
)
def test_gate_catches_fastapi_implicit_and_aliased_header_read(parameter):
    source = f"import fastapi\nfrom fastapi import Header as H\nfrom typing import Annotated\ndef handler({parameter}):\n    pass\n"
    assert _identity_reads(source, "app.api.new_route") == {"app.api.new_route:handler"}


@pytest.mark.parametrize(
    "source, site",
    [
        (
            "from starlette.requests import Request as R\nasync def handler(r: R):\n    return r.client\n",
            "handler",
        ),
        (
            "import starlette.requests\ndef handler(r: starlette.requests.Request):\n    return r.headers.get('Forwarded')\n",
            "handler",
        ),
        (
            "from fastapi.requests import Request\ndef dep(req: Request):\n    return req.client.host\n",
            "dep",
        ),
        (
            "from fastapi.requests import HTTPConnection\ndef dep(conn: HTTPConnection):\n    return conn.client.host\n",
            "dep",
        ),
        (
            "from starlette.requests import HTTPConnection\ndef dep(req: HTTPConnection):\n    return req.client.host\n",
            "dep",
        ),
        (
            "from fastapi import WebSocket\nasync def stream(ws: WebSocket):\n    return ws.headers.get('X-Forwarded-For')\n",
            "stream",
        ),
        (
            "from fastapi.websockets import WebSocket\nasync def stream(ws: WebSocket):\n    return ws.client.host\n",
            "stream",
        ),
        (
            "from starlette.websockets import WebSocket\nasync def stream(ws: WebSocket):\n    return ws.client.host\n",
            "stream",
        ),
        (
            "def outer(request):\n    def inner():\n        return request.client.host\n    return inner()\n",
            "outer.inner",
        ),
        (
            "HEADER = 'X-Real-IP'\ndef handler(request):\n    key = HEADER\n    return request.headers.get(key)\n",
            "handler",
        ),
        ("def handler(request):\n    return client_ip(request)\n", "handler"),
        (
            "import app.services.ratelimit as rl\ndef handler(request):\n    return getattr(rl, 'client_ip')(request)\n",
            "handler",
        ),
        (
            "from app.services.ratelimit import client_ip as address\ndef handler(request):\n    return address(request)\n",
            "handler",
        ),
    ],
)
def test_gate_catches_typed_nested_and_compatibility_bypasses(source, site):
    assert f"app.api.new_route:{site}" in _identity_reads(source, "app.api.new_route")


@pytest.mark.parametrize(
    "body",
    [
        "return client_identity(request).ip",
        "return request.headers.get('Authorization')",
        "return dict(request.scope['headers']).get(b'content-type')",
        "for name, value in request.scope['headers']:\n    if name == b'authorization':\n        return value",
        "return {'client': 'metadata'}.get('metadata')",
        "return '---------- Forwarded message ----------'",
        "return httpx.Client().get('https://example.invalid')",
    ],
)
def test_gate_allows_policy_and_unrelated_headers_and_clients(body):
    source = "def handler(request):\n" + textwrap.indent(body, "    ") + "\n"
    assert _identity_reads(source, "app.api.new_route") == set()


@pytest.mark.parametrize(
    "source, site",
    [
        (
            "def helper(headers):\n    return headers.get('X-Forwarded-For')\n"
            "def handler(request):\n    return helper(dict(request.headers))\n",
            "helper",
        ),
        (
            "def helper(headers):\n    for name, value in headers.items():\n"
            "        if name.lower() == 'x-real-ip':\n            return value\n"
            "def handler(request):\n    return helper(dict(request.headers))\n",
            "helper",
        ),
        ("HEADER = b'X-Forwarded-For'\n", "<module>"),
        ("def helper(headers):\n    return headers.pop('client', None)\n", "helper"),
        ("def helper(headers):\n    return headers['client']\n", "helper"),
        ("def helper(headers):\n    return headers.get(key='client')\n", "helper"),
        ("def helper(headers):\n    return {'client': 'metadata'}.get('client')\n", "helper"),
        ("def helper(value='Forwarded'):\n    return value\n", "helper"),
    ],
)
def test_gate_catches_literals_without_request_provenance(source, site):
    assert f"app.api.new_route:{site}" in _identity_reads(source, "app.api.new_route")


@pytest.mark.parametrize(
    "header",
    [
        "X-Forwarded-For",
        "X-Edge-Client-Ip",
        "Forwarded",
        "X-Real-IP",
        "x_forwarded_for",
        "x_edge_client_ip",
        "x_real_ip",
    ],
)
@pytest.mark.parametrize("as_bytes", [False, True])
def test_gate_catches_standalone_identity_header_constants(header, as_bytes):
    literal = header.encode() if as_bytes else header
    source = f"HEADER = {literal!r}\n"
    assert _identity_reads(source, "app.helpers") == {"app.helpers:<module>"}


@pytest.mark.parametrize(
    "expression",
    [
        '"x-" + "forwarded-for"',
        'b"x-" + b"forwarded-for"',
        "f\"x-{'forwarded-for'}\"",
        '"X-" + "Real-" + "IP"',
        '"X-" + ("Real-" + "IP")',
        'b"X-" + (b"Real-" + b"IP")',
        "f\"x-{'real-'}{'ip'!s}\"",
        "f\"{'forw'}{'arded'}\"",
    ],
)
def test_gate_catches_locally_folded_identity_headers(expression):
    source = f"def handler(request):\n    return request.headers.get({expression})\n"
    assert _identity_reads(source, "app.api.new_route") == {"app.api.new_route:handler"}


@pytest.mark.parametrize(
    "assignments, expression, sites",
    [
        ('HEADER = "X-" + "Real-IP"', "HEADER", {"<module>", "helper"}),
        ('HEADER: bytes = b"X-" + b"Real-IP"', "HEADER", {"<module>", "helper"}),
        ('PREFIX = "x-"\nSUFFIX = "forwarded-for"', "PREFIX + SUFFIX", {"helper"}),
        ('PREFIX = "x-"\nHEADER = f"{PREFIX}real-ip"', "HEADER", {"<module>", "helper"}),
    ],
)
def test_literal_rule_folds_module_constant_references(assignments, expression, sites):
    source = f"{assignments}\ndef helper(headers):\n    return headers.get({expression})\n"
    expected = {f"app.helpers:{site}" for site in sites}
    assert _literal_identity_reads(ast.parse(source), "app.helpers") == expected
    assert _identity_reads(source, "app.helpers") == expected


@pytest.mark.parametrize(
    "expression",
    [
        '"content-" + "type"',
        'b"author" + b"ization"',
        "f\"x-{'forwarded-for'!r}\"",
        "f\"x-{'forwarded-for'!a}\"",
        "f\"x-{b'forwarded-for'!s}\"",
        "f\"x-{'real-ip':>10}\"",
        'f"x-{dynamic}"',
        '"x-" + 1',
        'b"x-" + "real-ip"',
    ],
)
def test_gate_allows_unrelated_or_unfoldable_header_expressions(expression):
    source = f"def handler(request):\n    return request.headers.get({expression})\n"
    assert _identity_reads(source, "app.api.new_route") == set()


def test_literal_rule_leaves_cyclic_module_constants_unfolded():
    source = "FIRST = SECOND\nSECOND = FIRST\ndef helper(headers):\n    return headers.get(FIRST)\n"
    assert _identity_reads(source, "app.helpers") == set()


def test_gate_catches_header_helper_in_another_module(tmp_path):
    route = tmp_path / "route.py"
    helper = tmp_path / "helper.py"
    route.write_text(
        "from app.helper import address\ndef handler(request):\n"
        "    return address(dict(request.headers))\n"
    )
    helper.write_text("def address(headers):\n    return headers.get('X-Forwarded-For')\n")
    found = set().union(
        *(_identity_reads(path.read_text(), f"app.{path.stem}") for path in (route, helper))
    )
    assert found == {"app.helper:address"}


def test_standalone_forwarded_email_word_needs_an_exact_exemption():
    # The literal rule deliberately cannot distinguish an isolated email word from a header.
    source = "def email_subject():\n    return 'Forwarded'\n"
    assert _identity_reads(source, "app.mail") == {"app.mail:email_subject"}


_COPY_IMPORTS = """\
import copy
from copy import copy as duplicate
from starlette.datastructures import Headers, MutableHeaders
import starlette.datastructures as ds
"""
_HEADER_COPIES = [
    "dict(request.headers)",
    "{**request.headers}",
    "copy.copy(request.headers)",
    "duplicate(request.headers)",
    "MutableHeaders(request.headers)",
    "MutableHeaders(headers=request.headers)",
    "MutableHeaders(raw=request.scope['headers'])",
    "Headers(scope=request.scope)",
    "Headers(raw=request.scope['headers'])",
    "ds.MutableHeaders(scope=request.scope.copy())",
    "Headers(headers=dict(request.headers))",
    "request.headers.mutablecopy()",
]
_SCOPE_COPIES = [
    "dict(scope)",
    "scope.copy()",
    "{**scope}",
    "copy.copy(scope)",
    "duplicate(scope)",
    "dict(**scope)",
]


@pytest.mark.parametrize("copied", _HEADER_COPIES)
@pytest.mark.parametrize(
    "header", ["X-Forwarded-For", "Forwarded", "X-Real-IP", "X-Edge-Client-Ip"]
)
def test_gate_tracks_identity_headers_through_copies(copied, header):
    source = _COPY_IMPORTS + (
        f"def handler(request):\n    headers = {copied}\n    return headers.get({header!r})\n"
    )
    assert _identity_reads(source, "app.api.new_route") == {"app.api.new_route:handler"}


@pytest.mark.parametrize("copied", _HEADER_COPIES)
@pytest.mark.parametrize("header", ["Content-Type", "Authorization"])
def test_gate_allows_unrelated_headers_through_copies(copied, header):
    source = _COPY_IMPORTS + (
        f"def handler(request):\n    headers = {copied}\n    return headers.get({header!r})\n"
    )
    assert _identity_reads(source, "app.api.new_route") == set()


@pytest.mark.parametrize("copied", _SCOPE_COPIES)
@pytest.mark.parametrize(
    "read", ["copied['client'][0]", "dict(copied['headers']).get(b'forwarded')"]
)
def test_gate_tracks_peer_and_headers_through_scope_copies(copied, read):
    source = _COPY_IMPORTS + (
        f"def handler(request):\n    scope = request.scope\n    copied = {copied}\n    return {read}\n"
    )
    assert _identity_reads(source, "app.api.new_route") == {"app.api.new_route:handler"}


@pytest.mark.parametrize("copied", _SCOPE_COPIES)
@pytest.mark.parametrize("header", [b"content-type", b"authorization"])
def test_gate_allows_unrelated_headers_through_scope_copies(copied, header):
    source = _COPY_IMPORTS + (
        f"def handler(request):\n    scope = request.scope\n    copied = {copied}\n"
        f"    return dict(copied['headers']).get({header!r})\n"
    )
    assert _identity_reads(source, "app.api.new_route") == set()


def test_sql_client_seen_column_is_not_a_request_peer():
    # A handler comparing an imported SQL column; the enclosing functions stay scanned.
    source = "from app.models.seen import ClientSeen\ndef handler(request):\n    return ClientSeen.client == 'web'\n"
    assert _identity_reads(source, "app.services.engagement") == set()
    source += "def bad(request):\n    return request.client.host\n"
    assert _identity_reads(source, "app.services.engagement") == {"app.services.engagement:bad"}


def test_every_request_identity_read_is_policy_or_internal_kms_audit():
    found = set()
    for root in ("app", "ai", "kms"):
        for path in sorted((ROOT / root).rglob("*.py")):
            found |= _identity_reads(
                path.read_text(), ".".join(path.relative_to(ROOT).with_suffix("").parts)
            )
    new, gone = sorted(found - ALLOWED.keys()), sorted(ALLOWED.keys() - found)
    assert not new, f"New request identity reads must use client_identity: {new}"
    assert not gone, f"Remove stale exact allowlist entries: {gone}"


_IDENTITY_HEADERS = {"x-forwarded-for", "x-edge-client-ip", "forwarded", "x-real-ip"}
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _literal_identity_reads(tree: ast.Module, module: str) -> set[str]:
    """Catch identity literals even when evidence crosses an untracked helper boundary."""
    sites: set[str] = set()
    module_constants = {}
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    module_constants[target.id] = node.value
    unfolded = object()

    def fold(node, seen=frozenset()):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id not in seen:
            return fold(module_constants.get(node.id), seen | {node.id})
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = fold(node.left, seen), fold(node.right, seen)
            if isinstance(left, (str, bytes)) and type(left) is type(right):
                return left + right
        if isinstance(node, ast.JoinedStr):
            parts = []
            for part in node.values:
                if isinstance(part, ast.FormattedValue):
                    if part.format_spec is not None:
                        return unfolded
                    value = fold(part.value, seen)
                    conversion = {-1: str, ord("s"): str, ord("r"): repr, ord("a"): ascii}.get(
                        part.conversion
                    )
                    if value is unfolded or conversion is None:
                        return unfolded
                    parts.append(conversion(value))
                else:
                    parts.append(part.value)
            return "".join(parts)
        return unfolded

    def visit(node, scope):
        if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            scope = (*scope, node.name)
        site = f"{module}:{'.'.join(scope) or '<module>'}"
        literal = fold(node)
        if isinstance(literal, (str, bytes)):
            literal = (
                literal.decode("ascii", errors="replace") if isinstance(literal, bytes) else literal
            )
            if literal.lower().replace("_", "-") in _IDENTITY_HEADERS:
                sites.add(site)
        key = None
        if isinstance(node, ast.Subscript):
            key = node.slice
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("get", "pop")
        ):
            key = (
                node.args[0]
                if node.args
                else next((kw.value for kw in node.keywords if kw.arg == "key"), None)
            )
        if fold(key) == "client":
            sites.add(site)
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, ())
    return sites


def _identity_reads(source: str, module: str) -> set[str]:
    """Conservative lexical alias analysis for ordinary Python, not obfuscated code.

    Values carry request/scope/header provenance or resolved imports/constants. Assignments
    join rather than overwrite, so a reassigned header name cannot hide a possible read.
    A separate literal rule requires no request provenance or interprocedural tracking.
    SQL ClientSeen.client remains a symbol (a column), never a request transport peer.
    """
    tree = ast.parse(source)
    sites = _literal_identity_reads(tree, module)
    returns: dict[str, set[str]] = {}

    def constants(values):
        return {value.removeprefix("literal:") for value in values if value.startswith("literal:")}

    def attribute(values, names):
        result = set()
        for value in values:
            for name in names:
                if value.startswith("symbol:"):
                    result.add(value + "." + name)
                if value in ("request", "parameter"):
                    result |= {"client": {"peer"}, "headers": {"headers"}, "scope": {"scope"}}.get(
                        name, set()
                    )
                if value in ("headers", "rawheaders", "scope") and name in (
                    "get",
                    "getlist",
                    "get_all",
                    "__getitem__",
                ):
                    result.add("getter:" + value)
                if value in ("headers", "rawheaders", "scope") and name in (
                    "copy",
                    "mutablecopy",
                ):
                    result.add("copy:" + value)
                if value == "headers" and name == "raw":
                    result.add("rawheaders")
                if value in ("headers", "rawheaders") and name in ("items", "__iter__"):
                    result.add("iterator:rawheaders")
                if value == "rawkey" and name in ("lower", "decode"):
                    result.add("rawkey-method")
                if value.startswith("literal:") and name in ("lower", "decode"):
                    result.add("constant-method:" + value.removeprefix("literal:"))
        return result

    def lookup(values, keys):
        result = set()
        if "scope" in values:
            if "client" in keys:
                result.add("peer")
            if "headers" in keys:
                result.add("rawheaders")
        if values.intersection({"headers", "rawheaders"}) and keys & _IDENTITY_HEADERS:
            result.add("identity-read")
        return result

    def value(node, env):
        if node is None:
            return set()
        if isinstance(node, ast.Name):
            return env.get(node.id, set())
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            text = (
                node.value.decode("ascii", errors="replace")
                if isinstance(node.value, bytes)
                else node.value
            )
            return {"literal:" + text.lower()}
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return set().union(*(value(item, env) for item in node.elts))
        if isinstance(node, ast.Dict):
            return set().union(
                *(
                    value(item, env)
                    for key, item in zip(node.keys, node.values, strict=True)
                    if key is None
                )
            ) & {"headers", "rawheaders", "scope"}
        if isinstance(node, ast.Attribute):
            return attribute(value(node.value, env), {node.attr})
        if isinstance(node, ast.Subscript):
            if (
                "rawpair" in value(node.value, env)
                and isinstance(node.slice, ast.Constant)
                and node.slice.value == 0
            ):
                return {"rawkey"}
            return lookup(value(node.value, env), constants(value(node.slice, env)))
        if isinstance(node, ast.Call):
            func = value(node.func, env)
            if (
                isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and len(node.args) >= 2
            ):
                return attribute(value(node.args[0], env), constants(value(node.args[1], env)))
            if isinstance(node.func, ast.Name) and node.func.id == "dict":
                return set().union(
                    *(value(item, env) for item in node.args),
                    *(value(kw.value, env) for kw in node.keywords if kw.arg is None),
                ) & {"headers", "rawheaders", "scope"}
            if (
                isinstance(node.func, ast.Name)
                and node.func.id in ("list", "tuple", "iter")
                and node.args
            ):
                values = value(node.args[0], env)
                return {"rawheaders"} if "rawheaders" in values else set()
            result = set()
            if "symbol:copy.copy" in func and node.args:
                result |= value(node.args[0], env) & {"headers", "rawheaders", "scope"}
            for name in ("headers", "rawheaders", "scope"):
                if "copy:" + name in func:
                    result.add(name)
            if func & {
                "symbol:starlette.datastructures.Headers",
                "symbol:starlette.datastructures.MutableHeaders",
            }:
                arguments = {kw.arg: value(kw.value, env) for kw in node.keywords}
                headers = value(node.args[0], env) if node.args else arguments.get("headers", set())
                if (
                    headers & {"headers", "rawheaders"}
                    or "rawheaders" in arguments.get("raw", set())
                    or "scope" in arguments.get("scope", set())
                ):
                    result.add("headers")
            for name in func:
                if name.startswith("helper:"):
                    result |= returns.get(name, set())
            lookup_key = (
                node.args[0]
                if node.args
                else next((kw.value for kw in node.keywords if kw.arg == "key"), None)
            )
            if lookup_key is not None:
                keys = constants(value(lookup_key, env))
                for name in ("headers", "rawheaders", "scope"):
                    if "getter:" + name in func:
                        result |= lookup({name}, keys)
            if "iterator:rawheaders" in func:
                result.add("rawheaders")
            if "rawkey-method" in func:
                result.add("rawkey")
            result |= {
                "literal:" + item.removeprefix("constant-method:")
                for item in func
                if item.startswith("constant-method:")
            }
            return result
        return set()

    def local_nodes(node):
        # Each nested function/class gets its own lexical environment and site id.
        yield node
        if not isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
            for child in ast.iter_child_nodes(node):
                yield from local_nodes(child)

    def bind(target, values, env):
        if isinstance(target, ast.Name):
            env.setdefault(target.id, set()).update(values)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                bind(item, values, env)

    def analyse(body, inherited, scope, function=None):
        env = {name: set(values) for name, values in inherited.items()}
        nodes = [child for node in body for child in local_nodes(node)]
        for node in nodes:
            if isinstance(node, _FUNCTIONS):
                env[node.name] = {"helper:" + ".".join((*scope, node.name))}
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    env.setdefault(alias.asname or alias.name, set()).add(
                        f"symbol:{node.module}.{alias.name}"
                    )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    env.setdefault(alias.asname or alias.name.split(".")[0], set()).add(
                        "symbol:" + (alias.name if alias.asname else alias.name.split(".")[0])
                    )
        if function:
            for arg in (*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs):
                annotation = value(arg.annotation, env)
                env[arg.arg] = (
                    {"parameter"}
                    if arg.annotation is None and arg.arg not in ("self", "cls")
                    else set()
                )
                if arg.arg in ("request", "websocket") or annotation & {
                    "symbol:fastapi.Request",
                    "symbol:fastapi.requests.Request",
                    "symbol:fastapi.requests.HTTPConnection",
                    "symbol:fastapi.WebSocket",
                    "symbol:fastapi.websockets.WebSocket",
                    "symbol:starlette.requests.Request",
                    "symbol:starlette.requests.HTTPConnection",
                    "symbol:starlette.websockets.WebSocket",
                    "literal:request",
                }:
                    env[arg.arg].add("request")
                if arg.arg == "scope" or "symbol:starlette.types.Scope" in annotation:
                    env[arg.arg].add("scope")
        # Alias/constant propagation to a fixed point, including tuple unpacking and loops.
        while True:
            before = {name: set(values) for name, values in env.items()}
            for node in nodes:
                if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        if isinstance(target, (ast.Tuple, ast.List)) and isinstance(
                            node.value, (ast.Tuple, ast.List)
                        ):
                            for left, right in zip(target.elts, node.value.elts, strict=False):
                                bind(left, value(right, env), env)
                        else:
                            bind(target, value(node.value, env), env)
                elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                    if value(node.iter, env) & {"headers", "rawheaders"}:
                        if isinstance(node.target, (ast.Tuple, ast.List)) and node.target.elts:
                            bind(node.target.elts[0], {"rawkey"}, env)
                        else:
                            bind(node.target, {"rawpair"}, env)
            if before == env:
                break
        site = f"{module}:{'.'.join(scope) or '<module>'}"
        if function:
            summary = returns.setdefault("helper:" + ".".join(scope), set())
            for node in nodes:
                if isinstance(node, ast.Return):
                    summary.update(
                        value(node.value, env) & {"headers", "rawheaders", "scope", "peer"}
                    )
        for node in nodes:
            if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
                continue
            values = value(node, env)
            if values & {"peer", "identity-read"}:
                sites.add(site)
            if any(v == "symbol:app.services.ratelimit.client_ip" for v in values):
                sites.add(site)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "client_ip"
            ):
                sites.add(site)
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "app.services.ratelimit"
                and any(a.name == "client_ip" for a in node.names)
            ):
                sites.add(site)
            if isinstance(node, ast.Compare):
                operands = [node.left, *node.comparators]
                if any("rawkey" in value(item, env) for item in operands) and any(
                    constants(value(item, env)) & _IDENTITY_HEADERS for item in operands
                ):
                    sites.add(site)
        if function:
            args = [*function.args.posonlyargs, *function.args.args, *function.args.kwonlyargs]
            defaults = (
                [None]
                * (
                    len(function.args.posonlyargs)
                    + len(function.args.args)
                    - len(function.args.defaults)
                )
                + list(function.args.defaults)
                + list(function.args.kw_defaults)
            )
            for arg, default in zip(args, defaults, strict=True):
                for expression in (arg.annotation, default):
                    if expression is None:
                        continue
                    for call in ast.walk(expression):
                        if isinstance(call, ast.Call) and value(call.func, env) & {
                            "symbol:fastapi.Header",
                            "symbol:fastapi.params.Header",
                        }:
                            aliases = [kw.value for kw in call.keywords if kw.arg == "alias"]
                            keys = (
                                constants(value(aliases[0], env))
                                if aliases
                                else {arg.arg.replace("_", "-").lower()}
                            )
                            if keys & _IDENTITY_HEADERS:
                                sites.add(site)
        for node in nodes:
            if isinstance(node, (*_FUNCTIONS, ast.ClassDef)):
                analyse(
                    node.body,
                    env,
                    (*scope, node.name),
                    node if isinstance(node, _FUNCTIONS) else None,
                )

    while True:
        before = {name: set(values) for name, values in returns.items()}
        analyse(tree.body, {}, ())
        if before == returns:
            break
    return sites


@pytest.mark.parametrize(
    "source",
    [
        "def handler(scope):\n    for header in scope['headers']:\n        if header[0].lower() == b'x-forwarded-for':\n            return header[1]\n",
        "def handler(request):\n    return [value for name, value in request.scope['headers'] if name.lower() == b'forwarded']\n",
        "from app.services.ratelimit import client_ip as address\n",
        "from app.models.seen import ClientSeen\ndef handler(request):\n    model = ClientSeen\n    return request.client.host, model.client\n",
        "def helper(r):\n    return r.client.host\ndef handler(request):\n    return helper(request)\n",
    ],
)
def test_gate_tracks_raw_iteration_and_raw_helpers(source):
    assert _identity_reads(source, "app.api.new_route")


@pytest.mark.parametrize(
    "source",
    [
        "def raw(r):\n    return r.headers\ndef handler(request):\n    return raw(request).get('Forwarded')\n",
        "def raw(r):\n    return r.scope\ndef handler(request):\n    return raw(request)['client']\n",
    ],
)
def test_gate_tracks_request_evidence_returned_by_helpers(source):
    assert _identity_reads(source, "app.api.new_route")


@pytest.mark.parametrize(
    "body",
    [
        "for name, value in request.scope['headers']:\n    if name.lower() in (b'forwarded', b'x-real-ip'):\n        return value",
        "names = {'x-forwarded-for', 'forwarded'}\nfor name, value in request.scope['headers']:\n    if name.decode().lower() in names:\n        return value",
        "return request.headers.get(key='Forwarded')",
    ],
)
def test_gate_tracks_header_collections_and_keyword_lookup(body):
    assert _identity_reads(
        "def handler(request):\n" + textwrap.indent(body, "    "), "app.api.new_route"
    )
