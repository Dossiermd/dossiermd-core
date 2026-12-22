"""Extension points (app/extensions.py).

The loader is tested in-process. What the application does with a loaded extension is
tested in a fresh interpreter, because the routers, worker lists, model metadata and flag
list are all built at import time.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

# These modules merge extension entries into their tables when first imported. Import
# them now, under the suite's own DM_EXTENSIONS, so a test below that loads the sample
# extension cannot be the first importer and leave the tables built from the sample alone.
import app.services.recovery.registry
import app.services.retention
import app.services.secops.detectors  # noqa: F401
from app import extensions
from app.config import Settings
from app.extensions import ExtensionError
from tests.edition import hosted

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = "tests.fixtures.sample_extension"
OLD_API = "tests.fixtures.sample_extension_old_api"


@pytest.fixture
def configured(monkeypatch: pytest.MonkeyPatch):
    """Load extensions from a chosen DM_EXTENSIONS value, without touching the app's own
    import-time registries."""

    def configure(value: str) -> None:
        monkeypatch.setattr(extensions, "get_settings", lambda: Settings(extensions=value))
        extensions.loaded_extensions.cache_clear()

    yield configure
    extensions.loaded_extensions.cache_clear()


def test_no_extension_is_loaded_by_default(configured) -> None:
    assert Settings.model_fields["extensions"].default == ""
    configured("")
    assert extensions.loaded_extensions() == ()
    assert extensions.ocr_burst() is None
    assert extensions.extension_routers() == []
    assert extensions.extension_flags(set()) == []
    jobs = extensions.extension_worker_jobs(lambda fn: fn)
    assert (list(jobs.functions), list(jobs.cron_jobs)) == ([], [])
    assert extensions.demo_enabled() is False
    assert extensions.demo_user_resolver() is None
    assert extensions.extension_secops_rules(frozenset()) == ()
    assert extensions.extension_secops_detectors({}) == {}


def test_only_named_modules_are_imported(configured) -> None:
    """An importable extension that DM_EXTENSIONS does not name stays unloaded."""
    for name in list(sys.modules):
        if name.startswith("tests.fixtures.sample_extension"):
            del sys.modules[name]
    configured("")
    assert extensions.loaded_extensions() == ()
    extensions.import_extension_models()
    assert not [n for n in sys.modules if n.startswith("tests.fixtures.sample_extension")]


def test_a_named_extension_is_loaded(configured) -> None:
    configured(f" {SAMPLE} ,")
    assert [name for name, _ in extensions.loaded_extensions()] == [SAMPLE]
    assert [r.prefix for r in extensions.extension_routers()] == ["/sample-extension"]
    assert extensions.extension_flags({"exercise"}) == [
        ("sample_extension_flag", "A flag added by the sample extension", False)
    ]


def test_data_registries_take_extension_entries(configured) -> None:
    configured(SAMPLE)
    assert list(extensions.extension_retention_rules({})) == ["sample_extension_notes"]
    assert extensions.extension_backup_excluded({}) == {"sample_extension_notes": "test fixture"}
    assert extensions.extension_archive_excluded({}) == {"sample_extension_notes": "test fixture"}
    assert extensions.ocr_burst() is not None
    [participant] = extensions.erasure_participants()
    assert participant.bridge_tables == {"sample_extension_bridges"}
    assert extensions.erasure_side_effect_handler("sample_cancel") is not None
    assert extensions.erasure_side_effect_handler("blob_delete") is None


async def test_without_an_entitlement_provider_nothing_is_limited(configured) -> None:
    """The core alone has no plans: no feature is turned off, no family waits behind
    another, the usage summary has no plan fields and no gift link opens."""
    import uuid

    from app.services import ai_queue, capabilities, feature_flags

    configured("")
    family_id = uuid.uuid4()
    provider = extensions.entitlements()
    await provider.refresh(None, family_id)
    assert await provider.usage(None, None, None) is None
    assert await feature_flags.target_plan_disabled_features(None, family_id) == frozenset()  # type: ignore[arg-type]
    assert await ai_queue.ai_job_priority(None, family_id) == ai_queue.PRIORITY_PREMIUM  # type: ignore[arg-type]
    assert extensions.capability_opener("gift") is None
    assert "gift" not in capabilities._SQL_OPENERS
    # No hook is registered: the notification does nothing.
    await extensions.notify_authenticated(None, family_id, "web")


async def test_the_core_asks_the_entitlement_provider(configured) -> None:
    import uuid

    from app.services import ai_queue, feature_flags
    from tests.fixtures.sample_extension import HOOK_CALLS

    configured(SAMPLE)
    HOOK_CALLS.clear()
    family_id = uuid.uuid4()
    assert await feature_flags.target_plan_disabled_features(None, family_id) == {"exercise"}  # type: ignore[arg-type]
    assert await ai_queue.ai_job_priority(None, family_id) == ai_queue.PRIORITY_FREE  # type: ignore[arg-type]
    usage = await extensions.entitlements().usage(None, None, None)
    assert usage is not None and usage.display_name == "Sample plan"
    opener = extensions.capability_opener("gift")
    assert opener is not None
    reference = await opener(None, "token")
    assert (reference.purpose, reference.authority_hash) == ("gift", "hash-of-token")
    await extensions.notify_authenticated(None, family_id, "web")
    assert HOOK_CALLS == [("authenticated", family_id, "web")]


@pytest.mark.parametrize(
    "merge",
    [
        extensions.extension_retention_rules,
        extensions.extension_backup_excluded,
        extensions.extension_archive_excluded,
    ],
)
def test_an_entry_the_core_already_has_is_refused(configured, merge) -> None:
    configured(SAMPLE)
    with pytest.raises(ExtensionError, match="redefines"):
        merge({"sample_extension_notes": "the core's own entry"})


async def test_a_side_effect_with_no_handler_fails_and_is_never_dropped(configured) -> None:
    """An erased family's external side effect must not complete silently on a server that
    runs without the extension that knows how to carry it out."""
    from app.models.erasure import ErasureSideEffect
    from app.services.erasure import outbox

    effect = ErasureSideEffect(kind="sample_cancel", payload={"external_id": "ext_1"})
    configured("")
    with pytest.raises(RuntimeError, match="no handler is loaded"):
        await outbox._run_one(None, effect)  # type: ignore[arg-type]

    configured(SAMPLE)
    from tests.fixtures.sample_extension import SIDE_EFFECTS_RUN

    SIDE_EFFECTS_RUN.clear()
    await outbox._run_one(None, effect)  # type: ignore[arg-type]
    assert SIDE_EFFECTS_RUN == [{"external_id": "ext_1"}]


async def test_the_demo_and_queue_hooks_reach_the_extension(configured) -> None:
    configured("")
    await extensions.run_queue_ready(object())  # nothing to call, nothing raised

    configured(SAMPLE)
    from tests.fixtures import sample_extension

    assert extensions.demo_enabled() is True
    resolve = extensions.demo_user_resolver()
    assert resolve is not None
    assert await resolve(None) is sample_extension.DEMO_USER
    pool = object()
    sample_extension.QUEUES_READY.clear()
    await extensions.run_queue_ready(pool)
    assert sample_extension.QUEUES_READY == [pool]


def test_an_extension_adds_cli_commands(configured) -> None:
    from app import cli

    configured("")
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["sample-extension-command"])

    configured(SAMPLE)
    from tests.fixtures import sample_extension

    sample_extension.CLI_RUN.clear()
    cli._dispatch(cli.build_parser().parse_args(["sample-extension-command", "--word", "ran"]))
    assert sample_extension.CLI_RUN == ["ran"]


_DEMO_PROBE = """
import asyncio, json
import httpx
from app.api import auth
from app.db import get_session
from app.deps import get_redis
from app.main import app
from app.worker.main import WorkerSettings

