package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.GrantCustodyTest
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.FamilyKeyBlock
import com.dossiermd.data.FamilyKeyChange
import com.dossiermd.data.FamilyMemberKeyOut
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.PendingFamilyKeyOut
import com.dossiermd.data.PinLock
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.VaultKeysOut
import com.dossiermd.data.VaultUnlockPrompt
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.notify.notificationDeliveryText
import com.dossiermd.security.OpaqueAccount
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import com.google.gson.Gson
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/** A new recovery phrase that only this phone holds, as while a key change runs or its phrase waits
 *  to be saved. */
internal fun publishUnsavedPhrase(done: Boolean = true) = FamilyKeyChange.publish(
    FamilyKeyChange.Pending(
        "family-1", "attempt-1", "alpha bravo", done, "user-1", TnoCrypto.VaultKeyBundle("family-1", 2, ByteArray(32)),
    ),
)

/**
 * A family's keys change: the owner's phone makes the new ones, every other phone asks for the
 * password. TWIN: web familyKeyChange.test.ts ↔ iOS FamilyKeyChangeTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class FamilyKeyChangeTest {
    @get:Rule val compose = createComposeRule()

    private val app = RuntimeEnvironment.getApplication()
    private val gson = Gson()
    private val family = "00000000-0000-4000-8000-0000000000a1"
    private val owner = "00000000-0000-4000-8000-0000000000b1"
    private val relative = "00000000-0000-4000-8000-0000000000b2"
    private val email = "robert@example.test"
    private val password = "correct horse battery"
    private val account = FakeOpaqueAccount(email, password)
    private val xwingSeed = ByteArray(32) { (it + 1).toByte() }
    private val edSeed = ByteArray(32) { (it + 33).toByte() }
    private val own = TnoCrypto.xwingKeygenDerand(xwingSeed)
    private val other = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x55 })
    private val recovery = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x51 })
    private val path = "families/$family/key-change"
    private val fake = FakeApi()
    private val tokens = TokenStore(app, apiBase = { fake.baseUrl })
    private val clients = fake.refreshClients(tokens)
    private val repo = DossierMDRepository(clients.service, tokens, HealthConnectManager(app), refreshClients = clients)

    /** Bearer and vault grant of each key-change request. */
    private val asked = java.util.concurrent.CopyOnWriteArrayList<RecordedRequest>()

    /** Process-wide state another test class may have left behind. */
    @org.junit.Before fun startClean() {
        FamilyKeyChange.forget()
        VaultUnlockPrompt.clear()
    }

    @After fun tearDown() {
        FamilyKeyChange.forget()
        VaultUnlockPrompt.clear()
        runBlocking { tokens.clear() }
        clients.api.dispatcher.cancelAll()
        fake.stop()
        resetOpaqueSignIn()
    }

    private fun ascii(text: String) = text.toByteArray(Charsets.US_ASCII)

    private fun json(body: Any, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(gson.toJson(body))

    /** The keys the server would send for [epoch], as this login's own copy. */
    private fun vaultKeys(epoch: Int, escrow: Boolean = false): VaultKeysOut {
        val aad = ascii("fmk:v3:$family:$owner:$epoch")
        val wrapped = TnoCrypto.wrapKeyToXwing(own.publicKey, ByteArray(128) { (it + epoch).toByte() }, aad)
        return VaultKeysOut(
            user_id = owner,
            has_secret_key = false,
            pub_user_kem = TnoCrypto.b64uEncode(own.publicKey),
            pub_user_sign = TnoCrypto.b64uEncode(TnoCrypto.ed25519PublicKeyFromSeed(edSeed)),
            wrapped_user_keys = TnoCrypto.b64uEncode(TnoCrypto.wrapUserPrivateBundle(account.muk, xwingSeed, edSeed, owner)),
            family_keys = listOf(
                FamilyMemberKeyOut(
                    family_id = family, key_epoch = epoch, strict_tno = false, recovery_escrow_active = escrow,
                    wrapped_vk = TnoCrypto.b64uEncode(wrapped), signer_user_id = owner,
                    signature = TnoCrypto.b64uEncode(
                        TnoCrypto.ed25519Sign(edSeed, TnoCrypto.concat(ascii("dm-fmk-sig-v3|"), aad, ascii("|"), wrapped)),
                    ),
                ),
            ),
            vault_epoch = fixtureGrantEpoch(),
        )
    }

    private fun attempt(id: String, status: String, error: String? = null) =
        mapOf("recommended" to false, "attempt" to mapOf("attempt_id" to id, "status" to status, "status_at" to "2026-01-01T00:00:00Z", "error" to error))

    /** A signed-in phone holding the family's keys of epoch 1. */
    private fun signedIn(escrow: Boolean = false) {
        VaultCustody.confirmServerKeyPin(
            fake.baseUrl,
            TnoCrypto.b64uEncode(TnoCrypto.ed25519PublicKeyFromSeed(FIXTURE_ISSUER_SEED)),
            if (escrow) TnoCrypto.b64uEncode(recovery.publicKey) else null,
        )
        runBlocking { tokens.save(TokenPair("access-1", "refresh-1")) }
        fake.on("auth/vault-epoch", gson.toJson(mapOf("epoch" to fixtureGrantEpoch(), "pub_recovery" to if (escrow) TnoCrypto.b64uEncode(recovery.publicKey) else null)))
            .onMethod("auth/refresh", "POST", """{"access_token":"access-2","refresh_token":"refresh-2","token_type":"bearer"}""")
            .onPasswordProof(account)
            .onMethodResponse("auth/opaque/reauth/finish", "POST") { MockResponse().setResponseCode(204) }
            .on("units/$family/member-keys/public", gson.toJson(listOf(
                mapOf("user_id" to owner, "has_family_key" to true, "pub_user_kem" to TnoCrypto.b64uEncode(own.publicKey)),
                mapOf("user_id" to relative, "has_family_key" to true, "pub_user_kem" to TnoCrypto.b64uEncode(other.publicKey)),
                mapOf("user_id" to "waiting", "has_family_key" to false, "pub_user_kem" to TnoCrypto.b64uEncode(other.publicKey)),
            )))
        assertEquals(1, VaultCustody.unlockFromVaultKeys(vaultKeys(1, escrow), account.muk.copyOf(), app))
        fake.on("auth/vault-keys", gson.toJson(vaultKeys(1, escrow)))
    }

    private fun onRequest(answer: (JsonObject) -> MockResponse) {
        fake.onMethodResponse(path, "POST") { request ->
            asked += request
            answer(JsonParser.parseString(request.body.clone().readUtf8()).asJsonObject)
        }
    }

    private fun change(typed: String = password) = runBlocking {
        repo.requestFamilyKeyChange(family, email, typed, null) { SecondFactor("123456", null) }
    }

    private fun waitFor(what: String, seconds: Int = 15, condition: () -> Boolean) {
        val end = System.nanoTime() + seconds * 1_000_000_000L
        while (!condition()) {
            assertTrue("timed out: $what", System.nanoTime() < end)
            Thread.sleep(20)
        }
    }

    private fun neverOnTheWire(typed: String) =
        assertTrue("the password reached the server", fake.requestBodies.none { it.third.contains(typed) })

    @Test fun copyMatchesTheSharedFixture() {
        val fixture = sequenceOf(File("../tests/fixtures/family_key_change_v1.json"), File("../../tests/fixtures/family_key_change_v1.json"))
            .first { it.exists() }.readText().let { JsonParser.parseString(it).asJsonObject }
        assertEquals(setOf("copy", "failed", "notices", "prompt"), fixture.keySet())
        with(KeyChangeCopy) {
            val copy = fixture.getAsJsonObject("copy")
            assertEquals(EFFECTS, copy.remove("effects").asJsonArray.map { it.asString })
            assertEquals(
                mapOf(
                    "title" to TITLE, "intro" to INTRO, "recommended" to RECOMMENDED, "effects_heading" to EFFECTS_HEADING,
                    "start" to START, "confirm_title" to CONFIRM_TITLE, "confirm_body" to CONFIRM_BODY, "preparing" to PREPARING,
                    "running" to RUNNING, "running_elsewhere" to RUNNING_ELSEWHERE, "done" to DONE, "done_elsewhere" to DONE_ELSEWHERE,
                    "not_received" to NOT_RECEIVED, "not_prepared" to NOT_PREPARED, "phrase_ready" to PHRASE_READY, "offer_action" to OFFER_ACTION,
                    "sign_out" to SIGN_OUT, "unreadable_day" to UNREADABLE_DAY, "unreadable_days" to UNREADABLE_DAYS,
                ),
                copy.entrySet().associate { it.key to it.value.asString },
            )
            assertEquals(FAILED, fixture.getAsJsonObject("failed").entrySet().associate { it.key to it.value.asString })
            assertEquals(FAILED.getValue("failed"), failure("a later server's reason"))
            assertEquals(
                mapOf(
                    "title" to PROMPT_TITLE, "body" to PROMPT_BODY, "password" to PROMPT_PASSWORD, "secret_key" to PROMPT_SECRET_KEY,
                    "action" to PROMPT_ACTION, "later" to PROMPT_LATER, "banner" to PROMPT_BANNER, "banner_action" to PROMPT_BANNER_ACTION,
                    "wrong" to PROMPT_WRONG, "failed" to PROMPT_FAILED, "no_copy" to PROMPT_NO_COPY,
                ),
                fixture.getAsJsonObject("prompt").entrySet().associate { it.key to it.value.asString },
            )
        }
        val notices = fixture.getAsJsonObject("notices")
        assertEquals(setOf("key_change", "emergency_key_change"), notices.keySet())
        for ((kind, destination) in listOf("key_change" to "security", "emergency_key_change" to "connections")) {
            val expected = notices.getAsJsonObject(kind).let { it["title"].asString to it["body"].asString }
            assertEquals(expected, securityNoticeCopy(kind))
            val note = NotificationOut("n", kind = kind, member_name = "Alex")
            assertEquals(expected, notificationDeliveryText(note))
            assertEquals(destination, notificationDestinationFor(note))
        }
    }

    @Test fun everyCopyAndThePhraseOpenTheNewKeysAndNoneGoesToAnOldMember() {
        signedIn(escrow = true)
        onRequest { json(attempt(it["attempt_id"].asString, "pending"), 202) }
        change()

        val request = asked.single()
        val body = JsonParser.parseString(request.body.clone().readUtf8()).asJsonObject
        val bearer = request.getHeader("Authorization")!!.removePrefix("Bearer ")
        assertEquals("the access token was not renewed first", "access-2", bearer)
        val epochKey = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 0x11).toByte() })
        val grants = GrantCustodyTest()
        // Both headers are sealed to THIS request, and each carries all four keys.
        val now = grants.openVaultGrant(request.getHeader("X-Vault-Grant")!!, epochKey, bearer, "POST", "/$path")
        val new = grants.openVaultGrant(body["new_keys"].asString, epochKey, bearer, "POST", "/$path")
        assertEquals(7, now.flags)
        assertEquals(7, new.flags)
        assertArrayEquals(ByteArray(32) { (it + 1).toByte() }, now.dkStandard)
        val raw = TnoCrypto.concat(new.dkStandard, new.privVaultSeed!!, new.dkPrivate!!, new.privVaultPrivateSeed!!)

        val copies = body.getAsJsonArray("member_copies").map { it.asJsonObject }
        assertEquals(listOf(owner, relative), copies.map { it["user_id"].asString })
        for ((copy, key) in copies.zip(listOf(own, other))) {
            val aad = ascii("fmk:v3:$family:${copy["user_id"].asString}:2")
            val wrapped = TnoCrypto.b64uDecode(copy["wrapped_vk"].asString)
            assertArrayEquals(raw, TnoCrypto.unwrapKeyFromXwing(key, wrapped, aad))
            assertEquals(TnoCrypto.b64uEncode(TnoCrypto.sha256(key.publicKey)), copy["sealed_to"].asString)
            assertTrue(TnoCrypto.ed25519Verify(
                TnoCrypto.ed25519PublicKeyFromSeed(edSeed),
                TnoCrypto.concat(ascii("dm-fmk-sig-v3|"), aad, ascii("|"), wrapped),
                TnoCrypto.b64uDecode(copy["signature"].asString),
            ))
        }
        for ((slot, seed, name) in listOf(Triple(1, new.privVaultSeed, "new_pub_vault_sig"), Triple(2, new.privVaultPrivateSeed, "new_pub_vault_private_sig"))) {
            assertTrue(TnoCrypto.ed25519Verify(
                TnoCrypto.ed25519PublicKeyFromSeed(edSeed),
                TnoCrypto.concat(ascii("dm-pv-sig-v3|$family|2|$slot|"), TnoCrypto.xwingKeygenDerand(seed).publicKey),
                TnoCrypto.b64uDecode(body[name].asString),
            ))
        }
        val phrase = FamilyKeyChange.pending!!.recoveryPhrase
        assertArrayEquals(raw, TnoCrypto.unwrapRecoveryV4(phrase, family, TnoCrypto.b64uDecode(body["recovery_wrapped"].asString)))
        assertNotNull(body["recovery_hsm_wrapped"])
        assertEquals("", body["password"].asString)
        assertEquals("reauth-1", body["opaque_ceremony_id"].asString)
        assertEquals("123456", body["totp_code"].asString)
        neverOnTheWire(password)
        neverOnTheWire(phrase)
        assertFalse("the phrase is offered before the family uses it", FamilyKeyChange.pending!!.done)
    }

    @Test fun thePhraseIsReadyAndTheNewKeysAreHeldOnceTheServerSaysDone() {
        signedIn()
        onRequest { body ->
            fake.on(path, gson.toJson(attempt(body["attempt_id"].asString, "done")))
            json(attempt(body["attempt_id"].asString, "pending"), 202)
        }
        change()
        assertFalse(asked.single().body.clone().readUtf8().contains("recovery_hsm_wrapped"))
        assertEquals(1, VaultCustody.heldKeyEpoch(family))
        waitFor("done") { FamilyKeyChange.pending?.done == true }
        waitFor("new keys") { VaultCustody.heldKeyEpoch(family) == 2 }
    }

    @Test fun aFailedAttemptDropsThePhraseAndSaysWhy() {
        signedIn()
        onRequest { body ->
            fake.on(path, gson.toJson(attempt(body["attempt_id"].asString, "failed", "members_changed")))
            json(attempt(body["attempt_id"].asString, "pending"), 202)
        }
        change()
        waitFor("ended") { FamilyKeyChange.ended != null }
        assertNull(FamilyKeyChange.pending)
        assertEquals(KeyChangeCopy.FAILED.getValue("members_changed"), FamilyKeyChange.ended!!.message)
        assertEquals(1, VaultCustody.heldKeyEpoch(family))
    }

    @Test fun aLostAnswerKeepsThePhraseUntilTheServerIsKnownNotToHaveIt() {
        signedIn()
        onRequest { json(mapOf("detail" to "gateway"), 504) }
        fake.on(path, """{"recommended":false,"attempt":null}""")
        change()
        // The request may still arrive: one read that doesn't know it proves nothing yet.
        waitFor("a status read") { fake.requests.count { it == "GET $path" } >= 1 }
        Thread.sleep(200)
        assertNotNull(FamilyKeyChange.pending)
        assertNull(FamilyKeyChange.ended)
    }

    /** Accepted, but the status read then says [status]; the family uses this phone's keys if [used]. */
    private fun followed(used: Boolean, status: MockResponse) {
        signedIn()
        fake.on(path, """{"recommended":false,"attempt":null}""")
        onRequest { body ->
            // The status read answers only once the family's keys are in place.
            fake.onMethodResponse(path, "GET") { json(mapOf("detail" to "busy"), 503) }
            json(attempt(body["attempt_id"].asString, "pending"), 202)
        }
        change()
        if (used) {
            val keys = vaultKeys(2)
            val pub = TnoCrypto.xwingKeygenDerand(FamilyKeyChange.pending!!.bundle.privVaultSeed!!).publicKey
            fake.on("auth/vault-keys", gson.toJson(keys.copy(family_keys = keys.family_keys!!.map { it.copy(pub_vault = TnoCrypto.b64uEncode(pub)) })))
        }
        fake.onMethodResponse(path, "GET") { status.clone() }
    }

    @Test fun anotherOwnersLaterAttemptNeverDropsAPhraseTheFamilyUses() {
        followed(used = true, json(attempt("another-attempt", "failed")))
        waitFor("done") { FamilyKeyChange.pending?.done == true }
    }

    @Test fun aRefusedStatusReadStillFindsTheFamilyOnTheNewKeys() {
        followed(used = true, json(mapOf("detail" to "owners only"), 403))
        waitFor("done") { FamilyKeyChange.pending?.done == true }
    }

    @Test fun anotherAttemptInItsPlaceWithOtherKeysEndsThisOne() {
        followed(used = false, json(attempt("another-attempt", "pending")))
        waitFor("ended") { FamilyKeyChange.ended != null }
        assertEquals(KeyChangeCopy.FAILED.getValue("failed"), FamilyKeyChange.ended!!.message)
    }

    @Test fun aRefusalOrAWrongPasswordLeavesNothingBehind() {
        signedIn()
        val wrong = runCatching { change("wrong horse") }.exceptionOrNull()
        assertTrue("$wrong", wrong is OpaqueAccount.WrongPasswordException)
        assertEquals("That password didn't match.", keyChangeRequestFailure(wrong!!))
        assertTrue(asked.isEmpty())
        assertNull(FamilyKeyChange.pending)

        onRequest { json(mapOf("detail" to mapOf("code" to "key_change_members_changed", "message" to "The people in your family changed.")), 409) }
        assertTrue(runCatching { change() }.exceptionOrNull() is retrofit2.HttpException)
        assertNull(FamilyKeyChange.pending)
        assertNull(FamilyKeyChange.ended)
    }

    @Test fun signingOutDropsAPhraseThatWasWaiting() {
        signedIn()
        onRequest { json(attempt(it["attempt_id"].asString, "pending"), 202) }
        change()
        assertNotNull(FamilyKeyChange.pending)
        // An ending that is called off keeps it.
        tokens.notifySessionEnding()
        assertNotNull(FamilyKeyChange.pending)
        runBlocking { tokens.clear() }
        assertNull(FamilyKeyChange.pending)
        assertNull(FamilyKeyChange.ended)
    }

    /** Neither is charged as a password attempt. */
    /** TWIN: UnlockTests.testTheSignOutLineNamesAnUnsavedRecoveryPhrase. */
    @Test fun aSignOutAsksWhileThePhraseIsUnsaved() {
        val nothingQueued = QueuedWriteCount(read = true, count = 0)
        assertFalse(nothingQueued.needsSignOutConfirm)
        for (done in listOf(false, true)) {
            publishUnsavedPhrase(done)
            assertTrue(nothingQueued.needsSignOutConfirm)
        }
        compose.setContent { SignOutQueueNote(nothingQueued) }
        compose.onNodeWithText(KeyChangeCopy.SIGN_OUT).assertExists()
        compose.runOnIdle { FamilyKeyChange.forget() }
        compose.onNodeWithText(KeyChangeCopy.SIGN_OUT).assertDoesNotExist()
        assertFalse(nothingQueued.needsSignOutConfirm)
    }

    @Test fun oldKeysOrAMissingSecretKeyAreRefusedBeforeThePassword() {
        signedIn()
        fake.on("auth/vault-keys", gson.toJson(vaultKeys(1).copy(has_secret_key = true)))
        assertEquals("This account also needs its Secret Key to confirm your password.",
            keyChangeRequestFailure(runCatching { change() }.exceptionOrNull()!!))
        fake.on("auth/vault-keys", gson.toJson(vaultKeys(2)))
        assertTrue(runCatching { change() }.exceptionOrNull() is FamilyKeyChange.OldKeysException)
        assertEquals(family, VaultUnlockPrompt.familyId)

        // The owner asked, so the dialog opens even for a copy that didn't open before.
        VaultUnlockPrompt.unreadable(family, 2)
        VaultUnlockPrompt.later()
        assertTrue(runCatching { change() }.exceptionOrNull() is FamilyKeyChange.OldKeysException)
        assertTrue(VaultUnlockPrompt.open)
        assertNull(FamilyKeyChange.pending)
        assertTrue(fake.requests.none { it.contains("reauth/start") })
    }

    /** The other phones: a refused request raises the prompt, and the password opens the new copy. */
    @Test fun changedKeysAskForThePasswordAndKeepTheSession() {
        signedIn()
        fake.on("families/$family/records", gson.toJson(mapOf("detail" to mapOf(
            "code" to "vault_key_epoch_mismatch", "message" to "Vault key epoch mismatch", "family_id" to family,
            "expected_key_epoch" to 2, "actual_key_epoch" to 1, "vault_epoch" to fixtureGrantEpoch(),
        ))), statusCode = 428)
        clients.api.newCall(okhttp3.Request.Builder().url("${fake.baseUrl}families/$family/records").build()).execute().close()
        assertEquals(family, VaultUnlockPrompt.familyId)
        assertTrue(VaultUnlockPrompt.open)

        // "Not now": the next refused request doesn't open it again.
        VaultUnlockPrompt.later()
        clients.api.newCall(okhttp3.Request.Builder().url("${fake.baseUrl}families/$family/records").build()).execute().close()
        assertFalse(VaultUnlockPrompt.open)
        VaultUnlockPrompt.show()

        val before = tokens.refreshOwner()
        val reads = OfflineState.recoveryVersion
        fake.on("auth/vault-keys", gson.toJson(vaultKeys(2)))
        compose.setContent { VaultUnlockDialog(repo, email) }
        compose.onNodeWithText(KeyChangeCopy.PROMPT_ACTION).assertIsNotEnabled()
        waitUntilGone(KeyChangeCopy.PROMPT_SECRET_KEY)
        val field = compose.onNode(hasSetTextAction())
        field.performTextInput("wrong horse")
        compose.onNodeWithText(KeyChangeCopy.PROMPT_ACTION).performClick()
        compose.waitUntilShowing(15_000) { compose.onAllNodes(androidx.compose.ui.test.hasText(KeyChangeCopy.PROMPT_WRONG)).fetchSemanticsNodes().isNotEmpty() }
        assertEquals(1, VaultCustody.heldKeyEpoch(family))
        assertEquals(before, tokens.refreshOwner())

        field.performTextReplacement(password)
        compose.onNodeWithText(KeyChangeCopy.PROMPT_ACTION).performClick()
        compose.waitUntilShowing(15_000) { VaultUnlockPrompt.familyId == null && OfflineState.recoveryVersion > reads }
        assertEquals(2, VaultCustody.heldKeyEpoch(family))
        assertNull(VaultUnlockPrompt.familyId)
        assertTrue("mounted reads were not asked again", OfflineState.recoveryVersion > reads)
        assertEquals("the session ended", before, tokens.refreshOwner())
        assertEquals("reauth-1", fake.requestBodies.last { it.second == "auth/opaque/reauth/finish" }.let {
            JsonParser.parseString(it.third).asJsonObject["ceremony_id"].asString
        })
        neverOnTheWire(password)
        neverOnTheWire("wrong horse")
    }

    @Test fun aTypedPasswordGoesWhenTheAppLocks() {
        signedIn()
        VaultUnlockPrompt.raise(family, 2)
        fake.on("auth/vault-keys", gson.toJson(vaultKeys(2)))
        var hidden by mutableStateOf(false)
        compose.setContent { LockableShell(hidden) { VaultUnlockDialog(repo, email) } }
        waitUntilGone(KeyChangeCopy.PROMPT_SECRET_KEY)
        compose.onNode(hasSetTextAction()).performTextInput(password)
        compose.onNodeWithText(KeyChangeCopy.PROMPT_ACTION).assertIsEnabled()

        compose.runOnIdle { hidden = true }
        compose.waitForIdle()
        compose.runOnIdle { hidden = false }
        compose.onNodeWithText(KeyChangeCopy.PROMPT_ACTION).assertIsNotEnabled()
    }

    /** Keys that arrive another way settle the prompt too, and a family the person left drops out. */
    @Test fun thePromptEndsWithTheNewKeysOrTheMembership() {
        signedIn()
        val left = "00000000-0000-4000-8000-0000000000a9"
        VaultUnlockPrompt.raise(left, 2)
        VaultUnlockPrompt.later()
        VaultUnlockPrompt.raise(family, 2)
        assertTrue("another family's change did not ask", VaultUnlockPrompt.open)
        VaultCustody.unlockFromVaultKeys(vaultKeys(2), account.muk.copyOf(), app)
        assertEquals(left, VaultUnlockPrompt.familyId)
        // Raised a moment too late: the keys are already here.
        VaultUnlockPrompt.raise(family, 2)
        assertEquals(left, VaultUnlockPrompt.familyId)
        VaultUnlockPrompt.keepOnly(listOf(family))
        assertNull(VaultUnlockPrompt.familyId)
        assertFalse(VaultUnlockPrompt.open)
        // Already held: asking again is answered, not refused as "no copy".
        fake.on("auth/vault-keys", gson.toJson(vaultKeys(2)))
        assertTrue(runBlocking { repo.unlockVaultInPlace(family, email, password, null) })
    }

    /** A mailed sign-in code is one-use: a read that fails before the password proof starts must
     *  leave it for the next try. */
    @Test fun aFailedReadBeforeTheProofLeavesTheMailedCode() {
        signedIn()
        fake.onMethod("auth/vault-keys", "GET", """{"detail":"busy"}""", 503)
        var taken = 0
        assertTrue(runBlocking {
            runCatching { repo.unlockVaultInPlace(family, email, password, null, { taken++; null }) }
        }.isFailure)
        assertEquals(0, taken)
    }

    private val second = "00000000-0000-4000-8000-0000000000a2"

    /** [vaultKeys] plus a second family's copy, whose signature does not match. */
    private fun withUnreadableFamily(epoch: Int): VaultKeysOut = vaultKeys(epoch).let { keys ->
        keys.copy(family_keys = listOf(keys.family_keys!!.single().copy(family_id = second)) + keys.family_keys!!)
    }

    private fun waiting(vararg families: String) = vaultKeys(1).copy(
        family_keys = emptyList(), pending_family_keys = families.map { PendingFamilyKeyOut(it, 1, "awaiting_family_key") },
    )

    private fun gateCopy(): Map<String, String> =
        sequenceOf(File("../tests/fixtures/family_key_gate_v1.json"), File("../../tests/fixtures/family_key_gate_v1.json"))
            .first { it.exists() }.readText().let { JsonParser.parseString(it).asJsonObject.getAsJsonObject("copy") }
            .entrySet().associate { it.key to it.value.asString }

    @Test fun gateCopyMatchesTheSharedFixture() = with(FamilyKeyGateCopy) {
        assertEquals(gateCopy(), mapOf(
            "waiting_title" to WAITING_TITLE, "waiting_body" to WAITING_BODY, "waiting_still" to WAITING_STILL,
            "check_failed" to CHECK_FAILED, "check_again" to CHECK_AGAIN,
            "unreadable_title" to UNREADABLE_TITLE, "unreadable_body" to UNREADABLE_BODY, "try_again" to TRY_AGAIN,
            "choose_title" to CHOOSE_TITLE, "choose_body" to CHOOSE_BODY, "choose_empty" to CHOOSE_EMPTY,
        ))
    }

    /** One family whose copy doesn't open never locks the login out of the others. */
    @Test fun oneUnreadableCopyLeavesTheOtherFamiliesOpen() {
        signedIn()
        assertEquals(1, VaultCustody.unlockFromVaultKeys(withUnreadableFamily(2), account.muk.copyOf(), app))
        assertEquals(2, VaultCustody.heldKeyEpoch(family))
        assertNull(VaultCustody.heldKeyEpoch(second))
        assertNull(VaultUnlockPrompt.blockOf(family))
        assertEquals(FamilyKeyBlock.UNREADABLE, VaultUnlockPrompt.blockOf(second))
        assertTrue(familyKeyGated(Dest.Home.route, second))
        assertFalse(familyKeyGated(Dest.Home.route, family))
        listOf(Dest.Security.route, Dest.Support.route, "support/{ticketId}").forEach { assertFalse(it, familyKeyGated(it, second)) }

        // A refused read doesn't ask for a password that opens nothing, until its keys change again.
        VaultUnlockPrompt.raise(second, 2)
        assertNull(VaultUnlockPrompt.familyId)
        VaultUnlockPrompt.raise(second, 3)
        assertEquals(second, VaultUnlockPrompt.familyId)
        assertNull(VaultUnlockPrompt.blockOf(second))

        VaultCustody.unlockFromVaultKeys(withUnreadableFamily(2), account.muk.copyOf(), app)
        VaultUnlockPrompt.keepOnly(listOf(family))
        assertNull(VaultUnlockPrompt.blockOf(second))
    }

    /** The right password closes the dialog, though another family's copy doesn't open. */
    @Test fun theDialogDoesNotMoveOnToACopyThatDoesNotOpen() {
        signedIn()
        VaultUnlockPrompt.raise(second, 2)
        VaultUnlockPrompt.raise(family, 2)
        VaultCustody.unlockFromVaultKeys(withUnreadableFamily(2), account.muk.copyOf(), app)
        assertFalse(VaultUnlockPrompt.open)
        assertNull(VaultUnlockPrompt.familyId)
        assertEquals(FamilyKeyBlock.UNREADABLE, VaultUnlockPrompt.blockOf(second))
    }

    /** After a restart nothing says that a copy doesn't open, so the page's own check shows the banner only. */
    @Test fun aPagesOwnCheckOpensNoDialog() {
        signedIn()
        fake.on("auth/vault-keys", gson.toJson(withUnreadableFamily(1)))
        runBlocking { repo.checkFamilyKeys(second) }
        assertEquals(second, VaultUnlockPrompt.familyId)
        assertFalse(VaultUnlockPrompt.open)
        VaultUnlockPrompt.show()
        assertTrue(VaultUnlockPrompt.open)
    }

    /** The one check that can ask for the password doesn't give up on a server that didn't answer. */
    @Test fun aCheckWithoutAnAnswerIsAskedAgain() {
        signedIn()
        fake.on("auth/vault-keys", "{}", statusCode = 503)
        kotlinx.coroutines.test.runTest {
            val check = backgroundScope.launch(Dispatchers.IO) { checkMissingFamilyKeys(repo, second) }
            withContext(Dispatchers.IO) {
                withTimeout(15_000) { while (fake.requests.none { it == "GET auth/vault-keys" }) delay(20) }
                assertNull(VaultUnlockPrompt.familyId)
                fake.on("auth/vault-keys", gson.toJson(withUnreadableFamily(1)))
                withTimeout(15_000) { check.join() }
            }
        }
        assertEquals(second, VaultUnlockPrompt.familyId)
    }

    /** A refused read whose own key read got no answer asks for the password, though no password may
     *  help: the check then finds out that an owner still has to share the key. */
    @Test fun aPromptRaisedWithoutAnAnswerIsCheckedAgain() {
        signedIn()
        VaultUnlockPrompt.raise(second, 1)
        fake.on("auth/vault-keys", gson.toJson(waiting(second)))
        runBlocking { checkMissingFamilyKeys(repo, second) }
        assertEquals(FamilyKeyBlock.WAITING, VaultUnlockPrompt.blockOf(second))
        assertNull(VaultUnlockPrompt.familyId)
        assertFalse(VaultUnlockPrompt.open)
        // The page says so now: nothing more to ask.
        val asked = fake.requests.count { it == "GET auth/vault-keys" }
        runBlocking { checkMissingFamilyKeys(repo, second) }
        assertEquals(asked, fake.requests.count { it == "GET auth/vault-keys" })
    }

    /** Held keys of the same age stay in use, whatever the server sends beside them. */
    @Test fun aBadCopyOfKeysAlreadyHeldChangesNothing() {
        signedIn()
        val keys = vaultKeys(1)
        val bad = keys.copy(family_keys = keys.family_keys!!.map { it.copy(signature = null) })
        assertEquals(0, VaultCustody.unlockFromVaultKeys(bad, account.muk.copyOf(), app))
        assertEquals(1, VaultCustody.heldKeyEpoch(family))
        assertNull(VaultUnlockPrompt.blockOf(family))
    }

    @Test fun aWaitingFamilyIsToldSoAndOpensOnceItIsShared() {
        signedIn()
        var settings = 0
        fake.on("auth/vault-keys", gson.toJson(waiting(second)))
        runBlocking { repo.checkFamilyKeys(second) }
        assertEquals(FamilyKeyBlock.WAITING, VaultUnlockPrompt.blockOf(second))
        assertNull("no password opens a key nobody shared", VaultUnlockPrompt.familyId)

        compose.setContent { FamilyKeyGate(repo, second) { settings++ } }
        compose.onNodeWithText(FamilyKeyGateCopy.WAITING_BODY).assertExists()
        compose.onNodeWithText(FamilyKeyGateCopy.CHECK_AGAIN).performClick()
        shows(FamilyKeyGateCopy.WAITING_STILL)
        compose.onNodeWithText(Dest.Settings.label).performClick()
        assertEquals(1, settings)

        fake.on("auth/vault-keys", "{}", statusCode = 503)
        compose.onNodeWithText(FamilyKeyGateCopy.CHECK_AGAIN).performClick()
        shows(FamilyKeyGateCopy.CHECK_FAILED)

        fake.on("auth/vault-keys", gson.toJson(withUnreadableFamily(1)))
        compose.onNodeWithText(FamilyKeyGateCopy.CHECK_AGAIN).performClick()
        compose.waitUntilShowing(15_000) { VaultUnlockPrompt.open }
        assertEquals(second, VaultUnlockPrompt.familyId)
        assertNull(VaultUnlockPrompt.blockOf(second))
    }

    /** Trying an unreadable copy again asks for the password, says it failed, and leaves no banner. */
    @Test fun tryingAnUnreadableCopyAgainSaysSoAndLeavesNoBanner() {
        signedIn()
        VaultCustody.unlockFromVaultKeys(withUnreadableFamily(1), account.muk.copyOf(), app)
        fake.on("auth/vault-keys", gson.toJson(withUnreadableFamily(1)))
        compose.setContent {
            androidx.compose.foundation.layout.Column {
                FamilyKeyBanners(repo, keyOwnerSession(second, owner, email, flag = false), onSecurity = false) {}
                FamilyKeyGate(repo, second) {}
            }
        }
        compose.onNodeWithText(FamilyKeyGateCopy.UNREADABLE_BODY).assertExists()
        compose.onNodeWithText(FamilyKeyGateCopy.TRY_AGAIN).performClick()
        compose.waitUntilShowing(15_000) { VaultUnlockPrompt.open }
        waitUntilGone(KeyChangeCopy.PROMPT_SECRET_KEY)
        compose.onNodeWithTag("keys.prompt.banner").assertDoesNotExist()
        compose.onNode(hasSetTextAction()).performTextInput(password)
        compose.onNodeWithText(KeyChangeCopy.PROMPT_ACTION).performClick()
        compose.waitUntilShowing(15_000) {
            compose.onAllNodes(androidx.compose.ui.test.hasText(FamilyKeyGateCopy.UNREADABLE_TITLE)).fetchSemanticsNodes().size == 2
        }
        compose.onNodeWithText(KeyChangeCopy.PROMPT_LATER).performClick()
        assertNull(VaultUnlockPrompt.familyId)
        assertEquals(FamilyKeyBlock.UNREADABLE, VaultUnlockPrompt.blockOf(second))
        assertEquals(1, VaultCustody.heldKeyEpoch(family))
    }

    /** A page's reads are refused together: they share one fetch, and none follows once the prompt is up. */
    @Test fun readsRefusedTogetherAskForTheKeysOnce() {
        signedIn()
        val refusal = gson.toJson(mapOf("detail" to mapOf(
            "code" to "vault_key_epoch_mismatch", "message" to "Vault key epoch mismatch", "family_id" to family,
            "expected_key_epoch" to 2, "actual_key_epoch" to 1, "vault_epoch" to fixtureGrantEpoch(),
        )))
        val pages = listOf("records", "episodes", "collections", "wishes")
        pages.forEach { fake.on("families/$family/$it", refusal, statusCode = 428) }
        fun read(page: String) = clients.api.newCall(okhttp3.Request.Builder().url("${fake.baseUrl}families/$family/$page").build()).execute().close()
        pages.map { kotlin.concurrent.thread { read(it) } }.forEach { it.join() }
        read(pages.first())
        assertEquals(1, fake.requests.count { it == "GET auth/vault-keys" })
        assertEquals(family, VaultUnlockPrompt.familyId)
    }

    private fun meIn(id: String) = """{"id":"$owner","email":"$email","display_name":"Robert","units":[{"id":"$id","name":"Family","is_personal":true,"role":"owner"}]}"""

    private fun refusal(code: String) = gson.toJson(mapOf("detail" to mapOf(
        "code" to code, "message" to "m", "family_id" to family, "expected_key_epoch" to 2, "actual_key_epoch" to 1,
        "vault_epoch" to fixtureGrantEpoch(),
    )))

    /** A sign-in or cold start still opens the app when the family's people can't be read without its key. */
    @Test fun aFamilyWithoutItsKeyStillOpensTheApp() {
        signedIn()
        fake.on("me", meIn(second)).on("feature-flags", "{}").on("families/$second/usage", "{}")
            .on("families/$second/members", refusal("vault_locked"), statusCode = 428)
        val session = runBlocking { repo.loadSession(refreshVault = false) }
        assertTrue(session.selfLocked)
        assertNull(session.selfMemberId)
        assertTrue(session.selfUnknown)
        assertEquals("owner", session.role)
        // The saved copy still says which person this login is.
        val vaultKey = javax.crypto.KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        val vault = OfflineVault(File(app.cacheDir, "key-change-vault").apply { deleteRecursively(); mkdirs() }) { vaultKey }
        vault.setActiveScope(owner, second)
        vault.write(owner, second, VaultDatasets.MEMBERS, """[{"id":"mem-0","display_name":"Ana"},{"id":"mem-1","display_name":"Robert","is_self":true}]""")
        val withCopy = DossierMDRepository(clients.service, tokens, HealthConnectManager(app), vault = vault, refreshClients = clients)
        val saved = runBlocking { withCopy.loadSession(refreshVault = false) }
        assertTrue(saved.selfLocked)
        assertFalse(saved.selfUnknown)
        assertEquals("mem-1", saved.selfMemberId)
        // One that names nobody may be from before this login got its person: nobody stands in.
        vault.write(owner, second, VaultDatasets.MEMBERS, """[{"id":"mem-0","display_name":"Ana"}]""")
        assertTrue(runBlocking { withCopy.loadSession(refreshVault = false) }.selfUnknown)
        // A background check has no page to say why: it stops, as before.
        assertTrue(runBlocking { runCatching { repo.loadSession(refreshVault = false, background = true) } }.isFailure)
        // Any other refusal is still a failed read: new keys would not end it.
        fake.on("families/$second/members", refusal("vault_grant_stale"), statusCode = 428)
        assertTrue(runBlocking { runCatching { repo.loadSession(refreshVault = false) } }.isFailure)
        fake.on("families/$second/members", "{}", statusCode = 500)
        assertTrue(runBlocking { runCatching { repo.loadSession(refreshVault = false) } }.isFailure)
    }

    /** The keys changed while the app was closed: it opens, and reads the person once the new keys are here. */
    @Test fun thePersonIsReadOnceTheNewKeysAreHere() {
        fake.on("me", meIn(family)).on("feature-flags", "{}").on("families/$family/usage", "{}")
        val vm = compose.loggedInTestViewModel(repo, keyOwnerSession(family, owner, email, flag = false))
        signedIn()
        fake.on("families/$family/members", refusal("vault_key_epoch_mismatch"), statusCode = 428)
            .on("auth/vault-keys", gson.toJson(vaultKeys(2)))
        val opened = runBlocking { repo.loadSession(refreshVault = false) }
        assertTrue(opened.selfLocked)
        assertEquals(family, VaultUnlockPrompt.familyId)
        compose.publishTestSession(vm, opened)
        fun live() = (vm.auth as AuthState.LoggedIn).session
        try {
            compose.runOnIdle { vm.onAppForegrounded() }
            compose.setContent { (vm.auth as? AuthState.LoggedIn)?.let { MainShell(vm, it, foregroundServices = false) } }
            compose.waitForIdle()
            assertTrue(live().selfLocked)
            // The first read after the keys arrive fails: it is made again.
            fake.on("families/$family/members", "{}", statusCode = 503)
            val before = fake.requests.count { it.contains("families/$family/members") }
            assertEquals(1, VaultCustody.unlockFromVaultKeys(vaultKeys(2), account.muk.copyOf(), app))
            compose.waitUntilShowing(20_000) { fake.requests.count { it.contains("families/$family/members") } > before }
            assertTrue(live().selfLocked)
            // The people can be read before the session is: nobody stands in for the login's own person.
            fake.on("me", "{}", statusCode = 503)
                .on("families/$family/members", """[{"id":"mem-0","display_name":"Ana"},{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            compose.runOnIdle { MembersRefresh.bump() }
            val people = fake.requests.count { it.contains("families/$family/members") }
            compose.waitUntilShowing(20_000) { fake.requests.count { it.contains("families/$family/members") } > people }
            compose.waitForIdle()
            assertTrue(live().selfUnknown)
            assertNull(ActivePerson.memberId)
            // No page stands in the first person for the login's own: it waits.
            compose.onNode(androidx.compose.ui.test.hasContentDescription(SELF_PENDING_TITLE)).assertExists()
            fake.on("me", meIn(family))
            compose.waitUntilShowing(20_000) { !live().selfLocked }
            assertEquals("mem-1", live().selfMemberId)
            compose.waitUntilShowing(20_000) { ActivePerson.memberId == "mem-1" }
            waitUntilGone(SELF_PENDING_TITLE)

            // Changed again while the app is open: the person it already knows stays.
            fake.on("families/$family/members", refusal("vault_locked"), statusCode = 428)
            compose.runOnIdle { vm.reloadSession() }
            compose.waitUntilShowing(20_000) { live().selfLocked }
            assertEquals("mem-1", live().selfMemberId)

            // A login without a person of its own stays known too, so no open page is replaced.
            fake.on("families/$family/members", "[]")
            compose.runOnIdle { vm.reloadSession() }
            compose.waitUntilShowing(20_000) { !live().selfLocked && live().selfMemberId == null }
            fake.on("families/$family/members", refusal("vault_locked"), statusCode = 428)
            compose.runOnIdle { vm.reloadSession() }
            compose.waitUntilShowing(20_000) { live().selfLocked }
            assertFalse(live().selfUnknown)
        } finally {
            vm.onAppBackgrounded()
            ActivePerson.clear()
        }
    }

    @Test fun aPageWaitsForTheOwnPersonAndOffersARetry() {
        val waiting = keyOwnerSession(family, owner, email, flag = false).copy(selfMemberId = null, selfLocked = true, selfUnknown = true)
        assertTrue(selfPending(Dest.Reports.route, waiting))
        assertFalse(selfPending(Dest.Settings.route, waiting))
        // Known, also when that login has no person of its own.
        assertFalse(selfPending(Dest.Reports.route, waiting.copy(selfUnknown = false)))

        OfflineState.markOnline()
        var retries = 0
        // Nor while the password is still needed: a draft typed there would be lost once the key is here.
        VaultUnlockPrompt.raise(family, 1, quietly = true)
        assertTrue(selfPending(Dest.Reports.route, waiting))
        compose.setContent { SelfPendingPage(repo, family, onChoose = {}) { retries++ } }
        compose.onNodeWithTag("keys.pending.password").performClick()
        compose.runOnIdle { assertTrue(VaultUnlockPrompt.open) }
        compose.runOnIdle { VaultUnlockPrompt.held(family, 1) }
        compose.waitForIdle()
        compose.mainClock.autoAdvance = false
        compose.onNode(androidx.compose.ui.test.hasContentDescription(SELF_PENDING_TITLE)).assertExists()
        compose.mainClock.advanceTimeBy(21_000)
        compose.onNodeWithText("Try again").performClick()
        compose.mainClock.advanceTimeBy(1_000)
        assertEquals(1, retries)
        compose.onNode(androidx.compose.ui.test.hasContentDescription(SELF_PENDING_TITLE)).assertExists()
        compose.mainClock.autoAdvance = true
    }

    private fun shows(text: String) = compose.waitUntilShowing(15_000) {
        compose.onAllNodes(androidx.compose.ui.test.hasText(text)).fetchSemanticsNodes().isNotEmpty()
    }

    private fun waitUntilGone(text: String) = compose.waitUntilShowing(15_000) {
        compose.onAllNodes(androidx.compose.ui.test.hasText(text)).fetchSemanticsNodes().isEmpty()
    }

    /** With an app lock the opened keys are sealed beside the credential, so the next app unlock
     *  brings the new ones back and not the ones they replaced. */
    @Test fun anAppUnlockRestoresTheNewKeys() {
        signedIn()
        val pin = "482913"
        runBlocking {
            val sealed = requireNotNull(tokens.credentialsToSeal(requireNotNull(tokens.refreshOwner())))
            tokens.enablePinLock(PinLock.seal(pin, sealed.toByteArray()), PinLock.sealDuress("719305"), pin)
        }
        fake.on("auth/vault-keys", gson.toJson(vaultKeys(2)))
        runBlocking { assertTrue(repo.unlockVaultInPlace(family, email, password, null)) }
        runBlocking {
            tokens.clearMemory()
            VaultCustody.lockInMemory()
            assertNull(VaultCustody.heldKeyEpoch(family))
            val opened = String(requireNotNull(PinLock.open(pin, requireNotNull(tokens.pinSealedRefresh()))))
            tokens.unlockCredentials(opened, tokens.beginUnlock(), pin = pin)
        }
        assertEquals(2, VaultCustody.heldKeyEpoch(family))
    }

    /** The only copy of the phrase is on this phone, whatever family is showing. */
    @Test fun anotherFamilysCardPointsBackToThePhrase() {
        signedIn()
        onRequest { json(attempt(it["attempt_id"].asString, "pending"), 202) }
        change()
        val elsewhere = keyOwnerSession("00000000-0000-4000-8000-0000000000a9", owner, email, flag = false).copy(role = "member")
        compose.setContent { FamilyKeyChangeCard(repo, elsewhere, offline = false) }
        compose.onNodeWithText("Switch back to it", substring = true).assertExists()
    }

    /** Whoever changed the keys learns that a damaged day could not be opened, also after the phrase is saved. */
    @Test fun aFinishedChangeSaysHowManyDamagedDaysItCouldNotOpen() {
        signedIn()
        fake.on(path, """{"recommended":false,"attempt":{"attempt_id":"a","status":"done","status_at":"2026-01-01T00:00:00Z","error":null,"unreadable_days":2}}""")
        compose.setContent {
            androidx.compose.foundation.layout.Column { FamilyKeyChangeCard(repo, keyOwnerSession(family, owner, email, true), offline = false) }
        }
        val two = KeyChangeCopy.UNREADABLE_DAYS.replace("{count}", "2")
        compose.waitUntilShowing(15_000) { compose.onAllNodes(androidx.compose.ui.test.hasText(two)).fetchSemanticsNodes().isNotEmpty() }
        val done = com.dossiermd.data.FamilyKeyChangeAttempt("a", "done", "2026-01-01T00:00:00Z", unreadable_days = 1)
        assertEquals(KeyChangeCopy.UNREADABLE_DAY, KeyChangeCopy.unreadable(done))
        assertNull(KeyChangeCopy.unreadable(done.copy(unreadable_days = 0)))
        assertNull(KeyChangeCopy.unreadable(done.copy(status = "failed")))
    }

    @Test fun theOwnersCardOffersTheChangeOnlyWithTheFlagAndTheKeys() {
        signedIn()
        fake.on(path, """{"recommended":true,"attempt":null}""")
        var flag by mutableStateOf(false)
        compose.setContent {
            androidx.compose.foundation.layout.Column { FamilyKeyChangeCard(repo, keyOwnerSession(family, owner, email, flag), offline = false) }
        }
        compose.onNodeWithTag("keys.change").assertDoesNotExist()
        flag = true
        compose.waitUntilShowing(15_000) { compose.onAllNodes(androidx.compose.ui.test.hasText(KeyChangeCopy.RECOMMENDED)).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithTag("keys.change").performClick()
        compose.onNodeWithText(KeyChangeCopy.CONFIRM_TITLE).assertExists()
        KeyChangeCopy.EFFECTS.forEach { compose.onNodeWithText("• $it").assertExists() }
    }
}

private fun keyOwnerSession(family: String, user: String, email: String, flag: Boolean) = com.dossiermd.data.Session(
    me = Gson().fromJson("""{"id":"$user","email":"$email","display_name":"Robert","units":[],"hidden_features":[]}""", com.dossiermd.data.Me::class.java),
    activeFamilyId = family, selfMemberId = null, role = "owner",
    featureFlags = mapOf(FamilyKeyChange.FLAG to flag), flagResolution = com.dossiermd.data.FlagResolution.RESOLVED,
)
