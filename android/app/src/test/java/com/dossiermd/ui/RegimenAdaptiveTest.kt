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
import com.dossiermd.awaitWithTimeout
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.Motion
import com.google.gson.JsonParser
import java.io.IOException
import java.time.LocalDate
import java.util.concurrent.CopyOnWriteArrayList
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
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
 * Regimen's adaptive selection and ownership contract. Existing presentation, delete-retry,
 * dose-change-retry, and screenshot suites remain the owners of their focused legacy behavior.
 * This suite pins the 839/840 boundary for both regimen kinds, stable-id reconciliation, complete
 * repository/account/family/person/kind/filter/effective-role ownership, authorization rejection,
 * and captured-target dose writes across owner disposal.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RegimenAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<DoseGate>()
    private val format = AccountFormatPreferences(
        country = "GB", timezone = "Europe/London", date_style = "ymd", time_style = "h12",
    )
    private lateinit var previousDateStyle: String
    private var previousRefresh = 0

    @Before
    fun setup() {
        previousDateStyle = DateFormatPrefs.dateStyle
        DateFormatPrefs.dateStyle = "ymd"
        previousRefresh = SupplementsRefresh.version
        ActivePerson.memberId = MEMBER_A
    }

    @After
    fun teardown() {
        gates.forEach(DoseGate::open)
        compose.mainClock.autoAdvance = true
        ActivePerson.memberId = null
        DateFormatPrefs.clear()
        DateFormatPrefs.dateStyle = previousDateStyle
        SupplementsRefresh.version = previousRefresh
        try {
            if (gates.isNotEmpty()) {
                compose.waitForSessionCondition { gates.all { it.exits.size == it.attempts.size } }
            }
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun at839MedicationKeepsCurrentInlineRealDetailAndBackLeavesDestination() {
        assertCompactCurrentBehavior("medication", MED_ALPHA_NAME, MED_ALPHA_STORAGE)
    }

    @Test
    fun at839SupplementKeepsCurrentInlineRealDetailAndBackLeavesDestination() {
        assertCompactCurrentBehavior("supplement", SUP_ALPHA_NAME, SUP_ALPHA_STORAGE)
    }

    @Test
    fun at840MedicationRetainsListReplacesSameRealDetailAndBackLeavesDestination() {
        assertWideReplacement("medication", MED_ALPHA_NAME, MED_ALPHA_STORAGE, MED_BETA_NAME, MED_BETA_STORAGE)
    }

    @Test
    fun at840SupplementRetainsListReplacesSameRealDetailAndBackLeavesDestination() {
        assertWideReplacement("supplement", SUP_ALPHA_NAME, SUP_ALPHA_STORAGE, SUP_BETA_NAME, SUP_BETA_STORAGE)
    }

    @Test
    fun at840RestoresStableSelectedRegimenId() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = install(newApi())
        val vm = testViewModel(api.repository())
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                SupplementsScreen(
                    vm,
                    testSession(),
                    kind = "medication",
                    preselectMemberId = MEMBER_A,
                    day = DAY,
                    captureInstant = { CAPTURED_AT },
                )
            }
        }
        compose.awaitText(MED_BETA_NAME)
        openAll("medication")
        selectWide(MED_BETA_NAME)
        compose.awaitText("Storage: $MED_BETA_STORAGE")
        val readsBeforeRestore = regimenReads(api)

        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            regimenReads(api) > readsBeforeRestore && compose.countOf(MED_BETA_STORAGE) > 0
        }
        compose.onNode(hasText(MED_BETA_NAME) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("Storage: $MED_BETA_STORAGE", substring = false).assertExists()
        compose.onNodeWithText(MED_ALPHA_NAME, substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun bareMedicationRouteRestoresPersonScopeAndSelectedRegimenTogether() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = install(newApi())
        val vm = testViewModel(api.repository())
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                SupplementsScreen(
                    vm,
                    testSession(),
                    kind = "medication",
                    day = DAY,
                    captureInstant = { CAPTURED_AT },
                )
            }
        }
        compose.awaitText(MED_BOB_NAME)
        compose.onNodeWithContentDescription("Showing Everyone. Switch person").performClick()
        compose.onNodeWithText("Bob Example", substring = false).performClick()
        compose.waitUntil(20_000) {
            compose.countOf(MED_BOB_NAME) > 0 && compose.countOf(MED_ALPHA_NAME) == 0
        }
        openAll("medication")
        selectWide(MED_BOB_NAME)
        compose.awaitText("Storage: $MED_BOB_STORAGE")
        val readsBeforeRestore = regimenReads(api)

        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            regimenReads(api) > readsBeforeRestore && compose.countOf(MED_BOB_NAME) > 0
        }
        compose.onNodeWithContentDescription("Showing Bob Example. Switch person").assertExists()
        compose.onNode(hasText(MED_BOB_NAME) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("Storage: $MED_BOB_STORAGE", substring = false).assertExists()
        assertGone(MED_ALPHA_NAME, MED_BETA_NAME)
        assertOnlyGets()
    }

    @Test
    fun refreshedTodayRowsKeepSwipeActionBoundToStableDoseIdentity() {
        val medications = regimens(
            regimen(ROW_A_ID, MEMBER_A, "medication", ROW_A_NAME, 10, "mg", "twice_daily", 2, "Store A"),
            regimen(ROW_B_ID, MEMBER_A, "medication", ROW_B_NAME, 20, "mg", "daily", 1, "Store B"),
        )
        val api = install(newApi(), medications = medications, supplements = "[]")
        api.onMethod(
            regimenLogPath(ROW_A_ID),
            "POST",
            intakeJson("intake-row-a-write", ROW_A_ID, MEMBER_A),
        )
        api.onMethod(
            regimenLogPath(ROW_B_ID),
            "POST",
            intakeJson("intake-row-b-write", ROW_B_ID, MEMBER_A),
        )
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(
                vm,
                testSession(),
                kind = "medication",
                preselectMemberId = MEMBER_A,
                day = DAY,
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText("2 doses due")
        actionableSwipeRow(ROW_A_NAME).assertExists()
        actionableSwipeRow(ROW_B_NAME).assertExists()

        api.on(intakesPath(), "[${intakeJson("intake-row-a-existing", ROW_A_ID, MEMBER_A)}]")
        compose.runOnIdle { SupplementsRefresh.bump() }
        compose.waitUntil(20_000) {
            compose.onAllNodesWithText("Taken", substring = false).fetchSemanticsNodes().isNotEmpty()
        }

        compose.mainClock.autoAdvance = false
        actionableSwipeRow(ROW_A_NAME).performScrollTo().performTouchInput { swipeRight() }
        compose.mainClock.advanceTimeUntil(timeoutMillis = 2_000) {
            compose.onAllNodesWithText("Undo", substring = false).fetchSemanticsNodes().isNotEmpty()
        }
        compose.mainClock.advanceTimeBy(6_000)
        compose.mainClock.autoAdvance = true
        compose.waitUntil(20_000) { doseWrites(api).isNotEmpty() }

        val writes = doseWrites(api)
        assertEquals(listOf(regimenLogPath(ROW_A_ID)), writes.map { it.second })
        assertEquals(0, writes.count { it.second == regimenLogPath(ROW_B_ID) })
        val body = JsonParser.parseString(writes.single().third).asJsonObject
        assertEquals(CAPTURED_AT, body["taken_at"].asString)
        assertOnlyGetsExcept(setOf(regimenLogPath(ROW_A_ID), regimenLogPath(ROW_B_ID)))
    }

    @Test
    fun singleRegimenSwipeUndoReceiptNamesThatRegimen() {
        val api = install(
            newApi(),
            medications = regimens(boundaryRegimen(MED_ALPHA_ID, MED_ALPHA_NAME, MED_ALPHA_STORAGE)),
            supplements = "[]",
        )
        api.onMethod(
            regimenLogPath(MED_ALPHA_ID),
            "POST",
            intakeJson("intake-alpha-write", MED_ALPHA_ID, MEMBER_A),
        )
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(
                vm,
                testSession(),
                kind = "medication",
                preselectMemberId = MEMBER_A,
                day = DAY,
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText(MED_ALPHA_NAME)
        compose.mainClock.autoAdvance = false
        actionableSwipeRow(MED_ALPHA_NAME).performScrollTo().performTouchInput { swipeRight() }
        compose.mainClock.advanceTimeUntil(timeoutMillis = 2_000) {
            compose.onAllNodesWithText("Undo", substring = false).fetchSemanticsNodes().isNotEmpty()
        }

        try {
            compose.onNode(
                hasContentDescription(MED_ALPHA_NAME, substring = true) and
                    hasContentDescription("Undo within five seconds.", substring = true),
            ).assertExists()
        } finally {
            compose.onNodeWithText("Undo", substring = false).performClick()
            compose.mainClock.autoAdvance = true
        }
        assertTrue("Undo must discard the named single-regimen write", doseWrites(api).isEmpty())
        assertOnlyGetsExcept(setOf(regimenLogPath(MED_ALPHA_ID)))
    }

    @Test
    fun changingTodayViewCannotReenableAnInFlightDoseWrite() {
        val api = install(newApi())
        val gate = DoseGate().also { gates += it }
        val session = testSession(format = format)
        val vm = compose.loggedInTestViewModel(repositoryHoldingDose(api, gate), session)
        var mounted by mutableStateOf(true)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            if (mounted) {
                SupplementsScreen(
                    vm,
                    session,
                    kind = "medication",
                    preselectMemberId = MEMBER_A,
                    day = DAY,
                    captureInstant = { CAPTURED_AT },
                )
            }
        }
        try {
            compose.awaitText(MED_ALPHA_NAME)
            compose.onNodeWithContentDescription("Log dose · $MED_ALPHA_NAME").performClick()
            compose.waitForSessionCondition { gate.attempts.size == 1 }

            openAll("medication")
            compose.onNode(hasText("Today", substring = false) and hasClickAction()).performClick()
            compose.waitUntil(20_000) {
                compose.onAllNodesWithContentDescription("Open $MED_ALPHA_NAME").fetchSemanticsNodes().isNotEmpty()
            }
            compose.onNodeWithContentDescription("Log dose · $MED_ALPHA_NAME").assertDoesNotExist()
            assertEquals("view changes must not permit a duplicate in-flight dose", 1, gate.attempts.size)
            assertCapturedDose(gate.attempts.single(), MED_ALPHA_ID)
        } finally {
            compose.runOnIdle { mounted = false }
            compose.waitUntil(5_000) { compose.countOf(MED_ALPHA_NAME) == 0 }
            gate.open()
            compose.waitForSessionCondition { gate.exits.size == gate.attempts.size }
        }
    }

    @Test
    fun dailyRegimenWithoutAdherenceHistoryNeverRendersAsPrn() {
        val noHistory = boundaryRegimen(NO_HISTORY_ID, NO_HISTORY_NAME, NO_HISTORY_STORAGE)
            .replace("\"adherence_30d\":0.75", "\"adherence_30d\":null")
        val api = install(newApi(), medications = regimens(noHistory), supplements = "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(
                vm,
                testSession(),
                kind = "medication",
                preselectMemberId = MEMBER_A,
                day = DAY,
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText(NO_HISTORY_NAME)

        selectToday(NO_HISTORY_NAME)

        compose.awaitText("Storage: $NO_HISTORY_STORAGE")
        compose.onNodeWithText("Building history", substring = false).assertExists() // short state
        compose.onNodeWithText("PRN", substring = false).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun allHistoryRequestsTheRegimensIntervalBeyondTheDefaultYear() {
        val oldRegimen = boundaryRegimen(MED_ALPHA_ID, MED_ALPHA_NAME, MED_ALPHA_STORAGE).replace("2026-08-01", "2024-01-01")
        val api = install(newApi(), medications = regimens(oldRegimen), supplements = "[]")
        val repo = api.repository()
        val requested = java.util.concurrent.CopyOnWriteArrayList<Pair<String?, String?>>()
        repo.rebindApi(object : com.dossiermd.data.ApiService by repo.rawApi {
            override suspend fun supplementIntakes(familyId: String, supplementId: String?, memberId: String?, start: String?, end: String?, limit: Int?, dayTimezone: String?): List<com.dossiermd.data.SupplementIntakeOut> {
                if (supplementId == MED_ALPHA_ID) requested += start to end
                return if (supplementId == MED_ALPHA_ID && start != null && start <= "2024-02-03")
                    listOf(com.dossiermd.data.SupplementIntakeOut("old-dose", MED_ALPHA_ID, MEMBER_A, "2024-02-03")) else emptyList()
            }
        })
        val session = testSession(format = format)
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.renderScreen(widthDp = 840, heightDp = 900) { SupplementsScreen(vm, session, kind = "medication", preselectMemberId = MEMBER_A, day = DAY) }
        compose.awaitText(MED_ALPHA_NAME)
        openAll("medication")
        selectWide(MED_ALPHA_NAME)
        compose.onNodeWithText("History", substring = false).performClick()
        compose.onNode(hasText("All", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(5_000) { requested.any { it.first == "2024-01-01" && it.second != null } }
        compose.waitUntil(5_000) { compose.onAllNodesWithContentDescription("${fmtDate("2024-02-03")} — 1 taken · 1 expected", substring = true).fetchSemanticsNodes().isNotEmpty() }
        assertTrue("All must request the old interval, rather than certify the server's default year: $requested",
            requested.any { it.first == "2024-01-01" && it.second != null })
    }

    @Test
    fun personKindAndFilterChangesDisposeSelectionAndOpenActionState() {
        val api = install(newApi())
        val session = testSession(format = format)
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        var personId by mutableStateOf(MEMBER_A)
        var kind by mutableStateOf("medication")
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(
                vm,
                session,
                kind = kind,
                preselectMemberId = personId,
                day = DAY,
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText(MED_ALPHA_NAME)
        openAll("medication")
        selectWide(MED_BETA_NAME)
        compose.onNodeWithText("History", substring = false).performClick()
        compose.onNode(isDialog()).assertExists()
        val historyDay = hasContentDescription("${fmtDate(DAY.minusDays(1).toString())} — 0 taken · 2 expected", substring = true)
        compose.waitUntil(5_000) { compose.onAllNodes(historyDay).fetchSemanticsNodes().isNotEmpty() }
        // Expose the heatmap vertically before scrolling its horizontal row to the day.
        compose.onNode(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.HorizontalScrollAxisRange)
            and hasAnyDescendant(historyDay)).performScrollTo()
        compose.onNode(historyDay).performScrollTo().assertIsDisplayed().performClick()
        compose.awaitText("Dose history")
        assertOnlyGets()

        compose.runOnIdle { personId = MEMBER_B }

        assertGone(MED_ALPHA_NAME, MED_BETA_NAME, MED_BETA_STORAGE)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.awaitText(MED_BOB_NAME)
        todayRow(MED_BOB_NAME).assertIsNotSelected()

        openAll("medication")
        selectWide(MED_BOB_NAME)
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNode(hasText("Name") and hasSetTextAction())
            .performTextReplacement(OWNER_DRAFT)
        compose.onNodeWithText(OWNER_DRAFT, substring = false).assertExists()

        compose.runOnIdle { kind = "supplement" }

        assertGone(MED_BOB_NAME, MED_BOB_STORAGE, OWNER_DRAFT, "Edit supplement")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.awaitText(SUP_BOB_NAME)
        openAll("supplement")
        selectWide(SUP_BOB_NAME)
        compose.onNodeWithText("Storage: $SUP_BOB_STORAGE", substring = false).assertExists()

        compose.onNode(hasText("Today", substring = false) and hasClickAction()).performClick()

        compose.onNodeWithText("Storage: $SUP_BOB_STORAGE", substring = false).assertDoesNotExist()
        todayRow(SUP_BOB_NAME).assertIsNotSelected()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertOnlyGets()
    }

    @Test
    fun repositoryAccountFamilyAndRoleChangesHardCutProtectedRegimenState() {
        val originalApi = install(newApi())
        val replacementApi = install(
            newApi(),
            medications = regimens(boundaryRegimen(REPOSITORY_ID, REPOSITORY_NAME, REPOSITORY_STORAGE)),
            supplements = "[]",
            delayMs = OWNER_DELAY_MS,
        )
        var vm by mutableStateOf(testViewModel(originalApi.repository()))
        var session by mutableStateOf(testSession())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(
                vm,
                session,
                kind = "medication",
                preselectMemberId = MEMBER_A,
                day = DAY,
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText(MED_BETA_NAME)
        openAll("medication")
        selectWide(MED_BETA_NAME)
        compose.onNodeWithText("Edit", substring = false).performClick()
        compose.onNode(hasText("Name") and hasSetTextAction())
            .performTextReplacement(REPOSITORY_DRAFT)

        compose.runOnIdle { vm = testViewModel(replacementApi.repository()) }

        assertGone(MED_ALPHA_NAME, MED_BETA_NAME, MED_BETA_STORAGE, REPOSITORY_DRAFT, "Edit supplement")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.awaitText(REPOSITORY_NAME)
        assertUnselectedWithoutDetail(REPOSITORY_NAME, REPOSITORY_STORAGE)

        install(
            replacementApi,
            medications = regimens(boundaryRegimen(ACCOUNT_ID, ACCOUNT_NAME, ACCOUNT_STORAGE)),
            supplements = "[]",
            delayMs = OWNER_DELAY_MS,
        )
        selectToday(REPOSITORY_NAME)
        compose.runOnIdle { session = session.copy(me = session.me.copy(id = "user-account-2")) }

        assertGone(REPOSITORY_NAME, REPOSITORY_STORAGE)
        compose.awaitText(ACCOUNT_NAME)
        assertUnselectedWithoutDetail(ACCOUNT_NAME, ACCOUNT_STORAGE)

        install(
            replacementApi,
            familyId = SECOND_FAMILY,
            medications = regimens(boundaryRegimen(FAMILY_ID_2, FAMILY_NAME, FAMILY_STORAGE)),
            supplements = "[]",
            delayMs = OWNER_DELAY_MS,
        )
        selectToday(ACCOUNT_NAME)
        compose.runOnIdle { session = session.copy(activeFamilyId = SECOND_FAMILY) }

        assertGone(ACCOUNT_NAME, ACCOUNT_STORAGE)
        compose.awaitText(FAMILY_NAME)
        assertUnselectedWithoutDetail(FAMILY_NAME, FAMILY_STORAGE)

        install(
            replacementApi,
            familyId = SECOND_FAMILY,
            medications = regimens(boundaryRegimen(ROLE_ID, ROLE_NAME, ROLE_STORAGE)),
            supplements = "[]",
            delayMs = OWNER_DELAY_MS,
        )
        selectToday(FAMILY_NAME)
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(FAMILY_NAME, FAMILY_STORAGE)
        compose.awaitText(ROLE_NAME)
        assertUnselectedWithoutDetail(ROLE_NAME, ROLE_STORAGE)
        selectToday(ROLE_NAME)
        compose.onNodeWithText("Storage: $ROLE_STORAGE", substring = false).assertExists()
        compose.onNodeWithText("Edit", substring = false).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun wrapped403FromSelectedDoseHardCutsAndScreenRetryNeverReplaysWrite() {
        val api = install(newApi())
        val calls = CopyOnWriteArrayList<CapturedDose>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt {
                calls += CapturedDose(familyId, supplementId, decodeIntake(body))
                throw IOException("wrapped rejection", httpRejection(403))
            }
        })
        val vm = testViewModel(repo)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(
                vm,
                testSession(),
                kind = "medication",
                preselectMemberId = MEMBER_A,
                day = DAY,
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText(MED_BETA_NAME)
        openAll("medication")
        selectWide(MED_BETA_NAME)
        compose.onNodeWithText("Log dose", substring = false).performClick()

        compose.waitUntil(5_000) { calls.size == 1 && compose.countOf("Try again") > 0 }
        assertGone(MED_ALPHA_NAME, MED_BETA_NAME, MED_BETA_STORAGE)
        compose.onNodeWithText("Regimen details.", substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertCapturedDose(calls.single(), MED_BETA_ID)

        compose.onNodeWithText("Try again", substring = false).performClick()

        compose.awaitText(MED_BETA_NAME)
        todayRow(MED_BETA_NAME).assertIsNotSelected()
        assertEquals("screen retry must not replay the rejected dose", 1, calls.size)
        assertOnlyGets()
    }

    @Test
    fun successfulDeleteClearsSelectedWideDetailAndUsesExactId() {
        val api = install(newApi())
        api.onMethod(regimenPath(MED_BETA_ID), "DELETE", "", statusCode = 204)
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(
                vm,
                testSession(),
                kind = "medication",
                preselectMemberId = MEMBER_A,
                day = DAY,
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText(MED_BETA_NAME)
        openAll("medication")
        selectWide(MED_BETA_NAME)
        // Delete belongs to the regimen's detail, once. It used to be repeated inside the Edit
        // form, so which control the user found decided which one they pressed.
        compose.onNodeWithText("Delete", substring = false).performScrollTo().performClick()
        compose.awaitText("Delete $MED_BETA_NAME?")
        install(api, medications = MED_ALPHA_ONLY)

        compose.onNode(
            hasText("Delete", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()

        compose.waitUntil(20_000) {
            deleteCount(api, MED_BETA_ID) == 1 && compose.countOf(MED_BETA_NAME) == 0
        }
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNode(hasText(MED_ALPHA_NAME) and isSelectable()).assertIsNotSelected()
        assertGone(MED_BETA_NAME, MED_BETA_STORAGE, "Regimen details")
        assertEquals(
            listOf(""),
            api.requestBodies.filter { it.first == "DELETE" && it.second == regimenPath(MED_BETA_ID) }
                .map { it.third },
        )
        assertEquals(0, deleteCount(api, MED_ALPHA_ID))
        assertOnlyGetsExcept("DELETE", regimenPath(MED_BETA_ID))
    }

    @Test
    fun selectedRegimenDisappearanceClearsWideSelection() {
        val api = install(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(
                vm,
                testSession(),
                kind = "medication",
                preselectMemberId = MEMBER_A,
                day = DAY,
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText(MED_BETA_NAME)
        openAll("medication")
        selectWide(MED_BETA_NAME)
        compose.onNodeWithText("Storage: $MED_BETA_STORAGE", substring = false).assertExists()
        install(api, medications = MED_ALPHA_ONLY)

        compose.runOnIdle { SupplementsRefresh.bump() }

        compose.waitUntil(20_000) {
            compose.countOf(MED_BETA_NAME) == 0 && compose.countOf(MED_ALPHA_NAME) > 0
        }
        compose.onNode(hasText(MED_ALPHA_NAME) and isSelectable()).assertIsNotSelected()
        assertGone(MED_BETA_STORAGE, "Regimen details")
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertOnlyGets()
    }

    @Test
    fun personChangeFlushesPendingUndoToCapturedOldRegimensOnly() {
        val api = install(newApi())
        val calls = CopyOnWriteArrayList<CapturedDose>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt {
                calls += CapturedDose(familyId, supplementId, decodeIntake(body))
                return com.dossiermd.data.CreateReceipt("intake-${calls.size}")
            }
        })
        val vm = testViewModel(repo)
        var personId by mutableStateOf(MEMBER_A)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(
                vm,
                testSession(),
                kind = "medication",
                preselectMemberId = personId,
                day = DAY,
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText(MED_BETA_NAME)
        // "Mark all taken" moved into the header's kebab at every text size now
        // — it no longer shares `trailing` with the chip as a text button.
        compose.onNodeWithContentDescription("Medication actions").performClick()
        compose.onNodeWithText("Mark all taken", substring = false).performClick()
        compose.awaitText("Mark taken")
        compose.mainClock.autoAdvance = false
        compose.onNode(
            hasText("Mark taken", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.mainClock.advanceTimeUntil(timeoutMillis = 2_000) {
            compose.onAllNodesWithText("Undo", substring = false).fetchSemanticsNodes().isNotEmpty()
        }

        compose.runOnIdle { personId = MEMBER_B }
        val disposalStartedAt = compose.mainClock.currentTime
        compose.mainClock.advanceTimeUntil(timeoutMillis = (Motion.SKELETON_MS - 1).toLong()) {
            compose.onAllNodesWithText("Undo", substring = false).fetchSemanticsNodes().isEmpty()
        }
        assertTrue(
            "A person-owner change must dispose the old Undo host before its 120 ms fade endpoint",
            compose.mainClock.currentTime - disposalStartedAt < Motion.SKELETON_MS,
        )

        compose.onNodeWithText("Undo", substring = false).assertDoesNotExist()
        assertGone(MED_ALPHA_NAME, MED_BETA_NAME, MED_ALPHA_STORAGE, MED_BETA_STORAGE)
        compose.mainClock.autoAdvance = true
        compose.awaitText(MED_BOB_NAME)
        compose.waitUntil(20_000) { calls.size >= 3 }
        compose.waitForIdle()

        assertEquals("unexpected captured dose calls: $calls", 3, calls.size)
        assertEquals(1, calls.count { it.regimenId == MED_ALPHA_ID })
        assertEquals(2, calls.count { it.regimenId == MED_BETA_ID })
        assertEquals(0, calls.count { it.regimenId == MED_BOB_ID })
        calls.forEach { captured ->
            assertEquals(FAMILY_ID, captured.familyId)
            assertEquals(CAPTURED_AT, captured.body.taken_at)
            assertEquals(null, captured.body.taken_on)
        }
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellableOldPersonDoseFailureCannotPublishIntoReplacementOwner() {
        val api = install(newApi())
        val gate = DoseGate().also { gates += it }
        val repo = repositoryHoldingDose(api, gate)
        val session = testSession(format = format)
        val vm = compose.loggedInTestViewModel(repo, session)
        var personId by mutableStateOf(MEMBER_A)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(
                vm,
                session,
                kind = "medication",
                preselectMemberId = personId,
                day = DAY,
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText(MED_BETA_NAME)
        openAll("medication")
        selectWide(MED_BETA_NAME)
        compose.onNodeWithText("Log dose", substring = false).performClick()
        compose.waitForSessionCondition { gate.entered.isCompleted }

        compose.runOnIdle { personId = MEMBER_B }

        assertGone(MED_ALPHA_NAME, MED_BETA_NAME, MED_BETA_STORAGE)
        compose.awaitText(MED_BOB_NAME)
        todayRow(MED_BOB_NAME).assertIsNotSelected()
        gate.open()
        compose.waitForSessionCondition { gate.exited.isCompleted }
        compose.waitForIdle()

        assertGone(DOSE_FAILURE_MESSAGE, MED_BETA_NAME, MED_BETA_STORAGE)
        assertCapturedDose(requireNotNull(gate.captured), MED_BETA_ID)
        todayRow(MED_BOB_NAME).assertExists()
        assertOnlyGets()
    }


    // TWIN: web SupplementsPage person/stack boundary mounts; iOS RegimenPresentationTests.
    @Test fun legacySundayWithMondayServerCountWithholdsNextDueOnActualSummary() {
        val previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "America/Los_Angeles"
        try {
            val at = java.time.Instant.parse("2026-09-07T00:30:00Z")
            val row = JsonParser.parseString(MED_ALPHA).asJsonObject.apply {
                addProperty("frequency", "weekly")
                addProperty("started_on", "2026-09-01")
                addProperty("doses_today", 0)
                add("schedule", JsonParser.parseString("""{"pattern":"weekdays","weekdays":[6],"anchor_date":"2026-09-06","slots":[{"time":null,"label":null}],"tz":null}"""))
            }
            val api = install(newApi(), medications = "[$row]")
            val vm = testViewModel(api.repository())
            compose.renderScreen {
                SupplementsScreen(vm, testSession(), "medication", MEMBER_A, LocalDate.of(2026, 9, 6), presentationAt = at)
            }
            compose.awaitText(MED_ALPHA_NAME)
            openAll("medication")
            compose.onNodeWithText(MED_ALPHA_NAME, substring = false).performScrollTo().performClick()
            compose.awaitText("Storage: $MED_ALPHA_STORAGE")
            compose.onNodeWithText("Next due:", substring = true).assertDoesNotExist()
            assertOnlyGets()
        } finally { DateFormatPrefs.timeZone = previousZone }
    }

    @Test fun longRegimen320Large() { longRegimen(320); compose.capture("regimen-wrap-320-large") }
    @Test fun longRegimen839Large() { longRegimen(839) }
    @Test fun longRegimen840Large() { longRegimen(840); compose.capture("regimen-wrap-840-large") }
    @Test fun longRegimen1024Large() { longRegimen(1024) }

    private fun longRegimen(width: Int) {
        val name = "FictionalLongUnbreakableMedicationName".repeat(4)
        val row = JsonParser.parseString(MED_ALPHA).asJsonObject.apply {
            addProperty("name", name)
            addProperty("frequency", "custom")
            addProperty("target_per_day", 12)
            val slots = (8..19).joinToString(",") { """{"time":"${it.toString().padStart(2, '0')}:00","label":null}""" }
            // Every weekday is due, including DoseChips' wall-clock "today". Keep a weekdays
            // schedule: daily schedules deliberately omit the next-due line this test lays out.
            add("schedule", JsonParser.parseString("""{"pattern":"weekdays","weekdays":[0,1,2,3,4,5,6],"anchor_date":"2026-09-07","every":1,"slots":[$slots],"remind":false,"tz":"Europe/London"}"""))
        }
        val api = install(newApi(), medications = "[$row]")
        val session = testSession(format = format)
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen(widthDp = width, heightDp = 1200, fontScale = 2f,
            theme = com.dossiermd.ui.theme.ThemeMode.DARK) {
            SupplementsScreen(vm, session, "medication", MEMBER_A, DAY, captureInstant = { CAPTURED_AT }, presentationAt = java.time.Instant.parse(CAPTURED_AT))
        }
        compose.awaitText(name)
        openAll("medication")
        if (width >= 840) selectWide(name)
        else compose.onNodeWithText(name, substring = false).performScrollTo().performClick()
        compose.awaitText("Storage: $MED_ALPHA_STORAGE")
        compose.onNodeWithText("0/12 today", substring = false).assertExists()
        compose.onNodeWithText("Not due today", substring = false).assertDoesNotExist()
        // The real name and the complete 12-slot summary must draw every character.
        val summary = supplementSummary(com.google.gson.Gson().fromJson(row, com.dossiermd.data.SupplementOut::class.java))
        for (text in listOf(name, summary)) {
            val layouts = mutableListOf<androidx.compose.ui.text.TextLayoutResult>()
            compose.onNode(hasText(text, substring = false) and hasAnyAncestor(hasTestTag("regimen-summary")), useUnmergedTree = true)
                .performScrollTo()
                .performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.GetTextLayoutResult) { it(layouts) }
            val layout = layouts.single()
            assertTrue("Every character must be laid out", layout.getLineEnd(layout.lineCount - 1, visibleEnd = true) == text.length)
            assertTrue("No vertical clipping", !layout.didOverflowHeight)
            (0 until layout.lineCount).forEach { line ->
                assertTrue("No ellipsis", !layout.isLineEllipsized(line))
                assertTrue("Glyphs fit the text column", layout.getLineLeft(line) >= 0 && kotlin.math.ceil(layout.getLineRight(line)) <= layout.size.width)
            }
        }
        // At noon UTC the first remaining London slot is 13:00, exactly at the rendering instant.
        val nextDue = "Next due: ${fmtDate(DAY.toString())} · ${fmtTime("13:00")}"
        compose.awaitText(nextDue)
        compose.onNode(hasText(nextDue, substring = false) and hasAnyAncestor(hasTestTag("regimen-summary"))).performScrollTo().assertIsDisplayed()
        for (label in listOf("History", "Edit", "Stop taking", "Delete")) {
            compose.onNode(hasText(label, substring = false) and hasClickAction()).performScrollTo().assertIsDisplayed()
        }
        compose.onNode(hasText("75%", substring = false) and hasAnyAncestor(hasTestTag("regimen-summary")), useUnmergedTree = true).performScrollTo().assertIsDisplayed()
        assertOnlyGets()
    }

    private fun assertCompactCurrentBehavior(kind: String, name: String, storage: String) {
        lateinit var activity: ComponentActivity
        var mounted by mutableStateOf(true)
        val api = install(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(mounted) { mounted = false }
            if (mounted) SupplementsScreen(
                vm, testSession(), kind, MEMBER_A, DAY, captureInstant = { CAPTURED_AT },
            ) else androidx.compose.material3.Text(OUTSIDE)
        }
        compose.awaitText(name)
        openAll(kind)
        compose.onNode(hasText(name) and isSelectable()).assertDoesNotExist()
        compose.onNodeWithText(name, substring = false).performScrollTo().performClick()
        compose.awaitText("Storage: $storage")
        // Below 840 dp the detail is its OWN page, not a card appended under the list: every
        // management action is in view without scrolling, and Back closes the page first.
        compose.onNodeWithText("History", substring = false).assertIsDisplayed()
        compose.onNodeWithText("Edit", substring = false).assertIsDisplayed()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.awaitText(name)
        compose.onNodeWithText("Storage: $storage", substring = false).assertDoesNotExist()
        compose.onNodeWithText(OUTSIDE, substring = false).assertDoesNotExist()
        // A second Back leaves the destination, as it did before the detail had its own page.
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    private fun assertWideReplacement(
        kind: String,
        firstName: String,
        firstStorage: String,
        secondName: String,
        secondStorage: String,
    ) {
        lateinit var activity: ComponentActivity
        var mounted by mutableStateOf(true)
        val api = install(newApi())
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(mounted) { mounted = false }
            if (mounted) SupplementsScreen(
                vm, testSession(), kind, MEMBER_A, DAY, captureInstant = { CAPTURED_AT },
            ) else androidx.compose.material3.Text(OUTSIDE)
        }
        compose.awaitText(secondName)
        openAll(kind)
        if (kind == "medication") {
            compose.waitUntil(20_000) {
                api.requests.contains("GET ${triggerPath(MEMBER_A)}")
            }
        }
        compose.waitForIdle()
        val requestsBeforeSelection = api.requests.size
        selectWide(firstName)
        assertEquals("selection must not fetch or write", requestsBeforeSelection, api.requests.size)
        compose.onNode(hasText(firstName) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(secondName) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(secondName, substring = false).assertExists()
        compose.onNodeWithText("Storage: $firstStorage", substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        val listLeft = compose.onNode(hasText(secondName) and isSelectable())
            .fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText("Storage: $firstStorage", substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("regimen detail must be right of the retained list", detailLeft > listLeft)
        selectWide(secondName)
        compose.onNode(hasText(firstName) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(secondName) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("Storage: $firstStorage", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Storage: $secondStorage", substring = false).assertExists()
        compose.onNodeWithText(firstName, substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets()
    }

    private fun openAll(kind: String) {
        val label = if (kind == "medication") "All regimens" else "All supplements"
        compose.onNode(hasText(label, substring = false) and hasClickAction())
            .performScrollTo().performClick()
    }

    private fun selectWide(name: String) {
        compose.onNode(hasText(name) and isSelectable()).performScrollTo().performClick()
    }

    private fun todayRow(name: String) = compose.onNode(
        hasContentDescription(name, substring = true) and isSelectable(),
    )

    private fun actionableSwipeRow(name: String) = compose.onNode(
        SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsActions.CustomActions) and
            hasAnyDescendant(hasContentDescription(name, substring = true)),
        useUnmergedTree = true,
    )

    private fun selectToday(name: String) {
        todayRow(name).performScrollTo().performClick()
    }

    private fun assertUnselectedWithoutDetail(name: String, storage: String) {
        todayRow(name).assertIsNotSelected()
        compose.onNodeWithText("Storage: $storage", substring = false).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    private fun assertGone(vararg values: String) {
        values.forEach { value ->
            compose.onAllNodesWithText(value, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun assertCapturedDose(captured: CapturedDose, expectedId: String) {
        assertEquals(FAMILY_ID, captured.familyId)
        assertEquals(expectedId, captured.regimenId)
        assertEquals(CAPTURED_AT, captured.body.taken_at)
        assertEquals(null, captured.body.taken_on)
        assertEquals(null, captured.body.dose)
    }

    private fun assertOnlyGets() {
        compose.waitForIdle()
        val requests = apis.flatMap { it.requests.toList() }
        assertTrue(
            "selection-only Regimen requests must remain GET-only: ${requests.joinToString()}",
            requests.all { it.startsWith("GET ") },
        )
    }

    private fun assertOnlyGetsExcept(method: String, path: String) {
        compose.waitForIdle()
        val requests = apis.flatMap { it.requests.toList() }
        assertTrue(
            "Regimen fixture permits only reads plus $method $path: ${requests.joinToString()}",
            requests.all { it.startsWith("GET ") || it == "$method $path" },
        )
    }

    private fun assertOnlyGetsExcept(postPaths: Set<String>) {
        compose.waitForIdle()
        val requests = apis.flatMap { it.requests.toList() }
        assertTrue(
            "Regimen fixture permits only reads plus dose POSTs: ${requests.joinToString()}",
            requests.all { request ->
                request.startsWith("GET ") ||
                    (request.startsWith("POST ") && request.removePrefix("POST ") in postPaths)
            },
        )
    }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun install(
        api: FakeApi,
        familyId: String = FAMILY_ID,
        members: String = MEMBERS,
        medications: String = MEDICATIONS,
        supplements: String = SUPPLEMENTS,
        delayMs: Long = 0,
    ) = api
        .on(membersPath(familyId), members, bodyDelayMs = delayMs)
        .on(regimensPath(familyId), "[]", bodyDelayMs = delayMs)
        .onQuery(regimensPath(familyId), mapOf("kind" to "medication"), medications)
        .onQuery(regimensPath(familyId), mapOf("kind" to "supplement"), supplements)
        .on(intakesPath(familyId), "[]", bodyDelayMs = delayMs)
        .on(triggerPath(MEMBER_A, familyId), LOCKED_ANALYSIS, bodyDelayMs = delayMs)
        .on(triggerPath(MEMBER_B, familyId), LOCKED_ANALYSIS, bodyDelayMs = delayMs)

    private fun decodeIntake(body: okhttp3.RequestBody): SupplementIntakeCreate {
        val bytes = okio.Buffer()
        body.writeTo(bytes)
        return com.google.gson.Gson().fromJson(bytes.readUtf8(), SupplementIntakeCreate::class.java)
    }

    private fun repositoryHoldingDose(api: FakeApi, gate: DoseGate): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt = gate.fail(CapturedDose(familyId, supplementId, decodeIntake(body)))
        })
        return repo
    }

    private fun membersPath(familyId: String = FAMILY_ID) = "families/$familyId/members"
    private fun regimensPath(familyId: String = FAMILY_ID) = "families/$familyId/supplements"
    private fun intakesPath(familyId: String = FAMILY_ID) =
        "families/$familyId/supplement-intakes"
    private fun triggerPath(memberId: String, familyId: String = FAMILY_ID) =
        "families/$familyId/members/$memberId/trigger-analysis"
    private fun regimenPath(id: String, familyId: String = FAMILY_ID) =
        "${regimensPath(familyId)}/$id"
    private fun regimenLogPath(id: String, familyId: String = FAMILY_ID) =
        "${regimenPath(id, familyId)}/log"
    private fun regimenReads(api: FakeApi) =
        api.requests.count { it == "GET ${regimensPath()}" }
    private fun deleteCount(api: FakeApi, id: String) =
        api.requests.count { it == "DELETE ${regimenPath(id)}" }
    private fun doseWrites(api: FakeApi) = api.requestBodies.filter { (method, path, _) ->
        method == "POST" && path.endsWith("/log")
    }

    // DossierMD's own JSON refusal: only that may end a session (OfflinePolicy.isApiRejection); a
    // typeless 403 reads as an appliance's page, which is unreachable and held for Retry.
    private fun httpRejection(code: Int) = HttpException(
        Response.error<String>(code, "{}".toResponseBody("application/json".toMediaType())),
    )

    private data class CapturedDose(
        val familyId: String,
        val regimenId: String,
        val body: SupplementIntakeCreate,
    )

    private class DoseGate {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()
        val attempts = CopyOnWriteArrayList<CapturedDose>()
        val exits = CopyOnWriteArrayList<CapturedDose>()
        @Volatile var captured: CapturedDose? = null

        suspend fun fail(target: CapturedDose): Nothing {
            attempts.add(target)
            captured = target
            entered.complete(Unit)
            try {
                withContext(NonCancellable) { release.awaitWithTimeout() }
                throw IOException(LATE_FAILURE)
            } finally {
                exits.add(target)
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private fun regimens(vararg rows: String) = "[${rows.joinToString(",")}]"
    private fun boundaryRegimen(id: String, name: String, storage: String) =
        regimen(id, MEMBER_A, "medication", name, 5, "mg", "daily", 1, storage)
    private fun regimen(
        id: String,
        memberId: String,
        kind: String,
        name: String,
        dose: Int,
        unit: String,
        frequency: String,
        target: Int,
        storage: String,
    ) = """{"id":"$id","member_id":"$memberId","kind":"$kind","active":true,"name":"$name","dose":$dose,"dose_unit":"$unit","frequency":"$frequency","target_per_day":$target,"started_on":"2026-08-01","timing":"morning","intake_timing":"with_food","storage":"$storage","adherence_30d":0.75}"""
    private fun intakeJson(id: String, regimenId: String, memberId: String) =
        """{"id":"$id","supplement_id":"$regimenId","member_id":"$memberId","taken_on":"$DAY","taken_at":"$CAPTURED_AT"}"""

    private companion object {
        val DAY: LocalDate = LocalDate.of(2026, 9, 7)
        const val CAPTURED_AT = "2026-09-07T12:00:00Z"
        const val MEMBER_A = "member-a"
        const val MEMBER_B = "member-b"
        const val SECOND_FAMILY = "family-2"
        const val OUTSIDE = "Outside regimen"
        const val MED_ALPHA_ID = "med-alpha"
        const val MED_ALPHA_NAME = "Alpha medication"
        const val MED_ALPHA_STORAGE = "Keep alpha medication cool"
        const val MED_BETA_ID = "med-beta"
        const val MED_BETA_NAME = "Beta medication"
        const val MED_BETA_STORAGE = "Keep beta medication dry"
        const val MED_BOB_ID = "med-bob"
        const val MED_BOB_NAME = "Bob medication"
        const val MED_BOB_STORAGE = "Keep Bob medication locked"
        const val ROW_A_ID = "med-row-a"
        const val ROW_A_NAME = "A target medication"
        const val ROW_B_ID = "med-row-b"
        const val ROW_B_NAME = "B target medication"
        const val NO_HISTORY_ID = "med-no-history"
        const val NO_HISTORY_NAME = "New daily medication"
        const val NO_HISTORY_STORAGE = "Keep new medication dry"
        const val SUP_ALPHA_NAME = "Alpha supplement"
        const val SUP_ALPHA_STORAGE = "Keep alpha supplement cool"
        const val SUP_BETA_NAME = "Beta supplement"
        const val SUP_BETA_STORAGE = "Keep beta supplement dry"
        const val SUP_BOB_NAME = "Bob supplement"
        const val SUP_BOB_STORAGE = "Keep Bob supplement locked"
        const val REPOSITORY_ID = "med-repository"
        const val REPOSITORY_NAME = "Repository medication"
        const val REPOSITORY_STORAGE = "Repository-only instructions"
        const val ACCOUNT_ID = "med-account"
        const val ACCOUNT_NAME = "Account medication"
        const val ACCOUNT_STORAGE = "Account-only instructions"
        const val FAMILY_ID_2 = "med-family"
        const val FAMILY_NAME = "Family medication"
        const val FAMILY_STORAGE = "Family-only instructions"
        const val ROLE_ID = "med-role"
        const val ROLE_NAME = "Role medication"
        const val ROLE_STORAGE = "Role-only instructions"
        const val OWNER_DRAFT = "PRIVATE-BOB-REGIMEN-DRAFT"
        const val REPOSITORY_DRAFT = "PRIVATE-OLD-REPOSITORY-DRAFT"
        const val DOSE_FAILURE_MESSAGE =
            "0 doses saved; 1 couldn't be saved. Check the history before retrying."
        const val LATE_FAILURE = "late old-person regimen failure"
        const val OWNER_DELAY_MS = 700L
        const val MEMBERS =
            """[{"id":"member-a","display_name":"Alice Example","is_self":true},{"id":"member-b","display_name":"Bob Example","is_self":false}]"""
        const val MED_ALPHA =
            """{"id":"med-alpha","member_id":"member-a","kind":"medication","active":true,"name":"Alpha medication","dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning","intake_timing":"with_food","storage":"Keep alpha medication cool","adherence_30d":0.75}"""
        const val MED_BETA =
            """{"id":"med-beta","member_id":"member-a","kind":"medication","active":true,"name":"Beta medication","dose":20,"dose_unit":"mg","frequency":"twice_daily","target_per_day":2,"started_on":"2026-08-01","timing":"evening","intake_timing":"with_food","storage":"Keep beta medication dry","adherence_30d":0.5}"""
        const val MED_BOB =
            """{"id":"med-bob","member_id":"member-b","kind":"medication","active":true,"name":"Bob medication","dose":30,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning","storage":"Keep Bob medication locked","adherence_30d":0.75}"""
        const val SUP_ALPHA =
            """{"id":"sup-alpha","member_id":"member-a","kind":"supplement","active":true,"name":"Alpha supplement","dose":1000,"dose_unit":"IU","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning","storage":"Keep alpha supplement cool","adherence_30d":0.75}"""
        const val SUP_BETA =
            """{"id":"sup-beta","member_id":"member-a","kind":"supplement","active":true,"name":"Beta supplement","dose":200,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"evening","storage":"Keep beta supplement dry","adherence_30d":0.5}"""
        const val SUP_BOB =
            """{"id":"sup-bob","member_id":"member-b","kind":"supplement","active":true,"name":"Bob supplement","dose":5,"dose_unit":"g","frequency":"daily","target_per_day":1,"started_on":"2026-08-01","timing":"morning","storage":"Keep Bob supplement locked","adherence_30d":0.75}"""
        const val MEDICATIONS = "[$MED_ALPHA,$MED_BETA,$MED_BOB]"
        const val MED_ALPHA_ONLY = "[$MED_ALPHA]"
        const val SUPPLEMENTS = "[$SUP_ALPHA,$SUP_BETA,$SUP_BOB]"
        const val LOCKED_ANALYSIS = """{"status":"locked","findings":[]}"""
    }
}
