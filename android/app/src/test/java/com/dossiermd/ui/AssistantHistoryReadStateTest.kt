package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.AssistantThreadCreate
import com.dossiermd.data.AssistantThreadRename
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.VaultDatasets
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.flow.collect
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertFalse
import org.junit.rules.TemporaryFolder
import com.dossiermd.data.AssistantChatRequest
import com.dossiermd.data.AssistantThreadSummary
import com.dossiermd.ui.theme.Motion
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
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException
import retrofit2.Response

/**
 * Assistant History is a lazily disclosed remote slice. Its first load reserves one real thread
 * card without replacing the local conversation, and every authorization rejection owns the whole
 * protected Assistant surface rather than degrading into a retained-history banner or chat Retry.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AssistantHistoryReadStateTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val temporary = TemporaryFolder()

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
    fun unavailableDetailRemovesOnlyItsTitleAndKeepsTheSession() {
        val api = install(newApi(), THREADS.dropLast(1) + "," +
            """{"id":"other-thread","title":"Unrelated conversation","member_id":null,"member_name":null,"message_count":0,"updated_at":"2026-09-08T07:05:00Z"}]""")
            .on(threadPath(THREAD_ID), "{\"detail\":\"conversation not found\"}", statusCode = 404)
        val repo = api.repository()
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        compose.renderScreen(widthDp = 840, heightDp = 1_000) { AssistantScreen(repo, testSession()) }
        compose.awaitText(THREAD_TITLE)
        threadRow(THREAD_TITLE).performClick()
        compose.awaitText("This conversation is no longer available. Start a new conversation.")
        assertGone(THREAD_TITLE, EXISTING_ANSWER, AUTH_ERROR_TITLE)
        compose.onNodeWithText("Unrelated conversation", substring = false).assertExists()
        assertEquals("access", repo.tokens.accessBlocking())
        assertEquals("refresh", repo.tokens.refreshBlocking())
        compose.onNodeWithText("Send", substring = false).assertExists()
        repo.tokens.onSessionEnding = null
        compose.clearSessionStore(repo.tokens)
    }

    @Test
    fun jsonAuthorityRefusalsAndStreamCodePreserveRealTokensVaultAndQueuedWrite() = runBlocking {
        val api = newApi()
        val vault = OfflineVault(temporary.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, MEMBERS)
        val queue = vault.queue("user-1")
        queue.enqueue(OfflineQueue.PendingWrite("assistant-pending", "measurement", FAMILY_ID, "measurements", "{}", 1L))
        val repo = api.repository(vault)
        repo.tokens.save(TokenPair("access", "refresh"))
        var endings = 0
        repo.tokens.onSessionEnding = { endings++ }
        try {
            val body = AssistantChatRequest(question = "q", thread_id = THREAD_ID)
            val operations: List<Pair<String, suspend () -> Unit>> = listOf(
                threadsPath() to { repo.api.assistantThreads(FAMILY_ID) },
                threadsPath() to { repo.api.createAssistantThread(FAMILY_ID, AssistantThreadCreate()) },
                threadPath(THREAD_ID) to { repo.api.renameAssistantThread(FAMILY_ID, THREAD_ID, AssistantThreadRename("Title")) },
                threadPath(THREAD_ID) to { repo.api.deleteAssistantThread(FAMILY_ID, THREAD_ID) },
                threadPath(THREAD_ID) to { repo.api.assistantThread(FAMILY_ID, THREAD_ID) },
                "families/$FAMILY_ID/assistant/chat" to { repo.api.assistantChat(FAMILY_ID, body) },
                streamPath() to { repo.assistantStream(FAMILY_ID, body).collect {} },
            )
            for (status in listOf(404, 409)) {
                for ((path, operation) in operations) {
                    api.on(path, "{\"detail\":{\"code\":\"conversation_history_unavailable\"}}", statusCode = status)
                    val error = try { operation(); error("Expected HTTP refusal") } catch (error: HttpException) { error }
                    assertEquals(status, error.code())
                    assertFalse(OfflinePolicy.isSessionRejected(error))
                    assertFalse(OfflinePolicy.isApiRejection(error))
                    assertEquals("access", repo.tokens.accessBlocking())
                    assertEquals("refresh", repo.tokens.refreshBlocking())
                    assertEquals(MEMBERS, vault.read("user-1", FAMILY_ID, VaultDatasets.MEMBERS)?.first)
                    assertEquals(listOf("assistant-pending"), queue.snapshot().map { it.idempotencyKey })
                    assertEquals(0, endings)
                }
            }
            api.on(streamPath(), "data: {\"type\":\"error\",\"code\":\"conversation_unavailable\"}\n\n")
            var frames = 0
            repo.assistantStream(FAMILY_ID, body).collect { event ->
                frames++
                val error = assistantStreamFailure(event)
                assertTrue(assistantConversationUnavailable(error))
                assertFalse(OfflinePolicy.isSessionRejected(error))
                assertFalse(OfflinePolicy.isApiRejection(error))
            }
            assertEquals(1, frames)
            assertEquals("access", repo.tokens.accessBlocking())
            assertEquals("refresh", repo.tokens.refreshBlocking())
            assertEquals(MEMBERS, vault.read("user-1", FAMILY_ID, VaultDatasets.MEMBERS)?.first)
            assertEquals(listOf("assistant-pending"), queue.snapshot().map { it.idempotencyKey })
            assertEquals(0, endings)
        } finally {
            repo.tokens.onSessionEnding = null
            repo.tokens.clear()
        }
    }

    @Test fun append404ClearsOnlyTheUnavailableConversation() = assertLocalConversationRefusal(404)
    @Test fun history409ClearsOnlyTheUnavailableConversation() = assertLocalConversationRefusal(409)
    @Test fun typedStreamRefusalClearsOnlyTheUnavailableConversation() = assertLocalConversationRefusal(200)

    private fun assertLocalConversationRefusal(status: Int) {
        val api = install(newApi()).on(threadPath(THREAD_ID), threadDetail(THREAD_ID, THREAD_TITLE, EXISTING_ANSWER))
        val failure = if (status == 200) {
            "data: {\"type\":\"token\",\"text\":\"partial private token\"}\n\ndata: {\"type\":\"error\",\"code\":\"conversation_unavailable\"}\n\n"
        } else "{\"detail\":{\"code\":\"conversation_history_unavailable\"}}"
        api.on(streamPath(), failure, statusCode = status)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 1_000) { AssistantScreen(repo, testSession()) }
        compose.awaitText(THREAD_TITLE)
        threadRow(THREAD_TITLE).performClick()
        compose.awaitText(EXISTING_ANSWER)
        compose.onNodeWithText("Ask about your records…", substring = false).performTextInput(SENSITIVE_QUESTION)
        compose.onNodeWithText("Send", substring = false).performClick()
        compose.awaitText("This conversation is no longer available. Start a new conversation.")
        assertGone(THREAD_TITLE, EXISTING_ANSWER, "partial private token", "Retry", AUTH_ERROR_TITLE)
        // The fresh question starts a thread, and the screen re-reads the history once it is saved.
        // A server that lists that thread keeps the answer; a list without it would (rightly) clear
        // the answer, and whether the poll below saw it first was a race on slow runners.
        api.on(streamPath(), LOCAL_STREAM)
            .on(threadsPath(), THREADS.dropLast(1) + "," + NEW_THREAD_ROW + "]")
        val readsBefore = historyReads(api)
        compose.onNodeWithText("Ask about your records…", substring = false).performTextInput("A fresh question")
        compose.onNodeWithText("Send", substring = false).performClick()
        compose.awaitText(LOCAL_ANSWER)
        compose.waitUntil(20_000) { historyReads(api) > readsBefore }
        compose.waitForIdle()
        compose.onNodeWithText(LOCAL_ANSWER, substring = false).assertExists()
        val sent = api.requestBodies.filter { it.first == "POST" && it.second == streamPath() }.last().third
        val request = com.google.gson.JsonParser.parseString(sent).asJsonObject
        assertTrue(request.getAsJsonArray("history").isEmpty)
        assertFalse(request.has("thread_id"))
        assertFalse(sent.contains(EXISTING_ANSWER))
    }

    @Test fun lateDetailCannotHydrateAfterAccountSwitch() = assertLateDetailOwnerSwitch(false)
    @Test fun lateDetailCannotHydrateAfterFamilySwitch() = assertLateDetailOwnerSwitch(true)

    private fun assertLateDetailOwnerSwitch(changeFamily: Boolean) {
        val api = install(newApi()).on(threadPath(THREAD_ID), threadDetail(THREAD_ID, THREAD_TITLE, EXISTING_ANSWER))
        val detailGate = gate(nonCancellable = true)
        val repo = api.repository()
        val raw = repo.rawApi
        val calls = AtomicInteger()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun assistantThread(familyId: String, threadId: String): com.dossiermd.data.AssistantThreadDetail {
                val detail = raw.assistantThread(familyId, threadId)
                if (calls.incrementAndGet() == 1) detailGate.hold()
                return detail
            }
        })
        val session = mutableStateOf(testSession())
        compose.renderScreen(widthDp = 840, heightDp = 1_000) { AssistantScreen(repo, session.value) }
        compose.awaitText(THREAD_TITLE)
        threadRow(THREAD_TITLE).performClick()
        await(detailGate)
        val family = if (changeFamily) "new-family" else FAMILY_ID
        api.on(membersPath(family), MEMBERS)
            .on(statusPath(family), EXTRACTIVE_STATUS)
            .on(threadsPath(family), THREADS)
            .on(threadPath(THREAD_ID, family), threadDetail(THREAD_ID, THREAD_TITLE, "New owner answer"))
        compose.runOnIdle {
            session.value = if (changeFamily) session.value.copy(activeFamilyId = family)
                else session.value.copy(me = session.value.me.copy(id = "new-user"))
        }
        compose.awaitText(THREAD_TITLE)
        threadRow(THREAD_TITLE).performClick()
        compose.awaitText("New owner answer")
        detailGate.open()
        compose.waitUntil(5_000) { detailGate.exited.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText("New owner answer", substring = false).assertExists()
        assertGone(EXISTING_ANSWER)
    }

    @Test fun localList404ClearsSelectedConversationButKeepsTheSession() = assertListConversationRefusal(404)
    @Test fun listOmissionClearsSelectedConversationButKeepsTheSession() = assertListConversationRefusal(200)

    private fun assertListConversationRefusal(status: Int) {
        val api = install(newApi()).on(threadPath(THREAD_ID), threadDetail(THREAD_ID, THREAD_TITLE, EXISTING_ANSWER))
        val repo = api.repository()
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        try {
            compose.renderScreen(widthDp = 840, heightDp = 1_000) { AssistantScreen(repo, testSession()) }
            compose.awaitText(THREAD_TITLE)
            threadRow(THREAD_TITLE).performClick()
            compose.awaitText(EXISTING_ANSWER)
            api.on(threadsPath(), if (status == 200) "[]" else "{\"detail\":\"conversation not found\"}", statusCode = status)
            pullDown()
            compose.awaitText("This conversation is no longer available. Start a new conversation.")
            assertGone(THREAD_TITLE, EXISTING_ANSWER, AUTH_ERROR_TITLE)
            assertEquals("access", repo.tokens.accessBlocking())
            assertEquals("refresh", repo.tokens.refreshBlocking())
        } finally {
            compose.clearSessionStore(repo.tokens)
        }
    }

    @Test
    fun preCompletionListCannotRevokeNewThreadButFreshOmissionCan() {
        // TWIN: AssistantPage.test.tsx held initial list / done / fresh omission regression.
        val api = install(newApi(), threads = "[]").on(streamPath(), LOCAL_STREAM)
        val initialHistory = gate(nonCancellable = true)
        val freshHistory = gate()
        val continuation = gate()
        val reads = AtomicInteger()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun assistantThreads(familyId: String): List<AssistantThreadSummary> {
                val rows = raw.assistantThreads(familyId)
                when (reads.incrementAndGet()) {
                    1 -> initialHistory.hold()
                    2 -> freshHistory.hold()
                }
                return rows
            }

            override suspend fun assistantChatStream(familyId: String, body: AssistantChatRequest): ResponseBody {
                val response = raw.assistantChatStream(familyId, body)
                if (body.thread_id != null) continuation.hold()
                return response
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 1_000) { AssistantScreen(repo, testSession()) }
        await(initialHistory)
        compose.onNodeWithText("Summarise my recent lab results", substring = false).performClick()
        await(freshHistory)
        compose.awaitText(LOCAL_ANSWER)

        initialHistory.open()
        compose.waitUntil(5_000) { initialHistory.exited.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(LOCAL_ANSWER, substring = false).assertExists()
        assertGone(ASSISTANT_UNAVAILABLE_MESSAGE)

        // A continuation must still use the persisted thread, rather than silently starting over.
        api.on(streamPath(), LOCAL_STREAM)
        compose.onNodeWithText("Ask about your records…", substring = false).performTextInput("Continue the new thread")
        compose.onNodeWithText("Send", substring = false).performClick()
        compose.waitUntil(5_000) { api.requests.count { it == "POST ${streamPath()}" } == 2 }
        val sent = api.requestBodies.last { it.first == "POST" && it.second == streamPath() }.third
        assertEquals("new-thread", com.google.gson.JsonParser.parseString(sent).asJsonObject.get("thread_id").asString)

        freshHistory.open()
        compose.awaitText(ASSISTANT_UNAVAILABLE_MESSAGE)
        assertGone(LOCAL_ANSWER)
    }

    @Test
    fun postCompletionSameContentEmptyListClearsTheNewlyIneligibleConversation() {
        val api = install(newApi(), threads = "[]").on(streamPath(), LOCAL_STREAM)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 1_000) { AssistantScreen(repo, testSession()) }
        compose.awaitText("Saved conversations will appear here after you ask your first question.")
        compose.onNodeWithText("Summarise my recent lab results", substring = false).performClick()
        compose.awaitText("This conversation is no longer available. Start a new conversation.")
        assertGone(LOCAL_ANSWER)
        assertTrue(historyReads(api) >= 2)
    }

    @Test
    fun pendingHistoryStaysLazyUntilOpenedThenShowsOneTruthfulThreadCardSkeleton() {
        val api = install(newApi())
        val historyGate = gate()
        val repo = repositoryHoldingHistory(api, historyGate)

        compose.renderScreen(widthDp = 412, heightDp = 900) {
            AssistantScreen(repo, testSession(), initialMemberId = MEMBER_ID)
        }
        compose.awaitText("Ask about: Maya Ellison")

        compose.onNodeWithText("Assistant", substring = false).assertExists()
        compose.onNodeWithText("Answers come only from your records and cite their sources. Not medical advice.", substring = false)
            .assertExists()
        compose.onNodeWithText("Summarise my recent lab results", substring = false)
            .assertHasClickAction()
        compose.onNodeWithText("Ask about your records…", substring = false)
            .performTextInput(UNSENT_DRAFT)
        compose.onNodeWithText(UNSENT_DRAFT, substring = false).assertExists()
        compose.onNodeWithText("History", substring = false).assertHasClickAction()
        assertEquals("the undisclosed remote history must stay lazy", 0, historyReads(api))
        assertNoHistorySkeleton()

        compose.onNodeWithText("History", substring = false).performClick()
        await(historyGate)

        assertEquals(1, historyReads(api))
        compose.onAllNodesWithContentDescription("Loading conversation history")
            .assertCountEquals(1)
        compose.onAllNodesWithTag(HISTORY_LOADING_BODY, useUnmergedTree = true)
            .assertCountEquals(1)
        val card = compose.onNodeWithTag(HISTORY_LOADING_CARD, useUnmergedTree = true)
            .getUnclippedBoundsInRoot()
        assertTrue(
            "the one placeholder must reserve a real persisted-thread card",
            (card.bottom - card.top).value >= 52f,
        )
        compose.onAllNodesWithTag(HISTORY_LOADING_CARD, useUnmergedTree = true)
            .assertCountEquals(1)
        compose.onAllNodes(
            hasClickAction() and hasAnyAncestor(hasTestTag(HISTORY_LOADING_BODY)),
            useUnmergedTree = true,
        ).assertCountEquals(0)
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)
        compose.onNodeWithText(THREAD_TITLE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(UNSENT_DRAFT, substring = false).assertExists()
        compose.capture("assistant-history-loading-412x900")
        assertOnlyGets(api)
    }

    @Test
    fun loadedHistorySemanticsLeadOutgoingPixelsThrough119msAndChatDraftSurvive() {
        assertEquals(120, Motion.SKELETON_MS)
        // The first disclosed list starts after done: it must include the saved new thread.
        // A fresh omission revokes it (covered separately), closing compact History.
        val api = install(newApi(), THREADS.dropLast(1) + "," +
            """{"id":"new-thread","title":"Recent lab summary","member_id":"mem-1","member_name":"Maya Ellison","message_count":2,"updated_at":"2026-09-08T07:06:00Z"}]""")
            .on(streamPath(), LOCAL_STREAM)
        val historyGate = gate()
        val repo = repositoryHoldingHistory(api, historyGate)

        compose.renderScreen(heightDp = 1_100) {
            AssistantScreen(repo, testSession(), initialMemberId = MEMBER_ID)
        }
        compose.awaitText("Summarise my recent lab results")
        assertEquals("History must not read before disclosure", 0, historyReads(api))

        compose.onNodeWithText("Summarise my recent lab results", substring = false)
            .performScrollTo()
            .performClick()
        compose.awaitText(LOCAL_ANSWER)
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText("New", substring = false) and isEnabled())
                .fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Ask about your records…", substring = false)
            .performTextInput(UNSENT_DRAFT)
        compose.onNodeWithText(UNSENT_DRAFT, substring = false).assertExists()
        assertEquals("a successful local answer must not eagerly disclose history", 0, historyReads(api))

        compose.onNodeWithText("History", substring = false).performClick()
        await(historyGate)
        compose.onNodeWithTag(HISTORY_LOADING_BODY, useUnmergedTree = true).assertExists()

        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { historyGate.open() }
            compose.waitUntil(5_000) { historyGate.exited.isCompleted }
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()

            compose.onNodeWithText(THREAD_TITLE, substring = false).assertExists()
            compose.onNodeWithContentDescription("Loading conversation history")
                .assertDoesNotExist()
            compose.onNodeWithTag(HISTORY_LOADING_BODY, useUnmergedTree = true).assertExists()

            // The response frame installs loaded semantics. This frame samples transition time 0.
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            val transitionStartedAt = compose.mainClock.currentTime
            compose.mainClock.advanceTimeBy(
                (Motion.SKELETON_MS - 1).toLong(),
                ignoreFrameDuration = true,
            )
            compose.waitForIdle()
            assertEquals(
                transitionStartedAt + Motion.SKELETON_MS - 1,
                compose.mainClock.currentTime,
            )
            compose.onNodeWithText(THREAD_TITLE, substring = false).assertExists()
            compose.onNodeWithTag(HISTORY_LOADING_BODY, useUnmergedTree = true).assertExists()

            compose.mainClock.advanceTimeBy(1)
            compose.waitForIdle()
            compose.onNodeWithTag(HISTORY_LOADING_BODY, useUnmergedTree = true)
                .assertDoesNotExist()
            compose.onNodeWithText(THREAD_TITLE, substring = false).assertExists()
        } finally {
            historyGate.open()
            compose.mainClock.autoAdvance = true
        }

        // Compact History is a disclosed list state; closing it must reveal the untouched chat.
        compose.onNodeWithText("History", substring = false).performClick()
        compose.onNodeWithText(LOCAL_ANSWER, substring = false).assertExists()
        compose.onNodeWithText(UNSENT_DRAFT, substring = false).assertExists()
        assertEquals(1, historyReads(api))
        assertOnlyGetsExcept(api, "POST", streamPath())
    }

    @Test
    fun directThreads401DuringNonCancellableStreamHardCutsEverythingAndLateTokenCannotReturn() {
        val api = install(newApi())
            .on(threadPath(THREAD_ID), threadDetail(THREAD_ID, THREAD_TITLE, EXISTING_ANSWER))
        val historyRejection = gate(failure = httpRejection(401), nonCancellable = true)
        val streamGate = gate(nonCancellable = true)
        val repo = repositoryWithDelayedAuthorizationFailure(
            api = api,
            historyRejection = historyRejection,
            streamGate = streamGate,
        )

        compose.renderScreen(widthDp = 840, heightDp = 1_000) {
            AssistantScreen(repo, testSession())
        }
        compose.awaitText(THREAD_TITLE)
        threadRow(THREAD_TITLE).performClick()
        compose.awaitText(EXISTING_ANSWER)

        compose.onNodeWithText("Ask about your records…", substring = false)
            .performTextInput(SENSITIVE_QUESTION)
        compose.onNodeWithText("Send", substring = false).performClick()
        await(streamGate)
        compose.onNodeWithText(SENSITIVE_QUESTION, substring = false).assertExists()
        compose.onNodeWithText("Ask about your records…", substring = false)
            .performTextInput(UNSENT_DRAFT)
        compose.onNodeWithText(UNSENT_DRAFT, substring = false).assertExists()

        pullDown()
        await(historyRejection)
        historyRejection.open()
        compose.waitUntil(5_000) { historyRejection.exited.isCompleted }
        compose.awaitText(AUTH_ERROR_TITLE)

        assertGone(
            THREAD_TITLE,
            MEMBER_NAME,
            EXISTING_ANSWER,
            SENSITIVE_QUESTION,
            UNSENT_DRAFT,
            "Searching your records…",
            "Something went wrong answering that. Please try again.",
            "Retry",
            "Share",
        )
        compose.onNodeWithText("Try again", substring = false).assertExists()
        compose.onNodeWithText("Send", substring = false).assertDoesNotExist()

        streamGate.open()
        compose.waitUntil(5_000) { streamGate.exited.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(LATE_STREAM_TOKEN, substring = false).assertDoesNotExist()
        compose.onNodeWithText(AUTH_ERROR_TITLE, substring = false).assertExists()
        assertEquals(2, historyReads(api))
        assertOnlyGets(api)
    }

    @Test
    fun wrappedStream403HardCutsTheSurfaceWithoutCreatingAChatRetry() {
        val api = install(newApi(), threads = "[]")
        val repo = api.repository()
        repo.rebindApi(object : ApiService by repo.rawApi {
            override suspend fun assistantChatStream(
                familyId: String,
                body: AssistantChatRequest,
            ): ResponseBody {
                throw IllegalStateException(
                    "wrapped Assistant stream rejection",
                    httpRejection(403),
                )
            }
        })

        compose.renderScreen(heightDp = 900) {
            AssistantScreen(repo, testSession(), initialMemberId = MEMBER_ID)
        }
        compose.awaitText("Which vaccinations are on record?")
        compose.onNodeWithText("Which vaccinations are on record?", substring = false)
            .performClick()
        compose.awaitText(AUTH_ERROR_TITLE)

        assertGone(
            "Which vaccinations are on record?",
            "Something went wrong answering that. Please try again.",
            "Retry",
            "Searching your records…",
            MEMBER_NAME,
        )
        compose.onNodeWithText("Try again", substring = false).assertExists()
        compose.onNodeWithText("Send", substring = false).assertDoesNotExist()
        assertOnlyGets(api)
    }

    @Test
    fun tokenOnlyStreamEofBecomesARetryableFailedTurn() {
        val api = install(newApi())
            .on(streamPath(), TOKEN_ONLY_STREAM)

        compose.renderScreen(heightDp = 900) {
            AssistantScreen(api.repository(), testSession(), initialMemberId = MEMBER_ID)
        }
        compose.awaitText("What medications am I taking?")
        compose.onNodeWithText("What medications am I taking?", substring = false)
            .performClick()
        awaitFinishedStream(api)

        compose.onNodeWithText("Something went wrong answering that. Please try again.", substring = false)
            .assertExists()
        compose.onNodeWithText("Retry", substring = false).assertHasClickAction()
        compose.onNodeWithText(TRUNCATED_ANSWER, substring = false).assertDoesNotExist()
        compose.onAllNodesWithText("What medications am I taking?", substring = false)
            .assertCountEquals(1)
        assertOnlyGetsExcept(api, "POST", streamPath())
    }

    @Test
    fun newThreadDoneWithABlankIdBecomesARetryableFailedTurn() {
        val api = install(newApi())
            .on(streamPath(), BLANK_THREAD_ID_STREAM)

        compose.renderScreen(heightDp = 900) {
            AssistantScreen(api.repository(), testSession(), initialMemberId = MEMBER_ID)
        }
        compose.awaitText("What allergies are on record?")
        compose.onNodeWithText("What allergies are on record?", substring = false)
            .performClick()
        awaitFinishedStream(api)

        compose.onNodeWithText("Something went wrong answering that. Please try again.", substring = false)
            .assertExists()
        compose.onNodeWithText("Retry", substring = false).assertHasClickAction()
        compose.onNodeWithText(BLANK_ID_ANSWER, substring = false).assertDoesNotExist()
        compose.onAllNodesWithText("What allergies are on record?", substring = false)
            .assertCountEquals(1)
        assertOnlyGetsExcept(api, "POST", streamPath())
    }

    private fun threadRow(title: String) =
        compose.onNode(hasText(title, substring = false) and isSelectable())

    private fun assertNoHistorySkeleton() {
        compose.onNodeWithContentDescription("Loading conversation history").assertDoesNotExist()
        compose.onNodeWithTag(HISTORY_LOADING_BODY, useUnmergedTree = true).assertDoesNotExist()
        compose.onNodeWithTag(HISTORY_LOADING_CARD, useUnmergedTree = true).assertDoesNotExist()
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

    private fun awaitFinishedStream(api: FakeApi) {
        compose.waitUntil(5_000) {
            api.requests.count { it == "POST ${streamPath()}" } == 1 &&
                compose.onAllNodes(hasText("New", substring = false) and isEnabled())
                    .fetchSemanticsNodes().isNotEmpty()
        }
        compose.waitForIdle()
    }

    private fun repositoryHoldingHistory(api: FakeApi, gate: Gate) =
        api.repository().also { repo ->
            val raw = repo.rawApi
            repo.rebindApi(object : ApiService by raw {
                override suspend fun assistantThreads(familyId: String): List<AssistantThreadSummary> {
                    val rows = raw.assistantThreads(familyId)
                    gate.hold()
                    return rows
                }
            })
        }

    private fun repositoryWithDelayedAuthorizationFailure(
        api: FakeApi,
        historyRejection: Gate,
        streamGate: Gate,
    ) = api.repository().also { repo ->
        val raw = repo.rawApi
        val historyCalls = AtomicInteger()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun assistantThreads(familyId: String): List<AssistantThreadSummary> {
                val rows = raw.assistantThreads(familyId)
                if (historyCalls.incrementAndGet() == 2) historyRejection.hold()
                return rows
            }

            override suspend fun assistantChatStream(
                familyId: String,
                body: AssistantChatRequest,
            ): ResponseBody {
                streamGate.hold()
                return LATE_STREAM.toResponseBody()
            }
        })
    }

    private fun install(
        api: FakeApi,
        threads: String = THREADS,
    ) = api
        .on(membersPath(), MEMBERS)
        .on(statusPath(), EXTRACTIVE_STATUS)
        .on(threadsPath(), threads)

    private fun threadDetail(id: String, title: String, answer: String) =
        """{"id":"$id","title":"$title","member_id":"$MEMBER_ID","member_name":"$MEMBER_NAME","messages":[{"id":"$id-question","role":"user","content":"Existing private question.","citations":[],"sent_at":"2026-09-08T07:04:00Z"},{"id":"$id-answer","role":"assistant","content":"$answer","citations":[],"sent_at":"2026-09-08T07:05:00Z"}]}"""

    private fun membersPath(familyId: String = FAMILY_ID) = "families/$familyId/members"
    private fun statusPath(familyId: String = FAMILY_ID) = "families/$familyId/assistant/status"
    private fun threadsPath(familyId: String = FAMILY_ID) = "families/$familyId/assistant/threads"
    private fun threadPath(id: String, familyId: String = FAMILY_ID) =
        "${threadsPath(familyId)}/$id"
    private fun streamPath(familyId: String = FAMILY_ID) =
        "families/$familyId/assistant/chat/stream"

    private fun historyReads(api: FakeApi) =
        api.requests.count { it == "GET ${threadsPath()}" }

    private fun assertOnlyGets(api: FakeApi) {
        val requests = api.requests.toList()
        assertTrue("Assistant fixture must remain GET-only: $requests", requests.all { it.startsWith("GET ") })
    }

    private fun assertOnlyGetsExcept(api: FakeApi, method: String, path: String) {
        val requests = api.requests.toList()
        assertTrue(
            "Assistant fixture permits only reads plus $method $path: $requests",
            requests.all { it.startsWith("GET ") || it == "$method $path" },
        )
    }

    private fun assertGone(vararg texts: String) {
        texts.forEach { text ->
            compose.onAllNodesWithText(text, substring = true, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    private fun await(gate: Gate) {
        compose.waitUntil(5_000) { gate.entered.isCompleted }
    }

    private fun gate(
        failure: Throwable? = null,
        nonCancellable: Boolean = false,
    ) = Gate(failure, nonCancellable).also { gates += it }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun httpRejection(code: Int) = HttpException(
        Response.error<String>(code, "{}".toResponseBody()),
    )

    private class Gate(
        private val failure: Throwable? = null,
        private val nonCancellable: Boolean = false,
    ) {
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
                failure?.let { throw it }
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
        const val THREAD_ID = "thread-a"
        const val THREAD_TITLE = "Cardiology follow-up"
        const val EXISTING_ANSWER = "Existing private cardiology answer."
        const val LOCAL_ANSWER = "Your recent records include the requested summary."
        const val UNSENT_DRAFT = "Unsent private draft"
        const val SENSITIVE_QUESTION = "Explain my private cardiology note"
        const val LATE_STREAM_TOKEN = "Late private answer must never return."
        const val TRUNCATED_ANSWER = "This partial answer must not be presented as complete."
        const val BLANK_ID_ANSWER = "This answer has no usable persisted thread identity."
        const val AUTH_ERROR_TITLE = "Could not load assistant"
        const val PULL_REFRESH_TAG = "dossier-pull-to-refresh"
        const val HISTORY_LOADING_BODY = "assistant-history-loading-body"
        const val HISTORY_LOADING_CARD = "assistant-history-loading-card"

        const val MEMBERS =
            """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]"""
        const val THREADS =
            """[{"id":"thread-a","title":"Cardiology follow-up","member_id":"mem-1","member_name":"Maya Ellison","message_count":2,"updated_at":"2026-09-08T07:05:00Z"}]"""
        const val NEW_THREAD_ROW =
            """{"id":"new-thread","title":"A fresh question","member_id":null,"member_name":null,"message_count":2,"updated_at":"2026-09-08T07:10:00Z"}"""
        const val LOCAL_STREAM =
            "data: {\"type\":\"token\",\"text\":\"Your recent records include the requested summary.\"}\n\ndata: {\"type\":\"done\",\"thread_id\":\"new-thread\",\"citations\":[]}\n\n"
        const val LATE_STREAM =
            "data: {\"type\":\"token\",\"text\":\"Late private answer must never return.\"}\n\ndata: {\"type\":\"done\",\"thread_id\":\"thread-a\",\"citations\":[]}\n\n"
        const val TOKEN_ONLY_STREAM =
            "data: {\"type\":\"token\",\"text\":\"This partial answer must not be presented as complete.\"}\n\n"
        const val BLANK_THREAD_ID_STREAM =
            "data: {\"type\":\"token\",\"text\":\"This answer has no usable persisted thread identity.\"}\n\ndata: {\"type\":\"done\",\"thread_id\":\"\",\"citations\":[]}\n\n"
    }
}
