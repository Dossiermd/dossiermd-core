"""A tiny extension that uses every extension point (tests/test_extensions.py).

Loaded only when a test names it in ``DM_EXTENSIONS``. Like a real extension, this module
imports nothing from ``app`` but ``app.extensions``; routers and jobs are built on demand.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.extensions import (
    EXTENSION_API_VERSION,
    Decoys,
    EntitlementProvider,
    ErasureParticipant,
    Extension,
    Instrument,
    Migrations,
    OcrBurst,
    OperatorAgent,
    PlanUsage,
    WorkerJobs,
)

if TYPE_CHECKING:
    from fastapi import APIRouter

    from app.config import Settings


def _routers() -> Sequence[APIRouter]:
    from tests.fixtures.sample_extension.routes import router

    return [router]


def _worker(instrument: Instrument) -> WorkerJobs:
    from arq import cron

    from tests.fixtures.sample_extension.jobs import sample_extension_cron, sample_extension_job

    return WorkerJobs(
        functions=[instrument(sample_extension_job)],
        cron_jobs=[cron(instrument(sample_extension_cron), hour=4, minute=59)],  # type: ignore[arg-type]
    )


def _validate_settings(settings: Settings) -> None:
    if settings.web_base_url.rstrip("/").endswith("refused-by-sample-extension.example"):
        raise ValueError("sample extension refused these settings")


def _retention_rules() -> Mapping[str, Any]:
    from app.services.retention import Rule

    return {"sample_extension_notes": Rule("kept", reason="Test fixture; holds no data.")}


SIDE_EFFECTS_RUN: list[dict[str, Any]] = []


async def _sample_cancel(payload: dict[str, Any]) -> None:
    SIDE_EFFECTS_RUN.append(payload)


async def _open_support(session: Any, token: str) -> Any:
    return None


def _recovery_policies() -> Mapping[str, Any]:
    from app.services.recovery.registry import Policy

    return {"sample_extension_notes": Policy("preserve", frozenset(), "Test fixture.")}


async def _no_worker(redis: Any) -> str | None:
    return None


DEMO_USER = object()
QUEUES_READY: list[Any] = []
CLI_RUN: list[Any] = []


async def _demo_user(session: Any) -> Any:
    return DEMO_USER


async def _on_queue_ready(pool: Any) -> None:
    QUEUES_READY.append(pool)


def _cli(subparsers: Any) -> Mapping[str, Any]:
    parser = subparsers.add_parser("sample-extension-command")
    parser.add_argument("--word", default="none")
    return {"sample-extension-command": lambda args: CLI_RUN.append(args.word)}


HOOK_CALLS: list[tuple[Any, ...]] = []


async def _refresh(session: Any, family_id: uuid.UUID | None) -> None:
    HOOK_CALLS.append(("refresh", family_id))


async def _disabled_features(session: Any, family_id: uuid.UUID) -> frozenset[str]:
    return frozenset({"exercise"})


async def _jobs_first(session: Any, family_id: uuid.UUID) -> bool:
    return False


async def _usage(session: Any, family: Any, user: Any) -> PlanUsage | None:
    return PlanUsage(
        plan="sample",
        status="active",
        trial_ends_at=None,
        current_period_end=None,
        cancel_at_period_end=False,
        display_name="Sample plan",
        upgrade_available=True,
        manage_available=False,
    )


async def _on_authenticated(redis: Any, user_id: uuid.UUID, client: str) -> None:
    HOOK_CALLS.append(("authenticated", user_id, client))


async def _open_gift(session: Any, token: str) -> Any:
    from app.services.capabilities import _ref

    return _ref("gift", "gift", uuid.UUID(int=1), "hash-of-" + token, None)


# Security monitoring: a decoy with one identity of each kind, and an agent that records
# what the core told it.
DECOY_SUBJECT = b"sample-decoy-subject"
DECOY_TOKEN = b"sample-decoy-token"
DECOYS_LOADED = [True]
AGENT_CALLS: list[tuple[Any, ...]] = []


async def _seed_decoys(session: Any, readings: Any) -> int:
    AGENT_CALLS.append(("seed", readings))
    return 5


async def _on_operator_sessions_revoked(session: Any, admin_id: Any, now: Any, reason: str) -> None:
    AGENT_CALLS.append(("revoked", admin_id, reason))


async def _on_login_scrub(session: Any, user_id: Any) -> int:
    AGENT_CALLS.append(("scrub", user_id))
    return 2


async def _prune_proposals(now: Any, deadline: float) -> int:
    AGENT_CALLS.append(("prune", now))
    return 3


def _secops_rules() -> Sequence[Any]:
    # Called while the rule module is still being imported: only `Rule` is defined yet.
    from app.services.secops.rules import Rule

    return [
        Rule(
            id="sample.rule",
            title="Sample rule",
            category="platform",
            severity="low",
            mode="shadow",
            attack_id="T1562.001",
            entity_type="instance",
            shape="custom",
            kinds=(),
            window_seconds=300,
            threshold=1,
            metric="custom",
            description="a sample extension rule",
            runbook="Nothing to do: the sample extension raised it.",
        )
    ]


async def _sample_detector(session: Any, rule: Any, window: Any, context: Any) -> list[Any]:
    return []


def _limiters(settings: Settings) -> Mapping[str, Any]:
    from app.services.ratelimit import EnforcementRef, LimiterDefinition

    ref = EnforcementRef("tests.fixtures.sample_extension.routes.ping", kind="service-call")
    return {
        "sample_extension.ping": LimiterDefinition(
            "sample_extension.ping", "network", 5, 60, None, 1.0, "closed", None, None, (ref,)
        )
    }


EXTENSION = Extension(
    api_version=EXTENSION_API_VERSION,
    model_modules=("tests.fixtures.sample_extension.models",),
    migrations=Migrations(
        script_location=str(Path(__file__).resolve().parent / "migrations"),
        version_table="alembic_version_sample",
    ),
    routers=_routers,
    worker=_worker,
    validate_settings=_validate_settings,
    operator_console_host=lambda settings, host: not host.startswith("refused-by-sample."),
    flags=(("sample_extension_flag", "A flag added by the sample extension", False),),
    audit_actions=(("sample_extension_action", False),),
    audit_reasons={"sample_extension_action": ("sample reason",)},
    step_up_purposes={"sample_extension_purpose": "admin"},
    ocr_burst=OcrBurst(enabled=lambda: True, ensure_worker=_no_worker),
    erasure=ErasureParticipant(
        bridge_tables=frozenset({"sample_extension_bridges"}),
        side_effects={"sample_cancel": _sample_cancel},
    ),
    retention_rules=_retention_rules,
    backup_excluded={"sample_extension_notes": "test fixture"},
    archive_excluded={"sample_extension_notes": "test fixture"},
    demo_enabled=lambda: True,
    demo_user_resolver=_demo_user,
    on_queue_ready=_on_queue_ready,
    cli=_cli,
    entitlements=EntitlementProvider(
        refresh=_refresh,
        disabled_features=_disabled_features,
        jobs_first=_jobs_first,
        usage=_usage,
    ),
    on_authenticated=_on_authenticated,
    capability_openers={"gift": _open_gift, "support": _open_support},
    capability_adapters=("tests.fixtures.sample_extension.capability_adapter",),
    recovery_policies=_recovery_policies,
    operation_policies=lambda: {"sample-policy": object()},
    decoys=Decoys(
        table="sample_extension_decoy",
        subject_hashes=lambda: frozenset({DECOY_SUBJECT}),
        token_hashes=lambda: frozenset({DECOY_TOKEN}),
        loaded=lambda: DECOYS_LOADED[0],
        seed_if_empty=_seed_decoys,
    ),
    secops_rules=_secops_rules,
    secops_detectors=lambda: {"sample.rule": _sample_detector},
    operator_agent=OperatorAgent(
        on_operator_sessions_revoked=_on_operator_sessions_revoked,
        on_login_scrub=_on_login_scrub,
        prune_proposals=_prune_proposals,
    ),
    limiters=_limiters,
)