async def no_session():
    yield None

async def admitted(*args, **kwargs):
    return None

# Admission needs the security store; this probe is about what follows it.
auth.admit_request = admitted

async def main():
    app.dependency_overrides[get_session] = no_session
    app.dependency_overrides[get_redis] = lambda: None
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        info = await client.get("/instance-info")
        demo = await client.post("/auth/demo-session")
    paths = sorted(p for p in app.openapi()["paths"] if "demo" in p)
    jobs = [getattr(f, "name", None) or f.__name__ for f in WorkerSettings.functions]
    print(json.dumps({
        "info": info.json(),
        "session": [demo.status_code, demo.json()],
        "paths": paths,
        "jobs": sorted(j for j in jobs if "demo" in j),
    }))

asyncio.run(main())
"""


def test_the_core_alone_declares_the_demo_session_and_has_no_demo() -> None:
    """The demo is the hosted extension's. The core keeps the one operation the public
    clients call, answers "not available" there, and has no other demo route or job."""
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _DEMO_PROBE],
        cwd=ROOT,
        env={**os.environ, "DM_EXTENSIONS": "", "DM_DEMO_ENABLED": "true"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {
        "info": {"demo_enabled": False},
        "session": [404, {"detail": "demo is not available"}],
        "paths": ["/auth/demo-session"],
        "jobs": [],
    }


def test_another_api_version_is_refused(configured) -> None:
    configured(OLD_API)
    with pytest.raises(ExtensionError, match="extension API version"):
        extensions.loaded_extensions()


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("tests.fixtures.no_such_extension", "could not be imported"),
        ("json", "does not define EXTENSION"),
        ("../evil", "not a module name"),
        ("os; import evil", "not a module name"),
        (f"{SAMPLE},{SAMPLE}", "twice"),
    ],
)
def test_a_bad_dm_extensions_value_stops_start_up(configured, value: str, message: str) -> None:
    configured(value)
    with pytest.raises(ExtensionError, match=message):
        extensions.loaded_extensions()


def test_a_flag_the_core_already_has_is_refused(configured) -> None:
    configured(SAMPLE)
    with pytest.raises(ExtensionError, match="redefines the flag"):
        extensions.extension_flags({"sample_extension_flag"})


def test_audit_reasons_and_step_up_purposes_come_from_the_extension(
    configured, monkeypatch
) -> None:
    import dataclasses

    configured(SAMPLE)
    assert extensions.extension_audit_reasons() == {"sample_extension_action": ("sample reason",)}
    assert extensions.extension_step_up_purposes({}) == {"sample_extension_purpose": "admin"}
    with pytest.raises(ExtensionError, match="redefines the step-up purpose"):
        extensions.extension_step_up_purposes({"sample_extension_purpose": "admin"})
    # Reasons only for the extension's own actions: never a way to widen a core action's.
    [(name, sample)] = extensions.loaded_extensions()
    widened = dataclasses.replace(sample, audit_reasons={"record_update": ("anything",)})
    with monkeypatch.context() as patched:
        patched.setattr(extensions, "loaded_extensions", lambda: ((name, widened),))
        with pytest.raises(ExtensionError, match="does not add"):
            extensions.extension_audit_reasons()


def test_the_loaded_set_is_logged(configured, caplog: pytest.LogCaptureFixture) -> None:
    configured(SAMPLE)
    with caplog.at_level(logging.INFO, logger="app.extensions"):
        extensions.log_loaded_extensions()
    assert f"Extensions loaded: {SAMPLE}" in caplog.text
    configured("")
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="app.extensions"):
        extensions.log_loaded_extensions()
    assert "Extensions loaded: none" in caplog.text


def _private_console(origin: str) -> Settings:
    return Settings(
        environment="production",
        admin_private=True,
        admin_console_origin=origin,
        browser_admin_origins=[origin],
    )


@pytest.mark.parametrize(
    "origin",
    [
        "http://ops-admin.private.example.test",
        "https://ops-admin.private.example.test:8443",
        "http://localhost:7402",
    ],
)
def test_a_private_console_is_https_on_the_default_port(configured, origin: str) -> None:
    configured("")
    with pytest.raises(ValueError, match="operator console configuration"):
        _private_console(origin).operator_console()


def test_an_extension_narrows_the_operator_console_host(configured) -> None:
    allowed = "https://ops-admin.private.example.test"
    refused = "https://refused-by-sample.private.example.test"
    configured("")
    assert _private_console(allowed).operator_console().rp_id == "ops-admin.private.example.test"
    assert _private_console(refused).operator_console().origin == refused
    configured(SAMPLE)
    assert _private_console(allowed).operator_console().origin == allowed
    with pytest.raises(ValueError, match="operator console configuration"):
        _private_console(refused).operator_console()


def test_start_up_logs_the_loaded_set() -> None:
    """The API and the worker both log it, after the production checks."""
    for path in ("app/main.py", "app/worker/main.py"):
        assert "log_loaded_extensions()" in (ROOT / path).read_text(encoding="utf-8")


_PROBE = """
import json
from fastapi import FastAPI
from app.api import api_router, public
from app.models.base import Base
from app.services.feature_flags import KNOWN_FLAGS
from app.worker.main import WorkerSettings
from app.config import Settings

