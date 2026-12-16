"""Synced measurement unit-system preference: PATCH /me persists it and /me returns it, so it
follows the user across devices (unlike the old device-local pref). Default is null = metric."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app import db
from app.models.user import User
from app.schemas import MeResponse, ProfileUpdate
from tests.account_acceptance import valid_acceptance


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    r = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": "U",
            "family_name": "U",
            "country": "GB",
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["access_token"]


@pytest.mark.asyncio
async def test_unit_system_defaults_null_then_persists(client):
    token = await _register(client, "units@example.com")
    me = (await client.get("/me", headers=_auth(token))).json()
    assert me["unit_system"] is None  # null = metric default

    r = await client.patch("/me", json={"unit_system": "imperial"}, headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["unit_system"] == "imperial"

    # A fresh /me (i.e. another device loading the session) sees the synced value.
    me2 = (await client.get("/me", headers=_auth(token))).json()
    assert me2["unit_system"] == "imperial"


@pytest.mark.asyncio
@pytest.mark.parametrize("zone", ["Asia/Kathmandu", "Asia/Katmandu"])
async def test_timezone_picker_alias_is_trimmed_and_preserved(client, zone):
    # Twin: web/e2e/tests/settings-timezone.ts. Intl may offer either IANA alias.
    token = await _register(client, "timezone-alias@example.com")
    response = await client.patch("/me", json={"timezone": f" {zone} "}, headers=_auth(token))
    assert response.status_code == 200, response.text
    assert response.json()["timezone"] == zone
    reread = await client.get("/me", headers=_auth(token))
    assert reread.status_code == 200, reread.text
    assert reread.json()["timezone"] == zone


@pytest.mark.asyncio
async def test_unit_system_rejects_invalid(client):
    token = await _register(client, "units2@example.com")
    r = await client.patch("/me", json={"unit_system": "furlongs"}, headers=_auth(token))
    assert r.status_code == 422  # Literal["metric","imperial"] enforced


@pytest.mark.asyncio
async def test_unit_system_untouched_when_other_fields_patched(client):
    token = await _register(client, "units3@example.com")
    await client.patch("/me", json={"unit_system": "imperial"}, headers=_auth(token))
    # A profile edit that doesn't send unit_system must not clear it.
    await client.patch("/me", json={"display_name": "Renamed"}, headers=_auth(token))
    me = (await client.get("/me", headers=_auth(token))).json()
    assert me["unit_system"] == "imperial"
    assert me["display_name"] == "Renamed"


@pytest.mark.asyncio
async def test_hidden_features_default_persist_and_replace(client):
    """User-hidden nav features: default [], PATCH replaces the whole list (deduped) and
    another device's /me sees the synced value; [] un-hides everything."""
    token = await _register(client, "hidden@example.com")
    me = (await client.get("/me", headers=_auth(token))).json()
    assert me["hidden_features"] == []  # nothing hidden by default

    r = await client.patch(
        "/me", json={"hidden_features": ["cycle", "cycle", "pregnancy"]}, headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    assert r.json()["hidden_features"] == ["cycle", "pregnancy"]  # deduped, order preserved

    # A fresh /me (another device) sees the synced list.
    me2 = (await client.get("/me", headers=_auth(token))).json()
    assert me2["hidden_features"] == ["cycle", "pregnancy"]

    # An unrelated profile edit must not clear the list.
    await client.patch("/me", json={"display_name": "R"}, headers=_auth(token))
    me3 = (await client.get("/me", headers=_auth(token))).json()
    assert me3["hidden_features"] == ["cycle", "pregnancy"]

    # [] un-hides everything.
    r = await client.patch("/me", json={"hidden_features": []}, headers=_auth(token))
    assert r.json()["hidden_features"] == []


@pytest.mark.asyncio
async def test_account_format_persists_and_old_patch_preserves_it(client):
    token = await _register(client, "format-owner@example.com")
    headers = _auth(token)
    initial = (await client.get("/me", headers=headers)).json()
    assert (initial["date_style"], initial["time_style"]) == ("auto", "auto")
    response = await client.patch(
        "/me", json={"date_style": "dmy", "time_style": "h12"}, headers=headers
    )
    assert response.status_code == 200, response.text
    assert (response.json()["date_style"], response.json()["time_style"]) == ("dmy", "h12")
    old_patch = await client.patch("/me", json={"unit_system": "imperial"}, headers=headers)
    assert old_patch.status_code == 200, old_patch.text
    fresh = (await client.get("/me", headers=headers)).json()
    assert (fresh["date_style"], fresh["time_style"], fresh["unit_system"]) == (
        "dmy",
        "h12",
        "imperial",
    )
    cleared = await client.patch("/me", json={"date_style": None}, headers=headers)
    assert cleared.status_code == 200, cleared.text
    assert (cleared.json()["date_style"], cleared.json()["time_style"]) == (None, "h12")
    cleared = await client.patch("/me", json={"time_style": None}, headers=headers)
    assert (cleared.json()["date_style"], cleared.json()["time_style"]) == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        {"date_style": "DMY"},
        {"date_style": ""},
        {"date_style": "device"},
        {"date_style": 12},
        {"time_style": "12h"},
        {"time_style": "h23"},
        {"time_style": 12},
        {"time_style": False},
    ],
)
async def test_account_format_invalid_enum_does_not_mutate_or_publish(client, monkeypatch, body):
    from unittest.mock import AsyncMock

    token = await _register(client, "format-invalid@example.com")
    headers = _auth(token)
    before = (await client.get("/me", headers=headers)).json()
    publish = AsyncMock()
    monkeypatch.setattr("app.api.users.publish_user_change", publish)
    response = await client.patch("/me", json={"country": "US", **body}, headers=headers)
    assert response.status_code == 422, response.text
    issue = response.json()["detail"][0]
    assert issue["type"] == "literal_error"  # stable validation code; never session rejection
    assert issue["loc"] == ["body", next(iter(body))]
    assert "input" not in issue
    assert (await client.get("/me", headers=headers)).json() == before
    publish.assert_not_awaited()


