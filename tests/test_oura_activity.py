import datetime as dt
import json
from pathlib import Path

import httpx
import pytest

from app.services import oauth_health as oh
from app.services.connector_activity import night_of

FIXTURE = json.loads((Path(__file__).parent / "fixtures/oura_v2_activity.json").read_text())


def sleep_row(**changes):
    return {**FIXTURE["sleep"], **changes}


def workout_row(**changes):
    return {**FIXTURE["workout"], **changes}


def test_oura_night_uses_asleep_total_not_clock_span_or_stage_sums():
    n = oh.map_oura_nights({"data": [sleep_row()]})[0]
    assert n.duration_min == 450
    assert n.tz_offset_min == 120
    assert n.start.isoformat() == "2024-01-15T23:00:00+02:00"
    assert n.end.isoformat() == "2024-01-16T07:00:00+02:00"
    assert night_of(n) == dt.date(2024, 1, 16)
    assert not hasattr(n, "quality")


@pytest.mark.parametrize("sleep_type", ["sleep", "late_nap", "rest", "deleted", "unknown", None])
def test_oura_nights_skip_every_non_main_type(sleep_type):
    assert oh.map_oura_nights({"data": [sleep_row(type=sleep_type)]}) == []


def test_oura_30_second_codes_and_merge():
    n = oh.map_oura_nights({"data": [sleep_row()]})[0]
    assert [s.stage for s in n.stages] == ["deep", "light", "rem", "awake"]
    assert [(s.end - s.start).total_seconds() for s in n.stages] == [60, 60, 30, 30]
    assert n.stages[0].start == n.start


def test_oura_5_minute_fallback_and_empty_30_second_fallback():
    for value in (None, ""):
        n = oh.map_oura_nights(
            {"data": [sleep_row(sleep_phase_30_sec=value, sleep_phase_5_min="114")]}
        )[0]
        assert [s.stage for s in n.stages] == ["deep", "awake"]
        assert [(s.end - s.start).total_seconds() for s in n.stages] == [600, 300]


def test_oura_unknown_stage_leaves_gap_and_breaks_equal_runs():
    n = oh.map_oura_nights({"data": [sleep_row(sleep_phase_30_sec="11x11")]})[0]
    assert len(n.stages) == 2
    assert [s.stage for s in n.stages] == ["deep", "deep"]
    assert (n.stages[1].start - n.stages[0].end).total_seconds() == 30


def test_oura_clips_at_session_end_and_does_not_fill_short_hypnogram():
    row = sleep_row(
        bedtime_end="2024-01-15T23:01:15+02:00",
        total_sleep_duration=60,
        sleep_phase_30_sec="122444",
    )
    n = oh.map_oura_nights({"data": [row]})[0]
    assert [s.stage for s in n.stages] == ["deep", "light"]
    assert n.stages[-1].end == n.end
    short = oh.map_oura_nights({"data": [sleep_row(sleep_phase_30_sec="1")]})[0]
    assert short.stages[-1].end < short.end
    no_stages = oh.map_oura_nights(
        {"data": [sleep_row(sleep_phase_30_sec=None, sleep_phase_5_min=None)]}
    )[0]
    assert no_stages.stages == []


@pytest.mark.parametrize(
    "changes",
    [
        {"bedtime_start": None},
        {"bedtime_end": None},
        {"bedtime_start": "2024-01-15T23:00:00"},
        {"bedtime_end": "bad"},
        {"bedtime_end": "2024-01-15T22:00:00+02:00"},
        {"total_sleep_duration": None},
        {"total_sleep_duration": 0},
        {"total_sleep_duration": -60},
        {"total_sleep_duration": 86401},
        {"total_sleep_duration": float("nan")},
    ],
)
def test_oura_invalid_night_is_skipped_without_inventing_total(changes):
    assert oh.map_oura_nights({"data": [sleep_row(**changes)]}) == []


def test_oura_half_minute_rounds_up():
    assert (
        oh.map_oura_nights({"data": [sleep_row(total_sleep_duration=6030)]})[0].duration_min == 101
    )


