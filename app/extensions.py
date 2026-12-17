"""Extension points: how a separately installed package adds to this application.

An extension is an importable package whose top-level module defines ``EXTENSION``, an
:class:`Extension`. The loader imports ONLY the packages named in ``DM_EXTENSIONS`` and never
looks for installed ones: whatever it imports runs beside the master key, so an installed
package that the operator did not name must stay unloaded.

With ``DM_EXTENSIONS`` empty (the default) every registry here is empty and the application
behaves exactly as it does without this module.

The extension's top-level module must stay light: it is imported while ``app.models`` is
still being imported, so it may import ``app.extensions`` and nothing else from ``app``. Its
routers and worker jobs are built by the callables it hands over, which are called later.

``EXTENSION_API_VERSION`` changes whenever an extension point changes shape. An extension
built for another version is refused at start-up.
"""

from __future__ import annotations

import datetime
import importlib
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from app.config import get_settings

if TYPE_CHECKING:
    from fastapi import APIRouter

    from app.config import Settings

logger = logging.getLogger(__name__)

EXTENSION_API_VERSION = 1

Job = Callable[..., Awaitable[Any]]
Instrument = Callable[[Job], Job]

_MODULE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*", re.ASCII)


class ExtensionError(RuntimeError):
    """An extension named in ``DM_EXTENSIONS`` cannot be loaded. Start-up stops."""


@dataclass(frozen=True)
class WorkerJobs:
    """Entries for the worker's ``functions`` and ``cron_jobs`` lists, as ARQ takes them."""

    functions: Sequence[Any] = ()
    cron_jobs: Sequence[Any] = ()


@dataclass(frozen=True)
class OcrBurst:
    """Extra vision-OCR capacity that is started on demand (``app/services/documents.py``)."""

    # Whether such capacity is configured at all. Cheap and synchronous.
    enabled: Callable[[], bool]
    # Start or refresh the worker; return its base URL once it is ready, else None. Takes the
    # worker's Redis connection (or None) and must never raise into a document parse.
    ensure_worker: Callable[[Any], Awaitable[str | None]]


@dataclass(frozen=True)
class Migrations:
    """An extension's own Alembic chain (``app/extension_migrations.py``)."""

    # The directory that holds its ``env.py`` and ``versions/``. An absolute path.
    script_location: str
    # Its own version table, ``alembic_version_<suffix>``: never the core's ``alembic_version``.
    version_table: str


@dataclass(frozen=True)
class ErasureParticipant:
    """What an extension adds to erasure, so its own personal data is never skipped.

    Every callable runs inside the erasure engine's transaction and takes its session.
    """

    # Family cut (``cut_family``): queue side effects for the family being erased.
    # (session, erasure request, family id)
    on_family_cut: Callable[[Any, Any, uuid.UUID], Awaitable[None]] | None = None
    # Family sweep (``erase_bridge_rows``): delete rows that tie this family to another.
    # (session, family id, counts)
    on_family_bridge_sweep: Callable[[Any, uuid.UUID, dict[str, int]], Awaitable[None]] | None = (
        None
    )
    # The tables that sweep covers, for the drift gate over two-family tables.
    bridge_tables: frozenset[str] = frozenset()
    # Login sweep (``login.sweep_login``): delete login-owned rows before the users row goes.
    # (session, user id, counts)
    on_login_sweep: Callable[[Any, uuid.UUID, dict[str, int]], Awaitable[None]] | None = None
    # Handlers for the extension's own outbox side-effect kinds: kind -> handler(payload). A
    # queued effect whose handler is not loaded is retried, never dropped. Recovery keeps
    # these effects (only ``notice`` rows are cancelled on restore).
    side_effects: Mapping[str, Callable[[dict[str, Any]], Awaitable[None]]] = field(
        default_factory=dict
    )


@dataclass(frozen=True)
class PlanUsage:
    """The plan part of a family's usage summary (``GET /families/{id}/usage``)."""

    plan: str
    status: str
    trial_ends_at: datetime.datetime | None
    current_period_end: datetime.datetime | None
    cancel_at_period_end: bool
    display_name: str
    upgrade_available: bool
    manage_available: bool


