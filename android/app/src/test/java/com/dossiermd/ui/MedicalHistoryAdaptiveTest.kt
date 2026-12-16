package com.dossiermd.ui

import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.RecordOut
import com.dossiermd.data.UsageOut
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
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException
import retrofit2.Response

/**
 * Medical history's bounded record-or-episode adaptive contract. The existing redesign suite owns
 * captures and section ordering; this suite pins the 839/840 boundary, typed same-id replacement,
 * destination-owned Back behavior, the complete read owner, and wrapped authorization recovery.
 * Timeline-only entries deliberately remain outside the stable selection model.
 * The destination has no local record filter, so this contract does not invent one.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MedicalHistoryAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val readReleases = mutableListOf<CompletableDeferred<Unit>>()

    @Before
    fun setup() {
        ActivePerson.memberId = FIRST_MEMBER_ID
    }

    @After
    fun teardown() {
        ActivePerson.memberId = null
        readReleases.forEach { it.complete(Unit) }
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun at839PushesBothDetailPanesAndBackDismissesBeforeBackLeavesHistory() {
        lateinit var activity: ComponentActivity
        var atHistory by mutableStateOf(true)
        val api = installHistory(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atHistory) { atHistory = false }
            if (atHistory) {
                MedicalHistoryScreen(vm, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(EPISODE_TITLE)

        recordRow(RECORD_TITLE).assertDoesNotExist()
        compose.onNodeWithText(RECORD_TITLE, substring = false).performClick()

        // Both details are PUSHED panes below the two-pane threshold: the screen's
        // own BackHandler returns to the history, and only a second Back leaves the destination.
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertRecordDetail()
        compose.onNodeWithText("Close", substring = false).assertDoesNotExist()
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(RECORD_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(EPISODE_TITLE, substring = false).assertExists()
        compose.onNodeWithText(OUTSIDE, substring = false).assertDoesNotExist()

        compose.onNodeWithText(EPISODE_TITLE, substring = false).performScrollTo().performClick()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEpisodeDetail()
        compose.capture("medical-history-adaptive-839-episode-pane")
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(EPISODE_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(RECORD_TITLE, substring = false).assertExists()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at839PushesTheRecordDetailPaneWithItsEditAction() {
        val api = installHistory(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            MedicalHistoryScreen(vm, testSession())
        }
        compose.awaitText(EPISODE_TITLE)

        compose.onNodeWithText(RECORD_TITLE, substring = false).performClick()

        // Below the two-pane threshold the record detail is PUSHED, not a modal
        // (android/CLAUDE.md, UI conventions): it is where Edit lives, and a dialog whose only action was "Close" is
        // why a diagnosis could be read here but never changed.
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertRecordDetail()
        compose.onNodeWithText("Edit", substring = false).assertIsDisplayed()
        compose.capture("medical-history-adaptive-839-record-pane")
        assertOnlyGets()
    }

    @Test
    fun at840UsesTypedSameIdSelectionRetainsBothBodiesAndBackLeavesDestination() {
        lateinit var activity: ComponentActivity
        var atHistory by mutableStateOf(true)
        val api = installHistory(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atHistory) { atHistory = false }
            if (atHistory) {
                MedicalHistoryScreen(vm, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(EPISODE_TITLE)

        recordRow(RECORD_TITLE).performClick()

        recordRow(RECORD_TITLE).assertIsSelected()
        recordRow(EPISODE_TITLE).assertIsNotSelected()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertRecordDetail()
        compose.onNodeWithText(EPISODE_TITLE, substring = false).assertExists()
        val listLeft = recordRow(EPISODE_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(RECORD_NOTE, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("record detail must be right of the retained history summary", detailLeft > listLeft)
        // Record/episode reads can finish before the independent roster subtitles.
        compose.awaitText("Maya Ellison")
        compose.capture("medical-history-adaptive-840-record-pane")

        recordRow(EPISODE_TITLE).performClick()

        recordRow(RECORD_TITLE).assertIsNotSelected()
        recordRow(EPISODE_TITLE).assertIsSelected()
        compose.onNodeWithText(RECORD_NOTE, substring = false).assertDoesNotExist()
        assertEpisodeDetail()
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        compose.onNodeWithText("Full timeline", substring = false).performScrollTo().performClick()
        compose.awaitText(TIMELINE_ONLY_TITLE)
        compose.onNodeWithText(TIMELINE_ONLY_TITLE, substring = false).performScrollTo().assertExists()
        compose.onNode(hasText(TIMELINE_ONLY_TITLE, substring = false) and isSelectable())
            .assertDoesNotExist()
        recordRow(EPISODE_TITLE).assertIsSelected()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840CapturesTheSelectedEpisodePane() {
        val api = installHistory(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MedicalHistoryScreen(vm, testSession())
        }
        compose.awaitText(EPISODE_TITLE)

        recordRow(EPISODE_TITLE).performClick()

        recordRow(RECORD_TITLE).assertIsNotSelected()
        recordRow(EPISODE_TITLE).assertIsSelected()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEpisodeDetail()
        val listLeft = recordRow(RECORD_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(EPISODE_NOTE, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("episode detail must be right of the retained history summary", detailLeft > listLeft)
        compose.capture("medical-history-adaptive-840-episode-pane")
        assertOnlyGets()
    }

    @Test
    fun at1024CapturesTheSelectedRecordPane() {
        val api = installHistory(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            MedicalHistoryScreen(vm, testSession())
        }
        compose.awaitText(EPISODE_TITLE)

        recordRow(RECORD_TITLE).performClick()

        recordRow(RECORD_TITLE).assertIsSelected()
        recordRow(EPISODE_TITLE).assertIsNotSelected()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertRecordDetail()
        val listLeft = recordRow(EPISODE_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(RECORD_NOTE, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("record detail must remain right of the summary at 1024dp", detailLeft > listLeft)
        compose.awaitText("Maya Ellison")
        compose.capture("medical-history-adaptive-1024-record-pane")
        assertOnlyGets()
    }

    @Test
    fun datedProcedureAndSurgeryDetailsNeverUseConditionOnlySinceCopy() {
        val api = installHistory(
            newApi(),
            records = PROCEDURE_AND_SURGERY_RECORDS,
            episodes = "[]",
            events = "[]",
        )
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MedicalHistoryScreen(testViewModel(api.repository()), testSession())
        }
        compose.awaitText(SURGERY_TITLE)

        recordRow(PROCEDURE_TITLE).performClick()

        compose.onNodeWithText(PROCEDURE_NOTE, substring = false).assertExists()
        compose.onNodeWithText(fmtDate(PROCEDURE_DATE), substring = false).assertExists()
        compose.onNodeWithText("since ${fmtDate(PROCEDURE_DATE)}", substring = false)
            .assertDoesNotExist()

        recordRow(SURGERY_TITLE).performClick()

        compose.onNodeWithText(PROCEDURE_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SURGERY_NOTE, substring = false).assertExists()
        compose.onNodeWithText(fmtDate(SURGERY_DATE), substring = false).assertExists()
        compose.onNodeWithText("since ${fmtDate(SURGERY_DATE)}", substring = false)
            .assertDoesNotExist()
        assertTrue("procedure and surgery details must not fetch condition hubs",
            api.requests.none { it.endsWith("/hubs") })
        assertOnlyGets()
    }

    @Test
    fun repositoryAccountFamilyPersonAndRoleChangesHardCutBeforeDelayedReplacement() {
        val originalApi = installHistory(newApi())
        val replacementApi = installHistory(
            newApi(),
            records = record(REPOSITORY_TITLE, REPOSITORY_NOTE),
            episodes = "[]",
            delayMs = OWNER_DELAY_MS,
        )
        var vm by mutableStateOf(testViewModel(originalApi.repository()))
        var session by mutableStateOf(testSession(role = "owner"))
        val replacementVm = testViewModel(replacementApi.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MedicalHistoryScreen(vm, session)
        }
        compose.awaitText(EPISODE_TITLE)
        selectRecord(RECORD_TITLE, RECORD_NOTE)

        compose.runOnIdle { vm = replacementVm }

        assertGone(RECORD_TITLE, EPISODE_TITLE, RECORD_NOTE, EPISODE_NOTE)
        compose.awaitText(REPOSITORY_TITLE)
        assertUnselectedWithoutDetail(REPOSITORY_TITLE, REPOSITORY_NOTE)

        selectRecord(REPOSITORY_TITLE, REPOSITORY_NOTE)
        installHistory(
            replacementApi,
            records = record(ACCOUNT_TITLE, ACCOUNT_NOTE),
            episodes = "[]",
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "medical-history-account-2"))
        }

        assertGone(REPOSITORY_TITLE, REPOSITORY_NOTE)
        compose.awaitText(ACCOUNT_TITLE)
        assertUnselectedWithoutDetail(ACCOUNT_TITLE, ACCOUNT_NOTE)

        selectRecord(ACCOUNT_TITLE, ACCOUNT_NOTE)
        installHistory(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            records = record(FAMILY_TITLE, FAMILY_NOTE),
            episodes = "[]",
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(activeFamilyId = SECOND_FAMILY_ID) }

        assertGone(ACCOUNT_TITLE, ACCOUNT_NOTE)
        compose.awaitText(FAMILY_TITLE)
        assertUnselectedWithoutDetail(FAMILY_TITLE, FAMILY_NOTE)

        selectRecord(FAMILY_TITLE, FAMILY_NOTE)
        installHistory(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            memberId = SECOND_MEMBER_ID,
            records = record(PERSON_TITLE, PERSON_NOTE, SECOND_MEMBER_ID),
            episodes = "[]",
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }

        assertGone(FAMILY_TITLE, FAMILY_NOTE)
        compose.awaitText(PERSON_TITLE)
        assertUnselectedWithoutDetail(PERSON_TITLE, PERSON_NOTE)

        selectRecord(PERSON_TITLE, PERSON_NOTE)
        installHistory(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            memberId = SECOND_MEMBER_ID,
            records = record(ROLE_TITLE, ROLE_NOTE, SECOND_MEMBER_ID),
            episodes = "[]",
            delayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(PERSON_TITLE, PERSON_NOTE)
        compose.awaitText(ROLE_TITLE)
        assertUnselectedWithoutDetail(ROLE_TITLE, ROLE_NOTE)
        compose.onNodeWithText("Add a record", substring = false).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellableOldRepositoryRecordsCannotPublishIntoTheNewOwner() {
        val oldApi = installHistory(
            newApi(),
            records = record(OLD_SELECTED_TITLE, OLD_SELECTED_NOTE),
            episodes = "[]",
            events = "[]",
        )
        val oldRepo = oldApi.repository()
        val oldRaw = oldRepo.rawApi
        val recordCalls = AtomicInteger(0)
        val lateRecordsEntered = CompletableDeferred<Unit>()
        val lateRecordsFinished = CompletableDeferred<Unit>()
        val lateRelease = CompletableDeferred<Unit>().also(readReleases::add)
        oldRepo.rebindApi(object : ApiService by oldRaw {
            override suspend fun records(
                familyId: String,
                memberId: String?,
                limit: Int?,
                offset: Int?,
            ): List<RecordOut> {
                if (recordCalls.incrementAndGet() != 2) {
                    return oldRaw.records(familyId, memberId, limit, offset)
                }
                lateRecordsEntered.complete(Unit)
                return withContext(NonCancellable) {
                    lateRelease.await()
                    try {
                        oldRaw.records(familyId, memberId, limit, offset)
                    } finally {
                        lateRecordsFinished.complete(Unit)
                    }
                }
            }

        })
        val newApi = installHistory(
            newApi(),
            records = record(NEW_OWNER_TITLE, NEW_OWNER_NOTE),
            episodes = "[]",
            events = "[]",
        )
        val replacementVm = testViewModel(newApi.repository())
        var vm by mutableStateOf(testViewModel(oldRepo))
        var session by mutableStateOf(testSession())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MedicalHistoryScreen(vm, session)
        }
        compose.awaitText(OLD_SELECTED_TITLE)
        compose.waitUntil(5_000) {
            oldApi.requests.count { it == "GET ${usagePath()}" } == 1
        }
        selectRecord(OLD_SELECTED_TITLE, OLD_SELECTED_NOTE)

        oldApi.onQuery(
            recordsPath(),
            mapOf("member_id" to FIRST_MEMBER_ID),
            record(OLD_LATE_TITLE, OLD_LATE_NOTE),
        )
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "medical-late-account-records"))
        }
        compose.waitForIdle()
        compose.waitUntil(5_000) { lateRecordsEntered.isCompleted }
        compose.waitUntil(5_000) {
            oldApi.requests.count { it == "GET ${usagePath()}" } == 2
        }
        assertGone(OLD_SELECTED_TITLE, OLD_SELECTED_NOTE)

        compose.runOnIdle { vm = replacementVm }
        compose.awaitText(NEW_OWNER_TITLE)
        assertUnselectedWithoutDetail(NEW_OWNER_TITLE, NEW_OWNER_NOTE)

        lateRelease.complete(Unit)
        compose.waitUntil(5_000) { lateRecordsFinished.isCompleted }
        compose.waitForIdle()

        assertGone(
            OLD_SELECTED_TITLE,
            OLD_SELECTED_NOTE,
            OLD_LATE_TITLE,
            OLD_LATE_NOTE,
            AUTH_ERROR_TITLE,
        )
        assertUnselectedWithoutDetail(NEW_OWNER_TITLE, NEW_OWNER_NOTE)
        assertEquals(2, oldApi.requests.count { it == "GET ${recordsPath()}" })
        assertEquals(2, oldApi.requests.count { it == "GET ${usagePath()}" })
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellableWrappedOldRepositoryUsage403CannotRejectTheNewOwner() {
        val oldApi = installHistory(
            newApi(),
            records = record(OLD_SELECTED_TITLE, OLD_SELECTED_NOTE),
            episodes = "[]",
            events = "[]",
        )
        val oldRepo = oldApi.repository()
        val oldRaw = oldRepo.rawApi
        val usageCalls = AtomicInteger(0)
        val initialUsageFinished = CompletableDeferred<Unit>()
        val lateAuthorizationEntered = CompletableDeferred<Unit>()
        val lateAuthorizationFinished = CompletableDeferred<Unit>()
        val lateRelease = CompletableDeferred<Unit>().also(readReleases::add)
        oldRepo.rebindApi(object : ApiService by oldRaw {
            override suspend fun usage(familyId: String): UsageOut {
                if (usageCalls.incrementAndGet() == 1) {
                    return oldRaw.usage(familyId).also { initialUsageFinished.complete(Unit) }
                }
                lateAuthorizationEntered.complete(Unit)
                return withContext(NonCancellable) {
                    lateRelease.await()
                    try {
                        oldRaw.usage(familyId)
                    } catch (failure: Exception) {
                        throw IllegalStateException("wrapped late old-owner rejection", failure)
                    } finally {
                        lateAuthorizationFinished.complete(Unit)
                    }
                }
            }
        })
        val newApi = installHistory(
            newApi(),
            records = record(NEW_OWNER_TITLE, NEW_OWNER_NOTE),
            episodes = "[]",
            events = "[]",
        )
        val replacementVm = testViewModel(newApi.repository())
        var vm by mutableStateOf(testViewModel(oldRepo))
        var session by mutableStateOf(testSession())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MedicalHistoryScreen(vm, session)
        }
        compose.awaitText(OLD_SELECTED_TITLE)
        compose.waitUntil(5_000) { initialUsageFinished.isCompleted }
        selectRecord(OLD_SELECTED_TITLE, OLD_SELECTED_NOTE)

        oldApi.onQuery(
            recordsPath(),
            mapOf("member_id" to FIRST_MEMBER_ID),
            "[]",
        )
        oldApi.on(usagePath(), "{}", statusCode = 403)
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "medical-late-account-usage"))
        }
        compose.waitForIdle()
        compose.waitUntil(5_000) { lateAuthorizationEntered.isCompleted }
        compose.waitUntil(5_000) {
            oldApi.requests.count { it == "GET ${recordsPath()}" } == 2
        }
        assertGone(OLD_SELECTED_TITLE, OLD_SELECTED_NOTE)

        compose.runOnIdle { vm = replacementVm }
        compose.awaitText(NEW_OWNER_TITLE)
        assertUnselectedWithoutDetail(NEW_OWNER_TITLE, NEW_OWNER_NOTE)

        lateRelease.complete(Unit)
        compose.waitUntil(5_000) { lateAuthorizationFinished.isCompleted }
        compose.waitForIdle()

        assertGone(
            OLD_SELECTED_TITLE,
            OLD_SELECTED_NOTE,
            AUTH_ERROR_TITLE,
        )
        assertUnselectedWithoutDetail(NEW_OWNER_TITLE, NEW_OWNER_NOTE)
        assertEquals(2, oldApi.requests.count { it == "GET ${recordsPath()}" })
        assertEquals(2, oldApi.requests.count { it == "GET ${usagePath()}" })
        assertOnlyGets()
    }

    @Test
    fun wrappedRecords403HardCutsBothPanesAndRetryRevalidatesWithoutSelection() {
        val initialApi = installHistory(newApi())
        val rejectedApi = installHistory(
            newApi(),
            records = record(AUTH_TITLE, AUTH_NOTE),
            episodes = "[]",
        )
        val rejectedRepo = rejectedApi.repository()
        val raw = rejectedRepo.rawApi
        val recordCalls = AtomicInteger(0)
        rejectedRepo.rebindApi(object : ApiService by raw {
            override suspend fun records(
                familyId: String,
                memberId: String?,
                limit: Int?,
                offset: Int?,
            ): List<RecordOut> {
                if (recordCalls.incrementAndGet() == 1) {
                    throw IllegalStateException(
                        "wrapped medical-history rejection",
                        httpRejection(403),
                    )
                }
                return raw.records(familyId, memberId, limit, offset)
            }
        })
        var vm by mutableStateOf(testViewModel(initialApi.repository()))
        val rejectedVm = testViewModel(rejectedRepo)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MedicalHistoryScreen(vm, testSession())
        }
        compose.awaitText(EPISODE_TITLE)
        selectRecord(RECORD_TITLE, RECORD_NOTE)

        compose.runOnIdle { vm = rejectedVm }

        compose.awaitText(AUTH_ERROR_TITLE)
        assertGone(RECORD_TITLE, EPISODE_TITLE, RECORD_NOTE, EPISODE_NOTE, AUTH_TITLE, AUTH_NOTE)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals(1, recordCalls.get())

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(AUTH_TITLE)
        assertUnselectedWithoutDetail(AUTH_TITLE, AUTH_NOTE)
        assertEquals(2, recordCalls.get())
        assertOnlyGets()
    }

    @Test
    fun directDialogUsage401HardCutsTheOpenDraft() {
        val api = installHistory(newApi())
        val repo = api.repository()
        val raw = repo.rawApi
        val usageCalls = AtomicInteger(0)
        val rejectionEntered = CompletableDeferred<Unit>()
        val rejectionRelease = CompletableDeferred<Unit>().also(readReleases::add)
        repo.rebindApi(object : ApiService by raw {
            override suspend fun usage(familyId: String): UsageOut {
                return if (usageCalls.incrementAndGet() == 1) {
                    raw.usage(familyId)
                } else {
                    rejectionEntered.complete(Unit)
                    rejectionRelease.await()
                    throw httpRejection(401)
                }
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            MedicalHistoryScreen(testViewModel(repo), testSession())
        }
        compose.awaitText(EPISODE_TITLE)
        compose.waitUntil(5_000) { usageCalls.get() == 1 }

        compose.onNodeWithText("Add a record", substring = false)
            .performClick()
        compose.waitUntil(5_000) { rejectionEntered.isCompleted }
        compose.onNodeWithText("Title", substring = false)
            .performTextInput(EDITOR_AUTH_DRAFT)
        rejectionRelease.complete(Unit)

        compose.awaitText(AUTH_ERROR_TITLE)
        assertGone(
            RECORD_TITLE,
            EPISODE_TITLE,
            RECORD_NOTE,
            EPISODE_NOTE,
            EDITOR_AUTH_DRAFT,
            "Add record",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals(2, usageCalls.get())
        assertOnlyGets()
    }

    private fun recordRow(title: String) =
        compose.onNode(hasText(title, substring = false) and isSelectable())

    private fun selectRecord(title: String, note: String) {
        recordRow(title).performClick()
        recordRow(title).assertIsSelected()
        compose.onNodeWithText(note, substring = false).assertExists()
    }

    private fun assertRecordDetail() {
        compose.onNodeWithText(RECORD_NOTE, substring = false).assertExists()
        compose.onNodeWithText("Status: monitored", substring = false).assertExists()
    }

    private fun assertEpisodeDetail() {
        compose.onNodeWithText(EPISODE_NOTE, substring = false).assertExists()
        compose.onNodeWithText("Trigger: dehydration", substring = false).assertExists()
    }

    private fun assertUnselectedWithoutDetail(title: String, note: String) {
        recordRow(title).assertIsNotSelected()
        compose.onNodeWithText(note, substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    private fun assertGone(vararg values: String) {
        values.forEach { value ->
            compose.onAllNodesWithText(value, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun assertOnlyGets() {
        compose.waitForIdle()
        val requests = apis.flatMap { it.requests.toList() }
        assertTrue(
            "medical-history selection fixtures must remain GET-only: ${requests.joinToString()}",
            requests.all { it.startsWith("GET ") },
        )
    }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun installHistory(
        api: FakeApi,
        familyId: String = FAMILY_ID,
        memberId: String = FIRST_MEMBER_ID,
        records: String = RECORDS,
        episodes: String = EPISODES,
        events: String = EVENTS,
        delayMs: Long = 0,
    ) = api
        .on(membersPath(familyId), MEMBERS)
        .on("families/$familyId/members/$memberId/hubs", "[]")
        .on(usagePath(familyId), """{"preferred_taxonomy":"none"}""")
        .on(recordsPath(familyId), records, bodyDelayMs = delayMs)
        .onQuery(recordsPath(familyId), mapOf("member_id" to memberId), records)
        .on(eventsPath(familyId), events, bodyDelayMs = delayMs)
        .on(labsPath(familyId), "[]", bodyDelayMs = delayMs)
        .on(immunizationsPath(familyId), "[]", bodyDelayMs = delayMs)
        .on(episodesPath(familyId), episodes, bodyDelayMs = delayMs)

    private fun record(
        title: String,
        note: String,
        memberId: String = FIRST_MEMBER_ID,
    ) = """[{"id":"$SHARED_ID","member_id":"$memberId","record_type":"condition","occurred_on":"2026-01-02","title":"$title","body":"$note","details":{"status":"monitored"}}]"""

    private fun membersPath(familyId: String = FAMILY_ID) = "families/$familyId/members"
    private fun usagePath(familyId: String = FAMILY_ID) = "families/$familyId/usage"
    private fun recordsPath(familyId: String = FAMILY_ID) = "families/$familyId/records"
    private fun eventsPath(familyId: String = FAMILY_ID) = "families/$familyId/events"
    private fun labsPath(familyId: String = FAMILY_ID) = "families/$familyId/lab-panels"
    private fun immunizationsPath(familyId: String = FAMILY_ID) =
        "families/$familyId/immunizations"
    private fun episodesPath(familyId: String = FAMILY_ID) = "families/$familyId/episodes"

    private fun httpRejection(code: Int) = HttpException(
        Response.error<String>(code, "{}".toResponseBody()),
    )

    private companion object {
        const val SECOND_FAMILY_ID = "family-medical-history-2"
        const val FIRST_MEMBER_ID = "mem-1"
        const val SECOND_MEMBER_ID = "mem-2"
        const val SHARED_ID = "record-or-episode-shared-id"

        const val RECORD_TITLE = "Typed collision condition"
        const val RECORD_NOTE = "Record-only clinical note."
        const val EPISODE_TITLE = "Migraine"
        const val EPISODE_NOTE = "Episode-only bounded note."
        const val TIMELINE_ONLY_TITLE = "Timeline-only annual review"

        const val PROCEDURE_TITLE = "Cardiac catheterisation"
        const val PROCEDURE_NOTE = "Procedure-only clinical note."
        const val PROCEDURE_DATE = "2024-05-06"
        const val SURGERY_TITLE = "Appendicectomy"
        const val SURGERY_NOTE = "Surgery-only clinical note."
        const val SURGERY_DATE = "2020-11-12"

        const val OLD_SELECTED_TITLE = "Old selected condition"
        const val OLD_SELECTED_NOTE = "Old selected private note."
        const val OLD_LATE_TITLE = "Late old-repository condition"
        const val OLD_LATE_NOTE = "Late old-repository private note."
        const val NEW_OWNER_TITLE = "Current repository condition"
        const val NEW_OWNER_NOTE = "Current repository private note."

        const val REPOSITORY_TITLE = "Repository replacement condition"
        const val REPOSITORY_NOTE = "Repository replacement private note."
        const val ACCOUNT_TITLE = "Account replacement condition"
        const val ACCOUNT_NOTE = "Account replacement private note."
        const val FAMILY_TITLE = "Family replacement condition"
        const val FAMILY_NOTE = "Family replacement private note."
        const val PERSON_TITLE = "Person replacement condition"
        const val PERSON_NOTE = "Person replacement private note."
        const val ROLE_TITLE = "Role replacement condition"
        const val ROLE_NOTE = "Role replacement private note."
        const val AUTH_TITLE = "Authorized retry condition"
        const val AUTH_NOTE = "Authorized retry private note."
        const val EDITOR_AUTH_DRAFT = "X"

        const val AUTH_ERROR_TITLE = "Could not load medical history"
        const val OUTSIDE = "Outside medical history"
        const val OWNER_DELAY_MS = 700L

        const val MEMBERS =
            """[{"id":"$FIRST_MEMBER_ID","display_name":"Maya Ellison","is_self":true},{"id":"$SECOND_MEMBER_ID","display_name":"Leo Ellison","is_self":false}]"""
        const val RECORDS =
            """[{"id":"$SHARED_ID","member_id":"$FIRST_MEMBER_ID","record_type":"condition","occurred_on":"2026-01-02","title":"$RECORD_TITLE","body":"$RECORD_NOTE","details":{"status":"monitored"}}]"""
        const val EPISODES =
            """[{"id":"$SHARED_ID","member_id":"$FIRST_MEMBER_ID","started_at":"2026-01-04T00:00:00Z","ended_at":"2026-01-06T00:00:00Z","kind":"migraine","notes":"$EPISODE_NOTE","fields":{"trigger":"dehydration"}}]"""
        const val EVENTS =
            """[{"id":"timeline-event","member_id":"$FIRST_MEMBER_ID","event_type":"appointment","title":"$TIMELINE_ONLY_TITLE","scheduled_for":"2026-01-03T10:00:00Z","status":"completed"}]"""
        const val PROCEDURE_AND_SURGERY_RECORDS =
            """[{"id":"procedure-id","member_id":"$FIRST_MEMBER_ID","record_type":"procedure","occurred_on":"$PROCEDURE_DATE","title":"$PROCEDURE_TITLE","body":"$PROCEDURE_NOTE"},{"id":"surgery-id","member_id":"$FIRST_MEMBER_ID","record_type":"surgery","occurred_on":"$SURGERY_DATE","title":"$SURGERY_TITLE","body":"$SURGERY_NOTE"}]"""
    }
}
