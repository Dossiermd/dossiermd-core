"""Required pre-merge store lane remains pinned, migrated and fail-closed."""

import ast
import copy
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from sqlalchemy.engine import make_url

from tests.edition import extension_tests
from tests.source_roots import python_sources

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
DRAFT_SKIP = "github.event_name != 'pull_request' || !github.event.pull_request.draft"
PG_SCOPE = "inputs.tests == ''"
# ci.yml skips the backend lane only when scripts/ci_changes.py answers exactly 'false'.
BACKEND_SCOPE = "needs.changes.outputs.backend != 'false'"
PG_IMAGE = (
    "postgres:16-bookworm@sha256:13549a9e842d6c688c77087e518976f54fa998fb961eeb642e9f86ff0af27caa"
)
REDIS_IMAGE = (
    "redis:7-alpine@sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe"
)


STRICT_COMMAND = (
    "python -m pytest -p no:cacheprovider -W ignore -rf --durations=25 "
    "-m 'pg_race or foundation_redis or security_foundation or parser_runtime' "
    "--require-security-foundation --require-parser-runtime "
    "--security-shard=${{ matrix.shard }}/8 "
    '--security-evidence-out="$RUNNER_TEMP/security-shard-${{ matrix.shard }}.json"'
)
MERGE_COMMAND = "python -m tests.security_foundation_merge shard-evidence/*.json"
BROKER_NODE = (
    "tests/test_security_foundation_merge.py::test_real_shard_evidence_requires_broker_evidence"
)
EGRESS_NODE = "tests/test_pg_races.py::test_strict_lane_requires_file_egress_evidence"
GUARD_COMMAND = 'test "$SHARD_RESULT" = success'
UPLOAD = {
    "name": "security-shard-${{ matrix.shard }}",
    "path": "${{ runner.temp }}/security-shard-${{ matrix.shard }}.json",
    "if-no-files-found": "error",
    "retention-days": 3,
}
DOWNLOAD = {"pattern": "security-shard-*", "merge-multiple": True, "path": "shard-evidence"}


def _index(steps, predicate):
    return next((i for i, step in enumerate(steps) if predicate(step)), -1)


