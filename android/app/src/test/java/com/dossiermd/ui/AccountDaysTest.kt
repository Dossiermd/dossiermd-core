package com.dossiermd.ui

import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementOut
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.time.Instant
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * A day is the account's day, whatever zone the device is in. Shared vectors
 * (`tests/fixtures/account_days_v1.json`) with web `lib/accountDays.test.ts` and iOS `AccountDaysTests.swift`.
 */
class AccountDaysTest {
    private val before = DateFormatPrefs.timeZone
    private val fixture: JsonObject =
        requireNotNull(javaClass.getResourceAsStream("/account_days_v1.json")).bufferedReader()
            .use { JsonParser.parseReader(it).asJsonObject }

    @After fun restore() { DateFormatPrefs.timeZone = before }

    private fun each(key: String, check: (JsonObject) -> Unit) {
        val rows = fixture[key].asJsonArray.map { it.asJsonObject }
        assertEquals(true, rows.isNotEmpty())
        rows.forEach { DateFormatPrefs.timeZone = it["zone"].asString; check(it) }
    }

    private fun JsonObject.text(key: String) = get(key).asString
    private fun JsonObject.instant(key: String) = Instant.parse(text(key))

    @Test fun water_is_stamped_inside_the_chosen_day() = each("logged_water") {
        val stamp = hydrationMeasuredAt(it.text("day"), it.instant("now"))
        assertEquals(it.text("case"), it.instant("at"), Instant.parse(stamp))
        assertEquals(it.text("case"), it.text("day"), newbornDayKey(stamp))
    }

    @Test fun a_chart_note_is_stamped_now_or_at_noon_of_its_day() = each("chart_notes") {
        assertEquals(it.text("case"), it.instant("at"), Instant.parse(measuredAtIso(it.text("day"), it.instant("now").toEpochMilli())))
    }

    @Test fun readings_count_on_their_account_day() = each("readings") {
        val at = it.text("at")
        assertEquals(at, it.text("day"), newbornDayKey(at))
        val steps = MeasurementOut(id = at, member_id = "m", metric_type = "steps", unit = "steps", measured_at = at, value = 5.0, source = "manual")
        assertEquals(at, mapOf(it.text("day") to 5.0), dailySeriesMap(listOf(steps), true))
    }

    @Test fun a_day_total_keeps_its_own_day() = each("day_totals") {
        val window = MeasurementWindow(it.text("start"), it.text("end"), it.text("zone"), "", "", null, it.instant("start"), it.instant("end"))
        val point = bucketToPoint(MeasurementDailyOut(member_id = "m", metric_type = "steps", unit = "steps", day = it.text("bucket"),
            grain = "day", count = 2, total = 120.0), cumulative = true, within = window)!!
        assertEquals(it.text("bucket"), it.text("day"), newbornDayKey(point.measured_at))
    }

    @Test fun a_day_bucket_is_labelled_with_its_own_day() = each("day_buckets") {
        val point = bucketToPoint(MeasurementDailyOut(member_id = "m", metric_type = "heart_rate", unit = "bpm", day = it.text("day"),
            grain = "day", count = 2, total = 120.0, mean = 60.0, min = 55.0, max = 65.0))!!
        assertEquals(it.instant("at"), Instant.parse(point.measured_at))
        assertEquals(fmtDate(it.text("day")), fmtDate(point.measured_at))
        // The medication lane under the chart draws the same day at the same place.
        assertEquals(it.instant("at").toEpochMilli(), dayCell(it.text("day")))
        assertEquals(it.text("day"), isoDay(dayCell(it.text("day"))))
    }
}
