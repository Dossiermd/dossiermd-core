package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.CareProviderOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.theme.Motion
import com.dossiermd.ui.theme.Space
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
import kotlin.math.abs

/**
 * Evidence-backed Care team list-loading contract from Android Redesign states-07.
 * The known header stays real; decorative skeleton pixels use test tags, and only
 * [LOADING_DESCRIPTION] is exposed to TalkBack.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CareTeamListStateTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()

    @Before fun setup() {
        api = FakeApi().strict()
        apis += api
    }

    @After fun teardown() {
        gates.forEach { it.open() }
        try {
            apis.forEach { it.assertNoUnmatchedRequests() }
        } finally {
            apis.asReversed().forEach { runCatching { it.stop() } }
        }
    }

    @Test fun delayedReadUsesTheAuthoredRecordRowsWithRealHeaderAndNoSpinner() {
        installFamily(api, FAMILY_ID, AUTHORED_PROVIDERS)
        val gate = gate()
        val repo = repositoryWithProviderGate(api, gate)

        render(repo)
        awaitGate(gate)

        compose.onNodeWithText("Care team", substring = false).assertExists()
        compose.onNodeWithText(
            "Everyone involved in this family's care, grouped by specialty.",
            substring = false,
        ).assertExists()
        compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertExists()
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)
        compose.onNodeWithText("Dr Asha Khan", substring = false).assertDoesNotExist()

        assertAuthoredSkeletonGeometry()
        compose.capture("screen-care-team-loading")

        gate.open()
        compose.awaitText("Dr Asha Khan")
        assertProviderReads(api, FAMILY_ID, 1)
    }

    @Test fun transitionHoldsItsBoundsThrough119msAndSwitchesSemanticsImmediately() {
        installFamily(api, FAMILY_ID, providerList("cp-one", "Dr Asha Khan", "Cardiology"))
        val gate = gate()
        val repo = repositoryWithProviderGate(api, gate)

        render(repo)
        awaitGate(gate)
        assertEquals(120, Motion.SKELETON_MS)
        val initialFrame = compose.onNodeWithTag(FRAME_TAG, useUnmergedTree = true)
            .getUnclippedBoundsInRoot()

        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { gate.open() }
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()

            // Loaded clinical semantics are authoritative immediately. Only decorative outgoing
            // pixels remain until the short cross-fade reaches its endpoint.
            compose.onAllNodesWithText("Dr Asha Khan", useUnmergedTree = true)
                .assertCountEquals(1)
            compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertDoesNotExist()
            compose.onNodeWithTag(LOADING_BODY_TAG, useUnmergedTree = true).assertExists()
            compose.onNodeWithTag(CONTENT_BODY_TAG, useUnmergedTree = true).assertExists()
            assertEquals(
                initialFrame,
                compose.onNodeWithTag(FRAME_TAG, useUnmergedTree = true)
                    .getUnclippedBoundsInRoot(),
            )

            compose.mainClock.advanceTimeBy(
                (Motion.SKELETON_MS - 1).toLong(),
                ignoreFrameDuration = true,
            )
            compose.waitForIdle()
            compose.onNodeWithTag(LOADING_BODY_TAG, useUnmergedTree = true).assertExists()
            compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertDoesNotExist()
            compose.onAllNodesWithText("Dr Asha Khan", useUnmergedTree = true)
                .assertCountEquals(1)
            assertEquals(
                initialFrame,
                compose.onNodeWithTag(FRAME_TAG, useUnmergedTree = true)
                    .getUnclippedBoundsInRoot(),
            )

            compose.mainClock.advanceTimeBy(1, ignoreFrameDuration = true)
            compose.mainClock.advanceTimeByFrame()
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()

            compose.onNodeWithTag(LOADING_BODY_TAG, useUnmergedTree = true)
                .assertDoesNotExist()
            val finalFrame = compose.onNodeWithTag(FRAME_TAG, useUnmergedTree = true)
                .getUnclippedBoundsInRoot()
            val content = compose.onNodeWithTag(CONTENT_BODY_TAG, useUnmergedTree = true)
                .getUnclippedBoundsInRoot()
            assertEquals(initialFrame.top, finalFrame.top)
            assertTrue("Transition frame should settle from twelve placeholders to one row", finalFrame.bottom < initialFrame.bottom)
            assertTrue(abs((finalFrame.bottom - finalFrame.top).value - (content.bottom - content.top).value) <= 1f)
        } finally {
            gate.open()
            compose.mainClock.autoAdvance = true
        }

        assertProviderReads(api, FAMILY_ID, 1)
    }

    @Test fun identityTupleHardCutsOldProviderBeforeEveryNewRequest() {
        installFamily(api, FAMILY_ID, providerList("cp-old", OLD_PROVIDER, "Cardiology"))
        var repo by mutableStateOf(api.repository())
        var session by mutableStateOf(testSession(role = "viewer"))

        compose.renderScreen { CareTeamScreen(repo, session) }
        compose.awaitText(OLD_PROVIDER)

        api.on(
            providerPath(FAMILY_ID),
            providerList("cp-account", ACCOUNT_PROVIDER, "Cardiology"),
            bodyDelayMs = IDENTITY_DELAY_MS,
        )
        assertIdentityHardCut(OLD_PROVIDER) {
            session = session.copy(me = session.me.copy(id = "next-account"))
        }
        compose.awaitText(ACCOUNT_PROVIDER)

        installFamily(
            api,
            NEXT_FAMILY,
            providerList("cp-family", FAMILY_PROVIDER, "Endocrinology"),
            providerDelayMs = IDENTITY_DELAY_MS,
        )
        assertIdentityHardCut(ACCOUNT_PROVIDER) {
            session = session.copy(activeFamilyId = NEXT_FAMILY)
        }
        compose.awaitText(FAMILY_PROVIDER)

        val nextApi = FakeApi().strict().also { apis += it }
        installFamily(
            nextApi,
            NEXT_FAMILY,
            providerList("cp-repo", REPOSITORY_PROVIDER, "General practice"),
            providerDelayMs = IDENTITY_DELAY_MS,
        )
        val nextRepo = nextApi.repository()
        assertIdentityHardCut(FAMILY_PROVIDER) { repo = nextRepo }
        compose.awaitText(REPOSITORY_PROVIDER)

        assertProviderReads(api, FAMILY_ID, 2)
        assertProviderReads(api, NEXT_FAMILY, 1)
        assertProviderReads(nextApi, NEXT_FAMILY, 1)
    }
    @Test fun permissionDemotionDisposesMountedDetailDialogDraftAndDependencies() {
        val oldProviders =
            """[{"id":"cp-role-old","member_id":"mem-1","name":"$ROLE_OLD_PROVIDER","specialty":"Cardiology","phone":"$ROLE_OLD_PHONE","email":"private@example.test","address":"Private Clinic","notes":"Private note","record_ids":["record-old"],"created_at":"2026-09-01T10:00:00Z"}]"""
        val newProviders =
            """[{"id":"cp-role-new","member_id":"mem-1","name":"$ROLE_NEW_PROVIDER","specialty":"General practice","phone":"$ROLE_NEW_PHONE","email":"current@example.test","address":"Current Clinic","notes":null,"record_ids":["record-new"],"created_at":"2026-09-02T10:00:00Z"}]"""
        api.on("families/$FAMILY_ID/members", MEMBERS.replace("Robert Ellison", ROLE_OLD_MEMBER))
            .on(
                "families/$FAMILY_ID/records",
                """[{"id":"record-old","member_id":"mem-1","record_type":"condition","title":"$ROLE_OLD_CONDITION","details":{}}]""",
            )
            .on(providerPath(FAMILY_ID), oldProviders)
            .on("families/$FAMILY_ID/care-providers/cp-role-old", "{}", statusCode = 503)
        val repo = api.repository()
        var session by mutableStateOf(testSession(role = "owner"))

        compose.renderScreen { CareTeamScreen(repo, session) }
        compose.awaitText(ROLE_OLD_PROVIDER)
        compose.onNodeWithText(ROLE_OLD_PROVIDER, substring = false).performClick()
        compose.awaitText(ROLE_OLD_PHONE)
        compose.awaitText("For $ROLE_OLD_MEMBER")
        compose.awaitText("Treats $ROLE_OLD_CONDITION")
        compose.onNodeWithContentDescription("Edit $ROLE_OLD_PROVIDER")
            .performScrollTo()
            .performClick()
        compose.awaitText("Edit provider")
        compose.onNodeWithText("Name", substring = false).performTextReplacement(ROLE_PRIVATE_DRAFT)
        compose.onNodeWithText("Save changes", substring = false).performClick()
        compose.awaitText("Could not save this provider. Your details are still here.")
        compose.onNodeWithText(ROLE_PRIVATE_DRAFT, substring = false).assertExists()

        api.on("families/$FAMILY_ID/members", MEMBERS.replace("Robert Ellison", ROLE_NEW_MEMBER))
            .on(
                "families/$FAMILY_ID/records",
                """[{"id":"record-new","member_id":"mem-1","record_type":"condition","title":"$ROLE_NEW_CONDITION","details":{}}]""",
            )
            .on(
                providerPath(FAMILY_ID),
                newProviders,
                bodyDelayMs = IDENTITY_DELAY_MS,
            )

        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { session = session.copy(role = "viewer") }
            advanceUntilHardCut(ROLE_OLD_PROVIDER)
            compose.waitForIdle()
            listOf(
                ROLE_OLD_PROVIDER,
                ROLE_OLD_PHONE,
                ROLE_OLD_MEMBER,
                ROLE_OLD_CONDITION,
                ROLE_PRIVATE_DRAFT,
                "Could not save this provider. Your details are still here.",
            ).forEach { oldValue ->
                compose.onAllNodesWithText(oldValue, substring = true, useUnmergedTree = true)
                    .assertCountEquals(0)
            }
            compose.onAllNodes(isDialog()).assertCountEquals(0)
            compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertExists()
        } finally {
            compose.mainClock.autoAdvance = true
        }

        compose.awaitText(ROLE_NEW_PROVIDER)
        compose.onNodeWithText(ROLE_NEW_PROVIDER, substring = false).performClick()
        compose.awaitText(ROLE_NEW_PHONE)
        compose.onNodeWithText("For $ROLE_NEW_MEMBER", substring = false).assertExists()
        compose.onNodeWithText("Treats $ROLE_NEW_CONDITION", substring = false).assertExists()
        compose.onNodeWithContentDescription("Edit $ROLE_NEW_PROVIDER").assertDoesNotExist()
        compose.onNodeWithContentDescription("Remove $ROLE_NEW_PROVIDER").assertDoesNotExist()
        compose.onNodeWithText("Add provider", substring = false).assertDoesNotExist()
        assertProviderReads(api, FAMILY_ID, 2)
        assertEquals(
            1,
            api.requests.count {
                it == "PATCH families/$FAMILY_ID/care-providers/cp-role-old"
            },
        )
    }


    @Test fun failedReadIsTruthfulAndOneRetryCanResolveToTheCustomEmptyState() {
        installFamily(api, FAMILY_ID, "{}", providerStatus = 503)
        val repo = api.repository()

        render(repo, role = "owner")
        compose.awaitText(ERROR_TITLE)

        compose.onNodeWithText(ERROR_DESCRIPTION, substring = false).assertExists()
        compose.onNodeWithText("HTTP 503", substring = true).assertExists()
        compose.onNodeWithText("Try again", substring = false).assertIsEnabled()
        compose.onAllNodesWithText("pull", substring = true, ignoreCase = true)
            .assertCountEquals(0)
        compose.onNodeWithText("No providers yet", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Add provider", substring = false).assertDoesNotExist()
        assertProviderReads(api, FAMILY_ID, 1)

        api.on(providerPath(FAMILY_ID), "[]")
        compose.onNodeWithText("Try again", substring = false).performClick()

        compose.awaitText("No providers yet")
        compose.onNodeWithText(
            "Add your GP, specialists and pharmacy so contact details are always at hand — and shareable in an emergency.",
            substring = false,
        ).assertExists()
        compose.onNodeWithText("Add provider", substring = false).assertIsEnabled()
        compose.onNodeWithText(ERROR_TITLE, substring = false).assertDoesNotExist()
        assertProviderReads(api, FAMILY_ID, 2)
    }

    @Test fun aDiscardedNewProviderIsNotThereTheNextTime() {
        installFamily(api, FAMILY_ID, AUTHORED_PROVIDERS)
        render(api.repository(), role = "admin")
        compose.awaitText("Dr Asha Khan")
        compose.onNodeWithText("Add provider").performClick()
        compose.onNode(hasText("Name") and hasSetTextAction()).performTextInput("Dr Typo")
        compose.onAllNodesWithContentDescription("Back").onLast().performClick()
        compose.onNodeWithText("Discard").performClick()
        compose.onNodeWithText("Add a provider").assertDoesNotExist()

        compose.onNodeWithText("Add provider").performClick()
        compose.onNodeWithText("Add a provider").assertExists()
        compose.onNodeWithText("Dr Typo").assertDoesNotExist()
    }

    private fun render(repo: DossierMDRepository, role: String = "viewer") {
        compose.renderScreen { CareTeamScreen(repo, testSession(role = role)) }
    }

    private fun assertAuthoredSkeletonGeometry() {
        compose.onNodeWithTag(FRAME_TAG, useUnmergedTree = true).assertExists()
        compose.onNodeWithTag(LOADING_BODY_TAG, useUnmergedTree = true).assertExists()
        val sections = compose.onAllNodesWithTag(LOADING_SECTION_TAG, useUnmergedTree = true)
        val rows = compose.onAllNodesWithTag(LOADING_ROW_TAG, useUnmergedTree = true)
        val copy = compose.onAllNodesWithTag(LOADING_COPY_TAG, useUnmergedTree = true)
        val titles = compose.onAllNodesWithTag(LOADING_TITLE_TAG, useUnmergedTree = true)
        val subtitles = compose.onAllNodesWithTag(LOADING_SUBTITLE_TAG, useUnmergedTree = true)
        sections.assertCountEquals(2)
        rows.assertCountEquals(12)
        copy.assertCountEquals(12)
        titles.assertCountEquals(12)
        subtitles.assertCountEquals(12)

        val sectionBounds = (0 until 2).map { sections[it].getUnclippedBoundsInRoot() }
        val rowBounds = (0 until 12).map { rows[it].getUnclippedBoundsInRoot() }
        val copyBounds = (0 until 12).map { copy[it].getUnclippedBoundsInRoot() }
        val titleBounds = (0 until 12).map { titles[it].getUnclippedBoundsInRoot() }
        val subtitleBounds = (0 until 12).map { subtitles[it].getUnclippedBoundsInRoot() }
        val rowsPerSection = sectionBounds.map { section ->
            rowBounds.count { row -> row.top >= section.top && row.bottom <= section.bottom }
        }
        assertEquals(listOf(6, 6), rowsPerSection)
        sectionBounds.forEachIndexed { index, section ->
            val firstRow = rowBounds[index * 6]
            assertTrue(
                "Section $index must begin with a record row, not an invented heading placeholder",
                abs((firstRow.top - section.top).value - Space.cardPaddingV.value) <= 1f,
            )
        }

        val expectedTitleFractions = listOf(
            .78f, .62f, .84f, .58f, .71f, .66f,
            .46f, .38f, .52f, .34f, .44f, .40f,
        )
        val expectedSubtitleFractions = List(6) { .44f } + List(6) { .36f }
        rowBounds.indices.forEach { index ->
            val row = rowBounds[index]
            val textBars = copyBounds[index]
            val rowWidth = (row.right - row.left).value
            val titleFraction = (titleBounds[index].right - titleBounds[index].left).value / rowWidth
            val subtitleFraction =
                (subtitleBounds[index].right - subtitleBounds[index].left).value / rowWidth
            assertTrue(
                "Skeleton row $index must keep the canonical ${Space.hitTarget.value.toInt()}dp record-row minimum",
                abs((row.bottom - row.top).value - Space.hitTarget.value) <= 1f,
            )
            assertTrue(
                "Skeleton row $index must not reserve an icon/leading slot",
                abs(textBars.left.value - row.left.value) <= 1f,
            )
            assertEquals(
                "Skeleton title width $index must match the authored array",
                expectedTitleFractions[index],
                titleFraction,
                .02f,
            )
            assertEquals(
                "Skeleton subtitle width $index must match its authored section",
                expectedSubtitleFractions[index],
                subtitleFraction,
                .02f,
            )
        }
    }

    private fun assertIdentityHardCut(previousProvider: String, mutate: () -> Unit) {
        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle(mutate)
            advanceUntilHardCut(previousProvider)
            compose.waitForIdle()
            assertOldProviderIsGone(previousProvider)
        } finally {
            compose.mainClock.autoAdvance = true
        }
    }

    private fun advanceUntilHardCut(previousProvider: String) {
        val startedAt = compose.mainClock.currentTime
        compose.mainClock.advanceTimeUntil(timeoutMillis = (Motion.SKELETON_MS - 1).toLong()) {
            compose.onAllNodesWithText(previousProvider, useUnmergedTree = true)
                .fetchSemanticsNodes().isEmpty() &&
                compose.onAllNodesWithContentDescription(LOADING_DESCRIPTION)
                    .fetchSemanticsNodes().isNotEmpty()
        }
        assertTrue(
            "The identity subtree must dispose before the 120 ms loading cross-fade can finish",
            compose.mainClock.currentTime - startedAt < Motion.SKELETON_MS,
        )
    }

    private fun assertOldProviderIsGone(name: String) {
        compose.onAllNodesWithText(name, useUnmergedTree = true).assertCountEquals(0)
        compose.onNodeWithContentDescription(LOADING_DESCRIPTION).assertExists()
    }

    private fun repositoryWithProviderGate(api: FakeApi, gate: Gate): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun careProviders(
                familyId: String,
                memberId: String?,
                limit: Int,
                cursor: String?,
            ): retrofit2.Response<List<CareProviderOut>> {
                val providers = raw.careProviders(familyId, memberId, limit, cursor)
                gate.hold()
                return providers
            }
        })
        return repo
    }

    private fun installFamily(
        api: FakeApi,
        familyId: String,
        providers: String,
        providerStatus: Int = 200,
        providerDelayMs: Long = 0,
    ) {
        api.on("families/$familyId/members", MEMBERS)
            .on("families/$familyId/records", "[]")
            .on(providerPath(familyId), providers, providerStatus, providerDelayMs)
    }

    private fun assertProviderReads(api: FakeApi, familyId: String, expected: Int) {
        val request = "GET ${providerPath(familyId)}"
        compose.waitUntil(5_000) { api.requests.count { it == request } >= expected }
        assertEquals("One provider GET is allowed per read attempt", expected, api.requests.count { it == request })
    }

    private fun awaitGate(gate: Gate) {
        compose.waitUntil(5_000) { gate.entered.isCompleted }
    }

    private fun gate() = Gate().also { gates += it }

    private fun providerPath(familyId: String) = "families/$familyId/care-providers"

    private fun providerList(id: String, name: String, specialty: String) =
        "[${provider(id, name, specialty)}]"

    private fun provider(id: String, name: String, specialty: String) =
        """{"id":"$id","member_id":"mem-1","name":"$name","specialty":"$specialty","phone":"01865 555 210","email":"care@example.test","address":"Northgate Clinic","notes":null,"record_ids":[],"created_at":"2026-09-01T10:00:00Z"}"""

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            release.await()
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        const val NEXT_FAMILY = "fam-2"
        const val IDENTITY_DELAY_MS = 750L
        const val LOADING_DESCRIPTION = "Loading care team"
        const val ERROR_TITLE = "Could not load care team"
        const val ERROR_DESCRIPTION =
            "The care team is unavailable right now. No provider details were changed."

        const val FRAME_TAG = "care-team-list-frame"
        const val LOADING_BODY_TAG = "care-team-loading-body"
        const val LOADING_SECTION_TAG = "care-team-loading-section"
        const val LOADING_ROW_TAG = "care-team-loading-row"
        const val LOADING_COPY_TAG = "care-team-loading-copy"
        const val LOADING_TITLE_TAG = "care-team-loading-title"
        const val LOADING_SUBTITLE_TAG = "care-team-loading-subtitle"
        const val CONTENT_BODY_TAG = "care-team-content-body"

        const val OLD_PROVIDER = "Dr Previous Account"
        const val ACCOUNT_PROVIDER = "Dr Current Account"
        const val FAMILY_PROVIDER = "Dr Current Family"
        const val REPOSITORY_PROVIDER = "Dr Current Repository"
        const val ROLE_OLD_PROVIDER = "Dr Private Detail"
        const val ROLE_NEW_PROVIDER = "Dr Current Detail"
        const val ROLE_OLD_PHONE = "0111 222 333"
        const val ROLE_NEW_PHONE = "0444 555 666"
        const val ROLE_OLD_MEMBER = "Previous Patient"
        const val ROLE_NEW_MEMBER = "Current Patient"
        const val ROLE_OLD_CONDITION = "Private linked condition"
        const val ROLE_NEW_CONDITION = "Current condition"
        const val ROLE_PRIVATE_DRAFT = "Private draft provider"

        val AUTHORED_PROVIDERS = listOf(
            providerLiteral("cp-1", "Dr Asha Khan", "Cardiology"),
            providerLiteral("cp-2", "Dr Beatrice Lin", "Cardiology"),
            providerLiteral("cp-3", "Dr Cora Wells", "Cardiology"),
            providerLiteral("cp-4", "Dr Dev Shah", "Cardiology"),
            providerLiteral("cp-5", "Dr Erin Cole", "Cardiology"),
            providerLiteral("cp-6", "Dr Farah Noor", "Cardiology"),
            providerLiteral("cp-7", "Dr Grace Liu", "Endocrinology"),
            providerLiteral("cp-8", "Dr Hugo Reid", "Endocrinology"),
            providerLiteral("cp-9", "Dr Imani Jones", "Endocrinology"),
            providerLiteral("cp-10", "Dr Jonas King", "Endocrinology"),
            providerLiteral("cp-11", "Dr Kara Moss", "Endocrinology"),
            providerLiteral("cp-12", "Dr Luca Park", "Endocrinology"),
        ).joinToString(",", "[", "]")

        const val MEMBERS =
            """[{"id":"mem-1","display_name":"Robert Ellison","relationship_label":"Self","is_self":true,"user_id":"user-1","sex":"male","birth_year":1970,"birth_date":"1970-01-01","is_deceased":false,"deceased_on":null,"deceased_on_approximate":false,"blood_type":"O+","has_photo":false,"linked_unit_name":null,"journal_visibility":"private"}]"""

        fun providerLiteral(id: String, name: String, specialty: String) =
            """{"id":"$id","member_id":"mem-1","name":"$name","specialty":"$specialty","phone":"01865 555 210","email":"care@example.test","address":"Northgate Clinic","notes":null,"record_ids":[],"created_at":"2026-09-01T10:00:00Z"}"""
    }
}
