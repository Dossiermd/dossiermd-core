"""The trigger / pattern-finder engine — deterministic case-crossover, no ML.

Given a condition pack (``condition_pack_catalog``), a person's *attacks* (Episodes of the
pack's symptom kinds) and their daily *exposures* (sleep, wearables, cycle, daily check-in,
weather), this computes, per candidate trigger, a case-crossover **odds ratio** with a
false-discovery-rate-corrected significance and an honest confidence **tier**.

Design (the honest-stats moat):
* **Case-crossover, self-matched.** Each attack is a case; the person is their own control.
  For each attack on day D we compare the exposure in the pre-attack window (days D−lag) to
  the exposure in **weekday-matched referent windows** the same clock-position on other weeks
  (±3 weeks by default), excluding referent windows near another attack. This controls for
  stable per-person confounders and weekly rhythm without a separate control group.
* **Personal-percentile dichotomisation.** A continuous exposure (sleep, HRV, …) is "exposed"
  when it's past *this person's own* 25th/75th percentile — never a population cutoff.
* **False-discovery-rate correction.** Testing ~10 candidate triggers guarantees spurious
  hits; Benjamini–Hochberg across all tested candidates keeps the "strong" tier honest.
* **The gate.** No per-trigger results before ``pack.min_attacks`` attacks — returned as a
  progress state so the client can render "pattern-finding unlocks in N more".

Everything is phrased as **association, never causation** (a pattern may be prodrome, not
trigger). The pure core (``analyze_pack``) takes plain data and is golden-vector tested; the
DB wrapper (``compute_triggers``) assembles the inputs through an already-open crypto cipher,
exactly like ``hereditary.compute_hereditary_risk`` — the caller owns the audited boundary.
"""

from __future__ import annotations

import datetime
import json
import math
import uuid
from collections.abc import Collection
from dataclasses import dataclass, replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.checkin import DailyCheckin
from app.models.cycle import CycleLog
from app.models.episode import Episode
from app.models.family import FamilyMember
from app.models.measurement import MetricType, promoted_metric_for
from app.models.sleep import SleepEntry
from app.models.user import User
from app.security.envelope import FamilyCipher, PrivateSlotUnavailableError
from app.services.condition_pack_catalog import (
    SRC_CHECKIN_SCALE,
    SRC_CHECKIN_TOGGLE,
    SRC_CYCLE,
    SRC_MEASUREMENT,
    SRC_SLEEP,
    SRC_WEATHER,
    ConditionPack,
    Feature,
)
from app.services.day_total_sources import counted_in_day_total
from app.services.measurement import (
    MeasurementReadTooLarge,
    measurement_computation,
    read_series,
)
from app.services.measurement_policy import is_cumulative_metric
from app.services.sleep import decrypt_sleep, eligible_asleep_minutes, sleep_payload_for_read
from app.services.unreadable_day import unreadable_reason
from app.services.weather import weather_feature_series

# Referent weeks (self-matched controls): same weekday, ±3 weeks around the hazard window.
_REFERENT_WEEKS = (-3, -2, -1, 1, 2, 3)
_FDR_Q = 0.1  # target false-discovery rate for the "strong" tier
_MIN_HAZARD_OBS = 5  # attacks with usable exposure data needed to test a feature at all
_MIN_EXPOSED = 3  # exposed observations (case+referent) needed to estimate an odds ratio
# Effect-size floors so a statistically-flagged but tiny effect isn't over-sold.
_STRONG_OR = 1.5
_POSSIBLE_OR = 1.3
_POSSIBLE_P = 0.1


# --- pure statistics --------------------------------------------------------


