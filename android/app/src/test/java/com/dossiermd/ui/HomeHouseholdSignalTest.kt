package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.theme.ThemeMode
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HomeHouseholdSignalTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val members = """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]"""
    private val fixedToday = LocalDate.of(2026, 9, 9)
    // Just after the fixture's newest reading (2026-09-03), so an urgent reading is still fresh.
    private val nowMs = { java.time.Instant.parse("2026-09-04T00:00:00Z").toEpochMilli() }
    private fun readings(member: String, sys: Int, dia: Int = if (sys >= 140) 90 else 75) = (1..3).joinToString(",", "[", "]") {
        """{"id":"$member-$it","member_id":"$member","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-0${it}T08:00:00Z","value":$sys,"value2":$dia,"canonical_value":$sys,"canonical_value2":$dia,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1}"""
    }
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null
        api = FakeApi().on("$base/members", members)
            .on("$base/measurements", "[]")
            .onQuery("$base/measurements", mapOf("member_id" to "mem-1", "metric_type" to "blood_pressure"), readings("mem-1", 115))
            .onQuery("$base/measurements", mapOf("member_id" to "mem-2", "metric_type" to "blood_pressure"), readings("mem-2", 145))
            .on("$base/metric-ranges", "[]")
            // Robert's complete personal pair (systolic and diastolic), delivered by the server's summary policy.
            .onSummaryPolicies(FAMILY_ID) { m, metric ->
                if (m == "mem-2" && metric == "blood_pressure") testDelivered("mmHg", 110.0, 135.0, 60.0, 85.0, label = "Personal target") else null
            }
            .on("$base/lab-panels", "[]")
            .on("$base/events", "[]").on("$base/supplements", "[]")
            .on("$base/sleep-entries", "[]").on("$base/notifications", "[]")
            .on("$base/records", "[]").on("$base/documents", "[]").on("$base/usage", "{}")
            .on("$base/measurements/daily", """{"coverage":{"version":2,"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
    }
    @After fun close() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null }
    private fun render(large: Boolean = false) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if(large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if(large) 2f else 1f) {
            MainShell(
                vm,
                AuthState.LoggedIn(testSession()),
                foregroundServices = false,
                initialDestination = "home",
                homeToday = { fixedToday },
            )
        }
    }
    // Fixture responses are immediate; fail missing readiness promptly instead of spending the
    // shared harness's20s network budget on each broken capture. Production deadlines are unchanged.
    private fun awaitReady(text: String) {
        compose.waitUntil(timeoutMillis = 5_000) {
            compose.onAllNodesWithText(text, substring = true).fetchSemanticsNodes().isNotEmpty()
        }
    }
    @Test fun rosterKeyIgnoresGsonDefaultBypassButTracksEligibilityAndAttribution() {
        val member = com.google.gson.Gson().fromJson("""{"id":"mem-1","display_name":"Maya"}""", MemberDto::class.java)
        val key = homeSignalRosterKey(listOf(member))!!
        // This fixture deliberately omits journal_visibility: hashing MemberDto itself crashes.
        Assert.assertEquals(key.hashCode(), homeSignalRosterKey(listOf(member))!!.hashCode())
        Assert.assertNotEquals(key, homeSignalRosterKey(listOf(MemberDto(id = "mem-1", display_name = "Maya renamed"))))
        Assert.assertNotEquals(key, homeSignalRosterKey(listOf(MemberDto(id = "mem-1", display_name = "Maya", is_deceased = true))))
        Assert.assertNotEquals(key, homeSignalRosterKey(listOf(MemberDto(id = "mem-1", display_name = "Maya", linked_unit_name = "Other unit"))))
    }
    @Test fun anotherHouseholdMemberOwnsFeaturedAlertAndChartTarget() {
        render()
        awaitReady("Robert · 3 of 3 outside your range")
        // Today's last line: its cards have all drawn (Home waited on its calendar card here).
        awaitReady("Edit Today")
        compose.onNodeWithText("145/90").assertExists()
        compose.onNodeWithText("mmHg · target 110–135").assertIsDisplayed()
        Assert.assertEquals("mem-1", ActivePerson.memberId)
        compose.capture("home-household-alert-light")
        compose.onNodeWithText("Robert · 3 of 3 outside your range").performClick()
        awaitReady("Measurements")
        // Measurements fetches its multi-metric picker with max_points, then the selected
        // metric's recent full-resolution rows separately. Require that exact selected query.
        compose.waitUntil(timeoutMillis = 5_000) { api.requestUrls.any {
            it.contains("member_id=mem-2") && it.contains("metric_type=blood_pressure") && it.contains("limit=50")
        } }
    }
    @Test fun partialFailureRetainsAvailableAlertAndRetryAtDoubleText() {
        api.onQuery("$base/measurements", mapOf("member_id" to "mem-1", "metric_type" to "blood_pressure"), "{}")
        render(large = true)
        awaitReady("Robert · 3 of 3 outside your range")
        awaitReady("Blood pressure checks unavailable for 1 household member")
        compose.onNodeWithText(fmtDayHeading(fixedToday.toString())).assertExists()
        val alert = compose.onNodeWithText("WORTH A LOOK", useUnmergedTree = true).getUnclippedBoundsInRoot()
        val attribution = compose.onNodeWithText("Robert · 3 of 3 outside your range", useUnmergedTree = true).getUnclippedBoundsInRoot()
        Assert.assertTrue("The enlarged alert label must not overlap its attribution", alert.bottom <= attribution.top)
        compose.capture("home-household-alert-partial-dark-large")
        api.onQuery("$base/measurements", mapOf("member_id" to "mem-1", "metric_type" to "blood_pressure"), readings("mem-1", 115))
        compose.onNodeWithText("Retry household checks").performScrollTo().performClick()
        compose.waitUntil { compose.onAllNodesWithText("Retry household checks").fetchSemanticsNodes().isEmpty() }
        awaitReady("Robert · 3 of 3 outside your range")
        compose.onNodeWithText("Blood pressure checks unavailable", substring = true).assertDoesNotExist()
    }
    @Test fun allFailedDoesNotClaimNoElevatedSignals() {
        api.on("$base/measurements", "{}", 503)
        render()
        awaitReady("Blood pressure checks unavailable for 2 household members")
        compose.onNodeWithText("within the saved range", substring = true).assertDoesNotExist()
        compose.capture("home-household-alert-unavailable")
    }
    // The card's closing sentence, pinned directly: a negative claim about the household may
    // only be rendered when every person's read actually resolved.
    private fun person(signal: HomeBloodPressureSignal?, elevatedCount: Int, id: String = "mem-1") =
        HomePersonSignal(id, "Maya Ellison", signal, 0L, 0, null, elevatedCount)
    private fun normalSignal() = HomeBloodPressureSignal(
        "Latest blood pressure reading is within your range", "3 readings · latest 115/75", "115/75",
        listOf(115.0, 118.0, 115.0), false,
    )
    private fun household(vararg people: HomePersonSignal) =
        HomeHouseholdSignals(people.toList(), emptySet())

    @Test fun aPersonWithNoSignalNeverReadsAsAnAllClearNorAsAnElevationItCannotSummarise() {
        // Readings but no complete range (or fewer than three): the card says nothing about them.
        Assert.assertNull(householdSignalNote(household(person(signal = null, elevatedCount = 0))))
        // Even a stray count cannot produce the old "aren't enough yet to summarise" claim.
        Assert.assertNull(householdSignalNote(household(person(signal = null, elevatedCount = 1))))
    }
    @Test fun aGenuineAllClearStillFiresWhenEveryPersonResolved() {
        Assert.assertTrue(
            householdSignalNote(household(person(signal = normalSignal(), elevatedCount = 0)))!!
                .startsWith("Blood pressure is within the saved range for everyone"),
        )
    }
    @Test fun anUnresolvedPersonWithNothingElevatedSaysNothingAtAll() {
        // Neither an alarm nor an all-clear: one person's readings were too thin to summarise,
        // so the household has nothing it may honestly state.
        Assert.assertNull(householdSignalNote(household(
            person(signal = normalSignal(), elevatedCount = 0, id = "mem-1"),
            person(signal = null, elevatedCount = 0, id = "mem-2"),
        )))
        Assert.assertNull(householdSignalNote(null))
        // `all {}` is vacuously true on an empty list: a household with no eligible people must
        // not read as an all-clear about nobody.
        Assert.assertNull(householdSignalNote(household()))
    }
    /**
     * One elevated reading is too thin to summarise, so nobody is flagged — and Today's household
     * check is its FLAGGED form only: it says nothing at all rather than an all-clear it
     * has evidence against. Home's own blood-pressure card, which showed the lone reading on a
     * neutral tile, went with Home's dashboard; the reading is on the person's Trends row.
     */
    @Test fun oneElevatedReadingIsNeverCalledAnAllClear() {
        fun single(member: String, sys: Int, dia: Int) =
            """[{"id":"$member-1","member_id":"$member","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-07T08:00:00Z","value":$sys,"value2":$dia,"canonical_value":$sys,"canonical_value2":$dia,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1}]"""
        api.onQuery("$base/measurements", mapOf("member_id" to "mem-1", "metric_type" to "blood_pressure"),
            single("mem-1", 142, 88))
        api.onQuery("$base/measurements", mapOf("member_id" to "mem-2", "metric_type" to "blood_pressure"), "[]")
        render()
        awaitReady("Edit Today")
        // The household read has resolved: its "still checking" line is gone.
        compose.waitUntil(timeoutMillis = 5_000) {
            compose.onAllNodesWithText("Checking household blood pressure", substring = true).fetchSemanticsNodes().isEmpty()
        }
        compose.onNodeWithText("WORTH A LOOK").assertDoesNotExist()
        compose.onNodeWithText("Worth a look", substring = false).assertDoesNotExist()
        compose.onNodeWithText("within the saved range", substring = true).assertDoesNotExist()
    }
    @Test fun accountChangeClearsPreviousHouseholdSignalWhenRosterFails() {
        val session = androidx.compose.runtime.mutableStateOf(testSession())
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MainShell(
                vm,
                AuthState.LoggedIn(session.value),
                foregroundServices = false,
                initialDestination = "home",
                homeToday = { fixedToday },
            )
        }
        awaitReady("Robert · 3 of 3 outside your range")
        api.on("$base/members", "{}", 403)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "different-account")) }
        awaitReady("Household blood pressure checks unavailable.")
        compose.onNodeWithText("Robert · 3 of 3 outside your range").assertDoesNotExist()
        compose.onNodeWithText("145/90").assertDoesNotExist()
    }
    @Test fun rawReaderExcludesLinkedDeceasedAndForeignRows() = runBlocking {
        val repo = api.repository()
        val roster = listOf(MemberDto(id="mem-1", display_name="Maya"), MemberDto(id="mem-2", display_name="Robert"),
            MemberDto(id="linked", display_name="Linked", linked_unit_name="Other"), MemberDto(id="deceased", display_name="Deceased", is_deceased=true))
        val result = loadHomeHouseholdSignals(repo, FAMILY_ID, roster, LocalDate.of(2026,9,9), nowMs)
        Assert.assertEquals("mem-2", result.featured?.memberId)
        Assert.assertEquals(110.0 to 135.0, result.featured?.band)
        Assert.assertEquals(3, result.featured?.elevatedCount)
        Assert.assertEquals(2, result.people.size)
        Assert.assertTrue(result.unavailable.isEmpty())
        Assert.assertTrue(api.requestUrls.any { it.contains("measurements/summary") && it.contains("member_id=mem-2") })
        Assert.assertTrue(api.requestUrls.none { it.contains("max_points") || it.contains("member_id=linked") || it.contains("member_id=deceased") })
    }
    @Test fun theCountUsesTheInclusiveEdgesOfThePersonalRangeAndOnlyThat() = runBlocking {
        val roster = listOf(MemberDto(id="mem-1", display_name="Maya"), MemberDto(id="mem-2", display_name="Robert"))
        suspend fun load() = loadHomeHouseholdSignals(api.repository(), FAMILY_ID, roster, LocalDate.of(2026,9,9), nowMs)
        // Inside the saved range (120/75, and exactly on its edges 135/85): within, nobody is flagged -
        // the old fixed 120/80 cutoff no longer flags anything.
        for ((sys, dia) in listOf(120 to 75, 135 to 85, 110 to 60)) {
            api.onQuery("$base/measurements", mapOf("member_id" to "mem-2", "metric_type" to "blood_pressure"), readings("mem-2", sys, dia))
            val result = load()
            Assert.assertNull("$sys/$dia", result.featured)
            Assert.assertEquals("Latest blood pressure reading is within your range", result.people.single { it.memberId == "mem-2" }.signal?.headline)
            Assert.assertEquals(0, result.people.single { it.memberId == "mem-2" }.elevatedCount)
        }
        // Just past an edge, either side: flagged, and every reading counts.
        for ((sys, dia, word) in listOf(Triple(136, 75, "above"), Triple(120, 86, "above"), Triple(109, 70, "below"))) {
            api.onQuery("$base/measurements", mapOf("member_id" to "mem-2", "metric_type" to "blood_pressure"), readings("mem-2", sys, dia))
            val result = load()
            Assert.assertEquals("mem-2", result.featured?.memberId)
            Assert.assertEquals("Latest blood pressure reading is $word your range", result.featured?.signal?.headline)
            Assert.assertEquals(3, result.featured?.elevatedCount)
        }
    }
    @Test fun noRangeMeansNoSignalUnlessTheLatestReadingIsUrgent() = runBlocking {
        val roster = listOf(MemberDto(id="mem-1", display_name="Maya"), MemberDto(id="mem-2", display_name="Robert"))
        // The summary read fails (503): no range is known, so a 125/75 series claims nothing.
        api.onQuery("$base/measurements", mapOf("member_id" to "mem-2", "metric_type" to "blood_pressure"), readings("mem-2", 125, 75))
        api.onMethodResponse("$base/measurements/summary", "GET") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(503).setBody("{}")
        }
        var result = loadHomeHouseholdSignals(api.repository(), FAMILY_ID, roster, LocalDate.of(2026,9,9), nowMs)
        Assert.assertNull(result.featured)
        Assert.assertNull(result.people.single { it.memberId == "mem-2" }.signal)
        // The failed range read is an unresolved person (both have three readings), not a silent "no range".
        Assert.assertEquals(setOf("mem-1", "mem-2"), result.unavailable)
        Assert.assertNull(householdSignalNote(result))
        // The urgency prompt needs no range: 190/125 still says to get help, and claims no band.
        api.onQuery("$base/measurements", mapOf("member_id" to "mem-2", "metric_type" to "blood_pressure"), readings("mem-2", 190, 125))
        result = loadHomeHouseholdSignals(api.repository(), FAMILY_ID, roster, LocalDate.of(2026,9,9), nowMs)
        Assert.assertEquals("mem-2", result.featured?.memberId)
        Assert.assertEquals(HOME_BP_URGENT_HEADLINE, result.featured?.signal?.headline)
        Assert.assertEquals("Very high reading (180/120 or above). If you feel unwell, get medical help.", HOME_BP_URGENT_HEADLINE)
        Assert.assertNull(result.featured?.band)
        Assert.assertEquals(0, result.featured?.elevatedCount)
    }
    @Test fun targetOnlyOverrideDoesNotRenderAnEmptyBandOrJudgeAnything() = runBlocking {
        api.onSummaryPolicies(FAMILY_ID) { m, metric ->
            if (m == "mem-2" && metric == "blood_pressure") testDelivered("mmHg", null, null, target = 125.0, label = "Personal target") else null
        }
        val roster = listOf(MemberDto(id="mem-1", display_name="Maya"), MemberDto(id="mem-2", display_name="Robert"))
        // 145/90 against a target alone is no verdict (no band to be outside of).
        var result = loadHomeHouseholdSignals(api.repository(), FAMILY_ID, roster, LocalDate.of(2026,9,9), nowMs)
        Assert.assertNull(result.featured)
        // An urgent reading is still flagged, with no band drawn.
        api.onQuery("$base/measurements", mapOf("member_id" to "mem-2", "metric_type" to "blood_pressure"), readings("mem-2", 185, 100))
        result = loadHomeHouseholdSignals(api.repository(), FAMILY_ID, roster, LocalDate.of(2026,9,9), nowMs)
        Assert.assertEquals("mem-2", result.featured?.memberId)
        Assert.assertNull(result.featured?.band)
    }
    @Test fun aFailedSummaryReadCountsThePersonAsUnavailableButKeepsTheirUrgentPrompt() = runBlocking {
        val roster = listOf(MemberDto(id="mem-1", display_name="Maya"), MemberDto(id="mem-2", display_name="Robert"))
        api.onQuery("$base/measurements", mapOf("member_id" to "mem-2", "metric_type" to "blood_pressure"), readings("mem-2", 190, 125))
        api.onMethodResponse("$base/measurements/summary", "GET") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(503).setBody("{}")
        }
        val result = loadHomeHouseholdSignals(api.repository(), FAMILY_ID, roster, LocalDate.of(2026,9,9), nowMs)
        Assert.assertEquals(setOf("mem-1", "mem-2"), result.unavailable)
        Assert.assertEquals(HOME_BP_URGENT_HEADLINE, result.featured?.signal?.headline)
        Assert.assertEquals(
            "Blood pressure checks unavailable for 2 household members. Available readings are shown.",
            householdStatusLine(Result.success(result), rosterFailed = false, offline = false, flaggedOnly = false)?.copy,
        )
    }
}
