"""LibreView (LibreLinkUp) CGM integration — the server-pulled inbound connector.

Two levels here (timestamp parsing already lives in test_libreview.py):

* unit — the region guard that defends the interpolated request host against SSRF.
* API  — connect / sync / dedup / error-handling, with the network call mocked so no
  real Abbott traffic happens. Verifies credentials are stored but never returned, and
  that a bad login degrades gracefully (status=error) instead of 500-ing.
"""

from __future__ import annotations

import datetime
import uuid
from types import SimpleNamespace

import pytest

import app.api.integrations as integrations_api
import app.services.libreview as libreview
from app.services.libreview import GlucoseReading, LibreViewError, _host_for_region
from tests.account_acceptance import valid_acceptance
from tests.test_oauth_sync import _creator_user_id


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str) -> str:
    resp = await client.post(
        "/auth/register",
        json={
            "acceptance": valid_acceptance(),
            "email": email,
            "password": "correct horse battery staple",
            "display_name": email.split("@")[0],
            "family_name": "Unit",
            "country": "GB",
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["access_token"]


async def _ctx(client, email: str):
    token = await _register(client, email)
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, unit_id, self_id


_T = datetime.datetime(2024, 3, 1, 9, 0, tzinfo=datetime.UTC)


def _fake_fetch(readings):
    async def _fetch(email, password, region=None, *, patient_id=None, before_request=None):
        return readings, (region or "eu"), (patient_id or "pat-1")

    return _fetch


# --- unit: region guard (SSRF defence-in-depth) --------------------------------


def test_region_guard_allows_simple_token_and_blocks_injection():
    assert _host_for_region(None) == "api.libreview.io"
    assert _host_for_region("eu") == "api-eu.libreview.io"
    assert _host_for_region("us") == "api-us.libreview.io"
    # Anything carrying authority/path separators or odd casing/length is refused, so a
    # value interpolated into the host can't redirect the request elsewhere.
    for bad in ["eu/evil", "eu.attacker.com", "EU", "a", "toolongregionx", "eu:443", "../eu"]:
        with pytest.raises(LibreViewError):
            _host_for_region(bad)


# --- API: connect / sync / dedup / errors --------------------------------------


def test_server_side_pull_is_off_by_default():
    """Pre-launch: the server pull stores users' reusable LibreView passwords and calls an
    unofficial API, so an operator must opt in (DM_LIBREVIEW_ENABLED=true)."""
    from app.config import Settings

    assert Settings.model_fields["libreview_enabled"].default is False


@pytest.fixture(autouse=True)
def _libreview_opted_in(monkeypatch):
    """The API tests below exercise an operator who HAS opted in."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "libreview_enabled", True)


@pytest.mark.asyncio
async def test_connect_stores_readings_and_never_returns_credentials(client, monkeypatch):
    token, unit, self_id = await _ctx(client, "llu-ok@example.com")
    monkeypatch.setattr(
        libreview,
        "fetch_glucose",
        _fake_fetch(
            [
                GlucoseReading(_T, 90.091),
                GlucoseReading(_T + datetime.timedelta(minutes=15), 180.182),
            ]
        ),
    )
    resp = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers=_auth(token),
        json={"member_id": self_id, "email": "cgm@example.com", "password": "s3cret"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "active"
    assert body["reading_count"] == 2
    # Credentials are stored encrypted, never echoed back.
    assert "password" not in body and "email" not in body

    # Original mg/dL is retained; only the server derives canonical mmol/L. (Explicit `start` —
    # the fake readings are dated 2024, older than the 90-day default window.)
    rows = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=blood_glucose"
            "&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert sorted(r["value"] for r in rows) == [90.091, 180.182]
    assert all(r["unit"] == "mg/dL" for r in rows)

    import json

    from sqlalchemy import select

    from app import db
    from app.models.measurement import Measurement
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal

    async with db.SessionLocal() as session:
        async with open_family_cipher(
            session, uuid.UUID(unit), Principal.worker("test"), reason="canonical libreview test"
        ) as cipher:
            stored = list(
                await session.scalars(
                    select(Measurement).where(Measurement.family_id == uuid.UUID(unit))
                )
            )
            assert all(
                row.canonical_status == "ready" and row.canonical_version == 1 for row in stored
            )
            assert sorted(
                json.loads(
                    cipher.decrypt_str(
                        row.canonical_value_ciphertext,
                        context=row.canonical_aad_context("canonical_value_ciphertext"),
                    )
                )["value"]
                for row in stored
            ) == [5, 10]


@pytest.mark.asyncio
async def test_sync_dedups_same_minute_readings(client, monkeypatch):
    token, unit, self_id = await _ctx(client, "llu-dedup@example.com")
    # LibreView returns overlapping points (the "current" reading repeats the last graph
    # point at the same minute); they must collapse to one stored reading.
    monkeypatch.setattr(
        libreview,
        "fetch_glucose",
        _fake_fetch([GlucoseReading(_T, 90.0), GlucoseReading(_T, 95.0)]),
    )
    resp = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers=_auth(token),
        json={"member_id": self_id, "email": "cgm@example.com", "password": "s3cret"},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["reading_count"] == 1
    rows = (
        await client.get(
            f"/families/{unit}/measurements?member_id={self_id}&metric_type=blood_glucose"
            "&start=2024-01-01T00:00:00Z",
            headers=_auth(token),
        )
    ).json()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_bad_login_marks_error_not_500(client, monkeypatch):
    token, unit, self_id = await _ctx(client, "llu-bad@example.com")

    async def _raise(email, password, region=None, *, patient_id=None, before_request=None):
        raise LibreViewError("login failed — check your LibreView email and password")

    monkeypatch.setattr(libreview, "fetch_glucose", _raise)
    resp = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers=_auth(token),
        json={"member_id": self_id, "email": "cgm@example.com", "password": "wrong"},
    )
    # The row is still saved (201) so the user can fix credentials; status reflects the error.
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "error"
    assert body["last_error"]
    assert body["reading_count"] == 0


# --- which followed patient a connection imports (2026-11-07) -----------------
# A LibreLinkUp account lists EVERY patient it follows. Taking the first one filed one child's
# glucose under the other child's record. Twins: Android `LibreLinkUpClientTest.kt`, iOS
# `LibreLinkUpClientTests.swift`.


def test_select_patient_takes_the_only_followed_patient():
    assert libreview.select_patient([{"patientId": "pat-1"}], None) == "pat-1"


def test_select_patient_refuses_to_guess_between_followed_patients():
    with pytest.raises(LibreViewError) as exc:
        libreview.select_patient([{"patientId": "pat-a"}, {"patientId": "pat-b"}], None)
    assert str(exc.value) == libreview.PATIENT_AMBIGUOUS


def test_select_patient_follows_the_pin_whatever_the_list_order():
    patients = [{"patientId": "pat-a"}, {"patientId": "pat-b"}]
    assert libreview.select_patient(patients, "pat-b") == "pat-b"
    assert libreview.select_patient(list(reversed(patients)), "pat-b") == "pat-b"


def test_select_patient_refuses_when_the_pinned_patient_is_no_longer_followed():
    with pytest.raises(LibreViewError) as exc:
        libreview.select_patient([{"patientId": "pat-other"}], "pat-1")
    assert str(exc.value) == libreview.PATIENT_GONE


def test_select_patient_without_a_usable_id_reports_not_following():
    with pytest.raises(LibreViewError) as exc:
        libreview.select_patient(
            [{"patientId": ""}, {"patientId": " "}, {"name": "x"}, "junk"], None
        )
    assert str(exc.value) == libreview.NOT_FOLLOWING


@pytest.mark.asyncio
async def test_connecting_an_account_that_follows_two_patients_imports_nothing(client, monkeypatch):
    token, unit, self_id = await _ctx(client, "llu-two@example.com")

    async def fetch(email, password, region=None, *, patient_id=None, before_request=None):
        libreview.select_patient([{"patientId": "pat-a"}, {"patientId": "pat-b"}], patient_id)
        raise AssertionError("an ambiguous account must not reach the graph")

    monkeypatch.setattr(libreview, "fetch_glucose", fetch)
    resp = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers=_auth(token),
        json={"member_id": self_id, "email": "parent@example.com", "password": "s3cret"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "error"
    assert body["last_error"] == libreview.PATIENT_AMBIGUOUS
    assert body["reading_count"] == 0


@pytest.mark.asyncio
async def test_sync_pins_the_followed_patient_and_never_switches_to_another(client, monkeypatch):
    token, unit, self_id = await _ctx(client, "llu-pin@example.com")
    # What the account follows at each sync: first only A (the connection is for A), then B is
    # added AHEAD of A (the order that used to redirect B's glucose here), then only B.
    follows = [
        [{"patientId": "pat-a"}],
        [{"patientId": "pat-b"}, {"patientId": "pat-a"}],
        [{"patientId": "pat-b"}],
    ]
    pins: list[str | None] = []

    async def fetch(email, password, region=None, *, patient_id=None, before_request=None):
        pins.append(patient_id)
        chosen = libreview.select_patient(follows[len(pins) - 1], patient_id)
        at = _T + datetime.timedelta(minutes=15 * len(pins))
        return [GlucoseReading(at, 90.0)], "eu", chosen

    monkeypatch.setattr(libreview, "fetch_glucose", fetch)
    created = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers=_auth(token),
        json={"member_id": self_id, "email": "parent@example.com", "password": "s3cret"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "active"
    integration_id = created.json()["id"]
    sync_url = f"/families/{unit}/integrations/{integration_id}/sync"

    second = await client.post(sync_url, headers=_auth(token))
    assert second.status_code == 200, second.text
    assert second.json()["status"] == "active"
    assert second.json()["reading_count"] == 2

    third = await client.post(sync_url, headers=_auth(token))
    assert third.status_code == 200, third.text
    assert third.json()["status"] == "error"
    assert third.json()["last_error"] == libreview.PATIENT_GONE
    assert third.json()["reading_count"] == 2
    # The first sync pinned A in the encrypted credentials; every later sync asked for A.
    assert pins == [None, "pat-a", "pat-a"]


@pytest.mark.asyncio
async def test_connect_disabled_on_server_is_404(client, monkeypatch):
    token, unit, self_id = await _ctx(client, "llu-off@example.com")
    monkeypatch.setattr(
        integrations_api, "get_settings", lambda: SimpleNamespace(libreview_enabled=False)
    )
    resp = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers=_auth(token),
        json={"member_id": self_id, "email": "cgm@example.com", "password": "s3cret"},
    )
    assert resp.status_code == 404, resp.text
    assert resp.json()["detail"] == "This connection isn't set up on this server."


@pytest.mark.asyncio
async def test_existing_connection_stays_listed_and_removable(client, monkeypatch):
    """A connection made before the clients dropped their connect forms must stay manageable.

    No client offers a LibreView connect form any more — the pull belongs on the user's own
    device (``tests/test_libreview_client_policy.py``). But the endpoint stays live for API/CLI
    consumers, and anyone who connected while the forms existed still has a REAL server-side sync
    holding their LibreView credentials. That row has to keep appearing in ``GET /integrations``,
    keep syncing, and stay deletable, or removing the UI would strand a running credentialed job
    behind a page that no longer mentions it.

    This is a regression guard, not a red-first test: it pins behaviour the UI change now depends
    on, so a later "the web app doesn't use this any more, delete it" cleanup fails loudly here.
    """
    token, unit, self_id = await _ctx(client, "llu-legacy@example.com")
    monkeypatch.setattr(libreview, "fetch_glucose", _fake_fetch([GlucoseReading(_T, 90.0)]))

    created = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers=_auth(token),
        json={"member_id": self_id, "email": "cgm@example.com", "password": "s3cret"},
    )
    assert created.status_code == 201, created.text
    integration_id = created.json()["id"]

    # It is listed, with every field the Integrations page needs to render + label the row.
    listed = await client.get(f"/families/{unit}/integrations", headers=_auth(token))
    assert listed.status_code == 200, listed.text
    row = next(r for r in listed.json() if r["id"] == integration_id)
    assert row["provider"] == "libreview"
    assert row["member_id"] == self_id
    assert row["member_name"]
    assert row["status"] == "active"
    assert row["reading_count"] == 1
    assert row["last_synced_at"]
    assert "password" not in row and "email" not in row

    # "Sync now" still works for it.
    synced = await client.post(
        f"/families/{unit}/integrations/{integration_id}/sync", headers=_auth(token)
    )
    assert synced.status_code == 200, synced.text
    assert synced.json()["status"] == "active"

    # And it can be switched off from the client that no longer offers connecting.
    removed = await client.delete(
        f"/families/{unit}/integrations/{integration_id}", headers=_auth(token)
    )
    assert removed.status_code == 204, removed.text
    after = await client.get(f"/families/{unit}/integrations", headers=_auth(token))
    assert all(r["id"] != integration_id for r in after.json())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("packed", "empty"),
    [(True, False), (False, False), (True, True)],
    ids=["packed-lookback", "routine", "empty-lookback"],
)
async def test_sync_dedups_packed_glucose_without_extra_unwrap(client, monkeypatch, packed, empty):
    import uuid

    from sqlalchemy import func, select

    import app.db as _db
    from app.models.audit import AuditAction, AuditLog
    from app.models.integration import Integration
    from app.security.principal import Principal
    from tests.test_measurement_compaction import _at, _compact, _counts, _day, _seed_device_days

    token, unit_id, self_id = await _ctx(client, "llu-packed@example.com")
    day = _day(45)
    await _seed_device_days(client, token, unit_id, self_id, days=[day])
    await _compact(unit_id)
    assert await _counts(unit_id) == (0, 1)
    principal = Principal.worker("libreview-chunk-test")
    async with _db.SessionLocal() as s:
        integration = Integration(
            connected_by_user_id=await _creator_user_id(uuid.UUID(unit_id), session=s),
            family_id=uuid.UUID(unit_id),
            member_id=uuid.UUID(self_id),
            provider="libreview",
            status="active",
            credentials_ciphertext=b"",
        )
        s.add(integration)
        await s.flush()
        # An already-pinned connection: the unwrap count below is a steady-state sync's. The
        # first sync of an unpinned connection re-encrypts the credentials once to pin it.
        await libreview.encrypt_credentials(
            s,
            integration,
            {"email": "test@example.com", "password": "secret", "patient_id": "pat-1"},
            Principal.worker("fixture"),
        )
        await s.commit()
        integration_id = integration.id

    recent = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(hours=1)
    readings = [GlucoseReading(recent, 108.0)]
    if packed:
        at = datetime.datetime.fromisoformat(_at(day, 6)) + datetime.timedelta(seconds=20)
        readings.append(GlucoseReading(at, 90.0))
    if empty:
        readings = []
    monkeypatch.setattr(libreview, "fetch_glucose", _fake_fetch(readings))
    async with _db.SessionLocal() as s:
        integration = await s.get(Integration, integration_id)
        from app.services.profile_sync import lock_profile_families

        await lock_profile_families(
            s,
            source_family_ids={integration.family_id},
            acting_user_id=integration.connected_by_user_id,
        )
        integration.status = "error"
        integration.last_error = "previous error"
        created = await libreview.sync_integration(s, integration, principal)
        await s.commit()
        assert integration.status == "active"
        assert integration.last_error is None
        assert integration.last_synced_at is not None
        assert integration.reading_count == created
        unwraps = await s.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == AuditAction.key_unwrap,
                AuditLog.actor_id == principal.actor_id,
            )
        )
    assert created == (0 if empty else 1)
    assert await _counts(unit_id) == (0 if empty else 1, 1)
    # Credentials are read before I/O and rechecked with the current key afterwards;
    # non-empty pulls also open ONE shared measurement boundary.
    assert unwraps == (2 if empty else 3)


@pytest.mark.asyncio
async def test_phone_mgdl_replay_replaces_packed_mmol_minute_without_duplicates(client):
    """Older phones still send mmol/L; new Android/iOS send original 90.091 mg/dL."""
    import json

    from sqlalchemy import select

    from app import db
    from app.models.measurement import Measurement
    from app.security.boundary import open_family_cipher
    from app.security.principal import Principal
    from tests.test_measurement_compaction import (
        _at,
        _compact,
        _counts,
        _day,
        _fetch_all,
        _norm_ts,
        _seed_device_days,
    )

    token, family, member = await _ctx(client, "llu-phone-originals@example.com")
    day = _day(45)
    await _seed_device_days(client, token, family, member, days=[day])
    await _compact(family)
    assert await _counts(family) == (0, 1)
    at = _at(day, 6)
    # First replace packed history directly with the new payload, then replay both
    # installed-app shapes. Every overwrite targets the same minute across units.
    for value, unit in ((90.091, "mg/dL"), (5.0, "mmol/L"), (90.091, "mg/dL"), (90.091, "mg/dL")):
        response = await client.post(
            f"/families/{family}/measurements/batch?report_rejections=true",
            headers=_auth(token),
            json={
                "source": "device",
                "measurements": [
                    {
                        "member_id": member,
                        "metric_type": "blood_glucose",
                        "value": value,
                        "unit": unit,
                        "measured_at": at,
                        "overwrite": True,
                    }
                ],
            },
        )
        assert response.status_code == 201, response.text
        assert response.json()["skipped_invalid"] == 0
        assert len(response.json()["measurements"]) == 1
        rows = await _fetch_all(client, token, family, member)
        assert len(rows) == 30
        minute = [r for r in rows if _norm_ts(r["measured_at"]) == _norm_ts(at)]
        assert len(minute) == 1
        assert (minute[0]["value"], minute[0]["unit"]) == (value, unit)
        async with db.SessionLocal() as session:
            row = await session.scalar(
                select(Measurement).where(Measurement.id == uuid.UUID(minute[0]["id"]))
            )
            assert (row.canonical_unit, row.canonical_status, row.canonical_version) == (
                "mmol/L",
                "ready",
                1,
            )
            async with open_family_cipher(
                session, uuid.UUID(family), Principal.worker("test"), reason="phone replay test"
            ) as cipher:
                canonical = json.loads(
                    cipher.decrypt_str(
                        row.canonical_value_ciphertext,
                        context=row.canonical_aad_context("canonical_value_ciphertext"),
                    )
                )
                assert canonical["value"] == 5


# --- Vendor timestamps and exponents ---------------------------------------------------------


@pytest.mark.asyncio
async def test_sync_drops_a_future_dated_reading(client, monkeypatch):
    """A LibreView reading stamped hours ahead (the device-local ``Timestamp`` fallback
    read as UTC) is not stored; a current one is."""
    now = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    readings = [
        GlucoseReading(now - datetime.timedelta(minutes=10), 101.0),
        GlucoseReading(now + datetime.timedelta(hours=10), 202.0),
    ]
    monkeypatch.setattr(libreview, "fetch_glucose", _fake_fetch(readings))
    token, unit, self_id = await _ctx(client, "llu-future@example.com")
    created = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers=_auth(token),
        json={"member_id": self_id, "email": "cgm@example.com", "password": "s3cret"},
    )
    assert created.status_code == 201, created.text
    stored = await client.get(
        f"/families/{unit}/measurements",
        headers=_auth(token),
        params={"metric_type": "blood_glucose", "start": "1900-01-01T00:00:00Z"},
    )
    assert [r["value"] for r in stored.json()] == [101.0]


def _libre_transport(graph_response):
    import httpx

    seen: list[dict[str, str]] = []

    def handler(request):
        seen.append(dict(request.headers))
        if request.url.path.endswith("/auth/login"):
            return httpx.Response(
                200, json={"data": {"authTicket": {"token": "t"}, "user": {"id": "u"}}}
            )
        if request.url.path.endswith("/graph"):
            return graph_response
        return httpx.Response(200, json={"data": [{"patientId": "pat-1"}]})

    return handler, seen


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["oversized", "gzip", "duplicate_keys"])
async def test_fetch_glucose_bounds_every_vendor_body(monkeypatch, problem):
    """LibreLinkUp is asked for identity encoding, and a body over 1 MiB, a compressed
    body or ambiguous JSON is refused as a LibreViewError instead of being buffered/parsed."""
    import httpx

    if problem == "oversized":
        body = b'{"data": {"graphData": [' + b'{"x": 1},' * 200_000 + b'{"x": 1}]}}'
        graph = httpx.Response(200, content=body, headers={"content-type": "application/json"})
    elif problem == "gzip":
        graph = httpx.Response(200, content=b"\x1f\x8b", headers={"content-encoding": "gzip"})
    else:
        graph = httpx.Response(200, content=b'{"data": {}, "data": {}}')
    handler, seen = _libre_transport(graph)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    with pytest.raises(LibreViewError, match="could not read"):
        await libreview.fetch_glucose("a@example.com", "pw")
    assert seen and all(h.get("accept-encoding") == "identity" for h in seen)


@pytest.mark.asyncio
async def test_fetch_glucose_reads_a_bounded_graph(monkeypatch):
    import httpx

    point = {"FactoryTimestamp": "3/1/2024 9:00:00 AM", "ValueInMgPerDl": 99}
    handler, _ = _libre_transport(
        httpx.Response(200, json={"data": {"graphData": [point], "connection": {}}})
    )
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    readings, _, patient = await libreview.fetch_glucose("a@example.com", "pw")
    assert patient == "pat-1" and [r.value_mgdl for r in readings] == [99.0]


@pytest.mark.parametrize(
    "body, expected",
    [
        ({"status": 920, "data": {"minimumVersion": "4.16.0"}}, "4.16.0"),
        ({"status": 920, "data": {"minimumVersion": "4.16.0\r\nx-injected: 1"}}, None),
        ({"status": 920, "data": {"minimumVersion": 4}}, None),
        ({"status": 920, "data": "4.16.0"}, None),
        ({"status": 920, "data": ["4.16.0"]}, None),
        ({"status": 0, "data": {"minimumVersion": "4.16.0"}}, None),
    ],
)
def test_only_a_plain_dotted_minimum_version_is_adopted(body, expected):
    assert libreview._min_version(body) == expected


@pytest.mark.asyncio
async def test_fetch_glucose_escapes_the_patient_id_and_drops_non_finite_values(monkeypatch):
    import httpx

    graphs: list[str] = []
    ts = "3/1/2024 9:00:00 AM"
    graph = httpx.Response(
        200,
        json={
            "data": {
                "graphData": [
                    {"FactoryTimestamp": ts, "ValueInMgPerDl": "NaN"},
                    {"FactoryTimestamp": ts, "ValueInMgPerDl": "inf"},
                    {"FactoryTimestamp": ts, "ValueInMgPerDl": "high"},
                    {"FactoryTimestamp": ts, "ValueInMgPerDl": 101},
                    "not a point",
                ],
                "connection": {"glucoseMeasurement": "not a point"},
            }
        },
    )

    def handler(request):
        if request.url.path.endswith("/auth/login"):
            return httpx.Response(
                200, json={"data": {"authTicket": {"token": "t"}, "user": {"id": "u"}}}
            )
        if request.url.raw_path.endswith(b"/graph"):
            graphs.append(request.url.raw_path.decode())
            return graph
        return httpx.Response(200, json={"data": [{"patientId": "../../x"}]})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    readings, _, _ = await libreview.fetch_glucose("a@example.com", "pw")
    assert graphs == ["/llu/connections/..%2F..%2Fx/graph"]
    assert [r.value_mgdl for r in readings] == [101.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("odd", [True, False])
async def test_sync_skips_and_counts_odd_points_and_stores_the_rest(
    client, monkeypatch, caplog, odd
):
    """Points LibreView sends with no number, an impossible value or a future time are left
    out and counted by reason; the others are stored and the connection stays healthy."""
    import httpx

    now = datetime.datetime.now(datetime.UTC).replace(microsecond=0)

    def point(minutes, value):
        stamp = (now + datetime.timedelta(minutes=minutes)).strftime("%m/%d/%Y %I:%M:%S %p")
        return {"FactoryTimestamp": stamp, "ValueInMgPerDl": value}

    points = [point(-30, 100), point(-20, 101), point(-10, 102)]
    if odd:
        points[1:1] = [
            point(-25, "high"),
            {"FactoryTimestamp": 5, "ValueInMgPerDl": 99},
            point(-20, 99999),  # the same minute as a good point, and never in its place
            point(600, 103),
            point(660, 104),
        ]
    graph = httpx.Response(200, json={"data": {"graphData": points, "connection": {}}})
    handler, _ = _libre_transport(graph)
    fetch = libreview.fetch_glucose
    real_client = httpx.AsyncClient

    async def mocked_fetch(*args, **kwargs):
        with monkeypatch.context() as patch:
            patch.setattr(
                httpx,
                "AsyncClient",
                lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
            )
            return await fetch(*args, **kwargs)

    monkeypatch.setattr(libreview, "fetch_glucose", mocked_fetch)
    token, unit, self_id = await _ctx(client, f"llu-odd-{odd}@example.com".lower())
    created = await client.post(
        f"/families/{unit}/integrations/libreview",
        headers=_auth(token),
        json={"member_id": self_id, "email": "cgm@example.com", "password": "s3cret"},
    )
    assert created.status_code == 201, created.text
    assert (created.json()["status"], created.json()["last_error"]) == ("active", None)
    stored = await client.get(
        f"/families/{unit}/measurements",
        headers=_auth(token),
        params={"metric_type": "blood_glucose", "start": "1900-01-01T00:00:00Z"},
    )
    assert sorted(r["value"] for r in stored.json()) == [100.0, 101.0, 102.0]
    skips = [m for r in caplog.records if "skipped" in (m := r.getMessage())]
    assert skips == (
        [
            "libreview: skipped 2 malformed reading(s)",
            "libreview: skipped 2 future-dated reading(s)",
            "libreview: skipped 1 out-of-range reading(s)",
        ]
        if odd
        else []
    )
