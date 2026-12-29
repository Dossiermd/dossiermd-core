"""An image that was never rebuilt must show: each process logs its build. /readyz
reports it too (tests/test_kms_service_mode.py)."""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest
import yaml

from app.observability.build import build_revision, log_build
from scripts.check_service_logs import problems

_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("value", [None, ""])
def test_a_build_that_names_no_commit_is_unknown(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("DOSSIERMD_BUILD", raising=False)
    else:
        monkeypatch.setenv("DOSSIERMD_BUILD", value)
    assert build_revision() == "unknown"


def test_start_up_logs_one_line_with_the_build_and_the_shipped_migration(monkeypatch, capsys):
    monkeypatch.setenv("DOSSIERMD_BUILD", "abc123")
    log_build("api")
    log_build("worker")
    lines = capsys.readouterr().err.splitlines()
    assert [line.split(" INFO ")[1].split(" migration_head=")[0] for line in lines] == [
        "starting process=api build=abc123",
        "starting process=worker build=abc123",
    ]
    assert problems(lines) == []  # the production start-up check accepts it
    head = lines[0].split(" migration_head=")[1]
    assert list((_ROOT / "migrations" / "versions").glob(f"{head}*.py"))


def test_both_processes_log_it():
    from app.main import lifespan
    from app.worker.main import on_startup

    assert 'log_build("api")' in inspect.getsource(lifespan)
    assert 'log_build("worker")' in inspect.getsource(on_startup)


@pytest.mark.parametrize(
    "file", ["docker-compose.yml", "compose.selfhost.yml", "compose.quickstart.yml"]
)
def test_a_local_build_of_the_api_image_can_name_its_commit(file):
    services = yaml.safe_load((_ROOT / file).read_text("utf-8"))["services"]
    builds = [
        s["build"]
        for s in services.values()
        if isinstance(s.get("build"), dict)
        and "dockerfile" not in s["build"]
        and s["build"].get("target") != "edge"
    ]
    assert builds and all(b["args"] == {"DOSSIERMD_BUILD": "${DOSSIERMD_BUILD:-}"} for b in builds)
