package com.dossiermd.ui

import com.dossiermd.data.LeaveFamilyRequest
import com.dossiermd.data.MemberDeleteRequest
import com.dossiermd.data.MemberDto
import com.dossiermd.data.MoveOutRequest
import com.dossiermd.data.SharingPolicyUpdate
import com.dossiermd.data.StepUpPasskeys
import com.dossiermd.data.StepUpPasskeysUnavailable
import com.dossiermd.data.TokenPair
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.mockwebserver.MockResponse
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response
import java.util.concurrent.ConcurrentLinkedQueue

/** Client-side account-security checks. TWIN: ios/DossierMDTests/AuditClientTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class AuditClientTest {
    private val assertion = """{"id":"credential","type":"public-key"}"""
    private fun http(status: Int, body: String) =
        HttpException(Response.error<Any>(status, body.toResponseBody("application/json".toMediaType())))
    private val json = "application/json"

    @Before fun clean() { SharingReceipts.clear() }
    @After fun cleanAfter() { SharingReceipts.clear() }

    // --- The one passkey re-auth helper -------------------------------------------------

    @Test fun aPasskeyOnlyAccountIsAskedOnceThenSendsThePasskeyWithThePassword() = runBlocking {
        val begins = ConcurrentLinkedQueue<String>()
        val fake = FakeApi().onMethodResponse("auth/step-up/passkey/begin", "POST") { request ->
            begins += request.body.readUtf8()
            MockResponse().setHeader("Content-Type", json).setBody("""{"handle":"h-1","options":{"challenge":"c"}}""")
        }
        try {
            val state = ReauthPasskeyState(fake.service(), StepUpPasskeys { assertion })
            val sent = mutableListOf<ReauthPasskeyProof?>()
            try {
                state.send("family") { proof -> sent += proof; throw http(400, """{"detail":{"code":"passkey_required","message":"x"}}""") }
                fail("the refusal surfaces")
            } catch (e: HttpException) {
                assertEquals(PASSKEY_REQUIRED, reauthFactorMessage(e))
            }
            assertTrue(state.needed)
            assertEquals(listOf<ReauthPasskeyProof?>(null), sent)
            assertTrue("no ceremony before the server asked", begins.isEmpty())
            assertEquals(SHARING_WRITE_DEADLINE_MS, state.writeDeadlineMs)
            state.send("family") { proof -> sent += proof }
            assertEquals("h-1", sent.last()?.handle)
            assertEquals(JsonParser.parseString(assertion), sent.last()?.assertion)
            val begin = JsonParser.parseString(begins.single()).asJsonObject
            assertEquals("reauth", begin["purpose"].asString)
            assertEquals("family", begin["family_id"].asString)
            assertEquals("ReauthPasskeyProof([redacted])", sent.last().toString())
        } finally { fake.stop() }
    }

    // The apps know up front, like web: `/me.mfa_enrolled` with the authenticator app off.
    @Test fun aPasskeyOnlyAccountIsKnownUpFrontAndSendsThePasskeyTheFirstTime() = runBlocking {
        val me = testSession().me
        assertTrue(passkeyNeededUpFront(me.copy(mfa_enrolled = true), false))
        assertFalse("an authenticator app answers instead", passkeyNeededUpFront(me.copy(mfa_enrolled = true), true))
        assertFalse("an unknown 2FA status says nothing", passkeyNeededUpFront(me.copy(mfa_enrolled = true), null))
        assertFalse(passkeyNeededUpFront(me.copy(mfa_enrolled = true, is_demo = true), false))
        assertFalse("an older /me says nothing", passkeyNeededUpFront(me.copy(mfa_enrolled = null), false))
        assertFalse(passkeyNeededUpFront(null, false))
        assertEquals("You'll also confirm with your passkey.", REAUTH_PASSKEY_NOTE)
        val fake = FakeApi().on("auth/step-up/passkey/begin", """{"handle":"h-first","options":{}}""")
        try {
            val state = ReauthPasskeyState(fake.service(), StepUpPasskeys { assertion })
            state.knownUpFront = true
            assertTrue(state.needed)
            assertEquals(SHARING_WRITE_DEADLINE_MS, state.writeDeadlineMs)
            assertEquals("h-first", state.send("family") { proof -> proof?.handle })
        } finally { fake.stop() }
    }

    // The passkey send adds no deadline of its own, since `call` may hold a further
    // person-facing prompt (claim mint's sharing step-up). The caller's FormWriteState bounds it.
    @Test fun aPasskeySendSetsNoDeadlineOfItsOwn() = kotlinx.coroutines.test.runTest {
        val fake = FakeApi().on("auth/step-up/passkey/begin", """{"handle":"h-slow","options":{}}""")
        try {
            val state = ReauthPasskeyState(fake.service(), StepUpPasskeys { assertion })
            runCatching { state.send("family") { throw http(400, """{"detail":{"code":"passkey_required"}}""") } }
            val handle = state.send("family") { proof ->
                kotlinx.coroutines.delay(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS + 60_000)
                proof?.handle
            }
            assertEquals("h-slow", handle)
        } finally { fake.stop() }
    }

    // A deadline around the move-out is not a disposal; the move-out may have committed.
    @Test fun aMoveOutDeadlineReadsAsUnconfirmedNotSilence() = runBlocking {
        val timeout = runCatching { kotlinx.coroutines.withTimeout(1) { kotlinx.coroutines.delay(1_000) } }.exceptionOrNull()!!
        assertTrue(timeout is kotlinx.coroutines.TimeoutCancellationException)
        assertEquals(MOVE_OUT_UNCONFIRMED, moveOutFailureMessage(timeout))
        assertEquals(OFFLINE_WRITE_MESSAGE, moveOutFailureMessage(com.dossiermd.data.offline.KnownOfflineException()))
        // A lost answer may have made the new family, whose phrase went with it.
        assertEquals(MOVE_OUT_UNCONFIRMED, moveOutFailureMessage(java.io.IOException("reset")))
        assertEquals(MOVE_OUT_UNCONFIRMED, moveOutFailureMessage(http(503, """{"detail":"no"}""")))
        assertNull(moveOutFailureMessage(kotlinx.coroutines.CancellationException("disposed")))
        assertEquals("You don't have permission to move this person out.", moveOutFailureMessage(http(403, """{"detail":"no"}""")))
        assertEquals(PASSKEY_REQUIRED, moveOutFailureMessage(http(400, """{"detail":{"code":"passkey_required","message":"x"}}""")))
    }

    // Every request carrying a password or a passkey assertion prints redacted.
    @Test fun reauthRequestsNeverPrintTheirCredentials() {
        val proof = JsonParser.parseString(assertion).asJsonObject
        for (body in listOf<Any>(
            MemberDeleteRequest(password = "secret-pw", passkey_handle = "h", passkey_assertion = proof),
            MoveOutRequest(password = "secret-pw", passkey_handle = "h", passkey_assertion = proof),
            LeaveFamilyRequest(stays = "everything", password = "secret-pw", passkey_handle = "h", passkey_assertion = proof),
            com.dossiermd.data.FamilyEraseRequest(password = "secret-pw", confirm = "DELETE", passkey_assertion = proof),
            com.dossiermd.data.CloseAccountRequest(password = "secret-pw", passkey_assertion = proof),
            com.dossiermd.data.ClaimGrantCreate("login", "secret-pw", passkey_assertion = proof),
            com.dossiermd.data.RecoveryReissueRequest("secret-pw", passkey_assertion = proof),
            com.dossiermd.data.ApiTokenCreate(name = "k", current_password = "secret-pw", passkey_assertion = proof),
            com.dossiermd.data.PasskeyRegisterBeginRequest(current_password = "secret-pw", passkey_assertion = proof),
            com.dossiermd.data.ResetHoldCancelRequest(current_password = "secret-pw", passkey_assertion = proof, attempt_grant = "g"),
        )) {
            val printed = body.toString()
            assertEquals("${body.javaClass.simpleName}([redacted])", printed)
        }
    }

    @Test fun aCancelledOrMissingPasskeySendsNothing() = runBlocking {
        val fake = FakeApi().on("auth/step-up/passkey/begin", """{"handle":"h","options":{}}""")
        try {
            for ((passkeys, copy) in listOf(
                StepUpPasskeys { null } to PASSKEY_FACTOR_CANCELLED,
                StepUpPasskeys { throw StepUpPasskeysUnavailable() } to PASSKEY_FACTOR_UNAVAILABLE,
            )) {
                val state = ReauthPasskeyState(fake.service(), passkeys)
                runCatching { state.send("family") { throw http(400, """{"detail":{"code":"passkey_required"}}""") } }
                var called = false
                try {
                    state.send("family") { called = true }
                    fail("a cancelled ceremony refuses")
                } catch (e: ReauthPasskeyRefusal) {
                    assertEquals(copy, e.message)
                    assertEquals(copy, reauthRefusalMessage(e))
                }
                assertFalse(called)
            }
        } finally { fake.stop() }
    }

    @Test fun aPhoneWithoutPasskeysStartsNoCheck() = runBlocking {
        val fake = FakeApi().on("auth/step-up/passkey/begin", """{"handle":"h","options":{}}""")
        try {
            val refusal = runCatching {
                reauthPasskeyProof(fake.service(), "family", StepUpPasskeys(supported = false) { fail("no prompt"); null })
            }.exceptionOrNull()
            assertEquals(PASSKEY_FACTOR_UNAVAILABLE, (refusal as ReauthPasskeyRefusal).message)
            assertTrue(fake.requests.isEmpty())
        } finally { fake.stop() }
    }

    @Test fun reauthRefusalsReadLikeLeave() {
        assertEquals("That password didn't match.", reauthRefusalMessage(http(400, """{"detail":"current password is required"}""")))
        assertEquals("That password didn't match.", reauthRefusalMessage(http(400, """{"detail":"current password is incorrect"}""")))
        assertEquals("Invalid code. Try again.", reauthRefusalMessage(http(400, """{"detail":"invalid two-factor code"}""")))
        assertEquals(SIGN_IN_SETTINGS_CHANGED, reauthRefusalMessage(http(409, """{"detail":"Your sign-in settings changed. Please try again."}""")))
        assertEquals(RECENT_AUTH_FAILED, reauthRefusalMessage(http(400, """{"detail":{"code":"reauth_failed","message":"x"}}""")))
        assertNull(reauthRefusalMessage(http(409, """{"detail":{"code":"person_has_login"}}""")))
        assertTrue(isPasskeyRequired(http(400, """{"detail":{"code":"passkey_required"}}""")))
        assertFalse(isPasskeyRequired(http(409, """{"detail":{"code":"passkey_required"}}""")))
    }

    // --- Move-out, person delete and the security-review routes: the re-auth body on the wire ---

    @Test fun personDeleteSendsTheReauthBodyOnTheDelete() = runBlocking {
        val bodies = ConcurrentLinkedQueue<String>()
        val fake = FakeApi().onMethodResponse("families/$FAMILY_ID/members/mem-2", "DELETE") { request ->
            bodies += request.body.readUtf8()
            MockResponse().setResponseCode(202).setHeader("Content-Type", json).setBody("""{"request_id":"r"}""")
        }
        try {
            val proof = JsonParser.parseString(assertion).asJsonObject
            val response = fake.service().deleteMember(FAMILY_ID, "mem-2",
                MemberDeleteRequest(password = "pw", totp_code = "123456", passkey_handle = "h", passkey_assertion = proof))
            assertEquals(202, response.code())
            val body = JsonParser.parseString(bodies.single()).asJsonObject
            assertEquals("pw", body["password"].asString)
            assertEquals("123456", body["totp_code"].asString)
            assertEquals("h", body["passkey_handle"].asString)
            assertEquals(proof, body["passkey_assertion"])
            // Without a passkey, the passkey pair stays off the wire (the server needs both or neither).
            fake.service().deleteMember(FAMILY_ID, "mem-2", MemberDeleteRequest(password = "pw"))
            val plain = JsonParser.parseString(bodies.last()).asJsonObject
            assertFalse(plain.has("passkey_handle") || plain.has("passkey_assertion"))
        } finally { fake.stop() }
    }

    @Test fun moveOutAndLeaveCarryTheSameReauthFields() {
        val gson = com.google.gson.Gson()
        val move = gson.toJsonTree(MoveOutRequest(create_connection = true, retention = "full_copy", password = "pw",
            totp_code = "1", passkey_handle = "h", passkey_assertion = JsonParser.parseString(assertion).asJsonObject)).asJsonObject
        assertEquals(setOf("create_connection", "retention", "password", "totp_code", "passkey_handle", "passkey_assertion"), move.keySet())
        val leave = gson.toJsonTree(LeaveFamilyRequest(stays = "everything", password = "pw", passkey_handle = "h",
            passkey_assertion = JsonParser.parseString(assertion).asJsonObject)).asJsonObject
        assertEquals("h", leave["passkey_handle"].asString)
        val apiToken = gson.toJsonTree(com.dossiermd.data.ApiTokenCreate(name = "k", current_password = "pw")).asJsonObject
        assertFalse("an absent passkey is omitted, never null", apiToken.has("passkey_handle") || apiToken.has("passkey_assertion"))
        assertEquals("Confirm it's you. Your new family gets its own recovery phrase.", MOVE_OUT_REAUTH_HINT)
        assertEquals("Deleting a person can't be undone. Enter your password to confirm.", PERSON_DELETE_REAUTH)
    }

    @Test fun aClaimPermissionAsksForThePasskeyByCode() {
        assertEquals(PASSKEY_REQUIRED, claimPermissionError(http(400, """{"detail":{"code":"passkey_required","message":"x"}}"""), mint = true))
        assertEquals(RECENT_AUTH_FAILED, claimPermissionError(http(400, """{"detail":{"code":"reauth_failed","message":"x"}}"""), mint = true))
    }

    @Test fun eraseCloseAndClaimCarryThePasskeyPair() {
        val gson = com.google.gson.Gson()
        val proof = JsonParser.parseString(assertion).asJsonObject
        for (body in listOf(
            com.dossiermd.data.FamilyEraseRequest(password = "pw", confirm = "DELETE", passkey_handle = "h", passkey_assertion = proof),
            com.dossiermd.data.CloseAccountRequest(password = "pw", passkey_handle = "h", passkey_assertion = proof),
            com.dossiermd.data.ClaimGrantCreate("login", "pw", passkey_handle = "h", passkey_assertion = proof),
            com.dossiermd.data.RecoveryReissueRequest("pw", passkey_handle = "h", passkey_assertion = proof),
        )) {
            val json = gson.toJsonTree(body).asJsonObject
            assertEquals(body.javaClass.simpleName, "h", json["passkey_handle"].asString)
            assertEquals(body.javaClass.simpleName, proof, json["passkey_assertion"])
        }
    }

    // --- Widening automatic family sharing goes through the sharing step-up ----------------

    @Test fun aWideningPolicyChangeRetriesWithTheReceiptInItsHeader() = runBlocking {
        val headers = ConcurrentLinkedQueue<String>()
        val fake = FakeApi().onMethodResponse("families/family/sharing-policy", "PUT") { request ->
            val token = request.getHeader("X-Step-Up-Token")
            headers += token ?: "none"
            val response = MockResponse().setHeader("Content-Type", json)
            if (token == null) response.setResponseCode(428).setBody("""{"detail":{"code":"recent_auth_required","purpose":"sharing"}}""")
            else response.setBody("""{"id":"policy","family_id":"family","enabled":true,"max_degree":2,"only_hereditary":false,"receive_history_alerts":true}""")
        }
        val repo = fake.repository()
        repo.tokens.save(TokenPair("a.e30.c", "refresh"))
        val owner = RecentAuthOwner("user", "family", "https://server", 1)
        try {
            val auth = RecentAuthController({ owner }, { 100.0 }) { RecentAuthReceipt("receipt", 400.0, owner) }
            val policy = auth.runSharing { stepUp -> repo.api.updateSharingPolicy("family", SharingPolicyUpdate(enabled = true, max_degree = 2, only_hereditary = false, receive_history_alerts = true), stepUp) }
            assertTrue(policy.enabled)
            assertEquals(listOf("none", "receipt"), headers.toList())
        } finally { fake.stop() }
    }

    // --- A paused-for-review schedule's 409 says the server's words ----------------------

    @Test fun aResumeRefusedForReviewShowsTheServerMessage() {
        val message = "The saved report's sections changed. Only the person who set up this schedule can resume it."
        assertEquals(message, friendlyWriteError(http(409, """{"detail":{"code":"report_review_required","message":"$message"}}"""), "fallback"))
    }

    // --- Role changes and emergency access ------------------------------------------------

    @Test fun anAdminsRaiseIsSentForConfirmation() {
        assertEquals("Sent to an owner to confirm.", roleChangeMessage("admin"))
        assertNull(roleChangeMessage(null))
        assertEquals(PENDING_EMAIL_UNVERIFIED, pendingRoleError(409, """{"detail":{"code":"email_unverified","message":"They need to verify their email address before you can confirm this role."}}"""))
    }

    @Test fun emergencyAccessCopyAndSubjectRule() {
        assertEquals("Emergency access is turned off.", BREAK_GLASS_OFF_MESSAGE)
        assertTrue(breakGlassOff(http(404, """{"detail":"feature not available"}""")))
        assertFalse(breakGlassOff(http(404, """{"detail":"grant not found"}""")))
        assertEquals(BREAK_GLASS_OFF_MESSAGE, grantFailureMessage(http(404, """{"detail":"feature not available"}""")))
        assertEquals("Only Maya can include their private records.", includePrivateSubjectOnly("Maya"))
        assertEquals("Emergency access about you", BREAK_GLASS_ABOUT_YOU)
        assertTrue(privateNeedsSubject(MemberDto("m", "Maya", user_id = "other", is_self = false)))
        assertFalse("your own person", privateNeedsSubject(MemberDto("m", "Me", user_id = "me", is_self = true)))
        assertFalse("a managed person", privateNeedsSubject(MemberDto("m", "Kid")))
    }

    // --- Upload consent and attachment budget --------------------------------------------

    @Test fun anUploaderWhoHasNotAgreedIsNotTheCallersConsentPrompt() {
        assertEquals(
            "The person who added this photo hasn't agreed to send photos to the AI service. They can turn it on in their own settings, or describe the meal instead.",
            estimateErrorMessage(409, """{"detail":"ai_photo_uploader_consent_required"}"""),
        )
    }

    @Test fun anAttachmentBudgetRefusalIsATryAgainInTheServersWords() {
        val tooMany = "Too many attempts. Please wait a moment and try again."
        assertEquals(tooMany, readFailureMessage(http(429, """{"detail":"$tooMany"}"""), "fallback"))
        val busy = "This is busy right now. Try again in 1 second."
        assertEquals(busy, readFailureMessage(http(503, """{"detail":{"code":"resource_busy","message":"$busy"}}"""), "fallback"))
        assertNull(readRetryLaterMessage(http(404, """{"detail":"not found"}""")))
        assertNull(readRetryLaterMessage(http(503, """{"detail":{"code":"other"}}""")))
    }
}
