package com.dossiermd.ui

import com.dossiermd.data.OpaqueRegisterFinishIn
import com.dossiermd.data.PendingSignup
import com.dossiermd.security.TnoCrypto
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper

/**
 * Once `/auth/opaque/register/finish` has made the account, its one-time recovery phrase reaches
 * the screen whatever happens next on this device, and the finish runs in the view model so a
 * rotation cannot drop it. TWIN: iOS TnoCryptoTwinTests `testSignUpKeepsThePhraseWhenTheDeviceCannotKeepTheSession`.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class SignUpPhraseSafetyTest {
    private lateinit var api: FakeApi
    private val phrase = "alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima " +
        "mike november oscar papa quebec romeo sierra tango uniform victor whiskey xray"

    @Before fun setup() { api = FakeApi() }
    @After fun stop() { api.stop() }

    /** No signed key epoch: the keys cannot be kept, which used to throw the phrase away. */
    private fun pending() = PendingSignup(
        email = "new@example.test",
        needsCode = true,
        finishIn = OpaqueRegisterFinishIn(
            ceremony_id = "c-1", opaque_record = "r", pub_user_kem = "k", pub_user_sign = "s",
            wrapped_user_keys = "w", pub_vault = "v", pub_vault_private = "vp", wrapped_vk = "wv",
            recovery_wrapped = "rw", kc_std = "a", kc_priv = "b",
        ),
        bundle = TnoCrypto.VaultKeyBundle(familyId = "fam-1", keyEpoch = 1, dkStandard = ByteArray(32) { 7 }),
        recoveryPhrase = phrase,
        epoch = null,
    )

    private fun finishAnswersWithASession() =
        api.on("auth/opaque/register/finish", """{"access_token":"a-1","refresh_token":"r-1","token_type":"bearer"}""")

    @Test fun thePhraseComesBackWhenTheDeviceCannotKeepTheKeys() = runBlocking {
        finishAnswersWithASession()
        val repo = api.repository()
        val step = pending()

        val outcome = repo.finishSignup(step, emailCode = "123456")

        assertEquals(phrase, outcome.recoveryPhrase)
        assertTrue(outcome.signInRequired)
        // The server key check refused the keys: its own warning is kept for the sign-in screen.
        assertEquals(com.dossiermd.security.VaultCustody.PIN_UNVERIFIED_MESSAGE, outcome.keyProblem)
        assertNull(outcome.session)
        // No keys, no session: the tokens the finish answered with are not kept.
        assertFalse(repo.hasSession())
        assertTrue(step.bundle.dkStandard.all { it == 0.toByte() })
    }

    @Test fun aSignUpThatCannotKeepItsSessionForAnotherReasonAsksForASignIn() {
        val vm = testViewModel(api.repository())
        vm.signedUp(com.dossiermd.data.RegisterOutcome(session = null, recoveryPhrase = phrase, signInRequired = true))
        assertEquals(SIGNUP_SIGN_IN_AFTER, vm.loginError)
    }

    @Test fun aRefusedFinishIsKeptInTheViewModelForTheScreen() {
        api.on("auth/opaque/register/finish", """{"detail":{"code":"code_invalid"}}""", statusCode = 400)
        val vm = testViewModel(api.repository())
        val step = pending()
        vm.signupPending = step
        vm.finishSignup(step, "000000")
        val deadline = System.currentTimeMillis() + 10_000
        while (vm.signupFinishFailure == null && System.currentTimeMillis() < deadline) {
            ShadowLooper.idleMainLooper()
            Thread.sleep(10)
        }
        assertNotNull(vm.signupFinishFailure)
        assertTrue(vm.signupFinishFailure!!.step === step)
        assertTrue(vm.signupPending === step)
        assertNull(vm.signupDone)
    }

    @Test fun theViewModelFinishesTheSignUpAndAsksForASignInAfterThePhrase() {
        finishAnswersWithASession()
        val vm = testViewModel(api.repository())
        val step = pending()
        vm.signupPending = step
        vm.finishSignup(step, "123456")
        val deadline = System.currentTimeMillis() + 10_000
        while (vm.signupDone == null && vm.signupFinishFailure == null && System.currentTimeMillis() < deadline) {
            ShadowLooper.idleMainLooper()
            Thread.sleep(10)
        }

        assertNull(vm.signupFinishFailure)
        assertNotNull(vm.signupDone)
        val done = vm.signupDone!!
        assertEquals(phrase, done.recoveryPhrase)
        assertNull(vm.signupPending)
        assertFalse(vm.signupFinishing)
        vm.signedUp(done)
        assertEquals(com.dossiermd.security.VaultCustody.PIN_UNVERIFIED_MESSAGE, vm.loginError)
        assertNull(vm.signupDone)
    }
}