def refused(url):
    settings = Settings(environment="production", web_base_url=url)
    try:
        settings.validate_for_production()
    except Exception as exc:
        return str(exc)
    return ""

def name(fn):
    return getattr(fn, "name", None) or fn.__name__

app = FastAPI()
app.include_router(api_router)
paths = app.openapi()["paths"]
included = [r.original_router for r in api_router.routes]

print(json.dumps({
    "route": "/sample-extension/ping" in paths,
    "wildcards_last": included[-1] is public.router,
    "table": "sample_extension_notes" in Base.metadata.tables,
    "flag": [f for f in KNOWN_FLAGS if f[0] == "sample_extension_flag"],
    "job": "sample_extension_job" in [name(f) for f in WorkerSettings.functions],
    "cron": "cron:sample_extension_cron" in [c.name for c in WorkerSettings.cron_jobs],
    "validator": "sample extension refused" in refused("https://refused-by-sample-extension.example"),
}))
"""


def _probe(dm_extensions: str) -> dict[str, object]:
    env = {**os.environ, "DM_EXTENSIONS": dm_extensions}
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", _PROBE],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_the_application_uses_every_extension_point() -> None:
    with_extension = _probe(SAMPLE)
    # Extension routers sit before the core's wildcard routes, never after them.
    assert with_extension.pop("wildcards_last") is True
    assert with_extension == {
        "route": True,
        "table": True,
        "flag": [["sample_extension_flag", "A flag added by the sample extension", False]],
        "job": True,
        "cron": True,
        "validator": True,
    }


def test_the_application_is_unchanged_without_an_extension() -> None:
    without = _probe("")
    without.pop("wildcards_last")
    assert without == {
        "route": False,
        "table": False,
        "flag": [],
        "job": False,
        "cron": False,
        "validator": False,
    }


def test_erasure_and_retention_import_no_billing_or_support_code() -> None:
    """The erasure engine and the retention sweep reach private data only through the
    extension registries (cut effects, sweeps, side-effect handlers, retention rules), never by
    importing billing, payment or support code."""
    paths = [*(ROOT / "app/services/erasure").rglob("*.py"), ROOT / "app/services/retention.py"]
    importing = re.compile(
        r"^\s*(from|import)\s+\S*(billing|payment|support|referral|gift_card|reward|promo)",
        re.MULTILINE,
    )
    assert len(paths) > 2
    assert [
        str(path.relative_to(ROOT))
        for path in paths
        if importing.search(path.read_text(encoding="utf-8"))
    ] == []


def test_an_extension_reviews_its_own_routes_and_cannot_review_a_core_one(
    configured, monkeypatch, tmp_path
) -> None:
    from scripts import generate_route_policy as generator

    configured("")
    assert generator.extension_review_dirs() == {}
    configured(SAMPLE)
    assert generator.extension_review_dirs() == {}
    core = {
        name: json.loads((ROOT / f"tests/snapshots/route-policy-{name}.json").read_text())
        for name in ("review", "baseline", "legacy-debt")
    }
    directory = tmp_path / "route_policy_review"
    directory.mkdir()

    def write(path):
        row = json.loads(json.dumps(core["review"]["operations"][0]))
        row["key"]["path"] = path or row["key"]["path"]
        row["legacy_cost_debt"] = None
        for name, operations in (("review", [row]), ("baseline", []), ("legacy-debt", [])):
            (directory / f"route-policy-{name}.json").write_text(
                json.dumps({"schema_version": 1, "operations": operations})
            )
        return generator.OperationKey(row["key"]["method"], row["key"]["path"])

    monkeypatch.setattr(sys.modules[SAMPLE], "__file__", str(tmp_path / "__init__.py"))
    assert generator.extension_review_dirs() == {SAMPLE: directory}
    key = write("/sample-only")
    policies, _, _, _, owners = generator.load_inputs()
    assert policies[key].key == key
    assert dict(owners) == {key: SAMPLE}
    write(None)
    with pytest.raises(generator.InventoryError, match="extension_review_row"):
        generator.load_inputs()


def test_capability_openers_and_recovery_policies_come_from_the_extension(configured) -> None:
    configured("")
    assert extensions.capability_opener("support") is None
    assert extensions.extension_recovery_policies({}) == {}
    assert extensions.extension_module_prefixes() == ()
    configured(SAMPLE)
    assert extensions.capability_opener("support") is not None
    assert extensions.capability_opener("report") is None
    assert list(extensions.extension_recovery_policies({})) == ["sample_extension_notes"]
    assert extensions.extension_module_prefixes() == (f"{SAMPLE}.",)
    with pytest.raises(ExtensionError, match="redefines the recovery policy"):
        extensions.extension_recovery_policies({"sample_extension_notes": object()})


async def test_a_capability_purpose_with_no_opener_answers_like_an_unknown_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException

    from app.services import capabilities

    async def admit(*args: object, **kwargs: object) -> None:
        return None

    class Session:
        async def rollback(self) -> None:
            return None

    monkeypatch.setattr(capabilities, "admit_capability_request", admit)
    monkeypatch.setattr(capabilities.admission, "network_guess_admit", admit)
    monkeypatch.setattr(capabilities, "client_identity", lambda request: None)
    monkeypatch.setattr(capabilities, "capability_opener", lambda purpose: None)
    with pytest.raises(HTTPException) as refused:
        await capabilities.open_capability(
            Session(),  # type: ignore[arg-type]
            None,
            None,  # type: ignore[arg-type]
            purpose="support",
            token="x" * 43,
        )
    assert refused.value.status_code == 404


# --- Security monitoring: the database decoy and agent triage -----------------------------


def test_security_monitoring_hooks_do_nothing_without_an_extension(configured) -> None:
    from app.services.ratelimit import limiter_registry

    configured("")
    assert extensions.decoys() is None
    assert extensions.operator_agents() == []
    assert extensions.extension_limiters({}, Settings()) == {}
    registry = limiter_registry(Settings())
    assert not [id for id in registry if id.startswith("admin.secops.agent")]
    assert extensions.extension_capability_adapters() == ()


def test_capability_adapters_come_from_the_extension(configured) -> None:
    """An extension's /capabilities adapters are bound to the anonymous global gate."""
    from app.services.ratelimit import limiter_registry

    configured(SAMPLE)
    adapter = "tests.fixtures.sample_extension.capability_adapter"
    assert extensions.extension_capability_adapters() == (adapter,)
    chains = [
        ref.call_chain for ref in limiter_registry(Settings())["anonymous.global"].enforcement
    ]
    assert any(chain and chain[0] == adapter for chain in chains)


