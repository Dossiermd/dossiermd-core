"""Custom measurement names reuse the stored spelling (issue 3, quick-add).

A quick-add reading for a custom metric like "keytones" used to fork into as many
series as there were spellings ("keytones"/"Ketones"/"ketones"), because
``metric_type=other`` readings were keyed by whatever ``custom_metric`` string the
caller sent, byte for byte. That's what made the reported reading look like it
"never showed up" — it landed on its own new series, off to the side of the one the
person was looking at. This suite pins the fix: a later reading whose name matches an
existing series after trim + internal-whitespace-collapse + case-fold reuses that
series's stored spelling instead of forking a new one.

Only TYPED names are folded (source manual/voice, never a mirror). Machine ingest keys its
overwrite/dedup on the exact name it sends, so rewriting that name duplicated every
re-synced reading — the second half of this file pins that it's left alone.
"""

from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import select

from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.security.tno_metadata import is_blinded
from app.services.measurement import (
    decrypt_measurement,
    stored_custom_name,
    write_measurement_value,
)
from tests.account_acceptance import valid_acceptance
from tests.quota_cases import legacy_create_unit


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


async def _log_other(client, token, unit_id, member_id, name: str, **over) -> dict:
    body = {
        "member_id": member_id,
        "metric_type": "other",
        "custom_metric": name,
        "unit": "mmol/L",
        "value": 0.4,
        "measured_at": (
            datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(minutes=1)
        ).isoformat(),
    }
    body.update(over)
    resp = await client.post(f"/families/{unit_id}/measurements", json=body, headers=_auth(token))
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_second_spelling_reuses_the_first(client):
    token, unit_id, self_id = await _ctx(client, "ketones1@example.com")
    first = await _log_other(client, token, unit_id, self_id, "Ketones")
    assert first["custom_metric"] == "Ketones"
    second = await _log_other(client, token, unit_id, self_id, "  ketones ")
    assert second["custom_metric"] == "Ketones"


@pytest.mark.asyncio
async def test_internal_whitespace_collapses_for_comparison_only(client):
    """Comparison collapses "Blood  ketones" (double space) and "blood ketones" (single)
    onto the same key, but the STORED spelling — including the first entry's double
    space — is what every later reading reuses."""
    token, unit_id, self_id = await _ctx(client, "ketones2@example.com")
    first = await _log_other(client, token, unit_id, self_id, "Blood  ketones")
    assert first["custom_metric"] == "Blood  ketones"
    second = await _log_other(client, token, unit_id, self_id, "blood ketones")
    assert second["custom_metric"] == "Blood  ketones"


@pytest.mark.asyncio
async def test_canonicalisation_is_scoped_per_member(client):
    """A different person's series is untouched by another member's spelling —
    canonicalisation reuses history for THIS member only, never the whole family."""
    token, unit_id, self_id = await _ctx(client, "ketones3@example.com")
    await _log_other(client, token, unit_id, self_id, "Ketones")

    other = await client.post(
        f"/families/{unit_id}/members",
        json={"display_name": "Relative"},
        headers=_auth(token),
    )
    assert other.status_code == 201, other.text
    other_id = other.json()["id"]

    reading = await _log_other(client, token, unit_id, other_id, "ketones")
    assert reading["custom_metric"] == "ketones"


@pytest.mark.asyncio
async def test_batch_endpoint_reuses_the_stored_spelling(client):
    """A batch of TYPED readings (source manual) goes through the bulk path and is folded
    the same way. A device batch is not — see the re-sync tests below."""
    token, unit_id, self_id = await _ctx(client, "ketones4@example.com")
    await _log_other(client, token, unit_id, self_id, "Ketones")

    resp = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "manual",
            "measurements": [
                {
                    "member_id": self_id,
                    "metric_type": "other",
                    "custom_metric": "KETONES",
                    "unit": "mmol/L",
                    "value": 0.5,
                    "measured_at": (
                        datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(minutes=1)
                    ).isoformat(),
                }
            ],
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    [stored] = resp.json()
    assert stored["custom_metric"] == "Ketones"


