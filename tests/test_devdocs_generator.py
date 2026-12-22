"""The quick-start builder on the docs site writes files that match the code and the guides.

The builder (devdocs/docs/how-to/self-hosting/generate-configuration.mdx) renders the ``.env``
that compose.selfhost.yml reads, a ``compose.override.yml`` when a choice needs one, and the
commands to run, from the templates in devdocs/src/components/generator/templates.json. This
test renders the same templates for every combination of answers and checks that:

- with the default answers, the ``.env`` holds every setting the install guide sets
- the AI and malware-scanning answers write what their guides say
- every setting it writes exists, and every Compose profile it names is in compose.selfhost.yml
- the ``.env`` sets every value the Compose files require, and the override names only services
  and networks they define
- the published images it names are the ones the release workflow publishes, for this version
- every command it lists is one a self-hosting guide gives
- the ``.env`` keeps every value of ``.env.example`` that differs from the code's default
- every combination passes the API's and the worker's production start-up check once the
  placeholders are filled in, and fails it while they are not
- where Docker Compose is installed, Compose itself accepts every combination and runs the AI
  services each AI answer describes

Static apart from that last check: it reads files and builds ``Settings`` objects, and needs no
database or Redis.
"""

from __future__ import annotations

import base64
import itertools
import json
import os
import re
import secrets
import shutil
import subprocess
import tomllib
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
COMPOSE = (ROOT / "compose.selfhost.yml").read_text("utf-8")
RELEASE_WORKFLOW = (ROOT / ".github" / "workflows" / "publish-release.yml").read_text("utf-8")
# Every guide a command in commands.sh may come from.
GUIDES = "\n".join(
    path.read_text("utf-8")
    for path in (
        DOCS / "install-on-a-server.md",
        DOCS / "keep-your-installation-private.md",
        DOCS / "enable-ai-features.md",
        DOCS / "upgrade.md",
    )
)

# Names in .env.example that Settings does not read, with why the generated .env can leave them
# out. Any other difference between .env.example and the code's defaults must be in the output.
ENV_EXAMPLE_NOT_NEEDED = {
    "DM_API_WORKERS": "compose.selfhost.yml sets it on the api service",
    "DM_AI_WHISPER_MODEL": "the ai container sets its own value and does not read .env",
}
# The names the generator writes that only Compose reads, not a DossierMD setting.
NON_DM_NAMES = {
    "COMPOSE_FILE",  # makes every `docker compose` command use compose.selfhost.yml
    "COMPOSE_PROFILES",  # makes `docker compose up` start the optional services chosen
    "DM_POSTGRES_PASSWORD",  # compose.selfhost.yml builds DM_DATABASE_URL from it
    "DM_APP_HOST",  # compose.selfhost.yml builds the addresses from these two names
    "DM_ADMIN_HOST",
}
# Names only Compose reads: every ${NAME} in compose.selfhost.yml, such as DM_IMAGE_API (and,
# per answer, in the override the builder writes).
NON_DM_NAMES |= set(re.findall(r"\$\{(\w+)", COMPOSE))

PLACEHOLDER = re.compile(r"^<[a-z0-9 ]+>$")
VARIABLE = re.compile(r"\{\{(\w+)\}\}")


# ---------- the renderer: the same rule as devdocs/src/components/generator/generator.ts ----------


def _matches(when: dict[str, Any] | None, answers: dict[str, str]) -> bool:
    if not when:
        return True
    return all(answers[k] in v if isinstance(v, list) else answers[k] == v for k, v in when.items())


def _render(answers: dict[str, str], **values: str) -> dict[str, str]:
    """File name to text, for the files these answers produce, with the default field values
    unless ``values`` gives one."""
    variables = {f["id"]: f["default"] for f in TEMPLATES["fields"]} | TEMPLATES["constants"]
    variables |= values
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
        if not lines:
            continue  # a file none of whose parts apply is left out
        out[file["name"]] = VARIABLE.sub(lambda m: variables[m.group(1)], "\n".join(lines) + "\n")
    return out


DEFAULTS = {q["id"]: q["default"] for q in TEMPLATES["questions"]}


