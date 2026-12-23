package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import okhttp3.mockwebserver.MockResponse
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Keep-open single readings and the day sheet through the REAL route-hosted editor,
 *  the real repository and recorded HTTP — bodies and Idempotency-Keys, never callback counts. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementBackEntryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"
    private var done = 0
    private var posted = 0

    @Before fun setup() {
        api = FakeApi(); ActivePerson.memberId = "mem-1"; PendingAdd.target = null
        val member = MemberDto("mem-1", "Maya Wilson", is_self = true, user_id = "user-1")
        api.on("$base/members", gson.toJson(listOf(member)))
        api.on("$base/members/mem-1", gson.toJson(member))
        api.on("$base/measurements", "[]"); api.on("$base/metric-ranges", "[]"); api.on("$base/usage", "{}")
        posted = 0
        api.onMethodResponse("$base/measurements", "POST") { _ ->
            posted++
            MockResponse().setResponseCode(201).setBody("""{"id":"saved-$posted","idempotent_replay":false,"member_id":"mem-1","metric_type":"weight","value":1,"measured_at":"2026-10-16T08:00:00Z"}""")
        }
    }
    @After fun stop() { PendingAdd.target = null; api.stop(); ActivePerson.memberId = null }

    private val scrollParent = hasAnyAncestor(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsActions.ScrollBy))
    /** Clicks a control, scrolling only when it sits in scrolling content (footers are pinned). */
    private fun tap(text: String) {
        val matcher = hasText(text, substring = false) and hasClickAction()
        compose.waitUntil(10_000) { compose.onAllNodes(matcher).fetchSemanticsNodes().isNotEmpty() }
        val scrolled = compose.onAllNodes(matcher and scrollParent)
        if (scrolled.fetchSemanticsNodes().isNotEmpty()) scrolled.onFirst().performScrollTo().performClick()
        else compose.onAllNodes(matcher).onFirst().performClick()
    }
    private fun SemanticsNodeInteraction.scrollIfNeeded(): SemanticsNodeInteraction =
        try { performScrollTo() } catch (_: AssertionError) { this }
    private fun editable(description: String) = compose.onNodeWithContentDescription(description)
        .fetchSemanticsNode().config.getOrElseNullable(androidx.compose.ui.semantics.SemanticsProperties.EditableText) { null }?.text.orEmpty()
    private fun posts() = api.requestBodies.filter { it.first == "POST" && it.second == "$base/measurements" }
    private fun keys() = api.requestIdempotencyKeys.filter { it.first == "$base/measurements" }.map { it.second }

    private fun render(mode: MeasurementEntryMode = MeasurementEntryMode.SINGLE, unit: String? = null, metric: String = "weight") {
        done = 0
        val repo = api.repository()
        compose.renderScreen {
            PersonReadingScreen(repo, testSession(), "mem-1", { done++ }, initialMetric = metric,
                initialCapturedAt = java.time.Instant.parse("2026-10-16T08:00:00Z"), initialMode = mode, initialUnit = unit)
        }
    }
    private fun awaitNode(matcher: SemanticsMatcher) =
        compose.waitUntil(20_000) { compose.onAllNodes(matcher).fetchSemanticsNodes().isNotEmpty() }

    @Test fun keepOpenRetainsTheSeriesClearsTheValueAndUsesANewKey() {
        render()
        awaitNode(hasContentDescription("Weight value"))
        compose.onNodeWithContentDescription("Weight value").scrollIfNeeded().performTextInput("72.5")
        tap("Save & add another")
        compose.awaitText(READING_SAVED_NEXT)
        Assert.assertEquals("an acknowledged keep-open save never closes the route", 0, done)
        Assert.assertEquals(1, posts().size)
        Assert.assertEquals("", editable("Weight value"))
        compose.onNodeWithContentDescription("Weight value").assertIsFocused()
        val firstKey = keys().single()
        val first = gson.fromJson(posts().single().third, MeasurementCreate::class.java)
        Assert.assertEquals("mem-1", first.member_id); Assert.assertEquals("weight", first.metric_type)
        compose.onNodeWithContentDescription("Weight value").performTextInput("72.6")
        tap("Save & add another")
        compose.waitUntil(5_000) { posts().size == 2 }
        Assert.assertNotEquals(firstKey, keys().last())
        val second = gson.fromJson(posts().last().third, MeasurementCreate::class.java)
        // One minute after the first reading's own instant, never Save-time now.
        Assert.assertEquals(java.time.Instant.parse(first.measured_at).plusSeconds(60), java.time.Instant.parse(second.measured_at))
        // The next reading starts only once the second is acknowledged (the field unlocks, blank).
        compose.waitUntil(5_000) { compose.onAllNodes(hasContentDescription("Weight value") and isEnabled()).fetchSemanticsNodes().isNotEmpty() && editable("Weight value") == "" }
        compose.onNodeWithContentDescription("Weight value").performTextInput("72.7")
        tap("Save reading")
        compose.waitUntil(5_000) { done == 1 }
        Assert.assertEquals(3, keys().toSet().size)
    }

    @Test fun tenKeptOpenReadingsAreTenDistinctCreatesForThePerson() {
        render()
        awaitNode(hasContentDescription("Weight value"))
        repeat(10) { i ->
            compose.onNodeWithContentDescription("Weight value").scrollIfNeeded().performTextInput("7${i}.5")
            tap("Save & add another")
            compose.waitUntil(5_000) { posts().size == i + 1 }
            // The next reading starts only once this one is acknowledged (the field unlocks, blank).
            compose.waitUntil(5_000) { compose.onAllNodes(hasContentDescription("Weight value") and isEnabled()).fetchSemanticsNodes().isNotEmpty() && editable("Weight value") == "" }
        }
        Assert.assertEquals(10, keys().toSet().size)
        Assert.assertTrue(posts().all { gson.fromJson(it.third, MeasurementCreate::class.java).member_id == "mem-1" })
        Assert.assertEquals(0, done)
    }

    @Test fun chartUnitWinsOverTheRememberedUnit() {
        rememberUnit(androidx.test.core.app.ApplicationProvider.getApplicationContext(), "weight", "kg")
        render(unit = "lb")
        awaitNode(hasContentDescription("Weight value"))
        compose.onNodeWithContentDescription("Weight value").scrollIfNeeded().performTextInput("160")
        tap("Save reading")
        compose.waitUntil(5_000) { posts().size == 1 }
        val body = gson.fromJson(posts().single().third, MeasurementCreate::class.java)
        Assert.assertEquals("lb", body.unit); Assert.assertEquals(160.0, body.value, 0.0)
    }

    /** Fills Reading [index] (1-based): the time through its real picker (09:00 default + OK). */
    private fun fillRow(index: Int, value: String, label: String = "Heart rate") {
        compose.onAllNodesWithContentDescription("Time picker")[index - 1].scrollIfNeeded().performClick()
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.onAllNodes(hasSetTextAction() and hasText(label, substring = false))[index - 1].scrollIfNeeded().performTextInput(value)
    }
    private fun renderDay() {
        done = 0
        val repo = api.repository()
        compose.renderScreen {
            PersonReadingScreen(repo, testSession(), "mem-1", { done++ }, initialMetric = "heart_rate",
                initialCapturedAt = java.time.Instant.parse("2026-10-16T12:00:00Z"), initialMode = MeasurementEntryMode.DAY)
        }
        compose.awaitText("Save readings")
    }

    @Test fun daySheetPreflightsEveryRowBeforeTheFirstSend() {
        renderDay()
        fillRow(1, "70")
        tap("Add row")
        tap("Save readings")
        compose.awaitText("Enter a time for this reading.")
        Assert.assertEquals("nothing is sent while any row is invalid", 0, posts().size)
        // Two equal readings are two logical creates under two keys.
        fillRow(2, "70")
        tap("Save readings")
        compose.waitUntil(5_000) { posts().size == 2 }
        Assert.assertEquals(posts()[0].third, posts()[1].third)
        Assert.assertEquals(2, keys().toSet().size)
        compose.awaitText(measurementDaySummary(2, 2, 0))
        Assert.assertEquals("a row's acknowledgement never closes the route", 0, done)
        tap("Done")
        compose.waitUntil(5_000) { done == 1 }
    }

    @Test fun daySheetStopsAtALostReplyAndRetryResendsOnlyThatRowsBytesAndKey() {
        api.onMethodResponse("$base/measurements", "POST") { _ ->
            posted++
            // A gateway's 504 after the server committed: the outcome is unknown, never a refusal.
            if (posted == 2) MockResponse().setResponseCode(504)
            else MockResponse().setResponseCode(201).setBody("""{"id":"saved-$posted","idempotent_replay":${posted == 3}}""")
        }
        renderDay()
        repeat(2) { tap("Add row") }
        listOf("70", "71", "72").forEachIndexed { i, v -> fillRow(i + 1, v) }
        tap("Save readings")
        // The summary already says one saved while the second row is on its way; the Retry button says it was lost.
        compose.awaitText(measurementDaySummary(3, 1, 0))
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Retry", substring = false).fetchSemanticsNodes().isNotEmpty() }
        Assert.assertEquals("the cursor stops at the unresolved row", 2, posts().size)
        tap("Retry")
        compose.awaitText(measurementDaySummary(3, 3, 0))
        Assert.assertEquals(4, posts().size)
        Assert.assertEquals(posts()[1].third, posts()[2].third)
        Assert.assertEquals(keys()[1], keys()[2])
        Assert.assertEquals(3, keys().toSet().size)
        Assert.assertEquals(listOf(70.0, 71.0, 71.0, 72.0), posts().map { gson.fromJson(it.third, MeasurementCreate::class.java).value })
        Assert.assertEquals(0, done)
    }

    /** A row whose key is spent (DossierMD's own JSON 409) waits for history review;
     *  the cursor passes it and finishes the rest. TWIN: web/iOS day sheets. */
    @Test fun daySheetPassesARowThatNeedsReviewAndFinishesTheOthers() {
        api.onMethodResponse("$base/measurements", "POST") { _ ->
            posted++
            if (posted == 2) MockResponse().setResponseCode(409).setHeader("Content-Type", "application/json").setBody("""{"detail":"conflict"}""")
            else MockResponse().setResponseCode(201).setBody("""{"id":"saved-$posted","idempotent_replay":false}""")
        }
        renderDay()
        repeat(2) { tap("Add row") }
        listOf("70", "71", "72").forEachIndexed { i, v -> fillRow(i + 1, v) }
        tap("Save readings")
        compose.awaitText(measurementDaySummary(3, 2, 0, 1))
        Assert.assertEquals(3, posts().size)
        Assert.assertEquals(72.0, gson.fromJson(posts().last().third, MeasurementCreate::class.java).value, 0.0)
        Assert.assertTrue(compose.onAllNodesWithText("Retry the remaining", substring = true).fetchSemanticsNodes().isEmpty())
    }
}
