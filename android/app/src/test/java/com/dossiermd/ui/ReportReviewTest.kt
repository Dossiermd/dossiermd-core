package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubWindow
import com.dossiermd.data.ReportLinkCreate
import com.dossiermd.data.ReportOut
import com.dossiermd.data.ReportPreviewOut
import com.dossiermd.data.offline.OfflineFallbackApi
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonParser
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * The canonical native review. TWIN: iOS ReportReviewTests.swift (same method
 * names and fixed values) ↔ web ReportReview.test.tsx; copy/refusals from report_review_v1.json.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ReportReviewTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val gson = Gson()
    private val base = "families/$FAMILY_ID/members/mem-1"

    @Before fun setup() { OfflineState.markOnline(); api = FakeApi() }
    @After fun cleanup() { OfflineState.markOnline(); api.stop() }

    private fun scope(owner: String = "1|u1", sections: List<String> = listOf("records"), windowDays: Int? = null) =
        ReviewScope(owner, FAMILY_ID, "mem-1", sections, windowDays, emptySet(), null, 14, "GB|auto|auto|Europe/London")

    private fun report(hereditary: Boolean = false, empty: Boolean = false): ReportOut = gson.fromJson(
        """{"member_name":"Robert","generated_at":"2026-11-11T09:00:00Z","expires_at":"2026-11-25T09:00:00Z",
            "sections":["records"${if (hereditary) ",\"hereditary\"" else ""}],
            "records":${if (empty) "[]" else """[{"record_type":"condition","title":"Fixture asthma"},{"record_type":"allergy","title":"Fixture peanut allergy"}]"""},
            "hereditary":${if (hereditary) """[{"title":"Familial condition","relative_id":"relative-fixture","relation":"Parent","degree":1}]""" else "[]"}}""",
        ReportOut::class.java,
    )

    private fun preview(hereditary: Boolean = false, empty: Boolean = false, token: String = "fixture-review") =
        ReportPreviewOut(report(hereditary, empty), token, "2026-11-11T09:10:00Z")

    private fun reviewed(preview: ReportPreviewOut, target: ReviewScope = scope()): ReportReviewState {
        val started = startReview(ReportReviewState(), target)
        return applyPreview(started, target, started.generation, preview)
    }

    // --- the fixture ----------------------------------------------------------------------------

    @Test fun copyAndRefusalVectorsMatchTheFixture() {
        val fixture = JsonParser.parseString(
            requireNotNull(javaClass.classLoader?.getResource("report_review_v1.json")).readText(),
        ).asJsonObject
        val copy = fixture.getAsJsonObject("copy")
        val declared = ReportReviewCopy::class.java.declaredFields
            .filter { java.lang.reflect.Modifier.isStatic(it.modifiers) && it.type == String::class.java }
            .associate { it.name to it.get(null) as String }
        assertEquals(copy.keySet(), declared.keys)
        for (key in copy.keySet()) assertEquals(key, copy[key].asString, declared.getValue(key))
        for (vector in fixture.getAsJsonArray("refusals").map { it.asJsonObject }) {
            val expected = vector["kind"].takeUnless { it.isJsonNull }?.asString?.let {
                if (it == "review_required") ReviewRefusalKind.REVIEW_REQUIRED else ReviewRefusalKind.REPORT_CHANGED
            }
            assertEquals("$vector", expected, reviewRefusalOf(vector["status"].asInt, vector["detail"]))
        }
        assertEquals(ReportReviewCopy.REVIEW_REQUIRED, reviewRefusalMessage(ReviewRefusalKind.REVIEW_REQUIRED))
        assertEquals(ReportReviewCopy.REPORT_CHANGED, reviewRefusalMessage(ReviewRefusalKind.REPORT_CHANGED))
    }

    // --- the paired native tests ----------------------------------------------------------------

    @Test fun safeDefaults() {
        val state = ReportReviewState()
        assertEquals(ReportReviewState(null, 0, null, false, ReviewPhase.SELECTION), state)
        assertNull(currentReviewToken(state))
        assertFalse(canContinueReview(state))
        assertFalse(canFinishReview(state, true))
        assertFalse(NATIVE_RENDERER_COMPLETE)
        // A fresh review asks for the safe sections only: never relatives or a sensitive domain.
        val fresh = initialReportSections(REPORT_SECTIONS.map { it.first })
        assertTrue(fresh.none { it in DEFAULT_OFF_REPORT_SECTIONS })
        // A hub review sends no ordinary section, only its hub.
        val hub = reviewPreviewRequest(scope().copy(hubRef = "hub-1", conditionIds = setOf("c1")))
        assertEquals(emptyList<String>(), hub.sections)
        assertEquals(emptyList<String>(), hub.condition_ids)
        assertEquals("hub-1", hub.hub_ref)
    }

    @Test fun emptyHereditaryHasNoAcknowledgment() {
        val state = reviewed(preview(empty = true))
        assertFalse(reviewNeedsAcknowledgment(state))
        assertTrue(reportIsEmpty(state.preview!!.report))
        assertTrue(canContinueReview(state))
        render(preview(empty = true))
        compose.awaitText(ReportReviewCopy.EMPTY_REPORT)
        compose.onAllNodesWithText(ReportReviewCopy.HEREDITARY_ACK).assertCountEquals(0)
        compose.onNodeWithText(ReportReviewCopy.CONTINUE).assertIsEnabled()
    }

    @Test fun populatedHereditaryRequiresAcknowledgment() {
        var state = reviewed(preview(hereditary = true))
        assertTrue(reviewNeedsAcknowledgment(state))
        assertFalse(canContinueReview(state))
        state = acknowledgeHereditary(state, true)
        assertTrue(canContinueReview(state))
        render(preview(hereditary = true))
        compose.awaitText(ReportReviewCopy.HEREDITARY_ACK)
        val ack = compose.onNode(hasText(ReportReviewCopy.HEREDITARY_ACK) and hasClickAction())
        ack.assert(SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Checkbox)).assertIsOff()
        compose.onNodeWithText(ReportReviewCopy.CONTINUE).assertIsNotEnabled()
        compose.onNode(hasText(ReportReviewCopy.REVIEW_HEADING) and isHeading()).assertExists()
        ack.performClick().assertIsOn()
        compose.onNodeWithText(ReportReviewCopy.CONTINUE).assertIsEnabled()
        compose.capture("report-review-relative-ack")
    }

    @Test fun changedScopeClearsReceipt() {
        val reviewedState = continueReview(reviewed(preview()))
        assertEquals("fixture-review", currentReviewToken(reviewedState))
        for (changed in listOf(
            scope(owner = "2|u1"), scope(sections = listOf("records", "labs")), scope(windowDays = 30),
            scope().copy(familyId = "other"), scope().copy(memberId = "mem-2"), scope().copy(conditionIds = setOf("c1")),
            scope().copy(hubRef = "hub-1"), scope().copy(expiresInDays = 7), scope().copy(format = "US|mdy|h12|America/New_York"),
        )) {
            val next = changeReviewScope(reviewedState, changed)
            assertNull("$changed", currentReviewToken(next))
            assertEquals(ReviewPhase.SELECTION, next.phase)
            assertFalse(next.acknowledgedHereditary)
        }
        // The same scope (conditions as a set) keeps the review.
        assertEquals(reviewedState, changeReviewScope(reviewedState, scope()))
        assertNull(currentReviewToken(invalidateReview(reviewedState)))
    }

    @Test fun latePreviewCannotCrossOwner() {
        val first = startReview(ReportReviewState(), scope())
        val second = startReview(first, scope(owner = "2|u2"))
        // A stale generation or a different scope never lands.
        assertEquals(second, applyPreview(second, scope(), first.generation, preview()))
        assertEquals(second, applyPreview(second, scope(), second.generation, preview()))
        assertEquals(invalidateReview(second), applyPreview(invalidateReview(second), scope(owner = "2|u2"), second.generation + 1, preview()))
        // The model drops a preview whose session owner changed while it was in flight.
        var owner = "1|u1"
        val model = ReportReviewModel(CoroutineScope(Dispatchers.Unconfined), { owner }) { _, _ ->
            owner = "2|u2"
            preview()
        }
        model.start(scope())
        assertNull(model.state.preview)
        assertNull(model.token)
        assertEquals(ReviewPhase.SELECTION, model.state.phase)
    }

    @Test fun review409KeepsSessionAndQueue() = runBlocking {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("u1", FAMILY_ID)
        vault.write("u1", FAMILY_ID, "members", "retained")
        val queue = vault.queue("u1")
        val capture = OfflineQueue.PendingWrite("capture-key-aaaa", "measurement", FAMILY_ID, "measurements", "{}", 1)
        queue.enqueue(capture)
        val credential = java.util.concurrent.atomic.AtomicReference("existing-session")
        val io = CoroutineScope(Dispatchers.Unconfined)
        val server = MockWebServer().apply { start() }
        val client = okhttp3.OkHttpClient.Builder().addInterceptor { chain ->
            chain.proceed(chain.request().newBuilder().header("Authorization", "Bearer ${credential.get()}").build())
        }.build()
        try {
            val raw = Retrofit.Builder().baseUrl(server.url("/")).client(client)
                .addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
            val service = OfflineFallbackApi(raw, vault, io)
            fun conflict(code: String) = MockResponse().setResponseCode(409).setHeader("Content-Type", "application/json")
                .setBody("""{"detail":{"code":"$code","message":"server copy"}}""")
            // The preview itself refused: the review says so, never a session end.
            server.enqueue(conflict("report_review_required"))
            val model = ReportReviewModel(io, { "1|u1" }) { s, r -> service.previewReport(s.familyId, s.memberId, r) }
            model.start(scope())
            until { model.failure != null }
            assertEquals(ReportReviewCopy.REVIEW_REQUIRED, model.failure)
            // A mint refused for a changed report: the receipt is dropped, no automatic retry.
            server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(preview())))
            model.again()
            until { model.state.preview != null }
            model.proceed()
            assertEquals("fixture-review", model.token)
            server.enqueue(conflict("report_changed"))
            val minted = runCatching {
                service.createReportLink(FAMILY_ID, "mem-1", ReportLinkCreate(sections = listOf("records"), review_token = model.token), null)
            }.exceptionOrNull()
            assertTrue(minted is HttpException)
            val kind = reviewRefusalOf(minted!!)
            assertEquals(ReviewRefusalKind.REPORT_CHANGED, kind)
            model.refuse(kind!!)
            assertNull(model.token)
            assertEquals(ReviewRefusalKind.REPORT_CHANGED, model.refusal)
            assertEquals(3, server.requestCount) // preview, preview, one mint — nothing replayed
            assertEquals(listOf(capture), queue.snapshot())
            assertEquals("retained", vault.read("u1", FAMILY_ID, "members")?.first)
            assertEquals("existing-session", credential.get())
        } finally {
            io.cancel()
            client.dispatcher.executorService.shutdownNow()
            client.connectionPool.evictAll()
            server.shutdown()
        }
    }

    @Test fun partialRendererCannotFinish() {
        // The person share (the canonical DoctorSharingFlow): Review opens POST
        // report-preview, never a mint, and stays held.
        api.on(base, """{"id":"mem-1","display_name":"Robert","is_self":true}""")
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .onMethod("$base/report-preview", "POST", gson.toJson(preview()))
            .onMethod("$base/report-links", "POST", """{"id":"link","url":"https://example.test/r","expires_at":"2026-12-01","created_at":"2026-10-11"}""")
        val session = testSession()
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        try {
            compose.renderScreen { PersonScreen(vm, session, "mem-1", {}) }
            compose.awaitText("Manage")
            compose.onNodeWithText("Manage", substring = false).performClick()
            compose.awaitText(DoctorSharingCopy.ENTRY)
            compose.onNodeWithText(DoctorSharingCopy.ENTRY).performClick()
            compose.onAllNodesWithTag("doctor.flow").assertCountEquals(1)
            compose.waitUntil(5_000) { compose.onAllNodes(hasText(DoctorSharingCopy.CONTINUE, substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.onNodeWithText(DoctorSharingCopy.CONTINUE, substring = false).performClick()
            compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION).assertIsEnabled().performClick()
            compose.awaitText(ReportReviewCopy.NATIVE_RENDERER_HOLD)
            compose.onNodeWithText(DoctorSharingCopy.CONTINUE_TO_DELIVERY).performScrollTo().assertIsNotEnabled()
            compose.onAllNodesWithText(DoctorSharingCopy.CREATE_LINK).assertCountEquals(0)
            assertEquals(1, posts("/report-preview"))
            val body = JsonParser.parseString(api.requestBodies.first { it.second.endsWith("/report-preview") }.third).asJsonObject
            assertTrue(body.getAsJsonArray("sections").map { it.asString }.none { it in DEFAULT_OFF_REPORT_SECTIONS })
            // Edit sections clears the receipt and returns to the selection.
            compose.onNodeWithText(ReportReviewCopy.EDIT_SECTIONS).performScrollTo().performClick()
            compose.awaitText(ReportReviewCopy.REVIEW_ACTION)
            assertEquals(0, posts("/report-links"))
        } finally { vm.onAppBackgrounded() }
    }

    @Test fun hubShareReviewIsHeldAndNeverMints() {
        val hub = HubOut(id = "hub-1", member_id = "mem-1", title = "Health", version = 1,
            default_window = HubWindow(preset = "90d"), inherited_private = false)
        val hubPreview = preview(empty = true).copy(report = report(empty = true).copy(sections = emptyList()))
        api.on("families/$FAMILY_ID/hubs/hub-1/share-preview", """{"blocked":false,"included":[],"dropped":[],"tiles":[]}""")
            .onMethod("$base/report-preview", "POST", gson.toJson(hubPreview))
            .onMethod("$base/report-links", "POST", """{"id":"link","url":"https://example.test/h","expires_at":"2026-12-01","created_at":"2026-10-11"}""")
        api.on("families/$FAMILY_ID/hubs/hub-1", gson.toJson(hub))
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
        val repo = api.repository()
        compose.renderScreen { HubShareDialog(repo, testSession(), hub, TimeRangeSel(preset = "90d"), {}) }
        compose.awaitText("Robert")
        compose.waitUntil(5_000) { compose.onAllNodes(hasText(DoctorSharingCopy.CONTINUE, substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(DoctorSharingCopy.CONTINUE, substring = false).performClick()
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText(ReportReviewCopy.REVIEW_ACTION) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onAllNodesWithText(DoctorSharingCopy.CREATE_LINK).assertCountEquals(0)
        compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION).performClick()
        compose.awaitText(ReportReviewCopy.NATIVE_RENDERER_HOLD)
        compose.onNodeWithText(DoctorSharingCopy.CONTINUE_TO_DELIVERY).performScrollTo().assertIsNotEnabled()
        compose.onAllNodesWithText(DoctorSharingCopy.CREATE_LINK).assertCountEquals(0)
        compose.onAllNodesWithText(HubCopy.SHARE_BLOCKED).assertCountEquals(0)
        val body = JsonParser.parseString(api.requestBodies.first { it.second.endsWith("/report-preview") }.third).asJsonObject
        assertEquals(0, body.getAsJsonArray("sections").size())
        assertEquals("hub-1", body["hub_ref"].asString)
        assertEquals(1, posts("/report-preview"))
        assertEquals(0, posts("/report-links"))
    }

    @Test fun legacyWarningsStayVisible() {
        assertEquals(ReportReviewCopy.LEGACY_LINK_REVIEW, legacyLinkReviewNote(true))
        assertNull(legacyLinkReviewNote(false))
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert"}]""")
            .on("families/$FAMILY_ID/report-templates", """[{"id":"t1","member_id":"mem-1","name":"Legacy pack","sections":["profile"],"created_at":"2026-08-24","selection_policy_version":"legacy-safe-v1"},{"id":"t2","member_id":"mem-1","name":"Reviewed pack","sections":["profile"],"created_at":"2026-08-24","selection_policy_version":"doctor-v1"}]""")
            .on("families/$FAMILY_ID/report-schedules", """[{"id":"s1","member_id":"mem-1","template_id":"t1","template_name":"Legacy pack","recipient_email":"robert@example.test","cadence":"monthly","active":false,"password_set":true,"last_status":"$REVIEW_REQUIRED_STATUS","next_run_at":"2026-09-24","created_at":"2026-08-24"},{"id":"s2","member_id":"mem-1","template_id":"t1","template_name":"Legacy paused","recipient_email":"robert@example.test","cadence":"weekly","active":false,"password_set":true,"next_run_at":"2026-09-24","created_at":"2026-08-24"}]""")
            .on("$base/report", """{"member_name":"Robert","generated_at":"2026-08-24","expires_at":"2026-09-24","sections":["profile"]}""")
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen(heightDp = 1600) { ReportsScreen(vm, testSession()) }
        compose.awaitText("Legacy pack")
        compose.onNodeWithText("Custom report").performClick()
        compose.awaitText(REVIEW_REQUIRED_STATUS)
        compose.awaitText("Report generated")
        // Only the reviewed template may be scheduled; the legacy one says where to go instead.
        compose.onAllNodesWithText("Schedule", substring = false).assertCountEquals(1)
        compose.onAllNodesWithText("Resume", substring = false).assertCountEquals(0)
        assertTrue(compose.countOf(ReportReviewCopy.NATIVE_RENDERER_HOLD) >= 2)
        compose.capture("report-review-legacy-paused")
        assertFalse(api.requests.any { it.startsWith("PATCH") || it.startsWith("POST") })
    }

    @Test fun legacyLinkRowKeepsItsReviewNote() {
        compose.renderScreen {
            Column {
                ReportLinkRow(gson.fromJson("""{"id":"l","sections":["records"],"expires_at":"2026-12-01","created_at":"2026-10-11","review_required":true}""",
                    com.dossiermd.data.ReportLinkOut::class.java), onRevoke = {})
            }
        }
        compose.awaitText(ReportReviewCopy.LEGACY_LINK_REVIEW)
    }

    // Only the link's creator or an owner/admin may revoke it. The server says which per
    // caller (`can_revoke`); a row it refuses offers no revoke, and an older server's row (no
    // field) keeps it.
    @Test fun linkRowOffersRevokeOnlyWhereTheServerAllowsIt() {
        fun row(id: String, canRevoke: String) = gson.fromJson(
            """{"id":"$id","sections":["records"],"expires_at":"2026-12-01","created_at":"2026-10-11"$canRevoke}""",
            com.dossiermd.data.ReportLinkOut::class.java,
        )
        val revoked = mutableListOf<String>()
        compose.renderScreen {
            Column {
                ReportLinkRow(row("theirs", ""","can_revoke":false"""), onRevoke = { revoked += "theirs" })
                ReportLinkRow(row("mine", ""","can_revoke":true"""), onRevoke = { revoked += "mine" })
                ReportLinkRow(row("legacy", ""), onRevoke = { revoked += "legacy" })
            }
        }
        compose.awaitText("tap to revoke")
        assertEquals(2, compose.countOf("tap to revoke"))
        assertNull(row("legacy", "").can_revoke)
        assertEquals(false, row("theirs", ""","can_revoke":false""").can_revoke)
        assertTrue(revoked.isEmpty())
    }

    // The Active links header says "tap to revoke" only while a listed link is revocable.
    // TWIN: iOS SharingScheduleTests.testActiveLinksHeaderOffersTapToRevokeOnlyWhenARowIs.
    @Test fun activeLinksHeaderOffersTapToRevokeOnlyWhenARowIs() {
        assertEquals("Active links — tap to revoke. Links are shown in full only when created.", activeLinksHeader(true))
        assertEquals("Active links. Links are shown in full only when created.", activeLinksHeader(false))
    }

    // --- goldens ----------------------------------------------------------------------------------

    @Test fun phoneLight() { render(preview()); compose.awaitText("Fixture asthma"); compose.capture("report-review-phone-light") }
    @Test fun phoneDark() { render(preview(), theme = ThemeMode.DARK); compose.awaitText("Fixture asthma"); compose.capture("report-review-phone-dark") }
    @Test fun tabletLight() { render(preview(), widthDp = 840, heightDp = 1200); compose.awaitText("Fixture asthma"); compose.capture("report-review-tablet-light") }
    @Test fun highContrast() { render(preview(), highContrast = true); compose.awaitText("Fixture asthma"); compose.capture("report-review-high-contrast") }
    @Test fun largeText() { render(preview(), fontScale = 2f); compose.awaitText("Fixture asthma"); compose.capture("report-review-large-text") }

    @Test fun rendererUnavailableIsAnnouncedAfterContinue() {
        render(preview())
        compose.awaitText("Fixture asthma")
        compose.onNodeWithText(ReportReviewCopy.CONTINUE).performScrollTo().performClick()
        compose.onAllNodesWithText(ReportReviewCopy.CONTINUE).assertCountEquals(0)
        compose.onNode(hasText(ReportReviewCopy.NATIVE_RENDERER_HOLD))
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Polite))
        compose.capture("report-review-renderer-unavailable")
    }

    @Test fun refusalIsAnnouncedAndReviewAgainOnlyPreviews() {
        var sent = 0
        val repo = api.repository()
        lateinit var model: ReportReviewModel
        compose.renderScreen {
            model = rememberReportReview(repo, "u1") { _, _ -> sent++; preview() }
            Column { ReportReview(model, listOf("records", "labs")) }
        }
        compose.runOnIdle { model.start(scope(owner = reviewOwnerNow(repo, "u1"))) }
        compose.awaitText("Fixture asthma")
        compose.runOnIdle { model.proceed(); model.refuse(ReviewRefusalKind.REPORT_CHANGED) }
        compose.awaitText(ReportReviewCopy.REPORT_CHANGED)
        assertNull(model.token)
        compose.onAllNodes(SemanticsMatcher.expectValue(SemanticsProperties.LiveRegion, LiveRegionMode.Assertive))
            .assertCountEquals(1)
        compose.onAllNodesWithText(HubCopy.SHARE_BLOCKED).assertCountEquals(0)
        assertEquals(1, sent)
        compose.onNodeWithText(ReportReviewCopy.REVIEW_AGAIN).performClick()
        compose.waitUntil(5_000) { model.state.preview != null }
        compose.onNode(hasText(ReportReviewCopy.REVIEW_HEADING) and isHeading()).assertExists()
        // Review again previews once; it never resubmits a final action.
        assertEquals(2, sent)
        assertEquals(ReviewPhase.REVIEW, model.state.phase)
    }

    // --- helpers ----------------------------------------------------------------------------------

    private suspend fun until(condition: () -> Boolean) = kotlinx.coroutines.withTimeout(5_000) {
        while (!condition()) kotlinx.coroutines.delay(10)
    }

    private fun posts(suffix: String) = api.requests.count { it.startsWith("POST") && it.endsWith(suffix) }

    private fun render(
        preview: ReportPreviewOut,
        theme: ThemeMode = ThemeMode.LIGHT,
        widthDp: Int = PHONE_WIDTH_DP,
        heightDp: Int = PHONE_HEIGHT_DP,
        fontScale: Float = 1f,
        highContrast: Boolean = false,
    ) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, widthDp = widthDp, heightDp = heightDp, fontScale = fontScale, highContrast = highContrast) {
            val model = rememberReportReview(repo, "u1") { _, _ -> preview }
            LaunchedEffect(Unit) { model.start(scope(owner = reviewOwnerNow(repo, "u1"))) }
            // The real hosts (dialog, section card) are Surfaces: they set the content colour.
            androidx.compose.material3.Surface(Modifier.fillMaxSize()) {
                Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(16.dp)) {
                    ReportReview(model, listOf("profile", "records", "labs", "supplements"))
                }
            }
        }
    }
}