def workflow_errors(workflow, caller):
    errors = []

    def require(condition, reason):
        if not condition:
            errors.append(reason)

    require("workflow_call" in workflow.get(True, {}), "reusable trigger")
    require(workflow.get("permissions") == {"contents": "read"}, "read-only permissions")
    jobs = workflow.get("jobs", {})
    require(list(jobs) == ["shard", "security"], "shard job then merge job")
    shard, merge = jobs.get("shard", {}), jobs.get("security", {})
    # The merge job carries the required check's name and must always run (see below).
    require(merge.get("name") == "Security races and foundation admission", "check name")
    require(shard.get("name") == "Security foundation shard ${{ matrix.shard }}/8", "shard name")
    require(
        shard.get("strategy")
        == {"fail-fast": False, "matrix": {"shard": [1, 2, 3, 4, 5, 6, 7, 8]}},
        "eight shards, none dropped or excluded",
    )
    require(shard.get("timeout-minutes") == 120, "bounded shard")
    require(merge.get("timeout-minutes") == 30, "bounded merge")
    require(
        merge.get("needs") == "shard" and merge.get("if") == "always()",
        "merge always runs after the shards",
    )
    require("if" not in shard, "no shard skip")
    for label, job in (("shard", shard), ("merge", merge)):
        require(job.get("runs-on") == "ubuntu-latest", f"{label} runner")
        require("continue-on-error" not in job, f"{label} no bypass")
        services = job.get("services", {})
        pg, redis = PG_IMAGE, REDIS_IMAGE
        require(services.get("db", {}).get("image") == pg, f"{label} pinned pg")
        require(services.get("redis", {}).get("image") == redis, f"{label} pinned redis")
        env = job.get("env", {})
        require(
            env.get("DM_TEST_DATABASE_URL")
            == "postgresql+asyncpg://dossiermd:dossiermd@127.0.0.1:5432/dossiermd",
            f"{label} explicit pg",
        )
        require(
            env.get("DM_DATABASE_URL") == env.get("DM_TEST_DATABASE_URL"),
            f"{label} migration database",
        )
        require(
            env.get("DM_TEST_REDIS_URL") == "redis://127.0.0.1:6379/15", f"{label} explicit redis"
        )
        require(env.get("DM_REDIS_URL") == env.get("DM_TEST_REDIS_URL"), f"{label} same redis")
        require(env.get("DM_AUTO_CREATE_SCHEMA") == "false", f"{label} real migrations")
        require(env.get("DM_EMBEDDING_BACKEND") == "local-stub", f"{label} synthetic embeddings")
        require(
            env.get("DM_MASTER_KEY") == "DossierMDTestOnlyMasterKeyNotARealSecret000="
            and env.get("DM_JWT_SECRET") == "ci-test-only-jwt-secret-not-a-real-secret-0",
            f"{label} synthetic secrets",
        )
        steps = job.get("steps", [])
        commands = [step.get("run", "") for step in steps]
        require(
            any(
                "uv sync --locked --only-group build" in c
                and "uv sync --locked --extra dev --extra s3 --group build --no-build-isolation"
                " --no-editable"
                in c
                for c in commands
            ),
            f"{label} locked environment",
        )
        pythons = [
            s["with"]["python-version"] for s in steps if "python-version" in s.get("with", {})
        ]
        require(
            bool(pythons) and set(pythons) == {"3.14"},
            f"{label} authoritative python",
        )
        for step in steps:
            require("continue-on-error" not in step, "no step bypass")
            # The only conditional step is the shard evidence upload, which must still run
            # after a failed strict step so the merge can name the failure.
            require(
                "if" not in step
                or (
                    step.get("uses", "").startswith("actions/upload-artifact@")
                    and step["if"] == "always()"
                ),
                "no step skip",
            )
            if "uses" in step:
                require(bool(re.fullmatch(r"[^@]+@[0-9a-f]{40}", step["uses"])), "immutable action")

    # ---- the shard job: today's strict lane over one slice ----
    env = shard.get("env", {})
    steps = shard.get("steps", [])
    commands = [step.get("run", "") for step in steps]
    migration = _index(
        steps, lambda s: 'PYTHONPATH="$PWD" python -m app.cli migrate' in s.get("run", "")
    )
    tests = _index(steps, lambda s: "--require-security-foundation" in s.get("run", ""))
    provision = _index(
        steps, lambda s: s.get("name") == "Provision separate migration PostgreSQL database"
    )
    require(
        env.get("DM_TEST_MIGRATION_DATABASE_URL")
        == "postgresql+asyncpg://dossiermd:dossiermd@127.0.0.1:5432/dossiermd_migration",
        "separate migration URL",
    )
    require(0 <= provision < migration < tests, "provision before migrate before strict tests")
    if provision >= 0:
        require(
            steps[provision].get("env", {}).get("PG_SERVICE_ID") == "${{ job.services.db.id }}",
            "migration service ID",
        )
        require(
            steps[provision].get("run", "").strip()
            == 'docker exec "$PG_SERVICE_ID" createdb --username=dossiermd --owner=dossiermd dossiermd_migration',
            "mandatory migration provisioning",
        )
    require(0 <= migration < tests, "migrate before strict tests")
    require(
        tests >= 0
        and " ".join(commands[tests].split()) == STRICT_COMMAND
        and len([c for c in commands if "--require-security-foundation" in c]) == 1,
        "the strict command, one shard with its evidence file, exactly",
    )
    require(
        any(
            "--require-parser-runtime" in c and "--require-security-foundation" in c
            for c in commands
        ),
        "required real parser runtime",
    )
    upload = steps[tests + 1] if 0 <= tests < len(steps) - 1 else {}
    require(
        tests == len(steps) - 2
        and upload.get("uses", "").startswith("actions/upload-artifact@")
        and upload.get("with") == UPLOAD
        and upload.get("if") == "always()",
        "shard evidence uploaded after the strict command, even on failure",
    )
    require(
        any(
            "deploy/parser-runner/Dockerfile" in c
            and "--target runtime" in c
            and "--target probe" in c
            and "image inspect" in c
            for c in commands
        ),
        "local immutable runtime images",
    )
    require(
        any("cgroup.controllers" in c and "dockerd" in c and "userns-remap" in c for c in commands),
        "dedicated userns cgroup-v2 daemon",
    )
    require(env.get("DM_TEST_REQUIRE_RESTORE_RUNTIME") == "1", "required real restore runtime")
    require(
        any(
            "restore_runner/Dockerfile" in c
            and "--iidfile" in c
            and "image inspect" in c
            and "docker save -o /tmp/restore-image.tar" in c
            and "DM_TEST_RESTORE_RUNNER_IMAGE=" in c
            and "DM_TEST_RESTORE_EVIDENCE_DIR=" in c
            for c in commands[:tests]
        ),
        "immutable restore image built on the runner daemon before strict tests",
    )
    # The bridgeless dedicated engine deletes docker0 when it starts, so every image is built
    # before it and the engine only loads the saved tarballs afterwards.
    engine = next((i for i, c in enumerate(commands) if "sudo dockerd" in c), -1)
    require(engine >= 0, "dedicated engine")
    require(
        all(i < engine for i, c in enumerate(commands) if "docker build" in c),
        "every image is built before the bridgeless engine starts",
    )
    require(
        any(
            "docker.sock load -i /tmp/restore-image.tar" in c
            and "docker.sock load -i /tmp/parser-image.tar" in c
            and "docker.sock load -i /tmp/parser-probe-image.tar" in c
            for c in commands[engine + 1 : tests]
        ),
        "staged images loaded into the isolated engine before strict tests",
    )
    # The classic-store engine names an image by its config digest; a containerd-store runner
    # daemon's --iidfile holds the manifest-list digest, which names nothing there (ubuntu-26.04).
    # The paths are the workflow's literals, matched as text (no file is opened here).
    for tarball, var, name in (
        ("/tmp/parser-image.tar", "parser_id", "DM_TEST_PARSER_IMAGE"),  # noqa: S108
        ("/tmp/parser-probe-image.tar", "probe_id", "DM_TEST_PARSER_PROBE_IMAGE"),  # noqa: S108
        ("/tmp/restore-image.tar", "restore_id", "DM_TEST_RESTORE_RUNNER_IMAGE"),  # noqa: S108
    ):
        require(
            any(
                f'{var}="$(python3 -I .github/scripts/saved_image_id.py {tarball})"' in c
                and f'echo "{name}=${var}" >> "$GITHUB_ENV"' in c
                and c.count(f"{name}=") == 1
                for c in commands[:engine]
            ),
            f"{name} is the config digest of {tarball}",
        )
    require(
        any(
            'image inspect --format \'{{.Id}}\' "$id")" = "$id"' in c
            and all(
                f'"${name}"' in c
                for name in (
                    "DM_TEST_PARSER_IMAGE",
                    "DM_TEST_PARSER_PROBE_IMAGE",
                    "DM_TEST_RESTORE_RUNNER_IMAGE",
                )
            )
            for c in commands[engine + 1 : tests]
        ),
        "the isolated engine holds every staged image ID before strict tests",
    )
    require(
        any("chmod 700 /run/dossiermd-restore" in c for c in commands[:tests]),
        "private operator restore spool",
    )
    require("sudo -n true" in commands[:tests], "privileged read-only restore observer")

    # ---- the merge job: refuses unless every shard succeeded, then every whole-run check ----
    steps = merge.get("steps", [])
    guard = steps[0] if steps else {}
    require(
        guard.get("env") == {"SHARD_RESULT": "${{ needs.shard.result }}"}
        and guard.get("run", "").strip() == GUARD_COMMAND,
        "first merge step fails unless every shard succeeded",
    )
    migrate = _index(
        steps, lambda s: 'PYTHONPATH="$PWD" python -m app.cli migrate' in s.get("run", "")
    )
    download = _index(steps, lambda s: s.get("uses", "").startswith("actions/download-artifact@"))
    merged = _index(steps, lambda s: "security_foundation_merge" in s.get("run", ""))
    broker = _index(steps, lambda s: BROKER_NODE in s.get("run", ""))
    egress = _index(steps, lambda s: EGRESS_NODE in s.get("run", ""))
    require(0 < migrate < download < merged < broker < egress, "merge job step order")
    if merged >= 0:
        require(steps[merged].get("run", "").strip() == MERGE_COMMAND, "the merge command, exactly")
        require(
            "if" not in steps[merged] and "env" not in steps[merged],
            "merge step runs unconditionally with no override",
        )
    if download >= 0:
        require(steps[download].get("with") == DOWNLOAD, "every shard's evidence downloaded")
    if broker >= 0:
        require(
            steps[broker].get("env") == {"DM_SHARD_EVIDENCE_DIR": "shard-evidence"}
            and "python -m pytest" in steps[broker]["run"]
            and steps[broker]["run"].split()[-1] == BROKER_NODE,
            "full-command broker evidence negative",
        )
    require(
        any(
            EGRESS_NODE in step.get("run", "") and "python -m pytest" in step.get("run", "")
            for step in steps
        ),
        "file egress evidence negative",
    )
    require(
        "DM_STRICT_NESTED_TIMEOUT_SECONDS" not in env
        and not any(
            "test_full_strict_command_requires_broker_evidence" in c
            for c in commands + [step.get("run", "") for step in steps]
        ),
        "no nested full strict run",
    )
    # The lane is called by backend.yml whenever it runs the WHOLE suite (a client-only or CI-only
    # change runs a subset that holds none of these tests), and backend.yml is called by ci.yml on
    # every ready pull request that touches a file the backend reads.
    call = caller["backend"].get("jobs", {}).get("postgresql", {})
    require(call.get("name") == "PostgreSQL", "caller check name")
    require(call.get("uses") == "./.github/workflows/backend-pg-security.yml", "same-commit call")
    require("needs" not in call and call.get("if") == PG_SCOPE, "runs with the full suite")
    require(
        not any(k in call for k in ("with", "continue-on-error")),
        "no caller bypass",
    )
    backend = caller["ci"].get("jobs", {}).get("backend", {})
    require(backend.get("uses") == "./.github/workflows/backend.yml", "ci calls backend.yml")
    changes = caller["ci"].get("jobs", {}).get("changes", {})
    require(changes.get("if") == DRAFT_SKIP, "draft condition only in ci.yml")
    require(
        backend.get("needs") == "changes" and backend.get("if") == BACKEND_SCOPE,
        "skips only on the change script's answer",
    )
    require("continue-on-error" not in backend, "no ci bypass")
    triggers = caller["ci"].get(True, {})
    require(
        set(triggers.get("pull_request", {}).get("types", []))
        == {"opened", "synchronize", "reopened", "ready_for_review"},
        "ready PR events",
    )
    require(
        "workflow_dispatch" in triggers and "paths" not in triggers.get("pull_request", {}),
        "no path skip",
    )
    return errors