def test_oura_changed_offset_uses_actual_elapsed_time_and_local_wake_day():
    n = oh.map_oura_nights(
        {
            "data": [
                sleep_row(
                    bedtime_start="2024-01-15T22:00:00-04:00",
                    bedtime_end="2024-01-16T00:30:00-05:00",
                    total_sleep_duration=10800,
                    sleep_phase_30_sec="1" * 500,
                )
            ]
        }
    )[0]
    assert night_of(n) == dt.date(2024, 1, 16)
    assert n.tz_offset_min == -240
    assert sum((s.end - s.start).total_seconds() for s in n.stages) == 12600


def test_oura_duplicate_main_periods_select_same_night_and_baseline_in_any_order():
    a = sleep_row(id="a", total_sleep_duration=24000, average_hrv=10)
    b = sleep_row(id="b", total_sleep_duration=27000, average_hrv=52.5)
    for rows in ([a, b], [b, a]):
        assert len(oh.map_oura_nights({"data": rows})) == 1
        assert oh.map_oura_nights({"data": rows})[0].duration_min == 450
        values = [
            s.value for s in oh.map_oura_sleep({"data": rows}) if s.metric_type.value == "hrv"
        ]
        assert values == [52.5]


@pytest.mark.parametrize("reverse", [False, True], ids=["valid-first", "invalid-first"])
@pytest.mark.parametrize(
    "changes",
    [
        {"bedtime_start": None, "bedtime_end": None, "total_sleep_duration": 30000},
        {
            "bedtime_start": "2024-01-15T23:00:00+15:00",
            "bedtime_end": "2024-01-16T07:00:00+15:00",
            "total_sleep_duration": 28000,
        },
    ],
    ids=["missing-boundaries", "offset-out-of-range"],
)
def test_oura_ineligible_larger_candidate_cannot_displace_valid_night(changes, reverse, caplog):
    good = sleep_row()
    bad = sleep_row(id="private-sleep-id", average_hrv=10, **changes)
    rows = [good, bad] if not reverse else [bad, good]
    nights = oh.map_oura_nights({"data": rows})
    assert [n.duration_min for n in nights] == [450]
    assert nights[0].start.isoformat() == good["bedtime_start"]
    assert nights[0].end.isoformat() == good["bedtime_end"]
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura sleep row(s)"]


@pytest.mark.parametrize("reverse", [False, True], ids=["valid-first", "fallback-first"])
@pytest.mark.parametrize("total", [None, 30000], ids=["no-total", "larger-total"])
def test_oura_scalar_fallback_never_displaces_eligible_night(total, reverse, caplog):
    good = sleep_row()
    fallback = sleep_row(
        bedtime_start=None, bedtime_end=None, total_sleep_duration=total, average_hrv=10
    )
    rows = [good, fallback] if not reverse else [fallback, good]
    values = [s.value for s in oh.map_oura_sleep({"data": rows}) if s.metric_type.value == "hrv"]
    assert values == [52.5]
    assert caplog.records == []


@pytest.mark.parametrize(
    "changes",
    [
        {"total_sleep_duration": None},
        {"total_sleep_duration": 29},
        {
            "bedtime_start": "2024-01-15T23:00:00+15:00",
            "bedtime_end": "2024-01-16T07:00:00+15:00",
        },
        {
            "bedtime_start": "2024-01-15T23:00:00-13:00",
            "bedtime_end": "2024-01-16T07:00:00-13:00",
        },
    ],
    ids=["missing-total", "rounds-to-zero", "offset-too-high", "offset-too-low"],
)
def test_oura_full_boundaries_require_eligible_night_for_vitals(changes, caplog):
    assert oh.map_oura_sleep({"data": [sleep_row(**changes)]}) == []
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura sleep row(s)"]


def test_oura_malformed_sleep_rows_are_skipped_not_an_endpoint_failure():
    rows = ["junk", sleep_row(day=7, bedtime_start=None, bedtime_end=None), sleep_row()]
    assert len(oh.map_oura_nights({"data": rows})) == 1
    assert [s.value for s in oh.map_oura_sleep({"data": rows}) if s.metric_type.value == "hrv"] == [
        52.5
    ]


def test_oura_tie_selects_latest_wake_then_vendor_id():
    a = sleep_row(id="a", bedtime_end="2024-01-16T07:00:00+02:00", average_hrv=10)
    b = sleep_row(id="b", bedtime_end="2024-01-16T08:00:00+02:00", average_hrv=20)
    c = {**b, "id": "c", "average_hrv": 30}
    for rows in ([a, b, c], [c, b, a]):
        assert oh.map_oura_nights({"data": rows})[0].end.hour == 8
        assert [
            s.value for s in oh.map_oura_sleep({"data": rows}) if s.metric_type.value == "hrv"
        ] == [30]


