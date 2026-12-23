package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.DossierShell
import com.dossiermd.ui.theme.ThemeMode
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import okhttp3.HttpUrl.Companion.toHttpUrl
import java.time.Instant
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class MeasurementsReadStateTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api: FakeApi
    private val member = mutableStateOf("mem-1")
    private val session = mutableStateOf(testSession(onboarding=mapOf("measurements" to "done")))
    private var day=LocalDate.of(2026,9,8)
    private var now = Instant.parse("2026-09-08T07:05:00Z")
    private val originalZone = DateFormatPrefs.timeZone
    private var devices=0
    private val logged= mutableListOf<String>()
    private fun path(endpoint:String)="families/$FAMILY_ID/$endpoint"
    private fun reading(value:Int=128)=canonicalReadingsJson("""[{"id":"bp-1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","value":$value,"value2":82,"source":"manual","measured_at":"2026-09-08T08:00:00Z"}]""")
    @Before fun setup() {
        api=FakeApi()
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId=null
        logged.clear()
        api.on(path("members"),"""[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]""")
        api.on(path("measurements"),reading())
        api.on(path("metric-ranges"),"""[{"id":"range","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","low":110,"high":135}]""")
        api.on(path("measurements/daily"),"""{"coverage":{"complete":true},"days":[{"member_id":"mem-1","metric_type":"blood_pressure","day":"2026-09-08","grain":"hour","hour":8,"count":1,"mean":128,"min":128,"max":128,"first":128,"last":128,"total":128,"unit":"mmHg","value2_mean":82}]}""")
        // The band reaches the page as the summary's server-resolved policy (Maya's own
        // 110–135 target). Only the page's label-policy read spans whole days; the sub-day edge
        // slices keep their previous empty answer.
        api.onMethodResponse(path("measurements/summary"), "GET") { request ->
            val url = request.requestUrl!!
            val start = summaryInstant(url.queryParameter("start"))
            val end = summaryInstant(url.queryParameter("end"))
            val wholeDays = start != null && end != null && java.time.Duration.between(start, end) >= java.time.Duration.ofDays(1)
            if (wholeDays) summaryPolicyResponse(request) { m, metric ->
                if (m == "mem-1" && metric == "blood_pressure") testDelivered("mmHg", 110.0, 135.0, 60.0, 80.0, label = "Personal target") else null
            } else okhttp3.mockwebserver.MockResponse()
                .setResponseCode(200).setHeader("Content-Type", "application/json").setBody("[]")
        }
    }
    @After fun close() { api.stop(); ActivePerson.memberId=null; DateFormatPrefs.timeZone = originalZone }
    @Test fun confirmedEmptyOffersRealDevicesAction() {
        empty()
        render()
        compose.awaitText("No readings yet")
        compose.onNodeWithText("Connect a device").assertIsDisplayed()
        compose.capture("measurements-empty-read-state")
        compose.onNodeWithText("Connect a device").performClick()
        Assert.assertEquals(1,devices)
        Assert.assertTrue(api.requestUrls.any { it.contains("limit=1") && !it.contains("start=") && !it.contains("end=") })
    }
    @Test fun enlargedEmptyKeepsActions() {
        empty(); render(scale=2f)
        compose.awaitText("No readings yet")
        compose.onNodeWithText("Connect a device").performScrollTo().assertIsDisplayed()
        compose.capture("measurements-empty-read-state-large")
        compose.onNodeWithText("Log a reading").performScrollTo().performClick()
        compose.waitUntil(5000) { logged.isNotEmpty() }
    }
    @Test fun emptyStateHandsLoggingToTheEditorRouteAndWritesNothingItself() {
        empty()
        render()
        compose.awaitText("No readings yet")
        compose.onNodeWithText("Log a reading", substring=false).performClick()
        // The hub carries no second, modal copy of the reading form: it opens the page.
        compose.waitUntil(5000) { logged.isNotEmpty() }
        Assert.assertEquals(listOf("blood_pressure"), logged)
        compose.onNodeWithText("Save reading").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    @Test fun oldHistoryOutsideWindowIsNotFirstRun() {
        empty()
        api.onQuery(path("measurements"),mapOf("limit" to "1"),reading().replace("2026-09-08","2020-01-01"))
        render()
        compose.awaitText("No readings in this range")
        compose.onNodeWithText("No readings yet").assertDoesNotExist()
        // An empty window is still this metric's page: the window can be widened from its hero.
        compose.onNodeWithContentDescription("Time range, 90 days. Change").assertExists()
    }
    @Test fun unreadableDailyHistoryShowsReadFailureWithoutAnEmptyChart() {
        api.on(path("measurements/daily"), """{"detail":{"code":"measurement_data_unreadable"}}""", 409)
        render()
        compose.awaitText("Couldn't load measurements")
        compose.onNodeWithText("No readings yet").assertDoesNotExist()
        compose.onNodeWithText("No readings in this range").assertDoesNotExist()
    }

    @Test fun corruptOldOnlyHistoryFailsTheMemberWideProbeBeforeSetup() {
        empty()
        session.value = testSession(onboarding = emptyMap())
        api.onMethodResponse(path("measurements"), "GET") { request ->
            val allTime = request.requestUrl?.queryParameter("start") == null
            okhttp3.mockwebserver.MockResponse()
                .setHeader("Content-Type", "application/json")
                .setResponseCode(if (allTime) 409 else 200)
                .setBody(if (allTime) """{"detail":{"code":"measurement_data_unreadable"}}""" else "[]")
        }
        render()
        compose.awaitText("Couldn't load measurements")
        compose.onNodeWithText("No readings yet").assertDoesNotExist()
        compose.onNodeWithText("No readings in this range").assertDoesNotExist()
        compose.onNodeWithText("Track your first measurement").assertDoesNotExist()
        compose.onNodeWithText("Try again").assertExists()
    }

    @Test fun failedSeriesProbeCannotRenderEmptyAndRetriesWithoutConsumingAutoFit() {
        empty()
        val corrupt = java.util.concurrent.atomic.AtomicBoolean(true)
        // The member-wide existence probe succeeds, but decoding the active series fails.
        // Its sole reading is 400 days old, beyond the bounded picker read.
        val old = reading().replace("2026-09-08", "2025-08-04")
        api.onMethodResponse(path("measurements"), "GET") { request ->
            val url = request.requestUrl!!
            val allTime = url.queryParameter("start") == null
            val seriesProbe = allTime && url.queryParameter("limit") == "50"
            okhttp3.mockwebserver.MockResponse()
                .setHeader("Content-Type", "application/json")
                .setResponseCode(if (seriesProbe && corrupt.get()) 409 else 200)
                .setBody(when {
                    seriesProbe && corrupt.get() -> """{"detail":{"code":"measurement_data_unreadable"}}"""
                    allTime -> old
                    else -> "[]"
                })
        }
        render()
        compose.awaitText("Couldn't load measurements")
        compose.onNodeWithText("No readings yet").assertDoesNotExist()
        compose.onNodeWithText("No readings in this range").assertDoesNotExist()
        compose.onNodeWithText("1 reading so far · log another to start a trend").assertDoesNotExist()
        compose.onNodeWithContentDescription("Time range, 90 days. Change").assertExists()
        // A read still on its way would land after the retry and be taken for its answer.
        compose.settleFakeApi()
        compose.runOnIdle { corrupt.set(false) }
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("1 reading so far · log another to start a trend")
        compose.onNodeWithContentDescription("Time range, All time. Change").assertExists()
    }

    @Test fun firstLoadErrorRetriesWithoutFalseEmpty() {
        api.on(path("measurements"),"{}",503)
        render(ThemeMode.DARK)
        compose.awaitText("Couldn't load measurements")
        compose.onNodeWithText("No readings yet").assertDoesNotExist()
        // A failed read cannot say whether the metric is pinned, so it offers no pin to flip.
        compose.onNodeWithContentDescription("Pin to Track").assertDoesNotExist()
        compose.capture("measurements-error-read-state-dark")
        api.on(path("measurements"),reading())
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("128/82")
    }
    @Test fun refreshFailureRetainsWholeSnapshotThenAccessDenialClearsIt() {
        render(ThemeMode.DARK,2f); loaded()
        api.on(path("measurements"),reading(175))
        api.on(path("metric-ranges"),"{}",503,bodyDelayMs=300)
        refresh()
        compose.awaitText("Showing readings from")
        compose.onNodeWithText("175/82",substring=false).assertDoesNotExist()
        // The hero's value+unit merged into one `ValueUnit` text node ("one
        // number+unit"), so the accessible text is "128/82  mmHg", not "128/82" standalone —
        // an exact-text query never matches it. It also now appears in more than one merged
        // node (hero, recent row), so a unique-node query is the wrong tool;
        // `awaitText` (substring, count > 0), the same check `loaded()` above already uses for
        // this exact hero, is what actually proves the retained reading is still shown.
        compose.awaitText("128/82")
        // The stale notice now rides ScreenColumn's fixed `banner` slot (like Sharing/
        // ImportData/Integrations) instead of scrolling away inside the list — it needs no scroll.
        compose.onNodeWithText("Showing readings from",substring=true).assertIsDisplayed()
        // The stale notice lands with the ranges read; the statistics note below the chart follows from the
        // measurements read's own failure state. A capture between the two drew the earlier, half-settled frame.
        compose.awaitText("Refresh readings to update additional statistics")
        // The scroll offset the Refresh click left behind depends on which frame the layout had settled to
        // (the capture alternated between two offsets run to run), so bring the retained hero to the top.
        compose.onAllNodesWithText("128/82", substring = true).onFirst().performScrollTo()
        compose.waitForIdle()
        compose.capture("measurements-stale-read-state-dark-large")
        api.on(path("metric-ranges"),"{}",403)
        compose.onNodeWithText("Retry",substring=false).performClick()
        compose.awaitText("Couldn't load measurements")
        compose.onNodeWithText("128/82",substring=false).assertDoesNotExist()
    }
    @Test fun memberAndAccountTransitionsDoNotExposePreviousReadings() {
        render(); loaded()
        api.on(path("measurements"),reading(117),bodyDelayMs=700)
        compose.runOnIdle { member.value="mem-2" }
        compose.onNodeWithText("128/82",substring=false).assertDoesNotExist()
        compose.awaitText("117/82")
        api.on(path("measurements"),"{}",403)
        compose.runOnIdle { session.value=session.value.copy(me=session.value.me.copy(id="different-account")) }
        compose.onNodeWithText("117/82",substring=false).assertDoesNotExist()
        compose.awaitText("Couldn't load measurements")
    }
    @Test fun windowTransitionDropsPriorSnapshotWhileNewWindowLoads() {
        render(); loaded()
        api.on(path("measurements"),reading(117),bodyDelayMs=700)
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performClick()
        compose.onNodeWithText("7 days",substring=false).performClick()
        compose.onNodeWithText("128/82",substring=false).assertDoesNotExist()
        compose.awaitText("117/82")
        Assert.assertTrue(api.requestUrls.any { it.contains("start=2026-09-02") })
    }
    /** A window whose read fails keeps the window control, and says which window failed. */
    @Test fun aFailedWindowCanBeChangedBack() {
        render(); loaded()
        // A read that lands later moves the range picker under the tap.
        compose.settleFakeApi()
        api.on(path("measurements"),"{}",503)
        compose.onNodeWithContentDescription("Time range, 90 days. Change").performClick()
        compose.onNodeWithText("14 days",substring=false).performClick()
        compose.awaitText("Couldn't load measurements")
        compose.onNodeWithContentDescription("Time range, 14 days. Change").assertExists()
        compose.onNodeWithText("Your readings for this window (14 days) could not be loaded. Try again, or choose another window.").assertExists()
        api.on(path("measurements"),reading())
        compose.onNodeWithContentDescription("Time range, 14 days. Change").performClick()
        compose.onNodeWithText("90 days",substring=false).performClick()
        compose.awaitText("128/82")
        compose.onNodeWithContentDescription("Time range, 90 days. Change").assertExists()
    }
    @Test fun familyTransitionClearsSnapshotEvenWhenMemberIdIsReused() {
        render(); loaded()
        api.on("families/other-family/measurements", "{}", 403)
        compose.runOnIdle { session.value=session.value.copy(activeFamilyId="other-family") }
        compose.onNodeWithText("128/82",substring=false).assertDoesNotExist()
        compose.awaitText("Couldn't load measurements")
    }
    @Test fun emptyViewerHasNoWriteOrDeviceConnectionAction() {
        empty(); session.value=session.value.copy(role="viewer")
        render(); compose.awaitText("No readings yet")
        compose.onNodeWithText("Log a reading").assertDoesNotExist()
        compose.onNodeWithText("Connect a device").assertDoesNotExist()
        compose.onNodeWithContentDescription("Time range, 90 days. Change").assertDoesNotExist()
    }
    @Test fun rollupAccessDenialIsNotConvertedToRawFallback() = runBlocking {
        api.on(path("measurements/daily"),"{}",403)
        val query=MeasurementsQuery("account",FAMILY_ID,"mem-1","2026-06-11T00:00:00Z","2026-09-09T00:00:00Z",
            "2026-06-11T00:00:00Z",LocalDate.of(2026,6,11),day,Grain.HOUR,"blood_pressure")
        val error=runCatching { readMeasurements(api.repository(),query) }.exceptionOrNull()
        Assert.assertEquals(403,(error as? retrofit2.HttpException)?.code())
    }
    @Test fun londonRepeatedHourAndFinalMicrosecondDrawWithoutTheNextMidnight() {
        val win = measurementFetchBounds(TimeRangeSel("custom", "2026-10-25", "2026-10-25"), java.time.ZoneId.of("Europe/London"))
        val rows = listOf("2026-10-25T01:30:00+01:00", "2026-10-25T01:30:00Z", "2026-10-25T23:59:59.999999Z", "2026-10-26T00:00:00Z")
            .mapIndexed { index, at -> com.dossiermd.data.MeasurementOut("$index", "mem-1", "blood_pressure", "mmHg", at, if (index == 3) 999.0 else 128.0 + index, value2=82.0, source="manual") }
        compose.renderScreen {
            MeasurementChart(points=rows, range=TimeRangeSel("custom", "2026-10-25", "2026-10-25"),
                domain=ChartDomain(win.startInstant.toEpochMilli(), win.endExclusiveInstant.toEpochMilli()), measurementWindow=win)
        }
        compose.onNodeWithContentDescription("Measurement chart, 3 readings", substring=true).assertExists()
        compose.onNodeWithContentDescription("999", substring=true).assertDoesNotExist()
    }

    // A Kathmandu 90D window reads its interior
    // hour buckets plus its two partial edge hours exactly, and the member read stays decimated.
    // It used to drop to an undecimated 30-day raw read of every metric behind "Show anyway".
    @Test fun kathmanduWindowReadsInteriorBucketsAndExactEdgeSlices() {
        render(); compose.awaitText("128/82")
        // The signed-out test VM clears the account format on start, so the account zone is
        // applied once it has settled; only the reads made in that zone are inspected.
        val seen = api.requestUrls.size
        compose.runOnIdle { DateFormatPrefs.timeZone = "Asia/Kathmandu" }
        fun zoned() = api.requestUrls.drop(seen)
        // A plain waitUntil never delivers a write made outside composition: it passed only while a
        // read was still landing to do it as a side effect. waitUntilShowing delivers it each poll.
        runCatching { compose.waitUntilShowing(5000) { zoned().count { it.contains("measurements/summary") } >= 2 } }
            .onFailure { throw AssertionError("zone=${DateFormatPrefs.context.timezone} urls=${zoned()}", it) }
        compose.awaitText("128/82")
        compose.onNodeWithText("UTC summaries do not cover", substring=true).assertDoesNotExist()
        compose.onNodeWithText("Show anyway").assertDoesNotExist()
        compose.settleFakeApi() // every read of the window, in whatever order they went out
        val urls = zoned().map { it.toHttpUrl() }
        val daily = urls.first { it.encodedPath.endsWith("/measurements/daily") }
        Assert.assertEquals(listOf("2026-06-10", "2026-09-08", "hour"),
            listOf(daily.queryParameter("start"), daily.queryParameter("end"), daily.queryParameter("grain")))
        val summaries = urls.filter { it.encodedPath.endsWith("/measurements/summary") }
        // The page's label policy is one whole-window read at the label options.
        val policyRead = summaries.filter {
            it.queryParameter("start") == "2026-06-10T18:15:00Z" && it.queryParameter("end") == "2026-09-08T18:15:00Z"
        }
        Assert.assertTrue(policyRead.isNotEmpty() && policyRead.all { it.queryParameter("hist_bins") == "12" && it.queryParameter("agp_slots") == "0" })
        // Every summary request carries the default label options, so the rollup's edge slices are
        // told apart by SPAN: each is a partial hour, while the label reads (the window policy above
        // and the recent rows' own visible-span policy) cover whole account days.
        fun spanOf(url: okhttp3.HttpUrl) = java.time.Duration.between(
            java.time.Instant.parse(url.queryParameter("start")), java.time.Instant.parse(url.queryParameter("end")))
        val slices = summaries.filter { spanOf(it) < java.time.Duration.ofHours(1) }
            .map { Triple(it.queryParameter("start"), it.queryParameter("end"), it.queryParameter("tz")) }.distinct()
            .sortedBy { it.first }  // the two edge slices may be read in either order
        Assert.assertEquals(listOf(
            Triple("2026-06-10T18:15:00Z", "2026-06-10T19:00:00Z", "Asia/Kathmandu"),
            Triple("2026-09-08T18:00:00Z", "2026-09-08T18:15:00Z", "Asia/Kathmandu"),
        ), slices)
        val member = urls.first { it.encodedPath.endsWith("/measurements") && it.queryParameter("metric_type") == null && it.queryParameter("limit") == null }
        Assert.assertEquals("2026-06-10T18:15:00Z", member.queryParameter("start"))
        Assert.assertEquals("2026-09-08T18:15:00Z", member.queryParameter("end"))
        Assert.assertEquals("1000", member.queryParameter("max_points"))
    }

    @Test fun aucklandTodayUsesTheAccountDayEvenWhileUtcStillNamesYesterday() {
        day = LocalDate.of(2026, 10, 17)
        now = Instant.parse("2026-10-16T12:00:00Z")
        api.on(path("measurements"), reading().replace("2026-09-08T08:00:00Z", "2026-10-16T12:00:00Z"))
        render(); compose.awaitText("128/82")
        // Applied after the signed-out test VM's start-up clear (account format context).
        compose.runOnIdle { DateFormatPrefs.timeZone = "Pacific/Auckland" }
        runCatching { compose.waitUntilShowing(5000) { api.requestUrls.any { it.contains("end=2026-10-17T11") && it.contains("tz=Pacific") } } }
            .onFailure { throw AssertionError("zone=${DateFormatPrefs.context.timezone} urls=${api.requestUrls}", it) }
    }

    @Test fun invalidMeasurementWindowIsReadFailureAndKeepsTheSession() {
        api.on(path("measurements"), """{"detail":{"code":"measurement_window_invalid","message":"Choose valid measurement dates and a time zone."}}""", 422)
        render()
        compose.awaitText("Couldn't load measurements")
        compose.onNodeWithText("No readings yet").assertDoesNotExist()
        compose.onNodeWithText("No readings in this range").assertDoesNotExist()
        compose.onNodeWithText("Try again").assertExists()
        Assert.assertEquals("mem-1", member.value)
        Assert.assertFalse(OfflineState.offline)
    }

    private fun empty() {
        api.on(path("measurements"),"[]")
        api.on(path("measurements/daily"),"""{"coverage":{"complete":true},"days":[]}""")
    }
    private fun loaded() {
        compose.awaitText("128/82")
        compose.awaitText("Target 110")
        compose.waitForIdle()
    }
    private fun refresh() {
        compose.onNodeWithText("Refresh readings",substring=false).performScrollTo().performClick()
    }
    private fun render(theme:ThemeMode=ThemeMode.LIGHT,scale:Float=1f) {
        val vm=testViewModel(api.repository())
        compose.renderScreen(theme=theme,fontScale=scale,widthDp=412,heightDp=892) {
            DossierShell(tabDestinations(),TRENDS_ROUTE,{},{}) { padding ->
                Box(Modifier.fillMaxSize().padding(padding)) {
                    MeasurementsScreen(vm,session.value,preselectMemberId=member.value,preselectMetric="blood_pressure",
                        currentDay=day,currentTimeMillis=now.toEpochMilli(),
                        onOpenDevices={devices++}, onLogReading={ _, series, _ -> logged += series },
                        readClock={now.toEpochMilli()})
                }
            }
        }
    }
}
