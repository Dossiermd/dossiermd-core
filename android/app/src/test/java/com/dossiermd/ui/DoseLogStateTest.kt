package com.dossiermd.ui

import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.UndoQueue
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

@OptIn(ExperimentalCoroutinesApi::class)
class DoseLogStateTest {
    @Test fun aTapProjectsCompletionBeforeUndoExpiresAndUndoRetractsIt() = runTest {
        val undo = UndoQueue()
        var writes = 0
        val state = DoseLogState(undo, this, { _ -> writes++; QuickLogOutcome.SYNCED })
        state.defer(listOf(regimen("a") to 1), "2026-10-08T08:00:00Z")
        assertEquals(mapOf("a" to 1), state.provisionalCounts)
        assertEquals(0, writes)
        undo.undo()
        assertTrue(state.provisionalCounts.isEmpty())
        assertEquals(0, writes)
    }

    @Test fun aClaimedDoseStaysProjectedWhileItsSenderIsSuspended() = runTest {
        val undo = UndoQueue()
        val answer = kotlinx.coroutines.CompletableDeferred<QuickLogOutcome>()
        val state = DoseLogState(undo, this, { _ -> answer.await() })
        state.defer(listOf(regimen("a") to 2), "2026-10-08T08:00:00Z")
        val committing = launch { undo.flush()!!() }
        runCurrent()
        assertEquals(mapOf("a" to 2), state.provisionalCounts)
        assertTrue(state.blockedFor("a"))
        answer.complete(QuickLogOutcome.SAVED_OFFLINE)
        committing.join()
    }

    /** Every ticked dose reaches the disk hook at once, under the key and body its send will use. */
    @Test fun aTickIsStoredBeforeTheWindowClosesAndSentUnderTheSameKey() = runTest {
        val undo = UndoQueue()
        val stored = mutableListOf<com.dossiermd.data.offline.OfflineQueue.PendingWrite>()
        val sent = mutableListOf<WriteSnapshot>()
        val saved = kotlinx.coroutines.CompletableDeferred<Boolean>()
        val undone = mutableListOf<Set<String>>()
        val state = DoseLogState(undo, this, { sent += it; QuickLogOutcome.SYNCED },
            onTick = { doses, _ -> stored += doses; saved.await() }, onUndo = { undone += it })
        state.defer(listOf(regimen("a") to 2), "2026-10-08T08:00:00Z")
        assertEquals(2, stored.size)
        assertTrue(stored.all { it.kind == "supplement_intake" && it.pathSuffix == "supplements/a/log" && it.method == "POST" })
        val committing = launch { undo.flush()!!() }
        runCurrent()
        assertTrue("nothing is sent before the tick is on disk", sent.isEmpty())
        assertTrue(state.blockedFor("a"))
        saved.complete(true); committing.join()
        assertEquals(stored.map { it.idempotencyKey to it.bodyJson }, sent.map { it.key to it.bodyJson })
        assertTrue(undone.isEmpty())
    }

    @Test fun undoTakesTheStoredDoseOffAgainOnlyOnceItIsThere() = runTest {
        for (stores in listOf(true, false)) {
            val undo = UndoQueue()
            val saved = kotlinx.coroutines.CompletableDeferred<Boolean>()
            val undone = mutableListOf<Set<String>>()
            var keys = emptySet<String>()
            val state = DoseLogState(undo, this, { error("an undone dose was sent") },
                onTick = { doses, _ -> keys = doses.map { it.idempotencyKey }.toSet(); saved.await() }, onUndo = { undone += it })
            state.defer(listOf(regimen("a") to 1), "2026-10-08T08:00:00Z")
            undo.undo(); runCurrent()
            assertTrue(state.provisionalCounts.isEmpty())
            assertTrue(undone.isEmpty())
            saved.complete(stores); runCurrent()
            assertEquals(if (stores) listOf(keys) else emptyList<Set<String>>(), undone)
        }
    }