@pytest.mark.parametrize("mapper", ["map_oura_nights", "map_oura_sleep"])
@pytest.mark.parametrize(
    "changes",
    [
        {"total_sleep_duration": 10**400},
        {"total_sleep_duration": float("nan")},
        {"total_sleep_duration": float("inf")},
        {"total_sleep_duration": "27000"},
        {"total_sleep_duration": True},
        {"total_sleep_duration": []},
        {"total_sleep_duration": -1},
        {"total_sleep_duration": 28801},
        {"bedtime_start": "0001-01-01T00:00:00+14:00"},
        {"bedtime_end": "9999-12-31T23:59:59-14:00"},
        {"bedtime_start": []},
        {"bedtime_end": {}},
        {"type": []},
        {"type": {}},
        {"average_breath": 10**400},
    ],
    ids=[
        "huge-json-int",
        "nan",
        "infinity",
        "numeric-string",
        "boolean",
        "list-number",
        "negative-total",
        "total-exceeds-span",
        "utc-underflow",
        "utc-overflow",
        "list-start",
        "object-end",
        "list-type",
        "object-type",
        "huge-vital",
    ],
)
def test_oura_malformed_candidate_is_counted_and_cannot_hide_good_rows(mapper, changes, caplog):
    good = sleep_row()
    bad = sleep_row(id="private-sleep-id", **changes)
    next_night = sleep_row(
        day="2024-01-17",
        bedtime_start="2024-01-16T23:00:00+02:00",
        bedtime_end="2024-01-17T07:00:00+02:00",
        average_hrv=53.5,
    )
    mapped = getattr(oh, mapper)({"data": [good, bad, next_night]})
    if mapper == "map_oura_nights":
        assert [night_of(n) for n in mapped] == [dt.date(2024, 1, 16), dt.date(2024, 1, 17)]
        assert [n.duration_min for n in mapped] == [450, 450]
    else:
        assert [s.value for s in mapped if s.metric_type.value == "hrv"] == [52.5, 53.5]
        assert len(mapped) == 6
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura sleep row(s)"]


@pytest.mark.parametrize("sleep_type", ["sleep", "late_nap", "rest", "deleted", "unknown"])
def test_oura_intentional_night_exclusions_have_no_malformed_diagnostic(sleep_type, caplog):
    body = {"data": [sleep_row(type=sleep_type)]}
    assert oh.map_oura_nights(body) == []
    assert oh.map_oura_sleep(body) == []
    assert caplog.records == []


@pytest.mark.parametrize("mapper", ["map_oura_nights", "map_oura_sleep"])
def test_oura_malformed_diagnostics_are_aggregate_counts(mapper, caplog):
    body = {"data": [sleep_row(), *[sleep_row(type=[]) for _ in range(100)]]}
    assert getattr(oh, mapper)(body)
    assert [r.getMessage() for r in caplog.records] == ["skipped 100 malformed Oura sleep row(s)"]


def test_oura_night_uses_wake_date_while_vitals_keep_provider_day():
    body = {"data": [sleep_row(day="2024-01-15")]}
    assert night_of(oh.map_oura_nights(body)[0]) == dt.date(2024, 1, 16)
    assert {s.measured_at.isoformat() for s in oh.map_oura_sleep(body)} == {
        "2024-01-15T10:00:00+00:00"
    }


def test_oura_non_string_day_with_valid_boundaries_is_not_a_scalar_timestamp(caplog):
    body = {"data": [sleep_row(day=7)]}
    assert len(oh.map_oura_nights(body)) == 1
    assert oh.map_oura_sleep(body) == []
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura sleep row(s)"]


@pytest.mark.parametrize("total", [None, 30000], ids=["no-total", "larger-total"])
def test_oura_partial_scalar_record_supplies_vitals_without_inventing_a_night(total, caplog):
    body = {
        "data": [
            {
                "day": "2024-01-16",
                "type": "long_sleep",
                "average_hrv": 52.5,
                "total_sleep_duration": total,
            }
        ]
    }
    assert [s.value for s in oh.map_oura_sleep(body)] == [52.5]
    assert oh.map_oura_nights(body) == []
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura sleep row(s)"]


