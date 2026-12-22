package com.dossiermd.ui

import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import android.content.pm.ShortcutManager
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.RecordOut
import com.google.gson.Gson
import java.time.LocalDate
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HubShortcutSurfacesTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"
    private val asthma = RecordOut("a", "mem-1", "condition", title = "My asthma", exclude_from_processing = true)
    @Before fun setup() {
        HubShortcutFavorites.clear()
        OfflineState.markOnline(); ActivePerson.memberId = "mem-1"
        api = FakeApi().onHubRecordsJson( gson.toJson(listOf(asthma)))
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("$base/usage", "{}")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    @Test fun hubsRowStarPatchesWithoutOpeningTheRow() {
        val session = mutableStateOf(testSession(role = "viewer"))
        api.onMethod("me", "PATCH", gson.toJson(session.value.me.copy(favorite_hubs = listOf("a"))))
        val repo = api.repository()
        val opened = mutableListOf<String>()
        compose.renderScreen {
            CompositionLocalProvider(LocalHubProfileUpdated provides { me -> session.value = session.value.copy(me = me) }) {
                HubsScreen(repo, session.value, onOpenHub = { opened += it })
            }
        }
        compose.awaitText("My asthma")
        compose.onNodeWithContentDescription("Add to shortcuts").performClick()
        compose.waitUntil(20_000) { session.value.me.favorite_hubs == listOf("a") }
        compose.onNodeWithContentDescription("Remove from shortcuts").assertExists()
        Assert.assertTrue(opened.isEmpty())
        Assert.assertEquals("{\"favorite_hubs\":[\"a\"]}", api.requestBodies.single { it.first == "PATCH" }.third)
        compose.onNodeWithText("My asthma").performClick()
        Assert.assertEquals(listOf("a"), opened)
    }

    @Test fun todayKeepsPrivatePinsInAppAndOpensTheExistingConditionRoute() {
        val session = testSession(role = "viewer").let { it.copy(me = it.me.copy(favorite_hubs = listOf("gone", "a"))) }
        val repo = api.repository()
        val vm = compose.loggedInTestViewModel(repo, session)
        val opened = mutableListOf<String>()
        compose.renderScreen(heightDp = 1500) {
            TodayScreen(vm, session, LocalDate.of(2026, 10, 1), onOpen = { opened += it },
                onQuickLog = { _, _ -> }, onLogReading = {})
        }
        compose.awaitText("My asthma")
        compose.onNodeWithText("My asthma").performClick()
        Assert.assertEquals(listOf("hubs/a"), opened)
    }

    @Test fun todayOpensARedirectedVirtualPinThroughTheRealShell() {
        val flags = HIDEABLE_FEATURES.associate { it.key to false } + mapOf("condition_hubs" to true)
        val session = testSession(role = "viewer").let {
            it.copy(me = it.me.copy(favorite_hubs = listOf("r:a:0")), featureFlags = flags)
        }
        val current = com.dossiermd.data.HubSummaryOut("uuid", "mem-1", record_id = "a", title = "Current hub", tile_count = 1, inherited_private = false)
        val redirected = com.dossiermd.data.HubOut("uuid", "mem-1", record_id = "a", title = "Current hub", tile_count = 1,
            default_window = com.dossiermd.data.HubWindow(preset = "90d"),
            tiles = listOf(com.dossiermd.data.HubTile("n1", "note", text = "Redirected hub plan")), inherited_private = false)
        val window = com.dossiermd.data.ResolvedWindow("2026-07-03T00:00:00Z", "2026-10-01T23:59:59Z")
        val data = com.dossiermd.data.HubDataOut(window, "UTC", "2026-10-01T12:00:00Z", emptyList())
        api.on("$base/members/mem-1/hubs", gson.toJson(listOf(current)))
            .on("$base/hubs/r:a:0", gson.toJson(redirected))
            .on("$base/hubs/uuid", gson.toJson(redirected))
            .on("$base/members/mem-1/hub-data", gson.toJson(data))
            .on("$base/members/mem-1", """{"id":"mem-1","display_name":"Maya Ellison","is_self":true}""")
            .on("$base/notifications", "[]").on("support/tickets", "[]").on("$base/events", "[]")
        val repo = api.repository()
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.renderScreen(heightDp = 1500) {
            MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false,
                initialDestination = Dest.Home.route, homeToday = { LocalDate.of(2026, 10, 1) })
        }
        compose.awaitText("Current hub")
        compose.onNodeWithText("Current hub").performScrollTo().performClick()
        compose.awaitText("Redirected hub plan")
        compose.awaitText("Maya Ellison")
        Assert.assertTrue(api.requests.any { it == "GET $base/hubs/uuid" })
        Assert.assertTrue(api.requests.all { it.startsWith("GET ") || it == "POST $base/members/mem-1/hub-data" })
    }

    @Test fun todayHidesAnEmptyShortcutCardEvenWhenTheCardIsPinned() {
        val session = testSession(role = "viewer").let { it.copy(me = it.me.copy(favorite_hubs = listOf("gone"))) }
        val repo = api.repository()
        val vm = compose.loggedInTestViewModel(repo, session)
        runBlocking { repo.tokens.setTodayPrefsRaw(session.me.id, TodayPrefs(pinned = setOf("shortcuts")).encode()) }
        compose.renderScreen(heightDp = 1500) {
            TodayScreen(vm, session, LocalDate.of(2026, 10, 1), onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {})
        }
        compose.waitUntil(20_000) { api.requests.any { it == "GET $base/members/mem-1/hubs" } }
        compose.onAllNodes(hasText("Shortcuts", ignoreCase = true)).assertCountEquals(0)
        compose.onNodeWithText("My asthma").assertDoesNotExist()
    }

    @Test fun keepingAnExistingPinPrivateRemovesItsLauncherLabelOnTheRecordsSignal() {
        val session = testSession().let { it.copy(me = it.me.copy(favorite_hubs = listOf("a"))) }
        val context = RuntimeEnvironment.getApplication()
        val manager = context.getSystemService(ShortcutManager::class.java)
        api.onHubRecordsJson( gson.toJson(listOf(asthma.copy(exclude_from_processing = false))))
        val repo = api.repository()
        compose.renderScreen { HubShortcutSync(repo, session) }
        compose.waitUntil(20_000) { manager.dynamicShortcuts.size == 1 }
        api.onHubRecordsJson( gson.toJson(listOf(asthma)))
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitForIdle()
        // rebuild() clears BEFORE it re-reads, so "empty" alone can be seen ahead of the second read.
        compose.waitUntil(20_000) {
            api.requests.count { it.endsWith("/records") } == 2 && manager.dynamicShortcuts.isEmpty()
        }
        compose.waitForIdle()
        Assert.assertTrue(manager.dynamicShortcuts.isEmpty())
        Assert.assertEquals(2, api.requests.count { it.endsWith("/records") })
    }

    @Test fun todayDropsADeletedPinAfterTheRecordsSignal() {
        val session = testSession(role = "viewer").let { it.copy(me = it.me.copy(favorite_hubs = listOf("a"))) }
        val repo = api.repository()
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.renderScreen(heightDp = 1500) {
            TodayScreen(vm, session, LocalDate.of(2026, 10, 1), onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {})
        }
        compose.awaitText("My asthma")
        api.onHubRecordsJson( "[]")
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntil(20_000) { compose.onAllNodesWithText("My asthma").fetchSemanticsNodes().isEmpty() }
        compose.onAllNodes(hasText("Shortcuts", ignoreCase = true)).assertCountEquals(0)
    }
}
