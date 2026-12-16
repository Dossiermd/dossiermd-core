package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.RangeStatesOut
import com.dossiermd.data.ResolvedRangeOut
import com.dossiermd.data.SeriesSummaryOut

/*
 * Test support: server-shaped delivered policies, so a unit test reads what the server
 * would deliver — never a local default. TWIN: web `test/measurementSummaryFixtures.ts`
 * (`resolvedBand`, `seedReadingPolicy`).
 */

private fun edgeState(v: Double?) = if (v == null) "absent" else "available"

/** A delivered range: every supplied edge available and included, every missing edge absent. */
internal fun testDelivered(
    unit: String?, low: Double?, high: Double?, low2: Double? = null, high2: Double? = null,
    target: Double? = null, label: String = "General reference",
) = ResolvedRangeOut(
    low = low, high = high, target = target, value2_low = low2, value2_high = high2, unit = unit, label = label,
    lo_inclusive = true, hi_inclusive = true, lo2_inclusive = true, hi2_inclusive = true,
    states = RangeStatesOut(low = edgeState(low), high = edgeState(high), target = edgeState(target),
        value2_low = edgeState(low2), value2_high = edgeState(high2)),
)

/**
 * What the server delivers for blood pressure when the person has no range of their own: the general
 * reference 90-120 / 60-80 mmHg (`app/services/measurement_policy.py`). Screens that rank a reading
 * ("elevated", "systolic range 90-120") read it from the summary's delivered policy, never locally.
 */
internal fun testGeneralBpRange() = testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0)

/**
 * What the server delivers (`_GENERAL` in `app/services/measurement_policy.py`) for [metric] when the person
 * has no range of their own and no condition applies: blood pressure 90-120 / 60-80 mmHg, blood glucose
 * 3.9-7.8 mmol/L, resting heart rate 50-90 bpm; null for every metric these screens do not rank. A test that
 * seeds a personal range for one metric falls back to this for the rest, so a tile it does not own still
 * reads what the server would send. Do not copy these numbers into a test.
 */
internal fun testGeneralRange(metric: String): ResolvedRangeOut? = when (metric) {
    "blood_pressure" -> testGeneralBpRange()
    "blood_glucose" -> testDelivered("mmol/L", 3.9, 7.8)
    "resting_heart_rate" -> testDelivered("bpm", 50.0, 90.0)
    else -> null
}

/**
 * Answer every `GET …/measurements/summary` with a complete summary for EXACTLY the requested scope
 * (person, series, window, zone), carrying [policy] (by member and metric) as its delivered,
 * server-resolved range — so screen tests read what the server would deliver. A summary carries no
 * figures of its own unless [totals] gives a cumulative series' daily totals (by metric and the
 * requested window's span in hours); every other scope answers complete, with the policy only.
 * This is the ONE stub for the summary route: register it once per FakeApi (a second call replaces
 * the first), and a screen test with no opinion about ranges passes `{ _, _ -> null }`.
 */
internal fun FakeApi.onSummaryPolicies(
    familyId: String,
    totals: (metric: String, spanHours: Long) -> com.dossiermd.data.DailyTotalsSummaryOut? = { _, _ -> null },
    policy: (memberId: String?, metric: String) -> ResolvedRangeOut?,
) = onMethodResponse("families/$familyId/measurements/summary", "GET") { request -> summaryPolicyResponse(request, totals, policy) }

/** Every `GET …/measurements/summary` fails (503): no policy is delivered, so no range status can be shown. */
internal fun FakeApi.onSummaryUnavailable(familyId: String) =
    onMethodResponse("families/$familyId/measurements/summary", "GET") {
        okhttp3.mockwebserver.MockResponse().setResponseCode(503).setBody("{}")
    }

