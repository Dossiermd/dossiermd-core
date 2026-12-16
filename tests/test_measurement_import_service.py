"""The staging/commit service behind the two-phase file import.

Driven directly (no HTTP) so the ORDERING rules are pinned where they are decided:
dedup BEFORE the cap, the five count names holding their invariant, and the
provenance source being one row per (member, format) rather than one per file.
"""

from __future__ import annotations

import datetime
import uuid

import pytest

from app.models.measurement import MetricType, SourceKind
from app.schemas import ImportLimits
from app.security.boundary import open_family_cipher
from app.security.principal import Principal
from app.services.health_import import ImportedSample
from app.services.measurement_import import (
    PENDING_RUN_TTL,
    _encode_samples,
    commit_import,
    get_or_create_file_import_source,
    normalise_and_validate_sample,
    plan_import,
    prune_pending_import_runs,
    reading_key,
    series_summaries,
    stage_import,
)
from tests.account_acceptance import valid_acceptance


def test_shared_normaliser_keeps_file_import_unit_and_plausibility_behavior():
    at = datetime.datetime(2026, 9, 10, tzinfo=datetime.UTC)
    valid = ImportedSample(MetricType.temperature, 98.6, None, "fahrenheit", at, None, None)
    invalid = ImportedSample(MetricType.heart_rate, 900.0, None, "bpm", at, None, None)

    normalised = normalise_and_validate_sample(valid)
    assert isinstance(normalised, ImportedSample)
    assert normalised.unit == "fahrenheit"
    rejection = normalise_and_validate_sample(invalid)
    assert rejection.reason == "outside the plausible range for this metric"


@pytest.mark.parametrize(
    "metric,value,raw,lookup,canonical",
    [
        (MetricType.steps, 9034, "count", "steps", 9034),
        (MetricType.resting_heart_rate, 58, "count/min", "bpm", 58),
        (MetricType.heart_rate, 60, "/min", "bpm", 60),
        (MetricType.heart_rate, 60, "count/min", "bpm", 60),
        (MetricType.respiratory_rate, 12, "beats/min", "/min", 12),
        (MetricType.respiratory_rate, 12, "count/min", "/min", 12),
        (MetricType.temperature, 98.6, "fahrenheit", "°F", 37),
        (MetricType.temperature, 98.6, " deg F ", "°F", 37),
        (MetricType.weight, 70, "Kilogrammes", "kg", 70),
        (MetricType.weight, 100, "lbs", "lb", 45.359237),
        (MetricType.weight, 70, None, "kg", 70),
        (MetricType.weight, 70, "   ", "kg", 70),
        (MetricType.height, 1700, "mm", "mm", 170),
        (MetricType.blood_pressure, 16, "kPa", "kPa", 120.00992),
        (MetricType.screen_time, 2, "hours", "h", 120),
        (MetricType.active_calories, 4184, "kJ", "kJ", 1000),
        (MetricType.blood_glucose, 90.091, "mg/dL", "mg/dL", 5),
        (MetricType.blood_glucose, 5, "mmol/L", "mmol/L", 5),
        (MetricType.oxygen_saturation, 98, "%", "%", 98),
        (MetricType.hrv, 40, "ms", "ms", 40),
        (MetricType.vo2max, 40, "mL/kg/min", "mL/kg/min", 40),
        (MetricType.other, 12, "count/min", "count/min", None),
        (MetricType.other, 12, "km", "km", None),
    ],
)
def test_provider_lookup_preserves_original_spelling(metric, value, raw, lookup, canonical):
    from app.services.measurement_units import measurement_ingest_unit, prepare_measurement_value

    assert measurement_ingest_unit(metric, raw) == lookup
    sample = ImportedSample(
        metric, value, None, raw, datetime.datetime(2026, 9, 10, tzinfo=datetime.UTC), None, None
    )
    checked = normalise_and_validate_sample(sample)
    assert isinstance(checked, ImportedSample)
    assert checked.unit == raw
    prepared = prepare_measurement_value(metric, value, None, measurement_ingest_unit(metric, raw))
    assert prepared.canonical_value == pytest.approx(canonical)


@pytest.mark.parametrize(
    "metric,value,value2,unit",
    [
        (MetricType.weight, 5, None, "custom"),
        (MetricType.screen_time, 2000, None, "hours"),
        (MetricType.active_calories, 200000, None, "kJ"),
        (MetricType.inr, 40, None, ""),
        (MetricType.cigarettes, 300, None, "/day"),
        (MetricType.alcohol_units, 300, None, "units"),
        (MetricType.weight, 5, float("nan"), "kg"),
    ],
)
def test_ingestion_rejects_unsupported_or_out_of_bounds(metric, value, value2, unit):
    from app.schemas import ImportRejection

    sample = ImportedSample(
        metric, value, value2, unit, datetime.datetime(2026, 9, 10, tzinfo=datetime.UTC), None, None
    )
    assert isinstance(normalise_and_validate_sample(sample), ImportRejection)


