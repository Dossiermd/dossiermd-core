package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.SeriesSummaryOut
import com.google.gson.Gson
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.time.ZoneId
import java.util.concurrent.TimeUnit

/**
 * `load` keeps its last value while a new key loads, so a summary read must be
 * checked again against the CURRENT scope. Scope A answers Ready; scope B is held pending; the
 * state must be Unavailable — never A's band, "Personal target" or verdict on B (SpO2 ↔ body fat,
 * a person or date switch). TWIN: web and iOS key the read by scope.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class SummaryScopeFenceTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val window = measurementFetchBounds(TimeRangeSel("custom", "2026-10-01", "2026-10-14"), ZoneId.of("UTC"))

    private var previousZone: String? = null

    @Before fun setUp() {
        previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        api = FakeApi().onMethodResponse("families/$FAMILY_ID/measurements/summary", "GET") { request ->
            val url = request.requestUrl!!
            val metric = url.queryParameter("metric_type").orEmpty()
            val unit = summaryUnitFor(metric, null)
            val body = Gson().toJson(listOf(SeriesSummaryOut(
                metric_type = metric, member_id = url.queryParameter("member_id"), unit = unit,
                window_start = url.queryParameter("start"), window_end_exclusive = url.queryParameter("end"),
                tz = url.queryParameter("tz") ?: "UTC", complete = true, policy_version = 1, canonical_version = 1,
                resolved_range = testDelivered(unit, 60.0, 100.0, label = "Personal target"),
            )))
            val response = MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(body)
            // Scope A answers at once; every other scope is held well past the assertions.
            if (metric == "heart_rate") response else response.setHeadersDelay(10, TimeUnit.SECONDS)
        }
    }

    @After fun tearDown() {
        compose.mainClock.autoAdvance = true
        api.stop()
        DateFormatPrefs.timeZone = previousZone
    }

    @Test fun theStateIsCheckedAgainstTheCurrentScope() {
        val a = summaryScope("mem-1", "heart_rate", null, null, window)
        val b = summaryScope("mem-1", "oxygen_saturation", null, null, window)
        val summaryA = SeriesSummaryOut(metric_type = "heart_rate", member_id = "mem-1", unit = summaryUnitFor("heart_rate", null),
            window_start = window.start, window_end_exclusive = window.end, tz = window.tz, complete = true,
            policy_version = 1, canonical_version = 1, resolved_range = testDelivered("bpm", 60.0, 100.0))
        assertTrue(stateForScope(Result.success(SummaryState.Ready(summaryA)), a) is SummaryState.Ready)
        assertTrue(stateForScope(Result.success(SummaryState.Ready(summaryA)), b) is SummaryState.Unavailable)
        assertTrue(stateForScope(null, a) is SummaryState.Unavailable)
        assertTrue(stateForScope(Result.failure(RuntimeException("offline")), a) is SummaryState.Unavailable)
    }

    /** A document row with a reviewed date alone is compared on that account day (its midday), never today. */
    @Test fun aReviewedDateAloneIsItsAccountMidday() {
        assertEquals("2026-10-05T12:00:00Z", documentInstant("2026-10-05"))
        assertEquals("2026-10-05T08:30:00Z", documentInstant("2026-10-05T08:30"))
        assertEquals("2026-10-05T06:30:00Z", documentInstant("2026-10-05T08:30:00+02:00"))
        assertNull(documentInstant(""))
    }

    @Test fun aNewScopeIsUnavailableWhileItsReadIsPending() {
        val repo = api.repository()
        var scope by mutableStateOf(summaryScope("mem-1", "heart_rate", null, null, window))
        var seen: SummaryState? = null
        compose.setContent { seen = rememberSummaryState(repo, FAMILY_ID, scope) }
        compose.waitUntil(20_000) { seen is SummaryState.Ready }
        compose.mainClock.autoAdvance = false
        compose.runOnUiThread {
            scope = summaryScope("mem-1", "oxygen_saturation", null, null, window)
            androidx.compose.runtime.snapshots.Snapshot.sendApplyNotifications()
        }
        compose.mainClock.advanceTimeByFrame()
        compose.mainClock.advanceTimeByFrame()
        assertTrue("a pending scope must not show the previous scope's Ready: $seen", seen is SummaryState.Unavailable)
        assertTrue("a pending scope is loading, not failed: $seen", (seen as SummaryState.Unavailable).pending)
    }

    @Test fun aNewCaptureDraftIsUnavailableWhileItsPolicyIsPending() {
        val repo = api.repository()
        val at = "2026-10-10T08:00:00Z"
        var draft by mutableStateOf(CaptureDraft("mem-1", "heart_rate", null, "bpm", at, 72.0, null))
        var seen: SummaryState? = null
        compose.setContent { seen = rememberCapturePolicy(repo, FAMILY_ID, draft) }
        compose.waitUntil(20_000) { seen is SummaryState.Ready }
        compose.mainClock.autoAdvance = false
        compose.runOnUiThread {
            draft = CaptureDraft("mem-1", "oxygen_saturation", null, "%", at, 72.0, null)
            androidx.compose.runtime.snapshots.Snapshot.sendApplyNotifications()
        }
        compose.mainClock.advanceTimeByFrame()
        compose.mainClock.advanceTimeByFrame()
        assertTrue("a pending draft scope must not show the previous policy: $seen", seen is SummaryState.Unavailable)
    }
}
