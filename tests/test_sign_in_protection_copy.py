"""The phones' sign-in protection copy is the same on both.

Android ui/SignInProtection.kt and ui/TwoFactorSettings.kt ↔ iOS Screens/SignInProtection.swift and
Screens/TwoFactorSettings.swift.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "android/app/src/main/java/com/dossiermd/ui"
IOS = ROOT / "ios/DossierMD/Screens"
NAME = r"((?:PROTECT|PASSKEY|TOTP)_[A-Z_]+)"
# Android versions, and a phone with no password manager to save a passkey, exist only there.
ANDROID_ONLY = {"PASSKEY_OLD_ANDROID", "PASSKEY_NO_PROVIDER"}


def _copy(folder: Path, suffix: str, keyword: str) -> dict[str, str]:
    text = "".join(
        (folder / f"{name}.{suffix}").read_text("utf-8")
        for name in ("SignInProtection", "TwoFactorSettings")
    )
    return dict(re.findall(rf'^{keyword} {NAME} = "(.*)"$', text, re.MULTILINE))


def test_the_phones_say_the_same() -> None:
    android = _copy(ANDROID, "kt", "const val")
    ios = _copy(IOS, "swift", "let")
    assert set(android) - set(ios) == ANDROID_ONLY
    assert {name: android[name] for name in ios} == ios
