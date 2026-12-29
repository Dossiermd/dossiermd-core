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
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.ui.theme.DossierMDTheme
import java.io.IOException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException
import retrofit2.Response

/**
 * Sleep's adaptive night-selection contract. [RealTrackScreenScreenshotTest] remains the owner of
 * the complete Sleep presentation, [SleepReminderRetryTest] owns reminder writes, and
 * [com.dossiermd.TwinLogicTest] owns the sleep/hypnogram arithmetic. This suite only pins the
 * 839/840 behavior boundary, stable-id reconciliation, the complete screen owner, one-shot
 * deep-link consumption, authorization cuts, and the real night body both adaptive hosts share.
 *
 * The Sleep destination has no independent search or category filter. Its summary-window picker
 * is its record filter, so that is the filter axis exercised below.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SleepAdaptiveTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()
    private lateinit var previousDateStyle: String
    private lateinit var previousTimeStyle: String
    private var previousTimeZone: String? = null

    @Before
    fun setup() {
        previousDateStyle = DateFormatPrefs.dateStyle
        previousTimeStyle = DateFormatPrefs.timeStyle
        previousTimeZone = DateFormatPrefs.timeZone
        DateFormatPrefs.dateStyle = "ymd"
        DateFormatPrefs.timeStyle = "h24"
        DateFormatPrefs.timeZone = "UTC"
        ActivePerson.memberId = FIRST_MEMBER_ID
    }

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        ActivePerson.memberId = null
        DateFormatPrefs.dateStyle = previousDateStyle
        DateFormatPrefs.timeStyle = previousTimeStyle
        DateFormatPrefs.timeZone = previousTimeZone
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun at839KeepsTheExistingNightDestinationAndBackDismissesItBeforeLeavingSleep() {
        lateinit var activity: ComponentActivity
        var atSleep by mutableStateOf(true)
        val api = installFamily(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atSleep) { atSleep = false }
            if (atSleep) {
                SleepScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(SECOND_JOURNAL)

        compose.onNode(hasText(FIRST_JOURNAL) and isSelectable()).assertDoesNotExist()
        compose.onNodeWithText(FIRST_JOURNAL, substring = true).performScrollTo().performClick()

        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText(SECOND_JOURNAL, substring = true).assertDoesNotExist()
        assertFirstRealNight()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(FIRST_DETAIL_LATENCY, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SECOND_JOURNAL, substring = true).assertExists()
        compose.onNodeWithText(OUTSIDE, substring = false).assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RetainsTheListReplacesTheRealNightPaneAndBackLeavesTheDestination() {
        lateinit var activity: ComponentActivity
        var atSleep by mutableStateOf(true)
        val api = installFamily(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atSleep) { atSleep = false }
            if (atSleep) {
                SleepScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(SECOND_JOURNAL)
        awaitInitialReads(api)
        val readsBeforeSelection = api.requests.size

        nightRow(FIRST_JOURNAL).performScrollTo().performClick()

        // Opening a DEVICE/health_app night now fetches that night's own bounded
        // heart_rate/oxygen_saturation/respiratory_rate window for the Overnight facts row —
        // three new, read-only, night-scoped GETs (FIRST_JOURNAL is device-sourced, per
        // assertFirstRealNight's "· Device" suffix). Nothing else re-fetches. All three are
        // separate `load(...)` coroutines, so `waitForIdle()` alone can win the race after only
        // one has landed — wait for the actual count like `awaitInitialReads` does.
        compose.waitUntil(20_000) { api.requests.size - readsBeforeSelection >= 3 }
        assertEquals(
            "selecting a loaded night must not re-fetch anything already loaded, only that " +
                "night's own bounded vitals",
            List(3) { "GET ${measurementsPath()}" },
            api.requests.drop(readsBeforeSelection),
        )
        nightRow(FIRST_JOURNAL).assertIsSelected()
        nightRow(SECOND_JOURNAL).assertIsNotSelected()
        compose.onNodeWithText(SECOND_JOURNAL, substring = true).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithContentDescription("Back", substring = false).assertDoesNotExist()
        assertFirstRealNight()
        val listLeft = nightRow(SECOND_JOURNAL).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_DETAIL_LATENCY, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("night detail must be right of the retained journal", detailLeft > listLeft)

        // Scroll first, like every other row tap in this file: the metric chips above the list
        // wrap now, so the second night sits below the pane's fold and an unscrolled click is a
        // silent no-op rather than a failure.
        nightRow(SECOND_JOURNAL).performScrollTo().performClick()

        nightRow(FIRST_JOURNAL).assertIsNotSelected()
        nightRow(SECOND_JOURNAL).assertIsSelected()
        compose.onNodeWithText(FIRST_DETAIL_LATENCY, substring = false).assertDoesNotExist()
        compose.onAllNodesWithContentDescription(HYPNOGRAM_DESCRIPTION, substring = true)
            .assertCountEquals(0)
        assertSecondRealNight()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840CapturesTheSelectedNightPaneAcrossAllHistory() =
        captureSelectedNightPane(widthDp = 840, heightDp = 900, name = "sleep-adaptive-840-night-pane")

    @Test
    fun at1024CapturesTheSelectedNightPaneAcrossAllHistory() =
        captureSelectedNightPane(widthDp = 1024, heightDp = 768, name = "sleep-adaptive-1024-night-pane")

    private fun captureSelectedNightPane(widthDp: Int, heightDp: Int, name: String) {
        val api = installFamily(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = widthDp, heightDp = heightDp) {
            SleepScreen(repo, testSession())
        }
        // The RangeMenu pill lives on the overview card, which composes only once the initial
        // read lands — await it before opening the menu, or the pill isn't there yet to find.
        compose.awaitText(FIRST_JOURNAL)
        compose.onNodeWithContentDescription("Time range, 30 days. Change").performScrollTo().performClick()
        compose.onNodeWithText("All time", substring = false).performClick()
        compose.awaitText(FIRST_JOURNAL)
        compose.waitUntil(20_000) { allRangeReads(api) > 0 }
        awaitInitialReads(api)

        nightRow(FIRST_JOURNAL).performScrollTo().performClick()
        nightRow(FIRST_JOURNAL).assertIsSelected()
        nightRow(SECOND_JOURNAL).assertIsNotSelected()
        assertFirstRealNight()
        val listLeft = nightRow(SECOND_JOURNAL).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_DETAIL_LATENCY, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("night detail must be right of the retained journal", detailLeft > listLeft)
        compose.capture(name)
        assertOnlyGets()
    }

    @Test
    fun at839PreservesOneSidedClockAndDeviceDurationOnlyDetailFacts() {
        assertPartialClockFacts(widthDp = 839)
    }

    @Test
    fun at840PreservesOneSidedClockAndDeviceDurationOnlyDetailFacts() {
        assertPartialClockFacts(widthDp = 840)
    }

    @Test
    fun at840RestoresOnlyAStableSelectedNightIdAndResolvesItFromTheReloadedWindow() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = installFamily(newApi())
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { SleepScreen(repo, testSession()) }
        }
        compose.awaitText(SECOND_JOURNAL)

        nightRow(SECOND_JOURNAL).performScrollTo().performClick()
        assertSecondRealNight()
        api.on(sleepPath(), entries(FIRST_ENTRY, restoredSecondEntry()))
        val readsBeforeRestore = sleepReads(api)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            sleepReads(api) > readsBeforeRestore && compose.countOf(RESTORED_DETAIL_LATENCY) > 0
        }
        nightRow(RESTORED_JOURNAL).assertIsSelected()
        nightRow(FIRST_JOURNAL).assertIsNotSelected()
        compose.onNodeWithText(RESTORED_DETAIL_LATENCY, substring = false).assertExists()
        compose.onNodeWithText(SECOND_DETAIL_LATENCY, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SECOND_JOURNAL, substring = false).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun restoredStableIdClearsAfterASuccessfulReloadNoLongerContainsThatNight() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = installFamily(newApi())
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { SleepScreen(repo, testSession()) }
        }
        compose.awaitText(SECOND_JOURNAL)

        nightRow(SECOND_JOURNAL).performScrollTo().performClick()
        nightRow(SECOND_JOURNAL).assertIsSelected()
        api.on(sleepPath(), entries(FIRST_ENTRY))
        val readsBeforeRestore = sleepReads(api)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            sleepReads(api) > readsBeforeRestore &&
                compose.countOf(FIRST_JOURNAL) > 0 &&
                compose.countOf(SECOND_JOURNAL) == 0 &&
                compose.countOf("Select a night") > 0
        }
        nightRow(FIRST_JOURNAL).assertIsNotSelected()
        compose.onNodeWithText(SECOND_DETAIL_LATENCY, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Select a night", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun nullSelfMemberRosterFallbackRestoresTheSelectedStableId() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        ActivePerson.memberId = null
        val api = installFamily(newApi())
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { SleepScreen(repo, testSession(selfMemberId = null)) }
        }
        compose.awaitText(SECOND_JOURNAL)

        nightRow(SECOND_JOURNAL).performScrollTo().performClick()
        assertSecondRealNight()
        val readsBeforeRestore = sleepReads(api)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            sleepReads(api) > readsBeforeRestore && compose.countOf(SECOND_DETAIL_LATENCY) > 0
        }
        nightRow(SECOND_JOURNAL).assertIsSelected()
        nightRow(FIRST_JOURNAL).assertIsNotSelected()
        assertSecondRealNight()
        assertOnlyGets()
    }

    @Test
    fun changingTheSummaryWindowClearsSelectionAndMissingResultsStayUnselected() {
        val api = installFamily(newApi())
            .onQuery(
                sleepPath(),
                mapOf("start" to "1900-01-01"),
                entries(FIRST_ENTRY),
            )
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, testSession())
        }
        compose.awaitText(SECOND_JOURNAL)

        nightRow(SECOND_JOURNAL).performScrollTo().performClick()
        nightRow(SECOND_JOURNAL).assertIsSelected()
        assertSecondRealNight()

        // The range lives on the overview card's RangeMenu pill now, not a
        // header chip row.
        compose.onNodeWithContentDescription("Time range, 30 days. Change").performScrollTo().performClick()
        compose.onNodeWithText("All time", substring = false).performClick()

        compose.onNodeWithText(SECOND_DETAIL_LATENCY, substring = false).assertDoesNotExist()
        compose.awaitText(FIRST_JOURNAL)
        compose.waitUntil(20_000) {
            compose.countOf(SECOND_JOURNAL) == 0 && allRangeReads(api) > 0
        }
        nightRow(FIRST_JOURNAL).assertIsNotSelected()
        compose.onNodeWithText(FIRST_DETAIL_LATENCY, substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertOnlyGets()
    }

    @Test
    fun repositoryAccountAndFamilyChangesHardCutBothPanesBeforeReplacementData() {
        val originalApi = installFamily(newApi())
        val replacementApi = installFamily(
            newApi(),
            entries = entries(repositoryEntry()),
            sleepDelayMs = OWNER_DELAY_MS,
        )
        var repo by mutableStateOf(originalApi.repository())
        var session by mutableStateOf(testSession())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, session)
        }
        compose.awaitText(SECOND_JOURNAL)
        nightRow(FIRST_JOURNAL).performScrollTo().performClick()
        assertFirstRealNight()

        compose.runOnIdle { repo = replacementApi.repository() }

        assertGone(FIRST_JOURNAL, SECOND_JOURNAL, FIRST_DETAIL_LATENCY)
        compose.awaitText(REPOSITORY_JOURNAL)
        assertUnselectedWithoutDetail(REPOSITORY_JOURNAL, REPOSITORY_DETAIL)

        nightRow(REPOSITORY_JOURNAL).performScrollTo().performClick()
        compose.onNodeWithText(REPOSITORY_DETAIL, substring = false).assertExists()
        replacementApi.on(
            sleepPath(),
            entries(accountEntry()),
            bodyDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "user-account-2"))
        }

        assertGone(REPOSITORY_JOURNAL, REPOSITORY_DETAIL)
        compose.awaitText(ACCOUNT_JOURNAL)
        assertUnselectedWithoutDetail(ACCOUNT_JOURNAL, ACCOUNT_DETAIL)

        nightRow(ACCOUNT_JOURNAL).performScrollTo().performClick()
        compose.onNodeWithText(ACCOUNT_DETAIL, substring = false).assertExists()
        installFamily(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            entries = entries(familyEntry()),
            sleepDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(activeFamilyId = SECOND_FAMILY_ID) }

        assertGone(ACCOUNT_JOURNAL, ACCOUNT_DETAIL)
        compose.awaitText(FAMILY_JOURNAL)
        assertUnselectedWithoutDetail(FAMILY_JOURNAL, FAMILY_DETAIL)
        assertOnlyGets()
    }

    @Test
    fun personAndRoleChangesDisposeSelectionEditorDraftAndWriteAffordances() {
        val api = installFamily(newApi())
            .onQuery(
                sleepPath(),
                mapOf("member_id" to FIRST_MEMBER_ID),
                BOTH_ENTRIES,
            )
            .onQuery(
                sleepPath(),
                mapOf("member_id" to SECOND_MEMBER_ID),
                entries(secondPersonEntry()),
            )
        val repo = api.repository()
        var session by mutableStateOf(testSession(role = "owner"))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, session)
        }
        compose.awaitText(SECOND_JOURNAL)

        nightRow(FIRST_JOURNAL).performScrollTo().performClick()
        compose.onNodeWithText("Edit night", substring = false).performClick()
        compose.onNode(hasText("Journal", substring = false) and hasSetTextAction())
            .performTextReplacement(PERSON_DRAFT)
        compose.onNodeWithText(PERSON_DRAFT, substring = false).assertExists()

        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }

        assertGone(FIRST_JOURNAL, SECOND_JOURNAL, FIRST_DETAIL_LATENCY, PERSON_DRAFT, "Edit night")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.awaitText(SECOND_PERSON_JOURNAL)
        assertUnselectedWithoutDetail(SECOND_PERSON_JOURNAL, SECOND_PERSON_DETAIL)

        nightRow(SECOND_PERSON_JOURNAL).performScrollTo().performClick()
        compose.onNodeWithText("Edit night", substring = false).performClick()
        compose.onNode(hasText("Journal", substring = false) and hasSetTextAction())
            .performTextReplacement(ROLE_DRAFT)
        api.onQuery(
            sleepPath(),
            mapOf("member_id" to SECOND_MEMBER_ID),
            entries(roleEntry()),
        )
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(SECOND_PERSON_JOURNAL, SECOND_PERSON_DETAIL, ROLE_DRAFT, "Edit night")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.awaitText(ROLE_JOURNAL)
        assertUnselectedWithoutDetail(ROLE_JOURNAL, ROLE_DETAIL)
        nightRow(ROLE_JOURNAL).performScrollTo().performClick()
        compose.onNodeWithText(ROLE_DETAIL, substring = false).assertExists()
        compose.onNodeWithText("Edit night", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Delete night", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Log sleep", substring = false).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellableOldAReadCannotReplaceTheNewAIncarnationAfterAtoBtoA() {
        val api = installFamily(newApi())
            .onQuery(
                sleepPath(),
                mapOf("member_id" to FIRST_MEMBER_ID),
                BOTH_ENTRIES,
            )
            .onQuery(
                sleepPath(),
                mapOf("member_id" to SECOND_MEMBER_ID),
                entries(secondPersonEntry()),
            )
        val lateOldA = gate()
        val repo = repositoryHoldingFirstASleepRead(api, lateOldA)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, testSession())
        }
        await(lateOldA)

        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }
        compose.awaitText(SECOND_PERSON_JOURNAL)
        assertUnselectedWithoutDetail(SECOND_PERSON_JOURNAL, SECOND_PERSON_DETAIL)

        api.onQuery(
            sleepPath(),
            mapOf("member_id" to FIRST_MEMBER_ID),
            entries(returnedAEntry()),
        )
        compose.runOnIdle { ActivePerson.memberId = FIRST_MEMBER_ID }
        compose.awaitText(RETURNED_A_JOURNAL)
        nightRow(RETURNED_A_JOURNAL).performClick()
        compose.onNodeWithText(RETURNED_A_DETAIL, substring = false).assertExists()

        lateOldA.open()
        compose.waitUntil(5_000) { lateOldA.exited.isCompleted }
        compose.waitForIdle()

        nightRow(RETURNED_A_JOURNAL).assertIsSelected()
        compose.onNodeWithText(RETURNED_A_DETAIL, substring = false).assertExists()
        assertGone(FIRST_JOURNAL, SECOND_JOURNAL, SECOND_PERSON_JOURNAL, AUTH_ERROR_TITLE)
        assertTrue("A -> B -> A must create three sleep-read generations", sleepReads(api) >= 3)
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellableWrapped403FromOldACannotHardCutTheNewAIncarnation() {
        val api = installFamily(newApi())
            .onQuery(
                sleepPath(),
                mapOf("member_id" to FIRST_MEMBER_ID),
                BOTH_ENTRIES,
            )
            .onQuery(
                sleepPath(),
                mapOf("member_id" to SECOND_MEMBER_ID),
                entries(secondPersonEntry()),
            )
        val lateOldA = gate()
        val repo = repositoryHoldingFirstASleepRead(api, lateOldA, wrappedRejectionCode = 403)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, testSession())
        }
        await(lateOldA)

        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }
        compose.awaitText(SECOND_PERSON_JOURNAL)
        assertUnselectedWithoutDetail(SECOND_PERSON_JOURNAL, SECOND_PERSON_DETAIL)

        api.onQuery(
            sleepPath(),
            mapOf("member_id" to FIRST_MEMBER_ID),
            entries(returnedAEntry()),
        )
        compose.runOnIdle { ActivePerson.memberId = FIRST_MEMBER_ID }
        compose.awaitText(RETURNED_A_JOURNAL)
        nightRow(RETURNED_A_JOURNAL).performClick()
        compose.onNodeWithText(RETURNED_A_DETAIL, substring = false).assertExists()

        lateOldA.open()
        compose.waitUntil(5_000) { lateOldA.exited.isCompleted }
        compose.waitForIdle()

        nightRow(RETURNED_A_JOURNAL).assertIsSelected()
        compose.onNodeWithText(RETURNED_A_DETAIL, substring = false).assertExists()
        assertGone(FIRST_JOURNAL, SECOND_JOURNAL, SECOND_PERSON_JOURNAL, AUTH_ERROR_TITLE)
        assertTrue("A -> B -> A must create three sleep-read generations", sleepReads(api) >= 3)
        assertOnlyGets()
    }

    @Test
    fun deepLinkedLoggerIsConsumedOnceAfterDismissAcrossAnActivePersonOwnerChange() {
        val api = installFamily(newApi())
            .onQuery(
                sleepPath(),
                mapOf("member_id" to FIRST_MEMBER_ID),
                BOTH_ENTRIES,
            )
            .onQuery(
                sleepPath(),
                mapOf("member_id" to SECOND_MEMBER_ID),
                entries(secondPersonEntry()),
            )
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, testSession(), openLogger = true)
        }
        compose.awaitText(SECOND_JOURNAL)
        compose.onNode(hasText("Log sleep", substring = false) and hasAnyAncestor(isDialog()))
            .assertExists()

        compose.onNode(hasContentDescription("Close") and hasAnyAncestor(isDialog()))
            .performClick()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }

        compose.awaitText(SECOND_PERSON_JOURNAL)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertUnselectedWithoutDetail(SECOND_PERSON_JOURNAL, SECOND_PERSON_DETAIL)
        assertOnlyGets()
    }

    @Test
    fun deepLinkedLoggerIsConsumedOnceAfterDismissAcrossAuthorizationRetry() {
        val api = installFamily(newApi())
        val repo = api.repository()
        val raw = repo.rawApi
        val entryCalls = AtomicInteger()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun sleepEntries(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
            ): List<SleepEntryOut> {
                if (entryCalls.incrementAndGet() == 2) throw httpRejection(401)
                return raw.sleepEntries(familyId, memberId, start, end, limit)
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, testSession(), openLogger = true)
        }
        compose.awaitText(SECOND_JOURNAL)
        compose.onNode(hasContentDescription("Close") and hasAnyAncestor(isDialog()))
            .performClick()
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        // The range lives on the overview card's RangeMenu pill now, not a
        // header chip row.
        compose.onNodeWithContentDescription("Time range, 30 days. Change").performScrollTo().performClick()
        compose.onNodeWithText("All time", substring = false).performClick()
        compose.waitUntil(5_000) { compose.countOf(AUTH_ERROR_TITLE) > 0 }
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = true).assertExists()

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_JOURNAL)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        nightRow(FIRST_JOURNAL).assertIsNotSelected()
        nightRow(SECOND_JOURNAL).assertIsNotSelected()
        assertEquals(3, entryCalls.get())
        assertOnlyGets()
    }

    @Test
    fun wrappedCreate403HardCutsAuthorizationWithAVisibleNonReplayableReceipt() {
        val api = installFamily(newApi())
        val session = testSession()
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope(session.me.id, FAMILY_ID)
        val repo = api.signedInRepository(vault)
        val raw = repo.rawApi
        val createCalls = AtomicInteger()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun createSleep(
                familyId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt {
                createCalls.incrementAndGet()
                throw IOException("wrapped sleep create rejection", httpRejection(403))
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, session, openLogger = true)
        }
        compose.awaitText(SECOND_JOURNAL)

        compose.onNode(hasText("Save", substring = false) and hasAnyAncestor(isDialog()))
            .performClick()

        compose.waitUntil(5_000) { compose.countOf(AUTH_ERROR_TITLE) > 0 }
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = true).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertGone(FIRST_JOURNAL, SECOND_JOURNAL)
        assertEquals(1, createCalls.get())
        assertEquals(403, runBlocking { vault.queue(session.me.id).snapshot().single().failureStatus })
        assertFalse(runBlocking { vault.queue(session.me.id).snapshot().single().willReplay })

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_JOURNAL)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals("screen retry must not replay a rejected create", 1, createCalls.get())
        assertEquals(403, runBlocking { vault.queue(session.me.id).snapshot().single().failureStatus })
        assertFalse(runBlocking { vault.queue(session.me.id).snapshot().single().willReplay })
        assertOnlyGets()
    }

    @Test
    fun directWindowRead401HardCutsRowsSelectionAndScreenRetryReturnsUnselected() {
        val api = installFamily(newApi())
        val repo = api.repository()
        val raw = repo.rawApi
        val entryCalls = AtomicInteger()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun sleepEntries(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
            ): List<SleepEntryOut> {
                if (entryCalls.incrementAndGet() == 2) throw httpRejection(401)
                return raw.sleepEntries(familyId, memberId, start, end, limit)
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, testSession())
        }
        compose.awaitText(SECOND_JOURNAL)

        nightRow(FIRST_JOURNAL).performScrollTo().performClick()
        assertFirstRealNight()
        // The range lives on the overview card's RangeMenu pill now, not a
        // header chip row.
        compose.onNodeWithContentDescription("Time range, 30 days. Change").performScrollTo().performClick()
        compose.onNodeWithText("All time", substring = false).performClick()

        compose.waitUntil(5_000) { compose.countOf(AUTH_ERROR_TITLE) > 0 }
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = true).assertExists()
        assertGone(FIRST_JOURNAL, SECOND_JOURNAL, FIRST_DETAIL_LATENCY)
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_JOURNAL)
        nightRow(FIRST_JOURNAL).assertIsNotSelected()
        nightRow(SECOND_JOURNAL).assertIsNotSelected()
        compose.onNodeWithText(FIRST_DETAIL_LATENCY, substring = false).assertDoesNotExist()
        assertEquals(3, entryCalls.get())
        assertOnlyGets()
    }

    @Test
    fun wrappedDelete403HardCutsSelectionConfirmationAndRetryNeverReplaysDelete() {
        val api = installFamily(newApi())
        val repo = api.repository()
        val raw = repo.rawApi
        val deleteCalls = AtomicInteger()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun deleteSleep(familyId: String, entryId: String) {
                deleteCalls.incrementAndGet()
                throw IllegalStateException("wrapped sleep delete rejection", httpRejection(403))
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_JOURNAL)

        nightRow(SECOND_JOURNAL).performScrollTo().performClick()
        compose.onNodeWithText("Delete night", substring = false).performClick()
        compose.onNodeWithText("Delete sleep entry?", substring = false).assertExists()
        compose.onNode(hasText("Delete", substring = false) and hasAnyAncestor(isDialog()))
            .performClick()

        compose.waitUntil(5_000) { compose.countOf(AUTH_ERROR_TITLE) > 0 }
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = true).assertExists()
        assertGone(FIRST_JOURNAL, SECOND_JOURNAL, SECOND_DETAIL_LATENCY, "Delete sleep entry?")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals(1, deleteCalls.get())

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_JOURNAL)
        nightRow(FIRST_JOURNAL).assertIsNotSelected()
        nightRow(SECOND_JOURNAL).assertIsNotSelected()
        compose.onNodeWithText(SECOND_DETAIL_LATENCY, substring = false).assertDoesNotExist()
        assertEquals("screen retry must not replay a rejected delete", 1, deleteCalls.get())
        assertOnlyGets()
    }

    @Test
    fun successfulDeleteTargetsTheSelectedIdAndDisappearanceClearsSelection() {
        val api = installFamily(newApi())
            .onMethod(sleepEntryPath(SECOND_ID), "DELETE", "", statusCode = 204)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SleepScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_JOURNAL)

        nightRow(SECOND_JOURNAL).performScrollTo().performClick()
        nightRow(SECOND_JOURNAL).assertIsSelected()
        compose.onNodeWithText("Delete night", substring = false).performClick()
        compose.onNodeWithText("Delete sleep entry?", substring = false).assertExists()
        api.on(sleepPath(), entries(FIRST_ENTRY))
        compose.onNode(hasText("Delete", substring = false) and hasAnyAncestor(isDialog()))
            .performClick()

        compose.waitUntil(20_000) {
            deleteCount(api, SECOND_ID) == 1 &&
                sleepReads(api) >= 2 &&
                compose.countOf(SECOND_JOURNAL) == 0
        }
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        nightRow(FIRST_JOURNAL).assertIsNotSelected()
        compose.onNodeWithText(SECOND_DETAIL_LATENCY, substring = false).assertDoesNotExist()
        assertEquals(
            listOf(""),
            api.requestBodies
                .filter { (method, path, _) ->
                    method == "DELETE" && path == sleepEntryPath(SECOND_ID)
                }
                .map { it.third },
        )
        assertEquals(0, deleteCount(api, FIRST_ID))
        assertOnlyGetsExcept("DELETE", sleepEntryPath(SECOND_ID))
    }

    private fun assertPartialClockFacts(widthDp: Int) {
        lateinit var activity: ComponentActivity
        val api = installFamily(newApi(), entries = PARTIAL_CLOCK_ENTRIES)
        val repo = api.repository()
        compose.renderScreen(widthDp = widthDp, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            SleepScreen(repo, testSession())
        }
        compose.awaitText(DURATION_ONLY_JOURNAL)

        fun open(journal: String) {
            if (widthDp >= 840) {
                nightRow(journal).performScrollTo().performClick()
            } else {
                compose.onNodeWithText(journal, substring = true).performScrollTo().performClick()
            }
        }

        fun closeCompactDetail() {
            if (widthDp < 840) {
                compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
                compose.awaitText(DURATION_ONLY_JOURNAL)
            }
        }

        open(BED_ONLY_JOURNAL)
        compose.onNodeWithText("Bedtime 22:15", substring = false).assertExists()
        closeCompactDetail()

        open(WAKE_ONLY_JOURNAL)
        compose.onNodeWithText("Wake 06:10", substring = false).assertExists()
        closeCompactDetail()

        open(DURATION_ONLY_JOURNAL)
        compose.onNodeWithText(
            "Logged as a duration, with no bedtime or wake time. · Device",
            substring = false,
        ).assertExists()
        assertOnlyGets()
    }

    private fun repositoryHoldingFirstASleepRead(
        api: FakeApi,
        gate: Gate,
        wrappedRejectionCode: Int? = null,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        val holdFirstA = AtomicBoolean(true)
        repo.rebindApi(object : ApiService by raw {
            override suspend fun sleepEntries(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
            ): List<SleepEntryOut> {
                val result = raw.sleepEntries(familyId, memberId, start, end, limit)
                if (memberId == FIRST_MEMBER_ID && holdFirstA.compareAndSet(true, false)) {
                    withContext(NonCancellable) {
                        gate.hold()
                        if (wrappedRejectionCode != null) {
                            throw IOException(
                                "late wrapped sleep rejection",
                                httpRejection(wrappedRejectionCode),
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

    private fun assertFirstRealNight() {
        compose.onNodeWithText("In bed 22:30–06:30 · Device", substring = false)
            .assertExists()
        compose.onNodeWithText("Recorded asleep 7h 30m", substring = false).assertExists()
        compose.onNodeWithText("Quality 5/5", substring = false).assertExists()
        compose.onNodeWithText(FIRST_DETAIL_LATENCY, substring = false).assertExists()
        compose.onNodeWithText("Awakenings", substring = false).assertExists()
        compose.onNodeWithText("Sleep efficiency", substring = false).assertExists()
        compose.onNodeWithText("93.8%", substring = false).assertExists()
        compose.onNodeWithText("Times up to pee", substring = false).assertExists()
        compose.onNodeWithText(FIRST_JOURNAL, substring = false).assertExists()
        compose.onNodeWithContentDescription(HYPNOGRAM_DESCRIPTION, substring = true)
            .assertExists()
    }

    private fun assertSecondRealNight() {
        compose.onNodeWithText("In bed 23:45–06:30", substring = false).assertExists()
        compose.onNodeWithText("Reported asleep 6h 30m", substring = false).assertExists()
        compose.onNodeWithText("Quality 3/5", substring = false).assertExists()
        compose.onNodeWithText(SECOND_DETAIL_LATENCY, substring = false).assertExists()
        compose.onNodeWithText("Awakenings", substring = false).assertExists()
        compose.onNodeWithText("Sleep efficiency", substring = false).assertExists()
        compose.onNodeWithText("Sleep efficiency unavailable — awake time wasn't measured.", substring = false).assertExists()
        compose.onNodeWithText("Times up to pee", substring = false).assertExists()
        compose.onNodeWithText(SECOND_JOURNAL, substring = false).assertExists()
    }

    private fun nightRow(journal: String) =
        compose.onNode(hasText(journal, substring = true) and isSelectable())

    private fun assertUnselectedWithoutDetail(journal: String, detail: String) {
        nightRow(journal).assertIsNotSelected()
        compose.onNodeWithText(detail, substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    private fun assertGone(vararg text: String) {
        text.forEach { compose.onAllNodesWithText(it, substring = true).assertCountEquals(0) }
    }

    private fun awaitInitialReads(api: FakeApi) {
        compose.waitUntil(20_000) {
            sleepReads(api) >= 1 &&
                api.requests.count { it == "GET ${eventsPath()}" } >= 1 &&
                api.requests.count { it == "GET ${measurementsPath()}" } >= 2
        }
    }

    private fun installFamily(
        api: FakeApi,
        familyId: String = FAMILY_ID,
        entries: String = BOTH_ENTRIES,
        members: String = MEMBERS,
        sleepDelayMs: Long = 0,
    ) = api
        .on(membersPath(familyId), members)
        .on(sleepPath(familyId), entries, bodyDelayMs = sleepDelayMs)
        .on(eventsPath(familyId), "[]")
        .on(measurementsPath(familyId), "[]")

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun membersPath(familyId: String = FAMILY_ID) = "families/$familyId/members"

    private fun sleepPath(familyId: String = FAMILY_ID) = "families/$familyId/sleep-entries"

    private fun sleepEntryPath(id: String, familyId: String = FAMILY_ID) =
        "${sleepPath(familyId)}/$id"

    private fun eventsPath(familyId: String = FAMILY_ID) = "families/$familyId/events"

    private fun measurementsPath(familyId: String = FAMILY_ID) =
        "families/$familyId/measurements"

    private fun sleepReads(api: FakeApi, familyId: String = FAMILY_ID) =
        api.requests.count { it == "GET ${sleepPath(familyId)}" }

    private fun allRangeReads(api: FakeApi) = api.requestUrls.count {
        it.contains("/sleep-entries") && it.contains("start=1900-01-01")
    }

    private fun deleteCount(api: FakeApi, id: String) =
        api.requests.count { it == "DELETE ${sleepEntryPath(id)}" }

    private fun assertOnlyGets() {
        val requests = apis.flatMap { it.requests }
        assertTrue("Sleep selection must stay read-only: $requests", requests.all { it.startsWith("GET ") })
    }

    private fun assertOnlyGetsExcept(method: String, path: String) {
        val requests = apis.flatMap { it.requests }
        assertTrue(
            "Unexpected Sleep request: $requests",
            requests.all { it.startsWith("GET ") || it == "$method $path" },
        )
    }

    private fun httpRejection(code: Int) = HttpException(
        Response.error<String>(code, "{}".toResponseBody("application/json".toMediaType())),
    )

    private fun entries(vararg rows: String) = rows.joinToString(",", "[", "]")

    private fun simpleEntry(
        id: String,
        memberId: String,
        nightOf: String,
        journal: String,
        latency: Int,
    ) =
        """{"id":"$id","member_id":"$memberId","night_of":"$nightOf","source":"manual","sleep_start":"${previousDay(nightOf)}T22:45:00Z","sleep_end":"${nightOf}T06:45:00Z","duration_min":420,"quality":4,"awakenings":1,"nocturia":0,"latency_min":$latency,"journal":"$journal"}"""

    private fun previousDay(date: String) = java.time.LocalDate.parse(date).minusDays(1).toString()

    private fun repositoryEntry() = simpleEntry(
        REPOSITORY_ID,
        FIRST_MEMBER_ID,
        "2026-09-08",
        REPOSITORY_JOURNAL,
        8,
    )

    private fun accountEntry() = simpleEntry(
        ACCOUNT_ID,
        FIRST_MEMBER_ID,
        "2026-09-07",
        ACCOUNT_JOURNAL,
        9,
    )

    private fun familyEntry() = simpleEntry(
        FAMILY_ID_ENTRY,
        FIRST_MEMBER_ID,
        "2026-09-06",
        FAMILY_JOURNAL,
        10,
    )

    private fun secondPersonEntry() = simpleEntry(
        SECOND_PERSON_ID,
        SECOND_MEMBER_ID,
        "2026-09-05",
        SECOND_PERSON_JOURNAL,
        11,
    )

    private fun roleEntry() = simpleEntry(
        ROLE_ID,
        SECOND_MEMBER_ID,
        "2026-09-04",
        ROLE_JOURNAL,
        13,
    )

    private fun restoredSecondEntry() = simpleEntry(
        SECOND_ID,
        FIRST_MEMBER_ID,
        "2026-09-09",
        RESTORED_JOURNAL,
        37,
    )

    private fun returnedAEntry() = simpleEntry(
        RETURNED_A_ID,
        FIRST_MEMBER_ID,
        "2026-09-03",
        RETURNED_A_JOURNAL,
        17,
    )

    private companion object {
        const val SECOND_FAMILY_ID = "family-2"
        const val FIRST_MEMBER_ID = "mem-1"
        const val SECOND_MEMBER_ID = "mem-2"
        const val FIRST_ID = "sleep-first"
        const val SECOND_ID = "sleep-second"

        const val FIRST_JOURNAL = "Cool room and no screens after ten."
        const val SECOND_JOURNAL = "Late film and woke three times."
        const val FIRST_DETAIL_LATENCY = "12 min to fall asleep"
        const val SECOND_DETAIL_LATENCY = "26 min to fall asleep"
        const val RESTORED_JOURNAL = "Reloaded body for the same stable night ID."
        const val RESTORED_DETAIL_LATENCY = "37 min to fall asleep"
        const val HYPNOGRAM_DESCRIPTION = "Sleep stages hypnogram"

        const val REPOSITORY_ID = "sleep-repository"
        const val REPOSITORY_JOURNAL = "Repository replacement private sleep note."
        const val REPOSITORY_DETAIL = "8 min to fall asleep"
        const val ACCOUNT_ID = "sleep-account"
        const val ACCOUNT_JOURNAL = "Account replacement private sleep note."
        const val ACCOUNT_DETAIL = "9 min to fall asleep"
        const val FAMILY_ID_ENTRY = "sleep-family"
        const val FAMILY_JOURNAL = "Family replacement private sleep note."
        const val FAMILY_DETAIL = "10 min to fall asleep"
        const val SECOND_PERSON_ID = "sleep-second-person"
        const val SECOND_PERSON_JOURNAL = "Second-person private sleep note."
        const val SECOND_PERSON_DETAIL = "11 min to fall asleep"
        const val ROLE_ID = "sleep-role"
        const val ROLE_JOURNAL = "Viewer-role private sleep note."
        const val ROLE_DETAIL = "13 min to fall asleep"
        const val RETURNED_A_ID = "sleep-returned-a"
        const val RETURNED_A_JOURNAL = "Fresh A-incarnation private sleep note."
        const val RETURNED_A_DETAIL = "17 min to fall asleep"

        const val BED_ONLY_JOURNAL = "Bedtime-only sleep detail."
        const val WAKE_ONLY_JOURNAL = "Wake-only sleep detail."
        const val DURATION_ONLY_JOURNAL = "Device duration-only sleep detail."

        const val PERSON_DRAFT = "PERSON-BOUNDARY-SLEEP-DRAFT"
        const val ROLE_DRAFT = "ROLE-BOUNDARY-SLEEP-DRAFT"
        const val AUTH_ERROR_TITLE = "Could not load sleep"
        const val OUTSIDE = "Outside sleep"
        const val OWNER_DELAY_MS = 700L

        const val MEMBERS =
            """[{"id":"$FIRST_MEMBER_ID","display_name":"Maya Ellison","is_self":true},{"id":"$SECOND_MEMBER_ID","display_name":"Leo Ellison","is_self":false}]"""

        const val FIRST_ENTRY =
            """{"id":"$FIRST_ID","member_id":"$FIRST_MEMBER_ID","night_of":"2026-09-10","source":"device","duration_basis":"device","sleep_start":"2026-09-09T22:30:00Z","sleep_end":"2026-09-10T06:30:00Z","duration_min":450,"quality":5,"awakenings":2,"nocturia":1,"latency_min":12,"journal":"$FIRST_JOURNAL","stages":[{"stage":"light","start":"2026-09-09T22:30:00Z","end":"2026-09-09T23:30:00Z"},{"stage":"deep","start":"2026-09-09T23:30:00Z","end":"2026-09-10T01:30:00Z"},{"stage":"rem","start":"2026-09-10T01:30:00Z","end":"2026-09-10T03:00:00Z"},{"stage":"awake","start":"2026-09-10T03:00:00Z","end":"2026-09-10T03:15:00Z"},{"stage":"light","start":"2026-09-10T03:15:00Z","end":"2026-09-10T06:30:00Z"}]}"""

        const val SECOND_ENTRY =
            """{"id":"$SECOND_ID","member_id":"$FIRST_MEMBER_ID","night_of":"2026-09-09","source":"manual","duration_basis":"reported","sleep_start":"2026-09-08T23:45:00Z","sleep_end":"2026-09-09T06:30:00Z","duration_min":390,"quality":3,"awakenings":3,"nocturia":2,"latency_min":26,"journal":"$SECOND_JOURNAL"}"""

        const val BOTH_ENTRIES = "[$FIRST_ENTRY,$SECOND_ENTRY]"

        const val BED_ONLY_ENTRY =
            """{"id":"sleep-bed-only","member_id":"$FIRST_MEMBER_ID","night_of":"2026-09-10","source":"manual","sleep_start":"2026-09-09T22:15:00Z","duration_min":420,"journal":"$BED_ONLY_JOURNAL"}"""

        const val WAKE_ONLY_ENTRY =
            """{"id":"sleep-wake-only","member_id":"$FIRST_MEMBER_ID","night_of":"2026-09-09","source":"manual","sleep_end":"2026-09-09T06:10:00Z","duration_min":405,"journal":"$WAKE_ONLY_JOURNAL"}"""

        const val DURATION_ONLY_ENTRY =
            """{"id":"sleep-device-duration","member_id":"$FIRST_MEMBER_ID","night_of":"2026-09-08","source":"device","duration_min":435,"journal":"$DURATION_ONLY_JOURNAL"}"""

        const val PARTIAL_CLOCK_ENTRIES =
            "[$BED_ONLY_ENTRY,$WAKE_ONLY_ENTRY,$DURATION_ONLY_ENTRY]"
    }
}