    /** A send cut off before it took the stored dose: the queue sends it, so no Retry is offered. */
    @Test fun aStoredDoseItsSendNeverTookIsLeftToTheQueue() = runTest {
        for (queued in listOf(true, false)) {
            val undo = UndoQueue()
            val released = mutableListOf<Set<String>>()
            val state = DoseLogState(undo, this, { throw java.io.IOException("cut off") },
                onTick = { _, _ -> true }, onRelease = { released += it; queued })
            state.defer(listOf(regimen("a") to 1), "2026-10-08T08:00:00Z")
            undo.flush()!!()
            assertTrue(released.isNotEmpty())
            assertEquals(if (queued) 0 else 1, state.held.size)
            assertTrue(state.blockedFor("a"))
            assertEquals(if (queued) DoseCounts(saved = 1, captured = 1).sentence else null, state.takeOutcomeFor("mem-1")?.text)
        }
    }

    private fun httpError(status: Int) = retrofit2.HttpException(retrofit2.Response.error<Any>(status,
        """{"detail":"Fictional refusal"}""".toResponseBody("application/json".toMediaType())))

    private fun regimen(id: String, name: String = "Metformin", memberId: String = "mem-1") = SupplementOut(
        id = id, member_id = memberId, kind = "medication", active = true, frequency = "daily", name = name,
    )

    @Test fun deferArmsWithoutWritingAndGuardsTheSameRegimen() = runTest {
        val undo = UndoQueue()
        val writes = mutableListOf<String>()
        val state = DoseLogState(undo, TestScope(StandardTestDispatcher(testScheduler)), { frozen -> writes += frozen.regimenId; QuickLogOutcome.SYNCED })
        assertTrue(state.defer(listOf(regimen("a") to 1), "2026-09-29T08:00:00Z"))
        assertTrue(state.blockedFor("a"))
        assertTrue(writes.isEmpty())
        assertFalse(state.defer(listOf(regimen("a") to 1), "2026-09-29T08:01:00Z"))
        assertEquals("Metformin marked taken", undo.pending?.message)
    }

    @Test fun aSecondRegimenDisplacesAndCommitsTheFirst() = runTest {
        val undo = UndoQueue()
        val writes = mutableListOf<String>()
        val commit = TestScope(StandardTestDispatcher(testScheduler))
        // A real write suspends (unlike the other tests' immediate mocks): the point of
        // UNDISPATCHED is that the guard below is set on THIS thread before the first genuine
        // suspension, not that the whole write completes inline.
        val state = DoseLogState(undo, commit, { frozen -> kotlinx.coroutines.delay(1); writes += frozen.regimenId; QuickLogOutcome.SYNCED })
        state.defer(listOf(regimen("a") to 1), "t1")
        state.defer(listOf(regimen("b", "Vitamin D") to 1), "t2")
        // UNDISPATCHED: the displaced write's guard is visible immediately, before the dispatcher
        // has been pumped at all.
        assertTrue(state.blockedFor("a"))
        advanceUntilIdle()
        assertEquals(listOf("a"), writes)
        assertEquals("Vitamin D marked taken", undo.pending?.message)
    }

    @Test fun logDosesReportsOfflineSavesAndSettles() = runTest {
        val state = DoseLogState(UndoQueue(), this, { _ -> QuickLogOutcome.SAVED_OFFLINE })
        state.logDoses(listOf(regimen("a") to 1), "t")
        assertEquals("1 doses saved offline. They will sync when connected.", state.takeOutcomeFor("mem-1")?.text)
        assertEquals(1, state.settledWrites)
        assertTrue(state.inflightIds.isEmpty())
    }

