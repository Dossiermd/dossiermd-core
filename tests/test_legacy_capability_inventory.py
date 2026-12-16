"""A permanent guard against reintroducing a retired capability-link transport.

Scans the production source roots of every client and the backend for the retired forms —
a token in a URL query, a former path-token landing or API, the compound invitation keys,
the retired raw-token API paths — and compares every hit with an exact, reviewed
allowlist (path + rule + digest of the matched line + a reason). A new hit fails until it
is migrated to the fragment/handle transport or reviewed here; a stale allowlist entry
fails too, so the list can only describe what is really there.

Deliberately simpler than a dual-engine scanner:
stdlib only, production roots only (tests, docs and generated contracts are covered by
their own suites), and fail-closed discovery — a missing or empty root is an error, never
a clean result.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.edition import hosted_cases

pytestmark = pytest.mark.security_foundation

REPO_ROOT = Path(__file__).resolve().parents[1]
ALLOWLIST = REPO_ROOT / "tests/fixtures/legacy_capability_allowlist.json"

# Production source only. Generated contract mirrors (openapi.json, api.gen.ts, the
# Android reference) and the generated route-policy table are checked by test_contract /
# test_route_policy; the committed viewer dist is rebuilt from web/src and viewer/src.
SCAN_ROOTS: dict[str, str] = {
    "app": "app/main.py",
    "web/src": "web/src/lib/invites.ts",
    "admin/src": "admin/src/main.tsx",
    "android/app/src/main": "android/app/src/main/java/com/dossiermd/ui/Invites.kt",
    "ios/DossierMD": "ios/DossierMD/UI/Invites.swift",
    "shared/src": "shared/src/ui/button.tsx",
    "viewer/src": "viewer/src/registry.tsx",
}
SUFFIXES = {".py", ".ts", ".tsx", ".kt", ".swift", ".js", ".mjs", ".html"}
EXCLUDED_FILES = {"app/route_policy.py"}  # generated from the reviewed policy JSON
# The retired landing prefixes and raw-token API paths. The hosted extension adds its own
# source roots when it is loaded.
PATH_TOKEN_PREFIXES = ["s", "report", "intake"]
RETIRED_API_PATHS = [
    "/invitations/lookup",
    "/auth/email/verify-link",
    "/email/verify-link",
    "/inbound/confirm-sender",
]
# Reviewed hits, each with its written reason. The extension adds its own beside its tests.
ALLOWLISTS = [ALLOWLIST]
if (_hosted := hosted_cases("legacy_capability_cases")) is not None:
    SCAN_ROOTS.update(_hosted.SCAN_ROOTS)
    EXCLUDED_FILES |= _hosted.EXCLUDED_FILES
    PATH_TOKEN_PREFIXES += _hosted.PATH_TOKEN_PREFIXES
    RETIRED_API_PATHS += _hosted.RETIRED_API_PATHS
    ALLOWLISTS.append(_hosted.ALLOWLIST)
EXCLUDED_DIRS = {"node_modules", "__pycache__", ".gradle", "build", "dist"}
# Generated contract mirrors and client test/story files (the retirement suites own those).
GENERATED_OR_TEST = re.compile(r"\.gen\.ts$|\.(?:test|spec|stories)\.tsx?$")

KEY = r"(?:token|invite_token|proof_token|pw)"
RULES: dict[str, re.Pattern[str]] = {
    # A capability secret in a URL query string, literal or built.
    "query_literal": re.compile(rf"[?&]{KEY}=", re.IGNORECASE),
    "query_builder": re.compile(
        rf"appendQueryParameter\(\s*[\"']{KEY}[\"']|URLQueryItem\(\s*name:\s*\"{KEY}\""
        rf"|searchParams\.(?:set|append)\(\s*[\"']{KEY}[\"']"
    ),
    # The former path-token landings and the retired token-URL API.
    "path_token": re.compile(
        rf"[\"'`]/(?:{'|'.join(PATH_TOKEN_PREFIXES)})/\$\{{|(?<=[\"'`])/shared/(?!contact[\"'`])"
    ),
    # The compound invitation keys and the raw link proof.
    "compound": re.compile(r"\b(?:invite_token|proof_token)\b"),
    # Retired raw-token API operations.
    "retired_api": re.compile(
        "|".join(re.escape(path) for path in RETIRED_API_PATHS) + r"|[\"']/invitations/accept[\"']"
    ),
}


@dataclass(frozen=True)
class LegacyHit:
    path: str
    rule: str
    digest: str  # sha256 of the stripped matched line; the line itself is never printed


class ScanCoverageError(RuntimeError):
    pass


def discover(root: Path = REPO_ROOT) -> dict[str, list[Path]]:
    found: dict[str, list[Path]] = {}
    for name, anchor in SCAN_ROOTS.items():
        base = root / name
        if not base.is_dir():
            raise ScanCoverageError(f"missing_scan_root:{name}")
        files = [
            f
            for f in sorted(base.rglob("*"))
            if f.is_file()
            and f.suffix in SUFFIXES
            and not EXCLUDED_DIRS & set(f.relative_to(root).parts)
            and f.relative_to(root).as_posix() not in EXCLUDED_FILES
            and not GENERATED_OR_TEST.search(f.name)
        ]
        if not files:
            raise ScanCoverageError(f"empty_scan_root:{name}")
        if not (root / anchor).is_file():
            raise ScanCoverageError(f"missing_source_anchor:{anchor}")
        found[name] = files
    return found


def scan(root: Path = REPO_ROOT) -> list[LegacyHit]:
    hits: list[LegacyHit] = []
    for files in discover(root).values():
        for file in files:
            text = file.read_text(encoding="utf-8")
            rel = file.relative_to(root).as_posix()
            for line in text.splitlines():
                for rule, pattern in RULES.items():
                    if pattern.search(line):
                        digest = hashlib.sha256(line.strip().encode()).hexdigest()
                        hits.append(LegacyHit(rel, rule, digest))
    return hits


def _allowlist() -> list[dict]:
    entries = [entry for path in ALLOWLISTS for entry in json.loads(path.read_text())]
    for entry in entries:
        assert set(entry) == {"path", "rule", "digest", "count", "reason"}, entry
        assert entry["reason"].strip() and "*" not in entry["path"], entry
        assert entry["rule"] in RULES and entry["count"] >= 1, entry
    keys = [(e["path"], e["rule"], e["digest"]) for e in entries]
    assert len(keys) == len(set(keys)), "duplicate allowlist entries"
    return entries


def unreviewed(hits: list[LegacyHit], entries: list[dict]) -> tuple[dict, dict]:
    """(hits not covered by the allowlist, allowlist entries that no longer match)."""
    from collections import Counter

    seen = Counter((h.path, h.rule, h.digest) for h in hits)
    allowed = {(e["path"], e["rule"], e["digest"]): e["count"] for e in entries}
    extra = {k: n - allowed.get(k, 0) for k, n in seen.items() if n > allowed.get(k, 0)}
    stale = {k: n for k, n in allowed.items() if seen.get(k, 0) != n}
    return extra, stale


def test_no_retired_capability_forms_outside_allowlist():
    extra, stale = unreviewed(scan(), _allowlist())
    assert not extra, "unreviewed retired capability forms:\n" + "\n".join(
        f"  {path} [{rule}] {digest[:12]} x{n}" for (path, rule, digest), n in sorted(extra.items())
    )
    assert not stale, "stale allowlist entries:\n" + "\n".join(
        f"  {path} [{rule}] {digest[:12]}" for (path, rule, digest) in sorted(stale)
    )


@pytest.mark.parametrize(
    ("source", "rule"),
    [
        ('url = base + "/reset?token=" + raw', "query_literal"),
        ("fetch(`/verify-email?%s&pw=${p}`)", "query_literal"),
        ('b.appendQueryParameter("token", value)', "query_builder"),
        ('URLQueryItem(name: "invite_token", value: v)', "query_builder"),
        ('params.searchParams.set("proof_token", v)', "query_builder"),
        ("navigate(`/report/${token}`)", "path_token"),
        ('request("/shared/" + token)', "path_token"),
        ('{"invite_token": a, "proof_token": b}', "compound"),
        ('client.get("/invitations/lookup")', "retired_api"),
        ('post("/inbound/confirm-sender", body)', "retired_api"),
    ],
)
def test_detector_covers_each_retired_form(tmp_path, source, rule):
    for name, anchor in SCAN_ROOTS.items():
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
        (tmp_path / anchor).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / anchor).write_text("// harmless\n")
    for name in SCAN_ROOTS:
        probe = tmp_path / name / "probe.ts"
        probe.write_text(source + "\n")
        hits = scan(tmp_path)
        assert any(h.path == f"{name}/probe.ts" and h.rule == rule for h in hits), (name, rule)
        extra, _ = unreviewed(hits, [])
        assert extra
        probe.unlink()


def test_modern_forms_are_not_hits(tmp_path):
    for anchor in SCAN_ROOTS.values():
        (tmp_path / anchor).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / anchor).write_text("// harmless\n")
    (tmp_path / "web/src/modern.ts").write_text(
        "const url = `${base}/report#token=${encodeURIComponent(t)}`;\n"
        'post("/capabilities/open", { purpose, token });\n'
        'post("/shared/contact", body);\n'
    )
    assert scan(tmp_path) == []


@pytest.mark.parametrize(
    "damage", ["missing_scan_root", "empty_scan_root", "missing_source_anchor"]
)
def test_discovery_fails_closed(tmp_path, damage):
    for anchor in SCAN_ROOTS.values():
        (tmp_path / anchor).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / anchor).write_text("// harmless\n")
    victim, anchor = "web/src", SCAN_ROOTS["web/src"]
    if damage == "missing_scan_root":
        import shutil

        shutil.rmtree(tmp_path / victim)
    elif damage == "empty_scan_root":
        (tmp_path / anchor).unlink()
        (tmp_path / victim / "lib/blob.bin").write_bytes(b"\x00")
    else:
        (tmp_path / anchor).unlink()
        (tmp_path / victim / "other.ts").write_text("// harmless\n")
    with pytest.raises(ScanCoverageError, match=damage):
        scan(tmp_path)


def test_scan_is_anchored_to_this_file_not_the_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert REPO_ROOT == Path(__file__).resolve().parents[1]
    assert {name: len(files) > 0 for name, files in discover().items()} == dict.fromkeys(
        SCAN_ROOTS, True
    )
