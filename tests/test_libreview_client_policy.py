"""The LibreView credential path is ON-DEVICE ONLY — no client UI may collect the password.

LibreView is the one connector that *can* be pulled server-side (there is an unofficial
LibreLinkUp cloud API), and ``POST /families/{id}/integrations/libreview`` still does exactly
that. But server-side pull means two things we no longer want to offer through a UI:

* every user's LibreLinkUp login arrives from ONE server IP — an aggregator signature against an
  unofficial API (rate-limit / ToS / blast-radius risk), where a phone pulling for itself looks
  like exactly what it is; and
* it means holding a reusable, resettable medical-account password server-side, for a vendor
  account that is not ours to hold.

So the phone apps pull on-device (``android/data/LibreLinkUpClient.kt`` ↔
``ios/Data/LibreLinkUpClient.swift``), sealing the password in the platform keystore and POSTing
only the resulting readings to ``/measurements/batch``. Web cannot do that — the browser cannot
reach ``api.libreview.io`` (CORS) — so web offers no live-sync connect path at all, just the
credential-free CSV history import, and points at the app.

This is a static scan rather than a runtime check because the regression is a one-liner: any
re-added form, any "just wire the endpoint back up for desktop users" puts the credentials back
on the wire. It fails on the reintroduction itself.

The TRANSPORT layer is deliberately still allowed to declare the endpoint on the phone clients
(``ApiService.kt`` / ``ApiService.swift`` and their ``LibreViewConnect`` DTO): the endpoint is
live and supported for API/CLI consumers, and the Android DTO is pinned against
``android/generated/ApiModels.generated.kt`` by the drift guard in ``tests/test_contract.py``.
What must not exist is a SCREEN that asks a human for the password.

Siblings: ``tests/test_font_self_hosting.py`` (no third-party font fetches),
``tests/test_security_hardening.py`` (attack-surface statics).
"""

from __future__ import annotations

import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]

_SKIP_DIRS = {"node_modules", "dist", ".vite", "coverage", "storybook-static", "test-results"}

#: The connect endpoint's path, as it appears in any client that calls it.
_ENDPOINT = "integrations/libreview"

#: The generated client symbol for the same endpoint.
_CLIENT_METHOD = "connectLibreview"

#: Phone screens that render the Integrations UI. These may show the ON-DEVICE connector, but
#: must never wire up the server-pull connect call.
_PHONE_SCREENS = (
    "android/app/src/main/java/com/dossiermd/ui/IntegrationsScreen.kt",
    "ios/DossierMD/Screens/IntegrationsScreen.swift",
)

#: Phone files that MAY still name the endpoint: the transport mirrors of a live API contract.
_TRANSPORT_ALLOWED = {
    "android/app/src/main/java/com/dossiermd/data/ApiService.kt",
    "android/app/src/main/java/com/dossiermd/data/ApiModels.kt",
    "android/generated/ApiModels.generated.kt",
    "ios/DossierMD/Data/ApiService.swift",
    "ios/DossierMD/Data/ApiModelsMeasurements.swift",
}


def _is_test_source(path: pathlib.Path) -> bool:
    """Stories and unit tests, which are not part of the shipped bundle.

    They are excluded because a test that asserts "no LibreView password field renders" has to
    NAME the string it is asserting the absence of (see
    ``web/src/pages/IntegrationsPage.stories.tsx``), and would otherwise trip this scan. The
    guarantee is about code that reaches a user's browser, which these do not.
    """
    return ".stories." in path.name or ".test." in path.name


def _web_sources() -> list[pathlib.Path]:
    """Every hand-written source file the patient web app ships."""
    root = _ROOT / "web" / "src"
    files = [
        p
        for p in root.rglob("*")
        if p.is_file()
        and p.suffix in {".ts", ".tsx"}
        and not _is_test_source(p)
        and not any(part in _SKIP_DIRS for part in p.relative_to(root).parts)
    ]
    assert files, "found no web sources to scan — the scan path is wrong, not the app clean"
    return files


def test_web_app_never_calls_the_libreview_connect_endpoint():
    """No web source may reach the server-pull connector.

    ``web/src/lib/api.gen.ts`` is EXCLUDED: it is generated wholesale from ``openapi.json`` and
    still describes the endpoint truthfully (it exists). What matters is that nothing
    hand-written calls it — a generated type declaration cannot post a password on its own.
    """
    offenders = []
    for path in _web_sources():
        if path.name == "api.gen.ts":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if _ENDPOINT in text or _CLIENT_METHOD in text:
            offenders.append(str(path.relative_to(_ROOT)))
    assert not offenders, (
        "The web app must never collect or forward LibreView credentials — the pull belongs on "
        "the user's own device, from their own IP. Offending file(s): "
        + ", ".join(sorted(offenders))
    )


def test_web_app_never_renders_a_libreview_password_field():
    """Belt-and-braces: no LibreView credential form, even one wired to something else."""
    offenders = []
    for path in _web_sources():
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "LibreView password" in text:
            offenders.append(str(path.relative_to(_ROOT)))
    assert not offenders, "A LibreView password field reappeared on web: " + ", ".join(
        sorted(offenders)
    )


@pytest.mark.parametrize("rel", _PHONE_SCREENS)
def test_phone_integrations_screen_offers_no_server_side_connect(rel: str):
    """The phone apps keep the on-device connector as the ONLY LibreView connect path.

    Both used to carry a second "Connect LibreView via our server" card as a fallback for the
    web-less case. It sent the password to us exactly like web did, so it goes with the web form.
    """
    path = _ROOT / rel
    assert path.exists(), f"{rel} moved — update _PHONE_SCREENS so this policy keeps applying"
    text = path.read_text(encoding="utf-8", errors="ignore")
    assert _CLIENT_METHOD not in text, (
        f"{rel} wires the server-pull LibreView connector back into the UI. The on-device pull "
        "(LibreLinkUpClient) is the only connect path a user may be offered."
    )
    assert "via our server" not in text, f"{rel} still offers a server-side LibreView connect card."


def test_libreview_transport_allowlist_is_accurate():
    """The transport allowlist must name files that really do still declare the endpoint.

    Without this, a stale allowlist entry would silently widen the policy: someone deletes the
    Retrofit method, the entry lingers, and a future re-add lands in an already-blessed file.
    """
    stale = []
    for rel in sorted(_TRANSPORT_ALLOWED):
        path = _ROOT / rel
        if not path.exists():
            stale.append(f"{rel} (missing)")
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if _ENDPOINT not in text and _CLIENT_METHOD not in text and "LibreViewConnect" not in text:
            stale.append(f"{rel} (no longer references the endpoint)")
    assert not stale, "Stale LibreView transport allowlist entries: " + ", ".join(stale)
