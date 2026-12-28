package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonArray
import com.google.gson.JsonObject
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File

// The capture comparison reads the DELIVERED server policy of the draft's person, series
// and proposed date (a label-only summary). TWIN: web CaptureRangeContext.test.tsx ↔ iOS
// SummaryConsumersTests.testCaptureComparisonsUseDeliveredPolicy.
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CaptureRangeRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gson = Gson()
    private val summaryPath = "families/$FAMILY_ID/measurements/summary"
    private val capturedAt = "2026-09-08T08:12:00Z"
    @Before fun setup() { api = FakeApi() }
    @After fun close() { api.stop() }

    private fun render(large: Boolean = false) {
        val repo = api.repository()
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            AddMeasurementDialog("mem-1", {}, {}, lockedMetric = "weight", memberName = "Maya Wilson",
                repo = repo, familyId = FAMILY_ID, initialCapturedAt = java.time.Instant.parse(capturedAt))
        }
    }
    // Blood pressure has its own paired band strip on the page (ManualBpBandContext, pinned by
    // PersonHistoryRoutesTest); this class owns the single-value strip every other metric gets.
    private fun setValue(value: String) {
        compose.onNodeWithContentDescription("Weight value").performScrollTo().performTextReplacement(value)
    }

    /** A complete label summary for the draft's own day, carrying a personal 60–80 kg target. */
    private fun personalPolicy() {
        val root = generateSequence(File(".").absoluteFile) { it.parentFile }
            .first { File(it, "tests/fixtures/measurement_summary_contract_v1.json").isFile }
        val case = gson.fromJson(File(root, "tests/fixtures/measurement_summary_contract_v1.json").readText(), JsonObject::class.java)
            .getAsJsonObject("cases").getAsJsonObject("complete").deepCopy()
        val w = accountDayWindow(capturedAt, displayZone())!!
        case.addProperty("member_id", "mem-1")
        case.addProperty("metric_type", "weight")
        case.addProperty("unit", "kg")
        case.addProperty("window_start", w.start)
        case.addProperty("window_end_exclusive", w.end)
        case.addProperty("tz", w.tz)
        case.add("profile", JsonArray())
        case.add("resolved_range", gson.toJsonTree(ResolvedRangeOut(
            low = 60.0, high = 80.0, unit = "kg", label = "Personal target", lo_inclusive = true, hi_inclusive = true,
            states = RangeStatesOut(low = "available", high = "available", target = "absent", value2_low = "absent", value2_high = "absent"),
        )))
        api.on(summaryPath, "[$case]")
    }

    @Test fun editedValueUpdatesTheDeliveredComparisonWithoutSavingOrRefetching() {
        personalPolicy(); render(); setValue("96")
        compose.awaitText("Personal target 60–80 kg")
        compose.onNodeWithContentDescription("Reading: 96 kg · Above your range", substring = true).performScrollTo().assertIsDisplayed()
        compose.capture("manual-reading-live-range")
        setValue("72")
        compose.awaitText("Within your range")
        compose.onNodeWithContentDescription("Reading: 96 kg · Above your range", substring = true).assertDoesNotExist()
        val reads = api.requestUrls.filter { it.substringBefore('?').endsWith("/measurements/summary") }
        assertEquals(1, reads.size)
        val url = reads.single().toHttpUrl()
        assertEquals("mem-1", url.queryParameter("member_id"))
        assertEquals("weight", url.queryParameter("metric_type"))
        assertEquals("12", url.queryParameter("hist_bins"))
        assertEquals("0", url.queryParameter("agp_slots"))
        assertFalse(api.requests.any { it.substringBefore('?').endsWith("/metric-ranges") })
        assertFalse(api.requestBodies.any { it.first == "POST" })
    }

    @Test fun darkLargeComparisonAndSaveRemainReachable() {
        personalPolicy(); render(true); setValue("96")
        compose.awaitText("Personal target 60–80 kg")
        compose.onNodeWithContentDescription("Reading: 96 kg · Above your range", substring = true).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Save reading").assertIsDisplayed().assertIsEnabled()
        compose.capture("manual-reading-live-range-dark-large")
    }

    @Test fun failedPolicyReadDoesNotInventStatusOrBlockSave() {
        api.on(summaryPath, "{}", statusCode = 503); render(); setValue("96")
        compose.awaitText(CAPTURE_UNAVAILABLE)
        compose.onAllNodesWithText("Above your range", substring = true).assertCountEquals(0)
        compose.onAllNodesWithText("Within your range", substring = true).assertCountEquals(0)
        compose.onNodeWithText("Save reading").assertIsEnabled()
    }

    // ---- The single-entry log dialog offers a range for a series without one.
    // TWIN: web CaptureRangeContext.test.tsx / AddMeasurementDialog.test.tsx ↔ iOS TwinLogicTests.swift.

    private val rangesPath = "families/$FAMILY_ID/metric-ranges"

    /** Every policy read answers a complete label summary of exactly the requested scope, carrying the
     *  person's own range ([personal], read per request; null = none) and the server's [suggested] one. */
    private fun policy(suggested: ResolvedRangeOut?, personal: () -> ResolvedRangeOut? = { null }) =
        api.onMethodResponse(summaryPath, "GET") { request ->
            val url = request.requestUrl!!
            val metric = url.queryParameter("metric_type")!!
            val summary = SeriesSummaryOut(
                metric_type = metric, member_id = url.queryParameter("member_id"),
                custom_metric = url.queryParameter("custom_metric"), unit = summaryUnitFor(metric, null),
                window_start = url.queryParameter("start"), window_end_exclusive = url.queryParameter("end"),
                tz = url.queryParameter("tz") ?: "UTC", complete = true, policy_version = 1, canonical_version = 1,
                resolved_range = personal(), suggested_range = suggested,
            )
            okhttp3.mockwebserver.MockResponse().setResponseCode(200)
                .setHeader("Content-Type", "application/json").setBody(gson.toJson(listOf(summary)))
        }

    /** The single-entry CREATE dialog (the route launchers' shape: a writer, a user and onCreated). */
    private fun renderCreate(metric: String, unit: String? = null) {
        val repo = api.repository()
        compose.renderScreen {
            AddMeasurementDialog("mem-1", {}, {}, lockedMetric = metric, memberName = "Maya Wilson",
                repo = repo, familyId = FAMILY_ID, initialCapturedAt = java.time.Instant.parse(capturedAt),
                userId = "user-1", onCreated = {}, initialUnit = unit)
        }
    }

    private fun summaryReads() = api.requestUrls.count { it.substringBefore('?').endsWith("/measurements/summary") }

    @Test fun aSeriesWithoutARangeOffersOneAndSaveStaysEnabled() {
        policy(suggested = null)
        renderCreate("weight"); setValue("96")
        compose.awaitText(RangeCopy.NO_RANGE_YET)
        compose.onNodeWithContentDescription("Choose a range for Weight").performScrollTo().assertIsDisplayed()
        compose.onAllNodesWithText(CAPTURE_UNAVAILABLE).assertCountEquals(0)
        compose.onNodeWithText("Save reading").assertIsEnabled()
        // Showing the offer writes nothing.
        assertFalse(api.requestBodies.any { it.first != "GET" })
    }

    @Test fun cancellingTheEditorLeavesTheOfferAndTheDraftAsTheyWere() {
        policy(suggested = null)
        renderCreate("weight"); setValue("96")
        compose.awaitText(RangeCopy.NO_RANGE_YET)
        compose.onNodeWithContentDescription("Choose a range for Weight").performScrollTo().performClick()
        compose.awaitText("Reference range · Weight")
        // No suggestion for this series: the editor opens blank and says nothing about a suggestion.
        val blank = SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.EditableText,
            androidx.compose.ui.text.AnnotatedString(""))
        compose.onNodeWithText("Low (kg)").assert(blank)
        compose.onNodeWithText("High (kg)").assert(blank)
        compose.onAllNodesWithText("Suggested:", substring = true).assertCountEquals(0)
        compose.onNodeWithText("Cancel").performClick()
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText("Reference range · Weight").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText(RangeCopy.NO_RANGE_YET).assertExists()
        compose.onNodeWithContentDescription("Weight value").assertTextContains("96")
        assertFalse(api.requestBodies.any { it.first != "GET" })
    }

    @Test fun savingTheSuggestedRangeRefreshesTheLineAndKeepsTheDraft() {
        val suggested = testDelivered("mmol/L", 3.9, 7.8)
        var personal: ResolvedRangeOut? = null
        policy(suggested) { personal }
        api.onMethod(rangesPath, "PUT",
            """{"id":"r1","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L","low":3.9,"high":7.8}""", 200)
        renderCreate("blood_glucose", "mmol/L")
        compose.onNodeWithContentDescription("Blood glucose value").performScrollTo().performTextReplacement("9.5")
        compose.awaitText(RangeCopy.NO_RANGE_YET)
        compose.onNodeWithContentDescription("Choose a range for Blood glucose").performScrollTo().performClick()
        compose.awaitText("Reference range · Blood glucose")
        // The person has no bound: the empty editor opens on the delivered suggestion.
        compose.onNodeWithText("Low (mmol/L)").assertTextContains("3.9")
        compose.onNodeWithText("High (mmol/L)").assertTextContains("7.8")
        personal = testDelivered("mmol/L", 3.9, 7.8, label = "Personal target")
        compose.onNodeWithText("Save").performClick()
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.first == "PUT" && it.second == rangesPath } }
        val body = com.google.gson.JsonParser.parseString(
            api.requestBodies.last { it.first == "PUT" && it.second == rangesPath }.third).asJsonObject
        assertEquals("mem-1", body["member_id"].asString)
        assertEquals("blood_glucose", body["metric_type"].asString)
        assertEquals("mmol/L", body["unit"].asString)
        assertEquals(3.9, body["low"].asDouble, 0.0)
        assertEquals(7.8, body["high"].asDouble, 0.0)
        // A favourite keeps its star: the range PUT never carries `favorite`.
        assertFalse(body.has("favorite"))
        // The capture line re-reads its policy and now compares with the person's own range.
        compose.awaitText("Above your range")
        compose.onAllNodesWithText(RangeCopy.NO_RANGE_YET).assertCountEquals(0)
        assertEquals(2, summaryReads())
        compose.onNodeWithContentDescription("Blood glucose value").assertTextContains("9.5")
        assertFalse(api.requestBodies.any { it.first == "POST" })
    }

    // Saving a range unmounts the focused "Choose a range" button, so the verdict that
    // replaces it must be announced. The offer and the verdict sit in ONE polite live region (the
    // same semantics node, so TalkBack hears its content change). TWIN: web CaptureRangeContext.test.tsx
    // (aria-live) ↔ iOS CaptureRangeContext (announcement after a saved range).
    @Test fun theVerdictAfterASavedRangeIsAnnouncedFromTheOffersLiveRegion() {
        val suggested = testDelivered("mmol/L", 3.9, 7.8)
        var personal: ResolvedRangeOut? = null
        policy(suggested) { personal }
        api.onMethod(rangesPath, "PUT",
            """{"id":"r1","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L","low":3.9,"high":7.8}""", 200)
        renderCreate("blood_glucose", "mmol/L")
        compose.onNodeWithContentDescription("Blood glucose value").performScrollTo().performTextReplacement("9.5")
        compose.awaitText(RangeCopy.NO_RANGE_YET)
        val polite = SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.LiveRegion,
            androidx.compose.ui.semantics.LiveRegionMode.Polite)
        val offerRegion = compose.onNode(polite and hasAnyDescendant(hasText(RangeCopy.NO_RANGE_YET))).fetchSemanticsNode().id
        compose.onNodeWithContentDescription("Choose a range for Blood glucose").performScrollTo().performClick()
        compose.awaitText("Reference range · Blood glucose")
        personal = testDelivered("mmol/L", 3.9, 7.8, label = "Personal target")
        compose.onNodeWithText("Save").performClick()
        compose.awaitText("Above your range")
        val verdictRegion = compose.onNode(polite and hasAnyDescendant(hasText(CAPTURE_LABELS.getValue("high")))).fetchSemanticsNode().id
        assertEquals(offerRegion, verdictRegion)
        // The reference strip names the typed value, so it stays OUTSIDE the live region: typing
        // must not be announced keystroke by keystroke.
        compose.onAllNodes(polite and hasAnyDescendant(hasContentDescription("Reading: 9.5 mmol/L · Above your range", substring = true))).assertCountEquals(0)
    }

    // The blood-pressure line (ManualBpBandContext) keeps the same rule: the offer and the band's
    // verdict that replaces it are ONE polite live region, the same node across the save.
    @Test fun theBloodPressureVerdictAfterASavedRangeIsAnnouncedFromTheOffersLiveRegion() {
        val suggested = testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0)
        var personal: ResolvedRangeOut? = null
        policy(suggested) { personal }
        api.onMethod(rangesPath, "PUT",
            """{"id":"r1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","low":90,"high":120,"value2_low":60,"value2_high":80}""", 200)
        renderCreate("blood_pressure")
        compose.onNodeWithContentDescription("Systolic value").performScrollTo().performTextReplacement("150")
        compose.onNodeWithContentDescription("Diastolic value").performScrollTo().performTextReplacement("95")
        compose.awaitText(RangeCopy.NO_RANGE_YET)
        val polite = SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.LiveRegion,
            androidx.compose.ui.semantics.LiveRegionMode.Polite)
        val offerRegion = compose.onNode(polite and hasAnyDescendant(hasText(RangeCopy.NO_RANGE_YET))).fetchSemanticsNode().id
        compose.onNodeWithContentDescription("Choose a range for Blood pressure").performScrollTo().performClick()
        compose.awaitText("Reference range · Blood pressure")
        personal = testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0, label = "Personal target")
        compose.onNodeWithText("Save").performClick()
        compose.awaitText("Personal target · 90–120 / 60–80")
        val verdictRegion = compose.onNode(polite and hasAnyDescendant(hasText(CAPTURE_LABELS.getValue("high")))).fetchSemanticsNode().id
        assertEquals(offerRegion, verdictRegion)
        compose.onAllNodesWithText(RangeCopy.NO_RANGE_YET).assertCountEquals(0)
    }

    @Test fun bloodPressureOffersARangeForThePair() {
        policy(testDelivered("mmHg", 90.0, 120.0, 60.0, 80.0))
        renderCreate("blood_pressure")
        compose.onNodeWithContentDescription("Systolic value").performScrollTo().performTextReplacement("118")
        compose.onNodeWithContentDescription("Diastolic value").performScrollTo().performTextReplacement("76")
        compose.awaitText(RangeCopy.NO_RANGE_YET)
        compose.onAllNodesWithText(CAPTURE_UNAVAILABLE).assertCountEquals(0)
        compose.onNodeWithContentDescription("Choose a range for Blood pressure").performScrollTo().performClick()
        compose.awaitText("Reference range · Blood pressure")
        compose.onNodeWithText("Systolic low (mmHg)").assertTextContains("90")
        compose.onNodeWithText("Systolic high (mmHg)").assertTextContains("120")
        compose.onNodeWithText("Diastolic low (mmHg)").assertTextContains("60")
        compose.onNodeWithText("Diastolic high (mmHg)").assertTextContains("80")
    }

    @Test fun aPersonalBoundShowsTheVerdictAndNoOffer() {
        personalPolicy(); renderCreate("weight"); setValue("96")
        compose.awaitText("Above your range")
        compose.onAllNodesWithText(RangeCopy.NO_RANGE_YET).assertCountEquals(0)
        compose.onAllNodesWithContentDescription("Choose a range for Weight").assertCountEquals(0)
    }

    @Test fun aFailedPolicyNeverOffersARange() {
        api.on(summaryPath, "{}", statusCode = 503)
        renderCreate("weight"); setValue("96")
        compose.awaitText(CAPTURE_UNAVAILABLE)
        compose.onAllNodesWithText(RangeCopy.NO_RANGE_YET).assertCountEquals(0)
        compose.onAllNodesWithContentDescription("Choose a range for Weight").assertCountEquals(0)
        compose.onNodeWithText("Save reading").assertIsEnabled()
    }

    // The vault can answer a day's policy while DossierMD is unreachable, but a range write is not
    // queued offline: the line keeps "Target comparison unavailable" and never offers what it can't save.
    @Test fun anOfflinePolicyNeverOffersARange() {
        policy(suggested = null)
        OfflineState.markOffline(null)
        try {
            renderCreate("weight"); setValue("96")
            compose.waitUntilShowing(10_000) { summaryReads() > 0 }
            compose.awaitText(CAPTURE_UNAVAILABLE)
            compose.onAllNodesWithText(RangeCopy.NO_RANGE_YET).assertCountEquals(0)
            compose.onAllNodesWithContentDescription("Choose a range for Weight").assertCountEquals(0)
        } finally {
            OfflineState.markOnline()
        }
    }

    // One logged amount of a per-day total is never compared (`captureStatus`), so a
    // range chosen here could never change the line — a cumulative series is never offered one.
    @Test fun aCumulativeSeriesNeverOffersARange() {
        policy(suggested = null)
        renderCreate("steps")
        compose.onNodeWithContentDescription("Steps value").performScrollTo().performTextReplacement("6200")
        compose.awaitText(CAPTURE_UNAVAILABLE)
        compose.onAllNodesWithText(RangeCopy.NO_RANGE_YET).assertCountEquals(0)
        compose.onAllNodesWithContentDescription("Choose a range for Steps").assertCountEquals(0)
    }

    @Test fun activeCaloriesNeverOfferARange() {
        policy(suggested = null)
        renderCreate("active_calories")
        compose.onNodeWithContentDescription("Active calories value").performScrollTo().performTextReplacement("450")
        compose.awaitText(CAPTURE_UNAVAILABLE)
        compose.onAllNodesWithText(RangeCopy.NO_RANGE_YET).assertCountEquals(0)
        compose.onAllNodesWithContentDescription("Choose a range for Active calories").assertCountEquals(0)
    }

    // A summary that carries daily totals is a per-day series too, whatever the metric's name.
    @Test fun aSummaryWithDailyTotalsNeverOffersARange() {
        api.onMethodResponse(summaryPath, "GET") { request ->
            val url = request.requestUrl!!
            val summary = SeriesSummaryOut(
                metric_type = "weight", member_id = url.queryParameter("member_id"), unit = summaryUnitFor("weight", null),
                window_start = url.queryParameter("start"), window_end_exclusive = url.queryParameter("end"),
                tz = url.queryParameter("tz") ?: "UTC", complete = true, policy_version = 1, canonical_version = 1,
                daily_totals = DailyTotalsSummaryOut(days_logged = 1, total = 96.0, mean = 96.0, min = 96.0, max = 96.0, first = 96.0, last = 96.0),
            )
            okhttp3.mockwebserver.MockResponse().setResponseCode(200)
                .setHeader("Content-Type", "application/json").setBody(gson.toJson(listOf(summary)))
        }
        renderCreate("weight"); setValue("96")
        compose.awaitText(CAPTURE_UNAVAILABLE)
        compose.onAllNodesWithText(RangeCopy.NO_RANGE_YET).assertCountEquals(0)
        compose.onAllNodesWithContentDescription("Choose a range for Weight").assertCountEquals(0)
    }

    // Editing a saved reading, and the compact capture rows (voice and document review), keep today's line.
    @Test fun editingAndReviewRowsKeepTodaysLine() {
        policy(suggested = null)
        val repo = api.repository()
        val reading = canonicalReadingFixture(MeasurementOut("w-1", "mem-1", "weight", "kg", capturedAt, 96.0))
        compose.renderScreen { EditMeasurementPage(repo, FAMILY_ID, reading, memberName = "Maya Wilson", onDone = {}) }
        compose.awaitText(CAPTURE_UNAVAILABLE)
        compose.onAllNodesWithText(RangeCopy.NO_RANGE_YET).assertCountEquals(0)
        compose.onAllNodesWithContentDescription("Choose a range for Weight").assertCountEquals(0)
    }

    @Test fun aCaptureRowWithoutAnOfferKeepsTodaysLine() {
        policy(suggested = null)
        val repo = api.repository()
        compose.renderScreen {
            CaptureRangeContext(repo, FAMILY_ID, CaptureDraft("mem-1", "weight", null, "kg", capturedAt, 96.0, null))
        }
        compose.awaitText(CAPTURE_UNAVAILABLE)
        compose.onAllNodesWithText(RangeCopy.NO_RANGE_YET).assertCountEquals(0)
        // A review row has no offer to replace, so it stays out of the live region (no chatter while
        // a list of rows loads its policies).
        compose.onAllNodes(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.LiveRegion))
            .assertCountEquals(0)
    }

    @Test fun comparisonIsInclusiveAndNeverFallsBackToADefault() {
        val ready = { range: ResolvedRangeOut, draft: CaptureDraft ->
            val w = accountDayWindow(draft.measuredAt, java.time.ZoneOffset.UTC)!!
            SummaryState.Ready(SeriesSummaryOut(metric_type = draft.metric, member_id = draft.memberId, unit = range.unit,
                window_start = w.start, window_end_exclusive = w.end, tz = "UTC", complete = true,
                policy_version = 1, canonical_version = 1, resolved_range = range))
        }
        val states = RangeStatesOut(low = "available", high = "available", target = "absent", value2_low = "absent", value2_high = "absent")
        val personal = ResolvedRangeOut(low = 60.0, high = 80.0, unit = "kg", label = "Personal target", states = states)
        fun weight(v: Double) = CaptureDraft("mem-1", "weight", null, "kg", "2026-09-08T12:00:00Z", v, null)
        assertEquals(CaptureComparison("normal", "Personal target 60–80 kg"), captureComparison(weight(60.0), ready(personal, weight(60.0))))
        assertEquals("normal", captureComparison(weight(80.0), ready(personal, weight(80.0))).status)
        assertEquals("low", captureComparison(weight(59.9), ready(personal, weight(59.9))).status)
        assertEquals("high", captureComparison(weight(80.1), ready(personal, weight(80.1))).status)
        assertEquals(CaptureComparison(null, null), captureComparison(weight(96.0), SummaryState.Unavailable()))
        assertEquals(mapOf("high" to "Above your range", "low" to "Below your range", "normal" to "Within your range"), CAPTURE_LABELS)
        assertEquals("Target comparison unavailable", CAPTURE_UNAVAILABLE)
    }
}