def test_oura_equal_totals_and_wakes_select_latest_bedtime_before_vendor_id():
    earlier = sleep_row(id="z", bedtime_end="2024-01-16T08:00:00+02:00", average_hrv=10)
    later = sleep_row(
        id="a",
        bedtime_start="2024-01-16T00:00:00+02:00",
        bedtime_end="2024-01-16T08:00:00+02:00",
        average_hrv=20,
    )
    for rows in ([earlier, later], [later, earlier]):
        assert oh.map_oura_nights({"data": rows})[0].start.hour == 0
        assert [
            s.value for s in oh.map_oura_sleep({"data": rows}) if s.metric_type.value == "hrv"
        ] == [20]


def test_oura_final_stage_is_clipped_before_datetime_max():
    n = oh.map_oura_nights(
        {
            "data": [
                sleep_row(
                    day="9999-12-31",
                    bedtime_start="9999-12-31T23:59:00+00:00",
                    bedtime_end="9999-12-31T23:59:59+00:00",
                    total_sleep_duration=30,
                    sleep_phase_30_sec="12" * 100,
                )
            ]
        }
    )[0]
    assert [s.stage for s in n.stages] == ["deep", "light"]
    assert [(s.end - s.start).total_seconds() for s in n.stages] == [30, 29]
    assert n.stages[-1].end == n.end


@pytest.mark.parametrize(
    "value,expected",
    [(0, 0.0), (1.5, 1.5), (-1, None), (True, None), ("1", None), (10**400, None)],
    ids=["zero", "positive", "negative", "boolean", "string", "overflow"],
)
def test_oura_number_accepts_only_finite_non_negative_numbers(value, expected):
    assert oh._oura_number(value) == expected


def test_oura_workout_identity_offsets_meters_calories_elapsed_only():
    w = oh.map_oura_workouts({"data": [workout_row()]})[0]
    assert w.external_id == "oura:workout-abc123"
    assert w.start.isoformat() == "2024-01-15T23:30:00+02:00"
    assert w.end.isoformat() == "2024-01-16T00:30:00+02:00"
    assert w.tz_offset_min == 120
    assert w.distance_m == 5000.0 and w.calories == 350.5
    assert w.elapsed_seconds == 3600 and w.moving_seconds is None
    assert w.title == "Evening run"
    assert (w.avg_hr, w.max_hr, w.elevation_gain_m, w.route_points) == (None, None, None, None)
    assert w.route_truncated is False


@pytest.mark.parametrize(
    "activity,expected",
    [
        ("RUNNING", "running"),
        (" trail_running ", "running"),
        ("walking", "walking"),
        ("hiking", "walking"),
        ("cycling", "cycling"),
        ("mountain_biking", "cycling"),
        ("swimming", "swimming"),
        ("rowing", "rowing"),
        ("strength_training", "strength_training"),
        ("weight_training", "strength_training"),
        ("yoga", "yoga"),
        ("pilates", "pilates"),
        ("stretching", "stretching"),
        ("crossfit", "crossfit"),
        ("hiit", "hiit"),
        ("basketball", "sport"),
        ("some_unknown_activity", "other"),
        (None, "other"),
    ],
)
def test_oura_activity_maps_to_existing_client_families(activity, expected):
    assert (
        oh.map_oura_workouts({"data": [workout_row(activity=activity)]})[0].activity_type
        == expected
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"id": None},
        {"id": ""},
        {"id": "x" * 116},
        {"start_datetime": None},
        {"end_datetime": None},
        {"start_datetime": "2024-01-15T23:30:00"},
        {"end_datetime": "invalid"},
        {"end_datetime": "2024-01-15T23:30:00+02:00"},
        {"end_datetime": "2024-01-15T22:30:00+02:00"},
    ],
)
def test_oura_invalid_workout_skips_instead_of_inventing_now(changes):
    assert oh.map_oura_workouts({"data": [workout_row(**changes)]}) == []


def test_oura_optional_missing_numbers_remain_absent():
    row = workout_row(label=None)
    del row["distance"]
    del row["calories"]
    w = oh.map_oura_workouts({"data": [row]})[0]
    assert w.distance_m is None and w.calories is None and w.title is None
    w = oh.map_oura_workouts({"data": [workout_row(distance=None, calories=None)]})[0]
    assert w.distance_m is None and w.calories is None
    w = oh.map_oura_workouts({"data": [workout_row(distance=0, calories=0)]})[0]
    assert w.distance_m == 0 and w.calories == 0