def load_workflows():
    return (
        yaml.safe_load((WORKFLOWS / "backend-pg-security.yml").read_text()),
        {
            "backend": yaml.safe_load((WORKFLOWS / "backend.yml").read_text()),
            "ci": yaml.safe_load((WORKFLOWS / "ci.yml").read_text()),
        },
    )


def test_required_lane_is_pinned_migrated_and_unconditionally_strict():
    assert workflow_errors(*load_workflows()) == []
    for line in (WORKFLOWS / "backend-pg-security.yml").read_text().splitlines():
        if "uses:" in line:
            assert re.search(r"@[0-9a-f]{40} # v\d+\.\d+\.\d+$", line)


def test_the_backend_workflow_runs_every_other_database_test():
    """A `pg` test skips without a database, so one that no lane selects would never run."""
    workflow = yaml.safe_load((WORKFLOWS / "backend.yml").read_text())
    job = workflow["jobs"]["database"]
    assert job["if"] == PG_SCOPE
    assert (job["services"]["db"]["image"], job["services"]["redis"]["image"]) == (
        PG_IMAGE,
        REDIS_IMAGE,
    )
    (tests,) = [s["run"] for s in job["steps"] if "ci_pytest_retry.py" in s.get("run", "")]
    strict_marks = STRICT_COMMAND.split("-m '")[1].split("'")[0]
    assert f"-m 'pg and not ({strict_marks})'" in tests
    # A second run on used data fails on the first run's accounts, which would hide the flake.
    assert "--before-retry .github/scripts/fresh-test-database.sh" in tests
    # Without the client the regional backup and restore tests skip.
    assert any("DM_TEST_PG_TOOLS=" in s.get("run", "") for s in job["steps"])
    assert not any("continue-on-error" in part for part in (job, *job["steps"]))


