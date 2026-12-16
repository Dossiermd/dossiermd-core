"""Regenerate or check Python 3.14 hash locks, preserving pins unless upgrading."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def seed_lock(target: Path, output: Path) -> None:
    # uv reuses hashes from its output file before consulting the index. Keep
    # version preferences, but always rebuild hashes under the artifact cutoff.
    lines = target.read_text().replace("\\\n", "").splitlines()
    output.write_text(
        "\n".join(re.sub(r"[ \t]+--hash(?:=|[ \t]+)\S+", "", line).rstrip() for line in lines)
        + "\n"
    )


# An extension's own lock, in the tree DM_EXTENSION_DIR names: only what it adds to the core.
_EXTENSION_DIR = os.environ.get("DM_EXTENSION_DIR", "").strip("/")
EXTENSION_INPUT = f"{_EXTENSION_DIR}/backend/requirements-extension.in" if _EXTENSION_DIR else None
EXTENSION_LOCK = f"{_EXTENSION_DIR}/backend/requirements-extension.txt" if _EXTENSION_DIR else None


def lock_name(entry: str) -> str:
    return re.split(r"[=; ]", entry, maxsplit=1)[0].lower()


def drop_entries(lock: str, base: Path) -> str:
    """Keep only the entries of ``lock`` that ``base`` does not already pin."""
    entries = re.split(r"\n(?=\S)", lock.strip())
    pinned = {lock_name(entry) for entry in re.split(r"\n(?=\S)", base.read_text().strip())}
    return "".join(entry + "\n" for entry in entries if lock_name(entry) not in pinned)


def cutoff_datetime(value: str | date | datetime) -> datetime:
    parsed = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(parsed, datetime):
        parsed = datetime.combine(parsed, datetime.min.time())
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def uv_version() -> str:
    lines = (ROOT / "requirements-lock-tools.in").read_text().splitlines()
    pin = "\n".join(
        line.partition("#")[0].strip() for line in lines if line.partition("#")[0].strip()
    )
    match = re.fullmatch(r"uv==(\d+\.\d+\.\d+)", pin)
    if not match:
        raise ValueError("requirements-lock-tools.in must contain one exact uv version.")
    return match[1]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Fail on stale locks without modifying them."
    )
    parser.add_argument(
        "--upgrade",
        action="store_true",
        help="Resolve newer allowed versions and advance the seven-day cutoff.",
    )
    parser.add_argument(
        "--upgrade-package",
        action="append",
        default=[],
        metavar="NAME",
        help="Upgrade only this package within the recorded cutoffs; repeat for multiple packages.",
    )
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 14):
        parser.error("Run the lock generator with Python 3.14 on Linux.")
    if args.check and (args.upgrade or args.upgrade_package):
        parser.error("--check cannot be combined with upgrade options")
    if args.upgrade and args.upgrade_package:
        parser.error("--upgrade and --upgrade-package cannot be combined")
    uv = shutil.which("uv")
    if not uv:
        parser.error("Install requirements-lock-tools.txt first.")
    try:
        expected_version = uv_version()
    except ValueError as error:
        parser.error(str(error))
    version = subprocess.run(  # noqa: S603 — executable from PATH, checked against the exact pin
        [uv, "--version"], check=True, capture_output=True, text=True
    ).stdout
    if version.split()[:2] != ["uv", expected_version]:
        parser.error(f"Expected uv {expected_version}; install requirements-lock-tools.txt.")
    cutoff_file = ROOT / "python-lock.toml"
    cutoff_config = tomllib.loads(cutoff_file.read_text())
    cutoff = cutoff_datetime(cutoff_config["exclude-newer"]).isoformat().replace("+00:00", "Z")
    package_cutoffs = {
        name: cutoff_datetime(timestamp).isoformat().replace("+00:00", "Z")
        for name, timestamp in cutoff_config.get("exclude-newer-package", {}).items()
    }
    if args.upgrade:
        # Keep the seven-day review window even when dependencies are refreshed.
        eligible = datetime.now(UTC).replace(microsecond=0) - timedelta(days=7)
        cutoff = max(cutoff_datetime(cutoff), eligible).isoformat().replace("+00:00", "Z")
        package_cutoffs = {
            name: timestamp
            for name, timestamp in package_cutoffs.items()
            if cutoff_datetime(timestamp) > cutoff_datetime(cutoff)
        }
    common = [
        uv,
        "pip",
        "compile",
        "--python-version",
        "3.14",
        "--universal",
        "--generate-hashes",
        "--no-header",
        "--no-annotate",
        "--no-strip-markers",
        "--exclude-newer",
        cutoff,
    ]
    if args.upgrade:
        common.append("--upgrade")
    for name in args.upgrade_package:
        common.extend(["--upgrade-package", name])
    for name, timestamp in sorted(package_cutoffs.items()):
        common.extend(["--exclude-newer-package", f"{name}={timestamp}"])
    jobs = [
        ("requirements-lock-tools.txt", ["requirements-lock-tools.in"], []),
        ("requirements-build.txt", ["requirements-build.in"], []),
        ("requirements-sast.txt", ["requirements-sast.in"], []),
        (
            "requirements.txt",
            ["pyproject.toml"],
            ["--extra", "s3", "--no-emit-package", "opencv-python"],
        ),
        (
            "requirements-dev.txt",
            ["pyproject.toml"],
            [
                "--extra",
                "s3",
                "--extra",
                "dev",
                "--no-emit-package",
                "opencv-python",
            ],
        ),
        ("kms/requirements.lock.txt", ["kms/requirements.txt"], []),
        (
            "ai/requirements.lock.txt",
            ["ai/requirements.txt"],
            ["--torch-backend", "cpu"],
        ),
        ("requirements-audit.txt", ["requirements-audit.in"], []),
        ("requirements-catalog.txt", ["requirements-catalog.in"], []),
    ]
    # The extension's lock (ADR-0063) holds only what it adds to the core: the core locks
    # never pin an extension-only dependency.
    if EXTENSION_INPUT is not None and EXTENSION_LOCK is not None:
        jobs.append((EXTENSION_LOCK, [EXTENSION_INPUT], []))
    stale = []
    # Checks leave the repository untouched, including temporary resolver inputs.
    with tempfile.TemporaryDirectory(prefix="dossiermd-python-lock-") as directory:
        temp = Path(directory)
        build_input = temp / "project-build.in"
        build_requires = tomllib.loads((ROOT / "pyproject.toml").read_text())["build-system"][
            "requires"
        ]
        build_input.write_text("\n".join(build_requires) + "\n")
        for filename, sources, options in jobs:
            target = ROOT / filename
            output = temp / filename
            output.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                seed_lock(target, output)
            constraints = []
            if filename == "requirements-build.txt":
                sources = [*sources, str(build_input)]
            if filename == "requirements-dev.txt":
                sources = [*sources, str(temp / "requirements-build.txt")]
                constraints = ["--constraint", str(temp / "requirements.txt")]
            if filename in {"requirements-audit.txt", "requirements-catalog.txt", EXTENSION_LOCK}:
                constraints = ["--constraint", str(temp / "requirements-dev.txt")]
            subprocess.run(  # noqa: S603 — pinned uv, fixed options and repository inputs
                [*common, *sources, *options, *constraints, "--output-file", str(output)],
                cwd=ROOT,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            if filename == EXTENSION_LOCK:
                output.write_text(drop_entries(output.read_text(), temp / "requirements.txt"))
            if filename == "ai/requirements.lock.txt":
                # uv does not export its dynamic torch index. Both plain pip
                # and Dependabot need it; an extra index preserves the PyPI default.
                output.write_text(
                    "--extra-index-url https://download.pytorch.org/whl/cpu\n\n"
                    + output.read_text()
                )
            if args.check:
                if not target.exists() or target.read_bytes() != output.read_bytes():
                    stale.append(filename)
        if not args.check:
            # Publish only after every dependency set resolves successfully.
            for filename, _, _ in jobs:
                shutil.copyfile(temp / filename, ROOT / filename)
            if args.upgrade:
                cutoff_file.write_text(
                    "# Fixed artifact cutoff; only lock_python.py --upgrade advances it "
                    "(with a 7-day delay).\n"
                    f'exclude-newer = "{cutoff}"\n'
                    + (
                        "\n# Temporary reviewed release-floor exceptions; removed when "
                        "the global cutoff catches up.\n"
                        "[exclude-newer-package]\n"
                        + "".join(
                            f"{json.dumps(name)} = {json.dumps(timestamp)}\n"
                            for name, timestamp in sorted(package_cutoffs.items())
                        )
                        if package_cutoffs
                        else ""
                    )
                )
    if stale:
        print("Stale Python locks: " + ", ".join(stale))
        print("Run python scripts/lock_python.py and include the updated locks.")
        print(
            "A Dependabot bump needs --upgrade (refresh all pins and the seven-day cutoff) "
            "or --upgrade-package NAME (keep other pins and the cutoff; a release after the "
            "recorded cutoff needs a dated [exclude-newer-package] exception (or --upgrade))."
        )
        return 1
    print("Python hash locks are in sync." if args.check else "Python hash locks updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
