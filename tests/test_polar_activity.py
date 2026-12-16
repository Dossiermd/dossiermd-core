from __future__ import annotations

import datetime
import json
import logging

import httpx
import pytest

from app.services import oauth_health as oh
from app.services.connector_activity import night_of, performed_on


def sleep_body(**changes):
    body = {
        "date": "2024-01-15",
        "sleep_start_time": "2024-01-14T23:00:00+02:00",
        "sleep_end_time": "2024-01-15T07:00:00+02:00",
        "light_sleep": 14400,
        "deep_sleep": 5400,
        "rem_sleep": 7200,
        "sleep_score": 82,
        "hypnogram": {
            "04:00": 2,
            "23:30": 2,
            "02:30": 1,
            "23:00": 0,
            "00:30:00": 4,
        },
    }
    body.update(changes)
    return body


def stage_rows(night):
    return [(s.stage, s.start.isoformat(), s.end.isoformat()) for s in night.stages]


def test_polar_sleep_midnight_out_of_order_and_local_wake_date():
    night = oh.map_polar_sleep(sleep_body(date="2024-01-14"))
    assert night is not None
    assert night_of(night) == datetime.date(2024, 1, 15)
    assert night.tz_offset_min == 120
    assert night.duration_min == 450  # stage seconds / 60, not 480 min in bed
    assert stage_rows(night) == [
        ("awake", "2024-01-14T23:00:00+02:00", "2024-01-14T23:30:00+02:00"),
        ("light", "2024-01-14T23:30:00+02:00", "2024-01-15T00:30:00+02:00"),
        ("deep", "2024-01-15T00:30:00+02:00", "2024-01-15T02:30:00+02:00"),
        ("rem", "2024-01-15T02:30:00+02:00", "2024-01-15T04:00:00+02:00"),
        ("light", "2024-01-15T04:00:00+02:00", "2024-01-15T07:00:00+02:00"),
    ]
    assert "quality" not in vars(night)


@pytest.mark.parametrize("unknown", [5, 99, "bad"])
def test_polar_unknown_stage_is_a_gap_not_a_merge(unknown):
    night = oh.map_polar_sleep(
        sleep_body(
            hypnogram={
                "01:00": 2,
                "00:00": unknown,
                "23:30": 3,
                "23:00": 2,
            }
        )
    )
    assert [(s.stage, s.start.hour, s.end.hour) for s in night.stages] == [
        ("light", 23, 0),
        ("light", 1, 7),
    ]
    assert len(night.stages) == 2  # 2/3 merge; never merge through a gap


def test_polar_bounds_drop_keys_outside_session_and_close_last_interval():
    night = oh.map_polar_sleep(
        sleep_body(
            hypnogram={
                "08:00": 4,
                "07:00": 4,
                "23:00": 1,
            }
        )
    )
    assert stage_rows(night) == [
        ("rem", "2024-01-14T23:00:00+02:00", "2024-01-15T07:00:00+02:00"),
    ]
    assert all(night.start <= s.start < s.end <= night.end for s in night.stages)


def test_polar_terminal_unknown_stage_leaves_a_gap_until_wake():
    night = oh.map_polar_sleep(sleep_body(hypnogram={"23:00": 2, "06:00": 5}))
    assert len(night.stages) == 1
    assert night.stages[0].end.isoformat() == "2024-01-15T06:00:00+02:00"
    assert night.stages[0].end < night.end


def test_polar_reference_example_first_stage_starts_at_sleep_start():
    # Verbatim from the AccessLink reference: a 00:39:07 start with minute-truncated keys.
    # Anchoring on 00:39:07 sorted "00:39" after the wrap and silently dropped the first stage.
    night = oh.map_polar_sleep(
        {
            "date": "2020-01-01",
            "sleep_start_time": "2020-01-01T00:39:07+03:00",
            "sleep_end_time": "2020-01-01T09:19:37+03:00",
            "light_sleep": 1000,
            "deep_sleep": 1000,
            "rem_sleep": 1000,
            "unrecognized_sleep_stage": 1000,
            "sleep_score": 80,
            "hypnogram": {"00:39": 2, "00:50": 3, "01:23": 5},
        }
    )
    assert night is not None and night.duration_min == 50
    assert stage_rows(night) == [
        ("light", "2020-01-01T00:39:07+03:00", "2020-01-01T01:23:00+03:00"),
    ]
    assert night.stages[0].start == night.start


@pytest.mark.parametrize("wake_offset", ["+03:00", "+01:00"])
def test_polar_sleep_offset_change_preserves_night_without_stage_intervals(wake_offset):
    # Clock-only keys cannot establish stage chronology when the bounds' offsets differ.
    night = oh.map_polar_sleep(
        sleep_body(
            sleep_end_time=f"2024-01-15T07:00:00{wake_offset}",
            light_sleep=10800,
        )
    )
    assert night is not None
    assert night.start.isoformat() == "2024-01-14T23:00:00+02:00"
    assert night.end.isoformat() == f"2024-01-15T07:00:00{wake_offset}"
    assert night.start.utcoffset() == datetime.timedelta(minutes=120)
    assert night.tz_offset_min == 120
    assert night.end.utcoffset() == datetime.timedelta(
        minutes=180 if wake_offset == "+03:00" else 60
    )
    assert night_of(night) == datetime.date(2024, 1, 15)
    assert night.duration_min == 390
    assert night.stages == []


def test_polar_empty_hypnogram_still_has_asleep_total():
    night = oh.map_polar_sleep(sleep_body(hypnogram=None))
    assert night.stages == []
    assert night.duration_min == 450


