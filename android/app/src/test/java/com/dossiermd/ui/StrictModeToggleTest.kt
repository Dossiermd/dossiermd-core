package com.dossiermd.ui

import com.dossiermd.data.StrictTnoIn
import com.dossiermd.data.StrictTnoOut
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import java.io.File
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The strict-mode toggle proves the current password to the server without sending it: the server
 * refuses `POST /auth/strict-tno` changes that carry no proof (the card used to send the bare
 * change). Plain JVM over the fixture's real OPAQUE responder; the dialog itself is Compose.
 * TWIN: web `SecurityCards.tsx` `toggleStrict` ↔ iOS `Screens/SecurityScreen.swift`.
 */
class StrictModeToggleTest {
    private val familyId = "11111111-2222-4333-8444-555555555555"
    private val email = "Pat@Example.com"
    private val account = FakeOpaqueAccount("pat@example.com", "right-password")

    /** A server that answers the first call's `rebind_ke1` and records every body it was sent. */
    private inner class Server(private val challenges: Boolean = true) {
        val sent = mutableListOf<StrictTnoIn>()
        var sealed = 0
        var unlocks = 0

        fun out(body: StrictTnoIn, ke2: String? = null) = StrictTnoOut(
            family_id = body.family_id,
            strict_tno = body.strict_tno ?: false,
            recovery_escrow_active = false,
            has_secret_key = false,
            rebind_ceremony_id = ke2?.let { "ceremony-1" },
            rebind_ke2 = ke2,
        )

        suspend fun change(
            nextStrict: Boolean,
            password: String,
            recoveryCopy: String? = "sealed-copy",
            unlocked: Boolean = true,
        ): StrictTnoOut =
            changeStrictMode(
                familyId = familyId,
                nextStrict = nextStrict,
                email = email,
                password = password,
                hasSecretKey = false,
                currentSecretKey = "",
                unlockKeys = { unlocks++; unlocked },
                challenge = { body ->
                    sent += body
                    out(body, if (challenges) TnoCrypto.b64uEncode(account.ke2(TnoCrypto.b64uDecode(body.rebind_ke1!!))) else null)
                },
                sealRecoveryCopy = { sealed++; recoveryCopy },
                apply = { body -> sent += body; out(body) },
            )
    }

    @Test fun theChangeIsSentOnlyAfterTheServersChallengeWithTheProofItYields() = runBlocking {
        val server = Server()
        val out = server.change(nextStrict = true, password = "right-password")
        assertTrue(out.strict_tno)
        assertEquals(2, server.sent.size)
        val (first, second) = server.sent
        // 1. The challenge request carries the client's first message and NO change.
        assertNotNull(first.rebind_ke1)
        assertEquals(TnoCrypto.OPAQUE_KE1_LEN, TnoCrypto.b64uDecode(first.rebind_ke1!!).size)
        assertNull(first.strict_tno)
        assertNull(first.rebind_blinded_element)
        assertNull(first.rebind_ke3)
        // 2. The change carries the ceremony the server opened and the proof.
        assertEquals(true, second.strict_tno)
        assertEquals("ceremony-1", second.rebind_ceremony_id)
        assertEquals(32, TnoCrypto.b64uDecode(second.rebind_ke3!!).size)
        assertNull(second.rebind_ke1)
        // Turning strict mode ON stores no recovery copy, and seals none.
        assertNull(second.recovery_hsm_wrapped)
        assertEquals(0, server.sealed)
    }

    /** The exchange proves the password only: the enrolled second factor rides the change, built
     *  once and before the challenge, never on the challenge itself. */
    @Test fun theSecondFactorRidesTheChangeNotTheChallenge() = runBlocking {
        val sent = mutableListOf<StrictTnoIn>()
        var built = 0
        changeStrictMode(
            familyId = familyId, nextStrict = true, email = email, password = "right-password",
            hasSecretKey = false, currentSecretKey = "", unlockKeys = { true },
            challenge = { body ->
                sent += body
                StrictTnoOut(
                    familyId, false, false, false,
                    rebind_ceremony_id = "ceremony-1",
                    rebind_ke2 = TnoCrypto.b64uEncode(account.ke2(TnoCrypto.b64uDecode(body.rebind_ke1!!))),
                )
            },
            sealRecoveryCopy = { null },
            apply = { body -> sent += body; StrictTnoOut(familyId, true, false, false) },
            secondFactor = { built++; SecondFactor("123456", null) },
        )
        assertEquals(1, built)
        assertNull(sent.first().totp_code)
        assertEquals("123456", sent.last().totp_code)
        assertNull(sent.last().passkey_handle)
        assertTrue("redacted", "123456" !in sent.last().toString())
    }

