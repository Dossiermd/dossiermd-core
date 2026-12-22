"""The docs site's Config lab (devdocs/docs/playground/config-lab.mdx) re-implements the
start-up checks in TypeScript so a self-hoster can check a `.env` in the browser. This suite
pins that copy to the real code: every case in the shared fixture
`devdocs/src/components/playground/config/cases.json` runs here through the real
`Settings`, `validate_for_production`, `validate_kms_probe_settings`, the API's master-key
check and the key service's own start-up code, and must name exactly the settings the lab's
own suite (`config/checks.test.ts`) names. It also checks the lab's copies of the Compose
environment blocks and the settings' types against their sources, and that the generator's
production output (a fixture case) is what the install guide tells a reader to write.

The fixture holds fixed test secrets, never real ones.
"""

from __future__ import annotations

import base64
import json
import os
import re
import runpy
import types
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin
from uuid import UUID

import pytest
import yaml
from pydantic import SecretStr, ValidationError
from pydantic_settings import NoDecode
from pydantic_settings.exceptions import SettingsError

from app.config import Settings
from app.main import _verify_master_key_loadable

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "devdocs/src/components/playground/config"
FIXTURE = json.loads((LAB / "cases.json").read_text(encoding="utf-8"))
COMPOSE = json.loads((LAB / "compose.json").read_text(encoding="utf-8"))
FIELDS = json.loads((LAB / "fields.json").read_text(encoding="utf-8"))

_NAME = re.compile(r"DM_[A-Z0-9_]+")
_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(:([-?])([^}]*))?\}")

# Messages from Settings' model validators that name no setting. The lab names this one.
_MODEL_MESSAGES = {
    "Patient and operator browser origins must be separate.": "DM_BROWSER_ADMIN_ORIGINS",
    "Loopback cookies require development and loopback origins.": "DM_BROWSER_COOKIE_MODE",
    "Verified tailnet ingress is deferred; select unverified_proxy.": "DM_CLIENT_IP_MODE",
}
_KMS_TOKENS = ("DM_KMS_SERVICE_TOKEN", "DM_KMS_WORKER_TOKEN", "DM_KMS_PROBE_TOKEN")
_KMS_INTS = ("DM_KMS_SPREAD_WINDOW_SECONDS", "DM_KMS_API_SPREAD_ALERT", "DM_KMS_API_SPREAD_LIMIT")


# --- the environment each container sees --------------------------------------------------


def _interpolate(template: str, env: dict[str, str]) -> str:
    """Compose's `${VAR:-default}` (unset or empty takes the default), `${VAR}` and
    `${VAR:?message}` (required: Compose refuses to start without it, so the lab reads it as
    empty and the component's own check names it)."""

    def one(match: re.Match[str]) -> str:
        value = env.get(match[1], "")
        return (value or match[4]) if match[3] == "-" else value

    return _VAR.sub(one, template)


def _components(env: dict[str, str], run: str) -> dict[str, dict[str, str]]:
    if run == "direct":
        return {"api": dict(env)}
    out = {}
    for service in ("api", "worker"):
        block = dict(COMPOSE["services"][service])
        if run == "compose-local":
            block.update(COMPOSE["localKeyOverride"][service])
        out[service] = {**env, **{k: _interpolate(v, env) for k, v in block.items()}}
    if run == "compose":
        out["kms"] = {k: _interpolate(v, env) for k, v in COMPOSE["services"]["kms"].items()}
    return out


@contextmanager
def _environ(env: dict[str, str]) -> Iterator[None]:
    saved = dict(os.environ)
    try:
        for key in list(os.environ):
            if key.upper().startswith("DM_"):
                del os.environ[key]
        os.environ.update(env)
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


# --- what the real code refuses, as setting names ------------------------------------------


def _first_name(message: str) -> str:
    match = _NAME.search(message)
    assert match, f"a start-up message names no setting; teach the lab and this test: {message!r}"
    return match[0]


def _validation_names(exc: ValidationError) -> set[str]:
    names = set()
    for error in exc.errors():
        if error["loc"]:
            names.add(f"DM_{str(error['loc'][0]).upper()}")
            continue
        message = str(error["msg"]).removeprefix("Value error, ")
        names.add(_MODEL_MESSAGES.get(message) or _first_name(message))
    return names


def _settings_error_name(exc: SettingsError) -> str:
    match = re.search(r'field "(\w+)"', str(exc))
    assert match, str(exc)
    return f"DM_{match[1].upper()}"


def _message_names(message: str) -> set[str]:
    if message.startswith("Insecure "):
        return {_first_name(problem) for problem in message.split("\n- ")[1:]}
    return {_first_name(message)}


