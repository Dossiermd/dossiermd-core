"""Every operation that reaches file bytes or builds its own response, reviewed as data.

An operation that is not listed may reach neither, and must declare the JSON it answers with (or
that it answers nothing): a call the walker cannot follow would otherwise hide a response. This supplements executable denial tests: it proves
inventory completeness, not authorization.
The walker owns mounts/router normalization; no module-wide response exemptions exist.
"""

import ast
import functools
import hashlib
import importlib
import inspect
import json
import textwrap
import types
import typing
from copy import deepcopy
from pathlib import Path
from typing import Any

from fastapi.datastructures import DefaultPlaceholder
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount

from app.extensions import extension_module_prefixes
from scripts.generate_route_policy import _effective, inventory_app
from scripts.route_policy import _call_target, callable_marker
from tests.edition import HOSTED_SNAPSHOTS

ROOT = Path(__file__).resolve().parents[1]
REVIEW_PATH = ROOT / "tests/snapshots/file-egress-review.json"


def load_review(path):
    """``{route: edges}`` from groups of routes that reach the same edges for the same reason."""
    rows = {}
    for group in json.loads(path.read_text()):
        assert group["reason"] and group["edges"], group["routes"]
        for route in group["routes"]:
            assert route not in rows, f"{route} is listed twice"
            rows[route] = group["edges"]
    return rows


CORE_REVIEWED = load_review(REVIEW_PATH)
REVIEWED = dict(CORE_REVIEWED)
# The extension's operations are reviewed beside its own tests, present only in the full tree.
if HOSTED_SNAPSHOTS and (HOSTED_SNAPSHOTS / "file-egress-review.json").exists():
    HOSTED_REVIEW_PATH = HOSTED_SNAPSHOTS / "file-egress-review.json"
    REVIEWED |= load_review(HOSTED_REVIEW_PATH)
READERS = {
    "capture_servable_file",
    "capture_moveout_file",
    "decrypt_file_snapshot",
    "load_document_blob",
    "load_document_ciphertext",
    "load_photo_ciphertext",
    "read_meal_photo",
    "load_meal_photo_ciphertext",
    "zip_documents",
    "read_through_link",
    "read_collection_through_link",
    "load_artifact",
    "conditional_image_response",
}
COLUMNS = {"content_ciphertext", "photo_ciphertext"}
RESPONSES = {
    "Response",
    "StreamingResponse",
    "FileResponse",
    "JSONResponse",
    "HTMLResponse",
    "RedirectResponse",
}
FRAMEWORK_HTML_PRODUCERS = {
    "fastapi.openapi.docs.get_swagger_ui_html",
    "fastapi.openapi.docs.get_swagger_ui_oauth2_redirect_html",
    "fastapi.openapi.docs.get_redoc_html",
}


def identity(fn):
    return callable_marker(fn).callable


def response_shape(fn, name, node):
    shape = ast.dump(ast.Tuple(elts=[*node.args, *node.keywords]), include_attributes=False)
    digest = hashlib.sha256(shape.encode()).hexdigest()[:16]
    return f"{identity(fn)} -> response-shape:{name}:{digest}"


