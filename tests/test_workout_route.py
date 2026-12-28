"""GPS route on cardio workouts: create-with-track, lazy route fetch, server-computed
Tier-0 summary (distance/elevation/moving-time/breaks), GPX import, and portable round-trip."""

from __future__ import annotations

import pytest

from tests.account_acceptance import valid_acceptance
from tests.recent_auth_cases import proof_headers
from tests.upload_harness import pg_upload_harness as pg_upload_harness
from tests.upload_harness import sqlite_queued_upload_harness as sqlite_queued_upload_harness


@pytest.mark.security_foundation
async def test_route_queue_releases_connection_and_upload_reads(sqlite_queued_upload_harness):
    harness = sqlite_queued_upload_harness
    pending = await harness.queue_upload("route")
    assert pending.connection_balance == 0
    assert not pending.session_in_transaction
    assert pending.read_calls == 0
    assert (await harness.unrelated_request()).status_code == 200
    assert (await pending.finish()).status_code == 201
    assert harness.broker.state.scheduler.snapshot().active == 0


async def _queued_route_cut(harness, change, status):
    from sqlalchemy import func, select

    from app.models.exercise import WorkoutSession
    from app.models.feature_flag import FeatureFlag

    pending = await harness.queue_upload("route")
    assert pending.connection_balance == 0 and not pending.session_in_transaction
    assert pending.read_calls == 0
    assert (await harness.unrelated_request()).status_code == 200
    if harness.pg_race is not None:
        from sqlalchemy import text

        async with harness.pg_race.observer() as observer:
            idle = (
                await observer.execute(
                    text(
                        "SELECT pid, application_name, left(query, 200) FROM pg_stat_activity"
                        " WHERE datname = current_database() AND state = 'idle in transaction'"
                        " AND pid <> pg_backend_pid()"
                    )
                )
            ).all()
            # Name each held connection's last statement, so a failure says who holds it.
            assert idle == [], [tuple(row) for row in idle]
    if change == "feature_off":
        async with harness.sessions() as writer:
            row = await writer.scalar(select(FeatureFlag).where(FeatureFlag.key == "exercise"))
            if row is None:
                writer.add(
                    FeatureFlag(
                        key="exercise",
                        description="synthetic",
                        default_enabled=True,
                        rules={"deny": {"families": [str(harness.family_id)]}},
                    )
                )
            else:
                row.rules = {"deny": {"families": [str(harness.family_id)]}}
            await writer.commit()
    else:
        await harness.revoke_authority("session", change)
    response = await pending.finish()
    assert response.status_code == status, response.text
    async with harness.sessions() as observer:
        assert (
            await observer.scalar(
                select(func.count())
                .select_from(WorkoutSession)
                .where(WorkoutSession.family_id == harness.family_id)
            )
            == 0
        )
    assert harness.broker.state.scheduler.snapshot().active == 0


_ROUTE_CUTS = [
    ("token_version", 401),
    ("device_revoked", 401),
    ("membership_removed", 403),
    ("role_downgraded", 403),
    ("member_family_changed", 404),
    ("member_deleted", 404),
    ("member_removed", 404),
    ("feature_off", 404),
]


@pytest.mark.security_foundation
@pytest.mark.parametrize("change,status", _ROUTE_CUTS)
async def test_route_queue_rechecks_authority_host(sqlite_queued_upload_harness, change, status):
    await _queued_route_cut(sqlite_queued_upload_harness, change, status)


@pytest.mark.pg_race
@pytest.mark.security_foundation
@pytest.mark.parametrize("change,status", _ROUTE_CUTS)
async def test_route_queue_rechecks_authority(pg_upload_harness, change, status):
    await _queued_route_cut(pg_upload_harness, change, status)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str) -> tuple[str, str, str]:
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
    token = resp.json()["access_token"]
    unit_id = (await client.get("/me", headers=_auth(token))).json()["units"][0]["id"]
    members = (await client.get(f"/families/{unit_id}/members", headers=_auth(token))).json()
    member_id = next((m["id"] for m in members if m.get("is_self")), members[0]["id"])
    return token, unit_id, member_id


# ~100m north per +0.0009° latitude. Points 2→3 are stationary for 30s (one break).
_ROUTE = [
    {"lat": 51.5000, "lng": -0.1000, "ele": 10, "t": 1000},
    {"lat": 51.5009, "lng": -0.1000, "ele": 15, "t": 1060},
    {"lat": 51.5009, "lng": -0.1000, "ele": 15, "t": 1090},
    {"lat": 51.5018, "lng": -0.1000, "ele": 12, "t": 1150},
]

_GPX = b"""<?xml version="1.0"?>
<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
 <trk><name>Morning Run</name><type>running</type><trkseg>
  <trkpt lat="51.5000" lon="-0.1000"><ele>10</ele><time>2024-01-01T08:00:00Z</time></trkpt>
  <trkpt lat="51.5009" lon="-0.1000"><ele>15</ele><time>2024-01-01T08:01:00Z</time></trkpt>
  <trkpt lat="51.5018" lon="-0.1000"><ele>12</ele><time>2024-01-01T08:02:00Z</time></trkpt>
 </trkseg></trk>
</gpx>"""


