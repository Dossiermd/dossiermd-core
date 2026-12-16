"""Every process names itself to Postgres, so `db.unknown_connection` can tell strangers apart."""

import ast
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import db
from app.db import application_name, connect_args
from app.services.secops.constants import EXPECTED_DB_APPS

REPAIR = "app.worker.main.AuthorityRepairWorkerSettings"


def test_role_names():
    assert application_name("api", main_module=None, argv=[]) == "dm-api"
    assert application_name("worker", main_module=None, argv=[]) == "dm-worker"


def test_cli():
    assert application_name("api", main_module="app.cli", argv=[]) == "dm-cli"
    assert application_name("api", main_module=None, argv=["/usr/bin/dossiermd"]) == "dm-cli"


def test_repair_worker():
    argv = ["/usr/local/bin/arq", REPAIR]
    assert application_name("worker", main_module=None, argv=argv) == "dm-repair"


def test_ordinary_worker_is_not_mistaken_for_repair():
    argv = ["/usr/local/bin/arq", "app.worker.main.WorkerSettings"]
    assert application_name("worker", main_module=None, argv=argv) == "dm-worker"


def test_unknown_role_is_bounded():
    name = application_name("x" * 200, main_module=None, argv=[])
    assert len(name) <= 63
    assert name.startswith("dm-")


def test_connect_args_carry_it(monkeypatch):
    monkeypatch.setattr(db._settings, "db_role", "worker")
    monkeypatch.setattr(sys.modules["__main__"], "__spec__", None, raising=False)
    monkeypatch.setattr(sys, "argv", ["/usr/local/bin/arq", "app.worker.main.WorkerSettings"])
    assert connect_args()["server_settings"]["application_name"] == "dm-worker"


@pytest.mark.parametrize(
    ("main", "argv", "expected"),
    [
        (SimpleNamespace(__spec__=SimpleNamespace(name="app.cli")), ["x"], "dm-cli"),
        (SimpleNamespace(__spec__=None), ["/usr/bin/dossiermd", "rescan"], "dm-cli"),
        (SimpleNamespace(__spec__=None), ["/usr/local/bin/arq", REPAIR], "dm-repair"),
    ],
)
def test_process_identity_comes_from_main_and_argv(monkeypatch, main, argv, expected):
    monkeypatch.setitem(sys.modules, "__main__", main)
    monkeypatch.setattr(sys, "argv", argv)
    assert connect_args()["server_settings"]["application_name"] == expected


def test_explicit_override():
    assert connect_args("dm-migrate")["server_settings"]["application_name"] == "dm-migrate"


def test_explicit_override_keeps_the_resilience_settings(monkeypatch):
    monkeypatch.setattr(db._settings, "db_lock_timeout_ms", 1234)
    assert connect_args("dm-migrate")["server_settings"]["lock_timeout"] == "1234"


def test_values_are_in_the_allowlist():
    produced = {
        application_name("api", main_module=None, argv=[]),
        application_name("worker", main_module=None, argv=[]),
        application_name("api", main_module="app.cli", argv=[]),
        application_name("worker", main_module=None, argv=[REPAIR]),
        "dm-migrate",
    }
    assert produced == EXPECTED_DB_APPS


def test_migrations_name_every_engine():
    source = Path("migrations/env.py").read_text()
    calls = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "create_async_engine"
    ]
    assert calls
    for call in calls:
        keyword = next(k for k in call.keywords if k.arg == "connect_args")
        assert ast.unparse(keyword.value) == "connect_args('dm-migrate')"
