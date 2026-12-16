"""Guard the explicit-true contract across the three client helpers.

Behavior is exercised in featureFlags.test.tsx and the native TargetFamilyFlags /
FeatureReadiness suites. This source drift guard catches a client restoring its
own defaults instead of consuming the server's resolved map.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLIENTS = {
    "web": (
        "web/src/lib/featureFlags.tsx",
        r"export function operatorFlagValue\([^\n]+\)[:\w\s]*\{([^}]+)\}",
        "return flags !== undefined && Object.prototype.hasOwnProperty.call(flags, key) "
        "&& flags[key] === true;",
    ),
    "android": (
        "android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt",
        r"fun operatorFlagValue\([^\n]+\): Boolean =\s*([^\n]+)",
        "featureFlags[key] == true",
    ),
    "ios": (
        "ios/DossierMD/Data/DossierMDRepository.swift",
        r"func operatorFlagValue\([^\n]+\) -> Bool \{([^}]+)\}",
        "featureFlags[key] == true",
    ),
}


@pytest.mark.parametrize("client", CLIENTS)
def test_client_flag_helper_requires_explicit_true(client: str) -> None:
    relative_path, pattern, expected = CLIENTS[client]
    source = (ROOT / relative_path).read_text()
    match = re.search(pattern, source)
    assert match, f"{client} lost its canonical operatorFlagValue helper"
    assert " ".join(match.group(1).split()) == expected, client
    assert "DEFAULT_ON_DISPLAY_FLAGS" not in source, client