def test_plan_import_reports_an_aliased_unit_even_when_the_reading_is_rejected():
    at = datetime.datetime(2026, 9, 10, tzinfo=datetime.UTC)
    duplicate = ImportedSample(MetricType.heart_rate, 900.0, None, "beats/min", at, None, None)
    rejected = ImportedSample(
        MetricType.heart_rate,
        900.0,
        None,
        "beats/min",
        at + datetime.timedelta(minutes=1),
        None,
        None,
    )
    accepted = _samples(2, start=at + datetime.timedelta(minutes=2))

    plan = plan_import(
        [duplicate, rejected, *accepted],
        existing={
            reading_key(duplicate.metric_type, duplicate.custom_metric, duplicate.measured_at)
        },
        max_rows=1,
    )

    assert plan.duplicates == 1
    assert len(plan.rejected) == 1
    assert plan.rejected[0].unit == "beats/min"
    assert plan.normalised_units == {"beats/min": "bpm"}
    assert len(plan.staged) == 1
    assert plan.truncated == 1


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _ctx(client, email: str):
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
    self_id = next(m for m in members if m["is_self"])["id"]
    return token, uuid.UUID(unit_id), uuid.UUID(self_id)


def _samples(n: int, *, start: datetime.datetime) -> list[ImportedSample]:
    """n weight readings, one per minute, so every dedup key is distinct."""
    return [
        ImportedSample(
            metric_type=MetricType.weight,
            value=80.0 + (i % 5) * 0.1,
            value2=None,
            unit="kg",
            measured_at=start + datetime.timedelta(minutes=i),
            custom_metric=None,
            notes=None,
        )
        for i in range(n)
    ]


def _limits(max_import_rows: int = 10_000) -> ImportLimits:
    return ImportLimits(max_import_rows=max_import_rows, max_parse_rows=20_000, max_upload_mb=25)


async def _stage(
    session,
    family_id,
    member_id,
    user_id,
    samples,
    parse_errors,
    limits,
    now,
    *,
    parse_limit_reached=False,
    parse_issues=None,
):
    principal = Principal.user(str(user_id))
    async with open_family_cipher(session, family_id, principal, reason="test stage") as cipher:
        return await stage_import(
            session,
            family_id=family_id,
            member_id=member_id,
            cipher=cipher,
            requested_by=user_id,
            format="csv",
            detection="unknown",
            filename="readings.csv",
            samples=samples,
            parse_errors=parse_errors,
            parse_limit_reached=parse_limit_reached,
            parse_issues=parse_issues,
            limits=limits,
            now=now,
        )


def test_bp_summary_keeps_independent_extrema_and_sample_bytes():
    at = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    samples = [
        ImportedSample(MetricType.blood_pressure, 128, 90, "mmHg", at, None, None),
        ImportedSample(
            MetricType.blood_pressure,
            140,
            82,
            "mmHg",
            at + datetime.timedelta(minutes=1),
            None,
            None,
        ),
    ]
    before = _encode_samples(samples)
    summary = series_summaries(samples)[0]
    assert (summary.min_value, summary.max_value) == (128, 140)
    assert (summary.min_value2, summary.max_value2, summary.value2_count) == (82, 90, 2)
    assert summary.unit == "mmHg"
    assert _encode_samples(samples) == before
    samples[0].value2 = None
    partial = series_summaries(samples)[0]
    assert (partial.min_value2, partial.max_value2, partial.value2_count, partial.count) == (
        82,
        82,
        1,
        2,
    )


def test_bp_summary_uses_registry_for_kpa_and_missing_diastolic():
    at = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    sample = ImportedSample(MetricType.blood_pressure, 16, 10, "kPa", at, None, None)
    summary = series_summaries([sample])[0]
    assert summary.unit == "mmHg"
    assert summary.min_value == pytest.approx(120.00992)
    assert summary.min_value2 == pytest.approx(75.0062)
    assert summary.value2_count == 1
    sample.value2 = None
    missing = series_summaries([sample])[0]
    assert missing.min_value2 is missing.max_value2 is None
    assert missing.value2_count == 0
    assert sample.unit == "kPa"
    assert series_summaries([]) == []


