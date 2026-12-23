package com.dossiermd

import com.dossiermd.data.AccountPolicyOut
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.JournalEntryUpsert
import com.dossiermd.data.MeasurementBatch
import com.dossiermd.data.Network
import com.dossiermd.data.ServerPinConfirmationRequiredException
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.VAULT_UNLOCK_FAILED
import com.dossiermd.data.VaultUnlockFailedException
import com.dossiermd.data.acceptance
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import com.dossiermd.ui.FakeOpaqueAccount
import com.dossiermd.ui.fixtureGrantEpoch
import com.google.gson.Gson
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import java.nio.ByteBuffer
import java.util.concurrent.CopyOnWriteArrayList

/**
 * The security-review remediation of the zero-standing-key client (2026-12):
 * - the server-key pin check fails CLOSED: nothing is stored, cached or sealed for a server whose
 *   issuer key was neither matched against a shipped pin nor confirmed on first use, on the
 *   password sign-in, the second-factor step and the sign-up alike;
 * - backup pins (`*_backup_*`) are accepted, and a pinned host without a recovery hash accepts no
 *   recovery key;
 * - a failed vault unlock fails the sign-in instead of being swallowed;
 * - a zero-knowledge account's password never reaches the wire;
 * - device-sync batches carry the internal write-only marker and no keys;
 * - the sign-up sends the live policy versions; the repository seals journal text like the screen.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class SecurityReviewCustodyTest {
    private val app = RuntimeEnvironment.getApplication()
    private val gson = Gson()
    private val json = "application/json".toMediaType()

    private val issuerSeed = ByteArray(32) { (it + 1).toByte() }
    private val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
    private val backupSeed = ByteArray(32) { (it + 2).toByte() }
    private val backupPub = TnoCrypto.ed25519PublicKeyFromSeed(backupSeed)
    private val rogueSeed = ByteArray(32) { (it + 9).toByte() }
    private val epochKey = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 3).toByte() }).publicKey
    private val recovery1 = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 4).toByte() }).publicKey
    private val recovery2 = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 5).toByte() }).publicKey
    private val familyId = "11111111-2222-4333-8444-555555555555"

    @After
    fun tearDown() {
        VaultCustody.clearAll(app)
        VaultCustody.resetPinsForTest(app)
    }

    private fun b64(bytes: ByteArray) = TnoCrypto.b64uEncode(bytes)

    private fun signEpoch(seed: ByteArray, kid: String, offsetSec: Long = 0L): TnoCrypto.SignedGrantEpochWire {
        val issuedAt = System.currentTimeMillis() / 1000L - 60L + offsetSec
        val expiresAt = issuedAt + 3_600L
        val message = TnoCrypto.concat(
            "dm-grant-epoch-v1|".toByteArray(Charsets.US_ASCII),
            kid.toByteArray(Charsets.US_ASCII),
            ByteBuffer.allocate(8).putLong(issuedAt).array(),
            ByteBuffer.allocate(8).putLong(expiresAt).array(),
            epochKey,
        )
        return TnoCrypto.SignedGrantEpochWire(
            kid = kid,
            issuedAt = issuedAt,
            expiresAt = expiresAt,
            publicKeyB64u = b64(epochKey),
            issuerPublicKeyB64u = b64(TnoCrypto.ed25519PublicKeyFromSeed(seed)),
            signatureB64u = b64(TnoCrypto.ed25519Sign(seed, message)),
        )
    }

    private fun bundle() = TnoCrypto.VaultKeyBundle(familyId, 1, ByteArray(32) { 0x11 })

    // --- 1. fail closed, at the custody boundary -----------------------------------------------

    @Test
    fun withoutAPinNothingIsCachedStoredOrSealed() {
        val epoch = signEpoch(issuerSeed, "ep-nopin-01")
        val origin = "https://unpinned.example.test"

        assertFalse("an epoch from an unchecked issuer was cached", VaultCustody.cacheEpoch(epoch, context = app))
        assertFalse(VaultCustody.cacheEpoch(epoch, context = app, originUrl = origin))
        assertNull(VaultCustody.currentEpochForTest())
        assertNull("the issuer was pinned without a prompt", VaultCustody.pinnedIssuerForTest())

        try {
            VaultCustody.storeBundles(listOf(bundle()), epoch, context = app)
            fail("a key bundle was stored for an unchecked server")
        } catch (e: VaultCustody.ServerKeyUnverifiedException) {
            assertEquals(VaultCustody.PIN_UNVERIFIED_MESSAGE, e.message)
        }
        assertFalse(VaultCustody.hasBundle(familyId))
        assertNull(
            VaultCustody.grantHeaderForRequest("/families/$familyId/records", "GET", "bearer", originUrl = origin, context = app),
        )

        // The first-use answer is a question, and asking it pins nothing.
        assertTrue(
            VaultCustody.checkServerKeyPin(origin, epoch, b64(recovery1), app)
                is VaultCustody.ServerPinCheckResult.ConfirmationRequired,
        )
        assertFalse(VaultCustody.cacheEpoch(epoch, context = app, originUrl = origin))

        // Confirmed by the person: now, and only now, the same calls go through.
        VaultCustody.confirmServerKeyPin(origin, b64(issuerPub), b64(recovery1), app)
        VaultCustody.storeBundles(listOf(bundle()), epoch, context = app)
        assertTrue(VaultCustody.hasBundle(familyId))
        assertEquals(epoch, VaultCustody.currentEpochForTest())
        assertNotNull(
            VaultCustody.grantHeaderForRequest("/families/$familyId/records", "GET", "bearer", originUrl = origin, context = app),
        )

        // An epoch another key signed is neither cached nor accepted with a bundle.
        val rogue = signEpoch(rogueSeed, "ep-rogue-01")
        assertFalse(VaultCustody.cacheEpoch(rogue, context = app, originUrl = origin))
        assertEquals(epoch, VaultCustody.currentEpochForTest())
        try {
            VaultCustody.storeBundles(listOf(bundle()), rogue, context = app)
            fail("a bundle was stored with an epoch the pin does not sign")
        } catch (_: VaultCustody.ServerKeyUnverifiedException) {
            // expected
        }
    }

    @Test
    fun aMismatchIsFinalAndAConfirmationNeverReplacesAPin() {
        val origin = "https://selfhosted.example.test:8443"
        VaultCustody.confirmServerKeyPin(origin, b64(issuerPub), b64(recovery1), app)
        val rogue = signEpoch(rogueSeed, "ep-rogue-02")

        assertTrue(VaultCustody.checkServerKeyPin(origin, rogue, b64(recovery1), app) is VaultCustody.ServerPinCheckResult.Mismatch)
        try {
            VaultCustody.confirmServerKeyPin(origin, rogue.issuerPublicKeyB64u, b64(recovery1), app)
            fail("a confirmation replaced a pin it conflicts with")
        } catch (e: VaultCustody.ServerKeyPinMismatchException) {
            assertEquals(VaultCustody.PIN_MISMATCH_MESSAGE, e.message)
        }
        // Still the first key's pin: the rogue key did not get in by being "accepted anyway".
        assertTrue(VaultCustody.checkServerKeyPin(origin, rogue, null, app) is VaultCustody.ServerPinCheckResult.Mismatch)
        assertTrue(
            VaultCustody.checkServerKeyPin(origin, signEpoch(issuerSeed, "ep-good-02"), b64(recovery1), app)
                is VaultCustody.ServerPinCheckResult.Verified,
        )
        // A sign-in that offers no recovery key is not a mismatch (it has nothing to seal to).
        assertTrue(
            VaultCustody.checkServerKeyPin(origin, signEpoch(issuerSeed, "ep-good-03"), null, app)
                is VaultCustody.ServerPinCheckResult.Verified,
        )

        // A first-use pin made before the server offered a recovery key asks again for the new
        // fingerprint; it is never trusted silently, and never sealed to meanwhile.
        val later = "https://later.example.test"
        VaultCustody.confirmServerKeyPin(later, b64(issuerPub), null, app)
        try {
            VaultCustody.verifyRecoveryKeyAgainstPin(later, recovery1, app)
            fail("an unpinned recovery key was accepted")
        } catch (_: VaultCustody.ServerKeyPinMismatchException) {
            // expected
        }
        assertTrue(
            VaultCustody.checkServerKeyPin(later, signEpoch(issuerSeed, "ep-later-01"), b64(recovery1), app)
                is VaultCustody.ServerPinCheckResult.ConfirmationRequired,
        )
    }

    // --- 2. the pin file: backups, and no recovery hash means no recovery key ---------------------

    @Test
    fun backupPinsAreAcceptedAndAHostWithoutARecoveryHashAcceptsNoRecoveryKey() {
        val hash1 = TnoCrypto.bytesToHex(TnoCrypto.sha256(recovery1))
        val hash2 = TnoCrypto.bytesToHex(TnoCrypto.sha256(recovery2))
        val pins = VaultCustody.parseBundledPins(
            """
            {"version":1,"hosts":{
              "App.Hosted.Test":{"issuer_ed25519_b64u":"${b64(issuerPub)}","recovery_xwing_sha256_hex":"${hash1.uppercase()}",
                "issuer_ed25519_backup_b64u":["${b64(backupPub)}"],"recovery_xwing_sha256_backup_hex":["$hash2"]},
              "norecovery.hosted.test":{"issuer_ed25519_b64u":null,"recovery_xwing_sha256_hex":null,
                "issuer_ed25519_backup_b64u":["${b64(backupPub)}"],"recovery_xwing_sha256_backup_hex":[]},
              "unpopulated.hosted.test":{"issuer_ed25519_b64u":null,"recovery_xwing_sha256_hex":null,
                "issuer_ed25519_backup_b64u":[],"recovery_xwing_sha256_backup_hex":[]}}}
            """.trimIndent(),
        )
        assertEquals(setOf("app.hosted.test", "norecovery.hosted.test", "unpopulated.hosted.test"), pins.keys)
        assertNull("a host that names no issuer key keeps first use", pins["unpopulated.hosted.test"])
        VaultCustody.setBundledPinsForTest(pins)

        val hosted = "https://app.hosted.test"
        val primary = signEpoch(issuerSeed, "ep-primary-1")
        val backup = signEpoch(backupSeed, "ep-backup-01")
        val rogue = signEpoch(rogueSeed, "ep-rogue-03")
        assertTrue(VaultCustody.checkServerKeyPin(hosted, primary, b64(recovery1), app) is VaultCustody.ServerPinCheckResult.Verified)
        assertTrue(
            "a rotated (backup) issuer key and recovery key locked the app out",
            VaultCustody.checkServerKeyPin(hosted, backup, b64(recovery2), app) is VaultCustody.ServerPinCheckResult.Verified,
        )
        assertTrue(VaultCustody.checkServerKeyPin(hosted, rogue, b64(recovery1), app) is VaultCustody.ServerPinCheckResult.Mismatch)
        VaultCustody.verifyRecoveryKeyAgainstPin(hosted, recovery1, app)
        VaultCustody.verifyRecoveryKeyAgainstPin(hosted, recovery2, app)

        // Keys ride a grant under the backup issuer too, and never under an unknown one.
        assertTrue(VaultCustody.cacheEpoch(backup, context = app, originUrl = "$hosted/families/$familyId/records"))
        VaultCustody.storeBundles(listOf(bundle()), backup, context = app)
        assertNotNull(
            VaultCustody.grantHeaderForRequest(
                "/families/$familyId/records", "GET", "bearer", originUrl = "$hosted/families/$familyId/records", context = app,
            ),
        )
        assertFalse(VaultCustody.cacheEpoch(rogue, context = app, originUrl = hosted))

        // An issuer pin (here: a backup only) with NO recovery hash: the issuer is authenticated
        // without a prompt, and the recovery key is refused. It used to be accepted unseen.
        val noRecovery = "https://norecovery.hosted.test"
        assertTrue(VaultCustody.checkServerKeyPin(noRecovery, backup, b64(recovery1), app) is VaultCustody.ServerPinCheckResult.Verified)
        try {
            VaultCustody.verifyRecoveryKeyAgainstPin(noRecovery, recovery1, app)
            fail("a host with no recovery pin accepted a recovery key")
        } catch (e: VaultCustody.ServerKeyPinMismatchException) {
            assertEquals(VaultCustody.PIN_MISMATCH_MESSAGE, e.message)
        }
        assertTrue(VaultCustody.checkServerKeyPin(noRecovery, primary, null, app) is VaultCustody.ServerPinCheckResult.Mismatch)

        // A host with no pin at all keeps the first-use confirmation.
        assertTrue(
            VaultCustody.checkServerKeyPin("https://unpopulated.hosted.test", primary, null, app)
                is VaultCustody.ServerPinCheckResult.ConfirmationRequired,
        )

        // The shipped file itself parses, with every host it names.
        VaultCustody.setBundledPinsForTest(null)
        val shipped = requireNotNull(javaClass.classLoader?.getResourceAsStream("tno-pins.json")).use {
            it.reader(Charsets.UTF_8).readText()
        }
        assertTrue(VaultCustody.parseBundledPins(shipped).containsKey(java.net.URI(com.dossiermd.data.ApiEnv.PROD_EU.baseUrl).host))
    }

    @Test
    fun thePendingSecondFactorKeyLivesFiveMinutes() {
        assertEquals(5 * 60_000L, VaultCustody.PENDING_TWOFA_TTL_MS)
        VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 7 }, "challenge-1")
        assertTrue(VaultCustody.hasPendingTwofaMuk("challenge-1"))
        assertFalse(VaultCustody.hasPendingTwofaMuk("another-challenge"))
        assertTrue("looking must not consume the key", VaultCustody.hasPendingTwofaMuk("challenge-1"))
        assertNotNull(VaultCustody.consumePendingTwofaMuk("challenge-1"))
        assertFalse(VaultCustody.hasPendingTwofaMuk("challenge-1"))
    }

    // --- the repository over a real client ------------------------------------------------------

    private class Fixture(
        val server: MockWebServer,
        val baseUrl: String,
        val tokens: TokenStore,
        val clients: Network.Clients,
        val repo: DossierMDRepository,
        val requests: CopyOnWriteArrayList<Pair<String, String>>,
    ) {
        fun paths() = requests.map { it.first }
        fun close() {
            runBlocking { tokens.clear() }
            clients.api.dispatcher.cancelAll()
            clients.refresh.dispatcher.cancelAll()
            server.shutdown()
        }
    }

    /** [answer] maps "METHOD /path" (no query) to a JSON body; anything else is a JSON 404. */
    private fun fixture(answer: (String, RecordedRequest, String) -> String?): Fixture {
        val requests = CopyOnWriteArrayList<Pair<String, String>>()
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val route = "${request.method} ${request.path.orEmpty().substringBefore('?')}"
                val body = request.body.readUtf8()
                requests.add(route to body)
                val reply = answer(route, request, body)
                    ?: return MockResponse().setResponseCode(404).setHeader("Content-Type", "application/json")
                        .setBody("""{"detail":"not found"}""")
                return MockResponse().setHeader("Content-Type", "application/json").setBody(reply)
            }
        }
        server.start()
        val baseUrl = server.url("/").toString()
        val tokens = TokenStore(app, apiBase = { baseUrl })
        val clients = Network.build(tokens, baseUrl)
        val repo = DossierMDRepository(
            initialApi = clients.service,
            tokens = tokens,
            health = HealthConnectManager(app),
            appContext = app,
            refreshClients = clients,
        )
        return Fixture(server, baseUrl, tokens, clients, repo, requests)
    }

    private fun epochMap(epoch: TnoCrypto.SignedGrantEpochWire): Map<String, Any> = mapOf(
        "kid" to epoch.kid,
        "issued_at" to epoch.issuedAt,
        "expires_at" to epoch.expiresAt,
        "public_key" to epoch.publicKeyB64u,
        "issuer_public_key" to epoch.issuerPublicKeyB64u,
        "signature" to epoch.signatureB64u,
    )

    private fun epochOut(epoch: Map<String, Any>) = gson.toJson(mapOf("epoch" to epoch, "tno_mode" to "enforce"))

    private fun vaultKeys(epoch: Map<String, Any>, wrappedUserKeys: String? = null) = gson.toJson(
        mapOf("user_id" to "00000000-0000-4000-8000-000000000011", "has_secret_key" to false, "vault_epoch" to epoch) +
            (wrappedUserKeys?.let { mapOf("wrapped_user_keys" to it) } ?: emptyMap()),
    )

    private val tokenPair = """{"access_token":"fixture-access","refresh_token":"fixture-refresh","token_type":"bearer"}"""

    @Test
    fun aServerKeyCheckThatCannotBeReadIsARefusal() {
        var epochBody = """{"epoch":{}}"""
        val fx = fixture { route, _, _ -> if (route == "GET /auth/vault-epoch") epochBody else null }
        try {
            // An unreadable epoch used to come back as "no answer", which the sign-in took for a pass.
            for (body in listOf("""{"epoch":{}}""", epochOut(epochMap(signEpoch(issuerSeed, "ep-ok-000001")).plus("signature" to "AAAA")))) {
                epochBody = body
                try {
                    runBlocking { fx.repo.checkServerPin() }
                    fail("an unverifiable server-key check passed")
                } catch (e: VaultCustody.ServerKeyUnverifiedException) {
                    assertEquals(VaultCustody.PIN_UNVERIFIED_MESSAGE, e.message)
                }
            }
            assertNull(VaultCustody.currentEpochForTest())
            // No known server at all is a refusal too, not a skipped check.
            try {
                runBlocking { fx.repo.checkServerPin(originUrl = null) }
                fail("a check with no origin passed")
            } catch (_: VaultCustody.ServerKeyUnverifiedException) {
                // expected
            }
        } finally {
            fx.close()
        }
    }

    @Test
    fun anEpochOutsideThisDevicesClockSaysToCheckTheDateAndTime() {
        // A fresh, properly signed epoch that the device clock puts two hours in the future (or the
        // past) is a wrong device clock, not an untrusted server: say so, and still refuse.
        var offset = 2L * 3_600L
        val fx = fixture { route, _, _ ->
            if (route == "GET /auth/vault-epoch") epochOut(epochMap(signEpoch(issuerSeed, "ep-clock-0001", offset))) else null
        }
        try {
            for (skew in listOf(2L * 3_600L, -2L * 3_600L)) {
                offset = skew
                try {
                    runBlocking { fx.repo.checkServerPin() }
                    fail("an epoch outside the device clock passed")
                } catch (e: com.dossiermd.data.DeviceClockWrongException) {
                    assertEquals(com.dossiermd.ui.DEVICE_CLOCK_WRONG, e.message)
                    // Still a refusal for every caller that only knows the generic exception.
                    assertTrue(e is VaultCustody.ServerKeyUnverifiedException)
                }
            }
            assertNull(VaultCustody.currentEpochForTest())
            // A badly signed epoch inside the window is still the generic refusal.
            offset = 0L
            val bad = epochMap(signEpoch(issuerSeed, "ep-clock-0002")).plus("signature" to "AAAA")
            val fx2 = fixture { route, _, _ -> if (route == "GET /auth/vault-epoch") epochOut(bad) else null }
            try {
                runBlocking { fx2.repo.checkServerPin() }
                fail("a badly signed epoch passed")
            } catch (e: VaultCustody.ServerKeyUnverifiedException) {
                assertEquals(VaultCustody.PIN_UNVERIFIED_MESSAGE, e.message)
            } finally {
                fx2.close()
            }
        } finally {
            fx.close()
        }
    }

    @Test
    fun aPasswordSignInNeverUnlocksForAServerThePersonHasNotConfirmed() {
        val email = "patient@example.com"
        val password = "correct horse battery staple"
        val account = FakeOpaqueAccount(email, password)
        val epoch = fixtureGrantEpoch()
        val fx = fixture { route, _, body ->
            when (route) {
                "POST /auth/opaque/login/start" -> {
                    val ke1 = TnoCrypto.b64uDecode(JsonParser.parseString(body).asJsonObject.get("ke1").asString)
                    gson.toJson(mapOf("ceremony_id" to "ceremony-1", "ke2" to b64(account.ke2(ke1))))
                }
                "POST /auth/opaque/login/finish" -> tokenPair
                "GET /auth/vault-keys" -> vaultKeys(epoch)
                else -> null
            }
        }
        try {
            // No pin, no confirmation: the keys the session answered with still need the person.
            // The repository used to ignore that answer and pin whatever issuer key arrived.
            val refusal = runCatching { runBlocking { fx.repo.login(email, password) } }.exceptionOrNull()
            assertTrue("expected a first-use confirmation, got $refusal", refusal is ServerPinConfirmationRequiredException)
            assertNull("an epoch was cached for an unconfirmed server", VaultCustody.currentEpochForTest())
            assertNull("the issuer key was pinned without a prompt", VaultCustody.pinnedIssuerForTest())
            assertNull("the unconfirmed sign-in kept its session", runBlocking { fx.tokens.accessToken() })
            assertFalse(fx.repo.zeroKnowledgeAccount())
            assertTrue("no password may be sent", fx.requests.none { it.second.contains(password) })
            assertFalse(fx.paths().contains("POST /auth/login"))

            // Confirmed: the same round now unlocks (its session read then 404s in this fixture).
            val check = (refusal as ServerPinConfirmationRequiredException).check
            VaultCustody.confirmServerKeyPin(check.origin, check.issuerPkB64u, check.pubRecoveryB64u, app)
            runCatching { runBlocking { fx.repo.login(email, password) } }
            assertNotNull("the confirmed server's epoch was not cached", VaultCustody.currentEpochForTest())
            assertTrue("an OPAQUE session is a zero-knowledge account", fx.repo.zeroKnowledgeAccount())
            assertNotNull(runBlocking { fx.tokens.accessToken() })
        } finally {
            fx.close()
        }
    }

    @Test
    fun theSecondFactorStepRefusesAServerWhoseKeysDoNotMatchThePin() {
        val pinned = epochMap(signEpoch(issuerSeed, "ep-pinned-01"))
        val rogue = epochMap(signEpoch(rogueSeed, "ep-rogue-04"))
        val fx = fixture { route, _, _ ->
            when (route) {
                "GET /auth/vault-epoch" -> epochOut(pinned)
                "POST /auth/2fa/verify" -> tokenPair
                // The session answers with keys under ANOTHER issuer than the pinned one.
                "GET /auth/vault-keys" -> vaultKeys(rogue)
                else -> null
            }
        }
        try {
            VaultCustody.confirmServerKeyPin(fx.baseUrl, b64(issuerPub), null, app)
            VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 5 }, "challenge-2fa")

            // This path made no pin check at all.
            val refusal = runCatching { runBlocking { fx.repo.verifyTwofa("challenge-2fa", "123456") } }.exceptionOrNull()
            assertTrue("expected a pin mismatch, got $refusal", refusal is VaultCustody.ServerKeyPinMismatchException)
            assertEquals(VaultCustody.PIN_MISMATCH_MESSAGE, refusal?.message)
            assertTrue(fx.paths().contains("POST /auth/2fa/verify"))
            assertFalse(VaultCustody.hasBundle(familyId))
            assertNull("the refused sign-in kept its session", runBlocking { fx.tokens.accessToken() })
            assertFalse(fx.paths().contains("GET /me"))
        } finally {
            fx.close()
        }
    }

    @Test
    fun aSecondFactorStepIsRefusedBeforeItSendsAnythingToAnUnpinnedOrChangedServer() {
        val rogue = epochMap(signEpoch(rogueSeed, "ep-rogue-05"))
        val fx = fixture { route, _, _ ->
            when (route) {
                "GET /auth/vault-epoch" -> epochOut(rogue)
                "POST /auth/2fa/verify" -> tokenPair
                else -> null
            }
        }
        try {
            VaultCustody.confirmServerKeyPin(fx.baseUrl, b64(issuerPub), null, app)
            VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 5 }, "challenge-pre")
            val refusal = runCatching { runBlocking { fx.repo.verifyTwofa("challenge-pre", "123456") } }.exceptionOrNull()
            assertTrue(refusal is VaultCustody.ServerKeyPinMismatchException)
            assertFalse("the code was sent to a server whose keys changed", fx.paths().contains("POST /auth/2fa/verify"))

            // With no unlock key left (expired, or a restarted app) the step sends nothing either.
            VaultCustody.clearPendingTwofaMuk()
            val noKey = runCatching { runBlocking { fx.repo.verifyTwofa("challenge-pre", "123456") } }.exceptionOrNull()
            assertTrue(noKey is VaultUnlockFailedException)
            assertEquals(VAULT_UNLOCK_FAILED, noKey?.message)
            assertFalse(fx.paths().contains("POST /auth/2fa/verify"))
        } finally {
            fx.close()
        }
    }

    @Test
    fun aFailedVaultUnlockFailsTheSignInInsteadOfBeingSwallowed() {
        val pinned = epochMap(signEpoch(issuerSeed, "ep-pinned-02"))
        val fx = fixture { route, _, _ ->
            when (route) {
                "GET /auth/vault-epoch" -> epochOut(pinned)
                "POST /auth/2fa/verify" -> tokenPair
                // A key bundle this account's unlock key cannot open.
                "GET /auth/vault-keys" -> vaultKeys(pinned, wrappedUserKeys = b64(ByteArray(120) { 0x01 }))
                "GET /me" -> """{"id":"00000000-0000-4000-8000-000000000011","email":"p@example.com","display_name":"P","units":[]}"""
                else -> null
            }
        }
        try {
            VaultCustody.confirmServerKeyPin(fx.baseUrl, b64(issuerPub), null, app)
            VaultCustody.stashPendingTwofaMuk(ByteArray(32) { 5 }, "challenge-unlock")

            val failure = runCatching { runBlocking { fx.repo.verifyTwofa("challenge-unlock", "123456") } }.exceptionOrNull()
            assertTrue("the unlock failure was swallowed: $failure", failure is VaultUnlockFailedException)
            assertEquals(VAULT_UNLOCK_FAILED, failure?.message)
            assertNull("nothing of the failed unwrap travels with the error", failure?.cause)
            assertFalse(VaultCustody.hasBundle(familyId))
            assertNull("a session with a locked vault was kept", runBlocking { fx.tokens.accessToken() })
            assertFalse("the app went on to open the session", fx.paths().contains("GET /me"))
        } finally {
            fx.close()
        }
    }

    // --- 3. a zero-knowledge account's password never reaches the wire ----------------------------

    @Test
    fun aZeroKnowledgeAccountsPasswordIsNeverPutOnTheWire() {
        val fx = fixture { _, _, _ -> "{}" }
        try {
            runBlocking { fx.tokens.save(TokenPair("access-zk", "refresh-zk")) }
            fun post(path: String, body: String) = fx.clients.api.newCall(
                Request.Builder().url("${fx.baseUrl}$path").post(body.toRequestBody(json)).build(),
            ).execute()

            // A legacy account (no OPAQUE session on this device) keeps today's behaviour.
            post("auth/change-password", """{"current_password":"hunter2-hunter2","new_password":"new-secret-123"}""").use {
                assertEquals(200, it.code)
            }
            assertTrue(fx.requests.any { it.first == "POST /auth/change-password" && it.second.contains("hunter2-hunter2") })
            fx.requests.clear()

            VaultCustody.markZeroKnowledgeAccount(app)
            assertTrue(fx.repo.zeroKnowledgeAccount())
            // The legacy change body is refused here; a password-confirmed form becomes the OPAQUE
            // proof, which this server (no `has_secret_key: false`) declines before any exchange.
            for ((path, body, detail) in listOf(
                Triple("auth/change-password", """{"current_password":"hunter2-hunter2","new_password":"new-secret-123"}""",
                    com.dossiermd.security.OpaqueAccount.PASSWORD_CHANGE_NOT_PREPARED),
                Triple("families/$familyId/leave", """{"password":"hunter2-hunter2","stays":true}""",
                    com.dossiermd.security.OpaqueAccount.SECRET_KEY_UNAVAILABLE),
                Triple("auth/2fa/setup", """{"current_password":"hunter2-hunter2"}""",
                    com.dossiermd.security.OpaqueAccount.SECRET_KEY_UNAVAILABLE),
            )) {
                post(path, body).use { response ->
                    assertEquals("$path was not refused", 409, response.code)
                    assertEquals(detail, JsonParser.parseString(response.body.string()).asJsonObject.get("detail").asString)
                }
            }
            assertTrue("a zero-knowledge password reached the server: ${fx.requests}",
                fx.requests.none { it.second.contains("hunter2") })
            assertTrue("only the key read was sent: ${fx.paths()}", fx.paths().all { it == "GET /auth/vault-keys" })
            fx.requests.clear()

            // A passkey-only proof carries no password and goes through as before.
            post("auth/step-up", """{"family_id":"$familyId","passkey_handle":"h","credential":{}}""").use {
                assertEquals(200, it.code)
            }
            assertEquals(listOf("POST /auth/step-up"), fx.paths())

            // Signing out ends it: the next account on this device is judged afresh.
            VaultCustody.clearAll(app)
            assertFalse(fx.repo.zeroKnowledgeAccount())
        } finally {
            fx.close()
        }
    }

    // --- 5. device-sync uploads: the write-only marker, and no keys ------------------------------

    @Test
    fun deviceSyncBatchesCarryTheWriteOnlyMarkerAndNoKeys() {
        assertEquals("X-DossierMD-Background-Write", Network.BACKGROUND_WRITE_HEADER)
        assertEquals("1", Network.BACKGROUND_WRITE_VALUE)
        // Both batch calls the device-sync uploaders make take the marker as a header.
        for (name in listOf("batch", "batchDevice")) {
            val method = ApiService::class.java.methods.single { it.name == name }
            val headers = method.parameterAnnotations.flatMap { it.toList() }.filterIsInstance<retrofit2.http.Header>()
            assertEquals("$name does not carry the write-only marker", listOf(Network.BACKGROUND_WRITE_HEADER), headers.map { it.value })
        }

        val epoch = signEpoch(issuerSeed, "ep-batch-001")
        val wire = CopyOnWriteArrayList<RecordedRequest>()
        val fx = fixture { route, request, _ ->
            wire.add(request)
            if (route.endsWith("/measurements/batch")) """{"measurements":[],"skipped_cloud":0}""" else "[]"
        }
        try {
            runBlocking { fx.tokens.save(TokenPair("access-batch", "refresh-batch")) }
            VaultCustody.confirmServerKeyPin(fx.baseUrl, b64(issuerPub), null, app)
            VaultCustody.storeBundles(listOf(bundle()), epoch, context = app)

            runBlocking {
                fx.clients.service.batchDevice(
                    familyId,
                    MeasurementBatch(source = "device", measurements = emptyList()),
                    backgroundWrite = Network.BACKGROUND_WRITE_VALUE,
                )
            }
            val batch = wire.single { it.path.orEmpty().startsWith("/families/$familyId/measurements/batch") }
            assertNull("a device-sync upload carried keys", batch.getHeader("X-Vault-Grant"))
            // The server takes a keyless batch only when it reads the marker: it must be sent.
            assertEquals(
                "the marker must reach the server",
                Network.BACKGROUND_WRITE_VALUE,
                batch.getHeader(Network.BACKGROUND_WRITE_HEADER),
            )
            assertEquals("Bearer access-batch", batch.getHeader("Authorization"))

            // The same route WITHOUT the marker is an ordinary write: keys, and no marker.
            wire.clear()
            runBlocking {
                fx.clients.service.batchDevice(familyId, MeasurementBatch(source = "device", measurements = emptyList()))
            }
            val keyed = wire.single { it.path.orEmpty().startsWith("/families/$familyId/measurements/batch") }
            assertNotNull("an unmarked batch is not keyless by its path", keyed.getHeader("X-Vault-Grant"))
            assertNull(keyed.getHeader(Network.BACKGROUND_WRITE_HEADER))

            // Control: an interactive read of the same family still carries its grant.
            fx.clients.api.newCall(Request.Builder().url("${fx.baseUrl}families/$familyId/records").build()).execute().close()
            assertNotNull(wire.single { it.path == "/families/$familyId/records" }.getHeader("X-Vault-Grant"))
        } finally {
            fx.close()
        }
    }

    // --- 4. the sign-up accepts the live policy, never constants ---------------------------------

    @Test
    fun theSignUpSendsExactlyTheLivePolicyVersions() {
        val live = mapOf(
            "minimum_age" to 18,
            "terms_version" to "2027-01-05",
            "privacy_version" to "2027-01-06",
            "health_consent_version" to "2027-01-07",
            "age_statement" to "I am 18 or older.",
            "terms_statement" to "I agree to the terms.",
            "health_consent_statement" to "I consent to health data processing.",
            "terms_url" to "https://example.test/terms",
            "privacy_url" to "https://example.test/privacy",
        )
        val fx = fixture { route, _, _ -> if (route == "GET /auth/account-policy") gson.toJson(live) else null }
        try {
            val policy: AccountPolicyOut = runBlocking { fx.repo.accountPolicy() }
            assertEquals("I consent to health data processing.", policy.health_consent_statement)

            val acceptance = requireNotNull(policy.acceptance(ageConfirmed = true, termsAccepted = true, healthDataConsent = true, timezone = "Europe/London"))
            assertEquals("2027-01-05", acceptance.terms_version)
            assertEquals("2027-01-06", acceptance.privacy_version)
            assertEquals("2027-01-07", acceptance.health_consent_version)
            assertEquals("Europe/London", acceptance.timezone)
            assertTrue(acceptance.age_confirmed && acceptance.terms_accepted && acceptance.health_data_consent)

            // Nothing is accepted for the person: every statement must be ticked.
            assertNull(policy.acceptance(ageConfirmed = true, termsAccepted = true, healthDataConsent = false, timezone = null))
            assertNull(policy.acceptance(ageConfirmed = false, termsAccepted = true, healthDataConsent = true, timezone = null))
            // A policy that did not load carries no versions, and so no acceptance and no sign-up.
            val broken = gson.fromJson("""{"minimum_age":18,"terms_version":"2027-01-05"}""", AccountPolicyOut::class.java)
            assertNull(broken.acceptance(ageConfirmed = true, termsAccepted = true, healthDataConsent = true, timezone = null))
        } finally {
            fx.close()
        }

        // No policy, no sign-up: the read fails rather than falling back to anything.
        val down = fixture { _, _, _ -> null }
        try {
            assertTrue(runCatching { runBlocking { down.repo.accountPolicy() } }.isFailure)
        } finally {
            down.close()
        }
    }

    // --- 6. the repository seals journal text exactly as the screen does --------------------------

    @Test
    fun theRepositoryBindsASealedJournalNoteToItsFamilyAndEntry() {
        val userId = "00000000-0000-4000-8000-000000000011"
        val entryId = "99999999-2222-4333-8444-555555555555"
        val day = "2026-11-30"
        val fx = fixture { route, _, _ -> if (route == "PUT /families/$familyId/journal-entries") """{"id":"$entryId"}""" else null }
        try {
            VaultCustody.storeJournalKey(userId, ByteArray(32) { (it + 40).toByte() })
            runBlocking {
                fx.repo.saveJournalEntry(
                    familyId,
                    JournalEntryUpsert(member_id = "mem-1", entry_date = day, text = "a private note"),
                    sealAuthorUserId = userId,
                    entryId = entryId,
                )
            }
            val sent = JsonParser.parseString(fx.requests.single { it.first.startsWith("PUT ") }.second).asJsonObject
            assertEquals("the note left in plain", "", sent.get("text").asString)
            val sealed = sent.get("encrypted_text").asString
            assertEquals(
                "a private note",
                VaultCustody.decryptJournalText(userId, day, sealed, familyId = familyId, entryId = entryId),
            )
            // It used to be sealed without the entry id, so another entry's id opened nothing and
            // the screen's own (family + entry) read fell through to the weaker day-only binding.
            assertNull(VaultCustody.decryptJournalText(userId, day, sealed))
            assertNull(VaultCustody.decryptJournalText(userId, day, sealed, familyId = familyId, entryId = familyId))

            // With the journal key gone the note is refused, never sent in plain.
            VaultCustody.lockInMemory()
            fx.requests.clear()
            val refusal = runCatching {
                runBlocking {
                    fx.repo.saveJournalEntry(
                        familyId,
                        JournalEntryUpsert(member_id = "mem-1", entry_date = day, text = "a private note"),
                        sealAuthorUserId = userId,
                        entryId = entryId,
                    )
                }
            }.exceptionOrNull()
            assertEquals(VaultCustody.JOURNAL_KEY_LOCKED, refusal?.message)
            assertTrue(fx.requests.isEmpty())
        } finally {
            fx.close()
        }
    }
}
