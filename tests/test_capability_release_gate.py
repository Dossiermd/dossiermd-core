"""The capability end-to-end fixture app refuses anything but disposable stores."""

from __future__ import annotations

import pytest


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"DM_CAPABILITY_E2E_DISPOSABLE": None}, "DM_CAPABILITY_E2E_DISPOSABLE"),
        (
            {"DM_DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:5432/other_e2e"},
            "DM_DATABASE_URL",
        ),
        ({"DM_REDIS_URL": "redis://127.0.0.1:6379/9"}, "DM_REDIS_URL"),
        ({"DM_TEST_DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:5432/dossiermd"}, "scratch"),
        ({"DM_TEST_REDIS_URL": "redis://127.0.0.1:6379/0"}, "Redis database"),
        (
            {"DM_TEST_DATABASE_URL": "postgresql+asyncpg://u:p@db.example.com:5432/x_e2e"},
            "loopback",
        ),
    ],
)
def test_the_e2e_fixture_app_refuses_anything_but_disposable_stores(
    monkeypatch, tmp_path, env, message
):
    from tests import capability_e2e_app as fixture

    good = {
        "DM_CAPABILITY_E2E_DISPOSABLE": "1",
        "DM_TEST_DATABASE_URL": "postgresql+asyncpg://u:p@127.0.0.1:5432/capability_e2e",
        "DM_TEST_REDIS_URL": "redis://127.0.0.1:6379/7",
        "DM_CAPABILITY_E2E_FIXTURES": str(tmp_path / "fixtures.json"),
        "DM_DATABASE_URL": None,
        "DM_REDIS_URL": None,
    }
    for key, value in {**good, **env}.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    with pytest.raises(SystemExit, match=message):
        fixture.validate_fixture_environment()


def test_the_e2e_fixture_app_accepts_disposable_stores_and_refuses_production(
    monkeypatch, tmp_path
):
    from tests import capability_e2e_app as fixture

    monkeypatch.setenv("DM_CAPABILITY_E2E_DISPOSABLE", "1")
    monkeypatch.setenv(
        "DM_TEST_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:5432/capability_e2e"
    )
    monkeypatch.setenv("DM_TEST_REDIS_URL", "redis://127.0.0.1:6379/7")
    monkeypatch.setenv("DM_DATABASE_URL", "postgresql+asyncpg://u:p@127.0.0.1:5432/capability_e2e")
    monkeypatch.delenv("DM_REDIS_URL", raising=False)
    monkeypatch.setenv("DM_CAPABILITY_E2E_FIXTURES", str(tmp_path / "fixtures.json"))
    assert fixture.validate_fixture_environment() == tmp_path / "fixtures.json"
    with pytest.raises(SystemExit, match="production"):
        fixture.refuse_production(type("S", (), {"environment": "production"})())
    fixture.refuse_production(type("S", (), {"environment": "development"})())