@pytest.mark.parametrize(
    "case,size", [("route_depth", 64), ("route_text", 1024**2), ("route_point_flood", 100_000)]
)
def test_route_xml_exact_limits(case, size):
    from app.services.route_import import parse_route_file
    from tests.route_fixtures import route_input

    route = parse_route_file("opaque", route_input(case, size))
    assert (route is None) == (case == "route_point_flood")


def test_route_golden_gpx_tcx_fit():
    from app.services.route_import import parse_route_file

    gpx = parse_route_file("opaque", _GPX)
    assert gpx["title"] == "Morning Run"
    assert gpx["started_at"] == "2024-01-01T08:00:00+00:00"
    assert gpx["ended_at"] == "2024-01-01T08:02:00+00:00"
    assert gpx["points"][0] == {"lat": 51.5, "lng": -0.1, "ele": 10.0, "t": 1704096000.0}
    tcx = b'<TrainingCenterDatabase><Activity Sport="Biking"><Trackpoint><Time>2024-01-01T08:00:00Z</Time><Position><LatitudeDegrees>51.5</LatitudeDegrees><LongitudeDegrees>-0.1</LongitudeDegrees></Position><HeartRateBpm><Value>120</Value></HeartRateBpm><Cadence>80</Cadence></Trackpoint></Activity></TrainingCenterDatabase>'
    parsed = parse_route_file("unhelpful.fit", tcx)
    assert parsed["activity_type"] == "cycling"
    assert parsed["points"] == [{"lat": 51.5, "lng": -0.1, "t": 1704096000.0, "hr": 120, "cad": 80}]
    fit = parse_route_file("unhelpful.xml", _fixture("sample.fit"))
    assert fit["activity_type"] == "running" and fit["performed_on"] == "2026-07-01"
    assert len(fit["points"]) == 20
    assert fit["points"][0]["lat"] == 51.442
    assert fit["points"][0]["hr"] == 120


def test_route_fit_first_nonempty_sport_and_hr_merge_golden():
    from app.services.route_import import parse_route_file
    from tests.route_fixtures import fit_golden

    parsed = parse_route_file("opaque", fit_golden())
    assert parsed["activity_type"] == "running"
    # The SDK carries each previous sample at .25/.5/.75 s before averaging.
    assert [p["hr"] for p in parsed["points"]] == [120, 123, 133]


def test_route_fit_developer_metadata_survives_bounded_store():
    import io

    from garmin_fit_sdk import Stream

    from app.services.route_import import _BoundedFitDecoder, parse_route_file
    from tests.route_fixtures import fit_developer_golden

    data = fit_developer_golden()
    decoder = _BoundedFitDecoder(Stream.from_bytes_io(io.BytesIO(data)))
    messages, errors = decoder.read()
    assert not errors
    assert messages["record_mesgs"][0]["developer_fields"] == {0: 77}
    parsed = parse_route_file("opaque", data)
    assert len(parsed["points"]) == 1
    assert parsed["points"][0]["lat"] == 45.0


def test_route_fit_hr_merge_avoids_sdk_bulk_expansion(monkeypatch):
    from garmin_fit_sdk import hr_mesg_utils

    from app.services.route_import import parse_route_file
    from tests.route_fixtures import fit_golden

    def forbidden(*args):
        raise AssertionError("unbounded expanded HR list")

    monkeypatch.setattr(hr_mesg_utils, "expand_heart_rates", forbidden)
    parsed = parse_route_file("opaque", fit_golden())
    assert parsed is not None
    assert [p["hr"] for p in parsed["points"]] == [120, 123, 133]


def test_route_fit_sdk_reset_and_pre_listener_developer_admission():
    import io

    from garmin_fit_sdk import Stream

    from app.services.route_import import _BoundedFitDecoder
    from tests.route_fixtures import route_input

    decoder = _BoundedFitDecoder(
        Stream.from_bytes_io(io.BytesIO(route_input("route_fit_definition_flood", 100_001)))
    )
    messages, errors = decoder.read()
    assert errors and decoder.budget.exceeded
    assert sum(len(v["fields"]) for v in decoder._developer_data_defs.values()) == 99_998
    assert sum(len(v) for v in messages.values()) == 0


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-be", "utf-16-le"])
def test_route_xml_encodings_extensions_and_finite_optional_streams(encoding):
    from app.services.route_import import parse_route_file

    declaration = "utf-16" if encoding.startswith("utf-16") else encoding
    text = (
        '<?xml version="1.0" encoding="'
        + declaration
        + '"?><gpx xmlns:e="urn:vendor"><name>Café</name><trkpt lat="51.5" lon="-0.1"><extensions><e:hr>Infinity</e:hr><e:cad>80</e:cad></extensions><ele>NaN</ele></trkpt></gpx>'
    )
    parsed = parse_route_file("opaque", text.encode(encoding))
    assert parsed["title"] == "Café"
    assert parsed["points"] == [{"lat": 51.5, "lng": -0.1, "cad": 80}]


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"not XML",
        b"<gpx>",
        b"<!DOCTYPE gpx><gpx/>",
        b'<!DOCTYPE gpx [<!ENTITY x "x">]><gpx>&x;</gpx>',
    ],
)
def test_route_xml_malformed_is_no_route(payload):
    from app.services.route_import import parse_route_file

    assert parse_route_file("opaque", payload) is None


def test_route_xml_stylesheet_encoding_does_not_select_document_decoder():
    from app.services.route_import import parse_route_file

    raw = b'<?xml-stylesheet encoding="utf-16"?><gpx><name>Caf\xc3\xa9</name><trkpt lat="1" lon="2"/></gpx>'
    parsed = parse_route_file("opaque", raw)
    assert parsed is not None and parsed["title"] == "Café"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