def test_oura_malformed_workout_rows_are_skipped_not_an_endpoint_failure(caplog):
    rows = ["junk", None, workout_row(id=7), workout_row()]
    assert [w.external_id for w in oh.map_oura_workouts({"data": rows})] == ["oura:workout-abc123"]
    assert [r.getMessage() for r in caplog.records] == ["skipped 3 malformed Oura workout row(s)"]


def test_oura_workout_fractional_offset_and_title_bound():
    w = oh.map_oura_workouts(
        {
            "data": [
                workout_row(
                    start_datetime="2024-01-15T23:30:00+05:45",
                    end_datetime="2024-01-16T00:30:00+05:45",
                    label="x" * 250,
                )
            ]
        }
    )[0]
    assert w.tz_offset_min == 345
    assert len(w.title) == 200


@pytest.mark.parametrize(
    "activity,expected",
    [
        ("indoor_cycling", "cycling"),
        ("indoor_rowing", "rowing"),
        ("football", "sport"),
        ("soccer", "sport"),
        ("tennis", "sport"),
        ("badminton", "sport"),
        ("volleyball", "sport"),
        ("golf", "sport"),
        ("ice_hockey", "sport"),
        ("skiing", "sport"),
    ],
)
def test_oura_workout_alias_targets_are_independent_literals(activity, expected):
    assert (
        oh.map_oura_workouts({"data": [workout_row(activity=activity)]})[0].activity_type
        == expected
    )


@pytest.mark.parametrize("field", ["distance", "calories"])
@pytest.mark.parametrize(
    "value",
    [10**400, float("nan"), float("inf"), -10, True, "350.5", [], {}],
    ids=["huge-json-int", "nan", "infinity", "negative", "boolean", "string", "list", "object"],
)
def test_oura_malformed_workout_totals_are_counted_without_hiding_good_rows(field, value, caplog):
    rows = [
        workout_row(),
        workout_row(id="private-workout-id", **{field: value}),
        workout_row(id="next-workout"),
    ]
    mapped = oh.map_oura_workouts({"data": rows})
    assert [w.external_id for w in mapped] == ["oura:workout-abc123", "oura:next-workout"]
    assert [(w.distance_m, w.calories, w.elapsed_seconds) for w in mapped] == [
        (5000.0, 350.5, 3600),
        (5000.0, 350.5, 3600),
    ]
    assert all(w.moving_seconds is None for w in mapped)
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura workout row(s)"]


@pytest.mark.parametrize(
    "changes",
    [
        {"start_datetime": "0001-01-01T00:00:00+14:00"},
        {"end_datetime": "9999-12-31T23:59:59-14:00"},
        {"start_datetime": []},
        {"end_datetime": {}},
        {"start_datetime": "2024-01-15T23:30:00+15:00"},
        {"start_datetime": "2024-01-15T23:30:00-13:00"},
        {"activity": []},
        {"activity": {}},
        {"activity": 7},
        {"label": []},
        {"label": {}},
    ],
    ids=[
        "utc-underflow",
        "utc-overflow",
        "list-start",
        "object-end",
        "offset-too-high",
        "offset-too-low",
        "list-type",
        "object-type",
        "numeric-type",
        "list-label",
        "object-label",
    ],
)
def test_oura_malformed_workout_times_and_types_are_counted_without_hiding_good_rows(
    changes, caplog
):
    rows = [
        workout_row(),
        workout_row(id="private-workout-id", **changes),
        workout_row(id="next-workout"),
    ]
    mapped = oh.map_oura_workouts({"data": rows})
    assert [w.external_id for w in mapped] == ["oura:workout-abc123", "oura:next-workout"]
    assert [w.elapsed_seconds for w in mapped] == [3600, 3600]
    assert all(w.moving_seconds is None for w in mapped)
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura workout row(s)"]


def test_oura_workout_malformed_diagnostics_are_aggregate_counts(caplog):
    body = {"data": [workout_row(), *[workout_row(activity=[]) for _ in range(100)]]}
    assert [w.external_id for w in oh.map_oura_workouts(body)] == ["oura:workout-abc123"]
    assert [r.getMessage() for r in caplog.records] == ["skipped 100 malformed Oura workout row(s)"]


