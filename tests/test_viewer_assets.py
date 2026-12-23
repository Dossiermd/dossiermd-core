"""The committed viewer bundle vs. what the backend actually archives — **Gate A**.

`app/export/viewer_assets/` is a build artifact that is COMMITTED (so pip/CLI/pytest never
need Node), and `viewer-manifest.json` is that build's own statement of what it can show:
which archive datasets it renders, which it deliberately doesn't (and why), and which
feature keys it offers or explains as unavailable offline. These tests hold that statement
against the backend it has to keep up with — a new archived dataset or a new feature flag
cannot ship without the viewer either rendering it or writing down why it doesn't.

**These tests trust the COMMITTED file, and they are only sound because CI rebuilds it.**
Gate B is the `.github/workflows/viewer-gate.yml` step *"Committed viewer dist is fresh
(rebuild-and-diff)"*: it runs `npm run build:viewer` and fails if `app/export/viewer_assets/`
moves. Without it a stale manifest would satisfy everything here while the actual bundle
said something else — so do not delete that step believing this file covers it. The third
gate, `web/src/lib/viewerCoverage.test.ts`, holds the same manifest against the web app's
nav/hideable registries.

Sibling suites: `tests/test_viewer_emit.py` (the emission protocol + the backend half of
the registry, `_DATA_KEYS ⊆ VIEWER_DATASETS`) and `viewer/src/registry.test.ts` (the
viewer's own sections vs. the `coverage.ts` this manifest is stamped from).
"""

from __future__ import annotations

import io
import json
import re
import zipfile

import pytest

from app.export.portable import _DATA_KEYS
from app.export.viewer import BOOT_PROTOCOL, MEASUREMENTS_DAILY_KEY, load_viewer_assets
from app.services.feature_flags import KNOWN_FLAGS
from app.services.hubs.archive import HUB_DATA_KEY
from tests.edition import hosted_cases
from tests.recent_auth_cases import proof_headers
from tests.test_portable import _auth, _ctx

REBUILD = (
    "run `npm run build:viewer` and commit app/export/viewer_assets/ (the dist is a "
    "committed build artifact — CI's rebuild-and-diff step checks it)"
)

# Backend flag keys that are deliberately NOT a viewer surface: they gate an affordance
# *inside* a page, a live-service action, or server-side compute — never a section a reader
# would look for in an archive. Anything else in KNOWN_FLAGS must be classified by the
# viewer (rendered, or explained in `features_na`). Add here only with a real reason.
FLAGS_WITH_NO_VIEWER_SURFACE = {
    "hub_builder": "creating and editing hub layouts — the offline viewer never edits",
    "archive_import": "importing an archive into a live unit — an action, not a page",
    "break_glass": "emergency access to a connected LIVE family",
    "imaging_viewer": (
        "gates in-app DICOM rendering; the archive ships pre-rendered slice previews instead"
    ),
    "family_key_change": "changing a LIVE family's keys — an owner's action, not health data",
    "food_estimate": (
        "estimating food from a typed description — a live action inside the Nutrition "
        "page; the archive shows the RESULT (the source/confidence chip), not the tool"
    ),
    "food_estimate_photo": "estimating food from a photo — needs the live AI service",
    "lab_extraction": "extracting readings from a document — needs the live parser",
    "measurements": (
        "the viewer's Measurements section is unconditional, exactly like web's nav item "
        "(which carries no flag) — an archive of readings that hides them is nonsense"
    ),
    "public_api": "personal access tokens for /api/v1 — an account surface, not health data",
    "mcp_connector": "AI assistant connector tokens for /mcp — an account surface, not health data",
    "record_explanations": (
        "gates live explanation actions; saved artifacts are governed separately by "
        "archive dataset coverage"
    ),
    "trigger_finder": "server-side case-crossover analysis, not exported data",
}
# The hosted extension's flags join the list when the extension is loaded.
if (_hosted := hosted_cases("viewer_flag_cases")) is not None:
    FLAGS_WITH_NO_VIEWER_SURFACE |= _hosted.FLAGS_WITH_NO_VIEWER_SURFACE


def _manifest() -> dict:
    """The COMMITTED `viewer-manifest.json`, read the way the exporter reads it."""
    return load_viewer_assets().manifest


def test_viewer_manifest_contains_no_account_authentication_state():
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES
    from tests.test_scaling_backup import AUTH_EXCLUSION_REASON, AUTH_TABLES, _assert_no_auth_state

    # The exclusion reason lives at the archive boundary; it is never a viewer dataset.
    for name in AUTH_TABLES:
        assert ARCHIVE_EXCLUDED_TABLES.get(name) == AUTH_EXCLUSION_REASON
    _assert_no_auth_state(json.dumps(_manifest()).encode())


# --- 1. every archived dataset is rendered or explained -----------------------------


