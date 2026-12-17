"""The shipped dependency set must be complete, hash checked and headless."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest
import yaml
from packaging.version import Version

from scripts import lock_python

ROOT = Path(__file__).resolve().parents[1]


def _copy_inputs(destination: Path):
    (destination / "scripts").mkdir()
    shutil.copyfile(ROOT / "scripts/lock_python.py", destination / "scripts/lock_python.py")
    for folder in ("ai", "kms"):
        (destination / folder).mkdir()
        for filename in ("requirements.txt", "requirements.lock.txt"):
            shutil.copyfile(ROOT / folder / filename, destination / folder / filename)
    for path in ROOT.glob("requirements*"):
        shutil.copyfile(path, destination / path.name)
    for filename in ("pyproject.toml", "python-lock.toml"):
        shutil.copyfile(ROOT / filename, destination / filename)


def _pins(path: Path) -> dict[str, str]:
    text = path.read_text().replace("\\\n", " ")
    pins = {}
    for line in text.splitlines():
        if not line or line.startswith(("#", "--index-url", "--extra-index-url")):
            continue
        match = re.match(r"([a-z0-9-]+)==([^ ;]+)", line)
        assert match, f"unlocked requirement: {line}"
        assert re.search(r"--hash=sha256:[a-f0-9]{64}", line), f"missing hash: {line}"
        pins[match[1]] = match[2]
    return pins


def _lock_entries(path: Path) -> dict[str, tuple[str, frozenset[str]]]:
    entries = {}
    for line in path.read_text().replace("\\\n", " ").splitlines():
        if not line or line.startswith(("#", "--")):
            continue
        requirement = line.split("--hash", 1)[0].strip()
        name = requirement.split("==", 1)[0]
        entries[name] = (requirement, frozenset(re.findall(r"--hash=sha256:\S+", line)))
    return entries


@pytest.mark.parametrize("change", ["version", "marker", "hash"])
def test_lock_entry_comparison_detects_drift(tmp_path, change):
    lock = tmp_path / "lock.txt"
    original = "example==1.0 ; sys_platform == 'linux' --hash=sha256:" + "a" * 64 + "\n"
    lock.write_text(original)
    expected = _lock_entries(lock)
    replacements = {
        "version": ("1.0", "2.0"),
        "marker": ("linux", "win32"),
        "hash": ("a" * 64, "b" * 64),
    }
    lock.write_text(original.replace(*replacements[change]))
    assert not _lock_entries(lock).items() <= expected.items()


@pytest.fixture
def lock_environment():
    if sys.version_info[:2] != (3, 14):
        pytest.skip("lock integration tests require Python 3.14")
    uv = shutil.which("uv")
    if not uv:
        pytest.skip("install requirements-lock-tools.txt for lock integration tests")
    version = subprocess.run(  # noqa: S603 — executable from PATH, read-only version query
        [uv, "--version"], check=True, capture_output=True, text=True
    ).stdout
    if version.split()[:2] != ["uv", lock_python.uv_version()]:
        pytest.skip("lock integration tests require the pinned uv version")
    return uv


def test_runtime_and_dev_locks_share_the_headless_runtime():
    runtime = _pins(ROOT / "requirements.txt")
    dev = _pins(ROOT / "requirements-dev.txt")
    assert runtime.items() <= dev.items()
    assert {
        "rapidocr",
        "opencv-python-headless",
        "boto3",
    } <= runtime.keys()
    assert "opencv-python" not in runtime
    assert "opencv-python" not in dev
    assert {"hatchling", "setuptools", "editables"}.isdisjoint(runtime)
    build = _pins(ROOT / "requirements-build.txt")
    assert Version(build["setuptools"]) >= Version("83.0.0")  # PYSEC-2026-3447
    assert "editables" in build
    assert build.items() <= dev.items()
    assert {"pytest", "ruff", "mypy", "pip-audit"} <= dev.keys()


def test_hosted_lock_keeps_only_entries_the_base_does_not_pin(tmp_path):
    base = tmp_path / "requirements.txt"
    base.write_text("requests==2.0 \\\n    --hash=sha256:aa\n")
    lock = (
        "requests==2.0 \\\n    --hash=sha256:aa\n"
        "hostedlib==1.0 ; sys_platform == 'linux' \\\n    --hash=sha256:bb\n"
    )
    assert lock_python.drop_entries(lock, base) == (
        "hostedlib==1.0 ; sys_platform == 'linux' \\\n    --hash=sha256:bb\n"
    )


# The first release that fixes each published advisory.
PATCHED_FLOORS = {
    "requirements.txt": {
        "pillow": "13.0.0",  # 39 advisories in 12.3.0; decodes every uploaded image
        "certifi": "2026.10.18",  # drops the distrusted emSign ECC Root CA - G3
        "dnspython": "2.9.0",  # name decompression CPU (DKIM key lookups on inbound mail)
        "pyasn1": "0.6.5",  # quadratic decodes (passkey attestation certificates)
        "opentelemetry-api": "1.45.1",  # tracestate regex
    },
    "requirements-build.txt": {"setuptools": "84.1.0"},
    "requirements-audit.txt": {"certifi": "2026.10.18", "filelock": "4.2.1"},
    "ai/requirements.lock.txt": {
        "certifi": "2026.10.18",
        "filelock": "4.2.1",
        "opentelemetry-api": "1.45.1",
        "setuptools": "84.1.0",
    },
    "kms/requirements.lock.txt": {"opentelemetry-api": "1.45.1"},
}


@pytest.mark.parametrize("filename", sorted(PATCHED_FLOORS))
def test_locks_carry_the_patched_releases(filename):
    pins = _pins(ROOT / filename)
    for name, floor in PATCHED_FLOORS[filename].items():
        assert Version(pins[name]) >= Version(floor), (filename, name, pins[name])


@pytest.mark.parametrize(
    "filename", ["requirements.txt", "requirements-dev.txt", "ai/requirements.lock.txt"]
)
def test_image_locks_clear_the_critical_cve_floors(filename):
    # Trivy blocks the release on CRITICAL: certifi < 2026.10.18 ships the compromised
    # emSign roots (GHSA-6q48-6c7w-9gw2); Pillow < 13.0.0 has the TIFF/FPX/JPEG heap
    # overflows and the Ghostscript argument injection (CVE-2026-112393 et al.).
    pins = _pins(ROOT / filename)
    assert Version(pins["certifi"]) >= Version("2026.10.18")
    if "pillow" in pins:
        assert Version(pins["pillow"]) >= Version("13.0.0")


@pytest.mark.parametrize("filename", ["Dockerfile", "kms/Dockerfile", "ai/Dockerfile"])
def test_images_install_hashes_without_a_dependency_resolve(filename):
    text = (ROOT / filename).read_text()
    assert "--require-hashes --no-deps" in text
    assert "pip install --upgrade" not in text
    if filename == "ai/Dockerfile":
        assert "pip uninstall" not in text
    if filename == "kms/Dockerfile":
        removal = "python -m pip uninstall --yes pip"
        assert removal in text
        assert text.index("pip install --require-hashes --no-deps") < text.index(removal)
        assert text.index(removal) < text.index("USER kms")
    if filename == "Dockerfile":
        assert "install --no-deps --no-build-isolation ." in text
        assert text.index("--no-build-isolation .") < text.index("COPY app ./app")
        assert "--without-pip" in text
        pip_install = (
            "python -m pip --python /opt/venv install --require-hashes --no-deps "
            "--ignore-installed -r /tmp/pip.txt"
        )
        runtime_install = (
            "python -m pip --python /opt/venv install --require-hashes --no-deps "
            "--no-build-isolation --ignore-installed -r requirements.txt"
        )
        assert pip_install in text
        assert runtime_install in text
        pip_guard = "grep -q '^pip==' /tmp/pip.txt"
        pip_version = "/opt/venv/bin/python -m pip --version | grep -q ' from /opt/venv/'"
        assert pip_guard in text
        assert pip_version in text
        assert text.index(pip_guard) < text.index(pip_install) < text.index(pip_version)
        assert text.index(pip_version) < text.index(runtime_install)
        assert "pip" in _pins(ROOT / "requirements-build.txt")
        assert "/usr/local/bin/python -m pip uninstall --yes pip" in text
        assert text.index("PIP_NO_CACHE_DIR=1") < text.index("RUN pip install")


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
    assert f"FROM {base}" in (ROOT / ".githooks/pre-commit").read_text()


def test_sidecar_and_tool_locks_have_hashes_and_torch_is_cpu_only():
    for path in (
        "requirements-build.txt",
        "requirements-lock-tools.txt",
        "requirements-sast.txt",
        "ai/requirements.lock.txt",
        "kms/requirements.lock.txt",
    ):
        assert _pins(ROOT / path)
    ai = _pins(ROOT / "ai/requirements.lock.txt")
    assert ai["torch"] == "2.9.1+cpu"  # Upgrade needs staging workload checks (issue).
    assert not any(name.startswith("nvidia-") for name in ai)
    # A requirements-file index-url replaces pip's CLI indexes, dropping the CPU
    # extra index from ai/Dockerfile and making torch's +cpu pin unfindable.
    ai_text = (ROOT / "ai/requirements.lock.txt").read_text()
    assert "--index-url" not in ai_text
    # Keep the public CPU index visible to Dependabot as well as pip.
    assert "--extra-index-url https://download.pytorch.org/whl/cpu" in ai_text


@pytest.mark.network
@pytest.mark.parametrize("change", ["remove-runtime", "change-build-backend", "add-hash"])
def test_check_detects_dependency_changes_without_modifying_locks(
    tmp_path, change, lock_environment
):
    # Real resolver on copied inputs: deleting a direct runtime dependency must fail
    # the check, even though an old lock would still satisfy all remaining ranges.
    _copy_inputs(tmp_path)
    original = (ROOT / "pyproject.toml").read_text()
    if change == "remove-runtime":
        changed = original.replace('    "mnemonic>=0.21",\n', "")
    elif change == "change-build-backend":
        changed = original.replace(
            'requires = ["hatchling==1.32.4"]', 'requires = ["hatchling==1.26.3"]'
        )
    else:
        lock = tmp_path / "requirements.txt"
        lines = lock.read_text().splitlines()
        lines.insert(1, "    --hash=sha256:" + "0" * 64 + " \\")
        lock.write_text("\n".join(lines) + "\n")
        changed = original
    if change != "add-hash":
        assert changed != original
        (tmp_path / "pyproject.toml").write_text(changed)
    locks = {path: path.read_bytes() for path in tmp_path.rglob("*.txt")}
    result = subprocess.run(  # noqa: S603 — trusted script, temporary repository inputs
        [sys.executable, str(tmp_path / "scripts/lock_python.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Stale Python locks:" in result.stdout
    assert "requirements" in result.stdout
    assert "A Dependabot bump needs --upgrade" in result.stdout
    assert "--upgrade-package NAME" in result.stdout
    assert all(path.read_bytes() == contents for path, contents in locks.items())


def test_workflows_install_only_their_hash_locked_dependencies():
    for filename, lock in (
        ("backend.yml", "requirements-dev.txt"),
        ("security.yml", "requirements-audit.txt"),
        ("catalog-releases.yml", "requirements-catalog.txt"),
    ):
        text = (ROOT / ".github/workflows" / filename).read_text()
        assert f"pip install --require-hashes --no-deps -r {lock}" in text
        assert "pip install -e" not in text
        if filename in {"security.yml", "catalog-releases.yml"}:
            assert "-r requirements-dev.txt" not in text
            assert "pip install --no-deps --no-build-isolation ." not in text
    dev = _lock_entries(ROOT / "requirements-dev.txt")
    for filename in ("requirements-audit.txt", "requirements-catalog.txt"):
        entries = _lock_entries(ROOT / filename)
        assert entries.items() <= dev.items(), filename
        assert entries.keys() < dev.keys()
    assert _pins(ROOT / "requirements-catalog.txt").keys() < _pins(ROOT / "requirements.txt").keys()


def test_catalog_release_check_imports_with_only_its_lock():
    # Regression: the monthly job crashed with "No module named 'fastapi'" because
    # app.services.email joined the script's import graph without its lock knowing.
    # Block every installed distribution the catalog lock does not pin, then import.
    # The project's own distribution (CI installs it non-editable, so `app` maps to it).
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["name"]
    allowed = set(_pins(ROOT / "requirements-catalog.txt")) | {project}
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
            raise ModuleNotFoundError(f"No module named {name!r} (not in requirements-catalog.txt)")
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
    ],
)
def test_generator_rejects_conflicting_upgrade_modes(monkeypatch, capsys, arguments, message):
    monkeypatch.setattr(sys, "version_info", (3, 14, 0))
    monkeypatch.setattr(sys, "argv", ["lock_python.py", *arguments])
    with pytest.raises(SystemExit) as error:
        lock_python.main()
    assert error.value.code == 2
    assert message in capsys.readouterr().err


def test_security_audits_are_strict_and_include_public_torch_version(tmp_path):
    workflow = yaml.safe_load((ROOT / ".github/workflows/security.yml").read_text())
    audits = [
        step["run"]
        for step in workflow["jobs"]["python-deps"]["steps"]
        if step.get("name", "").startswith("pip-audit")
    ]
    assert len(audits) == 8
    assert any(
        '-r "$DM_EXTENSION_DIR/backend/requirements-extension.txt"' in script for script in audits
    )
    assert any("-r requirements-build.txt" in script for script in audits)
    assert any("-r requirements-sast.txt" in script for script in audits)
    assert any("-r requirements-audit.txt" in script for script in audits)
    assert any("-r requirements-catalog.txt" in script for script in audits)
    assert set(re.findall(r"--ignore-vuln (\S+)", audits[1])) == {
        "PYSEC-2026-139",
        "PYSEC-2025-194",
        "PYSEC-2025-195",
        "PYSEC-2026-2286",
        "PYSEC-2026-1856",  # the same advisory as PYSEC-2026-2286
    }
    # Each ignore names its reason in a comment; the scanner-only MCP and wcmatch ones wait
    # for semgrep, which pins mcp==1.29.0 exactly and wcmatch ~=8.3.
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
        "CVE-2026-132276",
    }
    for script in (audits[1], audits[4]):
        for vuln in re.findall(r"--ignore-vuln (\S+)", script):
            assert f"# {vuln}: " in script, vuln
    assert all("--ignore-vuln" not in audits[index] for index in (0, 2, 3, 5, 6))
    for script in audits:
        assert "--strict" in script
        assert "--require-hashes" in script
        assert "--no-deps" not in script
    # Run the workflow's actual normalization command without invoking the auditor.
    result = subprocess.run(  # noqa: S603 — repository workflow, trusted normalization command
        [shutil.which("bash"), "-c", audits[1].split("\npip-audit")[0]],
        cwd=ROOT,
        env={"RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    normalized = _pins(tmp_path / "ai-audit.txt")
    original = _pins(ROOT / "ai/requirements.lock.txt")
    assert normalized.pop("torch") == original.pop("torch").removesuffix("+cpu")
    assert normalized == original


def test_generator_requires_python_314_before_running_uv(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["lock_python.py", "--check"])
    monkeypatch.setattr(sys, "version_info", (3, 13, 9))
    with pytest.raises(SystemExit) as error:
        lock_python.main()
    assert error.value.code == 2
    assert "Run the lock generator with Python 3.14" in capsys.readouterr().err


@pytest.mark.parametrize("pin", ["uv>=0.12.12", "uv==0.12.12\nuv==0.12.13"])
def test_generator_rejects_inexact_or_multiple_tool_pins(tmp_path, monkeypatch, pin):
    monkeypatch.setattr(lock_python, "ROOT", tmp_path)
    (tmp_path / "requirements-lock-tools.in").write_text(pin)
    with pytest.raises(ValueError, match="one exact uv version"):
        lock_python.uv_version()


def test_generator_reads_exact_tool_pin_with_comments(tmp_path, monkeypatch):
    monkeypatch.setattr(lock_python, "ROOT", tmp_path)
    (tmp_path / "requirements-lock-tools.in").write_text(
        "# Generator pin\n\nuv==0.12.12  # reviewed\n"
    )
    assert lock_python.uv_version() == "0.12.12"


@pytest.mark.parametrize("mode", ["--check", "--upgrade", "--upgrade-package"])
def test_generator_freezes_cutoffs_and_uses_external_temp_files(tmp_path, monkeypatch, mode):
    _copy_inputs(tmp_path)
    monkeypatch.setattr(lock_python, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "version_info", (3, 14, 0))
    monkeypatch.setattr(
        sys,
        "argv",
        ["lock_python.py", mode, "httpx", "--upgrade-package", "rapidocr"]
        if mode == "--upgrade-package"
        else ["lock_python.py", mode],
    )
    monkeypatch.setattr(shutil, "which", lambda _: "/trusted/uv")
    cutoff_path = tmp_path / "python-lock.toml"
    original = cutoff_path.read_bytes()
    config = tomllib.loads(original.decode())
    commands = []

    def resolve(command, **_kwargs):
        if command[-1] == "--version":
            return SimpleNamespace(stdout="uv 0.12.12\n")
        commands.append(command)
        output = Path(command[command.index("--output-file") + 1])
        assert not output.is_relative_to(tmp_path)
        filename = (
            output.relative_to(output.parents[1])
            if output.parent.name in {"ai", "kms"}
            else Path(output.name)
        )
        assert "--hash" not in output.read_text()
        contents = (tmp_path / filename).read_text()
        if filename == Path("ai/requirements.lock.txt"):
            contents = contents.removeprefix(
                "--extra-index-url https://download.pytorch.org/whl/cpu\n\n"
            )
        output.write_text(contents)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", resolve)
    assert lock_python.main() == 0
    assert len(commands) == 9
    for command in commands:
        actual_cutoff = command[command.index("--exclude-newer") + 1]
        if mode != "--upgrade":
            assert actual_cutoff == config["exclude-newer"]
        else:
            assert datetime.fromisoformat(actual_cutoff) >= datetime.fromisoformat(
                config["exclude-newer"]
            )
            assert (datetime.now(UTC) - datetime.fromisoformat(actual_cutoff)).days >= 7
        expected_overrides = [
            f"{name}={timestamp}"
            for name, timestamp in sorted(config.get("exclude-newer-package", {}).items())
            if mode != "--upgrade"
            or datetime.fromisoformat(timestamp) > datetime.fromisoformat(actual_cutoff)
        ]
        actual_overrides = [
            command[index + 1]
            for index, argument in enumerate(command)
            if argument == "--exclude-newer-package"
        ]
        assert actual_overrides == expected_overrides
        upgraded_packages = [
            command[index + 1]
            for index, argument in enumerate(command)
            if argument == "--upgrade-package"
        ]
        assert upgraded_packages == (["httpx", "rapidocr"] if mode == "--upgrade-package" else [])
        assert ("--upgrade" in command) == (mode == "--upgrade")
    if mode != "--upgrade":
        assert cutoff_path.read_bytes() == original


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
    source = tmp_path / "requirements.in"
    source.write_text("lock-cutoff-fixture==1.0.0\n")
    command = [
        lock_environment,
        "pip",
        "compile",
        str(source),
        "--no-cache",
        "--default-index",
        f"http://127.0.0.1:{server.server_port}/simple",
        "--python-version",
        "3.14",
        "--universal",
        "--generate-hashes",
        "--only-binary",
        ":all:",
        "--exclude-newer",
        "2026-01-02T00:00:00Z",
        "--no-header",
        "--no-annotate",
    ]
    try:
        before = subprocess.run(command, check=True, capture_output=True, text=True).stdout  # noqa: S603 — pinned uv, local fixture index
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
        after = subprocess.run(command, check=True, capture_output=True, text=True).stdout  # noqa: S603 — pinned uv, local fixture index
        assert before == after
        assert "a" * 64 in after
        assert "b" * 64 not in after
        assert "c" * 64 not in after
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize("mode", [[], ["--check"], ["--upgrade-package", "httpx"]])
def test_generator_seeds_pins_without_hashes(tmp_path, monkeypatch, mode):
    _copy_inputs(tmp_path)
    monkeypatch.setattr(lock_python, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "version_info", (3, 14, 0))
    monkeypatch.setattr(sys, "argv", ["lock_python.py", *mode])
    monkeypatch.setattr(shutil, "which", lambda _: "/trusted/uv")

    def resolve(command, **_kwargs):
        if command[-1] == "--version":
            return SimpleNamespace(stdout="uv 0.12.12")
        output = Path(command[command.index("--output-file") + 1])
        assert "--hash" not in output.read_text()
        assert "==" in output.read_text()
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", resolve)
    assert lock_python.main() == (1 if mode == ["--check"] else 0)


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


@pytest.mark.parametrize(
    ("timestamp", "package_timestamp"),
    [
        ('"2098-01-01"', '"2099-01-01"'),
        ("2098-01-01", '"2099-01-01"'),
        ("2098-01-01T00:00:00Z", '"2099-01-01"'),
        ("2098-01-01", "2099-01-01"),
    ],
)
def test_upgrade_round_trips_dotted_package_names_and_dates(
    tmp_path, monkeypatch, timestamp, package_timestamp
):
    _copy_inputs(tmp_path)
    cutoff = tmp_path / "python-lock.toml"
    cutoff.write_text(
        f'exclude-newer = {timestamp}\n[exclude-newer-package]\n"pdfminer.six" = {package_timestamp}\n'
    )
    monkeypatch.setattr(lock_python, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "version_info", (3, 14, 0))
    monkeypatch.setattr(sys, "argv", ["lock_python.py", "--upgrade"])
    monkeypatch.setattr(shutil, "which", lambda _: "/trusted/uv")
    commands = []

    def resolve(command, **_kwargs):
        if command[-1] == "--version":
            return SimpleNamespace(stdout="uv 0.12.12")
        commands.append(command)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", resolve)
    assert lock_python.main() == 0
    config = tomllib.loads(cutoff.read_text())
    assert config["exclude-newer-package"] == {"pdfminer.six": "2099-01-01T00:00:00Z"}
    assert config["exclude-newer"] == "2098-01-01T00:00:00Z"
    assert all("pdfminer.six=2099-01-01T00:00:00Z" in command for command in commands)


@pytest.mark.parametrize(
    ("python", "uv", "message"),
    [((3, 13, 9), "uv 0.12.12", "Python 3.14"), ((3, 14, 0), "uv 0.12.13", "pinned uv version")],
)
def test_lock_integration_skips_unsupported_toolchains(monkeypatch, python, uv, message):
    monkeypatch.setattr(sys, "version_info", python)
    monkeypatch.setattr(shutil, "which", lambda _: "/trusted/uv")
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs: SimpleNamespace(stdout=uv))
    with pytest.raises(pytest.skip.Exception, match=message):
        lock_environment.__wrapped__()


def test_api_pip_install_rejects_empty_extraction(tmp_path):
    import os

    lines = (ROOT / "Dockerfile").read_text().replace("\\\n", " ").splitlines()
    script = next(line.removeprefix("RUN ") for line in lines if line.startswith("RUN awk "))
    script = script.replace("/tmp/pip.txt", '"$PIP_FILE"')  # noqa: S108 — redirect to pytest's private directory
    (tmp_path / "requirements-build.txt").write_text("setuptools==84.0.0\n")
    called = tmp_path / "called"
    output = tmp_path / "pip.txt"
    result = subprocess.run(  # noqa: S603 — actual Docker install step with the installer stubbed
        ["bash", "-ec", 'python() { touch "$PYTHON_CALLED"; }\n' + script],  # noqa: S607 — CI shell
        cwd=tmp_path,
        env={**os.environ, "PIP_FILE": str(output), "PYTHON_CALLED": str(called)},
        capture_output=True,
        text=True,
    )
    assert output.read_text() == ""
    assert result.returncode != 0
    assert not called.exists(), "an empty extraction must fail before invoking pip"


def test_backend_gate_cannot_skip_a_lock_only_change():
    workflow = yaml.safe_load((ROOT / ".github/workflows/backend.yml").read_text())
    script = next(
        step["run"] for step in workflow["jobs"]["scope"]["steps"] if step.get("id") == "scope"
    )
    pattern = re.search(r"grep -qE '([^']+)'", script)[1]
    for path in (
        "requirements.txt",
        "requirements-dev.txt",
        "kms/requirements.lock.txt",
        "python-lock.toml",
    ):
        assert re.search(pattern, path), f"backend gate skips {path}"


def test_backend_installs_only_the_dev_lock_before_the_project():
    text = (ROOT / ".github/workflows/backend.yml").read_text()
    assert "pip install --require-hashes --no-deps -r requirements-dev.txt" in text
    assert "pip install -e" not in text
    # Tool-only jobs use their audited minimal locks; the backend still installs the dev lock.
    assert (
        "python scripts/lock_python.py --check"
        in (ROOT / ".github/workflows/backend.yml").read_text()
    )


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
    assert text.index("COPY pyproject.toml LICENSE NOTICE ./") < text.index(
        "--no-build-isolation ."
    )
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert 'license-files = ["LICENSE", "NOTICE"]' in pyproject