@pytest.mark.parametrize("chunk_size", [1, 3, 4096])
def test_route_xml_chunks_keep_lexical_and_character_state(encoding, chunk_size):
    from app.services.parser_limits import parse_xml_chunks
    from app.services.route_import import _RouteTarget

    raw = (
        '<?xml version="1.0" encoding="'
        + encoding
        + '"?><gpx a="x &gt; y"><!-- > &#x --><name><![CDATA[Café >]]></name><trkpt lat="1" lon="2"><extensions><hr>1<![CDATA[20]]></hr></extensions></trkpt></gpx>'
    ).encode(encoding)
    target = _RouteTarget()
    parse_xml_chunks((raw[i : i + chunk_size] for i in range(0, len(raw), chunk_size)), target)
    assert target.name == "Café >"
    assert target.points == [{"lat": 1.0, "lng": 2.0, "hr": 120}]


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "iso-8859-1"])
@pytest.mark.parametrize("chunk_size", [1, 4096])
def test_route_xml_preserves_parser_supported_encoding_admission(encoding, chunk_size):
    from app.services.parser_limits import parse_xml_chunks
    from app.services.route_import import _RouteTarget, parse_route_file

    text = '<gpx><name>Café</name><trkpt lat="1" lon="2"/></gpx>'
    if encoding.startswith("utf-16"):
        text = "\n" + text
    else:
        text = '<?xml version="1.0"' + " " * 1100 + 'encoding="iso-8859-1"?>' + text
    raw = text.encode(encoding)
    route = parse_route_file("opaque", raw)
    assert route is not None and route["title"] == "Café"
    target = _RouteTarget()
    parse_xml_chunks((raw[i : i + chunk_size] for i in range(0, len(raw), chunk_size)), target)
    assert target.name == "Café"


@pytest.mark.security_foundation
async def test_route_queue_cancellation_releases_capacity(sqlite_queued_upload_harness):
    harness = sqlite_queued_upload_harness
    pending = await harness.queue_upload("route")
    assert pending.read_calls == 0 and pending.connection_balance == 0
    await pending.cancel()
    assert harness.broker.state.scheduler.snapshot().pending == 0
    assert harness.broker.state.scheduler.snapshot().active == 0


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    ("size", "status", "code"),
    [(0, 400, "invalid_request"), (1024**2 + 1, 413, "input_limit_exceeded")],
    ids=["empty", "file_limit"],
)
async def test_route_upload_refusal_is_typed_and_atomic(client, monkeypatch, size, status, code):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    token, family, member = await _ctx(client, "route-empty@example.com")
    response = await client.post(
        f"/families/{family}/workout-sessions/import",
        headers=_auth(token),
        data={"member_id": member},
        files={"file": ("opaque", b"x" * size, "application/octet-stream")},
    )
    assert response.status_code == status
    assert response.json() == {
        "detail": {
            "code": code,
            "message": "We could not read this file safely. Try a supported format or a smaller file.",
        }
    }
    assert (
        await client.get(f"/families/{family}/workout-sessions", headers=_auth(token))
    ).json() == []


@pytest.mark.security_foundation
async def test_route_limit_refusal_is_atomic_and_sanitized(client):
    from tests.route_fixtures import route_input

    token, family, member = await _ctx(client, "route-limit@example.com")
    response = await client.post(
        f"/families/{family}/workout-sessions/import",
        headers=_auth(token),
        data={"member_id": member},
        files={
            "file": (
                "PATIENT_SENTINEL.gpx",
                route_input("route_point_flood", 100_001),
                "application/gpx+xml",
            )
        },
    )
    assert response.status_code == 413
    assert response.json() == {
        "detail": {
            "code": "input_limit_exceeded",
            "message": "We could not read this file safely. Try a supported format or a smaller file.",
        }
    }
    assert (
        await client.get(f"/families/{family}/workout-sessions", headers=_auth(token))
    ).json() == []


@pytest.mark.asyncio
async def test_create_workout_with_route_computes_summary(client):
    token, unit, member = await _ctx(client, "route@example.com")
    made = await client.post(
        f"/families/{unit}/workout-sessions",
        json={
            "member_id": member,
            "performed_on": "2024-01-01",
            "activity_type": "running",
            "title": "Park loop",
            "exercises": [],
            "route": _ROUTE,
        },
        headers=_auth(token),
    )
    assert made.status_code == 201, made.text
    body = made.json()
    assert body["has_route"] is True
    assert 150 < body["total_distance_m"] < 280  # ~200m
    assert body["elevation_gain_m"] >= 4  # +5m over the 2m threshold
    assert body["elevation_loss_m"] >= 2  # -3m
    assert body["break_count"] == 1  # the 30s stationary segment
    assert body["moving_seconds"] and body["moving_seconds"] >= 100

    # The list carries the Tier-0 summary but NEVER the coordinates.
    listed = await client.get(
        f"/families/{unit}/workout-sessions?member_id={member}", headers=_auth(token)
    )
    row = listed.json()[0]
    assert row["has_route"] is True
    assert "route" not in row or row.get("route") is None

    # The full track is fetched lazily and round-trips.
    route = await client.get(
        f"/families/{unit}/workout-sessions/{body['id']}/route", headers=_auth(token)
    )
    assert route.status_code == 200
    pts = route.json()["points"]
    assert len(pts) == 4
    assert pts[0]["lat"] == 51.5 and pts[0]["ele"] == 10