async def _no_refresh(session: Any, family_id: uuid.UUID | None) -> None:
    return None


async def _nothing_disabled(session: Any, family_id: uuid.UUID) -> frozenset[str]:
    return frozenset()


async def _jobs_first(session: Any, family_id: uuid.UUID) -> bool:
    return True


async def _no_plan_usage(session: Any, family: Any, user: Any) -> PlanUsage | None:
    return None


@dataclass(frozen=True)
class EntitlementProvider:
    """What a family's plan allows. The defaults are the core's answer: there are no plans,
    so nothing is turned off and nobody waits. Seat and storage limits are not here: they are
    columns on ``families`` (``app/services/quota.py``), which a provider may write.

    Every callable takes the caller's session and must answer as the default does whenever
    plans do not apply on this deployment.
    """

    # Reload the provider's rows for this family before a decision that must not read a
    # stale identity map. (session, family id or None)
    refresh: Callable[[Any, uuid.UUID | None], Awaitable[None]] = _no_refresh
    # Feature-flag keys the family's plan turns off. (session, family id)
    disabled_features: Callable[[Any, uuid.UUID], Awaitable[frozenset[str]]] = _nothing_disabled
    # Whether the family's AI jobs go ahead of the others. (session, family id)
    jobs_first: Callable[[Any, uuid.UUID], Awaitable[bool]] = _jobs_first
    # The plan fields of the usage summary, or None: no plan applies. (session, family, user)
    usage: Callable[[Any, Any, Any], Awaitable[PlanUsage | None]] = _no_plan_usage
    # The plan name a hosted deployment shows while no plan applies to the family.
    early_access_label: str = "Early access"


_NO_PLANS = EntitlementProvider()


@dataclass(frozen=True)
class Decoys:
    """A watched table for security monitoring (``app/services/secops``) that an extension may
    register. The core registers none, so it seeds nothing and matches no event.

    The table and its migration belong to the extension. The core watches the table's scan
    counters, and the regional backup's ``pg_dump`` leaves its rows out."""

    # The watched table's name.
    table: str
    # Credential hashes the extension supplies, matched against ``secops_events``.
    subject_hashes: Callable[[], frozenset[bytes]]
    token_hashes: Callable[[], frozenset[bytes]]
    # Whether both sets are already derived. The collector asks this under its lock, so it
    # must not import or derive anything.
    loaded: Callable[[], bool]
    # (session, database readings) -> rows seeded. Runs in the engine tick's transaction.
    seed_if_empty: Callable[[Any, Any], Awaitable[int]]


@dataclass(frozen=True)
class OperatorAgent:
    """What agent triage (operator agent keys and the proposals they file) hangs on the core.

    Every callable but ``prune_proposals`` runs inside the caller's transaction and takes its
    session.
    """

    # An operator's sessions were revoked (``admin_sessions.revoke_operator_sessions_locked``),
    # after the chains: end the keys minted from them. (session, admin id, now, reason)
    on_operator_sessions_revoked: Callable[[Any, uuid.UUID, Any, str], Awaitable[None]]
    # Login erasure (``secops.erasure.scrub_login``), before the login's rows go: remove the
    # proposals that name it. (session, user id) -> rows deleted
    on_login_scrub: Callable[[Any, uuid.UUID], Awaitable[int]]
    # The nightly secops prune (``secops.prune.run_prune``). (now, monotonic deadline) -> deleted
    prune_proposals: Callable[[Any, float], Awaitable[int]]


