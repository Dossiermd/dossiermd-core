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
import com.dossiermd.data.ConditionCatalog
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.RecordOut
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.DossierMDTheme
import com.google.gson.JsonParser
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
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
 * Allergies' adaptive record-selection contract. [AllergyThemeRedesignTest] and
 * [com.dossiermd.ui.screens.RecordRedesignTest] remain the owners of theme captures and the
 * severity-section helper. This suite pins the 839/840 behavior boundary, stable-id resolution,
 * the complete repository/account/family/person/effective-role owner, authorization rejection,
 * delayed-read generations, and the existing canonical record editor's exact PATCH/DELETE retry.
 *
 * The destination exposes no local record filter, so no synthetic filter axis is introduced here.
 * It receives a [com.dossiermd.data.Session], not an [AuthState], so mounted 401/403 responses are
 * the observable authentication boundary for this screen.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AllergiesAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()
    private lateinit var previousDateStyle: String

    @Before
    fun setup() {
        previousDateStyle = DateFormatPrefs.dateStyle
        DateFormatPrefs.dateStyle = "ymd"
        ActivePerson.memberId = FIRST_MEMBER_ID
    }

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        ActivePerson.memberId = null
        DateFormatPrefs.dateStyle = previousDateStyle
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun at839PushesTheRealDetailPaneAndEmergencySafetyFirst() {
        lateinit var activity: ComponentActivity
        var atAllergies by mutableStateOf(true)
        val api = installFamily(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atAllergies) { atAllergies = false }
            if (atAllergies) {
                AllergiesScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(SECOND_TITLE)

        assertEmergencySectionIsFirstAndUnique()
        compose.onAllNodesWithTag(PULL_REFRESH_TAG).assertCountEquals(0)
        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).assertDoesNotExist()
        compose.onNodeWithText(FIRST_TITLE, substring = false).performClick()

        // Below the two-pane threshold the detail is PUSHED, not a modal with only "Close"
        // (android/CLAUDE.md, UI conventions). Back returns to the list; a second back leaves.
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Close", substring = false).assertDoesNotExist()
        assertFirstRealDetail()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SECOND_TITLE, substring = false).assertExists()
        compose.onNodeWithText(OUTSIDE, substring = false).assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RetainsTheListReplacesTheSameRealDetailAndBackLeavesDestination() {
        lateinit var activity: ComponentActivity
        var atAllergies by mutableStateOf(true)
        val api = installFamily(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atAllergies) { atAllergies = false }
            if (atAllergies) {
                AllergiesScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(SECOND_TITLE)

        assertEmergencySectionIsFirstAndUnique()
        compose.onAllNodesWithTag(PULL_REFRESH_TAG).assertCountEquals(0)
        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).performClick()

        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(SECOND_TITLE, substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Close", substring = false).assertDoesNotExist()
        assertFirstRealDetail()
        val listLeft = compose.onNode(hasText(SECOND_TITLE) and isSelectable())
            .fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_NOTE, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("allergy detail must be right of the retained safety list", detailLeft > listLeft)
        compose.capture("allergies-adaptive-840-allergy-pane")

        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).performClick()

        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).assertIsSelected()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertDoesNotExist()
        assertSecondRealDetail()
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at1024CapturesTheSelectedAllergyPane() {
        val api = installFamily(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            AllergiesScreen(repo, testSession())
        }
        compose.awaitText(SECOND_TITLE)
        assertEmergencySectionIsFirstAndUnique()

        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).performClick()
        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).assertIsNotSelected()
        assertFirstRealDetail()
        val listLeft = compose.onNode(hasText(SECOND_TITLE) and isSelectable())
            .fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_NOTE, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("allergy detail must be right of the retained safety list", detailLeft > listLeft)
        compose.capture("allergies-adaptive-1024-allergy-pane")
        assertOnlyGets()
    }

    @Test
    fun at840RestoresAStableSelectedAllergyId() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = installFamily(newApi())
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { AllergiesScreen(repo, testSession()) }
        }
        compose.awaitText(SECOND_TITLE)

        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertExists()
        val readsBeforeRestore = recordReads(api)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            recordReads(api) > readsBeforeRestore && compose.countOf(SECOND_NOTE) > 0
        }
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).assertIsSelected()
        assertSecondRealDetail()
        assertOnlyGets()
    }

    @Test
    fun at840RestorationRejectsASelectedIdMissingFromTheCurrentPersonList() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = installFamily(newApi())
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { AllergiesScreen(repo, testSession()) }
        }
        compose.awaitText(SECOND_TITLE)

        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertExists()
        val readsBeforeRestore = recordReads(api)
        installFamily(
            api,
            firstRecords = FIRST_ONLY,
            allRecords = FIRST_ONLY,
        )
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            recordReads(api) > readsBeforeRestore &&
                compose.countOf(SECOND_TITLE) == 0 &&
                compose.countOf(FIRST_TITLE) > 0
        }
        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertOnlyGets()
    }

    @Test
    fun explicitMissingPersonDoesNotFallBackToTheSelfRosterMemberOrReadTheirPhi() {
        ActivePerson.memberId = null
        val api = installFamily(
            newApi(),
            members = SELF_ONLY_MEMBERS,
            firstRecords = FIRST_PERSON_RECORDS,
            allRecords = FIRST_PERSON_RECORDS,
        )
        val repo = api.repository()
        val raw = repo.rawApi
        val recordTargets = java.util.concurrent.CopyOnWriteArrayList<String?>()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun records(
                familyId: String,
                memberId: String?,
                limit: Int?,
                offset: Int?,
            ): List<RecordOut> {
                recordTargets += memberId
                return raw.records(familyId, memberId, limit, offset)
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(
                repo,
                testSession(),
                preselectMemberId = MISSING_MEMBER_ID,
            )
        }

        compose.waitUntil(20_000) {
            compose.countOf(FIRST_TITLE) > 0 ||
                compose.countOf("Add a person to start tracking allergies and intolerances.") > 0
        }

        compose.onNodeWithText("Add a person to start tracking allergies and intolerances.")
            .assertExists()
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertDoesNotExist()
        assertTrue(
            "an explicit missing person must not retarget the self member: $recordTargets",
            FIRST_MEMBER_ID !in recordTargets,
        )
        assertOnlyGets()
    }

    @Test
    fun emptyRosterStillUsesTheSignedInSelfMemberForLegacyCallers() {
        ActivePerson.memberId = null
        val api = installFamily(
            newApi(),
            members = "[]",
            firstRecords = FIRST_PERSON_RECORDS,
            allRecords = FIRST_PERSON_RECORDS,
        )
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, testSession())
        }

        compose.awaitText(SECOND_TITLE)

        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        assertTrue(
            "the legacy empty-roster fallback must remain scoped to the signed-in self member",
            api.requestUrls.any { url ->
                url.contains("/${recordsPath()}") &&
                    url.contains("member_id=$FIRST_MEMBER_ID")
            },
        )
        assertOnlyGets()
    }

    @Test
    fun repositoryAccountAndFamilyChangesHardCutSelectionBeforeDelayedReplacement() {
        val originalApi = installFamily(newApi())
        val replacementApi = installFamily(
            newApi(),
            firstRecords = boundaryRecords(
                REPOSITORY_ID,
                FIRST_MEMBER_ID,
                REPOSITORY_TITLE,
                REPOSITORY_NOTE,
            ),
            allRecords = boundaryRecords(
                REPOSITORY_ID,
                FIRST_MEMBER_ID,
                REPOSITORY_TITLE,
                REPOSITORY_NOTE,
            ),
            recordDelayMs = OWNER_DELAY_MS,
        )
        var repo by mutableStateOf(originalApi.repository())
        var session by mutableStateOf(testSession())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, session)
        }
        compose.awaitText(SECOND_TITLE)
        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()

        compose.runOnIdle { repo = replacementApi.repository() }

        assertGone(FIRST_TITLE, SECOND_TITLE, FIRST_NOTE, SECOND_NOTE)
        compose.awaitText(REPOSITORY_TITLE)
        assertUnselectedWithoutDetail(REPOSITORY_TITLE, REPOSITORY_NOTE)

        compose.onNode(hasText(REPOSITORY_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText(REPOSITORY_NOTE, substring = false).assertExists()
        installFamily(
            replacementApi,
            firstRecords = boundaryRecords(
                ACCOUNT_ID,
                FIRST_MEMBER_ID,
                ACCOUNT_TITLE,
                ACCOUNT_NOTE,
            ),
            allRecords = boundaryRecords(
                ACCOUNT_ID,
                FIRST_MEMBER_ID,
                ACCOUNT_TITLE,
                ACCOUNT_NOTE,
            ),
            recordDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "user-account-2"))
        }

        assertGone(REPOSITORY_TITLE, REPOSITORY_NOTE)
        compose.awaitText(ACCOUNT_TITLE)
        assertUnselectedWithoutDetail(ACCOUNT_TITLE, ACCOUNT_NOTE)

        compose.onNode(hasText(ACCOUNT_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText(ACCOUNT_NOTE, substring = false).assertExists()
        installFamily(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            firstRecords = boundaryRecords(
                FAMILY_RECORD_ID,
                FIRST_MEMBER_ID,
                FAMILY_TITLE,
                FAMILY_NOTE,
            ),
            allRecords = boundaryRecords(
                FAMILY_RECORD_ID,
                FIRST_MEMBER_ID,
                FAMILY_TITLE,
                FAMILY_NOTE,
            ),
            recordDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(activeFamilyId = SECOND_FAMILY_ID) }

        assertGone(ACCOUNT_TITLE, ACCOUNT_NOTE)
        compose.awaitText(FAMILY_TITLE)
        assertUnselectedWithoutDetail(FAMILY_TITLE, FAMILY_NOTE)
        assertOnlyGets()
    }

    @Test
    fun personAndRoleChangesDisposeDetailEditorDraftAndWriteAffordances() {
        val api = installFamily(newApi())
        val repo = api.repository()
        var session by mutableStateOf(testSession(role = "owner"))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, session)
        }
        compose.awaitText(SECOND_TITLE)

        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNodeWithText("Notes (optional)", substring = false)
            .performTextReplacement(PERSON_BOUNDARY_DRAFT)
        compose.onNodeWithText(PERSON_BOUNDARY_DRAFT, substring = false).assertExists()
        installFamily(api, recordDelayMs = OWNER_DELAY_MS)
        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }

        assertGone(
            FIRST_TITLE,
            SECOND_TITLE,
            FIRST_NOTE,
            PERSON_BOUNDARY_DRAFT,
            "Edit record",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.awaitText(SECOND_PERSON_TITLE)
        assertUnselectedWithoutDetail(SECOND_PERSON_TITLE, SECOND_PERSON_NOTE)

        compose.onNode(hasText(SECOND_PERSON_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText(SECOND_PERSON_NOTE, substring = false).assertExists()
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNodeWithText("Notes (optional)", substring = false)
            .performTextReplacement(ROLE_BOUNDARY_DRAFT)
        installFamily(
            api,
            secondRecords = boundaryRecords(
                ROLE_ID,
                SECOND_MEMBER_ID,
                ROLE_TITLE,
                ROLE_NOTE,
            ),
            allRecords = "[$FIRST_RECORD,${boundaryRecord(
                ROLE_ID,
                SECOND_MEMBER_ID,
                ROLE_TITLE,
                ROLE_NOTE,
            )}]",
            recordDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(
            SECOND_PERSON_TITLE,
            SECOND_PERSON_NOTE,
            ROLE_BOUNDARY_DRAFT,
            "Edit record",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.awaitText(ROLE_TITLE)
        assertUnselectedWithoutDetail(ROLE_TITLE, ROLE_NOTE)
        compose.onNode(hasText(ROLE_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText(ROLE_NOTE, substring = false).assertExists()
        compose.onNodeWithText("Edit", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Add allergy or intolerance", substring = false)
            .assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun pendingEditOwnerChangeDisposesDraftBusyAndLateErrorWithoutRetargeting() {
        val api = installFamily(newApi())
        api.onMethod(
            recordPath(SECOND_ID),
            "PATCH",
            "{}",
            statusCode = 503,
            bodyDelayMs = PENDING_WRITE_DELAY_MS,
        )
        val repo = api.repository()
        var session by mutableStateOf(testSession())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, session)
        }
        compose.awaitText(SECOND_TITLE)

        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNodeWithText("Notes (optional)", substring = false)
            .performTextReplacement(PENDING_DRAFT)
        compose.onNode(
            hasText("Save", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.waitUntil(5_000) { patchCount(api, SECOND_ID) == 1 }

        installFamily(
            api,
            firstRecords = boundaryRecords(
                ACCOUNT_ID,
                FIRST_MEMBER_ID,
                ACCOUNT_TITLE,
                ACCOUNT_NOTE,
            ),
            allRecords = boundaryRecords(
                ACCOUNT_ID,
                FIRST_MEMBER_ID,
                ACCOUNT_TITLE,
                ACCOUNT_NOTE,
            ),
            recordDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "pending-owner-2"))
        }

        assertGone(SECOND_TITLE, SECOND_NOTE, PENDING_DRAFT, "Edit record")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.awaitText(ACCOUNT_TITLE)
        compose.waitForIdle()
        assertUnselectedWithoutDetail(ACCOUNT_TITLE, ACCOUNT_NOTE)
        assertGone("Couldn't save the record.", PENDING_DRAFT)
        assertEquals(1, patchCount(api, SECOND_ID))
        assertEquals(0, patchCount(api, ACCOUNT_ID))
        assertExactSecondPatch(api, PENDING_DRAFT, expectedCount = 1)
        assertOnlyGetsExcept("PATCH", recordPath(SECOND_ID))
    }

    @Test
    fun lateNonCancellableOldPersonReadCannotRepopulateTheNewPersonPane() {
        val api = installFamily(newApi())
        val lateOld = gate()
        val repo = repositoryHoldingFirstRecordRead(api, lateOld)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, testSession())
        }
        await(lateOld)

        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }
        compose.awaitText(SECOND_PERSON_TITLE)
        compose.onNode(hasText(SECOND_PERSON_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText(SECOND_PERSON_NOTE, substring = false).assertExists()

        lateOld.open()
        compose.waitUntil(5_000) { lateOld.exited.isCompleted }
        compose.waitForIdle()

        compose.onNode(hasText(SECOND_PERSON_TITLE) and isSelectable()).assertIsSelected()
        compose.onNodeWithText(SECOND_PERSON_NOTE, substring = false).assertExists()
        assertGone(FIRST_TITLE, SECOND_TITLE, FIRST_NOTE, SECOND_NOTE)
        assertTrue("a person change must issue a replacement record read", recordReads(api) >= 2)
        assertOnlyGets()
    }

    @Test
    fun lateOldPerson403CannotHardCutANewAIncarnationAfterAtoBtoA() {
        val api = installFamily(newApi())
        val lateOldA = gate()
        val repo = repositoryHoldingFirstRecordRead(api, lateOldA, rejectionCode = 403)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, testSession())
        }
        await(lateOldA)

        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }
        compose.awaitText(SECOND_PERSON_TITLE)
        assertUnselectedWithoutDetail(SECOND_PERSON_TITLE, SECOND_PERSON_NOTE)

        installFamily(
            api,
            firstRecords = RETURNED_A_RECORDS,
            allRecords = "[$RETURNED_A_RECORD,$SECOND_PERSON_RECORD]",
        )
        compose.runOnIdle { ActivePerson.memberId = FIRST_MEMBER_ID }
        compose.awaitText(RETURNED_A_TITLE)
        compose.onNode(hasText(RETURNED_A_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText(RETURNED_A_NOTE, substring = false).assertExists()

        lateOldA.open()
        compose.waitUntil(5_000) { lateOldA.exited.isCompleted }
        compose.waitForIdle()

        compose.onNode(hasText(RETURNED_A_TITLE) and isSelectable()).assertIsSelected()
        compose.onNodeWithText(RETURNED_A_NOTE, substring = false).assertExists()
        assertGone(FIRST_TITLE, SECOND_TITLE, FIRST_NOTE, SECOND_NOTE, AUTH_ERROR_TITLE)
        assertTrue("A -> B -> A must create three record-read generations", recordReads(api) >= 3)
        assertOnlyGets()
    }

    @Test
    fun mountedPatch401HardCutsBothPanesAndScreenRetryNeverReplaysTheEdit() {
        val api = installFamily(newApi())
        api.onMethod(recordPath(SECOND_ID), "PATCH", "{}", statusCode = 401)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_TITLE)

        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNodeWithText("Notes (optional)", substring = false)
            .performTextReplacement(AUTH_EDIT_NOTE)
        compose.onNode(
            hasText("Save", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()

        compose.waitUntil(5_000) {
            patchCount(api, SECOND_ID) == 1 && compose.countOf(AUTH_ERROR_TITLE) > 0
        }
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = true).assertExists()
        assertGone(
            FIRST_TITLE,
            SECOND_TITLE,
            SECOND_NOTE,
            AUTH_EDIT_NOTE,
            "Edit record",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertExactSecondPatch(api, AUTH_EDIT_NOTE, expectedCount = 1)

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_TITLE)
        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertDoesNotExist()
        assertEquals("screen retry must not replay the rejected edit", 1, patchCount(api, SECOND_ID))
        assertOnlyGetsExcept("PATCH", recordPath(SECOND_ID))
    }

    @Test
    fun wrappedCatalog403HardCutsTheOpenEditorAndItsDraft() {
        val api = installFamily(newApi())
        val repo = api.repository()
        val raw = repo.rawApi
        val catalogCalls = AtomicInteger(0)
        // The editor's title debounce (280ms) fires the catalog read as soon as the sheet is on
        // screen, and the sheet's enter animation advances the test clock past it — so without
        // this gate the 403 can hard-cut the editor BEFORE the draft is typed, and the test would
        // prove only half of its name. Hold the rejection until the draft exists.
        val releaseCatalog = CompletableDeferred<Unit>()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun conditionCatalog(
                familyId: String,
                q: String?,
                category: String?,
            ): ConditionCatalog {
                catalogCalls.incrementAndGet()
                releaseCatalog.await()
                throw IllegalStateException(
                    "wrapped catalog rejection",
                    httpRejection(403),
                )
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_TITLE)

        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNodeWithText("Notes (optional)", substring = false)
            .performTextReplacement(CATALOG_AUTH_DRAFT)
        compose.awaitText(CATALOG_AUTH_DRAFT)
        releaseCatalog.complete(Unit)
        compose.waitUntil(5_000) { compose.countOf(AUTH_ERROR_TITLE) > 0 }
        compose.waitForIdle()

        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = true).assertExists()
        assertGone(
            FIRST_TITLE,
            SECOND_TITLE,
            SECOND_NOTE,
            CATALOG_AUTH_DRAFT,
            "Edit record",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals(1, catalogCalls.get())
        assertOnlyGets()
    }

    @Test
    fun directDialogUsage401HardCutsTheOpenAddDraft() {
        val api = installFamily(newApi())
        val repo = api.repository()
        val raw = repo.rawApi
        val usageCalls = AtomicInteger(0)
        val rejectionGate = gate()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun usage(familyId: String): UsageOut {
                return if (usageCalls.incrementAndGet() == 1) {
                    raw.usage(familyId)
                } else {
                    rejectionGate.hold()
                    throw httpRejection(401)
                }
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_TITLE)
        compose.waitUntil(5_000) { usageCalls.get() == 1 }

        compose.onNodeWithText("Add allergy or intolerance", substring = false)
            .performClick()
        await(rejectionGate)
        compose.onNodeWithText("Title", substring = false)
            .performTextInput(USAGE_AUTH_DRAFT)
        rejectionGate.open()
        compose.waitUntil(5_000) { rejectionGate.exited.isCompleted }
        compose.waitForIdle()

        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = true).assertExists()
        assertGone(
            FIRST_TITLE,
            SECOND_TITLE,
            USAGE_AUTH_DRAFT,
            "Add record",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals(2, usageCalls.get())
        assertOnlyGets()
    }

    @Test
    fun failedEditRetriesTheExactSelectedBodyAndDisappearanceClearsSelection() {
        val api = installFamily(newApi())
        api.onMethod(recordPath(SECOND_ID), "PATCH", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_TITLE)

        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNodeWithText("Notes (optional)", substring = false)
            .performTextReplacement(UPDATED_SECOND_NOTE)
        compose.onNode(
            hasText("Save", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.awaitText("Couldn't save the record.")

        compose.onNodeWithText(UPDATED_SECOND_NOTE, substring = false).assertExists()
        assertExactSecondPatch(api, UPDATED_SECOND_NOTE, expectedCount = 1)
        api.onMethod(
            recordPath(SECOND_ID),
            "PATCH",
            updatedSecondRecord(UPDATED_SECOND_NOTE),
            statusCode = 200,
        )
        installFamily(api, firstRecords = FIRST_ONLY, allRecords = FIRST_ONLY)
        compose.onNode(
            hasText("Save", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()

        compose.waitUntil(20_000) {
            patchCount(api, SECOND_ID) == 2 && compose.countOf(SECOND_TITLE) == 0
        }
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).assertIsNotSelected()
        assertGone(SECOND_TITLE, SECOND_NOTE, UPDATED_SECOND_NOTE, "Couldn't save the record.")
        assertExactSecondPatch(api, UPDATED_SECOND_NOTE, expectedCount = 2)
        assertOnlyGetsExcept("PATCH", recordPath(SECOND_ID))
    }

    @Test
    fun failedDeleteRetriesTheExactSelectedIdWithEmptyBodiesAndClearsSelection() {
        val api = installFamily(newApi())
        api.onMethod(
            recordPath(SECOND_ID),
            "DELETE",
            "{}",
            statusCode = 503,
            bodyDelayMs = DELETE_DELAY_MS,
        )
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AllergiesScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_TITLE)

        compose.onNode(hasText(SECOND_TITLE) and isSelectable()).performClick()
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNodeWithText("Delete record", substring = false)
            .performScrollTo()
            .performClick()
        assertEquals(0, deleteCount(api, SECOND_ID))
        compose.onNodeWithText("Tap again to delete", substring = false).performClick()
        compose.awaitText("Couldn't delete the record.")

        compose.onNodeWithText("Tap again to delete", substring = false)
            .performScrollTo()
            .assertIsDisplayed()
            .assertIsEnabled()
        api.onMethod(recordPath(SECOND_ID), "DELETE", "", statusCode = 204)
        installFamily(api, firstRecords = FIRST_ONLY, allRecords = FIRST_ONLY)
        compose.onNodeWithText("Tap again to delete", substring = false)
            .performScrollTo()
            .performClick()

        compose.waitUntil(20_000) {
            deleteCount(api, SECOND_ID) == 2 && compose.countOf(SECOND_TITLE) == 0
        }
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNode(hasText(FIRST_TITLE) and isSelectable()).assertIsNotSelected()
        assertGone(SECOND_TITLE, SECOND_NOTE, "Couldn't delete the record.")
        assertEquals(
            listOf("", ""),
            api.requestBodies
                .filter { (method, path, _) ->
                    method == "DELETE" && path == recordPath(SECOND_ID)
                }
                .map { it.third },
        )
        assertEquals(0, deleteCount(api, FIRST_ID))
        assertOnlyGetsExcept("DELETE", recordPath(SECOND_ID))
    }

    private fun assertEmergencySectionIsFirstAndUnique() {
        val emergencyTop = compose.onNodeWithText(EMERGENCY_SECTION, substring = false)
            .fetchSemanticsNode().boundsInRoot.top
        val routineTop = compose.onNodeWithText(ACTIVE_SECTION, substring = false)
            .fetchSemanticsNode().boundsInRoot.top
        assertTrue("the emergency safety section must precede routine active allergies", emergencyTop < routineTop)
        compose.onAllNodesWithText(FIRST_TITLE, substring = false).assertCountEquals(1)
    }

    private fun assertFirstRealDetail() {
        // The detail renders LABELLED rows, not raw "severity: life-threatening" strings:
        // a label above its value, which is what the drawing shows and what a
        // screen reader can announce.
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()
        // The SectionCard title ("Allergy"/"Intolerance") is announced in its natural case now
        // (Common.kt's SectionLabel a11y fix: `.uppercase()` is visual-only, semantics carry the
        // original string via `clearAndSetSemantics`) — unlike AllergyDetailRow's plain field
        // labels below (REACTION/SEVERITY/…), which still expose their uppercase glyphs as-is.
        compose.onNodeWithText("Allergy", substring = false).assertExists()
        compose.onNodeWithText("REACTION", substring = false).assertExists()
        compose.onNodeWithText(FIRST_REACTION, substring = false).assertExists()
        compose.onNodeWithText("SEVERITY", substring = false).assertExists()
        // The severity word is also the LIST row's status tag when both panes are on screen,
        // so this is "at least one", scoped by the SEVERITY label above it.
        compose.onAllNodesWithText("Life-threatening", substring = false).onLast().assertExists()
        compose.onNodeWithText("PATTERN", substring = false).assertExists()
        compose.onNodeWithText("Episodic", substring = false).assertExists()
        compose.onNodeWithText("ADVICE", substring = false).assertExists()
        compose.onNodeWithText(FIRST_ADVICE, substring = false).assertExists()
        compose.onNodeWithText("RECORDED", substring = false).assertExists()
        compose.onNodeWithText("2026-08-14", substring = false).assertExists()
        compose.onNodeWithText("Edit", substring = false).assertExists()
    }

    private fun assertSecondRealDetail() {
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertExists()
        // See assertFirstRealDetail's note: the SectionCard title is announced in natural case.
        compose.onNodeWithText("Intolerance", substring = false).assertExists()
        compose.onNodeWithText("REACTION", substring = false).assertExists()
        compose.onNodeWithText(SECOND_REACTION, substring = false).assertExists()
        compose.onNodeWithText("SEVERITY", substring = false).assertExists()
        compose.onAllNodesWithText("Moderate", substring = false).onLast().assertExists()
        compose.onNodeWithText("PATTERN", substring = false).assertExists()
        compose.onNodeWithText("Perennial (year-round)", substring = false).assertExists()
        compose.onNodeWithText("ADVICE", substring = false).assertExists()
        compose.onNodeWithText(SECOND_ADVICE, substring = false).assertExists()
        compose.onNodeWithText("RECORDED", substring = false).assertExists()
        compose.onNodeWithText("2026-07-04", substring = false).assertExists()
        compose.onNodeWithText("Edit", substring = false).assertExists()
    }

    private fun assertUnselectedWithoutDetail(row: String, note: String) {
        compose.onNode(hasText(row) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(note, substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    private fun assertGone(vararg values: String) {
        values.forEach { value ->
            compose.onAllNodesWithText(
                value,
                substring = true,
                useUnmergedTree = true,
            ).assertCountEquals(0)
        }
    }

    private fun assertExactSecondPatch(
        api: FakeApi,
        note: String,
        expectedCount: Int,
    ) {
        val writes = api.requestBodies.filter { (method, path, _) ->
            method == "PATCH" && path == recordPath(SECOND_ID)
        }
        assertEquals(expectedCount, writes.size)
        val expected = JsonParser.parseString(expectedSecondPatch(note))
        writes.forEach { write ->
            assertEquals(expected, JsonParser.parseString(write.third))
        }
    }

    private fun assertOnlyGets() {
        compose.waitForIdle()
        val requests = apis.flatMap { it.requests.toList() }
        assertTrue(
            "selection-only Allergies requests must remain GET-only: ${requests.joinToString()}",
            requests.all { it.startsWith("GET ") },
        )
    }

    private fun assertOnlyGetsExcept(method: String, path: String) {
        compose.waitForIdle()
        val requests = apis.flatMap { it.requests.toList() }
        assertTrue(
            "Allergies fixture permits only reads plus $method $path: ${requests.joinToString()}",
            requests.all { it.startsWith("GET ") || it == "$method $path" },
        )
    }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun installFamily(
        api: FakeApi,
        familyId: String = FAMILY_ID,
        members: String = MEMBERS,
        firstRecords: String = FIRST_PERSON_RECORDS,
        secondRecords: String = SECOND_PERSON_RECORDS,
        allRecords: String = BOTH_FAMILY_RECORDS,
        recordDelayMs: Long = 0,
    ) = api
        .on(membersPath(familyId), members)
        .on(recordsPath(familyId), allRecords, bodyDelayMs = recordDelayMs)
        .onQuery(
            recordsPath(familyId),
            mapOf("member_id" to FIRST_MEMBER_ID),
            firstRecords,
        )
        .onQuery(
            recordsPath(familyId),
            mapOf("member_id" to SECOND_MEMBER_ID),
            secondRecords,
        )
        .on(usagePath(familyId), "{}")
        .on(catalogPath(familyId), """{"concepts":[]}""")

    private fun membersPath(familyId: String = FAMILY_ID) = "families/$familyId/members"

    private fun recordsPath(familyId: String = FAMILY_ID) = "families/$familyId/records"

    private fun usagePath(familyId: String = FAMILY_ID) = "families/$familyId/usage"

    private fun catalogPath(familyId: String = FAMILY_ID) =
        "families/$familyId/condition-catalog"

    private fun recordPath(id: String, familyId: String = FAMILY_ID) =
        "${recordsPath(familyId)}/$id"

    private fun recordReads(api: FakeApi, familyId: String = FAMILY_ID) =
        api.requests.count { it == "GET ${recordsPath(familyId)}" }

    private fun patchCount(api: FakeApi, id: String) =
        api.requests.count { it == "PATCH ${recordPath(id)}" }

    private fun deleteCount(api: FakeApi, id: String) =
        api.requests.count { it == "DELETE ${recordPath(id)}" }

    private fun repositoryHoldingFirstRecordRead(
        api: FakeApi,
        gate: Gate,
        rejectionCode: Int? = null,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        val holdFirst = AtomicBoolean(true)
        repo.rebindApi(object : ApiService by raw {
            override suspend fun records(
                familyId: String,
                memberId: String?,
                limit: Int?,
                offset: Int?,
            ): List<RecordOut> {
                val result = raw.records(familyId, memberId, limit, offset)
                if (holdFirst.compareAndSet(true, false)) {
                    withContext(NonCancellable) {
                        gate.hold()
                        if (rejectionCode != null) {
                            throw HttpException(
                                Response.error<String>(
                                    rejectionCode,
                                    "{}".toResponseBody(),
                                ),
                            )
                        }
                    }
                }
                return result
            }
        })
        return repo
    }

    private fun await(gate: Gate) {
        compose.waitUntil(5_000) { gate.entered.isCompleted }
    }

    private fun httpRejection(code: Int) = HttpException(
        Response.error<String>(code, "{}".toResponseBody()),
    )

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

    private fun boundaryRecords(
        id: String,
        memberId: String,
        title: String,
        note: String,
    ) = "[${boundaryRecord(id, memberId, title, note)}]"

    private fun boundaryRecord(
        id: String,
        memberId: String,
        title: String,
        note: String,
    ) =
        """{"id":"$id","member_id":"$memberId","record_type":"allergy","occurred_on":"2026-06-01","occurred_on_approximate":false,"ended_on":null,"title":"$title","body":"$note","is_hereditary":false,"inheritance_pattern":null,"code_system":null,"code":null,"code_display":null,"details":{"reaction":"Boundary reaction","severity":"mild","pattern":"episodic"},"exclude_from_processing":false}"""

    private fun updatedSecondRecord(note: String) =
        """{"id":"$SECOND_ID","member_id":"$FIRST_MEMBER_ID","record_type":"intolerance","occurred_on":"2026-07-04","occurred_on_approximate":false,"ended_on":null,"title":"$SECOND_TITLE","body":"$note","is_hereditary":false,"inheritance_pattern":null,"code_system":null,"code":null,"code_display":null,"details":{"reaction":"$SECOND_REACTION","severity":"moderate","pattern":"perennial","advice":"$SECOND_ADVICE"},"exclude_from_processing":false}"""

    // The full editor names every date key (nulls included) and, keeping the saved (empty)
    // coding, omits the coding triad.
    private fun expectedSecondPatch(note: String) =
        """{"member_id":"$FIRST_MEMBER_ID","record_type":"intolerance","title":"$SECOND_TITLE","body":"$note","date_precision":"day","occurred_on":"2026-07-04","occurred_year":null,"occurred_on_approximate":false,"ended_on":null,"is_hereditary":false,"details":{"reaction":"$SECOND_REACTION","severity":"moderate","pattern":"perennial","advice":"$SECOND_ADVICE"},"exclude_from_processing":false}"""

    private companion object {
        const val SECOND_FAMILY_ID = "family-2"
        const val FIRST_MEMBER_ID = "mem-1"
        const val SECOND_MEMBER_ID = "mem-2"
        const val MISSING_MEMBER_ID = "removed-member"
        const val FIRST_ID = "allergy-peanut"
        const val SECOND_ID = "intolerance-lactose"

        const val FIRST_TITLE = "Peanuts"
        const val FIRST_NOTE = "Carry the prescribed adrenaline auto-injector."
        const val FIRST_REACTION = "Anaphylaxis"
        const val FIRST_ADVICE = "Avoid shared fryers"
        const val SECOND_TITLE = "Lactose"
        const val SECOND_NOTE = "Avoid milk before travel."
        const val SECOND_REACTION = "Digestive pain"
        const val SECOND_ADVICE = "Check ingredient labels"

        const val SECOND_PERSON_TITLE = "Shellfish"
        const val SECOND_PERSON_NOTE = "Second-person private allergy note."
        const val RETURNED_A_TITLE = "Returned-A sesame"
        const val RETURNED_A_NOTE = "New A-incarnation private allergy note."

        const val REPOSITORY_ID = "allergy-repository"
        const val REPOSITORY_TITLE = "Repository kiwi"
        const val REPOSITORY_NOTE = "Repository replacement allergy note."
        const val ACCOUNT_ID = "allergy-account"
        const val ACCOUNT_TITLE = "Account mustard"
        const val ACCOUNT_NOTE = "Account replacement allergy note."
        const val FAMILY_RECORD_ID = "allergy-family"
        const val FAMILY_TITLE = "Family lupin"
        const val FAMILY_NOTE = "Family replacement allergy note."
        const val ROLE_ID = "allergy-role"
        const val ROLE_TITLE = "Role-safe celery"
        const val ROLE_NOTE = "Viewer-role allergy note."

        const val PERSON_BOUNDARY_DRAFT = "PERSON-BOUNDARY-ALLERGY-DRAFT"
        const val ROLE_BOUNDARY_DRAFT = "ROLE-BOUNDARY-ALLERGY-DRAFT"
        const val PENDING_DRAFT = "PENDING-OWNER-ALLERGY-DRAFT"
        const val AUTH_EDIT_NOTE = "AUTH-REJECTED-ALLERGY-EDIT"
        const val CATALOG_AUTH_DRAFT = "CATALOG-AUTH-ALLERGY-DRAFT"
        const val USAGE_AUTH_DRAFT = "X"
        const val UPDATED_SECOND_NOTE = "Updated intolerance advice."
        const val AUTH_ERROR_TITLE = "Could not load allergies"
        const val OUTSIDE = "Outside allergies"
        const val PULL_REFRESH_TAG = "dossier-pull-to-refresh"
        const val EMERGENCY_SECTION = "EMERGENCY — SEVERE ALLERGIES"
        const val ACTIVE_SECTION = "ACTIVE"
        const val OWNER_DELAY_MS = 900L
        const val PENDING_WRITE_DELAY_MS = 600L
        const val DELETE_DELAY_MS = 500L

        const val MEMBERS =
            """[{"id":"$FIRST_MEMBER_ID","display_name":"Maya Ellison","is_self":true},{"id":"$SECOND_MEMBER_ID","display_name":"Leo Ellison","is_self":false}]"""

        const val SELF_ONLY_MEMBERS =
            """[{"id":"$FIRST_MEMBER_ID","display_name":"Maya Ellison","is_self":true}]"""

        const val FIRST_RECORD =
            """{"id":"$FIRST_ID","member_id":"$FIRST_MEMBER_ID","record_type":"allergy","occurred_on":"2026-08-14","occurred_on_approximate":false,"ended_on":null,"title":"$FIRST_TITLE","body":"$FIRST_NOTE","is_hereditary":false,"inheritance_pattern":null,"code_system":null,"code":null,"code_display":null,"details":{"reaction":"$FIRST_REACTION","severity":"life-threatening","pattern":"episodic","advice":"$FIRST_ADVICE"},"exclude_from_processing":false}"""

        const val SECOND_RECORD =
            """{"id":"$SECOND_ID","member_id":"$FIRST_MEMBER_ID","record_type":"intolerance","occurred_on":"2026-07-04","occurred_on_approximate":false,"ended_on":null,"title":"$SECOND_TITLE","body":"$SECOND_NOTE","is_hereditary":false,"inheritance_pattern":null,"code_system":null,"code":null,"code_display":null,"details":{"reaction":"$SECOND_REACTION","severity":"moderate","pattern":"perennial","advice":"$SECOND_ADVICE"},"exclude_from_processing":false}"""

        const val SECOND_PERSON_RECORD =
            """{"id":"allergy-shellfish","member_id":"$SECOND_MEMBER_ID","record_type":"allergy","occurred_on":"2026-05-02","occurred_on_approximate":false,"ended_on":null,"title":"$SECOND_PERSON_TITLE","body":"$SECOND_PERSON_NOTE","is_hereditary":false,"inheritance_pattern":null,"code_system":null,"code":null,"code_display":null,"details":{"reaction":"Hives","severity":"severe","pattern":"episodic"},"exclude_from_processing":true}"""

        const val RETURNED_A_RECORD =
            """{"id":"allergy-returned-a","member_id":"$FIRST_MEMBER_ID","record_type":"allergy","occurred_on":"2026-09-01","occurred_on_approximate":false,"ended_on":null,"title":"$RETURNED_A_TITLE","body":"$RETURNED_A_NOTE","is_hereditary":false,"inheritance_pattern":null,"code_system":null,"code":null,"code_display":null,"details":{"reaction":"Swelling","severity":"severe","pattern":"episodic"},"exclude_from_processing":true}"""

        const val FIRST_PERSON_RECORDS = "[$FIRST_RECORD,$SECOND_RECORD]"
        const val SECOND_PERSON_RECORDS = "[$SECOND_PERSON_RECORD]"
        const val RETURNED_A_RECORDS = "[$RETURNED_A_RECORD]"
        const val BOTH_FAMILY_RECORDS =
            "[$FIRST_RECORD,$SECOND_RECORD,$SECOND_PERSON_RECORD]"
        const val FIRST_ONLY = "[$FIRST_RECORD]"
    }
}