def test_limiters_come_from_the_extension(configured) -> None:
    from app.services.ratelimit import limiter_registry

    configured(SAMPLE)
    assert limiter_registry(Settings())["sample_extension.ping"].ceiling == 5
    with pytest.raises(ExtensionError, match="redefines the limiter"):
        extensions.extension_limiters({"sample_extension.ping": object()}, Settings())


def test_secops_rules_come_from_the_extension(configured) -> None:
    """The advanced tier's rules and detectors arrive through the extension; it never
    replaces a rule or a detector the core already has."""
    configured(SAMPLE)
    [rule] = extensions.extension_secops_rules(frozenset({"platform.key_integrity"}))
    assert (rule.id, rule.title) == ("sample.rule", "Sample rule")
    assert list(extensions.extension_secops_detectors({"platform.key_integrity": object()})) == [
        "sample.rule"
    ]
    with pytest.raises(ExtensionError, match="redefines the secops rule 'sample.rule'"):
        extensions.extension_secops_rules(frozenset({"sample.rule"}))
    with pytest.raises(ExtensionError, match="redefines the secops detector"):
        extensions.extension_secops_detectors({"sample.rule": object()})


def test_the_core_alone_runs_only_the_basic_tier() -> None:
    """With no extension loaded, the engine runs the core's rules: the basic tier."""
    from app.services.secops.detectors import CORE_DETECTORS, CUSTOM
    from app.services.secops.rules import CORE_RULES, PUBLIC_RULE_IDS, RULES

    assert {rule.id for rule in CORE_RULES} <= PUBLIC_RULE_IDS
    assert set(CORE_DETECTORS) <= PUBLIC_RULE_IDS
    if not hosted():
        assert RULES == CORE_RULES
        assert CUSTOM == CORE_DETECTORS