def test_required_lane_provisions_separate_empty_migration_database(tmp_path):
    workflow, _ = load_workflows()
    job = workflow["jobs"]["shard"]
    env = job["env"]
    assert env.get("DM_TEST_MIGRATION_DATABASE_URL"), "migration tests must not skip"
    url = make_url(env["DM_TEST_MIGRATION_DATABASE_URL"])
    main = make_url(env["DM_TEST_DATABASE_URL"])
    assert url.drivername == "postgresql+asyncpg"
    assert (url.host, url.port, url.username, url.password) == (
        main.host,
        main.port,
        main.username,
        main.password,
    )
    assert url.database and url.database != main.database
    steps = job["steps"]
    strict = next(
        index
        for index, step in enumerate(steps)
        if "--require-security-foundation" in step.get("run", "")
    )
    provision = [step for step in steps[:strict] if "createdb" in step.get("run", "")]
    assert len(provision) == 1, "provision before strict migration tests"
    assert "if" not in provision[0] and "continue-on-error" not in provision[0]
    # Execute the workflow's shell command at the Docker boundary without a daemon.
    # Its created database must match the URL the migration fixture will consume.
    docker = tmp_path / "docker"
    docker.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    docker.chmod(0o755)
    command = provision[0]["run"].replace("${{ job.services.db.id }}", "disposable-pg")
    result = subprocess.run(  # noqa: S603 -- reviewed workflow, isolated fake Docker executable
        ["/bin/bash", "-e", "-c", command],
        env={**env, "PG_SERVICE_ID": "disposable-pg", "PATH": f"{tmp_path}:{os.defpath}"},
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(result.stdout) == [
        "exec",
        "disposable-pg",
        "createdb",
        f"--username={url.username}",
        f"--owner={url.username}",
        url.database,
    ]


@pytest.mark.parametrize(
    "mutation",
    [
        "trigger",
        "permissions",
        "job_if",
        "step_if",
        "continue",
        "pg_pin",
        "redis_pin",
        "action_pin",
        "pg_url",
        "redis_url",
        "schema",
        "migration",
        "migration_url",
        "migration_same",
        "migration_provision",
        "migration_order",
        "strict",
        "groups",
        "python",
        "install",
        "caller",
        "draft",
        "paths",
        "scope",
        "events",
        "timeout",
        "secrets",
    ],
)
def test_gate_checks_reject_weakened_workflows(mutation):
    workflow, caller = copy.deepcopy(load_workflows())
    job = workflow["jobs"]["shard"]
    strict = next(s for s in job["steps"] if "--require-security-foundation" in s.get("run", ""))
    if mutation == "trigger":
        workflow[True] = {}
    elif mutation == "permissions":
        workflow["permissions"]["contents"] = "write"
    elif mutation == "job_if":
        job["if"] = "false"
    elif mutation == "step_if":
        job["steps"][-1]["if"] = "false"  # the upload step: only always() is allowed
    elif mutation == "continue":
        job["steps"][-1]["continue-on-error"] = True
    elif mutation == "pg_pin":
        job["services"]["db"]["image"] = "postgres:16"
    elif mutation == "redis_pin":
        job["services"]["redis"]["image"] = "redis:7-alpine"
    elif mutation == "action_pin":
        job["steps"][0]["uses"] = "actions/checkout@v7"
    elif mutation == "pg_url":
        job["env"].pop("DM_TEST_DATABASE_URL")
    elif mutation == "redis_url":
        job["env"].pop("DM_TEST_REDIS_URL")
    elif mutation == "schema":
        job["env"]["DM_AUTO_CREATE_SCHEMA"] = "true"
    elif mutation == "migration_url":
        job["env"].pop("DM_TEST_MIGRATION_DATABASE_URL")
    elif mutation == "migration_same":
        job["env"]["DM_TEST_MIGRATION_DATABASE_URL"] = job["env"]["DM_TEST_DATABASE_URL"]
    elif mutation == "migration_provision":
        job["steps"] = [step for step in job["steps"] if "createdb" not in step.get("run", "")]
    elif mutation == "migration_order":
        index = next(i for i, step in enumerate(job["steps"]) if "createdb" in step.get("run", ""))
        job["steps"].append(job["steps"].pop(index))
    elif mutation == "migration":
        migration = next(
            i
            for i, step in enumerate(job["steps"])
            if "python -m app.cli migrate" in step.get("run", "")
        )
        strict = next(
            i
            for i, step in enumerate(job["steps"])
            if "--require-security-foundation" in step.get("run", "")
        )
        job["steps"][migration], job["steps"][strict] = (
            job["steps"][strict],
            job["steps"][migration],
        )
    elif mutation == "strict":
        strict["run"] = "python -m pytest"
    elif mutation == "groups":
        strict["run"] = "python -m pytest -m pg_race --require-security-foundation"
    elif mutation == "python":
        job["steps"][1]["with"]["python-version"] = "3.12"
    elif mutation == "install":
        install = next(s for s in job["steps"] if "uv sync" in s.get("run", ""))
        install["run"] = "pip install ."
    elif mutation == "caller":
        caller["backend"]["jobs"]["postgresql"]["uses"] = "./.github/workflows/backend.yml"
    elif mutation == "draft":
        caller["backend"]["jobs"]["postgresql"]["if"] = "false"
    elif mutation == "paths":
        caller["ci"][True]["pull_request"]["paths"] = ["app/**"]
    elif mutation == "scope":
        caller["backend"]["jobs"]["postgresql"]["with"] = {"tests": "x"}
    elif mutation == "events":
        caller["ci"][True]["pull_request"]["types"].remove("ready_for_review")
    elif mutation == "timeout":
        job.pop("timeout-minutes")
    elif mutation == "secrets":
        job["env"].pop("DM_MASTER_KEY")
    assert workflow_errors(workflow, caller), mutation


# Each adopter of the admission/KDF primitives is a reviewed package; a new caller must be added
# here in its own reviewed change, and an entry that no longer adopts them must be removed.
REVIEWED_PRIMITIVE_ADOPTERS = {
    "app/security/recovery.py": "cancellation-safe prepared recovery KDF before locks",
    "app/services/invitation_proof.py": "graduation work slot and proof checks",
    "app/api/auth.py": "sign-in/invitation KDF and admission",
    "app/api/units.py": "recovery-key and invitation admission",
    "app/security/passwords.py": "bounded password KDF wrappers",
    "app/services/moveout.py": "validated source-family transport lease before copy",
    "app/api/admin.py": "operator privileged-action admission",
    "app/api/admin_auth.py": "operator passkey ceremony, notice read and step-up admission",
    "app/api/admin_secops.py": "Security console: operator read and response admission gates",
    "app/api/observability.py": "operator privileged admission on the Email-in health read",
    "app/api/documents.py": "record-document link admission",
    "app/api/measurement.py": "closed per-family admission on /measurements/latest and /measurements/index",
    "app/services/measurement_index.py": "opens and decrypts readings off the event loop, cancellation-safe",
    "app/api/supplement.py": "Medication supply: closed per-family admission on the stock routes",
    "app/api/public.py": "capability_work, share-password KDF and cancellation-safe work",
    "app/api/capabilities.py": "capability content routes map FamilyBusy to the work lease's 503 (work_busy)",
    "app/services/capabilities.py": "capability handle open maps FamilyBusy to the work lease's 503 (work_busy)",
    "app/services/blobstore.py": "blob-store reads finish their thread",
    "app/services/file_snapshot.py": "cancellation-safe snapshot decrypt",
    "app/services/measurement.py": "public report series decrypt finishes its thread",
    "app/services/share_link.py": "admitted share/report/intake password hash",
    "app/api/reports.py": (
        "schedule passwords in the family KDF lane; report-work "
        "admission on the review preview and template reviews"
    ),
    "app/api/members.py": "report-work admission on the reviewed link mint",
    "app/api/outward.py": "ADR-0061: report-work admission on sealed prepare and sealed views",
    "app/api/breakglass.py": (
        "ADR-0061: closed per-login budget on the emergency contact-key read "
        "(tests/test_outward_admission_pg.py)"
    ),
    "app/export/archive_crypto.py": "admitted archive passphrase derive",
    "app/api/data.py": "archive key before the ZIP build slot",
    "app/services/export_jobs.py": "one ZIP build slot around build and store",
    "app/api/inbox.py": "closed per-login/family budget on attachment re-splits",
    "app/api/intake.py": "closed per-family budget on the lazy submission detail",
    "app/services/inbound_mail/split_sandbox.py": (
        "a cancelled split holds its slot until the child ends"
    ),
    "app/api/me_mcp.py": (
        "Agent MCP: closed per-login budget on the connector's management and "
        "consent routes, before any lookup or write"
    ),
    "app/api/v1/oauth.py": (
        "Agent MCP: closed per-network token or authorize budgets before "
        "any OAuth client, code or token lookup; the global budget only after a failed lookup; "
        "a separate state global budget before registration, a client fetch or a parked consent"
    ),
    "app/api/wellknown_oauth.py": (
        "Agent MCP: the discovery per-network budget before the discovery documents' flag read"
    ),
    "app/mcp_patient/server.py": (
        "Agent MCP: closed per-network budget before the patient token lookup, the "
        "global budget only after a failed one, then the closed per-grant and per-family "
        "budgets before any tool"
    ),
    "app/mcp_patient/search.py": (
        "Agent MCP: the search tool's own closed per-grant budget "
        "and the closed per-family heavy budget before any read or decrypt"
    ),
    "app/mcp_patient/prompts.py": (
        "Agent MCP: each prompt render charges the search tool's "
        "closed per-grant budget and the closed per-family heavy budget once, before any read"
    ),
    "app/security/rotation.py": (
        "Zero-standing-key custody: build_tno_family_key hands the recovery-phrase Argon2id "
        "(the v4 wrap of a server-built client-key family) to run_kdf's process lane, off the "
        "event loop (tests/test_mint_kdf.py)"
    ),
    "app/api/opaque_auth.py": (
        "Phrase-only OPAQUE reset: the start, after its anonymous and per-address admission, "
        "hands every recovery-phrase Argon2id unwrap to run_kdf's process lane as one "
        "operation, off the event loop (tests/test_mint_kdf.py)"
    ),
}
# The hosted extension's adopters are reviewed beside its own tests, where the tree has them.
try:
    _HOSTED_ADOPTERS = extension_tests("primitive_adopters").REVIEWED_PRIMITIVE_ADOPTERS
except ImportError:
    _HOSTED_ADOPTERS = {}
REVIEWED_PRIMITIVE_ADOPTERS |= _HOSTED_ADOPTERS


def _adopts_primitives(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in (
            "app.services.cost_admission",
            "scripts.route_policy",
        ):
            return True
        if isinstance(node, ast.Import) and any(
            alias.name == "scripts.route_policy" for alias in node.names
        ):
            return True
        if isinstance(node, ast.Call):
            called = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr
                if isinstance(node.func, ast.Attribute)
                else ""
            )
            if called in ("run_kdf", "admit_anonymous"):
                return True
    return False


def test_new_primitives_have_only_reviewed_callers():
    adopters = set()
    for path, _ in python_sources(ROOT):
        if path.name in ("cost_admission.py", "ratelimit.py"):
            continue
        if _adopts_primitives(ast.parse(path.read_text())):
            adopters.add(path.relative_to(ROOT).as_posix())
    # A hosted adopter is reviewed only where the tree holds its file.
    reviewed = {path for path in REVIEWED_PRIMITIVE_ADOPTERS if (ROOT / path).exists()}
    assert adopters == reviewed, (
        f"unreviewed: {sorted(adopters - reviewed)}; stale: {sorted(reviewed - adopters)}"
    )


@pytest.mark.parametrize(
    "omit",
    [
        "--require-parser-runtime",
        "test_real_shard_evidence_requires_broker_evidence",
        "--target probe",
        "userns-remap",
    ],
)
def test_workflow_requires_parser_positive_negative_and_runtime_setup(omit):
    workflow = yaml.safe_load((WORKFLOWS / "backend-pg-security.yml").read_text())
    _, caller = load_workflows()
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            if "run" in step:
                step["run"] = step["run"].replace(omit, "removed")
    assert workflow_errors(workflow, caller)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # The pre-26.04 staging: the build engine's ID, which a containerd-store daemon gives
        # as the manifest-list digest.
        (
            'parser_id="$(python3 -I .github/scripts/saved_image_id.py /tmp/parser-image.tar)"',
            'parser_id="$(cat /tmp/parser-image)"',
        ),
        (
            'restore_id="$(python3 -I .github/scripts/saved_image_id.py /tmp/restore-image.tar)"',
            'restore_id="$(cat /tmp/restore-image-id)"',
        ),
        # A swapped pair would run the probe image as the parser.
        ('echo "DM_TEST_PARSER_IMAGE=$parser_id"', 'echo "DM_TEST_PARSER_IMAGE=$probe_id"'),
        ("load -i /tmp/parser-probe-image.tar", "load -i /tmp/elsewhere.tar"),
        ('= "$id"', '!= ""'),
        ('"$DM_TEST_RESTORE_RUNNER_IMAGE"; do', "; do"),
    ],
)
def test_workflow_stages_the_ids_the_isolated_engine_assigns(old, new):
    workflow, caller = copy.deepcopy(load_workflows())
    hits = 0
    for step in workflow["jobs"]["shard"]["steps"]:
        if old in step.get("run", ""):
            step["run"] = step["run"].replace(old, new)
            hits += 1
    assert hits == 1
    assert workflow_errors(workflow, caller)


