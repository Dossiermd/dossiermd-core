package com.dossiermd.ui

import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.ApiUsageOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.theme.DossierMDTheme
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ApiKeysAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val gates = mutableListOf<Gate>()

    @Before
    fun setup() {
        api = FakeApi().strict().on(PATH, BOTH_KEYS)
    }

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
        }
    }

    @Test
    fun at839UsesTheExclusiveRealDetailAndBackReturnsToTheListBeforeTheShell() {
        lateinit var activity: ComponentActivity
        var atApiKeys by mutableStateOf(true)
        api.on(usagePath(FIRST_ID), usage(FIRST_ID, 31, 2))
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atApiKeys) { atApiKeys = false }
            if (atApiKeys) {
                StandaloneApiKeysScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text("Outside API keys")
            }
        }
        compose.awaitText(FIRST_NAME)

        compose.onNodeWithText(FIRST_NAME, substring = false).performClick()
        compose.onNodeWithText(SECOND_NAME, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Key details", ignoreCase = true).assertExists()
        compose.onNodeWithText("dmk_…1111", substring = true).assertExists()
        compose.onNodeWithText("Revoke", substring = false).assertExists()
        compose.onAllNodesWithText(FIRST_NAME, substring = false).onLast().performClick()
        compose.awaitText("31 requests in the last 30 days · 2 errors")

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(SECOND_NAME, substring = false).assertExists()
        compose.onNodeWithText("Key details", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText("Outside API keys", substring = false).assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Outside API keys", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at839RevokedExclusiveDetailNamesItsRevokedStateAndCannotRevokeAgain() {
        api.on(PATH, REVOKED_KEY)
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            StandaloneApiKeysScreen(repo, testSession())
        }
        compose.awaitText("Revoked keys (1)")

        compose.onNodeWithText("Revoked keys (1)", substring = false).performClick()
        compose.onNodeWithText(REVOKED_NAME, substring = false).performClick()

        compose.onNodeWithText("Key details", ignoreCase = true).assertExists()
        compose.onNodeWithText("Revoked", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Revoke", substring = false).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun at840KeepsTheListReplacesTheRealDetailAndBackLeavesTheDestination() {
        lateinit var activity: ComponentActivity
        var atApiKeys by mutableStateOf(true)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atApiKeys) { atApiKeys = false }
            if (atApiKeys) {
                StandaloneApiKeysScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text("Outside API keys")
            }
        }
        compose.awaitText(SECOND_NAME)

        compose.onNodeWithText(FIRST_NAME, substring = false).performClick()
        compose.onNodeWithText(SECOND_NAME, substring = false).assertExists()
        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(SECOND_NAME) and isSelectable()).assertIsNotSelected()
        val listLeft = compose.onNode(hasText(FIRST_NAME) and isSelectable())
            .fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText("dmk_…1111", substring = true)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("key detail must be right of the retained list", detailLeft > listLeft)
        compose.onNodeWithText("Key details", ignoreCase = true).assertExists()
        compose.onNodeWithText("Revoke", substring = false).assertExists()

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_NAME) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("dmk_…1111", substring = true).assertDoesNotExist()
        compose.onNodeWithText("dmk_…2222", substring = true).assertExists()
        compose.onNodeWithText(FIRST_NAME, substring = false).assertExists()
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Outside API keys", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RestoresAStableSelectedKey() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { StandaloneApiKeysScreen(repo, testSession()) }
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.onNodeWithText("dmk_…2222", substring = true).assertExists()
        val readsBeforeRestore = listReads()
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            listReads() > readsBeforeRestore && compose.countOf("dmk_…2222") > 0
        }
        compose.onNodeWithText(FIRST_NAME, substring = false).assertExists()
        compose.onNode(hasText(SECOND_NAME) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("Key details", ignoreCase = true).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840CollapsingRevokedRowsClearsTheirSelectionAndDetail() {
        api.on(PATH, REVOKED_KEY)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            StandaloneApiKeysScreen(repo, testSession())
        }
        compose.awaitText("Revoked keys (1)")

        compose.onNodeWithText("Revoked keys (1)", substring = false).performClick()
        compose.onNode(hasText(REVOKED_NAME) and isSelectable()).performClick()
        compose.onNode(hasText(REVOKED_NAME) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("dmk_…9999", substring = true).assertExists()

        compose.onNodeWithText("Hide revoked keys", substring = false).performClick()

        compose.onNodeWithText("Key details", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText("dmk_…9999", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Select an API key", substring = false).assertExists()
        compose.onNodeWithText("Revoked keys (1)", substring = false).performClick()
        compose.onNode(hasText(REVOKED_NAME) and isSelectable()).assertIsNotSelected()
        assertOnlyGets()
    }

    @Test
    fun at840RestorationDoesNotRestoreARevokedDetailBehindCollapsedRows() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        api.on(PATH, REVOKED_KEY)
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { StandaloneApiKeysScreen(repo, testSession()) }
        }
        compose.awaitText("Revoked keys (1)")

        compose.onNodeWithText("Revoked keys (1)", substring = false).performClick()
        compose.onNode(hasText(REVOKED_NAME) and isSelectable()).performClick()
        compose.onNode(hasText(REVOKED_NAME) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("dmk_…9999", substring = true).assertExists()
        val readsBeforeRestore = listReads()
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            listReads() > readsBeforeRestore && compose.countOf("Revoked keys (1)") > 0
        }
        compose.onNodeWithText("Hide revoked keys", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Key details", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText("dmk_…9999", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Select an API key", substring = false).assertExists()
        compose.onNodeWithText("Revoked keys (1)", substring = false).performClick()
        compose.onNode(hasText(REVOKED_NAME) and isSelectable()).assertIsNotSelected()
        assertOnlyGets()
    }

    @Test
    fun at840RestorationRejectsASelectedIdMissingFromTheCurrentList() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { StandaloneApiKeysScreen(repo, testSession()) }
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.onNodeWithText("dmk_…2222", substring = true).assertExists()
        val readsBeforeRestore = listReads()
        api.on(PATH, FIRST_KEY)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            listReads() > readsBeforeRestore &&
                compose.onAllNodes(hasText(FIRST_NAME) and isSelectable())
                    .fetchSemanticsNodes().size == 1 &&
                compose.countOf(SECOND_NAME) == 0 &&
                compose.countOf("Select an API key") == 1
        }
        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("dmk_…2222", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Key details", ignoreCase = true).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun accountAndRoleChangesHardCutBothPanesDialogsAndLateUsage() {
        val controls = Controls()
        val lateUsage = gate(nonCancellable = true)
        controls.usage = lateUsage
        api.on(usagePath(SECOND_ID), usage(SECOND_ID, 77, 4))
        val repo = repository(api, controls)
        var session by mutableStateOf(testSession(role = "owner"))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            StandaloneApiKeysScreen(repo, session)
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.onAllNodesWithText(SECOND_NAME, substring = false).onLast().performClick()
        await(lateUsage)
        api.on(PATH, ACCOUNT_KEY, bodyDelayMs = IDENTITY_DELAY_MS)
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "user-2"))
        }
        assertGone(FIRST_NAME, SECOND_NAME, "dmk_…2222", "Key details")
        compose.onNodeWithContentDescription("Loading API keys").assertExists()

        lateUsage.open()
        compose.waitUntil(5_000) { lateUsage.exited.isCompleted }
        assertGone("77 requests in the last 30 days", SECOND_NAME, "dmk_…2222")
        compose.awaitText(ACCOUNT_NAME)

        compose.onNode(hasText(ACCOUNT_NAME) and isSelectable()).performClick()
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Revoke “$ACCOUNT_NAME”?", substring = false).assertExists()
        api.on(PATH, VIEWER_KEY, bodyDelayMs = IDENTITY_DELAY_MS)
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(ACCOUNT_NAME, "dmk_…3333", "Key details", "Revoke “$ACCOUNT_NAME”?")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithContentDescription("Loading API keys").assertExists()
        compose.awaitText(VIEWER_NAME)
        compose.onNode(hasText(VIEWER_NAME) and isSelectable()).assertIsNotSelected()
        assertOnlyGets()
    }

    @Test
    fun ownerToAdminHardCutsProtectedDetailAndRevokeDialogWhileBothRolesCanEdit() {
        val repo = api.repository()
        var session by mutableStateOf(testSession(role = "owner"))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            StandaloneApiKeysScreen(repo, session)
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Revoke “$SECOND_NAME”?", substring = false).assertExists()
        api.on(PATH, BOTH_KEYS, bodyDelayMs = IDENTITY_DELAY_MS)

        compose.runOnIdle { session = session.copy(role = "admin") }

        assertGone(FIRST_NAME, SECOND_NAME, "dmk_…2222", "Key details")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithContentDescription("Loading API keys").assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840Usage401HardCutsBothPanesAndRetryDoesNotRestoreSelection() {
        usageAuthorizationHardCut(401)
    }

    @Test
    fun at840Usage403HardCutsBothPanesAndRetryDoesNotRestoreSelection() {
        usageAuthorizationHardCut(403)
    }

    @Test
    fun at840ReplacementDropsPriorErrorAndFailedRevokeRetriesTheExactSelectedKey() {
        api.onMethod(tokenPath(FIRST_ID), "DELETE", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            StandaloneApiKeysScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(FIRST_NAME) and isSelectable()).performClick()
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Revoke key", substring = false).performClick()
        compose.awaitText(REVOKE_ERROR)
        compose.onNodeWithText("Cancel", substring = false).performClick()

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_NAME) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("dmk_…2222", substring = true).assertExists()
        compose.onNodeWithText("Revoke", substring = false).performClick()
        compose.onNodeWithText("Revoke “$SECOND_NAME”?", substring = false).assertExists()
        compose.onNodeWithText(REVOKE_ERROR, substring = false).assertDoesNotExist()

        api.onMethod(tokenPath(SECOND_ID), "DELETE", "{}", statusCode = 503)
        compose.onNodeWithText("Revoke key", substring = false).performClick()
        compose.awaitText(REVOKE_ERROR)
        api.onMethod(tokenPath(SECOND_ID), "DELETE", "", statusCode = 204)
        api.on(PATH, BOTH_KEYS)
        compose.onNodeWithText("Revoke key", substring = false).performClick()

        compose.awaitText("“$SECOND_NAME” has been revoked. Its access has ended.")
        compose.onNodeWithText(FIRST_NAME, substring = false).assertExists()
        compose.onNodeWithText("Revoked keys (1)", substring = false).assertExists()
        assertEquals(1, api.requests.count { it == "DELETE ${tokenPath(FIRST_ID)}" })
        assertEquals(2, api.requests.count { it == "DELETE ${tokenPath(SECOND_ID)}" })
        assertEquals(
            setOf("GET $PATH", "DELETE ${tokenPath(FIRST_ID)}", "DELETE ${tokenPath(SECOND_ID)}"),
            api.requests.toSet(),
        )
        api.requestBodies.filter { it.first == "DELETE" }.forEach { (_, _, body) ->
            assertEquals("", body)
        }
    }

    private fun usageAuthorizationHardCut(statusCode: Int) {
        api.on(usagePath(SECOND_ID), "{}", statusCode = statusCode)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            StandaloneApiKeysScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.onNodeWithText("dmk_…2222", substring = true).assertExists()
        compose.onAllNodesWithText(SECOND_NAME, substring = false).onLast().performClick()
        compose.awaitText("Could not load API keys")

        assertGone(FIRST_NAME, SECOND_NAME, "dmk_…2222", "Key details")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)

        api.on(PATH, BOTH_KEYS)
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_NAME)
        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Key details", ignoreCase = true).assertDoesNotExist()
        assertEquals(1, api.requests.count { it == "GET ${usagePath(SECOND_ID)}" })
        assertOnlyGets()
    }

    private fun repository(api: FakeApi, controls: Controls): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun apiTokenUsage(tokenId: String, days: Int): ApiUsageOut {
                val result = raw.apiTokenUsage(tokenId, days)
                controls.usage?.hold()
                return result
            }
        })
        return repo
    }

    private fun assertOnlyGets() {
        assertTrue(
            "Selection and Back must remain read-only: ${api.requests}",
            api.requests.all { it.startsWith("GET ") },
        )
    }

    private fun assertGone(vararg text: String) {
        text.forEach { value ->
            compose.onAllNodesWithText(
                value,
                substring = true,
                ignoreCase = true,
                useUnmergedTree = true,
            )
                .assertCountEquals(0)
        }
    }

    private fun listReads() = api.requests.count { it == "GET $PATH" }

    private fun await(vararg waiting: Gate) {
        compose.waitUntil(5_000) { waiting.all { it.entered.isCompleted } }
    }

    private fun gate(nonCancellable: Boolean = false) =
        Gate(nonCancellable).also { gates += it }

    private class Controls(@Volatile var usage: Gate? = null)

    private class Gate(private val nonCancellable: Boolean) {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            try {
                if (nonCancellable) withContext(NonCancellable) { release.await() }
                else release.await()
            } finally {
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private fun tokenPath(id: String) = "$PATH/$id"

    private fun usagePath(id: String) = "${tokenPath(id)}/usage"

    private fun usage(id: String, requests: Int, errors: Int) =
        """{"key_id":"$id","points":[{"day":"2026-09-08","requests":$requests,"errors":$errors}]}"""

    private companion object {
        const val PATH = "me/api-tokens"
        const val FIRST_ID = "key-home"
        const val SECOND_ID = "key-automation"
        const val FIRST_NAME = "Home dashboard key"
        const val SECOND_NAME = "Automation relay key"
        const val REVOKED_NAME = "Revoked automation key"
        const val ACCOUNT_NAME = "Replacement account key"
        const val VIEWER_NAME = "Viewer boundary key"
        const val REVOKE_ERROR = "Could not revoke the key. Try again."
        const val IDENTITY_DELAY_MS = 1_500L

        const val BOTH_KEYS =
            """[{"id":"$FIRST_ID","name":"$FIRST_NAME","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"1111","token":null,"expires_at":null,"revoked_at":null,"last_used_at":"2026-09-08T10:00:00Z","created_at":"2026-09-01T09:00:00Z"},{"id":"$SECOND_ID","name":"$SECOND_NAME","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"2222","token":null,"expires_at":null,"revoked_at":null,"last_used_at":"2026-09-08T11:00:00Z","created_at":"2026-09-02T09:00:00Z"}]"""

        const val FIRST_KEY =
            """[{"id":"$FIRST_ID","name":"$FIRST_NAME","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"1111","token":null,"expires_at":null,"revoked_at":null,"last_used_at":"2026-09-08T10:00:00Z","created_at":"2026-09-01T09:00:00Z"}]"""

        const val REVOKED_KEY =
            """[{"id":"key-revoked","name":"$REVOKED_NAME","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"9999","token":null,"expires_at":null,"revoked_at":"2026-09-10T12:00:00Z","last_used_at":"2026-09-08T10:00:00Z","created_at":"2026-09-01T09:00:00Z"}]"""

        const val ACCOUNT_KEY =
            """[{"id":"key-account","name":"$ACCOUNT_NAME","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"3333","token":null,"expires_at":null,"revoked_at":null,"last_used_at":"2026-09-09T10:00:00Z","created_at":"2026-09-03T09:00:00Z"}]"""

        const val VIEWER_KEY =
            """[{"id":"key-viewer","name":"$VIEWER_NAME","family_id":"fam-1","scopes":["measurements:read"],"read_only":true,"last_four":"4444","token":null,"expires_at":null,"revoked_at":null,"last_used_at":"2026-09-10T10:00:00Z","created_at":"2026-09-04T09:00:00Z"}]"""
    }
}