@pytest.mark.parametrize(
    "changes",
    [
        {"sleep_start_time": "2024-01-14T23:00:00"},
        {"sleep_end_time": "2024-01-14T22:00:00+02:00"},
        {"hypnogram": {"25:00": 4}},
        {"hypnogram": {"23:00": 2, "23:00:00": 4}},
        {"light_sleep": -1},
    ],
)
def test_polar_malformed_sleep_is_a_mapper_failure(changes):
    with pytest.raises((ValueError, TypeError)):
        oh.map_polar_sleep(sleep_body(**changes))


@pytest.mark.parametrize("field", ["sleep_start_time", "sleep_end_time"])
@pytest.mark.parametrize("value", [None, 123, 1.5, True, [], {}])
def test_polar_non_string_sleep_bounds_raise_isolated_value_error(field, value):
    with pytest.raises(ValueError, match="Polar sleep bounds must be strings"):
        oh.map_polar_sleep(sleep_body(**{field: value}))


def test_polar_no_asleep_total_is_not_a_zero_length_night():
    assert oh.map_polar_sleep(sleep_body(light_sleep=0, deep_sleep=0, rem_sleep=0)) is None


@pytest.mark.parametrize(
    ("field", "duration_min"),
    [("light_sleep", 210), ("deep_sleep", 360), ("rem_sleep", 330)],
)
@pytest.mark.parametrize("absent", [True, False])
def test_polar_absent_or_none_stage_total_counts_as_zero(field, duration_min, absent):
    body = sleep_body(**{field: None})
    if absent:
        body.pop(field)
    night = oh.map_polar_sleep(body)
    assert night is not None
    assert night.duration_min == duration_min


@pytest.mark.parametrize("field", ["light_sleep", "deep_sleep", "rem_sleep"])
@pytest.mark.parametrize("value", ["", False, True, 0.0, 1.5, "0", [], {}, -1])
def test_polar_present_invalid_stage_total_rejects_night(field, value):
    with pytest.raises(ValueError, match="Invalid Polar sleep stage total"):
        oh.map_polar_sleep(sleep_body(**{field: value}))


@pytest.mark.parametrize(
    ("wake_offset", "seconds", "duration_min"),
    [("+02:00", 28800, 480), ("+03:00", 25200, 420), ("+01:00", 32400, 540)],
)
def test_polar_asleep_total_equal_to_offset_aware_span_is_accepted(
    wake_offset, seconds, duration_min
):
    night = oh.map_polar_sleep(
        sleep_body(
            sleep_end_time=f"2024-01-15T07:00:00{wake_offset}",
            light_sleep=seconds,
            deep_sleep=0,
            rem_sleep=0,
        )
    )
    assert night is not None
    assert night.duration_min == duration_min


@pytest.mark.parametrize(
    ("wake_offset", "seconds"),
    [("+02:00", 28801), ("+03:00", 25201), ("+01:00", 32401)],
)
def test_polar_asleep_total_over_offset_aware_span_rejects_before_rounding(wake_offset, seconds):
    with pytest.raises(ValueError, match="Polar sleep exceeds time in bed"):
        oh.map_polar_sleep(
            sleep_body(
                sleep_end_time=f"2024-01-15T07:00:00{wake_offset}",
                light_sleep=seconds,
                deep_sleep=0,
                rem_sleep=0,
            )
        )


@pytest.mark.parametrize(("seconds", "duration_min"), [(89, 1), (90, 2), (91, 2)])
def test_polar_valid_asleep_total_rounds_to_whole_minutes(seconds, duration_min):
    night = oh.map_polar_sleep(sleep_body(light_sleep=seconds, deep_sleep=0, rem_sleep=0))
    assert night is not None
    assert type(night.duration_min) is int
    assert night.duration_min == duration_min


@pytest.mark.parametrize("changes", [{"light_sleep": 28801}, {"light_sleep": False}])
def test_polar_malformed_night_is_skipped_and_counted_beside_valid_sibling(changes, caplog):
    # Reuse phase 1's row-isolation mechanism for the Polar sleep list fetch.
    def map_night(body):
        night = oh.map_polar_sleep(body)
        return [night] if night is not None else []

    nights = oh._map_rows([sleep_body(**changes), sleep_body()], "Polar sleep", map_night)
    assert len(nights) == 1
    assert night_of(nights[0]) == datetime.date(2024, 1, 15)
    assert nights[0].duration_min == 450
    assert stage_rows(nights[0]) == [
        ("awake", "2024-01-14T23:00:00+02:00", "2024-01-14T23:30:00+02:00"),
        ("light", "2024-01-14T23:30:00+02:00", "2024-01-15T00:30:00+02:00"),
        ("deep", "2024-01-15T00:30:00+02:00", "2024-01-15T02:30:00+02:00"),
        ("rem", "2024-01-15T02:30:00+02:00", "2024-01-15T04:00:00+02:00"),
        ("light", "2024-01-15T04:00:00+02:00", "2024-01-15T07:00:00+02:00"),
    ]
    assert caplog.messages == ["skipped 1 malformed Polar sleep row(s)"]


def exercise_body(**changes):
    body = {
        "id": "ABC123",
        "upload_time": "2024-01-15T08:00:00.000Z",
        "sport": "RUNNING",
        "detailed_sport_info": "RUNNING_TRAIL",
        "device": "Polar Vantage V3",
        "start_time": "2024-01-15T00:30:00",
        "start_time_utc_offset": 120,
        "duration": "PT1H2M3.5S",
        "heart_rate": {"average": 135, "maximum": 171},
        "calories": 543,
        "distance": 12345,
        "has_route": False,
    }
    body.update(changes)
    return body


