package com.dossiermd.ui

import androidx.activity.OnBackPressedDispatcher
import androidx.activity.compose.LocalOnBackPressedDispatcherOwner
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PopulatedConditionRoutesTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var back: OnBackPressedDispatcher
    private val currentSession = androidx.compose.runtime.mutableStateOf(testSession())
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"
    private val member = """{"id":"mem-1","display_name":"Robert Ellison","is_self":true}"""
    private val document = """{"id":"hub-doc","member_id":"mem-1","filename":"Respiratory review.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"clinical","document_date":"2026-09-01","size_bytes":4096,"linked_record_ids":["asthma"],"tags":[],"exclude_from_processing":false}"""
    @Before fun setup() {
        currentSession.value = testSession()
        ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null
        val records = listOf(RecordOut("asthma", "mem-1", "condition", title = "Persistent asthma", occurred_on = "2020-01-01"),
            RecordOut("pressure", "mem-1", "condition", title = "Hypertension", occurred_on = "2022-03-01"))
        val medication = SupplementOut("inhaler", "mem-1", kind = "medication", name = "Prescribed inhaler", dose = 1.0, dose_unit = "puff", frequency = "as_needed")
        val episode = EpisodeOut("attack", "mem-1", "2026-09-01T08:30:00Z", ended_at = "2026-09-01T09:00:00Z", kind = "asthma_attack", severity = 4)
        val assessment = AssessmentOut("score", "mem-1", "mrc", "2026-09-01", 1, 5, "Breathless when hurrying", answers = mapOf("grade" to 1), created_at = "2026-09-01T10:00:00Z")
        api = FakeApi().on("$base/members", "[$member]").on("$base/members/mem-1", member)
            .on("$base/records", gson.toJson(records)).on("$base/usage", "{}")
            .on("$base/notifications", "[]").on("$base/events", "[]")
            .on("$base/measurements", "[]").on("$base/supplements", gson.toJson(listOf(medication)))
            .on("$base/supplement-intakes", "[]").on("$base/episodes", gson.toJson(listOf(episode)))
            .on("$base/assessments", gson.toJson(listOf(assessment)))
            .on("$base/questionnaire-catalog", """{"questionnaires":[],"crisis_resources":{"country":null,"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Use local emergency services."}}""")
            .on("$base/documents", "[$document]").on("$base/documents/hub-doc", document)
            .on("$base/lab-panels", "[]").on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
        val window = ResolvedWindow("2026-08-01T00:00:00Z", "2026-09-28T23:59:59.999999Z", "90d")
        val medicationTile = HubTile("meds", "medications")
        val asthmaHub = HubOut("asthma-hub", "mem-1", record_id = "asthma", title = "Persistent asthma", version = 1,
            default_window = HubWindow(preset = "90d"), tiles = listOf(medicationTile,
                HubTile("episodes", "episodes", kinds = listOf("asthma_attack")),
                HubTile("assessment", "assessment", questionnaire_key = "mrc"), HubTile("documents", "documents")), inherited_private = false)
        val pressureHub = HubOut("pressure-hub", "mem-1", record_id = "pressure", title = "Hypertension", version = 1,
            default_window = HubWindow(preset = "90d"), tiles = listOf(medicationTile, HubTile("labs", "lab_trend", analyte = "ldl_cholesterol")), inherited_private = false)
        api.on("$base/members/mem-1/hubs", gson.toJson(listOf(
            HubSummaryOut(asthmaHub.id, "mem-1", record_id = "asthma", title = asthmaHub.title, tile_count = 4, inherited_private = false),
            HubSummaryOut(pressureHub.id, "mem-1", record_id = "pressure", title = pressureHub.title, tile_count = 2, inherited_private = false))))
            .on("$base/hubs/asthma-hub", gson.toJson(asthmaHub))
            .on("$base/hubs/pressure-hub", gson.toJson(pressureHub))
            .on("$base/members/mem-1/hub-data", gson.toJson(HubDataOut(window, "UTC", "2026-09-28T12:00:00Z",
                asthmaHub.tiles.map { TileResult(it.id, it.kind, "client", window = window) } +
                    TileResult("labs", "lab_trend", "ok", window = window, series = SeriesData()))))
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null }
    private fun openHub(title: String, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = scale) {
            back = LocalOnBackPressedDispatcherOwner.current!!.onBackPressedDispatcher
            MainShell(vm, AuthState.LoggedIn(currentSession.value), foregroundServices = false, initialDestination = "hubs")
        }
        compose.awaitText(title)
        compose.onNodeWithText(title, substring = false).performClick()
        compose.awaitText("Open medications")
        compose.awaitText("Prescribed inhaler")
        compose.onNodeWithContentDescription("Back").assertIsDisplayed()
        // The shell makes a condition hub a standalone
        // screen: `showShellNavigation` hides the whole bottom bar here (its own Back affordance
        // above replaces it), so no "More" tab node exists to select.
        compose.onNode((hasText("More") or hasContentDescription("More")) and isSelectable()).assertDoesNotExist()
    }
    private fun returnToHub(readyText: String = "Open medications") {
        compose.runOnIdle { back.onBackPressed() }
        // Child feeds reload independently when the NavHost restores this screen.
        // The medications link exists before the episode/document responses arrive.
        compose.awaitText(readyText)
    }
    private fun assertNoWrites() {
        // The frozen hub-data POST is a resolver read; every other mutation remains forbidden.
        val writes = api.requests.filter { !it.startsWith("GET ") && it != "POST $base/members/mem-1/hub-data" }
        Assert.assertTrue("Unexpected writes: ${writes.joinToString()}", writes.isEmpty())
    }
    @Test fun asthmaHubAllDrillDownsUseItsMemberAndReturnWithoutWrites() {
        openHub("Persistent asthma")
        compose.awaitText("Respiratory review.pdf")
        compose.awaitText("MRC — 1/5")
        // Episodes load independently from documents, medications and assessments.
        // Wait for its real row/link before capturing the settled section order.
        compose.awaitText("Asthma attack")
        compose.awaitText("All episodes")
        compose.capture("actual-shell-condition-asthma")
        compose.onNodeWithText("Open medications").performScrollTo().performClick()
        compose.awaitText("Doses today")
        compose.awaitText("Prescribed inhaler")
        returnToHub("All episodes")
        compose.onNodeWithText("All episodes").performScrollTo().performClick()
        compose.awaitText("Episodes")
        returnToHub("MRC — 1/5")
        compose.onNodeWithText("Open assessments").performScrollTo().performClick()
        compose.awaitText("Assessments")
        returnToHub("Respiratory review.pdf")
        compose.onNodeWithText("Respiratory review.pdf").performScrollTo().performClick()
        compose.awaitText("Load PDF preview")
        compose.onNodeWithText("Respiratory review", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Respiratory review.pdf", substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Open medications")
        listOf("supplements", "episodes", "assessments").forEach { endpoint ->
            Assert.assertTrue(api.requestUrls.any { it.contains("/$endpoint?") && it.contains("member_id=mem-1") })
        }
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Condition hubs")
        assertNoWrites()
    }
    @Test fun enlargedDarkHubKeepsBackAndEveryDrillDownReachable() {
        openHub("Persistent asthma", ThemeMode.DARK, 2f)
        compose.awaitText("Respiratory review.pdf")
        compose.awaitText("MRC — 1/5")
        // Episodes load independently from documents, medications and assessments.
        // Wait for its real row/link before capturing the settled section order.
        compose.awaitText("Asthma attack")
        compose.awaitText("All episodes")
        compose.capture("actual-shell-condition-asthma-large-dark")
        listOf("Open medications", "All episodes", "Open assessments", "Respiratory review.pdf").forEach { label ->
            compose.onNodeWithText(label).performScrollTo().assertIsDisplayed()
        }
        compose.capture("actual-shell-condition-asthma-links-large-dark")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Condition hubs")
        assertNoWrites()
    }
    @Test fun bloodPressureHubLabDrillDownIsScopedAndBackReturnsToHub() {
        openHub("Hypertension")
        compose.awaitText("Open lab results")
        compose.capture("actual-shell-condition-blood-pressure")
        val scopedLabReadsBefore = api.requestUrls.count { it.contains("/lab-panels?") && it.contains("member_id=mem-1") }
        compose.onNodeWithText("Open lab results").performScrollTo().performClick()
        compose.awaitText("Lab results")
        // The hub renders the resolver's lab series; opening the feed issues its own scoped read.
        compose.waitUntil(20_000) { api.requestUrls.count { it.contains("/lab-panels?") && it.contains("member_id=mem-1") } > scopedLabReadsBefore }
        returnToHub()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Condition hubs")
        assertNoWrites()
    }
    @Test fun changingAccountClearsConditionAndLoadedChildPanelsBeforeNewRead() {
        openHub("Persistent asthma")
        compose.awaitText("MRC — 1/5")
        api.on("$base/hubs/asthma-hub", "{}", statusCode = 404, bodyDelayMs = 1200)
        compose.runOnIdle { currentSession.value = currentSession.value.copy(me = currentSession.value.me.copy(id = "other-synthetic-account")) }
        compose.onNodeWithText("MRC — 1/5").assertDoesNotExist()
        compose.onNodeWithText("Prescribed inhaler").assertDoesNotExist()
        compose.awaitText("This hub no longer exists.")
        compose.onNodeWithText("Respiratory review.pdf").assertDoesNotExist()
        assertNoWrites()
    }

    @Test fun recordBeyondDefaultCapIsResolvedOnlyAfterEveryPageSucceeds() {
        val filler = (0 until 2000).map { RecordOut("filler-$it", "mem-1", "note", title = "Synthetic historical note $it") }
        // Each page starts on the last row of the one before.
        for (offset in 0..1497 step 499) {
            api.onQuery("$base/records", mapOf("limit" to "500", "offset" to "$offset"), gson.toJson(filler.subList(offset, offset + 500)))
        }
        val lastQuery = mapOf("limit" to "500", "offset" to "1996")
        // An invalid final-page shape must not turn a partial traversal into not-found.
        api.onQuery("$base/records", lastQuery, "{}")
        val vm = testViewModel(api.repository())
        compose.renderScreen { MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false, initialDestination = "condition/asthma") }
        compose.awaitText("Couldn't load this hub")
        compose.onNodeWithText("That record wasn't found.").assertDoesNotExist()
        val target = RecordOut("asthma", "mem-1", "condition", title = "Persistent asthma")
        api.onQuery("$base/records", lastQuery, gson.toJson(filler.drop(1996) + target))
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("Prescribed inhaler")
        // The header bar repeats the title once the page has scrolled.
        compose.onAllNodesWithText("Persistent asthma").onFirst().assertExists()
        Assert.assertTrue(api.requestUrls.any { it.contains("offset=1996") })
        assertNoWrites()
    }

}