def _percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile of ``values`` (pct in 0..100)."""
    s = sorted(values)
    if not s:
        return math.nan
    if len(s) == 1:
        return s[0]
    rank = (pct / 100.0) * (len(s) - 1)
    lo = math.floor(rank)
    hi = math.ceil(rank)
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (rank - lo)


def _normal_sf(z: float) -> float:
    """Upper-tail standard-normal survival function via erfc."""
    return 0.5 * math.erfc(z / math.sqrt(2.0))


@dataclass(frozen=True)
class _ORStat:
    odds_ratio: float
    p_value: float
    ci_low: float
    ci_high: float


def _or_stats(a: int, b: int, c: int, d: int) -> _ORStat:
    """Exposure odds ratio for a pooled 2×2 (a=case-exposed, b=case-unexposed,
    c=referent-exposed, d=referent-unexposed) with Haldane–Anscombe 0.5 continuity
    correction, plus a Woolf log-normal p-value and 95% CI."""
    fa, fb, fc, fd = a + 0.5, b + 0.5, c + 0.5, d + 0.5
    ratio = (fa * fd) / (fb * fc)
    ln = math.log(ratio)
    se = math.sqrt(1 / fa + 1 / fb + 1 / fc + 1 / fd)
    z = ln / se if se > 0 else 0.0
    p = min(1.0, 2.0 * _normal_sf(abs(z)))
    return _ORStat(ratio, p, math.exp(ln - 1.96 * se), math.exp(ln + 1.96 * se))


def _benjamini_hochberg(pvals: list[float], q: float) -> list[bool]:
    """Return a mask of which p-values are significant under Benjamini–Hochberg at FDR ``q``."""
    m = len(pvals)
    if m == 0:
        return []
    order = sorted(range(m), key=lambda i: pvals[i])
    threshold_rank = -1
    for rank, idx in enumerate(order, start=1):
        if pvals[idx] <= (rank / m) * q:
            threshold_rank = rank
    sig = [False] * m
    if threshold_rank >= 0:
        for rank, idx in enumerate(order, start=1):
            if rank <= threshold_rank:
                sig[idx] = True
    return sig


# --- the engine core (pure; golden-vector tested) ---------------------------


def _exposed_by_day(
    feature: Feature, values: dict[datetime.date, float]
) -> dict[datetime.date, bool]:
    """Dichotomise a feature's daily values into exposed/not per day."""
    if feature.kind == "binary":
        return {d: v >= 0.5 for d, v in values.items()}
    if not values:
        return {}
    threshold = _percentile(list(values.values()), feature.percentile or 50.0)
    if feature.direction == "low":
        return {d: v <= threshold for d, v in values.items()}
    return {d: v >= threshold for d, v in values.items()}  # "high"


def _hazard_exposed(
    exposed: dict[datetime.date, bool], anchor: datetime.date, lags: tuple[int, ...]
) -> bool | None:
    """Exposure over a window of lagged days: True if any lagged day with data is exposed,
    False if all lagged days with data are unexposed, None if no lagged day has data."""
    seen = False
    hit = False
    for lag in lags:
        v = exposed.get(anchor - datetime.timedelta(days=lag))
        if v is not None:
            seen = True
            hit = hit or v
    return hit if seen else None


def _case_crossover(
    attacks: set[datetime.date],
    exposed: dict[datetime.date, bool],
    lags: tuple[int, ...],
    window: tuple[datetime.date, datetime.date],
) -> tuple[int, int, int, int]:
    """Pooled 2×2 (case-exposed, case-unexposed, referent-exposed, referent-unexposed) over a
    bidirectional weekday-matched case-crossover design."""
    start, end = window
    a = b = c = d = 0
    for day in attacks:
        haz = _hazard_exposed(exposed, day, lags)
        if haz is None:
            continue  # no exposure data for this attack's pre-window
        if haz:
            a += 1
        else:
            b += 1
        for w in _REFERENT_WEEKS:
            ref = day + datetime.timedelta(days=7 * w)
            if ref < start or ref > end or ref in attacks:
                continue
            # washout: skip referents adjacent to any attack
            if (ref - datetime.timedelta(days=1)) in attacks or (
                ref + datetime.timedelta(days=1)
            ) in attacks:
                continue
            ref_exp = _hazard_exposed(exposed, ref, lags)
            if ref_exp is None:
                continue
            if ref_exp:
                c += 1
            else:
                d += 1
    return a, b, c, d