    @Test fun aRefusedWriteIsCountedAndReported() = runTest {
        val state = DoseLogState(UndoQueue(), this, { _ -> throw httpError(422) })
        state.logDoses(listOf(regimen("a") to 2), "t")
        assertEquals("0 doses saved; 2 couldn't be saved. Check the history before retrying.", state.takeOutcomeFor("mem-1")?.text)
        assertTrue("a definite refusal is reported, never held", state.held.isEmpty())
    }

    /** Gson leaves an absent non-null list field null (no no-arg constructor), so a settle that
     *  hashed the whole row threw NullPointerException from SupplementOut.hashCode. */
    @Test fun aRowWithoutItsListFieldsStillSettles() = runTest {
        val row = com.google.gson.Gson().fromJson("""{"id":"a","member_id":"mem-1","name":"Metformin"}""", SupplementOut::class.java)
        val state = DoseLogState(UndoQueue(), this, { _ -> QuickLogOutcome.SYNCED })
        state.logDoses(listOf(row to 1), "t")
        assertEquals(1, state.settledWrites)
        assertTrue(state.held.isEmpty())
    }

    /** DossierMD's own 403 wrapped in an IOException is an UNKNOWN outcome to the keyed runner, so
     *  it never reached failureMessage: the dose was held for Retry instead of ending the session. */
    @Test fun aWrappedSessionRejectionEndsTheDoseInsteadOfHoldingIt() = runTest {
        val seen = mutableListOf<Throwable>()
        val state = DoseLogState(UndoQueue(), this, { _ -> throw java.io.IOException("wrapped rejection", httpError(403)) })
        state.isSessionRejected = { e -> seen += e; com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(e) }
        state.logDoses(listOf(regimen("a") to 1), "t")
        assertTrue("a session rejection is not held for Retry", state.held.isEmpty())
        assertEquals(1, seen.size)
        assertEquals(0, state.settledWrites)
    }

    /** An appliance's non-JSON 403 is unreachable, not DossierMD ending the session: still held. */
    @Test fun anApplianceRejectionIsStillHeld() = runTest {
        val page = retrofit2.HttpException(retrofit2.Response.error<Any>(403, "<html></html>".toResponseBody("text/html".toMediaType())))
        val state = DoseLogState(UndoQueue(), this, { _ -> throw java.io.IOException("wrapped page", page) })
        var asked = false
        state.isSessionRejected = { asked = true; true }
        state.logDoses(listOf(regimen("a") to 1), "t")
        assertEquals(1, state.held.size)
        assertFalse(asked)
    }

    /** DossierMD's own JSON 5xx is a lost answer: held with Retry, never counted as
     *  failed, and never read as the session ending. */
    @Test fun aServerErrorIsHeldForRetryAndDoesNotEndTheSession() = runTest {
        val state = DoseLogState(UndoQueue(), this, { _ -> throw httpError(503) })
        var asked = false
        state.isSessionRejected = { asked = true; true }
        state.logDoses(listOf(regimen("a") to 1), "t")
        val held = state.held.single()
        assertEquals(KEYED_WRITE_UNKNOWN, held.attempt.error)
        assertTrue("Retry is offered", held.attempt.canRetry)
        assertNull("nothing counted as failed", state.takeOutcomeFor("mem-1"))
        assertEquals(0, state.settledWrites)
        assertFalse("a 5xx never ends the session", asked)
        assertTrue(state.blockedFor("a"))
    }