@pytest.mark.asyncio
async def test_import_gpx_creates_cardio_session(client):
    token, unit, member = await _ctx(client, "gpx@example.com")
    imp = await client.post(
        f"/families/{unit}/workout-sessions/import",
        data={"member_id": member},
        files={"file": ("run.gpx", _GPX, "application/gpx+xml")},
        headers=_auth(token),
    )
    assert imp.status_code == 201, imp.text
    body = imp.json()
    assert body["has_route"] is True
    assert body["activity_type"] == "running"
    assert body["title"] == "Morning Run"
    assert body["total_distance_m"] > 100
    assert body["performed_on"] == "2024-01-01"

    route = (
        await client.get(
            f"/families/{unit}/workout-sessions/{body['id']}/route", headers=_auth(token)
        )
    ).json()
    assert len(route["points"]) == 3


@pytest.mark.asyncio
async def test_import_fit_creates_cardio_session(client):
    """Garmin .fit (binary) imports like GPX/TCX — sniffed by the '.FIT' header magic."""
    from pathlib import Path

    fit = (Path(__file__).parent / "fixtures" / "sample.fit").read_bytes()
    token, unit, member = await _ctx(client, "fit@example.com")
    imp = await client.post(
        f"/families/{unit}/workout-sessions/import",
        data={"member_id": member},
        # deliberately unhelpful filename/MIME — detection is content-based
        files={"file": ("activity.bin", fit, "application/octet-stream")},
        headers=_auth(token),
    )
    assert imp.status_code == 201, imp.text
    body = imp.json()
    assert body["has_route"] is True
    assert body["activity_type"] == "running"
    assert body["performed_on"] == "2026-07-01"
    assert body["total_distance_m"] > 100

    route = (
        await client.get(
            f"/families/{unit}/workout-sessions/{body['id']}/route", headers=_auth(token)
        )
    ).json()
    assert len(route["points"]) == 20
    p0 = route["points"][0]
    assert abs(p0["lat"] - 51.442) < 1e-4 and abs(p0["lng"] - -0.2734) < 1e-4
    assert p0["ele"] == 30.0 and p0["hr"] == 120


@pytest.mark.asyncio
async def test_bad_route_file_rejected(client):
    token, unit, member = await _ctx(client, "badgpx@example.com")
    imp = await client.post(
        f"/families/{unit}/workout-sessions/import",
        data={"member_id": member},
        files={"file": ("notes.txt", b"just some text", "text/plain")},
        headers=_auth(token),
    )
    assert imp.status_code == 422


# the GPX/TCX parser must reject DTD/entity payloads (defusedxml), not expand them.
_XML_BOMB = b"""<?xml version="1.0"?>
<!DOCTYPE gpx [
  <!ENTITY a "AAAAAAAAAA">
  <!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">
]>
<gpx version="1.1"><trk><trkseg>
 <trkpt lat="51.5" lon="-0.1"><ele>&b;</ele></trkpt>
</trkseg></trk></gpx>"""


@pytest.mark.security_foundation
@pytest.mark.parametrize("root", ["gpx", "TrainingCenterDatabase", "HealthData"])
def test_route_parser_keeps_inert_doctypes_forbidden(root):
    from app.services.route_import import parse_route_file

    data = _GPX.replace(b"<gpx", f"<!DOCTYPE {root}>\n<gpx".encode(), 1)
    assert parse_route_file("route.gpx", data) is None


@pytest.mark.asyncio
async def test_route_import_rejects_xml_with_dtd_entities(client):
    token, unit, member = await _ctx(client, "xmlbomb@example.com")
    imp = await client.post(
        f"/families/{unit}/workout-sessions/import",
        data={"member_id": member},
        files={"file": ("bomb.gpx", _XML_BOMB, "application/gpx+xml")},
        headers=_auth(token),
    )
    # defusedxml forbids the DTD/entities → parse_route_file returns None → 422 (no expansion).
    assert imp.status_code == 422


def _fixture(name: str) -> bytes:
    from pathlib import Path

    return (Path(__file__).parent / "fixtures" / name).read_bytes()


@pytest.mark.asyncio
async def test_import_drops_out_of_range_points(client):
    """A file with sentinel/garbage fixes imports with only the unusable COORDINATES dropped —
    the Tier-0 distance stays plausible (it used to read 23,031 km from three points) and the
    route reads back 200, never the 500 that out-of-range points caused via WorkoutRouteOut."""
    token, unit, member = await _ctx(client, "badcoords@example.com")
    imp = await client.post(
        f"/families/{unit}/workout-sessions/import",
        data={"member_id": member},
        files={"file": ("bad_coords.gpx", _fixture("bad_coords.gpx"), "application/gpx+xml")},
        headers=_auth(token),
    )
    assert imp.status_code == 201, imp.text
    body = imp.json()
    assert body["has_route"] is True
    assert 150 < body["total_distance_m"] < 280  # the three real fixes, ~100m apart each
    assert body["performed_on"] == "2024-02-01"

    route = await client.get(
        f"/families/{unit}/workout-sessions/{body['id']}/route", headers=_auth(token)
    )
    assert route.status_code == 200, route.text
    pts = route.json()["points"]
    assert len(pts) == 3  # the 2 out-of-range coordinates dropped; the bad-hr fix kept
    assert all(-90 <= p["lat"] <= 90 and -180 <= p["lng"] <= 180 for p in pts)
    assert pts[2].get("hr") is None  # ...with only the impossible heart rate cleared


