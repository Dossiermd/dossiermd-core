"""The scanners and the Android build's downloads are pinned by hash, not by a tag or a version.

A tag can be moved to other bytes after review, so security.yml names its scanner images by
digest, and Gradle checks every plugin and library it downloads against
android/gradle/verification-metadata.xml. That file does not cover a JDK, so Gradle may not
download one.
"""

from __future__ import annotations

import re
import tomllib
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

import yaml

from scripts import scan_images

ROOT = Path(__file__).resolve().parent.parent
SECURITY = ROOT / ".github/workflows/security.yml"
METADATA = ROOT / "android/gradle/verification-metadata.xml"
NS = {"v": "https://schema.gradle.org/dependency-verification"}

VERIFICATION_OFF = re.compile(
    r"(?i:dependency[-.]?verification|write-verification)"
    # The short forms: any -F or -M on a Gradle command, and their values on any line.
    r"|(?i:gradle)[^\n]*[\s\"']-[a-zA-Z]*[FM]"
    r"|[\s\"']-[a-zA-Z]*F[\s\"',=]*(?i:off|lenient)"
    r"|[\s\"']-[a-zA-Z]*M[\s\"',=]*(?i:sha|md5|pgp)"
)


def _steps(job: str) -> list[dict]:
    return yaml.safe_load(SECURITY.read_text())["jobs"][job]["steps"]


def test_trufflehog_runs_an_image_pinned_by_digest() -> None:
    (step,) = [s for s in _steps("secrets") if "trufflehog" in s.get("uses", "")]
    version, _, digest = step["with"]["version"].partition("@")
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
    # The scanner and the action that calls it are the same release.
    assert re.search(rf"@[0-9a-f]{{40}} # v{re.escape(version)}\n", SECURITY.read_text())


def test_the_filesystem_scan_runs_the_same_trivy_image_as_the_image_scan() -> None:
    assert re.fullmatch(r"aquasec/trivy:[\d.]+@sha256:[0-9a-f]{64}", scan_images.TRIVY)
    # One FROM line holds the pin, and Dependabot reads it.
    dockerfile = (ROOT / "scripts/trivy/Dockerfile").read_text()
    lines = [line for line in dockerfile.splitlines() if not line.startswith("#")]
    assert lines == [f"FROM {scan_images.TRIVY}"]
    dependabot = yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())
    (docker,) = [u for u in dependabot["updates"] if u["package-ecosystem"] == "docker"]
    assert "/scripts/trivy" in docker["directories"]
    (run,) = [s["run"] for s in _steps("trivy") if "run" in s]
    assert """trivy="$(sed -n 's/^FROM //p' scripts/trivy/Dockerfile)"\n""" in run
    assert '-w /repo "$trivy" ' in run
    assert "--exit-code 1" in run and "--severity HIGH,CRITICAL" in run
    assert not [s for s in _steps("trivy") if "trivy" in s.get("uses", "")]


def test_every_trivy_exception_names_one_file_and_a_reason() -> None:
    exceptions = yaml.safe_load((ROOT / ".trivyignore.yaml").read_text())
    assert set(exceptions) == {"vulnerabilities", "misconfigurations"}
    for entry in exceptions["vulnerabilities"] + exceptions["misconfigurations"]:
        (path,) = entry["paths"]
        assert (ROOT / path).is_file(), path
        assert entry["statement"].strip()


def test_every_image_scan_exception_names_one_file_one_version_and_a_reason() -> None:
    exceptions = yaml.safe_load(scan_images.EXCEPTIONS.read_text())
    assert set(exceptions) == {"vulnerabilities"}
    for entry in exceptions["vulnerabilities"]:
        assert set(entry) == {"id", "paths", "purls", "expired_at", "statement"}
        assert isinstance(entry["expired_at"], date)
        (path,), (purl,) = entry["paths"], entry["purls"]
        assert "*" not in path
        assert re.fullmatch(r"pkg:[a-z]+/[^@*]+@[^@*]+", purl)
        assert entry["statement"].strip()