@pytest.mark.parametrize(
    "omit",
    [
        "DM_TEST_REQUIRE_RESTORE_RUNTIME",
        "restore_runner/Dockerfile",
        "DM_TEST_RESTORE_RUNNER_IMAGE=",
        "DM_TEST_RESTORE_EVIDENCE_DIR=",
        "sudo -n true",
        "chmod 700 /run/dossiermd-restore",
        "docker save -o /tmp/restore-image.tar",
        "load -i /tmp/restore-image.tar",
    ],
)
def test_workflow_requires_restore_acceptance_alongside_parser_runtime(omit):
    workflow, caller = copy.deepcopy(load_workflows())
    job = workflow["jobs"]["shard"]
    job["env"].pop(omit, None)
    for step in job["steps"]:
        if "run" in step:
            step["run"] = step["run"].replace(omit, "removed")
    assert workflow_errors(workflow, caller)


@pytest.mark.parametrize("mutation", ["unreviewed", "stale"])
def test_primitive_review_refuses_unreviewed_or_stale_adoption(tmp_path, monkeypatch, mutation):
    for name in REVIEWED_PRIMITIVE_ADOPTERS:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("from app.services.cost_admission import run_kdf\n")
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    test_new_primitives_have_only_reviewed_callers()
    if mutation == "unreviewed":
        path = tmp_path / "app/api/unreviewed.py"
        path.write_text("run_kdf(check_password)\n")
    else:
        path = tmp_path / "app/security/passwords.py"
        path.write_text("pass\n")
    with pytest.raises(AssertionError, match=mutation):
        test_new_primitives_have_only_reviewed_callers()