@pytest.mark.asyncio
async def test_import_rejects_file_whose_points_are_all_out_of_range(client):
    """Nothing survives the bounds → "no route found", not an empty unreadable session."""
    token, unit, member = await _ctx(client, "allbadcoords@example.com")
    imp = await client.post(
        f"/families/{unit}/workout-sessions/import",
        data={"member_id": member},
        files={"file": ("all.gpx", _fixture("bad_coords_all.gpx"), "application/gpx+xml")},
        headers=_auth(token),
    )
    assert imp.status_code == 422
    listed = await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))
    assert listed.json() == []  # and no half-made session left behind


@pytest.mark.asyncio
async def test_stored_out_of_range_points_read_back_without_500(client, monkeypatch):
    """A row written BEFORE ingest validated the bounds (simulated by disabling the ingest
    filter) must still render: the read drops the bad fixes instead of 500ing forever."""
    import datetime
    from uuid import UUID

    import app.db as db
    import app.services.exercise as exercise_svc
    import app.services.route_import as route_import
    from app.security.principal import Principal

    token, unit, member = await _ctx(client, "legacyroute@example.com")
    actor = (await client.get("/me", headers=_auth(token))).json()["id"]
    # Only the ingest filter is switched off, and only while the historical row is seeded:
    # ``monkeypatch.undo()`` would also revert the fixtures' own patches (the session settings).
    with monkeypatch.context() as filter_off:
        filter_off.setattr(route_import, "valid_route_points", lambda pts: list(pts))
        filter_off.setattr(exercise_svc, "valid_route_points", lambda pts: list(pts))
        # Seed the historical row directly. A compromised runner result can no longer
        # cross today's validated protocol even when the old ingest filter is disabled.
        parsed = route_import.parse_route_file("opaque", _fixture("bad_coords.gpx"))
        async with db.SessionLocal() as session:
            made = await exercise_svc.create_workout_session(
                session,
                family_id=UUID(unit),
                data={
                    "member_id": UUID(member),
                    "performed_on": datetime.date(2024, 2, 1),
                    "activity_type": "running",
                    "exercises": [],
                    "route": parsed["points"],
                },
                principal=Principal.user(actor),
            )
            await session.commit()
    session_id = made["id"]
    assert made["total_distance_m"] > 1_000_000  # the poisoned Tier-0 summary, as shipped

    route = await client.get(
        f"/families/{unit}/workout-sessions/{session_id}/route", headers=_auth(token)
    )
    assert route.status_code == 200, route.text
    pts = route.json()["points"]
    assert len(pts) == 3
    assert all(-90 <= p["lat"] <= 90 for p in pts)


@pytest.mark.asyncio
async def test_in_range_points_survive_ingest_unchanged(client):
    """Regression guard on the filter itself: a clean track — optional hr/cad streams and all —
    round-trips value-for-value, and its Tier-0 summary is unaffected."""
    token, unit, member = await _ctx(client, "cleanroute@example.com")
    route_in = [
        {"lat": 51.5, "lng": -0.1, "ele": 10, "t": 1000, "hr": 120, "cad": 80},
        {"lat": 51.5009, "lng": -0.1, "ele": 15, "t": 1060, "hr": 141, "cad": 82},
    ]
    made = await client.post(
        f"/families/{unit}/workout-sessions",
        json={
            "member_id": member,
            "performed_on": "2024-01-01",
            "activity_type": "running",
            "exercises": [],
            "route": route_in,
        },
        headers=_auth(token),
    )
    assert made.status_code == 201, made.text
    assert 50 < made.json()["total_distance_m"] < 500

    pts = (
        await client.get(
            f"/families/{unit}/workout-sessions/{made.json()['id']}/route", headers=_auth(token)
        )
    ).json()["points"]
    assert [{k: p[k] for k in ("lat", "lng", "ele", "t", "hr", "cad")} for p in pts] == [
        {"lat": 51.5, "lng": -0.1, "ele": 10.0, "t": 1000.0, "hr": 120, "cad": 80},
        {"lat": 51.5009, "lng": -0.1, "ele": 15.0, "t": 1060.0, "hr": 141, "cad": 82},
    ]