def analyze_pack(
    pack: ConditionPack,
    attacks: set[datetime.date],
    series: dict[str, dict[datetime.date, float]],
    window: tuple[datetime.date, datetime.date],
) -> dict:
    """Run the whole engine over already-assembled inputs. Pure — no DB, no I/O — so it is
    golden-vector tested. Returns a dict ready to serialise to ``TriggerAnalysisOut``."""
    n_attacks = len(attacks)
    window_days = (window[1] - window[0]).days + 1
    if n_attacks < pack.min_attacks:
        return {
            "status": "locked",
            "mode": "case_crossover",
            "attacks_logged": n_attacks,
            "attacks_needed": pack.min_attacks,
            "window_days": window_days,
            "findings": [],
        }

    # Per-feature case-crossover.
    tested: list[dict] = []  # features with a usable estimate (go into FDR)
    insufficient: list[dict] = []
    for f in pack.features:
        values = series.get(f.key, {})
        exposed = _exposed_by_day(f, values)
        a, b, c, d = _case_crossover(attacks, exposed, pack.lag_days, window)
        hazard_obs = a + b
        exposed_obs = a + c
        base = {
            "feature": f.key,
            "label": f.label,
            "direction": f.direction,
            "n_case_exposed": a,
            "n_attacks_with_data": hazard_obs,
        }
        if hazard_obs < _MIN_HAZARD_OBS or exposed_obs < _MIN_EXPOSED:
            insufficient.append(
                {**base, "tier": "insufficient", "odds_ratio": None, "p_value": None}
            )
            continue
        st = _or_stats(a, b, c, d)
        tested.append({**base, "_stat": st, "odds_ratio": st.odds_ratio, "p_value": st.p_value})

    # FDR across the tested candidates, then assign honest tiers.
    sig_mask = _benjamini_hochberg([t["p_value"] for t in tested], _FDR_Q)
    findings: list[dict] = []
    for t, sig in zip(tested, sig_mask, strict=True):
        st: _ORStat = t.pop("_stat")
        orr = st.odds_ratio
        strong_effect = orr >= _STRONG_OR or orr <= 1 / _STRONG_OR
        possible_effect = orr >= _POSSIBLE_OR or orr <= 1 / _POSSIBLE_OR
        if sig and strong_effect:
            tier = "strong"
        elif st.p_value < _POSSIBLE_P and possible_effect:
            tier = "possible"
        else:
            tier = "none"
        findings.append(
            {
                **t,
                "tier": tier,
                "odds_ratio": round(orr, 2),
                "ci_low": round(st.ci_low, 2),
                "ci_high": round(st.ci_high, 2),
                "p_value": round(st.p_value, 4),
            }
        )
    findings.extend(insufficient)
    # Rank: strong first, then possible, then none, then insufficient; within, by |ln OR|.
    tier_rank = {"strong": 0, "possible": 1, "none": 2, "insufficient": 3}
    findings.sort(
        key=lambda x: (
            tier_rank[x["tier"]],
            -abs(math.log(x["odds_ratio"])) if x.get("odds_ratio") else 0.0,
        )
    )
    return {
        "status": "ready",
        "mode": "case_crossover",
        "attacks_logged": n_attacks,
        "attacks_needed": pack.min_attacks,
        "window_days": window_days,
        "findings": findings,
    }


# --- Interrupted time-series (med-change) -----------------------------------

_ITS_HALFWINDOW = 28  # days compared each side of the change
_ITS_MIN_DAYS = 5  # days of an outcome needed on each side to compare
_ITS_STRONG_D = 0.5  # Cohen's-d effect-size floor for a "changed" verdict


