"""Source guards for how the phone apps handle secrets and server-supplied links.

The Swift and Kotlin suites cover the behaviour on their own CI; these guards keep the call
sites from drifting back in a change that only one platform's reviewer reads.
"""

from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
IOS = ROOT / "ios" / "DossierMD"
ANDROID_UI = ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "dossiermd" / "ui"


def _swift_sources() -> list[pathlib.Path]:
    return sorted(IOS.rglob("*.swift"))


def test_ios_copies_every_secret_with_a_one_minute_expiry():
    """Every iOS copy goes through `copyShareText` and names its sensitivity: a show-once key,
    phrase, password, code or capability link must not stay on the pasteboard indefinitely."""
    loose: list[str] = []
    unnamed: list[str] = []
    for path in _swift_sources():
        rel = path.relative_to(ROOT).as_posix()
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "UIPasteboard.general.setItems" in line and not rel.endswith(
                "UI/SharePasswords.swift"
            ):
                loose.append(f"{rel}:{n}")
            if re.search(r"\bcopyShareText\(", line) and "func copyShareText" not in line:
                if "sensitive:" not in line:
                    unnamed.append(f"{rel}:{n}")
    assert not loose, f"write the pasteboard through copyShareText(…, sensitive:): {loose}"
    assert not unnamed, f"pass sensitive: at every copyShareText call: {unnamed}"


def test_ios_api_sessions_keep_no_disk_cache_or_cookies():
    """Health data must not land in Library/Caches or a shared cookie jar that sign-out leaves."""
    offenders = [
        f"{p.relative_to(ROOT).as_posix()}"
        for p in _swift_sources()
        if "URLSessionConfiguration.default" in p.read_text(encoding="utf-8")
        or "URLSession.shared" in p.read_text(encoding="utf-8")
    ]
    assert not offenders, f"use URLSessionConfiguration.ephemeral: {offenders}"
    local_phi = (IOS / "Data" / "LocalPHI.swift").read_text(encoding="utf-8")
    assert "URLCache.shared.removeAllCachedResponses()" in local_phi
    assert "HTTPCookieStorage.shared.removeCookies" in local_phi


def test_ios_support_route_is_flag_gated():
    """A deep link or restored route must not open Support on a server that has it off."""
    builder = (IOS / "App" / "RouteBuilder.swift").read_text(encoding="utf-8")
    assert "if let flag = routeGateFlag(route) {" in builder
    navigation = (IOS / "App" / "Navigation.swift").read_text(encoding="utf-8")
    # `routeGateFlag` reads the flag off the nav entry; InboxNavigationTests runs it on every route.
    assert (
        'Dest(route: "support", label: "Support", icon: "person.wave.2", flag: "support"'
        in navigation
    )


def test_server_supplied_links_open_only_through_the_https_guard():
    """A server-supplied address is opened only after `safeAuthorizeUrl` (https with a host)."""
    android_breakglass = (ANDROID_UI / "BreakGlassPanel.kt").read_text(encoding="utf-8")
    assert "openInBrowser(context, req.url" not in android_breakglass
    assert "req.url?.let(::safeAuthorizeUrl)" in android_breakglass
    android_email_in = (ANDROID_UI / "EmailInSettings.kt").read_text(encoding="utf-8")
    assert "privacy_url?.let(::safeAuthorizeUrl)" in android_email_in
    assert "safeAuthorizeUrl(crisis.fallback_url)" in (
        ANDROID_UI / "AssessmentsScreen.kt"
    ).read_text(encoding="utf-8")
    ios_breakglass = (IOS / "Screens" / "BreakGlassPanel.swift").read_text(encoding="utf-8")
    assert "safeAuthorizeUrl(releasedUrl)" in ios_breakglass
    assert "(policy?.privacy_url).flatMap(safeAuthorizeUrl)" in (
        IOS / "Screens" / "EmailInSettings.swift"
    ).read_text(encoding="utf-8")
    assert "safeAuthorizeUrl(crisis.fallback_url)" in (
        IOS / "UI" / "AssessmentRisk.swift"
    ).read_text(encoding="utf-8")
