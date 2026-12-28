package com.dossiermd

import com.dossiermd.data.AccountAcceptanceRequest
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Network
import com.dossiermd.data.ServerPinConfirmationRequiredException
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.security.KeyCommitment
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import com.google.gson.Gson
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import okhttp3.Request
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertArrayEquals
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
import java.io.InputStreamReader
import java.nio.ByteBuffer
import java.util.concurrent.CopyOnWriteArrayList
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * Custody hardening security regression suite for Android:
 * - Always-OPAQUE login & sign-up (zero plaintext password in any HTTP request).
 * - Recovery Escrow v4 (1286 B blob + v4 release unseal).
 * - Server-key pinning (bundled tno-pins.json, TOFU confirm, mismatch refusal, survival across logout),
 *       fingerprint helper, self-signed/expired epoch rejection, 428 different-family guard.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class CustodyHardeningTest {
    private val app = RuntimeEnvironment.getApplication()
    private val gson = Gson()

    @After
    fun tearDown() {
        VaultCustody.clearAll(app)
        VaultCustody.resetPinsForTest(app)
    }

    private fun signEpoch(
        issuerSeed: ByteArray,
        epochPk: ByteArray,
        kid: String,
        issuedAt: Long,
        expiresAt: Long,
    ): TnoCrypto.SignedGrantEpochWire {
        val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        val msg = TnoCrypto.concat(
            "dm-grant-epoch-v1|".toByteArray(Charsets.US_ASCII),
            kid.toByteArray(Charsets.US_ASCII),
            ByteBuffer.allocate(8).putLong(issuedAt).array(),
            ByteBuffer.allocate(8).putLong(expiresAt).array(),
            epochPk,
        )
        val sig = TnoCrypto.ed25519Sign(issuerSeed, msg)
        return TnoCrypto.SignedGrantEpochWire(
            kid = kid,
            issuedAt = issuedAt,
            expiresAt = expiresAt,
            publicKeyB64u = TnoCrypto.b64uEncode(epochPk),
            issuerPublicKeyB64u = TnoCrypto.b64uEncode(issuerPub),
            signatureB64u = TnoCrypto.b64uEncode(sig),
        )
    }

    private fun epochJsonMap(ep: TnoCrypto.SignedGrantEpochWire): Map<String, Any> = mapOf(
        "kid" to ep.kid,
        "issued_at" to ep.issuedAt,
        "expires_at" to ep.expiresAt,
        "public_key" to ep.publicKeyB64u,
        "issuer_public_key" to ep.issuerPublicKeyB64u,
        "signature" to ep.signatureB64u,
    )

    /** The fields are emptied by an app lock while the activation runs; the server cannot see that the
     *  new record was made from an empty password. */
    @Test fun aSecretKeyIsNeverBoundToAnEmptyPassword() {
        val refused = org.junit.Assert.assertThrows(IllegalArgumentException::class.java) {
            VaultCustody.buildSecretKeyRebind(
                familyId = "family-1", strictTno = false, oldMuk = ByteArray(32), password = "",
                email = "a@example.test", newSecretKey = "KEY", blindScalar = java.math.BigInteger.ONE,
                evaluatedElementB64 = "", serverPublicKeyB64 = "", credVersion = 2,
                vaultKeys = com.dossiermd.data.VaultKeysOut("user-1", false, wrapped_user_keys = "AAAA", vault_epoch = emptyMap()),
            )
        }
        org.junit.Assert.assertEquals("No password", refused.message)
    }

    @Test
    fun alwaysOpaqueLoginAndSignupNeverSendPassword() {
        val secretPassword = "SuperSecret-Custody-Password-99!"
        val email = "patient@example.com"
        val userId = "00000000-0000-4000-8000-000000000011"
        val familyId = "11111111-2222-4333-8444-555555555555"

        val vecStream = requireNotNull(javaClass.classLoader?.getResourceAsStream("tno_crypto_vectors_v1.json"))
        val vecRoot = JsonParser.parseReader(InputStreamReader(vecStream, Charsets.UTF_8)).asJsonObject
        val opVec = vecRoot.getAsJsonObject("opaque")
        val evalPtB64 = TnoCrypto.b64uEncode(TnoCrypto.hexToBytes(opVec.get("reg_evaluated").asString))
        val serverPubB64 = TnoCrypto.b64uEncode(TnoCrypto.hexToBytes(opVec.get("server_static_pub").asString))

        val issuerSeed = ByteArray(32) { (it + 17).toByte() }
        val epochPk = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 23).toByte() }).publicKey
        val pubRec = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 29).toByte() }).publicKey
        val pubRecB64 = TnoCrypto.b64uEncode(pubRec)
        val nowSec = System.currentTimeMillis() / 1000L
        val epoch = signEpoch(issuerSeed, epochPk, "ep-reg-01", nowSec - 60L, nowSec + 3600L)

        val recorded = CopyOnWriteArrayList<Triple<String, String, String>>()
        var finishBodyCaptured: String? = null

        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path.orEmpty()
                val headersStr = request.headers.toString()
                val bodyStr = request.body.readUtf8()
                recorded.add(Triple(path, headersStr, bodyStr))
                return when {
                    path == "/auth/login" || path == "/auth/register" ->
                        MockResponse().setResponseCode(500).setBody("""{"detail":"legacy password endpoint forbidden"}""")
                    path == "/auth/vault-epoch" ->
                        MockResponse().setHeader("Content-Type", "application/json").setBody(
                            gson.toJson(
                                mapOf(
                                    "epoch" to epochJsonMap(epoch),
                                    "pub_recovery" to pubRecB64,
                                    "recovery_escrow_enabled" to true,
                                    "tno_mode" to "enforce",
                                ),
                            ),
                        )
                    path == "/auth/opaque/register/start" ->
                        MockResponse().setHeader("Content-Type", "application/json").setBody(
                            gson.toJson(
                                mapOf(
                                    "ceremony_id" to "cer-reg-1",
                                    "user_id" to userId,
                                    "family_id" to familyId,
                                    "evaluated_element" to evalPtB64,
                                    "server_public_key" to serverPubB64,
                                    "recovery_escrow_enabled" to true,
                                    "pub_recovery" to pubRecB64,
                                ),
                            ),
                        )
                    path == "/auth/opaque/register/finish" -> {
                        finishBodyCaptured = bodyStr
                        MockResponse().setHeader("Content-Type", "application/json").setBody(
                            """{"access_token":"reg-acc","refresh_token":"reg-ref","token_type":"bearer"}""",
                        )
                    }
                    path == "/auth/opaque/login/start" ->
                        MockResponse().setResponseCode(401).setHeader("Content-Type", "application/json")
                            .setBody("""{"detail":"invalid credentials"}""")
                    else -> MockResponse().setResponseCode(404).setBody("""{"detail":"not found"}""")
                }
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
        try {
            // 1. Login ALWAYS calls /auth/opaque/login/start (never /auth/login) and never transmits password
            runCatching { runBlocking { repo.login(email, secretPassword) } }
            assertTrue(recorded.any { it.first == "/auth/opaque/login/start" })
            assertFalse(recorded.any { it.first == "/auth/login" })

            // 2. Sign-up on unconfirmed custom host first demands server-key fingerprint confirmation
            val acceptance = AccountAcceptanceRequest(
                age_confirmed = true,
                health_consent_version = "2026-10-03",
                health_data_consent = true,
                privacy_version = "2026-10-02",
                terms_accepted = true,
                terms_version = "2026-10-01",
                timezone = "UTC",
            )
            val pinReq = runCatching {
                runBlocking {
                    repo.opaqueRegister(
                        email = email,
                        password = secretPassword,
                        displayName = "Patient",
                        familyName = "Family",
                        country = "GB",
                        acceptance = acceptance,
                    )
                }
            }.exceptionOrNull()
            assertTrue("Expected ServerPinConfirmationRequiredException", pinReq is ServerPinConfirmationRequiredException)
            val check = (pinReq as ServerPinConfirmationRequiredException).check
            assertEquals(
                TnoCrypto.serverKeyFingerprint(TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed), pubRec),
                check.fingerprint,
            )

            // Confirm TOFU pin, then run full OPAQUE sign-up through /register/start -> /register/finish
            VaultCustody.confirmServerKeyPin(check.origin, check.issuerPkB64u, check.pubRecoveryB64u, app)
            // loadSession() will 404 after /register/finish, which is fine — we verify the full finish payload.
            runCatching {
                runBlocking {
                    repo.opaqueRegister(
                        email = email,
                        password = secretPassword,
                        displayName = "Patient",
                        familyName = "Family",
                        country = "GB",
                        acceptance = acceptance,
                    )
                }
            }
            assertTrue(recorded.any { it.first == "/auth/opaque/register/start" })
            assertTrue(recorded.any { it.first == "/auth/opaque/register/finish" })
            assertFalse(recorded.any { it.first == "/auth/register" })

            val finishJson = JsonParser.parseString(requireNotNull(finishBodyCaptured)).asJsonObject
            val opaqueRecRaw = TnoCrypto.b64uDecode(finishJson.get("opaque_record").asString)
            assertEquals(TnoCrypto.OPAQUE_RECORD_LEN, opaqueRecRaw.size)
            assertEquals(0x02.toByte(), opaqueRecRaw[0])
            assertFalse(finishJson.get("wrapped_user_keys").asString.isBlank())
            val recWrapRaw = TnoCrypto.b64uDecode(finishJson.get("recovery_wrapped").asString)
            assertEquals(TnoCrypto.RECOVERY_WRAP_V4_LEN, recWrapRaw.size)
            assertEquals(0x04.toByte(), recWrapRaw[0])
            val escrowRaw = TnoCrypto.b64uDecode(finishJson.get("recovery_hsm_wrapped").asString)
            assertEquals(TnoCrypto.RECOVERY_ESCROW_V4_BLOB_LEN, escrowRaw.size)
            // Key commitments: the server refuses a sign-up without both (KeyCommitmentTest pins the maths).
            val kcStd = TnoCrypto.b64uDecode(finishJson.get("kc_std").asString)
            val kcPriv = TnoCrypto.b64uDecode(finishJson.get("kc_priv").asString)
            assertEquals(KeyCommitment.COMMITMENT_LEN, kcStd.size)
            assertEquals(KeyCommitment.COMMITMENT_LEN, kcPriv.size)
            assertFalse(kcStd.contentEquals(kcPriv))

            // 3. Assert NO HTTP request path, header, or body anywhere contained the password
            for ((path, headers, body) in recorded) {
                assertFalse("Password leaked in path: $path", path.contains(secretPassword))
                assertFalse("Password leaked in headers for $path", headers.contains(secretPassword))
                assertFalse("Password leaked in body for $path", body.contains(secretPassword))
            }
        } finally {
            runBlocking { tokens.clear() }
            clients.api.dispatcher.cancelAll()
            clients.refresh.dispatcher.cancelAll()
            server.shutdown()
        }
    }

    @Test
    fun recoveryEscrowV4BlobFormatAndReleaseUnseal() {
        val recKp = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 41).toByte() })
        val fid = "11111111-2222-3333-4444-555555555555"
        val uid = "00000000-0000-0000-0000-000000000001"
        val email = "  Patient@Example.COM "
        val dkStd = ByteArray(32) { 0x11 }
        val pvSeed = ByteArray(32) { 0x22 }

        val blob = TnoCrypto.sealTier1ToRecovery(
            pubRecovery = recKp.publicKey,
            familyId = fid,
            ownerUserId = uid,
            email = email,
            dkStandard = dkStd,
            privVaultSeed = pvSeed,
        )
        assertEquals(1286, blob.size)
        assertEquals(TnoCrypto.RECOVERY_ESCROW_V4_BLOB_LEN, blob.size)

        // Simulate HSM unsealing v4 blob and re-sealing v4 release bundle to clientRecKp
        val clientRecKp = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 55).toByte() })
        val holdId = "hold-1234"
        val (relCt, relSs) = TnoCrypto.xwingEncaps(clientRecKp.publicKey)
        val relKey = TnoCrypto.hkdfSha256(
            relSs,
            null,
            "dm-recovery-release-v4|$fid|$holdId".toByteArray(Charsets.US_ASCII),
            32,
        )
        val relNonce = ByteArray(12) { 0x33 }
        val relAad = "recovery-release:v4:$fid:$holdId".toByteArray(Charsets.US_ASCII)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding").apply {
            init(Cipher.ENCRYPT_MODE, SecretKeySpec(relKey, "AES"), GCMParameterSpec(128, relNonce))
            updateAAD(relAad)
        }
        val relBundle = TnoCrypto.concat(relCt, relNonce, cipher.doFinal(TnoCrypto.concat(dkStd, pvSeed)))

        val (outDk, outPv) = TnoCrypto.unsealTier1FromRecoveryRelease(clientRecKp, fid, holdId, relBundle)
        assertArrayEquals(dkStd, outDk)
        assertArrayEquals(pvSeed, outPv)

        // Wrong holdId must fail authentication
        try {
            TnoCrypto.unsealTier1FromRecoveryRelease(clientRecKp, fid, "wrong-hold", relBundle)
            fail("Expected release unseal with wrong holdId to fail")
        } catch (_: Exception) {
            // expected
        }
    }

    @Test
    fun serverKeyPinningHostedTofuMismatchAndSurvivesLogout() {
        // 1. Verify bundled tno-pins.json is on classpath via Gradle Sync task
        val pinStream = javaClass.classLoader?.getResourceAsStream("tno-pins.json")
        assertNotNull("Expected tno-pins.json in unit-test resources", pinStream)
        pinStream?.close()

        val nowSec = System.currentTimeMillis() / 1000L
        val issuerSeed1 = ByteArray(32) { (it + 1).toByte() }
        val issuerPub1 = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed1)
        val issuerSeed2 = ByteArray(32) { (it + 2).toByte() }
        val epochPk = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 3).toByte() }).publicKey
        val pubRec1 = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 4).toByte() }).publicKey
        val pubRec2 = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 5).toByte() }).publicKey

        val ep1 = signEpoch(issuerSeed1, epochPk, "pin-ep-1", nowSec - 60L, nowSec + 3600L)
        val ep2 = signEpoch(issuerSeed2, epochPk, "pin-ep-2", nowSec - 60L, nowSec + 3600L)

        // 2. Populated hosted pin: hard-verify issuer & pub_recovery hash
        val hostedOrigin = "https://dossiermd.example.org"
        VaultCustody.setBundledPinsForTest(
            mapOf(
                "dossiermd.example.org" to VaultCustody.ServerKeyPin(
                    issuerEd25519B64u = TnoCrypto.b64uEncode(issuerPub1),
                    recoveryXwingSha256Hex = TnoCrypto.bytesToHex(TnoCrypto.sha256(pubRec1)),
                ),
            ),
        )
        assertTrue(
            VaultCustody.checkServerKeyPin(hostedOrigin, ep1, TnoCrypto.b64uEncode(pubRec1), app)
                is VaultCustody.ServerPinCheckResult.Verified,
        )
        val badIssuer = VaultCustody.checkServerKeyPin(hostedOrigin, ep2, TnoCrypto.b64uEncode(pubRec1), app)
        assertTrue(badIssuer is VaultCustody.ServerPinCheckResult.Mismatch)
        assertEquals(VaultCustody.PIN_MISMATCH_MESSAGE, (badIssuer as VaultCustody.ServerPinCheckResult.Mismatch).message)

        val badRec = VaultCustody.checkServerKeyPin(hostedOrigin, ep1, TnoCrypto.b64uEncode(pubRec2), app)
        assertTrue(badRec is VaultCustody.ServerPinCheckResult.Mismatch)
        assertEquals(VaultCustody.PIN_MISMATCH_MESSAGE, (badRec as VaultCustody.ServerPinCheckResult.Mismatch).message)

        // 3. Custom host TOFU: requires confirmation first, then survives clearAll() logout
        val customOrigin = "https://selfhosted.example.test:8443"
        val firstCheck = VaultCustody.checkServerKeyPin(customOrigin, ep1, TnoCrypto.b64uEncode(pubRec1), app)
        assertTrue(firstCheck is VaultCustody.ServerPinCheckResult.ConfirmationRequired)
        val confirm = firstCheck as VaultCustody.ServerPinCheckResult.ConfirmationRequired
        assertEquals(TnoCrypto.serverKeyFingerprint(issuerPub1, pubRec1), confirm.fingerprint)
        // Without a recovery key it shows what web and the server-fingerprint command show.
        val noRecovery = VaultCustody.checkServerKeyPin(customOrigin, ep1, null, app)
        assertEquals(TnoCrypto.b64uEncode(issuerPub1), (noRecovery as VaultCustody.ServerPinCheckResult.ConfirmationRequired).fingerprint)

        VaultCustody.confirmServerKeyPin(customOrigin, confirm.issuerPkB64u, confirm.pubRecoveryB64u, app)
        assertTrue(
            VaultCustody.checkServerKeyPin(customOrigin, ep1, TnoCrypto.b64uEncode(pubRec1), app)
                is VaultCustody.ServerPinCheckResult.Verified,
        )

        // Logout MUST NOT clear the pin
        VaultCustody.clearAll(app)
        assertTrue(
            VaultCustody.checkServerKeyPin(customOrigin, ep1, TnoCrypto.b64uEncode(pubRec1), app)
                is VaultCustody.ServerPinCheckResult.Verified,
        )
        val postLogoutMismatch = VaultCustody.checkServerKeyPin(customOrigin, ep2, TnoCrypto.b64uEncode(pubRec1), app)
        assertTrue(postLogoutMismatch is VaultCustody.ServerPinCheckResult.Mismatch)
        assertEquals(VaultCustody.PIN_MISMATCH_MESSAGE, (postLogoutMismatch as VaultCustody.ServerPinCheckResult.Mismatch).message)

        // verifyRecoveryKeyAgainstPin rejects mismatched pub_recovery before escrow sealing
        try {
            VaultCustody.verifyRecoveryKeyAgainstPin(customOrigin, pubRec2, app)
            fail("Expected ServerKeyPinMismatchException for mismatched pub_recovery")
        } catch (e: VaultCustody.ServerKeyPinMismatchException) {
            assertEquals(VaultCustody.PIN_MISMATCH_MESSAGE, e.message)
        }
    }

    @Test
    fun selfSignedAndExpiredEpochsRejected() {
        val nowSec = System.currentTimeMillis() / 1000L
        val realIssuerSeed = ByteArray(32) { 0x10 }
        val realIssuerPub = TnoCrypto.ed25519PublicKeyFromSeed(realIssuerSeed)
        val rogueIssuerSeed = ByteArray(32) { 0x20 }
        val epochPk = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x30 }).publicKey

        // Self-signed under rogue issuer must be rejected when pinned to realIssuerPub
        val rogueEpoch = signEpoch(rogueIssuerSeed, epochPk, "rogue001", nowSec - 60L, nowSec + 3600L)
        try {
            TnoCrypto.verifyGrantEpoch(rogueEpoch, pinnedIssuerPublicKey = realIssuerPub, nowSec = nowSec)
            fail("Expected self-signed rogue epoch to be rejected")
        } catch (_: IllegalArgumentException) {
            // expected
        }

        // Expired epoch (normal timestamp) must be rejected
        val expiredEpoch = signEpoch(realIssuerSeed, epochPk, "exp00001", nowSec - 7200L, nowSec - 3600L)
        try {
            TnoCrypto.verifyGrantEpoch(expiredEpoch, pinnedIssuerPublicKey = realIssuerPub, nowSec = nowSec)
            fail("Expected expired epoch to be rejected")
        } catch (_: IllegalArgumentException) {
            // expected
        }

        // Expired epoch with expiresAt <= 1e9 must ALSO be rejected (no legacy bypass)
        val lowTsEpoch = signEpoch(realIssuerSeed, epochPk, "low00001", 1_000L, 4_600L)
        try {
            TnoCrypto.verifyGrantEpoch(lowTsEpoch, pinnedIssuerPublicKey = realIssuerPub)
            fail("Expected expiresAt <= 1e9 epoch to be rejected")
        } catch (_: IllegalArgumentException) {
            // expected
        }
    }

    @Test
    fun http428NamingDifferentFamilySendsNoKeys() {
        val familyA = "11111111-2222-4333-8444-555555555551"
        val familyB = "11111111-2222-4333-8444-555555555552"
        val nowSec = System.currentTimeMillis() / 1000L
        val issuerSeed = ByteArray(32) { 0x44 }
        val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        val epochPk = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x55 }).publicKey
        val pubRec = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x66 }).publicKey
        val ep = signEpoch(issuerSeed, epochPk, "ep428001", nowSec - 60L, nowSec + 3600L)

        val requests = CopyOnWriteArrayList<RecordedRequest>()
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests.add(request)
                val path = request.path.orEmpty()
                return when {
                    path == "/families/$familyA/records" && requests.count { it.path == path } == 1 ->
                        // Attack: response to Family A request asks for Family B keys in detail.family_id
                        MockResponse().setResponseCode(428).setHeader("Content-Type", "application/json").setBody(
                            gson.toJson(
                                mapOf(
                                    "detail" to mapOf(
                                        "code" to "vault_grant_stale",
                                        "family_id" to familyB,
                                        "vault_epoch" to epochJsonMap(ep),
                                    ),
                                ),
                            ),
                        )
                    path == "/me/profile" ->
                        // Attack: non-family path asks for Family B keys
                        MockResponse().setResponseCode(428).setHeader("Content-Type", "application/json").setBody(
                            gson.toJson(
                                mapOf(
                                    "detail" to mapOf(
                                        "code" to "vault_locked",
                                        "family_id" to familyB,
                                        "vault_epoch" to epochJsonMap(ep),
                                    ),
                                ),
                            ),
                        )
                    path == "/families/$familyB/records" -> {
                        val seen = requests.count { it.path == path }
                        if (seen == 1) {
                            MockResponse().setResponseCode(428).setHeader("Content-Type", "application/json").setBody(
                                gson.toJson(
                                    mapOf(
                                        "detail" to mapOf(
                                            "code" to "vault_grant_stale",
                                            "family_id" to familyB,
                                            "vault_epoch" to epochJsonMap(ep),
                                        ),
                                    ),
                                ),
                            )
                        } else {
                            MockResponse().setResponseCode(200).setBody("""{"ok":true}""")
                        }
                    }
                    else -> MockResponse().setResponseCode(200).setBody("""{"ok":true}""")
                }
            }
        }
        server.start()
        val baseUrl = server.url("/").toString()
        val tokens = TokenStore(app, apiBase = { baseUrl })
        val clients = Network.build(tokens, baseUrl)
        try {
            runBlocking { tokens.save(TokenPair("access-428", "refresh-428")) }
            VaultCustody.confirmServerKeyPin(baseUrl, TnoCrypto.b64uEncode(issuerPub), TnoCrypto.b64uEncode(pubRec), app)
            VaultCustody.storeBundles(
                incoming = listOf(
                    TnoCrypto.VaultKeyBundle(familyA, 1, ByteArray(32) { 0x01 }),
                    TnoCrypto.VaultKeyBundle(familyB, 1, ByteArray(32) { 0x02 }),
                ),
                epoch = ep,
                context = app,
            )

            // 1. Request to Family A whose 428 names Family B MUST NOT retry or send Family B keys
            val respA = clients.api.newCall(Request.Builder().url("${baseUrl}families/$familyA/records").build()).execute()
            assertEquals(428, respA.code)
            respA.close()
            assertEquals(1, requests.count { it.path == "/families/$familyA/records" })

            // 2. Request to /me/profile (no addressed family) whose 428 names Family B MUST NOT retry or send any grant
            val respMe = clients.api.newCall(Request.Builder().url("${baseUrl}me/profile").build()).execute()
            assertEquals(428, respMe.code)
            respMe.close()
            val meReqs = requests.filter { it.path == "/me/profile" }
            assertEquals(1, meReqs.size)
            assertNull(meReqs.single().getHeader("X-Vault-Grant"))

            // 3. Control: Request to Family B whose 428 names Family B (matching!) DOES retry with X-Vault-Grant
            val respB = clients.api.newCall(Request.Builder().url("${baseUrl}families/$familyB/records").build()).execute()
            assertEquals(200, respB.code)
            respB.close()
            val bReqs = requests.filter { it.path == "/families/$familyB/records" }
            assertEquals(2, bReqs.size)
            assertNotNull(bReqs[1].getHeader("X-Vault-Grant"))
        } finally {
            runBlocking { tokens.clear() }
            clients.api.dispatcher.cancelAll()
            clients.refresh.dispatcher.cancelAll()
            server.shutdown()
        }
    }

    // --- 428 vault_key_epoch_mismatch: one refresh of that family's keys, one re-send -----------

    private class KeyEpochRun(
        val status: Int,
        val body: String,
        val recordsRequests: List<RecordedRequest>,
        val keysRequests: List<RecordedRequest>,
        val heldA: Int?,
        val heldB: Int?,
        val sessionKept: Boolean,
    )

    private val keyEpochFamilyA = "11111111-2222-4333-8444-5555555555a1"
    private val keyEpochFamilyB = "11111111-2222-4333-8444-5555555555b2"

    /**
     * Family A and B are held at key epoch 1. `GET families/A/records` is answered 428
     * `vault_key_epoch_mismatch` ([expected]) [mismatches] times and then 200; `auth/vault-keys`
     * answers [keysStatus] with [demoBundles] (family id to key epoch). With [newApiKey] the
     * request is `POST me/api-tokens`, which names family A in its body.
     */
    private fun keyEpochRun(
        demoBundles: List<Pair<String, Int>>,
        mismatches: Int = 1,
        expected: Int = 2,
        keysStatus: Int = 200,
        namedFamily: String = keyEpochFamilyA,
        demoSession: Boolean = true,
        newApiKey: Boolean = false,
    ): KeyEpochRun {
        // These refreshes take the server's unwrapped demo keys, which only a demo session does.
        VaultCustody.acceptDemoBundles = demoSession
        val nowSec = System.currentTimeMillis() / 1000L
        val issuerSeed = ByteArray(32) { 0x47 }
        val epochPk = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x57 }).publicKey
        val ep = signEpoch(issuerSeed, epochPk, "epkey001", nowSec - 60L, nowSec + 3600L)
        val requests = CopyOnWriteArrayList<RecordedRequest>()
        val recordsPath = if (newApiKey) "/me/api-tokens" else "/families/$keyEpochFamilyA/records"
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests.add(request)
                val json = MockResponse().setHeader("Content-Type", "application/json")
                return when (request.path.orEmpty()) {
                    recordsPath ->
                        if (requests.count { it.path == recordsPath } <= mismatches) {
                            json.setResponseCode(428).setBody(
                                gson.toJson(
                                    mapOf(
                                        "detail" to mapOf(
                                            "code" to "vault_key_epoch_mismatch",
                                            "message" to "Vault key epoch mismatch; refresh family key material and retry.",
                                            "family_id" to namedFamily,
                                            "expected_key_epoch" to expected,
                                            "actual_key_epoch" to 1,
                                            "vault_epoch" to epochJsonMap(ep),
                                        ),
                                    ),
                                ),
                            )
                        } else {
                            json.setBody("""{"id":"t","name":"n","family_id":"$keyEpochFamilyA","scopes":[],"read_only":true,"last_four":"abcd","created_at":"2026-01-01T00:00:00Z"}""")
                        }
                    "/auth/vault-keys" -> json.setResponseCode(keysStatus).setBody(
                        gson.toJson(
                            mapOf(
                                "user_id" to "00000000-0000-4000-8000-000000000021",
                                "has_secret_key" to false,
                                "vault_epoch" to epochJsonMap(ep),
                                "demo_bundles" to demoBundles.map { (family, keyEpoch) ->
                                    mapOf(
                                        "family_id" to family,
                                        "key_epoch" to keyEpoch,
                                        "dk_standard" to TnoCrypto.b64uEncode(ByteArray(32) { (0x30 + keyEpoch).toByte() }),
                                    )
                                },
                            ),
                        ),
                    )
                    else -> json.setResponseCode(404).setBody("""{"detail":"not found"}""")
                }
            }
        }
        server.start()
        val baseUrl = server.url("/").toString()
        val tokens = TokenStore(app, apiBase = { baseUrl })
        val clients = Network.build(tokens, baseUrl)
        try {
            runBlocking { tokens.save(TokenPair("access-epoch", "refresh-epoch")) }
            val owner = tokens.refreshOwner()
            VaultCustody.confirmServerKeyPin(baseUrl, TnoCrypto.b64uEncode(TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)), null, app)
            VaultCustody.storeBundles(
                incoming = listOf(
                    TnoCrypto.VaultKeyBundle(keyEpochFamilyA, 1, ByteArray(32) { 0x01 }),
                    TnoCrypto.VaultKeyBundle(keyEpochFamilyB, 1, ByteArray(32) { 0x02 }),
                ),
                epoch = ep,
                context = app,
            )
            val (status, text) = if (newApiKey) {
                200 to runBlocking { clients.service.createApiToken(com.dossiermd.data.ApiTokenCreate("n", "", keyEpochFamilyA)) }.id
            } else {
                clients.api.newCall(Request.Builder().url("${baseUrl}families/$keyEpochFamilyA/records").build()).execute()
                    .use { it.code to it.body.string() }
            }
            return KeyEpochRun(
                status = status,
                body = text,
                recordsRequests = requests.filter { it.path == recordsPath },
                keysRequests = requests.filter { it.path == "/auth/vault-keys" },
                heldA = VaultCustody.heldKeyEpoch(keyEpochFamilyA),
                heldB = VaultCustody.heldKeyEpoch(keyEpochFamilyB),
                sessionKept = owner != null && tokens.refreshOwner() == owner,
            )
        } finally {
            runBlocking { tokens.clear() }
            clients.api.dispatcher.cancelAll()
            clients.refresh.dispatcher.cancelAll()
            server.shutdown()
            VaultCustody.clearAll(app)
            VaultCustody.resetPinsForTest(app)
            VaultCustody.acceptDemoBundles = false
            com.dossiermd.data.VaultUnlockPrompt.clear()
        }
    }

    @Test
    fun aNewApiKeyAlsoRefreshesTheKeysThatMovedOn() {
        val run = keyEpochRun(listOf(keyEpochFamilyA to 2), newApiKey = true)
        assertEquals(1, run.keysRequests.size)
        assertEquals(2, run.recordsRequests.size)
        assertEquals(2, run.heldA)
        assertEquals(1, run.heldB)
    }

    /** One family-key wrap for [uid] at [epoch], self-signed, as `auth/vault-keys` sends it. */
    private fun selfSignedVaultKeys(uid: String, family: String, epoch: Int, muk: ByteArray): com.dossiermd.data.VaultKeysOut {
        val xwingSeed = ByteArray(32) { (it + 1).toByte() }
        val edSeed = ByteArray(32) { (it + 33).toByte() }
        val userKp = TnoCrypto.xwingKeygenDerand(xwingSeed)
        val aad = "fmk:v3:$family:$uid:$epoch".toByteArray(Charsets.US_ASCII)
        val wrappedVk = TnoCrypto.wrapKeyToXwing(userKp.publicKey, ByteArray(64) { (it + epoch).toByte() }, aad)
        val sig = TnoCrypto.ed25519Sign(
            edSeed,
            TnoCrypto.concat("dm-fmk-sig-v3|".toByteArray(Charsets.US_ASCII), aad, "|".toByteArray(Charsets.US_ASCII), wrappedVk),
        )
        return com.dossiermd.data.VaultKeysOut(
            user_id = uid,
            has_secret_key = false,
            pub_user_kem = TnoCrypto.b64uEncode(userKp.publicKey),
            pub_user_sign = TnoCrypto.b64uEncode(TnoCrypto.ed25519PublicKeyFromSeed(edSeed)),
            wrapped_user_keys = TnoCrypto.b64uEncode(TnoCrypto.wrapUserPrivateBundle(muk, xwingSeed, edSeed, uid)),
            family_keys = listOf(
                com.dossiermd.data.FamilyMemberKeyOut(
                    family_id = family,
                    key_epoch = epoch,
                    strict_tno = false,
                    recovery_escrow_active = true,
                    wrapped_vk = TnoCrypto.b64uEncode(wrappedVk),
                    signer_user_id = uid,
                    signature = TnoCrypto.b64uEncode(sig),
                ),
            ),
            vault_epoch = emptyMap(),
        )
    }

    // An email change marks a family's 72-hour recovery copy out of date; the next unlock seals
    // it again under the current address (twin of web vaultCustody.test.ts resealStaleRecoveryCopies).
    @Test
    fun anOutOfDateRecoveryCopyIsSealedAgainUnderThePinnedKey() {
        val uid = "00000000-0000-4000-8000-0000000000f2"
        val muk = ByteArray(32) { (it + 9).toByte() }
        val origin = "https://reseal.example.test"
        val issuer = TnoCrypto.b64uEncode(TnoCrypto.ed25519PublicKeyFromSeed(ByteArray(32) { 0x49 }))
        val pubRec = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x51 }).publicKey
        val other = TnoCrypto.xwingKeygenDerand(ByteArray(32) { 0x52 }).publicKey
        VaultCustody.confirmServerKeyPin(origin, issuer, TnoCrypto.b64uEncode(pubRec), app)
        try {
            val base = selfSignedVaultKeys(uid, keyEpochFamilyA, 1, muk)
            assertEquals(1, VaultCustody.unlockFromVaultKeys(base, muk.copyOf(), app))
            val stale = base.copy(family_keys = base.family_keys!!.map { it.copy(recovery_escrow_stale = true) })
            val sent = mutableListOf<com.dossiermd.data.StrictTnoIn>()
            runBlocking {
                // Nothing out of date: nothing is asked or sent.
                var asked = false
                assertEquals(0, VaultCustody.resealStaleRecoveryCopies(base, origin, { "new@example.test" }, { asked = true; null }, { sent += it }, app))
                assertFalse(asked)
                // A recovery key the device has not pinned: nothing is sealed.
                assertEquals(0, VaultCustody.resealStaleRecoveryCopies(stale, origin, { "new@example.test" }, { TnoCrypto.b64uEncode(other) }, { sent += it }, app))
                // The family has a newer key than this phone holds: a copy of the old one would open nothing.
                val newer = stale.copy(family_keys = stale.family_keys!!.map { it.copy(key_epoch = 2) })
                assertEquals(0, VaultCustody.resealStaleRecoveryCopies(newer, origin, { "new@example.test" }, { TnoCrypto.b64uEncode(pubRec) }, { sent += it }, app))
                assertTrue(sent.isEmpty())
                assertEquals(1, VaultCustody.resealStaleRecoveryCopies(stale, origin, { "new@example.test" }, { TnoCrypto.b64uEncode(pubRec) }, { sent += it }, app))
            }
            assertEquals(1, sent.size)
            assertEquals(keyEpochFamilyA, sent[0].family_id)
            assertEquals(1286, TnoCrypto.b64uDecode(sent[0].recovery_hsm_wrapped!!).size)
        } finally {
            VaultCustody.clearAll(app)
            VaultCustody.resetPinsForTest(app)
        }
    }

    @Test
    fun aSignInAfterSignOutRefusesAWrapOlderThanTheHighestEpochAdopted() {
        val uid = "00000000-0000-4000-8000-0000000000f1"
        val muk = ByteArray(32) { (it + 7).toByte() }
        val issuer = TnoCrypto.b64uEncode(TnoCrypto.ed25519PublicKeyFromSeed(ByteArray(32) { 0x48 }))
        VaultCustody.confirmServerKeyPin("https://floor.example.test", issuer, null, app)
        try {
            assertEquals(1, VaultCustody.unlockFromVaultKeys(selfSignedVaultKeys(uid, keyEpochFamilyA, 3, muk), muk.copyOf(), app))
            VaultCustody.clearAll(app)
            assertNull(VaultCustody.heldKeyEpoch(keyEpochFamilyA))
            // The server hands the next full sign-in the wrap from before the family's keys rotated.
            assertEquals(0, VaultCustody.unlockFromVaultKeys(selfSignedVaultKeys(uid, keyEpochFamilyA, 2, muk), muk.copyOf(), app))
            assertNull(VaultCustody.heldKeyEpoch(keyEpochFamilyA))
            // The same epoch again is fine.
            assertEquals(1, VaultCustody.unlockFromVaultKeys(selfSignedVaultKeys(uid, keyEpochFamilyA, 3, muk), muk.copyOf(), app))
            assertEquals(3, VaultCustody.heldKeyEpoch(keyEpochFamilyA))
        } finally {
            VaultCustody.clearAll(app)
            VaultCustody.resetPinsForTest(app)
        }
    }

    @Test
    fun demoBundlesAreIgnoredOutsideADemoSession() {
        // A server that sends unwrapped keys to a real login is substituting keys it knows.
        val run = keyEpochRun(demoBundles = listOf(keyEpochFamilyA to 2), demoSession = false)
        assertKeysChanged(run)
        assertEquals(1, run.heldA)
        assertEquals(1, run.recordsRequests.size)
    }

    /** The refused call: still DossierMD's 428 with its code, now saying [VAULT_KEYS_CHANGED]. */
    private fun assertKeysChanged(run: KeyEpochRun) {
        assertEquals(428, run.status)
        val detail = com.google.gson.JsonParser.parseString(run.body).asJsonObject.getAsJsonObject("detail")
        assertEquals("vault_key_epoch_mismatch", detail.get("code").asString)
        assertEquals(com.dossiermd.data.VAULT_KEYS_CHANGED, detail.get("message").asString)
        // The replay drain reads the same answer as "awaits vault keys": every entry stays live.
        assertTrue(com.dossiermd.data.offline.replayAwaitsVaultKeys(run.status, run.body))
        assertTrue(com.dossiermd.data.isVaultKeyEpochMismatch(run.status, run.body))
        assertTrue("a key-epoch refusal ended the session", run.sessionKept)
        assertEquals("another family's bundle changed", 1, run.heldB)
    }

    @Test
    fun aKeyEpochMismatchRefreshesThatFamilysKeysOnceAndResendsOnce() {
        // The fresh answer also offers family B a newer bundle: a refresh for A must not take it.
        val run = keyEpochRun(demoBundles = listOf(keyEpochFamilyA to 2, keyEpochFamilyB to 5))

        assertEquals(200, run.status)
        assertEquals(1, run.keysRequests.size)
        val keys = run.keysRequests.single()
        assertEquals("GET", keys.method)
        assertEquals("Bearer access-epoch", keys.getHeader("Authorization"))
        assertNull("the key fetch carries no grant", keys.getHeader("X-Vault-Grant"))
        assertEquals(2, run.recordsRequests.size)
        val first = run.recordsRequests[0].getHeader("X-Vault-Grant")
        val second = run.recordsRequests[1].getHeader("X-Vault-Grant")
        assertNotNull(first)
        assertNotNull(second)
        assertTrue("the re-send must carry a fresh grant", first != second)
        assertEquals(2, run.heldA)
        assertEquals("another family's bundle changed", 1, run.heldB)
        assertTrue(run.sessionKept)
    }

    @Test
    fun aKeyEpochMismatchWithNoNewerBundleFailsWithTheFixedMessageAndSendsNothingMore() {
        // No bundle for this family at all, the same epoch, and a LOWER epoch: none is accepted.
        for (bundles in listOf(emptyList(), listOf(keyEpochFamilyA to 1), listOf(keyEpochFamilyA to 0), listOf(keyEpochFamilyB to 9))) {
            val run = keyEpochRun(demoBundles = bundles)
            assertKeysChanged(run)
            assertEquals("$bundles: one refresh only", 1, run.keysRequests.size)
            assertEquals("$bundles: no re-send without newer keys", 1, run.recordsRequests.size)
            assertEquals("$bundles: the held bundle was replaced", 1, run.heldA)
        }
    }

    @Test
    fun aKeyFetchThatFailsLeavesEverythingAndFailsWithTheFixedMessage() {
        val run = keyEpochRun(demoBundles = listOf(keyEpochFamilyA to 2), keysStatus = 503)
        assertKeysChanged(run)
        assertEquals(1, run.keysRequests.size)
        assertEquals(1, run.recordsRequests.size)
        assertEquals(1, run.heldA)
    }

    @Test
    fun aRefreshThatDoesNotReachTheServersEpochIsNotResent() {
        val run = keyEpochRun(demoBundles = listOf(keyEpochFamilyA to 2), expected = 3)
        assertKeysChanged(run)
        assertEquals(1, run.keysRequests.size)
        assertEquals(1, run.recordsRequests.size)
    }

    @Test
    fun aResendRefusedTheSameWayStopsThereAndNeverLoops() {
        val run = keyEpochRun(demoBundles = listOf(keyEpochFamilyA to 2), mismatches = 5)
        assertKeysChanged(run)
        assertEquals("one refresh per request", 1, run.keysRequests.size)
        assertEquals("one re-send per request", 2, run.recordsRequests.size)
        assertEquals(2, run.heldA)
    }

    @Test
    fun aKeyEpochMismatchNamingAnotherFamilyRefreshesNothing() {
        val run = keyEpochRun(demoBundles = listOf(keyEpochFamilyA to 2, keyEpochFamilyB to 2), namedFamily = keyEpochFamilyB)
        assertKeysChanged(run)
        assertEquals(0, run.keysRequests.size)
        assertEquals(1, run.recordsRequests.size)
        assertEquals(1, run.heldA)
    }
}