    /** A mailed code and a sign-in attempt go with the first step of the password proof, so a
     *  passkey prompt that is closed must come before both of them. */
    @Test fun aCancelledPasskeyPromptStartsNoProof() = runBlocking {
        var started = 0
        val failure = runCatching {
            changeStrictMode(
                familyId = familyId, nextStrict = false, email = email, password = "right-password",
                hasSecretKey = false, currentSecretKey = "", unlockKeys = { started++; true },
                challenge = { started++; StrictTnoOut(familyId, false, false, false) },
                sealRecoveryCopy = { "sealed-copy" },
                apply = { started++; StrictTnoOut(familyId, false, false, false) },
                secondFactor = { throw ReauthPasskeyRefusal("cancelled") },
            )
        }.exceptionOrNull()
        assertTrue(failure is ReauthPasskeyRefusal)
        assertEquals(0, started)
    }

    /** The copy is sealed BEFORE the server's proof starts (that start is a charged sign-in
     *  attempt), and a wrong password still sends no change, so the sealed copy never leaves. */
    @Test fun reEnablingRecoverySealsItsCopyBeforeTheChallengeAndSendsItOnlyWithTheProof() = runBlocking {
        val server = Server()
        server.change(nextStrict = false, password = "right-password")
        val change = server.sent.last()
        assertEquals(false, change.strict_tno)
        assertEquals("sealed-copy", change.recovery_hsm_wrapped)
        assertNotNull(change.rebind_ke3)
        assertEquals(1, server.sealed)
        assertNull("the challenge carries no copy", server.sent.first().recovery_hsm_wrapped)

        val order = mutableListOf<String>()
        changeStrictMode(
            familyId = familyId, nextStrict = false, email = email, password = "right-password",
            hasSecretKey = false, currentSecretKey = "", unlockKeys = { true },
            challenge = { body ->
                order += "challenge"
                server.out(body, TnoCrypto.b64uEncode(account.ke2(TnoCrypto.b64uDecode(body.rebind_ke1!!))))
            },
            sealRecoveryCopy = { order += "seal"; "sealed-copy" },
            apply = { body -> order += "apply"; server.out(body) },
        )
        assertEquals(listOf("seal", "challenge", "apply"), order)

        val refused = Server()
        val failure = runCatching { refused.change(nextStrict = false, password = "wrong-password") }.exceptionOrNull()
        assertTrue("got $failure", failure is StrictModeProofException)
        assertEquals("only the challenge may have been sent", 1, refused.sent.size)
        assertNull(refused.sent.single().recovery_hsm_wrapped)
    }

    @Test fun aWrongPasswordIsRefusedOnTheDeviceAndTheChangeIsNeverSent() = runBlocking {
        val server = Server()
        val failure = runCatching { server.change(nextStrict = true, password = "wrong-password") }.exceptionOrNull()
        assertTrue("got $failure", failure is StrictModeProofException)
        assertEquals("Incorrect current password.", failure!!.message)
        assertEquals("Incorrect current password.", strictModeFailureMessage(failure))
        assertEquals("only the challenge may have been sent", 1, server.sent.size)
        assertNull(server.sent.single().strict_tno)
    }

    @Test fun anAccountWithASecretKeyNamesItInTheRefusal() = runBlocking {
        val failure = runCatching {
            changeStrictMode(
                familyId = familyId, nextStrict = true, email = email, password = "right-password",
                hasSecretKey = true, currentSecretKey = "DM3-AAAAAA-AAAAAA-AAAAAA-AAAAAA",
                unlockKeys = { true },
                challenge = { body ->
                    StrictTnoOut(
                        familyId, false, false, true,
                        rebind_ceremony_id = "ceremony-1",
                        rebind_ke2 = TnoCrypto.b64uEncode(account.ke2(TnoCrypto.b64uDecode(body.rebind_ke1!!))),
                    )
                },
                sealRecoveryCopy = { null },
                apply = { error("the change was sent without a proof") },
            )
        }.exceptionOrNull()
        assertEquals("Incorrect current password or Secret Key.", failure?.message)
    }

    /** Locked keys are opened in place, before the copy is sealed; the person is not sent away to
     *  sign in again. Turning strict mode ON needs no keys and opens none. */
    @Test fun reEnablingRecoveryUnlocksTheKeysFirstAndCompletes() = runBlocking {
        val order = mutableListOf<String>()
        val server = Server()
        changeStrictMode(
            familyId = familyId, nextStrict = false, email = email, password = "right-password",
            hasSecretKey = false, currentSecretKey = "",
            unlockKeys = { order += "unlock"; true },
            challenge = { body ->
                order += "challenge"
                server.out(body, TnoCrypto.b64uEncode(account.ke2(TnoCrypto.b64uDecode(body.rebind_ke1!!))))
            },
            sealRecoveryCopy = { order += "seal"; "sealed-copy" },
            apply = { body ->
                order += "apply"
                assertEquals("sealed-copy", body.recovery_hsm_wrapped)
                server.out(body)
            },
        )
        assertEquals(listOf("unlock", "seal", "challenge", "apply"), order)

        server.change(nextStrict = true, password = "right-password")
        assertEquals(0, server.unlocks)
    }

