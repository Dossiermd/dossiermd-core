"""The types and checks of the reviewed route policy. Tooling: no part of it ships in the server."""

from __future__ import annotations

import ast
import importlib
import inspect
import math
import re
import textwrap
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast, get_args

from app.extensions import extension_module_prefixes
from app.services.ratelimit import KeySource
from scripts.limiter_policy import EnforcementRef, LimiterDefinition

Cost = Literal[
    "cheap", "bounded-db", "decrypt", "kdf", "parser", "zip", "vendor", "email", "stream"
]


@dataclass(frozen=True, order=True)
class OperationKey:
    method: str
    path: str


@dataclass(frozen=True)
class CallableMarker:
    callable: str
    arguments: tuple[tuple[str, str | int | bool | tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class DependencyEdge:
    parent: CallableMarker
    marker: CallableMarker
    order: int


@dataclass(frozen=True)
class AuthorityPolicy:
    role: str | None = None
    scope: str | None = None
    subject_rule: str | None = None
    enforcement: tuple[EnforcementRef, ...] = ()
    reason: str = ""


@dataclass(frozen=True)
class CapabilityPolicy:
    token_kind: str
    hash_resolver: EnforcementRef | None
    stored_family_binding: bool


@dataclass(frozen=True)
class FeatureAction:
    # A string is required. A tuple is one of the parameter-selected groups;
    # flags WITHIN a group are required together (e.g. voice food logging).
    flag: str | tuple[tuple[str, ...], ...]
    action: Literal["use", "mint", "execute", "revoke", "disconnect", "export"]


@dataclass(frozen=True)
class BaselineOperation:
    key: OperationKey
    endpoint: str
    cost: tuple[Cost, ...]


BudgetRequirement = Literal[
    "closed-admission",
    "pre-lookup-admission",
    "kdf-concurrency",
    "family-kdf-concurrency",
    "body-limit",
    "decoded-limit",
    "work-concurrency",
    "capability-state-after-proof",
]


@dataclass(frozen=True)
class LegacyCostDebt:
    key: OperationKey
    endpoint: str
    cost: tuple[Cost, ...]
    missing_controls: tuple[BudgetRequirement, ...]
    owner_finding: str
    owner_package: str
    reason: str


@dataclass(frozen=True)
class PayloadBound:
    requirement: Literal["body-limit", "decoded-limit"]
    maximum: int
    unit: Literal["bytes", "pixels"]
    enforcement: EnforcementRef


@dataclass(frozen=True)
class SessionAdapterPolicy:
    realm: Literal["user", "admin"]
    operation: Literal["issue", "replace", "refresh", "context", "logout", "legacy-exchange"]


@dataclass(frozen=True)
class OperationPolicy:
    key: OperationKey
    realm: Literal[
        "patient-session",
        "operator-session",
        "PAT",
        "capability",
        "signed-webhook",
        "health",
        "anonymous",
        "service",
    ]
    authentication: tuple[EnforcementRef, ...]
    authority: AuthorityPolicy
    family_source: Literal["path", "PAT-binding", "stored-binding", "none"]
    capability: CapabilityPolicy | None
    feature_actions: tuple[FeatureAction, ...]
    cost: tuple[Cost, ...]
    limiter_ids: tuple[str, ...]
    exposure: Literal["public", "operator", "internal-health", "private-service"]
    absence_reasons: tuple[tuple[str, str], ...]
    legacy_cost_debt: LegacyCostDebt | None
    overlap_reasons: tuple[tuple[OperationKey, str], ...] = ()
    payload_bounds: tuple[PayloadBound, ...] = ()
    session_adapter: SessionAdapterPolicy | None = None
    # A retired capability format whose handler only returns the fixed 410.
    terminal_refusal: EnforcementRef | None = None


@dataclass(frozen=True)
class RouteObservation:
    key: OperationKey
    route_kind: str
    methods: tuple[str, ...]
    endpoint: str
    dependencies: tuple[DependencyEdge, ...]
    registration_order: int
    middleware: tuple[CallableMarker, ...] = ()
    mounts: tuple[str, ...] = ()
    cost_evidence: tuple[tuple[Cost, tuple[str, ...]], ...] = ()
    direct_calls: tuple[str, ...] = ()
    credential_response: bool = False


@dataclass(frozen=True)
class PolicyViolation:
    code: str
    operation: OperationKey
    reason: str


@dataclass(frozen=True)
class DenialProofResult:
    profile: str
    refused_status: int
    db_reads: int = 0
    cipher: int = 0
    kms: int = 0
    kdf: int = 0
    vendor: int = 0
    mail: int = 0

    def denies_before_work(self) -> bool:
        return (
            self.profile == "launch"
            and self.refused_status in (403, 404)
            and (self.db_reads, self.cipher, self.kms, self.kdf, self.vendor, self.mail)
            == (0, 0, 0, 0, 0, 0)
        )


# Only the inspected pure factories are reconstructed and serialized. A
# similarly named closure variable in an unrelated callable may contain a secret.
_FACTORY_CAPTURES = {
    "app.deps.require_scope.<locals>._dep": frozenset({"scope"}),
    "app.deps.require_flag.<locals>._dep": frozenset({"key"}),
    "app.deps.require_admin_role.<locals>._dep": frozenset({"minimum"}),
}


def callable_marker(fn: Callable[..., Any]) -> CallableMarker:
    identity = f"{fn.__module__}.{fn.__qualname__}"
    captures = []
    if inspect.isfunction(fn):
        for key, cell in zip(fn.__code__.co_freevars, fn.__closure__ or (), strict=True):
            if key not in _FACTORY_CAPTURES.get(identity, ()):
                continue
            value = cell.cell_contents
            if identity == "app.deps.require_admin_role.<locals>._dep":
                value = value.value
            if isinstance(value, (str, bool, int)) or (
                isinstance(value, tuple) and all(isinstance(v, str) for v in value)
            ):
                captures.append((key, value))
    return CallableMarker(identity, tuple(sorted(captures)))


def resolve_callable(
    identity: str, arguments: tuple[tuple[str, Any], ...] = ()
) -> Callable[..., Any]:
    """Resolve an importable callable or a known dependency factory's exact captures."""
    if ".<locals>." in identity:
        if identity not in _FACTORY_CAPTURES:
            raise ValueError("Unreviewed callable factory")
        factory, _, _ = identity.partition(".<locals>.")
        kwargs = dict(arguments)
        if factory == "app.deps.require_admin_role":
            from app.models.admin_user import AdminRole

            kwargs["minimum"] = AdminRole(kwargs["minimum"])
        fn = resolve_callable(factory)(**kwargs)
        if callable_marker(fn) != CallableMarker(identity, arguments):
            raise ValueError("factory marker mismatch")
        return cast(Callable[..., Any], fn)
    parts = identity.split(".")
    for end in range(len(parts) - 1, 0, -1):
        try:
            value: Any = importlib.import_module(".".join(parts[:end]))
        except ImportError:
            continue
        for part in parts[end:]:
            value = getattr(value, part)
        if not callable(value):
            raise ValueError("reference is not callable")
        return cast(Callable[..., Any], value)
    raise ValueError("unresolved callable")


def _call_target(expr: ast.expr, namespace: Mapping[str, Any]) -> Any:
    if isinstance(expr, ast.Name):
        return namespace.get(expr.id)
    if isinstance(expr, ast.Attribute):
        parent = _call_target(expr.value, namespace)
        return getattr(parent, expr.attr, None)
    return None


_LiteralArguments = tuple[tuple[str, str | int | bool | None], ...]
_SourceCall = tuple[ast.Call, Callable[..., Any], _LiteralArguments]
_SourceCallCache = dict[tuple[Callable[..., Any], _LiteralArguments], tuple[_SourceCall, ...]]
_ParsedSource = tuple[ast.Module, dict[str, Any], frozenset[str]]
_ParseCache = dict[Callable[..., Any], _ParsedSource]


def _source_call_sites(
    caller: Callable[..., Any],
    known_arguments: _LiteralArguments = (),
    parse_cache: _ParseCache | None = None,
) -> tuple[_SourceCall, ...]:
    """Unknown branches stay conservative; explicit literal arguments may prune work.

    ``parse_cache`` shares one callable's parse between its literal-argument variants; it
    lives as long as the caller's call cache (one inventory), never across inventories."""
    caller = inspect.unwrap(caller)
    if parse_cache is None:
        tree, namespace, assigned = _parse_source(caller)
    else:
        if caller not in parse_cache:
            parse_cache[caller] = _parse_source(caller)
        tree, namespace, assigned = parse_cache[caller]
    known = {key: value for key, value in known_arguments if key not in assigned}

    def nodes(node: ast.AST) -> Iterator[ast.AST]:
        yield node
        if isinstance(node, (ast.If, ast.IfExp)) and isinstance(node.test, ast.Name):
            if node.test.id in known:
                branch = node.body if known[node.test.id] else node.orelse
                for selected in branch if isinstance(branch, list) else [branch]:
                    yield from nodes(selected)
                return
        for child in ast.iter_child_nodes(node):
            yield from nodes(child)

    return tuple(
        (node, target, tuple(sorted(known.items())))
        for node in nodes(tree)
        if isinstance(node, ast.Call) and callable(target := _call_target(node.func, namespace))
    )


def _parse_source(caller: Callable[..., Any]) -> _ParsedSource:
    """The argument-independent half of [_source_call_sites]: source, names and bindings."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(caller)))
    namespace = dict(getattr(caller, "__globals__", {}))
    if inspect.isclass(caller):
        namespace.update(vars(importlib.import_module(caller.__module__)))
    if inspect.isfunction(caller) and caller.__closure__:
        # inspect.getclosurevars(caller).nonlocals, without its bytecode scan for globals
        # (a third of an inventory); an empty cell still raises ValueError as it did there.
        namespace.update(
            {
                name: cell.cell_contents
                for name, cell in zip(caller.__code__.co_freevars, caller.__closure__, strict=True)
            }
        )
    assigned: set[str] = set()
    # One pass: the import bindings, the stored names and the local bindings were three walks.
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                namespace[alias.asname or alias.name.split(".")[0]] = importlib.import_module(
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            module = importlib.import_module(node.module)
            for alias in node.names:
                namespace[alias.asname or alias.name] = getattr(module, alias.name, None)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            assigned.add(node.id)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assigned.add(node.name)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            assigned.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            assigned.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            assigned.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            assigned.add(node.rest)
    return tree, namespace, frozenset(assigned)


def source_calls(
    caller: Callable[..., Any], parse_cache: _ParseCache | None = None
) -> tuple[Callable[..., Any], ...]:
    """Resolve source call edges without invoking the callable under review."""
    return tuple(target for _, target, _ in _source_call_sites(caller, (), parse_cache))


def _literal_arguments(
    node: ast.Call, target: Callable[..., Any], parent_arguments: _LiteralArguments
) -> _LiteralArguments:
    if any(isinstance(arg, ast.Starred) for arg in node.args) or any(
        keyword.arg is None for keyword in node.keywords
    ):
        return ()
    parameters = inspect.signature(target).parameters
    positional = [
        p.name
        for p in parameters.values()
        if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]
    supplied = dict(zip(positional, node.args, strict=False))
    supplied.update((cast(str, keyword.arg), keyword.value) for keyword in node.keywords)
    values: dict[str, str | int | bool | None] = {}
    parent = dict(parent_arguments)
    for key, parameter in parameters.items():
        value = supplied.get(key)
        if isinstance(value, ast.Constant):
            literal = value.value
        elif isinstance(value, ast.Name) and value.id in parent:
            literal = parent[value.id]
        elif key not in supplied:
            literal = parameter.default
        else:
            continue
        if literal is None or type(literal) in (bool, str, int):
            values[key] = cast(str | int | bool | None, literal)
    return tuple(sorted(values.items()))


def _calls(caller: Callable[..., Any], callee: Callable[..., Any]) -> bool:
    # A present edge is only supporting evidence. The order/denial regression must
    # still execute; this source check is deliberately not an authorization proof.
    return any(target is callee for target in source_calls(caller))


_COST_SINKS: Mapping[str, Cost] = MappingProxyType(
    {
        "app.security.passwords.hash_password": "kdf",
        "app.security.passwords.hash_password_async": "kdf",
        "app.security.passwords.verify_password": "kdf",
        "app.security.passwords.verify_password_async": "kdf",
        # The one admitted share/report/intake/schedule password hash.
        "app.services.share_link.hash_share_password_async": "kdf",
        # The admitted archive passphrase derivation.
        "app.export.archive_crypto.prepare_archive_key": "kdf",
        "app.security.boundary.open_family_cipher": "decrypt",
        "app.security.boundary.family_cipher_scope": "decrypt",
        "app.services.documents.parse_document_isolated": "parser",
        "app.services.documents.extract_text_isolated": "parser",
        "app.services.documents.prepare_upload_isolated": "parser",
        "app.services.documents.probe_protection_isolated": "parser",
        "app.services.parser_algorithms.parse_route_isolated": "parser",
        "app.services.parser_algorithms.extract_candidates_isolated": "parser",
        "app.services.parser_algorithms.review_candidates_isolated": "parser",
        "app.services.parser_algorithms.second_read_candidates_isolated": "parser",
        "app.services.parser_algorithms.resolve_voice_member_isolated": "parser",
        "app.services.parser_algorithms.parse_voice_isolated": "parser",
        "app.services.parser_algorithms.validate_voice_hint_isolated": "parser",
        "app.services.parser_algorithms.parse_health_isolated": "parser",
        "app.services.health_import.parse_health": "parser",
        "app.services.health_import._bytes_parser": "parser",
        # The metadata strip on images leaving to a third party.
        "app.services.image_sanitize.clean_image_for_egress": "parser",
    }
)


def _uses_health_registry(fn: Callable[..., Any]) -> bool:
    """Recognize indirect calls through the fixed importer registry as parser work."""
    from app.services import health_import

    namespace = dict(getattr(fn, "__globals__", {}))
    code = getattr(fn, "__code__", None)
    if code is None or (
        "IMPORTERS" not in code.co_names
        and not any(namespace.get(name) is health_import.IMPORTERS for name in code.co_names)
    ):
        return False
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    except (TypeError, OSError, ValueError, SyntaxError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "app.services.health_import":
            for alias in node.names:
                if alias.name == "IMPORTERS":
                    namespace[alias.asname or alias.name] = health_import.IMPORTERS
        elif isinstance(node, ast.ImportFrom) and node.module == "app.services":
            for alias in node.names:
                if alias.name == "health_import":
                    namespace[alias.asname or alias.name] = health_import
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "app.services.health_import":
                    namespace[alias.asname or "app"] = (
                        health_import if alias.asname else importlib.import_module("app")
                    )
        if not isinstance(node, ast.Call):
            continue
        expression = node.func
        registry = (
            expression.value
            if isinstance(expression, ast.Subscript)
            else (
                expression.value
                if isinstance(expression, ast.Attribute) and expression.attr == "get"
                else None
            )
        )
        if registry is not None and _call_target(registry, namespace) is health_import.IMPORTERS:
            return True
    return False


def source_cost_evidence(
    fn: Callable[..., Any],
    *,
    call_cache: _SourceCallCache | None = None,
    parse_cache: _ParseCache | None = None,
) -> tuple[tuple[Cost, tuple[str, ...]], ...]:
    """Known sinks constrain review; absence never supplies a cheap classification."""
    evidence: list[tuple[Cost, tuple[str, ...]]] = []
    seen: set[tuple[Callable[..., Any], _LiteralArguments]] = set()
    cache: _SourceCallCache = {} if call_cache is None else call_cache
    parses: _ParseCache = {} if parse_cache is None else parse_cache

    def walk(
        current: Callable[..., Any], chain: tuple[str, ...], arguments: _LiteralArguments = ()
    ) -> None:
        state = (current, arguments)
        if state in seen:
            return
        seen.add(state)
        identity = callable_marker(current).callable
        if identity in _COST_SINKS:
            evidence.append((_COST_SINKS[identity], chain))
            return
        if _uses_health_registry(current):
            evidence.append(("parser", (*chain, "app.services.health_import.IMPORTERS")))
        try:
            if state not in cache:
                cache[state] = _source_call_sites(current, arguments, parses)
            children = cache[state]
        except (TypeError, OSError, ValueError, ImportError, SyntaxError):
            return
        for node, child, forwarded in children:
            if not inspect.isfunction(child):
                continue
            identity = callable_marker(child).callable
            child_chain = (*chain, identity)
            if identity in _COST_SINKS:
                evidence.append((_COST_SINKS[identity], child_chain))
            elif child.__module__.startswith(
                ("app.", "parser_runner.", *extension_module_prefixes())
            ):
                # A rebound parameter is unknown, including when forwarded to
                # another helper; a caller's literal must not hide later work.
                walk(child, child_chain, _literal_arguments(node, child, forwarded))

    walk(fn, (callable_marker(fn).callable,))
    return tuple(sorted(evidence))


def _regression_exists(node: str) -> bool:
    parts = node.split("::")
    root = Path(__file__).resolve().parents[1]
    file = (root / parts[0]).resolve()
    if len(parts) < 2 or not file.is_relative_to(root / "tests") or not file.is_file():
        return False
    tree: ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef = ast.parse(
        file.read_text()
    )
    for component in parts[1:]:
        component = component.split("[")[0]
        match = next(
            (
                n
                for n in tree.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and n.name == component
            ),
            None,
        )
        if match is None:
            return False
        tree = match
    return isinstance(tree, (ast.FunctionDef, ast.AsyncFunctionDef)) and tree.name.startswith(
        "test_"
    )


def enforcement_matches(
    ref: EnforcementRef, observed: RouteObservation, *, budget: bool = False
) -> bool:
    marker = CallableMarker(ref.callable, ref.arguments)
    roots = {CallableMarker(observed.endpoint), *(edge.marker for edge in observed.dependencies)}
    try:
        if ref.kind not in ("dependency", "service-call", "middleware") or ref.phase not in (
            "pre-lookup",
            "post-proof",
            "handler",
            "middleware",
        ):
            return False
        resolve_callable(ref.callable, ref.arguments)
        if ref.kind == "dependency" and marker not in {d.marker for d in observed.dependencies}:
            return False
        if ref.kind == "middleware" and marker not in observed.middleware:
            return False
        if budget or ref.kind != "dependency":
            if len(ref.call_chain) < 2:
                return False
            entry = ref.call_chain[0]
            entries = {m.callable for m in roots}
            if ref.kind == "middleware":
                entries.update(m.callable for m in observed.middleware)
            if entry not in entries or ref.callable not in ref.call_chain:
                return False
            if not _regression_exists(ref.regression_node):
                return False
            functions = [
                resolve_callable(n, ref.arguments if n == ref.callable else ())
                for n in ref.call_chain
            ]
            if not all(_calls(a, b) for a, b in zip(functions, functions[1:], strict=False)):
                return False
        return True
    except (ImportError, AttributeError, ValueError, TypeError, OSError, SyntaxError):
        return False


TERMINAL_REFUSAL = "app.api.legacy_capabilities.legacy_link_retired"


def _terminal_body(fn: Callable[..., Any]) -> bool:
    """The handler, after an optional docstring, is exactly ``return legacy_link_retired()``
    with no arguments, and that name resolves to the one constant refusal."""
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    except (OSError, TypeError, SyntaxError):
        return False
    node = tree.body[0] if tree.body else None
    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return False
    body = list(node.body)
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return False
    call = body[0].value
    if (
        not isinstance(call, ast.Call)
        or not isinstance(call.func, ast.Name)
        or call.args
        or call.keywords
    ):
        return False
    target = getattr(fn, "__globals__", {}).get(call.func.id)
    return target is not None and callable_marker(target).callable == TERMINAL_REFUSAL


def terminal_refusal_holds(policy: OperationPolicy, observed: RouteObservation) -> bool:
    """A retired operation grants nothing: no dependency, authority, capability, feature,
    limiter or source cost, and its handler is the literal constant refusal."""
    ref = policy.terminal_refusal
    if ref is None:
        return False
    try:
        endpoint = resolve_callable(observed.endpoint)
    except (ImportError, AttributeError, ValueError):
        return False
    return (
        ref.callable == TERMINAL_REFUSAL
        and ref.kind == "service-call"
        and ref.phase == "handler"
        and ref.arguments == ()
        and ref.call_chain == (observed.endpoint, TERMINAL_REFUSAL)
        and _regression_exists(ref.regression_node)
        and policy.realm == "anonymous"
        and not policy.authentication
        and not policy.authority.enforcement
        and policy.capability is None
        and policy.family_source == "none"
        and not policy.feature_actions
        and not policy.limiter_ids
        and not policy.payload_bounds
        and policy.legacy_cost_debt is None
        and policy.session_adapter is None
        and not observed.dependencies
        and not observed.cost_evidence
        and not observed.credential_response
        and _terminal_body(endpoint)
    )


def _positive(value: int | float | None) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value > 0
    )


def _bounded(budget: LimiterDefinition) -> bool:
    if budget.key_source not in get_args(KeySource) or any(
        value is not None and (type(value) is not int or value <= 0)
        for value in (
            budget.ceiling,
            budget.maximum_concurrency,
            budget.body_limit_bytes,
            budget.decoded_limit_bytes,
        )
    ):
        return False
    rate = _positive(budget.ceiling) and _positive(budget.window_seconds)
    concurrent = _positive(budget.maximum_concurrency)
    return (
        budget.outage_mode == "closed"
        and _positive(budget.wait_deadline_seconds)
        and (rate or concurrent)
        and (budget.ceiling is None or rate)
        and all(
            v is None or _positive(v) for v in (budget.body_limit_bytes, budget.decoded_limit_bytes)
        )
    )


def missing_budget_controls(
    policy: OperationPolicy,
    budgets: tuple[LimiterDefinition, ...],
    payload_bounds: tuple[PayloadBound, ...] = (),
) -> tuple[BudgetRequirement, ...]:
    """Unmet requirements, also used to constrain the exact approved cost debt."""
    if not set(policy.cost) - {"cheap"}:
        return ()
    missing: list[BudgetRequirement] = []
    if not budgets:
        missing.append("closed-admission")
    anonymous = policy.realm in ("anonymous", "capability", "signed-webhook")
    if anonymous and not any(
        b.key_source in ("global", "network")
        and _positive(b.ceiling)
        and any(r.phase == "pre-lookup" for r in b.enforcement)
        for b in budgets
    ):
        missing.append("pre-lookup-admission")
    if "kdf" in policy.cost:
        if not any(
            _positive(b.maximum_concurrency)
            and (policy.family_source == "none" or b.key_source == "process")
            for b in budgets
        ):
            missing.append("kdf-concurrency")
        if policy.family_source != "none" and not any(
            b.key_source == "family" and b.maximum_concurrency == 1 for b in budgets
        ):
            missing.append("family-kdf-concurrency")
    if {"parser", "zip"} & set(policy.cost):
        requirements: tuple[tuple[BudgetRequirement, str], ...] = (
            ("body-limit", "body_limit_bytes"),
            ("decoded-limit", "decoded_limit_bytes"),
            ("work-concurrency", "maximum_concurrency"),
        )
        for requirement, field in requirements:
            if not any(_positive(getattr(b, field)) for b in budgets) and not any(
                bound.requirement == requirement for bound in payload_bounds
            ):
                missing.append(requirement)
    return tuple(missing)


def _template(path: str) -> str:
    return re.sub(r"\{[^}:]+(:[^}]+)?\}", lambda m: "{" + (m[1] or ":str") + "}", path)


def _overlap(a: str, b: str) -> bool:
    from starlette.routing import compile_path

    def compatible_affixes(left: str, right: str) -> bool:
        lp, rp = left.split("{", 1)[0], right.split("{", 1)[0]
        ls, rs = left.rsplit("}", 1)[-1], right.rsplit("}", 1)[-1]
        return (lp.startswith(rp) or rp.startswith(lp)) and (ls.endswith(rs) or rs.endswith(ls))

    if "{" not in a:
        return bool(compile_path(b)[0].fullmatch(a))
    if "{" not in b:
        return bool(compile_path(a)[0].fullmatch(b))
    if not compatible_affixes(a, b):
        return False
    # A path converter can absorb segment boundaries. If disjointness is not
    # established by fixed affixes, require an exact reviewed overlap reason.
    if ":path}" in a or ":path}" in b:
        return True
    left, right = a.split("/"), b.split("/")
    if len(left) != len(right):
        return False
    for first, second in zip(left, right, strict=True):
        if "{" not in first:
            if not compile_path(second)[0].fullmatch(first):
                return False
        elif "{" not in second:
            if not compile_path(first)[0].fullmatch(second):
                return False
        elif not compatible_affixes(first, second):
            return False
        # Unknown parameter intersections are conservative, never declared
        # disjoint from a single invented parameter value.
    return True


def session_adapter_violations(observed, policies) -> tuple[PolicyViolation, ...]:
    """Discover credential outputs, but require explicit review and the realm guard."""
    special = {
        OperationKey("POST", prefix + suffix): operation
        for prefix in ("/auth", "/admin/auth")
        for suffix, operation in (
            ("/browser-context", "context"),
            ("/refresh", "refresh"),
            ("/logout", "logout"),
        )
    }
    special[OperationKey("POST", "/auth/legacy-exchange")] = "legacy-exchange"
    violations = []
    for row in observed:
        policy = policies.get(row.key)
        adapter = policy.session_adapter if policy else None
        if not row.credential_response and row.key not in special and adapter is None:
            continue
        realm = "admin" if row.key.path.startswith("/admin/") else "user"
        valid = (
            adapter is not None
            and adapter.realm == realm
            and not (realm == "admin" and adapter.operation == "legacy-exchange")
            and not (row.credential_response and adapter.operation in ("context", "logout"))
            and adapter.operation
            in ("issue", "replace", "refresh", "context", "logout", "legacy-exchange")
        )
        if not valid or row.key in special and adapter.operation != special[row.key]:
            violations.append(
                PolicyViolation(
                    "session_adapter_policy",
                    row.key,
                    "Session operation needs exact reviewed realm/purpose",
                )
            )
            continue
        prefix = "admin" if realm == "admin" else "patient"
        if adapter.operation in ("issue", "replace"):
            kind = "replacement" if adapter.operation == "replace" else "issuer"
            guard = f"app.security.browser_transport.{prefix}_{kind}_guard"
        else:
            kind = (
                "refresh"
                if adapter.operation == "refresh"
                or adapter.operation == "logout"
                and realm == "user"
                else "context"
            )
            guard = f"app.api.browser_sessions.{prefix}_{kind}_guard"
        markers = {edge.marker.callable for edge in row.dependencies}
        if guard not in markers or not _session_guard_realm(
            resolve_callable(guard),
            realm,
            issuing=kind in ("issuer", "replacement", "refresh"),
            replacement=kind == "replacement",
        ):
            violations.append(
                PolicyViolation(
                    "session_adapter_guard",
                    row.key,
                    "Session realm/purpose guard is unreachable or changed",
                )
            )
    return tuple(violations)


def _session_guard_realm(guard, realm, arguments=(), depth=0, *, issuing, replacement):
    if depth > 3:
        return False
    for node, child, forwarded in _source_call_sites(guard, arguments):
        literals = _literal_arguments(node, child, forwarded)
        if (
            callable_marker(child).callable
            == "app.security.browser_transport.select_session_transport"
        ):
            values = dict(literals)
            return (
                values.get("realm") == realm
                and values.get("issuing") is issuing
                and values.get("replacement", False) is replacement
            )
        if (
            inspect.isfunction(child)
            and child.__module__ == "app.security.browser_transport"
            and _session_guard_realm(
                child, realm, literals, depth + 1, issuing=issuing, replacement=replacement
            )
        ):
            return True
    return False


def validate_policies(
    observed: tuple[RouteObservation, ...],
    policies: Mapping[OperationKey, OperationPolicy],
    *,
    budgets: Mapping[str, LimiterDefinition],
    baseline: Mapping[OperationKey, BaselineOperation],
    debt: Mapping[OperationKey, LegacyCostDebt],
    launch: bool = False,
    disabled_proofs: Mapping[OperationKey, DenialProofResult] | None = None,
    admission_evidence: Mapping[str, frozenset[tuple[str, OperationKey]]] | None = None,
) -> tuple[PolicyViolation, ...]:
    from app.services.feature_flags import KNOWN_FLAGS
    from app.services.integration_registry import INTEGRATIONS, flag_key

    known_flags = {key for key, _, _ in KNOWN_FLAGS} | {flag_key(item.key) for item in INTEGRATIONS}
    # Executed by cycle.py today; its missing product-registry entry is
    # separate work, not a reason to omit the actual gate here.
    known_flags.add("intimacy_log")

    violations: list[PolicyViolation] = []

    def fail(code: str, key: OperationKey, reason: str) -> None:
        violations.append(PolicyViolation(code, key, reason))

    seen: list[RouteObservation] = []
    for observation in observed:
        key = observation.key
        for earlier in seen:
            if key.method != earlier.key.method:
                continue
            if key == earlier.key:
                fail("duplicate_operation", key, "Duplicate effective registration")
            elif _template(key.path) == _template(earlier.key.path):
                fail("shadow_alias", key, "Equivalent parameter templates")
            elif _overlap(key.path, earlier.key.path):
                policy = policies.get(key)
                if not policy or not any(
                    k == earlier.key and reason.strip() for k, reason in policy.overlap_reasons
                ):
                    fail(
                        "unreviewed_overlap", key, "Ordered overlap needs an exact reviewed reason"
                    )
        seen.append(observation)
        policy = policies.get(key)
        if policy is None:
            fail("unclassified_operation", key, "No reviewed policy")
            continue
        if (
            policy.key != key
            or "*" in key.path
            or not policy.cost
            or not set(policy.cost) <= set(get_args(Cost))
            or policy.realm
            not in (
                "patient-session",
                "operator-session",
                "PAT",
                "capability",
                "signed-webhook",
                "health",
                "anonymous",
                "service",
            )
            or policy.family_source not in ("path", "PAT-binding", "stored-binding", "none")
            or policy.exposure not in ("public", "operator", "internal-health", "private-service")
            or any(
                f.action not in ("use", "mint", "execute", "revoke", "disconnect", "export")
                for f in policy.feature_actions
            )
        ):
            fail("invalid_policy", key, "Policy key must be exact")
        required_absences = set()
        for field, missing in (
            ("authentication", not policy.authentication),
            ("family", policy.family_source == "none"),
            ("capability", policy.capability is None),
            ("feature", not policy.feature_actions),
            ("limiter", policy.cost == ("cheap",) and not policy.limiter_ids),
        ):
            if missing:
                required_absences.add(field)
        reasons = {field for field, reason in policy.absence_reasons if reason.strip()}
        if policy.terminal_refusal is not None and not terminal_refusal_holds(policy, observation):
            fail("invalid_terminal_refusal", key, "Retirement needs the literal constant refusal")
        if required_absences - reasons or (
            not policy.authority.enforcement and not policy.authority.reason.strip()
        ):
            fail("missing_absence_reason", key, "Explicit absence needs a reviewed reason")
        refs = (*policy.authentication, *policy.authority.enforcement)
        for ref in refs:
            if not enforcement_matches(ref, observation):
                fail("missing_required_marker", key, "Required callable/arguments are absent")
        for feature in policy.feature_actions:
            groups = ((feature.flag,),) if isinstance(feature.flag, str) else feature.flag
            if (
                not groups
                or any(not group for group in groups)
                or any(flag not in known_flags for group in groups for flag in group)
            ):
                fail("unknown_feature", key, "Feature is not registered")
        if policy.capability:
            cap = policy.capability
            if (
                not cap.hash_resolver
                or not cap.stored_family_binding
                or policy.family_source != "stored-binding"
                or not enforcement_matches(cap.hash_resolver, observation)
            ):
                fail(
                    "missing_capability_resolver",
                    key,
                    "Capability must resolve a stored family by hash",
                )
        if policy.realm == "operator-session" and any(
            d.marker.callable in ("app.deps.get_current_user", "app.deps.require_family_member")
            for d in observation.dependencies
        ):
            fail("operator_uses_patient_auth", key, "Patient dependency in operator realm")
        base = baseline.get(key)
        if base and base.endpoint != observation.endpoint:
            fail(
                "baseline_identity_changed",
                key,
                "Changed handler needs an independently reviewed baseline amendment",
            )
        evidenced = {cost for cost, _ in observation.cost_evidence}
        if (base and not set(base.cost) <= set(policy.cost)) or not evidenced <= set(policy.cost):
            fail(
                "cost_downgrade",
                key,
                "Baseline/source expensive classes cannot be dropped by generation",
            )
        claimed, approved = policy.legacy_cost_debt, debt.get(key)
        added_costs = tuple(cost for cost in policy.cost if claimed and cost not in claimed.cost)
        valid_budgets = []
        preproof_capability_counter = False
        invalid_contract = False
        for id in policy.limiter_ids:
            definition = budgets.get(id)
            if definition is None:
                fail("unknown_limiter", key, "Limiter ID is not registered")
                continue
            # A shared budget has exact alternative call-path bindings; retain only
            # bindings exercised by this operation when checking its admission phase.
            matches = tuple(
                ref
                for ref in definition.enforcement
                if enforcement_matches(ref, observation, budget=True)
            )
            if (
                admission_evidence is not None
                and (
                    not claimed
                    or id.startswith("parser.")
                    or (added_costs and _bounded(definition))
                )
                and (
                    not matches
                    or any(
                        (id, key) not in admission_evidence.get(ref.regression_node, ())
                        for ref in matches
                    )
                )
            ):
                fail(
                    "missing_admission_observation",
                    key,
                    f"Limiter {id} needs every referenced regression to pass and execute "
                    "admission/refusal for this operation: "
                    + ", ".join(ref.regression_node for ref in matches),
                )
            if definition.id != id or not matches:
                fail("unenforced_limiter", key, "No executed enforcement binding on this operation")
            elif (
                definition.key_source == "capability"
                and policy.realm in ("anonymous", "capability", "signed-webhook")
                and any(ref.phase != "post-proof" for ref in matches)
            ):
                preproof_capability_counter = True
            elif _bounded(definition):
                valid_budgets.append(replace(definition, enforcement=matches))
            elif definition.outage_mode != "open":
                invalid_contract = True
        valid_bounds = []
        for bound in policy.payload_bounds:
            if (
                admission_evidence is not None
                and (
                    not claimed
                    or added_costs
                    or bound.enforcement.callable.startswith(
                        ("app.services.parser_client.", "parser_runner.")
                    )
                )
                and (bound.requirement, key)
                not in admission_evidence.get(bound.enforcement.regression_node, ())
            ):
                fail(
                    "missing_admission_observation",
                    key,
                    f"Limiter {bound.requirement} needs a passing regression that executed "
                    f"its bound for this operation: {bound.enforcement.regression_node}",
                )
            if (
                bound.requirement not in ("body-limit", "decoded-limit")
                or type(bound.maximum) is not int
                or bound.maximum <= 0
                or bound.unit not in ("bytes", "pixels")
                or (bound.requirement == "body-limit" and bound.unit != "bytes")
                or not enforcement_matches(bound.enforcement, observation, budget=True)
            ):
                fail("unenforced_payload_bound", key, "Payload bound needs exact finite evidence")
            else:
                valid_bounds.append(bound)
        # Extraction admission does not discharge general request/decryption or
        # still-unbounded candidate/ZIP costs on historical mixed-cost routes.
        # Its newly reviewed evidence is required independently above.
        historical_budgets = (
            tuple(b for b in valid_budgets if not b.id.startswith("parser."))
            if policy.legacy_cost_debt
            else tuple(valid_budgets)
        )
        historical_bounds = (
            tuple(
                b
                for b in valid_bounds
                if not b.enforcement.callable.startswith(
                    ("app.services.parser_client.", "parser_runner.")
                )
            )
            if policy.legacy_cost_debt
            else tuple(valid_bounds)
        )
        historical_policy = replace(policy, cost=claimed.cost) if claimed else policy
        missing_controls = missing_budget_controls(
            historical_policy, historical_budgets, historical_bounds
        )
        # A merged call path may add fully admitted work to a historical route.
        # Its new cost never inherits sealed debt: it needs its own complete,
        # executed resource contract while the old missing controls stay exact.
        added_missing = (
            missing_budget_controls(
                replace(policy, cost=added_costs), tuple(valid_budgets), tuple(valid_bounds)
            )
            if added_costs
            else ()
        )
        if preproof_capability_counter:
            missing_controls += ("capability-state-after-proof",)
        valid_debt = bool(
            claimed
            and claimed == approved
            and base
            and claimed.key == key == base.key
            and claimed.endpoint == base.endpoint == observation.endpoint
            and set(claimed.cost) == set(base.cost)
            and not added_missing
            and "*" not in claimed.key.path
            and claimed.owner_finding.strip()
            and claimed.owner_package.strip()
            and claimed.reason.strip()
            and claimed.missing_controls
            # Real executed controls may only SHRINK the sealed debt; a
            # missing control outside the approved envelope still fails.
            and set(missing_controls) <= set(claimed.missing_controls)
        )
        if invalid_contract and not valid_debt:
            fail("invalid_limiter_contract", key, "A closed budget needs finite resource bounds")
        if preproof_capability_counter and not valid_debt:
            fail(
                "capability_limiter_before_proof",
                key,
                "Per-capability state needs an actual hash match before allocation",
            )
        if claimed and not valid_debt:
            fail(
                "invalid_legacy_cost_debt",
                key,
                "Debt identity/cost/owner must match baseline and ledger",
            )
        if valid_debt and launch:
            proof = (disabled_proofs or {}).get(key)
            if not (policy.feature_actions and proof and proof.denies_before_work()):
                fail(
                    "legacy_cost_debt_at_launch",
                    key,
                    "Enabled debt or missing measured pre-work denial",
                )
        expensive = bool(set(policy.cost) - {"cheap"})
        # A proven terminal refusal performs none of its sealed historical work any more; the
        # sealed cost label stays (never downgraded) and the refusal discharges it.
        retired = terminal_refusal_holds(policy, observation)
        if expensive and missing_controls and not valid_debt and not retired:
            fail("expensive_without_budget", key, "Expensive work has no enforced resource budget")
            if policy.realm in ("anonymous", "capability", "signed-webhook"):
                fail(
                    "anonymous_expensive_without_budget",
                    key,
                    "Unproven anonymous pre-lookup admission",
                )
    for key in policies.keys() - {o.key for o in observed}:
        fail("stale_policy", key, "Policy has no effective operation")
    return tuple(violations)