@pytest.mark.parametrize("date_style", [None, "auto", "dmy", "mdy", "ymd", "long"])
@pytest.mark.parametrize("time_style", [None, "auto", "h12", "h24"])
def test_account_format_schema_accepts_each_independent_style(date_style, time_style):
    prefs = {"date_style": date_style, "time_style": time_style}
    request = ProfileUpdate.model_validate(prefs)
    assert request.model_dump(include=set(prefs)) == prefs
    response = MeResponse.model_validate(
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "email": "format@example.com",
            "email_status": "unchecked",
            "display_name": "Format",
            "units": [],
            **prefs,
        }
    )
    assert response.model_dump(include=set(prefs)) == prefs


def test_account_format_old_models_leave_styles_absent_or_null():
    request = ProfileUpdate.model_validate({"unit_system": "imperial"})
    assert request.model_dump(exclude_unset=True) == {"unit_system": "imperial"}
    me = MeResponse.model_validate(
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "email": "old@example.com",
            "email_status": "unchecked",
            "display_name": "Old",
            "units": [],
        }
    )
    assert me.date_style is me.time_style is None


@pytest.mark.parametrize("field", ["date_style", "time_style"])
def test_account_format_response_rejects_corrupt_style(field):
    with pytest.raises(ValidationError):
        MeResponse.model_validate(
            {
                "id": "00000000-0000-0000-0000-000000000001",
                "email": "old@example.com",
                "email_status": "unchecked",
                "display_name": "Old",
                "units": [],
                field: "device",
            }
        )


