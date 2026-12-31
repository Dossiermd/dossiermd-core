package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.junit4.StateRestorationTester
import com.dossiermd.ui.theme.DossierMDTheme
import org.robolectric.RuntimeEnvironment
import com.dossiermd.data.*
import com.google.gson.Gson
import java.time.LocalDate
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper

/**
 * An instrument card must offer starting the SAME questionnaire only once more than
 * the header ("Take questionnaire" up top, a same-instrument "Take" shortcut styled like the
 * History link below — never a second full-width primary button), and the sitting-count
 * subtitle drops the implementation word "loaded".
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AssessmentCardActionsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"
    private lateinit var originalQualifiers: String
    private var originalFontScale = 1f
    private val day = LocalDate.of(2026, 9, 6)

    @Before fun setup() {
        OfflineState.markOnline()
        originalQualifiers = RuntimeEnvironment.getQualifiers()
        originalFontScale = RuntimeEnvironment.getApplication().resources.configuration.fontScale
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison"}]""")
        val def = QuestionnaireDefOut(
            "phq9", "Depression · PHQ-9", "PHQ-9", "mental_health",
            "Symptoms over the last two weeks.", "Choose one answer for each question.",
            disclaimer = "Screening aid, not a diagnosis.", citation = "PHQ-9",
            max_score = 27,
            questions = listOf(QuestionnaireQuestionOut("q9", "Thoughts of self-harm",
                listOf(QuestionnaireOptionOut("Not at all", 0), QuestionnaireOptionOut("Several days", 1)))),
            item_flags = listOf(QuestionnaireItemFlagOut(
                "q9", 1, "severe", "Example concern", "Synthetic assessment advice.", crisis = true,
            )),
            bands = listOf(QuestionnaireBandOut(0, 27, "Minimal symptoms", "none")),
        )
        api.on(
            "$base/questionnaire-catalog",
            gson.toJson(QuestionnaireCatalogOut(listOf(def), CrisisResourcesOut(
                "GB", listOf(CrisisLineOut("Synthetic support line", "000 0000", "Fixture hours")),
                "https://example.test/help", "Synthetic emergency guidance.",
            ))),
        )
        api.on(
            "$base/assessments",
            gson.toJson(listOf(AssessmentOut(
                "a", "mem-1", "phq9", day.toString(), 3, 27, "Minimal symptoms", "none", "none",
                emptyList(), mapOf("q9" to 0), created_at = "2026-09-06T08:00:00Z",
            ))),
        )
        api.on("$base/measurements", "[]")
        api.on("$base/events", "[]")
    }

    @After fun teardown() {
        // The recovery test must leave this process-wide latch clear even if its wait fails.
        OfflineState.markOnline()
        api.stop()
        ActivePerson.memberId = null
        RuntimeEnvironment.setQualifiers(originalQualifiers)
        RuntimeEnvironment.setFontScale(originalFontScale)
    }

    @Test fun oneShortcutBesideHistoryAndNoImplementationWordInTheSubtitle() {
        val repo = api.repository()
        compose.renderScreen { AssessmentsScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("3/27")
        compose.onNodeWithText("History (1)").assertIsDisplayed()
        // Exactly one same-instrument shortcut, the header's remains the only OTHER entry point.
        assertEquals(1, compose.onAllNodesWithText("Take", substring = false).fetchSemanticsNodes().size)
        compose.onNodeWithText("Take questionnaire").assertIsDisplayed()
        assertFalse(
            "the sitting-count subtitle must not leak implementation language",
            compose.onAllNodesWithText("loaded", substring = true).fetchSemanticsNodes().isNotEmpty(),
        )
        compose.onNodeWithText("1 sitting", substring = true).assertExists()
    }

    /** TWIN: web AssessmentsCard.test.tsx / iOS AssessmentPersonWarningTests. */
    @Test fun aSevereBreathlessnessScoreShowsItsOwnAdviceAndNoCrisisLines() {
        val def = QuestionnaireDefOut(
            "mrc", "Breathlessness", "MRC", "respiratory", "Fixture", "Fixture",
            disclaimer = "Fixture", citation = "Fixture", max_score = 5, questions = emptyList(),
            bands = listOf(QuestionnaireBandOut(5, 5, "Grade 5", "severe", "Fixture doctor advice")),
        )
        api.on("$base/questionnaire-catalog", gson.toJson(QuestionnaireCatalogOut(listOf(def), CrisisResourcesOut(
            "GB", listOf(CrisisLineOut("Synthetic support line", "000 0000", "Fixture hours")),
            "https://example.test/help", "Synthetic emergency guidance.",
        ))))
        api.on("$base/assessments", gson.toJson(listOf(AssessmentOut(
            "a", "mem-1", "mrc", day.toString(), 5, 5, "Grade 5", "severe", "severe",
            emptyList(), mapOf("q1" to 5), created_at = "2026-09-06T08:00:00Z",
        ))))
        val repo = api.repository()
        compose.renderScreen { AssessmentsPersonSection(repo, FAMILY_ID, "mem-1", editable = false) }
        compose.awaitText("Fixture doctor advice")
        compose.onNodeWithText("Where to get help").assertDoesNotExist()
    }

    @Test fun remindersRowHasNoClickActionWithAnEmptyCatalog() {
        // Nothing to schedule a reminder for: the foot row must not merely look inert — it must
        // carry no click action at all (the old header button was `enabled = false` here).
        api.on("$base/questionnaire-catalog", """{"questionnaires":[],"crisis_resources":{"country":null,"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Synthetic emergency guidance."}}""")
        api.on("$base/assessments", "[]")
        val repo = api.repository()
        compose.renderScreen { AssessmentsScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Reminders")
        compose.onNodeWithText("Reminders").assertHasNoClickAction()
    }

    @Test fun unknownTakeKeyShowsOneNoticeWithoutOpeningAQuestionnaire() {
        val repo = api.repository()
        compose.renderScreen { AssessmentsScreen(repo, testSession(), initialTakeKey = "unknown-instrument", todayDate = day) }
        compose.awaitText("3/27")
        compose.awaitText("This questionnaire isn't available for new assessments.")
        compose.onNodeWithText("History (1)").performClick()
        compose.onAllNodesWithText("This questionnaire isn't available for new assessments.").assertCountEquals(1)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Thoughts of self-harm", substring = true).assertDoesNotExist()
    }

    @Test fun failedCatalogRefreshRetainsTheLoadedInstrumentAndCrisisResources() {
        val loaded = QuestionnaireCatalogOut(
            listOf(QuestionnaireDefOut(
                "phq9", "PHQ-9", "PHQ-9", "mental_health", "Symptoms", "Choose an answer.",
                disclaimer = "Screening aid.", citation = "PHQ-9", max_score = 27,
                questions = emptyList(), bands = emptyList(),
            )),
            CrisisResourcesOut("GB", emptyList(), "https://findahelpline.com", "Call emergency services."),
        )
        val catalog = AssessmentCatalogState()
        catalog.accept(Result.failure(IllegalStateException("First read failed.")))
        assertNull(catalog.value)
        catalog.accept(Result.success(loaded))
        catalog.accept(null)
        assertEquals(listOf("phq9"), catalog.value?.questionnaires?.map { it.key })
        catalog.accept(Result.failure(IllegalStateException("Refresh failed.")))
        assertEquals(listOf("phq9"), catalog.value?.questionnaires?.map { it.key })
        assertEquals("Call emergency services.", catalog.value?.crisis_resources?.emergency_hint)
        // A successful replacement remains authoritative, including an empty catalog.
        catalog.accept(Result.success(loaded.copy(questionnaires = emptyList())))
        assertEquals(emptyList<QuestionnaireDefOut>(), catalog.value?.questionnaires)
    }

    @Test fun deletingAResultDuringCatalogFailureKeepsTheRetainedQuestionnaireAvailable() {
        val repo = api.repository()
        compose.renderScreen { AssessmentsScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("History (1)")
        compose.waitForIdle()
        api.on("$base/questionnaire-catalog", """{"detail":"Catalogue refresh refused."}""", 422)
        api.onMethod("$base/assessments/a", "DELETE", "{}", 200)
        api.on("$base/assessments", "[]")

        compose.onNodeWithText("History (1)").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Delete assessment of", substring = true).performScrollTo().performClick()
        compose.awaitText("Delete assessment?")
        compose.onNodeWithText("Delete", substring = false).performClick()

        // This error comes from the raw catalogue read; retained data must not hide it.
        compose.awaitText("We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.")
        compose.onNodeWithText("Try again").performScrollTo().assertIsDisplayed().assertIsEnabled()
        // The deleted result leaves the history on a read of its own, and its row carries the same name.
        compose.settleFakeApi()
        compose.onNodeWithText("Take questionnaire").performScrollTo().assertIsEnabled().performClick()
        compose.awaitText("Depression · PHQ-9")
        compose.onNodeWithText("Depression · PHQ-9").performClick()
        compose.awaitText("Thoughts of self-harm")
        compose.onNodeWithText("Thoughts of self-harm", substring = true).assertExists()
        compose.onNodeWithText("Several days").performClick()
        compose.onNodeWithText("Where to get help").assertExists()
        compose.onNodeWithText("000 0000 · Synthetic support line").assertExists()
        assertEquals(1, api.requests.count { it == "DELETE $base/assessments/a" })
    }

    @Test fun personCatalogFailureKeepsOpenQuestionnaireAnswersAndCrisisResources() {
        val underlying = api.repository()
        val calls = java.util.concurrent.atomic.AtomicInteger(0)
        val refused = kotlinx.coroutines.CompletableDeferred<Unit>()
        val heldApi = object : ApiService by underlying.api {
            override suspend fun questionnaireCatalog(familyId: String): QuestionnaireCatalogOut {
                if (calls.incrementAndGet() == 1) return underlying.api.questionnaireCatalog(familyId)
                refused.complete(Unit)
                throw retrofit2.HttpException(retrofit2.Response.error<Any>(422,
                    """{"detail":"Catalogue refresh refused."}""".toResponseBody("application/json".toMediaType())))
            }
        }
        val repo = DossierMDRepository(heldApi, underlying.tokens, underlying.health)
        compose.renderScreen { AssessmentsPersonSection(repo, FAMILY_ID, "mem-1", editable = true) }
        compose.awaitText("3/27")
        compose.awaitText("PHQ-9") // The catalog has resolved the stored key to its short name.
        compose.onNodeWithText("Take questionnaire").assertIsEnabled().performClick()
        compose.onNodeWithText("Depression · PHQ-9").performClick()
        compose.awaitText("Thoughts of self-harm")
        compose.onNodeWithText("Several days").performClick()
        compose.onNodeWithText("Several days").assertIsSelected()
        compose.onNodeWithText("Score so far: 1 / 27").assertExists()
        compose.onNodeWithText("Where to get help").assertExists()

        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        // Robolectric can strand Compose's global snapshot pump between classes.
        // Publish the recovery change through Compose before waiting on a non-UI marker.
        compose.waitForIdle()
        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            compose.onAllNodesWithText("Thoughts of self-harm", substring = true).fetchSemanticsNodes()
            refused.isCompleted
        }
        compose.waitForIdle()

        compose.awaitText("We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.")
        compose.onNodeWithText("Thoughts of self-harm", substring = true).assertExists()
        compose.onNodeWithText("Several days").assertIsSelected()
        compose.onNodeWithText("Score so far: 1 / 27").assertExists()
        compose.onNodeWithText("Where to get help").assertExists()
        compose.onNodeWithText("000 0000 · Synthetic support line").assertExists()
    }

    @Test fun firstPersonCatalogFailureShowsAnErrorAndRetryLoadsTheQuestionnaires() {
        val underlying = api.repository()
        val calls = java.util.concurrent.atomic.AtomicInteger(0)
        val retryGate = kotlinx.coroutines.CompletableDeferred<Unit>()
        val heldApi = object : ApiService by underlying.api {
            override suspend fun questionnaireCatalog(familyId: String): QuestionnaireCatalogOut {
                if (calls.incrementAndGet() == 1) throw IllegalStateException("First catalogue read failed.")
                retryGate.await()
                return underlying.api.questionnaireCatalog(familyId)
            }
        }
        val repo = DossierMDRepository(heldApi, underlying.tokens, underlying.health)
        compose.renderScreen { AssessmentsPersonSection(repo, FAMILY_ID, "mem-1", editable = true) }
        val message = "We can't tell you about questionnaires yet — this didn't load. Nothing has been lost."
        try {
            compose.awaitText(message)
            compose.onNodeWithText("Take questionnaire").assertIsNotEnabled()
            compose.onNodeWithText("Try again").performClick()
            compose.waitForIdle()
            compose.awaitText("Checking questionnaires…")
            compose.onNodeWithText(message).assertDoesNotExist()
            retryGate.complete(Unit)
            compose.awaitText("PHQ-9")
            compose.onNodeWithText("Take questionnaire").assertIsEnabled().performClick()
            compose.awaitText("Depression · PHQ-9")
            compose.onNodeWithText(message).assertDoesNotExist()
            assertEquals(2, calls.get())
        } finally {
            retryGate.complete(Unit)
        }
    }

    @Test fun firstMainCatalogFailureShowsTheSharedErrorAndRetrySucceeds() {
        val underlying = api.repository()
        val calls = java.util.concurrent.atomic.AtomicInteger(0)
        val heldApi = object : ApiService by underlying.api {
            override suspend fun questionnaireCatalog(familyId: String): QuestionnaireCatalogOut {
                if (calls.incrementAndGet() == 1) throw IllegalStateException("First catalogue read failed.")
                return underlying.api.questionnaireCatalog(familyId)
            }
        }
        val repo = DossierMDRepository(heldApi, underlying.tokens, underlying.health)
        compose.renderScreen { AssessmentsScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.")
        compose.onNodeWithText("No assessments yet").assertDoesNotExist()
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("3/27")
        compose.onNodeWithText("We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.").assertDoesNotExist()
        compose.onNodeWithText("Take questionnaire").assertIsEnabled()
        assertEquals(2, calls.get())
    }

    @Test fun firstPersonCatalogFailureWithEmptyHistoryHidesTheInvitationThroughRetry() = firstCatalogWithEmptyHistory(true, failFirst = true)
    @Test fun firstMainCatalogFailureWithEmptyHistoryHidesTheInvitationThroughRetry() = firstCatalogWithEmptyHistory(false, failFirst = true)
    @Test fun firstPersonCatalogPendingWithEmptyHistoryHidesTheInvitation() = firstCatalogWithEmptyHistory(true, failFirst = false)
    @Test fun firstMainCatalogPendingWithEmptyHistoryHidesTheInvitation() = firstCatalogWithEmptyHistory(false, failFirst = false)

    private fun firstCatalogWithEmptyHistory(person: Boolean, failFirst: Boolean) {
        val underlying = api.repository()
        val catalogCalls = java.util.concurrent.atomic.AtomicInteger(0)
        val historyCalls = java.util.concurrent.atomic.AtomicInteger(0)
        val catalogGate = kotlinx.coroutines.CompletableDeferred<Unit>()
        val heldApi = object : ApiService by underlying.api {
            override suspend fun questionnaireCatalog(familyId: String): QuestionnaireCatalogOut {
                if (catalogCalls.incrementAndGet() == 1 && failFirst) throw IllegalStateException("First catalogue read failed.")
                catalogGate.await()
                return underlying.api.questionnaireCatalog(familyId)
            }
            override suspend fun assessments(
                familyId: String, memberId: String?, questionnaireKey: String?,
                start: String?, end: String?, limit: Int?,
            ): List<AssessmentOut> {
                historyCalls.incrementAndGet()
                return emptyList()
            }
        }
        val repo = DossierMDRepository(heldApi, underlying.tokens, underlying.health)
        compose.renderScreen {
            if (person) AssessmentsPersonSection(repo, FAMILY_ID, "mem-1", editable = true)
            else AssessmentsScreen(repo, testSession(), todayDate = day)
        }
        val message = "We can't tell you about questionnaires yet — this didn't load. Nothing has been lost."
        try {
            compose.waitForIdle()
            compose.waitUntil { ShadowLooper.idleMainLooper(); historyCalls.get() > 0 && catalogCalls.get() > 0 }
            compose.waitForIdle()
            if (failFirst) {
                compose.awaitText(message)
                compose.onNodeWithText("No assessments yet", substring = true).assertDoesNotExist()
                if (person) compose.onNodeWithText("Try again").performClick()
                else compose.onNodeWithText("Try again").performScrollTo().performClick()
                compose.waitForIdle()
                compose.waitUntil { ShadowLooper.idleMainLooper(); catalogCalls.get() == 2 }
                compose.waitForIdle()
            }
            if (person) compose.awaitText("Checking questionnaires…")
            compose.onNodeWithText("No assessments yet", substring = true).assertDoesNotExist()
            compose.onNodeWithText(message).assertDoesNotExist()
            catalogGate.complete(Unit)
            compose.awaitText("No assessments yet")
            compose.onNodeWithText(message).assertDoesNotExist()
            compose.onNodeWithText("Take questionnaire").assertIsEnabled()
        } finally {
            catalogGate.complete(Unit)
        }
    }

    @Test fun firstMainHistoryPendingWithKnownCatalogHidesTheInvitation() = firstHistoryPending(false)
    @Test fun firstPersonHistoryPendingWithKnownCatalogHidesTheInvitation() = firstHistoryPending(true)

    private fun firstHistoryPending(person: Boolean) {
        val underlying = api.repository()
        val historyGate = kotlinx.coroutines.CompletableDeferred<Unit>()
        val heldApi = object : ApiService by underlying.api {
            override suspend fun assessments(
                familyId: String, memberId: String?, questionnaireKey: String?,
                start: String?, end: String?, limit: Int?,
            ): List<AssessmentOut> {
                historyGate.await()
                return emptyList()
            }
        }
        val repo = DossierMDRepository(heldApi, underlying.tokens, underlying.health)
        compose.renderScreen {
            if (person) AssessmentsPersonSection(repo, FAMILY_ID, "mem-1", editable = true)
            else AssessmentsScreen(repo, testSession(), todayDate = day)
        }
        try {
            compose.waitForIdle()
            compose.waitUntil { ShadowLooper.idleMainLooper(); compose.onAllNodes(hasText("Take questionnaire") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.waitForIdle()
            compose.onNodeWithText("No assessments yet", substring = true).assertDoesNotExist()
            historyGate.complete(Unit)
            compose.awaitText("No assessments yet")
        } finally {
            historyGate.complete(Unit)
        }
    }

    @Test fun firstMembersFailureShowsAnErrorAndRetrySucceeds() {
        api.on("$base/members", """{"detail":"People read refused."}""", 422)
        val repo = api.repository()
        compose.renderScreen { AssessmentsScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("We can't tell you about people yet — this didn't load. Nothing has been lost.")
        compose.onNodeWithText("No assessments yet").assertDoesNotExist()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison"}]""")
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("3/27")
        compose.onNodeWithText("Take questionnaire").assertIsEnabled()
        compose.onNodeWithText("We can't tell you about people yet — this didn't load. Nothing has been lost.").assertDoesNotExist()
    }

    @Test fun firstMainHistoryFailureShowsTheSharedErrorAndRetrySucceeds() = firstHistoryFailure(false)
    @Test fun firstPersonHistoryFailureShowsTheSharedErrorAndRetrySucceeds() = firstHistoryFailure(true)

    private fun firstHistoryFailure(person: Boolean) {
        api.on("$base/assessments", """{"detail":"History read refused."}""", 422)
        val repo = api.repository()
        compose.renderScreen {
            if (person) AssessmentsPersonSection(repo, FAMILY_ID, "mem-1", editable = true)
            else AssessmentsScreen(repo, testSession(), todayDate = day)
        }
        val message = "We can't tell you about this person's assessments yet — this didn't load. Nothing has been lost."
        compose.awaitText(message)
        compose.onNodeWithText("No assessments yet", substring = true).assertDoesNotExist()
        api.on("$base/assessments", "[]")
        if (person) compose.onNodeWithText("Try again").performClick()
        else compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("No assessments yet")
        compose.onNodeWithText(message).assertDoesNotExist()
    }

    @Test fun failedMainHistoryRefreshRetainsResultsAndOpenQuestionnaireAnswers() = failedHistoryRefresh(false)
    @Test fun failedPersonHistoryRefreshRetainsResultsAndOpenQuestionnaireAnswers() = failedHistoryRefresh(true)
    @Test fun failedMainCatalogAndHistoryRefreshRetainsResultsAndOpenQuestionnaireAnswers() = failedHistoryRefresh(false, failCatalog = true)
    @Test fun failedPersonCatalogAndHistoryRefreshRetainsResultsAndOpenQuestionnaireAnswers() = failedHistoryRefresh(true, failCatalog = true)

    private fun failedHistoryRefresh(person: Boolean, failCatalog: Boolean = false) {
        val repo = api.repository()
        compose.renderScreen {
            if (person) AssessmentsPersonSection(repo, FAMILY_ID, "mem-1", editable = true)
            else AssessmentsScreen(repo, testSession(), todayDate = day)
        }
        compose.awaitText("3/27")
        compose.onNodeWithText("Take questionnaire").performClick()
        compose.onNode(hasText("Depression · PHQ-9") and hasClickAction()).performClick()
        compose.awaitText("Thoughts of self-harm")
        compose.onNodeWithText("Several days").performClick()
        api.on("$base/assessments", """{"detail":"History refresh refused."}""", 422)
        if (failCatalog) api.on("$base/questionnaire-catalog", """{"detail":"Catalogue refresh refused."}""", 422)
        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        compose.waitForIdle()
        compose.awaitText("We can't tell you about this person's assessments yet — this didn't load. Nothing has been lost.")
        if (failCatalog) {
            // The catalogue and history refreshes answer independently: wait for the second one's data-only text.
            compose.awaitText("We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.")
            compose.onAllNodesWithText("Try again").assertCountEquals(2)
        }
        compose.onNodeWithText("3/27", substring = true).assertExists()
        compose.onNodeWithText("No assessments yet", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Several days").assertIsSelected()
        compose.onNodeWithText("Score so far: 1 / 27").assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(1)
    }

    @Test fun failedMembersRefreshKeepsTheOpenQuestionnaireAndItsTypedAnswer() {
        val def = QuestionnaireDefOut(
            "day_count", "Day count", "Days", "general", "Synthetic day count.", "Enter a number.",
            disclaimer = "Screening aid.", citation = "Fixture", max_score = 14,
            questions = listOf(QuestionnaireQuestionOut("days", "How many days?", emptyList(),
                input = "count", count_min = 0, count_max = 14)),
            bands = listOf(QuestionnaireBandOut(0, 14, "Recorded", "none")),
        )
        api.on("$base/questionnaire-catalog", gson.toJson(QuestionnaireCatalogOut(listOf(def),
            CrisisResourcesOut("GB", emptyList(), "https://example.test/help", "Synthetic guidance."))))
        api.on("$base/assessments", "[]")
        val underlying = api.repository()
        val calls = java.util.concurrent.atomic.AtomicInteger(0)
        val refused = kotlinx.coroutines.CompletableDeferred<Unit>()
        val heldApi = object : ApiService by underlying.api {
            override suspend fun members(familyId: String): List<MemberDto> {
                if (calls.incrementAndGet() == 1) return underlying.api.members(familyId)
                refused.complete(Unit)
                throw IllegalStateException("People refresh failed.")
            }
        }
        val repo = DossierMDRepository(heldApi, underlying.tokens, underlying.health)
        compose.renderScreen { AssessmentsScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Reminders")
        compose.onNodeWithText("Take questionnaire").performClick()
        compose.onNodeWithText("Day count").performClick()
        compose.awaitText("How many days?")
        compose.onNodeWithText("0–14").performTextInput("7")
        compose.onNodeWithText("Score so far: 7 / 14").assertExists()

        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        compose.waitForIdle()
        compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); refused.isCompleted }
        compose.waitForIdle()

        compose.onAllNodes(isDialog()).assertCountEquals(1)
        compose.onNodeWithText("How many days?", substring = true).assertExists()
        compose.onNodeWithText("7", substring = false).assertExists()
        compose.onNodeWithText("Score so far: 7 / 14").assertExists()
        compose.onNodeWithText("We can't tell you about people yet — this didn't load. Nothing has been lost.").assertExists()
        compose.onNodeWithText("Try again").assertExists()
    }

    @Test fun viewerTakeIntentIsConsumedSilentlyBeforeRoleUpgrade() {
        val underlying = api.repository()
        val catalogGate = kotlinx.coroutines.CompletableDeferred<Unit>()
        val catalogReads = java.util.concurrent.atomic.AtomicInteger(0)
        val heldApi = object : ApiService by underlying.api {
            override suspend fun questionnaireCatalog(familyId: String): QuestionnaireCatalogOut {
                catalogReads.incrementAndGet()
                catalogGate.await()
                return underlying.api.questionnaireCatalog(familyId)
            }
        }
        val repo = DossierMDRepository(heldApi, underlying.tokens, underlying.health)
        val session = androidx.compose.runtime.mutableStateOf(testSession(role = "viewer"))
        compose.renderScreen { AssessmentsScreen(repo, session.value, initialTakeKey = "unknown-instrument", todayDate = day) }
        try {
            compose.waitUntil { catalogReads.get() == 1 }
            compose.waitForIdle()
            compose.onNodeWithText("3/27").assertDoesNotExist() // The catalog is still held.
            compose.onNodeWithText("This questionnaire isn't available for new assessments.").assertDoesNotExist()
            compose.onAllNodes(isDialog()).assertCountEquals(0)
            compose.runOnIdle { session.value = testSession() }
            compose.waitForIdle()
            catalogGate.complete(Unit)
            compose.awaitText("3/27")
            compose.onNodeWithText("This questionnaire isn't available for new assessments.").assertDoesNotExist()
            compose.onAllNodes(isDialog()).assertCountEquals(0)
        } finally {
            catalogGate.complete(Unit)
        }
    }

    @Test fun unavailableTakeNoticeSurvivesRecreationWithoutOpeningAQuestionnaire() {
        val def = QuestionnaireDefOut(
            "mem8", "MEM8", "MEM8", "cognition", "Past screening.", "Choose one answer.",
            disclaimer = "Screening aid.", citation = "Example et al.", max_score = 8,
            available_for_new = false,
            questions = listOf(QuestionnaireQuestionOut("q1", "Example item about daily memory",
                listOf(QuestionnaireOptionOut("No", 0)))),
            bands = listOf(QuestionnaireBandOut(0, 8, "Low risk", "none")),
        )
        api.on("$base/questionnaire-catalog", """{"questionnaires":[${gson.toJson(def)}],"crisis_resources":{"country":null,"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Synthetic emergency guidance."}}""")
        api.on("$base/assessments", "[]")
        val repo = api.repository()
        RuntimeEnvironment.setQualifiers("+w412dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { AssessmentsScreen(repo, testSession(), initialTakeKey = "mem8", todayDate = day) }
        }
        compose.awaitText("This questionnaire isn't available for new assessments.")
        restoration.emulateSavedInstanceStateRestore()
        compose.awaitText("Take questionnaire")
        compose.waitForIdle()
        compose.onAllNodesWithText("This questionnaire isn't available for new assessments.").assertCountEquals(1)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Example item about daily memory", substring = true).assertDoesNotExist()
    }

    @Test fun unavailableMem8KeepsItsHistoricalResultWithoutATakeShortcutOrDeepLink() {
        val def = QuestionnaireDefOut(
            "mem8", "MEM8", "MEM8", "cognition", "Past screening.", "Choose one answer.",
            disclaimer = "Screening aid.", citation = "Example et al.", max_score = 8,
            available_for_new = false,
            questions = listOf(QuestionnaireQuestionOut("q1", "Example item about daily memory",
                listOf(QuestionnaireOptionOut("No", 0)))),
            bands = listOf(QuestionnaireBandOut(0, 8, "Low risk", "none")),
        )
        api.on("$base/questionnaire-catalog", """{"questionnaires":[${gson.toJson(def)}],"crisis_resources":{"country":null,"lines":[],"fallback_url":"https://example.test/help","emergency_hint":"Synthetic emergency guidance."}}""")
        api.on("$base/assessments", gson.toJson(listOf(AssessmentOut(
            "past-mem8", "mem-1", "mem8", day.toString(), 1, 8, "Low risk", "none", "none",
            emptyList(), mapOf("q1" to 0), created_at = "${day}T08:00:00Z",
        ))))
        val repo = api.repository()
        compose.renderScreen { AssessmentsScreen(repo, testSession(), initialTakeKey = "mem8", todayDate = day) }
        compose.awaitText("1/8")
        compose.onNodeWithText("This questionnaire isn't available for new assessments.").assertExists()
        compose.onNodeWithText("MEM8").assertExists()
        compose.onNodeWithText("Take", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Take questionnaire").assertIsNotEnabled()
        compose.onNodeWithText("History (1)").performClick()
        org.junit.Assert.assertTrue(compose.onAllNodesWithText("Low risk", substring = true).fetchSemanticsNodes().isNotEmpty())
        compose.onNodeWithText("Example item about daily memory", substring = true).assertDoesNotExist()
        compose.onAllNodesWithText("This questionnaire isn't available for new assessments.").assertCountEquals(1)
    }

    @Test fun failedEventsReadBlocksReminderChoicesUntilRetryFindsTheExistingSeries() {
        api.on("$base/events", """{"detail":"Events unavailable."}""", 422)
        val repo = api.repository()
        compose.renderScreen { AssessmentsScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("3/27")
        compose.onNodeWithText("Reminders").performScrollTo().performClick()
        compose.awaitText("We can't tell you about this person's events yet — this didn't load. Nothing has been lost.")
        compose.onNode(hasText("Depression · PHQ-9") and hasAnyAncestor(isDialog())).assertDoesNotExist()
        compose.onNodeWithText("Every month").assertDoesNotExist()
        assertEquals(0, api.requests.count { it == "POST $base/events" })
        val existing = EventOut("event-1", "mem-1", event_type = "assessment", scheduled_for = "2026-10-08",
            status = "scheduled", recurrence_interval = 1, recurrence_unit = "month", title = "Take PHQ-9", questionnaire_key = "phq9")
        api.on("$base/events", gson.toJson(listOf(existing)))
        compose.onNodeWithText("Try again").performClick()
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Reminder set", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasText("Depression · PHQ-9") and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Remove reminder")
        assertEquals(0, api.requests.count { it == "POST $base/events" })
    }

    @Test fun failedCatalogRefreshBlocksTheReminderPickerUntilRetry() {
        val repo = api.repository()
        compose.renderScreen { AssessmentsScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("3/27")
        api.on("$base/questionnaire-catalog", """{"detail":"Catalogue unavailable."}""", 422)
        compose.runOnIdle { OfflineState.markOffline(null); OfflineState.markOnline() }
        compose.waitForIdle()
        compose.awaitText("We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.")
        compose.onNodeWithText("Reminders").performScrollTo().performClick()
        val dialog = isDialog()
        compose.onNode(dialog).assertExists()
        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            compose.onAllNodes(hasText("We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.") and hasAnyAncestor(dialog)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(hasText("Depression · PHQ-9") and hasAnyAncestor(dialog)).assertDoesNotExist()
        compose.onNode(hasText("We can't tell you about questionnaires yet — this didn't load. Nothing has been lost.") and hasAnyAncestor(dialog)).assertExists()
        // Replace only the failed catalogue response; Retry keeps the sheet open.
        val def = QuestionnaireDefOut("phq9", "Depression · PHQ-9", "PHQ-9", "mental_health", "Synthetic.", "Choose an answer.",
            disclaimer = "Screening aid.", citation = "Fixture", max_score = 1, questions = emptyList(), bands = emptyList())
        api.on("$base/questionnaire-catalog", gson.toJson(QuestionnaireCatalogOut(listOf(def), CrisisResourcesOut(null, emptyList(), "https://example.test/help", "Synthetic guidance."))))
        compose.onNode(hasText("Try again") and hasAnyAncestor(dialog)).performClick()
        compose.waitUntil(20_000) {
            ShadowLooper.idleMainLooper()
            compose.onAllNodes(hasText("Depression · PHQ-9") and hasAnyAncestor(dialog)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNode(hasText("Depression · PHQ-9") and hasAnyAncestor(dialog)).assertExists()
        assertEquals(0, api.requests.count { it == "POST $base/events" })
    }

    @Test fun recoveryEventsReadBlocksReminderWritesAndRetainsSelection() = heldRecoveryReminderRead(eventsHeld = true)

    @Test fun recoveryCatalogReadBlocksReminderWritesAndRetainsSelection() = heldRecoveryReminderRead(eventsHeld = false)

    private fun heldRecoveryReminderRead(eventsHeld: Boolean) {
        val underlying = api.repository()
        val held = kotlinx.coroutines.CompletableDeferred<Unit>()
        val started = java.util.concurrent.atomic.AtomicBoolean(false)
        var recovering = false
        val heldApi = object : ApiService by underlying.api {
            override suspend fun questionnaireCatalog(familyId: String): QuestionnaireCatalogOut {
                if (recovering && !eventsHeld) { started.set(true); held.await() }
                return underlying.api.questionnaireCatalog(familyId)
            }
            override suspend fun events(familyId: String, memberId: String?, start: String?, end: String?, limit: Int?, viewerTz: String?, includeOff: Boolean?): List<EventOut> {
                if (recovering && eventsHeld) { started.set(true); held.await() }
                return underlying.api.events(familyId, memberId, start, end, limit, viewerTz, includeOff)
            }
        }
        val repo = DossierMDRepository(heldApi, underlying.tokens, underlying.health)
        compose.renderScreen { AssessmentsScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("3/27")
        compose.onNodeWithText("Reminders").performScrollTo().performClick()
        compose.onNode(hasText("Depression · PHQ-9") and hasAnyAncestor(isDialog())).performClick()
        compose.onNodeWithText("Every month").assertExists()
        val existing = EventOut("event-1", "mem-1", event_type = "assessment", scheduled_for = "2026-10-08",
            status = "scheduled", recurrence_interval = 1, recurrence_unit = "month", title = "Take PHQ-9", questionnaire_key = "phq9")
        api.on("$base/events", gson.toJson(listOf(existing)))
        try {
            compose.runOnIdle { recovering = true; OfflineState.markOffline(null); OfflineState.markOnline() }
            compose.waitForIdle()
            compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); started.get() }
            compose.waitForIdle()
            compose.onNode(isDialog()).assertExists()
            compose.onNodeWithText("Every month").assertDoesNotExist()
            compose.onNodeWithText("Remove reminder").assertDoesNotExist()
            compose.onNodeWithText("3/27").assertExists() // Retained page content is still mounted.
            assertEquals(0, api.requests.count { it == "POST $base/events" })
            held.complete(Unit)
            compose.awaitText("Remove reminder") // The selected questionnaire survived; no second pick.
            compose.onNodeWithText("Every month · current").assertExists()
            assertEquals(0, api.requests.count { it == "POST $base/events" })
        } finally {
            held.complete(Unit)
        }
    }

}