def test_data_keys_covered_by_viewer_manifest():
    """The headline: `_DATA_KEYS` == what the viewer renders ∪ what it excludes on purpose."""
    manifest = _manifest()
    rendered = set(manifest["datasets"])
    exclusions = manifest["datasets_excluded"]
    excluded = set(exclusions)

    both = sorted(rendered & excluded)
    assert not both, f"viewer-manifest both renders and excludes {both} — pick one"

    missing = sorted(set(_DATA_KEYS) - rendered - excluded)
    assert not missing, (
        f"dataset(s) {missing} are archived but the offline viewer neither renders nor "
        "excludes them — add a viewer section (viewer/src/registry.tsx + coverage.ts) or a "
        f"datasets_excluded reason, then {REBUILD}."
    )
    unknown = sorted((rendered | excluded) - set(_DATA_KEYS))
    assert not unknown, (
        f"viewer-manifest names dataset(s) {unknown} not in _DATA_KEYS — stale viewer "
        "coverage; rebuild after removing the section."
    )

    for key, reason in exclusions.items():
        assert isinstance(reason, str) and reason.strip(), (
            f"datasets_excluded['{key}'] has no reason — an unrendered dataset must say why, "
            "because that sentence is what the reader is shown."
        )

    # Viewer-derived keys are delivered through boot, never as `data/*.json`.
    derived = set(manifest["viewer_data_keys"])
    assert MEASUREMENTS_DAILY_KEY in derived, (
        f"the daily-bucket series {MEASUREMENTS_DAILY_KEY!r} is missing from "
        f"viewer_data_keys — no section renders it, {REBUILD}."
    )
    assert HUB_DATA_KEY in derived, (
        f"{HUB_DATA_KEY!r} is missing from viewer_data_keys — no section renders it, {REBUILD}."
    )
    assert not derived & set(_DATA_KEYS), (
        f"viewer_data_keys {sorted(derived & set(_DATA_KEYS))} are archive datasets, not "
        "derived ones — they belong in `datasets`."
    )


def test_assistant_cache_has_no_offline_dataset_or_permission_surface():
    manifest = _manifest()
    assert "requires the live AI backend" in manifest["features_na"]["assistant"]
    datasets = set(_DATA_KEYS) | set(manifest["datasets"]) | set(manifest["datasets_excluded"])
    for name in (
        "assistant_threads",
        "assistant_messages",
        "assistant_thread_subjects",
        "assistant_thread_sources",
    ):
        assert name not in datasets


# --- 2. the bundle itself -----------------------------------------------------------


def test_viewer_assets_committed_and_wired():
    """The bundle and notices are really committed, really built, and wired for `file://`."""
    assets = load_viewer_assets()
    notices = assets.third_party_licences.decode("utf-8")
    for package in ("react@", "react-dom@", "tailwindcss@", "lucide-react@"):
        assert package in notices
    assert "Permission is hereby granted" in notices

    # A placeholder/empty bundle would satisfy every other test in here.
    assert len(assets.app_js) > 100_000, (
        f"app.js is only {len(assets.app_js)} bytes — that is not the built viewer, {REBUILD}."
    )
    assert len(assets.app_css) > 10_000, f"app.css is only {len(assets.app_css)} bytes, {REBUILD}."
    assert assets.manifest, f"viewer-manifest.json is empty, {REBUILD}."

    html = assets.index_html
    assert "__TITLE__" in html, (
        "index.html lost its __TITLE__ placeholder — archives would all be titled the same"
    )
    # The page must work from file:// with the network off, forever.
    for forbidden in ('type="module"', "crossorigin", "http://", "https://"):
        assert forbidden not in html, (
            f"index.html contains {forbidden!r} — modules and remote assets are blocked under "
            "file://, so the archive would open blank on a plane."
        )
    # The archive ships no favicon file, so the icon must be inline: a relative href would point
    # at nothing on disk, and an absolute one would reach for the network.
    icons = re.findall(r'<link\b[^>]*\brel="[^"]*\bicon\b[^"]*"[^>]*>', html)
    assert len(icons) == 1, f"index.html has {len(icons)} icon links, not exactly one, {REBUILD}."
    icon_href = re.search(r'\bhref="([^"]*)"', icons[0])
    assert icon_href and icon_href.group(1).startswith("data:image/svg+xml,"), (
        "the favicon must be a self-contained data:image/svg+xml URI — the archive is opened "
        f"over file:// with no favicon file beside it, {REBUILD}."
    )
    # No HTTP headers exist under file://, so the page carries its own policy: no requests,
    # plugins, base rewrites or form posts, whatever a later template or dependency adds.
    csp = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)"', html)
    assert csp, f"index.html lost its Content-Security-Policy meta tag, {REBUILD}."
    for directive in (
        "connect-src 'none'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'none'",
    ):
        assert directive in csp.group(1), f"the viewer's CSP lost {directive!r}, {REBUILD}."
    assert 'href="viewer/app.css"' in html
    boot_at = html.find('src="viewer/data/boot.js"')
    app_at = html.find('src="viewer/app.js"')
    assert boot_at >= 0 and app_at >= 0, "index.html no longer loads boot.js + app.js"
    assert boot_at < app_at, (
        "index.html loads app.js before boot.js — the app would start with no manifest "
        "(both are `defer`, so document order is execution order)."
    )