    /**
     * A committed dose whose answer was lost is HELD as its own keyed attempt — never
     * counted as failed (it may have been filed) and never re-keyed. Its regimen stays guarded, so a
     * second tick cannot file it twice, and Retry resends the identical key and frozen bytes; only
     * the landed retry settles it. TWIN: iOS DoseLogStateTests.testALostDoseAnswerIsHeldAndRetriedWithItsOwnKey.
     */
    @Test fun aLostAnswerIsHeldAndRetryResendsTheSameKeyAndBytes() = runTest {
        val undo = UndoQueue()
        val sent = mutableListOf<WriteSnapshot>()
        var lose = true
        val state = DoseLogState(undo, this, { frozen ->
            sent += frozen
            if (lose) { lose = false; throw java.io.IOException("connection reset") } else QuickLogOutcome.SYNCED
        })
        assertTrue(state.defer(listOf(regimen("a") to 1), "2026-10-16T08:00:00Z"))
        undo.flush()!!()
        state.onUndoSettled() // what rememberDoseLog does as the window closes
        assertEquals(1, sent.size)
        val held = state.held.single()
        assertEquals(KEYED_WRITE_UNKNOWN, held.attempt.error)
        assertNull("not counted while its outcome is unknown", state.takeOutcomeFor("mem-1"))
        assertEquals(0, state.settledWrites)
        assertTrue("held: the same regimen cannot be ticked again", state.blockedFor("a"))
        assertFalse(state.defer(listOf(regimen("a") to 1), "2026-10-16T08:01:00Z"))

        state.retryHeld(held)
        advanceUntilIdle()
        assertEquals(2, sent.size)
        assertEquals("Retry is the same key, owner and bytes", sent[0], sent[1])
        assertEquals("""{"taken_at":"2026-10-16T08:00:00Z"}""", sent[1].bodyJson)
        assertTrue(state.held.isEmpty())
        assertEquals(1, state.settledWrites)
        assertTrue("settled, then guarded until a read shows it", state.blockedFor("a"))
        state.readIntakes("mem-1") { }
        assertFalse(state.blockedFor("a"))
    }

    @Test fun aRejectedSessionStopsSilently() = runTest {
        val state = DoseLogState(UndoQueue(), this, { _ -> throw httpError(401) }, isSessionRejected = { true })
        state.logDoses(listOf(regimen("a") to 1), "t")
        assertNull("a rejected session settles nothing", state.takeOutcomeFor("mem-1"))
        assertEquals(0, state.settledWrites)
        assertTrue(state.inflightIds.isEmpty())
    }

    @Test fun aRejectedSessionMidBatchStopsWithoutFinishingOrCounting() = runTest {
        var calls = 0
        val state = DoseLogState(UndoQueue(), this, { _ ->
            calls++
            if (calls == 2) throw httpError(401) else QuickLogOutcome.SYNCED
        }, isSessionRejected = { true })
        state.logDoses(listOf(regimen("a") to 3), "t")
        assertEquals(2, calls)
        assertNull("a rejected session settles nothing", state.takeOutcomeFor("mem-1"))
        assertEquals(0, state.settledWrites)
        assertTrue(state.inflightIds.isEmpty())
    }

    @Test fun onUndoSettledClearsArmedIdsAfterUndoWithoutWriting() = runTest {
        val undo = UndoQueue()
        val writes = mutableListOf<String>()
        val state = DoseLogState(undo, this, { frozen -> writes += frozen.regimenId; QuickLogOutcome.SYNCED })
        state.defer(listOf(regimen("a") to 1), "t")
        assertTrue(state.armedIds.contains("a"))
        undo.undo()
        state.onUndoSettled()
        assertTrue(state.armedIds.isEmpty())
        assertTrue(writes.isEmpty())
    }

    /**
     * The state outlives a switch of person, so a batch's sentence carries whose doses it was about:
     * Robert's failure is not on Maya's view, is not cleared by her own settle, and is still waiting
     * when Robert's view takes it — once.
     */
    @Test fun anOutcomeWaitsForItsOwnPersonsView() = runTest {
        var failNext = true
        val state = DoseLogState(UndoQueue(), this, { _ ->
            if (failNext) { failNext = false; throw httpError(422) } else QuickLogOutcome.SYNCED
        })
        state.logDoses(listOf(regimen("lis", "Lisinopril", memberId = "mem-1") to 1), "t")
        assertNull("nothing of Robert's for Maya", state.takeOutcomeFor("mem-2"))
        state.logDoses(listOf(regimen("iron", "Iron", memberId = "mem-2") to 1), "t")
        assertEquals("Maya's own batch synced", DoseOutcome(null, setOf("mem-2")), state.takeOutcomeFor("mem-2"))
        assertEquals(
            "0 doses saved; 1 couldn't be saved. Check the history before retrying.",
            state.takeOutcomeFor("mem-1")?.text,
        )
        assertNull("taken once", state.takeOutcomeFor("mem-1"))
    }

