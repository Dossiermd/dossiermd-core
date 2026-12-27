package com.dossiermd

import com.dossiermd.data.ApiTokenCreate
import com.dossiermd.data.JournalEntryOut
import com.dossiermd.data.McpTokenCreate
import com.dossiermd.data.MeasurementBatch
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.Network
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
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
import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

/**
 * Grant, background-write and journal security regression suite for Android:
 * - Minimal per-request `X-Vault-Grant` (default sends ONLY `dk_standard`, `flags == 0x00`),
 *        one re-send per code on `428 vault_private_key_required` (`flags == 0x01`) and
 *        `428 vault_pending_batches` (`flags == 0x02`), added up, for the addressed family only.
 * - Background health/CGM/measurement uploads marked `X-DossierMD-Background-Write: 1`
 *        NEVER attach `X-Vault-Grant` and SEND the marker (the server takes a keyless write only
 *        when it reads it). No route is keyless by its path: an unmarked batch carries keys.
 * - `0x04` journal AAD binds `entry_id` + `family_id` (`dm-journal-v3:v2:{family_id}:{entry_id}`);
 *         swapping `entry_id` or `family_id` fails decryption.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class GrantCustodyTest {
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

    internal data class OpenedGrant(
        val flags: Int,
        val dkStandard: ByteArray,
        val dkPrivate: ByteArray?,
        val privVaultSeed: ByteArray?,
        val privVaultPrivateSeed: ByteArray?,
    )

    internal fun openVaultGrant(
        headerValue: String,
        epochKp: TnoCrypto.XWingKeyPair,
        bearerToken: String,
        method: String,
        path: String,
    ): OpenedGrant {
        val raw = TnoCrypto.b64uDecode(headerValue)
        assertEquals(1.toByte(), raw[0])
        val kidBytes = raw.copyOfRange(1, 17)
        val tsBytes = raw.copyOfRange(17, 25)
        val kemCt = raw.copyOfRange(25, 25 + TnoCrypto.XWING_CT_LEN)
        val nonce = raw.copyOfRange(25 + TnoCrypto.XWING_CT_LEN, 25 + TnoCrypto.XWING_CT_LEN + 12)
        val ct = raw.copyOfRange(25 + TnoCrypto.XWING_CT_LEN + 12, raw.size)

        val ss = TnoCrypto.xwingDecaps(kemCt, epochKp)
        val tokenHash = TnoCrypto.sha256(bearerToken.toByteArray(Charsets.UTF_8))
        val cleanPath = path.substringBefore('?')
        val aad = TnoCrypto.concat(
            "dm-vault-grant-v1|".toByteArray(Charsets.US_ASCII),
            kidBytes,
            tsBytes,
            tokenHash,
            "|${method.trim().uppercase()}|$cleanPath".toByteArray(Charsets.UTF_8),
        )
        val aeadKey = TnoCrypto.hkdfSha256(
            ss,
            null,
            TnoCrypto.concat("dm-grant-aead-v1|".toByteArray(Charsets.US_ASCII), aad),
            32,
        )
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(aeadKey, "AES"), GCMParameterSpec(128, nonce))
        cipher.updateAAD(aad)
        val pt = cipher.doFinal(ct)
        // header: version(1) || family_id(16) || key_epoch(2) || flags(1) = 20 bytes
        assertEquals(1.toByte(), pt[0])
        val flags = pt[19].toInt() and 0xff
        var off = 20
        val dkStd = pt.copyOfRange(off, off + 32); off += 32
        val dkPriv = if ((flags and 0x01) != 0) {
            pt.copyOfRange(off, off + 32).also { off += 32 }
        } else {
            null
        }
        val pvSeed = if ((flags and 0x02) != 0) {
            pt.copyOfRange(off, off + 32).also { off += 32 }
        } else {
            null
        }
        val pvpSeed = if ((flags and 0x04) != 0) {
            pt.copyOfRange(off, off + 32).also { off += 32 }
        } else {
            null
        }
        assertEquals("Unexpected trailing bytes in grant payload", pt.size, off)
        return OpenedGrant(flags, dkStd, dkPriv, pvSeed, pvpSeed)
    }

    @Test
    fun defaultVaultGrantSendsOnlyDkStandardFlagsZero() {
        val fid = "11111111-2222-4333-8444-555555555555"
        val bearer = "bearer-grant-default"
        val nowSec = System.currentTimeMillis() / 1000L
        val issuerSeed = ByteArray(32) { (it + 11).toByte() }
        val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        val epochKp = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 22).toByte() })
        val ep = signEpoch(issuerSeed, epochKp.publicKey, "epwp800000000001", nowSec - 60L, nowSec + 3600L)
        val origin = "https://grant-default.example.test"

        val dkStd = ByteArray(32) { 0x11 }
        val dkPriv = ByteArray(32) { 0x22 }
        val pvSeed = ByteArray(32) { 0x33 }
        val pvpSeed = ByteArray(32) { 0x44 }

        VaultCustody.confirmServerKeyPin(origin, TnoCrypto.b64uEncode(issuerPub), null, app)
        VaultCustody.storeBundles(
            incoming = listOf(TnoCrypto.VaultKeyBundle(fid, 1, dkStd, dkPriv, pvSeed, pvpSeed)),
            epoch = ep,
            context = app,
        )

        val defaultHeader = requireNotNull(
            VaultCustody.grantHeaderForRequest(
                rawPath = "/families/$fid/records",
                method = "GET",
                bearerToken = bearer,
                originUrl = origin,
                context = app,
            ),
        )
        val opened = openVaultGrant(defaultHeader, epochKp, bearer, "GET", "/families/$fid/records")
        assertEquals(0x00, opened.flags)
        assertArrayEquals(dkStd, opened.dkStandard)
        assertNull(opened.dkPrivate)
        assertNull(opened.privVaultSeed)
        assertNull(opened.privVaultPrivateSeed)

        // After a 72-hour recovery the phone holds the standard key alone, and says so.
        VaultCustody.storeBundles(listOf(TnoCrypto.VaultKeyBundle(fid, 1, dkStd)), epoch = ep, context = app)
        val standardOnly = requireNotNull(
            VaultCustody.grantHeaderForRequest("/families/$fid/records", "GET", bearer, origin, app),
        )
        assertEquals(0x08, openVaultGrant(standardOnly, epochKp, bearer, "GET", "/families/$fid/records").flags)
    }

    @Test
    fun http428PrivateKeyRequiredAndPendingBatchesSingleRetry() {
        val famA = "11111111-2222-4333-8444-555555555551"
        val famB = "11111111-2222-4333-8444-555555555552"
        val bearer = "access-grant-retry"
        val nowSec = System.currentTimeMillis() / 1000L
        val issuerSeed = ByteArray(32) { (it + 31).toByte() }
        val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        val epochKp = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 41).toByte() })
        val ep = signEpoch(issuerSeed, epochKp.publicKey, "epwp800000000002", nowSec - 60L, nowSec + 3600L)

        val dkStd = ByteArray(32) { 0x1a }
        val dkPriv = ByteArray(32) { 0x2b }
        val pvSeed = ByteArray(32) { 0x3c }
        val pvpSeed = ByteArray(32) { 0x4d }

        val requests = CopyOnWriteArrayList<RecordedRequest>()
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests.add(request)
                val path = request.path.orEmpty()
                val seen = requests.count { it.path == path }
                return when {
                    path == "/families/$famA/private-records" && seen == 1 ->
                        MockResponse().setResponseCode(428).setHeader("Content-Type", "application/json").setBody(
                            gson.toJson(
                                mapOf(
                                    "detail" to mapOf(
                                        "code" to "vault_private_key_required",
                                        "family_id" to famA,
                                    ),
                                ),
                            ),
                        )
                    path == "/families/$famA/pending-batches" && seen == 1 ->
                        MockResponse().setResponseCode(428).setHeader("Content-Type", "application/json").setBody(
                            gson.toJson(
                                mapOf(
                                    "detail" to mapOf(
                                        "code" to "vault_pending_batches",
                                        "family_id" to famA,
                                    ),
                                ),
                            ),
                        )
                    path == "/families/$famA/mismatch-private" ->
                        MockResponse().setResponseCode(428).setHeader("Content-Type", "application/json").setBody(
                            gson.toJson(
                                mapOf(
                                    "detail" to mapOf(
                                        "code" to "vault_private_key_required",
                                        "family_id" to famB,
                                    ),
                                ),
                            ),
                        )
                    else -> MockResponse().setResponseCode(200).setBody("""{"ok":true}""")
                }
            }
        }
        server.start()
        val baseUrl = server.url("/").toString()
        val tokens = TokenStore(app, apiBase = { baseUrl })
        val clients = Network.build(tokens, baseUrl)
        try {
            runBlocking { tokens.save(TokenPair(bearer, "refresh-grant-a")) }
            VaultCustody.confirmServerKeyPin(baseUrl, TnoCrypto.b64uEncode(issuerPub), null, app)
            VaultCustody.storeBundles(
                incoming = listOf(
                    TnoCrypto.VaultKeyBundle(famA, 1, dkStd, dkPriv, pvSeed, pvpSeed),
                    TnoCrypto.VaultKeyBundle(famB, 1, ByteArray(32) { 0x55 }, ByteArray(32) { 0x66 }),
                ),
                epoch = ep,
                context = app,
            )

            // 1. 428 vault_private_key_required -> initial request has flags==0x00, single retry has flags==0x01
            val privResp = clients.api.newCall(
                Request.Builder().url("${baseUrl}families/$famA/private-records").build(),
            ).execute()
            assertEquals(200, privResp.code)
            privResp.close()
            val privReqs = requests.filter { it.path == "/families/$famA/private-records" }
            assertEquals(2, privReqs.size)
            val firstPrivGrant = openVaultGrant(
                requireNotNull(privReqs[0].getHeader("X-Vault-Grant")),
                epochKp,
                bearer,
                "GET",
                "/families/$famA/private-records",
            )
            assertEquals(0x00, firstPrivGrant.flags)
            val retryPrivGrant = openVaultGrant(
                requireNotNull(privReqs[1].getHeader("X-Vault-Grant")),
                epochKp,
                bearer,
                "GET",
                "/families/$famA/private-records",
            )
            assertEquals(0x01, retryPrivGrant.flags)
            assertArrayEquals(dkPriv, retryPrivGrant.dkPrivate)
            assertNull(retryPrivGrant.privVaultSeed)

            // 2. 428 vault_pending_batches -> initial request has flags==0x00, single retry has flags==0x02
            val batchResp = clients.api.newCall(
                Request.Builder().url("${baseUrl}families/$famA/pending-batches").build(),
            ).execute()
            assertEquals(200, batchResp.code)
            batchResp.close()
            val batchReqs = requests.filter { it.path == "/families/$famA/pending-batches" }
            assertEquals(2, batchReqs.size)
            val retryBatchGrant = openVaultGrant(
                requireNotNull(batchReqs[1].getHeader("X-Vault-Grant")),
                epochKp,
                bearer,
                "GET",
                "/families/$famA/pending-batches",
            )
            assertEquals(0x02, retryBatchGrant.flags)
            assertArrayEquals(pvSeed, retryBatchGrant.privVaultSeed)
            assertNull(retryBatchGrant.dkPrivate)

            // 3. Family scoping preserved: 428 vault_private_key_required naming famB on famA path MUST NOT retry
            val mismatchResp = clients.api.newCall(
                Request.Builder().url("${baseUrl}families/$famA/mismatch-private").build(),
            ).execute()
            assertEquals(428, mismatchResp.code)
            mismatchResp.close()
            assertEquals(1, requests.count { it.path == "/families/$famA/mismatch-private" })
        } finally {
            runBlocking { tokens.clear() }
            clients.api.dispatcher.cancelAll()
            clients.refresh.dispatcher.cancelAll()
            server.shutdown()
        }
    }

    /** Neither path names a family, so the keys are those of the family the body names. */
    @Test
    fun aNewApiKeyAndAssistantConnectionCarryTheKeysOfTheFamilyTheirBodyNames() {
        val fam = "11111111-2222-4333-8444-555555555571"
        val bearer = "access-mint"
        val nowSec = System.currentTimeMillis() / 1000L
        val issuerSeed = ByteArray(32) { (it + 91).toByte() }
        val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        val epochKp = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 101).toByte() })
        val ep = signEpoch(issuerSeed, epochKp.publicKey, "epwp800000000004", nowSec - 60L, nowSec + 3600L)
        val pvSeed = ByteArray(32) { 0x3e }
        val bundles = listOf(
            TnoCrypto.VaultKeyBundle(fam, 1, ByteArray(32) { 0x1c }, ByteArray(32) { 0x2d }, pvSeed, ByteArray(32) { 0x4f }),
            TnoCrypto.VaultKeyBundle("11111111-2222-4333-8444-555555555572", 1, ByteArray(32) { 0x55 }, ByteArray(32) { 0x66 }),
        )
        val grantRow = """{"id":"g","family_id":"$fam","family_name":"F","name":"n","scope":"read","kind":"connector","created_at":"2026-01-01T00:00:00Z"}"""
        val answers = mapOf(
            "/me/api-tokens" to """{"id":"t","name":"n","family_id":"$fam","scopes":[],"read_only":true,"last_four":"abcd","created_at":"2026-01-01T00:00:00Z"}""",
            "/me/mcp/tokens" to """{"grant":$grantRow,"token":"dmc_x"}""",
        )
        val requests = CopyOnWriteArrayList<RecordedRequest>()
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests.add(request)
                val answer = MockResponse().setHeader("Content-Type", "application/json")
                return if (requests.count { it.path == request.path } == 1) {
                    answer.setResponseCode(428)
                        .setBody("""{"detail":{"code":"vault_pending_batches","family_id":"$fam"}}""")
                } else {
                    answer.setResponseCode(201).setBody(answers.getValue(request.path.orEmpty()))
                }
            }
        }
        server.start()
        val baseUrl = server.url("/").toString()
        val tokens = TokenStore(app, apiBase = { baseUrl })
        val clients = Network.build(tokens, baseUrl)
        try {
            runBlocking { tokens.save(TokenPair(bearer, "refresh-mint")) }
            VaultCustody.confirmServerKeyPin(baseUrl, TnoCrypto.b64uEncode(issuerPub), null, app)
            VaultCustody.storeBundles(incoming = bundles, epoch = ep, context = app)

            runBlocking {
                clients.service.createApiToken(ApiTokenCreate("n", "", fam))
                clients.service.createMcpToken(McpTokenCreate(fam, "n"))
            }

            for (path in answers.keys) {
                val sent = requests.filter { it.path == path }.map {
                    openVaultGrant(requireNotNull(it.getHeader("X-Vault-Grant")), epochKp, bearer, "POST", path)
                }
                assertEquals(path, listOf(0x00, 0x02), sent.map { it.flags })
                assertArrayEquals(ByteArray(32) { 0x1c }, sent[1].dkStandard)
                assertArrayEquals(pvSeed, sent[1].privVaultSeed)
            }
        } finally {
            runBlocking { tokens.clear() }
            clients.api.dispatcher.cancelAll()
            clients.refresh.dispatcher.cancelAll()
            server.shutdown()
        }
    }

    /** The private key rides ONE retry, never later requests; a stale or
     *  repeated 428 retries once and stops; and a 401 on the widened retry refreshes the session
     *  and re-seals the SAME scope, rather than dropping back to the standard key (which the
     *  server answered with the same 428, failing the request). */
    @Test
    fun privateKeyEscalationIsOneRequestOnlyAndSurvivesARefresh() {
        val famA = "11111111-2222-4333-8444-555555555561"
        val bearer = "access-escalation"
        val fresh = "fresh-escalation"
        val nowSec = System.currentTimeMillis() / 1000L
        val issuerSeed = ByteArray(32) { (it + 71).toByte() }
        val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        val epochKp = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 81).toByte() })
        val ep = signEpoch(issuerSeed, epochKp.publicKey, "epwp800000000003", nowSec - 60L, nowSec + 3600L)
        val dkStd = ByteArray(32) { 0x1e }
        val dkPriv = ByteArray(32) { 0x2f }

        fun vault428(code: String) = MockResponse().setResponseCode(428)
            .setHeader("Content-Type", "application/json")
            .setBody(gson.toJson(mapOf("detail" to mapOf("code" to code, "family_id" to famA))))

        val requests = CopyOnWriteArrayList<RecordedRequest>()
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests.add(request)
                val path = request.path.orEmpty()
                if (path == "/auth/refresh") {
                    return MockResponse().setHeader("Content-Type", "application/json")
                        .setBody("""{"access_token":"$fresh","refresh_token":"fresh-refresh","token_type":"bearer"}""")
                }
                val seen = requests.count { it.path == path }
                return when {
                    path == "/families/$famA/private-records" && seen == 1 -> vault428("vault_private_key_required")
                    path == "/families/$famA/always-private" -> vault428("vault_private_key_required")
                    path == "/families/$famA/always-stale" -> vault428("vault_grant_stale")
                    path == "/families/$famA/refresh-private" && seen == 1 -> vault428("vault_private_key_required")
                    path == "/families/$famA/refresh-private" && seen == 2 ->
                        MockResponse().setResponseCode(401).setHeader("Content-Type", "application/json")
                            .setBody("""{"detail":"token expired"}""")
                    else -> MockResponse().setResponseCode(200).setBody("""{"ok":true}""")
                }
            }
        }
        server.start()
        val baseUrl = server.url("/").toString()
        val tokens = TokenStore(app, apiBase = { baseUrl })
        val clients = Network.build(tokens, baseUrl)
        fun get(path: String): Int = clients.api.newCall(
            Request.Builder().url("${baseUrl}families/$famA/$path").build(),
        ).execute().use { it.code }
        fun flagsOf(req: RecordedRequest, token: String) = openVaultGrant(
            requireNotNull(req.getHeader("X-Vault-Grant")),
            epochKp,
            token,
            "GET",
            requireNotNull(req.path),
        ).flags
        try {
            runBlocking { tokens.save(TokenPair(bearer, "refresh-escalation")) }
            VaultCustody.confirmServerKeyPin(baseUrl, TnoCrypto.b64uEncode(issuerPub), null, app)
            VaultCustody.storeBundles(
                incoming = listOf(TnoCrypto.VaultKeyBundle(famA, 1, dkStd, dkPriv)),
                epoch = ep,
                context = app,
            )

            // 1. Both keys for the retry, then the standard key alone on the next request.
            assertEquals(200, get("private-records"))
            val priv = requests.filter { it.path == "/families/$famA/private-records" }
            assertEquals(listOf(0x00, 0x01), priv.map { flagsOf(it, bearer) })
            assertEquals(200, get("records"))
            assertEquals(0x00, flagsOf(requests.single { it.path == "/families/$famA/records" }, bearer))

            // 2. A server that keeps asking gets one retry, never a loop.
            assertEquals(428, get("always-private"))
            assertEquals(2, requests.count { it.path == "/families/$famA/always-private" })
            assertEquals(428, get("always-stale"))
            val stale = requests.filter { it.path == "/families/$famA/always-stale" }
            assertEquals(2, stale.size)
            assertEquals("A stale grant is rebuilt with the standard key only", listOf(0x00, 0x00), stale.map { flagsOf(it, bearer) })

            // 3. A 401 on the widened retry: refresh, then the same request with both keys under
            //    the new token; the request after it is back to the standard key.
            assertEquals(200, get("refresh-private"))
            val refreshed = requests.filter { it.path == "/families/$famA/refresh-private" }
            assertEquals(3, refreshed.size)
            assertEquals(0x01, flagsOf(refreshed[1], bearer))
            assertEquals("Bearer $fresh", refreshed[2].getHeader("Authorization"))
            assertEquals(0x01, flagsOf(refreshed[2], fresh))
            assertEquals(200, get("after-refresh"))
            assertEquals(0x00, flagsOf(requests.single { it.path == "/families/$famA/after-refresh" }, fresh))
        } finally {
            runBlocking { tokens.clear() }
            clients.api.dispatcher.cancelAll()
            clients.refresh.dispatcher.cancelAll()
            server.shutdown()
        }
    }

    /** An archive needs the private key AND the ingest seed while readings stored without keys wait.
     *  Each 428 adds one, also for the export order, which is one-shot for a lost answer. */
    @Test
    fun scopesOfOneRequestAddUpAndAnExportOrderIsSentAgainWithThem() {
        val fam = "11111111-2222-4333-8444-555555555571"
        val bearer = "access-scopes"
        val nowSec = System.currentTimeMillis() / 1000L
        val issuerSeed = ByteArray(32) { (it + 91).toByte() }
        val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        val epochKp = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 101).toByte() })
        val ep = signEpoch(issuerSeed, epochKp.publicKey, "epwp800000000004", nowSec - 60L, nowSec + 3600L)
        val pvpSeed = ByteArray(32) { 0x4d }

        val requests = CopyOnWriteArrayList<RecordedRequest>()
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests.add(request)
                val code = when (requests.count { it.path == request.path }) {
                    1 -> "vault_private_key_required"
                    2 -> "vault_pending_batches"
                    else -> if (request.path!!.endsWith("/always")) "vault_private_key_required" else null
                }
                if (code == null) return MockResponse().setBody("""{"ok":true}""")
                return MockResponse().setResponseCode(428).setHeader("Content-Type", "application/json")
                    .setBody(gson.toJson(mapOf("detail" to mapOf("code" to code, "family_id" to fam))))
            }
        }
        server.start()
        val baseUrl = server.url("/").toString()
        val tokens = TokenStore(app, apiBase = { baseUrl })
        val clients = Network.build(tokens, baseUrl)
        try {
            runBlocking { tokens.save(TokenPair(bearer, "refresh-scopes")) }
            VaultCustody.confirmServerKeyPin(baseUrl, TnoCrypto.b64uEncode(issuerPub), null, app)
            VaultCustody.storeBundles(
                incoming = listOf(
                    TnoCrypto.VaultKeyBundle(
                        fam, 1, ByteArray(32) { 0x1a }, ByteArray(32) { 0x2b }, ByteArray(32) { 0x3c }, pvpSeed,
                    ),
                ),
                epoch = ep,
                context = app,
            )
            val order = """{"kind":"archive"}"""
            for ((method, path, status) in listOf(
                Triple("GET", "/families/$fam/archive", 200),
                Triple("POST", "/families/$fam/exports", 200),
                Triple("GET", "/families/$fam/always", 428),
            )) {
                val body = if (method == "POST") order.toRequestBody("application/json".toMediaType()) else null
                val answer = clients.api.newCall(
                    Request.Builder().url(baseUrl.trimEnd('/') + path).method(method, body).build(),
                ).execute().use { it.code }
                assertEquals(path, status, answer)
                val sent = requests.filter { it.path == path }
                val grants = sent.map {
                    openVaultGrant(requireNotNull(it.getHeader("X-Vault-Grant")), epochKp, bearer, method, path)
                }
                // 0x07: the private ingest seed goes only with both.
                assertEquals(path, listOf(0x00, 0x01, 0x07), grants.map { it.flags })
                assertArrayEquals(pvpSeed, grants[2].privVaultPrivateSeed)
                if (method == "POST") assertEquals(List(3) { order }, sent.map { it.body.readUtf8() })
            }
        } finally {
            runBlocking { tokens.clear() }
            clients.api.dispatcher.cancelAll()
            clients.refresh.dispatcher.cancelAll()
            server.shutdown()
        }
    }

    @Test
    fun backgroundUploadsNeverAttachVaultGrant() {
        val fid = "11111111-2222-4333-8444-555555555555"
        val bearer = "access-background-write"
        val nowSec = System.currentTimeMillis() / 1000L
        val issuerSeed = ByteArray(32) { (it + 51).toByte() }
        val issuerPub = TnoCrypto.ed25519PublicKeyFromSeed(issuerSeed)
        val epochKp = TnoCrypto.xwingKeygenDerand(ByteArray(32) { (it + 61).toByte() })
        val ep = signEpoch(issuerSeed, epochKp.publicKey, "epwp900000000001", nowSec - 60L, nowSec + 3600L)

        val requests = CopyOnWriteArrayList<RecordedRequest>()
        val server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests.add(request)
                return MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody("[]")
            }
        }
        server.start()
        val baseUrl = server.url("/").toString()
        val tokens = TokenStore(app, apiBase = { baseUrl })
        val clients = Network.build(tokens, baseUrl)
        try {
            runBlocking { tokens.save(TokenPair(bearer, "refresh-grant-b")) }
            VaultCustody.confirmServerKeyPin(baseUrl, TnoCrypto.b64uEncode(issuerPub), null, app)
            VaultCustody.storeBundles(
                incoming = listOf(
                    TnoCrypto.VaultKeyBundle(
                        fid,
                        1,
                        ByteArray(32) { 0x11 },
                        ByteArray(32) { 0x22 },
                        ByteArray(32) { 0x33 },
                    ),
                ),
                epoch = ep,
                context = app,
            )

            val reading = MeasurementBatch(
                source = "device",
                measurements = listOf(
                    MeasurementCreate(
                        member_id = "mem-1",
                        metric_type = "blood_glucose",
                        value = 105.0,
                        unit = "mg/dL",
                        measured_at = "2026-11-30T12:00:00Z",
                    ),
                ),
            )
            // 1. Retrofit background measurement batch upload (Health Connect / CGM / Screen Time):
            //    the uploader passes the marker, which is SENT, and no keys ride it.
            runBlocking { clients.service.batch(fid, reading, backgroundWrite = Network.BACKGROUND_WRITE_VALUE) }
            val batchReq = requests.single { it.path == "/families/$fid/measurements/batch" }
            assertNull("Background /measurements/batch MUST NOT attach X-Vault-Grant", batchReq.getHeader("X-Vault-Grant"))
            assertEquals(
                "The background marker must reach the server, or it answers 428 vault_locked",
                "1",
                batchReq.getHeader(Network.BACKGROUND_WRITE_HEADER),
            )
            assertEquals("Bearer $bearer", batchReq.getHeader("Authorization"))

            // 1b. The route is not keyless by its path: the same batch with no marker is an
            //     ordinary write and carries keys.
            requests.clear()
            runBlocking { clients.service.batch(fid, reading) }
            val keyedBatch = requests.single { it.path == "/families/$fid/measurements/batch" }
            assertNotNull("An unmarked batch must carry X-Vault-Grant", keyedBatch.getHeader("X-Vault-Grant"))
            assertNull(keyedBatch.getHeader(Network.BACKGROUND_WRITE_HEADER))

            // 2. Explicit X-DossierMD-Background-Write marker on any family write: the marker is sent and X-Vault-Grant omitted
            val markedResp = clients.api.newCall(
                Request.Builder()
                    .url("${baseUrl}families/$fid/custom-ingest")
                    .header(Network.BACKGROUND_WRITE_HEADER, "1")
                    .post("{}".toRequestBody("application/json".toMediaType()))
                    .build(),
            ).execute()
            assertEquals(200, markedResp.code)
            markedResp.close()
            val markedReq = requests.single { it.path == "/families/$fid/custom-ingest" }
            assertNull("Marked background write MUST NOT attach X-Vault-Grant", markedReq.getHeader("X-Vault-Grant"))
            assertEquals("The marker must be on the wire", "1", markedReq.getHeader(Network.BACKGROUND_WRITE_HEADER))

            // 2b. Any other value is not the marker (the server reads only "1"): it is dropped and
            //     the request goes out as an ordinary keyed write.
            val oddResp = clients.api.newCall(
                Request.Builder()
                    .url("${baseUrl}families/$fid/odd-marker")
                    .header(Network.BACKGROUND_WRITE_HEADER, "true")
                    .post("{}".toRequestBody("application/json".toMediaType()))
                    .build(),
            ).execute()
            assertEquals(200, oddResp.code)
            oddResp.close()
            val oddReq = requests.single { it.path == "/families/$fid/odd-marker" }
            assertNotNull(oddReq.getHeader("X-Vault-Grant"))
            assertNull(oddReq.getHeader(Network.BACKGROUND_WRITE_HEADER))

            // 3. Control: ordinary foreground family read DOES attach X-Vault-Grant
            val fgResp = clients.api.newCall(
                Request.Builder().url("${baseUrl}families/$fid/records").build(),
            ).execute()
            assertEquals(200, fgResp.code)
            fgResp.close()
            val fgReq = requests.single { it.path == "/families/$fid/records" }
            assertNotNull("Foreground request must still attach X-Vault-Grant", fgReq.getHeader("X-Vault-Grant"))
        } finally {
            runBlocking { tokens.clear() }
            clients.api.dispatcher.cancelAll()
            clients.refresh.dispatcher.cancelAll()
            server.shutdown()
        }
    }

    @Test
    fun journalV4AadBindsEntryIdAndFamilyId() {
        val vkJournal = ByteArray(32) { (it + 7).toByte() }
        val uid = "00000000-0000-4000-8000-000000000001"
        val fidA = "11111111-2222-4333-8444-555555555551"
        val fidB = "11111111-2222-4333-8444-555555555552"
        val entryA = "aaaaaaaa-0000-4000-8000-000000000001"
        val entryB = "aaaaaaaa-0000-4000-8000-000000000002"
        val dateIso = "2026-11-30"
        val prose = "Private diary entry bound to entry_id"

        val sealed = TnoCrypto.encryptJournalProse(
            vkJournal = vkJournal,
            text = prose,
            authorUserId = uid,
            entryDateIso = dateIso,
            familyId = fidA,
            entryId = entryA,
        )
        assertEquals(
            prose,
            TnoCrypto.decryptJournalProse(
                vkJournal = vkJournal,
                encryptedTextB64 = sealed,
                authorUserId = uid,
                entryDateIso = dateIso,
                familyId = fidA,
                entryId = entryA,
            ),
        )

        // Swapping entry_id MUST fail decryption
        try {
            TnoCrypto.decryptJournalProse(vkJournal, sealed, uid, dateIso, familyId = fidA, entryId = entryB)
            fail("Expected decryption to fail when entry_id is swapped")
        } catch (_: Exception) {
            // expected
        }

        // Swapping family_id MUST fail decryption
        try {
            TnoCrypto.decryptJournalProse(vkJournal, sealed, uid, dateIso, familyId = fidB, entryId = entryA)
            fail("Expected decryption to fail when family_id is swapped")
        } catch (_: Exception) {
            // expected
        }

        // Omitting entry_id (legacy v1 AAD) MUST fail on a v2 entry_id-bound ciphertext
        try {
            TnoCrypto.decryptJournalProse(vkJournal, sealed, uid, dateIso)
            fail("Expected v1 AAD decryption to fail on v2 entry_id-bound ciphertext")
        } catch (_: Exception) {
            // expected
        }

        // VaultCustody.decryptJournalEntry decrypts both v2 (entry_id-bound) and legacy v1 entries
        VaultCustody.storeJournalKey(uid, vkJournal, context = null)
        val v2Entry = JournalEntryOut(
            id = entryA,
            member_id = "mem-1",
            entry_date = dateIso,
            text = "",
            encrypted_text = sealed,
            author_user_id = uid,
            mood = 4,
            tags = emptyList(),
            record_ids = emptyList(),
        )
        assertEquals(prose, VaultCustody.decryptJournalEntry(v2Entry, familyId = fidA).text)
        assertTrue(
            "Swapped entry_id must remain undecrypted in decryptJournalEntry",
            VaultCustody.decryptJournalEntry(v2Entry.copy(id = entryB), familyId = fidA).text.isEmpty(),
        )

        val legacySealed = TnoCrypto.encryptJournalProse(vkJournal, "Legacy v1 note", uid, dateIso)
        val v1Entry = v2Entry.copy(encrypted_text = legacySealed)
        assertEquals("Legacy v1 note", VaultCustody.decryptJournalEntry(v1Entry, familyId = fidA).text)
    }
}
