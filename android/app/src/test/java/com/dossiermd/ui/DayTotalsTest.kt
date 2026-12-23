package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Test
import java.time.LocalDate
import java.time.ZoneOffset
import java.util.TimeZone

/**
 * One source per day for steps, calories and the other per-day totals: `ui/DayTotals.kt`
 * ↔ app/services/day_total_sources.py ↔ web `lib/dayTotals.test.ts` ↔ iOS `DayTotalsTests.swift`,
 * all on `tests/fixtures/day_total_sources_v1.json`.
 */
class DayTotalsTest {
    private val fixture: JsonObject =
        requireNotNull(javaClass.getResourceAsStream("/day_total_sources_v1.json")).bufferedReader()
            .use { JsonParser.parseReader(it).asJsonObject }

    private fun strings(key: String) = fixture[key].asJsonArray.map { it.asString }

    private fun reading(o: JsonObject) = MeasurementOut(
        id = o["id"].asString, member_id = "m", metric_type = "steps", unit = "steps",
        measured_at = o["at"].asString, value = o["value"].asDouble, source = o["source"].asString,
        source_app = o["source_app"].takeUnless { it.isJsonNull }?.asString,
        canonical_value = o["value"].asDouble, canonical_unit = "steps", canonical_status = "ready", canonical_version = 1,
    )

    private fun inUtc(block: () -> Unit) {
        val before = TimeZone.getDefault()
        TimeZone.setDefault(TimeZone.getTimeZone("UTC"))
        try { block() } finally { TimeZone.setDefault(before) }
    }

    @Test fun knows_the_same_labels_and_typed_sources_as_the_server() {
        assertEquals(strings("cloud_labels"), DAY_TOTAL_CLOUD_LABELS)
        assertEquals(strings("typed_sources"), DAY_TOTAL_TYPED_SOURCES)
    }

    @Test fun every_shared_case_counts_one_source_per_day_on_every_surface() = inUtc {
        val cases = fixture["cases"].asJsonArray.map { it.asJsonObject }
        assertEquals(true, cases.isNotEmpty())
        cases.forEach { case ->
            val name = case["id"].asString
            val rows = case["readings"].asJsonArray.map { reading(it.asJsonObject) }
            val totals = case["totals"].asJsonObject.entrySet().associate { it.key to it.value.asDouble }.toSortedMap()
            assertEquals(name, case["counted"].asJsonArray.map { it.asString }, countedInDayTotal(rows) { it.measured_at.take(10) }.map { it.id })
            assertEquals(name, totals.values.toList(), seriesValues(rows, true))
            assertEquals(name, totals.toMap(), dailySeriesMap(rows, true))
            assertEquals(name, totals.values.sum(), dayOfWeekAverages(rows, true).sumOf { it.mean }, 1e-9)
            assertEquals(name, totals.values.sum(), wearableMeasurementTotals(rows, ZoneOffset.UTC).steps!!, 1e-9)
            val trend = trendMetricRowsFromReadings(rows, null, LocalDate.parse(totals.lastKey()), ZoneOffset.UTC).single()
            assertEquals(name, totals.values.toList(), trend.points)
        }
    }
}