@pytest.mark.asyncio
async def test_standard_metric_is_untouched(client):
    """Canonicalisation only applies to metric_type=other — a standard metric's
    custom_metric stays null, no lookup performed."""
    token, unit_id, self_id = await _ctx(client, "ketones5@example.com")
    resp = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "weight",
            "unit": "kg",
            "value": 70.0,
            "measured_at": (
                datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(minutes=1)
            ).isoformat(),
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["custom_metric"] is None


@pytest.mark.asyncio
async def test_first_ever_name_is_stored_trimmed(client):
    token, unit_id, self_id = await _ctx(client, "ketones6@example.com")
    first = await _log_other(client, token, unit_id, self_id, "  Ketones ")
    assert first["custom_metric"] == "Ketones"


async def _other_rows(member_id: str) -> list[tuple[str | None, uuid.UUID | None]]:
    """(custom_metric, origin_id) of every raw ``other`` row for one person, read straight
    from the database so a duplicate can't hide behind a list endpoint's dedup."""
    import app.db as _db
    from app.models.measurement import Measurement, MetricType

    async with _db.SessionLocal() as s:
        rows = list(
            await s.scalars(
                select(Measurement).where(
                    Measurement.member_id == uuid.UUID(member_id),
                    Measurement.metric_type == MetricType.other,
                )
            )
        )
        if not rows:
            return []
        assert all(is_blinded(row.custom_metric) for row in rows)
        async with open_family_cipher(
            s, rows[0].family_id, Principal.worker("test"), reason="series names"
        ) as cipher:
            for row in rows:
                decrypt_measurement(cipher, row)
            return [(stored_custom_name(row), row.origin_id) for row in rows]


async def _post_synced(client, token, unit_id, member_id, *, via: str, measured_at: str) -> None:
    """One machine-synced reading re-sent with ``overwrite`` — the Health Connect
    incremental re-sync shape (DossierMDRepository.kt sends other/"distance" with
    ``overwrite = incremental`` on every sync)."""
    reading = {
        "member_id": member_id,
        "metric_type": "other",
        "custom_metric": "distance",
        "unit": "m",
        "value": 5000.0,
        "measured_at": measured_at,
        "overwrite": True,
    }
    if via == "batch":
        resp = await client.post(
            f"/families/{unit_id}/measurements/batch",
            json={"source": "health_app", "measurements": [reading]},
            headers=_auth(token),
        )
    else:
        resp = await client.post(
            f"/families/{unit_id}/measurements",
            json={**reading, "source": "device"},
            headers=_auth(token),
        )
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["batch", "single"])
async def test_a_machine_resync_with_overwrite_never_duplicates(client, via):
    """Regression: the endpoints build their overwrite DELETE from the
    name AS SENT. Folding a synced "distance" onto a hand-typed "Distance" series made that
    DELETE miss its own row on every re-sync, so each sync added another copy (3 syncs →
    3 rows). Machine-sent names must be stored exactly as sent."""
    token, unit_id, self_id = await _ctx(client, f"resync-{via}@example.com")
    await _log_other(client, token, unit_id, self_id, "Distance", unit="m", value=1200.0)

    at = (datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(minutes=30)).isoformat()
    for _ in range(3):
        await _post_synced(client, token, unit_id, self_id, via=via, measured_at=at)

    names = sorted(name for name, _ in await _other_rows(self_id))
    assert names == ["Distance", "distance"]  # the typed reading + ONE synced reading


