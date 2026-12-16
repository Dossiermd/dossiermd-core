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
import com.dossiermd.data.SharesOverview
import com.dossiermd.data.SharingPolicyOut
import com.dossiermd.ui.theme.DossierMDTheme
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import okhttp3.ResponseBody.Companion.toResponseBody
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
import retrofit2.HttpException
import retrofit2.Response

/**
 * Sharing's supported metadata destination: compact keeps its dialog, while wide uses one stable
 * access-item selection beside the retained overview. Destructive confirmations remain modal.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SharingAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()
    private lateinit var previousDateStyle: String

    @Before
    fun setup() {
        // Pin the format so `fmtDate` (the replacement for the raw-ISO `dateOf`) renders
        // these "YYYY-MM-DD" fixtures identically to the old raw substring, keeping every exact
        // date assertion below meaningful rather than locale-dependent.
        previousDateStyle = DateFormatPrefs.dateStyle
        DateFormatPrefs.dateStyle = "ymd"
    }

    @After
    fun teardown() {
        DateFormatPrefs.dateStyle = previousDateStyle
        gates.forEach(Gate::open)
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.asReversed().forEach { runCatching { it.stop() } }
        }
    }

    @Test
    fun at839KeepsMetadataDialogAndDoneDismissesBeforeBackLeavesSharing() {
        lateinit var activity: ComponentActivity
        var atSharing by mutableStateOf(true)
        val api = installOverview(newApi(), rows = ADAPTIVE_OVERVIEW)
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atSharing) { atSharing = false }
            if (atSharing) {
                SharingScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(SECOND_TITLE)

        shareRow(FIRST_TITLE).assertDoesNotExist()
        compose.onNodeWithText(FIRST_TITLE, substring = false).performClick()

        compose.onNode(isDialog()).assertExists()
        assertFirstDetail(inDialog = true)
        compose.captureDialog("sharing-adaptive-839-metadata-dialog")
        // Robolectric's host dispatcher bypasses dialog-local Back handling; exercise the
        // canonical compact dismissal first, then use Back to prove the destination leaves.
        compose.onNodeWithText("Done", substring = false).performClick()

        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Password protected", substring = false).assertDoesNotExist()
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        compose.onNodeWithText(SECOND_TITLE, substring = false).assertExists()
        compose.onNodeWithText(OUTSIDE, substring = false).assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RetainsOverviewReplacesBoundedMetadataAndBackLeavesDestination() {
        lateinit var activity: ComponentActivity
        var atSharing by mutableStateOf(true)
        val api = installOverview(newApi(), rows = ADAPTIVE_OVERVIEW)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atSharing) { atSharing = false }
            if (atSharing) {
                SharingScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(SECOND_TITLE)

        shareRow(FIRST_TITLE).performClick()

        shareRow(FIRST_TITLE).assertIsSelected()
        shareRow(SECOND_TITLE).assertIsNotSelected()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertFirstDetail(inDialog = false)
        compose.onNodeWithText(SECOND_TITLE, substring = false).assertExists()
        val listLeft = shareRow(SECOND_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText("Password protected", substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("metadata must be right of the retained access overview", detailLeft > listLeft)
        compose.capture("sharing-adaptive-840-metadata-pane")

        shareRow(SECOND_TITLE).performClick()

        shareRow(FIRST_TITLE).assertIsNotSelected()
        shareRow(SECOND_TITLE).assertIsSelected()
        compose.onNodeWithText("Password protected", substring = false).assertDoesNotExist()
        compose.onNodeWithText("No password required", substring = false).assertExists()
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at1024CapturesTheSelectedMetadataPane() {
        val api = installOverview(newApi(), rows = ADAPTIVE_OVERVIEW)
        val repo = api.repository()
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            SharingScreen(repo, testSession())
        }
        compose.awaitText(SECOND_TITLE)

        shareRow(FIRST_TITLE).performClick()

        shareRow(FIRST_TITLE).assertIsSelected()
        shareRow(SECOND_TITLE).assertIsNotSelected()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertFirstDetail(inDialog = false)
        val listLeft = shareRow(SECOND_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText("Password protected", substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("metadata must remain right of the overview at 1024dp", detailLeft > listLeft)
        compose.capture("sharing-adaptive-1024-metadata-pane")
        assertOnlyGets()
    }

    @Test
    fun at840RestoresStableCurrentAccessIdThenDisappearanceClearsTheDetail() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = installOverview(newApi(), rows = ADAPTIVE_OVERVIEW)
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { SharingScreen(repo, testSession()) }
        }
        compose.awaitText(SECOND_TITLE)
        shareRow(SECOND_TITLE).performClick()
        shareRow(SECOND_TITLE).assertIsSelected()
        compose.onNodeWithText("No password required", substring = false).assertExists()

        api.on(overviewPath(), RESTORED_OVERVIEW)
        val readsBeforeRestore = overviewReads(api)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            overviewReads(api) > readsBeforeRestore &&
                compose.onAllNodesWithText(RESTORED_TITLE, substring = false)
                    .fetchSemanticsNodes().isNotEmpty()
        }
        shareRow(RESTORED_TITLE).assertIsSelected()
        compose.onNodeWithText("Created 2026-09-05", substring = false).assertExists()
        compose.onNodeWithText(SECOND_TITLE, substring = false).assertDoesNotExist()

        api.on(overviewPath(), OVERVIEW_WITHOUT_SELECTED_ACCESS)
        val readsBeforeRemoval = overviewReads(api)
        pullDown()
        compose.waitUntil(20_000) {
            overviewReads(api) > readsBeforeRemoval &&
                compose.onAllNodesWithText(RESTORED_TITLE, substring = false)
                    .fetchSemanticsNodes().isEmpty()
        }

        shareRow(FIRST_TITLE).assertIsNotSelected()
        compose.onNodeWithText("Select shared access", substring = false).assertExists()
        compose.onNodeWithText("Created 2026-09-05", substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertOnlyGets()
    }

    @Test
    fun repositoryAccountFamilyAndManageabilityChangesHardCutEveryDialogBeforeReplacement() {
        val originalApi = installOverview(
            newApi(),
            rows = overview(ORIGINAL_ACTIVE, ORIGINAL_CLOSED, "original"),
        )
        val replacementApi = installOverview(
            newApi(),
            rows = overview(REPOSITORY_ACTIVE, REPOSITORY_CLOSED, "repository"),
            delayMs = OWNER_DELAY_MS,
        )
        var repo by mutableStateOf(originalApi.repository())
        var session by mutableStateOf(testSession(role = "owner"))
        val replacementRepo = replacementApi.repository()
        compose.renderScreen(widthDp = 839, heightDp = 1_000) {
            SharingScreen(repo, session)
        }
        compose.awaitText(ORIGINAL_ACTIVE)
        compose.onNodeWithText(ORIGINAL_ACTIVE, substring = false).performClick()
        compose.onNode(isDialog()).assertExists()

        compose.runOnIdle { repo = replacementRepo }

        assertGone(ORIGINAL_ACTIVE, ORIGINAL_CLOSED)
        assertNoDialogs()
        compose.awaitText(REPOSITORY_ACTIVE)

        compose.onNodeWithContentDescription("Revoke $REPOSITORY_ACTIVE")
            .performScrollTo()
            .performClick()
        compose.onNodeWithText("Revoke access?", substring = false).assertExists()
        installOverview(
            replacementApi,
            rows = overview(ACCOUNT_ACTIVE, ACCOUNT_CLOSED, "account"),
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "sharing-account-2"))
        }

        assertGone(REPOSITORY_ACTIVE, REPOSITORY_CLOSED, "Revoke access?")
        assertNoDialogs()
        compose.awaitText(ACCOUNT_ACTIVE)

        compose.onNodeWithText(ACCOUNT_CLOSED, substring = false)
            .performScrollTo()
            .performClick()
        compose.onNodeWithText("Clear from history", substring = false).performClick()
        compose.onNodeWithText("Clear closed history?", substring = false).assertExists()
        installOverview(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            rows = overview(FAMILY_ACTIVE, FAMILY_CLOSED, "family"),
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(activeFamilyId = SECOND_FAMILY_ID) }

        assertGone(ACCOUNT_ACTIVE, ACCOUNT_CLOSED, "Clear closed history?")
        assertNoDialogs()
        compose.awaitText(FAMILY_ACTIVE)

        compose.onNodeWithText("Clear closed sharing history", substring = false)
            .performScrollTo()
            .performClick()
        compose.onNodeWithText("Clear closed history?", substring = false).assertExists()
        installOverview(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            rows = overview(VIEWER_ACTIVE, VIEWER_CLOSED, "viewer"),
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(FAMILY_ACTIVE, FAMILY_CLOSED, "Clear closed history?")
        assertNoDialogs()
        compose.awaitText(VIEWER_ACTIVE)
        compose.onAllNodesWithText("Revoke", substring = false).assertCountEquals(0)
        compose.onNodeWithText("Clear closed sharing history", substring = false)
            .assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun delayedWrapped403HardCutsOverviewPolicyAndMetadataUntilExplicitCleanRetry() {
        val api = installOverview(newApi(), rows = ADAPTIVE_OVERVIEW)
            .on(policyPath(), policy(enabled = false))
        val controls = Controls()
        val repo = controlledRepository(api, controls)
        compose.renderScreen(widthDp = 839, heightDp = 1_100) {
            SharingScreen(repo, testSession())
        }
        compose.awaitText(SECOND_TITLE)
        compose.onNodeWithText("Automatic family sharing", substring = false)
            .performScrollTo()
            .performClick()
        awaitPolicy(enabled = false)

        val rejectedOverview = gate(
            failure = IllegalStateException(
                "wrapped sharing rejection",
                httpRejection(403),
            ),
            nonCancellable = true,
        )
        val latePolicy = gate(nonCancellable = true)
        controls.overview.set(rejectedOverview)
        controls.policy.set(latePolicy)
        api.on(policyPath(), policy(enabled = true))
        pullDown()
        await(rejectedOverview, latePolicy)

        compose.onNodeWithText(FIRST_TITLE, substring = false).performClick()
        compose.onNode(isDialog()).assertExists()
        rejectedOverview.open()
        compose.waitUntil(5_000) { rejectedOverview.exited.isCompleted }
        compose.awaitText(AUTH_ERROR_TITLE)

        assertGone(
            FIRST_TITLE,
            SECOND_TITLE,
            CLOSED_TITLE,
            "Password protected",
            "Auto-share hereditary records",
        )
        assertNoDialogs()
        assertEquals("authorization failure waits for an explicit overview retry", 2, overviewReads(api))

        controls.overview.set(null)
        controls.policy.set(null)
        api.on(overviewPath(), overview(AUTH_RETURNED, AUTH_RETURNED_CLOSED, "authorized"))
            .on(policyPath(), policy(enabled = false))
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(AUTH_RETURNED)

        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertDoesNotExist()
        assertEquals(3, overviewReads(api))

        latePolicy.open()
        compose.waitUntil(5_000) { latePolicy.exited.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(AUTH_RETURNED, substring = false).assertExists()
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertDoesNotExist()
        compose.onAllNodes(
            hasContentDescription("Auto-share hereditary records") and isOn(),
        ).assertCountEquals(0)
        assertOnlyGets()
    }

    @Test
    fun recordShareRevokeResponse403HardCutsInsteadOfFalseSuccessRefresh() {
        val api = newApi()
            .on(overviewPath(), RECORD_SHARE_OVERVIEW)
            .onMethod(recordShareRevokePath(), "POST", "{}", statusCode = 403)
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            SharingScreen(api.repository(), testSession())
        }
        compose.awaitText("Connected families and record shares")

        compose.onNodeWithText("Connected families and record shares", substring = false)
            .performScrollTo()
            .performClick()
        compose.awaitText(RECORD_SHARE_TITLE)
        compose.onNodeWithText(RECORD_SHARE_TITLE, substring = false)
            .performScrollTo()
            .performClick()
        compose.onNode(isDialog()).assertExists()
        compose.onNode(
            hasText("Revoke", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.onNodeWithText("Revoke access?", substring = false).assertExists()

        compose.onNode(
            hasText("Revoke", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.waitUntil(5_000) {
            api.requests.count { it == "POST ${recordShareRevokePath()}" } == 1
        }
        compose.awaitText(AUTH_ERROR_TITLE)

        assertGone(
            RECORD_SHARE_TITLE,
            RECORD_SHARE_SUBTITLE,
            "Status: Active",
            "Revoke access?",
        )
        assertNoDialogs()
        assertEquals(
            "a Response-returning 403 must not be mistaken for success and refresh protected data",
            1,
            overviewReads(api),
        )
    }

    private fun shareRow(title: String) =
        compose.onNode(hasText(title, substring = false) and isSelectable())

    private fun assertFirstDetail(inDialog: Boolean) {
        listOf(
            "Status: Active",
            "Created 2026-09-01",
            "Expires 2026-09-30",
            "Opened 7 times",
            "Password protected",
        ).forEach { text ->
            if (inDialog) {
                compose.onNode(
                    hasText(text, substring = false) and hasAnyAncestor(isDialog()),
                ).assertExists()
            } else {
                val nodes = compose.onAllNodesWithText(text, substring = false)
                    .fetchSemanticsNodes()
                assertTrue(
                    "$text must render in the right detail pane",
                    nodes.any { it.boundsInRoot.left >= 340f },
                )
            }
        }
    }

    private fun assertGone(vararg text: String) {
        text.forEach {
            compose.onAllNodesWithText(it, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun assertNoDialogs() {
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    private fun pullDown() {
        compose.waitUntil(5_000) {
            compose.onAllNodes(
                hasTestTag(PULL_REFRESH_TAG) and hasStateDescription("Pull to refresh"),
            ).fetchSemanticsNodes().size == 1
        }
        compose.onNodeWithTag(PULL_REFRESH_TAG).performTouchInput {
            swipe(percentOffset(.5f, .28f), percentOffset(.5f, .86f), durationMillis = 700)
        }
        compose.waitForIdle()
    }

    private fun awaitPolicy(enabled: Boolean) {
        compose.waitUntil(20_000) {
            compose.onAllNodes(
                hasContentDescription("Auto-share hereditary records") and
                    (if (enabled) isOn() else isOff()),
            ).fetchSemanticsNodes().size == 1
        }
    }

    private fun await(vararg waiting: Gate) {
        compose.waitUntil(5_000) { waiting.all { it.entered.isCompleted } }
    }

    private fun controlledRepository(api: FakeApi, controls: Controls) =
        api.repository().also { repo ->
            val raw = repo.rawApi
            repo.rebindApi(object : ApiService by raw {
                override suspend fun sharesOverview(familyId: String): SharesOverview {
                    val result = raw.sharesOverview(familyId)
                    controls.overview.get()?.hold()
                    return result
                }

                override suspend fun sharingPolicy(familyId: String): SharingPolicyOut {
                    val result = raw.sharingPolicy(familyId)
                    controls.policy.get()?.hold()
                    return result
                }
            })
        }

    private fun installOverview(
        api: FakeApi,
        familyId: String = FAMILY_ID,
        rows: String,
        delayMs: Long = 0,
    ) = api.on(overviewPath(familyId), rows, bodyDelayMs = delayMs)

    private fun overview(
        activeTitle: String,
        closedTitle: String,
        idPrefix: String,
    ) =
        """{"items":[{"kind":"document_link","id":"$idPrefix-active","title":"$activeTitle","subtitle":"One protected document","status":"active","created_at":"2026-09-01","expires_at":"2026-09-30","access_count":7,"last_accessed_at":"2026-09-08","password_protected":true},{"kind":"document_link","id":"$idPrefix-closed","title":"$closedTitle","subtitle":"One closed document","status":"expired","created_at":"2026-08-01","expires_at":"2026-08-15","access_count":2,"password_protected":false}]}"""

    private fun policy(enabled: Boolean, familyId: String = FAMILY_ID) =
        """{"id":"sharing-policy","family_id":"$familyId","enabled":$enabled,"max_degree":1,"only_hereditary":true,"receive_history_alerts":true}"""

    private fun overviewPath(familyId: String = FAMILY_ID) =
        "families/$familyId/shares/overview"

    private fun policyPath(familyId: String = FAMILY_ID) =
        "families/$familyId/sharing-policy"

    private fun recordShareRevokePath(familyId: String = FAMILY_ID) =
        "families/$familyId/shares/record-share-auth/revoke"

    private fun overviewReads(api: FakeApi) =
        api.requests.count { it == "GET ${overviewPath()}" }

    private fun assertOnlyGets() {
        val requests = apis.flatMap { it.requests.toList() }
        assertTrue("Sharing selection fixtures must remain GET-only: $requests",
            requests.all { it.startsWith("GET ") })
    }

    private fun httpRejection(code: Int) = HttpException(
        Response.error<String>(code, "{}".toResponseBody()),
    )

    private fun gate(
        failure: Throwable? = null,
        nonCancellable: Boolean = false,
    ) = Gate(failure, nonCancellable).also { gates += it }

    // The Sharing screen also reads its logins-and-invitations inventory.
    private fun newApi() = FakeApi().strict().withFamilyAccess().withFamilyAccess(SECOND_FAMILY_ID).also { apis += it }

    private data class Controls(
        val overview: AtomicReference<Gate?> = AtomicReference(null),
        val policy: AtomicReference<Gate?> = AtomicReference(null),
    )

    private class Gate(
        private val failure: Throwable?,
        private val nonCancellable: Boolean,
    ) {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            try {
                if (nonCancellable) {
                    withContext(NonCancellable) { release.await() }
                } else {
                    release.await()
                }
                failure?.let { throw it }
            } finally {
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        const val PULL_REFRESH_TAG = "dossier-pull-to-refresh"
        const val SECOND_FAMILY_ID = "sharing-family-2"
        const val OUTSIDE = "Outside sharing"
        const val AUTH_ERROR_TITLE = "Shared access could not be loaded"
        const val OWNER_DELAY_MS = 700L

        const val FIRST_TITLE = "Cardiology packet"
        const val SECOND_TITLE = "Travel health report"
        const val CLOSED_TITLE = "Expired neurology packet"
        const val ADAPTIVE_OVERVIEW =
            """{"items":[{"kind":"document_link","id":"active-one","title":"$FIRST_TITLE","subtitle":"One protected document","status":"active","created_at":"2026-09-01","expires_at":"2026-09-30","access_count":7,"last_accessed_at":"2026-09-08","password_protected":true},{"kind":"report_link","id":"active-two","title":"$SECOND_TITLE","subtitle":"One report","status":"active","created_at":"2026-09-02","expires_at":"2026-10-01","access_count":1,"last_accessed_at":"2026-09-09","password_protected":false},{"kind":"document_link","id":"closed-one","title":"$CLOSED_TITLE","subtitle":"One closed document","status":"expired","created_at":"2026-08-01","expires_at":"2026-08-15","access_count":2,"password_protected":false}]}"""
        const val RESTORED_TITLE = "Restored travel health report"
        const val RESTORED_OVERVIEW =
            """{"items":[{"kind":"document_link","id":"active-one","title":"$FIRST_TITLE","subtitle":"One protected document","status":"active","created_at":"2026-09-01","expires_at":"2026-09-30","access_count":7,"last_accessed_at":"2026-09-08","password_protected":true},{"kind":"report_link","id":"active-two","title":"$RESTORED_TITLE","subtitle":"Updated report metadata","status":"active","created_at":"2026-09-05","expires_at":"2026-10-05","access_count":9,"last_accessed_at":"2026-09-10","password_protected":false}]}"""
        const val OVERVIEW_WITHOUT_SELECTED_ACCESS =
            """{"items":[{"kind":"document_link","id":"active-one","title":"$FIRST_TITLE","subtitle":"One protected document","status":"active","created_at":"2026-09-01","expires_at":"2026-09-30","access_count":7,"last_accessed_at":"2026-09-08","password_protected":true}]}"""

        const val ORIGINAL_ACTIVE = "Original account cardiology packet"
        const val ORIGINAL_CLOSED = "Original account closed packet"
        const val REPOSITORY_ACTIVE = "Repository replacement packet"
        const val REPOSITORY_CLOSED = "Repository replacement closed packet"
        const val ACCOUNT_ACTIVE = "Account replacement packet"
        const val ACCOUNT_CLOSED = "Account replacement closed packet"
        const val FAMILY_ACTIVE = "Family replacement packet"
        const val FAMILY_CLOSED = "Family replacement closed packet"
        const val VIEWER_ACTIVE = "Viewer replacement packet"
        const val VIEWER_CLOSED = "Viewer replacement closed packet"
        const val AUTH_RETURNED = "Authorized retry packet"
        const val AUTH_RETURNED_CLOSED = "Authorized retry closed packet"
        const val RECORD_SHARE_TITLE = "Rowan's hereditary cardiology record"
        const val RECORD_SHARE_SUBTITLE = "Health record shared with a connected unit"
        const val RECORD_SHARE_OVERVIEW =
            """{"items":[{"kind":"record_share","id":"record-share-auth","title":"$RECORD_SHARE_TITLE","subtitle":"$RECORD_SHARE_SUBTITLE","status":"active","created_at":"2026-09-03"}]}"""
    }
}
