"""The phones never act on health data from a locked screen, and secrets copy as sensitive.

Source checks, because neither the notification action's options nor the clipboard flag is
observable from the JVM or XCTest without a device.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "android/app/src/main/java/com/dossiermd"
IOS = ROOT / "ios/DossierMD"


def test_taken_action_needs_the_device_unlocked_on_both_phones() -> None:
    android = (ANDROID / "notify/Reminders.kt").read_text()
    assert re.search(
        r'Action\.Builder\([^)]*"✓ Taken"[^)]*\)\s*\.setAuthenticationRequired\(true\)', android
    )
    assert 'addAction(R.drawable.ic_stat_notify, "✓ Taken"' not in android
    ios = (IOS / "Notify/Reminders.swift").read_text()
    assert re.search(r'title: "✓ Taken", options: \[\.authenticationRequired\]', ios)


def test_connection_code_copies_as_sensitive() -> None:
    screen = (ANDROID / "ui/ConnectionsScreen.kt").read_text()
    assert 'copyShareText(context, "Connection code", issued.code, sensitive = true)' in screen
    assert "LocalClipboardManager" not in screen


def test_server_supplied_links_open_only_as_https() -> None:
    # Twin of web AssessmentRisk.test.tsx "never links a server-supplied fallback that is not https".
    sites = {
        IOS / "Screens/BreakGlassPanel.swift": "safeAuthorizeUrl(releasedUrl)",
        IOS / "UI/AssessmentRisk.swift": "safeAuthorizeUrl(crisis.fallback_url)",
        IOS / "Screens/EmailInSettings.swift": "(policy?.privacy_url).flatMap(safeAuthorizeUrl)",
        ANDROID / "ui/AssessmentsScreen.kt": "safeAuthorizeUrl(crisis.fallback_url)",
    }
    for path, guard in sites.items():
        assert guard in path.read_text(), path
