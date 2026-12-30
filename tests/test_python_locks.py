"""The shipped dependency set must be complete, hash checked and headless."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest
import yaml
from packaging.version import Version

from scripts import ci_changes, lock_python

ROOT = Path(__file__).resolve().parents[1]
# Every file the two uv projects (the workspace and the SAST scanner) read.
_INPUTS = (
    "pyproject.toml",
    "uv.lock",
    "kms/pyproject.toml",
    "ai/pyproject.toml",
    "scripts/sast/pyproject.toml",
    "scripts/sast/uv.lock",
    "scripts/lock_python.py",
)
_UV_IMAGE = re.compile(r"ghcr\.io/astral-sh/uv:(\S+)@sha256:[a-f0-9]{64}")


def _copy_inputs(destination: Path) -> None:
    for name in _INPUTS:
        (destination / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, destination / name)


def _packages(lock: str = "uv.lock") -> dict[str, dict]:
    packages = tomllib.loads((ROOT / lock).read_text())["package"]
    names = [package["name"] for package in packages]
    assert len(names) == len(set(names)), "one version of each package"
    return {package["name"]: package for package in packages}


def _closure(packages: dict[str, dict], roots: list[dict]) -> set[str]:
    """Every package the dependency entries ``roots`` reach, extras included, markers ignored."""
    seen: set[str] = set()
    todo = list(roots)
    while todo:
        entry = todo.pop()
        package = packages[entry["name"]]
        for extra in entry.get("extra", []):
            todo.extend(package["optional-dependencies"][extra])
        if entry["name"] in seen:
            continue
        seen.add(entry["name"])
        todo.extend(package.get("dependencies", []))
    return seen


def _required_uv() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]["required-version"]


@pytest.fixture
def lock_environment():
    uv = shutil.which("uv")
    if not uv:
        pytest.skip("install uv (pyproject.toml's required-version) for lock integration tests")
    version = subprocess.run(  # noqa: S603 — executable from PATH, read-only version query
        [uv, "--version"], check=True, capture_output=True, text=True
    ).stdout
    if f"=={version.split()[1]}" != _required_uv():
        pytest.skip("lock integration tests require the pinned uv version")
    return uv


@pytest.mark.parametrize("lock", ["uv.lock", "scripts/sast/uv.lock"])
def test_every_locked_artifact_carries_a_hash(lock):
    for name, package in _packages(lock).items():
        source = package["source"]
        if "virtual" in source or "editable" in source:
            continue
        assert "registry" in source, name
        artifacts = package.get("wheels", []) + ([package["sdist"]] if "sdist" in package else [])
        assert artifacts, name
        for artifact in artifacts:
            assert re.fullmatch(r"sha256:[a-f0-9]{64}", artifact["hash"]), (name, artifact)


def test_the_runtime_is_headless_and_the_build_backends_stay_out_of_it():
    packages = _packages()
    root = packages["dossiermd"]
    runtime = _closure(packages, root["dependencies"] + root["optional-dependencies"]["s3"])
    assert {"rapidocr", "opencv-python-headless", "boto3"} <= runtime
    assert "opencv-python" not in packages
    assert {"hatchling", "editables"}.isdisjoint(runtime)
    build = root["dev-dependencies"]["build"]
    assert {entry["name"] for entry in build} == {"hatchling", "setuptools", "editables"}
    assert Version(packages["setuptools"]["version"]) >= Version("83.0.0")  # PYSEC-2026-3447
    dev = {entry["name"] for entry in root["optional-dependencies"]["dev"]}
    assert {"pytest", "ruff", "mypy", "pip-audit"} <= dev
    # The scanner has its own project and lock: its exact pins never hold the services back.
    assert "semgrep" not in packages
    assert "semgrep" in _packages("scripts/sast/uv.lock")


def test_hosted_lock_keeps_only_entries_the_base_does_not_pin(tmp_path):
    base = tmp_path / "core.txt"
    base.write_text("requests==2.0 \\\n    --hash=sha256:aa\n")
    lock = (
        "requests==2.0 \\\n    --hash=sha256:aa\n"
        "hostedlib==1.0 ; sys_platform == 'linux' \\\n    --hash=sha256:bb\n"
    )
    assert lock_python.drop_entries(lock, base) == (
        "hostedlib==1.0 ; sys_platform == 'linux' \\\n    --hash=sha256:bb\n"
    )


# The first release that fixes each published advisory. One lock, so one floor per package.
PATCHED_FLOORS = {
    "pillow": "13.0.0",  # 39 advisories in 12.3.0; decodes every uploaded image
    "certifi": "2026.10.18",  # drops the distrusted emSign ECC Root CA - G3
    "dnspython": "2.9.0",  # name decompression CPU (DKIM key lookups on inbound mail)
    "pyasn1": "0.6.5",  # quadratic decodes (passkey attestation certificates)
    "opentelemetry-api": "1.45.1",  # tracestate regex
    "setuptools": "84.1.0",
    "filelock": "4.2.1",
    "transformers": "5.25.0",  # `transformers serve` loads any model a client names
}


@pytest.mark.parametrize("lock", ["uv.lock", "scripts/sast/uv.lock"])
def test_locks_carry_the_patched_releases(lock):
    # Trivy blocks the release on CRITICAL: certifi < 2026.10.18 ships the compromised
    # emSign roots (GHSA-6q48-6c7w-9gw2); Pillow < 13.0.0 has the TIFF/FPX/JPEG heap
    # overflows and the Ghostscript argument injection (CVE-2026-112393 et al.).
    packages = _packages(lock)
    for name, floor in PATCHED_FLOORS.items():
        if name in packages:
            assert Version(packages[name]["version"]) >= Version(floor), (lock, name)
    assert "certifi" in packages


def test_torch_is_the_cpu_build_from_its_own_index():
    packages = _packages()
    torch = packages["torch"]
    assert torch["version"] == "2.9.1+cpu"  # Upgrade needs staging workload checks (issue).
    assert torch["source"] == {"registry": "https://download.pytorch.org/whl/cpu"}
    assert not any(name.startswith("nvidia-") for name in packages)
    ai = tomllib.loads((ROOT / "ai/pyproject.toml").read_text())["tool"]["uv"]
    assert ai["sources"]["torch"] == {"index": "pytorch-cpu"}
    # Explicit: only torch comes from the CPU index, everything else from PyPI.
    assert ai["index"] == [
        {"name": "pytorch-cpu", "url": "https://download.pytorch.org/whl/cpu", "explicit": True}
    ]


def test_every_uv_image_is_the_required_version_pinned_by_digest():
    for path in ("Dockerfile", "deploy/parser-runner/Dockerfile", "scripts/hooks/ruff.sh") + tuple(
        f"{name}/Dockerfile" for name in ("ai", "kms", "recovery_hsm")
    ):
        text = (ROOT / path).read_text()
        versions = _UV_IMAGE.findall(text)
        assert versions, path
        assert {f"=={version}" for version in versions} == {_required_uv()}, path
        # Anything left is unpinned (a comment's "uv:<version>" placeholder aside).
        assert not re.search(r"astral-sh/uv[:@][^<]", _UV_IMAGE.sub("", text)), path


@pytest.mark.parametrize("filename", ["Dockerfile", "deploy/parser-runner/Dockerfile"])
def test_images_install_the_exported_hashes_without_a_resolve(filename):
    text = (ROOT / filename).read_text().replace("\\\n", " ")
    assert "uv export --quiet --frozen" in text
    installs = re.findall(r"uv pip install[^&\n]*", text)
    assert installs
    for install in installs:
        if install.rstrip().endswith(" ."):
            continue  # the project itself, after its dependencies
        assert "--require-hashes --no-deps" in install, install
    assert "pip install --upgrade" not in text
    assert "python -m pip install" not in text


def test_the_api_image_installs_its_runtime_into_the_venv_itself():
    text = (ROOT / "Dockerfile").read_text()
    # The build backends stay in the build stage's system site-packages; every runtime
    # package is copied into the venv, which is all the final stage takes.
    assert "--only-group build" in text and "uv pip install --system" in text
    assert "--extra s3 --no-emit-project" in text
    assert "--no-build-isolation --reinstall --compile-bytecode -r /tmp/runtime.txt" in text
    assert text.index("-r /tmp/runtime.txt") < text.index("--no-build-isolation .")
    assert text.index("--no-build-isolation .") < text.index("COPY app ./app")
    assert "/usr/local/bin/python -m pip uninstall --yes pip" in text


def test_the_parser_broker_takes_exactly_its_named_packages():
    text = (ROOT / "deploy/parser-runner/Dockerfile").read_text()
    names = re.search(r'awk -v names="([^"]+)"', text)[1].split()
    assert len(names) == len(set(names))
    # An empty or partial extraction stops the build before the venv is made.
    assert f"test \"$(grep -c '^[a-z]' /tmp/broker.txt)\" = {len(names)}" in text


@pytest.mark.parametrize(
    ("filename", "package", "user"),
    [
        ("kms/Dockerfile", "dossiermd-kms", "USER kms"),
        ("recovery_hsm/Dockerfile", "dossiermd-kms", "USER "),
        ("ai/Dockerfile", "dossiermd-ai", None),
    ],
)
def test_sidecars_sync_their_member_from_the_frozen_lock(filename, package, user):
    text = (ROOT / filename).read_text()
    sync = f"uv sync --frozen --package {package} --no-dev --no-build --compile-bytecode"
    assert sync in text
    # The installer is mounted for the one step, never copied into the image.
    assert "RUN --mount=from=ghcr.io/astral-sh/uv:" in text
    assert "COPY --from=ghcr.io/astral-sh/uv" not in text
    assert "UV_PROJECT_ENVIRONMENT=/opt/venv" in text and 'PATH="/opt/venv/bin:$PATH"' in text
    for member in ("pyproject.toml", "uv.lock", "kms/pyproject.toml", "ai/pyproject.toml"):
        assert f"source={member},target=/workspace/{member}" in text, member
    if user is not None:
        removal = "/usr/local/bin/python -m pip uninstall --yes pip"
        assert text.index(sync) < text.index(removal) < text.index(user)


@pytest.mark.parametrize(
    ("filename", "after"),
    [
        ("ai/Dockerfile", "uv sync --frozen"),
        ("restore_runner/Dockerfile", "apt-get upgrade"),
    ],
)
def test_sidecar_images_drop_the_base_interpreters_pip(filename, after):
    # pip carries its own old msgpack, urllib3 and setuptools, which no lock here can update.
    text = (ROOT / filename).read_text()
    removal = "\nRUN /usr/local/bin/python -m pip uninstall --yes pip\n"
    assert text.index(after) < text.index(removal) < text.index("\nUSER ")


def test_the_scanner_takes_a_wcmatch_that_does_not_backtrack():
    # semgrep still asks for wcmatch ~=8.3; the override must survive a lock refresh.
    version = _packages("scripts/sast/uv.lock")["wcmatch"]["version"]
    assert int(version.split(".")[0]) >= 13


def test_parser_images_drop_the_base_interpreters_pip():
    # Both final stages run without the base image's bundled, unpinned pip.
    text = (ROOT / "deploy/parser-runner/Dockerfile").read_text()
    for stage in ("AS runtime", "AS broker\n"):
        body = text[text.index(stage) :].split("\nFROM ", 1)[0]
        assert "/usr/local/bin/python -m pip uninstall --yes pip" in body, stage


def test_the_pre_commit_container_uses_the_images_python_base():
    base = next(
        line.split()[1]
        for line in (ROOT / "Dockerfile").read_text().splitlines()
        if line.startswith("FROM python:")
    )
    assert f"FROM {base}" in (ROOT / "scripts/hooks/ruff.sh").read_text()


@pytest.mark.network
@pytest.mark.parametrize("change", ["remove-runtime", "change-build-backend", "change-sidecar"])
def test_check_detects_dependency_changes_without_modifying_locks(
    tmp_path, change, lock_environment
):
    # Real resolver on copied inputs: deleting a direct runtime dependency must fail
    # the check, even though the old lock would still satisfy all remaining ranges.
    _copy_inputs(tmp_path)
    path, old, new = {
        "remove-runtime": ("pyproject.toml", '    "mnemonic>=0.21",\n', ""),
        "change-build-backend": ("pyproject.toml", '"hatchling==1.33.0"', '"hatchling==1.26.3"'),
        "change-sidecar": ("kms/pyproject.toml", '"cryptography==51.0.1"', '"cryptography>=42"'),
    }[change]
    original = (tmp_path / path).read_text()
    assert old in original
    (tmp_path / path).write_text(original.replace(old, new, 1))
    locks = {name: (tmp_path / name).read_bytes() for name in _INPUTS if name.endswith(".lock")}
    result = subprocess.run(  # noqa: S603 — trusted script, temporary repository inputs
        [sys.executable, str(tmp_path / "scripts/lock_python.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Stale Python locks: uv.lock" in result.stdout
    assert "A Dependabot bump needs --upgrade" in result.stdout
    assert "--upgrade-package NAME" in result.stdout
    assert all((tmp_path / name).read_bytes() == data for name, data in locks.items())


def test_workflows_install_only_their_locked_dependencies():
    for filename, sync in (
        ("backend.yml", "uv sync --locked --extra dev --extra s3 --group build"),
        ("security.yml", "uv sync --locked --only-group audit"),
        ("catalog-releases.yml", "uv sync --locked --only-group catalog"),
        ("sast.yml", "uv sync --locked --project scripts/sast"),
    ):
        text = (ROOT / ".github/workflows" / filename).read_text()
        assert sync in text, filename
        assert "pip install" not in text.replace("uv pip install", ""), filename
        assert "uv pip install -e" not in text and "--frozen" not in text.replace(
            "uv export --quiet --frozen", ""
        ), filename


def test_catalog_release_check_imports_with_only_its_group():
    # Regression: the monthly job crashed with "No module named 'fastapi'" because
    # app.services.email joined the script's import graph without its lock knowing.
    # Block every installed distribution the catalog group does not reach, then import.
    # The project's own distribution (CI installs it non-editable, so `app` maps to it).
    packages = _packages()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["name"]
    allowed = _closure(packages, packages[project]["dev-dependencies"]["catalog"]) | {project}
    probe = """