def test_oura_workout_changed_offset_uses_utc_elapsed_time():
    w = oh.map_oura_workouts(
        {
            "data": [
                workout_row(
                    start_datetime="2024-01-15T23:30:00-04:00",
                    end_datetime="2024-01-16T00:30:00-05:00",
                )
            ]
        }
    )[0]
    assert w.start.isoformat() == "2024-01-15T23:30:00-04:00"
    assert w.end.isoformat() == "2024-01-16T00:30:00-05:00"
    assert w.tz_offset_min == -240
    assert w.elapsed_seconds == 7200 and w.moving_seconds is None


def test_oura_workout_unknown_activity_retains_label_as_title():
    w = oh.map_oura_workouts(
        {"data": [workout_row(activity="unknown_activity", label="Vendor activity label")]}
    )[0]
    assert w.activity_type == "other"
    assert w.title == "Vendor activity label"


def test_oura_workout_vendor_id_at_storage_boundary():
    w = oh.map_oura_workouts({"data": [workout_row(id="x" * 115)]})[0]
    assert w.external_id == "oura:" + "x" * 115


@pytest.mark.parametrize("activity,expected", list(oh._OURA_ACTIVITY_TYPES.items()))
def test_oura_every_declared_activity_mapping(activity, expected):
    assert (
        oh.map_oura_workouts({"data": [workout_row(activity=activity)]})[0].activity_type
        == expected
    )


SINCE = dt.datetime(2024, 1, 1, tzinfo=dt.UTC)
UNTIL = dt.datetime(2024, 2, 1, tzinfo=dt.UTC)
EMPTY = {"data": [], "next_token": None}


async def fetch(handler, since=SINCE, until=UNTIL, scopes=None):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await oh._fetch_oura(client, "token", since, until, scopes=scopes)


def endpoint(request) -> str:
    return request.url.path.rsplit("/", 1)[-1]


async def test_oura_activity_pages_fixed_window_and_hr_chunks():
    requests = []

    def handler(request):
        requests.append(request)
        token = request.url.params.get("next_token")
        if endpoint(request) == "sleep":
            return httpx.Response(200, json={"data": [sleep_row()], "next_token": None})
        if endpoint(request) == "workout":
            return httpx.Response(
                200,
                json={
                    "data": [workout_row(id="second" if token else "first")],
                    "next_token": None if token else "next",
                },
            )
        return httpx.Response(200, json=EMPTY)

    until = dt.datetime(2024, 3, 2, tzinfo=dt.UTC)
    result = await fetch(handler, until=until)
    assert result.failures == [] and result.unavailable == []
    assert len(result.nights) == 1
    assert [w.external_id for w in result.workouts] == ["oura:first", "oura:second"]
    assert len([r for r in requests if endpoint(r) == "sleep"]) == 1, (
        "one detailed sleep pull feeds both vitals and nights"
    )
    workouts = [r for r in requests if endpoint(r) == "workout"]
    assert len(workouts) == 2
    for request in workouts:
        assert request.url.params["start_date"] == "2024-01-01"
        assert request.url.params["end_date"] == "2024-03-02"
    hr = [r for r in requests if endpoint(r) == "heartrate"]
    assert len(hr) == 3  # 61 days: 30 + 30 + 1
    for request in hr:
        a = dt.datetime.fromisoformat(request.url.params["start_datetime"])
        b = dt.datetime.fromisoformat(request.url.params["end_datetime"])
        assert a.utcoffset() == dt.timedelta(0) and b.utcoffset() == dt.timedelta(0)
        assert b - a <= dt.timedelta(days=30)
    assert dt.datetime.fromisoformat(hr[-1].url.params["end_datetime"]) == until


async def test_oura_old_grant_403_marks_new_scopes_unavailable_and_keeps_existing_data():
    def handler(request):
        if endpoint(request) in {"workout", "vO2_max", "daily_spo2"}:
            return httpx.Response(403, json={"detail": "scope not granted"})
        if endpoint(request) == "sleep":
            return httpx.Response(200, json={"data": [sleep_row()], "next_token": None})
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert result.failures == []
    assert sorted(result.unavailable) == ["daily_spo2", "vO2_max", "workout"]
    assert result.nights and result.samples and not result.workouts