@pytest.mark.asyncio
async def test_route_rides_portable_archive(client):
    token, unit, member = await _ctx(client, "route-arch@example.com")
    await client.post(
        f"/families/{unit}/workout-sessions",
        json={
            "member_id": member,
            "performed_on": "2024-01-01",
            "activity_type": "cycling",
            "exercises": [],
            "route": _ROUTE,
        },
        headers=_auth(token),
    )
    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
    ).content

    t2, u2, _ = await _ctx(client, "route-arch2@example.com")
    imp = await client.post(
        f"/families/{u2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(t2),
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["counts"]["workouts"] == 1

    sessions = (await client.get(f"/families/{u2}/workout-sessions", headers=_auth(t2))).json()
    assert len(sessions) == 1 and sessions[0]["has_route"] is True
    route = (
        await client.get(
            f"/families/{u2}/workout-sessions/{sessions[0]['id']}/route", headers=_auth(t2)
        )
    ).json()
    assert len(route["points"]) == 4  # re-encrypted under the new unit's key, intact


@pytest.mark.asyncio
async def test_glitched_optional_stream_never_drops_the_coordinate(client):
    """A fix with a good coordinate but an impossible altitude AND heart rate is KEPT (those two
    fields cleared) — dropping the whole point would corrupt the very Tier-0 distance the bounds
    filter exists to protect. The glitched fix sits off the straight line, so the summary reads
    ~269m only if it was counted (~200m if it was thrown away with its bad sensors)."""
    token, unit, member = await _ctx(client, "glitchsensors@example.com")
    imp = await client.post(
        f"/families/{unit}/workout-sessions/import",
        data={"member_id": member},
        files={"file": ("sensors.gpx", _fixture("bad_optional_fields.gpx"), "application/gpx+xml")},
        headers=_auth(token),
    )
    assert imp.status_code == 201, imp.text
    body = imp.json()
    assert body["has_route"] is True
    assert 240 < body["total_distance_m"] < 300  # all three fixes counted, not just two

    pts = (
        await client.get(
            f"/families/{unit}/workout-sessions/{body['id']}/route", headers=_auth(token)
        )
    ).json()["points"]
    assert len(pts) == 3
    middle = pts[1]
    assert middle["lat"] == 51.5009 and middle["lng"] == -0.0987  # the coordinate survived
    assert middle.get("ele") is None and middle.get("hr") is None  # only the glitches cleared
    assert middle["t"] is not None  # ...and the untouched fields stayed


@pytest.mark.asyncio
async def test_service_write_path_filters_raw_route_dicts(client):
    """`_apply_route` is the bounds chokepoint for write paths that DON'T go through pydantic
    (file import, connector sync), so hit it directly with raw dicts: the junk
    fix is dropped and the Tier-0 summary stays plausible. Remove the filter and this fails."""
    import datetime
    import uuid

    import app.db as _db
    from app.security.principal import Principal
    from app.services.exercise import create_workout_session

    token, unit, member = await _ctx(client, "rawroute@example.com")
    user_id = (await client.get("/me", headers=_auth(token))).json()["id"]
    async with _db.SessionLocal() as db:
        out = await create_workout_session(
            db,
            family_id=uuid.UUID(unit),
            data={
                "member_id": uuid.UUID(member),
                "performed_on": datetime.date(2024, 4, 1),
                "activity_type": "running",
                "exercises": [],
                "route": [
                    {"lat": 9999.5, "lng": -88888.25, "ele": 999999, "t": 900},
                    {"lat": 51.5, "lng": -0.1, "t": 1000},
                    {"lat": 51.5009, "lng": -0.1, "t": 1060, "hr": 900},
                ],
            },
            principal=Principal.user(user_id),
        )
        await db.commit()
    assert out["has_route"] is True
    assert 50 < out["total_distance_m"] < 280  # NOT the ~23,000 km the junk fix would add

    pts = (
        await client.get(
            f"/families/{unit}/workout-sessions/{out['id']}/route", headers=_auth(token)
        )
    ).json()["points"]
    assert [(p["lat"], p["lng"]) for p in pts] == [(51.5, -0.1), (51.5009, -0.1)]
    assert pts[1].get("hr") is None  # the impossible heart rate cleared, the fix kept


@pytest.mark.asyncio
async def test_archive_import_refuses_a_hand_edited_route(client):
    """An archive is a FILE, so its track is untrusted: a hand-edited data/workouts.json with an
    out-of-range fix and a poisoned total_distance_m must import with the bad fix dropped and the
    Tier-0 summary RECOMPUTED from what survived."""
    import io
    import json
    import zipfile

    token, unit, member = await _ctx(client, "archive-poison@example.com")
    await client.post(
        f"/families/{unit}/workout-sessions",
        json={
            "member_id": member,
            "performed_on": "2024-01-01",
            "activity_type": "cycling",
            "exercises": [],
            "route": _ROUTE,
        },
        headers=_auth(token),
    )
    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
    ).content

    # Poison the exported track exactly as a hand-editor would.
    src = zipfile.ZipFile(io.BytesIO(archive))
    workouts = json.loads(src.read("data/workouts.json"))
    workouts[0]["route"][0] = {"lat": 9999.5, "lng": -88888.25, "ele": 999999, "t": 1000}
    workouts[0]["total_distance_m"] = 23031614.8
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "data/workouts.json":
                data = json.dumps(workouts).encode()
            out.writestr(info.filename, data)

    t2, u2, _ = await _ctx(client, "archive-poison2@example.com")
    imp = await client.post(
        f"/families/{u2}/archive/import",
        files={"file": ("archive.zip", buf.getvalue(), "application/zip")},
        headers=_auth(t2),
    )
    assert imp.status_code == 200, imp.text

    sessions = (await client.get(f"/families/{u2}/workout-sessions", headers=_auth(t2))).json()
    assert len(sessions) == 1 and sessions[0]["has_route"] is True
    assert sessions[0]["total_distance_m"] < 500  # recomputed, not the 23,031 km in the file
    pts = (
        await client.get(
            f"/families/{u2}/workout-sessions/{sessions[0]['id']}/route", headers=_auth(t2)
        )
    ).json()["points"]
    assert len(pts) == 3  # the junk fix dropped, the three real ones kept
    assert all(-90 <= p["lat"] <= 90 and -180 <= p["lng"] <= 180 for p in pts)