async def test_the_decoy_is_asked_for_only_through_the_extension(configured) -> None:
    """Without an extension no event is a decoy's; with one, the collector matches its
    identities, but only once they are loaded."""
    from types import SimpleNamespace

    from app.services.secops import collector
    from tests.fixtures import sample_extension as sample

    row = SimpleNamespace(subject_hash=sample.DECOY_SUBJECT, token_hash=None)
    by_token = SimpleNamespace(subject_hash=None, token_hash=sample.DECOY_TOKEN)
    configured("")
    assert collector._is_decoy(row) is False  # type: ignore[arg-type]

    configured(SAMPLE)
    assert collector._is_decoy(row) is True  # type: ignore[arg-type]
    assert collector._is_decoy(by_token) is True  # type: ignore[arg-type]
    assert collector._is_decoy(SimpleNamespace(subject_hash=b"x", token_hash=None)) is False  # type: ignore[arg-type]
    sample.DECOYS_LOADED[0] = False
    try:
        assert collector._is_decoy(row) is False  # type: ignore[arg-type]
    finally:
        sample.DECOYS_LOADED[0] = True


def test_the_decoy_table_is_named_only_by_the_extension(
    configured, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The core names no decoy table. The one an extension registers is the table the database
    sensors watch and the one whose rows the regional backup's pg_dump leaves out."""
    from app.security import exec_guard
    from app.services.secops import posture, sensors
    from app.services.secops.db_sensors import DbReadings

    readings = DbReadings(
        unsupported=False,
        activity_visible=True,
        copy_visible=True,
        stats_visible=True,
        unknown_apps=(),
        copy_out=0,
        role_hash="r",
        decoy_scans=None,
        decoy_live=None,
        audit_deletes=0,
        audit_live=10,
    )
    baseline = {"taken_at": "2026-11-06T12:00:00+00:00", "decoy_scans": None, "audit_deletes": 0}
    monkeypatch.setattr(sensors, "is_fresh", lambda *_args: True)
    try:
        configured("")
        exec_guard.pg_dump_flags.cache_clear()
        assert exec_guard.pg_dump_flags() == ("--format=custom", "--no-password")
        states = sensors._database_states(baseline, None, tick_fresh=True)  # type: ignore[arg-type]
        assert (states["decoy"], states["db_stats"]) == ("off", "live")
        assert posture._decoy(readings)[0] == "ok"

        configured(SAMPLE)
        exec_guard.pg_dump_flags.cache_clear()
        assert exec_guard.pg_dump_flags()[-1] == "--exclude-table-data=sample_extension_decoy"
        states = sensors._database_states(baseline, None, tick_fresh=True)  # type: ignore[arg-type]
        assert (states["decoy"], states["db_stats"]) == ("unsupported", "unsupported")
        assert posture._decoy(readings)[0] == "fail"
    finally:
        exec_guard.pg_dump_flags.cache_clear()


async def test_agent_triage_is_called_from_the_prune_and_the_login_scrub(
    configured, monkeypatch: pytest.MonkeyPatch
) -> None:
    import uuid
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock, MagicMock

    from app.services.secops import erasure, prune
    from tests.fixtures import sample_extension as sample

    async def nothing(*_args: object, **_kwargs: object) -> int:
        return 0

    monkeypatch.setattr(prune, "_clear_entities", nothing)
    monkeypatch.setattr(prune, "_delete_expired", nothing)
    session = MagicMock()
    session.execute = AsyncMock(return_value=MagicMock(rowcount=0))
    user_id, now = uuid.uuid4(), datetime.now(UTC)

    configured("")
    assert "agent_proposals" not in await prune.run_prune(now=now)
    assert (await erasure.scrub_login(session, user_id=user_id, email=None))["proposals"] == 0

    configured(SAMPLE)
    sample.AGENT_CALLS.clear()
    assert (await prune.run_prune(now=now))["agent_proposals"] == 3
    assert (await erasure.scrub_login(session, user_id=user_id, email=None))["proposals"] == 2
    assert sample.AGENT_CALLS == [("prune", now), ("scrub", user_id)]


async def test_sign_up_is_open_everywhere_without_an_extension(configured) -> None:
    configured("")
    assert await extensions.signup_country_refusal(None, "RU") is None
    assert await extensions.signup_country_refusal(None, None) is None
