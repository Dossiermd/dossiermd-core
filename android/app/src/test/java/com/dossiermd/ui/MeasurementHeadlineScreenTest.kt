package com.dossiermd.ui

import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.data.MeasurementOut
import com.google.gson.Gson
import java.time.Instant
import java.time.LocalDate
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The metric screen's headline on the real screen: stated from the raw-grain window's own
 * readings, never from a failed read, and beside the reading that is truly the latest.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementHeadlineScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val day = LocalDate.of(2026, 9, 8)
    private val now = Instant.parse("2026-09-08T12:00:00Z").toEpochMilli()

    /** Heart rate against the built-in 60–100 band: four above it, the latest within it. */
    private val heartRate = listOf(
        MeasurementOut("hr-1", "mem-1", "heart_rate", "bpm", "2026-09-04T08:00:00Z", 112.0, source = "device"),
        MeasurementOut("hr-2", "mem-1", "heart_rate", "bpm", "2026-09-05T08:00:00Z", 108.0, source = "device"),
        MeasurementOut("hr-3", "mem-1", "heart_rate", "bpm", "2026-09-06T08:00:00Z", 115.0, source = "device"),
        MeasurementOut("hr-4", "mem-1", "heart_rate", "bpm", "2026-09-07T08:00:00Z", 110.0, source = "device"),
        MeasurementOut("hr-5", "mem-1", "heart_rate", "bpm", "2026-09-08T06:00:00Z", 88.0, source = "device"),
    )

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/measurements", canonicalReadingsJson(gson.toJson(heartRate)))
            .on("$base/metric-ranges", "[]")
            .on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
            // The general heart-rate reference, delivered by the server's summary policy.
            .onSummaryPolicies(FAMILY_ID) { _, metric -> if (metric == "heart_rate") testDelivered("bpm", 60.0, 100.0) else null }
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    private fun render() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MeasurementsScreen(
                vm, testSession(onboarding = mapOf("measurements" to "done")),
                preselectMetric = "heart_rate", currentDay = day, currentTimeMillis = now,
                onLogReading = { _, _, _ -> }, readClock = { now },
            )
        }
        compose.awaitText("88 bpm")
    }

    /** The reading-level reads made so far: the metric, with no `limit` (Recent carries `limit=50`). */
    private fun analyticsReads() = api.requestUrls.count { it.contains("metric_type=heart_rate") && !it.contains("limit=") }

    private fun chooseFourteenDays() {
        compose.waitUntil(10_000) { analyticsReads() >= 1 }
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performScrollTo().performClick()
        compose.onNodeWithText("14 days", substring = false).performClick()
        // The new window's own reading-level read has been made, and the screen has settled on it.
        compose.waitUntil(10_000) { analyticsReads() >= 2 }
        compose.awaitText("88 bpm")
        compose.waitForIdle()
    }

    @Test fun aRawWindowStatesTheConclusionAgainstTheTypicalRange() {
        render()
        // Ninety days chart hourly buckets, and a bucket is not a reading: nothing is counted.
        compose.waitUntil(10_000) { analyticsReads() >= 1 }
        compose.waitForIdle()
        Assert.assertEquals(0, compose.countOf("of the last"))
        chooseFourteenDays()
        // The band is built in, so it is the chart's "typical range", not "your range".
        compose.awaitText("Above the typical range on 4 of the last 5 readings")
    }

    @Test fun aFailedAnalyticsReadStatesNothing() {
        // The reading-level read (the metric, no limit) answers garbage; the Recent read (limit=50)
        // answers normally. The last matching route wins, so the second registration serves Recent.
        api.onQuery("$base/measurements", mapOf("metric_type" to "heart_rate"), "{}")
        api.onQuery("$base/measurements", mapOf("metric_type" to "heart_rate", "limit" to "50"), canonicalReadingsJson(gson.toJson(heartRate)))
        render()
        chooseFourteenDays()
        compose.awaitText("Reading-level statistics couldn't be loaded.")
        Assert.assertEquals(0, compose.countOf("of the last"))
    }

    /** Mixed UTC offsets: the string-latest reading is not the latest one taken. */
    @Test fun theHeroFigureIsTheLatestReadingByInstant() {
        val stringLatest = MeasurementOut("hr-a", "mem-1", "heart_rate", "bpm", "2026-09-08T09:00:00+05:00", 70.0, source = "manual") // 04:00Z
        val instantLatest = MeasurementOut("hr-b", "mem-1", "heart_rate", "bpm", "2026-09-08T06:00:00Z", 88.0, source = "manual")
        api.on("$base/measurements", canonicalReadingsJson(gson.toJson(listOf(stringLatest, instantLatest))))
        render()
        compose.awaitText("70 bpm")
        // The hero's value-and-unit node ("88  bpm") is the instant-latest reading's, never "70  bpm".
        compose.awaitText("88  bpm")
        Assert.assertEquals(0, compose.countOf("70  bpm"))
        // …and Recent lists it first.
        val latestTop = compose.onNode(hasText("88 bpm", substring = false) and hasClickAction()).getUnclippedBoundsInRoot().top
        val earlierTop = compose.onNode(hasText("70 bpm", substring = false) and hasClickAction()).getUnclippedBoundsInRoot().top
        Assert.assertTrue("Recent must list the latest reading first", latestTop < earlierTop)
    }
    @Test fun aCustomUnitRouteSelectsItsScaleAfterTheReadArrives() {
        val rows=listOf(
            MeasurementOut("ml","mem-1","other","ml","2026-09-07T08:00:00Z",500.0,custom_metric="hydration",canonical_status="custom",canonical_version=1),
            MeasurementOut("l","mem-1","other","l","2026-09-08T08:00:00Z",0.5,custom_metric="hydration",canonical_status="custom",canonical_version=1),
        )
        api.on("$base/measurements",canonicalReadingsJson(gson.toJson(rows)),bodyDelayMs=100)
        val vm=testViewModel(api.repository())
        compose.renderScreen {
            MeasurementsScreen(vm,testSession(onboarding=mapOf("measurements" to "done")),
                preselectMetric="other:hydration",preselectCustomUnit="ml",currentDay=day,currentTimeMillis=now,
                onLogReading={ _, _, _ -> },readClock={ now })
        }
        compose.awaitText("500  ml")
        Assert.assertEquals(0,compose.countOf("0.5  l"))
    }

}