@pytest.mark.parametrize(
    "metric,first,second",
    [
        (MetricType.blood_pressure, (128, 82, "mmHg"), (16, 10, "kPa")),
        (MetricType.weight, (100, None, "lb"), (70, None, "kg")),
        (MetricType.temperature, (98.6, None, "°F"), (36, None, "°C")),
        (MetricType.other, (1, None, "widgets"), (3, None, "widgets")),
    ],
)
def test_summary_projects_each_sample_without_mutating_staging(metric, first, second):
    from app.services.measurement_units import measurement_ingest_unit, prepare_measurement_value

    at = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    samples = [ImportedSample(metric, v, v2, u, at, None, None) for v, v2, u in (first, second)]
    before = _encode_samples(samples)
    prepared = [
        prepare_measurement_value(
            metric, s.value, s.value2, measurement_ingest_unit(metric, s.unit)
        )
        for s in samples
    ]
    expected = [
        p.canonical_value if p.canonical_value is not None else p.entered_value for p in prepared
    ]
    summary = series_summaries(samples)[0]
    assert (summary.min_value, summary.max_value) == (min(expected), max(expected))
    assert summary.unit == (prepared[0].canonical_unit or samples[0].unit)
    assert _encode_samples(samples) == before
    if metric != MetricType.blood_pressure:
        assert summary.min_value2 is summary.max_value2 is summary.value2_count is None


@pytest.mark.asyncio
@pytest.mark.parametrize("supported", [False, True])
async def test_stage_warning_only_legacy_input_is_successful(client, supported):
    import app.db as db
    from app.services.parser_limits import STOP_WARNING, TAIL_WARNING

    token, unit, member = await _ctx(client, "warning-only@example.com")
    user = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        preview = await _stage(
            session,
            unit,
            member,
            user,
            _samples(3, start=now),
            [STOP_WARNING, TAIL_WARNING],
            _limits(2),
            now,
            parse_issues=[] if supported else None,
            parse_limit_reached=supported,
        )
    assert (preview.rows, preview.staged, preview.skipped, preview.truncated) == (2, 2, 0, 1)
    assert preview.issues == preview.errors == []
    assert len(preview.warnings) == 3
    assert set(preview.warnings) == {
        STOP_WARNING,
        TAIL_WARNING,
        "only the first 2 new readings will be imported (1 more are ready for a second import)",
    }


@pytest.mark.asyncio
async def test_stage_typed_issues_are_encrypted_with_the_existing_aad(client):
    import app.db as db
    from app.models.import_run import ImportRun
    from app.services.import_issues import format_import_issue, make_import_issue
    from app.services.measurement_import import _decode_messages

    token, unit, member = await _ctx(client, "typed-issues@example.com")
    user = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    issues = [
        make_import_issue(row=n, column="Value", code="not_number", value="abc") for n in (4, 9)
    ]
    async with db.SessionLocal() as session:
        preview = await _stage(
            session,
            unit,
            member,
            user,
            [],
            [format_import_issue(i) for i in issues],
            _limits(),
            now,
            parse_issues=issues,
        )
        run = await session.get(ImportRun, preview.run_id)
        await session.refresh(run, ["errors_ciphertext"])
        async with open_family_cipher(
            session, unit, Principal.user(str(user)), reason="test import messages"
        ) as cipher:
            decoded = _decode_messages(
                cipher.decrypt(run.errors_ciphertext, context=run.aad_context("errors_ciphertext"))
            )
        assert preview.skipped == 2
        assert preview.errors == [format_import_issue(i) for i in issues]
        assert decoded.issues == preview.issues
        assert not any(
            "issue" in col or "value" in col for col in ImportRun.__table__.columns.keys()
        )


def test_plan_import_dedups_a_reading_that_repeats_across_the_cap_boundary():
    """The consolidation fixture the earlier, unequal loops
    disagreed on. The legacy inline loop capped with `truncated += 1; continue` BEFORE
    the truncated reading's key entered `existing`, so a reading repeated ACROSS the cap
    boundary counted as a second truncation. `plan_import` adds every KEPT key to `seen`
    and only THEN slices to `max_rows`, so the repeat is caught as a duplicate instead.

    For samples [A, B, C, D, D] with a cap of 3: the legacy loop answered
    (created 3, duplicates 0, truncated 2); `plan_import` — now the ONE definition both
    the one-shot endpoint and the two-phase preview/commit pair call — answers
    (created 3, duplicates 1, truncated 1). Stated explicitly, in numbers, so this can
    never regress silently.
    """
    t0 = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)
    a, b, c, d = (
        ImportedSample(
            metric_type=MetricType.weight,
            value=80.0 + i,
            value2=None,
            unit="kg",
            measured_at=t0 + datetime.timedelta(minutes=i),
            custom_metric=None,
            notes=None,
        )
        for i in range(4)
    )
    d_again = ImportedSample(
        metric_type=MetricType.weight,
        value=d.value,
        value2=None,
        unit="kg",
        measured_at=d.measured_at,  # same (metric, custom, minute) key as `d`
        custom_metric=None,
        notes=None,
    )

    plan = plan_import([a, b, c, d, d_again], existing=set(), max_rows=3)

    assert len(plan.staged) == 3  # created
    assert plan.duplicates == 1
    assert plan.truncated == 1
    assert plan.rejected == []


