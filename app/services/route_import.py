"""Parse GPS route files (GPX / TCX / FIT) into a cardio workout + track.

NO external calls (no DEM / reverse-geocode / snap-to-road) — elevation comes from the file's
own ``<ele>``/``<AltitudeMeters>``/altitude field, distance is derived from the raw points
(server computes the Tier-0 summary in ``services.exercise._route_summary``). FIT (Garmin's
binary format) decodes locally via the official ``garmin-fit-sdk`` package.

The XML parsers are namespace-agnostic (match on the *local* tag name), so vendor variations
(Garmin/Strava/Wahoo GPX, TCX) all work. Returns a dict ready for ``create_workout_session``:
``{activity_type, title, performed_on, started_at, ended_at, points}`` or ``None`` if the file
isn't a recognised route — or if every fix in it fails the ``RoutePoint`` bounds
(``valid_route_points``), which the caller reports as "no route found".
"""

from __future__ import annotations

import datetime
import math
from collections.abc import Iterable, Iterator, Sequence
from typing import Any, cast
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from garmin_fit_sdk import Decoder, Stream
from pydantic import ValidationError

from app.services.parser_limits import BoundedXmlTarget, limit, parse_xml
from parser_runner.clinical_types import RoutePoint

# Sport/type strings vendors write → our ACTIVITY_TYPES (unknown → generic "cardio").
_ACTIVITY_MAP = {
    "running": "running",
    "run": "running",
    "trail running": "running",
    "walking": "walking",
    "walk": "walking",
    "hiking": "walking",
    "hike": "walking",
    "cycling": "cycling",
    "biking": "cycling",
    "bike": "cycling",
    "cycle": "cycling",
    "ride": "cycling",
    "swimming": "swimming",
    "swim": "swimming",
    "rowing": "rowing",
    "row": "rowing",
}


# Hard cap on track length (matches ``WorkoutSessionCreate.route`` max_length) — bounds the
# encrypted blob + the O(n) summary/render regardless of ingest path. Lives here (not in
# ``services.exercise``, which re-exports it) so parsing can apply it before validation.
MAX_ROUTE_POINTS = 100_000


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _to_float(s: str | None) -> float | None:
    try:
        value = float(s) if s is not None and s.strip() != "" else None
        return value if value is not None and math.isfinite(value) else None
    except (ValueError, AttributeError):
        return None


def _to_int(s: str | None) -> int | None:
    v = _to_float(s)
    return int(round(v)) if v is not None else None