@dataclass(frozen=True)
class Extension:
    api_version: int
    # Modules that define SQLAlchemy models. Imported at the end of ``app.models``, so the
    # tables are in ``Base.metadata`` wherever the core's own tables are.
    model_modules: tuple[str, ...] = ()
    # Routers to mount on the API router, under the same prefix as the core's.
    routers: Callable[[], Sequence[APIRouter]] | None = None
    # Worker jobs. Called with the worker's ``instrument`` wrapper, which every job should
    # be wrapped in so it shows in the job metrics.
    worker: Callable[[Instrument], WorkerJobs] | None = None
    # Called inside ``Settings.validate_for_production`` (production and staging). Raise to
    # refuse to start.
    validate_settings: Callable[[Settings], None] | None = None
    # Feature flags added to the known-flag list: (key, description, default).
    flags: tuple[tuple[str, str, bool], ...] = ()
    # Audit actions added to ``AuditAction``: (value, kept in the security retention class).
    audit_actions: tuple[tuple[str, bool], ...] = ()
    # The fixed reasons an audit reader may show for the extension's own actions: action value
    # -> reasons (``app/audit/log.py``). Any other stored reason reads as the fixed reason.
    audit_reasons: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    # Operator step-up purposes the extension's own routes ask for: purpose -> the minimum
    # ``AdminRole`` value (``app/services/admin_factors.py``). The stored CHECK constraint
    # (``app/models/admin_security.py``) must already admit the purpose.
    step_up_purposes: Mapping[str, str] = field(default_factory=dict)
    # Retired capability-link operations whose tombstone routes the extension registers:
    # (method, path template). Each answers the core's fixed 410 in every spelling
    # (``app/api/legacy_capabilities.py``).
    retired_links: tuple[tuple[str, str], ...] = ()
    # Live paths of the extension that a retired template also matches once normalised.
    retired_link_exceptions: tuple[str, ...] = ()
    # On-demand OCR capacity. The first extension that provides one is used.
    ocr_burst: OcrBurst | None = None
    # The Email-in processor disclosure this deployment shows, from the checked processor
    # metadata: (settings, processor, via, processing region, retention days, configured
    # disclosure) -> the disclosure to show, or None when the metadata is not one this
    # deployment accepts (no processor policy then). The first extension that provides one
    # is used; without one the configured disclosure is shown as it is.
    inbound_disclosure: Callable[[Settings, str, str, str, int, str], str | None] | None = None
    # Erasure of the extension's own tables.
    erasure: ErasureParticipant | None = None
    # The reviewed route policy of the extension's own routes: ``OperationKey`` ->
    # ``OperationPolicy``, generated into the extension's ``route_policy.py`` by
    # ``scripts/generate_route_policy.py``. A callable, because the types live in
    # ``app.route_policy``.
    operation_policies: Callable[[], Mapping[Any, Any]] | None = None
    # Schema migrations for the extension's own tables, run after the core's.
    migrations: Migrations | None = None
    # Retention rules for the extension's tables: table name -> ``retention.Rule``. A callable,
    # because ``Rule`` lives in ``app.services.retention``.
    retention_rules: Callable[[], Mapping[str, Any]] | None = None
    # Questionnaires the extension adds to the catalog. A callable, because ``Questionnaire``
    # lives in ``app.services.questionnaire_catalog``.
    questionnaires: Callable[[], Sequence[Any]] | None = None
    # The extension's tables that the encrypted backup and the portable archive leave out:
    # table name -> the written reason.
    backup_excluded: Mapping[str, str] = field(default_factory=dict)
    archive_excluded: Mapping[str, str] = field(default_factory=dict)
    # The public read-only demo. ``demo_enabled`` says whether the operator switched it on.
    # ``demo_user_resolver`` takes a session and returns the active demo login when the demo
    # is on AND seeded, else None. The core has neither: there is no demo without them.
    demo_enabled: Callable[[], bool] | None = None
    demo_user_resolver: Callable[[Any], Awaitable[Any | None]] | None = None
    # Called by the API with its job-queue connection once the queue is reachable: at
    # start-up, or later when Redis comes back. Must not raise.
    on_queue_ready: Callable[[Any], Awaitable[None]] | None = None
    # Commands for ``python -m app.cli``. Called with the argparse subparsers action; adds
    # its parsers and returns command name -> handler(parsed args).
    cli: Callable[[Any], Mapping[str, Callable[[Any], None]]] | None = None
    # What a family's plan allows. The first extension that provides one is used.
    entitlements: EntitlementProvider | None = None
    # Whether a new account may declare this country (the markets a service sells in). Asked
    # before registration looks the email up. (session, declared country) -> None when sign-up
    # is open to it, else the sentence to show. The core has no markets: open everywhere.
    signup_country_refusal: Callable[[Any, str | None], Awaitable[str | None]] | None = None
    # A request was authenticated and carried an ``X-Client`` header. Must never raise and
    # must not use the request's session. (redis or None, user id, lower-cased header value)
    on_authenticated: Callable[[Any, uuid.UUID, str], Awaitable[None]] | None = None
    # Openers for mailed-link capabilities (``app/services/capabilities.py``): purpose ->
    # opener(session, token), which returns a ``CapabilityReference`` or None. The purpose
    # names stay in the core's ``CapabilityPurpose``; one with no opener answers the uniform
    # 404, like an unknown token.
    capability_openers: Mapping[str, Callable[[Any, str], Awaitable[Any]]] = field(
        default_factory=dict
    )
    # Qualified names of the extension's handlers under /capabilities that resolve their
    # handle through ``app.api.capabilities._reference``: the limiter registry binds each to
    # the anonymous global gate, like the core's own adapters.
    capability_adapters: tuple[str, ...] = ()
    # Whole-database restore (``app/services/recovery/registry.py``): table name ->
    # ``registry.Policy`` for the extension's tables. A callable, because ``Policy`` and its
    # handler builders live in that module.
    recovery_policies: Callable[[], Mapping[str, Any]] | None = None
    # Security monitoring: the database decoy and agent triage.
    decoys: Decoys | None = None
    # Security monitoring rules beyond the core's basic tier: ``secops.rules.Rule`` values, and
    # rule id -> detector for those of custom shape (``secops.detectors.Detector``). Callables,
    # because those types live in ``app.services.secops``.
    secops_rules: Callable[[], Sequence[Any]] | None = None
    secops_detectors: Callable[[], Mapping[str, Any]] | None = None
    # Values the extension's own emitters add to a closed signal attribute: signal kind ->
    # attribute -> values (the ``provider`` of ``webhook.forged`` for its own webhooks).
    secops_attr_values: Mapping[str, Mapping[str, frozenset[str]]] = field(default_factory=dict)
    operator_agent: OperatorAgent | None = None
    # Reviewed limiter definitions for the extension's routes: id ->
    # ``ratelimit.LimiterDefinition``. Called with the settings the registry is built for.
    limiters: Callable[[Settings], Mapping[str, Any]] | None = None
    # Fixed hosts the extension's own code reaches, added to the outbound allowlist
    # (``app/security/outbound_hosts.py``).
    outbound_hosts: frozenset[str] = frozenset()
    # A deployment's own rule for the operator console host, asked by
    # ``Settings.operator_console`` after the core's checks: (settings, host) -> whether the
    # console may be served there. Every extension that provides one must allow the host.
    operator_console_host: Callable[[Settings, str], bool] | None = None


