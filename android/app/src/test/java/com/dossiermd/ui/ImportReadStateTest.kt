package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.HealthSourceOut
import com.dossiermd.ui.theme.Motion
import com.dossiermd.ui.theme.Space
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
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.atomic.AtomicReference
import kotlin.math.abs

/**
 * Import's registered-source read is only one row of an otherwise usable screen. These tests keep
 * the real Retrofit/repository boundary and hold only that response, so a generic appended list
 * skeleton cannot satisfy the contract accidentally.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ImportReadStateTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()

    @Before fun setup() {
        api = newApi()
    }

    @After fun teardown() {
        gates.forEach { it.open() }
        try {
            apis.forEach { it.assertNoUnmatchedRequests() }
        } finally {
            apis.asReversed().forEach { runCatching { it.stop() } }
        }
    }

    @Test fun theHeaderChipIsThePagesOnlyPersonPicker() {
        // Import data is person-scoped, so its header carries the person chip. The file card used
        // to add "Whose readings?" chips of its own, which could send a file to someone other than
        // the person the header — and the history beneath it — names.
        api
            .on(
                "families/$FAMILY_ID/members",
                """[{"id":"$SELF","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"},""" +
                    """{"id":"$NEXT_SELF","display_name":"Maya Ellison"}]""",
            )
            .on(
                "families/$FAMILY_ID/import-runs",
                """{"runs":[],"limits":{"max_import_rows":50000,"max_parse_rows":200000,"max_upload_mb":25}}""",
            )
            .onQuery(healthPath(FAMILY_ID), mapOf("member_id" to SELF), source("source-1", SELF, "Pixel 9", 42))
        ActivePerson.memberId = null
        val vm = testViewModel(api.repository())

        compose.renderScreen(heightDp = 1_200) { ImportDataScreen(vm, testSession()) }
        compose.awaitText("1 source for Robert Ellison")

        compose.onNodeWithText("Generic CSV", substring = false).performScrollTo().assertHasClickAction()
        compose.onNodeWithText("Whose readings?", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Maya Ellison", substring = false).assertDoesNotExist()
    }

    @Test fun pendingSourceReadReplacesOnlyTheRegisteredSourceRow() {
        installFamily(api, FAMILY_ID, SELF, "Robert Ellison", source("source-1", SELF, "Pixel 9", 42))
        val gate = gate()
        val repo = gatedRepository(api, AtomicReference(gate))
        var documentsOpened = false
        var integrationsOpened = false
        val vm = testViewModel(repo)

        compose.renderScreen {
            ImportDataScreen(
                vm,
                testSession(),
                onOpenDocuments = { documentsOpened = true },
                onOpenIntegrations = { integrationsOpened = true },
            )
        }
        awaitGate(gate)
        compose.awaitText(
            "Importing for Robert Ellison — bring readings in from a file you already have. The sources and history below are Robert Ellison's too.",
        )
        // Only the held source read may still be loading when its row is counted below.
        compose.settleFakeApi()

        compose.onNodeWithText("Import", substring = false).assertExists()
        listOf(
            "Generic CSV", "Apple Health", "Google Fit (Takeout)",
            "FreeStyle Libre (LibreView)", "Dexcom (Clarity)", "Fitbit (Takeout)",
            "Garmin Connect", "Lab report PDF",
        )
            .forEach { label ->
                compose.onNodeWithText(label, substring = false)
                    .performScrollTo()
                    .assertHasClickAction()
            }
        compose.onNodeWithText("Manage in Health Connect", substring = false)
            .performScrollTo()
            .assertHasClickAction()
        compose.onNodeWithText("Connected sources", substring = false).assertExists()
        compose.onNodeWithText("Integrations", substring = false)
            .performScrollTo()
            .assertHasClickAction()
            .performClick()
        compose.onNodeWithText("Lab report PDF", substring = false)
            .performScrollTo()
            .performClick()
        compose.runOnIdle {
            assertTrue(documentsOpened)
            assertTrue(integrationsOpened)
        }

        compose.onAllNodesWithContentDescription(LOADING_DESCRIPTION).assertCountEquals(1)
        compose.onAllNodes(
            SemanticsMatcher.keyIsDefined(SemanticsProperties.ContentDescription),
            useUnmergedTree = true,
        ).assertCountEquals(1)
        compose.onNodeWithContentDescription(LEGACY_GENERIC_LOADING_DESCRIPTION).assertDoesNotExist()
        compose.onAllNodesWithTag(LOADING_ROW_TAG, useUnmergedTree = true).assertCountEquals(1)
        compose.onAllNodesWithTag(LOADING_TITLE_TAG, useUnmergedTree = true).assertCountEquals(1)
        compose.onAllNodesWithTag(LOADING_SUBTITLE_TAG, useUnmergedTree = true).assertCountEquals(1)
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)
        compose.onAllNodesWithText("Registered sources", substring = false).assertCountEquals(0)
        compose.onAllNodesWithText("Checking…", substring = false).assertCountEquals(0)
        compose.onNodeWithText("Pixel 9", substring = false).assertDoesNotExist()

        val row = compose.onNodeWithTag(LOADING_ROW_TAG, useUnmergedTree = true)
        val copy = compose.onNodeWithTag(LOADING_COPY_TAG, useUnmergedTree = true)
        val title = compose.onNodeWithTag(LOADING_TITLE_TAG, useUnmergedTree = true)
        val subtitle = compose.onNodeWithTag(LOADING_SUBTITLE_TAG, useUnmergedTree = true)
        row.assert(!hasClickAction())
        val rowBounds = row.getUnclippedBoundsInRoot()
        val copyBounds = copy.getUnclippedBoundsInRoot()
        val titleBounds = title.getUnclippedBoundsInRoot()
        val subtitleBounds = subtitle.getUnclippedBoundsInRoot()
        assertEquals(Space.hitTarget.value, (rowBounds.bottom - rowBounds.top).value, 1f)
        assertEquals(rowBounds.left.value, copyBounds.left.value, 1f)
        assertEquals(copyBounds.left.value, titleBounds.left.value, 1f)
        assertEquals(copyBounds.left.value, subtitleBounds.left.value, 1f)
        assertTrue(
            "The source title bar should be wider than its subtitle",
            (titleBounds.right - titleBounds.left).value >
                (subtitleBounds.right - subtitleBounds.left).value,
        )
        row.performScrollTo()
        compose.capture("import-source-loading")

        gate.open()
        compose.awaitText("1 source for Robert Ellison")
        assertReads(api, FAMILY_ID, 1)
    }

    @Test fun loadedRowTakesSemanticsImmediatelyAndOutgoingPixelsEndAfter120ms() {
        installFamily(api, FAMILY_ID, SELF, "Robert Ellison", source("source-1", SELF, "Pixel 9", 42))
        val gate = gate()
        val repo = gatedRepository(api, AtomicReference(gate))

        render(repo, testSession())
        awaitGate(gate)
        compose.awaitText("Robert Ellison")
        assertEquals(120, Motion.SKELETON_MS)
        val initialFrame = compose.onNodeWithTag(FRAME_TAG, useUnmergedTree = true)
            .getUnclippedBoundsInRoot()
        val integrations = compose.onNodeWithText("Integrations", substring = false)
            .getUnclippedBoundsInRoot()

        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { gate.open() }
            // This gate encloses the real Retrofit call, unlike the already-fetched response
            // gates used by the other loading-transition suites. Wait for network completion
            // without advancing virtual animation time, then install the target on one frame.
            awaitCompletion(gate)
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()

            compose.onNodeWithText("1 source for Robert Ellison", substring = false).assertExists()
            compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertDoesNotExist()
            compose.onNodeWithTag(LOADING_ROW_TAG, useUnmergedTree = true).assertExists()
            compose.onNodeWithTag(CONTENT_ROW_TAG, useUnmergedTree = true).assertExists()

            compose.mainClock.advanceTimeBy(
                (Motion.SKELETON_MS - 1).toLong(),
                ignoreFrameDuration = true,
            )
            compose.waitForIdle()
            compose.onNodeWithTag(LOADING_ROW_TAG, useUnmergedTree = true).assertExists()
            compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertDoesNotExist()
            compose.onNodeWithText("1 source for Robert Ellison", substring = false).assertExists()
            assertEquals(
                initialFrame,
                compose.onNodeWithTag(FRAME_TAG, useUnmergedTree = true)
                    .getUnclippedBoundsInRoot(),
            )
            assertEquals(
                integrations,
                compose.onNodeWithText("Integrations", substring = false)
                    .getUnclippedBoundsInRoot(),
            )

            compose.mainClock.advanceTimeBy(1, ignoreFrameDuration = true)
            compose.mainClock.advanceTimeByFrame()
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()

            compose.onNodeWithTag(LOADING_ROW_TAG, useUnmergedTree = true).assertDoesNotExist()
            compose.onNodeWithTag(CONTENT_ROW_TAG, useUnmergedTree = true).assertExists()
            val finalFrame = compose.onNodeWithTag(FRAME_TAG, useUnmergedTree = true)
                .getUnclippedBoundsInRoot()
            assertTrue(abs((finalFrame.top - initialFrame.top).value) <= 1f)
            assertTrue(
                abs(
                    (finalFrame.bottom - finalFrame.top).value -
                        (initialFrame.bottom - initialFrame.top).value,
                ) <= 1f,
            )
        } finally {
            gate.open()
            compose.mainClock.autoAdvance = true
        }
        assertReads(api, FAMILY_ID, 1)
    }

    @Test fun largeTextLoadingRowMatchesTheLoadedRowGeometry() {
        installFamily(api, FAMILY_ID, SELF, "Robert Ellison", source("source-1", SELF, "Pixel 9", 42))
        val gate = gate()
        val repo = gatedRepository(api, AtomicReference(gate))
        val vm = testViewModel(repo)

        compose.renderScreen(heightDp = 1_200, fontScale = 2f) {
            ImportDataScreen(vm, testSession())
        }
        awaitGate(gate)
        compose.awaitText("Robert Ellison")
        val loadingRow = compose.onNodeWithTag(LOADING_ROW_TAG, useUnmergedTree = true)
            .performScrollTo()
            .getUnclippedBoundsInRoot()
        val loadingFrame = compose.onNodeWithTag(FRAME_TAG, useUnmergedTree = true)
            .getUnclippedBoundsInRoot()

        gate.open()
        compose.awaitText("1 source for Robert Ellison")
        compose.waitForIdle()

        val loadedRow = compose.onNodeWithTag(CONTENT_ROW_TAG, useUnmergedTree = true)
            .getUnclippedBoundsInRoot()
        val loadedFrame = compose.onNodeWithTag(FRAME_TAG, useUnmergedTree = true)
            .getUnclippedBoundsInRoot()
        assertTrue((loadingRow.bottom - loadingRow.top).value >= Space.hitTarget.value)
        assertEquals(
            (loadingRow.bottom - loadingRow.top).value,
            (loadedRow.bottom - loadedRow.top).value,
            1f,
        )
        assertEquals(
            (loadingFrame.bottom - loadingFrame.top).value,
            (loadedFrame.bottom - loadedFrame.top).value,
            1f,
        )
        assertReads(api, FAMILY_ID, 1)
    }

    @Test fun completeIdentitySwitchHardCutsExpandedDataAndRejectsTheLateOldRefresh() {
        installFamily(api, FAMILY_ID, SELF, "Previous Patient", source("source-old", SELF, OLD_SOURCE, 17))
        val oldNextGate = AtomicReference<Gate?>()
        val oldRepo = gatedRepository(api, oldNextGate)
        var vm by mutableStateOf(testViewModel(oldRepo))
        var session by mutableStateOf(testSession())

        compose.renderScreen { ImportDataScreen(vm, session) }
        compose.awaitText("1 source for Previous Patient")
        compose.onNodeWithText("Registered sources", substring = false).performClick()
        compose.awaitText(OLD_SOURCE)

        val lateOld = gate()
        api.onQuery(
            healthPath(FAMILY_ID),
            mapOf("member_id" to SELF),
            source("source-late", SELF, LATE_OLD_SOURCE, 18),
        )
        oldNextGate.set(lateOld)
        pullDown()
        awaitGate(lateOld)

        val nextApi = newApi()
        installFamily(nextApi, NEXT_FAMILY, NEXT_SELF, "Current Patient", source("source-new", NEXT_SELF, NEW_SOURCE, 23))
        val nextGate = gate()
        val nextRepo = gatedRepository(nextApi, AtomicReference(nextGate))
        val nextVm = testViewModel(nextRepo)
        compose.runOnIdle {
            vm = nextVm
            session = testSession(selfMemberId = NEXT_SELF).copy(
                me = session.me.copy(id = "user-2"),
                activeFamilyId = NEXT_FAMILY,
            )
        }
        awaitGate(nextGate)

        assertGone("Previous Patient", "1 source for Previous Patient", OLD_SOURCE, LATE_OLD_SOURCE)
        compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertExists()
        compose.onNodeWithTag(LOADING_ROW_TAG, useUnmergedTree = true).assertExists()

        compose.runOnIdle { lateOld.open() }
        awaitCompletion(lateOld)
        compose.waitForIdle()
        assertGone("Previous Patient", "1 source for Previous Patient", OLD_SOURCE, LATE_OLD_SOURCE)
        compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertExists()

        nextGate.open()
        compose.awaitText("1 source for Current Patient")
        compose.onNodeWithText("Registered sources", substring = false).performClick()
        compose.awaitText(NEW_SOURCE)
        assertGone(OLD_SOURCE, LATE_OLD_SOURCE)
        assertReads(api, FAMILY_ID, 2)
        assertReads(nextApi, NEXT_FAMILY, 1)
    }

    @Test fun retainedRefreshKeepsLoadedRowsAndNeverReentersTheSkeleton() {
        installFamily(api, FAMILY_ID, SELF, "Robert Ellison", source("source-1", SELF, OLD_SOURCE, 42))
        val nextGate = AtomicReference<Gate?>()
        val repo = gatedRepository(api, nextGate)

        render(repo, testSession())
        compose.awaitText("1 source for Robert Ellison")
        compose.onNodeWithText("Registered sources", substring = false).performClick()
        compose.awaitText(OLD_SOURCE)

        val refreshGate = gate()
        api.onQuery(
            healthPath(FAMILY_ID),
            mapOf("member_id" to SELF),
            source("source-2", SELF, NEW_SOURCE, 55),
        )
        nextGate.set(refreshGate)
        pullDown()
        awaitGate(refreshGate)

        compose.onNodeWithText(OLD_SOURCE, substring = false).assertExists()
        compose.onNodeWithText("1 source for Robert Ellison", substring = false).assertExists()
        compose.onAllNodesWithContentDescription(LOADING_DESCRIPTION).assertCountEquals(0)
        compose.onAllNodesWithTag(LOADING_ROW_TAG, useUnmergedTree = true).assertCountEquals(0)

        refreshGate.open()
        compose.awaitText(NEW_SOURCE)
        compose.onNodeWithText(OLD_SOURCE, substring = false).assertDoesNotExist()
        compose.onAllNodesWithContentDescription(LOADING_DESCRIPTION).assertCountEquals(0)
        assertReads(api, FAMILY_ID, 2)
    }

    @Test fun failedPullNoticeClearsOnlyWhenTheRetriedSourcesArrive() {
        installFamily(api, FAMILY_ID, SELF, "Robert Ellison", source("source-1", SELF, OLD_SOURCE, 42))
        val nextGate = AtomicReference<Gate?>()
        render(gatedRepository(api, nextGate), testSession())
        compose.awaitText("1 source for Robert Ellison")
        compose.onNodeWithText("Registered sources", substring = false).performClick()
        compose.awaitText(OLD_SOURCE)

        api.on(healthPath(FAMILY_ID), "{}", statusCode = 503)
        pullDown()
        compose.awaitText("Showing registered sources from")

        val retry = gate()
        api.on(healthPath(FAMILY_ID), "[]")
            .onQuery(healthPath(FAMILY_ID), mapOf("member_id" to SELF), source("source-2", SELF, "Garmin Connect", 55))
        nextGate.set(retry)
        compose.onNodeWithText("Retry", substring = false).performClick()
        awaitGate(retry)

        // Garmin is also a file-format choice: its presence cannot signal a completed sources read.
        compose.onAllNodesWithText("Garmin Connect", substring = false).assertCountEquals(1)
        compose.onNodeWithText("Remove Garmin Connect", substring = false).assertDoesNotExist()
        compose.onNodeWithText(OLD_SOURCE, substring = false).assertExists()
        compose.onNodeWithText("Showing registered sources from", substring = true).assertExists()

        retry.open()
        compose.awaitText("Remove Garmin Connect")
        compose.onAllNodesWithText("Garmin Connect", substring = false).assertCountEquals(2)
        compose.onNodeWithText(OLD_SOURCE, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Showing registered sources from", substring = true).assertDoesNotExist()
        assertReads(api, FAMILY_ID, 3)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    private fun render(repo: DossierMDRepository, session: com.dossiermd.data.Session) {
        val vm = testViewModel(repo)
        compose.renderScreen { ImportDataScreen(vm, session) }
    }

    private fun installFamily(
        targetApi: FakeApi,
        familyId: String,
        memberId: String,
        memberName: String,
        sourceBody: String,
    ) {
        targetApi
            .on(
                "families/$familyId/members",
                """[{"id":"$memberId","display_name":"$memberName","is_self":true,"user_id":"user-1"}]""",
            )
            // The import-history card on this page reads its own list.
            .on(
                "families/$familyId/import-runs",
                """{"runs":[],"limits":{"max_import_rows":50000,"max_parse_rows":200000,"max_upload_mb":25}}""",
            )
            .onQuery(healthPath(familyId), mapOf("member_id" to memberId), sourceBody)
    }

    private fun gatedRepository(
        targetApi: FakeApi,
        nextGate: AtomicReference<Gate?>,
    ): DossierMDRepository {
        val repo = targetApi.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun healthSources(
                familyId: String,
                memberId: String?,
            ): List<HealthSourceOut> {
                val gate = nextGate.getAndSet(null)
                if (gate == null) return raw.healthSources(familyId, memberId)
                return withContext(NonCancellable) {
                    gate.observeRequest()
                    gate.awaitResponse()
                    try {
                        raw.healthSources(familyId, memberId)
                    } finally {
                        gate.observeCompletion()
                    }
                }
            }
        })
        return repo
    }

    private fun pullDown() {
        compose.onNodeWithTag(PULL_REFRESH_TAG).performTouchInput {
            swipe(
                start = percentOffset(.5f, .28f),
                end = percentOffset(.5f, .86f),
                durationMillis = 700,
            )
        }
        compose.waitForIdle()
    }

    private fun awaitGate(gate: Gate) {
        compose.waitUntil(5_000) {
            compose.waitForIdle()
            gate.entered.isCompleted
        }
    }

    private fun awaitCompletion(gate: Gate) {
        compose.waitUntil(5_000) {
            compose.waitForIdle()
            gate.completed.isCompleted
        }
    }

    private fun assertGone(vararg values: String) {
        values.forEach { value ->
            compose.onAllNodesWithText(value, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun assertReads(targetApi: FakeApi, familyId: String, count: Int) {
        val health = "GET ${healthPath(familyId)}"
        val members = "GET families/$familyId/members"
        // The import-history card reads its own list on this page. It is not the registered-source
        // read this suite is about, so it is counted out rather than folded into the total.
        val runs = "GET families/$familyId/import-runs"
        assertEquals(count, targetApi.requests.count { it == health })
        assertEquals(1, targetApi.requests.count { it == members })
        assertEquals(
            "Unexpected Import requests: ${targetApi.requests.joinToString()}",
            count + 1,
            targetApi.requests.size - targetApi.requests.count { it == runs },
        )
    }

    private fun source(id: String, memberId: String, label: String, readings: Int) =
        """[{"id":"$id","member_id":"$memberId","kind":"health_connect","label":"$label","reading_count":$readings,"last_synced_at":"2026-09-08T07:05:00Z"}]"""

    private fun healthPath(familyId: String) = "families/$familyId/health-sources"

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun gate() = Gate().also { gates += it }

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        val completed = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()

        fun observeRequest() {
            entered.complete(Unit)
        }

        suspend fun awaitResponse() {
            release.await()
        }

        fun observeCompletion() {
            completed.complete(Unit)
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        const val SELF = "mem-1"
        const val NEXT_SELF = "mem-2"
        const val NEXT_FAMILY = "fam-2"
        const val OLD_SOURCE = "Previous private source"
        const val LATE_OLD_SOURCE = "Late previous source"
        const val NEW_SOURCE = "Current source"
        const val LOADING_DESCRIPTION = "Loading registered sources"
        const val LEGACY_GENERIC_LOADING_DESCRIPTION = "Checking connected sources"
        const val FRAME_TAG = "import-source-row-frame"
        const val LOADING_ROW_TAG = "import-source-loading-row"
        const val LOADING_COPY_TAG = "import-source-loading-copy"
        const val LOADING_TITLE_TAG = "import-source-loading-title"
        const val LOADING_SUBTITLE_TAG = "import-source-loading-subtitle"
        const val CONTENT_ROW_TAG = "import-source-content-row"
        const val PULL_REFRESH_TAG = "dossier-pull-to-refresh"
    }
}