def test_missing_bundle_names_the_build_step(tmp_path, monkeypatch):
    """A missing bundle is a build mistake, and must say so — not fail somewhere downstream."""
    from app.export import viewer

    root = tmp_path / "viewer_assets"
    root.mkdir()
    (root / "index.html").write_text("<title>__TITLE__</title>")
    (root / "app.css").write_text("")
    (root / "viewer-manifest.json").write_text('{"boot_protocol": 1}')
    monkeypatch.setattr(viewer, "_asset_root", lambda: root)

    with pytest.raises(RuntimeError) as exc:
        viewer.load_viewer_assets()
    assert "app.js" in str(exc.value)
    assert "npm run build:viewer" in str(exc.value)


# --- 3. the manifest's own shape ----------------------------------------------------


def test_viewer_manifest_shape():
    manifest = _manifest()

    version = manifest["viewer_version"]
    assert isinstance(version, str) and re.fullmatch(r"\d+\.\d+\.\d+(?:[-+].+)?", version), (
        f"viewer_version {version!r} is not semver — it stamps every archive's manifest."
    )
    assert manifest["boot_protocol"] == BOOT_PROTOCOL, (
        "the committed bundle speaks boot protocol "
        f"{manifest['boot_protocol']} but app/export/viewer.py emits {BOOT_PROTOCOL} — "
        f"the two halves of the shard contract have drifted, {REBUILD}."
    )

    features = set(manifest["features"])
    features_na = manifest["features_na"]
    assert features and features_na, "a build that offers or explains nothing is not a viewer"
    both = sorted(features & set(features_na))
    assert not both, f"feature(s) {both} are both offered and excused — pick one"
    for key, reason in features_na.items():
        assert isinstance(reason, str) and reason.strip(), (
            f"features_na['{key}'] has no reason — the viewer shows that sentence to explain "
            "why the page isn't there."
        )


@pytest.mark.asyncio
async def test_archive_stamps_viewer_version(client):
    """Every archive records WHICH viewer build it shipped, so a bug report is traceable."""
    token, unit_id, _ = await _ctx(client, "viewer-version@example.com")
    resp = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, _auth(token), unit_id)
    )
    assert resp.status_code == 200, resp.text
    with zipfile.ZipFile(io.BytesIO(resp.content)) as z:
        manifest = json.loads(z.read("manifest.json"))
        shipped = json.loads(z.read("viewer/viewer-manifest.json"))

    committed = _manifest()
    assert manifest["viewer"] == {
        "version": committed["viewer_version"],
        "boot_protocol": BOOT_PROTOCOL,
    }
    assert shipped == committed, "the archive shipped a different manifest than the committed one"


# --- 4. every feature key the backend knows is classified ---------------------------


def test_known_flags_are_classified_by_the_viewer():
    """A new gateable feature can't ship without the viewer deciding what it means offline.

    `KNOWN_FLAGS` is the authoritative enumeration (the archive's own `viewer_context.flags`
    snapshot only carries the rows that happen to exist on that instance, so it would go
    green on an instance with no flag rows at all). Every key is either a viewer feature, an
    explained-as-unavailable one, or listed above as not being a viewer surface at all.
    """
    manifest = _manifest()
    classified = set(manifest["features"]) | set(manifest["features_na"])
    unclassified = sorted(
        {key for key, _, _ in KNOWN_FLAGS} - classified - set(FLAGS_WITH_NO_VIEWER_SURFACE)
    )
    assert not unclassified, (
        f"feature flag(s) {unclassified} are known to the backend but the offline viewer "
        "neither offers nor explains them — give the section its flag (or an FEATURES_NA/"
        f"NAV_NA reason) in viewer/src/registry.tsx + coverage.ts, then {REBUILD}. If the flag "
        "gates something INSIDE a page or a live-only action, add it to "
        "FLAGS_WITH_NO_VIEWER_SURFACE here with the reason."
    )
    stale = sorted(set(FLAGS_WITH_NO_VIEWER_SURFACE) - {key for key, _, _ in KNOWN_FLAGS})
    assert not stale, (
        f"FLAGS_WITH_NO_VIEWER_SURFACE names flag(s) {stale} that KNOWN_FLAGS no longer has "
        "— drop them."
    )
    overlap = sorted(set(FLAGS_WITH_NO_VIEWER_SURFACE) & classified)
    assert not overlap, (
        f"flag(s) {overlap} are excused here AND classified by the viewer — remove the "
        "excuse, the viewer has an opinion."
    )


def test_claim_permission_is_explicitly_nonportable_account_authority():
    from app.backup.archive import BACKUP_EXCLUDED_TABLES, BACKUP_TABLES
    from app.export.portable import ARCHIVE_EXCLUDED_TABLES, ARCHIVE_TABLES

    reason = "Claim permission is live account authority, not a medical record; the offline viewer has no accounts or writes."
    assert reason in ARCHIVE_EXCLUDED_TABLES["claim_grants"]
    assert "claim_grants" in BACKUP_EXCLUDED_TABLES
    assert "claim_grants" not in {model.__tablename__ for model, _, _ in BACKUP_TABLES}
    assert "claim_grants" not in ARCHIVE_TABLES
    assert "claim_grants" not in _DATA_KEYS
