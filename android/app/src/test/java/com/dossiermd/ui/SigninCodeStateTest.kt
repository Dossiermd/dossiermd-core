package com.dossiermd.ui

import com.dossiermd.data.AttemptGrantOut
import org.junit.Assert.*
import org.junit.Test
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.test.runTest

class SigninCodeStateTest {
    @Test fun oneUseGrantKeepsReceivingNonceAndDoesNotClearOrdinaryWait() {
        val state = SigninCodeState()
        state.bind("person@example.test", "primary")
        val nonce = state.nonce
        assertEquals(32, java.util.Base64.getUrlDecoder().decode(nonce).size)
        val retries = AuthRetryState { 1_000.0 }
        retries.recordRetry("password", parseAuthRetry("120", null, 1_000.0))
        val ticket = state.begin()!!
        assertNull(state.begin())
        assertTrue(state.accept(ticket, AttemptGrantOut("grant", 300)))
        assertTrue(state.ready)
        val proof = state.takeProof()!!
        assertEquals(nonce, proof.nonce)
        assertEquals("grant", proof.grant)
        assertNull(state.takeProof())
        assertFalse(state.accept(ticket, AttemptGrantOut("replayed", 300)))
        assertFalse(retries.canRetry("password"))
        assertEquals(nonce, state.nonce)
        state.clear()
        assertNotEquals(nonce, state.nonce)
    }

    @Test fun cancellationAccountStageAndSessionChangesRejectLateAnswers() {
        var session = 1L
        val state = SigninCodeState({ session })
        state.bind("a@example.test", "primary")
        val cancelled = state.begin()!!
        state.clear()
        assertFalse(state.accept(cancelled, AttemptGrantOut("late", 300)))
        val changedAccount = state.begin()!!
        state.bind("b@example.test", "primary")
        assertFalse(state.accept(changedAccount, AttemptGrantOut("late", 300)))
        val changedStage = state.begin()!!
        state.bind("b@example.test", "reauth")
        assertFalse(state.accept(changedStage, AttemptGrantOut("late", 300)))
        val oldSession = state.begin()!!
        session++
        assertFalse(state.accept(oldSession, AttemptGrantOut("late", 300)))
        assertFalse(state.ready)
    }

    @Test fun expiryAndSessionBoundaryAlsoRetireAnAlreadyReceivedGrant() {
        var now = 1_000.0
        var session = 1L
        val state = SigninCodeState({ session }, { now })
        state.bind("a@example.test", "reauth")
        state.accept(state.begin()!!, AttemptGrantOut("grant", 300))
        now = 1_300.0
        assertNull(state.takeProof())
        state.accept(state.begin()!!, AttemptGrantOut("new", 300))
        session++
        assertNull(state.takeProof())
    }

    @Test fun anAnswerThatArrivesDuringAnAppLockIsKeptAndOneForAnotherLoginIsNot() = runTest {
        var session = 1L
        var login = 1L
        val state = SigninCodeState({ session }, login = { login })
        // The lock moves the session and retires the state; the login stays.
        assertEquals("new phrase", state.attempt { session++; state.clear(); "new phrase" })
        assertThrows(java.io.IOException::class.java) {
            kotlinx.coroutines.runBlocking { state.attempt { session++; state.clear(); throw java.io.IOException("lost") } }
        }
        assertFalse(state.busy)
        assertThrows(CancellationException::class.java) {
            kotlinx.coroutines.runBlocking { state.attempt { session++; login++; "someone else's" } }
        }
        // Dismissed or moved to another person without a lock: still retired.
        assertThrows(CancellationException::class.java) {
            kotlinx.coroutines.runBlocking { state.attempt { state.clear(); "stale" } }
        }
    }

    @Test fun canceledCredentialResponseCannotPublishOrReuseTheGrant() = runTest {
        val state = SigninCodeState()
        state.bind("a@example.test", "reauth")
        state.accept(state.begin()!!, AttemptGrantOut("one-use", 300))
        val response = CompletableDeferred<String>()
        var published = false
        val request = async(start = CoroutineStart.UNDISPATCHED) {
            state.attempt { proof ->
                assertEquals("one-use", proof?.grant)
                response.await()
            }
            published = true
        }
        assertNull(state.takeProof())
        state.clear()
        state.accept(state.begin()!!, AttemptGrantOut("replacement", 300))
        state.factor = "replacement-factor"
        response.complete("late response")
        try { request.await(); fail("Retired action must be cancelled") }
        catch (_: kotlinx.coroutines.CancellationException) { }
        assertFalse(published)
        assertTrue(state.ready)
        assertEquals("replacement-factor", state.factor)
    }
}