@pytest.mark.parametrize(
    "offset, utc_start",
    [
        (120, "2024-01-14T22:30:00+00:00"),
        (-300, "2024-01-15T05:30:00+00:00"),
        (330, "2024-01-14T19:00:00+00:00"),
    ],
)
def test_polar_exercise_binds_offset_without_shifting_local_clock(offset, utc_start):
    workout = oh.map_polar_exercise(exercise_body(start_time_utc_offset=offset))
    assert workout.start.hour == 0 and workout.start.minute == 30
    assert workout.start.astimezone(datetime.UTC).isoformat() == utc_start
    assert performed_on(workout) == datetime.date(2024, 1, 15)
    assert workout.tz_offset_min == offset
    assert workout.external_id == "polar:ABC123"
    assert (workout.end - workout.start).total_seconds() == 3723.5
    assert workout.elapsed_seconds == 3723
    assert workout.moving_seconds is None  # elapsed is not vendor moving time
    assert workout.avg_hr == 135 and workout.max_hr == 171
    # Documented as kilocalories and metres: passed through unchanged.
    assert workout.calories == 543 and workout.distance_m == 12345
    assert workout.route_points is None and workout.route_truncated is False


def test_polar_aware_start_is_not_double_offset_and_conflict_is_rejected():
    workout = oh.map_polar_exercise(exercise_body(start_time="2024-01-15T00:30:00+02:00"))
    assert workout.start.astimezone(datetime.UTC).hour == 22
    with pytest.raises(ValueError):
        oh.map_polar_exercise(exercise_body(start_time="2024-01-15T00:30:00Z"))


def test_polar_exercise_date_only_start_is_rejected():
    with pytest.raises(ValueError):
        oh.map_polar_exercise(exercise_body(start_time="2024-01-15"))


@pytest.mark.parametrize(
    "duration, seconds",
    [
        ("PT30M", 1800),
        ("PT45.25S", 45.25),
        ("P1DT2H", 93600),
        ("P1W", 604800),
    ],
)
def test_polar_iso_duration(duration, seconds):
    assert oh._polar_duration(duration).total_seconds() == seconds


@pytest.mark.parametrize("duration", ["PT", "PT0S", "P1M", "P1DT", "-PT3M", "yesterday"])
def test_polar_invalid_duration_is_not_invented(duration):
    with pytest.raises(ValueError):
        oh.map_polar_exercise(exercise_body(duration=duration))


@pytest.mark.parametrize(
    "sport, detailed, expected",
    [
        ("RUNNING", "RUNNING_TRAIL", "running"),
        ("RUNNING", "NEW_RUNNING_DETAIL", "running"),
        ("CYCLING", "INDOOR_CYCLING", "cycling"),
        ("OTHER", "CYCLING_MOUNTAIN_BIKE", "cycling"),
        ("OTHER", "FITNESS_INDOOR_ROWING", "rowing"),
        ("OTHER", "HIKING", "walking"),
        ("OTHER", "FITNESS_YOGA", "yoga"),
        ("STRENGTH_TRAINING", None, "strength_training"),
        ("OTHER", "JUMP_ROPE", "cardio"),
        ("OTHER", "KICKBOXING_MARTIAL_ARTS", "sport"),
        ("MULTISPORT", None, "mixed"),
        ("NEW_SPORT", "NEW_DETAIL", "sport"),
    ],
)
def test_polar_sport_detail_precedes_sport_fallback(sport, detailed, expected):
    workout = oh.map_polar_exercise(exercise_body(sport=sport, detailed_sport_info=detailed))
    assert workout.activity_type == expected


@pytest.mark.parametrize("field", ["sport", "detailed_sport_info"])
@pytest.mark.parametrize("value", [[], {}, ["RUNNING"], {"name": "RUNNING"}, 1, False])
def test_polar_malformed_sport_field_keeps_exercise_with_generic_activity(field, value):
    workout = oh.map_polar_exercise(exercise_body(**{field: value}))
    assert workout is not None
    assert workout.activity_type == "sport"
    assert workout.external_id == "polar:ABC123"
    assert workout.elapsed_seconds == 3723


BOUND_START = datetime.datetime(
    2024, 1, 15, 0, 30, tzinfo=datetime.timezone(datetime.timedelta(minutes=120))
)


def test_polar_route_maps_time_and_keeps_fixes_without_time():
    points, truncated = oh._polar_route(
        [
            {"latitude": 51.5, "longitude": -0.1, "time": "PT0S"},
            {"latitude": 51.5009, "longitude": -0.1, "time": "PT210.026S"},
            {"latitude": 51.5018, "longitude": -0.1},
            {"latitude": 999, "longitude": -0.1},
            {"latitude": None, "longitude": None},
        ],
        BOUND_START,
    )
    assert points == [
        {
            "lat": 51.5,
            "lng": -0.1,
            "t": datetime.datetime(2024, 1, 14, 22, 30, tzinfo=datetime.UTC).timestamp(),
        },
        {
            "lat": 51.5009,
            "lng": -0.1,
            "t": datetime.datetime(2024, 1, 14, 22, 33, 30, 26000, tzinfo=datetime.UTC).timestamp(),
        },
        {"lat": 51.5018, "lng": -0.1},
    ]
    assert truncated is False


@pytest.mark.parametrize("bad_time", ["bad-clock", "PT", "-PT3S", 12, None, ""])
def test_polar_route_cap_and_invalid_optional_time_keep_the_coordinate(monkeypatch, bad_time):
    monkeypatch.setattr(oh, "MAX_ROUTE_POINTS", 2)
    points, truncated = oh._polar_route(
        [
            {"latitude": 51.5, "longitude": -0.1, "time": bad_time},
            {"latitude": 51.5009, "longitude": -0.1},
            {"latitude": 51.5018, "longitude": -0.1},
        ],
        BOUND_START,
    )
    assert points == [{"lat": 51.5, "lng": -0.1}, {"lat": 51.5009, "lng": -0.1}]
    assert truncated is True


@pytest.mark.parametrize("raw", [None, []])
def test_polar_absent_route_is_no_route(raw):
    assert oh._polar_route(raw, BOUND_START) == (None, False)


@pytest.mark.parametrize("raw", ["not-a-list", "", {}, {"route": []}, 0, False])
def test_polar_malformed_route_shape_raises_for_the_caller_to_skip(raw):
    with pytest.raises(TypeError):
        oh._polar_route(raw, BOUND_START)


