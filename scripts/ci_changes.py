"""Decide which lanes of the CI workflow a pull request needs.

The ``changes`` job of .github/workflows/ci.yml runs this once, and every lane that can skip reads
its answer. One ``name=value`` line per answer goes to stdout, for ``$GITHUB_OUTPUT``:

* ``android``, ``backend``, ``docs``, ``ios``, ``sharing``, ``viewer``, ``web``: ``true`` when a
  changed path is one that lane reads (``LANES``).
* ``app``: ``false`` only when EVERY changed path is on the ``INERT`` list. It decides the lanes
  that start the whole app (the built browser, the browser session policy, the Compose sign-in).
* ``backend_locks``: ``true`` when a dependency input changed, so the lock files are checked
  against the package index.
* ``backend_tests``: the test files to run for a client-only change
  (scripts/select_backend_tests.py), empty for the whole suite.

Every rule is deliberately generous: a wrongly skipped lane lets a broken change merge, a wrongly
run one costs minutes. So everything runs in full outside a pull request, when the change list
cannot be read or is empty, and when what decides (``DECIDERS``) changed. ci.yml skips a lane only
on the exact answer ``false``, so a missing answer runs it too.

    python3 -m scripts.ci_changes      # EVENT and BASE from the environment, as ci.yml sets them

Stdlib only: CI runs it before Python is set up. Pinned by tests/test_ci_changes.py.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

from scripts.select_backend_tests import select

# What makes the decision. A change here can wrongly skip any lane, so it runs them all. That
# includes an extension tree's settings, which name the folders that count as client code.
DECIDERS = (
    r"\.github/workflows/ci\.yml$",
    r"scripts/(ci_changes|load_extension_env|select_backend_tests)\.py$",
    r"[^/]+/extension\.env$",
)

INERT = re.compile(
    r"^(devdocs/"
    r"|android/"
    r"|ios/"
    r"|[^\n]*\.md$"
    r"|\.github/ISSUE_TEMPLATE/"
    r"|\.github/scripts/cla[^/]*$"
    r"|\.github/workflows/(cla|docs-pages|sast|security|image-scan|publish-release|catalog-releases"
    r"|cache-warm|ios[^/]*)\.yml$"
    r")"
)

# The patient apps' own Swift folders: the app, its widgets and what they share.
_IOS_APP = r"ios/(DossierMD|DossierMDWidgets|DossierMDWidgetsShared)/"

LANES: dict[str, tuple[str, ...]] = {
    # The Android sources, the DTO contract, and what the Kotlin tests read from the checkout.
    "android": (
        r"android/",
        r"scripts/",
        r"(web|viewer|shared)/src/",
        r"admin/src/(components/\w+\.tsx|lib/\w+\.ts|pages/)",
        r"shared/dossiermd-unlock\.html$",
        _IOS_APP,
        r"tests/(fixtures/|test_patient_formatting_gate\.py$)",
        r"app/data/country_formats\.v1\.json$",
        r"app/(schemas/__init__|services/(health_import|integration_registry))\.py$",
        r"openapi\.json",
        r"\.github/workflows/android",
    ),
    # Anything that can move a Python result, including every file a test reads
    # (tests/test_ci_changes.py holds the list to the tests).
    "backend": (
        r"(app|ai|kms|recovery_hsm|restore_runner|parser_runner|tests|migrations|scripts)/",
        r"sha-",
        r"integrations/mcp/",
        r"integrations/home-assistant/custom_components/dossiermd/"
        r"(const\.py|config_flow\.py|services\.yaml|manifest\.json|strings\.json|translations/en\.json)$",
        r"(uv\.lock|pyproject\.toml|alembic\.ini|conftest\.py|package\.json|package-lock\.json)$",
        r"(Dockerfile|Makefile|LICENSE|NOTICE|README\.md|AGENTS\.md|CLAUDE\.md|SECURITY\.md)$",
        r"(openapi|openapi-compat-allowlist)\.json$",
        r"docker-compose[^/]*\.yml$",
        r"compose\.(selfhost|quickstart)\.yml$",
        r"deploy/(edge/|server/|parser-runner/Dockerfile$)",
        r"(lefthook\.yml|\.gitignore|\.gitleaks\.toml|\.trivyignore\.yaml|\.dockerignore)$",
        r"\.env(\.dev)?\.example$",
        r"\.github/(workflows/|scripts/|dependabot\.yml$)",
        r"devdocs/scripts/(prose-rules|generate-pat-reference)\.mjs$",
        r"devdocs/api/pat-v1\.reviewed\.json$",
        r"devdocs/docs/(reference/(configuration|cli)\.md$|tutorials/|how-to/self-hosting/)",
        r"devdocs/src/components/(generator|playground)/",
        r"(web|admin|viewer|shared/src)/",
        r"shared/((tno-pins|package-lock)\.json|dossiermd-unlock\.html)$",
        r"android/(README\.md|gradle\.properties)$",
        r"android/([^/]+/src|gradle|walk)/",
        r"android/([^/]+/)?[^/]+\.gradle(\.kts)?$",
        r"ios/(project\.yml|known-test-failures\.txt)$",
        _IOS_APP,
        r"ios/DossierMDTests/",
    ),
    # The docs link to and cite source files across the repository. The C4 model check also fails
    # on a top-level directory the model does not place, so any directory not named in the last
    # pattern counts.
    "docs": (
        r"(devdocs|web/src|shared|admin|integrations|migrations|app|kms|ai|recovery_hsm)/",
        r"(parser_runner|restore_runner|tests|android|ios|viewer|scripts)/",
        r"(\.env\.example|Dockerfile|Makefile|openapi\.json|SECURITY\.md)$",
        r"docker-compose[^/]*\.yml$",
        r"[^/]+/package\.json$",
        r"\.github/workflows/docs-gate\.yml$",
        r"(?!\.|web/|brand/|deploy/|examples/)[^/]+/",
    ),
    # ios/ itself; the shared files project.yml compiles in; the API contract and the twin sources
    # the XCTests read from the checkout; the iOS workflows and their report.
    "ios": (
        r"ios/",
        r"openapi\.json$",
        r"tests/fixtures/",
        r"(shared/(tno-pins\.json|dossiermd-unlock\.html)|NOTICE)$",
        r"\.github/workflows/ios",
        r"scripts/ios_test_report\.py$",
        r"app/services/(idempotency|integration_registry)\.py$",
        r"web/src/lib/(formWriteSites\.json|erasure\.ts)$",
        r"web/src/components/RetentionChooser\.tsx$",
        r"android/app/src/main/java/com/dossiermd/ui/StaysChooser\.kt$",
    ),
    "sharing": (
        r"(app|migrations|shared|web)/",
        r"(uv\.lock|pyproject\.toml|package(-lock)?\.json)$",
        r"\.github/workflows/sharing-portability-browser-gate\.yml$",
    ),
    # The viewer's build inputs: its own tree, web/ (bundled by source, type-checked against its
    # node_modules), shared/, the committed dist the lane rebuilds, the root build scripts, and the
    # shared twin fixtures its tests read.
    "viewer": (
        r"(viewer|web|shared|tests/fixtures)/",
        r"app/export/viewer_assets/",
        r"package(-lock)?\.json$",
        r"\.github/workflows/viewer-gate\.yml$",
    ),
    # The suite also reads the shared twin fixtures, the phone apps' and the backend's source (the
    # create-form audit, the help copy, the twin vectors and the registries), the console's source,
    # the viewer's Tailwind config and committed dist, and the brand sources.
    "web": (
        r"(web|shared|viewer|brand|scripts|ios)/",
        r"tests/fixtures/",
        r"app/(api|services|data|export/viewer_assets)/",
        r"android/(app|wear)/src/",
        r"admin/src/",
        r"(openapi\.json|package(-lock)?\.json)$",
        r"\.github/workflows/web\.yml$",
    ),
}

# Dependency inputs: the lock files are compared with the package index only for these.
LOCKS = (
    r"(.*/)?(uv\.lock|pyproject\.toml)$",
    r"(.*/)?Dockerfile[^/]*$",
    r"(scripts/lock_python|tests/test_python_locks)\.py$",
    r"\.github/workflows/backend\.yml$",
)


def touches(patterns: tuple[str, ...], changed: list[str]) -> bool:
    matcher = re.compile("|".join(f"(?:{pattern})" for pattern in patterns))
    return any(matcher.match(path) for path in changed)


def decide(changed: list[str] | None, env: dict[str, str]) -> dict[str, str]:
    """The answers for these changed paths; None means run everything."""
    if not changed or touches(DECIDERS, changed):
        return {
            **dict.fromkeys(("app", *LANES, "backend_locks"), "true"),
            "backend_tests": "",
        }
    lanes = dict(LANES)
    locks = LOCKS
    # An extension tree (scripts/load_extension_env.py) adds its own directory and the private
    # paths it names; its lock is a dependency input.
    if extension := env.get("DM_EXTENSION_DIR"):
        lanes["android"] += (rf"{extension}/(openapi\.json$|operator/)",)
        lanes["backend"] += (rf"{extension}/",)
        lanes["sharing"] += (rf"{extension}/backend/",)
        locks += (rf"{extension}/backend/requirements-extension\.(in|txt)$",)
    if extra := env.get("DM_EXTENSION_CI_PATHS"):
        lanes["backend"] += (extra,)
    answers = {name: touches(patterns, changed) for name, patterns in lanes.items()}
    answers["app"] = not all(INERT.match(path) for path in changed)
    answers["backend_locks"] = touches(locks, changed)
    tests = ""
    if answers["backend_locks"]:
        answers["backend"] = True
    elif answers["backend"] and (selection := select(changed)) is not None:
        # A client-only change runs only the tests that read client files, possibly none.
        tests = " ".join(selection)
        answers["backend"] = bool(selection)
    return {name: str(value).lower() for name, value in answers.items()} | {"backend_tests": tests}


def changed_paths(base: str) -> list[str] | None:
    """What THIS branch changed (three-dot), or None when it cannot be read.

    ``--no-renames`` lists a moved file under its old path too, and ``-z`` prints every name as it
    is: git quotes one that is not ASCII, and the quoted form matches no lane.
    """
    diff = subprocess.run(  # noqa: S603 — fixed command; the base branch comes from GitHub
        ["git", "diff", "--name-only", "--no-renames", "-z", f"origin/{base}...HEAD", "--"],  # noqa: S607
        capture_output=True,
        text=True,
        errors="surrogateescape",
        check=False,
    )
    if diff.returncode != 0:
        print(f"::warning::could not diff against origin/{base}: run in full.", file=sys.stderr)
        return None
    return [path for path in diff.stdout.split("\0") if path]


def main() -> int:
    pull_request = os.environ.get("EVENT") == "pull_request"
    changed = changed_paths(os.environ.get("BASE", "")) if pull_request else None
    for name, value in decide(changed, dict(os.environ)).items():
        print(f"{name}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