@pytest.mark.parametrize("spo2_scope", ["spo2", "spo2Daily"])
async def test_oura_recorded_scopes_skip_missing_endpoints_and_spo2daily_still_counts(spo2_scope):
    requested = []

    def handler(request):
        requested.append(endpoint(request))
        return httpx.Response(200, json=EMPTY)

    # Earlier grants recorded `spo2Daily`: daily_spo2 is still fetched. workout and vO2_max
    # are missing from the recorded grant, so they are never requested.
    scopes = frozenset({"personal", "daily", "heartrate", spo2_scope})
    result = await fetch(handler, scopes=scopes)
    assert "daily_spo2" in requested
    assert "workout" not in requested and "vO2_max" not in requested
    assert sorted(result.unavailable) == ["vO2_max", "workout"]
    assert result.failures == []


@pytest.mark.parametrize("name", ["workout", "vO2_max", "daily_spo2", "sleep", "heartrate"])
async def test_oura_401_always_propagates_even_on_scope_optional_endpoints(name):
    def handler(request):
        if endpoint(request) == name:
            return httpx.Response(401, json={"detail": "expired"})
        return httpx.Response(200, json=EMPTY)

    with pytest.raises(oh.OAuthUnauthorized):
        await fetch(handler)


async def test_oura_scope_optional_server_error_is_a_failure_not_unavailable():
    def handler(request):
        if endpoint(request) == "workout":
            return httpx.Response(500, json={"detail": "temporary"})
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert result.failures == ["workout"] and result.unavailable == []


async def test_oura_later_workout_page_failure_keeps_first_page_and_marks_partial():
    def handler(request):
        if endpoint(request) == "workout":
            if request.url.params.get("next_token"):
                return httpx.Response(500, json={"detail": "temporary"})
            return httpx.Response(200, json={"data": [workout_row()], "next_token": "next"})
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert len(result.workouts) == 1
    assert "workout" in result.failures


@pytest.mark.parametrize("terminal", ["204", "empty-body", "absent", "null", "empty-cursor"])
async def test_oura_sleep_collection_finalizes_on_every_successful_termination(terminal):
    def handler(request):
        if endpoint(request) == "sleep":
            token = request.url.params.get("next_token")
            if token == "last":
                if terminal == "204":
                    return httpx.Response(204)
                if terminal == "empty-body":
                    return httpx.Response(200, content=b"")
                body = {"data": []}
                if terminal != "absent":
                    body["next_token"] = None if terminal == "null" else ""
                return httpx.Response(200, json=body)
            row = sleep_row() if token else sleep_row(total_sleep_duration=18000, average_hrv=99)
            return httpx.Response(
                200, json={"data": [row], "next_token": "last" if token else "next"}
            )
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert result.failures == [] and result.unavailable == []
    assert [n.duration_min for n in result.nights] == [450]
    assert [(s.metric_type.value, s.value) for s in result.samples] == [
        ("hrv", 52.5),
        ("resting_heart_rate", 48),
        ("respiratory_rate", 14.2),
    ]


@pytest.mark.parametrize(
    "broken", ["server-error", "json-null", "malformed-page", "repeat", "malformed-cursor"]
)
async def test_oura_partial_sleep_collection_maps_nothing_and_holds_the_cursor(broken):
    # The per-day main-period selection needs every page, so a failed later page maps none.
    def handler(request):
        if endpoint(request) == "sleep":
            if request.url.params.get("next_token"):
                if broken == "server-error":
                    return httpx.Response(500, json={"detail": "temporary"})
                if broken == "json-null":
                    return httpx.Response(200, content=b"null")
                if broken == "malformed-page":
                    return httpx.Response(200, json={"data": "not a list"})
                return httpx.Response(
                    200,
                    json={
                        "data": [sleep_row()],
                        "next_token": "next" if broken == "repeat" else 7,
                    },
                )
            return httpx.Response(200, json={"data": [sleep_row()], "next_token": "next"})
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert "sleep" in result.failures
    assert result.nights == []
    assert result.samples == []


@pytest.mark.parametrize("status", [204, 200], ids=["204", "empty-body"])
async def test_oura_sleep_finalization_mapper_error_is_a_failure(monkeypatch, status):
    def explode(body):
        raise RecursionError("deep")

    monkeypatch.setattr(oh, "map_oura_nights", explode)

    def handler(request):
        if endpoint(request) == "sleep":
            if request.url.params.get("next_token"):
                return httpx.Response(status, content=b"")
            return httpx.Response(200, json={"data": [sleep_row()], "next_token": "next"})
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert result.failures == ["sleep"]
    assert result.nights == [] and result.samples == []