@pytest.mark.asyncio
async def test_one_batch_with_case_variants_and_no_history_lands_in_one_series(client):
    """Drafts are only added to the session after the whole batch is built, so the DB can't
    see "ketones" when "KETONES" is resolved — the per-(member, key) cache is what keeps a
    single batch from splitting itself into several series."""
    token, unit_id, self_id = await _ctx(client, "batchcache@example.com")
    now = datetime.datetime.now(tz=datetime.UTC)
    resp = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "manual",
            "measurements": [
                {
                    "member_id": self_id,
                    "metric_type": "other",
                    "custom_metric": name,
                    "unit": "mmol/L",
                    "value": 0.4,
                    "measured_at": (now - datetime.timedelta(minutes=10 + i)).isoformat(),
                }
                for i, name in enumerate(["ketones", "KETONES", "  Ketones "])
            ],
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    assert {m["custom_metric"] for m in resp.json()} == {"ketones"}


@pytest.mark.asyncio
async def test_history_packed_into_chunks_is_matched_too(client):
    """A person whose only "Ketones" history has been compacted into chunks (no raw rows
    left) still gets a typed "ketones" folded onto it — the lookup reads the chunk table's
    Tier-0 ``custom_metric`` as well as the rows."""
    import app.db as _db
    from app.models.measurement import MeasurementChunk
    from app.services.measurement_compaction import compact_family

    token, unit_id, self_id = await _ctx(client, "packedname@example.com")
    day = datetime.datetime.now(tz=datetime.UTC).date() - datetime.timedelta(days=100)
    readings = [
        {
            "member_id": self_id,
            "metric_type": "other",
            "custom_metric": "Ketones",
            "unit": "mmol/L",
            "value": 0.4 + (i % 5) * 0.1,
            "measured_at": f"{day.isoformat()}T{6 + i // 12:02d}:{(i * 5) % 60:02d}:00Z",
        }
        for i in range(30)
    ]
    resp = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={"source": "device", "measurements": readings},
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text

    now = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(hours=25)
    async with _db.SessionLocal() as s:
        stats = await compact_family(s, uuid.UUID(unit_id), mode="on", now=now)
    assert stats.chunks_written == 1
    assert await _other_rows(self_id) == []  # every "Ketones" reading now lives in a chunk
    async with _db.SessionLocal() as s:
        [packed] = await s.scalars(
            select(MeasurementChunk.custom_metric).where(
                MeasurementChunk.member_id == uuid.UUID(self_id)
            )
        )
        assert is_blinded(packed)

    found = await client.get(f"/families/{unit_id}/search?q=keton", headers=_auth(token))
    assert [h["title"] for h in found.json()["hits"]] == ["Ketones"]

    found = await client.get(f"/families/{unit_id}/search?q=keton", headers=_auth(token))
    assert [h["title"] for h in found.json()["hits"]] == ["Ketones"]

    reading = await _log_other(client, token, unit_id, self_id, "ketones")
    assert reading["custom_metric"] == "Ketones"


@pytest.mark.asyncio
async def test_a_mirror_keeps_its_primarys_spelling(client):
    """A mirrored reading is a copy: preserve its primary's custom name byte for byte."""
    token, unit_a, self_a = await _ctx(client, "mirrorname@example.com")
    await _log_other(client, token, unit_a, self_a, "KETONES")

    second = await legacy_create_unit(
        client,
        "/units",
        json={"name": "Second", "password": "correct horse battery staple"},
        headers=_auth(token),
    )
    assert second.status_code == 201, second.text
    unit_b = second.json()["id"]
    members_b = (await client.get(f"/families/{unit_b}/members", headers=_auth(token))).json()
    self_b = next(m for m in members_b if m["is_self"])["id"]

    primary = await _log_other(client, token, unit_b, self_b, "Ketones")
    assert primary["custom_metric"] == "Ketones"  # unit B has no history of its own

    mirrors = [
        name for name, origin in await _other_rows(self_a) if origin == uuid.UUID(primary["id"])
    ]
    assert mirrors == ["Ketones"]