async def _export_connector_workout(client, email, **changes):
    """One Oura workout in a fresh unit; returns (archive bytes, data/workouts.json rows)."""
    import io
    import json
    import uuid
    import zipfile
    from dataclasses import replace

    from app import db
    from app.security.principal import Principal
    from app.services.connector_activity import upsert_pulled_workout
    from tests.test_connector_activity import workout

    token, unit, member = await _ctx(client, email)
    async with db.SessionLocal() as session:
        await upsert_pulled_workout(
            session,
            family_id=uuid.UUID(unit),
            member_id=uuid.UUID(member),
            provider="oura",
            workout=replace(replace(workout(), moving_seconds=3000), **changes),
            principal=Principal.worker("archive-test"),
        )
        await session.commit()
    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
    ).content
    rows = json.loads(zipfile.ZipFile(io.BytesIO(archive)).read("data/workouts.json"))
    return archive, rows


async def _import_with(client, email, archive, rows):
    import io
    import json
    import zipfile

    buf = io.BytesIO()
    src = zipfile.ZipFile(io.BytesIO(archive))
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as out:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "data/workouts.json":
                data = json.dumps(rows).encode()
            out.writestr(info.filename, data)
    token, unit, _ = await _ctx(client, email)
    imported = await client.post(
        f"/families/{unit}/archive/import",
        files={"file": ("archive.zip", buf.getvalue(), "application/zip")},
        headers=_auth(token),
    )
    assert imported.status_code == 200, imported.text
    return (await client.get(f"/families/{unit}/workout-sessions", headers=_auth(token))).json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case,edit,expected",
    [
        ("kept", {}, (5000.0, 20.0, 3000)),  # untouched vendor totals survive the round trip
        (
            "capped",
            {
                "total_distance_m": 1_000_000_001.0,
                "elevation_gain_m": 20_001.0,
                "moving_seconds": 3601,
            },
            (None, None, None),
        ),  # beyond the caps / the 1-hour span
        (
            "junk",
            {"total_distance_m": -1, "elevation_gain_m": "20", "moving_seconds": True},
            (None, None, None),
        ),  # not plausible numbers
        (
            "huge",
            {"total_distance_m": 10**400, "elevation_gain_m": 10**400, "moving_seconds": 10**400},
            (None, None, None),
        ),
        (
            "nonfinite",
            {
                "total_distance_m": float("inf"),
                "elevation_gain_m": float("nan"),
                "moving_seconds": float("-inf"),
            },
            (None, None, None),
        ),
        (
            "wrong-types",
            {"total_distance_m": [], "elevation_gain_m": {}, "moving_seconds": "3000"},
            (None, None, None),
        ),
        ("spanless", {"started_at": None, "moving_seconds": 3000}, (5000.0, 20.0, None)),
    ],
)
async def test_archive_import_bounds_connector_vendor_totals(client, case, edit, expected):
    archive, rows = await _export_connector_workout(client, f"vendor-total-{case}@example.com")
    rows[0].update(edit)
    sessions = await _import_with(client, f"vendor-total-{case}-target@example.com", archive, rows)
    assert len(sessions) == 1 and sessions[0]["external_id"] == "oura:1"
    got = sessions[0]
    assert (got["total_distance_m"], got["elevation_gain_m"], got["moving_seconds"]) == expected


@pytest.mark.asyncio
async def test_archive_import_refuses_a_relabelled_connector_total(client):
    """A manual routed workout relabelled as a provider workout cannot plant an implausible
    total: the route recomputation stands."""
    import io
    import json
    import zipfile

    token, unit, member = await _ctx(client, "vendor-relabel@example.com")
    await client.post(
        f"/families/{unit}/workout-sessions",
        headers=_auth(token),
        json={
            "member_id": member,
            "performed_on": "2024-01-01",
            "activity_type": "cycling",
            "exercises": [],
            "route": _ROUTE,
        },
    )
    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, _auth(token), unit)
        )
    ).content
    rows = json.loads(zipfile.ZipFile(io.BytesIO(archive)).read("data/workouts.json"))
    rows[0].update(source="oura", external_id="oura:forged", total_distance_m=23031614.8)
    sessions = await _import_with(client, "vendor-relabel-target@example.com", archive, rows)
    assert sessions[0]["source"] == "oura" and sessions[0]["has_route"] is True
    assert sessions[0]["total_distance_m"] < 500  # recomputed from the route, not 23,031 km


