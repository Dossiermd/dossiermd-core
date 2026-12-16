"""The Python rollup-routing twin — constants pinned to web/src/lib/rollup.ts."""

from __future__ import annotations

import pathlib
import re

from app.services.hubs import grain

_TS = pathlib.Path(__file__).resolve().parents[1] / "web/src/lib/rollup.ts"
NAMES = (
    "RAW_MAX_DAYS",
    "HOUR_MAX_DAYS",
    "BUCKET_MAX_DAYS",
    "RAW_ANALYTICS_DAYS",
    "RAW_TIR_DAYS",
    "RAW_ESCAPE_DAYS",
    "SPARSE_READINGS",
    "RAW_PROMOTE_MAX_READINGS",
)


def test_constants_match_the_typescript_literals():
    ts = dict(re.findall(r"export const (\w+) = (\d+);", _TS.read_text()))
    for name in NAMES:
        assert int(ts[name]) == getattr(grain, name), name


def test_grain_for_span_edges():
    assert grain.grain_for_span(14) == "raw"
    assert grain.grain_for_span(14.01) == "hour"
    assert grain.grain_for_span(90) == "hour"
    assert grain.grain_for_span(90.01) == "day"


def test_coverage_gate_and_fallback_vocabulary():
    ok = {"complete": True, "rebuilding": False}
    assert grain.can_render_buckets(ok) is True
    assert grain.can_render_buckets(None) is False
    assert grain.fallback_reason(ok, is_error=False, mixed_units=False) is None
    assert grain.fallback_reason(ok, is_error=True, mixed_units=True) == "error"
    assert grain.fallback_reason(ok, is_error=False, mixed_units=True) == "mixed-units"
    assert (
        grain.fallback_reason(
            {"complete": False, "rebuilding": True}, is_error=False, mixed_units=False
        )
        == "rebuilding"
    )
    assert (
        grain.fallback_reason(
            {"complete": False, "rebuilding": False}, is_error=False, mixed_units=False
        )
        == "not-built"
    )
    assert grain.fallback_reason(None, is_error=False, mixed_units=False) == "not-built"


def test_sparse_promotion():
    assert grain.should_promote_to_raw([]) is False
    assert grain.should_promote_to_raw([0, 0]) is False
    assert grain.should_promote_to_raw([400, 600]) is True
    assert grain.should_promote_to_raw([1001]) is False


# A raw window the server refuses (> RAW_READING_CAP candidate readings,
# 422 raw_window_too_large) is answered from buckets, never as an error. TWIN vectors: web
# rollup.test.ts "raw-window refusal" ↔ Android TwinLogicTest.kt ↔ iOS TwinLogicTests.swift.
_ROOT = pathlib.Path(__file__).resolve().parents[1]
_TWINS = (
    _TS,
    _ROOT / "android/app/src/main/java/com/dossiermd/ui/Rollup.kt",
    _ROOT / "ios/DossierMD/UI/Rollup.swift",
)


def test_raw_refusal_routes_to_buckets():
    from app.schemas.read_budgets import RAW_READING_CAP

    assert grain.RAW_REFUSED == "raw-too-large"
    assert grain.raw_refused(RAW_READING_CAP) is False
    assert grain.raw_refused(RAW_READING_CAP + 1) is True
    assert grain.grain_after_raw_refusal(1) == "hour"
    assert grain.grain_after_raw_refusal(grain.RAW_MAX_DAYS) == "hour"
    assert grain.grain_after_raw_refusal(grain.HOUR_MAX_DAYS) == "hour"
    assert grain.grain_after_raw_refusal(grain.HOUR_MAX_DAYS + 1) == "day"


def test_raw_refusal_vocabulary_is_identical_on_every_client():
    for path in _TWINS:
        text = path.read_text()
        assert '"raw-too-large"' in text, path
        assert "Too many readings to chart individually — showing " in text, path
        assert " summaries." in text, path


class _Ctx:
    def __init__(self) -> None:
        self.memo: dict = {}


def _win(days: float):
    import datetime

    from app.services.hubs.windows import Win

    end = datetime.datetime(2026, 11, 10, tzinfo=datetime.UTC)
    return Win(start=end - datetime.timedelta(days=days), end=end, preset=None)


async def test_a_refused_raw_window_resolves_to_hour_buckets(monkeypatch):
    from app.schemas.hubs import SeriesRef
    from app.services.hubs import series

    win = _win(7)
    calls: list[str] = []

    async def refused(ctx, metric, custom, start, end):
        calls.append("raw")
        raise series.RawWindowRefused()

    async def complete(ctx):
        return {"complete": True, "rebuilding": False}

    async def buckets(ctx, metric, custom, g, w):
        calls.append(f"buckets:{g}")
        b = series.Bucket(win.start, 720, 720 * 70.0, 60, 80, 70, 0, None, None, None, None, "bpm")
        return [b], False

    monkeypatch.setattr(series, "read_raw", refused)
    monkeypatch.setattr(series, "coverage", complete)
    monkeypatch.setattr(series, "window_buckets", buckets)
    ms = await series.load_measurement(
        _Ctx(), SeriesRef(domain="measurement", key="heart_rate"), win
    )
    assert ms.grain == "hour"
    assert ms.fallback_reason == "raw-too-large"
    assert ms.total_count == 720 and len(ms.buckets) == 1
    # One refused raw read, then the buckets — never a promotion back into raw.
    assert calls == ["raw", "buckets:hour"]


async def test_a_refused_raw_window_without_usable_buckets_stays_too_much_data(monkeypatch):
    from app.schemas.hubs import SeriesRef
    from app.services.hubs import series
    from app.services.hubs.context import TileError

    calls: list[str] = []

    async def refused(ctx, metric, custom, start, end):
        calls.append("raw")
        raise series.RawWindowRefused()

    async def not_built(ctx):
        return {"complete": False, "rebuilding": False}

    monkeypatch.setattr(series, "read_raw", refused)
    monkeypatch.setattr(series, "coverage", not_built)
    try:
        await series.load_measurement(
            _Ctx(), SeriesRef(domain="measurement", key="heart_rate"), _win(7)
        )
    except TileError as exc:
        assert (exc.status, exc.reason) == ("unavailable", "too_much_data")
    else:  # pragma: no cover - the assertion below names the failure
        raise AssertionError("a refused raw window with no usable buckets must not resolve")
    assert calls == ["raw"]


def test_raw_window_refused_is_the_existing_too_much_data_tile_error():
    from app.services.hubs import series
    from app.services.hubs.context import TileError

    exc = series.RawWindowRefused()
    assert isinstance(exc, TileError)
    assert (exc.status, exc.reason) == ("unavailable", "too_much_data")
