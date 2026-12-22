"""Every manifest declares the project licence, and NOTICE credits what the builds ship."""

import json
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LICENCE = "LicenseRef-PolyForm-Shield-1.0.0"
PACKAGES = ["", "shared", "admin", "web", "viewer", "devdocs", "web/e2e"]


def test_pyproject_declares_the_licence_and_ships_its_files():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["license"] == LICENCE
    assert project["license-files"] == ["LICENSE", "NOTICE"]


def test_every_package_manifest_declares_the_licence():
    for package in PACKAGES:
        manifest = json.loads((ROOT / package / "package.json").read_text())
        assert manifest["license"] == LICENCE, package


def test_notice_credits_the_shipped_third_party_material():
    notice = (ROOT / "NOTICE").read_text()
    for credit in [
        "Inter",
        "SecLists",
        "Open Government Licence v3.0",
        "Pwned Passwords",
        "garmin-fit-sdk",
        "phc-winner-argon2",
        "trademarks",
        "https://creativecommons.org/licenses/by-nd/4.0/",
        "UNICODE LICENSE V3",
        "all-MiniLM-L6-v2",
        "Llama 3.2 Community License",
        "WHO Child Growth Standards",
        "CDC 2000 growth charts",
    ]:
        assert credit in notice, credit
    assert "tracked as an issue" not in notice


def test_notice_carries_the_licence_url_and_the_required_notice():
    # PolyForm Shield's Notices clause: every copy carries the terms or their URL, plus each
    # "Required Notice:" line. NOTICE travels with every bundle and in-app licence screen.
    notice = (ROOT / "NOTICE").read_text()
    required = [
        line
        for line in (ROOT / "LICENSE").read_text().splitlines()
        if line.startswith("Required Notice:")
    ]
    assert required and all(line in notice.splitlines() for line in required)
    assert "https://polyformproject.org/licenses/shield/1.0.0" in notice


@pytest.mark.parametrize("module", ["app", "wear"])
def test_the_android_apks_ship_the_current_notice(module):
    # Android cannot package a file from outside its project, so the phone and the separately
    # distributed Wear APK each keep a copy. After editing NOTICE:
    #   cp NOTICE android/app/src/main/res/raw/dossiermd_notice.txt
    #   cp NOTICE android/wear/src/main/res/raw/dossiermd_notice.txt
    copy = ROOT / f"android/{module}/src/main/res/raw/dossiermd_notice.txt"
    assert copy.read_bytes() == (ROOT / "NOTICE").read_bytes()


def test_standalone_integration_files_carry_the_licence_header():
    # The Home Assistant component and blueprints, the MCP bridge and the API examples are copied
    # out of the repository on their own (a blueprint is imported by URL as a single file), so each
    # file carries the licence and the Required Notice itself.
    files = [p for p in (ROOT / "integrations").rglob("*.py") if "tests" not in p.parts]
    files += list((ROOT / "integrations/home-assistant/blueprints").rglob("*.yaml"))
    files += [p for p in (ROOT / "examples/api").iterdir() if p.suffix in (".py", ".sh")]
    assert files
    for path in files:
        head = path.read_text().splitlines()[:4]
        assert "# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0" in head, path
        assert any(
            line.startswith("# Required Notice: Copyright 2026 DossierMD") for line in head
        ), path