@pytest.mark.asyncio
async def test_stage_dedups_before_capping_and_reports_truncated(client):
    """The same ordering, applied to the new path FROM BIRTH: the cap must land on the NEW
    readings, not on the head of the file — otherwise a re-import re-reads the same first
    N rows forever and 'import again to continue' never advances."""
    import app.db as _appdb

    token, unit, self_id = await _ctx(client, "svc-cap@example.com")
    me = (await client.get("/me", headers=_auth(token))).json()
    user_id = uuid.UUID(me["id"])
    now = datetime.datetime(2026, 8, 25, 9, 0, tzinfo=datetime.UTC)
    start = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)

    async with _appdb.SessionLocal() as session:
        preview = await _stage(
            session, unit, self_id, user_id, _samples(25, start=start), [], _limits(10), now
        )
        await session.commit()

    assert preview.staged == 10
    assert preview.truncated == 15
    assert preview.duplicates == 0
    assert preview.rows == 10  # rows EXCLUDES the truncated tail
    assert preview.rows == preview.staged + preview.duplicates + len(preview.rejected)
    assert preview.expires_at == now + PENDING_RUN_TTL
    assert any("only the first 10" in w for w in preview.warnings)


@pytest.mark.asyncio
async def test_stage_splits_row_errors_from_whole_file_warnings(client):
    """The shared vocabulary: `skipped` counts ROWS the parser could not read. Whole-file
    messages are warnings and count zero rows — they must not inflate `skipped`, and they
    must not be pushed out of view by the 25-message error cap."""
    import app.db as _appdb

    token, unit, self_id = await _ctx(client, "svc-msgs@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime.now(tz=datetime.UTC)
    start = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)
    parse_errors = [
        "stopped after 20000 readings (very large export)",
        "row 4: unrecognised date/time 'yesterday'",
        "row 9: malformed blood pressure '120//80'",
    ]

    async with _appdb.SessionLocal() as session:
        preview = await _stage(
            session, unit, self_id, user_id, _samples(2, start=start), parse_errors, _limits(), now
        )
        await session.commit()

    assert preview.skipped == 2
    assert preview.errors == ["We couldn't read this file. Check its format and try again."]
    assert [i.code for i in preview.issues] == ["unreadable_file"]
    assert "stopped after 20000 readings (very large export)" in preview.warnings