def test_workflow_requires_file_egress_evidence_negative():
    workflow = yaml.safe_load((WORKFLOWS / "backend-pg-security.yml").read_text())
    _, caller = load_workflows()
    command = "tests/test_pg_races.py::test_strict_lane_requires_file_egress_evidence"
    steps = workflow["jobs"]["security"]["steps"]
    assert any(command in step.get("run", "") for step in steps)
    mutated = copy.deepcopy(workflow)
    job = mutated["jobs"]["security"]
    job["steps"] = [step for step in job["steps"] if command not in step.get("run", "")]
    assert "file egress evidence negative" in workflow_errors(mutated, caller)


def _mutate_sharded(workflow, mutation):
    shard, merge = workflow["jobs"]["shard"], workflow["jobs"]["security"]
    strict = next(s for s in shard["steps"] if "--require-security-foundation" in s.get("run", ""))
    steps = merge["steps"]

    def step(text):
        return next(s for s in steps if text in s.get("run", "") or text in s.get("uses", ""))

    if mutation == "shard_dropped_from_matrix":
        shard["strategy"]["matrix"]["shard"].remove(4)
    elif mutation == "shard_excluded":
        shard["strategy"]["matrix"]["exclude"] = [{"shard": 4}]
    elif mutation == "shard_total_changed":
        strict["run"] = strict["run"].replace("}}/8", "}}/2")
    elif mutation == "shard_flag_removed":
        strict["run"] = strict["run"].replace("--security-shard=${{ matrix.shard }}/8", "")
    elif mutation == "evidence_flag_removed":
        strict["run"] = strict["run"].replace("--security-evidence-out=", "--other=")
    elif mutation == "shard_selection_narrowed":
        strict["run"] = strict["run"].replace(" or parser_runtime", "")
    elif mutation == "shard_keyword_filter":
        strict["run"] += " -k 'not slow'"
    elif mutation == "shard_deselects":
        strict["run"] += " --deselect tests/test_parser_runner.py"
    elif mutation == "shard_stops_early":
        strict["run"] += " --maxfail=1"
    elif mutation == "shard_continue_on_error":
        strict["continue-on-error"] = True
    elif mutation == "upload_removed":
        shard["steps"] = [s for s in shard["steps"] if "upload-artifact" not in s.get("uses", "")]
    elif mutation == "upload_not_always":
        next(s for s in shard["steps"] if "upload-artifact" in s.get("uses", "")).pop("if")
    elif mutation == "upload_wrong_file":
        next(s for s in shard["steps"] if "upload-artifact" in s.get("uses", ""))["with"][
            "path"
        ] = "${{ runner.temp }}/other.json"
    elif mutation == "upload_unpinned":
        next(s for s in shard["steps"] if "upload-artifact" in s.get("uses", ""))["uses"] = (
            "actions/upload-artifact@v7"
        )
    elif mutation == "shard_timeout":
        shard.pop("timeout-minutes")
    elif mutation == "merge_name":
        merge["name"] = "Security merge"
    elif mutation == "merge_needs_removed":
        merge.pop("needs")
    elif mutation == "merge_not_always":
        merge["if"] = "success()"
    elif mutation == "merge_if_removed":
        merge.pop("if")
    elif mutation == "merge_continue_on_error":
        merge["continue-on-error"] = True
    elif mutation == "merge_timeout":
        merge["timeout-minutes"] = 300
    elif mutation == "guard_removed":
        steps.pop(0)
    elif mutation == "guard_weakened":
        steps[0]["run"] = 'test "$SHARD_RESULT" != cancelled'
    elif mutation == "guard_ignores_result":
        steps[0]["env"] = {"SHARD_RESULT": "success"}
    elif mutation == "guard_not_first":
        steps.append(steps.pop(0))
    elif mutation == "merge_removed":
        merge["steps"] = [s for s in steps if "security_foundation_merge" not in s.get("run", "")]
    elif mutation == "merge_command_ignored":
        step("security_foundation_merge")["run"] += " || true"
    elif mutation == "merge_one_file":
        step("security_foundation_merge")["run"] = (
            "python -m tests.security_foundation_merge shard-evidence/security-shard-1.json"
        )
    elif mutation == "merge_conditional":
        step("security_foundation_merge")["if"] = "always()"
    elif mutation == "broker_negative_removed":
        merge["steps"] = [s for s in steps if BROKER_NODE not in s.get("run", "")]
    elif mutation == "broker_negative_env_removed":
        step(BROKER_NODE).pop("env")
    elif mutation == "broker_negative_wrong_node":
        step(BROKER_NODE)["run"] = step(BROKER_NODE)["run"].replace(
            "test_real_shard_evidence_requires_broker_evidence", "test_merge_accepts_a_complete_set"
        )
    elif mutation == "nested_full_run_back":
        steps.append(
            {
                "run": "python -m pytest tests/test_pg_races.py::test_full_strict_command_requires_broker_evidence"
            }
        )
    elif mutation == "egress_negative_removed":
        merge["steps"] = [s for s in steps if EGRESS_NODE not in s.get("run", "")]
    elif mutation == "download_removed":
        merge["steps"] = [s for s in steps if "download-artifact" not in s.get("uses", "")]
    elif mutation == "download_unpinned":
        step("download-artifact")["uses"] = "actions/download-artifact@v8"
    elif mutation == "download_pattern":
        step("download-artifact")["with"]["pattern"] = "security-shard-1"
    elif mutation == "download_not_merged":
        step("download-artifact")["with"]["merge-multiple"] = False
    elif mutation == "merge_before_download":
        index = next(i for i, s in enumerate(steps) if "download-artifact" in s.get("uses", ""))
        steps.insert(index, steps.pop(index + 1))
    elif mutation == "merge_before_migration":
        index = next(i for i, s in enumerate(steps) if "app.cli migrate" in s.get("run", ""))
        steps.append(steps.pop(index))
    elif mutation == "merge_pg_pin":
        merge["services"]["db"]["image"] = "postgres:16"
    elif mutation == "merge_secrets":
        merge["env"].pop("DM_MASTER_KEY")
    else:  # pragma: no cover - a typo here must not pass silently
        raise AssertionError(mutation)


