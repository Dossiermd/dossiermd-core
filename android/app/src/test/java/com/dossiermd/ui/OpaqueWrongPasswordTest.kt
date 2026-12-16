package com.dossiermd.ui

import com.dossiermd.data.InvalidSignInException
import com.dossiermd.data.finishOpaqueSignIn
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.security.TnoCrypto
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Under the password-never-sent sign-in a wrong password is found on the DEVICE: the server
 * answers every start alike, and the check of its answer fails here. That must read as the normal
 * invalid sign-in ([INVALID_SIGNIN], the copy DossierMD's own 401 gets), never as the check's own
 * wording ("OPAQUE envelope authentication failed"). TWIN: iOS App/MainViewModel.swift `login`.
 * Plain JVM over the fixture's real OPAQUE responder: no Android.
 */
class OpaqueWrongPasswordTest {
    private val email = "pat@example.com"
    private val account = FakeOpaqueAccount(email, "right-password")

    private fun answerTo(password: String): Pair<TnoCrypto.OpaqueClientLoginState, String> {
        val state = TnoCrypto.opaqueClientStartLogin(password = password, userIdentity = email)
        return state to TnoCrypto.b64uEncode(account.ke2(state.ke1))
    }

    @Test fun aWrongPasswordFoundOnTheDeviceReadsAsTheNormalInvalidSignIn() {
        val (state, ke2) = answerTo("wrong-password")
        val failure = runCatching { finishOpaqueSignIn(state, ke2) }.exceptionOrNull()
        assertTrue("expected the invalid sign-in, got $failure", failure is InvalidSignInException)
        // The sign-in form shows a failure's own message: it must be the shared sentence.
        assertEquals(
            "We couldn't sign you in. Check your email and password, or reset your password.",
            failure!!.message,
        )
        assertEquals(INVALID_SIGNIN, failure.message)
        // A refusal, not "can't reach": the form must not offer the offline copy for it.
        assertFalse(OfflinePolicy.isUnreachable(failure))
    }

    @Test fun anAnswerThatIsNotASignInAnswerIsTheSameRefusal() {
        val (state, _) = answerTo("right-password")
        assertTrue(runCatching { finishOpaqueSignIn(state, "AAAA") }.exceptionOrNull() is InvalidSignInException)
        assertTrue(runCatching { finishOpaqueSignIn(state, "not base64 !!") }.exceptionOrNull() is InvalidSignInException)
    }

    @Test fun theRightPasswordStillPassesTheCheck() {
        val (state, ke2) = answerTo("right-password")
        assertArrayEquals(account.muk, finishOpaqueSignIn(state, ke2).muk)
    }
}
