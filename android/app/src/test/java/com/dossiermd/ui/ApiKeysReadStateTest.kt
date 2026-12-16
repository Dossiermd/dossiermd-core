package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.ApiTokenOut
import com.dossiermd.ui.theme.Motion
import kotlinx.coroutines.CompletableDeferred
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ApiKeysReadStateTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val apis = mutableListOf<FakeApi>()
    private val path = "me/api-tokens"
    private val populated =
        """[{"id":"key-loading","name":"Delayed private key","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"9012","created_at":"2026-09-01"}]"""

    @Before fun setup() {
        api = newApi()
    }

    @After fun teardown() {
        try {
            apis.forEach { it.assertNoUnmatchedRequests() }
        } finally {
            apis.asReversed().forEach { runCatching { it.stop() } }
        }
    }

    @Test fun delayedReadUsesShapedSkeletonWithoutSpinner() {
        api.on(path, populated, bodyDelayMs = 2_500)

        compose.renderScreen { StandaloneApiKeysScreen(api.repository(), testSession()) }
        compose.waitUntil(5_000) { api.requests.contains("GET $path") }

        compose.onNodeWithText("API keys", substring = false).assertExists()
        compose.onNodeWithText("Keys for scripts and integrations you run yourself.", substring = false)
            .assertExists()
        compose.onNodeWithContentDescription("Loading API keys").assertExists()
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)
        compose.onNodeWithText("Delayed private key", substring = false).assertDoesNotExist()

        compose.awaitText("Delayed private key")
    }

    @Test fun failedReadIsDistinctAndOneRetryCanResolveToEmpty() {
        api.on(path, "{}", statusCode = 503)

        compose.renderScreen { StandaloneApiKeysScreen(api.repository(), testSession()) }
        compose.awaitText("Could not load API keys")

        compose.onNodeWithText(
            "The API key list is unavailable right now. No keys were created or revoked.",
            substring = false,
        ).assertExists()
        compose.onNodeWithText("HTTP 503", substring = true).assertExists()
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        compose.onNodeWithText("You have no API keys.", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Create one only if a script or app asks for one.", substring = false).assertDoesNotExist()
        assertReads(1)

        api.on(path, "[]")
        compose.onNodeWithText("Try again", substring = false).performClick()

        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create one only if a script or app asks for one.", substring = false)
            .assertExists()
        compose.onNodeWithText("Create API key", substring = false).assertExists()
        compose.onNodeWithText("Could not load API keys", substring = false).assertDoesNotExist()
        assertReads(2)
    }

    @Test fun loadedSemanticsLeadTheOutgoingSkeletonUntilThe120msEndpoint() {
        assertEquals(120, Motion.SKELETON_MS)
        val responseReady = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val repo = api.on(path, populated).repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun apiTokens(): List<ApiTokenOut> {
                val rows = raw.apiTokens()
                responseReady.complete(Unit)
                release.await()
                return rows
            }
        })

        compose.renderScreen { StandaloneApiKeysScreen(repo, testSession()) }
        compose.waitUntil(5_000) { responseReady.isCompleted }
        val skeleton = compose.onNodeWithContentDescription("Loading API keys")
        skeleton.assertExists()

        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { release.complete(Unit) }
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()

            compose.onNodeWithText("Delayed private key", substring = false).assertExists()
            skeleton.assertExists()

            // The response frame above installs the target. This frame samples the transition
            // at playtime zero, establishing the start of the 120 ms duration.
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            val transitionStartedAt = compose.mainClock.currentTime

            compose.mainClock.advanceTimeBy(
                (Motion.SKELETON_MS - 1).toLong(),
                ignoreFrameDuration = true,
            )
            compose.waitForIdle()
            assertEquals(transitionStartedAt + Motion.SKELETON_MS - 1, compose.mainClock.currentTime)
            compose.onNodeWithText("Delayed private key", substring = false).assertExists()
            skeleton.assertExists()

            // Compose's test frame clock samples every 16 ms: after the 112 ms sample, one
            // rendered frame crosses the 120 ms endpoint and observes disposal at 128 ms.
            compose.mainClock.advanceTimeBy(1)
            compose.waitForIdle()
            skeleton.assertDoesNotExist()
            compose.onNodeWithText("Delayed private key", substring = false).assertExists()
        } finally {
            release.complete(Unit)
            compose.mainClock.autoAdvance = true
        }
        assertReads(1)
    }

    @Test fun repositoryAccountFamilyAndEditabilityChangesHardCutAllPriorState() {
        val repositoryKey = tokenList("key-repository", "Repository private key", "1101", FAMILY_ID)
        api.on(path, repositoryKey)
            .on("me/api-tokens/key-repository/usage", usage("key-repository", 91, 7))
            .onMethod("me/api-tokens/key-repository", "DELETE", "{}", statusCode = 503)
        var repo by mutableStateOf(api.repository())
        var session by mutableStateOf(testSession(role = "owner"))

        compose.renderScreen { StandaloneApiKeysScreen(repo, session) }
        compose.awaitText("Repository private key")
        openUsage("Repository private key", "91 requests in the last 30 days · 7 errors")
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Revoke key", substring = false).performClick()
        compose.awaitText("Could not revoke the key. Try again.")

        val nextApi = newApi()
        val accountKey = tokenList("key-account", "Account replacement key", "2202", FAMILY_ID)
        nextApi.on(path, accountKey, bodyDelayMs = IDENTITY_DELAY_MS)
            .on("me/api-tokens/key-account/usage", usage("key-account", 82, 6))
        val nextRepo = nextApi.repository()
        assertHardCut(
            "Repository private key",
            "91 requests in the last 30 days · 7 errors",
            "Revoke “Repository private key”?",
            "Could not revoke the key. Try again.",
        ) { repo = nextRepo }
        compose.awaitText("Account replacement key")

        compose.onNodeWithText("Account replacement key", substring = false).performClick()
        compose.onNodeWithText("Revoke", substring = false).performClick()
        nextApi.onMethod("me/api-tokens/key-account", "DELETE", "", statusCode = 204)
            .on(path, accountKey)
        compose.onNodeWithText("Revoke key", substring = false).performClick()
        compose.awaitText("Its access has ended.")
        compose.awaitText("No active keys")
        compose.waitUntil(5_000) { nextApi.requests.count { it == "GET $path" } >= 2 }

        val nextAccountKey = tokenList("key-next-account", "New account key", "3303", FAMILY_ID)
        nextApi.on(path, nextAccountKey, bodyDelayMs = IDENTITY_DELAY_MS)
        assertHardCut(
            "Account replacement key",
            "Its access has ended.",
            "Key revoked",
            "Revoked keys (1)",
        ) { session = session.copy(me = session.me.copy(id = "user-2")) }
        compose.awaitText("New account key")

        nextApi.on("me/api-tokens/key-next-account/usage", usage("key-next-account", 73, 5))
        openUsage("New account key", "73 requests in the last 30 days · 5 errors")
        val familyKey = tokenList("key-family", "New family key", "4404", "fam-2")
        nextApi.on(path, familyKey, bodyDelayMs = IDENTITY_DELAY_MS)
        assertHardCut(
            "New account key",
            "73 requests in the last 30 days · 5 errors",
        ) { session = session.copy(activeFamilyId = "fam-2") }
        compose.awaitText("New family key")

        nextApi.on("me/api-tokens/key-family/usage", usage("key-family", 64, 4))
        openUsage("New family key", "64 requests in the last 30 days · 4 errors")
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Revoke “New family key”?", substring = false).assertExists()
        val viewOnlyKey = tokenList("key-viewer", "View-only scope key", "5505", "fam-2")
        nextApi.on(path, viewOnlyKey, bodyDelayMs = IDENTITY_DELAY_MS)
        assertHardCut(
            "New family key",
            "64 requests in the last 30 days · 4 errors",
            "Revoke “New family key”?",
        ) { session = session.copy(role = "viewer") }
        compose.awaitText("View-only scope key")
    }

    @Test fun retainedDataIsClearedBy401WithoutRetryResurrection() {
        authorizationFailureClearsProtectedState(401)
    }

    @Test fun retainedDataIsClearedBy403WithoutRetryResurrection() {
        authorizationFailureClearsProtectedState(403)
    }

    @Test fun usage401HardCutsProtectedStateAndRetriesCleanlyWithTheSameIds() {
        usageAuthorizationFailureClearsProtectedState(401)
    }

    @Test fun usage403HardCutsProtectedStateAndRetriesCleanlyWithTheSameIds() {
        usageAuthorizationFailureClearsProtectedState(403)
    }

    @Test fun revoke401HardCutsProtectedStateAndRetriesCleanlyWithTheSameIds() {
        revokeAuthorizationFailureClearsProtectedState(401)
    }

    @Test fun revoke403HardCutsProtectedStateAndRetriesCleanlyWithTheSameIds() {
        revokeAuthorizationFailureClearsProtectedState(403)
    }

    private fun authorizationFailureClearsProtectedState(statusCode: Int) {
        val list = "[" +
            token("key-receipt", "Acknowledged revoke key", "6606", FAMILY_ID) + "," +
            token("key-protected", "Protected detail key", "7707", FAMILY_ID) +
            "]"
        val replacement = tokenList(
            "key-authorized-again",
            "Fresh authorized key $statusCode",
            "8808",
            FAMILY_ID,
        )
        api.on(path, list)
            .on("me/api-tokens/key-protected/usage", usage("key-protected", 55, 3))
            .onMethod("me/api-tokens/key-receipt", "DELETE", "", statusCode = 204)

        compose.renderScreen { StandaloneApiKeysScreen(api.repository(), testSession(role = "owner")) }
        compose.awaitText("Acknowledged revoke key")
        compose.onNodeWithText("Acknowledged revoke key", substring = false).performClick()
        compose.onNodeWithText("Revoke", substring = false).performClick()
        api.on(path, "{}", statusCode = 503)
        compose.onNodeWithText("Revoke key", substring = false).performClick()

        compose.awaitText("API keys last updated")
        compose.onNodeWithText("Protected detail key", substring = false).assertExists()
        compose.onNodeWithText("Its access has ended.", substring = true).assertExists()
        openUsage("Protected detail key", "55 requests in the last 30 days · 3 errors")
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Revoke “Protected detail key”?", substring = false).assertExists()

        api.on(path, "{}", statusCode = statusCode)
        compose.onNodeWithText("Retry", substring = false)
            .performSemanticsAction(SemanticsActions.OnClick)
        compose.awaitText("Could not load API keys")

        assertGone(
            "Acknowledged revoke key",
            "Protected detail key",
            "55 requests in the last 30 days · 3 errors",
            "Revoke “Protected detail key”?",
            "Its access has ended.",
            "API keys last updated",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)

        api.on(path, replacement)
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText("Fresh authorized key $statusCode")
        assertGone(
            "Protected detail key",
            "55 requests in the last 30 days · 3 errors",
            "Revoke “Protected detail key”?",
            "Its access has ended.",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals(4, api.requests.count { it == "GET $path" })
    }

    private fun usageAuthorizationFailureClearsProtectedState(statusCode: Int) {
        val receiptName = "Usage receipt key $statusCode"
        val protectedName = "Usage protected key $statusCode"
        val list = "[" +
            token("key-usage-receipt", receiptName, "410$statusCode", FAMILY_ID) + "," +
            token("key-usage-protected", protectedName, "420$statusCode", FAMILY_ID) +
            "]"
        api.on(path, list)
            .onMethod("me/api-tokens/key-usage-receipt", "DELETE", "", statusCode = 204)

        compose.renderScreen { StandaloneApiKeysScreen(api.repository(), testSession(role = "owner")) }
        compose.awaitText(receiptName)
        acknowledgeRevoke(receiptName)
        compose.awaitText("Its access has ended.")
        compose.waitUntil(5_000) { api.requests.count { it == "GET $path" } >= 2 }

        compose.onNodeWithText(protectedName, substring = false).performClick()
        api.on("me/api-tokens/key-usage-protected/usage", "{}", statusCode = statusCode)
        compose.onAllNodesWithText(protectedName, substring = false).onLast().performClick()

        assertAuthorizationHardCut(
            receiptName,
            protectedName,
            "Key details",
            "Its access has ended.",
            "Couldn't load usage.",
        )

        retryAuthorizationWithSameList(list, receiptName, protectedName)
        assertEquals(3, api.requests.count { it == "GET $path" })
        assertEquals(1, api.requests.count { it == "GET me/api-tokens/key-usage-protected/usage" })
        assertEmptyDeleteBodies()
    }

    private fun revokeAuthorizationFailureClearsProtectedState(statusCode: Int) {
        val receiptName = "Revoke receipt key $statusCode"
        val protectedName = "Revoke protected key $statusCode"
        val usageLine = "47 requests in the last 30 days · 2 errors"
        val list = "[" +
            token("key-revoke-receipt", receiptName, "510$statusCode", FAMILY_ID) + "," +
            token("key-revoke-protected", protectedName, "520$statusCode", FAMILY_ID) +
            "]"
        api.on(path, list)
            .onMethod("me/api-tokens/key-revoke-receipt", "DELETE", "", statusCode = 204)
            .on("me/api-tokens/key-revoke-protected/usage", usage("key-revoke-protected", 47, 2))

        compose.renderScreen { StandaloneApiKeysScreen(api.repository(), testSession(role = "owner")) }
        compose.awaitText(receiptName)
        acknowledgeRevoke(receiptName)
        compose.awaitText("Its access has ended.")
        compose.waitUntil(5_000) { api.requests.count { it == "GET $path" } >= 2 }

        openUsage(protectedName, usageLine)
        api.onMethod(
            "me/api-tokens/key-revoke-protected",
            "DELETE",
            "{}",
            statusCode = statusCode,
        )
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Revoke key", substring = false).performClick()

        assertAuthorizationHardCut(
            receiptName,
            protectedName,
            "Key details",
            usageLine,
            "Revoke “$protectedName”?",
            "Its access has ended.",
            "Could not revoke the key. Try again.",
        )

        retryAuthorizationWithSameList(list, receiptName, protectedName)
        assertEquals(3, api.requests.count { it == "GET $path" })
        assertEquals(1, api.requests.count { it == "DELETE me/api-tokens/key-revoke-protected" })
        assertEmptyDeleteBodies()
    }

    private fun acknowledgeRevoke(name: String) {
        compose.onNodeWithText(name, substring = false).performClick()
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Revoke key", substring = false).performClick()
    }

    private fun assertAuthorizationHardCut(vararg protectedText: String) {
        compose.awaitText("Could not load API keys")
        assertGone(*protectedText)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
    }

    private fun retryAuthorizationWithSameList(list: String, receiptName: String, protectedName: String) {
        api.on(path, list)
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(protectedName)
        compose.onNodeWithText(receiptName, substring = false).assertExists()
        assertGone(
            "Could not load API keys",
            "Key details",
            "Key revoked",
            "Its access has ended.",
            "Revoked keys",
            "Could not revoke the key. Try again.",
            "Couldn't load usage.",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    private fun assertEmptyDeleteBodies() {
        api.requestBodies.filter { it.first == "DELETE" }.forEach { (_, _, body) ->
            assertEquals("", body)
        }
    }

    private fun openUsage(name: String, expectedUsage: String) {
        compose.onNodeWithText(name, substring = false).performClick()
        compose.onAllNodesWithText(name, substring = false).onLast().performClick()
        compose.awaitText(expectedUsage)
    }

    private fun assertHardCut(vararg priorText: String, mutate: () -> Unit) {
        compose.runOnIdle(mutate)
        assertGone(*priorText)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithContentDescription("Loading API keys").assertExists()
    }

    private fun assertGone(vararg text: String) {
        text.forEach { value ->
            compose.onAllNodesWithText(value, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun tokenList(id: String, name: String, lastFour: String, familyId: String) =
        "[${token(id, name, lastFour, familyId)}]"

    private fun token(id: String, name: String, lastFour: String, familyId: String) =
        """{"id":"$id","name":"$name","family_id":"$familyId","scopes":["measurements:read"],"read_only":true,"last_four":"$lastFour","token":null,"expires_at":null,"revoked_at":null,"last_used_at":"2026-09-08T10:00:00Z","created_at":"2026-09-01T09:00:00Z"}"""

    private fun usage(id: String, requests: Int, errors: Int) =
        """{"key_id":"$id","points":[{"day":"2026-09-08","requests":$requests,"errors":$errors}]}"""

    private fun assertReads(count: Int) {
        assertEquals(List(count) { "GET $path" }, api.requests.toList())
    }

    private companion object {
        const val IDENTITY_DELAY_MS = 1_500L
    }
}