    @Test fun aWrongPasswordFoundWhileUnlockingReadsLikeOneInTheExchange() = runBlocking {
        val server = Server()
        val failure = runCatching {
            changeStrictMode(
                familyId = familyId, nextStrict = false, email = email, password = "wrong-password",
                hasSecretKey = false, currentSecretKey = "",
                unlockKeys = { throw com.dossiermd.security.OpaqueAccount.WrongPasswordException() },
                challenge = { body -> server.sent += body; server.out(body) },
                sealRecoveryCopy = { error("sealed without keys") },
                apply = { error("the change was sent without a proof") },
            )
        }.exceptionOrNull()
        assertEquals("Incorrect current password.", failure?.message)
        assertTrue("no second attempt may be started", server.sent.isEmpty())
    }

    /** Re-enabling recovery with keys that cannot be opened here used to
     *  send the change with no recovery copy. It is refused before anything is sent. */
    @Test fun reEnablingRecoveryWithKeysThatStayLockedIsRefusedBeforeAnythingIsSent() = runBlocking {
        val server = Server()
        val failure = runCatching {
            server.change(nextStrict = false, password = "right-password", unlocked = false)
        }.exceptionOrNull()
        assertTrue("got $failure", failure is StrictModeRecoveryException)
        assertEquals(STRICT_RECOVERY_LOCKED, strictModeFailureMessage(failure!!))
        assertTrue("nothing may be sent", server.sent.isEmpty())
        assertEquals(0, server.sealed)
    }

    /** A recovery copy that cannot be built used to stop the flow AFTER the challenge,
     *  leaving the server's charged proof start unsettled (five lock the account). Every local
     *  failure now happens before the server is asked anything: no start call, nothing charged. */
    @Test fun aRecoveryCopyThatCannotBeBuiltStartsNoServerChallenge() = runBlocking {
        val server = Server()
        val failure = runCatching {
            server.change(nextStrict = false, password = "right-password", recoveryCopy = null)
        }.exceptionOrNull()
        assertTrue("got $failure", failure is StrictModeRecoveryException)
        assertEquals(STRICT_RECOVERY_LOCKED, failure!!.message)
        assertTrue("no server start may be sent: ${server.sent}", server.sent.isEmpty())
        assertEquals(1, server.sealed)

        // A copy that throws (no recovery key on this server) is refused the same way.
        var started = false
        val unavailable = runCatching {
            changeStrictMode(
                familyId = familyId, nextStrict = false, email = email, password = "right-password",
                hasSecretKey = false, currentSecretKey = "", unlockKeys = { true },
                challenge = { body -> started = true; server.out(body) },
                sealRecoveryCopy = { throw StrictModeRecoveryException(STRICT_RECOVERY_UNAVAILABLE) },
                apply = { error("the change was sent without a recovery copy") },
            )
        }.exceptionOrNull()
        assertEquals(STRICT_RECOVERY_UNAVAILABLE, unavailable?.message)
        assertTrue("no server start may be sent", !started)

        // Turning strict mode ON needs no unlocked keys.
        val on = Server()
        assertTrue(on.change(nextStrict = true, password = "right-password", unlocked = false).strict_tno)
    }

    /** A server with no 72-hour recovery has no copy to store: leaving strict mode opens no keys and
     *  seals nothing, but still proves the password. */
    @Test fun leavingStrictModeOnAServerWithoutRecoverySealsNothing() = runBlocking {
        val sent = mutableListOf<StrictTnoIn>()
        changeStrictMode(
            familyId = familyId, nextStrict = false, email = email, password = "right-password",
            hasSecretKey = false, currentSecretKey = "",
            unlockKeys = { error("no keys are needed") },
            challenge = { body ->
                sent += body
                StrictTnoOut(
                    familyId, true, false, false,
                    rebind_ceremony_id = "ceremony-1",
                    rebind_ke2 = TnoCrypto.b64uEncode(account.ke2(TnoCrypto.b64uDecode(body.rebind_ke1!!))),
                )
            },
            sealRecoveryCopy = { error("no copy is sealed") },
            apply = { body -> sent += body; StrictTnoOut(familyId, false, false, false) },
            noServerRecovery = true,
        )
        assertEquals(false, sent.last().strict_tno)
        assertNull(sent.last().recovery_hsm_wrapped)
        assertNotNull(sent.last().rebind_ke3)
    }