@pytest.mark.parametrize(
    "changes",
    [
        {"id": None},
        {"start_time": None},
        {"duration": None},
        {"start_time_utc_offset": None},
    ],
)
def test_polar_missing_required_exercise_fields_are_skipped(changes):
    assert oh.map_polar_exercise(exercise_body(**changes)) is None


def test_polar_exercise_without_offset_key_is_skipped():
    # Every AccessLink exercise field is `required: false`; an absent key must not KeyError.
    body = exercise_body()
    del body["start_time_utc_offset"]
    assert oh.map_polar_exercise(body) is None


@pytest.mark.parametrize(
    "changes",
    [
        {"start_time": 123},
        {"start_time": ["2024-01-15T00:30:00"]},
        {"duration": 3600},
        {"start_time_utc_offset": "120"},
        {"start_time_utc_offset": True},
    ],
)
def test_polar_wrong_typed_exercise_fields_raise_value_error(changes):
    with pytest.raises(ValueError):
        oh.map_polar_exercise(exercise_body(**changes))


@pytest.mark.parametrize("raw", [[1, 2], [None], [{"latitude": 999, "longitude": -0.1}]])
def test_polar_route_without_valid_fixes_is_no_route(raw):
    assert oh._polar_route(raw, BOUND_START) == (None, False)


def test_polar_route_keeps_valid_fixes_around_non_object_entry():
    points, truncated = oh._polar_route(
        [
            {"latitude": 51.5, "longitude": -0.1},
            None,
            {"latitude": 51.5009, "longitude": -0.1},
        ],
        BOUND_START,
    )
    assert points == [{"lat": 51.5, "lng": -0.1}, {"lat": 51.5009, "lng": -0.1}]
    assert truncated is False


def test_polar_route_cap_precedes_invalid_fix_filtering(monkeypatch):
    monkeypatch.setattr(oh, "MAX_ROUTE_POINTS", 2)
    points, truncated = oh._polar_route(
        [
            {"latitude": 51.5, "longitude": -0.1},
            None,
            {"latitude": 51.5009, "longitude": -0.1},
        ],
        BOUND_START,
    )
    assert points == [{"lat": 51.5, "lng": -0.1}]
    assert truncated is True


@pytest.mark.parametrize("offset", [-1440, 1440, 120.5])
def test_polar_exercise_invalid_offset_is_rejected(offset):
    with pytest.raises(ValueError, match="Invalid Polar exercise offset"):
        oh.map_polar_exercise(exercise_body(start_time_utc_offset=offset))


@pytest.mark.parametrize("identity", [123, "A" * 115])
def test_polar_exercise_invalid_identity_is_rejected(identity):
    with pytest.raises(ValueError, match="Invalid Polar exercise identity"):
        oh.map_polar_exercise(exercise_body(id=identity))


@pytest.mark.parametrize("field", ["distance", "calories"])
@pytest.mark.parametrize("value", [True, "123", -1, float("inf"), float("nan")])
def test_polar_exercise_invalid_optional_number_is_rejected(field, value):
    with pytest.raises(ValueError, match="Invalid Polar exercise number"):
        oh.map_polar_exercise(exercise_body(**{field: value}))


@pytest.mark.parametrize(
    "changes",
    [
        {"duration": "PT"},
        {"start_time": 123},
        {"start_time": "2024-01-15"},
        {"start_time_utc_offset": True},
        {"calories": -1},
        {"heart_rate": "bad"},
        {"start_time": "9999-12-31T23:59:00"},
    ],
)
def test_polar_malformed_exercise_is_skipped_and_counted_beside_valid_sibling(changes, caplog):
    # Reuse phase 1's row isolation for the exercise list fetch.
    def map_workout(body):
        workout = oh.map_polar_exercise(body)
        return [workout] if workout is not None else []

    workouts = oh._map_rows(
        [exercise_body(**changes), exercise_body()], "Polar exercise", map_workout
    )
    assert len(workouts) == 1
    assert workouts[0].external_id == "polar:ABC123"
    assert workouts[0].start.isoformat() == "2024-01-15T00:30:00+02:00"
    assert workouts[0].elapsed_seconds == 3723
    assert caplog.messages == ["skipped 1 malformed Polar exercise row(s)"]


UNTIL = datetime.datetime(2024, 1, 20, 12, tzinfo=datetime.UTC)


def sleep_night(wake, **changes):
    day = datetime.date.fromisoformat(wake)
    body = sleep_body(
        date=wake,
        sleep_start_time=f"{day - datetime.timedelta(days=1)}T23:00:00+02:00",
        sleep_end_time=f"{wake}T07:00:00+02:00",
    )
    body.update(changes)
    return body


async def run_nights(handler, until=UNTIL):
    result = oh.FetchResult(samples=[], failures=[])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as vendor:
        await oh._fetch_polar_nights(vendor, "TOKEN", until, result)
    return result


async def test_polar_sleep_is_one_list_call_and_keeps_late_synced_nights():
    seen = []

    def handler(request):
        assert request.url.host == "www.polaraccesslink.com"
        assert request.headers["Authorization"] == "Bearer TOKEN"
        seen.append((request.url.path, dict(request.url.params)))
        return httpx.Response(
            200,
            json={
                "nights": [
                    sleep_night("2024-01-02"),  # synced to Flow weeks late: no lower bound drops it
                    sleep_night("2024-01-15"),
                    sleep_night("2024-01-21"),  # starts after the captured `until`
                ]
            },
        )

    result = await run_nights(handler)
    assert seen == [("/v3/users/sleep", {})]
    assert [night_of(n) for n in result.nights] == [
        datetime.date(2024, 1, 2),
        datetime.date(2024, 1, 15),
    ]
    assert result.failures == []