@pytest.mark.asyncio
@pytest.mark.parametrize("vendor_totals", [True, False])
async def test_archive_import_real_capped_connector_route(client, vendor_totals):
    from app.services.route_import import MAX_ROUTE_POINTS

    route = _ROUTE * (MAX_ROUTE_POINTS // len(_ROUTE) + 1)
    totals = (
        {} if vendor_totals else dict(distance_m=None, elevation_gain_m=None, moving_seconds=None)
    )
    archive, rows = await _export_connector_workout(
        client, f"capped-export-{vendor_totals}@example.com", route_points=route, **totals
    )
    assert len(rows[0]["route"]) == MAX_ROUTE_POINTS < len(route)
    assert rows[0]["break_count"] is None and rows[0]["elevation_loss_m"] is None
    sessions = await _import_with(
        client, f"capped-import-{vendor_totals}@example.com", archive, rows
    )
    got = sessions[0]
    expected = (5000.0, 20.0, 3000) if vendor_totals else (None, None, None)
    assert got["has_route"] is True
    assert (got["total_distance_m"], got["elevation_gain_m"], got["moving_seconds"]) == expected
    assert got["elevation_loss_m"] is None and got["break_count"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_totals", [True, False])
async def test_archive_import_edited_overlong_route_with_break_count(client, invalid_totals):
    from app.services.route_import import MAX_ROUTE_POINTS

    archive, rows = await _export_connector_workout(
        client, f"overlong-export-{invalid_totals}@example.com", route_points=_ROUTE
    )
    rows[0].update(
        route=_ROUTE * (MAX_ROUTE_POINTS // len(_ROUTE) + 1),
        break_count=1,
        total_distance_m=10**400 if invalid_totals else None,
        elevation_gain_m="20" if invalid_totals else None,
        moving_seconds=3601 if invalid_totals else None,
    )
    sessions = await _import_with(
        client, f"overlong-import-{invalid_totals}@example.com", archive, rows
    )
    got = sessions[0]
    assert got["has_route"] is True
    assert all(
        got[key] is None
        for key in (
            "total_distance_m",
            "elevation_gain_m",
            "moving_seconds",
            "elevation_loss_m",
            "break_count",
        )
    )


@pytest.mark.asyncio
async def test_archive_import_bad_vendor_totals_keep_surrounding_workouts(client):
    archive, rows = await _export_connector_workout(client, "mixed-totals@example.com")
    rows = [dict(rows[0], external_id=f"oura:{i}") for i in range(3)]
    rows[1].update(total_distance_m=10**400, elevation_gain_m=float("inf"), moving_seconds=[])
    sessions = await _import_with(client, "mixed-totals-target@example.com", archive, rows)
    by_id = {row["external_id"]: row for row in sessions}
    assert set(by_id) == {"oura:0", "oura:1", "oura:2"}
    for identity, expected in (
        ("oura:0", (5000.0, 20.0, 3000)),
        ("oura:1", (None, None, None)),
        ("oura:2", (5000.0, 20.0, 3000)),
    ):
        got = by_id[identity]
        assert (got["total_distance_m"], got["elevation_gain_m"], got["moving_seconds"]) == expected


def _phone_workout(member_id: str, **extra) -> dict:
    return {
        "member_id": member_id,
        "performed_on": "2024-01-02",
        "activity_type": "swimming",
        "started_at": "2024-01-02T08:00:00Z",
        "ended_at": "2024-01-02T09:00:00Z",
        "duration_min": 60,
        "source": "health_app",
        "distance_m": 1500.0,
        "calories": 420.5,
        "external_id": "hc-1",
    } | extra


async def test_phone_workout_keeps_its_totals_and_is_stored_once(client):
    token, unit, member = await _ctx(client, "phone-totals@example.com")
    url, headers = f"/families/{unit}/workout-sessions", _auth(token)
    made = await client.post(url, headers=headers, json=_phone_workout(member))
    assert made.status_code == 201, made.text
    totals = ("total_distance_m", "calories", "external_id")
    assert [made.json()[k] for k in totals] == [1500.0, 420.5, "hc-1"]

    again = await client.post(url, headers=headers, json=_phone_workout(member))
    assert again.status_code == 409
    assert again.json()["detail"] == "this workout is already stored"

    # An edit knows nothing of the totals and must not clear them.
    edit = {"member_id": member, "performed_on": "2024-01-02", "title": "Lengths"}
    edited = await client.put(f"{url}/{made.json()['id']}", headers=headers, json=edit)
    assert edited.status_code == 200, edited.text
    assert [edited.json()[k] for k in totals] == [1500.0, 420.5, "hc-1"]

    archive = (
        await client.get(
            f"/families/{unit}/archive", headers=await proof_headers(client, headers, unit)
        )
    ).content
    t2, u2, _ = await _ctx(client, "phone-totals2@example.com")
    imported = await client.post(
        f"/families/{u2}/archive/import",
        files={"file": ("archive.zip", archive, "application/zip")},
        headers=_auth(t2),
    )
    assert imported.status_code == 200, imported.text
    back = (await client.get(f"/families/{u2}/workout-sessions", headers=_auth(t2))).json()[0]
    assert [back[k] for k in totals] == [1500.0, 420.5, "hc-1"]

    # A track is measured, so its distance wins.
    routed = _phone_workout(member, external_id="hc-2", route=_ROUTE)
    with_route = (await client.post(url, headers=headers, json=routed)).json()
    assert with_route["total_distance_m"] == pytest.approx(200, abs=2)

    # A single fix measures nothing.
    treadmill = _phone_workout(member, external_id="hc-3", route=_ROUTE[:1])
    one_fix = (await client.post(url, headers=headers, json=treadmill)).json()
    assert one_fix["total_distance_m"] == 1500.0


@pytest.mark.parametrize(
    "extra",
    [{"source": "manual"}, {"distance_m": -1}, {"distance_m": 1_000_001}, {"external_id": ""}],
)
async def test_workout_totals_are_refused_outside_the_phone_sync(client, extra):
    token, unit, member = await _ctx(client, "phone-totals-bad@example.com")
    r = await client.post(
        f"/families/{unit}/workout-sessions",
        headers=_auth(token),
        json=_phone_workout(member, **extra),
    )
    assert r.status_code == 422, r.text
