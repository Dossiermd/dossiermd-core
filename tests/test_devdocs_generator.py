"""The configuration generator on the docs site writes files that match the code and the guides.

The generator (devdocs/docs/how-to/self-hosting/generate-configuration.mdx) renders a ``.env``, a
``docker-compose.override.yml`` and a Caddyfile from the templates in
devdocs/src/components/generator/templates.json. This test renders the same templates for every
combination of answers and checks that:

- with the default answers, the override and the Caddyfile are the install guide's own, and the
  ``.env`` holds every setting the guide sets
- the AI-off and malware-scanning answers write what their guides say
- every setting it writes exists, every service it names is in docker-compose.yml, and every image
  is pinned by digest
- the ``.env`` keeps every value of ``.env.example`` that differs from the code's default
- every combination passes the API's and the worker's production start-up check once the
  placeholders are filled in, and fails it while they are not

Static: it reads files and builds ``Settings`` objects, and needs no database, Redis or Docker.
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import re
import secrets
import uuid
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr

from app.config import Settings

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "devdocs" / "docs" / "how-to" / "self-hosting"
TEMPLATES = json.loads(
    (ROOT / "devdocs" / "src" / "components" / "generator" / "templates.json").read_text("utf-8")
)
INSTALL = (DOCS / "install-on-a-server.md").read_text("utf-8")
COMPOSE = (ROOT / "docker-compose.yml").read_text("utf-8")

# Names in .env.example that Settings does not read, with why the generated .env can leave them
# out. Any other difference between .env.example and the code's defaults must be in the output.
ENV_EXAMPLE_NOT_NEEDED = {
    "DM_API_WORKERS": "docker-compose.yml sets it on the api service",
    "DM_AI_WHISPER_MODEL": "the ai container sets its own value and does not read .env",
}
# The names the generator writes that only Compose reads, not a DossierMD setting.
NON_DM_NAMES = {
    "COMPOSE_PROFILES",  # makes `docker compose up` start the scan profile
    "DM_POSTGRES_PASSWORD",  # docker-compose.yml builds DM_DATABASE_URL from it
}

PLACEHOLDER = re.compile(r"^<[a-z0-9 ]+>$")
VARIABLE = re.compile(r"\{\{(\w+)\}\}")


# ---------- the renderer: the same rule as devdocs/src/components/generator/generator.ts ----------


def _matches(when: dict[str, Any] | None, answers: dict[str, str]) -> bool:
    if not when:
        return True
    return all(answers[k] in v if isinstance(v, list) else answers[k] == v for k, v in when.items())


def _render(answers: dict[str, str]) -> dict[str, str]:
    """File name to text, for the files these answers produce, with the default field values."""
    variables = {f["id"]: f["default"] for f in TEMPLATES["fields"]} | TEMPLATES["constants"]
    out = {}
    for file in TEMPLATES["files"]:
        if not _matches(file.get("when"), answers):
            continue
        lines = [
            line
            for part in file["parts"]
            if _matches(part.get("when"), answers)
            for line in part["lines"]
        ]
        out[file["name"]] = VARIABLE.sub(lambda m: variables[m.group(1)], "\n".join(lines) + "\n")
    return out


DEFAULTS = {q["id"]: q["default"] for q in TEMPLATES["questions"]}
VARIANTS = [
    dict(zip([q["id"] for q in TEMPLATES["questions"]], values, strict=True))
    for values in itertools.product(
        *[[o["value"] for o in q["options"]] for q in TEMPLATES["questions"]]
    )
]


def _variant_id(answers: dict[str, str]) -> str:
    return ",".join(f"{k}={v}" for k, v in answers.items())


# ---------- reading the guides and the Compose file ----------


def _blocks(text: str, language: str) -> list[str]:
    """Every fenced code block in ``language``, with the list indent removed."""
    found = []
    pattern = re.compile(rf"^( *)```{language}\n(.*?)^\1```$", re.M | re.S)
    for match in pattern.finditer(text):
        indent = len(match.group(1))
        lines = match.group(2).splitlines(keepends=True)
        found.append("".join(line[indent:] if line.strip() else line.lstrip(" ") for line in lines))
    return found


def _section(text: str, heading: str) -> str:
    start = text.index(f"\n## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start : end if end != -1 else len(text)]


def _env(text: str) -> dict[str, str]:
    pairs = {}
    for line in text.splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            pairs[key] = value
    return pairs


class _ComposeLoader(yaml.SafeLoader):
    """Reads Compose's ``!reset`` tag as a plain value."""