    /** A two-person "Mark all taken" counts each person's own doses. Only Robert's write failed, so
     *  Maya's view says nothing of a failure, and Robert's counts his dose alone. */
    @Test fun aMixedBatchReportsEachPersonsOwnCounts() = runTest {
        val state = DoseLogState(UndoQueue(), this, { frozen ->
            if (frozen.regimenId == "lis") throw httpError(422) else QuickLogOutcome.SYNCED
        })
        state.logDoses(
            listOf(regimen("lis", "Lisinopril", memberId = "mem-1") to 1, regimen("iron", "Iron", memberId = "mem-2") to 1),
            "t",
        )
        assertEquals(DoseOutcome(null, setOf("mem-2")), state.takeOutcomeFor("mem-2"))
        assertEquals(
            "0 doses saved; 1 couldn't be saved. Check the history before retrying.",
            state.takeOutcomeFor("mem-1")?.text,
        )
    }

    /** A person's next settle replaces their sentence (clearing it when it synced); Everyone takes all. */
    @Test fun aLaterSettleReplacesThatPersonsOutcomeAndEveryoneTakesAll() = runTest {
        var outcome = QuickLogOutcome.SAVED_OFFLINE
        val state = DoseLogState(UndoQueue(), this, { _ -> outcome })
        state.logDoses(listOf(regimen("lis", "Lisinopril", memberId = "mem-1") to 1), "t")
        outcome = QuickLogOutcome.SYNCED
        state.logDoses(listOf(regimen("met", memberId = "mem-1") to 1), "t")
        assertEquals(DoseOutcome(null, setOf("mem-1")), state.takeOutcomeFor("mem-1"))

        outcome = QuickLogOutcome.SAVED_OFFLINE
        state.logDoses(listOf(regimen("lis", "Lisinopril", memberId = "mem-1") to 1, regimen("iron", "Iron", memberId = "mem-2") to 1), "t")
        // Each person's view counts their own doses.
        assertEquals("1 doses saved offline. They will sync when connected.", state.takeOutcomeFor("mem-1")?.text)
        // The other person's stays waiting; the all-people view takes what is left.
        assertEquals("1 doses saved offline. They will sync when connected.", state.takeOutcomeFor(null)?.text)
        assertNull(state.takeOutcomeFor("mem-2"))
    }

    /** The all-people view sums a two-person batch into ONE sentence, not one per person joined by lines. */
    @Test fun everyoneReadsOneSentenceForSeveralPeople() = runTest {
        val state = DoseLogState(UndoQueue(), this, { _ -> QuickLogOutcome.SAVED_OFFLINE })
        state.logDoses(listOf(regimen("lis", "Lisinopril", memberId = "mem-1") to 1, regimen("iron", "Iron", memberId = "mem-2") to 2), "t")
        assertEquals(
            DoseOutcome("3 doses saved offline. They will sync when connected.", setOf("mem-1", "mem-2")),
            state.takeOutcomeFor(null),
        )
    }

