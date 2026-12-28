package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.HubDataOut
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubTile
import com.dossiermd.data.HubWindow
import com.dossiermd.data.ResolvedWindow
import com.dossiermd.data.Session
import com.dossiermd.data.UnitDto
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonParser
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Every native entry — Reports, Sharing & access, the person page, its Documents
 * "Share these with a physician" and a hub's Share — reaches the ONE [DoctorSharingFlow] through
 * the real shell, reviews exactly its preset scope and stays held (NATIVE_RENDERER_COMPLETE):
 * nothing is minted, saved or scheduled. TWIN: iOS DossierMDUITests/DoctorSharingTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DoctorSharingShellTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val gson = Gson()
    private val hub = HubOut(id = HUB_ID, member_id = "mem-1", title = "Hub-only review", version = 2,
        default_window = HubWindow(preset = "90d"), tiles = listOf(HubTile("n1", "note", text = "HUB_ONLY_INCLUDED")),
        inherited_private = false)

    @Before fun setup() {
        OfflineState.markOnline()
        ActivePerson.memberId = "mem-1"
        api = FakeApi().withEmptyAssessments()
            .on("$BASE/members", "[$MEMBER]")
            .on("$BASE/members/mem-1", MEMBER)
            .on("$BASE/records", RECORDS)
            .on("$BASE/documents", DOCUMENTS)
            .on("$BASE/usage", "{}")
            .on("$BASE/cycle-preference", "{}", statusCode = 404)
            .on("$BASE/nutrition-goal", "{}", statusCode = 404)
            .on("$BASE/workout-goal", "{}", statusCode = 404)
            .on("$BASE/report-templates", "[]")
            .on("$BASE/report-schedules", "[]")
            .on("$BASE/memberships", "[]")
            .on("$BASE/invitations", "[]")
            .on("$BASE/care-providers", "[]")
            .on("$BASE/members/mem-1/report-links", "[]")
            .on("$BASE/hubs/$HUB_ID", gson.toJson(hub))
            .on("$BASE/hubs/$HUB_ID/share-preview", """{"blocked":false,"included":["n1"],"dropped":[],"tiles":[]}""")
            .on("$BASE/members/mem-1/hub-data", gson.toJson(HubDataOut(
                ResolvedWindow("2026-08-14T00:00:00Z", "2026-11-11T23:59:59Z", preset = "90d"), "UTC", "2026-11-12T09:00:00Z")))
            .onMethod(PREVIEW, "POST", previewJson())
    }

    @After fun cleanup() {
        OfflineState.markOnline()
        ActivePerson.memberId = null
        PrivateOmitted.clear()
        api.stop()
    }

    // --- the three entries ------------------------------------------------------------------

    @Test fun sharingEntryReachesCanonicalReviewWithoutMinting() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        try {
            compose.renderScreen {
                MainShell(vm, AuthState.LoggedIn(testSession()),
                    foregroundServices = false, initialDestination = "sharing")
            }
            compose.awaitText("Share with a doctor")
            compose.onNodeWithTag("doctor.entry").performScrollTo().performClick()
            // Sharing names no person: nothing is preselected and Continue says so.
            compose.awaitText("Step 1 of 4 · Person")
            awaitPersonContinue()
            compose.onNodeWithText(DoctorSharingCopy.CONTINUE, substring = false).performClick()
            compose.awaitText(DoctorSharingCopy.PERSON_REQUIRED)
            compose.onNodeWithTag("doctor.person").performClick()
            compose.onNodeWithText("Dr Amina 長谷川", substring = false).performClick()
            awaitPersonContinue()
            compose.onNodeWithText("Continue", substring = false).performClick()
            compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
            compose.awaitText("Review what your doctor will see")
            awaitHold()
            compose.onNodeWithTag("doctor.renderer-hold").assertExists()
            assertTrue(api.requestBodies.none { (method, path, _) ->
                method == "POST" && (path.endsWith("/report-links") ||
                    path.endsWith("/report-templates") || path.endsWith("/report-schedules"))
            })
            compose.onNodeWithText("Create protected link").assertDoesNotExist()
            // Fresh safe defaults: no relatives, no sensitive domain.
            val body = previewBody()
            assertTrue(body["sections"].asJsonArray.map { it.asString }.none { it in DEFAULT_OFF_REPORT_SECTIONS })
        } finally { vm.onAppBackgrounded() }
    }

    @Test fun reportsEntryPresetsItsPersonAndReachesTheSameHeldReview() {
        val vm = compose.loggedInTestViewModel(api.repository(), testSession())
        try {
            compose.renderScreen {
                MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false, initialDestination = "reports")
            }
            compose.awaitText("Share with a doctor")
            compose.onNodeWithTag("doctor.entry").performClick()
            compose.onAllNodesWithTag("doctor.flow").assertCountEquals(1)
            // Reports' person is the flow's, chosen explicitly — never Sharing's empty choice.
            compose.awaitText("Dr Amina 長谷川")
            awaitPersonContinue()
            compose.onNodeWithText("Continue", substring = false).performClick()
            compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
            awaitHold()
            assertEquals(1, posts(PREVIEW))
            compose.onNodeWithText(DoctorSharingCopy.CONTINUE_TO_DELIVERY, substring = false).assertIsNotEnabled()
            assertNoFinalWrites()
        } finally { vm.onAppBackgrounded() }
    }

    @Test fun personEntryUsesTheCanonicalFlowWithThisPerson() {
        val session = testSession()
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        try {
            compose.renderScreen {
                MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false, initialDestination = "person/mem-1")
            }
            compose.awaitText("Manage")
            compose.onNodeWithText("Manage", substring = false).performClick()
            compose.awaitText(DoctorSharingCopy.ENTRY)
            compose.onNodeWithText(DoctorSharingCopy.ENTRY).performClick()
            compose.onAllNodesWithTag("doctor.flow").assertCountEquals(1)
            awaitPersonContinue()
            compose.onNodeWithText("Continue", substring = false).performClick()
            compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
            awaitHold()
            assertEquals(1, posts(PREVIEW))
            assertNoFinalWrites()
        } finally { vm.onAppBackgrounded() }
    }

    // --- the document and hub callers -------------------------------------------------------

    @Test fun documentCallerUsesTheCanonicalFlowAndKeepsItsConditionFilter() = documentCaller()

    // A dropped pick would make the share the whole profile.
    @Test fun aReadWithoutItsPrivateEntriesKeepsThePickedConditionInTheShare() = documentCaller(privateLeftOut = true)

    private fun documentCaller(privateLeftOut: Boolean = false) {
        val session = testSession()
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        try {
            compose.renderScreen {
                MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false,
                    initialDestination = "person/mem-1")
            }
            compose.awaitText("Docs")
            compose.onNodeWithText("Docs", substring = false).performClick()
            compose.awaitText("Condition A")
            compose.onNodeWithText("Condition A", substring = false).performScrollTo().performClick()
            if (privateLeftOut) api.onMethodResponse("$BASE/records", "GET") { request ->
                PrivateOmitted.note(request.path!!, omitted = true)
                MockResponse().setHeader("Content-Type", "application/json").setBody("[]")
            }
            compose.onNodeWithText("Share these with a physician", substring = false).performScrollTo().performClick()
            compose.onAllNodesWithTag("doctor.flow").assertCountEquals(1)
            awaitPersonContinue()
            compose.onNodeWithText("Continue", substring = false).performClick()
            compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
            compose.awaitText("Review what your doctor will see")
            awaitHold()
            val preview = api.requestBodies.single { (method, path, _) ->
                method == "POST" && path.endsWith("/members/mem-1/report-preview")
            }
            val body = JsonParser.parseString(preview.third).asJsonObject
            assertEquals(listOf("documents"), body["sections"].asJsonArray.map { it.asString })
            assertEquals(listOf("11111111-1111-4111-8111-111111111111"),
                body["condition_ids"].asJsonArray.map { it.asString })
            compose.onNodeWithTag("doctor.renderer-hold").assertExists()
            assertTrue(api.requestBodies.none { (method, path, _) -> method == "POST" &&
                listOf("/report-links", "/report-templates", "/report-schedules").any { path.endsWith(it) } })
        } finally { vm.onAppBackgrounded() }
    }

    @Test fun hubCallerUsesCanonicalFlowAndPreservesHubOnlyDefaultWindow() = hubCaller(window = null)

    @Test fun hubCallerUsesCanonicalFlowAndPreservesASelected30DayWindow() = hubCaller(window = "30D")

    private fun hubCaller(window: String?) {
        api.onMethod(PREVIEW, "POST", previewJson(hub = true, windowDays = if (window == null) null else 30))
        val session = testSession()
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        try {
            compose.renderScreen {
                MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false, initialDestination = hubRoute(hub.id))
            }
            compose.awaitText("HUB_ONLY_INCLUDED")
            if (window != null) {
                compose.onNodeWithText(window, substring = false).performClick()
                compose.waitForIdle()
            }
            compose.onNodeWithText(HubCopy.SHARE, substring = false).performClick()
            compose.onAllNodesWithTag("doctor.flow").assertCountEquals(1)
            awaitPersonContinue()
            compose.onNodeWithText("Continue", substring = false).performClick()
            // The hub is the scope: its title and window, and no ordinary section toggles.
            compose.awaitText("Hub-only review")
            compose.onAllNodesWithText(ReportReviewCopy.SECTIONS_HEADING.uppercase()).assertCountEquals(0)
            compose.waitUntil(5_000) {
                compose.onAllNodes(hasText(ReportReviewCopy.REVIEW_ACTION) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
            compose.awaitText("Review what your doctor will see")
            awaitHold()
            val request = api.requestBodies.single { (method, path, _) ->
                method == "POST" && path.endsWith("/members/${hub.member_id}/report-preview")
            }
            val body = JsonParser.parseString(request.third).asJsonObject
            assertEquals(0, body["sections"].asJsonArray.size())
            assertEquals(0, body["condition_ids"].asJsonArray.size())
            assertEquals(hub.id, body["hub_ref"].asString)
            if (window == null) assertTrue(!body.has("window_days") || body["window_days"].isJsonNull)
            else assertEquals(30, body["window_days"].asInt)
            compose.onNodeWithTag("doctor.renderer-hold").assertExists()
            compose.onNodeWithText("Continue to delivery", substring = false).assertIsNotEnabled()
            for (final in listOf("Create link", DoctorSharingCopy.CREATE_LINK, DoctorSharingCopy.SEND_LINK, DoctorSharingCopy.PRINT_ACTION)) {
                compose.onAllNodes(hasText(final, substring = false) and isEnabled()).assertCountEquals(0)
            }
            assertTrue(api.requestBodies.none { (method, path, _) -> method == "POST" &&
                listOf("/report-links", "/report-templates", "/report-schedules").any { path.endsWith(it) } })
        } finally { vm.onAppBackgrounded() }
    }

    // --- the flow's own states --------------------------------------------------------------

    @Test fun backEditCloseAndReopenNeverReuseAReview() {
        var open by mutableStateOf(true)
        val repo = api.repository()
        compose.renderScreen {
            if (open) DoctorSharingFlow(repo, testSession(), DoctorSharingPreset("mem-1", null, emptyList(), null, null), { open = false })
        }
        toReview()
        compose.onNodeWithTag("doctor.edit").performScrollTo().performClick()
        compose.awaitText(ReportReviewCopy.REVIEW_ACTION)
        compose.onAllNodesWithTag("doctor.renderer-hold").assertCountEquals(0)
        compose.onNodeWithText(DoctorSharingCopy.BACK, substring = false).performClick()
        compose.awaitText("Step 1 of 4 · Person")
        awaitPersonContinue()
        compose.onNodeWithText(DoctorSharingCopy.CONTINUE, substring = false).performClick()
        compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
        awaitHold()
        // Back from the review drops the receipt too.
        compose.onNodeWithText(DoctorSharingCopy.BACK, substring = false).performClick()
        compose.awaitText("Step 2 of 4 · Sections")
        compose.onNodeWithText("Close", substring = false).performClick()
        compose.onAllNodesWithTag("doctor.flow").assertCountEquals(0)
        compose.runOnIdle { open = true }
        compose.awaitText("Step 1 of 4 · Person")
        compose.onAllNodesWithText(ReportReviewCopy.REVIEW_HEADING).assertCountEquals(0)
        assertEquals("each review is its own preview; none replayed", 2, posts(PREVIEW))
        assertNoFinalWrites()
    }

    @Test fun aReviewRefusalOffersReviewAgainWhichOnlyPreviewsAgain() {
        var calls = 0
        api.onMethodResponse(PREVIEW, "POST") {
            if (calls++ == 0) okhttp3.mockwebserver.MockResponse().setResponseCode(409)
                .setHeader("Content-Type", "application/json").setBody("""{"detail":{"code":"report_changed"}}""")
            else okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(previewJson())
        }
        val repo = api.repository()
        compose.renderScreen { DoctorSharingFlow(repo, testSession(), DoctorSharingPreset("mem-1", null, emptyList(), null, null), {}) }
        compose.awaitText("Step 1 of 4 · Person")
        compose.awaitText("Dr Amina 長谷川")
        awaitPersonContinue()
        compose.onNodeWithText(DoctorSharingCopy.CONTINUE, substring = false).performClick()
        compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
        compose.awaitText(ReportReviewCopy.REPORT_CHANGED)
        compose.onAllNodesWithTag("doctor.renderer-hold").assertCountEquals(0)
        compose.onNodeWithText(ReportReviewCopy.REVIEW_AGAIN, substring = false).performScrollTo().performClick()
        awaitHold()
        assertEquals(2, posts(PREVIEW))
        assertNoFinalWrites()
    }

    @Test fun aFamilyOrRoleChangeRetiresADelayedReview() {
        val gate = ControlledResponse()
        api.onMethodResponse(PREVIEW, "POST") { gate.respond(previewJson()) }
        var session by mutableStateOf(testSession())
        val repo = api.repository()
        compose.renderScreen { DoctorSharingFlow(repo, session, DoctorSharingPreset("mem-1", null, emptyList(), null, null), {}) }
        compose.awaitText("Dr Amina 長谷川")
        awaitPersonContinue()
        compose.onNodeWithText(DoctorSharingCopy.CONTINUE, substring = false).performClick()
        compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
        compose.waitUntil(5_000) { gate.isPending }
        // The family switches while the old preview is still in flight.
        compose.runOnIdle {
            session = session.copy(activeFamilyId = "fam-2", me = session.me.copy(units = session.me.units +
                UnitDto("fam-2", "Second household", is_personal = false, role = "viewer")), role = "viewer")
        }
        gate.release()
        compose.awaitText("Step 1 of 4 · Person")
        compose.waitForIdle()
        compose.onAllNodesWithTag("doctor.renderer-hold").assertCountEquals(0)
        compose.onAllNodesWithText(ReportReviewCopy.REVIEW_HEADING).assertCountEquals(0)
        assertEquals("no preview under the new family", 0, api.requests.count { it.startsWith("POST families/fam-2") })
        assertEquals(1, posts(PREVIEW))
        assertNoFinalWrites()
    }

    // --- visual evidence (the dialog root, held review + footer) ----------------------------

    @Test fun reviewHeldPhoneLight() = held("doctor-review-held-phone-light")

    @Test fun reviewHeldPhoneDarkLarge() = held("doctor-review-held-phone-dark-large", theme = ThemeMode.DARK, fontScale = 2f)

    @Test fun reviewHeldTabletLight() = held("doctor-review-held-tablet-light", widthDp = 840, heightDp = 1200)

    @Test fun reviewHeldPhoneHighContrast() = held("doctor-review-held-phone-high-contrast", highContrast = true)

    private fun held(
        name: String,
        theme: ThemeMode = ThemeMode.LIGHT,
        fontScale: Float = 1f,
        widthDp: Int = PHONE_WIDTH_DP,
        heightDp: Int = PHONE_HEIGHT_DP,
        highContrast: Boolean = false,
    ) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, widthDp = widthDp, heightDp = heightDp, fontScale = fontScale, highContrast = highContrast) {
            DoctorSharingFlow(repo, testSession(), DoctorSharingPreset("mem-1", null, emptyList(), null, null), {})
        }
        toReview()
        compose.onNodeWithTag("doctor.renderer-hold").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText(DoctorSharingCopy.CONTINUE_TO_DELIVERY, substring = false).assertIsNotEnabled()
        compose.waitForIdle()
        compose.captureDialog(name)
    }

    private fun toReview() {
        compose.awaitText("Dr Amina 長谷川")
        awaitPersonContinue()
        compose.onNodeWithText(DoctorSharingCopy.CONTINUE, substring = false).performClick()
        compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
        awaitHold()
    }

    /** Continue is offered once the roster read has landed (the person is chosen from it). */
    private fun awaitPersonContinue() {
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText(DoctorSharingCopy.CONTINUE, substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun awaitHold() {
        compose.waitUntil(10_000) { compose.onAllNodesWithTag("doctor.renderer-hold").fetchSemanticsNodes().isNotEmpty() }
    }

    private fun previewBody() = JsonParser.parseString(api.requestBodies.single { (m, p, _) -> m == "POST" && p == PREVIEW }.third).asJsonObject

    private fun posts(path: String) = api.requests.count { it == "POST $path" }

    private fun assertNoFinalWrites() = assertTrue(api.requests.none { r ->
        r.startsWith("POST") && listOf("/report-links", "/report-templates", "/report-schedules").any { r.endsWith(it) }
    })

    private fun previewJson(hub: Boolean = false, windowDays: Int? = null): String =
        """{"report":{"member_name":"Dr Amina 長谷川","generated_at":"2026-11-12T09:00:00Z","expires_at":"2026-11-26T09:00:00Z",
            "sections":${if (hub) "[]" else "[\"records\"]"},"window_days":${windowDays ?: "null"},
            "records":${if (hub) "[]" else """[{"record_type":"condition","title":"Condition A"}]"""}},
            "review_token":"receipt-not-for-display","review_expires_at":"2026-11-12T09:10:00Z"}"""

    private companion object {
        const val BASE = "families/$FAMILY_ID"
        const val PREVIEW = "$BASE/members/mem-1/report-preview"
        const val HUB_ID = "r:11111111-1111-4111-8111-111111111111:0"
        const val MEMBER = """{"id":"mem-1","display_name":"Dr Amina 長谷川","relationship_label":"Self","is_self":true}"""
        const val RECORDS =
            """[{"id":"11111111-1111-4111-8111-111111111111","member_id":"mem-1","record_type":"condition","title":"Condition A","date":"2026-09-03","data":{}},""" +
                """{"id":"22222222-2222-4222-8222-222222222222","member_id":"mem-1","record_type":"condition","title":"Unrelated condition","date":"2026-09-04","data":{}}]"""
        const val DOCUMENTS =
            """[{"id":"doc-a","member_id":"mem-1","filename":"condition-a-letter.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"letter","document_date":"2026-09-03","size_bytes":4096,"parse_status":"parsed","linked_record_ids":["11111111-1111-4111-8111-111111111111"],"tags":[],"exclude_from_processing":false},""" +
                """{"id":"doc-b","member_id":"mem-1","filename":"unrelated-letter.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"letter","document_date":"2026-09-04","size_bytes":4096,"parse_status":"parsed","linked_record_ids":["22222222-2222-4222-8222-222222222222"],"tags":[],"exclude_from_processing":false}]"""
    }
}
