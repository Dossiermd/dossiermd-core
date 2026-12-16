package com.dossiermd.ui

import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.SharesOverview
import com.dossiermd.data.SharingPolicyOut
import com.dossiermd.ui.theme.Motion
import java.util.concurrent.atomic.AtomicReference
import kotlinx.coroutines.CompletableDeferred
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
 * The overview and lazily disclosed policy are independent remote slices. Their initial placeholders
 * mirror only their own loaded geometry; retained pull and mutation refreshes keep real content.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SharingReadStateTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()

    @Before
    fun setup() {
        api = newApi()
    }

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.asReversed().forEach { runCatching { it.stop() } }
        }
    }

    @Test
    fun overviewInitialReadUsesCountActiveCardAndClosedRowShapeThroughEndpoint() {
        install(api)
        val overviewGate = gate()
        val controls = Controls(overview = AtomicReference(overviewGate))
        val repo = repository(api, controls)

        compose.renderScreen(widthDp = 412, heightDp = 900) {
            SharingScreen(repo, testSession())
        }
        await(overviewGate)

        compose.onNodeWithText("Shared links", substring = false).assertExists()
        compose.onNodeWithText("Automatic family sharing", substring = false)
            .assertHasClickAction()
        assertEquals(1, overviewReads(api))
        assertEquals(0, policyReads(api))
        assertOverviewSkeletonShape()
        compose.capture("sharing-overview-loading")
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertDoesNotExist()

        finishTransition(
            gate = overviewGate,
            frameTag = OVERVIEW_FRAME,
            loadingBodyTag = OVERVIEW_LOADING_BODY,
            loadingDescription = "Loading shared access",
            loadedText = FIRST_TITLE,
        ) {
            assertEquals(0, policyReads(api))
            compose.onNodeWithText("Automatic family sharing", substring = false)
                .assertHasClickAction()
        }
        assertEquals(1, overviewReads(api))
        assertOnlyGets()
    }

    @Test
    fun policyReadIsLazyAndItsIntroThreeToggleShapeTransitionsWithoutReplacingOverview() {
        install(api)
        val controls = Controls()
        val repo = repository(api, controls)
        // Tall enough that the policy skeleton is captured below the access inventory.
        compose.renderScreen(widthDp = 412, heightDp = 1_700) {
            SharingScreen(repo, testSession())
        }
        compose.awaitText(FIRST_TITLE)
        assertEquals(1, overviewReads(api))
        assertEquals(0, policyReads(api))

        val policyGate = gate()
        controls.policy.set(policyGate)
        compose.onNodeWithText("Automatic family sharing", substring = false)
            .performScrollTo()
            .performClick()
        await(policyGate)

        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        compose.onNodeWithContentDescription("Loading shared access").assertDoesNotExist()
        assertPolicySkeletonShape()
        compose.capture("sharing-policy-loading")
        assertEquals(1, overviewReads(api))
        assertEquals(1, policyReads(api))

        finishTransition(
            gate = policyGate,
            frameTag = POLICY_FRAME,
            loadingBodyTag = POLICY_LOADING_BODY,
            loadingDescription = "Loading sharing settings",
            loadedText = "Auto-share hereditary records",
        ) {
            compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
            compose.onNodeWithContentDescription("Loading shared access").assertDoesNotExist()
        }
        assertEquals(1, overviewReads(api))
        assertEquals(1, policyReads(api))
        assertOnlyGets()
    }

    @Test
    fun retainedPullAndSuccessfulPolicyWriteRefreshNeverReenterEitherSkeleton() {
        install(api)
        compose.renderScreen(heightDp = 1_100) {
            SharingScreen(api.repository(), testSession())
        }
        compose.awaitText(FIRST_TITLE)
        compose.onNodeWithText("Automatic family sharing", substring = false)
            .performScrollTo()
            .performClick()
        awaitPolicy(enabled = false)
        assertNoSkeletons()

        api.on(overviewPath(), OVERVIEW, bodyDelayMs = REFRESH_DELAY_MS)
            .on(policyPath(), policy(enabled = false), bodyDelayMs = REFRESH_DELAY_MS)
        pullDown()
        awaitReadCounts(overview = 2, policy = 2)

        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        compose.onNodeWithContentDescription("Auto-share hereditary records").assertIsOff()
        assertNoSkeletons()
        awaitPullReady()
        assertNoSkeletons()

        api.onMethod(policyPath(), "PUT", policy(enabled = true))
            .on(policyPath(), policy(enabled = true), bodyDelayMs = REFRESH_DELAY_MS)
        compose.onNodeWithContentDescription("Auto-share hereditary records")
            .performScrollTo()
            .performClick()
        compose.waitUntil(5_000) {
            putCount(api) == 1 && policyReads(api) == 3
        }

        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        assertNoSkeletons()
        awaitPolicy(enabled = true)
        assertNoSkeletons()
        assertEquals(2, overviewReads(api))
        assertEquals(3, policyReads(api))
        assertEquals(1, putCount(api))
        assertOnlyGetsExcept("PUT", policyPath())
    }

    private fun assertOverviewSkeletonShape() {
        compose.onAllNodesWithContentDescription("Loading shared access").assertCountEquals(1)
        compose.onAllNodesWithTag(OVERVIEW_LOADING_BODY, useUnmergedTree = true)
            .assertCountEquals(1)
        val count = compose.onNodeWithTag(OVERVIEW_LOADING_COUNT, useUnmergedTree = true)
            .getUnclippedBoundsInRoot()
        val active = compose.onNodeWithTag(OVERVIEW_LOADING_ACTIVE, useUnmergedTree = true)
            .getUnclippedBoundsInRoot()
        val closed = compose.onNodeWithTag(OVERVIEW_LOADING_CLOSED, useUnmergedTree = true)
            .getUnclippedBoundsInRoot()
        assertTrue("the count line must precede the active-link card", count.bottom <= active.top)
        assertTrue(
            "an active-link card reserves more height than a closed row",
            (active.bottom - active.top).value > (closed.bottom - closed.top).value,
        )
        assertTrue("the closed row must follow the active-link card", active.bottom <= closed.top)
        compose.onAllNodes(
            hasClickAction() and hasAnyAncestor(hasTestTag(OVERVIEW_LOADING_BODY)),
            useUnmergedTree = true,
        ).assertCountEquals(0)
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)
    }

    private fun assertPolicySkeletonShape() {
        compose.onAllNodesWithContentDescription("Loading sharing settings").assertCountEquals(1)
        compose.onAllNodesWithTag(POLICY_LOADING_BODY, useUnmergedTree = true)
            .assertCountEquals(1)
        compose.onAllNodesWithTag(POLICY_LOADING_CARD, useUnmergedTree = true)
            .assertCountEquals(1)
        val intro = compose.onNodeWithTag(POLICY_LOADING_INTRO, useUnmergedTree = true)
            .getUnclippedBoundsInRoot()
        val toggles = compose.onAllNodesWithTag(POLICY_LOADING_TOGGLE, useUnmergedTree = true)
        toggles.assertCountEquals(3)
        val toggleBounds = (0 until 3).map { toggles[it].getUnclippedBoundsInRoot() }
        assertTrue(
            "the policy intro precedes every toggle",
            toggleBounds.all { it.top >= intro.bottom },
        )
        assertTrue(
            "each placeholder reserves a real toggle hit target",
            toggleBounds.all { (it.bottom - it.top).value >= 44f },
        )
        compose.onAllNodes(
            hasClickAction() and hasAnyAncestor(hasTestTag(POLICY_LOADING_BODY)),
            useUnmergedTree = true,
        ).assertCountEquals(0)
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)
    }

    private fun finishTransition(
        gate: Gate,
        frameTag: String,
        loadingBodyTag: String,
        loadingDescription: String,
        loadedText: String,
        stable: () -> Unit,
    ) {
        assertEquals(120, Motion.SKELETON_MS)
        compose.onNodeWithTag(frameTag, useUnmergedTree = true).assertExists()
        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { gate.open() }
            compose.waitUntil(5_000) { gate.exited.isCompleted }
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            compose.onNodeWithText(loadedText, substring = false).assertExists()
            compose.onNodeWithContentDescription(loadingDescription).assertDoesNotExist()
            compose.onNodeWithTag(loadingBodyTag, useUnmergedTree = true).assertExists()

            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            val startedAt = compose.mainClock.currentTime
            compose.mainClock.advanceTimeBy(
                (Motion.SKELETON_MS - 1).toLong(),
                ignoreFrameDuration = true,
            )
            compose.waitForIdle()
            assertEquals(startedAt + Motion.SKELETON_MS - 1, compose.mainClock.currentTime)
            compose.onNodeWithTag(loadingBodyTag, useUnmergedTree = true).assertExists()
            compose.onNodeWithText(loadedText, substring = false).assertExists()
            stable()

            compose.mainClock.advanceTimeBy(1)
            compose.waitForIdle()
            compose.onNodeWithTag(loadingBodyTag, useUnmergedTree = true).assertDoesNotExist()
            compose.onNodeWithText(loadedText, substring = false).assertExists()
            stable()
        } finally {
            gate.open()
            compose.mainClock.autoAdvance = true
        }
    }

    private fun assertNoSkeletons() {
        listOf("Loading shared access", "Loading sharing settings").forEach {
            compose.onNodeWithContentDescription(it).assertDoesNotExist()
        }
        listOf(OVERVIEW_LOADING_BODY, POLICY_LOADING_BODY).forEach {
            compose.onNodeWithTag(it, useUnmergedTree = true).assertDoesNotExist()
        }
    }

    private fun pullDown() {
        awaitPullReady()
        compose.onNodeWithTag(PULL_REFRESH_TAG).performTouchInput {
            swipe(percentOffset(.5f, .28f), percentOffset(.5f, .86f), durationMillis = 700)
        }
        compose.waitForIdle()
    }

    private fun awaitPullReady() {
        compose.waitUntil(5_000) {
            compose.onAllNodes(
                hasTestTag(PULL_REFRESH_TAG) and hasStateDescription("Pull to refresh"),
            ).fetchSemanticsNodes().size == 1
        }
    }

    private fun awaitPolicy(enabled: Boolean) {
        compose.waitUntil(20_000) {
            compose.onAllNodes(
                hasContentDescription("Auto-share hereditary records") and
                    if (enabled) isOn() else isOff(),
            ).fetchSemanticsNodes().size == 1
        }
    }

    private fun awaitReadCounts(overview: Int, policy: Int) {
        compose.waitUntil(5_000) {
            overviewReads(api) == overview && policyReads(api) == policy
        }
    }

    private fun repository(api: FakeApi, controls: Controls) =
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

    private fun install(api: FakeApi) = api
        .on(overviewPath(), OVERVIEW)
        .on(policyPath(), policy(enabled = false))

    private fun policy(enabled: Boolean, familyId: String = FAMILY_ID) =
        """{"id":"policy-1","family_id":"$familyId","enabled":$enabled,"max_degree":1,"only_hereditary":true,"receive_history_alerts":true}"""

    private fun overviewPath(familyId: String = FAMILY_ID) =
        "families/$familyId/shares/overview"

    private fun policyPath(familyId: String = FAMILY_ID) =
        "families/$familyId/sharing-policy"

    private fun overviewReads(api: FakeApi) =
        api.requests.count { it == "GET ${overviewPath()}" }

    private fun policyReads(api: FakeApi) =
        api.requests.count { it == "GET ${policyPath()}" }

    private fun putCount(api: FakeApi) =
        api.requests.count { it == "PUT ${policyPath()}" }

    private fun assertOnlyGets() {
        assertTrue(
            "Sharing read fixtures must remain GET-only: ${api.requests}",
            apis.flatMap { it.requests.toList() }.all { it.startsWith("GET ") },
        )
    }

    private fun assertOnlyGetsExcept(method: String, path: String) {
        val requests = apis.flatMap { it.requests.toList() }
        assertTrue(
            "Sharing fixture permits only reads plus $method $path: $requests",
            requests.all { it.startsWith("GET ") || it == "$method $path" },
        )
    }

    private fun await(gate: Gate) {
        compose.waitUntil(5_000) { gate.entered.isCompleted }
    }

    private fun gate() = Gate().also { gates += it }

    private fun newApi() = FakeApi().strict().withFamilyAccess().also { apis += it }

    private data class Controls(
        val overview: AtomicReference<Gate?> = AtomicReference(null),
        val policy: AtomicReference<Gate?> = AtomicReference(null),
    )

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            try {
                release.await()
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
        const val OVERVIEW_FRAME = "sharing-overview-frame"
        const val OVERVIEW_LOADING_BODY = "sharing-overview-loading-body"
        const val OVERVIEW_LOADING_COUNT = "sharing-overview-loading-count"
        const val OVERVIEW_LOADING_ACTIVE = "sharing-overview-loading-active-card"
        const val OVERVIEW_LOADING_CLOSED = "sharing-overview-loading-closed-row"
        const val POLICY_FRAME = "sharing-policy-frame"
        const val POLICY_LOADING_BODY = "sharing-policy-loading-body"
        const val POLICY_LOADING_CARD = "sharing-policy-loading-card"
        const val POLICY_LOADING_INTRO = "sharing-policy-loading-intro"
        const val POLICY_LOADING_TOGGLE = "sharing-policy-loading-toggle"
        const val REFRESH_DELAY_MS = 700L
        const val FIRST_TITLE = "Cardiology packet"
        const val CLOSED_TITLE = "Expired neurology packet"
        const val OVERVIEW =
            """{"items":[{"kind":"document_link","id":"active-one","title":"$FIRST_TITLE","subtitle":"One document","status":"active","created_at":"2026-09-01","expires_at":"2026-09-30","access_count":7,"last_accessed_at":"2026-09-08","password_protected":true},{"kind":"document_link","id":"closed-one","title":"$CLOSED_TITLE","subtitle":"One document","status":"expired","created_at":"2026-08-01","expires_at":"2026-08-15","access_count":2,"password_protected":false}]}"""
    }
}