@pytest.mark.asyncio
async def test_stage_summarises_each_series_with_its_canonical_unit(client):
    """A lb/kg mis-parse must be visible BEFORE commit, so the range travels with
    the unit that will actually be stored."""
    import app.db as _appdb

    token, unit, self_id = await _ctx(client, "svc-series@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime.now(tz=datetime.UTC)
    t0 = datetime.datetime(2024, 3, 1, 8, 0, tzinfo=datetime.UTC)
    samples = [
        ImportedSample(MetricType.weight, 80.0, None, "Kilogrammes", t0, None, None),
        ImportedSample(
            MetricType.weight, 81.4, None, "kg", t0 + datetime.timedelta(minutes=1), None, None
        ),
        ImportedSample(
            MetricType.steps, 9034, None, "steps", t0 + datetime.timedelta(minutes=2), None, None
        ),
    ]

    async with _appdb.SessionLocal() as session:
        preview = await _stage(session, unit, self_id, user_id, samples, [], _limits(), now)
        await session.commit()

    by_metric = {s.metric_type: s for s in preview.series}
    weight = by_metric[MetricType.weight]
    assert (weight.count, weight.min_value, weight.max_value, weight.unit) == (2, 80.0, 81.4, "kg")
    assert weight.label == "Weight"
    assert weight.first_at == t0
    assert preview.normalised_units == {"Kilogrammes": "kg"}
    assert preview.span_start == t0


@pytest.mark.asyncio
async def test_commit_writes_the_staged_payload_and_stamps_one_source(client):
    """Provenance is fixed at the DATA layer, so web, Android and iOS all get a
    populated inventory with zero client change — and one source per (member, format),
    never one per file, or the inventory becomes a second, worse import history."""
    import app.db as _appdb

    token, unit, self_id = await _ctx(client, "svc-commit@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime.now(tz=datetime.UTC)
    start = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)
    principal = Principal.user(str(user_id))

    async with _appdb.SessionLocal() as session:
        preview = await _stage(
            session, unit, self_id, user_id, _samples(4, start=start), [], _limits(), now
        )
        await session.commit()

    async with _appdb.SessionLocal() as session:
        result = await commit_import(
            session,
            family_id=unit,
            run_id=preview.run_id,
            principal=principal,
            acting_user_id=user_id,
            now=now,
        )
        run = result.run
        await session.commit()

    assert result.created == preview.staged == 4
    assert run.status == "completed"
    assert run.created == 4
    assert run.staged_ciphertext == b""  # the readings are not kept twice at rest
    # The invariant on a COMPLETED run.
    assert run.rows == run.created + run.duplicates + run.rejected_count

    sources = (await client.get(f"/families/{unit}/health-sources", headers=_auth(token))).json()
    assert len(sources) == 1
    assert sources[0]["kind"] == "file_import"
    assert sources[0]["label"] == "Generic CSV · file import"
    assert sources[0]["external_id"] == "file_import:csv"


@pytest.mark.asyncio
async def test_get_or_create_source_is_idempotent_per_member_and_format(client):
    import app.db as _appdb

    _token, unit, self_id = await _ctx(client, "svc-src@example.com")
    async with _appdb.SessionLocal() as session:
        a = await get_or_create_file_import_source(
            session, family_id=unit, member_id=self_id, format="csv"
        )
        b = await get_or_create_file_import_source(
            session, family_id=unit, member_id=self_id, format="csv"
        )
        c = await get_or_create_file_import_source(
            session, family_id=unit, member_id=self_id, format="garmin"
        )
        await session.commit()
    assert a.id == b.id
    assert c.id != a.id
    assert c.kind is SourceKind.file_import
    assert c.label == "Garmin Connect · file import"


@pytest.mark.asyncio
async def test_prune_removes_expired_pending_runs_only(client):
    """Abandonment IS the discard — there is deliberately no discard endpoint, so
    the cron is the only thing that reaps a superseded staging row."""
    import app.db as _appdb
    from app.models.import_run import ImportRun

    token, unit, self_id = await _ctx(client, "svc-prune@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime(2026, 8, 25, 9, 0, tzinfo=datetime.UTC)
    start = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)

    async with _appdb.SessionLocal() as session:
        stale = await _stage(
            session, unit, self_id, user_id, _samples(1, start=start), [], _limits(), now
        )
        fresh = await _stage(
            session, unit, self_id, user_id, _samples(1, start=start), [], _limits(), now
        )
        done = await _stage(
            session, unit, self_id, user_id, _samples(1, start=start), [], _limits(), now
        )
        # Age the first one past its TTL; complete the third so it becomes history.
        (await session.get(ImportRun, stale.run_id)).expires_at = now - datetime.timedelta(hours=1)
        completed = await session.get(ImportRun, done.run_id)
        completed.status = "completed"
        completed.expires_at = now - datetime.timedelta(days=400)
        await session.commit()

    async with _appdb.SessionLocal() as session:
        deleted = await prune_pending_import_runs(session, now=now)

    async with _appdb.SessionLocal() as session:
        assert deleted == 1
        assert await session.get(ImportRun, stale.run_id) is None
        assert await session.get(ImportRun, fresh.run_id) is not None
        assert await session.get(ImportRun, done.run_id) is not None


@pytest.mark.asyncio
async def test_prune_import_runs_job_reaps_only_expired_pending_rows(client):
    """The cron behind staging expiry. There is no discard endpoint, so this job is the ONLY
    thing that clears a preview the user walked away from — and it must never touch a
    completed run, however old, because that is the user's import history."""
    import app.db as _appdb
    from app.models.import_run import ImportRun
    from app.worker.main import prune_import_runs_job

    token, unit, self_id = await _ctx(client, "cron-prune@example.com")
    user_id = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime.now(tz=datetime.UTC)
    start = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)

    async with _appdb.SessionLocal() as session:
        stale = await _stage(
            session, unit, self_id, user_id, _samples(1, start=start), [], _limits(), now
        )
        old_completed = await _stage(
            session, unit, self_id, user_id, _samples(1, start=start), [], _limits(), now
        )
        (await session.get(ImportRun, stale.run_id)).expires_at = now - datetime.timedelta(days=2)
        done = await session.get(ImportRun, old_completed.run_id)
        done.status = "completed"
        done.expires_at = now - datetime.timedelta(days=900)
        await session.commit()

    assert await prune_import_runs_job({}) == 1

    async with _appdb.SessionLocal() as session:
        assert await session.get(ImportRun, stale.run_id) is None
        assert await session.get(ImportRun, old_completed.run_id) is not None


def test_prune_import_runs_job_is_registered_on_the_worker():
    """Registered in BOTH lists: the cron runs it nightly, and `functions` makes it
    enqueue-able so an operator can pace a cleanup on demand."""
    from app.worker.main import WorkerSettings, prune_import_runs_job

    assert any(
        getattr(f, "__name__", getattr(f, "name", "")) == prune_import_runs_job.__name__
        for f in WorkerSettings.functions
    )
    assert any(
        getattr(job.coroutine, "__name__", "") == prune_import_runs_job.__name__
        for job in WorkerSettings.cron_jobs
    )


