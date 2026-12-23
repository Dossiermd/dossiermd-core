package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import com.dossiermd.ui.theme.DossierMDTheme
import androidx.compose.runtime.CompositionLocalProvider
import com.dossiermd.data.ApiService
import com.dossiermd.data.ApiTokenOut
import com.dossiermd.data.ApiUsageOut
import com.dossiermd.ui.theme.ThemeMode
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.atomic.AtomicInteger

// TWIN: web DeveloperPage.test.tsx ↔ Swift ApiKeysUsageRefreshTests deferred reads.
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ApiKeysUsageRefreshTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val release = CompletableDeferred<Unit>()
    private val path = "me/api-tokens"
    private val usagePath = "$path/key-1/usage"
    private val unused = """[{"id":"key-1","name":"Usage fixture","family_id":"fam-1","scopes":[],"last_four":"1234","created_at":"2026-10-24T12:00:00Z"}]"""
    private val used get() = unused.replace("\"created_at\":", "\"last_used_at\":\"2026-10-25T12:00:00Z\",\"created_at\":")
    @Before fun setup() {
        api = FakeApi().strict().on(path, unused).on(usagePath,
            """{"key_id":"key-1","points":[{"day":"2026-10-25","requests":1,"errors":0}]}""")
    }
    @After fun teardown() { release.complete(Unit); try { api.assertNoUnmatchedRequests() } finally { api.stop() } }

    @Test fun summaryLiteralsMatchWebAndSwift() {
        assertEquals("No requests yet", apiUsageSummary(0, 0))
        assertEquals("1 request in the last 30 days", apiUsageSummary(1, 0))
        assertEquals("42 requests in the last 30 days · 2 errors", apiUsageSummary(42, 2))
        assertEquals("2 requests in the last 30 days · 1 error", apiUsageSummary(2, 1))
        assertEquals(30_000L, API_USAGE_REFRESH_MS)
        assertEquals("Refreshes every 30 seconds while open. Last-used times are rounded to the latest recorded use and can lag activity by up to a minute.", API_USAGE_NOTE)
    }
    private fun openUsage() {
        compose.awaitText("Usage fixture")
        compose.onNodeWithText("Usage fixture", substring = false).performClick()
        compose.onAllNodesWithText("Usage fixture", substring = false).onLast().performClick()
        compose.awaitText("1 request in the last 30 days")
    }
    private fun counts() = listOf(path, usagePath).map { p -> api.requests.count { it == "GET $p" } }
    private fun captureRefresh(name: String, width: Int = 390, theme: ThemeMode = ThemeMode.LIGHT, font: Float = 1f, contrast: Boolean = false) {
        val repo = api.repository()
        compose.renderScreen(widthDp = width, heightDp = 1200, theme = theme, fontScale = font) {
            DossierMDTheme(mode = theme, highContrast = contrast) { StandaloneApiKeysScreen(repo, testSession()) }
        }
        openUsage()
        api.on(path, used)
        compose.onNodeWithText("Refresh usage", substring = false).performClick()
        compose.waitUntil(5_000) { counts().all { it >= 2 } }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Never used", substring = true).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("1 request in the last 30 days").assertExists()
        compose.capture(name)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun refreshPhone() = captureRefresh("api-keys-usage-refresh-phone")
    @Test fun refreshTabletDark() = captureRefresh("api-keys-usage-refresh-tablet-dark", 840, ThemeMode.DARK)
    @Test fun refreshHighContrastLarge() = captureRefresh("api-keys-usage-refresh-high-contrast-large", font = 2f, contrast = true)

    @Test fun initialFailureIsNotZeroAndRetryThenFailedRefreshRetainsTheSummary() {
        api.on(usagePath, "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen { StandaloneApiKeysScreen(repo, testSession()) }
        compose.awaitText("Usage fixture")
        compose.onNodeWithText("Usage fixture").performClick()
        compose.onAllNodesWithText("Usage fixture").onLast().performClick()
        compose.awaitText("Couldn't load usage.")
        compose.onNodeWithText("No requests yet").assertDoesNotExist()
        api.on(usagePath, """{"key_id":"key-1","points":[{"day":"2026-10-25","requests":1,"errors":0}]}""")
        compose.onNodeWithText("Retry usage").performClick()
        compose.awaitText("1 request in the last 30 days")
        // Refresh does nothing while a read is still on its way.
        compose.settleFakeApi()
        api.on(usagePath, "{}", statusCode = 503)
        compose.onNodeWithText("Refresh usage").performClick()
        compose.awaitText("Couldn't refresh usage. Showing the last successful usage.")
        compose.onNodeWithText("1 request in the last 30 days").assertExists()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun newlyOpenedKeyLoadsWhileAnotherKeysUsageIsPending() {
        val second = unused.replace("key-1", "key-2").replace("Usage fixture", "Second key")
        api.on(path, "[${unused.removeSurrounding("[", "]")},${second.removeSurrounding("[", "]")}]")
        api.on("$path/key-2/usage", """{"key_id":"key-2","points":[{"day":"2026-10-25","requests":2,"errors":0}]}""")
        val entered = CompletableDeferred<Unit>()
        val returned = CompletableDeferred<Unit>()
        val base = api.service()
        val service = object : ApiService by base {
            override suspend fun apiTokenUsage(tokenId: String, days: Int): ApiUsageOut {
                val result = base.apiTokenUsage(tokenId, days)
                if (tokenId == "key-1") {
                    entered.complete(Unit)
                    withContext(NonCancellable) { release.await() }
                    returned.complete(Unit)
                }
                return result
            }
        }
        val repo = api.repository().also { it.rebindApi(service) }
        compose.renderScreen(widthDp = 840, heightDp = 1200) { StandaloneApiKeysScreen(repo, testSession()) }
        compose.awaitText("Usage fixture")
        compose.onNode(hasText("Usage fixture") and isSelectable()).performClick()
        compose.onAllNodesWithText("Usage fixture", substring = false).onLast().performClick()
        compose.waitUntil(5_000) { entered.isCompleted }
        compose.onNode(hasText("Second key") and isSelectable()).performClick()
        compose.onAllNodesWithText("Second key", substring = false).onLast().performClick()
        compose.awaitText("2 requests in the last 30 days")
        assertFalse(release.isCompleted)
        release.complete(Unit)
        compose.waitUntil(5_000) { returned.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText("2 requests in the last 30 days").assertExists()
        compose.onNodeWithText("1 request in the last 30 days").assertDoesNotExist()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun postCreateRefreshReplacesAPendingPreCreateList() {
        val second = unused.replace("key-1", "key-2").replace("Usage fixture", "Second key")
        val created = second.removeSurrounding("[", "]").replace("\"last_four\":", "\"token\":\"dmk_shown_once_1234\",\"last_four\":")
        api.on("$path/scopes", "[]").on("auth/2fa/status", """{"enabled":false}""")
            .onMethod(path, "POST", created, statusCode = 201)
        val entered = CompletableDeferred<Unit>()
        val returned = CompletableDeferred<Unit>()
        val base = api.service()
        val listCalls = AtomicInteger()
        val service = object : ApiService by base {
            override suspend fun apiTokens(): List<ApiTokenOut> {
                val result = base.apiTokens()
                if (listCalls.incrementAndGet() == 2) {
                    entered.complete(Unit)
                    withContext(NonCancellable) { release.await() }
                    returned.complete(Unit)
                }
                return result
            }
        }
        val repo = api.repository().also { it.rebindApi(service) }
        compose.renderScreen(heightDp = 1200) { StandaloneApiKeysScreen(repo, testSession()) }
        compose.awaitText("Usage fixture")
        compose.onNodeWithText("Refresh usage", substring = false).performClick()
        compose.waitUntil(5_000) { entered.isCompleted }
        compose.onNodeWithText("Create API key", substring = false).performClick()
        compose.awaitText("Current password")
        compose.onNodeWithText("Name", substring = false).performTextInput("Second key")
        compose.onNodeWithText("Current password", substring = false).performScrollTo().performTextInput("current-password")
        api.on(path, "[${unused.removeSurrounding("[", "]")},${second.removeSurrounding("[", "]")}]")
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText("Create key", substring = false) and isEnabled()).fetchSemanticsNodes().size == 1
        }
        compose.onNodeWithText("Create key", substring = false).assertIsEnabled().performClick()
        compose.awaitText("dmk_shown_once_1234")
        compose.waitUntil(5_000) { listCalls.get() == 3 }
        release.complete(Unit)
        compose.waitUntil(5_000) { returned.isCompleted }
        compose.onNodeWithText("Done — I've saved it", substring = false).performClick()
        compose.awaitText("Second key")
        compose.onNodeWithText("Usage fixture", substring = false).assertExists()
        assertEquals(1, api.requests.count { it == "POST $path" })
        assertFalse(api.requests.any { it.startsWith("DELETE ") || it.endsWith("/usage") })
    }

    @Test fun pollingStopsOnCollapseHiddenAndDisposalAndResumesImmediately() {
        val owner = object : LifecycleOwner {
            val registry = LifecycleRegistry.createUnsafe(this).apply { currentState = Lifecycle.State.RESUMED }
            override val lifecycle: Lifecycle get() = registry
        }
        var mounted by mutableStateOf(true)
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalLifecycleOwner provides owner) {
                if (mounted) StandaloneApiKeysScreen(repo, testSession())
            }
        }
        openUsage()
        compose.mainClock.autoAdvance = false
        // Restart the visible clock at a known frame, then settle the real HTTP reads.
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.CREATED }
        compose.mainClock.advanceTimeByFrame()
        api.on(path, used)
        // Anchor before the resume event starts the delay; its first frame is part of 30 s.
        val pollStartedAt = compose.mainClock.currentTime
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
        compose.mainClock.advanceTimeByFrame()
        compose.waitUntil(5_000) {
            compose.mainClock.advanceTimeByFrame()
            counts().all { it >= 2 } && compose.onAllNodesWithText("Never used", substring = true).fetchSemanticsNodes().isEmpty()
        }
        val before = counts()
        api.on(usagePath, """{"key_id":"key-1","points":[{"day":"2026-10-25","requests":2,"errors":0}]}""")
        compose.mainClock.advanceTimeBy(pollStartedAt + 29_999 - compose.mainClock.currentTime, ignoreFrameDuration = true)
        assertEquals(before, counts())
        compose.mainClock.advanceTimeBy(1, ignoreFrameDuration = true)
        compose.waitUntil(5_000) {
            compose.mainClock.advanceTimeByFrame()
            compose.onAllNodesWithText("2 requests in the last 30 days").fetchSemanticsNodes().isNotEmpty()
        }
        assertEquals(before.map { it + 1 }, counts())
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.CREATED }
        val hidden = counts()
        compose.mainClock.advanceTimeBy(60_000)
        assertEquals(hidden, counts())
        compose.runOnIdle { owner.registry.currentState = Lifecycle.State.RESUMED }
        compose.mainClock.advanceTimeByFrame()
        compose.waitUntil(5_000) {
            compose.mainClock.advanceTimeByFrame()
            counts() == hidden.map { it + 1 }
        }
        compose.onAllNodesWithText("Usage fixture", substring = false).onLast().performClick()
        compose.mainClock.advanceTimeByFrame()
        val collapsed = counts()
        compose.mainClock.advanceTimeBy(60_000)
        assertEquals(collapsed, counts())
        compose.runOnIdle { mounted = false }
        compose.mainClock.advanceTimeBy(60_000)
        assertEquals(collapsed, counts())
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun hideAndResumeBeforeRecompositionDiscardTheOldPollingDeadline() {
        val owner = object : LifecycleOwner {
            val registry = LifecycleRegistry.createUnsafe(this).apply { currentState = Lifecycle.State.RESUMED }
            override val lifecycle: Lifecycle get() = registry
        }
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalLifecycleOwner provides owner) {
                StandaloneApiKeysScreen(repo, testSession())
            }
        }
        openUsage()
        compose.mainClock.autoAdvance = false
        compose.mainClock.advanceTimeBy(10_000)
        val resumedAt = compose.mainClock.currentTime
        compose.runOnIdle {
            // Both events can arrive before Compose applies either visibility state.
            owner.registry.currentState = Lifecycle.State.CREATED
            owner.registry.currentState = Lifecycle.State.RESUMED
        }
        compose.waitUntil(5_000) {
            compose.mainClock.advanceTimeByFrame()
            counts() == listOf(2, 2)
        }
        compose.mainClock.advanceTimeBy(resumedAt + 29_999 - compose.mainClock.currentTime, ignoreFrameDuration = true)
        assertEquals(listOf(2, 2), counts())
        compose.mainClock.advanceTimeBy(1, ignoreFrameDuration = true)
        compose.waitUntil(5_000) {
            compose.mainClock.advanceTimeByFrame()
            counts() == listOf(3, 3)
        }
        // Collapse one millisecond before the next tick, with no composition frame to
        // deliver an effect-based expansion callback before the old delay expires.
        compose.mainClock.advanceTimeBy(resumedAt + 59_999 - compose.mainClock.currentTime, ignoreFrameDuration = true)
        compose.onAllNodesWithText("Usage fixture", substring = false).onLast().performClick()
        compose.mainClock.advanceTimeBy(1, ignoreFrameDuration = true)
        compose.mainClock.advanceTimeBy(60_000)
        assertEquals(listOf(3, 3), counts())
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun lateNonCancellableUsageCannotPublishAfterOwnerChanges() {
        val entered = CompletableDeferred<Unit>()
        val base = api.service()
        val service = object : ApiService by base {
            override suspend fun apiTokenUsage(tokenId: String, days: Int): ApiUsageOut {
                val result = base.apiTokenUsage(tokenId, days)
                entered.complete(Unit)
                withContext(NonCancellable) { release.await() }
                return result
            }
        }
        val repo = api.repository().also { it.rebindApi(service) }
        var session by mutableStateOf(testSession())
        compose.renderScreen { StandaloneApiKeysScreen(repo, session) }
        compose.awaitText("Usage fixture")
        compose.onNodeWithText("Usage fixture").performClick()
        compose.onAllNodesWithText("Usage fixture").onLast().performClick()
        compose.waitUntil(5_000) { entered.isCompleted }
        compose.runOnIdle { session = session.copy(me = session.me.copy(id = "other-login"), role = "viewer") }
        release.complete(Unit)
        compose.waitForIdle()
        compose.onNodeWithText("1 request in the last 30 days").assertDoesNotExist()
    }
}
