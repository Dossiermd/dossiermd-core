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
import com.dossiermd.data.CareProviderOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.Motion
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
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

/**
 * Care Team's adaptive selection contract. CareTeamListStateTest remains the owner of loading
 * geometry and repository/account/family/role hard cuts (including mounted drafts and errors).
 * This suite adds only the 839/840 pane boundary, stable-id reconciliation, the self-member
 * identity axis, and authorization rejection from a mounted provider action. The directory is
 * family-wide and has no ActivePerson filter, so session.selfMemberId is its only existing,
 * non-invented person identity; it is an ownership key here, not an API filter.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CareTeamAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val gates = mutableListOf<Gate>()

    @Before
    fun setup() {
        api = FakeApi().strict()
        installFamily(providers = BOTH_PROVIDERS)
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
    fun at839UsesExclusiveRealContactDetailAndBackReturnsToListBeforeShell() {
        lateinit var activity: ComponentActivity
        var atCareTeam by mutableStateOf(true)
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atCareTeam) { atCareTeam = false }
            if (atCareTeam) {
                CareTeamScreen(repo, testSession(selfMemberId = FIRST_MEMBER_ID))
            } else {
                androidx.compose.material3.Text("Outside care team")
            }
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertDoesNotExist()
        compose.onNodeWithText(FIRST_NAME, substring = false).performClick()

        compose.awaitText(FIRST_PHONE)
        compose.onNodeWithText(SECOND_NAME, substring = false).assertDoesNotExist()
        assertFirstRealDetail()
        compose.onNodeWithContentDescription("Back").assertExists()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.awaitText(SECOND_NAME)
        compose.onNodeWithText(FIRST_PHONE, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Outside care team", substring = false).assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Outside care team", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RetainsListReplacesRealDetailAndBackLeavesDestination() {
        lateinit var activity: ComponentActivity
        var atCareTeam by mutableStateOf(true)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atCareTeam) { atCareTeam = false }
            if (atCareTeam) {
                CareTeamScreen(repo, testSession(selfMemberId = FIRST_MEMBER_ID))
            } else {
                androidx.compose.material3.Text("Outside care team")
            }
        }
        compose.awaitText(SECOND_NAME)

        compose.onNodeWithText(FIRST_NAME, substring = false).performClick()
        compose.awaitText(FIRST_PHONE)
        compose.awaitText("For $FIRST_MEMBER")
        compose.awaitText("Treats $FIRST_CONDITION")

        compose.onNodeWithText(SECOND_NAME, substring = false).assertExists()
        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(SECOND_NAME) and isSelectable()).assertIsNotSelected()
        val listLeft = compose.onNode(hasText(SECOND_NAME) and isSelectable())
            .fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_PHONE, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("provider detail must be right of the retained directory", detailLeft > listLeft)
        assertFirstRealDetail()
        compose.capture("care-team-adaptive-840-provider-pane")

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.awaitText(SECOND_PHONE)
        compose.onNodeWithText(FIRST_NAME, substring = false).assertExists()
        compose.onNodeWithText(FIRST_PHONE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SECOND_EMAIL, substring = false).assertExists()
        compose.onNodeWithText("For $SECOND_MEMBER", substring = false).assertExists()
        compose.onNodeWithText("Treats $SECOND_CONDITION", substring = false).assertExists()
        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_NAME) and isSelectable()).assertIsSelected()
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Outside care team", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840DarkLargeCapturesTheSelectedProviderPane() {
        val repo = api.repository()
        compose.renderScreen(
            widthDp = 840,
            heightDp = 900,
            theme = ThemeMode.DARK,
            fontScale = 2f,
        ) {
            CareTeamScreen(repo, testSession(selfMemberId = FIRST_MEMBER_ID))
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(FIRST_NAME) and isSelectable()).performClick()
        compose.awaitText(FIRST_PHONE)
        compose.awaitText("For $FIRST_MEMBER")
        compose.awaitText("Treats $FIRST_CONDITION")
        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertIsSelected()
        compose.onNodeWithText(SECOND_NAME, substring = false).assertExists()
        assertFirstRealDetail()
        compose.capture("care-team-adaptive-840-provider-pane-dark-large")
        assertOnlyGets()
    }

    @Test
    fun at840RestoresAStableSelectedProviderId() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                CareTeamScreen(repo, testSession(selfMemberId = FIRST_MEMBER_ID))
            }
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.awaitText(SECOND_PHONE)
        val readsBeforeRestore = providerReads()
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            providerReads() > readsBeforeRestore && compose.countOf(SECOND_PHONE) > 0
        }
        compose.onNodeWithText(FIRST_NAME, substring = false).assertExists()
        compose.onNode(hasText(SECOND_NAME) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("Contact & details", ignoreCase = true).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RestorationRejectsAProviderIdMissingFromTheCurrentDirectory() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                CareTeamScreen(repo, testSession(selfMemberId = FIRST_MEMBER_ID))
            }
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.awaitText(SECOND_PHONE)
        val readsBeforeRestore = providerReads()
        installFamily(providers = FIRST_PROVIDER)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            providerReads() > readsBeforeRestore &&
                compose.onAllNodes(hasText(FIRST_NAME) and isSelectable())
                    .fetchSemanticsNodes().size == 1 &&
                compose.countOf(SECOND_NAME) == 0 &&
                compose.countOf("Select a provider") == 1
        }
        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(SECOND_PHONE, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Contact & details", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText("Select a provider", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun selfMemberIdentityChangeHardCutsSelectionAndLinkedClinicalCopy() {
        val repo = api.repository()
        var session by mutableStateOf(testSession(selfMemberId = FIRST_MEMBER_ID))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CareTeamScreen(repo, session)
        }
        compose.awaitText(SECOND_NAME)

        compose.onNodeWithText(FIRST_NAME, substring = false).performClick()
        compose.awaitText(FIRST_PHONE)
        assertFirstRealDetail()

        installFamily(
            providers = CURRENT_PROVIDER,
            members = CURRENT_MEMBERS,
            records = CURRENT_RECORDS,
            providerDelayMs = IDENTITY_DELAY_MS,
        )
        compose.mainClock.autoAdvance = false
        try {
            val startedAt = compose.mainClock.currentTime
            compose.runOnIdle {
                session = session.copy(selfMemberId = CURRENT_MEMBER_ID)
            }
            compose.mainClock.advanceTimeUntil(
                timeoutMillis = (Motion.SKELETON_MS - 1).toLong(),
            ) {
                compose.onAllNodesWithText(
                    FIRST_NAME,
                    useUnmergedTree = true,
                ).fetchSemanticsNodes().isEmpty() &&
                    compose.onAllNodesWithContentDescription("Loading care team")
                        .fetchSemanticsNodes().isNotEmpty()
            }
            assertTrue(
                "A person-owner change must dispose the old pane before its 120 ms fade endpoint",
                compose.mainClock.currentTime - startedAt < Motion.SKELETON_MS,
            )
            assertGone(
                FIRST_NAME,
                SECOND_NAME,
                FIRST_PHONE,
                FIRST_EMAIL,
                FIRST_ADDRESS,
                FIRST_MEMBER,
                FIRST_CONDITION,
                FIRST_NOTES,
            )
            compose.onNodeWithContentDescription("Loading care team").assertExists()
        } finally {
            compose.mainClock.autoAdvance = true
        }

        compose.awaitText(CURRENT_NAME)
        compose.onNode(hasText(CURRENT_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(CURRENT_PHONE, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Select a provider", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellableOldSelfMemberReadCannotRepopulateTheNewOwnerDirectory() {
        val lateOld = gate()
        val repo = repositoryHoldingFirstProviderRead(lateOld)
        var session by mutableStateOf(testSession(selfMemberId = FIRST_MEMBER_ID))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CareTeamScreen(repo, session)
        }
        await(lateOld)

        installFamily(
            providers = CURRENT_PROVIDER,
            members = CURRENT_MEMBERS,
            records = CURRENT_RECORDS,
        )
        compose.runOnIdle {
            session = session.copy(selfMemberId = CURRENT_MEMBER_ID)
        }

        compose.awaitText(CURRENT_NAME)
        compose.onNode(hasText(CURRENT_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Select a provider", substring = false).assertExists()
        assertGone(FIRST_NAME, SECOND_NAME, FIRST_PHONE, FIRST_NOTES)

        lateOld.open()
        compose.waitUntil(5_000) { lateOld.exited.isCompleted }
        compose.waitForIdle()

        compose.onNodeWithText(CURRENT_NAME, substring = false).assertExists()
        compose.onNode(hasText(CURRENT_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Select a provider", substring = false).assertExists()
        assertGone(FIRST_NAME, SECOND_NAME, FIRST_PHONE, FIRST_NOTES)
        assertEquals(2, providerReads())
        assertOnlyGets()
    }

    @Test
    fun mountedPatch401UsesTheSelectedProviderBodyAndScreenRetryDoesNotReplayIt() {
        api.onMethod(providerPath(SECOND_ID), "PATCH", "{}", statusCode = 401)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CareTeamScreen(repo, testSession(role = "owner", selfMemberId = FIRST_MEMBER_ID))
        }
        compose.awaitText(SECOND_NAME)

        compose.onNode(hasText(SECOND_NAME) and isSelectable()).performClick()
        compose.awaitText(SECOND_PHONE)
        compose.onNodeWithContentDescription("Edit $SECOND_NAME").performClick()
        compose.onNodeWithText(
            "Notes (optional — clinic hours, who to ask for)",
            substring = false,
        ).performTextReplacement(UPDATED_SECOND_NOTES)
        compose.onNodeWithText("Save changes", substring = false).performClick()

        compose.waitUntil(5_000) {
            api.requests.count { it == "PATCH ${providerPath(SECOND_ID)}" } == 1 &&
                compose.countOf("Could not load care team") > 0
        }
        compose.onNodeWithText("Could not load care team", substring = false).assertExists()
        assertGone(
            FIRST_NAME,
            SECOND_NAME,
            SECOND_PHONE,
            UPDATED_SECOND_NOTES,
            "Contact & details",
            "Edit provider",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertExactSecondPatch()

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_NAME)
        assertNoProviderSelected()
        compose.onNodeWithText(SECOND_PHONE, substring = false).assertDoesNotExist()
        assertExactSecondPatch()
        assertOnlyGetsExceptSecondPatch()
    }

    @Test
    fun mountedDelete401HardCutsBothPanesAndRetryCannotRestoreSelection() {
        deleteAuthorizationHardCut()
    }

    @Test
    fun providerRefresh403AfterDeleteHardCutsAndRetryCannotRestoreSelection() {
        api.onMethod(providerPath(FIRST_ID), "DELETE", "", statusCode = 204)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CareTeamScreen(repo, testSession(role = "owner", selfMemberId = FIRST_MEMBER_ID))
        }
        compose.awaitText(SECOND_NAME)

        compose.onNodeWithText(FIRST_NAME, substring = false).performClick()
        compose.awaitText(FIRST_PHONE)
        compose.onNodeWithContentDescription("Remove $FIRST_NAME").performScrollTo().performClick()
        compose.onNodeWithText("Remove this provider?", substring = false).assertExists()
        api.on(providerPath(), "{}", statusCode = 403)
        compose.onNode(
            hasText("Remove", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()

        awaitAuthorizationHardCut()
        assertProtectedProviderCopyIsGone()
        assertExactFirstDelete()

        api.on(providerPath(), BOTH_PROVIDERS)
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_NAME)
        assertNoProviderSelected()
        assertOnlyGetsExceptDelete()
    }

    private fun deleteAuthorizationHardCut() {
        api.onMethod(providerPath(FIRST_ID), "DELETE", "{}", statusCode = 401)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            CareTeamScreen(repo, testSession(role = "owner", selfMemberId = FIRST_MEMBER_ID))
        }
        compose.awaitText(SECOND_NAME)

        compose.onNodeWithText(FIRST_NAME, substring = false).performClick()
        compose.awaitText(FIRST_PHONE)
        compose.onNodeWithContentDescription("Remove $FIRST_NAME").performScrollTo().performClick()
        compose.onNodeWithText("Remove this provider?", substring = false).assertExists()
        compose.onNode(
            hasText("Remove", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()

        awaitAuthorizationHardCut()
        assertProtectedProviderCopyIsGone()
        assertExactFirstDelete()

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_NAME)
        assertNoProviderSelected()
        assertOnlyGetsExceptDelete()
    }

    private fun awaitAuthorizationHardCut() {
        compose.waitUntil(20_000) {
            compose.countOf("Could not load care team") > 0 &&
                compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty()
        }
    }

    private fun assertProtectedProviderCopyIsGone() {
        assertGone(
            FIRST_NAME,
            SECOND_NAME,
            FIRST_PHONE,
            FIRST_EMAIL,
            FIRST_ADDRESS,
            FIRST_MEMBER,
            FIRST_CONDITION,
            FIRST_NOTES,
        )
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
    }

    private fun assertExactFirstDelete() {
        assertEquals(
            1,
            api.requests.count { it == "DELETE ${providerPath(FIRST_ID)}" },
        )
        assertEquals(
            listOf(""),
            api.requestBodies
                .filter { (method, path, _) ->
                    method == "DELETE" && path == providerPath(FIRST_ID)
                }
                .map { it.third },
        )
    }

    private fun assertExactSecondPatch() {
        val writes = api.requestBodies.filter { (method, path, _) ->
            method == "PATCH" && path == providerPath(SECOND_ID)
        }
        assertEquals(1, writes.size)
        assertEquals(
            JsonParser.parseString(EXPECTED_SECOND_PATCH),
            JsonParser.parseString(writes.single().third),
        )
    }

    private fun assertNoProviderSelected() {
        compose.onNode(hasText(FIRST_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_NAME) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Contact & details", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText(FIRST_PHONE, substring = false).assertDoesNotExist()
    }

    private fun assertFirstRealDetail() {
        // The linked condition comes from a separate records read that can land after the provider.
        compose.awaitText("Treats $FIRST_CONDITION")
        compose.onNodeWithText("Contact & details", ignoreCase = true).assertExists()
        compose.onNodeWithText(FIRST_PHONE, substring = false).assertExists()
        compose.onNodeWithText(FIRST_EMAIL, substring = false).assertExists()
        compose.onNodeWithText(FIRST_ADDRESS, substring = false).assertExists()
        compose.onNodeWithText("For $FIRST_MEMBER", substring = false).assertExists()
        compose.onNodeWithText("Treats $FIRST_CONDITION", substring = false).assertExists()
        compose.onNodeWithText(FIRST_NOTES, substring = false).assertExists()
    }

    private fun assertGone(vararg values: String) {
        values.forEach { value ->
            compose.onAllNodesWithText(
                value,
                substring = true,
                useUnmergedTree = true,
            ).assertCountEquals(0)
        }
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    private fun assertOnlyGets() {
        compose.waitForIdle()
        assertTrue(
            "Selection-only adaptive reads must stay GET-only: ${api.requests.joinToString()}",
            api.requests.all { it.startsWith("GET ") },
        )
    }

    private fun assertOnlyGetsExceptDelete() {
        compose.waitForIdle()
        assertTrue(
            "The rejection fixture permits only reads plus its exact delete: " +
                api.requests.joinToString(),
            api.requests.all {
                it.startsWith("GET ") || it == "DELETE ${providerPath(FIRST_ID)}"
            },
        )
    }

    private fun assertOnlyGetsExceptSecondPatch() {
        compose.waitForIdle()
        assertTrue(
            "The rejection fixture permits only reads plus its exact patch: " +
                api.requests.joinToString(),
            api.requests.all {
                it.startsWith("GET ") || it == "PATCH ${providerPath(SECOND_ID)}"
            },
        )
    }

    private fun providerReads() =
        api.requests.count { it == "GET ${providerPath()}" }

    private fun repositoryHoldingFirstProviderRead(gate: Gate): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        val holdFirst = java.util.concurrent.atomic.AtomicBoolean(true)
        repo.rebindApi(object : ApiService by raw {
            override suspend fun careProviders(
                familyId: String,
                memberId: String?,
                limit: Int,
                cursor: String?,
            ): retrofit2.Response<List<CareProviderOut>> {
                val result = raw.careProviders(familyId, memberId, limit, cursor)
                if (holdFirst.compareAndSet(true, false)) gate.hold()
                return result
            }
        })
        return repo
    }

    private fun await(gate: Gate) {
        compose.waitUntil(5_000) { gate.entered.isCompleted }
    }

    private fun gate() = Gate().also { gates += it }

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            try {
                withContext(NonCancellable) { release.await() }
            } finally {
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private fun installFamily(
        providers: String,
        members: String = MEMBERS,
        records: String = RECORDS,
        providerDelayMs: Long = 0,
    ) {
        api.on("families/$FAMILY_ID/members", members)
            .on("families/$FAMILY_ID/records", records)
            .on(providerPath(), providers, bodyDelayMs = providerDelayMs)
    }

    private fun providerPath(providerId: String? = null): String =
        "families/$FAMILY_ID/care-providers" +
            if (providerId == null) "" else "/$providerId"

    private companion object {
        const val IDENTITY_DELAY_MS = 750L

        const val FIRST_ID = "provider-a"
        const val FIRST_NAME = "Dr Ada North"
        const val FIRST_PHONE = "0111 222 333"
        const val FIRST_EMAIL = "ada@example.test"
        const val FIRST_ADDRESS = "North Clinic"
        const val FIRST_NOTES = "Call the cardiology desk before visiting."
        const val FIRST_MEMBER_ID = "member-a"
        const val FIRST_MEMBER = "Alex North"
        const val FIRST_CONDITION = "Familial cardiomyopathy"

        const val SECOND_NAME = "Dr Bea South"
        const val SECOND_ID = "provider-b"
        const val SECOND_PHONE = "0444 555 666"
        const val SECOND_EMAIL = "bea@example.test"
        const val SECOND_MEMBER = "Bailey South"
        const val SECOND_CONDITION = "Migraine"

        const val CURRENT_MEMBER_ID = "member-c"
        const val CURRENT_NAME = "Dr Current Person"
        const val CURRENT_PHONE = "0777 888 999"
        const val UPDATED_SECOND_NOTES = "Updated referral details."

        const val MEMBERS =
            """[{"id":"member-a","display_name":"Alex North","is_self":true},{"id":"member-b","display_name":"Bailey South","is_self":false}]"""
        const val RECORDS =
            """[{"id":"condition-a","member_id":"member-a","record_type":"condition","title":"Familial cardiomyopathy","details":{}},{"id":"condition-b","member_id":"member-b","record_type":"condition","title":"Migraine","details":{}}]"""

        const val FIRST_PROVIDER =
            """[{"id":"provider-a","member_id":"member-a","name":"Dr Ada North","specialty":"Cardiology","phone":"0111 222 333","email":"ada@example.test","address":"North Clinic","notes":"Call the cardiology desk before visiting.","record_ids":["condition-a"],"created_at":"2026-09-01T10:00:00Z"}]"""
        const val SECOND_PROVIDER =
            """{"id":"provider-b","member_id":"member-b","name":"Dr Bea South","specialty":"Neurology","phone":"0444 555 666","email":"bea@example.test","address":"South Clinic","notes":"Use the direct clinic line.","record_ids":["condition-b"],"created_at":"2026-09-02T10:00:00Z"}"""
        const val BOTH_PROVIDERS =
            """[{"id":"provider-a","member_id":"member-a","name":"Dr Ada North","specialty":"Cardiology","phone":"0111 222 333","email":"ada@example.test","address":"North Clinic","notes":"Call the cardiology desk before visiting.","record_ids":["condition-a"],"created_at":"2026-09-01T10:00:00Z"},$SECOND_PROVIDER]"""

        const val CURRENT_MEMBERS =
            """[{"id":"member-c","display_name":"Current Person","is_self":true}]"""
        const val CURRENT_RECORDS =
            """[{"id":"condition-c","member_id":"member-c","record_type":"condition","title":"Current condition","details":{}}]"""
        const val CURRENT_PROVIDER =
            """[{"id":"provider-c","member_id":"member-c","name":"Dr Current Person","specialty":"General practice","phone":"0777 888 999","email":"current@example.test","address":"Current Clinic","notes":null,"record_ids":["condition-c"],"created_at":"2026-09-03T10:00:00Z"}]"""

        const val EXPECTED_SECOND_PATCH =
            """{"member_id":"member-b","name":"Dr Bea South","specialty":"Neurology","phone":"0444 555 666","email":"bea@example.test","address":"South Clinic","notes":"Updated referral details.","record_ids":["condition-b"]}"""
    }
}
