"""Regenerate or check the uv locks, preserving pins and the release cooldown unless upgrading.

The workspace (pyproject.toml, kms/, ai/) has one lock, uv.lock; the SAST scanner has its own
(scripts/sast/uv.lock). Each project records the same dated cutoff in [tool.uv]: artifacts
published after it are invisible to the resolver. Only --upgrade advances it, to seven days
before the run, and drops the per-package exceptions it has caught up with. --check-age only
reads the cutoffs: security.yml runs it weekly to report when the next --upgrade is due.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECTS = (".", "scripts/sast")
# --upgrade leaves the cutoff seven days old, so a refresh falls due about every five weeks.
MAX_CUTOFF_AGE = timedelta(days=45)

# An extension's own lock, in the tree DM_EXTENSION_DIR names: only what it adds to the core.
_EXTENSION_DIR = os.environ.get("DM_EXTENSION_DIR", "").strip("/")
EXTENSION_INPUT = f"{_EXTENSION_DIR}/backend/requirements-extension.in" if _EXTENSION_DIR else None
EXTENSION_LOCK = f"{_EXTENSION_DIR}/backend/requirements-extension.txt" if _EXTENSION_DIR else None

# From the cutoff line to the end of the exceptions table (or of the cutoff line alone).
_COOLDOWN = re.compile(
    r'(?ms)^exclude-newer = "[^"\n]*"\n'
    r"(?:.*?^\[tool\.uv\.exclude-newer-package\]\n(?:[^\n\[]+\n)*)?"
)


def seed_lock(target: Path, output: Path) -> None:
    # uv reuses hashes from its output file before consulting the index. Keep
    # version preferences, but always rebuild hashes under the artifact cutoff.
    lines = target.read_text().replace("\\\n", "").splitlines()
    output.write_text(
        "\n".join(re.sub(r"[ \t]+--hash(?:=|[ \t]+)\S+", "", line).rstrip() for line in lines)
        + "\n"
    )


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


def stamp(value: str | date | datetime) -> str:
    return cutoff_datetime(value).isoformat().replace("+00:00", "Z")


def cooldown(project: str) -> tuple[str, dict[str, str]]:
    """A project's recorded cutoff and its per-package exceptions."""
    settings = tomllib.loads((ROOT / project / "pyproject.toml").read_text())["tool"]["uv"]
    return stamp(settings["exclude-newer"]), {
        name: stamp(value) for name, value in settings.get("exclude-newer-package", {}).items()
    }


def advance_cooldown(project: str, now: datetime) -> None:
    """Move the cutoff to seven days before ``now`` (never back) and drop caught-up exceptions."""
    path = ROOT / project / "pyproject.toml"
    cutoff, packages = cooldown(project)
    cutoff = stamp(max(cutoff_datetime(cutoff), now.replace(microsecond=0) - timedelta(days=7)))
    packages = {
        name: timestamp
        for name, timestamp in packages.items()
        if cutoff_datetime(timestamp) > cutoff_datetime(cutoff)
    }
    block = f"exclude-newer = {json.dumps(cutoff)}\n"
    if packages:
        block += (
            "\n# Temporary reviewed release-floor exceptions; removed when the global cutoff "
            "catches up.\n[tool.uv.exclude-newer-package]\n"
            + "".join(
                f"{json.dumps(name)} = {json.dumps(packages[name])}\n" for name in sorted(packages)
            )
        )
    text = path.read_text()
    if len(_COOLDOWN.findall(text)) != 1:
        raise ValueError(f"{path}: expected one exclude-newer block in [tool.uv]")
    path.write_text(_COOLDOWN.sub(lambda _: block, text))