def extension_audit_reasons() -> dict[str, tuple[str, ...]]:
    """Every extension's fixed audit reasons, keyed by its own action values. An extension may
    give reasons only for the actions it adds."""
    out: dict[str, tuple[str, ...]] = {}
    for name, extension in loaded_extensions():
        own = {value for value, _ in extension.audit_actions}
        for value, reasons in extension.audit_reasons.items():
            if value not in own:
                raise ExtensionError(
                    f"extension {name!r} gives audit reasons for an action it does not add: "
                    f"{value!r}"
                )
            out[value] = tuple(reasons)
    return out


def extension_step_up_purposes(core: Mapping[str, Any]) -> dict[str, str]:
    """Every extension's operator step-up purposes: purpose -> minimum role value. A purpose
    the core already has is refused."""
    return _merged(
        core,
        "step-up purpose",
        [(n, e.step_up_purposes) for n, e in loaded_extensions() if e.step_up_purposes],
    )


def extension_audit_actions(core: set[str]) -> tuple[tuple[str, bool], ...]:
    """Every extension's audit actions. A value the core or an earlier extension already has
    is refused, as for flags."""
    seen = set(core)
    actions: list[tuple[str, bool]] = []
    for name, extension in loaded_extensions():
        for value, security in extension.audit_actions:
            if value in seen:
                raise ExtensionError(f"extension {name!r} redefines the audit action {value!r}")
            seen.add(value)
            actions.append((value, security))
    return tuple(actions)