    /** Parity fix: web said "Unlock your vault before re-enabling 72-hour recovery escrow." for
     *  locked keys. All three clients now show this one sentence. */
    @Test fun theLockedKeysSentenceIsSharedWithTheWebCard() {
        assertEquals(
            "Your encryption keys aren't unlocked on this device. Sign in again, then turn on 72-hour recovery.",
            STRICT_RECOVERY_LOCKED,
        )
        val card = webSource("components/SecurityCards.tsx")
        assertTrue("the web card no longer exports the locked-keys sentence", "\"$STRICT_RECOVERY_LOCKED\"" in card)
        assertTrue("the web card still has its old locked-keys sentence", "Unlock your vault before re-enabling" !in card)
    }

    @Test fun theUnavailableSentenceIsTheWebCards() {
        assertEquals("72-hour recovery is not available on this server.", STRICT_RECOVERY_UNAVAILABLE)
        assertTrue("\"$STRICT_RECOVERY_UNAVAILABLE\"" in webSource("components/SecurityCards.tsx"))
        assertEquals(
            STRICT_RECOVERY_UNAVAILABLE,
            strictModeFailureMessage(StrictModeRecoveryException(STRICT_RECOVERY_UNAVAILABLE)),
        )
    }

    /** No sign-in record, no challenge: the change goes without a proof and the server decides. */
    @Test fun anAccountTheServerDoesNotChallengeSendsTheChangeWithoutAProof() = runBlocking {
        val server = Server(challenges = false)
        server.change(nextStrict = true, password = "any-password")
        val change = server.sent.last()
        assertEquals(true, change.strict_tno)
        assertNull(change.rebind_ceremony_id)
        assertNull(change.rebind_ke3)
    }

    @Test fun failuresNeverShowRawText() {
        assertEquals("Could not save this change. Try again.", strictModeFailureMessage(java.io.IOException("socket closed: 10.0.0.4")))
        assertEquals(VaultCustody.PIN_MISMATCH_MESSAGE, strictModeFailureMessage(VaultCustody.ServerKeyPinMismatchException()))
    }

    // --- the labels are the web card's, byte for byte ------------------------------------------

    private fun webSource(path: String): String =
        sequenceOf(File("../web/src/$path"), File("../../web/src/$path")).first { it.isFile }.readText()

    @Test fun custodyLabelsAreTheWebCardsLabels() {
        val card = webSource("components/SecurityCards.tsx")
        listOf(
            "label=\"$CUSTODY_CARD_TITLE\"",
            "label=\"$STRICT_PROMPT_PASSWORD_LABEL\"",
            "label=\"$STRICT_PROMPT_SECRET_KEY_LABEL\"",
            "\"$CUSTODY_STANDARD_NOTE\"",
            "\"$CUSTODY_RECOVERY_ACTIVE\"",
            "\"$CUSTODY_RECOVERY_ACTIVE_NOTE\"",
            "\"$CUSTODY_RECOVERY_OFF\"",
            "\"$CUSTODY_RECOVERY_OFF_NOTE\"",
            "\"$CUSTODY_TURN_OFF_RECOVERY\"",
            "\"$CUSTODY_TURN_ON_RECOVERY\"",
            "\"$CUSTODY_ALLOW_ASSISTANTS\"",
            "\"$STRICT_PROMPT_DESCRIPTION_ON\"",
            "\"$STRICT_PROMPT_DESCRIPTION_OFF\"",
            "\"$STRICT_PROMPT_DESCRIPTION_ALLOW\"",
            "\"$STRICT_PROMPT_PROOF\"",
            "\"$SECRET_KEY_TITLE\"",
            "\"$SECRET_KEY_ON\"",
            "\"$SECRET_KEY_NOTE\"",
            "\"$SECRET_KEY_ADD\"",
            "\"$SECRET_KEY_REPLACE\"",
            "\"$STRICT_WRONG_PASSWORD\"",
            "\"$STRICT_WRONG_PASSWORD_OR_KEY\"",
            "\"$STRICT_UPDATE_FAILED\"",
            "\"$STRICT_RECOVERY_LOCKED\"",
            "\"$STRICT_RECOVERY_UNAVAILABLE\"",
        ).forEach { assertTrue("the web card no longer says $it", it in card) }
        assertTrue("label=\"$SECRET_KEY_FIELD_LABEL\"" in webSource("pages/LoginPage.tsx"))
    }
}
