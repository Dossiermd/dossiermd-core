"""The public configuration reference (devdocs/docs/reference/configuration.md) matches the code.

Fails when a setting exists in code but is not on the page, when the page lists a setting that
nothing reads, or when a default the page states in a parseable form differs from the code.
Covers the API/worker ``Settings`` class, the key-service, AI and recovery-service sidecars, the
other places that
read a ``DM_*`` variable directly, and the Vite build variables. Needs no database or Redis.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path

from pydantic import SecretStr

from app.config import Settings
from tests.edition import extension_tests

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "devdocs" / "docs" / "reference" / "configuration.md"

# Settings that exist only for the project's hosted service and are deliberately left off the
# page's tables (devdocs/STYLE.md public-safety rules: nothing about how the hosted service is
# run). The page's "Not covered" section tells self-hosters to leave them unset.
HOSTED_ONLY = (
    "DM_INBOUND_WEBHOOK_MAX_MB",  # hosted Email in webhook receiver
    "DM_INBOUND_POSTMARK_*",  # its credentials and sender allowlist
)

# Table sections that describe something other than the Settings class.
SIDECAR_SECTIONS = {
    "Key service sidecar": "kms",
    "AI sidecar": "ai",
    "Recovery service sidecar": "recovery_hsm",
}
VITE_SECTION = "Web app and console build variables"
COMPOSE_SECTION = "Production Compose file variables"

NAME = re.compile(r"`((?:DM|VITE)_[A-Z0-9_]+)`")
CELL_SPLIT = re.compile(r"(?<!\\)\|")
# A direct environment read with an optional literal default.
ENV_READ = re.compile(
    r"""(?:environ\.get|getenv|_int_env)\(\s*["'](DM_[A-Z0-9_]+)["']"""
    r"""(?:\s*,\s*(?:["']([^"']*)["']|(-?\d+(?:\.\d+)?)))?"""
)
QUOTED = re.compile(r"""["'](DM_[A-Z0-9_]+)["']""")

try:  # the marketing site's files, where the tree has them
    extension_tests("site_inputs")

    _HAS_SITE = True
except ImportError:
    _HAS_SITE = False


def _rows() -> list[tuple[str, list[str], str | None]]:
    """(section, names, default cell or None) for every table row naming a variable."""
    rows: list[tuple[str, list[str], str | None]] = []
    section = ""
    default_col: int | None = None
    for line in PAGE.read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            section = line.lstrip("#").strip()
            default_col = None
            continue
        if not line.startswith("|"):
            default_col = None
            continue
        cells = [c.strip() for c in CELL_SPLIT.split(line.strip().strip("|"))]
        if cells[0] in ("Setting", "Variable"):
            default_col = cells.index("Default") if "Default" in cells else None
            continue
        if set(cells[0]) <= set("-: "):
            continue
        names = NAME.findall(cells[0])
        if names:
            default = cells[default_col] if default_col is not None else None
            rows.append((section, names, default))
    return rows


def _settings() -> dict[str, object]:
    out = {}
    for name, field in Settings.model_fields.items():
        default = field.get_default(call_default_factory=True)
        if isinstance(default, SecretStr):
            default = default.get_secret_value()
        out[f"DM_{name.upper()}"] = default
    return out


def _env_reads(paths: list[Path]) -> dict[str, str | None]:
    """Variables read directly in ``paths``, with the literal default when there is one."""
    found: dict[str, str | None] = {}
    for path in paths:
        text = path.read_text(encoding="utf-8")
        for match in ENV_READ.finditer(text):
            default = match.group(2) if match.group(2) is not None else match.group(3)
            if found.get(match.group(1)) is None:
                found[match.group(1)] = default
    return found


def _sidecar_reads(folder: str) -> dict[str, str | None]:
    paths = [p for p in (ROOT / folder).glob("*.py") if not p.name.startswith("test_")]
    reads = _env_reads(paths)
    # A name read through a loop over a tuple of names, as the AI sidecar does.
    for path in paths:
        for name in QUOTED.findall(path.read_text(encoding="utf-8")):
            reads.setdefault(name, None)
    return reads


def _kms_and_ai() -> set[str]:
    """Every sidecar's reads (the name predates the recovery service)."""
    return set().union(*(_sidecar_reads(folder) for folder in SIDECAR_SECTIONS.values()))


def _other_readers() -> set[str]:
    """``DM_*`` variables read outside Settings: app code, the runners and the API image."""
    paths = [p for p in (ROOT / "app").rglob("*.py") if p.name != "config.py"]
    for folder in ("parser_runner", "restore_runner"):
        paths += (ROOT / folder).glob("*.py")
    names = set(_env_reads(paths))
    # An ENV line may set several names, one per continuation line.
    for env in re.findall(r"^ENV (.*?[^\\])$", (ROOT / "Dockerfile").read_text(), re.M | re.S):
        names |= set(re.findall(r"(?:^|\s)(DM_[A-Z0-9_]+)=", env))
    return names


def _hosted_only(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in HOSTED_ONLY)


def _default_mismatch(doc: str, code: object) -> str | None:
    """Why the page's default differs from ``code``, or None (also when ``doc`` is prose)."""
    word = doc.strip().lower()
    if word == "empty":
        ok = code in ("", None) or code == [] or code == {}
    elif word in ("unset", "none", "unlimited"):
        ok = code is None
    else:
        match = re.match(r"`([^`]*)`", doc.strip())
        if not match:
            return None  # a prose default ("the hosted service's terms") is not checked
        value = match.group(1)
        if isinstance(code, bool):
            ok = value == str(code).lower()
        elif isinstance(code, int | float):
            try:
                ok = float(value) == float(code)
            except ValueError:
                ok = False
        elif isinstance(code, list | tuple | set | frozenset):
            parsed = json.loads(value) if value.startswith("[") else value.split(",")
            ok = [str(v).strip() for v in parsed] == [str(v) for v in code]
        else:
            ok = value == ("" if code is None else str(code))
    return None if ok else f"page says {doc!r}, code says {code!r}"


def test_every_setting_is_documented_and_every_documented_setting_exists() -> None:
    settings = _settings()
    rows = _rows()
    app_rows = {
        n for section, names, _ in rows if section not in SIDECAR_SECTIONS for n in names
    } - {
        n for section, names, _ in rows if section in (VITE_SECTION, COMPOSE_SECTION) for n in names
    }

    undocumented = sorted(n for n in settings if n not in app_rows and not _hosted_only(n))
    assert not undocumented, f"in Settings but not on configuration.md: {undocumented}"

    others = _other_readers()
    unknown = sorted(n for n in app_rows if n.startswith("DM_") and n not in settings)
    unknown = [n for n in unknown if n not in others and n not in _kms_and_ai()]
    assert not unknown, f"on configuration.md but read by nothing: {unknown}"

    leaked = sorted(n for n in app_rows if _hosted_only(n))
    assert not leaked, f"hosted-only settings in a table: {leaked}"


def test_hosted_only_allowlist_names_real_settings() -> None:
    settings = _settings()
    stale = [p for p in HOSTED_ONLY if not any(fnmatch.fnmatchcase(n, p) for n in settings)]
    assert not stale, f"HOSTED_ONLY entries matching no setting: {stale}"


def test_sidecar_tables_match_what_the_sidecars_read() -> None:
    rows = _rows()
    for section, folder in SIDECAR_SECTIONS.items():
        documented = {n for s, names, _ in rows if s == section for n in names}
        read = set(_sidecar_reads(folder))
        assert documented - read == set(), (
            f"{section}: documented but not read: {documented - read}"
        )
        assert read - documented == set(), (
            f"{section}: read but not documented: {read - documented}"
        )


def test_direct_environment_reads_are_mentioned_on_the_page() -> None:
    page = set(NAME.findall(PAGE.read_text(encoding="utf-8")))
    missing = sorted(_other_readers() - page)
    assert not missing, f"read directly from the environment but not on the page: {missing}"


def test_every_name_on_the_page_exists() -> None:
    """A ``DM_*`` name in the prose is a setting, a sidecar or runner read, or a Compose variable."""
    compose = "".join(
        (ROOT / name).read_text(encoding="utf-8")
        for name in ("docker-compose.yml", "compose.selfhost.yml")
    )
    known = set(_settings()) | _kms_and_ai() | _other_readers()
    known |= set(re.findall(r"\$\{(DM_[A-Z0-9_]+)", compose))
    page = {n for n in NAME.findall(PAGE.read_text(encoding="utf-8")) if n.startswith("DM_")}
    vite = {n for s, ns, _ in _rows() if s == VITE_SECTION for n in ns}  # checked below
    unknown = sorted(page - known - vite)
    assert not unknown, f"named on configuration.md but not found in the code: {unknown}"


def test_compose_variables_are_read_by_the_production_compose_file() -> None:
    compose = (ROOT / "compose.selfhost.yml").read_text(encoding="utf-8")
    used = set(re.findall(r"\$\{(DM_[A-Z0-9_]+)", compose))
    names = {n for s, ns, _ in _rows() if s == COMPOSE_SECTION for n in ns}
    assert names and names <= used, sorted(names - used)


# Documented build variables that only a separate site build reads.
SITE_ONLY_VITE = frozenset({"VITE_APP_URL"})


def test_vite_variables_are_read_by_the_frontends() -> None:
    sources = []
    for folder in ("web", "admin", "site"):
        base = ROOT / folder
        sources += [base / "vite.config.ts", base / "astro.config.mjs"]
        sources += [
            p
            for p in (base / "src").rglob("*")
            if p.suffix in (".ts", ".tsx", ".astro", ".mjs") and "node_modules" not in p.parts
        ]
    text = "\n".join(p.read_text(encoding="utf-8") for p in sources if p.is_file())
    names = {n for s, ns, _ in _rows() if s == VITE_SECTION for n in ns}
    unread = sorted(n for n in names if not re.search(rf"\b{n}\b", text))
    if not _HAS_SITE:  # the public tree has no marketing site
        unread = sorted(set(unread) - SITE_ONLY_VITE)
    assert not unread, f"build variables on the page that no frontend reads: {unread}"


def test_documented_defaults_match_the_code() -> None:
    settings = _settings()
    sidecars = {folder: _sidecar_reads(folder) for folder in SIDECAR_SECTIONS.values()}
    wrong = []
    for section, names, default in _rows():
        if default is None or section in (VITE_SECTION, COMPOSE_SECTION):
            continue
        for name in names:
            if section in SIDECAR_SECTIONS:
                code = sidecars[SIDECAR_SECTIONS[section]].get(name)
                if code is None:
                    continue  # no literal default in the source to compare against
            elif name in settings:
                code = settings[name]
            else:
                continue  # read outside Settings (the API image, the restore CLI)
            reason = _default_mismatch(default, code)
            if reason:
                wrong.append(f"{name} ({section}): {reason}")
    assert not wrong, "defaults that differ from the code:\n" + "\n".join(wrong)
