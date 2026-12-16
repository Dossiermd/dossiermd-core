package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.google.gson.Gson
import com.google.gson.reflect.TypeToken
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Pending-intake review: a metadata-only list (keyset pages filtered by the server on
 * `member_id`), answers fetched only when a row's details are opened, Approve only over a loaded
 * detail, and typed refusals that keep the item. TWIN: web `src/components/IntakeCard.test.tsx` ↔
 * iOS `IntakeReviewTests.swift`.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class IntakeReviewTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private val list = "families/$FAMILY_ID/intake-submissions"

    private fun row(id: String) =
        """{"id":"$id","member_id":"mem-1","status":"pending","source":"link","created_at":"2026-10-16T12:00:00Z","applied_at":null}"""

    private fun detail(id: String, answers: String = """{"conditions":[{"label":"Asthma","code_system":"icd10","code":"J45"}]}""") =
        """{"id":"$id","member_id":"mem-1","status":"pending","source":"link","created_at":"2026-10-16T12:00:00Z","summary":{"conditions":1},"answers":$answers}"""

    private fun page(rows: List<String>, next: String? = null) = MockResponse().setResponseCode(200)
        .setHeader("Content-Type", "application/json").setBody(rows.joinToString(",", "[", "]"))
        .apply { if (next != null) setHeader("X-Next-Cursor", next) }

    private fun listRequests(api: FakeApi) = api.requestUrls.filter { it.substringBefore('?').endsWith(list) }.map { it.toHttpUrl() }

    private fun detailRequests(api: FakeApi, id: String) = api.requests.count { it == "GET $list/$id" }

    private fun serve(api: FakeApi, rows: (RecordedRequest) -> MockResponse) = api.onMethodResponse(list, "GET", rows)

    @Test fun theFirstRenderReadsMetadataOnlyAndDetailsLoadOnce() {
        val api = FakeApi().strict()
        serve(api) { page(listOf(row("sub-1"))) }
        api.on("$list/sub-1", detail("sub-1"))
        try {
            val repo = api.repository()
            compose.renderScreen { IntakePendingReviewSection(repo, testSession(), FAMILY_ID, "mem-1", onReviewed = {}) }
            compose.awaitText("Intake to review (1)")
            compose.waitForIdle()
            assertEquals(0, detailRequests(api, "sub-1"))
            // Nothing claims the unloaded answers are empty, and Approve waits for them.
            compose.onNodeWithText(INTAKE_NO_ANSWERS).assertDoesNotExist()
            compose.onNodeWithText("Approve").assertIsNotEnabled()
            compose.onNodeWithText("Reject").assertIsEnabled()
            // The person filter and status are the SERVER's, never a client-side filter.
            val url = listRequests(api).single()
            assertEquals("mem-1", url.queryParameter("member_id"))
            assertEquals("pending", url.queryParameter("status"))
            assertEquals(null, url.queryParameter("cursor"))

            compose.onNodeWithText(INTAKE_VIEW_DETAILS).performClick()
            compose.awaitText("Asthma")
            compose.onNodeWithText("Approve").assertIsEnabled()
            compose.onNodeWithText(INTAKE_HIDE_DETAILS).performClick()
            compose.onNodeWithText(INTAKE_VIEW_DETAILS).performClick()
            compose.awaitText("Asthma")
            assertEquals(1, detailRequests(api, "sub-1"))
            api.assertNoUnmatchedRequests()
        } finally { api.stop() }
    }

    @Test fun aLoadedDetailWithNothingInItSaysSo() {
        val api = FakeApi().strict()
        serve(api) { page(listOf(row("sub-1"))) }
        api.on("$list/sub-1", detail("sub-1", "{}"))
        try {
            val repo = api.repository()
            compose.renderScreen { IntakePendingReviewSection(repo, testSession(), FAMILY_ID, "mem-1", onReviewed = {}) }
            compose.awaitText(INTAKE_VIEW_DETAILS)
            compose.onNodeWithText(INTAKE_VIEW_DETAILS).performClick()
            compose.awaitText(INTAKE_NO_ANSWERS)
        } finally { api.stop() }
    }

    @Test fun thePageWalkFollowsTheCursorToAMatchOnPageTwo() {
        val api = FakeApi().strict()
        serve(api) { request ->
            when (request.requestUrl?.queryParameter("cursor")) {
                null -> page(emptyList(), next = "c1")
                "c1" -> page(listOf(row("sub-2")), next = "c2")
                else -> page(emptyList())
            }
        }
        try {
            val repo = api.repository()
            compose.renderScreen { IntakePendingReviewSection(repo, testSession(), FAMILY_ID, "mem-1", onReviewed = {}) }
            compose.awaitText("Intake to review (1)")
            val urls = listRequests(api)
            assertEquals(listOf(null, "c1", "c2"), urls.map { it.queryParameter("cursor") })
            assertTrue(urls.all { it.queryParameter("member_id") == "mem-1" && it.queryParameter("status") == "pending" })
            compose.onNodeWithText(HISTORY_LOAD_MORE).assertDoesNotExist()
            compose.onNodeWithText("Loaded", substring = true).assertDoesNotExist()
        } finally { api.stop() }
    }

    @Test fun aFailedLaterPageKeepsTheEarlierRowsAndOffersLoadMore() {
        val api = FakeApi().strict()
        var failLater = true
        serve(api) { request ->
            when (request.requestUrl?.queryParameter("cursor")) {
                null -> page(listOf(row("sub-1")), next = "c1")
                else -> if (failLater) MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json").setBody("{}")
                    else page(listOf(row("sub-2")))
            }
        }
        try {
            val repo = api.repository()
            compose.renderScreen { IntakePendingReviewSection(repo, testSession(), FAMILY_ID, "mem-1", onReviewed = {}) }
            // The keyset walk keeps the failed page's cursor unconsumed: the prefix shows with "Load more".
            compose.awaitText(HISTORY_LOAD_MORE)
            // A loaded prefix is never presented as the total.
            compose.onNodeWithText("Intake to review (1)").assertDoesNotExist()
            compose.onNodeWithText(loadedCountLabel(1)).assertExists()
            compose.onNodeWithText(INTAKE_VIEW_DETAILS).assertExists()
            // A failed "Load more" says so and keeps every earlier row.
            compose.onNodeWithText(HISTORY_LOAD_MORE).performClick()
            compose.awaitText(HISTORY_LOAD_FAILED)
            compose.onNodeWithText(INTAKE_VIEW_DETAILS).assertExists()
            failLater = false
            compose.onNodeWithText(HISTORY_LOAD_MORE).performClick()
            compose.awaitText("Intake to review (2)")
            compose.onNodeWithText(loadedCountLabel(2)).assertDoesNotExist()
        } finally { api.stop() }
    }

    @Test fun aMissingDetailSaysSoAndKeepsApproveDisabled() = failedDetail(404)
    @Test fun anOversizedDetailSaysSoAndKeepsApproveDisabled() = failedDetail(422)
    @Test fun anUnreachableDetailSaysSoAndKeepsApproveDisabled() = failedDetail(503)

    private fun failedDetail(status: Int) {
        run {
            val api = FakeApi().strict()
            serve(api) { page(listOf(row("sub-1"))) }
            api.on("$list/sub-1", """{"detail":{"code":"history_page_too_large","message":"x"}}""", statusCode = status)
            try {
                val repo = api.repository()
                compose.renderScreen { IntakePendingReviewSection(repo, testSession(), FAMILY_ID, "mem-1", onReviewed = {}) }
                compose.awaitText(INTAKE_VIEW_DETAILS)
                compose.onNodeWithText(INTAKE_VIEW_DETAILS).performClick()
                compose.awaitText(INTAKE_DETAIL_UNAVAILABLE_MESSAGE)
                compose.onNodeWithText(INTAKE_NO_ANSWERS).assertDoesNotExist()
                compose.onNodeWithText("Approve").assertIsNotEnabled()
                compose.onNodeWithText("Reject").assertIsEnabled()
                assertFalse(api.requests.any { it.startsWith("POST") })
            } finally { api.stop() }
        }
    }

    private fun openDetail(api: FakeApi, onReviewed: () -> Unit = {}) {
        val repo = api.repository()
        compose.renderScreen { IntakePendingReviewSection(repo, testSession(), FAMILY_ID, "mem-1", onReviewed = onReviewed) }
        compose.awaitText(INTAKE_VIEW_DETAILS)
        compose.onNodeWithText(INTAKE_VIEW_DETAILS).performClick()
        compose.awaitText("Asthma")
    }

    @Test fun aDoubleTapApprovesOnce() {
        var reviewed = 0
        val api = FakeApi().strict()
        serve(api) { page(listOf(row("sub-1"))) }
        api.on("$list/sub-1", detail("sub-1"))
        api.onMethod("$list/sub-1/apply", "POST", detail("sub-1").replace("\"pending\"", "\"applied\""), bodyDelayMs = 300)
        try {
            openDetail(api) { reviewed++ }
            compose.onNodeWithText("Approve").performClick()
            compose.onNodeWithText("Approve").performClick()
            compose.awaitUiWithFrames { reviewed == 1 }
            assertEquals(1, api.requests.count { it == "POST $list/sub-1/apply" })
        } finally { api.stop() }
    }

    @Test fun anAlreadyReviewedQuestionnaireSaysSoKeepsTheItemAndOffersRefresh() {
        var reviewed = 0
        val api = FakeApi().strict()
        serve(api) { page(listOf(row("sub-1"))) }
        api.on("$list/sub-1", detail("sub-1"))
        api.onMethod("$list/sub-1/apply", "POST", """{"detail":"submission already processed"}""", statusCode = 409)
        try {
            openDetail(api) { reviewed++ }
            compose.onNodeWithText("Approve").performClick()
            compose.awaitText(INTAKE_ALREADY_REVIEWED_MESSAGE)
            compose.onNodeWithText("Asthma").assertExists()
            assertEquals(0, reviewed)
            assertEquals(1, api.requests.count { it == "POST $list/sub-1/apply" })
            val before = listRequests(api).size
            compose.onNodeWithText(INTAKE_REFRESH).performClick()
            compose.awaitUiWithFrames { listRequests(api).size == before + 1 }
            assertEquals(1, api.requests.count { it == "POST $list/sub-1/apply" })
        } finally { api.stop() }
    }

    @Test fun anUnprocessableQuestionnaireStaysPendingWithItsSentence() {
        val api = FakeApi().strict()
        serve(api) { page(listOf(row("sub-1"))) }
        api.on("$list/sub-1", detail("sub-1"))
        api.onMethod("$list/sub-1/apply", "POST", """{"detail":{"code":"intake_answers_unprocessable","message":"server text"}}""", statusCode = 422)
        api.onMethod("$list/sub-1/reject", "POST", "{}", statusCode = 500)
        try {
            openDetail(api)
            compose.onNodeWithText("Approve").performClick()
            compose.awaitText(INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE)
            compose.onNodeWithText("server text").assertDoesNotExist()
            compose.onNodeWithText("Intake to review (1)").assertExists()
            // Reject is a confirmed tap; its failure keeps the item and says so.
            compose.onNodeWithText("Reject").performClick()
            compose.onNodeWithText("Tap again to reject").performClick()
            compose.awaitText("Could not reject this submission.")
            compose.onNodeWithText("Intake to review (1)").assertExists()
        } finally { api.stop() }
    }

    @Test fun aSuccessfulReviewRefreshesTheWalkAndDropsTheDetail() {
        var reviewed = 0
        val api = FakeApi().strict()
        var applied = false
        serve(api) { page(if (applied) emptyList() else listOf(row("sub-1"))) }
        api.on("$list/sub-1", detail("sub-1"))
        api.onMethodResponse("$list/sub-1/apply", "POST") {
            applied = true
            MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(detail("sub-1").replace("\"pending\"", "\"applied\""))
        }
        try {
            openDetail(api) { reviewed++ }
            compose.onNodeWithText("Approve").performClick()
            compose.awaitUiWithFrames { reviewed == 1 }
            compose.awaitUiWithFrames { compose.countOf("Intake to review") == 0 }
            assertEquals(2, listRequests(api).size)
        } finally { api.stop() }
    }

    @Test fun aScopeChangeClearsALoadedDetail() {
        val api = FakeApi().strict()
        serve(api) { page(listOf(row("sub-1"))) }
        api.on("$list/sub-1", detail("sub-1"))
        val session = mutableStateOf(testSession())
        try {
            val repo = api.repository()
            compose.renderScreen { IntakePendingReviewSection(repo, session.value, FAMILY_ID, "mem-1", onReviewed = {}) }
            compose.awaitText(INTAKE_VIEW_DETAILS)
            compose.onNodeWithText(INTAKE_VIEW_DETAILS).performClick()
            compose.awaitText("Asthma")
            compose.runOnIdle { session.value = testSession(role = "admin") }
            compose.awaitText(INTAKE_VIEW_DETAILS)
            compose.onNodeWithText("Asthma").assertDoesNotExist()
            compose.onNodeWithText("Approve").assertIsNotEnabled()
            compose.runOnIdle { session.value = testSession(role = "viewer") }
            compose.awaitUiWithFrames { compose.countOf("Intake to review") == 0 }
        } finally { api.stop() }
    }

    // --- the raw-answers reader (also exercised over real Gson in data/IntakePageTest) ---------

    @Test fun detailLinesReadOnlyLabelStringsAndNeverTheCodeSystem() {
        val answers: Map<String, Any?> = Gson().fromJson(
            """{"demographics":{"sex":"female","birth_date":"1990-01-02","blood_type":7},
               "conditions":[{"label":"Asthma","display":"Asthma (childhood)","code_system":7},{"label":"Gout","code_system":{"x":1}},{"display":5}],
               "medications":[{"name":"Salbutamol"}],"allergies":[{"substance":"Penicillin","code_system":"old-system"}],
               "procedures":[{"name":"Appendectomy"}],"family_history":[{"condition":"Diabetes","code_system":null}],
               "immunizations":[{"vaccine":"MMR"}],"lifestyle":{"smoking":"never","alcohol":3},
               "screeners":[{"key":"phq9","answers":{"q1":1}}],"unknown_domain":[{"label":"ignored"}]}""",
            object : TypeToken<Map<String, Any?>>() {}.type,
        )
        assertEquals(
            listOf(
                "Profile" to "female, 1990-01-02",
                "Conditions" to "Asthma (childhood), Gout",
                "Medications" to "Salbutamol",
                "Allergies" to "Penicillin",
                "Procedures" to "Appendectomy",
                "Family history" to "Diabetes",
                "Vaccines" to "MMR",
                "Lifestyle" to "never",
                "Questionnaires" to "PHQ9",
            ),
            intakeDetailLines(answers),
        )
        assertEquals(emptyList<Pair<String, String>>(), intakeDetailLines(emptyMap()))
        assertEquals(emptyList<Pair<String, String>>(), intakeDetailLines(mapOf("conditions" to "not-a-list", "demographics" to 3.0)))
    }
}