def overdue_cutoffs(now: datetime) -> list[str]:
    """One line for each project whose cutoff is older than ``MAX_CUTOFF_AGE``."""
    ages = {project: now - cutoff_datetime(cooldown(project)[0]) for project in PROJECTS}
    return [
        f"{project}/pyproject.toml".removeprefix("./") + f": exclude-newer is {age.days} days old"
        for project, age in ages.items()
        if age > MAX_CUTOFF_AGE
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Fail on stale locks without modifying them."
    )
    parser.add_argument(
        "--check-age",
        action="store_true",
        help=f"Only fail when a cutoff is more than {MAX_CUTOFF_AGE.days} days old.",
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
    if args.check_age and (args.check or args.upgrade or args.upgrade_package):
        parser.error("--check-age cannot be combined with other options")
    if args.check and (args.upgrade or args.upgrade_package):
        parser.error("--check cannot be combined with upgrade options")
    if args.upgrade and args.upgrade_package:
        parser.error("--upgrade and --upgrade-package cannot be combined")
    if args.check_age:
        overdue = overdue_cutoffs(datetime.now(UTC))
        for line in overdue:
            print(line)
        print(
            "Python locks are due a refresh: run python scripts/lock_python.py --upgrade."
            if overdue
            else f"Python lock cutoffs are at most {MAX_CUTOFF_AGE.days} days old."
        )
        return int(bool(overdue))
    uv = shutil.which("uv")
    if not uv:
        # uv itself refuses to run unless it is pyproject.toml's required-version.
        parser.error("Install uv (pyproject.toml's [tool.uv] required-version) first.")
    if args.upgrade:
        now = datetime.now(UTC)
        for project in PROJECTS:
            advance_cooldown(project, now)
    options = ["--check"] if args.check else ["--upgrade"] if args.upgrade else []
    for name in args.upgrade_package:
        options.extend(["--upgrade-package", name])
    stale = []
    for project in PROJECTS:
        result = subprocess.run(  # noqa: S603 — uv from PATH (version-checked by uv), fixed options
            [uv, "lock", "--project", str(ROOT / project), *options],
            cwd=ROOT,
            check=not args.check,
        )
        if result.returncode:
            stale.append(f"{project}/uv.lock".removeprefix("./"))
    # The extension's lock (ADR-0063) holds only what it adds to the core: the core lock never
    # pins an extension-only dependency. A requirements file, so it installs on top of the core.
    if EXTENSION_INPUT is not None and EXTENSION_LOCK is not None:
        cutoff, packages = cooldown(".")
        target = ROOT / EXTENSION_LOCK
        with tempfile.TemporaryDirectory(prefix="dossiermd-python-lock-") as directory:
            # Resolved within the dev set (CI installs both), but trimmed only by the runtime
            # set: the image installs the runtime and this lock, with no dev packages.
            core = Path(directory) / "core.txt"
            runtime = Path(directory) / "runtime.txt"
            output = Path(directory) / "extension.txt"
            for extras, path in (
                (["--extra", "s3", "--extra", "dev"], core),
                (["--extra", "s3"], runtime),
            ):
                subprocess.run(  # noqa: S603 — uv from PATH, fixed options and repository inputs
                    [uv, "export", "--quiet", "--frozen", *extras]
                    + ["--no-emit-project", "--no-header", "--no-annotate", "-o", str(path)],
                    cwd=ROOT,
                    check=True,
                )
            if target.exists() and not args.upgrade:
                seed_lock(target, output)
            command = [uv, "pip", "compile", str(ROOT / EXTENSION_INPUT), "--constraint", str(core)]
            command += ["--python-version", "3.14", "--universal", "--generate-hashes"]
            command += ["--no-header", "--no-annotate", "--no-strip-markers"]
            command += ["--exclude-newer", cutoff, "--output-file", str(output)]
            for name, timestamp in sorted(packages.items()):
                command += ["--exclude-newer-package", f"{name}={timestamp}"]
            for name in args.upgrade_package:
                command += ["--upgrade-package", name]
            subprocess.run(command, cwd=ROOT, check=True, stdout=subprocess.DEVNULL)  # noqa: S603
            text = drop_entries(output.read_text(), runtime)
            if args.check:
                if not target.exists() or target.read_text() != text:
                    stale.append(EXTENSION_LOCK)
            else:
                target.write_text(text)
    if stale:
        print("Stale Python locks: " + ", ".join(stale))
        print("Run python scripts/lock_python.py and include the updated locks.")
        print(
            "A Dependabot bump needs --upgrade (refresh all pins and the seven-day cutoff) "
            "or --upgrade-package NAME (keep other pins and the cutoff; a release after the "
            "recorded cutoff needs a dated [tool.uv.exclude-newer-package] exception "
            "(or --upgrade))."
        )
        return 1
    print("Python locks are in sync." if args.check else "Python locks updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