import importlib.abc, importlib.metadata, re, sys
allowed = set(sys.argv[1].split(","))
norm = lambda name: re.sub(r"[-_.]+", "-", name).lower()
blocked = {
    module
    for module, dists in importlib.metadata.packages_distributions().items()
    if not any(norm(d) in allowed for d in dists)
}
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] in blocked:
            raise ModuleNotFoundError(f"No module named {name!r} (not in the catalog group)")
        return None
sys.meta_path.insert(0, Block())
import scripts.check_catalog_releases
"""
    result = subprocess.run(  # noqa: S603 — this interpreter, fixed probe
        [sys.executable, "-c", probe, ",".join(sorted(allowed))],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["--check", "--upgrade"], "--check cannot be combined with upgrade options"),
        (
            ["--check", "--upgrade-package", "httpx"],
            "--check cannot be combined with upgrade options",
        ),
        (
            ["--upgrade", "--upgrade-package", "httpx"],
            "--upgrade and --upgrade-package cannot be combined",
        ),
        (["--check-age", "--upgrade"], "--check-age cannot be combined with other options"),
    ],
)
def test_generator_rejects_conflicting_upgrade_modes(monkeypatch, capsys, arguments, message):
    monkeypatch.setattr(sys, "argv", ["lock_python.py", *arguments])
    with pytest.raises(SystemExit) as error:
        lock_python.main()
    assert error.value.code == 2
    assert message in capsys.readouterr().err


def test_pillow_audit_exception_still_holds():
    # security.yml ignores CVE-2026-137940 (ImageMath) because 13.0.0 has no fixed successor and
    # nothing here uses ImageMath. A Pillow bump must drop that ignore and this test.
    assert _packages()["pillow"]["version"] == "13.0.0"
    for folder in (
        "app",
        "ai",
        "kms",
        "parser_runner",
        "recovery_hsm",
        "restore_runner",
        "scripts",
    ):
        for path in (ROOT / folder).rglob("*.py"):
            assert "ImageMath" not in path.read_text(encoding="utf-8"), path


def test_security_audits_are_strict_and_include_public_torch_version(tmp_path):
    workflow = yaml.safe_load((ROOT / ".github/workflows/security.yml").read_text())
    steps = workflow["jobs"]["python-deps"]["steps"]
    audits = [step["run"] for step in steps if step.get("name", "").startswith("pip-audit")]
    assert len(audits) == 8
    exported = next(step["run"] for step in steps if step.get("name", "").startswith("Export"))
    # Each set an image or a CI tool installs is exported from its lock, then audited.
    for audit, export in zip(
        audits[:7],
        (
            '--extra s3 -o "$locks/runtime.txt"',
            '--package dossiermd-ai -o "$locks/ai.txt"',
            '--package dossiermd-kms -o "$locks/kms.txt"',
            "for group in build audit catalog",
            '--project scripts/sast -o "$locks/sast.txt"',
            "for group in build audit catalog",
            "for group in build audit catalog",
        ),
        strict=True,
    ):
        assert export in exported
        assert re.search(r'-r "\$RUNNER_TEMP/(locks/)?[a-z]+(-audit)?\.txt"', audit), audit
    assert '-r "$DM_EXTENSION_DIR/backend/requirements-extension.txt"' in audits[7]
    assert re.findall(r"--ignore-vuln (\S+)", audits[0]) == ["CVE-2026-137940"]
    assert set(re.findall(r"--ignore-vuln (\S+)", audits[1])) == {
        "PYSEC-2026-139",
        "PYSEC-2025-194",
        "PYSEC-2025-195",
        "PYSEC-2026-2286",
        "PYSEC-2026-1856",  # the same advisory as PYSEC-2026-2286
    }
    # Each ignore names its reason in a comment; the scanner-only MCP ones wait for
    # semgrep, which pins mcp==1.29.0 exactly.
    assert set(re.findall(r"--ignore-vuln (\S+)", audits[4])) == {
        "PYSEC-2026-3481",
        "PYSEC-2026-3482",
        "PYSEC-2026-3483",
        *(f"PYSEC-2026-{n}" for n in range(4140, 4153)),
        "PYSEC-2026-4183",
        "CVE-2026-59951",
        "CVE-2026-116684",
        "CVE-2026-116685",
        "CVE-2026-116686",
        "CVE-2026-115563",
    }
    for script in (audits[0], audits[1], audits[4]):
        for vuln in re.findall(r"--ignore-vuln (\S+)", script):
            assert f"# {vuln}: " in script, vuln
    assert all("--ignore-vuln" not in audits[index] for index in (2, 3, 5, 6, 7))
    for script in audits:
        assert "--strict" in script
        assert "--require-hashes" in script
        assert "--no-deps" not in script
    # Run the workflow's actual normalization command without invoking the auditor.
    (tmp_path / "locks").mkdir()
    cpu = "torch==2.9.1+cpu \\\n    --hash=sha256:" + "a" * 64 + "\nrequests==2.34.2\n"
    (tmp_path / "locks/ai.txt").write_text(cpu)
    result = subprocess.run(  # noqa: S603 — repository workflow, trusted normalization command
        [shutil.which("bash"), "-c", audits[1].split("\npip-audit")[0]],
        cwd=ROOT,
        env={"RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "ai-audit.txt").read_text() == cpu.replace("2.9.1+cpu", "2.9.1")


@pytest.mark.parametrize("mode", [[], ["--check"], ["--upgrade"], ["--upgrade-package", "httpx"]])
def test_generator_runs_uv_lock_per_project_and_keeps_the_cutoff(tmp_path, monkeypatch, mode):
    _copy_inputs(tmp_path)
    monkeypatch.setattr(lock_python, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["lock_python.py", *mode])
    monkeypatch.setattr(shutil, "which", lambda _: "/trusted/uv")
    before = {project: lock_python.cooldown(project) for project in lock_python.PROJECTS}
    commands = []

    def resolve(command, **_kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", resolve)
    assert lock_python.main() == 0
    assert commands == [
        ["/trusted/uv", "lock", "--project", str(tmp_path / project), *mode]
        for project in lock_python.PROJECTS
    ]
    for project in lock_python.PROJECTS:
        cutoff, packages = lock_python.cooldown(project)
        if mode != ["--upgrade"]:
            assert (cutoff, packages) == before[project]
            continue
        old = datetime.fromisoformat(before[project][0])
        assert datetime.fromisoformat(cutoff) >= old
        assert (datetime.now(UTC) - datetime.fromisoformat(cutoff)).days >= 7
        assert all(
            datetime.fromisoformat(stamp) > datetime.fromisoformat(cutoff)
            for stamp in packages.values()
        )


def test_check_age_reports_each_overdue_cutoff(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(lock_python, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["lock_python.py", "--check-age"])

    def write(project, age):
        (tmp_path / project).mkdir(parents=True, exist_ok=True)
        cutoff = lock_python.stamp(datetime.now(UTC) - age)
        (tmp_path / project / "pyproject.toml").write_text(
            f'[tool.uv]\nexclude-newer = "{cutoff}"\n'
        )

    limit = lock_python.MAX_CUTOFF_AGE
    write(".", limit - timedelta(hours=1))
    write("scripts/sast", limit - timedelta(hours=1))
    assert lock_python.main() == 0
    write("scripts/sast", limit + timedelta(hours=1))
    assert lock_python.main() == 1
    output = capsys.readouterr().out
    assert "scripts/sast/pyproject.toml: exclude-newer is 45 days old\n" in output
    assert "run python scripts/lock_python.py --upgrade" in output


def test_the_lock_age_check_runs_weekly():
    workflow = yaml.safe_load((ROOT / ".github/workflows/security.yml").read_text())
    assert workflow[True]["schedule"]  # YAML reads the bare key `on` as true
    steps = workflow["jobs"]["python-lock-age"]["steps"]
    assert steps[-1]["run"] == "python3 scripts/lock_python.py --check-age"


def test_check_reports_each_stale_lock(tmp_path, monkeypatch, capsys):
    _copy_inputs(tmp_path)
    monkeypatch.setattr(lock_python, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["lock_python.py", "--check"])
    monkeypatch.setattr(shutil, "which", lambda _: "/trusted/uv")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda command, **_: SimpleNamespace(returncode=int("sast" in command[3])),
    )
    assert lock_python.main() == 1
    output = capsys.readouterr().out
    assert "Stale Python locks: scripts/sast/uv.lock\n" in output
    assert "[tool.uv.exclude-newer-package]" in output


@pytest.mark.parametrize(
    ("timestamp", "package_timestamp", "kept"),
    [
        ('"2098-01-01"', '"2099-01-01"', True),
        ('"2098-01-01T00:00:00Z"', '"2099-01-01"', True),
        ('"2020-01-01T00:00:00Z"', '"2020-02-01"', False),
    ],
)
def test_upgrade_round_trips_dotted_package_names_and_dates(
    tmp_path, monkeypatch, timestamp, package_timestamp, kept
):
    (tmp_path / "scripts/sast").mkdir(parents=True)
    for project in lock_python.PROJECTS:
        (tmp_path / project / "pyproject.toml").write_text(
            '[project]\nname = "x"\n\n[tool.uv]\nrequired-version = "==0.12.12"\n'
            f"exclude-newer = {timestamp}\n\n# Reviewed exceptions.\n"
            f'[tool.uv.exclude-newer-package]\n"pdfminer.six" = {package_timestamp}\n'
            "\n[tool.uv.workspace]\nmembers = []\n"
        )
    monkeypatch.setattr(lock_python, "ROOT", tmp_path)
    now = datetime(2026, 12, 17, tzinfo=UTC)
    for project in lock_python.PROJECTS:
        lock_python.advance_cooldown(project, now)
        config = tomllib.loads((tmp_path / project / "pyproject.toml").read_text())
        settings = config["tool"]["uv"]
        if kept:
            assert settings["exclude-newer"] == "2098-01-01T00:00:00Z"
            assert settings["exclude-newer-package"] == {"pdfminer.six": "2099-01-01T00:00:00Z"}
        else:
            assert settings["exclude-newer"] == "2026-12-10T00:00:00Z"
            assert "exclude-newer-package" not in settings
        # The rest of the file is untouched.
        assert settings["required-version"] == "==0.12.12"
        assert config["tool"]["uv"]["workspace"] == {"members": []}


def test_the_recorded_cutoff_is_a_fixed_date_in_both_projects():
    for project in lock_python.PROJECTS:
        settings = tomllib.loads((ROOT / project / "pyproject.toml").read_text())["tool"]["uv"]
        assert settings["required-version"] == _required_uv()
        # A dated cutoff, never a relative span: a relative one would move the lock every day.
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", settings["exclude-newer"])
        cutoff = datetime.fromisoformat(settings["exclude-newer"])
        for name, stamp in settings.get("exclude-newer-package", {}).items():
            assert datetime.fromisoformat(stamp) > cutoff, name
    assert lock_python.cooldown(".")[0] == lock_python.cooldown("scripts/sast")[0]


@pytest.mark.network
def test_late_artifact_upload_does_not_change_hashes(tmp_path, lock_environment):
    files = [
        {
            "filename": "lock_cutoff_fixture-1.0.0-py3-none-any.whl",
            "url": "/lock_cutoff_fixture-1.0.0-py3-none-any.whl",
            "hashes": {"sha256": "a" * 64},
            "upload-time": "2026-01-01T00:00:00Z",
            "core-metadata": True,
        }
    ]

    class Index(BaseHTTPRequestHandler):
        def do_GET(self):
            metadata = self.path.endswith(".metadata")
            self.send_response(200)
            self.send_header(
                "Content-Type",
                "text/plain" if metadata else "application/vnd.pypi.simple.v1+json",
            )
            self.end_headers()
            self.wfile.write(
                b"Metadata-Version: 2.1\nName: lock-cutoff-fixture\nVersion: 1.0.0\n\n"
                if metadata
                else json.dumps(
                    {"meta": {"api-version": "1.1"}, "name": "lock-cutoff-fixture", "files": files}
                ).encode()
            )

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Index)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "fixture"\nversion = "0"\nrequires-python = ">=3.14"\n'
        'dependencies = ["lock-cutoff-fixture==1.0.0"]\n\n[tool.uv]\npackage = false\n'
        'exclude-newer = "2026-01-02T00:00:00Z"\nno-build = true\n'
        f'[[tool.uv.index]]\nurl = "http://127.0.0.1:{server.server_port}/simple"\n'
        "default = true\n"
    )
    command = [lock_environment, "lock", "--no-cache", "--project", str(tmp_path)]
    try:
        subprocess.run(command, check=True, capture_output=True)  # noqa: S603 — pinned uv, local fixture index
        before = (tmp_path / "uv.lock").read_text()
        files.append(
            {
                **files[0],
                "filename": "lock_cutoff_fixture-1.0.0-1-py3-none-any.whl",
                "url": "/lock_cutoff_fixture-1.0.0-1-py3-none-any.whl",
                "hashes": {"sha256": "b" * 64},
                "upload-time": "2026-01-03T00:00:00Z",
            }
        )
        # Disabled source builds used to bypass the cutoff when uv collected hashes.
        files.append(
            {
                **files[0],
                "filename": "lock_cutoff_fixture-1.0.0.tar.gz",
                "url": "/lock_cutoff_fixture-1.0.0.tar.gz",
                "hashes": {"sha256": "c" * 64},
                "upload-time": "2026-01-03T00:00:00Z",
            }
        )
        (tmp_path / "uv.lock").unlink()
        subprocess.run(command, check=True, capture_output=True)  # noqa: S603 — pinned uv, local fixture index
        after = (tmp_path / "uv.lock").read_text()
        assert before == after
        assert "a" * 64 in after
        assert "b" * 64 not in after
        assert "c" * 64 not in after
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_seed_lock_strips_inline_and_continued_hashes_and_keeps_pins(tmp_path):
    target = tmp_path / "lock.txt"
    output = tmp_path / "seed.txt"
    target.write_text(
        "--extra-index-url https://example.test/simple\n\n"
        "one==1.2 ; sys_platform == 'linux' \\\n"
        "    --hash=sha256:aaa \\\n"
        "    --hash=sha256:bbb\n"
        "two==2.0 --hash sha256:ccc\n"
        "three==3.0 --hash=sha256:ddd \\\n"
        "    --hash=sha256:eee\n"
    )
    lock_python.seed_lock(target, output)
    assert output.read_text() == (
        "--extra-index-url https://example.test/simple\n\n"
        "one==1.2 ; sys_platform == 'linux'\n"
        "two==2.0\nthree==3.0\n"
    )
    assert "sha256" in target.read_text()


@pytest.mark.parametrize(("uv", "skips"), [("uv 0.12.12", False), ("uv 0.12.13", True)])
def test_lock_integration_skips_another_uv(monkeypatch, uv, skips):
    monkeypatch.setattr(shutil, "which", lambda _: "/trusted/uv")
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs: SimpleNamespace(stdout=uv))
    if skips:
        with pytest.raises(pytest.skip.Exception, match="pinned uv version"):
            lock_environment.__wrapped__()
    else:
        assert lock_environment.__wrapped__() == "/trusted/uv"


def test_backend_gate_cannot_skip_a_lock_only_change():
    for path in _INPUTS:
        answers = ci_changes.decide([path], {})
        assert answers["backend"] == "true", f"backend gate skips {path}"
        assert answers["backend_locks"] == "true", f"lock check skips {path}"


def test_backend_installs_the_locked_environment_before_checking_the_locks():
    text = (ROOT / ".github/workflows/backend.yml").read_text()
    assert "uv sync --locked --only-group build" in text
    assert "pip install -e" not in text
    assert "python scripts/lock_python.py --check" in text


def test_backend_runs_network_lock_tests_only_in_the_lock_check_step():
    workflow = yaml.safe_load((ROOT / ".github/workflows/backend.yml").read_text())
    steps = workflow["jobs"]["checks"]["steps"]
    lock_step = next(step for step in steps if step.get("name") == "Check Python hash locks")
    tests_step = next(
        step
        for step in workflow["jobs"]["shard"]["steps"]
        if step.get("name", "").startswith("Tests + coverage")
    )
    assert "pytest -q -m network tests/test_python_locks.py" in lock_step["run"]
    assert "-m 'not network and not timing'" in tests_step["run"]
    timing_step = next(s for s in steps if s.get("name", "").startswith("Timing-sensitive tests"))
    assert "-m 'timing and not network'" in timing_step["run"]


_IMAGES = (
    "Dockerfile",
    "ai/Dockerfile",
    "kms/Dockerfile",
    "recovery_hsm/Dockerfile",
    "restore_runner/Dockerfile",
    "deploy/parser-runner/Dockerfile",
)


def _final_stages(text: str) -> list[str]:
    """The stages an image is shipped from: not a build stage that another one copies from,
    and not one built FROM another stage of the file (it inherits that stage's files)."""
    stages = [s for s in re.split(r"(?m)^(?=FROM )", text) if s.startswith("FROM ")]
    names = [m[1] if (m := re.search(r" AS (\S+)", s.splitlines()[0])) else None for s in stages]
    copied_from = set(re.findall(r"--from=(\S+)", text))
    return [
        s
        for s, n in zip(stages, names, strict=True)
        if (n is None or n not in copied_from) and s.split()[1] not in names
    ]


@pytest.mark.parametrize("filename", _IMAGES)
def test_every_shipped_image_carries_the_licence_and_its_label(filename):
    """Regression: the API build stopped at `pip install .` because pyproject.toml names
    LICENSE and NOTICE as license-files and neither was copied in, and no image shipped them."""
    for stage in _final_stages((ROOT / filename).read_text()):
        assert "COPY LICENSE NOTICE /usr/share/doc/dossiermd/" in stage, stage.splitlines()[0]
        assert 'org.opencontainers.image.licenses="LicenseRef-PolyForm-Shield-1.0.0"' in stage


def test_the_api_build_has_the_licence_files_before_installing_the_project():
    text = (ROOT / "Dockerfile").read_text()
    assert text.index("COPY pyproject.toml uv.lock ./") < text.index("COPY LICENSE NOTICE ./")
    assert text.index("COPY LICENSE NOTICE ./") < text.index("--no-build-isolation .")
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert 'license-files = ["LICENSE", "NOTICE"]' in pyproject


def test_extension_lock_keeps_what_only_the_dev_tools_pin(tmp_path, monkeypatch):
    # Regression: trimmed against the dev export, the lock dropped packages that only dev tools
    # pull in (jinja2, attrs, …), and the image, which installs the runtime and this lock with
    # --no-deps, then lacked them.
    _copy_inputs(tmp_path)
    (tmp_path / "ext/backend").mkdir(parents=True)
    (tmp_path / "ext/backend/requirements-extension.in").write_text("hostedlib\n")
    monkeypatch.setattr(lock_python, "ROOT", tmp_path)
    monkeypatch.setattr(lock_python, "EXTENSION_INPUT", "ext/backend/requirements-extension.in")
    monkeypatch.setattr(lock_python, "EXTENSION_LOCK", "ext/backend/requirements-extension.txt")
    monkeypatch.setattr(sys, "argv", ["lock_python.py"])
    monkeypatch.setattr(shutil, "which", lambda _: "/trusted/uv")
    runtime = "fastapi==1.0 \\\n    --hash=sha256:aa\n"
    dev = runtime + "jinja2==3.0 \\\n    --hash=sha256:bb\n"

    def resolve(command, **_kwargs):
        if command[1] == "export":
            path = Path(command[command.index("-o") + 1])
            path.write_text(dev if "dev" in command else runtime)
        elif command[1:3] == ["pip", "compile"]:
            assert Path(command[command.index("--constraint") + 1]).read_text() == dev
            Path(command[command.index("--output-file") + 1]).write_text(
                dev + "hostedlib==2.0 \\\n    --hash=sha256:cc\n"
            )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", resolve)
    assert lock_python.main() == 0
    assert (tmp_path / "ext/backend/requirements-extension.txt").read_text() == (
        "jinja2==3.0 \\\n    --hash=sha256:bb\nhostedlib==2.0 \\\n    --hash=sha256:cc\n"
    )