def analyze_its(
    pack: ConditionPack,
    changes: set[datetime.date],
    series: dict[str, dict[datetime.date, float]],
    window: tuple[datetime.date, datetime.date],
    *,
    change_label: str | None = None,
) -> dict:
    """Interrupted-time-series analysis: for the MOST RECENT change event, compare each
    outcome's mean in the ``_ITS_HALFWINDOW`` days before vs after. Descriptive with a
    normal-approx two-sample test — "no detectable change" is itself a valid answer, and this
    never prescribes a dose (see the pack disclaimer). Pure; golden-vector tested."""
    window_days = (window[1] - window[0]).days + 1
    n = len(changes)
    if n < pack.min_attacks:
        return {
            "status": "locked",
            "mode": "interrupted_time_series",
            "attacks_logged": n,
            "attacks_needed": pack.min_attacks,
            "window_days": window_days,
            "findings": [],
        }
    change_day = max(changes)
    findings: list[dict] = []
    for f in pack.features:
        vals = series.get(f.key, {})
        before = [
            v
            for d, v in vals.items()
            if change_day - datetime.timedelta(days=_ITS_HALFWINDOW) <= d < change_day
        ]
        after = [
            v
            for d, v in vals.items()
            if change_day < d <= change_day + datetime.timedelta(days=_ITS_HALFWINDOW)
        ]
        base = {"feature": f.key, "label": f.label, "direction": f.direction}
        if len(before) < _ITS_MIN_DAYS or len(after) < _ITS_MIN_DAYS:
            findings.append(
                {**base, "tier": "insufficient", "before": None, "after": None, "delta": None}
            )
            continue
        mb = sum(before) / len(before)
        ma = sum(after) / len(after)
        delta = ma - mb
        vb = sum((x - mb) ** 2 for x in before) / max(1, len(before) - 1)
        va = sum((x - ma) ** 2 for x in after) / max(1, len(after) - 1)
        se = math.sqrt(vb / len(before) + va / len(after))
        # se == 0 means each side is constant; a nonzero delta is then a perfect separation
        # (realistic on a coarse 1–5 scale) — treat as strongly significant, not undefined.
        z = (delta / se) if se > 0 else (math.inf if delta != 0 else 0.0)
        p = min(1.0, 2.0 * _normal_sf(abs(z)))
        pooled_sd = math.sqrt((vb + va) / 2) or 1.0
        big = abs(delta) / pooled_sd >= _ITS_STRONG_D
        tier = "strong" if (p < 0.05 and big) else "possible" if p < _POSSIBLE_P else "none"
        findings.append(
            {
                **base,
                "tier": tier,
                "before": round(mb, 1),
                "after": round(ma, 1),
                "delta": round(delta, 1),
            }
        )
    tier_rank = {"strong": 0, "possible": 1, "none": 2, "insufficient": 3}
    findings.sort(key=lambda x: (tier_rank[x["tier"]], -abs(x["delta"] or 0)))
    return {
        "status": "ready",
        "mode": "interrupted_time_series",
        "attacks_logged": n,
        "attacks_needed": pack.min_attacks,
        "window_days": window_days,
        "findings": findings,
        "change_at": change_day,
        "change_label": change_label,
    }


# --- DB wrapper: assemble inputs through an already-open cipher --------------


def _measurement_spec(metric: str) -> tuple[MetricType, str | None]:
    """Parse a feature's metric spec: "steps" → (MetricType.steps, None);
    "other:mood" → (MetricType.other, "mood").

    A spec naming a metric that has since been PROMOTED out of the custom namespace
    ("other:hrv") resolves to the first-class type, because an earlier migration relabelled the
    rows — querying the old columns would silently match nothing and quietly drop that
    exposure from the analysis. Pack definitions use the new spelling; this keeps any
    straggler working.
    """
    if metric.startswith("other:"):
        custom = metric.split(":", 1)[1]
        promoted = promoted_metric_for(custom)
        return (promoted, None) if promoted else (MetricType.other, custom)
    return MetricType(metric), None


def day_bounds(
    start: datetime.date, end: datetime.date, zone: datetime.tzinfo
) -> tuple[datetime.datetime, datetime.datetime]:
    """The UTC instants ``zone``'s days ``[start, end]`` cover: inclusive start, exclusive end."""
    first, after = (
        datetime.datetime.combine(day, datetime.time.min, tzinfo=zone).astimezone(datetime.UTC)
        for day in (start, end + datetime.timedelta(days=1))
    )
    return first, after