@pytest.mark.parametrize("broken", ["repeat", "malformed"])
async def test_oura_repeated_cursor_and_malformed_page_are_failures_not_loops(broken):
    def handler(request):
        if endpoint(request) == "workout":
            if request.url.params.get("next_token") and broken == "malformed":
                return httpx.Response(200, json={"data": "not a list", "next_token": None})
            return httpx.Response(200, json={"data": [workout_row()], "next_token": "same"})
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert "workout" in result.failures
    assert result.workouts


async def test_oura_mapper_recursion_error_is_classified_by_isolate_subfetch(monkeypatch):
    def explode(body):
        raise RecursionError("deep")

    monkeypatch.setattr(oh, "map_oura_workouts", explode)

    def handler(request):
        if endpoint(request) == "workout":
            return httpx.Response(200, json={"data": [workout_row()], "next_token": None})
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert result.failures == ["workout"] and result.workouts == []


async def test_oura_malformed_items_are_skipped_without_a_failure():
    def handler(request):
        if endpoint(request) == "workout":
            return httpx.Response(200, json={"data": ["junk", workout_row()], "next_token": None})
        if endpoint(request) == "sleep":
            return httpx.Response(200, json={"data": [7, sleep_row()], "next_token": None})
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert result.failures == []
    assert len(result.workouts) == 1 and len(result.nights) == 1


async def test_oura_workouts_beyond_captured_until_are_filtered():
    def handler(request):
        data = (
            [
                workout_row(
                    start_datetime="2024-02-01T00:00:00Z", end_datetime="2024-02-01T01:00:00Z"
                )
            ]
            if endpoint(request) == "workout"
            else []
        )
        return httpx.Response(200, json={"data": data, "next_token": None})

    result = await fetch(handler)
    assert result.workouts == []


async def test_oura_sleep_selection_spans_pages_for_both_nights_and_vitals():
    def handler(request):
        if endpoint(request) == "sleep":
            later_page = bool(request.url.params.get("next_token"))
            row = sleep_row(
                id="winner" if later_page else "shorter",
                total_sleep_duration=27000 if later_page else 18000,
                average_hrv=42 if later_page else 99,
            )
            return httpx.Response(
                200, json={"data": [row], "next_token": None if later_page else "next"}
            )
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert result.failures == []
    assert [n.duration_min for n in result.nights] == [450]
    assert [s.value for s in result.samples if s.metric_type.value == "hrv"] == [42]


async def test_oura_sleep_collector_counts_malformed_items_without_logging_payloads(caplog):
    def handler(request):
        if endpoint(request) == "sleep":
            return httpx.Response(
                200, json={"data": ["private-sleep-id", sleep_row()], "next_token": None}
            )
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert result.failures == [] and len(result.nights) == 1
    assert [r.getMessage() for r in caplog.records] == [
        "skipped 1 malformed Oura sleep collection row(s)"
    ]


@pytest.mark.parametrize("kind", ["sleep", "workout"])
async def test_oura_fetch_counts_conversion_errors_and_keeps_surrounding_rows(kind, caplog):
    def handler(request):
        if endpoint(request) == kind:
            if kind == "sleep":
                rows = [
                    sleep_row(),
                    sleep_row(total_sleep_duration=10**400),
                    sleep_row(bedtime_start="0001-01-01T00:00:00+14:00"),
                    sleep_row(type=[]),
                    sleep_row(
                        bedtime_start="2024-01-16T23:00:00+02:00",
                        bedtime_end="2024-01-17T07:00:00+02:00",
                    ),
                ]
            else:
                rows = [
                    workout_row(id="first"),
                    workout_row(calories=10**400),
                    workout_row(start_datetime="0001-01-01T00:00:00+14:00"),
                    workout_row(id="second"),
                ]
            return httpx.Response(200, json={"data": rows, "next_token": None})
        return httpx.Response(200, json=EMPTY)

    result = await fetch(handler)
    assert result.failures == []
    if kind == "sleep":
        assert len(result.nights) == 2
        assert "skipped 3 malformed Oura sleep row(s)" in caplog.messages
    else:
        assert [w.external_id for w in result.workouts] == ["oura:first", "oura:second"]
        assert caplog.messages == ["skipped 2 malformed Oura workout row(s)"]