@pytest.mark.asyncio
async def test_staged_csv_retains_trimmed_provenance_through_commit(client):
    import json

    from sqlalchemy import select

    from app import db
    from app.models.import_run import ImportRun
    from app.models.measurement import Measurement
    from app.services.health_import import parse_csv

    token, family, member = await _ctx(client, "staged-provenance@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    family, member = uuid.UUID(str(family)), uuid.UUID(str(member))
    # Actual CSV parser, not a pre-normalised synthetic sample.
    samples, errors = parse_csv(b"metric,value,unit,date\nweight,100, lbs ,2026-09-10T12:00:00Z\n")
    assert not errors and samples[0].unit == "lbs"
    now = datetime.datetime.now(datetime.UTC)
    async with db.SessionLocal() as session:
        preview = await _stage(session, family, member, uid, samples, [], _limits(), now)
        await session.commit()
    async with db.SessionLocal() as session:
        run = await session.get(ImportRun, preview.run_id)
        async with open_family_cipher(
            session, family, Principal.user(str(uid)), reason="staging test"
        ) as cipher:
            await session.refresh(run, ["staged_ciphertext"])
            staged = json.loads(
                cipher.decrypt(run.staged_ciphertext, context=run.aad_context("staged_ciphertext"))
            )
            assert staged[0]["u"] == "lbs"
        await session.commit()
        result = await commit_import(
            session,
            run_id=preview.run_id,
            family_id=family,
            principal=Principal.user(str(uid)),
            acting_user_id=uid,
            now=now,
        )
        async with open_family_cipher(
            session, family, Principal.user(str(uid)), reason="staging test", for_write=False
        ) as cipher:
            assert result.created == 1
            row = await session.scalar(select(Measurement).where(Measurement.family_id == family))
            assert (
                row.unit == "lb"
                and row.original_unit == "lbs"
                and row.canonical_status == "ready"
                and row.canonical_version == 1
            )
            pair = json.loads(
                cipher.decrypt_str(
                    row.canonical_value_ciphertext,
                    context=row.canonical_aad_context("canonical_value_ciphertext"),
                )
            )
            assert pair == {"value": pytest.approx(45.359237), "value2": None}


@pytest.mark.asyncio
async def test_exported_csv_parse_stage_commit_keeps_entered_pairs_and_rejection_figures(client):
    import csv
    import io

    from sqlalchemy import select

    from app import db
    from app.models.measurement import Measurement
    from app.services.health_import import parse_csv
    from app.services.measurement import decrypt_measurement
    from tests.test_portable import schema3_measurement_entries, zip_entries

    token, source, _ = await _ctx(client, "csv-stage-source@example.com")
    response = await client.post(
        f"/families/{source}/archive/import",
        headers=_auth(token),
        files={
            "file": ("legacy.zip", zip_entries(schema3_measurement_entries()), "application/zip")
        },
    )
    assert response.status_code == 200, response.text
    from tests.recent_auth_cases import proof_headers

    response = await client.get(
        f"/families/{source}/measurements/export.csv",
        headers=await proof_headers(client, _auth(token), source),
        params={"start": "2026-10-16T00:00:00Z", "end": "2026-10-17T00:00:00Z"},
    )
    assert response.status_code == 200, response.text
    csv_rows = list(csv.DictReader(io.StringIO(response.text)))
    excluded = next(r for r in csv_rows if r["canonical_status"] == "unconvertible")
    assert (excluded["value"], excluded["value2"], excluded["unit"]) == ("", "", "")
    assert float(excluded["entered_value"]) == 99
    samples, errors = parse_csv(response.content)
    assert not errors and len(samples) == 6
    assert sorted(samples, key=lambda s: s.measured_at)[-1].unit is None
    token, family, member = await _ctx(client, "csv-stage-target@example.com")
    uid = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime(2026, 10, 16, 9, 1, tzinfo=datetime.UTC)
    async with db.SessionLocal() as session:
        preview = await _stage(session, family, member, uid, samples, errors, _limits(), now)
        await session.commit()
    assert (
        preview.rows,
        preview.staged,
        len(preview.rejected),
        preview.duplicates,
        preview.skipped,
        preview.truncated,
    ) == (6, 5, 1, 0, 0, 0)
    async with db.SessionLocal() as session:
        # commit_import owns its locks and cipher and takes only IDs.
        result = await commit_import(
            session,
            run_id=preview.run_id,
            family_id=family,
            principal=Principal.user(str(uid)),
            acting_user_id=uid,
            now=now,
        )
        assert result.created == 5
        await session.commit()
        async with open_family_cipher(
            session, family, Principal.user(str(uid)), reason="CSV round trip", for_write=False
        ) as cipher:
            rows = list(
                await session.scalars(
                    select(Measurement)
                    .where(Measurement.family_id == family)
                    .order_by(Measurement.measured_at)
                )
            )
            readings = [decrypt_measurement(cipher, row) for row in rows]
            assert [(v.value, v.value2) for v in readings] == [
                (90.091, None),
                (7, None),
                (16, 10),
                (2, None),
                (5, None),
            ]
            assert rows[0].original_unit == "MG/dL"
            assert rows[-1].unit == "mmol/L" and readings[-1].canonical_unit == "mmol/L"
            assert readings[2].notes == "original paired note"
            assert readings[2].canonical_value2 == pytest.approx(75.0062)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "damage",
    [
        "none",
        "header:entered_value",
        "header:entered_value2",
        "header:entered_unit",
        "row:entered_value",
        "row:entered_value2",
        "row:entered_unit",
    ],
)
async def test_csv_entered_family_refusals_and_blanks_through_http_commit(client, damage):
    import csv
    import io

    token, source, source_member = await _ctx(client, "csv-family-source@example.com")
    for metric, value, value2, unit, at in (
        ("blood_glucose", 54.0546, None, "MG/dL", "2026-10-16T08:15:00Z"),
        ("blood_pressure", 120, 80, "mmHg", "2026-10-16T08:20:00Z"),
    ):
        response = await client.post(
            f"/families/{source}/measurements",
            headers=_auth(token),
            json={
                "member_id": str(source_member),
                "metric_type": metric,
                "value": value,
                "value2": value2,
                "unit": unit,
                "measured_at": at,
            },
        )
        assert response.status_code == 201, response.text
    bounds = {"start": "2026-10-16T00:00:00Z", "end": "2026-10-17T00:00:00Z"}
    from tests.recent_auth_cases import proof_headers

    response = await client.get(
        f"/families/{source}/measurements/export.csv",
        headers=await proof_headers(client, _auth(token), source),
        params=bounds,
    )
    assert response.status_code == 200, response.text
    reader = csv.DictReader(io.StringIO(response.text))
    headers = reader.fieldnames
    rows = sorted(reader, key=lambda r: r["measured_at"])
    assert float(rows[0]["value"]) == 3
    assert float(rows[1]["value2"]) == 80
    # Explicit blanks must win over the canonical secondary and canonical unit.
    rows[1]["entered_value2"] = rows[1]["entered_unit"] = ""
    if damage.startswith("header:"):
        headers.remove(damage.split(":")[1])
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for i, row in enumerate(rows):
        cells = [row[h] for h in headers]
        if i == 0 and damage.startswith("row:"):
            cells = cells[: headers.index(damage.split(":")[1])]
        writer.writerow(cells)

    token, family, member = await _ctx(client, "csv-family-target@example.com")
    response = await client.post(
        f"/families/{family}/measurements/import/preview",
        headers=_auth(token),
        data={"member_id": str(member), "format": "csv"},
        files={"file": ("readings.csv", output.getvalue().encode(), "text/csv")},
    )
    assert response.status_code == 201, response.text
    preview = response.json()
    expected_staged = 0 if damage.startswith("header:") else 2 if damage == "none" else 1
    assert (
        preview["rows"],
        preview["staged"],
        preview["skipped"],
        preview["duplicates"],
        preview["truncated"],
        len(preview["rejected"]),
    ) == (expected_staged, expected_staged, int(damage.startswith("row:")), 0, 0, 0)
    if damage.startswith("header:"):
        # A partial entered family refuses the whole file: one structured file-level issue
        # under the audit's import-issue model (formerly a free-text warning).
        assert len(preview["errors"]) == 1
        assert [issue["code"] for issue in preview["issues"]] == ["unreadable_file"]
    elif damage.startswith("row:"):
        assert len(preview["errors"]) == 1
        assert preview["rows"] + preview["skipped"] + preview["truncated"] == 2
    response = await client.post(
        f"/families/{family}/measurements/import/{preview['run_id']}/commit",
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    assert response.json()["created"] == expected_staged
    assert response.json()["skipped"] == preview["skipped"]
    response = await client.get(
        f"/families/{family}/measurements", headers=_auth(token), params=bounds
    )
    assert response.status_code == 200, response.text
    saved = sorted(response.json(), key=lambda r: r["measured_at"])
    assert len(saved) == expected_staged
    if saved:
        assert (saved[-1]["value"], saved[-1]["value2"], saved[-1]["canonical_value2"]) == (
            120,
            None,
            None,
        )
        assert saved[-1]["unit"] == "mmHg"
    if damage == "none":
        assert (saved[0]["value"], saved[0]["original_unit"], saved[0]["canonical_value"]) == (
            54.0546,
            "MG/dL",
            3,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("storage", ["rows", "chunks"])
async def test_single_sample_at_closed_span_end_stays_duplicate(client, storage):
    import app.db as db
    from app.models.measurement import (
        MeasurementChunk,
        MeasurementDailyRollup,
        MeasurementRollupState,
        ObservationSource,
    )
    from app.services.measurement import MeasurementValue, create_measurement, explode_chunk
    from app.services.measurement_compaction import compact_family

    token, family, member = await _ctx(client, "window-import@example.com")
    user = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    principal = Principal.user(str(user))
    now = datetime.datetime.now(datetime.UTC)
    samples = _samples(30, start=datetime.datetime(2024, 3, 1, 8, tzinfo=datetime.UTC))
    # Stage just ONE sample before another device saves the same observation.
    only = [samples[-1]]
    async with db.SessionLocal() as session:
        conn = await session.connection()
        for table in (MeasurementChunk, MeasurementDailyRollup, MeasurementRollupState):
            await conn.run_sync(lambda c, t=table: t.__table__.create(c, checkfirst=True))
        staged = await _stage(session, family, member, user, only, [], _limits(), now)
        assert staged.staged == 1
        async with open_family_cipher(
            session, family, principal, reason="concurrent import"
        ) as cipher:
            for sample in samples:
                await create_measurement(
                    session,
                    family_id=family,
                    member_id=member,
                    metric_type=sample.metric_type,
                    unit=sample.unit,
                    measured_at=sample.measured_at,
                    reading=MeasurementValue(sample.value, None, None),
                    principal=principal,
                    source=ObservationSource.device,
                    cipher=cipher,
                )
        await session.commit()
        if storage == "chunks":
            stats = await compact_family(
                session, family, mode="on", now=now + datetime.timedelta(hours=25)
            )
            assert stats.rows_packed == 30
            await session.commit()
            from sqlalchemy import select

            chunk = (
                await session.scalars(
                    select(MeasurementChunk).where(MeasurementChunk.family_id == family)
                )
            ).one()
            await session.refresh(chunk, ["payload_ciphertext"])
            async with open_family_cipher(
                session, family, principal, reason="check import edge"
            ) as cipher:
                assert only[0].measured_at in [
                    r.measured_at for r, _ in explode_chunk(cipher, chunk)
                ]
        preview = await _stage(session, family, member, user, only, [], _limits(), now)
        assert preview.duplicates == 1 and preview.staged == 0
        # commit_import owns its locks and cipher and takes only IDs.
        await session.commit()
        result = await commit_import(
            session,
            run_id=staged.run_id,
            family_id=family,
            principal=principal,
            acting_user_id=user,
            now=now,
        )
        assert result.duplicates == 1 and result.created == 0


@pytest.mark.security_foundation
async def test_stage_parse_limit_flag_leads_warnings_without_inventing_tail_counts(client):
    import app.db as appdb
    from app.services.import_issues import make_import_issue
    from app.services.parser_limits import STOP_WARNING, TAIL_WARNING

    token, unit, member = await _ctx(client, "stage-prefix@example.com")
    user = uuid.UUID((await client.get("/me", headers=_auth(token))).json()["id"])
    now = datetime.datetime(2026, 10, 16, 12, tzinfo=datetime.UTC)
    async with appdb.SessionLocal() as session:
        preview = await _stage(
            session,
            unit,
            member,
            user,
            _samples(2, start=now),
            [f"row {n}: unreadable reading" for n in range(2, 32)],
            _limits(),
            now,
            parse_limit_reached=True,
            parse_issues=[make_import_issue(row=n, code="unsupported_row") for n in range(2, 27)],
        )
        assert preview.warnings[:2] == [STOP_WARNING, TAIL_WARNING]
        assert preview.rows == preview.staged + preview.duplicates + len(preview.rejected) == 2
        assert preview.skipped == 30 and preview.truncated == 0 and len(preview.errors) == 25


@pytest.mark.security_foundation
async def test_health_bulk_mirror_rejects_a_destination_outside_crypto_locks(
    client, monkeypatch, frozen_app_clock
):
    from fastapi import HTTPException

    from app import db
    from app.models.family import FamilyMember
    from app.services import profile_sync
    from app.services.measurement import MeasurementValue, create_measurement
    from tests.test_profile_sync_permissions import measurement_count, mirror_case

    _, family, member_id, destination, actor = await mirror_case(client)
    principal = Principal.user(str(actor))
    reading = MeasurementValue(value=80, value2=None, notes=None)

    async def forbidden(*args, **kwargs):
        raise AssertionError("mirror writer used a family outside the crypto lock set")

    monkeypatch.setattr(profile_sync, "create_measurements_bulk", forbidden)
    async with db.SessionLocal() as session:
        await profile_sync.lock_profile_families(
            session, source_family_ids={family}, acting_user_id=actor
        )
        member = await session.get(FamilyMember, member_id)
        primary = await create_measurement(
            session,
            family_id=family,
            member_id=member_id,
            metric_type=MetricType.weight,
            unit="kg",
            measured_at=frozen_app_clock,
            reading=reading,
            principal=principal,
        )
        with pytest.raises(HTTPException) as caught:
            await profile_sync.mirror_measurements_bulk(
                session,
                primaries=[(primary, member, reading)],
                principal=principal,
                acting_user_id=actor,
                crypto_locked_families={family},
            )
        assert caught.value.status_code == 409
    assert await measurement_count(destination) == 0