async def compute_triggers(
    session: AsyncSession,
    family_id: uuid.UUID,
    member_id: uuid.UUID,
    cipher: FamilyCipher,
    pack: ConditionPack,
    *,
    start: datetime.date,
    end: datetime.date,
    exclude_private: bool = False,
    zone: datetime.tzinfo = datetime.UTC,
    too_dense: Collection[str] = (),
) -> dict:
    """Assemble a person's attacks + daily exposures over ``[start, end]`` through the given
    (already-open, audited) cipher, then run :func:`analyze_pack`. Mirrors
    ``hereditary.compute_hereditary_risk``: the caller owns the crypto boundary + its audit.
    ``zone`` is the reader's: ``start``/``end`` are its days, and an attack or a reading counts on
    its date there, the calendar that nights, check-ins and cycle days are logged on.

    A metric with more readings than one read may open is left out of the analysis and named in
    ``features_unavailable``. ``too_dense`` are metrics the caller already found to be so."""
    start_dt, end_dt = day_bounds(start, end, zone)

    def _day(at: datetime.datetime) -> datetime.date:
        return (at if at.tzinfo else at.replace(tzinfo=datetime.UTC)).astimezone(zone).date()

    # Attacks — Episodes of the pack's symptom kinds. For an interrupted-time-series pack
    # (med-change) these are *change events*, and we also keep the most-recent one's label.
    attacks: set[datetime.date] = set()
    latest_change: tuple[datetime.date, str | None] | None = None
    ep_rows = (
        await session.execute(
            select(Episode).where(
                Episode.family_id == family_id,
                Episode.member_id == member_id,
                Episode.started_at >= start_dt,
                Episode.started_at < end_dt,
            )
        )
    ).scalars()
    for ep in ep_rows:
        data = json.loads(
            cipher.decrypt_str(ep.payload_ciphertext, context=ep.aad_context("payload_ciphertext"))
        )
        if data.get("kind") in pack.symptom_kinds:
            day = _day(ep.started_at)
            attacks.add(day)
            if latest_change is None or day > latest_change[0]:
                latest_change = (day, data.get("notes") or None)

    measurement_excluded = 0
    unavailable: list[str] = []
    series: dict[str, dict[datetime.date, float]] = {}

    def _need(source: str) -> bool:
        return any(f.source == source for f in pack.features)

    # Sleep features.
    if _need(SRC_SLEEP):
        rows = (
            await session.execute(
                select(SleepEntry).where(
                    SleepEntry.family_id == family_id,
                    SleepEntry.member_id == member_id,
                    SleepEntry.night_of >= start,
                    SleepEntry.night_of <= end,
                )
            )
        ).scalars()
        payloads = {r.night_of: sleep_payload_for_read(decrypt_sleep(cipher, r)) for r in rows}
        for f in pack.features:
            if f.source == SRC_SLEEP:
                vals = {
                    day: float(p[f.metric])
                    for day, p in payloads.items()
                    if isinstance(p.get(f.metric), int | float)
                    and (f.metric != "duration_min" or eligible_asleep_minutes(p) is not None)
                }
                series[f.key] = vals

    # Measurement features — one merged read per (metric_type, custom_metric), daily mean, or
    # the day's total for a cumulative metric (steps). Through the shared chunk-aware reader
    # (with THIS pack's already-open cipher — one unwrap for the whole compute): device
    # history older than the compaction watermark lives packed in chunks, and the packs'
    # long analysis windows are exactly what would otherwise go silently blind to it.
    for f in pack.features:
        if f.source != SRC_MEASUREMENT or not f.metric:
            continue
        if f.metric in too_dense:
            unavailable.append(f.metric)
            continue
        mtype, custom = _measurement_spec(f.metric)
        try:
            result = await read_series(
                session,
                family_id=family_id,
                cipher=cipher,
                member_id=member_id,
                metric_type=mtype,
                custom_metric=custom,
                start=start_dt,
                end=end_dt,
            )
        except MeasurementReadTooLarge:
            unavailable.append(f.metric)
            continue
        cumulative = is_cumulative_metric(mtype, custom)
        buckets: dict[datetime.date, list[float]] = {}
        projected = [(m, measurement_computation(m, mv)) for m, mv in result.items]
        measurement_excluded += sum(p is None for _, p in projected)
        units = {p.unit for _, p in projected if p is not None}
        if len(units) > 1:
            measurement_excluded += sum(p is not None for _, p in projected)
            projected = []
        values = {id(m): p.value for m, p in projected if p is not None}
        usable = [m for m, p in projected if p is not None]
        if cumulative:
            usable = counted_in_day_total(usable, lambda m: _day(m.measured_at))
        for m in usable:
            buckets.setdefault(_day(m.measured_at), []).append(values[id(m)])
        series[f.key] = {
            day: sum(vs) if cumulative else sum(vs) / len(vs) for day, vs in buckets.items()
        }

    # Daily check-in features (scale + toggles) — one decrypt of the check-in series.
    if _need(SRC_CHECKIN_SCALE) or _need(SRC_CHECKIN_TOGGLE):
        rows = (
            await session.execute(
                select(DailyCheckin).where(
                    DailyCheckin.family_id == family_id,
                    DailyCheckin.member_id == member_id,
                    DailyCheckin.logged_on >= start,
                    DailyCheckin.logged_on <= end,
                )
            )
        ).scalars()
        checkins = {
            r.logged_on: json.loads(
                cipher.decrypt_str(
                    r.payload_ciphertext, context=r.aad_context("payload_ciphertext")
                )
            )
            for r in rows
        }
        for f in pack.features:
            if f.source == SRC_CHECKIN_SCALE:
                series[f.key] = {
                    day: float(p["stress" if f.metric is None else f.metric])
                    for day, p in checkins.items()
                    if isinstance(p.get(f.metric), int | float)
                }
            elif f.source == SRC_CHECKIN_TOGGLE:
                series[f.key] = {
                    day: 1.0 if (p.get("toggles") or {}).get(f.metric) else 0.0
                    for day, p in checkins.items()
                }

    # Cycle — menstruation-day flag from CycleLog flow.
    from app.services.private_egress import source_predicate

    if _need(SRC_CYCLE):
        rows = (
            await session.execute(
                select(CycleLog).where(
                    CycleLog.family_id == family_id,
                    CycleLog.member_id == member_id,
                    CycleLog.logged_on >= start,
                    CycleLog.logged_on <= end,
                    *(
                        [source_predicate("cycle_logs", family_id=family_id)]
                        if exclude_private
                        else []
                    ),
                )
            )
        ).scalars()
        cyc = {}
        for r in rows:
            try:
                cyc[r.logged_on] = json.loads(
                    cipher.decrypt_str(
                        r.payload_ciphertext, context=r.aad_context("payload_ciphertext")
                    )
                )
            except PrivateSlotUnavailableError:
                if cipher.has_private_key:
                    raise  # a private day while its key is locked is left out
            except Exception as exc:
                if unreadable_reason(cipher, r.payload_ciphertext, exc) is None:
                    raise  # the cycle page lists a day that can't be opened
        for f in pack.features:
            if f.source == SRC_CYCLE:
                series[f.key] = {day: 1.0 if p.get("flow") else 0.0 for day, p in cyc.items()}

    # Weather features — resolve the member's COARSE location cell (only a login member has
    # one) and read the pressure-delta series. No cell / no observations → features skipped.
    if _need(SRC_WEATHER):
        member = await session.get(FamilyMember, member_id)
        cell = None
        if member is not None and member.user_id is not None:
            user = await session.get(User, member.user_id)
            cell = user.location_cell if user else None
        # Observations are kept per UTC day, and the reader's first or last day can fall mostly on
        # the one before: each of the reader's days takes the UTC day its midday is in.
        one = datetime.timedelta(days=1)
        weather = (
            await weather_feature_series(session, cell, start - one, end + one) if cell else {}
        )
        utc_days = {
            day: datetime.datetime.combine(day, datetime.time(12), tzinfo=zone)
            .astimezone(datetime.UTC)
            .date()
            for day in (start + one * i for i in range((end - start).days + 1))
        }
        for f in pack.features:
            if f.source == SRC_WEATHER and f.metric in weather:
                observed = weather[f.metric]
                series[f.key] = {d: observed[u] for d, u in utc_days.items() if u in observed}

    # Left out, not "not enough data": the person has too much of it.
    pack = replace(
        pack,
        features=tuple(
            f for f in pack.features if f.source != SRC_MEASUREMENT or f.metric not in unavailable
        ),
    )
    if pack.analysis_mode == "interrupted_time_series":
        result = analyze_its(
            pack,
            attacks,
            series,
            (start, end),
            change_label=latest_change[1] if latest_change else None,
        )
    else:
        result = analyze_pack(pack, attacks, series, (start, end))
    result["measurement_excluded_unconvertible"] = measurement_excluded
    result["features_unavailable"] = unavailable
    return result
