package com.dossiermd.ui

import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.MetricRangeFavorite
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import okhttp3.HttpUrl.Companion.toHttpUrl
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

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementsRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val previousZone = DateFormatPrefs.timeZone
    private val logged = mutableListOf<Pair<String, String>>()
    private val bp = listOf(
        reading("bp-1", "blood_pressure", 133.0, 84.0, "mmHg", "2026-08-28T08:00:00Z", "device", "OMRON"),
        reading("bp-2", "blood_pressure", 138.0, 86.0, "mmHg", "2026-08-29T08:00:00Z", "device", "OMRON"),
        reading("bp-3", "blood_pressure", 138.0, 86.0, "mmHg", "2026-08-30T08:00:00Z", "device", "OMRON"),
        reading("bp-4", "blood_pressure", 142.0, 88.0, "mmHg", "2026-08-30T08:12:00Z", "voice", "Spoken"),
    )
    private val weight = reading("weight-1", "weight", 84.1, null, "kg", "2026-08-28T07:00:00Z", "device", "Withings")

    @Before fun setup() {
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = null
        logged.clear()
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"sex":"male","birth_year":1963}]""")
        api.on("families/$FAMILY_ID/measurements", canonicalReadingsJson((bp + weight).joinToString(prefix = "[", postfix = "]")))
        api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to "blood_pressure"), canonicalReadingsJson(bp.joinToString(prefix = "[", postfix = "]")))
        api.onQuery("families/$FAMILY_ID/measurements", mapOf("metric_type" to "weight"), canonicalReadingsJson("[$weight]"))
        api.on("families/$FAMILY_ID/metric-ranges", """[{"id":"range-1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","low":110,"high":135,"value2_low":70,"value2_high":85}]""")
        // The band reaches the screen as the summary's SERVER-RESOLVED policy (the personal range above).
        val readings = bp.map { com.google.gson.Gson().fromJson(it, com.dossiermd.data.MeasurementOut::class.java) }
        api.onSummaryPolicies(FAMILY_ID, readings = readings) { _, metric -> if (metric == "blood_pressure") testDelivered("mmHg", 110.0, 135.0, 70.0, 85.0, label = "Personal target") else null }
        // Dense hours: a window holding at most RAW_PROMOTE_MAX_READINGS readings is re-read raw
        // and these screens are about the bucketed hero. The four real readings'
        // own buckets (scale 1) are the promotion test's.
        api.on("families/$FAMILY_ID/measurements/daily", daily(scale = 300))
        api.onQuery("families/$FAMILY_ID/measurements/daily", mapOf("metric_type" to "weight"), """{"coverage":{"complete":true},"days":[]}""")
    }
    @After fun teardown() { api.stop(); DateFormatPrefs.timeZone = previousZone }

    @Test fun `populated phone leads with the chart and opens deletion`() {
        render("screen-measurements-redesign")
        compose.shows("142/88")
        // The metric is the screen: its name is the title, and neither a "Track" header nor a chip
        // row of every other metric stands between it and the reading.
        compose.onNodeWithText("Track", substring = false).assertDoesNotExist()
        compose.onAllNodes(hasText("Weight", substring = false) and isSelectable()).assertCountEquals(0)
        compose.onNodeWithText("Details ›", substring = false).assertDoesNotExist()
        // The chart is the hero rather than something behind a tap — its bucket caption is already
        // there — and the window is the menu on the same card.
        // Blood pressure is a pair on the chart too: the bucket's
        // systolic and diastolic means.
        compose.shows("Latest hourly mean 140/87 mmHg")
        compose.onNodeWithContentDescription("Time range, 90 days. Change").assertExists()
        // Recent is this metric only: the weight reading the cross-metric feed used to mix in is
        // gone, and so is the grid of every metric's sparkline (Trends is the index now).
        Assert.assertEquals(0, compose.countOf("84.1"))
        // Deleting is the swipe's action, never the tap's: tapping a reading opens it.
        compose.swipeDeleteRecent("142/88 mmHg")
        compose.shows("Delete reading?")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.shows("142/88 mmHg")
    }
    @Test fun `dark phone`() = render("screen-measurements-redesign-dark", ThemeMode.DARK)
    @Test fun `high contrast phone`() =
        // The metric chip row that made this the first high-contrast capture of `ChoicePill`'s
        // selected border went with the Track split; it now covers the hero chart and
        // its range pill. `renderScreen` has no `highContrast` param, so `render` re-wraps the theme.
        render("screen-measurements-redesign-high-contrast", contrast = true)
    @Test fun `enlarged phone and recent`() {
        render("screen-measurements-redesign-large-text", fontScale = 2f)
        // The Recent row — the analytics panel's paired "Latest" figure carries the same text.
        compose.onNode(hasText("142/88 mmHg", substring = false) and hasClickAction()).performScrollTo()
        // The row's status is its own per-reading policy read (rememberReadingPolicies); a capture before it
        // lands bakes in a row without "· Above your range".
        compose.awaitText("· Above your range")
        compose.capture("screen-measurements-redesign-large-text-recent")
        compose.onNodeWithText("Target range", substring = false).performScrollTo().performClick()
        compose.shows("Reference range · Blood pressure")
        compose.captureDialog("screen-measurements-redesign-range-large-text")
    }
    @Test fun `the range menu changes the window and blood pressure states no conclusion yet`() {
        render(null)
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performScrollTo().performClick()
        compose.onNodeWithText("14 days", substring = false).performClick()
        // A new window is a new query: the hero returns, carrying the new window, once it lands.
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Time range, 14 days. Change").fetchSemanticsNodes().isNotEmpty()
        }
        compose.awaitText("142/88 mmHg")
        // Fourteen days are raw readings — but the tag beside a headline judges systolic alone, so no
        // sentence is built on it until the pair-aware verdict lands.
        compose.awaitText("Average BP")
        compose.waitForIdle()
        Assert.assertEquals(0, compose.countOf("of the last"))
        Assert.assertEquals(0, compose.countOf("Latest blood pressure reading"))
        compose.onNodeWithText("Target range", substring = false).performScrollTo().performClick()
        compose.shows("Reference range · Blood pressure")
        compose.onNodeWithText("Cancel", substring = false).performClick()
    }
    /** A one-edge personal range is still named in the caption (twin: web "Your range ≤ 10"); only no edge
     *  at all reads "No reference range". */
    @Test fun `a high-only personal range names its edge in the caption`() {
        api.onSummaryPolicies(FAMILY_ID) { _, metric -> if (metric == "blood_pressure") testDelivered("mmHg", null, 135.0, label = "Personal target") else null }
        render(null)
        compose.awaitText("Target ≤ 135 · your range")
        Assert.assertEquals(0, compose.countOf("No reference range"))
    }
    @Test fun `an editor logs this metric and pins it to Trends`() {
        api.onMethod("families/$FAMILY_ID/metric-ranges/favorite", "PUT",
            """{"id":"range-1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","favorite":true}""")
        render(null)
        compose.onNodeWithText("Log blood pressure", substring = false).performScrollTo().performClick()
        Assert.assertEquals(listOf("mem-1" to "blood_pressure"), logged)
        compose.onNode(hasContentDescription("Pin to Track") and hasClickAction()).performClick()
        compose.waitUntil(10_000) { api.requests.any { it == "PUT families/$FAMILY_ID/metric-ranges/favorite" } }
        val body = Gson().fromJson(
            api.requestBodies.last { it.first == "PUT" && it.second == "families/$FAMILY_ID/metric-ranges/favorite" }.third,
            MetricRangeFavorite::class.java,
        )
        Assert.assertEquals(MetricRangeFavorite("mem-1", "blood_pressure", null, true), body)
    }
    @Test fun `a pin follows the server and waits for the reload`() {
        api.onMethod("families/$FAMILY_ID/metric-ranges/favorite", "PUT",
            """{"id":"range-1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","favorite":true}""")
        render(null)
        val rangesRead = "GET families/$FAMILY_ID/metric-ranges"
        val readsBefore = api.requests.count { it == rangesRead }
        // The server now holds the pin; the reload that follows the write says so, slowly.
        api.on("families/$FAMILY_ID/metric-ranges",
            """[{"id":"range-1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","low":110,"high":135,"value2_low":70,"value2_high":85,"favorite":true}]""",
            bodyDelayMs = 1500)
        compose.onNode(hasContentDescription("Pin to Track") and hasClickAction()).performClick()
        // The write has answered and the reload is under way: the toggle still shows the old state
        // and cannot be tapped again until the server's answer lands.
        compose.waitUntil(10_000) { api.requests.count { it == rangesRead } > readsBefore }
        compose.onNodeWithContentDescription("Pin to Track").assertIsNotEnabled()
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Unpin from Track").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(hasContentDescription("Unpin from Track") and hasClickAction()).assertIsOn().assertIsEnabled()
    }
    @Test fun `a refused pin says so and the toggle stays as it was`() {
        api.onMethod("families/$FAMILY_ID/metric-ranges/favorite", "PUT", "{}", statusCode = 503)
        render(null)
        compose.onNode(hasContentDescription("Pin to Track") and hasClickAction()).performClick()
        compose.awaitText("Could not update pinned metric. Try again.")
        compose.onNode(hasContentDescription("Pin to Track") and hasClickAction()).assertIsOff()
    }
    @Test fun `viewer retains read controls without writes`() {
        render(null, role = "viewer")
        compose.onNodeWithText("Log blood pressure", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Target range", substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Pin to Track").assertDoesNotExist()
        compose.onNodeWithContentDescription("Time range, 90 days. Change").assertExists()
        compose.onNodeWithText("Show medications & supplements").performScrollTo().assertIsDisplayed()
    }
    @Test fun `failed reading delete keeps the row and says so`() {
        api.onMethod("families/$FAMILY_ID/measurements/bp-4", "DELETE", "{}", statusCode = 500)
        render(null)
        awaitPopulatedDetail()
        compose.swipeDeleteRecent("142/88 mmHg")
        compose.shows("Delete reading?")
        compose.onNode(hasText("Delete", substring = false) and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Couldn't delete this reading.")
        // The confirmation stays open with the reason; the reading is still listed behind it.
        compose.shows("Delete reading?")
        compose.captureDialog("measurement-delete-failed")
        compose.onNode(hasText("Cancel", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.shows("142/88 mmHg")
        Assert.assertEquals(1, api.requests.count { it == "DELETE families/$FAMILY_ID/measurements/bp-4" })
    }
    /** Sparse-to-raw promotion and the nudge on the redesigned hero: four readings in a 90-day window are
     *  charted as those readings, never as "hourly mean" buckets, and the series' exact total asks
     *  for the next one. */
    @Test fun `a sparse window is charted from its readings and asks for the next one`() {
        api.on("families/$FAMILY_ID/measurements/daily", daily(scale = 1))
        render(null, waitForBucket = false)
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Measurement chart, 4 readings", substring = true)
                .fetchSemanticsNodes().isNotEmpty()
        }
        Assert.assertEquals(0, compose.countOf("hourly mean"))
        // What was counted is what is fetched: this series over the complete selected account
        // dates, with the midnight AFTER the final day as the exclusive end.
        val promoted = api.requestUrls.map { it.toHttpUrl() }.single {
            it.encodedPath.endsWith("/measurements") && it.queryParameter("metric_type") == "blood_pressure" &&
                it.queryParameter("max_points") == RAW_PROMOTE_MAX_READINGS.toString()
        }
        Assert.assertEquals("2026-06-02T00:00:00Z", promoted.queryParameter("start"))
        Assert.assertEquals("2026-08-31T00:00:00Z", promoted.queryParameter("end"))
        Assert.assertEquals("UTC", promoted.queryParameter("tz"))
        Assert.assertNull(promoted.queryParameter("limit"))
        compose.awaitText("4 readings so far · statistics and patterns appear at 5")
        Assert.assertTrue(api.requestUrls.any {
            "member_id=mem-1" in it && "metric_type=blood_pressure" in it && "limit=50" in it &&
                "start=" !in it && "end=" !in it && "max_points=" !in it
        })
        compose.onNodeWithText("+ Log Blood pressure", substring = false).performScrollTo().performClick()
        Assert.assertEquals(listOf("mem-1" to "blood_pressure"), logged)
    }
    @Test fun `a viewer gets no nudge to log`() {
        render(null, role = "viewer")
        // The all-time probe (limit, no window) has answered: the nudge is withheld, not pending.
        compose.waitUntil(10_000) {
            api.requestUrls.any { "metric_type=blood_pressure" in it && "limit=50" in it && "start=" !in it }
        }
        compose.waitForIdle()
        Assert.assertEquals(0, compose.countOf("readings so far"))
    }
    /** Auto-fit: four months after the last reading, the 90-day default would open on
     *  nothing — the window widens to the narrowest one holding it. */
    @Test fun `the window widens to hold the newest reading`() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = 900) {
            MeasurementsScreen(vm, testSession(onboarding = mapOf("measurements" to "done")),
                preselectMetric = "blood_pressure", currentDay = LocalDate.of(2026, 12, 30),
                currentTimeMillis = java.time.Instant.parse("2026-12-30T12:00:00Z").toEpochMilli(),
                onLogReading = { _, _, _ -> })
        }
        compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Time range, 1 year. Change").fetchSemanticsNodes().isNotEmpty()
        }
    }
    /** Raw readings hold this whole window, so nothing is missing and nothing is said. */
    @Test fun `a history the server still prepares shows its readings and is read again until it is ready`() {
        val preparing = """{"coverage":{"complete":false,"rebuilding":true},"days":[]}"""
        api.on("families/$FAMILY_ID/measurements/daily", preparing)
        render(null, waitForBucket = false)
        compose.shows("142/88 mmHg")
        Assert.assertEquals(0, compose.countOf("Preparing your full history"))
        api.on("families/$FAMILY_ID/measurements/daily", daily(scale = 300))
        compose.mainClock.advanceTimeBy(HISTORY_RETRY_MS + 500)
        compose.waitUntil(20_000) {
            compose.onAllNodesWithContentDescription("Measurement chart, 3 hours", substring = true).fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun render(name: String?, theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f,
                       role: String = "owner", waitForBucket: Boolean = true, contrast: Boolean = false) {
        val vm = testViewModel(api.repository())
        // No `below`: Measurements is a Trends tracker, not a hub, so the shell gives its header no
        // row of sub-views (the Track pill row it used to carry is gone).
        compose.renderScreen(heightDp = 900, theme = theme, fontScale = fontScale) {
            // A nested DossierMDTheme, matching ActualShellRedesignTest's own high-contrast
            // pattern: `renderScreen`'s own theme wrapper has no `highContrast` param, so a
            // capture that needs one re-wraps here instead of widening the shared harness.
            DossierMDTheme(mode = theme, highContrast = contrast) {
                MeasurementsScreen(vm, testSession(role = role, onboarding = mapOf("measurements" to "done")),
                    preselectMetric = "blood_pressure", currentDay = LocalDate.of(2026, 8, 30),
                    currentTimeMillis = java.time.Instant.parse("2026-08-30T12:00:00Z").toEpochMilli(),
                    onLogReading = { member, series, _ -> logged += member to series })
            }
        }
        compose.awaitText("142/88")
        compose.awaitText("142/88 mmHg")
        if (waitForBucket) compose.waitUntil(10_000) {
            compose.onAllNodesWithContentDescription("Measurement chart, 3 hours", substring = true)
                .fetchSemanticsNodes().isNotEmpty()
        }
        if (name != null) {
            awaitPopulatedDetail()
            compose.capture(name)
        }
    }

    private fun awaitPopulatedDetail() {
        // The chart, all-time probe and analytics are separate reads. Wait for positive results
        // from both optional reads before capturing or scrolling to a row whose position they move.
        compose.awaitText("4 readings so far · statistics and patterns appear at 5")
        compose.onNodeWithText("+ Log Blood pressure", substring = false).assertExists()
        compose.awaitText("Average BP")
        // ...and the summary's delivered policy (band, status chip), a read of its own.
        compose.awaitMeasurementDetail()
    }

    /** The blood-pressure hour buckets; [scale] readings stand behind each of the four real ones. */
    private fun daily(scale: Int): String {
        val buckets = listOf(Triple(28, 133, 1), Triple(29, 138, 1), Triple(30, 140, 2)).joinToString { (day, mean, n) ->
            val count = n * scale
            """{"member_id":"mem-1","metric_type":"blood_pressure","day":"2026-08-$day","grain":"hour","hour":8,"count":$count,"mean":$mean,"min":${if (day == 30) 138 else mean},"max":${if (day == 30) 142 else mean},"first":${if (day == 30) 138 else mean},"last":${if (day == 30) 142 else mean},"total":${mean * count},"unit":"mmHg","sources":["device"],"value2_mean":${if (day == 28) 84 else if (day == 29) 86 else 87}}"""
        }
        return """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[$buckets]}"""
    }

    private fun reading(id: String, metric: String, value: Double, value2: Double?, unit: String,
                        at: String, source: String, sourceLabel: String): String =
        """{"id":"$id","member_id":"mem-1","metric_type":"$metric","value":$value,"value2":$value2,"unit":"$unit","measured_at":"$at","source":"$source","source_label":"$sourceLabel"}"""
}