def extension_retired_links() -> tuple[frozenset[tuple[str, str]], frozenset[str]]:
    """Every extension's retired capability-link operations and the live paths they spare."""
    operations: set[tuple[str, str]] = set()
    live: set[str] = set()
    for _, extension in loaded_extensions():
        operations.update(extension.retired_links)
        live.update(extension.retired_link_exceptions)
    return frozenset(operations), frozenset(live)


def extension_names(raw: str) -> tuple[str, ...]:
    """The module names in a ``DM_EXTENSIONS`` value: comma-separated, in order."""
    names = tuple(part.strip() for part in raw.split(",") if part.strip())
    for name in names:
        if not _MODULE_NAME.fullmatch(name):
            raise ExtensionError(f"DM_EXTENSIONS: {name!r} is not a module name")
    if len(set(names)) != len(names):
        raise ExtensionError("DM_EXTENSIONS names a module twice")
    return names


def _load(name: str) -> Extension:
    try:
        # Semgrep: extension names come from operator configuration, not requests.
        # nosemgrep: non-literal-import
        module = importlib.import_module(name)
    except ImportError as exc:
        raise ExtensionError(f"extension {name!r} could not be imported: {exc}") from exc
    extension = getattr(module, "EXTENSION", None)
    if not isinstance(extension, Extension):
        raise ExtensionError(f"extension {name!r} does not define EXTENSION")
    if extension.api_version != EXTENSION_API_VERSION:
        raise ExtensionError(
            f"extension {name!r} was built for extension API version "
            f"{extension.api_version}; this server has version {EXTENSION_API_VERSION}"
        )
    return extension


@lru_cache
def loaded_extensions() -> tuple[tuple[str, Extension], ...]:
    """The extensions named in ``DM_EXTENSIONS``, loaded once per process, in that order."""
    return tuple((name, _load(name)) for name in extension_names(get_settings().extensions))


def log_loaded_extensions() -> None:
    names = [name for name, _ in loaded_extensions()]
    logger.info("Extensions loaded: %s", ", ".join(names) if names else "none")


def import_extension_models() -> None:
    for _, extension in loaded_extensions():
        for module in extension.model_modules:
            # Semgrep: module names come from a loaded extension's own declaration.
            # nosemgrep: non-literal-import
            importlib.import_module(module)


def extension_routers() -> list[APIRouter]:
    return [
        router
        for _, extension in loaded_extensions()
        if extension.routers is not None
        for router in extension.routers()
    ]


def extension_worker_jobs(instrument: Instrument) -> WorkerJobs:
    jobs = [
        extension.worker(instrument)
        for _, extension in loaded_extensions()
        if extension.worker is not None
    ]
    return WorkerJobs(
        functions=[fn for job in jobs for fn in job.functions],
        cron_jobs=[cron for job in jobs for cron in job.cron_jobs],
    )


def validate_extension_settings(settings: Settings) -> None:
    for _, extension in loaded_extensions():
        if extension.validate_settings is not None:
            extension.validate_settings(settings)


def operator_console_host_allowed(settings: Settings, host: str) -> bool:
    return all(
        extension.operator_console_host(settings, host)
        for _, extension in loaded_extensions()
        if extension.operator_console_host is not None
    )


def extension_flags(core_keys: set[str]) -> list[tuple[str, str, bool]]:
    """Every extension's flags. A key that the core or an earlier extension already has is
    refused: the later definition would silently change the earlier flag's default."""
    seen = set(core_keys)
    flags: list[tuple[str, str, bool]] = []
    for name, extension in loaded_extensions():
        for flag in extension.flags:
            if flag[0] in seen:
                raise ExtensionError(f"extension {name!r} redefines the flag {flag[0]!r}")
            seen.add(flag[0])
            flags.append(flag)
    return flags


def extension_outbound_hosts() -> frozenset[str]:
    return frozenset(host for _, e in loaded_extensions() for host in e.outbound_hosts)