@pytest.mark.parametrize(
    "status, content",
    [
        (204, b""),
        (200, b""),
        (200, b'{"nights":[]}'),
        (200, b"{}"),
    ],
)
async def test_polar_empty_sleep_list_is_successful_no_data(status, content):
    result = await run_nights(lambda request: httpx.Response(status, content=content))
    assert result.nights == [] and result.failures == []


@pytest.mark.parametrize(
    "status, content",
    [
        (403, b"forbidden"),
        (404, b"not found"),
        (429, b"rate limited"),
        (500, b"error"),
        (200, b"not-json"),
        (200, b'{"nights":"wrong-shape"}'),
        (200, b"[]"),
        (200, b"null"),
        (200, b'{"nights":null}'),
        (200, b"false"),
        (200, b'{"nights":[],"nights":[]}'),
    ],
)
async def test_polar_sleep_list_failure_holds_the_cursor(status, content):
    result = await run_nights(lambda request: httpx.Response(status, content=content))
    assert result.nights == []
    assert result.failures == ["polar_sleep"]


async def test_polar_sleep_list_over_the_data_cap_is_a_failure(monkeypatch):
    monkeypatch.setattr(oh, "DATA_MAX_BYTES", 64)
    body = json.dumps({"nights": [sleep_night("2024-01-15")]}).encode()
    result = await run_nights(lambda request: httpx.Response(200, content=body))
    assert result.nights == [] and result.failures == ["polar_sleep"]


@pytest.mark.parametrize(
    "bad",
    [
        "not-an-object",
        {"sleep_start_time": "bad"},
        sleep_night("2024-01-14", sleep_start_time=None),
        sleep_night("2024-01-14", sleep_end_time=123),
        sleep_night("2024-01-14", hypnogram={"25:00": 4}),
        sleep_night("2024-01-14", light_sleep="many"),
        sleep_night("2024-01-14", light_sleep=False),
        sleep_night("2024-01-14", light_sleep=""),
        sleep_night("2024-01-14", light_sleep=[]),
        sleep_night("2024-01-14", light_sleep={}),
        sleep_night("2024-01-14", deep_sleep=-1),
        sleep_night("2024-01-14", light_sleep=14400.0),
        sleep_night("2024-01-14", light_sleep=28800, deep_sleep=0, rem_sleep=60),
        sleep_night("2024-01-14", hypnogram={"23:00": 2, "23:00:00": 4}),
        sleep_body(
            sleep_start_time="9999-12-31T18:00:00+02:00",
            sleep_end_time="9999-12-31T23:00:00+02:00",
            light_sleep=7200,
            deep_sleep=0,
            rem_sleep=0,
            hypnogram={"19:00": 2, "01:00": 4},
        ),
    ],
)
async def test_polar_malformed_night_is_skipped_and_counted_not_a_failure(bad, caplog):
    caplog.set_level(logging.INFO, logger="dossiermd.oauth_health")
    result = await run_nights(
        lambda request: httpx.Response(200, json={"nights": [bad, sleep_night("2024-01-15")]})
    )
    assert [night_of(n) for n in result.nights] == [datetime.date(2024, 1, 15)]
    assert result.failures == []
    assert "polar_sleep: skipped 1 item(s)" in caplog.text


async def test_polar_sleep_401_propagates_for_forced_refresh():
    with pytest.raises(oh.OAuthUnauthorized):
        await run_nights(lambda request: httpx.Response(401))


async def test_polar_sleep_without_asleep_total_is_no_data_not_skipped(caplog):
    caplog.set_level(logging.INFO, logger="dossiermd.oauth_health")
    result = await run_nights(
        lambda request: httpx.Response(
            200,
            json={
                "nights": [
                    sleep_night("2024-01-14", light_sleep=None, deep_sleep=None, rem_sleep=None),
                    sleep_night("2024-01-15"),
                ]
            },
        )
    )
    assert [night_of(n) for n in result.nights] == [datetime.date(2024, 1, 15)]
    assert result.failures == []
    assert "skipped" not in caplog.text


async def test_polar_sleep_list_failure_keeps_other_collections():
    sample = oh.map_polar_continuous_hr(
        {
            "date": "2024-01-15",
            "heart_rate_samples": [{"sample_time": "10:00:00", "heart_rate": 61}],
        }
    )[0]
    night = oh.map_polar_sleep(sleep_night("2024-01-15"))
    workout = oh.map_polar_exercise(exercise_body())
    result = oh.FetchResult(
        samples=[sample],
        failures=["spo2"],
        unavailable=["existing_optional_collection"],
        nights=[night],
        workouts=[workout],
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(500))
    ) as vendor:
        await oh._fetch_polar_nights(vendor, "TOKEN", UNTIL, result)
    assert result.samples == [sample]
    assert result.nights == [night]
    assert result.workouts == [workout]
    assert result.unavailable == ["existing_optional_collection"]
    assert result.failures == ["spo2", "polar_sleep"]


def gps_detail(exercise_id="ABC123", points=2, **changes):
    body = exercise_body(
        id=exercise_id,
        has_route=True,
        route=[
            {
                "latitude": 51.5 + i * 1e-5,
                "longitude": -0.1,
                "time": f"PT{i}S",
                "satellites": 4,
                "fix": 1,
            }
            for i in range(points)
        ],
    )
    body.update(changes)
    return body


async def run_workouts(handler, until=UNTIL):
    result = oh._PolarFetch(samples=[], failures=[])
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as vendor:
        await oh._fetch_polar_workouts(vendor, "TOKEN", until, result)
    return result


async def attach(handler):
    workout = oh.map_polar_exercise(exercise_body(has_route=True))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as vendor:
        outcome = await oh._attach_polar_route(vendor, "TOKEN", workout)
    return outcome, workout


