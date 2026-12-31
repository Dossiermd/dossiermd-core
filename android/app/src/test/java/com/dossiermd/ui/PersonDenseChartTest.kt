package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementDailyResponse
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.RollupCoverage
import java.time.Instant
import java.time.ZoneOffset
import java.time.temporal.ChronoUnit
import org.junit.After
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** The person page's chart over a history too dense to be read whole. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PersonDenseChartTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi()
    @After fun close() { api.stop(); OfflineState.markOnline() }

    private val now = Instant.now().truncatedTo(ChronoUnit.HOURS)
    private fun bucket(at: Instant, grain: String, count: Int) = at.atOffset(ZoneOffset.UTC).let {
        MeasurementDailyOut("m", "heart_rate", day = it.toLocalDate().toString(), grain = grain, hour = if (grain == "hour") it.hour else -1,
            count = count, n_total = count, mean = 70.0, min = 60.0, max = 80.0, total = 70.0 * count, unit = "bpm")
    }

    private fun show(count: Int = 1440) {
        api.onSummaryPolicies(FAMILY_ID) { _, _ -> null }
        val repo = api.repository()
        val latest = canonicalReadingFixture(MeasurementOut("r", "m", "heart_rate", "bpm", now.toString(), 71.0, source = "device"))
        compose.renderScreen {
            MeasurementsBody(listOf(latest), emptyList(), false, repo, FAMILY_ID, "m", {}, {}, null, minor = false, session = testSession(), days = listOf(bucket(now, "day", count)))
        }
    }

    // A corrected birth date changes what the server suggests, so the suggestion is read again.
    @Test fun aCorrectedBirthDateReadsTheSuggestedRangeAgain() {
        api.onSummaryPolicies(FAMILY_ID) { _, _ -> null }
        val repo = api.repository()
        val latest = canonicalReadingFixture(MeasurementOut("r", "m", "heart_rate", "bpm", now.toString(), 71.0, source = "manual"))
        var minor by mutableStateOf(false)
        compose.renderScreen {
            MeasurementsBody(listOf(latest), emptyList(), false, repo, FAMILY_ID, "m", {}, {}, null, minor = minor, session = testSession())
        }
        fun reads() = api.requests.count { it.contains("measurements/summary") }
        compose.waitUntil(10_000) { reads() > 0 }
        // The first read is over, so only the new birth date can start another.
        compose.settleFakeApi()
        val before = reads()
        compose.runOnIdle { minor = true }
        compose.waitForIdle()
        compose.waitUntil(10_000) { reads() > before }
    }

    @Test fun aLightlyLoggedSeriesKeepsItsReadings() {
        api.on("families/$FAMILY_ID/measurements", com.google.gson.Gson().toJson((0L..5L).map {
            canonicalReadingFixture(MeasurementOut("r$it", "m", "heart_rate", "bpm", now.minus(it, ChronoUnit.HOURS).toString(), 70.0 + it, source = "manual"))
        }))
        show(count = 30)
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Loading chart…").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("mean", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Add another reading to see a trend.").assertDoesNotExist()
        assertTrue(api.requests.none { it.endsWith("/measurements/daily") })
    }

    @Test fun anOlderWindowIsCountedBeforeItsReadingsAreRead() = kotlinx.coroutines.runBlocking {
        // The card's own days reach only the last edge of this window.
        api.on("families/$FAMILY_ID/measurements/daily", com.google.gson.Gson().toJson(MeasurementDailyResponse(
            coverage = RollupCoverage(complete = true), days = (0L..5L).map { bucket(now.minus(100 * 24 + it, ChronoUnit.HOURS), "hour", 288) })))
        val latest = canonicalReadingFixture(MeasurementOut("r", "m", "heart_rate", "bpm", now.toString(), 71.0, source = "device"))
        fun date(ago: Long) = now.minus(ago, ChronoUnit.DAYS).atOffset(ZoneOffset.UTC).toLocalDate().toString()
        val old = measurementFetchBounds(TimeRangeSel("custom", date(150), date(89)), ZoneOffset.UTC, now)
        val line = api.repository().cardLine(FAMILY_ID, latest, listOf(bucket(now.minus(89, ChronoUnit.DAYS), "day", 288)), old, false)
        org.junit.Assert.assertEquals(6, line.hours?.size)
        assertTrue(api.requests.none { it == "GET families/$FAMILY_ID/measurements" })
        // Holding nothing is an answer.
        api.on("families/$FAMILY_ID/measurements/daily", com.google.gson.Gson().toJson(MeasurementDailyResponse(coverage = RollupCoverage(complete = true), days = emptyList())))
        org.junit.Assert.assertEquals(CardLine(hours = emptyList()), api.repository().cardLine(FAMILY_ID, latest, listOf(bucket(now, "day", 288)), old, false))
        // When it can't be read, the card's own days must not stand for it.
        api.on("families/$FAMILY_ID/measurements/daily", "{}", 500)
        assertTrue(runCatching { api.repository().cardLine(FAMILY_ID, latest, listOf(bucket(now, "day", 288)), old, false) }.isFailure)
    }

    @Test fun theOldestDayIsWholeWhereTheRangeIsLongerThanTheRead() = kotlinx.coroutines.runBlocking {
        val at = Instant.parse("2026-12-23T12:00:00Z")
        fun hour(time: String) = bucket(Instant.parse(time), "hour", 1200).copy(metric_type = "steps", unit = "steps")
        // New York's first day starts at 04:00Z; 03:00Z is the evening before.
        api.on("families/$FAMILY_ID/measurements/daily", com.google.gson.Gson().toJson(MeasurementDailyResponse(
            coverage = RollupCoverage(complete = true), days = listOf(hour("2026-09-25T03:00:00Z"), hour("2026-09-25T04:00:00Z")))))
        val steps = canonicalReadingFixture(MeasurementOut("s", "m", "steps", "steps", at.toString(), 40.0, source = "device"))
        val year = measurementFetchBounds(TimeRangeSel(preset = "1y"), java.time.ZoneId.of("America/New_York"), at)
        val line = api.repository().cardLine(FAMILY_ID, steps, emptyList(), year, true, at)
        org.junit.Assert.assertEquals(listOf(4), line.hours?.map { it.hour })
    }

    @Test fun daysThatEndOffTheHourAreTotalledFromEveryReading() = kotlinx.coroutines.runBlocking {
        val steps = canonicalReadingFixture(MeasurementOut("s", "m", "steps", "steps", now.toString(), 40.0, source = "device"))
        api.on("families/$FAMILY_ID/measurements", com.google.gson.Gson().toJson(listOf(steps)))
        val window = measurementFetchBounds(TimeRangeSel(preset = "14d"), java.time.ZoneId.of("Asia/Kolkata"), now)
        val line = api.repository().cardLine(FAMILY_ID, steps, listOf(bucket(now, "day", 1440).copy(metric_type = "steps", unit = "steps")), window, true)
        org.junit.Assert.assertEquals(listOf("s"), line.readings?.map { it.id })
        assertTrue(api.requestUrls.none { it.contains("max_points") })
    }

    @Test fun anUnreadableReadingIsNotDrawnOver() {
        api.on("families/$FAMILY_ID/measurements", """{"detail":{"code":"measurement_data_unreadable"}}""", 409)
        show(count = 30)
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Try again").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("daily mean", substring = true).assertDoesNotExist()
    }

    @Test fun oneDayOfReadingsIsDrawnByTheHour() {
        api.on("families/$FAMILY_ID/measurements/daily", com.google.gson.Gson().toJson(MeasurementDailyResponse(
            coverage = RollupCoverage(complete = true),
            days = (0L..5L).map { bucket(now.minus(it, ChronoUnit.HOURS), "hour", 240) })))
        show()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("hourly mean", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Add another reading to see a trend.").assertDoesNotExist()
        assertTrue(api.requests.none { it == "GET families/$FAMILY_ID/measurements" })
    }
}
