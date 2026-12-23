"""Self-hostable builds carry no default call home to the project.

DossierMD sends no telemetry, crash reports or update checks, and nothing a self-hoster builds
contacts the project's own servers unless they configure it. This check scans the public source
and build configuration (the backend, the clients, the sidecars, every Dockerfile and Compose
file) for project-owned hostnames and fails, with the file and line, on any occurrence that is
not in ALLOWED below. Each allowed entry carries the reason it is not a default call.

Paths the publication manifest classes as private are skipped (ADR-0063): the hosted
service legitimately points at its own hosts. Tests and Markdown are skipped too: they are not
build inputs.

The web build's speech-model address (VITE_WHISPER_MODEL_URL) is a build variable, so a value
baked into an image would make every browser using it fetch from there. Its default is pinned
empty in every self-host build path.
"""

from __future__ import annotations

import functools
import os
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Project-owned domains. Add a domain here when the project registers one.
PROJECT_DOMAINS = ("dossiermd.com",)
HOST = re.compile(
    r"(?<![\w-])((?:[a-z0-9-]+\.)*(?:"
    + "|".join(re.escape(d) for d in PROJECT_DOMAINS)
    + r"))(?![\w-])",
    re.IGNORECASE,
)

SCAN_ROOTS = (
    "app/",
    "web/src/",
    "web/index.html",
    "web/vite.config.ts",
    "web/public/",
    "shared/",
    "viewer/src/",
    "admin/src/",
    "android/",
    "ios/",
    "integrations/",
    "ai/",
    "kms/",
    "parser_runner/",
    "recovery_hsm/",
    "restore_runner/",
)
TEXT_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".kt",
    ".kts",
    ".swift",
    ".xml",
    ".json",
    ".plist",
    ".entitlements",
    ".yml",
    ".yaml",
    ".toml",
    ".properties",
    ".html",
    ".css",
    ".sh",
    ".gradle",
    ".txt",
    ".xcprivacy",
}
SKIP_DIRS = {
    "node_modules",
    "build",
    "dist",
    ".gradle",
    "__pycache__",
    "test",
    "tests",
    "androidTest",
    "__tests__",
    "generated",
}

# (path, host) -> why this is not a default call to the project.
ALLOWED: dict[tuple[str, str], str] = {
    (
        "app/selfhost_cli.py",
        "dossiermd.com",
    ): "doctor's check that no setting still holds the project domain: it only compares "
    "settings against the name and never calls it.",
    (
        "web/src/lib/regions.ts",
        "app.eu.dossiermd.com",
    ): "Hosted region chooser: shown only on the hosted origins; a self-hosted web app is "
    "served from its own origin and calls only that.",
    ("web/src/lib/regions.ts", "app.us.dossiermd.com"): "Hosted region chooser (see the EU entry).",
    (
        "android/app/src/main/java/com/dossiermd/data/Environments.kt",
        "app.eu.dossiermd.com",
    ): "Hosted region presets beside the person's own server field: chosen at sign-in, "
    "never a default call.",
    (
        "android/app/src/main/java/com/dossiermd/data/Environments.kt",
        "app.us.dossiermd.com",
    ): "Hosted region list (see the EU entry).",
    (
        "android/app/src/main/AndroidManifest.xml",
        "app.eu.dossiermd.com",
    ): "App Links for password reset links of the hosted service: Android, not the app, reads "
    "them, and the app calls nothing because of them.",
    ("android/app/src/main/AndroidManifest.xml", "app.us.dossiermd.com"): "App Links (see eu).",
    (
        "ios/DossierMD/DossierMD.entitlements",
        "eu.dossiermd.com",
    ): "Associated Domains for passkeys on the hosted service: Apple's CDN, not the app, reads "
    "them; whoever signs their own build replaces them with their own domain.",
    ("ios/DossierMD/DossierMD.entitlements", "us.dossiermd.com"): "Associated Domains (see eu).",
    (
        "ios/DossierMD/DossierMD.entitlements",
        "app.eu.dossiermd.com",
    ): "Associated Domains (see eu).",
    (
        "ios/DossierMD/DossierMD.entitlements",
        "app.us.dossiermd.com",
    ): "Associated Domains (see eu).",
    (
        "ios/project.yml",
        "eu.dossiermd.com",
    ): "Associated Domains, the XcodeGen source of the entitlements.",
    ("ios/project.yml", "us.dossiermd.com"): "Associated Domains (see eu).",
    ("ios/project.yml", "app.eu.dossiermd.com"): "Associated Domains (see eu).",
    ("ios/project.yml", "app.us.dossiermd.com"): "Associated Domains (see eu).",
    (
        "shared/tno-pins.json",
        "app.eu.dossiermd.com",
    ): "Server-key pins keyed by host: read only when the client already talks to that host, "
    "never a host the client contacts.",
    ("shared/tno-pins.json", "app.us.dossiermd.com"): "Server-key pins (see the EU entry).",
    (
        "shared/src/lib/apiReference.ts",
        "docs.dossiermd.com",
    ): "Documentation link, opened only when the person clicks it.",
    (
        "shared/src/help/content/settings-account.tsx",
        "docs.dossiermd.com",
    ): "Documentation link in help text, opened only when the person follows it.",
    (
        "android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt",
        "docs.dossiermd.com",
    ): "Documentation link in help text (twin of the shared help article).",
    (
        "ios/DossierMD/Help/HelpContentB.swift",
        "docs.dossiermd.com",
    ): "Documentation link in help text (twin of the shared help article).",
    (
        "app/export/fhir.py",
        "dossiermd.com",
    ): "FHIR canonical identifiers (code system and extension URIs): names, never fetched.",
    (
        "ios/DossierMD/Data/Environments.swift",
        "app.eu.dossiermd.com",
    ): "Hosted region presets beside the person's own server field: chosen at sign-in, "
    "never a default call (twin of the Android list).",
    ("ios/DossierMD/Data/Environments.swift", "app.us.dossiermd.com"): "Hosted region presets "
    "(see the EU entry).",
}