def ocr_burst() -> OcrBurst | None:
    """The on-demand OCR capacity an extension provides, or None: the core has none."""
    for _, extension in loaded_extensions():
        if extension.ocr_burst is not None:
            return extension.ocr_burst
    return None


def inbound_disclosure(
    settings: Settings, processor: str, via: str, region: str, days: int, disclosure: str
) -> str | None:
    """The Email-in disclosure to show, or None when an extension refuses the metadata."""
    for _, extension in loaded_extensions():
        if extension.inbound_disclosure is not None:
            return extension.inbound_disclosure(settings, processor, via, region, days, disclosure)
    return disclosure


def erasure_participants() -> list[ErasureParticipant]:
    return [e.erasure for _, e in loaded_extensions() if e.erasure is not None]


def erasure_side_effect_handler(
    kind: str,
) -> Callable[[dict[str, Any]], Awaitable[None]] | None:
    for participant in erasure_participants():
        handler = participant.side_effects.get(kind)
        if handler is not None:
            return handler
    return None


def _merged(
    core: Mapping[str, Any], what: str, parts: Sequence[tuple[str, Mapping[str, Any]]]
) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for name, part in parts:
        for key, value in part.items():
            if key in core or key in merged:
                raise ExtensionError(f"extension {name!r} redefines the {what} for {key!r}")
            merged[key] = value
    return merged


def extension_operation_policies(core: Mapping[Any, Any]) -> dict[Any, Any]:
    """Every loaded extension's reviewed route policies. A route the core already has is
    refused: an extension never replaces a core route's policy."""
    return _merged(
        core,
        "route policy",
        [
            (name, extension.operation_policies())
            for name, extension in loaded_extensions()
            if extension.operation_policies is not None
        ],
    )


def extension_operation_policy_modules() -> dict[str, str]:
    """Loaded extension name -> the file its route policies are generated into."""
    import importlib
    from pathlib import Path

    found = {}
    for name, extension in loaded_extensions():
        if extension.operation_policies is not None:
            # nosemgrep: non-literal-import -- imports an extension that is already loaded
            module = importlib.import_module(name)
            found[name] = str(Path(module.__file__ or "").resolve().parent / "route_policy.py")
    return found


def extension_retention_rules(core: Mapping[str, Any]) -> dict[str, Any]:
    """Every extension's retention rules. A table the core already has a rule for is refused."""
    return _merged(
        core,
        "retention rule",
        [(n, e.retention_rules()) for n, e in loaded_extensions() if e.retention_rules is not None],
    )


def extension_questionnaires(core: Mapping[str, Any]) -> dict[str, Any]:
    """Every extension's questionnaires by key. A key the core already has is refused."""
    return _merged(
        core,
        "questionnaire",
        [
            (n, {q.key: q for q in e.questionnaires()})
            for n, e in loaded_extensions()
            if e.questionnaires is not None
        ],
    )


def extension_backup_excluded(core: Mapping[str, str]) -> dict[str, str]:
    return _merged(
        core, "backup exclusion", [(n, e.backup_excluded) for n, e in loaded_extensions()]
    )


def extension_archive_excluded(core: Mapping[str, str]) -> dict[str, str]:
    return _merged(
        core, "archive exclusion", [(n, e.archive_excluded) for n, e in loaded_extensions()]
    )


def demo_enabled() -> bool:
    """Whether a public demo is switched on. False in the core: it has no demo."""
    return any(e.demo_enabled is not None and e.demo_enabled() for _, e in loaded_extensions())


def demo_user_resolver() -> Callable[[Any], Awaitable[Any | None]] | None:
    """The demo-login lookup an extension provides, or None: the core has no demo."""
    for _, extension in loaded_extensions():
        if extension.demo_user_resolver is not None:
            return extension.demo_user_resolver
    return None


async def run_queue_ready(pool: Any) -> None:
    for _, extension in loaded_extensions():
        if extension.on_queue_ready is not None:
            await extension.on_queue_ready(pool)


def extension_cli_commands(subparsers: Any) -> dict[str, Callable[[Any], None]]:
    """Add every extension's CLI commands. argparse refuses a command name used twice."""
    commands: dict[str, Callable[[Any], None]] = {}
    for _, extension in loaded_extensions():
        if extension.cli is not None:
            commands.update(extension.cli(subparsers))
    return commands