@pytest.mark.asyncio
async def test_an_exact_spelling_wins_and_several_legacy_spellings_resolve_deterministically(
    client,
):
    """Legacy data can already hold several spellings of one name. A name that IS one of
    them keeps it; any other variant goes to the same one every time (never whichever row
    the query plan happened to return first)."""
    token, unit_id, self_id = await _ctx(client, "legacy@example.com")
    await _log_other(client, token, unit_id, self_id, "Ketones")
    # A device sync stores its own spelling as sent, forking a second series.
    synced = await client.post(
        f"/families/{unit_id}/measurements",
        json={
            "member_id": self_id,
            "metric_type": "other",
            "custom_metric": "ketones",
            "unit": "mmol/L",
            "value": 0.5,
            "source": "device",
        },
        headers=_auth(token),
    )
    assert synced.status_code == 201, synced.text
    assert synced.json()["custom_metric"] == "ketones"

    exact = await _log_other(client, token, unit_id, self_id, "ketones")
    assert exact["custom_metric"] == "ketones"
    for variant in ("KETONES", " kEtOnEs "):
        reading = await _log_other(client, token, unit_id, self_id, variant)
        assert reading["custom_metric"] == "Ketones"  # min() of the stored spellings


async def _overwrite(client, token, unit_id, body: dict, via: str, source: str = "manual"):
    if via == "batch":
        payload = {"source": source, "measurements": [body]}
        path = f"/families/{unit_id}/measurements/batch"
    else:
        payload = {**body, "source": source}
        path = f"/families/{unit_id}/measurements"
    resp = await client.post(path, json=payload, headers=_auth(token))
    assert resp.status_code == 201, resp.text
    return resp.json()[0] if via == "batch" else resp.json()


def _ketones(member_id: str, name: str, value: float, at: str) -> dict:
    return {
        "member_id": member_id,
        "metric_type": "other",
        "custom_metric": name,
        "unit": "mmol/L",
        "value": value,
        "measured_at": at,
        "overwrite": True,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["batch", "single"])