def _private_entries(root: Path) -> tuple[dict[str, str], bool]:
    manifest = root / "publication.toml"
    if not manifest.exists():  # no path classification in this tree: scan everything
        return {}, False
    data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    return {
        entry: cls for cls in ("public", "private", "split") for entry in data.get(cls, [])
    }, True


def _is_private(rel: str, entries: dict[str, str]) -> bool:
    best = ""
    for entry in entries:
        if (rel == entry or (entry.endswith("/") and rel.startswith(entry))) and len(entry) > len(
            best
        ):
            best = entry
    return entries.get(best) == "private"


def _is_test(rel: str) -> bool:
    parts = rel.split("/")
    name = parts[-1]
    return (
        any(p in SKIP_DIRS or p.endswith("Tests") for p in parts[:-1])
        or ".test." in name
        or ".stories." in name
        or name.endswith(("Test.kt", "Tests.swift"))
    )


def _is_build_config(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return name.startswith("Dockerfile") or (
        rel == name and re.fullmatch(r"docker-compose[^/]*\.ya?ml", name) is not None
    )


def scan_targets(root: Path = ROOT) -> list[str]:
    entries, _ = _private_entries(root)
    found: set[str] = set()
    paths = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames if d not in {"node_modules", ".git", ".venv", "dist", "build"}
        ]
        paths += [Path(dirpath) / name for name in filenames]
    for path in paths:
        rel = path.relative_to(root).as_posix()
        if _is_build_config(rel):
            found.add(rel)
        elif (
            rel.startswith(SCAN_ROOTS)
            and not _is_test(rel)
            and (path.suffix in TEXT_SUFFIXES or rel in SCAN_ROOTS)
        ):
            found.add(rel)
    return sorted(rel for rel in found if not _is_private(rel, entries))


def find_project_hosts(path: Path, rel: str) -> list[tuple[str, int, str]]:
    """Every project-owned hostname in one file: (rel, line number, host)."""
    hits = []
    text = path.read_text(encoding="utf-8", errors="replace")
    for number, line in enumerate(text.splitlines(), 1):
        for match in HOST.finditer(line):
            hits.append((rel, number, match.group(1).lower()))
    return hits


def scan(root: Path = ROOT) -> list[tuple[str, int, str]]:
    return [hit for rel in scan_targets(root) for hit in find_project_hosts(root / rel, rel)]


@functools.cache
def _repo_hits() -> tuple[tuple[str, int, str], ...]:
    return tuple(scan())