def test_polar_route_byte_cap_fits_the_point_cap_inside_the_data_cap():
    assert oh._POLAR_ROUTE_MAX_BYTES == min(oh.DATA_MAX_BYTES, oh.MAX_ROUTE_POINTS * 160)
    assert 1024 * 1024 < oh._POLAR_ROUTE_MAX_BYTES <= oh.DATA_MAX_BYTES


async def test_polar_exercise_list_never_asks_for_routes_and_keeps_late_uploads():
    seen = []

    def handler(request):
        seen.append((request.url.path, dict(request.url.params)))
        return httpx.Response(
            200,
            json=[
                # Recorded on 2 Jan, uploaded on 19 Jan: Polar selects by upload time.
                exercise_body(
                    id="LATE",
                    start_time="2024-01-02T07:00:00",
                    upload_time="2024-01-19T08:00:00.000Z",
                ),
                exercise_body(id="FIRST"),
                exercise_body(id="AFTER", start_time="2024-01-20T15:00:01"),  # 13:00:01Z > until
                exercise_body(id="FIRST"),  # a repeated identity is imported once
            ],
        )

    result = await run_workouts(handler)
    assert seen == [("/v3/exercises", {})]
    assert [w.external_id for w in result.workouts] == ["polar:LATE", "polar:FIRST"]
    assert result.failures == []


async def test_polar_exercise_list_records_route_hints_and_requests_no_route():
    # Regression: the fetcher used to pick routes by `upload_time >= since`, so a route the
    # budget deferred was lost once the cursor moved. It now only records hints; the
    # enrichment chooses candidates from stored rows.
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(
            200,
            json=[
                exercise_body(id="OLD", has_route=True, upload_time="2024-01-10T08:00:00.000Z"),
                exercise_body(id="INDOOR", has_route=False),
                exercise_body(id="NEW", has_route=True),
                exercise_body(id="NOUPLOAD", has_route=True, upload_time=None),
            ],
        )

    result = await run_workouts(handler)
    assert seen == ["/v3/exercises"]
    assert all(w.route_points is None for w in result.workouts)
    assert result.route_hints == {
        "polar:OLD": datetime.datetime(2024, 1, 10, 8, tzinfo=datetime.UTC),
        "polar:NEW": datetime.datetime(2024, 1, 15, 8, tzinfo=datetime.UTC),
        # No upload time: the bound start (00:30 at +02:00) dates it instead.
        "polar:NOUPLOAD": datetime.datetime(2024, 1, 14, 22, 30, tzinfo=datetime.UTC),
    }


async def test_polar_gps_route_over_one_mib_arrives_through_the_detail_not_the_list():
    # Regression: `/v3/exercises?route=true` inlined every route into one list body, so a
    # few GPS sessions blew the cap and failed the whole list. This detail alone is > 1 MiB.
    detail = json.dumps(gps_detail(points=20_000)).encode()
    assert len(detail) > 1024 * 1024
    seen = []

    def handler(request):
        seen.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, content=detail)

    outcome, workout = await attach(handler)
    assert outcome == "attached"
    assert seen == [("/v3/exercises/ABC123", {"route": "true"})]
    assert len(workout.route_points) == 20_000 and workout.route_truncated is False
    assert workout.distance_m == 12345  # the vendor total, not a route-derived one


@pytest.mark.parametrize(
    "status, content, expected",
    [
        (500, b"error", "transient"),  # stays pending; enrichment stops
        (429, b"", "rate_limited"),  # no Retry-After: phase 1 raises "rate_limited" at once
        (200, b"not-json", "transient"),
        (404, b"", "no_route"),  # "Exercise not found": terminal via not_found_empty=True
        (204, b"", "no_route"),
        (200, b'{"id": "OTHER"}', "no_route"),  # not the listed exercise
        (200, b'{"route": "wrong-shape"}', "no_route"),  # unusable route
        (200, b'{"route": []}', "no_route"),
    ],
)
async def test_polar_route_detail_outcomes_keep_the_summary(status, content, expected):
    outcome, workout = await attach(lambda request: httpx.Response(status, content=content))
    assert outcome == expected
    assert workout.route_points is None and workout.distance_m == 12345


async def test_polar_route_over_its_byte_cap_is_a_terminal_no_route(monkeypatch):
    monkeypatch.setattr(oh, "_POLAR_ROUTE_MAX_BYTES", 256)
    outcome, workout = await attach(lambda request: httpx.Response(200, json=gps_detail(points=50)))
    assert outcome == "no_route"
    assert workout.route_points is None and workout.distance_m == 12345


async def test_polar_route_detail_401_propagates_for_forced_refresh():
    with pytest.raises(oh.OAuthUnauthorized):
        await attach(lambda request: httpx.Response(401))


def test_polar_pending_memory_prunes_to_thirty_days_and_caps(monkeypatch):
    until = datetime.datetime(2024, 2, 20, tzinfo=datetime.UTC)
    old = int((until - datetime.timedelta(days=31)).timestamp())
    recent = int((until - datetime.timedelta(days=3)).timestamp())
    bundle = {
        "polar_route_pending": {
            "polar:OLD": [old, 0],
            "polar:NEW": [recent, 1],
            "polar:SPENT": [recent, 3],  # at the attempt cap: terminal
            "strava:1": [recent, 0],
            "polar:BARE": recent,  # not an [epoch, attempts] pair
            "polar:TEXT": ["x", 0],
            "polar:BOOL": [True, 0],
            "polar:NEGATIVE": [recent, -1],
        }
    }
    assert oh._polar_pending(bundle, until) == {"polar:NEW": (recent, 1)}
    assert oh._polar_pending({"polar_route_pending": ["x"]}, until) == {}
    assert oh._polar_pending({}, until) == {}
    monkeypatch.setattr(oh, "_POLAR_PENDING_CAP", 2)
    target = {}
    oh._set_polar_pending(target, {"polar:A": (1, 0), "polar:B": (3, 2), "polar:C": (2, 1)})
    assert target == {"polar_route_pending": {"polar:B": [3, 2], "polar:C": [2, 1]}}
    oh._set_polar_pending(target, {})
    assert target == {}