def _load(env: dict[str, str]) -> Settings | set[str]:
    with _environ(env):
        try:
            return Settings(_env_file=None)
        except SettingsError as exc:
            return {_settings_error_name(exc)}
        except ValidationError as exc:
            return _validation_names(exc)


def api_refusals(env: dict[str, str]) -> set[str]:
    """What the API's lifespan refuses first (app/main.py: load, production, probe, key)."""
    settings = _load(env)
    if isinstance(settings, set):
        return settings
    for step in (
        settings.validate_for_production,
        settings.validate_kms_probe_settings,
        lambda: _verify_master_key_loadable(settings),
    ):
        try:
            step()
        except (RuntimeError, ValueError) as exc:
            return _message_names(str(exc))
    return set()


def worker_refusals(env: dict[str, str]) -> set[str]:
    """The worker's start-up runs only validate_for_production (app/worker/main.py)."""
    settings = _load(env)
    if isinstance(settings, set):
        return settings
    try:
        settings.validate_for_production()
    except (RuntimeError, ValueError) as exc:
        return _message_names(str(exc))
    return set()


def kms_refusals(env: dict[str, str]) -> set[str]:
    """The key service checks its environment as it imports (kms/main.py)."""
    with _environ(env):
        try:
            runpy.run_module("kms.main", run_name="config_lab_check")
        except RuntimeError as exc:
            message = str(exc)
            if message.startswith("a KMS token is the published development default"):
                return {
                    next(k for k in _KMS_TOKENS if env.get(k, "").strip().startswith("dev-only"))
                }
            return {_first_name(message)}
        except ValueError:  # int() of a spread setting
            for key in _KMS_INTS:
                try:
                    int(env.get(key) or 0)
                except ValueError:
                    return {key}
            raise
    return set()


def compose_refusals(env: dict[str, str], run: str) -> set[str]:
    """Compose refuses to start while a `${VAR:?}` is unset or empty, before any container."""
    if run == "direct":
        return set()
    return {
        match[1]
        for service in ("api", "worker", "kms")
        for value in COMPOSE["services"][service].values()
        for match in _VAR.finditer(value)
        if match[3] == "?" and not env.get(match[1], "").strip()
    }


def server_refusals(env: dict[str, str], run: str) -> set[str]:
    if required := compose_refusals(env, run):
        return required
    check = {"api": api_refusals, "worker": worker_refusals, "kms": kms_refusals}
    names: set[str] = set()
    for component, component_env in _components(env, run).items():
        names |= check[component](component_env)
    return names


# --- the fixture -----------------------------------------------------------------------------


def _resolve(case: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> dict[str, str]:
    if "env" in case:
        return dict(case["env"])
    env = _resolve(by_id[case["base"]], by_id)
    for key in case.get("unset", []):
        env.pop(key, None)
    env.update(case.get("set", {}))
    return env


_BY_ID = {case["id"]: case for case in FIXTURE["cases"]}


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=[c["id"] for c in FIXTURE["cases"]])
def test_the_real_checks_refuse_what_the_lab_says(case: dict[str, Any]) -> None:
    env = _resolve(case, _BY_ID)
    assert sorted(server_refusals(env, case["run"])) == sorted(case["fail"])
    if "console" in case:
        settings = _load(_components(env, case["run"])["api"])
        assert not isinstance(settings, set), settings
        try:
            settings.operator_console()
            verdict = "ok"
        except ValueError:
            verdict = "refused"
        assert verdict == case["console"]


@pytest.mark.parametrize(
    "vector", FIXTURE["values"], ids=[f"{v['setting']}={v['value']!r}" for v in FIXTURE["values"]]
)
def test_value_parsing_matches_the_lab(vector: dict[str, Any]) -> None:
    result = _load({vector["setting"]: vector["value"]})
    if vector["ok"]:
        assert not isinstance(result, set), result
    else:
        assert result == {vector["setting"]}


def test_the_fixture_has_a_passing_generated_production_case() -> None:
    generated = [c for c in FIXTURE["cases"] if "generator" in c]
    assert any(
        c["env"].get("DM_ENVIRONMENT") == "production" and c["fail"] == [] for c in generated
    )


def test_fixture_secrets_have_the_formats_the_code_requires() -> None:
    secrets = FIXTURE["secrets"]
    assert len(base64.b64decode(secrets["masterKey"], validate=True)) == 32
    for name in (
        "jwtSecret",
        "kmsServiceToken",
        "kmsWorkerToken",
        "kmsProbeToken",
        "aiServiceToken",
        "parserRunnerToken",
    ):
        value = secrets[name]
        # What secrets.token_urlsafe(48) produces: 48 bytes, URL-safe base64, no padding.
        assert len(value) == 64 and re.fullmatch(r"[A-Za-z0-9_-]+", value)
        assert len(base64.urlsafe_b64decode(value)) == 48
    assert UUID(secrets["epoch"]).version == 4
    assert len({secrets[n] for n in ("kmsServiceToken", "kmsWorkerToken", "kmsProbeToken")}) == 3