def test_no_project_host_outside_the_allowlist() -> None:
    offenders = [
        f"{rel}:{line}: {host}" for rel, line, host in _repo_hits() if (rel, host) not in ALLOWED
    ]
    assert not offenders, (
        "A self-hostable build must not default to a project-owned host. Make it "
        "configurable with an empty default, or add an ALLOWED entry with its reason:\n"
        + "\n".join(offenders)
    )


def test_every_allowed_entry_still_matches_and_has_a_reason() -> None:
    seen = {(rel, host) for rel, _, host in _repo_hits()}
    stale = [
        f"{rel}: {host}"
        for rel, host in ALLOWED
        if (rel, host) not in seen and (ROOT / rel).exists()
    ]
    assert not stale, "ALLOWED entries that match nothing — remove them:\n" + "\n".join(stale)
    assert all(reason.strip() for reason in ALLOWED.values())


def test_scan_covers_the_build_inputs() -> None:
    targets = set(scan_targets())
    for rel in (
        "docker-compose.yml",
        "Dockerfile",
        "ai/Dockerfile",
        "web/vite.config.ts",
        "web/src/lib/regions.ts",
        "app/config.py",
    ):
        assert rel in targets, rel
    entries, _ = _private_entries(ROOT)
    assert not any(_is_private(rel, entries) for rel in targets)
    assert not any(_is_test(rel) for rel in targets)


def test_a_seeded_project_default_is_caught(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "updates.py").write_text(
        'import os\nURL = os.environ.get("DM_UPDATE_URL", "https://updates.dossiermd.com/v1")\n'
    )
    (tmp_path / "Dockerfile").write_text("FROM scratch\nARG DM_TELEMETRY=https://t.DossierMD.com\n")
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  web:\n    environment:\n      VITE_WHISPER_MODEL_URL: ${X:-https://cdn.dossiermd.com/m/}\n"
    )
    (tmp_path / "app" / "clean.py").write_text('PACKAGE = "com.dossiermd.health"\n')
    assert sorted(scan(tmp_path)) == [
        ("Dockerfile", 2, "t.dossiermd.com"),
        ("app/updates.py", 2, "updates.dossiermd.com"),
        ("docker-compose.yml", 4, "cdn.dossiermd.com"),
    ]


WHISPER_SUBST = re.compile(r"\$\{VITE_WHISPER_MODEL_URL:?-(?P<v>[^}]*)\}")
WHISPER_ASSIGN = re.compile(r"(?<!\$\{)VITE_WHISPER_MODEL_URL\s*[:=]\s*(?P<v>[^\s#]*)")


def whisper_defaults(text: str) -> list[str]:
    """The default values VITE_WHISPER_MODEL_URL is given in a build file (quotes dropped).

    A pass-through (``${VITE_WHISPER_MODEL_URL:-x}``) contributes its default ``x``.
    """
    values = [m.group("v") for m in WHISPER_SUBST.finditer(text)]
    for match in WHISPER_ASSIGN.finditer(text):
        value = match.group("v").strip("\"'")
        if not value.startswith("${"):
            values.append(value)
    return [v.strip("\"'") for v in values]


def test_the_speech_model_address_is_empty_by_default_in_every_self_host_build() -> None:
    files = [rel for rel in scan_targets() if _is_build_config(rel)]
    files.append("web/vite.config.ts")
    for rel in files:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for value in whisper_defaults(text):
            assert value == "", f"{rel}: VITE_WHISPER_MODEL_URL defaults to {value!r}"
    speech = (ROOT / "web/src/lib/speech.ts").read_text(encoding="utf-8")
    assert 'import.meta.env.VITE_WHISPER_MODEL_URL ?? ""' in speech


def test_whisper_defaults_reads_compose_dockerfile_and_shell() -> None:
    assert whisper_defaults('      VITE_WHISPER_MODEL_URL: ""') == [""]
    assert whisper_defaults("ARG VITE_WHISPER_MODEL_URL=https://x.example/") == [
        "https://x.example/"
    ]
    assert whisper_defaults('-e VITE_WHISPER_MODEL_URL="${VITE_WHISPER_MODEL_URL:-}"') == [""]
    assert whisper_defaults("x=${VITE_WHISPER_MODEL_URL:-https://cdn.example/}") == [
        "https://cdn.example/"
    ]