def resolved_edges(root, cache):
    """Aliases resolve through the source-call walker; instances are checked by column."""
    found, pending, seen = set(), [root], set()
    # Calls into the loaded extensions are followed like calls into the core.
    extensions = extension_module_prefixes()
    while pending:
        fn = inspect.unwrap(pending.pop())
        if fn in seen:
            continue
        seen.add(fn)
        if fn not in cache:
            direct, following = set(), []
            try:
                source = ast.parse(textwrap.dedent(inspect.getsource(fn)))
            except (OSError, TypeError):
                raise AssertionError(
                    f"unregistered_file_egress: unresolved source {identity(fn)}"
                ) from None
            for node in ast.walk(source):
                if (
                    isinstance(node, ast.Attribute)
                    and node.attr in COLUMNS
                    and isinstance(node.ctx, ast.Load)
                ):
                    direct.add(f"{identity(fn)} -> raw:{node.attr}")
                if isinstance(node, ast.Call):
                    name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
                    if name in READERS:
                        direct.add(f"{identity(fn)} -> {name}")
                    if name in RESPONSES:
                        direct.add(response_shape(fn, name, node))
            namespace = dict(getattr(fn, "__globals__", {}))
            if inspect.isclass(fn):
                namespace.update(vars(importlib.import_module(fn.__module__)))
            if inspect.isfunction(fn):
                namespace.update(inspect.getclosurevars(fn).nonlocals)
            for node in ast.walk(source):
                if (
                    isinstance(node, ast.ImportFrom)
                    and node.module
                    and node.module.startswith(
                        ("app.", "tests.", "fastapi", "starlette", *extensions)
                    )
                ):
                    module = importlib.import_module(node.module)
                    for alias in node.names:
                        namespace[alias.asname or alias.name] = getattr(module, alias.name, None)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith(
                            ("app", "tests", "fastapi", "starlette", *extensions)
                        ):
                            namespace[alias.asname or alias.name.split(".")[0]] = (
                                importlib.import_module(
                                    alias.name if alias.asname else alias.name.split(".")[0]
                                )
                            )
            targets = (
                (node, _call_target(node.func, namespace))
                for node in ast.walk(source)
                if isinstance(node, ast.Call)
            )
            for node, target in targets:
                name = getattr(target, "__name__", "")
                module = getattr(target, "__module__", "") or ""
                if name in READERS:
                    direct.add(f"{identity(fn)} -> {name}")
                if name in RESPONSES:
                    direct.add(response_shape(fn, name, node))
                response_class = inspect.isclass(target) and issubclass(target, Response)
                if response_class and name not in RESPONSES:
                    direct.add(f"{identity(fn)} -> response:{identity(target)}")
                if name not in READERS and (inspect.isfunction(target) or response_class):
                    local = module.startswith(
                        ("app.", "tests.", *extensions)
                    ) and not module.startswith(("app.models.", "app.schemas", "app.config"))
                    if local or identity(target) in FRAMEWORK_HTML_PRODUCERS:
                        following.append(target)
            cache[fn] = direct, following
        direct, following = cache[fn]
        found.update(direct)
        pending.extend(following)
    return sorted(found)


def may_be_response(annotation):
    """Whether an annotation leaves room for a handler to return its own response."""
    if annotation in (Any, object):
        return True
    if inspect.isclass(annotation) and issubclass(annotation, Response):
        return True
    union = typing.get_origin(annotation) in (typing.Union, types.UnionType)
    return union and any(map(may_be_response, typing.get_args(annotation)))


def answers_declared_json(route):
    """An HTTP route with the default JSON encoding whose handler returns None, or data under a
    response model. mypy holds the handler to its own annotation, so that must be there too."""
    encoder = getattr(route, "response_class", None)  # a websocket has none
    if not isinstance(encoder, DefaultPlaceholder) or encoder.value is not JSONResponse:
        return False
    returns = typing.get_type_hints(inspect.unwrap(route.endpoint)).get("return", Any)
    if returns is type(None):
        return True
    return route.response_model is not None and not may_be_response(returns)


def describe_app(app):
    """``{route: edges}`` for the operations that have any."""
    functions, undeclared = {}, set()

    def collect(application):
        for route in _effective(application.routes):
            if isinstance(route, Mount):
                if hasattr(route.app, "routes"):
                    collect(route.app)
            elif hasattr(route, "endpoint"):
                functions[identity(route.endpoint)] = route.endpoint
                if not answers_declared_json(route):
                    undeclared.add(identity(route.endpoint))

    collect(app)
    cache = {}
    rows = {}
    for operation in inventory_app(app):
        fn = functions.get(operation.endpoint)
        if fn is None:
            raise AssertionError(f"unregistered_file_egress: unresolved mount {operation.key}")
        edges = resolved_edges(fn, cache)
        if not edges and operation.endpoint in undeclared:
            edges = [f"{operation.endpoint} -> undeclared response"]
        if edges:
            rows[f"{operation.key.method} {operation.key.path}"] = edges
    return rows


