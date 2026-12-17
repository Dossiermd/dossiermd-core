package com.dossiermd.ui

import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import com.dossiermd.data.ApiService
import com.dossiermd.data.AssistantChatRequest
import com.dossiermd.data.AssistantThreadDetail
import com.dossiermd.data.AssistantThreadSummary
import com.dossiermd.ui.theme.DossierMDTheme
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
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

/** Persisted Assistant threads keep the established compact flow and become one bounded pane at 840dp. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AssistantAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.asReversed().forEach { runCatching { it.stop() } }
        }
    }

    @Test
    fun at839HistorySelectionReturnsToTheConversationAndBackLeavesAssistant() {
        lateinit var activity: ComponentActivity
        var atAssistant by mutableStateOf(true)
        val api = install(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atAssistant) { atAssistant = false }
            if (atAssistant) {
                AssistantScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText("History")
        compose.onNodeWithText("History", substring = false).performClick()
        compose.awaitText(THREAD_B_TITLE)

        threadRow(THREAD_A_TITLE).assertDoesNotExist()
        compose.onNodeWithText(THREAD_A_TITLE, substring = false).performClick()
        compose.awaitText(THREAD_A_ANSWER)

        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText(THREAD_A_TITLE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(THREAD_B_TITLE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(THREAD_A_ANSWER, substring = false).assertExists()
        compose.onNodeWithText("Ask about your records…", substring = false).assertExists()
        compose.onNodeWithText(OUTSIDE, substring = false).assertDoesNotExist()
        compose.capture("assistant-adaptive-839-selected-thread")

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets(api)
    }

    @Test
    fun at839ManyThreadHistoryScrollsInsideItsBoundWithoutUnmountingTheConversation() {
        val api = install(newApi())
            .on(threadsPath(), manyThreads())
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            AssistantScreen(repo, testSession())
        }
        compose.awaitText("History")
        compose.onNodeWithText("History", substring = false).performClick()
        compose.awaitText(THREAD_A_TITLE)
        compose.onNodeWithText(THREAD_A_TITLE, substring = false).performClick()
        compose.awaitText(THREAD_A_ANSWER)
        compose.onNodeWithText("Ask about your records…", substring = false)
            .performTextInput(PRIVATE_DRAFT)

        compose.onNodeWithText("History", substring = false).performClick()
        compose.awaitText(LAST_ARCHIVED_THREAD_TITLE)
        compose.onNodeWithText(THREAD_A_ANSWER, substring = false).assertIsDisplayed()
        val draftField = compose.onNode(
            hasText(PRIVATE_DRAFT, substring = false) and hasSetTextAction(),
        )
        draftField.assertIsDisplayed()
        compose.onNode(hasText("Send", substring = false) and hasClickAction())
            .assertIsDisplayed()
            .assertIsEnabled()

        compose.onNodeWithText(LAST_ARCHIVED_THREAD_TITLE, substring = false)
            .performScrollTo()
            .assertIsDisplayed()

        compose.onNodeWithText(THREAD_A_ANSWER, substring = false).assertIsDisplayed()
        draftField.assertIsDisplayed()
        compose.onNode(hasText("Send", substring = false) and hasClickAction())
            .assertIsDisplayed()
        val lastHistoryBottom =
            compose.onNodeWithText(LAST_ARCHIVED_THREAD_TITLE, substring = false)
                .getUnclippedBoundsInRoot().bottom
        val draftTop = draftField.getUnclippedBoundsInRoot().top
        assertTrue(
            "the bounded History pane must end above the retained conversation composer",
            lastHistoryBottom < draftTop,
        )
        compose.onNodeWithText("History", substring = false).performClick()
        compose.onNodeWithText(THREAD_A_ANSWER, substring = false).assertIsDisplayed()
        draftField.assertIsDisplayed()
        assertOnlyGets(api)
    }

    @Test
    fun at840KeepsHistoryLeftReplacesTheRightConversationAndBackLeavesAssistant() {
        lateinit var activity: ComponentActivity
        var atAssistant by mutableStateOf(true)
        val api = install(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atAssistant) { atAssistant = false }
            if (atAssistant) {
                AssistantScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text(OUTSIDE)
            }
        }
        compose.awaitText(THREAD_B_TITLE)

        threadRow(THREAD_A_TITLE).performClick()
        compose.awaitText(THREAD_A_ANSWER)
        threadRow(THREAD_A_TITLE).assertIsSelected()
        threadRow(THREAD_B_TITLE).assertIsNotSelected()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        val listLeft = threadRow(THREAD_B_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(THREAD_A_ANSWER, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("the conversation must be right of retained History", detailLeft > listLeft)
        compose.capture("assistant-adaptive-840-selected-thread-pane")

        threadRow(THREAD_B_TITLE).performClick()
        compose.awaitText(THREAD_B_ANSWER)
        threadRow(THREAD_A_TITLE).assertIsNotSelected()
        threadRow(THREAD_B_TITLE).assertIsSelected()
        compose.onNodeWithText(THREAD_A_ANSWER, substring = false).assertDoesNotExist()
        compose.onNodeWithText(THREAD_B_ANSWER, substring = false).assertExists()
        compose.onNodeWithText("Ask about your records…", substring = false).assertExists()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals(1, detailReads(api, THREAD_A_ID))
        assertEquals(1, detailReads(api, THREAD_B_ID))

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText(OUTSIDE, substring = false).assertExists()
        assertOnlyGets(api)
    }

    @Test
    fun at1024CapturesTheSelectedPersistedThreadPane() {
        val api = install(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            AssistantScreen(repo, testSession())
        }
        compose.awaitText(THREAD_B_TITLE)

        threadRow(THREAD_A_TITLE).performClick()
        compose.awaitText(THREAD_A_ANSWER)

        threadRow(THREAD_A_TITLE).assertIsSelected()
        threadRow(THREAD_B_TITLE).assertIsNotSelected()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText(THREAD_A_QUESTION, substring = false).assertExists()
        compose.onNodeWithText(THREAD_A_ANSWER, substring = false).assertExists()
        compose.onNodeWithText("Ask about your records…", substring = false).assertExists()
        val listLeft = threadRow(THREAD_B_TITLE).fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(THREAD_A_ANSWER, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue(
            "the 1024dp conversation must remain right of retained History",
            detailLeft > listLeft,
        )
        assertEquals(1, detailReads(api, THREAD_A_ID))
        compose.capture("assistant-adaptive-1024-selected-thread-pane")
        assertOnlyGets(api)
    }

    @Test
    fun at840TwoXHistoryRowsGiveTitlesTwoEllipsizedLinesAndSubtitlesOne() {
        val api = install(newApi())
            .on(threadsPath(), longThread())
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900, fontScale = 2f) {
            AssistantScreen(repo, testSession())
        }
        compose.awaitText(LONG_THREAD_TITLE)

        val title = textLayout(LONG_THREAD_TITLE)
        assertEquals(2, title.lineCount)
        assertTrue("the second title line must ellipsize", title.isLineEllipsized(1))

        val subtitle = textLayout(LONG_THREAD_SUBTITLE)
        assertEquals(1, subtitle.lineCount)
        assertTrue("the one subtitle line must ellipsize", subtitle.isLineEllipsized(0))
        assertOnlyGets(api)
    }

    @Test
    fun lateNonCancellableThreadAResponseNeverAppendsIntoSelectedThreadB() {
        val api = install(newApi())
        val threadAGate = gate(nonCancellable = true)
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun assistantThread(
                familyId: String,
                threadId: String,
            ): AssistantThreadDetail {
                val detail = raw.assistantThread(familyId, threadId)
                if (threadId == THREAD_A_ID) threadAGate.hold()
                return detail
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AssistantScreen(repo, testSession())
        }
        compose.awaitText(THREAD_B_TITLE)

        threadRow(THREAD_A_TITLE).performClick()
        await(threadAGate)
        threadRow(THREAD_B_TITLE).performClick()
        compose.awaitText(THREAD_B_ANSWER)
        threadRow(THREAD_B_TITLE).assertIsSelected()
        compose.onNodeWithText(THREAD_A_ANSWER, substring = false).assertDoesNotExist()

        threadAGate.open()
        compose.waitUntil(5_000) { threadAGate.exited.isCompleted }
        compose.waitForIdle()

        threadRow(THREAD_B_TITLE).assertIsSelected()
        compose.onNodeWithText(THREAD_B_ANSWER, substring = false).assertExists()
        compose.onNodeWithText(THREAD_A_QUESTION, substring = false).assertDoesNotExist()
        compose.onNodeWithText(THREAD_A_ANSWER, substring = false).assertDoesNotExist()
        assertEquals(1, detailReads(api, THREAD_A_ID))
        assertEquals(1, detailReads(api, THREAD_B_ID))
        assertOnlyGets(api)
    }

    @Test
    fun selectedThreadDetailKeepsSendAffordancesDisabledUntilTheCurrentDetailArrives() {
        val api = install(newApi())
        val detailGate = gate(nonCancellable = true)
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun assistantThread(
                familyId: String,
                threadId: String,
            ): AssistantThreadDetail {
                val detail = raw.assistantThread(familyId, threadId)
                if (threadId == THREAD_A_ID) detailGate.hold()
                return detail
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            AssistantScreen(repo, testSession())
        }
        compose.awaitText(THREAD_B_TITLE)

        threadRow(THREAD_A_TITLE).performClick()
        await(detailGate)

        threadRow(THREAD_A_TITLE).assertIsSelected()
        compose.onNodeWithText("Summarise my recent lab results", substring = false)
            .assertDoesNotExist()
        compose.onNodeWithText("Ask about your records…", substring = false)
            .assertIsNotEnabled()
        compose.onNodeWithText("Send", substring = false).assertIsNotEnabled()
        assertOnlyGets(api)

        detailGate.open()
        compose.waitUntil(5_000) { detailGate.exited.isCompleted }
        compose.awaitText(THREAD_A_ANSWER)
        compose.onNodeWithText("Ask about your records…", substring = false)
            .assertIsEnabled()
        assertEquals(1, detailReads(api, THREAD_A_ID))
        assertOnlyGets(api)
    }

    @Test
    fun selectedThreadDisappearingDuringANonCancellableStreamRejectsEveryLateMutation() {
        val api = install(newApi())
        val streamGate = gate(nonCancellable = true)
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun assistantChatStream(
                familyId: String,
                body: AssistantChatRequest,
            ): ResponseBody {
                streamGate.hold()
                return LATE_STREAM.toResponseBody()
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 1_000) {
            AssistantScreen(repo, testSession())
        }
        compose.awaitText(THREAD_B_TITLE)
        threadRow(THREAD_A_TITLE).performClick()
        compose.awaitText(THREAD_A_ANSWER)

        compose.onNodeWithText("Ask about your records…", substring = false)
            .performTextInput(STREAM_QUESTION)
        compose.onNodeWithText("Send", substring = false).performClick()
        await(streamGate)
        compose.onNodeWithText(STREAM_QUESTION, substring = false).assertExists()

        api.on(threadsPath(), threads(includeB = true, includeA = false))
        val historyBeforeRemoval = historyReads(api)
        pullDown()
        compose.waitUntil(20_000) {
            historyReads(api) > historyBeforeRemoval && compose.countOf(THREAD_A_TITLE) == 0
        }
        compose.onNodeWithText(THREAD_A_ANSWER, substring = false).assertDoesNotExist()
        compose.onNodeWithText(STREAM_QUESTION, substring = false).assertDoesNotExist()
        threadRow(THREAD_B_TITLE).assertIsNotSelected()

        streamGate.open()
        compose.waitUntil(5_000) { streamGate.exited.isCompleted }
        compose.waitForIdle()

        compose.onNodeWithText(LATE_STREAM_TOKEN, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Something went wrong answering that. Please try again.", substring = false)
            .assertDoesNotExist()
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
        threadRow(THREAD_B_TITLE).assertIsNotSelected()
        assertOnlyGets(api)
    }

    @Test
    fun at840RestoresOnlyAStableCurrentThreadIdAndDisappearanceClearsIt() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = install(newApi())
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            // Pin the restored composition's width too, as renderScreen does. Activity restore
            // can reset resource qualifiers; a compact conversation has no selectable history row.
            val config = android.content.res.Configuration(androidx.compose.ui.platform.LocalConfiguration.current).apply {
                screenWidthDp = 840
                screenHeightDp = 900
            }
            androidx.compose.runtime.CompositionLocalProvider(androidx.compose.ui.platform.LocalConfiguration provides config) {
                DossierMDTheme {
                    AssistantScreen(repo, testSession())
                }
            }
        }
        compose.awaitText(THREAD_B_TITLE)
        threadRow(THREAD_B_TITLE).performClick()
        compose.awaitText(THREAD_B_ANSWER)

        api.on(threadPath(THREAD_B_ID), threadDetail(THREAD_B_ID, THREAD_B_TITLE, RESTORED_B_ANSWER))
        val historyBeforeRestore = historyReads(api)
        val detailBeforeRestore = detailReads(api, THREAD_B_ID)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            historyReads(api) > historyBeforeRestore &&
                detailReads(api, THREAD_B_ID) > detailBeforeRestore &&
                compose.countOf(RESTORED_B_ANSWER) > 0
        }
        // The restored history list can land a frame after the answer on a busy runner.
        compose.waitUntilShowing(20_000) {
            compose.onAllNodes(hasText(THREAD_B_TITLE, substring = false) and isSelectable())
                .fetchSemanticsNodes().isNotEmpty()
        }
        threadRow(THREAD_B_TITLE).assertIsSelected()
        threadRow(THREAD_A_TITLE).assertIsNotSelected()
        compose.onNodeWithText(RESTORED_B_ANSWER, substring = false).assertExists()
        compose.onNodeWithText(THREAD_B_ANSWER, substring = false).assertDoesNotExist()

        api.on(threadsPath(), threads(includeB = false))
        val historyBeforeRemoval = historyReads(api)
        pullDown()
        compose.waitUntil(20_000) {
            historyReads(api) > historyBeforeRemoval && compose.countOf(THREAD_B_TITLE) == 0
        }

        compose.onNodeWithText(THREAD_B_TITLE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(RESTORED_B_ANSWER, substring = false).assertDoesNotExist()
        threadRow(THREAD_A_TITLE).assertIsNotSelected()
        compose.onNodeWithText("Ask about your records…", substring = false).assertExists()
        assertOnlyGets(api)
    }

    @Test
    fun roleDemotionHardCutsTranscriptDraftRetryAndLateOldHistoryWork() {
        val api = install(newApi())
            .on(streamPath(), FAILED_STREAM)
        val lateHistory = gate(nonCancellable = true)
        val historyCalls = AtomicInteger()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun assistantThreads(familyId: String): List<AssistantThreadSummary> {
                val rows = raw.assistantThreads(familyId)
                if (historyCalls.incrementAndGet() == 2) lateHistory.hold()
                return rows
            }
        })
        var session by mutableStateOf(testSession(role = "owner"))
        compose.renderScreen(widthDp = 840, heightDp = 1_000) {
            AssistantScreen(repo, session)
        }
        compose.awaitText(THREAD_B_TITLE)
        threadRow(THREAD_A_TITLE).performClick()
        compose.awaitText(THREAD_A_ANSWER)

        compose.onNodeWithText("Ask about your records…", substring = false)
            .performTextInput(FAILED_QUESTION)
        compose.onNodeWithText("Send", substring = false).performClick()
        compose.awaitText("Retry")
        compose.onNodeWithText("Ask about your records…", substring = false)
            .performTextInput(PRIVATE_DRAFT)
        compose.onNodeWithText(PRIVATE_DRAFT, substring = false).assertExists()

        pullDown()
        await(lateHistory)
        api.on(threadsPath(), VIEWER_THREADS, bodyDelayMs = OWNER_DELAY_MS)
            .on(membersPath(), VIEWER_MEMBERS, bodyDelayMs = OWNER_DELAY_MS)
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(
            THREAD_A_TITLE,
            THREAD_B_TITLE,
            MEMBER_NAME,
            THREAD_A_QUESTION,
            THREAD_A_ANSWER,
            FAILED_QUESTION,
            PRIVATE_DRAFT,
            "Something went wrong answering that. Please try again.",
            "Retry",
            "Share",
        )
        compose.onNodeWithText("Send", substring = false).assertDoesNotExist()
        compose.awaitText(VIEWER_THREAD_TITLE)
        compose.onNodeWithText("you can read past conversations", substring = true).assertExists()

        lateHistory.open()
        compose.waitUntil(5_000) { lateHistory.exited.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(VIEWER_THREAD_TITLE, substring = false).assertExists()
        assertGone(
            THREAD_A_TITLE,
            THREAD_B_TITLE,
            THREAD_A_ANSWER,
            FAILED_QUESTION,
            PRIVATE_DRAFT,
            "Retry",
        )
        assertEquals(3, historyCalls.get())
        assertOnlyGetsExcept(api, "POST", streamPath())
    }

    private fun threadRow(title: String) =
        compose.onNode(hasText(title, substring = false) and isSelectable())

    private fun textLayout(text: String): TextLayoutResult {
        val results = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText(text, substring = false, useUnmergedTree = true)
            .fetchSemanticsNode()
            .config[SemanticsActions.GetTextLayoutResult]
            .action!!(results)
        return results.single()
    }

    private fun pullDown() {
        compose.waitUntil(5_000) {
            compose.onAllNodes(
                hasTestTag(PULL_REFRESH_TAG) and hasStateDescription("Pull to refresh"),
            ).fetchSemanticsNodes().size == 1
        }
        compose.onNodeWithTag(PULL_REFRESH_TAG).performTouchInput {
            swipe(percentOffset(.5f, .28f), percentOffset(.5f, .86f), durationMillis = 700)
        }
        compose.waitForIdle()
    }

    private fun install(api: FakeApi) = api
        .on(membersPath(), MEMBERS)
        .on("families/$FAMILY_ID/assistant/status", EXTRACTIVE_STATUS)
        .on(threadsPath(), threads(includeB = true))
        .on(threadPath(THREAD_A_ID), threadDetail(THREAD_A_ID, THREAD_A_TITLE, THREAD_A_ANSWER))
        .on(threadPath(THREAD_B_ID), threadDetail(THREAD_B_ID, THREAD_B_TITLE, THREAD_B_ANSWER))

    private fun threads(includeB: Boolean, includeA: Boolean = true): String {
        val rows = mutableListOf<String>()
        if (includeA) {
            rows += """{"id":"$THREAD_A_ID","title":"$THREAD_A_TITLE","member_id":"$MEMBER_ID","member_name":"$MEMBER_NAME","message_count":2,"updated_at":"2026-09-08T07:05:00Z"}"""
        }
        if (includeB) {
            rows += """{"id":"$THREAD_B_ID","title":"$THREAD_B_TITLE","member_id":"$MEMBER_ID","member_name":"$MEMBER_NAME","message_count":2,"updated_at":"2026-09-09T07:05:00Z"}"""
        }
        return rows.joinToString(prefix = "[", postfix = "]")
    }

    private fun manyThreads(): String {
        val rows = mutableListOf(
            """{"id":"$THREAD_A_ID","title":"$THREAD_A_TITLE","member_id":"$MEMBER_ID","member_name":"$MEMBER_NAME","message_count":2,"updated_at":"2026-09-08T07:05:00Z"}""",
            """{"id":"$THREAD_B_ID","title":"$THREAD_B_TITLE","member_id":"$MEMBER_ID","member_name":"$MEMBER_NAME","message_count":2,"updated_at":"2026-09-09T07:05:00Z"}""",
        )
        repeat(12) { index ->
            val number = index + 1
            val title = if (number == 12) LAST_ARCHIVED_THREAD_TITLE else "Archived conversation $number"
            rows += """{"id":"archived-$number","title":"$title","member_id":"$MEMBER_ID","member_name":"$MEMBER_NAME","message_count":2,"updated_at":"2026-08-${number.toString().padStart(2, '0')}T07:05:00Z"}"""
        }
        return rows.joinToString(prefix = "[", postfix = "]")
    }

    private fun longThread() =
        """[{"id":"long-thread","title":"$LONG_THREAD_TITLE","member_id":"$MEMBER_ID","member_name":"$LONG_MEMBER_NAME","message_count":42,"updated_at":"2026-09-09T07:05:00Z"}]"""

    private fun threadDetail(id: String, title: String, answer: String): String {
        val question = if (id == THREAD_A_ID) THREAD_A_QUESTION else THREAD_B_QUESTION
        return """{"id":"$id","title":"$title","member_id":"$MEMBER_ID","member_name":"$MEMBER_NAME","messages":[{"id":"$id-question","role":"user","content":"$question","citations":[],"sent_at":"2026-09-08T07:04:00Z"},{"id":"$id-answer","role":"assistant","content":"$answer","citations":[],"sent_at":"2026-09-08T07:05:00Z"}]}"""
    }

    private fun membersPath(familyId: String = FAMILY_ID) = "families/$familyId/members"
    private fun threadsPath(familyId: String = FAMILY_ID) = "families/$familyId/assistant/threads"
    private fun threadPath(id: String, familyId: String = FAMILY_ID) = "${threadsPath(familyId)}/$id"
    private fun streamPath(familyId: String = FAMILY_ID) = "families/$familyId/assistant/chat/stream"

    private fun historyReads(api: FakeApi) = api.requests.count { it == "GET ${threadsPath()}" }
    private fun detailReads(api: FakeApi, id: String) =
        api.requests.count { it == "GET ${threadPath(id)}" }

    private fun assertGone(vararg texts: String) {
        texts.forEach { text ->
            compose.onAllNodesWithText(text, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun assertOnlyGets(api: FakeApi) {
        val requests = api.requests.toList()
        assertTrue("Assistant selection must remain GET-only: $requests", requests.all { it.startsWith("GET ") })
    }

    private fun assertOnlyGetsExcept(api: FakeApi, method: String, path: String) {
        val requests = api.requests.toList()
        assertTrue(
            "Assistant fixture permits only reads plus $method $path: $requests",
            requests.all { it.startsWith("GET ") || it == "$method $path" },
        )
    }

    private fun await(gate: Gate) {
        compose.waitUntil(5_000) { gate.entered.isCompleted }
    }

    private fun gate(nonCancellable: Boolean = false) =
        Gate(nonCancellable).also { gates += it }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private class Gate(private val nonCancellable: Boolean = false) {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            try {
                if (nonCancellable) {
                    withContext(NonCancellable) { release.await() }
                } else {
                    release.await()
                }
            } finally {
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        const val MEMBER_ID = "mem-1"
        const val MEMBER_NAME = "Maya Ellison"
        const val THREAD_A_ID = "thread-a"
        const val THREAD_B_ID = "thread-b"
        const val THREAD_A_TITLE = "Cardiology follow-up"
        const val THREAD_B_TITLE = "Medication review"
        const val THREAD_A_QUESTION = "What did the cardiology note say?"
        const val THREAD_B_QUESTION = "What changed in my medication list?"
        const val THREAD_A_ANSWER = "Private answer from thread A."
        const val THREAD_B_ANSWER = "Private answer from thread B."
        const val LAST_ARCHIVED_THREAD_TITLE = "Oldest reachable archived conversation"
        const val LONG_THREAD_TITLE =
            "A very long conversation title about cardiology medicines laboratory results and the complete follow-up plan that must use two readable lines before truncation"
        const val LONG_MEMBER_NAME =
            "Maya Alexandra Ellison with an intentionally long household display name"
        const val LONG_THREAD_SUBTITLE = "$LONG_MEMBER_NAME · 42 messages"
        const val RESTORED_B_ANSWER = "Reloaded private answer from thread B."
        const val FAILED_QUESTION = "Explain the private note"
        const val PRIVATE_DRAFT = "Unsent draft after the failed answer"
        const val STREAM_QUESTION = "Explain the selected private thread"
        const val LATE_STREAM_TOKEN = "Late answer from a removed conversation."
        const val VIEWER_THREAD_TITLE = "Viewer-safe replacement history"
        const val OUTSIDE = "Outside Assistant"
        const val PULL_REFRESH_TAG = "dossier-pull-to-refresh"
        const val OWNER_DELAY_MS = 700L

        const val MEMBERS =
            """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]"""
        const val VIEWER_MEMBERS =
            """[{"id":"viewer-member","display_name":"Viewer replacement member","is_self":true}]"""
        const val VIEWER_THREADS =
            """[{"id":"viewer-thread","title":"Viewer-safe replacement history","member_id":"viewer-member","member_name":"Viewer replacement member","message_count":0,"updated_at":"2026-09-10T07:05:00Z"}]"""
        const val FAILED_STREAM =
            "data: {\"type\":\"error\",\"message\":\"Unavailable\"}\n\n"
        const val LATE_STREAM =
            "data: {\"type\":\"token\",\"text\":\"Late answer from a removed conversation.\"}\n\ndata: {\"type\":\"done\",\"thread_id\":\"thread-a\",\"citations\":[]}\n\n"
    }
}
