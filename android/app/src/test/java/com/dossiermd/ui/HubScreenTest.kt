package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.mockwebserver.MockResponse
import org.junit.*
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.junit.rules.TemporaryFolder
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HubScreenTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val gson = Gson()
    private val fid = FAMILY_ID
    private val base = "families/$fid"
    private val hub = HubOut("h1", "mem-1", title = "My hub", version = 3,
        default_window = HubWindow(preset = "1y"), tiles = listOf(HubTile("n1", "note", text = "My plan")), inherited_private = false)
    private val savedWindow = ResolvedWindow("2025-09-28T00:00:00Z", "2026-09-27T23:59:59.999999Z", preset = "1y")
    private val saved = HubDataOut(savedWindow, "UTC", "2026-09-28T09:00:00Z", emptyList())
    private val session get() = testSession(featureFlags = TEST_FEATURE_FLAGS + ("hub_builder" to true))

    @Before fun setup() {
        HubShortcutFavorites.clear()
        ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null
        OfflineState.markOnline()
        api = FakeApi().strict()
            .on("$base/hubs/h1", gson.toJson(hub))
            .on("$base/members/mem-1", "{\"id\":\"mem-1\",\"display_name\":\"Robert Ellison\",\"is_self\":true}")
            .on("$base/members/mem-1/hub-data", gson.toJson(saved))
    }
    @After fun cleanup() {
        api.stop(); OfflineState.markOnline(); HubShortcutFavorites.clear()
        ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null
    }

    private fun vault(): OfflineVault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also {
        it.setActiveScope("user-1", fid)
        it.write("user-1", fid, VaultDatasets.hubLayout(hub.id), gson.toJson(hub))
        it.write("user-1", fid, VaultDatasets.hubData(hub.id, "1y"), gson.toJson(saved))
        it.write("user-1", fid, VaultDatasets.MEMBERS, "[{\"id\":\"mem-1\",\"display_name\":\"Robert Ellison\",\"is_self\":true}]")
    }

    // TWIN: HubPresentationTests.testScopeDenialSurvivesWindowFailureAndPendingRetry.
    @Test fun scopeDenialSurvivesWindowFailureAndPendingRetry() {
        api.on("$base/hubs/h1", gson.toJson(hub.copy(default_window = HubWindow(preset = "30d"))))
        val v = vault()
        val repo = api.repository(v)
        val raw = repo.rawApi
        val windowFailure = CompletableDeferred<Unit>()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun hubData(familyId: String, memberId: String, body: HubDataRequest): HubDataOut = try {
                raw.hubData(familyId, memberId, body)
            } catch (error: HttpException) {
                if (error.code() == 503) windowFailure.complete(Unit)
                throw error
            }
        })
        compose.renderScreen { HubScreen(repo, session, hub.id) }
        compose.awaitText("My plan")
        compose.waitUntil(5_000) { v.read("user-1", fid, VaultDatasets.hubData(hub.id, "30d")) != null }
        api.on("$base/members/mem-1/hub-data", """{"detail":"denied"}""", statusCode = 403)
        compose.onNodeWithText("90D").performClick()
        compose.awaitText("You don't have access to this.")
        compose.onNodeWithText("My plan").assertDoesNotExist()
        api.on("$base/members/mem-1/hub-data", """{"detail":"unavailable"}""", statusCode = 503)
        compose.onNodeWithText("30D").performClick()
        // Consume the real 503 before replacing the route; the existing denial alone is not readiness.
        compose.awaitUiWithFrames { windowFailure.isCompleted }
        compose.awaitText("You don't have access to this.")
        compose.onNodeWithText("My plan").assertDoesNotExist()
        val before = api.requests.count { it.endsWith("/hub-data") }
        val releaseRecovery = CountDownLatch(1)
        api.onMethodResponse("$base/members/mem-1/hub-data", "POST") {
            check(releaseRecovery.await(30, TimeUnit.SECONDS)) { "Recovery response was not released" }
            MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(saved))
        }
        try {
            compose.runOnIdle { HubsRefresh.bump(HubRefreshKind.DATA) }
            // A request-only predicate cannot flush the snapshot/recomposition that starts the read.
            compose.awaitUiWithFrames { api.requests.count { it.endsWith("/hub-data") } > before }
            compose.onNodeWithText("You don't have access to this.").assertExists()
            compose.onNodeWithText("My plan").assertDoesNotExist()
        } finally {
            releaseRecovery.countDown()
        }
        compose.awaitText("My plan")
        compose.onNodeWithText("You don't have access to this.").assertDoesNotExist()
        api.assertNoUnmatchedRequests()
    }

    // TWIN: Swift HubPresentationTests.testSiblingDraftDenialWithdrawsMountedHub.
    @Test fun siblingDraftDenialWithdrawsMountedHub() {
        api.on("$base/hubs/h1", gson.toJson(hub.copy(default_window = HubWindow(preset = "30d"))))
        val v = vault()
        val repo = api.repository(v)
        compose.renderScreen { HubScreen(repo, session, hub.id) }
        compose.awaitText("My plan")
        compose.waitUntil(5_000) { v.read("user-1", fid, VaultDatasets.hubData(hub.id, "30d")) != null }
        api.on("$base/members/mem-1/hub-data", """{"detail":"denied"}""", statusCode = 403)
        // The tile-sheet preview is a sibling resolver call, not the mounted hub's read.
        val preview = HubDataRequest(tiles = listOf(HubTile("preview", "mood")), window = HubWindow(preset = "90d"))
        runBlocking { assertTrue(runCatching { repo.api.hubData(fid, "mem-1", preview) }.isFailure) }
        compose.awaitText("You don't have access to this.")
        compose.onNodeWithText("My plan").assertDoesNotExist()
        api.on("$base/members/mem-1/hub-data", gson.toJson(saved))
        runBlocking { repo.api.hubData(fid, "mem-1", preview) }
        // A fresh preview cannot revive the parent's withdrawn, pre-denial response.
        compose.onNodeWithText("You don't have access to this.").assertExists()
        compose.onNodeWithText("My plan").assertDoesNotExist()
        compose.runOnIdle { HubsRefresh.bump(HubRefreshKind.DATA) }
        compose.awaitText("My plan")
    }

    // The hub's Share is the canonical DoctorSharingFlow, scoped to this hub and the
    // window the screen shows — a selected 30D window travels as window_days = 30. Held: no mint.
    @Test fun shareFromASelected30DayWindowReviewsThatWindowThroughTheCanonicalFlow() {
        api.on("$base/members", "[{\"id\":\"mem-1\",\"display_name\":\"Robert Ellison\",\"is_self\":true}]")
            .on("$base/hubs/h1/share-preview", """{"blocked":false,"included":["n1"],"dropped":[],"tiles":[]}""")
            .on("$base/members/mem-1/report-links", "[]")
            .onMethod("$base/members/mem-1/report-preview", "POST",
                """{"report":{"member_name":"Robert Ellison","generated_at":"2026-09-28T09:00:00Z","expires_at":"2026-10-12T09:00:00Z","sections":[],"window_days":30},"review_token":"r","review_expires_at":"2026-09-28T09:10:00Z"}""")
        val repo = api.repository()
        compose.renderScreen { HubScreen(repo, session, hub.id) }
        compose.awaitText("My plan")
        compose.onNodeWithText("30D").performClick()
        compose.onNodeWithText(HubCopy.SHARE, substring = false).performClick()
        compose.onAllNodesWithTag("doctor.flow").assertCountEquals(1)
        compose.waitUntil(5_000) { compose.onAllNodes(hasText(DoctorSharingCopy.CONTINUE, substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(DoctorSharingCopy.CONTINUE, substring = false).performClick()
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText(ReportReviewCopy.REVIEW_ACTION) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(ReportReviewCopy.REVIEW_ACTION, substring = false).performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithTag("doctor.renderer-hold").fetchSemanticsNodes().isNotEmpty() }
        val body = com.google.gson.JsonParser.parseString(api.requestBodies.single { (m, p, _) ->
            m == "POST" && p == "$base/members/mem-1/report-preview" }.third).asJsonObject
        Assert.assertEquals(0, body["sections"].asJsonArray.size())
        Assert.assertEquals(0, body["condition_ids"].asJsonArray.size())
        Assert.assertEquals("h1", body["hub_ref"].asString)
        Assert.assertEquals(30, body["window_days"].asInt)
        compose.onNodeWithText(DoctorSharingCopy.CONTINUE_TO_DELIVERY, substring = false).assertIsNotEnabled()
        Assert.assertTrue(api.requests.none { it == "POST $base/members/mem-1/report-links" })
        api.assertNoUnmatchedRequests()
    }

    @Test fun labStatTileKeepsVisibleValueAndTalkBackName() {
        val tile = HubTile("s", "stat", title = "Latest PSA", ref = SeriesRef("lab", "psa"), stat = "latest")
        val result = TileResult(tile_id = "s", kind = "stat", status = "ok", window = savedWindow,
            stat = StatData(stat = "latest", value = 0.004, unit = "ng/mL", n = 5))
        api.on("$base/hubs/h1", gson.toJson(hub.copy(tiles = listOf(tile))))
            .on("$base/members/mem-1/hub-data", gson.toJson(saved.copy(tiles = listOf(result))))
        compose.renderScreen { HubScreen(api.repository(), session, hub.id) }
        compose.awaitText("0.004 ng/mL")
        compose.onNodeWithText("0.004 ng/mL", useUnmergedTree = true).assertExists()
        compose.onNodeWithContentDescription("Latest PSA: 0.004 ng/mL").assertExists()
    }

    @Test fun labCompareTileKeepsVisibleValuesAndTalkBackName() {
        val ref = SeriesRef("lab", "psa")
        val tile = HubTile("c", "compare", refs = listOf(ref), stat = "mean", mode = "previous_period")
        val result = TileResult(tile_id = "c", kind = "compare", status = "ok", window = savedWindow,
            compare = CompareData(stat = "mean", window_a = savedWindow, window_b = savedWindow,
                rows = listOf(CompareRow(ref, "PSA", unit = "ng/mL", a = 0.004, b = 0.002, a_n = 5, b_n = 5))))
        api.on("$base/hubs/h1", gson.toJson(hub.copy(tiles = listOf(tile))))
            .on("$base/members/mem-1/hub-data", gson.toJson(saved.copy(tiles = listOf(result))))
        compose.renderScreen { HubScreen(api.repository(), session, hub.id) }
        compose.awaitText("0.004 ng/mL · n = 5")
        compose.onNodeWithText("0.004 ng/mL · n = 5", useUnmergedTree = true).assertExists()
        compose.onNodeWithText("0.002 ng/mL · n = 5", useUnmergedTree = true).assertExists()
        compose.onNodeWithContentDescription("PSA: before 0.004 ng/mL · n = 5, after 0.002 ng/mL · n = 5").assertExists()
    }

    @Test fun staleRevertSendsGuardShowsMessageAndReloadsDeleteWithoutLeaving() {
        val restorable = hub.copy(customized = true, template_key = "asthma", template_restorable = true)
        val message = "This hub can no longer go back to its template. You can delete it instead."
        api.on("$base/hubs/h1", gson.toJson(restorable))
            .onMethod("$base/hubs/h1", "DELETE",
                """{"detail":{"code":"hub_not_restorable","message":"$message"}}""", statusCode = 409)
        var backs = 0
        compose.renderScreen { HubScreen(api.repository(), session, hub.id, onBack = { backs++ }) }
        compose.awaitText("My plan")
        api.on("$base/hubs/h1", gson.toJson(restorable.copy(template_restorable = false)))
        compose.onNodeWithContentDescription("More actions for My hub").performClick()
        compose.onNodeWithText(HubCopy.REVERT_TO_TEMPLATE).performClick()
        compose.awaitText(message)
        compose.onNodeWithText("My plan").assertExists()
        compose.onNodeWithContentDescription("More actions for My hub").performClick()
        // The 409's reload lands off the UI thread; the open menu updates when it does.
        compose.awaitText(HubCopy.DELETE_HUB)
        compose.onNodeWithText(HubCopy.REVERT_TO_TEMPLATE).assertDoesNotExist()
        Assert.assertEquals(0, backs)
        Assert.assertTrue(api.requestUrls.any { it.contains("revert=true") })
        Assert.assertTrue(api.requests.count { it == "GET $base/hubs/h1" } >= 2)
        api.assertNoUnmatchedRequests()
    }

    @Test fun savedViewShowsActualDatesAndCannotSelectAnotherWindowOffline() {
        val repo = api.repository(vault())
        OfflineState.markOffline(System.currentTimeMillis())
        compose.renderScreen { HubScreen(repo, session, hub.id) }
        compose.awaitText("Saved view:")
        compose.onNodeWithText("Saved view: ${fmtDate("2025-09-28")}–${fmtDate("2026-09-27")}", substring = true).assertExists()
        compose.onNodeWithText("7D").assertDoesNotExist()
        compose.onNodeWithText(HubCopy.CUSTOMIZE).assertIsNotEnabled()
        Assert.assertTrue(api.requests.isEmpty())
    }

    @Test fun absentBuilderFlagLeavesViewingAvailableButHidesCustomize() {
        compose.renderScreen { HubScreen(api.repository(), testSession(), hub.id) }
        compose.awaitText("My plan")
        compose.onNodeWithText(HubCopy.CUSTOMIZE).assertDoesNotExist()
    }

    @Test fun completedResolverSnapshotMissingANewerTileShowsUnavailable() {
        val chart = HubTile("new-chart", "chart", ref = SeriesRef("measurement", "weight"))
        api.on("$base/hubs/h1", gson.toJson(hub.copy(tiles = hub.tiles + chart)))
        val repo = api.repository()
        compose.renderScreen { HubScreen(repo, session, hub.id) }
        compose.awaitText("This tile couldn't be loaded.")
        compose.onNodeWithText("My plan").assertExists()
        compose.awaitNoLoader()
        api.assertNoUnmatchedRequests()
    }

    @Test fun goingOfflineDisablesTheDraftGridAndRetainsTheDraftForReconnect() {
        val repo = api.repository()
        compose.renderScreen { HubScreen(repo, session, hub.id) }
        compose.awaitText("My plan")
        compose.onNodeWithText(HubCopy.CUSTOMIZE).performScrollTo().performClick()
        compose.onNode(hasText(HubCopy.HUB_NAME) and hasSetTextAction()).performTextReplacement("Unsaved name")
        compose.onNodeWithContentDescription("Tile options: Note").assertExists()
        compose.runOnIdle { OfflineState.markOffline(System.currentTimeMillis()) }
        compose.onNodeWithText(HubCopy.HUB_NAME).assertIsNotEnabled()
        compose.onNodeWithContentDescription("Tile options: Note").assertDoesNotExist()
        compose.onNodeWithText(HubCopy.ADD_TILE).assertIsNotEnabled()
        compose.onNodeWithText(HubCopy.START_FROM_TEMPLATE).assertIsNotEnabled()
        compose.onNodeWithText(HubCopy.SAVE).assertIsNotEnabled()
        compose.onNodeWithText("My plan").assertExists()
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNode(hasText(HubCopy.HUB_NAME) and hasSetTextAction()).assertTextContains("Unsaved name").assertIsEnabled()
        compose.onNodeWithContentDescription("Tile options: Note").assertExists()
        Assert.assertTrue(api.requests.none { it.startsWith("PUT ") || it.startsWith("DELETE ") })
        api.assertNoUnmatchedRequests()
    }

    // TWIN: web HubPage/HubEditor.test.tsx ↔ iOS HubPresentationTests.swift.
    @Test fun capabilityLossDisablesAnOpenDraftAndSubmitsNoWrites() {
        val current = mutableStateOf(session)
        val repo = api.repository()
        api.on("$base/hubs/h1", gson.toJson(hub.copy(default_window = HubWindow(start = "2026-10-01", end = "2026-10-16"))))
            .on("$base/members/mem-1", """{"id":"mem-1","display_name":"Maya Ellison","is_self":true}""")
            .on("$base/members/mem-1/hub-data", gson.toJson(saved.copy(
                window = ResolvedWindow("2026-10-01T00:00:00Z", "2026-10-16T23:59:59Z"), generated_at = "2026-10-16T12:00:00Z")))
        compose.renderScreen { HubScreen(repo, current.value, hub.id) }
        compose.awaitText("My plan")
        compose.onNodeWithText(HubCopy.CUSTOMIZE).performScrollTo().performClick()
        val title = hasText(HubCopy.HUB_NAME) and hasSetTextAction()
        compose.onNode(title).performTextReplacement("Unsaved name")
        for (denied in listOf(session.copy(role = "viewer"), session.copy(featureFlags = session.featureFlags + ("hub_builder" to false)),
            session.copy(me = session.me.copy(hidden_features = listOf("hub_builder"))))) {
            compose.runOnIdle { current.value = denied }
            // Capability loss disables the field without mutating the draft.
            // Disabled Material fields no longer expose SetText; locate their retained label/value.
            compose.onNode(hasText(HubCopy.HUB_NAME) and hasText("Unsaved name")).assertIsNotEnabled()
            compose.onNodeWithText(HubCopy.SAVE).assertIsNotEnabled()
                .performSemanticsAction(SemanticsActions.OnClick) { it() }
            compose.onNodeWithText(HubCopy.ADD_TILE).assertIsNotEnabled()
            compose.onNodeWithText(HubCopy.START_FROM_TEMPLATE).assertIsNotEnabled()
                .performSemanticsAction(SemanticsActions.OnClick) { it() }
            compose.onNodeWithContentDescription("Tile options: Note").assertDoesNotExist()
            compose.onNodeWithText(HubCopy.CANCEL).assertIsEnabled()
            compose.waitForIdle()
            Assert.assertFalse(api.requests.any { it.startsWith("PUT ") || it.startsWith("DELETE ") || it.endsWith("/hub-templates") })
            compose.runOnIdle { current.value = session }
            compose.onNode(title).assertTextContains("Unsaved name").assertIsEnabled()
            compose.onNodeWithText(HubCopy.SAVE).assertIsEnabled()
        }
        api.onMethod("$base/hubs/h1", "PUT", gson.toJson(hub.copy(title = "Unsaved name")))
        compose.onNodeWithText(HubCopy.SAVE).performScrollTo().performClick()
        compose.waitUntil(20_000) { api.requests.count { it == "PUT $base/hubs/h1" } == 1 }
        val update = gson.fromJson(api.requestBodies.first { it.first == "PUT" }.third, HubUpdate::class.java)
        Assert.assertEquals("Unsaved name", update.title)
        Assert.assertEquals(3, update.version)
        api.assertNoUnmatchedRequests()
    }

    @Test fun capabilityLossConcealsAnOpenTemplatePickerAndKeepsTheDraft() {
        api.on("$base/hub-templates", """[{"key":"asthma","label":"Asthma","title":"Asthma","tiles":[]}]""")
            .on("$base/hubs/h1", gson.toJson(hub.copy(default_window = HubWindow(start = "2026-10-01", end = "2026-10-16"))))
            .on("$base/members/mem-1", """{"id":"mem-1","display_name":"Maya Ellison","is_self":true}""")
            .on("$base/members/mem-1/hub-data", gson.toJson(saved.copy(
                window = ResolvedWindow("2026-10-01T00:00:00Z", "2026-10-16T23:59:59Z"), generated_at = "2026-10-16T12:00:00Z")))
        val current = mutableStateOf(session)
        val repo = api.repository()
        compose.renderScreen { HubScreen(repo, current.value, hub.id) }
        compose.awaitText("My plan")
        compose.onNodeWithText(HubCopy.CUSTOMIZE).performScrollTo().performClick()
        compose.onNode(hasText(HubCopy.HUB_NAME) and hasSetTextAction()).performTextReplacement("Unsaved name")
        compose.onNodeWithText(HubCopy.START_FROM_TEMPLATE).performScrollTo().performClick()
        compose.awaitText("Asthma")
        val reads = api.requests.count { it.endsWith("/hub-templates") }
        compose.runOnIdle { current.value = session.copy(role = "viewer") }
        compose.onNodeWithText("Asthma").assertDoesNotExist()
        compose.onNodeWithText(HubCopy.SAVE).assertIsNotEnabled()
        Assert.assertEquals(reads, api.requests.count { it.endsWith("/hub-templates") })
        Assert.assertFalse(api.requests.any { it.startsWith("PUT ") || it.startsWith("DELETE ") })
        compose.runOnIdle { current.value = session }
        compose.awaitText("Asthma")
        compose.onAllNodesWithText(HubCopy.CANCEL).filter(hasClickAction()).onLast().performClick()
        compose.onNode(hasText(HubCopy.HUB_NAME) and hasSetTextAction()).assertTextContains("Unsaved name").assertIsEnabled()
        api.assertNoUnmatchedRequests()
    }

    @Test fun anOpenTileSheetDisablesItsFieldsAndConfirmationWhenGoingOffline() {
        api.on("$base/members/mem-1/hub-series", "[]")
        val repo = api.repository()
        compose.renderScreen { HubScreen(repo, session, hub.id) }
        compose.awaitText("My plan")
        compose.onNodeWithText(HubCopy.CUSTOMIZE).performScrollTo().performClick()
        compose.onNodeWithContentDescription("Tile options: Note").performScrollTo().performClick()
        compose.onNodeWithText(HubCopy.EDIT_TILE).performClick()
        val noteField = hasText("Note") and hasSetTextAction()
        compose.onNode(noteField).performScrollTo().performTextReplacement("Unsaved note")
        compose.onNodeWithContentDescription("Give this tile its own window").performScrollTo().performClick()
        compose.onNodeWithText(HubCopy.DONE).performScrollTo().assertIsEnabled()
        compose.runOnIdle { OfflineState.markOffline(System.currentTimeMillis()) }
        compose.onNode(hasText("Note") and hasText("Unsaved note")).assertIsNotEnabled()
        compose.onNodeWithText("Title (optional)").assertIsNotEnabled()
        compose.onNodeWithText(HubCopy.DONE).assertIsNotEnabled()
        compose.onNodeWithContentDescription("Give this tile its own window").assertIsNotEnabled()
        compose.onNodeWithText("30 days").assertExists()
        compose.onNodeWithText("30D").assertDoesNotExist()
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNode(noteField).assertTextContains("Unsaved note").assertIsEnabled()
        compose.onNodeWithContentDescription("Give this tile its own window").assertIsOn()
        compose.onNodeWithText(HubCopy.DONE).performScrollTo().performClick()
        compose.awaitText("Unsaved note")
        Assert.assertTrue(api.requests.none { it.startsWith("PUT ") || it.startsWith("DELETE ") })
        api.assertNoUnmatchedRequests()
    }

    @Test fun goingOfflineDismissesAnOpenComparisonDatePickerAndRetainsItsDates() {
        val before = HubWindow(start = "2026-01-01", end = "2026-01-14")
        val after = HubWindow(start = "2026-02-01", end = "2026-02-14")
        val comparison = HubTile("compare", "compare", title = "Custom comparison",
            refs = listOf(SeriesRef("measurement", "weight")), mode = "custom", a = before, b = after)
        api.on("$base/hubs/h1", gson.toJson(hub.copy(tiles = listOf(comparison))))
            .on("$base/members/mem-1/hub-series", "[]")
        val repo = api.repository()
        val seriesStarted = CompletableDeferred<Unit>()
        val releaseSeries = CompletableDeferred<Unit>()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun hubSeries(familyId: String, memberId: String): List<HubSeriesOut> {
                seriesStarted.complete(Unit)
                releaseSeries.await()
                return raw.hubSeries(familyId, memberId)
            }
        })
        compose.renderScreen { HubScreen(repo, session, hub.id) }
        compose.awaitText("Custom comparison")
        compose.onNodeWithText(HubCopy.CUSTOMIZE).performScrollTo().performClick()
        compose.onNodeWithContentDescription("Tile options: Custom comparison").performScrollTo().performClick()
        compose.onNodeWithText(HubCopy.EDIT_TILE).performClick()
        compose.waitUntil(20_000) { seriesStarted.isCompleted }
        compose.onNodeWithText(HubCopy.LOADING_CHOICES).assertExists()
        compose.onAllNodesWithContentDescription("From picker").assertCountEquals(0)
        compose.runOnIdle { releaseSeries.complete(Unit) }
        // The hub mounts the form only after its series read succeeds, including an empty list.
        compose.waitUntil(20_000) {
            compose.onAllNodesWithContentDescription("From picker").fetchSemanticsNodes().size == 2
        }
        compose.onAllNodesWithContentDescription("From picker")[0].performScrollTo().performClick()
        compose.onNodeWithText("OK").assertExists()
        compose.runOnIdle { OfflineState.markOffline(System.currentTimeMillis()) }
        compose.onNodeWithText("OK").assertDoesNotExist()
        compose.onAllNodesWithContentDescription("From picker")[0].assertIsNotEnabled()
        for (date in listOf(before.start, before.end, after.start, after.end)) {
            compose.onNodeWithText(fmtDate(date)).assertExists()
        }
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onAllNodesWithContentDescription("From picker")[0].assertIsEnabled()
        for (date in listOf(before.start, before.end, after.start, after.end)) {
            compose.onNodeWithText(fmtDate(date)).assertExists()
        }
        Assert.assertTrue(api.requests.none { it.startsWith("PUT ") || it.startsWith("DELETE ") })
        api.assertNoUnmatchedRequests()
    }

    @Test fun openKindAndTemplatePickersCannotMutateOffline() {
        api.on("$base/hubs/h1", gson.toJson(hub.copy(tiles = listOf(hub.tiles.single().copy(title = "Plan note")))))
            .on("$base/members/mem-1/hub-series", "[]")
            .on("$base/hub-templates", gson.toJson(listOf(HubTemplateOut("blank", "Empty template", "Empty", emptyList()))))
        val repo = api.repository()
        compose.renderScreen { HubScreen(repo, session, hub.id) }
        compose.awaitText("My plan")
        compose.onNodeWithText(HubCopy.CUSTOMIZE).performScrollTo().performClick()
        compose.onNodeWithText(HubCopy.ADD_TILE).performScrollTo().performClick()
        compose.onNode(hasText("Note") and hasClickAction()).performScrollTo().assertExists()
        compose.runOnIdle { OfflineState.markOffline(System.currentTimeMillis()) }
        compose.onNode(hasText("Note") and hasClickAction()).assertDoesNotExist()
        compose.onNodeWithText("Note").performScrollTo().performClick()
        compose.onNode(hasText("Title (optional)") and hasSetTextAction()).assertDoesNotExist()
        // The sheet can always be dismissed, even while its kind choices are read-only.
        compose.onNodeWithContentDescription("Drag handle")
            .performSemanticsAction(SemanticsActions.Dismiss)
        compose.runOnIdle { OfflineState.markOnline() }
        compose.onNodeWithText(HubCopy.START_FROM_TEMPLATE).performScrollTo().performClick()
        compose.awaitText("Empty template")
        compose.onNode(hasText("Empty template") and hasClickAction()).assertExists()
        compose.runOnIdle { OfflineState.markOffline(System.currentTimeMillis()) }
        // "Disabled/offline creation must not mount a writable dialog."
        compose.onNodeWithText("Empty template").assertDoesNotExist()
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.onNodeWithText(HubCopy.SAVE).assertIsNotEnabled()
        compose.runOnIdle { OfflineState.markOnline() }
        compose.awaitText("Empty template")
        compose.onNode(hasText(HubCopy.CANCEL) and hasAnyAncestor(isDialog())).performClick()
        compose.onNodeWithText("My plan").assertExists()
        Assert.assertTrue(api.requests.none { it.startsWith("PUT ") || it.startsWith("DELETE ") })
        api.assertNoUnmatchedRequests()
    }

    @Test fun resolverTimezoneDrivesCompareAdherenceAndMedicationDayRequests() {
        val previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        try {
            val window = ResolvedWindow("2025-12-31T23:00:00Z", "2026-01-31T22:59:59.999999Z")
            val ref = SeriesRef(domain = "measurement", key = "blood_glucose")
            val chart = HubTile("chart", "chart", ref = ref, regimen = true)
            val compare = HubTile("compare", "compare")
            val adherence = HubTile("adherence", "adherence")
            val series = SeriesData(series = listOf(SeriesPayload(ref, "Blood glucose", unit = "mmol/L", grain = "day",
                points = listOf(SeriesPoint("2026-01-01T12:00:00Z", 6.0), SeriesPoint("2026-01-02T12:00:00Z", 6.5)))))
            val medication = SupplementOut("s1", "mem-1", name = "My medication", kind = "medication", frequency = "daily", started_on = "2026-01-01")
            val data = HubDataOut(window, "Europe/Zurich", "2026-02-01T12:00:00Z", listOf(
                TileResult(chart.id, chart.kind, "ok", window = window, series = series),
                TileResult(compare.id, compare.kind, "ok", window = window, compare = CompareData("mean", window, window,
                    rows = listOf(CompareRow(ref, "Blood glucose", a = 6.0, a_n = 31, b = 6.5, b_n = 31)))),
                TileResult(adherence.id, adherence.kind, "ok", window = window, supplements = listOf(medication), intakes = emptyList()),
            ))
            api.on("$base/hubs/h1", gson.toJson(hub.copy(tiles = listOf(chart, compare, adherence))))
                .on("$base/members/mem-1/hub-data", gson.toJson(data))
                .on("$base/supplements", "[]").on("$base/supplement-intakes", "[]")
                .on("$base/doses", "[]").on("$base/episodes", "[]")
            val repo = api.repository()
            compose.renderScreen { HubScreen(repo, session, hub.id) }
            compose.awaitText("Before · ${fmtShortDate("2026-01-01")}–${fmtShortDate("2026-01-31")}")
            // Civil dates use account formatting; the resolver zone still chooses the day cells.
            // A past daily dose day without an intake is incomplete under the shared heatmap rule.
            compose.onNodeWithContentDescription("${fmtDate("2026-01-01")} — 0 taken · 1 expected", substring = true).assertExists()
            compose.onNodeWithContentDescription("${fmtDate("2026-01-31")} — 0 taken · 1 expected", substring = true).assertExists()
            compose.onNode(hasContentDescription("${fmtDate("2025-12-31")} —", substring = true)).assertDoesNotExist()
            compose.onNode(hasContentDescription("${fmtDate("2026-02-01")} —", substring = true)).assertDoesNotExist()
            compose.waitUntil(20_000) { api.requestUrls.any { it.contains("/supplement-intakes?") &&
                it.contains("start=2026-01-01") && it.contains("end=2026-01-31") } }
            api.assertNoUnmatchedRequests()
        } finally {
            DateFormatPrefs.timeZone = previousZone
        }
    }

    @Test fun conflictRecoveryNeverSubstitutesAVaultedOldVersion() = runBlocking {
        api.onMethod("$base/hubs/h1", "PUT", "{\"detail\":\"hub_version_conflict\"}", statusCode = 409)
            .onMethod("$base/hubs/h1", "GET", "Down", statusCode = 503)
        val repo = api.repository(vault())
        Assert.assertEquals(HubSaveResult.Offline, repo.saveHub(fid, hub.id, draftFrom(hub).toUpdate()))
    }

    @Test fun historicalGlucoseUsesItsAlreadyFetchedWindow() {
        val points = listOf(MeasurementOut("r1", "mem-1", "blood_glucose", unit = "mmol/L",
            measured_at = "2020-01-02T12:00:00Z", value = 6.0,
            canonical_value = 6.0, canonical_unit = "mmol/L", canonical_status = "ready", canonical_version = 1))
        compose.renderScreen { GlucoseAnalyticsCard(points, "mmol/L", controlledWindow = TimeRangeSel("custom", "2020-01-01", "2020-01-03")) }
        compose.awaitText("% of time in range")
        compose.onNodeWithText("No readings in this range.").assertDoesNotExist()
    }

    @Test fun coldOfflineTriggerPanelKeepsTheAttackCaptureAffordance() {
        val v = vault()
        val triggersHub = hub.copy(tiles = listOf(HubTile("t1", "triggers", pack = "pots")))
        v.write("user-1", fid, VaultDatasets.hubLayout(hub.id), gson.toJson(triggersHub))
        v.write("user-1", fid, VaultDatasets.CONDITION_PACK_CATALOG,
            "{\"packs\":[{\"key\":\"pots\",\"label\":\"POTS\",\"symptom_kinds\":[\"pots_flare\"],\"checkin_fields\":[]}]}")
        v.write("user-1", fid, VaultDatasets.EVENTS, "[]")
        v.write("user-1", fid, VaultDatasets.DAILY_CHECKINS, "[]")
        v.write("user-1", fid, VaultDatasets.EPISODES, "[]")
        OfflineState.markOffline(System.currentTimeMillis())
        compose.renderScreen { HubScreen(api.repository(v), session, hub.id) }
        compose.awaitText("Log pots flare")
        compose.onNodeWithText("Log pots flare").assertIsEnabled()
        Assert.assertTrue(api.requests.isEmpty())
    }
    @Test fun sampledOfflineGlucoseCannotBecomeClinicalAnalytics() {
        val v = vault()
        v.write("user-1", fid, VaultDatasets.MEASUREMENTS,
            gson.toJson(listOf(MeasurementOut("r1", "mem-1", "blood_glucose", unit = "mmol/L",
                measured_at = "2026-09-27T12:00:00Z", value = 6.0))))
        OfflineState.markOffline(System.currentTimeMillis())
        val ctx = HubTileContext(api.repository(v), session, fid, "mem-1", null, TimeRangeSel("14d"), "UTC")
        compose.renderScreen { HubGlucosePanel(ctx) }
        compose.awaitText("Individual glucose analytics need a connection.")
        compose.onNodeWithText("% of time in range", substring = true).assertDoesNotExist()
        Assert.assertTrue(api.requests.isEmpty())
    }

    @Test fun aUsAccountsGlucoseTileReadsInMgPerDl() {
        val rows = (0 until 5).map {
            canonicalReadingFixture(MeasurementOut("g$it", "mem-1", "blood_glucose", unit = "mg/dL", source = "manual",
                measured_at = java.time.Instant.now().minus(java.time.Duration.ofHours(it + 1L)).toString(), value = 180.0))
        }
        api.on("$base/measurements", gson.toJson(rows))
        val us = session.copy(me = session.me.copy(country = "US"))
        val ctx = HubTileContext(api.repository(), us, fid, "mem-1", null, TimeRangeSel("14d"), "UTC")
        compose.renderScreen { HubGlucosePanel(ctx) }
        compose.awaitText("180.0 mg/dL")
        compose.onNodeWithText("Target (70–180)").assertExists()
        compose.onNodeWithText("Very high (>250)").assertExists()
        compose.onNodeWithText("7.6%").assertExists() // 3.31 + 0.02392 × 180
        compose.onNodeWithText("mmol/L", substring = true).assertDoesNotExist()
        // Five readings on one day are no daily pattern.
        compose.onNodeWithText(AGP_NOT_ENOUGH).assertExists()
    }

    // TWIN: iOS HubGlucosePanel. A hub answer without a usable zone reads in the account zone —
    // an invalid name used to throw from ZoneId.of inside composition.
    @Test fun glucosePanelWithoutAUsableHubZoneReadsInTheAccountZone() {
        val saved = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "Asia/Kathmandu"
            api.on("$base/measurements", "[]")
            val ctx = HubTileContext(api.repository(), session, fid, "mem-1", null, TimeRangeSel("14d"), "Not/AZone")
            compose.renderScreen { HubGlucosePanel(ctx) }
            compose.awaitText("No glucose readings in this window yet.")
            val sent = api.requestUrls.map { it.toHttpUrl() }.last { it.encodedPath.endsWith("/measurements") }
            Assert.assertEquals("Asia/Kathmandu", sent.queryParameter("tz"))
            Assert.assertTrue(sent.queryParameter("start")!!.endsWith("T18:15:00Z"))
        } finally { DateFormatPrefs.timeZone = saved }
    }

    @Test fun aDataRefreshReloadsAMountedTriggerPanel() {
        fun analysis(count: Int) = """{"pack":"pots","status":"locked","attacks_logged":$count,"attacks_needed":8,"window_days":180,"findings":[]}"""
        api.on("$base/condition-pack-catalog", """{"packs":[]}""")
            .on("$base/daily-checkins", "[]")
            .on("$base/events", "[]")
            .on("$base/members/mem-1/trigger-analysis", analysis(0))
        val repo = api.repository()
        compose.renderScreen {
            ScreenColumn("Hub") {
                TriggersPanel(repo, testSession().copy(role = "viewer"), fid, "mem-1", packKey = "pots", recordId = null, openCheckin = false)
            }
        }
        compose.awaitText("You've logged 0.")
        api.on("$base/members/mem-1/trigger-analysis", analysis(1))
        compose.runOnIdle { HubsRefresh.bump(HubRefreshKind.DATA) }
        compose.awaitText("You've logged 1.")
        Assert.assertEquals(2, api.requests.count { it == "GET $base/members/mem-1/trigger-analysis" })
        api.assertNoUnmatchedRequests()
    }

    @Test fun legacyConditionLinksCanResolveBeyondTheFirstRecordPage() {
        val records = (0 until 500).map { RecordOut("r$it", "mem-1", "condition", occurred_on = "2020-01-01", title = "Condition $it") }
        val target = RecordOut("old-record", "mem-1", "condition", occurred_on = "2020-01-01", title = "My condition")
        api.onQuery("$base/records", mapOf("offset" to "0"), gson.toJson(records))
            .onQuery("$base/records", mapOf("offset" to "499"), gson.toJson(listOf(records.last(), target)))
            .on("$base/members/mem-1/hubs", gson.toJson(listOf(HubSummaryOut("h1", "mem-1", record_id = target.id, title = "My hub", inherited_private = false))))
        val repo = api.repository()
        var opened: String? = null
        compose.renderScreen { ConditionHubRedirect(repo, session, target.id) { opened = it } }
        compose.waitUntil(20_000) { opened == "h1" }
        Assert.assertTrue(api.requestUrls.any { it.contains("offset=499") })
        api.assertNoUnmatchedRequests()
    }

    @Test fun medicalHistoryHubLinkOpensTheServerIdThroughTheRealShell() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/notifications", "[]").on("support/tickets", "[]").on("$base/usage", "{}")
            .on("$base/records", """[{"id":"asthma-record","member_id":"mem-1","record_type":"condition","title":"Asthma"}]""")
            .on("$base/members/mem-1/hubs", gson.toJson(listOf(HubSummaryOut(hub.id, "mem-1", record_id = "asthma-record", title = hub.title, inherited_private = false))))
            .on("$base/events", "[]").on("$base/lab-panels", "[]").on("$base/immunizations", "[]").on("$base/episodes", "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false, initialDestination = "medical-history/mem-1")
        }
        compose.awaitText("Asthma")
        compose.onNodeWithText("Asthma", substring = false).performScrollTo().performClick()
        compose.awaitText("Open My hub →")
        compose.onNodeWithText("Open My hub →").performScrollTo().performClick()
        compose.awaitText("My plan")
        Assert.assertTrue(api.requests.any { it == "GET $base/hubs/h1" })
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") || it == "POST $base/members/mem-1/hub-data" })
        api.assertNoUnmatchedRequests()
    }

    private fun openHubThroughShell(role: String) {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""")
            .on("$base/members/mem-1/hubs", gson.toJson(listOf(HubSummaryOut(hub.id, hub.member_id, title = hub.title, tile_count = 1, inherited_private = false))))
            .on("$base/notifications", "[]")
            .on("support/tickets", "[]")
            .on("$base/usage", "{}")
            .on("$base/records", "[]")
        val flags = HIDEABLE_FEATURES.associate { it.key to false } + mapOf("condition_hubs" to true, "hub_builder" to true)
        val current = session.copy(role = role, featureFlags = flags)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(current), foregroundServices = false, initialDestination = RECORDS_ROUTE)
        }
        compose.awaitText("Condition hubs")
        compose.onNode(hasText("Condition hubs", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("My hub")
        if (role == "viewer") compose.onNodeWithText(HubCopy.NEW_HUB).assertDoesNotExist()
        else compose.onNodeWithText(HubCopy.NEW_HUB).assertIsEnabled()
        compose.onNode(hasText("My hub", substring = false) and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("My plan")
        compose.awaitText("Robert Ellison")
        Assert.assertEquals(RECORDS_ROUTE, tabOwning(Dest.Hub.route))
        Assert.assertFalse(showsShellPersonChip(Dest.Hub.route, RECORDS_ROUTE))
        Assert.assertTrue(api.requests.any { it == "GET $base/members/mem-1/hubs" })
        Assert.assertTrue(api.requests.none { it.startsWith("PUT ") || it.startsWith("DELETE ") || it == "POST $base/members/mem-1/hubs" })
        api.assertNoUnmatchedRequests()
    }

    @Test fun ownerOpensServerHubForSelectedPersonFromTheRealRecordsMenu() {
        openHubThroughShell("owner")
        compose.onNodeWithText(HubCopy.CUSTOMIZE).assertIsEnabled()
    }

    @Test fun viewerOpensTheSameServerHubWithItsWriteControlsHidden() {
        openHubThroughShell("viewer")
        compose.onNodeWithText(HubCopy.CUSTOMIZE).assertDoesNotExist()
        compose.onNodeWithText(HubCopy.SHARE).assertDoesNotExist()
    }

}