@pytest.mark.asyncio
async def test_account_format_legacy_nulls_and_menu_bytes_survive_old_patch(client):
    token = await _register(client, "format-legacy@example.com")
    headers = _auth(token)
    async with db.SessionLocal() as session:
        await session.execute(
            text("""UPDATE users SET date_style = NULL, time_style = NULL,
            hidden_features = '[ "cycle", "nutrition" ]',
            onboarding = '{ "welcome" : "done", "nutrition" : "skipped" }'""")
        )
        await session.commit()
        before = (
            await session.execute(text("SELECT hidden_features, onboarding FROM users"))
        ).one()
    patched = await client.patch("/me", json={"timezone": "Asia/Kathmandu"}, headers=headers)
    assert patched.status_code == 200, patched.text
    me = (await client.get("/me", headers=headers)).json()
    assert (me["date_style"], me["time_style"]) == (None, None)
    assert me["hidden_features"] == ["cycle", "nutrition"]
    assert me["onboarding"] == {"welcome": "done", "nutrition": "skipped"}
    async with db.SessionLocal() as session:
        assert (
            await session.execute(text("SELECT hidden_features, onboarding FROM users"))
        ).one() == before


@pytest.mark.asyncio
async def test_account_format_is_scoped_to_the_authenticated_user(client):
    owner = await _register(client, "format-first@example.com")
    other = await _register(client, "format-second@example.com")
    response = await client.patch(
        "/me", json={"date_style": "ymd", "time_style": "h24"}, headers=_auth(owner)
    )
    assert response.status_code == 200, response.text
    first = (await client.get("/me", headers=_auth(owner))).json()
    second = (await client.get("/me", headers=_auth(other))).json()
    assert (first["date_style"], first["time_style"]) == ("ymd", "h24")
    assert (second["date_style"], second["time_style"]) == ("auto", "auto")


@pytest.mark.asyncio
async def test_account_format_profile_event_observes_committed_styles(client, monkeypatch):
    token = await _register(client, "format-publish@example.com")
    committed = []
    observed = []

    def after_commit(session):
        committed.append(True)

    async def publish(redis, user_id, resource):
        assert committed  # separate SQLite sessions share a connection; also prove commit order
        async with db.SessionLocal() as session:
            user = await session.get(User, user_id)
            observed.append((resource, user.date_style, user.time_style))

    event.listen(Session, "after_commit", after_commit)
    monkeypatch.setattr("app.api.users.publish_user_change", publish)
    try:
        response = await client.patch(
            "/me", json={"date_style": "long", "time_style": "h12"}, headers=_auth(token)
        )
    finally:
        event.remove(Session, "after_commit", after_commit)
    assert response.status_code == 200, response.text
    assert observed == [("profile", "long", "h12")]


@pytest.mark.asyncio
async def test_account_format_rollback_does_not_publish(client, monkeypatch):
    from unittest.mock import AsyncMock

    token = await _register(client, "format-rollback@example.com")
    publish = AsyncMock()

    async def failed_commit(session):
        await session.flush()
        raise RuntimeError("synthetic commit failure")

    with monkeypatch.context() as patch:
        patch.setattr("app.api.users.publish_user_change", publish)
        patch.setattr(AsyncSession, "commit", failed_commit)
        response = await client.patch("/me", json={"date_style": "long"}, headers=_auth(token))
        assert response.status_code == 500
    publish.assert_not_awaited()
    async with db.SessionLocal() as session:
        user = (await session.execute(select(User))).scalar_one()
        assert (user.date_style, user.time_style) == ("auto", "auto")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "backend,host,expected",
    [("console", "", False), ("smtp", " ", False), ("smtp", "smtp.example.test", True)],
)
async def test_me_says_whether_this_instance_really_sends_email(
    client, monkeypatch, backend, host, expected
):
    """Clients word invite copy from this, instead of hedging "we'll email it if we can"."""
    from app.config import get_settings

    # Register on the default (console) sender first: signing up must not try a real relay.
    token = await _register(client, f"mailcfg-{backend}-{expected}@example.com")
    settings = get_settings()
    monkeypatch.setattr(settings, "email_backend", backend)
    monkeypatch.setattr(settings, "smtp_host", host)
    me = await client.get("/me", headers=_auth(token))
    assert me.status_code == 200, me.text
    assert me.json()["email_configured"] is expected