def entitlements() -> EntitlementProvider:
    """The entitlement provider, or the core's own answer: no plans, no limits."""
    for _, extension in loaded_extensions():
        if extension.entitlements is not None:
            return extension.entitlements
    return _NO_PLANS


async def signup_country_refusal(session: Any, country: str | None) -> str | None:
    """Why sign-up is closed to someone declaring ``country``, or None: it is open. The first
    refusal wins. With no extension the answer is always None."""
    for _, extension in loaded_extensions():
        if extension.signup_country_refusal is not None:
            refusal = await extension.signup_country_refusal(session, country)
            if refusal is not None:
                return refusal
    return None


async def notify_authenticated(redis: Any, user_id: uuid.UUID, client: str) -> None:
    for _, extension in loaded_extensions():
        if extension.on_authenticated is not None:
            await extension.on_authenticated(redis, user_id, client)


def capability_opener(purpose: str) -> Callable[[Any, str], Awaitable[Any]] | None:
    """The opener an extension provides for a capability purpose, or None: the core has none."""
    for _, extension in loaded_extensions():
        opener = extension.capability_openers.get(purpose)
        if opener is not None:
            return opener
    return None


def decoys() -> Decoys | None:
    """The watched table an extension registers, or None: the core registers none."""
    for _, extension in loaded_extensions():
        if extension.decoys is not None:
            return extension.decoys
    return None


def extension_secops_rules(core_ids: frozenset[str]) -> tuple[Any, ...]:
    """Every extension's security monitoring rules. An id the core or an earlier extension
    already has is refused: an extension never replaces a rule."""
    seen = set(core_ids)
    rules: list[Any] = []
    for name, extension in loaded_extensions():
        for rule in extension.secops_rules() if extension.secops_rules is not None else ():
            if rule.id in seen:
                raise ExtensionError(f"extension {name!r} redefines the secops rule {rule.id!r}")
            seen.add(rule.id)
            rules.append(rule)
    return tuple(rules)


def extension_secops_detectors(core: Mapping[str, Any]) -> dict[str, Any]:
    """Every extension's detectors. A rule id the core already has a detector for is refused."""
    return _merged(
        core,
        "secops detector",
        [
            (n, e.secops_detectors())
            for n, e in loaded_extensions()
            if e.secops_detectors is not None
        ],
    )


def extension_secops_attr_values(kind: str, name: str) -> frozenset[str]:
    """The values extensions add to the closed attribute ``name`` of the signal ``kind``."""
    values: frozenset[str] = frozenset()
    for _, extension in loaded_extensions():
        values |= extension.secops_attr_values.get(kind, {}).get(name, frozenset())
    return values


def operator_agents() -> list[OperatorAgent]:
    return [e.operator_agent for _, e in loaded_extensions() if e.operator_agent is not None]


def extension_recovery_policies(core: Mapping[str, Any]) -> dict[str, Any]:
    """Every extension's restore policies. A table the core already has one for is refused."""
    return _merged(
        core,
        "recovery policy",
        [
            (n, e.recovery_policies())
            for n, e in loaded_extensions()
            if e.recovery_policies is not None
        ],
    )


def extension_limiters(core: Mapping[str, Any], settings: Settings) -> dict[str, Any]:
    """Every extension's limiter definitions. An id the core already defines is refused."""
    return _merged(
        core,
        "limiter",
        [(n, e.limiters(settings)) for n, e in loaded_extensions() if e.limiters is not None],
    )


def extension_capability_adapters() -> tuple[str, ...]:
    """Every loaded extension's /capabilities handle adapters, by qualified name."""
    return tuple(a for _, e in loaded_extensions() for a in e.capability_adapters)


def extension_module_prefixes() -> tuple[str, ...]:
    """``"name."`` for each loaded extension: the route inventory follows calls into these
    modules as it does into the core's own (``app/route_policy.py``)."""
    return tuple(f"{name}." for name, _ in loaded_extensions())
