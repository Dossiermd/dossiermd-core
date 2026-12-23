package com.dossiermd.ui

import android.os.Looper
import android.view.View
import android.view.ViewGroup
import androidx.compose.ui.platform.ViewRootForTest
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getAllSemanticsNodes
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithTag
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.ExplanationCreate
import com.dossiermd.data.ExplanationOut
import com.dossiermd.data.ExplanationOutState
import com.dossiermd.data.ExplanationReason
import com.dossiermd.data.ExplanationStatement
import com.dossiermd.data.ExplanationStatementSection
import com.dossiermd.data.SAVED_EXPLANATION_BANNER
import com.dossiermd.data.explanationReasonCopy
import com.dossiermd.data.SavedQuestionsPage
import com.dossiermd.data.SavedQuestionsUpdate
import com.dossiermd.data.SourceKind
import com.dossiermd.data.SourcePreviewOut
import com.dossiermd.data.SourceRef
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.RecordExplanationCache
import com.dossiermd.health.HealthConnectManager
import com.google.gson.Gson
import com.google.gson.JsonParser
import java.lang.reflect.Proxy
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import java.time.Duration
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The reader ("Understand this record") under a network that cannot answer — the offline read
 * rules applied to master's record-explanation code.
 *
 * Every explanation call is bounded, and its deadline reads as "could not reach DossierMD".
 * A failed read is an error with a retry — never "none", an empty list, a silently disabled
 *     action, or a claim that the record is gone.
 * A cancellation is never reported as a failure.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RecordExplanationReadStateTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val tmp = TemporaryFolder()

    private val fixture by lazy {
        JsonParser.parseString(requireNotNull(javaClass.classLoader?.getResource("record_explanations_v1.json")).readText()).asJsonObject
    }
    private fun case(index: Int) = fixture["cases"].asJsonArray[index].asJsonObject
    private val family = "20000000-0000-4000-8000-000000000001"
    private val member = "30000000-0000-4000-8000-000000000001"
    private val record = "10000000-0000-4000-8000-000000000001" // "Possible condition X", ready
    private val relatedRecord = "10000000-0000-4000-8000-000000000002" // "Amoxicillin", same person
    private val explanationId = "40000000-0000-4000-8000-000000000001"
    private val base = "families/$family/record-explanations"
    private val session get() = testSession(featureFlags = TEST_FEATURE_FLAGS + ("record_explanations" to true)).copy(activeFamilyId = family)
    private val readerSession = androidx.compose.runtime.mutableStateOf<com.dossiermd.data.Session?>(null)
    private val api = FakeApi()
    // Pinned as a literal: the twin of iOS `LoadState.timedOutMessage`.
    private val unreachable = "Couldn't reach DossierMD. Check your connection and try again."

    @Before fun online() = OfflineState.markOnline()
    @After fun stop() { OfflineState.markOnline(); api.stop() }

    private fun reachable() {
        api.on("$base/sources/record/$record", case(0)["source_preview"].toString())
        api.on("$base/$explanationId", case(0)["explanation"].toString())
        api.on("$base/capability", """{"available":true}""")
    }
    private fun open(repo: DossierMDRepository = api.repository()) = compose.renderScreen {
        RecordExplanation(repo, readerSession.value ?: session, SourceRef(record, SourceKind.record)) {}
    }
    private fun exactly(text: String) = compose.onAllNodesWithText(text, substring = false).fetchSemanticsNodes().size
    private fun awaitExactly(text: String) = compose.waitUntilShowing(10_000) { exactly(text) > 0 }

    @Test fun aFailedSavedQuestionsReadIsAnErrorWithRetryNotAnEmptyList() {
        reachable()
        api.on("$base/saved-questions", """{"detail":"down"}""", statusCode = 503)
        open()
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()
        compose.awaitText("Saved questions are unavailable")

        compose.onNodeWithText("No saved questions on this page.").assertDoesNotExist()
        awaitExactly("Try again")
    }

    @Test fun aFailedCapabilityReadIsAnErrorWithRetryNotASilentlyDisabledAction() {
        reachable()
        api.on("$base/capability", """{"detail":"down"}""", statusCode = 503)
        open()
        compose.awaitText("The record describes condition X")

        compose.awaitText("Couldn't check whether a plain-language explanation is available.")
        awaitExactly("Try again")
    }

    @Test fun aFailedOriginalCheckIsAnErrorWithRetryNotADenial() {
        reachable()
        open()
        compose.awaitText("The record describes condition X")
        api.on("$base/sources/record/$record", """{"detail":"down"}""", statusCode = 503)
        compose.onNodeWithText("Original").performScrollTo().performClick()

        // Master read the failed check as a denial: it closed the original and dropped the
        // explanation on screen, as if access had been withdrawn.
        awaitExactly("Try again")
        compose.onNodeWithText("Back to reader").assertExists()
        compose.onNodeWithText("The original fields are unavailable.").assertDoesNotExist()
        compose.awaitText(unreachable)
        compose.awaitText("Saved selected passages — not a current complete original")
        compose.awaitText("The record describes condition X")
    }

    @Test fun anUnreachableRecordReadsAsCouldNotReachNotAsUnavailable() {
        reachable()
        api.on("$base/sources/record/$record", """{"detail":"down"}""", statusCode = 503)
        open()

        compose.awaitText(unreachable)
        compose.onNodeWithText("This record is unavailable", substring = true).assertDoesNotExist()
        compose.onNodeWithText("This explanation is unavailable.").assertDoesNotExist()
    }

    @Test fun anUnreachableSavedQuestionsListAnswersFromTheSavedCopies() {
        reachable()
        api.on("$base/saved-questions", """{"detail":"down"}""", statusCode = 503)
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }.also { it.setActiveScope("user-1", family) }
        val base = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val first = base.result!!.statements.first()
        val saved = base.copy(id = "saved-questions-artifact", result = base.result.copy(
            statements = listOf(first) + (1..4).map { ExplanationStatement(first.evidence_ids, ExplanationStatementSection.questions, "Saved question $it?") },
            saved_question_indices = listOf(1),
        ))
        RecordExplanationCache(vault).put(vault.scopeStamp(), saved)
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(api.service(), TokenStore(ctx), HealthConnectManager(ctx), vault = vault))
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()

        compose.awaitText("Saved question 1?")
        compose.awaitText(SAVED_EXPLANATION_BANNER)
        compose.onNodeWithText("Saved questions are unavailable", substring = true).assertDoesNotExist()
    }

    @Test fun aWriteTheClientStoppedWaitingForIsUnconfirmedNotFailed() {
        reachable()
        val live = api.service()
        val timingOut = object : ApiService by live {
            override suspend fun deleteExplanation(familyId: String, id: String) { throw java.net.SocketTimeoutException("timeout") }
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(timingOut, TokenStore(ctx), HealthConnectManager(ctx)))
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Delete explanation").performScrollTo().performClick()

        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText("Couldn't delete this explanation.").assertDoesNotExist()
    }

    /** Only DossierMD's own answer withdraws the explanation on screen. A Save question the client
     *  stopped waiting for may well have landed: it replaced the explanation with "This explanation is
     *  unavailable." as if access had been revoked. Twin: iOS saveQuestion (`explanationAnswered`). */
    @Test fun aSaveQuestionTheClientStoppedWaitingForKeepsTheExplanationOnScreen() {
        reachable()
        val out = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val first = out.result!!.statements.first()
        api.on("$base/$explanationId", Gson().toJson(out.copy(result = out.result.copy(statements = listOf(first, ExplanationStatement(first.evidence_ids, ExplanationStatementSection.questions, "Ask about condition X?"))))))
        val live = api.service()
        val timingOut = object : ApiService by live {
            override suspend fun saveExplanationQuestions(familyId: String, id: String, body: SavedQuestionsUpdate): ExplanationOut = throw java.net.SocketTimeoutException("timeout")
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(timingOut, TokenStore(ctx), HealthConnectManager(ctx)))
        compose.awaitText("Ask about condition X?")
        compose.onNodeWithText("Save question").performScrollTo().performClick()

        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText("This explanation is unavailable.").assertDoesNotExist()
        compose.onNodeWithText("Ask about condition X?").assertExists()
    }

    /** The ready explanation with one appointment question (statement 1) to save. */
    private fun questionOut(): ExplanationOut {
        val out = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val first = out.result!!.statements.first()
        return out.copy(result = out.result.copy(statements = listOf(first, ExplanationStatement(first.evidence_ids, ExplanationStatementSection.questions, "Ask about condition X?"))))
    }

    /** The PUT landed (a 2xx); only the read that confirms it did not come back. That is not a failed
     *  save: the reader says it could not confirm it, keeps what is on screen, and asks for no
     *  second PUT. Retrying is harmless anyway — the PUT carries absolute indices. */
    @Test fun aSaveThatLandedButCouldNotBeConfirmedIsUnconfirmedNotCouldNotSave() {
        reachable()
        val out = questionOut()
        api.on("$base/$explanationId", Gson().toJson(out))
        api.onMethod("$base/$explanationId/saved-questions", "PUT", Gson().toJson(out.copy(result = out.result!!.copy(saved_question_indices = listOf(1)))))
        open()
        compose.awaitText("Ask about condition X?")
        api.on("$base/$explanationId", """{"detail":"bad gateway"}""", statusCode = 502)
        compose.onNodeWithText("Save question").performScrollTo().performClick()

        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText("Couldn't save this question", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Ask about condition X?").assertExists()
        assertEquals(1, api.requests.count { it == "PUT $base/$explanationId/saved-questions" })
    }

    /** A save that fails after DossierMD denied the record does not overwrite that line with
     *  "Couldn't save". Twin: iOS saveQuestion's `withdrawnSince`. */
    @Test fun aSaveThatFailsAfterTheReaderWasWithdrawnDoesNotOverwriteWhy() {
        failASaveAfter({ java.io.IOException("connection reset") }) {
            api.on("$base/sources/record/$record", """{"detail":"source_not_found"}""", statusCode = 404)
            compose.runOnIdle { RecordExplanationsRefresh.bump() }
            compose.awaitText("This record is unavailable. Try again.")
        }

        compose.onNodeWithText("Couldn't save this question", substring = true).assertDoesNotExist()
        compose.awaitText("This record is unavailable. Try again.")
    }

    /** A saved copy evicted meanwhile may be another record's: it clears the reader, but the save that
     *  timed out still says so. It said nothing. Twin: iOS saveQuestion. */
    @Test fun aSaveThatTimesOutAfterASavedCopyWasEvictedStillSaysUnconfirmed() {
        failASaveAfter({ java.net.SocketTimeoutException("timeout") }) { vault ->
            vault.explanationAuthorizationChanged()
            compose.awaitText("The saved explanation is no longer available")
        }

        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
    }

    /** Taps Save question, runs [meanwhile] while the PUT is in flight, then ends it with [failure]. */
    private fun failASaveAfter(failure: () -> Exception, meanwhile: (OfflineVault) -> Unit) {
        reachable()
        api.on("$base/$explanationId", Gson().toJson(questionOut()))
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }.also { it.setActiveScope("user-1", family) }
        val putting = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val live = api.service()
        val held = object : ApiService by live {
            override suspend fun saveExplanationQuestions(familyId: String, id: String, body: SavedQuestionsUpdate): ExplanationOut {
                putting.complete(Unit); release.await(); throw failure()
            }
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(held, TokenStore(ctx), HealthConnectManager(ctx), vault = vault))
        compose.awaitText("Ask about condition X?")
        compose.onNodeWithText("Save question").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { putting.isCompleted }

        meanwhile(vault)
        release.complete(Unit)
        compose.waitForIdle()
        Thread.sleep(300)
        compose.waitForIdle()
    }

    /** A poll or discovery DossierMD did not deny keeps the explanation on screen and says what went
     *  wrong; its own denial withdraws it. Both used to clear the reader on any failure. Twin: iOS
     *  poll and discover (`explanationDenied`). */
    @Test fun onlyADenialWithdrawsTheExplanationOnScreen() {
        reachable()
        open()
        compose.awaitText("The record describes condition X")
        val source = "$base/sources/record/$record"
        for ((path, body) in listOf("$base/$explanationId" to case(0)["explanation"].toString(), source to case(0)["source_preview"].toString())) {
            for ((status, line) in listOf(503 to unreachable, 429 to EXPLANATION_READ_FAILED)) {
                api.on(path, """{"detail":"later"}""", statusCode = status)
                compose.runOnIdle { RecordExplanationsRefresh.bump() }
                compose.awaitText(line)
                compose.onNodeWithText("The record describes condition X", substring = true).assertExists()
                api.on(path, body)
                compose.onNodeWithText("Reread").performScrollTo().performClick()
                compose.waitUntilShowing(10_000) { compose.countOf(line) == 0 && compose.countOf("Checking access") == 0 }
            }
        }
        api.on("$base/$explanationId", """{"detail":"excluded_from_processing"}""", statusCode = 422)
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.awaitText("This explanation is unavailable. Try again.")
        compose.onNodeWithText("The record describes condition X", substring = true).assertDoesNotExist()
    }

    /** An Original opened while its explanation is being written stays open: each poll tick closed it,
     *  because a queued explanation has no result. Twin: iOS accept. */
    @Test fun anOriginalOpenedWhileAnExplanationIsWrittenStaysOpenAcrossPollTicks() {
        reachable()
        api.on("$base/$explanationId", Gson().toJson(ExplanationOut(id = explanationId, state = ExplanationOutState.queued)))
        open()
        compose.awaitText("Queued")
        compose.onNodeWithText("Original").performScrollTo().performClick()
        compose.awaitText("Current record details")
        val reads = { api.requests.count { it == "GET $base/$explanationId" } }
        val before = reads()
        compose.waitUntilShowing(20_000) { reads() >= before + 2 }

        assertTrue("a poll tick closed the Original", originalOpen())

        // Its record changed, or may no longer be read: that does close it.
        api.on("$base/$explanationId", Gson().toJson(ExplanationOut(id = explanationId, state = ExplanationOutState.stale, reason = ExplanationReason.source_changed)))
        compose.waitUntilShowing(20_000) { !originalOpen() }
    }

    /** Dropping a related record while an explanation is being written does not stop the poll: it sat on
     *  "Queued" until Reread. Twin: iOS discover (`readVersion`). */
    @Test fun aRelatedRecordDroppedWhileAnExplanationIsWrittenDoesNotStopThePoll() {
        reachable()
        api.on("$base/$explanationId", Gson().toJson(ExplanationOut(id = explanationId, state = ExplanationOutState.queued)))
        api.on("families/$family/records", """[{"id":"$relatedRecord","member_id":"$member","record_type":"medication","title":"Amoxicillin"}]""")
        api.on("$base/sources/record/$relatedRecord", case(1)["source_preview"].toString())
        open()
        compose.awaitText("Queued")
        pick("Add related records", "Amoxicillin") { heldNodes("Remove context: Amoxicillin").isNotEmpty() }
        api.on("$base/sources/record/$relatedRecord", """{"detail":"source_not_found"}""", statusCode = 404)
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.awaitText("A related record is no longer available.")
        compose.waitUntilShowing(10_000) { compose.countOf("Checking access") == 0 }
        api.on("$base/$explanationId", case(0)["explanation"].toString())

        compose.waitUntilShowing(20_000) { compose.countOf("The record describes condition X") > 0 }
    }

    /** Explain after a failed explanation asks for a new one: without `refresh` the server answers with
     *  the same failed one. A first explanation is not a refresh. Twin: iOS generate ↔ web startCreate. */
    @Test fun explainingAgainAfterAFailedExplanationAsksForANewOne() {
        assertTrue(explainSendsRefresh(ExplanationOut(id = explanationId, state = ExplanationOutState.failed, reason = ExplanationReason.provider_unavailable)))
    }
    @Test fun aFirstExplanationIsNotARefresh() { assertFalse(explainSendsRefresh(null)) }
    private fun explainSendsRefresh(shown: ExplanationOut?): Boolean {
        reachable()
        if (shown != null) api.on("$base/$explanationId", Gson().toJson(shown))
        else api.on("$base/sources/record/$record", case(0)["source_preview"].asJsonObject.deepCopy().apply { add("latest_result_id", com.google.gson.JsonNull.INSTANCE) }.toString())
        api.onMethod(base, "POST", case(0)["explanation"].toString(), 201)
        open()
        // Explain is off until the capability read lands, and the failed explanation counts once it is on
        // screen: a request that was only sent proves neither.
        compose.waitUntilShowing(10_000) {
            compose.onAllNodes(hasText("Explain") and isEnabled()).fetchSemanticsNodes().isNotEmpty() &&
                (shown == null || compose.countOf(explanationReasonCopy(shown.reason)) > 0) && compose.countOf("Checking access") == 0
        }
        compose.onNodeWithText("Explain").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { "POST $base" in api.requests }
        return JsonParser.parseString(api.requestBodies.single { it.first == "POST" }.third).asJsonObject["refresh"].asBoolean
    }

    /** An eviction that overtakes a discovery, a poll read or a picked record makes it ask again. Each
     *  ended silently: an empty reader, a stopped poll, a pick that did nothing. Twin: iOS `askAgain`. */
    @Test fun aDiscoveryOvertakenByAnEvictionAsksAgain() {
        val reader = overtakenReader("source $record")
        reader.overtake()

        compose.awaitText("The record describes condition X")
    }
    @Test fun aPollOvertakenByAnEvictionAsksAgain() {
        val reader = overtakenReader("read $explanationId")
        reader.overtake()

        compose.awaitText("The record describes condition X")
    }
    @Test fun aPickedRecordOvertakenByAnEvictionIsStillAdded() {
        val reader = overtakenReader("source $relatedRecord")
        compose.awaitText("The record describes condition X")
        pick("Add related records", "Amoxicillin") { reader.asked.isCompleted }
        reader.overtake()

        compose.awaitText("Remove context: Amoxicillin")
        assertEquals(2, reader.asks.get())
    }
    /** A revocation is not asked past: the reader was withdrawn. */
    @Test fun aPickedRecordOvertakenByARevocationIsNotAskedAgain() {
        val reader = overtakenReader("source $relatedRecord")
        compose.awaitText("The record describes condition X")
        pick("Add related records", "Amoxicillin") { reader.asked.isCompleted }
        compose.runSessionIo { reader.cache.removeIds(reader.vault.scopeStamp(), listOf("another-explanation")) }
        compose.awaitText("The saved explanation is no longer available")
        reader.release.complete(Unit)
        repeat(20) { compose.waitForIdle(); Thread.sleep(50) }

        assertEquals(1, reader.asks.get())
        compose.onNodeWithText("Remove context:", substring = true).assertDoesNotExist()
    }

    private inner class OvertakenReader(val vault: OfflineVault, val other: ExplanationOut) {
        val cache = RecordExplanationCache(vault)
        val asks = java.util.concurrent.atomic.AtomicInteger()
        val asked = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        suspend fun hold() { if (asks.incrementAndGet() == 1) { asked.complete(Unit); release.await() } }
        /** Evicts an unrelated saved copy, which moves the fence without a notice, and lets the held call answer. */
        fun overtake() {
            compose.waitUntilShowing(10_000) { asked.isCompleted }
            compose.runSessionIo { cache.put(vault.scopeStamp(), other.copy(state = ExplanationOutState.failed, result = null)) }
            release.complete(Unit)
        }
    }
    /** Opens the reader over a vault holding an unrelated copy. The first call named [held] waits. */
    private fun overtakenReader(held: String): OvertakenReader {
        reachable()
        api.on("families/$family/records", """[{"id":"$relatedRecord","member_id":"$member","record_type":"medication","title":"Amoxicillin"}]""")
        api.on("$base/sources/record/$relatedRecord", case(1)["source_preview"].toString())
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }.also { it.setActiveScope("user-1", family) }
        val reader = OvertakenReader(vault, Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java).copy(id = "another-explanation"))
        compose.runSessionIo { reader.cache.put(vault.scopeStamp(), reader.other) }
        val live = api.service()
        val holding = object : ApiService by live {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut {
                if (held == "source $id") reader.hold()
                return live.explanationSource(familyId, kind, id)
            }
            override suspend fun explanation(familyId: String, id: String): ExplanationOut {
                if (held == "read $id") reader.hold()
                return live.explanation(familyId, id)
            }
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(holding, TokenStore(ctx), HealthConnectManager(ctx), vault = vault))
        return reader
    }

    /** A write says its own outcome whatever else moved meanwhile. Here the reader moved on to a
     *  saved explanation while a Remove saved question was in flight, and the PUT then timed out: it
     *  may have landed, so the reader says so. It used to say nothing, because the move changed the
     *  selection epoch. Only a withdrawal keeps its own line instead
     *  (aSaveThatFailsAfterTheReaderWasWithdrawnDoesNotOverwriteWhy). Twin: iOS saveQuestion. */
    @Test fun aSaveTheClientStoppedWaitingForAfterTheReaderMovedStillSaysUnconfirmed() {
        reachable()
        val ready = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val first = ready.result!!.statements.first()
        val saved = ready.copy(id = "saved-questions-artifact", result = ready.result.copy(
            statements = listOf(first) + (1..4).map { ExplanationStatement(first.evidence_ids, ExplanationStatementSection.questions, "Saved question $it?") },
            saved_question_indices = listOf(1),
        ))
        api.on("$base/saved-questions", Gson().toJson(SavedQuestionsPage(listOf(saved))))
        api.on("$base/saved-questions-artifact", Gson().toJson(saved))
        val putting = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val live = api.service()
        val held = object : ApiService by live {
            override suspend fun saveExplanationQuestions(familyId: String, id: String, body: SavedQuestionsUpdate): ExplanationOut {
                putting.complete(Unit); release.await(); throw java.net.SocketTimeoutException("timeout")
            }
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(held, TokenStore(ctx), HealthConnectManager(ctx)))
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()
        compose.awaitText("Saved question 1?")
        compose.onNodeWithText("Remove saved question").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { putting.isCompleted }
        compose.onNodeWithText("Open saved explanation").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { api.requests.any { it == "GET $base/saved-questions-artifact" } && compose.countOf("Checking access") == 0 }
        release.complete(Unit)

        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
    }

    /** A delete that lands after the reader moved on to another explanation leaves what the reader now
     *  shows. It used to drop the reading unconditionally and re-point at the deleted record's latest
     *  result, replacing the explanation the person had just opened. Twin: iOS Delete explanation's
     *  `expected == epoch` gate. */
    @Test fun aDeleteThatLandsAfterTheReaderMovedLeavesWhatItNowShows() {
        reachable()
        val ready = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val first = ready.result!!.statements.first()
        val saved = ready.copy(id = "saved-questions-artifact", result = ready.result.copy(
            statements = listOf(first) + (1..4).map { ExplanationStatement(first.evidence_ids, ExplanationStatementSection.questions, "Saved question $it?") },
            saved_question_indices = listOf(1),
        ))
        api.on("$base/saved-questions", Gson().toJson(SavedQuestionsPage(listOf(saved))))
        api.on("$base/saved-questions-artifact", Gson().toJson(saved))
        val deleting = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val live = api.service()
        val held = object : ApiService by live {
            override suspend fun deleteExplanation(familyId: String, id: String) { deleting.complete(Unit); release.await() }
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(held, TokenStore(ctx), HealthConnectManager(ctx)))
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Delete explanation").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { deleting.isCompleted }
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()
        compose.awaitText("Saved question 1?")
        compose.onNodeWithText("Open saved explanation").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { api.requests.any { it == "GET $base/saved-questions-artifact" } && compose.countOf("Checking access") == 0 }
        compose.awaitText("Saved question 1?")
        release.complete(Unit)
        compose.waitForIdle()
        Thread.sleep(300)
        compose.waitForIdle()

        compose.onNodeWithText("Saved question 1?").assertExists()
    }

    /** A poll tick that lands retires only a failed read's line. While an explanation generates the
     *  reader polls every 2 s, and a create the client stopped waiting for said
     *  UNCONFIRMED_WRITE_MESSAGE only until the next tick wiped it, unread. Twin: iOS
     *  RecordExplanationStatus.pollLanded. */
    @Test fun aPollTickKeepsAWritesUnconfirmedOutcome() {
        reachable()
        api.on("$base/$explanationId", Gson().toJson(ExplanationOut(id = explanationId, state = ExplanationOutState.queued)))
        val reads = { api.requests.count { it == "GET $base/$explanationId" } }
        val live = api.service()
        val timingOut = object : ApiService by live {
            override suspend fun createExplanation(familyId: String, body: ExplanationCreate): ExplanationOut = throw java.net.SocketTimeoutException("timeout")
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(timingOut, TokenStore(ctx), HealthConnectManager(ctx)))
        compose.awaitText("Queued")
        compose.onNodeWithText("View original text and details").performScrollTo().performClick()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        val before = reads()
        compose.waitUntilShowing(20_000) { reads() >= before + 2 }

        compose.onNodeWithText(UNCONFIRMED_WRITE_MESSAGE).assertExists()
    }

    /** Opens [opener]'s picker, picks [candidate], and waits until the picker has closed and [done]. */
    private fun pick(opener: String, candidate: String, done: () -> Boolean) {
        compose.onNodeWithText(opener).performScrollTo()
        compose.mainClock.autoAdvance = false
        try {
            compose.onNodeWithText(opener).performClick()
            heldUntil("the candidate $candidate") { heldNodes(candidate).isNotEmpty() }
            heldClick(candidate)
            heldUntil("the pick of $candidate") { heldNodes("Search loaded records").isEmpty() && done() }
        } finally { compose.mainClock.autoAdvance = true }
    }

    /** After DossierMD drops a related record, discovery carries on: it re-checks the earlier record
     *  and points the reader at the current result, read afresh. It used to stop at the next check,
     *  because the drop moved the very epoch discovery compared against, so the earlier record kept
     *  its stale snapshot and the reader was left on "This explanation is unavailable.". Twin: iOS
     *  discover (`expected = epoch` after a drop). */
    @Test fun aDroppedRelatedRecordDoesNotStopDiscovery() {
        val penicillin = "10000000-0000-4000-8000-000000000003"
        val plain = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val relatedSource = Gson().fromJson(case(1)["explanation"], ExplanationOut::class.java).result!!.sources.first()
        val block = relatedSource.blocks.first()
        val withRelated = plain.copy(result = plain.result!!.copy(sources = plain.result.sources + relatedSource, statements = listOf(ExplanationStatement(listOf(block.id), ExplanationStatementSection.summary, "Selected related context."))))
        reachable()
        api.on("families/$family/records", """[{"id":"$relatedRecord","member_id":"$member","record_type":"medication","title":"Amoxicillin"},{"id":"$penicillin","member_id":"$member","record_type":"allergy","title":"Penicillin"}]""")
        api.on("$base/sources/record/$relatedRecord", case(1)["source_preview"].toString())
        api.on("$base/sources/record/$penicillin", case(2)["source_preview"].toString())
        val gone = java.util.concurrent.atomic.AtomicBoolean(false)
        val dropped = java.util.concurrent.atomic.AtomicBoolean(false)
        val live = api.service()
        val checks = object : ApiService by live {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut {
                if (id == relatedRecord && gone.get()) {
                    dropped.set(true)
                    throw retrofit2.HttpException(retrofit2.Response.error<Any>(404, """{"detail":"source_not_found"}""".toResponseBody("application/json".toMediaType())))
                }
                return live.explanationSource(familyId, kind, id)
            }
            // The current result no longer uses the dropped record once DossierMD has said it is gone.
            override suspend fun explanation(familyId: String, id: String): ExplanationOut = if (dropped.get()) plain else withRelated
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(checks, TokenStore(ctx), HealthConnectManager(ctx)))
        compose.awaitText("Selected related context.")
        pick("Add related records", "Amoxicillin") { heldNodes("Remove context: Amoxicillin").isNotEmpty() }
        pick("Compare with an earlier record", "Penicillin") { heldNodes("Earlier: Penicillin").isNotEmpty() }
        val renamed = JsonParser.parseString(case(2)["source_preview"].toString()).asJsonObject.apply { getAsJsonObject("source").addProperty("title", "Penicillin allergy") }
        api.on("$base/sources/record/$penicillin", renamed.toString())
        gone.set(true)
        compose.onNodeWithText("Reread").performScrollTo().performClick()

        compose.awaitText("A related record is no longer available.")
        compose.awaitText("Earlier: Penicillin allergy")
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Remove context:", substring = true).assertDoesNotExist()
    }

    /** The related-records picker names a renamed document by its custom name, never its file
     *  name. Held clock, like the other picker tests: its loading row never lets compose idle. */
    @Test fun relatedDocumentPickerUsesCustomNames() {
        reachable()
        api.on("families/$family/documents", """[{"id":"doc-1","member_id":"$member","filename":"opaque.pdf","display_name":"Sleep test results","content_type":"application/pdf","document_type":"sleep_study","linked_record_ids":[],"tags":[],"exclude_from_processing":false}]""")
            .on("families/$family/records", "[]")
            .on("families/$family/lab-panels", "[]")
            .on("families/$family/supplements", "[]")
        open()
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Add related records").performScrollTo()
        compose.mainClock.autoAdvance = false
        try {
            compose.onNodeWithText("Add related records").performClick()
            heldUntil("the renamed document") { heldNodes("Sleep test results").isNotEmpty() }
            assertTrue(heldNodes("opaque.pdf").isEmpty())
        } finally { compose.mainClock.autoAdvance = true }
    }

    /** Comparison and related selectors have the same ordinary document authority as Originals. */
    @Test fun earlierDocumentComparisonChecksCurrentAvailability() {
        reachable()
        api.on("families/$family/documents", """[{"id":"doc-1","member_id":"$member","filename":"opaque.pdf","display_name":"Optional earlier report","content_type":"application/pdf","document_type":"lab","document_date":"2020-01-01","linked_record_ids":[],"tags":[],"exclude_from_processing":false}]""")
            .on("families/$family/records", "[]").on("families/$family/lab-panels", "[]")
            .on("families/$family/supplements", "[]")
        val ready = session
        readerSession.value = ready
        open()
        compose.awaitText("The record describes condition X")
        val states = listOf(
            ready.copy(flagResolution = com.dossiermd.data.FlagResolution.PENDING),
            ready.copy(flagResolution = com.dossiermd.data.FlagResolution.ERROR),
            ready.copy(featureFlags = ready.featureFlags + ("documents" to false)),
            ready.copy(me = ready.me.copy(hidden_features = listOf("documents"))),
            ready,
        )
        for ((index, supplied) in states.withIndex()) {
            compose.runOnIdle { readerSession.value = supplied }
            compose.waitForIdle()
            if (index < 2) {
                assertEquals(0, api.requests.count { it == "GET families/$family/documents" })
                compose.onAllNodesWithText("Optional earlier report").fetchSemanticsNodes().also { assertTrue(it.isEmpty()) }
                continue
            }
            compose.awaitText("The record describes condition X")
            compose.onNodeWithText("Compare with an earlier record").performScrollTo()
            compose.mainClock.autoAdvance = false
            try {
                compose.onNodeWithText("Compare with an earlier record").performClick()
                heldUntil("the earlier-record selector") { heldNodes("Search loaded records").isNotEmpty() }
                if (index == 4) heldUntil("the permitted earlier report") { heldNodes("Optional earlier report").isNotEmpty() }
                else {
                    assertEquals(0, api.requests.count { it == "GET families/$family/documents" })
                    assertEquals(0, heldNodes("Optional earlier report").size)
                }
                heldClick("Close")
                heldUntil("the selector to close") { heldNodes("Search loaded records").isEmpty() }
            } finally { compose.mainClock.autoAdvance = true }
        }
        assertEquals(1, api.requests.count { it == "GET families/$family/documents" })
    }

    @Test fun primaryDocumentAndLabDiscoveryWaitForCurrentAvailability() {
        val selectedCase = androidx.compose.runtime.mutableStateOf(11)
        val supplied = androidx.compose.runtime.mutableStateOf(session.copy(flagResolution = com.dossiermd.data.FlagResolution.PENDING))
        val repo = api.repository()
        for (index in listOf(11, 12)) {
            val item = case(index)["source_preview"].asJsonObject
            val ref = Gson().fromJson(item["source"].asJsonObject["source"], SourceRef::class.java)
            api.on("$base/sources/${ref.kind}/${ref.id}", item.toString())
        }
        compose.renderScreen {
            val item = case(selectedCase.value)["source_preview"].asJsonObject
            val ref = Gson().fromJson(item["source"].asJsonObject["source"], SourceRef::class.java)
            androidx.compose.runtime.key(selectedCase.value, supplied.value) { RecordExplanation(repo, supplied.value, ref) {} }
        }
        for ((index, flag) in listOf(11 to "documents", 12 to "labs")) {
            val item = case(index)["source_preview"].asJsonObject
            val ref = Gson().fromJson(item["source"].asJsonObject["source"], SourceRef::class.java)
            val path = "GET $base/sources/${ref.kind}/${ref.id}"
            val ready = session
            val states = listOf(ready.copy(flagResolution = com.dossiermd.data.FlagResolution.PENDING),
                ready.copy(flagResolution = com.dossiermd.data.FlagResolution.ERROR),
                ready.copy(featureFlags = ready.featureFlags + (flag to false)),
                ready.copy(me = ready.me.copy(hidden_features = listOf(flag))),
                ready.copy(featureFlags = ready.featureFlags + ("record_explanations" to false)),
                ready.copy(me = ready.me.copy(hidden_features = listOf("record_explanations"))), ready)
            for ((stateIndex, state) in states.withIndex()) {
                compose.runOnIdle { selectedCase.value = index; supplied.value = state }
                compose.waitForIdle()
                if (stateIndex < states.lastIndex) assertEquals(0, api.requests.count { it == path })
                else compose.waitUntilShowing(10_000) { api.requests.count { it == path } == 1 }
            }
        }
    }

    @Test fun heldPrimaryDiscoveryCannotPublishAfterLabsOffAndReenable() {
        val item = case(12)["source_preview"].asJsonObject
        val ref = Gson().fromJson(item["source"].asJsonObject["source"], SourceRef::class.java)
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val calls = java.util.concurrent.atomic.AtomicInteger()
        val path = "$base/sources/${ref.kind}/${ref.id}"
        api.onMethodResponse(path, "GET") {
            val first = calls.incrementAndGet() == 1
            if (first) { entered.countDown(); release.await(10, java.util.concurrent.TimeUnit.SECONDS) }
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                .setBody(item.toString().replace("Lipid panel", if (first) "Retired primary snapshot" else "Current primary snapshot"))
        }
        readerSession.value = session
        val repo = api.repository()
        compose.renderScreen { RecordExplanation(repo, readerSession.value!!, ref) {} }
        try {
            compose.waitUntilShowing(10_000) { entered.count == 0L }
            compose.runOnIdle { readerSession.value = session.copy(featureFlags = session.featureFlags + ("labs" to false)) }
            compose.waitForIdle()
            compose.runOnIdle { readerSession.value = session }
            compose.awaitText("Current primary snapshot")
            release.countDown()
            compose.waitForIdle()
            assertTrue(compose.onAllNodesWithText("Retired primary snapshot").fetchSemanticsNodes().isEmpty())
        } finally { release.countDown() }
    }

    @Test fun retainedPrimaryGenerateCannotReviveAfterLabsOffAndReenable() {
        val item = case(12)["source_preview"].asJsonObject
        val ref = Gson().fromJson(item["source"].asJsonObject["source"], SourceRef::class.java)
        api.on("$base/sources/${ref.kind}/${ref.id}", item.toString())
            .onMethod(base, "POST", case(12)["explanation"].toString(), 201)
            .on("$base/${case(12)["explanation"].asJsonObject["id"].asString}", case(12)["explanation"].toString())
        readerSession.value = session
        val repo = api.repository()
        compose.renderScreen { RecordExplanation(repo, readerSession.value!!, ref) {} }
        compose.awaitText("Lipid panel")
        compose.onNodeWithText("View original text and details").performScrollTo()
        val old = compose.onNodeWithText("View original text and details").fetchSemanticsNode().retainedOnClick()
        compose.runOnIdle { readerSession.value = session.copy(featureFlags = session.featureFlags + ("labs" to false)) }
        compose.waitForIdle()
        compose.runOnIdle { readerSession.value = session }
        compose.awaitText("View original text and details")
        compose.runOnIdle { old.invoke() }
        compose.waitForIdle()
        assertEquals(0, api.requests.count { it == "POST $base" })
        compose.onNodeWithText("View original text and details").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { api.requests.count { it == "POST $base" } == 1 }
    }

    @Test fun heldPrimaryExplanationCannotPublishAfterLabsOffAndReenable() {
        val item = case(12)["source_preview"].asJsonObject.deepCopy()
        val out = case(12)["explanation"].asJsonObject
        val id = out["id"].asString
        item.addProperty("latest_result_id", id)
        val ref = Gson().fromJson(item["source"].asJsonObject["source"], SourceRef::class.java)
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val calls = java.util.concurrent.atomic.AtomicInteger()
        api.on("$base/sources/${ref.kind}/${ref.id}", item.toString())
            .onMethodResponse("$base/$id", "GET") {
                val first = calls.incrementAndGet() == 1
                if (first) { entered.countDown(); release.await(10, java.util.concurrent.TimeUnit.SECONDS) }
                okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
                    .setBody(out.toString().replace("Lipid panel", if (first) "Retired explanation" else "Current explanation"))
            }
        readerSession.value = session
        val repo = api.repository()
        compose.renderScreen { RecordExplanation(repo, readerSession.value!!, ref) {} }
        try {
            compose.waitUntilShowing(10_000) { entered.count == 0L }
            compose.runOnIdle { readerSession.value = session.copy(featureFlags = session.featureFlags + ("labs" to false)) }
            compose.waitForIdle()
            compose.runOnIdle { readerSession.value = session }
            compose.awaitText("Current explanation")
            release.countDown()
            compose.waitForIdle()
            assertTrue(compose.onAllNodesWithText("Retired explanation").fetchSemanticsNodes().isEmpty())
        } finally { release.countDown() }
    }

    @Test fun unavailablePrimaryUsesOnlyAuthorizedSavedCopyWithoutLiveSourceRequest() {
        val out = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }.also { it.setActiveScope("user-1", family) }
        compose.runSessionIo { RecordExplanationCache(vault).put(vault.scopeStamp(), out) }
        val ctx = RuntimeEnvironment.getApplication()
        val repo = DossierMDRepository(api.service(), TokenStore(ctx), HealthConnectManager(ctx), vault = vault)
        readerSession.value = session.copy(flagResolution = com.dossiermd.data.FlagResolution.ERROR, featureFlagsLive = false)
        open(repo)
        compose.awaitText("The record describes condition X")
        compose.awaitText(SAVED_EXPLANATION_BANNER)
        assertEquals(0, api.requests.count { it == "GET $base/sources/record/$record" })
        assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    /** The picker's Try again retries exactly the read that failed: after a failed "Load more
     *  records" it asks for that next page again. It asked for page one, which answered, and the
     *  failure line went away with the next page still unread. Twin: iOS candidatePicker. */
    @Test fun thePickersTryAgainRetriesTheNextPageThatFailed() {
        reachable()
        api.on("families/$family/records", (1..50).joinToString(",", "[", "]") { """{"id":"r-$it","member_id":"$member","record_type":"note","title":"Record $it"}""" })
        fun offsets() = api.requestUrls.filter { "/families/$family/records" in it }.map { Regex("[?&]offset=(\\d+)").find(it)?.groupValues?.get(1) }
        open()
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Add related records").performScrollTo()
        compose.mainClock.autoAdvance = false
        try {
            compose.onNodeWithText("Add related records").performClick()
            heldUntil("the first page") { heldNodes("Load more records").isNotEmpty() }
            api.on("families/$family/records", """{"detail":"down"}""", statusCode = 503)
            heldClick("Load more records")
            heldUntil("the next page to fail") { heldNodes("Couldn't load related records.").isNotEmpty() }
            val asked = offsets().size
            heldClick("Try again")
            heldUntil("the retry") { offsets().size > asked && heldNodes("Couldn't load related records.").isNotEmpty() }

            assertEquals(listOf("0", "50", "50"), offsets())
        } finally { compose.mainClock.autoAdvance = true }
    }

    /** Anything that withdraws the reader's content while Saved appointment questions is open (the
     *  vault sweep's revocation, a delete, a scope change) must not leave that view saying there are
     *  none: nothing was read. It returns to the record, where the Reread its error line names is. */
    @Test fun aWithdrawalWhileSavedQuestionsAreOpenIsNotNoSavedQuestions() {
        reachable()
        val ready = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val first = ready.result!!.statements.first()
        val saved = ready.copy(id = "saved-questions-artifact", result = ready.result.copy(
            statements = listOf(first) + (1..4).map { ExplanationStatement(first.evidence_ids, ExplanationStatementSection.questions, "Saved question $it?") },
            saved_question_indices = listOf(1),
        ))
        api.on("$base/saved-questions", Gson().toJson(SavedQuestionsPage(listOf(saved))))
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }.also { it.setActiveScope("user-1", family) }
        open(api.repository(vault))
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()
        compose.awaitText("Saved question 1?")

        vault.explanationAuthorizationChanged()
        compose.awaitText("The saved explanation is no longer available")

        compose.onNodeWithText("No saved questions on this page.").assertDoesNotExist()
        compose.onNodeWithText("Saved question 1?").assertDoesNotExist()
        compose.onNodeWithText("Reread").assertExists()
    }

    /** Raised by the related source's re-check in [openRelatedOriginal]; null answers from [api]. */
    @Volatile private var relatedCheckFailure: retrofit2.HttpException? = null

    /** The ready explanation citing a RELATED source (Amoxicillin), whose Original is opened from the
     *  citation. Only the Original re-checks that source: discovery of the primary is unaffected. */
    private fun openRelatedOriginal(): String {
        val out = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val relatedSource = Gson().fromJson(case(1)["explanation"], ExplanationOut::class.java).result!!.sources.first()
        val block = relatedSource.blocks.first()
        val result = out.result!!.copy(sources = out.result.sources + relatedSource, statements = listOf(ExplanationStatement(listOf(block.id), ExplanationStatementSection.summary, "Selected related context.")))
        reachable()
        api.on("$base/$explanationId", Gson().toJson(out.copy(result = result)))
        api.on("$base/sources/record/$relatedRecord", case(1)["source_preview"].toString())
        val live = api.service()
        val checks = object : ApiService by live {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut {
                if (id == relatedRecord) relatedCheckFailure?.let { throw it }
                return live.explanationSource(familyId, kind, id)
            }
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(checks, TokenStore(ctx), HealthConnectManager(ctx)))
        compose.awaitText("Selected related context.")
        compose.onAllNodesWithContentDescription("View source ${explanationEvidenceNumbers(result)[block.id]} for ${block.label}").onFirst().performScrollTo().performClick()
        compose.awaitText("Open original")
        compose.onNodeWithText("Open original").performClick()
        compose.awaitText("Current record details")
        return block.text
    }
    /** "Back to citation" puts keyboard/TalkBack focus back on the citation that opened the sheet.
     *  Pins the reader's shared requester registry (ExplanationCitations): a requester remembered
     *  per citation but not registered in that map leaves nothing to focus, and this times out. */
    @Test fun rvBackToCitationReturnsFocusToTheCitation() {
        val out = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val relatedSource = Gson().fromJson(case(1)["explanation"], ExplanationOut::class.java).result!!.sources.first()
        val block = relatedSource.blocks.first()
        val result = out.result!!.copy(sources = out.result.sources + relatedSource, statements = listOf(ExplanationStatement(listOf(block.id), ExplanationStatementSection.summary, "Selected related context.")))
        reachable()
        api.on("$base/$explanationId", Gson().toJson(out.copy(result = result)))
        api.on("$base/sources/record/$relatedRecord", case(1)["source_preview"].toString())
        open()
        compose.awaitText("Selected related context.")
        val cd = "View source ${explanationEvidenceNumbers(result)[block.id]} for ${block.label}"
        fun focused() = compose.onAllNodesWithContentDescription(cd).fetchSemanticsNodes().any { it.config.getOrNull(SemanticsProperties.Focused) == true }
        assertFalse("citation focused before the sheet opened", focused())
        compose.onAllNodesWithContentDescription(cd).onFirst().performScrollTo().performClick()
        compose.awaitText("Back to citation")
        compose.onNodeWithText("Back to citation").performClick()
        compose.waitUntilShowing(10_000) { focused() }
    }
    private fun originalOpen() = compose.onAllNodesWithTag("record-original").fetchSemanticsNodes().isNotEmpty()

    /** CI's copy of the device pin RecordExplanationInstrumentedTest.relatedOpenOriginalWithdrawsAfter…:
     *  DossierMD's own not-found — JSON, as every answer of its is — withdraws an open Original. (The
     *  device fixture used to model it as a bare 404, which is no longer a denial: this test with that
     *  fixture timed out with the Original still open.) */
    @Test fun anOpenRelatedOriginalWithdrawsWhenDossierMDSaysTheSourceIsGone() {
        openRelatedOriginal()
        api.on("$base/sources/record/$relatedRecord", """{"detail":"source_not_found"}""", statusCode = 404)
        compose.runOnIdle { RecordExplanationsRefresh.bump() }

        compose.waitUntilShowing(10_000) { !originalOpen() }
        compose.onNodeWithText("Current record details").assertDoesNotExist()
    }

    /** A proxy's HTML 404 is a check that could not ask: the Original stays open, says it could
     *  not reach DossierMD, shows the saved passages for what they are, and Try again re-checks. */
    @Test fun anOpenRelatedOriginalStaysOpenOnAProxysNotFoundWithTheSavedPassagesAndARetry() {
        val saved = openRelatedOriginal()
        relatedCheckFailure = retrofit2.HttpException(retrofit2.Response.error<Any>(404, "<html>Not Found</html>".toResponseBody("text/html".toMediaType())))
        compose.runOnIdle { RecordExplanationsRefresh.bump() }

        compose.awaitText(unreachable)
        compose.awaitText("Saved selected passages — not a current complete original")
        assertTrue("the Original was withdrawn", originalOpen())
        compose.onNodeWithText("Current record details").assertDoesNotExist()
        compose.onNode(hasText(saved) and hasAnyAncestor(hasTestTag("record-original"))).assertExists()

        relatedCheckFailure = null
        compose.onNode(hasText("Try again") and hasAnyAncestor(hasTestTag("record-original"))).performClick()
        compose.awaitText("Current record details")
        compose.onNodeWithText(unreachable).assertDoesNotExist()
    }

    /** Reading an unusable explanation evicts its saved copy and moves the fence without a revocation
     *  notice, so nothing re-keys the Original's check: it stayed on "Checking original access…" until
     *  Reread. It asks again. Twin: iOS ExplanationOriginal's `explanationCancelled` branch. */
    @Test fun anOriginalCheckOvertakenByAnEvictionAsksAgainWithoutReread() {
        reachable()
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }.also { it.setActiveScope("user-1", family) }
        val other = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java).copy(id = "another-explanation")
        val cache = RecordExplanationCache(vault)
        compose.runSessionIo { cache.put(vault.scopeStamp(), other) }
        val hold = java.util.concurrent.atomic.AtomicBoolean(false)
        val asked = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val live = api.service()
        val held = object : ApiService by live {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut {
                if (hold.getAndSet(false)) { asked.complete(Unit); release.await() }
                return live.explanationSource(familyId, kind, id)
            }
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(held, TokenStore(ctx), HealthConnectManager(ctx), vault = vault))
        compose.awaitText("The record describes condition X")
        hold.set(true)
        compose.onNodeWithText("Original").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { asked.isCompleted }
        compose.awaitText("Checking original access…")

        compose.runSessionIo { cache.put(vault.scopeStamp(), other.copy(state = ExplanationOutState.failed, result = null)) }
        release.complete(Unit)

        compose.awaitText("Current record details")
        compose.onNodeWithText("Checking original access…").assertDoesNotExist()
    }

    /** A proxy's HTML 404 is not DossierMD's answer: neither the record nor the explanation is
     *  "unavailable". */
    @Test fun aProxysNotFoundDuringDiscoveryReadsAsCouldNotReachNotAsUnavailable() {
        reachable()
        val live = api.service()
        val misrouted = object : ApiService by live {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut = throw proxyNotFound()
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(misrouted, TokenStore(ctx), HealthConnectManager(ctx)))

        compose.awaitText(unreachable)
        compose.onNodeWithText("This record is unavailable", substring = true).assertDoesNotExist()
        compose.onNodeWithText("This explanation is unavailable", substring = true).assertDoesNotExist()
    }

    @Test fun aProxysNotFoundReadingTheExplanationReadsAsCouldNotReachNotAsUnavailable() {
        reachable()
        val live = api.service()
        val misrouted = object : ApiService by live {
            override suspend fun explanation(familyId: String, id: String): ExplanationOut = throw proxyNotFound()
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(misrouted, TokenStore(ctx), HealthConnectManager(ctx)))

        compose.awaitText(unreachable)
        compose.onNodeWithText("This explanation is unavailable", substring = true).assertDoesNotExist()
    }

    /** A fault on the phone itself, or an answer it can't read, blames neither the record nor the connection. */
    @Test fun aReadThatFailedOnThePhoneBlamesNeitherTheRecordNorTheConnection() {
        reachable()
        val live = api.service()
        val broken = object : ApiService by live {
            override suspend fun explanation(familyId: String, id: String): ExplanationOut = throw java.io.IOException("No space left on device")
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(broken, TokenStore(ctx), HealthConnectManager(ctx)))

        compose.awaitText("Couldn't load this. Try again.")
        compose.onNodeWithText(unreachable).assertDoesNotExist()
        compose.onNodeWithText("This explanation is unavailable", substring = true).assertDoesNotExist()
    }

    /** DossierMD's own not-found still says so. */
    @Test fun dossierMDsOwnNotFoundDuringDiscoveryStillReadsAsUnavailable() {
        reachable()
        api.on("$base/sources/record/$record", """{"detail":"source_not_found"}""", statusCode = 404)
        open()

        compose.awaitText("This record is unavailable. Try again.")
        compose.onNodeWithText(unreachable).assertDoesNotExist()
    }

    private fun proxyNotFound() = retrofit2.HttpException(retrofit2.Response.error<Any>(404, "<html>Not Found</html>".toResponseBody("text/html".toMediaType())))

    /** A vault holding this record's explanation, an unrelated one, and a saved comparison. */
    private fun savedWithComparison(): Triple<OfflineVault, ExplanationOut, ExplanationOut> {
        val normal = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        // The vector's own primary record, renamed to the one this reader opens.
        val vector = JsonParser.parseString(requireNotNull(javaClass.classLoader?.getResource("record_comparison_conformance_v1.json")).readText()
            .replace("10000000-0000-4000-8000-000000000201", record)).asJsonObject["cases"].asJsonArray[1].asJsonObject
        val sources = Gson().fromJson(vector["sources"], Array<com.dossiermd.data.SourceSnapshot>::class.java).toList()
        val comparison = normal.copy(id = "saved-comparison", state = ExplanationOutState.basic, result = normal.result!!.copy(
            mode = com.dossiermd.data.ExplanationResultMode.basic, statements = emptyList(), terms = emptyList(), saved_question_indices = emptyList(),
            sources = sources, comparison = Gson().fromJson(vector["expected"], com.dossiermd.data.RecordComparison::class.java)))
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }.also { it.setActiveScope("user-1", family) }
        compose.runSessionIo { RecordExplanationCache(vault).let { it.put(vault.scopeStamp(), normal); it.put(vault.scopeStamp(), normal.copy(id = "another-explanation")); it.put(vault.scopeStamp(), comparison) } }
        return Triple(vault, normal, comparison)
    }

    /** A saved comparison opened offline that DossierMD did not refuse says it could not reach
     *  DossierMD and offers a retry; the explanation on screen stays. It said "This saved comparison is
     *  unavailable." with no way to try again. */
    @Test fun aSavedComparisonThatCouldNotBeOpenedOfflineOffersARetry() {
        val (vault, normal, comparison) = savedWithComparison()
        val misrouted = java.util.concurrent.atomic.AtomicBoolean(true)
        val live = api.service()
        val holding = java.util.concurrent.atomic.AtomicBoolean(false)
        val asked = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val offlineApi = object : ApiService by live {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut = throw java.net.ConnectException("offline")
            override suspend fun explanation(familyId: String, id: String): ExplanationOut {
                if (holding.getAndSet(false)) { asked.complete(Unit); release.await() }
                if (id == comparison.id && misrouted.get()) throw proxyNotFound() else throw java.net.ConnectException("offline")
            }
        }
        OfflineState.markOffline(null)
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(offlineApi, TokenStore(ctx), HealthConnectManager(ctx), vault = vault))
        compose.awaitText("The record describes condition X")
        compose.awaitText("View saved comparison")
        compose.onNodeWithText("View saved comparison").performScrollTo().performClick()

        compose.awaitText(unreachable)
        compose.onNodeWithText("This saved comparison is unavailable.").assertDoesNotExist()
        compose.onNodeWithText("The record describes condition X", substring = true).assertExists()

        // The retry survives an eviction that overtakes it: it asks again instead of doing nothing.
        misrouted.set(false)
        holding.set(true)
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { asked.isCompleted }
        compose.runSessionIo { RecordExplanationCache(vault).put(vault.scopeStamp(), normal.copy(id = "another-explanation", state = ExplanationOutState.failed, result = null)) }
        release.complete(Unit)
        compose.waitUntilShowing(10_000) { compose.countOf("The record describes condition X") == 0 }
        compose.onNodeWithText(unreachable).assertDoesNotExist()
    }

    /** Two quick taps: the first one's late failure says nothing over the comparison the second opened. */
    @Test fun aSupersededComparisonOpenDoesNotReportItsFailureOverTheOneThatOpened() {
        val (vault, _, comparison) = savedWithComparison()
        val asks = java.util.concurrent.atomic.AtomicInteger()
        val release = CompletableDeferred<Unit>()
        val finished = CompletableDeferred<Unit>()
        val live = api.service()
        val offlineApi = object : ApiService by live {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut = throw java.net.ConnectException("offline")
            override suspend fun explanation(familyId: String, id: String): ExplanationOut {
                if (id == comparison.id && asks.incrementAndGet() == 1) { release.await(); finished.complete(Unit); throw proxyNotFound() }
                throw java.net.ConnectException("offline")
            }
        }
        OfflineState.markOffline(null)
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(offlineApi, TokenStore(ctx), HealthConnectManager(ctx), vault = vault))
        compose.awaitText("The record describes condition X")
        compose.awaitText("View saved comparison")
        compose.onNodeWithText("View saved comparison").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { asks.get() == 1 }
        compose.onNodeWithText("View saved comparison").performClick()
        compose.waitUntilShowing(10_000) { compose.countOf("The record describes condition X") == 0 }
        release.complete(Unit)
        compose.waitUntilShowing(10_000) { finished.isCompleted }
        compose.waitForIdle()
        Thread.sleep(300)
        compose.waitForIdle()

        compose.onNodeWithText(unreachable).assertDoesNotExist()
    }

    /** A discovery that starts while a saved comparison is opening does not throw its answer away. */
    @Test fun aDiscoveryMeanwhileDoesNotDropAComparisonThatOpened() {
        openComparisonAcrossADiscovery { java.net.ConnectException("offline") }

        compose.waitUntilShowing(10_000) { compose.countOf("The record describes condition X") == 0 }
    }

    /** Nor does it silence one that failed. */
    @Test fun aDiscoveryMeanwhileDoesNotSilenceAComparisonThatFailed() {
        openComparisonAcrossADiscovery { proxyNotFound() }

        compose.awaitText(unreachable)
        compose.onNodeWithText("Try again").assertExists()
        compose.onNodeWithText("The record describes condition X", substring = true).assertExists()
    }

    /** Opens the saved comparison offline and ends its request with [failure] only after another
     *  discovery has run. */
    private fun openComparisonAcrossADiscovery(failure: () -> Exception) {
        val (vault, _, comparison) = savedWithComparison()
        val asked = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val discoveries = java.util.concurrent.atomic.AtomicInteger()
        val live = api.service()
        val offlineApi = object : ApiService by live {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut {
                discoveries.incrementAndGet(); throw java.net.ConnectException("offline")
            }
            override suspend fun explanation(familyId: String, id: String): ExplanationOut {
                if (id == comparison.id) { asked.complete(Unit); release.await(); throw failure() }
                throw java.net.ConnectException("offline")
            }
        }
        OfflineState.markOffline(null)
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(offlineApi, TokenStore(ctx), HealthConnectManager(ctx), vault = vault))
        compose.awaitText("The record describes condition X")
        compose.awaitText("View saved comparison")
        compose.onNodeWithText("View saved comparison").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { asked.isCompleted }
        val before = discoveries.get()
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.waitUntilShowing(10_000) { discoveries.get() > before && compose.countOf("Checking access") == 0 }
        compose.awaitText("The record describes condition X")
        release.complete(Unit)
    }

    /** A revocation while a saved comparison is opening ends it: no second request, only the
     *  withdrawal's own line. */
    @Test fun aRevocationWhileAComparisonOpensIsNotAskedPast() {
        val (vault, _, comparison) = savedWithComparison()
        val asks = java.util.concurrent.atomic.AtomicInteger()
        val release = CompletableDeferred<Unit>()
        val live = api.service()
        val offlineApi = object : ApiService by live {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut = throw java.net.ConnectException("offline")
            override suspend fun explanation(familyId: String, id: String): ExplanationOut {
                if (id == comparison.id) { asks.incrementAndGet(); release.await() }
                throw java.net.ConnectException("offline")
            }
        }
        OfflineState.markOffline(null)
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(offlineApi, TokenStore(ctx), HealthConnectManager(ctx), vault = vault))
        compose.awaitText("The record describes condition X")
        compose.awaitText("View saved comparison")
        compose.onNodeWithText("View saved comparison").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { asks.get() == 1 }
        compose.runSessionIo { RecordExplanationCache(vault).removeIds(vault.scopeStamp(), listOf(comparison.id)) }
        compose.awaitText("The saved explanation is no longer available")
        release.complete(Unit)
        // A repeat would hop between the disk and main threads a few times before it asks.
        repeat(20) { compose.waitForIdle(); Thread.sleep(50) }

        assertEquals(1, asks.get())
        compose.onNodeWithText(unreachable).assertDoesNotExist()
    }

    @Test fun retainedOriginalRetryCannotRestartReadsAfterExplanationOffAndReenable() {
        readerSession.value = session
        openRelatedOriginal()
        relatedCheckFailure = retrofit2.HttpException(retrofit2.Response.error<Any>(503, "{}".toResponseBody("application/json".toMediaType())))
        compose.runOnIdle { RecordExplanationsRefresh.bump() }
        compose.awaitText("Saved selected passages — not a current complete original")
        val oldRetry = compose.onNode(hasText("Try again") and hasAnyAncestor(hasTestTag("record-original")))
            .fetchSemanticsNode().retainedOnClick()
        val primaryPath = "GET $base/sources/record/$record"
        val beforeFlip = api.requests.count { it == primaryPath }
        compose.runOnIdle { readerSession.value = session.copy(featureFlags = session.featureFlags + ("record_explanations" to false)) }
        compose.waitForIdle()
        compose.runOnIdle { readerSession.value = session }
        compose.waitUntilShowing(10_000) { api.requests.count { it == primaryPath } > beforeFlip }
        compose.awaitText("Selected related context.")
        val beforeRetained = api.requests.count { it == primaryPath }
        compose.runOnIdle { oldRetry.invoke() }
        compose.waitForIdle()
        assertEquals(beforeRetained, api.requests.count { it == primaryPath })
    }

    /** Offline nothing is asked: no saved copy on this device is not "no saved questions" — the
     *  server may hold questions this device never saved. Twin: iOS savedQuestionsNotChecked. */
    @Test fun offlineWithNothingSavedOnThisDeviceIsAFailedReadNotNoSavedQuestions() {
        reachable()
        open()
        compose.awaitText("The record describes condition X")
        OfflineState.markOffline(null)
        compose.waitUntilShowing(10_000) { compose.countOf("Checking access") == 0 && exactly("Saved appointment questions") > 0 }
        compose.onNodeWithText("Saved appointment questions").performScrollTo().performClick()

        compose.awaitText("Saved questions are unavailable")
        compose.onNodeWithText("No saved questions on this page.").assertDoesNotExist()
        awaitExactly("Try again")
    }

    /** The related-record picker's AlertDialog window attaches only once Robolectric's looper clock
     *  moves (its first traversal waits on the Choreographer), and until then Compose never idles, so
     *  every node lookup of the test API (which waits for idle) hangs — master's picker included. So
     *  from the tap that opens it the clock is held and run by hand, the looper's with it, until
     *  [condition] holds; the windows are read with [heldNodes], which does not wait for idle. */
    private fun heldUntil(what: String, condition: () -> Boolean) {
        val deadline = System.currentTimeMillis() + 20_000
        while (!condition()) {
            check(System.currentTimeMillis() < deadline) { "timed out waiting for $what" }
            // Deliver pending snapshot-apply notifications by hand: with the clock held, a state write made
            // by a semantics action (heldClick) is otherwise not applied and the dialog never closes.
            androidx.compose.runtime.snapshots.Snapshot.sendApplyNotifications()
            compose.mainClock.advanceTimeByFrame(); shadowOf(Looper.getMainLooper()).idleFor(Duration.ofMillis(20)); Thread.sleep(20)
        }
    }
    /** Merged nodes carrying exactly [text], read from every window's compose root directly (the
     *  reader's and the picker's), laid out first — no idle wait, for the reason above. */
    private fun heldNodes(text: String): List<SemanticsNode> = compose.runOnUiThread {
        val global = Class.forName("android.view.WindowManagerGlobal").getMethod("getInstance").invoke(null)
        @Suppress("UNCHECKED_CAST")
        val windows = global.javaClass.getDeclaredField("mViews").apply { isAccessible = true }.get(global) as List<View>
        fun roots(view: View): List<ViewRootForTest> = when (view) {
            is ViewRootForTest -> listOf(view)
            is ViewGroup -> (0 until view.childCount).flatMap { roots(view.getChildAt(it)) }
            else -> emptyList()
        }
        // A root whose window has not attached (or has gone) has no semantics to read.
        windows.flatMap(::roots).filter { it.view.isAttachedToWindow }.onEach { it.measureAndLayoutForTest() }
            .flatMap { runCatching { it.semanticsOwner.getAllSemanticsNodes(mergingEnabled = true) }.getOrDefault(emptyList()) }
            .filter { node -> node.config.getOrNull(SemanticsProperties.Text)?.any { it.text == text } == true }
    }
    private fun heldClick(text: String) {
        val node = heldNodes(text).single()
        compose.runOnUiThread { node.config[SemanticsActions.OnClick].action!!.invoke() }
    }

    /** Discovery re-checks every related record. Only DossierMD's own answer drops one; a check that
     *  could not ask keeps it and says so, with a retry. Master's `runCatching { … }.getOrNull()`
     *  dropped it as "A related record is no longer available.". */
    @Test fun aRelatedRecordThatCouldNotBeCheckedIsKeptWithAnErrorNotDroppedAsGone() {
        reachable()
        api.on("families/$family/records", """[{"id":"$relatedRecord","member_id":"$member","record_type":"medication","title":"Amoxicillin"}]""")
        val relatedCheck = "GET $base/sources/record/$relatedRecord"
        api.on("$base/sources/record/$relatedRecord", case(1)["source_preview"].toString())
        open()
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Add related records").performScrollTo()
        compose.mainClock.autoAdvance = false
        try {
            compose.onNodeWithText("Add related records").performClick()
            heldUntil("the candidate") { heldNodes("Amoxicillin").isNotEmpty() }
            heldClick("Amoxicillin")
            heldUntil("the related record") { heldNodes("Search loaded records").isEmpty() && heldNodes("Remove context: Amoxicillin").isNotEmpty() }
        } finally { compose.mainClock.autoAdvance = true }
        api.on("$base/sources/record/$relatedRecord", """{"detail":"down"}""", statusCode = 503)
        compose.onNodeWithText("Reread").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { api.requests.count { it == relatedCheck } == 2 && compose.countOf("Checking access") == 0 }

        compose.onNodeWithText("A related record is no longer available.").assertDoesNotExist()
        compose.onNodeWithText("Remove context:", substring = true).assertExists()
        compose.awaitText("Couldn't check the related records.")
    }

    /** A failed candidate read is an error with a retry inside the picker, never an empty list with
     *  the error hidden behind the dialog. */
    @Test fun aFailedCandidateReadIsAnErrorWithRetryInThePickerNotAnEmptyList() {
        reachable()
        api.on("families/$family/records", """{"detail":"down"}""", statusCode = 503)
        open()
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Add related records").performScrollTo()
        // Held to the end: the picker stays open.
        compose.mainClock.autoAdvance = false
        compose.onNodeWithText("Add related records").performClick()
        // Settled once the failure shows anywhere: in the picker, or (master) behind it in the reader.
        heldUntil("the failed read to show") { listOf("Couldn't load related records.", "Couldn't load related records. Try again.").any { heldNodes(it).isNotEmpty() } }

        assertEquals(1, heldNodes("Couldn't load related records.").size)
        assertEquals(1, heldNodes("Try again").size)
    }

    /** The decision behind a related record's re-check, an earlier record's re-check, a picked
     *  candidate and the Original view: only DossierMD's own answer says a source is gone (null). A
     *  check that could not ask — a 5xx, or an answer from the saved copy — throws, so the reader keeps
     *  the source and says it could not check. Master's `runCatching { … }.getOrNull()` turned every
     *  one of these into "A related record is no longer available." and dropped it. (Driven through
     *  the picker in aRelatedRecordThatCouldNotBeCheckedIsKeptWithAnErrorNotDroppedAsGone.) */
    @Test fun aRecheckThatCouldNotAskIsNotEvidenceTheSourceIsGone() = runBlocking {
        val source = SourceRef(record, SourceKind.record)
        val path = "$base/sources/record/$record"
        val repo = api.repository()
        api.on(path, case(0)["source_preview"].toString())
        assertEquals(record, recheckExplanationSource(repo, family, source)?.source?.id)
        api.on(path, """{"detail":"Not Found"}""", statusCode = 404)
        assertTrue("a missing route is not evidence", runCatching { recheckExplanationSource(repo, family, source) }.isFailure)
        api.on(path, """{"detail":"source_not_found"}""", statusCode = 404)
        assertNull("DossierMD's own denial is gone", recheckExplanationSource(repo, family, source))
        api.on(path, """{"source":null,"reason":"excluded_from_processing"}""")
        assertNull("an answered null source is gone", recheckExplanationSource(repo, family, source))
        for (status in listOf(502, 503)) {
            api.on(path, """{"detail":"down"}""", statusCode = status)
            assertTrue("a $status is not evidence", runCatching { recheckExplanationSource(repo, family, source) }.isFailure)
        }
        // A reverse proxy's HTML 404 is not DossierMD's "not found", which is JSON (iOS explanationAnswered).
        val live = api.service()
        val proxyNotFound = object : ApiService by live {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut =
                throw retrofit2.HttpException(retrofit2.Response.error<Any>(404, "<html>Not Found</html>".toResponseBody("text/html".toMediaType())))
        }
        val ctx = RuntimeEnvironment.getApplication()
        val proxied = DossierMDRepository(proxyNotFound, TokenStore(ctx), HealthConnectManager(ctx))
        assertTrue("a proxy's HTML 404 is not evidence", runCatching { recheckExplanationSource(proxied, family, source) }.isFailure)
        // DossierMD down, a saved copy on disk: open() answers from it, which checked nothing.
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }.also { it.setActiveScope("user-1", family) }
        RecordExplanationCache(vault).put(vault.scopeStamp(), Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java))
        api.on("$base/$explanationId", """{"detail":"down"}""", statusCode = 503)
        val savedCopy = runCatching { recheckExplanationSource(api.repository(vault), family, source) }.exceptionOrNull()
        assertTrue("a saved-copy answer is not a check", savedCopy != null)
        // The saved copy answers only when DossierMD could not be asked, so a picked record that got
        // only that says "Couldn't reach DossierMD", as iOS choose() does — not "Couldn't check".
        assertTrue("a saved-copy answer is could-not-reach: $savedCopy", OfflinePolicy.isUnreachable(savedCopy))
    }

    @Test fun aDeleteOvertakenByAScopeChangeIsNotReportedAsAFailure() {
        reachable()
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }.also { it.setActiveScope("user-1", family) }
        val answered = CompletableDeferred<Unit>()
        val deleting = CompletableDeferred<Unit>()
        val live = api.service()
        val slowDelete = object : ApiService by live {
            override suspend fun deleteExplanation(familyId: String, id: String) {
                deleting.complete(Unit)
                answered.await()
            }
        }
        val ctx = RuntimeEnvironment.getApplication()
        open(DossierMDRepository(slowDelete, TokenStore(ctx), HealthConnectManager(ctx), vault = vault))
        compose.awaitText("The record describes condition X")
        compose.onNodeWithText("Delete explanation").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { deleting.isCompleted }

        // Another family is opened while the delete is in flight: the saved explanations of the old
        // scope are retired, and the delete's scope check cancels it. That is not a failed delete.
        vault.setActiveScope("user-1", "other-family")
        compose.awaitText("The saved explanation is no longer available")
        answered.complete(Unit)
        compose.waitForIdle()
        Thread.sleep(300)
        compose.waitForIdle()

        compose.onNodeWithText("Couldn't delete this explanation.").assertDoesNotExist()
        compose.awaitText("The saved explanation is no longer available")
    }

    /** At the repository: every record-explanation call carries its own deadline, and that
     *  deadline surfaces as a transport failure (never a CancellationException the reader swallows).
     *  Reads with a saved copy behind them give up at VAULT_ATTEMPT, strictly inside the screen's
     *  READ bound; the others at READ, and the writes at FORM_WRITE. Virtual time: no vault here, so
     *  nothing hops to a real thread. */
    @Test fun everyRecordExplanationCallIsBoundedAndItsDeadlineReadsAsCouldNotReach() = runTest {
        val ctx = RuntimeEnvironment.getApplication()
        val repo = DossierMDRepository(stalledExplanations(), TokenStore(ctx), HealthConnectManager(ctx))
        val source = SourceRef(record, SourceKind.record)
        val calls: List<Triple<String, Long, suspend () -> Any?>> = listOf(
            Triple("read", OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS, suspend { repo.readRecordExplanation(family, explanationId) }),
            Triple("open", OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS, suspend { repo.openRecordExplanation(family, source) }),
            Triple("saved list", OfflinePolicy.READ_DEADLINE_MS, suspend { repo.savedRecordExplanationQuestions(family, member) }),
            Triple("create", OfflinePolicy.FORM_WRITE_DEADLINE_MS, suspend { repo.requestRecordExplanation(family, ExplanationCreate(source = source)) }),
            Triple("save", OfflinePolicy.FORM_WRITE_DEADLINE_MS, suspend { repo.saveRecordExplanationQuestions(family, explanationId, listOf(1)) }),
            Triple("delete", OfflinePolicy.FORM_WRITE_DEADLINE_MS, suspend { repo.deleteRecordExplanation(family, explanationId) }),
        )
        for ((name, deadline, call) in calls) {
            val start = currentTime
            val failure = withTimeoutOrNull(deadline + 1_000) { runCatching { call() }.exceptionOrNull() }
            assertTrue("$name is unbounded", failure != null)
            assertTrue("$name: got $failure", OfflinePolicy.isTransportFailure(failure))
            assertEquals("$name deadline", deadline, currentTime - start)
        }
    }

    /** A save's PUT and the read that confirms it share ONE form-write deadline, as on iOS
     *  (`boundedFormWrite` around the pair): a slow PUT followed by a stalled read gives up at
     *  FORM_WRITE, not FORM_WRITE + READ, and reads as "could not reach" (then unconfirmed). */
    @Test fun aSaveAndItsConfirmingReadShareOneFormWriteDeadline() = runTest {
        val ctx = RuntimeEnvironment.getApplication()
        val out = Gson().fromJson(case(0)["explanation"], ExplanationOut::class.java)
        val slowPut = object : ApiService by stalledExplanations() {
            override suspend fun saveExplanationQuestions(familyId: String, id: String, body: SavedQuestionsUpdate): ExplanationOut { delay(15_000); return out }
        }
        val repo = DossierMDRepository(slowPut, TokenStore(ctx), HealthConnectManager(ctx))
        val start = currentTime
        val failure = withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS + OfflinePolicy.READ_DEADLINE_MS + 1_000) {
            runCatching { repo.saveRecordExplanationQuestions(family, explanationId, listOf(0)) }.exceptionOrNull()
        }
        assertTrue("got $failure", OfflinePolicy.isTransportFailure(failure))
        assertEquals(OfflinePolicy.FORM_WRITE_DEADLINE_MS, currentTime - start)
    }

    private fun stalledExplanations(): ApiService {
        val unexpected = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, _ ->
            throw UnsupportedOperationException("unexpected call: ${method.name}")
        } as ApiService
        return object : ApiService by unexpected {
            override suspend fun explanationSource(familyId: String, kind: String, id: String): SourcePreviewOut = awaitCancellation()
            override suspend fun explanation(familyId: String, id: String): ExplanationOut = awaitCancellation()
            override suspend fun createExplanation(familyId: String, body: ExplanationCreate): ExplanationOut = awaitCancellation()
            override suspend fun saveExplanationQuestions(familyId: String, id: String, body: SavedQuestionsUpdate): ExplanationOut = awaitCancellation()
            override suspend fun savedExplanationQuestions(familyId: String, memberId: String, cursor: String?): SavedQuestionsPage = awaitCancellation()
            override suspend fun deleteExplanation(familyId: String, id: String) { awaitCancellation() }
        }
    }
}