def _shown(answers: dict[str, str]) -> bool:
    """Whether a reader can give these answers: a hidden question keeps its default."""
    return all(
        _matches(q.get("when"), answers) or answers[q["id"]] == q["default"]
        for q in TEMPLATES["questions"]
    )


VARIANTS = [
    answers
    for values in itertools.product(
        *[[o["value"] for o in q["options"]] for q in TEMPLATES["questions"]]
    )
    if _shown(answers := dict(zip([q["id"] for q in TEMPLATES["questions"]], values, strict=True)))
]
AI_ON = ("local", "remote", "external")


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
    """Reads Compose's ``!reset`` and ``!override`` tags as plain values."""


def _construct_tagged(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return loader.construct_scalar(node)


_ComposeLoader.add_constructor("!reset", _construct_tagged)
_ComposeLoader.add_constructor("!override", _construct_tagged)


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
        elif value == "<private address>":
            out[key] = "192.168.1.20"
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
        f.get("when") for f in TEMPLATES["fields"] + TEMPLATES["questions"]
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


def test_default_env_sets_what_the_install_guide_sets() -> None:
    settings, terms, no_smtp, private = _blocks(
        _section(INSTALL, "2. Write the production settings"), "ini"
    )
    for answers, guide in (
        (DEFAULTS, _env(settings) | _env(terms) | _env(private)),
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


def test_the_default_keeps_the_server_off_the_internet() -> None:
    exposure = next(q for q in TEMPLATES["questions"] if q["id"] == "exposure")
    assert exposure["default"] == "private"
    warned = {option["value"] for option in exposure["options"] if option.get("warning")}
    assert warned == {"internet"}


def test_ai_on_is_what_the_ai_guide_writes() -> None:
    guide_doc = (DOCS / "enable-ai-features.md").read_text("utf-8")
    guide = _env(_blocks(_section(guide_doc, "Turn the AI features on"), "ini")[0])
    generated = _env(_render(DEFAULTS | {"ai": "local", "scan": "off"})[".env"])
    assert guide and guide.items() <= generated.items()


def test_scanning_is_what_the_scanning_guide_writes() -> None:
    guide_doc = (DOCS / "enable-malware-scanning.md").read_text("utf-8")
    guide = _env(_blocks(_section(guide_doc, "1. Start ClamAV and point the API at it"), "ini")[0])
    generated = _env(_render(DEFAULTS | {"scan": "on", "ai": "off"})[".env"])
    assert guide and guide.items() <= generated.items()


# ---------- every answer: names and profiles ----------


@pytest.mark.parametrize("answers", VARIANTS, ids=_variant_id)
def test_every_name_it_writes_exists(answers: dict[str, str]) -> None:
    known = set(_settings_defaults()) | _kms_reads() | NON_DM_NAMES
    known |= {name for text in _texts(answers) for name in re.findall(r"\$\{(\w+)", text)}
    unknown = set(_env(_render(answers)[".env"])) - known
    assert not unknown, f"not read by Settings, the key service or Compose: {sorted(unknown)}"


@pytest.mark.parametrize("answers", VARIANTS, ids=_variant_id)
def test_every_profile_it_names_is_in_compose(answers: dict[str, str]) -> None:
    profiles = {p for spec in _yaml(COMPOSE)["services"].values() for p in spec.get("profiles", [])}
    named = _env(_render(answers)[".env"]).get("COMPOSE_PROFILES", "")
    wanted = {"ai"} if answers["ai"] in AI_ON else set()
    wanted |= {"scan"} if answers["scan"] == "on" else set()
    assert set(filter(None, named.split(","))) == wanted
    assert wanted <= profiles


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
        if fixed is not None and f"${{{key}" not in str(fixed):
            continue  # compose.selfhost.yml sets it on the api whatever .env says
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


# ---------- the Compose files, the images and the commands ----------

VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["version"]
RELEASE = next(f["default"] for f in TEMPLATES["fields"] if f["id"] == "release")
# What a reader types in place of the AI placeholders, by answer.
MODEL_ADDRESS = {"remote": "http://192.168.1.30:11434/v1", "external": "https://api.example.net/v1"}


def _texts(answers: dict[str, str]) -> list[str]:
    """The Compose files these answers run: compose.selfhost.yml and any override."""
    override = _render(answers).get("compose.override.yml")
    return [COMPOSE] + ([override] if override else [])


def test_release_is_this_version() -> None:
    assert RELEASE == VERSION, "the builder's release should be the version in pyproject.toml"
    assert re.search(r"tags: \[\"v\*\"\]", RELEASE_WORKFLOW), "releases are tagged vX.Y.Z"


@pytest.mark.parametrize("answers", VARIANTS, ids=_variant_id)
def test_compose_file_names_the_override_it_writes(answers: dict[str, str]) -> None:
    files = _render(answers)
    named = _env(files[".env"])["COMPOSE_FILE"].split(":")
    expected = ["compose.selfhost.yml"]
    if "compose.override.yml" in files:
        expected.append("compose.override.yml")
    assert named == expected


@pytest.mark.parametrize("answers", VARIANTS, ids=_variant_id)
def test_env_sets_what_compose_requires(answers: dict[str, str]) -> None:
    dotenv = _filled(_env(_render(answers)[".env"]))
    required = {name for text in _texts(answers) for name in re.findall(r"\$\{(\w+):\?", text)}
    missing = sorted(name for name in required if not dotenv.get(name))
    assert not missing, f"Compose would refuse to start: {missing} not set in .env"


@pytest.mark.parametrize("answers", VARIANTS, ids=_variant_id)
def test_override_names_only_what_compose_defines(answers: dict[str, str]) -> None:
    text = _render(answers).get("compose.override.yml")
    if text is None:
        return
    base, over = _yaml(COMPOSE), _yaml(text)
    networks = set(base["networks"]) | set(over.get("networks") or {})
    for name, spec in over["services"].items():
        assert name in base["services"], f"the override names an unknown service {name!r}"
        for network in spec.get("networks") or []:
            assert network in networks, f"{name} joins an undefined network {network!r}"
    for name in over.get("networks") or {}:
        assert name not in base["networks"], f"the override redefines the network {name!r}"


# The published images are named in .env by the digests of the release map (release.json), not by
# a tag: a jq command turns each of the map's components into one DM_IMAGE_* line.
IMAGES_FROM_MAP = (
    "jq -r '.components | to_entries[] | "
    '"DM_IMAGE_\\(.key | ascii_upcase | gsub("-"; "_"))=\\(.value)"\' '
    "/srv/envelope/release.json >> .env"
)


def _images_from_map() -> dict[str, str]:
    """What the jq command writes for a release map holding every published image."""
    matrix = re.search(r"image: \[([^\]]+)\]", RELEASE_WORKFLOW)
    assert matrix, "the release workflow's image matrix moved"
    return {
        f"DM_IMAGE_{name.upper().replace('-', '_')}": (
            f"ghcr.io/dossiermd/dossiermd-{name}@sha256:{'0' * 64}"
        )
        for name in matrix.group(1).replace(" ", "").split(",")
    }


@pytest.mark.parametrize("answers", VARIANTS, ids=_variant_id)
def test_published_images_are_the_releases(answers: dict[str, str]) -> None:
    files = _render(answers)
    images = {k for k in _env(files[".env"]) if k.startswith("DM_IMAGE_")}
    assert not images, "the builder names no image by tag: published ones come from the map"
    commands = files["commands.sh"].splitlines()
    if answers["images"] == "build":
        assert IMAGES_FROM_MAP not in commands, "building from the checkout names no image"
        return
    assert IMAGES_FROM_MAP in commands, "the published images are not taken from the map"
    written = set(_images_from_map())
    for service, spec in _yaml(COMPOSE)["services"].items():
        # A service that `extends` another (the restore job) has no image of its own.
        variable = re.match(r"\$\{(DM_IMAGE_\w+)", spec.get("image", ""))
        if variable:
            assert variable.group(1) in written, f"{service} would be built: no {variable.group(1)}"


@pytest.mark.parametrize("answers", VARIANTS, ids=_variant_id)
def test_every_command_is_in_a_guide(answers: dict[str, str]) -> None:
    for line in _render(answers)["commands.sh"].splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        command = line.replace(f"git checkout v{RELEASE}", "git checkout <tag>")
        assert command in GUIDES, f"no self-hosting guide gives the command {line!r}"


# Compose's own reading of the files. Only the answers that change a Compose file matter here.
COMPOSE_VARIANTS = [
    a
    for a in VARIANTS
    if all(
        a[q] == DEFAULTS[q]
        for q in DEFAULTS
        if q not in {"images", "exposure", "ai", "gpu", "scan"}
    )
]


@pytest.mark.skipif(
    shutil.which("docker") is None
    or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode != 0,  # noqa: S607
    reason="Docker Compose is not installed",
)
@pytest.mark.parametrize("answers", COMPOSE_VARIANTS, ids=_variant_id)
def test_compose_runs_what_the_answers_describe(answers: dict[str, str], tmp_path: Path) -> None:
    values = {"aiUrl": MODEL_ADDRESS[answers["ai"]]} if answers["ai"] in MODEL_ADDRESS else {}
    files = _render(answers, aiModel="test-model", privateAddress="192.168.1.20", **values)
    dotenv = _filled(_env(files[".env"]))
    if answers["images"] == "prebuilt":
        dotenv |= _images_from_map()
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in dotenv.items()))
    if "compose.override.yml" in files:
        (tmp_path / "compose.override.yml").write_text(files["compose.override.yml"])
    (tmp_path / "compose.selfhost.yml").write_text(COMPOSE)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("DM_", "COMPOSE_"))}
    run = subprocess.run(
        ["docker", "compose", "config", "--format", "json"],  # noqa: S607
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    config = json.loads(run.stdout)
    services, networks = config["services"], config["networks"]

    assert ("ai" in services) == (answers["ai"] in AI_ON)
    assert ("ollama" in services) == (answers["ai"] == "local")
    assert ("clamav" in services) == (answers["scan"] == "on")
    if "ai" in services:
        ai = services["ai"]
        internal = {n: bool(networks[n].get("internal")) for n in ai["networks"]}
        assert set(ai.get("depends_on") or {}) <= set(services)
        if answers["ai"] == "local":
            assert ai["environment"]["DM_AI_CHAT_BASE_URL"] == "http://ollama:11434/v1"
            assert all(internal.values()), "the local AI service must have no route out"
        else:
            assert ai["environment"]["DM_AI_CHAT_BASE_URL"] == MODEL_ADDRESS[answers["ai"]]
            assert not all(internal.values()), "the ai service needs a route to the model server"
        assert ai["environment"]["DM_AI_CHAT_MODEL"] == (
            "llama3.2:3b" if answers["ai"] == "local" else "test-model"
        )
        external = answers["ai"] == "external"
        assert ai["environment"]["DM_AI_EXTERNAL_ENABLED"] == ("true" if external else "false")
        assert bool(ai["environment"].get("DM_AI_CHAT_API_KEY")) == external
    if answers["ai"] == "local" and answers["gpu"] == "nvidia":
        devices = services["ollama"]["deploy"]["resources"]["reservations"]["devices"]
        assert devices[0]["driver"] == "nvidia" and "gpu" in devices[0]["capabilities"]
    for name in ("api", "worker", "migrate", "edge", "kms", "parser-runner", "ai"):
        if name in services:
            published = answers["images"] == "prebuilt"
            assert services[name]["image"].startswith("ghcr.io/dossiermd/") == published, name
    edge = services["edge"]
    hosts = {str(port["published"]): port.get("host_ip", "") for port in edge["ports"]}
    if answers["exposure"] == "private":
        assert hosts == {"80": "192.168.1.20", "443": "192.168.1.20", "7402": "127.0.0.1"}
        assert edge["environment"]["DM_EDGE_GLOBAL_OPTIONS"] == "local_certs"
    else:
        # The web app is published on every interface, the operator console on this server only.
        assert hosts == {"80": "0.0.0.0", "443": "0.0.0.0", "7402": "127.0.0.1"}  # noqa: S104