@pytest.mark.parametrize(
    "mutation",
    [
        "shard_dropped_from_matrix",
        "shard_excluded",
        "shard_total_changed",
        "shard_flag_removed",
        "evidence_flag_removed",
        "shard_selection_narrowed",
        "shard_keyword_filter",
        "shard_deselects",
        "shard_stops_early",
        "shard_continue_on_error",
        "upload_removed",
        "upload_not_always",
        "upload_wrong_file",
        "upload_unpinned",
        "shard_timeout",
        "merge_name",
        "merge_needs_removed",
        "merge_not_always",
        "merge_if_removed",
        "merge_continue_on_error",
        "merge_timeout",
        "guard_removed",
        "guard_weakened",
        "guard_ignores_result",
        "guard_not_first",
        "merge_removed",
        "merge_command_ignored",
        "merge_one_file",
        "merge_conditional",
        "broker_negative_removed",
        "broker_negative_env_removed",
        "broker_negative_wrong_node",
        "nested_full_run_back",
        "egress_negative_removed",
        "download_removed",
        "download_unpinned",
        "download_pattern",
        "download_not_merged",
        "merge_before_download",
        "merge_before_migration",
        "merge_pg_pin",
        "merge_secrets",
    ],
)
def test_sharded_gate_rejects_weakened_workflows(mutation):
    workflow, caller = copy.deepcopy(load_workflows())
    _mutate_sharded(workflow, mutation)
    assert workflow_errors(workflow, caller), mutation
