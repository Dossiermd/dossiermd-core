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
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.RecordOut
import com.dossiermd.data.TreeResponse
import com.dossiermd.ui.theme.DossierMDTheme
import java.io.IOException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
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
 * Family History's adaptive condition-group contract.
 *
 * [FamilyHistoryRedesignTest] remains the owner of tree navigation, visual themes, paging, and
 * the existing partial-read retry. This family-wide destination has no supported person picker or
 * filter: member and relationship invalidation below comes from resolving the selected group
 * against the four current permitted read slices, rather than inventing a control.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FamilyHistoryAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun at839KeepsTheExistingGroupedDetailDialogAndLocalBackBeforeLeaving() {
        lateinit var activity: ComponentActivity
        var atFamilyHistory by mutableStateOf(true)
        val api = newApi()
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atFamilyHistory) { atFamilyHistory = false }
            if (atFamilyHistory) {
                FamilyHistoryScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        awaitBaseHistory()

        conditionRow(FIRST_TITLE).assertDoesNotExist()
        compose.onNodeWithText(FIRST_TITLE, substring = false).performClick()

        compose.onNode(isDialog()).assertExists()
        compose.onNodeWithText("Close", substring = false).assertExists()
        assertFirstGroupedDetail()
        compose.captureDialog("family-history-adaptive-839-condition-dialog")

        // Robolectric's host dispatcher bypasses dialog-local Back handling; exercise the
        // canonical compact dismissal first, then use Back to prove the destination leaves.
        compose.onNodeWithText("Close", substring = false).performClick()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText(FIRST_BODY, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SECOND_TITLE, substring = false).assertExists()
        compose.onNodeWithText(OUTSIDE, substring = false).assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets(api)
    }

    @Test
    fun at840TheShellsPersonChipStaysInTheListHeader() {
        val api = newApi()
        val repo = api.repository()
        compose.renderScreen(
            widthDp = 840,
            heightDp = 900,
            trailing = { androidx.compose.material3.Text("Person chip") },
        ) {
            FamilyHistoryScreen(repo, testSession())
        }
        awaitBaseHistory()
        conditionRow(FIRST_TITLE).performClick()
        assertFirstGroupedDetail()
        compose.onAllNodes(hasText("Person chip")).assertCountEquals(1)
    }

    @Test
    fun at840RetainsTheListSelectsAndReplacesTheSameGroupedDetailThenBackLeaves() {
        lateinit var activity: ComponentActivity
        var atFamilyHistory by mutableStateOf(true)
        val api = newApi()
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atFamilyHistory) { atFamilyHistory = false }
            if (atFamilyHistory) {
                FamilyHistoryScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        awaitBaseHistory()
        val requestsBeforeSelection = api.requests.size

        conditionRow(FIRST_TITLE).performClick()

        assertEquals(
            "selecting a local condition group must not call the API",
            requestsBeforeSelection,
            api.requests.size,
        )
        conditionRow(FIRST_TITLE).assertIsSelected()
        conditionRow(SECOND_TITLE).assertIsNotSelected()
        compose.onNodeWithText(SECOND_TITLE, substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Close", substring = false).assertDoesNotExist()
        assertFirstGroupedDetail()
        val listLeft = conditionRow(SECOND_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_BODY, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue(
            "the hereditary evidence body must be right of the retained condition list",
            detailLeft > listLeft,
        )
        compose.capture("family-history-adaptive-840-condition-pane")

        compose.onNodeWithText(SECOND_TITLE, substring = false).performClick()

        conditionRow(FIRST_TITLE).assertIsNotSelected()
        conditionRow(SECOND_TITLE).assertIsSelected()
        compose.onNodeWithText(FIRST_BODY, substring = false).assertDoesNotExist()
        compose.onNodeWithText(FIRST_SECOND_BODY, substring = false).assertDoesNotExist()
        assertSecondDetail()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets(api)
    }

    @Test
    fun at1024CapturesTheSelectedGroupedDetailPane() {
        val api = newApi()
        val repo = api.repository()
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            FamilyHistoryScreen(repo, testSession())
        }
        awaitBaseHistory()

        conditionRow(FIRST_TITLE).performClick()

        conditionRow(FIRST_TITLE).assertIsSelected()
        conditionRow(SECOND_TITLE).assertIsNotSelected()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertFirstGroupedDetail()
        val listLeft = conditionRow(SECOND_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_BODY, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue(
            "the 1024dp hereditary evidence body must remain right of the condition list",
            detailLeft > listLeft,
        )
        compose.capture("family-history-adaptive-1024-condition-pane")
        assertOnlyGets(api)
    }

    @Test
    fun restorationResolvesTheStableGroupAgainstCurrentMembersRelationshipsAndQualifier() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = newApi(
            historyBody = SERVER_ERROR,
            historyStatus = 503,
        )
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { FamilyHistoryScreen(repo, testSession()) }
        }
        compose.awaitText("2 hereditary conditions in available history")

        compose.onNodeWithText(FIRST_TITLE, substring = false).performClick()
        assertFirstGroupedDetail()
        val readsBeforeRestore = recordReads(api)
        installFamily(
            api = api,
            members = currentMembers(),
            tree = currentTree(degree = 2),
            records = currentRecords(),
            historyBody = SERVER_ERROR,
            historyStatus = 503,
        )

        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            recordReads(api) > readsBeforeRestore &&
                compose.countOf(CURRENT_BODY) > 0
        }
        conditionRow(FIRST_TITLE).assertIsSelected()
        compose.onNodeWithText(CURRENT_BODY, substring = false).assertExists()
        compose.shows(CURRENT_RELATIVE)
        compose.onNodeWithText("2nd degree", substring = true).assertExists()
        compose.onNodeWithText(FIRST_BODY, substring = false).assertDoesNotExist()
        compose.onNodeWithText(FIRST_SECOND_BODY, substring = false).assertDoesNotExist()
        compose.onNodeWithText(FIRST_RELATIVE, substring = false).assertDoesNotExist()
        compose.awaitText(
            "Some family records could not be loaded. The summary may be incomplete.",
        )
        compose.onNodeWithText(
            "Some family records could not be loaded. The summary may be incomplete.",
            substring = false,
        ).assertExists()
        compose.awaitText("1 hereditary condition in available history")
        assertOnlyGets(api)
    }

    @Test
    fun retryThatRemovesAGroupClearsItsDetailWithTheFirstCurrentResult() {
        val api = newApi(
            historyBody = SERVER_ERROR,
            historyStatus = 503,
        )
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            FamilyHistoryScreen(repo, testSession())
        }
        compose.awaitText("2 hereditary conditions in available history")

        compose.onNodeWithText(SECOND_TITLE, substring = false).performClick()
        assertSecondDetail()
        installFamily(
            api = api,
            records = FIRST_GROUP_RECORDS,
        )
        compose.onNodeWithText("Try again", substring = false).performClick()

        compose.awaitText("1 hereditary condition in recorded history")
        assertGone(SECOND_TITLE, SECOND_BODY)
        compose.onNodeWithText(FIRST_TITLE, substring = false).assertExists()
        compose.onAllNodes(isSelectable() and isSelected()).assertCountEquals(0)
        assertOnlyGets(api)
    }

    @Test
    fun accountFamilyAndRoleChangesHardCutBothPanesBeforeReplacementReadsSettle() {
        val api = newApi()
        val repo = api.repository()
        var session by mutableStateOf(testSession(role = "owner"))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            FamilyHistoryScreen(repo, session)
        }
        awaitBaseHistory()
        compose.onNodeWithText("Shared family history", substring = false)
            .performScrollTo()
            .performClick()
        compose.onNodeWithText("Hide shared history", substring = false).assertExists()
        compose.onNodeWithText(FIRST_TITLE, substring = false)
            .performScrollTo()
            .performClick()
        assertFirstGroupedDetail()

        installSingleFamily(
            api = api,
            familyId = FAMILY_ID,
            title = ACCOUNT_TITLE,
            body = ACCOUNT_BODY,
            relativeName = ACCOUNT_RELATIVE,
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "user-2"))
        }

        assertGone(
            FIRST_TITLE,
            SECOND_TITLE,
            FIRST_BODY,
            FIRST_SECOND_BODY,
            SECOND_BODY,
            FIRST_RELATIVE,
            SECOND_RELATIVE,
            "Hide shared history",
            "No shared family history yet.",
        )
        compose.onNodeWithText("Loading family records…", substring = false).assertExists()
        awaitSingleHistory(ACCOUNT_TITLE)
        assertUnselectedWithoutDetail(ACCOUNT_TITLE, ACCOUNT_BODY)

        compose.onNodeWithText(ACCOUNT_TITLE, substring = false).performClick()
        compose.onNodeWithText(ACCOUNT_BODY, substring = false).assertExists()
        installSingleFamily(
            api = api,
            familyId = SECOND_FAMILY_ID,
            title = FAMILY_TITLE,
            body = FAMILY_BODY,
            relativeName = FAMILY_RELATIVE,
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            session = session.copy(activeFamilyId = SECOND_FAMILY_ID)
        }

        assertGone(ACCOUNT_TITLE, ACCOUNT_BODY, ACCOUNT_RELATIVE)
        compose.onNodeWithText("Loading family records…", substring = false).assertExists()
        awaitSingleHistory(FAMILY_TITLE)
        assertUnselectedWithoutDetail(FAMILY_TITLE, FAMILY_BODY)

        compose.onNodeWithText(FAMILY_TITLE, substring = false).performClick()
        compose.onNodeWithText(FAMILY_BODY, substring = false).assertExists()
        installSingleFamily(
            api = api,
            familyId = SECOND_FAMILY_ID,
            title = ROLE_TITLE,
            body = ROLE_BODY,
            relativeName = ROLE_RELATIVE,
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(FAMILY_TITLE, FAMILY_BODY, FAMILY_RELATIVE)
        compose.onNodeWithText("Add a relative", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Loading family records…", substring = false).assertExists()
        awaitSingleHistory(ROLE_TITLE)
        assertUnselectedWithoutDetail(ROLE_TITLE, ROLE_BODY)
        assertOnlyGets(api)
    }

    @Test
    fun selfMemberChangeHardCutsBothPanesAndReloadsCurrentDataWithoutSelection() {
        val api = newApi()
        val repo = api.repository()
        var session by mutableStateOf(testSession(selfMemberId = "self-a"))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            FamilyHistoryScreen(repo, session)
        }
        awaitBaseHistory()
        compose.onNodeWithText(FIRST_TITLE, substring = false).performClick()
        assertFirstGroupedDetail()
        val readsBeforeChange = recordReads(api)
        installSingleFamily(
            api = api,
            familyId = FAMILY_ID,
            title = SELF_MEMBER_TITLE,
            body = SELF_MEMBER_BODY,
            relativeName = SELF_MEMBER_RELATIVE,
            delayMs = OWNER_DELAY_MS,
        )

        compose.runOnIdle {
            session = session.copy(selfMemberId = "self-owner")
        }

        assertGone(
            FIRST_TITLE,
            SECOND_TITLE,
            FIRST_BODY,
            FIRST_SECOND_BODY,
            SECOND_BODY,
            FIRST_RELATIVE,
            SECOND_RELATIVE,
        )
        compose.onNodeWithText("Loading family records…", substring = false).assertExists()
        compose.waitUntil(20_000) {
            recordReads(api) > readsBeforeChange && compose.countOf(SELF_MEMBER_TITLE) > 0
        }
        assertEquals(readsBeforeChange + 1, recordReads(api))
        assertUnselectedWithoutDetail(SELF_MEMBER_TITLE, SELF_MEMBER_BODY)
        compose.awaitText(SELF_MEMBER_RELATIVE)
        assertOnlyGets(api)
    }

    @Test
    fun lateNonCancellableOldRepositoryReadCannotRepopulateTheNewOwner() {
        val oldApi = newApi(
            historyBody = SERVER_ERROR,
            historyStatus = 503,
        )
        val gate = gate()
        var repo by mutableStateOf(repositoryHoldingSecondRecordRead(oldApi, gate))
        val replacementApi = newApi(
            members = currentMembers(),
            tree = currentTree(degree = 1),
            records = currentRecords(CURRENT_REPOSITORY_TITLE, CURRENT_REPOSITORY_BODY),
            delayMs = OWNER_DELAY_MS,
        )
        val replacementRepo = replacementApi.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            FamilyHistoryScreen(repo, testSession())
        }
        compose.awaitText("2 hereditary conditions in available history")

        compose.onNodeWithText(FIRST_TITLE, substring = false).performClick()
        assertFirstGroupedDetail()
        oldApi.on(recordsPath(FAMILY_ID), lateOldRecords())
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.waitUntil(5_000) { gate.entered.isCompleted }

        compose.runOnIdle { repo = replacementRepo }

        assertGone(
            FIRST_TITLE,
            SECOND_TITLE,
            FIRST_BODY,
            FIRST_SECOND_BODY,
            SECOND_BODY,
            LATE_OLD_TITLE,
            LATE_OLD_BODY,
        )
        compose.onNodeWithText("Loading family records…", substring = false).assertExists()
        awaitSingleHistory(CURRENT_REPOSITORY_TITLE)
        assertUnselectedWithoutDetail(CURRENT_REPOSITORY_TITLE, CURRENT_REPOSITORY_BODY)

        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()

        compose.onNodeWithText(CURRENT_REPOSITORY_TITLE, substring = false).assertExists()
        compose.onNodeWithText(LATE_OLD_TITLE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(LATE_OLD_BODY, substring = false).assertDoesNotExist()
        assertEquals(2, recordReads(oldApi))
        assertEquals(1, recordReads(replacementApi))
        assertOnlyGets(oldApi, replacementApi)
    }

    @Test
    fun lateNonCancellableOldOwnerPhotoCannotPopulateCacheOrSuppressReplacementFetch() {
        val memberId = LATE_PHOTO_MEMBER_ID
        val oldApi = newApi(
            members = photographedMembers(memberId),
            tree = photographedTree(memberId),
            records = photographedRecords(memberId),
        ).onBytes(photoPath(FAMILY_ID, memberId), ONE_PIXEL_PNG)
        val gate = gate()
        var repo by mutableStateOf(repositoryHoldingSuccessfulPhotoRead(oldApi, gate))
        val replacementApi = newApi(
            members = photographedMembers(memberId),
            tree = photographedTree(memberId),
            records = photographedRecords(memberId),
            delayMs = OWNER_DELAY_MS,
        ).onBytes(photoPath(FAMILY_ID, memberId), ONE_PIXEL_PNG)
        val replacementRepo = replacementApi.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            FamilyHistoryScreen(repo, testSession(selfMemberId = "self-a"))
        }
        awaitBaseHistory()
        compose.waitUntil(5_000) { gate.entered.isCompleted }
        assertEquals(1, photoReads(oldApi, memberId))

        compose.runOnIdle { repo = replacementRepo }

        compose.onNodeWithText("Loading family records…", substring = false).assertExists()
        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        awaitBaseHistory()
        compose.waitUntil(5_000) { photoReads(replacementApi, memberId) == 1 }

        assertEquals(1, photoReads(oldApi, memberId))
        assertEquals(1, photoReads(replacementApi, memberId))
        assertOnlyGets(oldApi, replacementApi)
    }

    @Test
    fun directRecords401HardCutsAllFamilyHistoryAndRetryDoesNotRestoreSelection() {
        authorizationHardCut(wrapped = false)
    }

    @Test
    fun wrappedTree403HardCutsAllFamilyHistoryAndRetryDoesNotRestoreSelection() {
        authorizationHardCut(wrapped = true)
    }

    @Test
    fun directPhoto401HardCutsAllFamilyHistoryAndRetryIsFreshAndUnselected() {
        photoAuthorizationHardCut(wrapped = false)
    }

    @Test
    fun wrappedPhoto403HardCutsAllFamilyHistoryAndRetryIsFreshAndUnselected() {
        photoAuthorizationHardCut(wrapped = true)
    }

    /** A captive portal answers for DossierMD with its own page: one failed read, not a refusal. */
    @Test
    fun aCaptivePortalPageKeepsTheOpenHistory() {
        val repo = newApi().repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun familyHistory(familyId: String, rootMemberId: String?) =
                throw authorizationError(403, "text/html")
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) { FamilyHistoryScreen(repo, testSession()) }

        compose.awaitText("2 hereditary conditions in available history")
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertDoesNotExist()
    }

    private fun authorizationHardCut(wrapped: Boolean) {
        val api = newApi(
            historyBody = SERVER_ERROR,
            historyStatus = 503,
        )
        val rejectTree = AtomicBoolean(false)
        val repo = api.repository()
        if (wrapped) {
            val raw = repo.rawApi
            repo.rebindApi(object : ApiService by raw {
                override suspend fun tree(
                    familyId: String,
                    rootMemberId: String?,
                ): TreeResponse {
                    if (rejectTree.get()) {
                        throw IOException(
                            "wrapped authorization rejection",
                            authorizationError(403),
                        )
                    }
                    return raw.tree(familyId, rootMemberId)
                }
            })
        }
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            FamilyHistoryScreen(repo, testSession())
        }
        compose.awaitText("2 hereditary conditions in available history")

        compose.onNodeWithText(FIRST_TITLE, substring = false).performClick()
        assertFirstGroupedDetail()
        api.on(historyPath(FAMILY_ID), EMPTY_HISTORY)
        if (wrapped) {
            rejectTree.set(true)
        } else {
            api.on(recordsPath(FAMILY_ID), """{"detail":"session rejected"}""", statusCode = 401)
        }
        compose.onNodeWithText("Try again", substring = false).performClick()

        compose.waitUntil(20_000) { compose.countOf(AUTH_ERROR_TITLE) > 0 }
        assertGone(
            FIRST_TITLE,
            SECOND_TITLE,
            FIRST_BODY,
            FIRST_SECOND_BODY,
            SECOND_BODY,
            FIRST_RELATIVE,
            SECOND_RELATIVE,
        )
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        rejectTree.set(false)
        api.on(recordsPath(FAMILY_ID), BASE_RECORDS)
        compose.onNodeWithText("Try again", substring = false).performClick()
        awaitBaseHistory()

        conditionRow(FIRST_TITLE).assertIsNotSelected()
        conditionRow(SECOND_TITLE).assertIsNotSelected()
        compose.onNodeWithText(FIRST_BODY, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SECOND_BODY, substring = false).assertDoesNotExist()
        assertOnlyGets(api)
    }

    private fun photoAuthorizationHardCut(wrapped: Boolean) {
        val memberId = if (wrapped) "relative-photo-wrapped" else "relative-photo-direct"
        val statusCode = if (wrapped) 403 else 401
        val api = newApi(
            members = photographedMembers(memberId),
            tree = photographedTree(memberId),
            records = photographedRecords(memberId),
        ).on(
            photoPath(FAMILY_ID, memberId),
            """{"detail":"session rejected"}""",
            statusCode = statusCode,
        )
        val gate = gate()
        val repo = repositoryHoldingPhotoRead(api, gate, wrapped)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            FamilyHistoryScreen(repo, testSession(selfMemberId = "self-a"))
        }
        awaitBaseHistory()
        compose.waitUntil(5_000) { gate.entered.isCompleted }

        compose.onNodeWithText(FIRST_TITLE, substring = false).performClick()
        assertFirstGroupedDetail()
        gate.open()

        compose.waitUntil(5_000) { photoReads(api, memberId) == 1 }
        compose.waitUntil(5_000) { compose.countOf(AUTH_ERROR_TITLE) > 0 }
        assertGone(
            FIRST_TITLE,
            SECOND_TITLE,
            FIRST_BODY,
            FIRST_SECOND_BODY,
            SECOND_BODY,
            FIRST_RELATIVE,
            SECOND_RELATIVE,
        )
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        val readsBeforeRetry = photoReads(api, memberId)
        api.onBytes(photoPath(FAMILY_ID, memberId), ONE_PIXEL_PNG)
        compose.onNodeWithText("Try again", substring = false).performClick()
        awaitBaseHistory()
        compose.waitUntil(5_000) { photoReads(api, memberId) > readsBeforeRetry }

        assertEquals(readsBeforeRetry + 1, photoReads(api, memberId))
        conditionRow(FIRST_TITLE).assertIsNotSelected()
        conditionRow(SECOND_TITLE).assertIsNotSelected()
        compose.onNodeWithText(FIRST_BODY, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SECOND_BODY, substring = false).assertDoesNotExist()
        assertOnlyGets(api)
    }

    private fun awaitBaseHistory() {
        compose.awaitText("2 hereditary conditions in recorded history")
        compose.onNodeWithText("2 relatives", substring = false).assertExists()
    }

    private fun awaitSingleHistory(title: String) {
        compose.awaitText(title)
        compose.awaitText("1 hereditary condition in recorded history")
    }

    private fun assertFirstGroupedDetail() {
        compose.onNodeWithText(FIRST_BODY, substring = false).assertExists()
        compose.onNodeWithText(FIRST_SECOND_BODY, substring = false).assertExists()
        compose.onNodeWithText(
            "Inheritance: autosomal dominant",
            substring = false,
        ).assertExists()
        compose.onNodeWithText(
            "Inheritance: mitochondrial",
            substring = false,
        ).assertExists()
    }

    private fun assertSecondDetail() {
        compose.onNodeWithText(SECOND_BODY, substring = false).assertExists()
        compose.onNodeWithText(
            "Inheritance: autosomal recessive",
            substring = false,
        ).assertExists()
    }

    private fun assertUnselectedWithoutDetail(title: String, body: String) {
        conditionRow(title).assertIsNotSelected()
        compose.onNodeWithText(body, substring = false).assertDoesNotExist()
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
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    private fun conditionRow(title: String) =
        compose.onNode(hasText(title, substring = false) and isSelectable())

    private fun assertOnlyGets(vararg targets: FakeApi) {
        compose.waitForIdle()
        targets.forEach { api ->
            assertTrue(
                "Family History adaptive reads must remain GET-only: ${api.requests.joinToString()}",
                api.requests.all { it.startsWith("GET ") },
            )
        }
    }

    private fun newApi(
        members: String = BASE_MEMBERS,
        tree: String = BASE_TREE,
        records: String = BASE_RECORDS,
        historyBody: String = EMPTY_HISTORY,
        historyStatus: Int = 200,
        delayMs: Long = 0,
    ): FakeApi {
        val api = FakeApi().strict()
        apis += api
        return installFamily(
            api = api,
            members = members,
            tree = tree,
            records = records,
            historyBody = historyBody,
            historyStatus = historyStatus,
            delayMs = delayMs,
        )
    }

    private fun installFamily(
        api: FakeApi,
        familyId: String = FAMILY_ID,
        members: String = BASE_MEMBERS,
        tree: String = BASE_TREE,
        records: String = BASE_RECORDS,
        historyBody: String = EMPTY_HISTORY,
        historyStatus: Int = 200,
        delayMs: Long = 0,
    ): FakeApi = api
        .on(membersPath(familyId), members, bodyDelayMs = delayMs)
        .on(treePath(familyId), tree, bodyDelayMs = delayMs)
        .on(recordsPath(familyId), records, bodyDelayMs = delayMs)
        .on(
            historyPath(familyId),
            historyBody,
            statusCode = historyStatus,
            bodyDelayMs = delayMs,
        )

    private fun installSingleFamily(
        api: FakeApi,
        familyId: String,
        title: String,
        body: String,
        relativeName: String,
        delayMs: Long,
    ) = installFamily(
        api = api,
        familyId = familyId,
        members = oneRelativeMembers(relativeName),
        tree = oneRelativeTree(relativeName, degree = 1),
        records = oneRelativeRecords(title, body),
        delayMs = delayMs,
    )

    private fun repositoryHoldingSecondRecordRead(
        api: FakeApi,
        gate: Gate,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        val reads = AtomicInteger()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun records(
                familyId: String,
                memberId: String?,
                limit: Int?,
                offset: Int?,
            ): List<RecordOut> {
                val result = raw.records(familyId, memberId, limit, offset)
                if (
                    familyId == FAMILY_ID &&
                    offset == 0 &&
                    reads.incrementAndGet() == 2
                ) {
                    gate.hold()
                }
                return result
            }
        })
        return repo
    }

    private fun repositoryHoldingPhotoRead(
        api: FakeApi,
        gate: Gate,
        wrapped: Boolean,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun memberPhoto(familyId: String, memberId: String): ResponseBody {
                gate.hold()
                return try {
                    raw.memberPhoto(familyId, memberId)
                } catch (error: HttpException) {
                    if (wrapped) {
                        throw IOException("wrapped authorization rejection", error)
                    }
                    throw error
                }
            }
        })
        return repo
    }

    private fun repositoryHoldingSuccessfulPhotoRead(
        api: FakeApi,
        gate: Gate,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun memberPhoto(familyId: String, memberId: String): ResponseBody =
                withContext(NonCancellable) {
                    val response = raw.memberPhoto(familyId, memberId)
                    gate.hold()
                    response
                }
        })
        return repo
    }

    private fun authorizationError(code: Int, contentType: String = "application/json") = HttpException(
        Response.error<String>(
            code,
            """{"detail":"session rejected"}""".toResponseBody(contentType.toMediaType()),
        ),
    )

    private fun recordReads(api: FakeApi, familyId: String = FAMILY_ID) =
        api.requests.count { it == "GET ${recordsPath(familyId)}" }

    private fun photoReads(api: FakeApi, memberId: String) =
        api.requests.count { it == "GET ${photoPath(FAMILY_ID, memberId)}" }

    private fun membersPath(familyId: String) = "families/$familyId/members"
    private fun treePath(familyId: String) = "families/$familyId/tree"
    private fun recordsPath(familyId: String) = "families/$familyId/records"
    private fun historyPath(familyId: String) = "families/$familyId/family-history"
    private fun photoPath(familyId: String, memberId: String) =
        "families/$familyId/members/$memberId/photo"

    private fun currentMembers() =
        """[{"id":"self-current","display_name":"Current self","is_self":true},{"id":"relative-current","display_name":"$CURRENT_RELATIVE","is_self":false}]"""

    private fun currentTree(degree: Int) =
        """{"root_member_id":"self-current","nodes":[{"id":"self-current","display_name":"Current self","is_self":true,"degree":0,"generation":0},{"id":"relative-current","display_name":"$CURRENT_RELATIVE","is_self":false,"degree":$degree,"generation":-1}],"edges":[{"from_member_id":"relative-current","to_member_id":"self-current","relation_type":"parent"}]}"""

    private fun currentRecords(
        title: String = FIRST_TITLE,
        body: String = CURRENT_BODY,
    ) =
        """[{"id":"record-current","member_id":"relative-current","record_type":"condition","occurred_on":"2026-04-02","title":"$title","body":"$body","is_hereditary":true,"inheritance_pattern":"autosomal_dominant","exclude_from_processing":false}]"""

    private fun photographedMembers(memberId: String) =
        """[{"id":"self-a","display_name":"Jordan Self","is_self":true,"has_photo":false},{"id":"$memberId","display_name":"$FIRST_RELATIVE","is_self":false,"has_photo":true,"photo_scan_status":"clean"},{"id":"relative-b","display_name":"$SECOND_RELATIVE","is_self":false,"has_photo":false}]"""

    private fun photographedTree(memberId: String) =
        """{"root_member_id":"self-a","nodes":[{"id":"self-a","display_name":"Jordan Self","is_self":true,"degree":0,"generation":0,"has_photo":false},{"id":"$memberId","display_name":"$FIRST_RELATIVE","is_self":false,"degree":1,"generation":-1,"has_photo":true,"photo_scan_status":"clean"},{"id":"relative-b","display_name":"$SECOND_RELATIVE","is_self":false,"degree":2,"generation":-2,"has_photo":false}],"edges":[{"from_member_id":"$memberId","to_member_id":"self-a","relation_type":"parent"},{"from_member_id":"relative-b","to_member_id":"$memberId","relation_type":"parent"}]}"""

    private fun photographedRecords(memberId: String) =
        """[{"id":"record-a","member_id":"$memberId","record_type":"condition","occurred_on":"2024-03-14","title":"$FIRST_TITLE","body":"$FIRST_BODY","is_hereditary":true,"inheritance_pattern":"autosomal_dominant","exclude_from_processing":false},{"id":"record-b","member_id":"relative-b","record_type":"condition","occurred_on":"2025-01-08","title":"$FIRST_TITLE","body":"$FIRST_SECOND_BODY","is_hereditary":true,"inheritance_pattern":"mitochondrial","exclude_from_processing":false},{"id":"record-c","member_id":"relative-b","record_type":"condition","occurred_on":"2023-11-02","title":"$SECOND_TITLE","body":"$SECOND_BODY","is_hereditary":true,"inheritance_pattern":"autosomal_recessive","exclude_from_processing":false}]"""

    private fun oneRelativeMembers(relativeName: String) =
        """[{"id":"self-owner","display_name":"Owner self","is_self":true},{"id":"relative-owner","display_name":"$relativeName","is_self":false}]"""

    private fun oneRelativeTree(relativeName: String, degree: Int) =
        """{"root_member_id":"self-owner","nodes":[{"id":"self-owner","display_name":"Owner self","is_self":true,"degree":0,"generation":0},{"id":"relative-owner","display_name":"$relativeName","is_self":false,"degree":$degree,"generation":-1}],"edges":[{"from_member_id":"relative-owner","to_member_id":"self-owner","relation_type":"parent"}]}"""

    private fun oneRelativeRecords(title: String, body: String) =
        """[{"id":"record-owner","member_id":"relative-owner","record_type":"condition","occurred_on":"2026-05-03","title":"$title","body":"$body","is_hereditary":true,"inheritance_pattern":"unknown","exclude_from_processing":false}]"""

    private fun lateOldRecords() =
        """[{"id":"record-late","member_id":"relative-a","record_type":"condition","occurred_on":"2026-06-04","title":"$LATE_OLD_TITLE","body":"$LATE_OLD_BODY","is_hereditary":true,"inheritance_pattern":"unknown","exclude_from_processing":false}]"""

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

    private companion object {
        const val SECOND_FAMILY_ID = "fam-2"
        const val OUTSIDE = "Outside family history"
        const val AUTH_ERROR_TITLE = "Could not load family history"
        const val OWNER_DELAY_MS = 750L

        const val FIRST_TITLE = "Familial cardiomyopathy"
        const val SECOND_TITLE = "Hereditary haemochromatosis"
        const val FIRST_RELATIVE = "Avery North"
        const val SECOND_RELATIVE = "Blair South"
        const val FIRST_BODY = "Avery's inherited cardiology evidence."
        const val FIRST_SECOND_BODY = "Blair's separate cardiology evidence."
        const val SECOND_BODY = "Blair's iron-overload evidence."

        const val CURRENT_RELATIVE = "Casey Recalculated"
        const val CURRENT_BODY = "Current evidence after relationship recalculation."
        const val CURRENT_REPOSITORY_TITLE = "Current repository condition"
        const val CURRENT_REPOSITORY_BODY = "Only the replacement repository may render this."
        const val LATE_OLD_TITLE = "Late old condition"
        const val LATE_OLD_BODY = "This disposed repository response must never render."
        const val LATE_PHOTO_MEMBER_ID = "relative-photo-old-owner"

        const val ACCOUNT_TITLE = "Current account condition"
        const val ACCOUNT_BODY = "Current account evidence"
        const val ACCOUNT_RELATIVE = "Account Relative"
        const val FAMILY_TITLE = "Current family condition"
        const val FAMILY_BODY = "Current family evidence"
        const val FAMILY_RELATIVE = "Family Relative"
        const val ROLE_TITLE = "Viewer-safe current condition"
        const val ROLE_BODY = "Current viewer evidence"
        const val ROLE_RELATIVE = "Viewer Relative"
        const val SELF_MEMBER_TITLE = "Current self-member condition"
        const val SELF_MEMBER_BODY = "Evidence from the current self-member perspective"
        const val SELF_MEMBER_RELATIVE = "Self-member Relative"

        const val SERVER_ERROR = """{"detail":"temporarily unavailable"}"""
        const val EMPTY_HISTORY = """{"entries":[]}"""

        const val BASE_MEMBERS =
            """[{"id":"self-a","display_name":"Jordan Self","is_self":true},{"id":"relative-a","display_name":"Avery North","is_self":false},{"id":"relative-b","display_name":"Blair South","is_self":false}]"""

        const val BASE_TREE =
            """{"root_member_id":"self-a","nodes":[{"id":"self-a","display_name":"Jordan Self","is_self":true,"degree":0,"generation":0},{"id":"relative-a","display_name":"Avery North","is_self":false,"degree":1,"generation":-1},{"id":"relative-b","display_name":"Blair South","is_self":false,"degree":2,"generation":-2}],"edges":[{"from_member_id":"relative-a","to_member_id":"self-a","relation_type":"parent"},{"from_member_id":"relative-b","to_member_id":"relative-a","relation_type":"parent"}]}"""

        const val FIRST_GROUP_RECORDS =
            """[{"id":"record-a","member_id":"relative-a","record_type":"condition","occurred_on":"2024-03-14","title":"Familial cardiomyopathy","body":"Avery's inherited cardiology evidence.","is_hereditary":true,"inheritance_pattern":"autosomal_dominant","exclude_from_processing":false},{"id":"record-b","member_id":"relative-b","record_type":"condition","occurred_on":"2025-01-08","title":"Familial cardiomyopathy","body":"Blair's separate cardiology evidence.","is_hereditary":true,"inheritance_pattern":"mitochondrial","exclude_from_processing":false}]"""

        const val BASE_RECORDS =
            """[{"id":"record-a","member_id":"relative-a","record_type":"condition","occurred_on":"2024-03-14","title":"Familial cardiomyopathy","body":"Avery's inherited cardiology evidence.","is_hereditary":true,"inheritance_pattern":"autosomal_dominant","exclude_from_processing":false},{"id":"record-b","member_id":"relative-b","record_type":"condition","occurred_on":"2025-01-08","title":"Familial cardiomyopathy","body":"Blair's separate cardiology evidence.","is_hereditary":true,"inheritance_pattern":"mitochondrial","exclude_from_processing":false},{"id":"record-c","member_id":"relative-b","record_type":"condition","occurred_on":"2023-11-02","title":"Hereditary haemochromatosis","body":"Blair's iron-overload evidence.","is_hereditary":true,"inheritance_pattern":"autosomal_recessive","exclude_from_processing":false}]"""

        val ONE_PIXEL_PNG: ByteArray = java.util.Base64.getDecoder().decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
        )
    }
}
