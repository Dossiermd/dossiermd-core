package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut

// Which readings make up a day's total of a cumulative metric (steps, calories, …).
//
// A phone and a cloud wearable both report the same walk, so adding every reading counts it twice
// (ADR-0076). For one person, series and day the total takes ONE automatic source: a cloud
// connection that reported the day (several: the first label alphabetically), else the phone's
// merged total (`health_app` with no writer named), else every other automatic reading added up.
// Readings a person entered themselves are always added on top. Only day TOTALS leave readings
// out: counts, latest values and lists still see every one.
//
// TWIN: app/services/day_total_sources.py ↔ web lib/dayTotals.ts ↔ iOS UI/DayTotals.swift, all on
// tests/fixtures/day_total_sources_v1.json.

/** The label each cloud connector stamps as `source_app`. */
internal val DAY_TOTAL_CLOUD_LABELS = listOf("Dexcom", "Fitbit", "Oura", "Polar", "Strava", "Withings")
internal val DAY_TOTAL_TYPED_SOURCES = listOf("assistant", "home_test", "manual", "voice")

/** The automatic source a reading belongs to, best first in string order; null = typed in. */
private fun dayTotalRank(m: MeasurementOut): String? = when {
    m.source in DAY_TOTAL_TYPED_SOURCES -> null
    m.source == "device" && m.source_app in DAY_TOTAL_CLOUD_LABELS -> "0${m.source_app}"
    m.source == "health_app" && m.source_app.isNullOrEmpty() -> "1"
    else -> "2"
}

/** The readings that make up each day's total, in their given order. Pass one series' readings,
 *  only those with a usable value; [dayOf] names the day. */
internal fun <D> countedInDayTotal(readings: List<MeasurementOut>, dayOf: (MeasurementOut) -> D): List<MeasurementOut> {
    val ranked = readings.map { Triple(it, dayOf(it), dayTotalRank(it)) }
    val best = HashMap<D, String>()
    ranked.forEach { (_, day, rank) ->
        val current = best[day]
        if (rank != null && (current == null || rank < current)) best[day] = rank
    }
    return ranked.filter { (_, day, rank) -> rank == null || rank == best[day] }.map { it.first }
}

/** One synthetic reading per day of [zone]: the first counted reading, carrying the day's total. */
internal fun dayTotals(readings: List<MeasurementOut>, zone: java.time.ZoneId): List<MeasurementOut> {
    val dayOf = { m: MeasurementOut -> java.time.Instant.ofEpochMilli(measuredMillis(m.measured_at)).atZone(zone).toLocalDate() }
    val byDay = LinkedHashMap<java.time.LocalDate, MeasurementOut>()
    countedInDayTotal(readings, dayOf).forEach { m ->
        val d = dayOf(m)
        val ex = byDay[d]
        byDay[d] = if (ex == null) m else ex.copy(value = ex.value + m.value)
    }
    return byDay.values.toList()
}