_ComposeLoader.add_constructor(
    "!reset",
    lambda loader, node: (
        loader.construct_sequence(node)
        if isinstance(node, yaml.SequenceNode)
        else loader.construct_scalar(node)
    ),
)


def _yaml(text: str) -> Any:
    return yaml.load(text, Loader=_ComposeLoader)  # noqa: S506 - SafeLoader subclass


def _interpolate(value: str, env: dict[str, str]) -> str:
    """Compose's ``${NAME}``, ``${NAME:-default}`` and required ``${NAME:?message}``
    substitution from the project's .env (a required one left empty reads as empty here)."""

    def sub(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        if default is not None:
            return env.get(name) or default
        return env.get(name, "")

    return re.sub(r"\$\{(\w+)(?::-([^}]*)|:\?[^}]*)?\}", sub, value)


def _container_env(service: str, dotenv: dict[str, str]) -> dict[str, str]:
    """What the service's container sees: env_file .env, then its environment block."""
    spec = _yaml(COMPOSE)["services"][service]
    seen = dict(dotenv) if spec.get("env_file") else {}
    for key, value in (spec.get("environment") or {}).items():
        seen[key] = _interpolate(str(value), dotenv)
    return seen


def _settings_defaults() -> dict[str, object]:
    out = {}
    for name, field in Settings.model_fields.items():
        default = field.get_default(call_default_factory=True)
        if isinstance(default, SecretStr):
            default = default.get_secret_value()
        out[f"DM_{name.upper()}"] = default
    return out


def _kms_reads() -> set[str]:
    return set(re.findall(r"""["'](DM_[A-Z0-9_]+)["']""", (ROOT / "kms" / "main.py").read_text()))


def _same(text: str, code: object) -> bool:
    """Whether an environment string means the same as a Settings default."""
    if code is None or code == [] or code == "":
        return text == "" or (text.startswith("[") and json.loads(text) == [])
    if isinstance(code, bool):
        return text.lower() == str(code).lower()
    if isinstance(code, int | float):
        try:
            return float(text) == float(code)
        except ValueError:
            return False
    if isinstance(code, list | tuple):
        parsed = json.loads(text) if text.startswith("[") else text.split(",")
        return [str(v).strip() for v in parsed] == [str(v) for v in code]
    return text == str(code)


def _filled(dotenv: dict[str, str]) -> dict[str, str]:
    """The .env with every placeholder replaced by a value of the right form."""
    out = {}
    for key, value in dotenv.items():
        if not PLACEHOLDER.match(value):
            out[key] = value
        elif value == "<master key>":
            out[key] = base64.b64encode(os.urandom(32)).decode()
        elif value == "<uuid>":
            out[key] = str(uuid.uuid4())
        elif value.startswith("<secret "):
            out[key] = secrets.token_urlsafe(48)
        elif value == "<bucket>":
            out[key] = "dossiermd-files"
        else:
            out[key] = "filled-in"
    return out


def _settings_for(container: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> Settings:
    with monkeypatch.context() as patch:
        for name in list(os.environ):
            if name.startswith("DM_"):
                patch.delenv(name)
        for name, value in container.items():
            patch.setenv(name, value)
        return Settings(_env_file=None)  # type: ignore[call-arg]


# ---------- the templates ----------


def test_templates_refer_only_to_their_own_answers_and_fields() -> None:
    options = {q["id"]: {o["value"] for o in q["options"]} for q in TEMPLATES["questions"]}
    names = {f["id"] for f in TEMPLATES["fields"]} | set(TEMPLATES["constants"])
    whens = [f.get("when") for f in TEMPLATES["files"]] + [
        f.get("when") for f in TEMPLATES["fields"]
    ]
    whens += [p.get("when") for f in TEMPLATES["files"] for p in f["parts"]]
    for when in filter(None, whens):
        for key, value in when.items():
            assert key in options, f"`when` names an unknown question {key!r}"
            assert set(value if isinstance(value, list) else [value]) <= options[key], when
    for file in TEMPLATES["files"]:
        for part in file["parts"]:
            for line in part["lines"]:
                for name in VARIABLE.findall(line):
                    assert name in names, f"{file['name']} uses an unknown variable {name!r}"
    for question in TEMPLATES["questions"]:
        assert question["default"] in options[question["id"]]


def test_secret_commands_are_the_install_guides() -> None:
    for placeholder in TEMPLATES["placeholders"]:
        if "command" in placeholder:
            assert placeholder["command"] in INSTALL, placeholder["command"]


def test_every_placeholder_is_explained() -> None:
    explained = {m for p in TEMPLATES["placeholders"] for m in p.get("covers", [p["match"]])}
    for answers in VARIANTS:
        for name, text in _render(answers).items():
            for found in re.findall(r"<[a-z0-9 ]+>", text):
                assert found in explained, f"{name} has {found} and the page does not explain it"


# ---------- the default answers are the install guide ----------


def test_default_caddyfile_is_the_install_guides() -> None:
    (guide,) = _blocks(_section(INSTALL, "4. Write the Caddyfile"), "text")
    assert _render(DEFAULTS)["Caddyfile"] == guide
    # The route-policy review reviews the core's ingress against this copy of the guide's file.
    sample = (ROOT / "examples" / "self-host" / "Caddyfile").read_text("utf-8")
    assert sample.split("\n\n", 1)[1] == guide


def test_default_override_is_the_install_guides() -> None:
    (guide,) = _blocks(_section(INSTALL, "5. Write the Compose override"), "yaml")
    assert _render(DEFAULTS)["docker-compose.override.yml"] == guide


def test_default_env_sets_what_the_install_guide_sets() -> None:
    settings, terms, no_smtp = _blocks(_section(INSTALL, "2. Write the production settings"), "ini")
    for answers, guide in (
        (DEFAULTS, _env(settings) | _env(terms)),
        (DEFAULTS | {"email": "none"}, _env(no_smtp)),
    ):
        generated = _env(_render(answers)[".env"])
        for key, value in guide.items():
            assert key in generated, f"the generator does not write {key}"
            if value.startswith("<"):
                assert PLACEHOLDER.match(generated[key]), f"{key} should be a placeholder"
            else:
                assert generated[key] == value, (
                    f"{key}: guide {value!r}, generator {generated[key]!r}"
                )
    without_email = _env(_render(DEFAULTS | {"email": "none"})[".env"])
    assert not [key for key in without_email if key.startswith("DM_SMTP_")]


def test_ai_off_is_what_the_ai_guide_writes() -> None:
    guide_doc = (DOCS / "enable-ai-features.md").read_text("utf-8")
    (block,) = _blocks(_section(guide_doc, "Turn the AI features off"), "yaml")
    guide = _yaml(block)["services"]
    generated = _yaml(_render(DEFAULTS | {"ai": "off"})["docker-compose.override.yml"])["services"]
    for service, spec in guide.items():
        assert generated[service] == spec


def test_scanning_is_what_the_scanning_guide_writes() -> None:
    guide_doc = (DOCS / "enable-malware-scanning.md").read_text("utf-8")
    guide = _env(_blocks(_section(guide_doc, "1. Start ClamAV and point the API at it"), "ini")[0])
    generated = _env(_render(DEFAULTS | {"scan": "on"})[".env"])
    assert guide and guide.items() <= generated.items()


def test_proxy_rules_cover_the_paths_the_https_guide_lists() -> None:
    rules = _render(DEFAULTS | {"proxy": "own"})["proxy-rules.txt"]
    for path in (
        "/api/v1",
        "/.well-known/oauth-authorization-server",
        "/.well-known/oauth-protected-resource",
    ):
        assert path in rules
    # A .zip collection is the largest body the API accepts by default (serve-over-https.md).
    max_unpacked = Settings.model_fields["max_unpacked_mb"].default
    assert TEMPLATES["constants"]["bodyLimitMiB"] == str(max_unpacked + 1)


# ---------- every answer: names, services and images ----------


@pytest.mark.parametrize("answers", VARIANTS, ids=_variant_id)
def test_every_name_it_writes_exists(answers: dict[str, str]) -> None:
    known = set(_settings_defaults()) | _kms_reads() | NON_DM_NAMES
    unknown = set(_env(_render(answers)[".env"])) - known
    assert not unknown, f"not read by Settings or the key service: {sorted(unknown)}"


@pytest.mark.parametrize("answers", VARIANTS, ids=_variant_id)
def test_every_service_and_image_matches_compose(answers: dict[str, str]) -> None:
    compose_services = set(_yaml(COMPOSE)["services"])
    override = _yaml(_render(answers)["docker-compose.override.yml"])
    for name, spec in override["services"].items():
        assert name in compose_services | {"edge"}, f"{name} is not a service in docker-compose.yml"
        if "image" in spec:
            assert "@sha256:" in spec["image"], f"{name}'s image is not pinned by digest"
        if name == "api":
            assert spec["ports"] == [], "the API must not publish a port"
        elif "ports" in spec:
            assert name == "edge" and spec["ports"] == ["80:80", "443:443"]
    assert ("edge" in override["services"]) == (answers["proxy"] == "caddy")


def test_env_keeps_what_env_example_changes() -> None:
    example = _env((ROOT / ".env.example").read_text("utf-8"))
    generated = _env(_render(DEFAULTS)[".env"])
    code = _settings_defaults()
    api = _yaml(COMPOSE)["services"]["api"]["environment"]
    missing = []
    for key, value in example.items():
        if key in generated or key in ENV_EXAMPLE_NOT_NEEDED:
            continue
        fixed = api.get(key)
        if fixed is not None and "${" not in str(fixed):
            continue  # docker-compose.yml sets it on the api whatever .env says
        if key in code:
            if not _same(value, code[key]):
                missing.append(f"{key}={value} (the code's default is {code[key]!r})")
        else:
            defaults = re.findall(rf"\$\{{{key}:-([^}}]*)\}}", COMPOSE)
            if not defaults or any(d != value for d in defaults):
                missing.append(f"{key}={value} (not a setting, and not a Compose default)")
    assert not missing, "the generated .env drops values from .env.example: " + ", ".join(missing)


# ---------- every answer passes the production start-up check ----------


@pytest.mark.parametrize("answers", VARIANTS, ids=_variant_id)
def test_every_answer_passes_the_production_check(
    answers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    dotenv = _filled(_env(_render(answers)[".env"]))
    for service in ("api", "worker"):
        settings = _settings_for(_container_env(service, dotenv), monkeypatch)
        assert settings.environment == "production"
        settings.validate_for_production()  # raises with the list of problems
    kms = _container_env("kms", dotenv)
    tokens = [
        kms[name] for name in ("DM_KMS_SERVICE_TOKEN", "DM_KMS_WORKER_TOKEN", "DM_KMS_PROBE_TOKEN")
    ]
    assert len(set(tokens)) == 3 and all(len(token) >= 32 for token in tokens)
    assert len(base64.b64decode(kms["DM_MASTER_KEY"])) == 32


def test_unfilled_placeholders_stop_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    dotenv = _env(_render(DEFAULTS)[".env"])
    with pytest.raises(Exception):  # noqa: B017 - an invalid UUID or a weak secret, either refuses
        _settings_for(_container_env("api", dotenv), monkeypatch).validate_for_production()
    kms = _container_env("kms", dotenv)
    assert all(
        len(kms[name]) < 32
        for name in ("DM_KMS_SERVICE_TOKEN", "DM_KMS_WORKER_TOKEN", "DM_KMS_PROBE_TOKEN")
    ), "the key service must refuse the placeholder tokens"