    /**
     * A settled dose stays guarded until a read that BEGAN after its settle has answered:
     * a read already in flight at the settle, a read of someone else's intakes and a read cancelled
     * by its screen leaving release nothing; one that answers — success or failure — releases it.
     */
    @Test fun aSettledDoseStaysGuardedUntilAReadBegunAfterItAnswers() = runTest {
        val state = DoseLogState(UndoQueue(), this, { _ -> QuickLogOutcome.SYNCED })
        val inFlight = kotlinx.coroutines.CompletableDeferred<Unit>()
        val early = async { state.readIntakes("mem-1") { inFlight.await() } }
        runCurrent() // the read begins before the settle
        state.logDoses(listOf(regimen("lis", "Lisinopril", memberId = "mem-1") to 1), "t")
        assertTrue("settled, not yet shown", state.blockedFor("lis"))
        inFlight.complete(Unit)
        early.await()
        assertTrue("a read begun before the settle does not show it", state.blockedFor("lis"))

        state.readIntakes("mem-2") { }
        assertTrue("someone else's read does not show it", state.blockedFor("lis"))

        val left = launch { state.readIntakes("mem-1") { kotlinx.coroutines.awaitCancellation() } }
        advanceUntilIdle()
        left.cancel()
        advanceUntilIdle()
        assertTrue("a read its screen left answered nothing", state.blockedFor("lis"))

        runCatching { state.readIntakes("mem-1") { throw java.io.IOException("offline") } }
        assertFalse("a failed read answered: the row now says it might already be taken", state.blockedFor("lis"))

        state.logDoses(listOf(regimen("met", memberId = "mem-1") to 1), "t")
        state.readIntakes(null) { }
        assertFalse("a view of everyone shows everyone's", state.blockedFor("met"))
    }

    /** The detail page's "Log dose" writes at once, under the same guard: a second tap while the first
     *  is on the wire writes nothing, and the guard is up before the call returns. */
    @Test fun logNowIsGuardedLikeATick() = runTest {
        val writes = mutableListOf<String>()
        val release = kotlinx.coroutines.CompletableDeferred<Unit>()
        val state = DoseLogState(UndoQueue(), TestScope(StandardTestDispatcher(testScheduler)), { frozen ->
            writes += frozen.regimenId
            release.await()
            QuickLogOutcome.SYNCED
        })
        assertTrue(state.logNow(regimen("a"), "t"))
        assertTrue("UNDISPATCHED: guarded before the dispatcher has run", state.blockedFor("a"))
        assertFalse("a second tap is refused", state.logNow(regimen("a"), "t"))
        assertFalse("and a tick with it", state.defer(listOf(regimen("a") to 1), "t"))
        release.complete(Unit)
        advanceUntilIdle()
        assertEquals(listOf("a"), writes)
    }

    /**
     * The quick-add "Log a dose" sheet writes through the same guard (the tracked-dose sheet,
     * integrated with this branch's one dose state): a dose already in the undo window is refused
     * (null — nothing written), a landed one stays guarded until a read that began after it
     * answers, and a failure is rethrown to the form (which keeps its draft) without being held.
     */
    @Test fun aFormDoseIsGuardedLikeATickAndHeldUntilARead() = runTest {
        val undo = UndoQueue()
        val state = DoseLogState(undo, TestScope(StandardTestDispatcher(testScheduler)), { _ -> QuickLogOutcome.SYNCED })
        var formWrites = 0
        state.defer(listOf(regimen("a") to 1), "t")
        assertNull("a dose in the undo window is not logged again", state.logFromForm(regimen("a")) { formWrites++; QuickLogOutcome.SYNCED })
        assertEquals(0, formWrites)

        assertEquals(QuickLogOutcome.SAVED_OFFLINE, state.logFromForm(regimen("b")) { formWrites++; QuickLogOutcome.SAVED_OFFLINE })
        assertEquals(1, formWrites)
        assertTrue("held until a read shows it", state.blockedFor("b"))
        assertFalse("the tick path is refused while it is held", state.defer(listOf(regimen("b") to 1), "t"))
        state.readIntakes("mem-1") { }
        assertFalse(state.blockedFor("b"))

        val failed = runCatching { state.logFromForm(regimen("c")) { throw java.io.IOException("boom") } }
        assertTrue(failed.isFailure)
        assertFalse("a failed form write holds nothing", state.blockedFor("c"))
    }
}