def _iso_to_epoch(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(s.strip().replace("Z", "+00:00")).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _map_activity(raw: str | None) -> str:
    if not raw:
        return "running"
    return _ACTIVITY_MAP.get(raw.strip().lower(), "cardio")


def valid_route_points(points: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep only fixes inside the ``RoutePoint`` bounds, normalised to the model's own types.

    The track is read back through ``WorkoutRouteOut`` (``list[RoutePoint]``), so a point stored
    outside those bounds makes that read fail validation forever — and it also skews the Tier-0
    distance/elevation summary, which escapes the encryption boundary and feeds every distance
    aggregate. The JSON create path gets these bounds from pydantic; the file-import and
    connector paths build raw dicts, so they need this. Reusing the model (rather than
    re-stating the ranges) is what keeps ingest and egress from drifting apart.

    **Only the COORDINATE decides whether a fix survives.** When just an optional stream
    (``ele``/``hr``/``cad``/``t``) is out of range, that field is cleared and the point kept —
    a glitched altimeter or heart-rate sensor must not cost us the coordinate, since dropping
    it corrupts the very Tier-0 distance this function exists to protect."""
    kept: list[dict[str, Any]] = []
    for pt in points:
        try:
            kept.append(RoutePoint.model_validate(pt).model_dump(exclude_none=True))
            continue
        except ValidationError as exc:
            bad = {str(e["loc"][0]) for e in exc.errors() if e.get("loc")}
        if not bad or bad & {"lat", "lng"}:
            continue  # unusable fix (or not a point at all) — drop it, keep the track
        try:
            kept.append(
                RoutePoint.model_validate({k: v for k, v in pt.items() if k not in bad}).model_dump(
                    exclude_none=True
                )
            )
        except ValidationError:
            continue  # still invalid without the offending optional fields — drop the fix
    return kept


def _finish(
    points: list[dict[str, Any]], activity: str | None, title: str | None
) -> dict[str, Any] | None:
    if len(points) > MAX_ROUTE_POINTS:
        limit()
    points = valid_route_points(points)
    if not points:
        return None
    times = [p["t"] for p in points if p.get("t") is not None]
    started = min(times) if times else None
    ended = max(times) if times else None
    when = (
        datetime.datetime.fromtimestamp(started, tz=datetime.UTC).date()
        if started is not None
        else datetime.date.today()
    )

    def _iso(ts: float | None) -> str | None:
        return (
            datetime.datetime.fromtimestamp(ts, tz=datetime.UTC).isoformat()
            if ts is not None
            else None
        )

    return {
        "activity_type": _map_activity(activity),
        "title": title,
        "performed_on": when.isoformat(),
        "started_at": _iso(started),
        "ended_at": _iso(ended),
        "points": points,
    }


class _RouteTarget(BoundedXmlTarget):
    _TEXT = frozenset(
        (
            "name",
            "type",
            "ele",
            "time",
            "hr",
            "heartrate",
            "cad",
            "cadence",
            "latitudedegrees",
            "longitudedegrees",
            "altitudemeters",
            "value",
        )
    )

    def __init__(self) -> None:
        super().__init__()
        self.root: str | None = None
        self.points: list[dict[str, Any]] = []
        self.point: dict[str, Any] | None = None
        self.point_tag: str | None = None
        self.point_slots = 0
        self.name: str | None = None
        self.activity: str | None = None

    def keep_text(self, tag: str) -> bool:
        return tag in self._TEXT

    def on_start(self, tag: str, attrs: dict[str, str]) -> None:
        if self.root is None:
            self.root = tag
        if self.root == "trainingcenterdatabase" and tag == "activity" and self.activity is None:
            self.activity = attrs.get("Sport")
        is_point = (self.root == "gpx" and tag in ("trkpt", "rtept")) or (
            self.root == "trainingcenterdatabase" and tag == "trackpoint"
        )
        if not is_point:
            return
        if self.point is not None or self.point_slots >= MAX_ROUTE_POINTS:
            limit()
        self.point_slots += 1
        self.point_tag = tag
        self.point = {}
        if self.root == "gpx":
            self.point.update(lat=_to_float(attrs.get("lat")), lng=_to_float(attrs.get("lon")))

    def on_end(self, tag: str, text: str) -> None:
        if self.root == "gpx":
            if tag == "name" and self.name is None and text.strip():
                self.name = text.strip()[:200]
            if tag == "type" and self.activity is None and text:
                self.activity = text
        if self.point is None:
            return
        key = {
            "ele": "ele",
            "altitudemeters": "ele",
            "latitudedegrees": "lat",
            "longitudedegrees": "lng",
            "time": "t",
            "hr": "hr",
            "heartrate": "hr",
            "cad": "cad",
            "cadence": "cad",
        }.get(tag)
        if tag == "value" and any(f.tag == "heartratebpm" for f in self.stack):
            key = "hr"
        if key:
            value = (
                _iso_to_epoch(text)
                if key == "t"
                else _to_int(text)
                if key in ("hr", "cad")
                else _to_float(text)
            )
            if value is not None and not (key == "t" and self.root == "gpx" and "t" in self.point):
                self.point[key] = value
        if tag == self.point_tag:
            if self.point.get("lat") is not None and self.point.get("lng") is not None:
                self.points.append(self.point)
            self.point = None
            self.point_tag = None


# FIT stores coordinates as signed 32-bit semicircles.
_SEMICIRCLE_DEG = 180.0 / 2**31


class _FitBudget:
    def __init__(self) -> None:
        self.points = self.used = self.peak = 0
        self.exceeded = False

    def charge(self, slots: int = 1, *, point: bool = False) -> None:
        if self.used + slots > MAX_ROUTE_POINTS or (point and self.points >= MAX_ROUTE_POINTS):
            self.exceeded = True
            limit()
        self.used += slots
        self.peak = max(self.peak, self.used)
        if point:
            self.points += 1


class _FitList(list[dict[str, Any]]):
    def __init__(self, decoder: _BoundedFitDecoder, kind: str) -> None:
        super().__init__()
        self.decoder, self.kind = decoder, kind

    def append(self, value: dict[str, Any]) -> None:
        budget = self.decoder.budget
        if self.kind == "session_mesgs":
            raw = value.get("sport")
            if self.decoder.sport is None and isinstance(raw, str) and raw:
                self.decoder.sport = raw
            return
        if self.kind not in ("record_mesgs", "hr_mesgs", "fields"):
            return
        slots = 1
        if self.kind == "hr_mesgs":
            slots += sum(len(v) for v in value.values() if isinstance(v, list))
        if self.kind == "record_mesgs":
            developer = value.get("developer_fields", {})
            slots += len(developer) + sum(len(v) for v in developer.values() if isinstance(v, list))
        budget.charge(slots, point=self.kind == "record_mesgs")
        super().append(value)


class _FitMessages(dict[str, list[dict[str, Any]]]):
    def __init__(self, decoder: _BoundedFitDecoder) -> None:
        super().__init__()
        self.decoder = decoder

    def __setitem__(self, key: Any, value: Any) -> None:
        # The SDK creates buckets at definition time, then appends BEFORE its listener.
        # Unused/unknown message classes retain no message or permanent bucket.
        if key in ("record_mesgs", "hr_mesgs"):
            super().__setitem__(key, _FitList(self.decoder, key))

    def __missing__(self, key: str) -> _FitList:
        if key == "field_description_mesgs":
            return _FieldDescriptionSink(self.decoder, key)
        return _FitList(self.decoder, key)


class _DeveloperDefinitions(dict[int, dict[str, Any]]):
    def __init__(self, decoder: _BoundedFitDecoder) -> None:
        super().__init__()
        self.decoder = decoder

    def __setitem__(self, key: Any, value: Any) -> None:
        self.decoder.budget.charge()
        value["fields"] = _FitFields(self.decoder, "fields")
        super().__setitem__(key, value)


class _FitFields(_FitList):
    def __init__(self, decoder: _BoundedFitDecoder, kind: str) -> None:
        super().__init__(decoder, kind)
        self.by_number: dict[int, dict[str, Any]] = {}

    def append(self, value: dict[str, Any]) -> None:
        number = value["field_definition_number"]
        first = number not in self.by_number
        # Charge both the SDK list entry and the index BEFORE either retention.
        self.decoder.budget.charge(1 + int(first))
        list.append(self, value)
        if first:
            self.by_number[number] = value


class _BoundedFitDecoder(Decoder):
    """Intercept the SDK's reset and pre-listener retention, including developer fields.

    Decoder.read catches ordinary exceptions: the limit latch is checked by the caller
    before considering either the partial messages or the returned error list.
    """

    _developer_data_defs: _DeveloperDefinitions

    def __init__(self, stream: Stream) -> None:
        self.budget = _FitBudget()
        self.sport: str | None = None
        super().__init__(stream)

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "_messages":
            value = _FitMessages(self)
        elif name == "_developer_data_defs":
            value = _DeveloperDefinitions(self)
        super().__setattr__(name, value)

    def _Decoder__lookup_developer_data_field(
        self, developer_field_def: dict[str, Any]
    ) -> dict[str, Any] | None:
        # The locked SDK calls this private method once per record developer field.
        # Preserve its FIRST matching definition without re-walking all definitions.
        definition = self._developer_data_defs.get(developer_field_def["developer_data_index"])
        if definition is None:
            return None
        fields = cast(_FitFields, definition["fields"])
        return fields.by_number.get(developer_field_def["field_definition_number"])


class _FieldDescriptionSink(_FitList):
    def __len__(self) -> int:
        return sum(len(v["fields"]) for v in self.decoder._developer_data_defs.values())


def _parse_fit(content: bytes) -> dict[str, Any] | None:
    import io

    decoder = _BoundedFitDecoder(Stream.from_bytes_io(io.BytesIO(content)))
    decoded, errors = decoder.read(merge_heart_rates=False)
    messages = cast(dict[str, Any], decoded)
    if decoder.budget.exceeded:
        limit()
    if errors:
        return None
    records = messages.get("record_mesgs", ())
    try:
        _merge_fit_hr(messages.get("hr_mesgs", ()), records)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    points = []
    for record in records:
        lat, lng = record.get("position_lat"), record.get("position_long")
        if not isinstance(lat, (int, float)) or not isinstance(lng, (int, float)):
            continue
        if not math.isfinite(lat) or not math.isfinite(lng):
            continue
        point = {"lat": round(lat * _SEMICIRCLE_DEG, 6), "lng": round(lng * _SEMICIRCLE_DEG, 6)}
        ele = record.get("enhanced_altitude", record.get("altitude"))
        if isinstance(ele, (int, float)) and math.isfinite(ele):
            point["ele"] = float(ele)
        ts = record.get("timestamp")
        if isinstance(ts, datetime.datetime):
            point["t"] = ts.timestamp()
        for stream, key in (("heart_rate", "hr"), ("cadence", "cad")):
            if isinstance(record.get(stream), int):
                point[key] = record[stream]
        points.append(point)
    return _finish(points, decoder.sport, None)


def _fit_hr_samples(messages: Iterable[dict[str, Any]]) -> Iterator[tuple[float, float]]:
    """SDK expand_heart_rates semantics with constant additional retained state."""
    from garmin_fit_sdk import util

    anchor = None
    event_anchor = 0.0
    previous = None
    for message in messages:
        events = message["event_timestamp"]
        events = events if isinstance(events, list) else (events,)
        rates = message["filtered_bpm"]
        rates = rates if isinstance(rates, list) else (rates,)
        if message.get("timestamp") is not None:
            anchor = message["timestamp"].timestamp() - util.FIT_EPOCH_S
            anchor += message.get("fractional_timestamp") or 0
            if len(events) != 1:
                raise ValueError("invalid_hr_anchor")
            event_anchor = events[0]
        if anchor is None or len(events) != len(rates):
            raise ValueError("invalid_hr_samples")
        for event, rate in zip(events, rates, strict=True):
            if event < event_anchor:
                if event_anchor - event > 0x400000:
                    event += 0x400000
                else:
                    raise ValueError("invalid_hr_event")
            current = (anchor + event - event_anchor, rate)
            if not all(isinstance(v, (float, int)) and math.isfinite(v) for v in current):
                raise ValueError("invalid_hr_value")
            if previous is not None:
                gap = abs(current[0] - previous[0]) * 1000
                step = 1
                while gap > 250 and step <= 20:
                    yield previous[0] + 0.25 * step, previous[1]
                    gap -= 250
                    step += 1
            yield current
            previous = current


def _merge_fit_hr(messages: Sequence[dict[str, Any]], records: Sequence[dict[str, Any]]) -> None:
    """Streaming equivalent of the locked SDK merger, including its interval rounding."""
    from garmin_fit_sdk import util

    if not messages or not records:
        return
    samples = iter(_fit_hr_samples(messages))
    current = next(samples, None)
    previous = None
    start = None
    replay: tuple[float, float] | None
    for record in records:
        end = record["timestamp"].timestamp() - util.FIT_EPOCH_S
        if start is None:
            start = end
        if start == end:
            start -= 1
            if previous is not None:
                # The SDK moves its list cursor back by one on equal timestamps.
                replay, current = current, previous
            else:
                replay = None
        else:
            replay = None
        total = 0.0
        count = 0
        while current is not None:
            timestamp, rate = current
            if start < timestamp <= end:
                total += rate
                count += 1
            elif timestamp > end:
                if count:
                    record["heart_rate"] = int(total / count + 0.5)
                start = end
                break
            previous = current
            if replay is not None:
                current, replay = replay, None
            else:
                current = next(samples, None)


def parse_route_file(filename: str, content: bytes) -> dict[str, Any] | None:
    """Decode an admitted route. Filename is opaque; only content chooses the format."""
    if len(content) > 25 * 1024**2:
        limit()
    if len(content) > 12 and content[8:12] == b".FIT":
        return _parse_fit(content)
    target = _RouteTarget()
    try:
        parse_xml(content, target)
    except (ParseError, DefusedXmlException, UnicodeError, ValueError, LookupError):
        return None
    if target.root not in ("gpx", "trainingcenterdatabase"):
        return None
    return _finish(target.points, target.activity, target.name)