@functools.cache
def _main_app_rows():
    from app.main import app

    return describe_app(app)


def _hosted_loaded():
    from tests.edition import hosted

    return hosted()


def assert_main_app_inventory(*, reviewed=None):
    """``assert_file_egress_inventory(app.main.app)``, describing that app once per process.
    Every caller compares its own deep copy, so a test's edit of the rows cannot leak."""
    found = deepcopy(_main_app_rows())
    if reviewed is None:
        # The core alone does not mount the extension's operations.
        reviewed = REVIEWED if _hosted_loaded() else CORE_REVIEWED
    _assert_rows(found, reviewed)


def assert_file_egress_inventory(app, *, reviewed=None):
    _assert_rows(describe_app(app), REVIEWED if reviewed is None else reviewed)


def _assert_rows(found, reviewed):
    for key, edges in found.items():
        assert key in reviewed, f"unregistered_file_egress: {key}"
        assert edges == reviewed[key], f"unregistered_file_egress: changed {key}"
    assert not reviewed.keys() - found.keys(), (
        f"stale_file_egress: {sorted(reviewed.keys() - found.keys())}"
    )


def assert_outbound_email_exception():
    from app.services.email import ConsoleEmailSender, EmailSender, SMTPEmailSender

    reviewed = json.loads((REVIEW_PATH.parent / "file-egress-email-review.json").read_text())
    functions = {
        "app.services.email:EmailSender.send": EmailSender.send,
        "app.services.email:ConsoleEmailSender.send": ConsoleEmailSender.send,
        "app.services.email:SMTPEmailSender._send_sync": SMTPEmailSender._send_sync,
    }
    assert functions.keys() == reviewed.keys(), "unregistered_file_egress: outbound email"
    for key, fn in functions.items():
        source = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        digest = hashlib.sha256(ast.dump(source, include_attributes=False).encode()).hexdigest()
        assert digest == reviewed[key]["source_sha256"], f"unregistered_file_egress: {key}"


# Exact executed regressions, independent of API/broker cost-admission observations. A selected
# skip/xfail or a deselected node cannot satisfy this file-egress acceptance requirement.
REQUIRED_FILE_REGRESSIONS = frozenset(
    {
        "tests/test_file_egress_inventory.py::test_current_inventory",
        "tests/test_file_egress_inventory.py::test_bodyless_exception_cannot_gain_a_body",
        "tests/test_file_egress.py::test_archive_paths_are_inert_and_original_metadata_survives",
        "tests/test_file_egress.py::test_collection_uses_opaque_safe_paths",
        "tests/test_file_egress.py::test_late_pending_slice_discards_the_partial_collection",
        "tests/test_file_egress.py::test_inbox_legacy_accepted_active_attachment_stays_unavailable",
        "tests/test_file_egress.py::test_viewer_missing_scan_verdict_is_not_promoted",
        "tests/test_file_snapshot.py::test_photo_replacement_survives_worker_restart",
        *(
            f"tests/test_file_egress.py::test_active_bytes_leave_only_as_inert_download[{via}]"
            for via in ("session", "pat", "public")
        ),
        *(
            f"tests/test_file_snapshot.py::test_photo_snapshot_race[{consumer}-{first}-{backend}]"
            for consumer in ("live", "archive")
            for first in ("read", "replace", "scan")
            for backend in ("db", "fs")
        ),
        *(
            f"tests/test_file_safety.py::test_file_safety_golden[{case['id']}]"
            for case in json.loads((ROOT / "tests/fixtures/file_safety/goldens.json").read_text())
        ),
    }
)


def missing_file_regressions(evidence, required=REQUIRED_FILE_REGRESSIONS):
    return {
        node
        for node in required
        if evidence.phases.get(node) != {"setup", "call", "teardown"} or node in evidence.bad
    }
