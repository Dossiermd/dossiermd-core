"""A pull request gate never runs on a machine a repository variable can choose.

On a public repository anyone can open a pull request from a fork, and a pull request
workflow runs that fork's code. If such a job ran on a self-hosted runner, the fork would run
on that machine. So every job of a workflow a pull request can start (directly, or through a
reusable workflow) runs on a fixed GitHub-hosted label, never on an expression.
"""

from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).resolve().parent.parent / ".github" / "workflows"
GITHUB_HOSTED = {"ubuntu-latest", "ubuntu-24.04", "macos-15", "macos-latest", "windows-latest"}


def _triggers(doc: dict) -> set[str]:
    on = doc.get("on", doc.get(True))  # PyYAML reads `on:` as True
    if isinstance(on, str):
        return {on}
    return set(on or {})


def test_pull_request_and_reusable_workflows_run_on_github_hosted_runners() -> None:
    offenders = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        doc = yaml.safe_load(path.read_text())
        if not _triggers(doc) & {"pull_request", "pull_request_target", "workflow_call"}:
            continue
        for name, job in doc["jobs"].items():
            if "uses" in job:
                continue  # a reusable workflow: checked as its own file
            if job.get("runs-on") not in GITHUB_HOSTED:
                offenders.append(f"{path.name}:{name} runs-on {job.get('runs-on')!r}")
    assert not offenders, offenders