async def test_an_overwrite_with_a_spelling_variant_replaces_the_reading(client, via):
    token, unit_id, self_id = await _ctx(client, f"variant-{via}@example.com")
    at = "2026-06-01T10:00:00Z"
    await _log_other(client, token, unit_id, self_id, "Blood Ketones", measured_at=at)
    stored = await _overwrite(
        client, token, unit_id, _ketones(self_id, " blood  ketones", 0.9, at), via
    )
    assert (stored["custom_metric"], stored["value"]) == ("Blood Ketones", 0.9)
    assert await _other_rows(self_id) == [("Blood Ketones", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["batch", "single"])
async def test_an_overwrite_never_takes_a_reading_from_a_forked_series(client, via):
    """Two device series that differ only in case, at one instant: the name sent exists, so
    only its own reading is replaced."""
    token, unit_id, self_id = await _ctx(client, f"forked-{via}@example.com")
    at = "2026-06-01T10:00:00Z"
    for name in ("Ketones", "ketones"):
        await _overwrite(client, token, unit_id, _ketones(self_id, name, 0.4, at), via, "device")
    assert len(await _other_rows(self_id)) == 2  # a device's name is never folded
    await _overwrite(client, token, unit_id, _ketones(self_id, "ketones", 0.9, at), "single")
    assert sorted(name for name, _ in await _other_rows(self_id)) == ["Ketones", "ketones"]


@pytest.mark.asyncio
async def test_spelling_variants_in_one_overwrite_batch_leave_one_reading(client):
    token, unit_id, self_id = await _ctx(client, "variant-inbatch@example.com")
    at = "2026-06-01T10:00:00Z"
    resp = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "manual",
            "measurements": [
                _ketones(self_id, "ketones", 0.4, at),
                _ketones(self_id, "KETONES", 0.9, at),
            ],
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    assert [(m["custom_metric"], m["value"]) for m in resp.json()] == [("ketones", 0.9)]
    assert await _other_rows(self_id) == [("ketones", None)]


async def _fork(client, token, unit_id, self_id, at: str, *names_and_sources) -> None:
    """Series that differ only in case, as devices or older versions stored them."""
    from app import db
    from app.models.measurement import Measurement

    for i, (_, source) in enumerate(names_and_sources):
        await _overwrite(
            client, token, unit_id, _ketones(self_id, f"fork {i}", 0.1, at), "single", source
        )
    names = {f"fork {i}": name for i, (name, _) in enumerate(names_and_sources)}
    async with db.SessionLocal() as session:
        rows = await session.scalars(
            select(Measurement).where(Measurement.member_id == uuid.UUID(self_id))
        )
        async with open_family_cipher(
            session, uuid.UUID(unit_id), Principal.worker("test"), reason="fork", for_write=True
        ) as cipher:
            for row in rows:
                reading = decrypt_measurement(cipher, row)
                if name := names.get(stored_custom_name(row)):
                    row.custom_metric = name
                    write_measurement_value(cipher, row, reading=reading)
        await session.commit()


async def _values(client, token, unit_id) -> list[tuple[str, float]]:
    resp = await client.get(
        f"/families/{unit_id}/measurements", headers=_auth(token), params={"start": "2026-05-01"}
    )
    assert resp.status_code == 200, resp.text
    return sorted((m["custom_metric"], m["value"]) for m in resp.json())


@pytest.mark.asyncio
async def test_a_batch_keeps_each_forked_series_own_reading(client):
    token, unit_id, self_id = await _ctx(client, "forked-pair@example.com")
    at = "2026-06-01T10:00:00Z"
    await _fork(client, token, unit_id, self_id, at, ("Ketones", "manual"), ("ketones", "manual"))
    resp = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "manual",
            "measurements": [
                _ketones(self_id, "Ketones", 0.4, at),
                _ketones(self_id, "ketones", 0.9, at),
            ],
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    assert await _values(client, token, unit_id) == [("Ketones", 0.4), ("ketones", 0.9)]


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["batch", "single"])
async def test_a_folded_name_replaces_the_typed_reading_never_a_devices(client, via):
    token, unit_id, self_id = await _ctx(client, f"fold-device-{via}@example.com")
    at = "2026-06-01T10:00:00Z"
    await _fork(client, token, unit_id, self_id, at, ("Ketones", "manual"), ("KETONES", "device"))
    stored = await _overwrite(client, token, unit_id, _ketones(self_id, "ketones", 0.9, at), via)
    assert stored["custom_metric"] == "Ketones"
    assert await _values(client, token, unit_id) == [("KETONES", 0.1), ("Ketones", 0.9)]


@pytest.mark.asyncio
@pytest.mark.parametrize("first_overwrites", [True, False])
@pytest.mark.parametrize("names", [("ketones", "KETONES"), ("KETONES", "ketones")])
async def test_two_spellings_of_one_name_never_touch_a_third(client, names, first_overwrites):
    """Both resolve to "KETONES", so the later item is the reading there. The "Ketones" reading at
    that instant was named by neither."""
    token, unit_id, self_id = await _ctx(
        client, f"third-{names[0].isupper()}-{first_overwrites}@example.com"
    )
    at = "2026-06-01T10:00:00Z"
    await _fork(client, token, unit_id, self_id, at, ("Ketones", "manual"))
    await _fork(client, token, unit_id, self_id, "2026-06-02T10:00:00Z", ("KETONES", "manual"))
    resp = await client.post(
        f"/families/{unit_id}/measurements/batch",
        json={
            "source": "manual",
            "measurements": [
                _ketones(self_id, names[0], 0.4, at) | {"overwrite": first_overwrites},
                _ketones(self_id, names[1], 0.9, at),
            ],
        },
        headers=_auth(token),
    )
    assert resp.status_code == 201, resp.text
    assert await _values(client, token, unit_id) == [
        ("KETONES", 0.1),
        ("KETONES", 0.9),
        ("Ketones", 0.1),
    ]