def test_gradle_downloads_no_jdk_and_ci_checks_the_signature_of_one_it_downloads() -> None:
    properties = (ROOT / "android/gradle.properties").read_text().splitlines()
    assert "org.gradle.java.installations.auto-download=false" in properties
    daemon = (ROOT / "android/gradle/gradle-daemon-jvm.properties").read_text()
    version = re.search(r"^toolchainVersion=(\d+)$", daemon, re.MULTILINE)
    assert version
    installs = [
        step["with"]
        for workflow in (ROOT / ".github/workflows").glob("*.yml")
        for job in yaml.safe_load(workflow.read_text())["jobs"].values()
        for step in job.get("steps", [])
        if step.get("uses", "").startswith("actions/setup-java@")
    ]
    assert installs
    for install in installs:
        assert install["java-version"] == version[1]
        assert install["verify-signature"] is True


def test_gradle_verifies_every_artifact_it_downloads() -> None:
    root = ET.parse(METADATA).getroot()  # noqa: S314 — our own committed file
    assert root.findtext("v:configuration/v:verify-metadata", namespaces=NS) == "true"
    # Source code and javadoc are what Android Studio fetches to show; no build runs them.
    trusted = root.findall("v:configuration/v:trusted-artifacts/v:trust", NS)
    assert all(t.get("reason") for t in trusted)
    assert [{k: v for k, v in t.attrib.items() if k != "reason"} for t in trusted] == [
        {"file": ".*-(sources|javadoc)[.]jar", "regex": "true"},
        {"group": "gradle", "name": "gradle", "file": "gradle-.*-src[.]zip", "regex": "true"},
    ]
    artifacts = root.findall("v:components/v:component/v:artifact", NS)
    assert artifacts
    for artifact in artifacts:
        hashes = artifact.findall("v:sha256", NS)
        assert len(hashes) == len(artifact), artifact.get("name")  # sha256 and nothing weaker
        assert all(re.fullmatch(r"[0-9a-f]{64}", h.get("value", "")) for h in hashes)
        # A nested <also-trust> is how Gradle records a second file for the same version.
        assert not [h for h in hashes if len(h)], artifact.get("name")


def test_the_checksums_cover_the_android_plugin_on_every_developer_platform() -> None:
    agp = tomllib.loads((ROOT / "android/gradle/libs.versions.toml").read_text())["versions"]["agp"]
    names = {
        a.get("name", "")
        for c in ET.parse(METADATA).getroot().iterfind("v:components/v:component", NS)  # noqa: S314
        if c.get("name") == "aapt2" and c.get("version", "").startswith(f"{agp}-")
        for a in c
    }
    for platform in ("linux", "osx", "windows"):
        assert [n for n in names if n.endswith(f"-{platform}.jar")], platform


def test_the_verification_check_finds_the_known_ways_to_write_the_switch() -> None:
    for line in (
        './gradlew -F "$MODE" lintDebug',
        "./gradlew -qF OFF lintDebug",
        '"$GRADLE" -F lenient lintDebug',
        'args("-F", "off")',
        "./gradlew -M sha256 lintDebug",
        'compile="$compile -M sha256"',
        "org.gradle.dependency.verification=off",
    ):
        assert VERIFICATION_OFF.search(line), line
    assert not VERIFICATION_OFF.search('grep -qxF "$path"')


def test_nothing_turns_gradle_verification_off() -> None:
    android = ROOT / "android"
    files = [
        *(ROOT / ".github/workflows").glob("*.yml"),
        *(ROOT / ".github/scripts").glob("*.sh"),
        *(ROOT / "scripts").glob("*.sh"),
        android / "gradle.properties",
        *(p for glob in ("*.gradle*", "*/*.gradle*") for p in android.glob(glob) if p.is_file()),
    ]
    assert android / "licences/verify.gradle" in files
    for path in files:
        text = path.read_text().replace("\\\n", " ")  # a continued command is one line
        assert not VERIFICATION_OFF.search(text), path.name