/** One summary request's answer: a complete summary of exactly the requested scope carrying [policy]. */
internal fun summaryPolicyResponse(
    request: okhttp3.mockwebserver.RecordedRequest,
    totals: (metric: String, spanHours: Long) -> com.dossiermd.data.DailyTotalsSummaryOut? = { _, _ -> null },
    policy: (memberId: String?, metric: String) -> ResolvedRangeOut?,
): okhttp3.mockwebserver.MockResponse {
    val url = request.requestUrl!!
    val metric = url.queryParameter("metric_type") ?: "blood_pressure"
    val member = url.queryParameter("member_id")
    val start = url.queryParameter("start")
    val end = url.queryParameter("end")
    val span = if (start == null || end == null) Long.MAX_VALUE else java.time.Duration.between(
        java.time.OffsetDateTime.parse(start).toInstant(), java.time.OffsetDateTime.parse(end).toInstant()).toHours()
    val daily = totals(metric, span)
    val summary = SeriesSummaryOut(
        metric_type = metric, member_id = member, custom_metric = url.queryParameter("custom_metric"),
        unit = summaryUnitFor(metric, null), window_start = start,
        window_end_exclusive = end, tz = url.queryParameter("tz") ?: "UTC",
        complete = true, policy_version = 1, canonical_version = 1, resolved_range = policy(member, metric),
        n = daily?.days_logged ?: 0, daily_totals = daily,
    )
    return okhttp3.mockwebserver.MockResponse().setResponseCode(200)
        .setHeader("Content-Type", "application/json")
        .setBody(com.google.gson.Gson().toJson(listOf(summary)))
}

/**
 * The steps summary a server would deliver for [days] (oldest first, the last one TODAY): the wide
 * window (the 14 account days) over all of them, and today's exact scope (<= 25 h) over the last.
 * Every other metric has no daily totals.
 */
internal fun testStepsTotals(days: List<Double>): (String, Long) -> com.dossiermd.data.DailyTotalsSummaryOut? = { metric, spanHours ->
    val logged = if (metric != "steps") emptyList() else if (spanHours <= 25) days.takeLast(1) else days
    if (logged.isEmpty()) null else com.dossiermd.data.DailyTotalsSummaryOut(
        days_logged = logged.size, total = logged.sum(), mean = logged.sum() / logged.size,
        min = logged.min(), max = logged.max(), first = logged.first(), last = logged.last(),
    )
}

/**
 * Answer every `GET …/measurements/summary` for a cumulative series with a complete summary for EXACTLY
 * the requested scope, carrying [totals] (by metric and the requested window's span in hours) as its
 * `daily_totals`. A null answer is a 503, so that scope stays unavailable.
 */
internal fun FakeApi.onSummaryTotals(familyId: String, totals: (metric: String, spanHours: Long) -> com.dossiermd.data.DailyTotalsSummaryOut?) =
    onMethodResponse("families/$familyId/measurements/summary", "GET") { request ->
        val url = request.requestUrl!!
        val metric = url.queryParameter("metric_type").orEmpty()
        val start = url.queryParameter("start")
        val end = url.queryParameter("end")
        val span = if (start == null || end == null) Long.MAX_VALUE else java.time.Duration.between(
            java.time.OffsetDateTime.parse(start).toInstant(), java.time.OffsetDateTime.parse(end).toInstant()).toHours()
        val daily = totals(metric, span)
        if (daily == null) okhttp3.mockwebserver.MockResponse().setResponseCode(503).setBody("{}")
        else okhttp3.mockwebserver.MockResponse().setResponseCode(200)
            .setHeader("Content-Type", "application/json")
            .setBody(com.google.gson.Gson().toJson(listOf(SeriesSummaryOut(
                metric_type = metric, member_id = url.queryParameter("member_id"), custom_metric = url.queryParameter("custom_metric"),
                unit = summaryUnitFor(metric, null), window_start = start, window_end_exclusive = end,
                tz = url.queryParameter("tz") ?: "UTC", complete = true, policy_version = 1, canonical_version = 1,
                n = daily.days_logged, daily_totals = daily,
            ))))
    }

/** A complete label summary covering [reading]'s UTC day, carrying [range] as its policy. */
internal fun testPolicyFor(range: ResolvedRangeOut?, reading: MeasurementOut): SummaryState {
    val w = accountDayWindow(reading.measured_at, java.time.ZoneOffset.UTC)!!
    return SummaryState.Ready(SeriesSummaryOut(metric_type = reading.metric_type, member_id = reading.member_id,
        custom_metric = reading.custom_metric, unit = summaryUnitFor(reading.metric_type, reading.unit),
        window_start = w.start, window_end_exclusive = w.end, tz = "UTC", complete = true,
        policy_version = 1, canonical_version = 1, resolved_range = range))
}