@pytest.mark.parametrize("status, content", [(204, b""), (200, b""), (200, b"[]")])
async def test_polar_empty_exercises_are_successful_no_data(status, content):
    result = await run_workouts(lambda request: httpx.Response(status, content=content))
    assert result.workouts == [] and result.failures == [] and result.route_hints == {}


@pytest.mark.parametrize(
    "bad",
    [
        "not-an-object",
        exercise_body(id="BAD", duration="broken"),
        exercise_body(id="BAD", start_time=123),  # non-string start
        exercise_body(id="BAD", start_time_utc_offset=None),  # every field is required: false
        exercise_body(id="BAD", heart_rate="fast"),
    ],
)
async def test_polar_malformed_exercise_is_skipped_and_counted_not_a_failure(bad, caplog):
    caplog.set_level(logging.INFO, logger="dossiermd.oauth_health")
    result = await run_workouts(
        lambda request: httpx.Response(200, json=[bad, exercise_body(id="GOOD")])
    )
    assert [w.external_id for w in result.workouts] == ["polar:GOOD"]
    assert result.failures == []
    assert "polar_exercises: skipped 1 item(s)" in caplog.text


@pytest.mark.parametrize(
    "status, content",
    [
        (500, b"error"),
        (200, b"not-json"),
        (200, b'{"exercises":"wrong-shape"}'),
        (200, b'[{"id":"one","id":"two"}]'),
    ],
)
async def test_polar_exercise_list_errors_and_non_strict_json_are_failures(status, content):
    result = await run_workouts(lambda request: httpx.Response(status, content=content))
    assert result.workouts == []
    assert result.failures == ["polar_exercises"]


async def test_polar_exercise_list_401_propagates_for_forced_refresh():
    with pytest.raises(oh.OAuthUnauthorized):
        await run_workouts(lambda request: httpx.Response(401))


async def test_polar_exercise_list_keeps_safe_raw_ids_before_mapping_or_hinting():
    result = await run_workouts(
        lambda request: httpx.Response(
            200,
            json=[
                exercise_body(id="MALFORMED", has_route=True, duration="broken"),
                exercise_body(id="MISSING", has_route=True, start_time=None),
                exercise_body(id="INDOOR", has_route=False),
                exercise_body(id="FUTURE", start_time="2024-01-21T00:30:00"),
                exercise_body(id="SAFE-Id_1", has_route=True),
                exercise_body(id="A" * 114, duration=None),
                exercise_body(id="A" * 115, duration=None),
                exercise_body(id="../UNSAFE", duration=None),
                exercise_body(id=123, duration=None),
                exercise_body(id=None),
                "not-an-object",
            ],
        )
    )
    assert result._listed_ids == {
        "polar:MALFORMED",
        "polar:MISSING",
        "polar:INDOOR",
        "polar:FUTURE",
        "polar:SAFE-Id_1",
        "polar:" + "A" * 114,
    }
    assert [w.external_id for w in result.workouts] == ["polar:INDOOR", "polar:SAFE-Id_1"]
    assert result.route_hints == {
        "polar:SAFE-Id_1": datetime.datetime(2024, 1, 15, 8, tzinfo=datetime.UTC)
    }
    assert result.failures == []


async def test_polar_exercise_list_raw_ids_distinguish_malformed_presence_from_absence():
    listed = await run_workouts(
        lambda request: httpx.Response(
            200, json=[exercise_body(id="PENDING", has_route=True, duration="broken")]
        )
    )
    absent = await run_workouts(lambda request: httpx.Response(200, json=[]))
    assert listed.workouts == absent.workouts == []
    assert listed.failures == absent.failures == []
    assert listed._listed_ids == {"polar:PENDING"}
    assert absent._listed_ids == set()


async def test_polar_exercise_list_over_byte_cap_is_a_failure(monkeypatch):
    monkeypatch.setattr(oh, "DATA_MAX_BYTES", 256)
    result = await run_workouts(
        lambda request: httpx.Response(200, json=[exercise_body(), exercise_body(id="OTHER")])
    )
    assert result.workouts == [] and result.route_hints == {} and result._listed_ids == set()
    assert result.failures == ["polar_exercises"]


async def test_polar_exercise_list_failure_keeps_other_collections():
    sample = oh.map_polar_continuous_hr(
        {
            "date": "2024-01-15",
            "heart_rate_samples": [{"sample_time": "10:00:00", "heart_rate": 61}],
        }
    )[0]
    night = oh.map_polar_sleep(sleep_night("2024-01-15"))
    workout = oh.map_polar_exercise(exercise_body())
    result = oh._PolarFetch(
        samples=[sample],
        failures=["spo2"],
        unavailable=["existing_optional_collection"],
        nights=[night],
        workouts=[workout],
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(500))
    ) as vendor:
        await oh._fetch_polar_workouts(vendor, "TOKEN", UNTIL, result)
    assert result.samples == [sample]
    assert result.nights == [night]
    assert result.workouts == [workout]
    assert result.unavailable == ["existing_optional_collection"]
    assert result.failures == ["spo2", "polar_exercises"]


async def test_polar_route_detail_keeps_valid_fixes_around_non_object_entry():
    detail = gps_detail()
    detail["route"].insert(1, None)
    outcome, workout = await attach(lambda request: httpx.Response(200, json=detail))
    assert outcome == "attached"
    assert [(p["lat"], p["lng"]) for p in workout.route_points] == [
        (51.5, -0.1),
        (51.50001, -0.1),
    ]
    assert [p["t"] for p in workout.route_points] == [1705271400.0, 1705271401.0]
    assert workout.route_truncated is False
    assert workout.distance_m == 12345 and workout.elapsed_seconds == 3723


