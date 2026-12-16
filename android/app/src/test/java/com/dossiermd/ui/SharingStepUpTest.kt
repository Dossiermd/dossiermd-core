package com.dossiermd.ui

import com.dossiermd.data.BreakGlassGrantUpdate
import com.dossiermd.data.StepUpPasskeys
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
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
import java.io.IOException

/** The ONE sharing helper. TWIN: ios/DossierMDTests/SharingStepUpTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class SharingStepUpTest {
    private val owner = RecentAuthOwner("user", "family", "https://server", 1)
    private fun refusal(purpose: String = "sharing") = HttpException(Response.error<Any>(428,
        """{"detail":{"code":"recent_auth_required","purpose":"$purpose"}}""".toResponseBody("application/json".toMediaType())))

    @Before fun clean() { SharingReceipts.clear() }
    @After fun cleanAfter() { SharingReceipts.clear() }

    private fun controller(now: Double = 100.0, onRequired: () -> Unit = {}, proof: () -> RecentAuthReceipt?) =
        RecentAuthController({ owner }, { now }, onRequired) { proof() }

    @Test fun aReceiptRidesAlongAndSeveralSharesPromptOnce() = runBlocking {
        var prompts = 0
        val sent = mutableListOf<String?>()
        val auth = controller { prompts++; RecentAuthReceipt("receipt", 400.0, owner) }
        val first = auth.runSharing { token -> sent += token; if (token == null) throw refusal(); "shared" }
        assertEquals("shared", first)
        assertEquals(listOf(null, "receipt"), sent)
        assertEquals(1, prompts)
        // A second site, a second controller: the receipt outlives the screen that earned it.
        controller { fail("no second prompt"); null }.runSharing { token -> sent += token }
        assertEquals("receipt", sent.last())
    }

    @Test fun aSecond428DoesNotLoopAndAsksAgainNextTime() = runBlocking {
        var prompts = 0
        var sends = 0
        val auth = controller { prompts++; RecentAuthReceipt("receipt", 400.0, owner) }
        try {
            auth.runSharing<Unit> { sends++; throw refusal() }
            fail("a refused receipt must surface")
        } catch (e: LocalWriteRefusal) {
            assertEquals(RECENT_AUTH_SHARING_REQUIRED, e.message)
        }
        assertEquals(2, sends)
        assertEquals(1, prompts)
        assertNull("a refused receipt is not kept", SharingReceipts.live(owner, 100.0))
    }

    @Test fun aHeldReceiptTheServerRefusesPromptsOnceWithTheRequiredCopy() = runBlocking {
        SharingReceipts.store(RecentAuthReceipt("stale", 400.0, owner))
        var required = 0
        val sent = mutableListOf<String?>()
        val auth = controller(onRequired = { required++ }) { RecentAuthReceipt("fresh", 400.0, owner) }
        auth.runSharing { token -> sent += token; if (token == "stale") throw refusal() }
        assertEquals(listOf<String?>("stale", "fresh"), sent)
        assertEquals(1, required)
    }

    @Test fun aBulk428IsNotASharing428AndViceVersa() = runBlocking {
        assertTrue(sharingAuthRequired(428, "recent_auth_required", "sharing"))
        assertFalse(sharingAuthRequired(428, "recent_auth_required", "bulk_egress"))
        assertFalse(recentAuthRequired(428, "recent_auth_required", "sharing"))
        val auth = controller { fail("a bulk 428 never prompts for sharing"); null }
        val bulk = refusal("bulk_egress")
        try { auth.runSharing<Unit> { throw bulk }; fail() } catch (e: HttpException) { assertEquals(bulk, e) }
        // And the bulk flow neither accepts a sharing 428 nor sees the sharing receipt.
        SharingReceipts.store(RecentAuthReceipt("sharing-receipt", 400.0, owner))
        var bulkProofs = 0
        val bulkAuth = RecentAuthController({ owner }, { 100.0 }) { bulkProofs++; RecentAuthReceipt("bulk-receipt", 400.0, owner) }
        var seen: String? = null
        try {
            bulkAuth.run(RecentAuthAction.Backup("family")) { token, _, _ -> seen = token; throw refusal("sharing") }
            fail("a sharing 428 is not a bulk retry")
        } catch (e: HttpException) { assertEquals(428, e.code()) }
        assertEquals("bulk-receipt", seen)
        assertEquals(1, bulkProofs)
    }

    @Test fun aCancelledPromptIsARefusalThatKeepsTheForm() = runBlocking {
        val auth = controller { null }
        var sends = 0
        try {
            auth.runSharing<Unit> { sends++; throw refusal() }
            fail()
        } catch (e: LocalWriteRefusal) {
            assertEquals(RECENT_AUTH_SHARING_CANCELLED, e.message)
        }
        assertEquals("nothing is sent after a declined proof", 1, sends)
        assertFalse(passwordWriteOutcomeUnknown(LocalWriteRefusal(RECENT_AUTH_SHARING_CANCELLED)))
    }

    @Test fun aProofForAnotherOwnerIsNeverSent() = runBlocking {
        val auth = controller { RecentAuthReceipt("receipt", 400.0, owner.copy(user_id = "other")) }
        var sends = 0
        try {
            auth.runSharing<Unit> { sends++; throw refusal() }
            fail()
        } catch (e: LocalWriteRefusal) { assertEquals(RECENT_AUTH_FAILED, e.message) }
        assertEquals(1, sends)
    }

    @Test fun aReceiptNeverCrossesFamilyServerOrSession() = runBlocking {
        SharingReceipts.store(RecentAuthReceipt("receipt", 400.0, owner))
        assertNull(SharingReceipts.live(owner.copy(family_id = "other"), 100.0))
        assertNull(SharingReceipts.live(owner.copy(server_origin = "https://other"), 100.0))
        assertNull(SharingReceipts.live(owner.copy(session_generation = 2), 100.0))
        assertNull(SharingReceipts.live(owner, 400.0))
    }

    @Test fun anUnansweredSendIsOutcomeUnknownNotAFailure() = runBlocking {
        val auth = RecentAuthController({ owner }, { 100.0 }, sendDeadlineMs = 20) { null }
        try {
            auth.runSharing<Unit> { delay(5_000) }
            fail()
        } catch (e: IOException) {
            assertEquals(UNCONFIRMED_WRITE_MESSAGE, e.message)
            assertTrue(passwordWriteOutcomeUnknown(e))
            assertFalse(OfflinePolicy.isTransportFailure(e))
        }
    }

    @Test fun aSealedSendTakesItsOwnLongerDeadline() = runBlocking {
        // The form deadline (20 ms here) would cut a sealed send off; the send's own deadline wins.
        val auth = RecentAuthController({ owner }, { 100.0 }, sendDeadlineMs = 20) { null }
        assertEquals("sealed", auth.runSharing(deadlineMs = 5_000) { delay(200); "sealed" })
        try {
            auth.runSharing<Unit>(deadlineMs = 20) { delay(5_000) }
            fail()
        } catch (e: IOException) {
            assertEquals(UNCONFIRMED_WRITE_MESSAGE, e.message)
        }
    }

    @Test fun sealedSharingCallSitesPassTheLongRequestDeadline() {
        val ui = java.io.File("src/main/java/com/dossiermd/ui")
        assertTrue(java.io.File(ui, "ShareLinkForm.kt").readText()
            .contains("sharing.runSharing(com.dossiermd.data.offline.OfflinePolicy.LONG_REQUEST_DEADLINE_MS)"))
        val doctor = java.io.File(ui, "DoctorSharingFlow.kt").readText()
        assertTrue(doctor.contains("com.dossiermd.data.offline.OfflinePolicy.LONG_REQUEST_DEADLINE_MS"))
        assertTrue(doctor.contains("sharing.runSharing(sendDeadline)"))
    }

    @Test fun thePromptWaitsOutsideTheFormDeadlineAndTheSameKeyRetries() = runBlocking {
        val fake = FakeApi().strict()
            .on("auth/2fa/status", """{"enabled":false}""")
            .onMethod("auth/step-up", "POST", """{"step_up_token":"receipt","expires_at":"2099-01-01T00:00:00Z"}""")
        val repo = fake.repository()
        repo.tokens.save(TokenPair("a.e30.c", "refresh"))
        val owner = recentAuthOwner(repo, "family")
        val state = RecentAuthState(repo, "sharing") { owner }
        val headers = mutableListOf<String?>()
        val keys = mutableSetOf<String>()
        val form = FormWriteState(this)
        val key = "create-key-1"
        form.run("Could not share.", write = {
            state.runSharing { stepUp -> headers += stepUp; keys += key; if (stepUp == null) throw refusal() }
        }, onSuccess = {}, deadlineMs = SHARING_WRITE_DEADLINE_MS)
        try {
            withTimeout(10_000) { while (state.pending == null || state.busy) delay(10) }
            assertTrue(form.busy)
            state.prove("password", "secret", null, StepUpPasskeys { null })
            withTimeout(10_000) { while (form.busy) delay(10) }
            assertEquals(listOf(null, "receipt"), headers)
            assertEquals(1, keys.size)
            assertNull(form.error)
            val sent = com.google.gson.JsonParser.parseString(fake.requestBodies.last { it.second == "auth/step-up" }.third).asJsonObject
            assertEquals("sharing", sent["purpose"].asString)
            assertEquals(1, fake.requests.count { it == "POST auth/step-up" })
        } finally { state.dispose(); fake.stop() }
    }

    @Test fun cancellingThePromptShowsTheCopyAndKeepsTheFormEditable() = runBlocking {
        val fake = FakeApi().strict().on("auth/2fa/status", """{"enabled":false}""")
        val repo = fake.repository()
        repo.tokens.save(TokenPair("a.e30.c", "refresh"))
        val owner = recentAuthOwner(repo, "family")
        val state = RecentAuthState(repo, "sharing") { owner }
        val form = FormWriteState(this)
        var landed = false
        form.run("Could not share.", write = { state.runSharing<Unit> { throw refusal() } }, onSuccess = { landed = true }, deadlineMs = SHARING_WRITE_DEADLINE_MS)
        try {
            withTimeout(10_000) { while (state.pending == null || state.busy) delay(10) }
            state.cancel()
            withTimeout(10_000) { while (form.busy) delay(10) }
            assertEquals(RECENT_AUTH_SHARING_CANCELLED, form.error)
            assertFalse(landed)
            assertNull("a download's announcement is not a form's error", state.announcement)
        } finally { state.dispose(); fake.stop() }
    }

    @Test fun aGrantEditRetriesWithTheReceiptInItsHeader() = runBlocking {
        // A PATCH that widens a break-glass grant reaches as far as creating one.
        val headers = java.util.concurrent.ConcurrentLinkedQueue<String>()
        val fake = FakeApi().onMethodResponse("families/family/break-glass-grants/grant", "PATCH") { request ->
            val token = request.getHeader("X-Step-Up-Token")
            headers += token ?: "none"
            val response = okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json")
            if (token == null) response.setResponseCode(428).setBody("""{"detail":{"code":"recent_auth_required","purpose":"sharing"}}""")
            else response.setBody("""{"id":"grant","member_id":"m","connection_id":"c","sections":[],"delay_hours":0,"include_private":true,"link_expires_days":7,"active":true}""")
        }
        val repo = fake.repository()
        repo.tokens.save(TokenPair("a.e30.c", "refresh"))
        try {
            val grant = controller { RecentAuthReceipt("receipt", 400.0, owner) }.runSharing { stepUp ->
                repo.api.updateBreakGlassGrant("family", "grant", BreakGlassGrantUpdate(include_private = true), stepUp)
            }
            assertTrue(grant.include_private)
            assertEquals(listOf("none", "receipt"), headers.toList())
        } finally { fake.stop() }
    }

    @Test fun sessionEndForgetsTheReceipt() {
        SharingReceipts.store(RecentAuthReceipt("receipt", 400.0, owner))
        runBlocking { LocalPhi.clearAll(org.robolectric.RuntimeEnvironment.getApplication()) }
        assertNull(SharingReceipts.live(owner, 100.0))
    }

    @Test fun aKeyedFormStaysCorrectableAfterACancelledPrompt() = runBlocking {
        val form = FormWriteState(this)
        val snapshot = WriteSnapshot(WriteOwner(null, "", "family", "", "units/family/invitations"), "{}", "key-12345", System.currentTimeMillis())
        form.runKeyed(snapshot, write = { throw LocalWriteRefusal(RECENT_AUTH_SHARING_CANCELLED) }, onSuccess = {}, deadlineMs = SHARING_WRITE_DEADLINE_MS)
        form.awaitFlight()
        assertEquals(WritePhase.FAILED, form.phase)
        assertEquals(RECENT_AUTH_SHARING_CANCELLED, form.error)
        assertFalse("the fields stay open", form.editsLocked)
        assertEquals("the same key goes with the next send", "key-12345", form.snapshot?.key)
    }
}