# --- the lab's copies of other files ---------------------------------------------------------


def test_compose_copy_matches_docker_compose() -> None:
    doc = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    for service in ("api", "worker", "kms"):
        block = {k: str(v) for k, v in doc["services"][service]["environment"].items()}
        assert COMPOSE["services"][service] == block, service
    assert "env_file" in doc["services"]["api"] and "env_file" in doc["services"]["worker"]
    assert "env_file" not in doc["services"]["kms"]


def test_local_key_override_is_the_one_the_kms_guide_gives() -> None:
    guide = (ROOT / "devdocs/docs/how-to/self-hosting/run-the-kms-sidecar.md").read_text()
    override = guide.split("## Use another backend")[1].split("```yaml\n")[1].split("```")[0]
    services = yaml.safe_load(override)["services"]
    # Without the seed, sign-in breaks for an installation that has changed its master key.
    expected = {
        "DM_KMS_BACKEND": "local",
        "DM_MASTER_KEY": "${DM_MASTER_KEY}",
        "DM_KHS_SEED": "${DM_KHS_SEED:-}",
    }
    assert services["api"]["environment"] == services["worker"]["environment"] == expected
    assert COMPOSE["localKeyOverride"] == {"api": expected, "worker": expected}


def _field_entry(field: Any) -> dict[str, Any] | None:
    if any(m is NoDecode for m in field.metadata):
        return None
    annotation = field.annotation
    if get_origin(annotation) in (Union, types.UnionType):
        rest = [a for a in get_args(annotation) if a is not type(None)]
        if len(rest) != 1:
            return None
        annotation = rest[0]
    if annotation is bool:
        return {"type": "bool"}
    if annotation is int:
        return {"type": "int"}
    if annotation is float:
        return {"type": "float"}
    if annotation is UUID:
        return {"type": "uuid"}
    if get_origin(annotation) is Literal:
        return {"type": "literal", "options": list(get_args(annotation))}
    if get_origin(annotation) is list and get_args(annotation) == (str,):
        return {"type": "json_list"}
    if annotation is str:
        lengths = {
            key: getattr(m, attr)
            for m in field.metadata
            for key, attr in (("min", "min_length"), ("max", "max_length"))
            if hasattr(m, attr)
        }
        return {"type": "str", **lengths} if lengths else None
    return None


def test_the_labs_field_types_match_settings() -> None:
    table: dict[str, dict[str, Any]] = {}
    for name, field in Settings.model_fields.items():
        entry = _field_entry(field)
        if entry is None:
            continue
        key = f"DM_{name.upper()}"
        # Some fields read an empty value as "not set" (a before-validator); the lab must know.
        if not isinstance(_load({key: ""}), set):
            entry["emptyOk"] = True
        table[key] = entry
    assert table == FIELDS


def test_the_labs_defaults_match_settings() -> None:
    defaults = json.loads((LAB / "defaults.json").read_text(encoding="utf-8"))
    for key, value in defaults.items():
        default = Settings.model_fields[key.removeprefix("DM_").lower()].default
        if isinstance(default, SecretStr):
            default = default.get_secret_value()
        if isinstance(default, UUID):
            default = str(default)
        assert default == value, key


# --- the generator against the install guide -------------------------------------------------


def _guide_blocks() -> list[dict[str, str]]:
    text = (ROOT / "devdocs/docs/how-to/self-hosting/install-on-a-server.md").read_text()
    section = text.split("## 2. Write the production settings", 1)[1].split("\n## 3.", 1)[0]
    blocks = []
    for body in re.findall(r"```ini\n(.*?)```", section, re.S):
        pairs = {}
        for line in body.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                key, _, value = line.partition("=")
                pairs[key] = value
        blocks.append(pairs)
    return blocks


def test_generated_production_output_is_what_the_install_guide_writes() -> None:
    settings_block, terms_block, no_smtp_block, private_block = _guide_blocks()
    smtp = next(c for c in FIXTURE["cases"] if c["id"] == "server-production")
    console = next(c for c in FIXTURE["cases"] if c["id"] == "server-production-no-smtp")
    for case, blocks in (
        (smtp, (settings_block, terms_block, private_block)),
        (console, (no_smtp_block, private_block)),
    ):
        for block in blocks:
            for key, value in block.items():
                assert key in case["env"], (case["id"], key)
                if "<" not in value:
                    assert case["env"][key] == value, (case["id"], key)
    assert smtp["env"]["DM_SESSION_MODE"] == "enforce"