@pytest.mark.parametrize("body", [[], [gps_detail()], "wrong-shape", {"route": {}}])
async def test_polar_route_detail_wrong_top_level_shape_is_terminal(body):
    outcome, workout = await attach(lambda request: httpx.Response(200, json=body))
    assert outcome == "no_route"
    assert workout.route_points is None and workout.distance_m == 12345


async def test_polar_route_detail_recovered_429_attaches_with_one_logical_read(monkeypatch):
    seen = []
    sleeps = []

    def handler(request):
        seen.append((request.url.path, dict(request.url.params)))
        if len(seen) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json=gps_detail())

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(oh.asyncio, "sleep", sleep)
    outcome, workout = await attach(handler)
    assert outcome == "attached"
    assert len(workout.route_points) == 2 and workout.distance_m == 12345
    assert seen == [("/v3/exercises/ABC123", {"route": "true"})] * 2
    assert sleeps == [1.0]


async def test_polar_route_detail_transport_failure_is_transient():
    def handler(request):
        raise httpx.ConnectError("offline", request=request)

    outcome, workout = await attach(handler)
    assert outcome == "transient"
    assert workout.route_points is None and workout.distance_m == 12345


@pytest.mark.parametrize("identity", ["", "../ABC", "A/B", "A?route=true", "A" * 115])
async def test_polar_route_detail_unsafe_identity_never_enters_a_url_path(identity):
    workout = oh.map_polar_exercise(exercise_body())
    workout.external_id = f"polar:{identity}"

    def handler(request):
        pytest.fail(f"Unsafe exercise identity entered URL path: {request.url.path}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as vendor:
        assert await oh._attach_polar_route(vendor, "TOKEN", workout) == "no_route"
    assert workout.route_points is None and workout.distance_m == 12345


@pytest.mark.parametrize("identity", ["A", "SAFE-Id_1", "A" * 114])
async def test_polar_route_detail_safe_hash_identity_can_attach(identity):
    workout = oh.map_polar_exercise(exercise_body(id=identity))

    def handler(request):
        assert request.url.path == f"/v3/exercises/{identity}"
        return httpx.Response(200, json=gps_detail(exercise_id=identity))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as vendor:
        assert await oh._attach_polar_route(vendor, "TOKEN", workout) == "attached"
    assert len(workout.route_points) == 2


@pytest.mark.parametrize("value", [None, 123, True, [], {}, "invalid", "2024-01-15T08:00:00"])
async def test_polar_route_hints_fall_back_to_start_for_invalid_upload_time(value):
    result = await run_workouts(
        lambda request: httpx.Response(200, json=[exercise_body(has_route=True, upload_time=value)])
    )
    assert result.route_hints == {
        "polar:ABC123": datetime.datetime(2024, 1, 14, 22, 30, tzinfo=datetime.UTC)
    }


async def test_polar_route_hints_keep_an_explicit_upload_offset():
    result = await run_workouts(
        lambda request: httpx.Response(
            200, json=[exercise_body(has_route=True, upload_time="2024-01-15T10:00:00+02:00")]
        )
    )
    assert result.route_hints == {
        "polar:ABC123": datetime.datetime(2024, 1, 15, 8, tzinfo=datetime.UTC)
    }


@pytest.mark.parametrize(
    "value",
    [
        None,
        "x",
        1,
        [],
        [1],
        [1, 0, 0],
        (1, 0),
        ["1", 0],
        [True, 0],
        [1.0, 0],
        [1, True],
        [1, 0.0],
        [1, "0"],
        [1, -1],
        [1, 3],
    ],
)
def test_polar_pending_memory_rejects_invalid_pairs_parallel_to_strava(value):
    until = datetime.datetime(1970, 1, 2, tzinfo=datetime.UTC)
    assert oh._polar_pending({"polar_route_pending": {"polar:ABC": value}}, until) == {}


@pytest.mark.parametrize("key", [None, 123, "strava:1", "bad"])
def test_polar_pending_memory_rejects_foreign_or_non_string_keys(key):
    assert oh._polar_pending({"polar_route_pending": {key: [1705271400, 0]}}, UNTIL) == {}


def test_polar_pending_memory_boundary_and_round_trip_keep_attempts_and_bundle_keys(monkeypatch):
    # Parallel to Strava's codec cases in test_oauth_sync; Polar retains 30, not 90, days.
    until = datetime.datetime(2024, 2, 20, tzinfo=datetime.UTC)
    floor = 1705795200  # 2024-01-21T00:00:00Z: exactly 30 days before `until`.
    bundle = {
        "access_token": "TOKEN",
        "strava_route_pending": {"strava:1": [floor, 2]},
        "polar_route_pending": {
            "polar:OLD": [floor - 1, 0],
            "polar:FLOOR": [floor, 2],
            "polar:NEW": [floor + 1, 0],
            "polar:NEWEST": [floor + 2, 1],
        },
    }
    kept = oh._polar_pending(bundle, until)
    assert list(kept.items()) == [
        ("polar:NEWEST", (floor + 2, 1)),
        ("polar:NEW", (floor + 1, 0)),
        ("polar:FLOOR", (floor, 2)),
    ]
    monkeypatch.setattr(oh, "_POLAR_PENDING_CAP", 2)
    assert list(oh._polar_pending(bundle, until)) == ["polar:NEWEST", "polar:NEW"]
    oh._set_polar_pending(bundle, kept)
    assert bundle["polar_route_pending"] == {
        "polar:NEWEST": [floor + 2, 1],
        "polar:NEW": [floor + 1, 0],
    }
    assert oh._polar_pending(bundle, until) == {
        "polar:NEWEST": (floor + 2, 1),
        "polar:NEW": (floor + 1, 0),
    }
    oh._set_polar_pending(bundle, {})
    assert bundle == {"access_token": "TOKEN", "strava_route_pending": {"strava:1": [floor, 2]}}
