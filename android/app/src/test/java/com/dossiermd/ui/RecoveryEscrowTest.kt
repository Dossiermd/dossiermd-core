package com.dossiermd.ui

import com.dossiermd.data.AppGson
import com.dossiermd.data.ApiService
import com.dossiermd.security.MemoryRecoveryRequestStore
import com.dossiermd.security.PrefsRecoveryRequestStore
import com.dossiermd.security.RecoveryCheck
import com.dossiermd.security.RecoveryDeviceKeyException
import com.dossiermd.security.RecoveryEscrowDevice
import com.dossiermd.security.RecoveryNotWaitingException
import com.dossiermd.security.RecoveryRecordSlot
import com.dossiermd.security.RecoveryRequest
import com.dossiermd.security.RecoverySeedSealer
import com.dossiermd.security.RecoveryStartUnconfirmed
import com.dossiermd.security.RecoveryStorageUnavailable
import com.dossiermd.security.ResetBundleMismatchException
import com.dossiermd.security.StoredRecoveryRecord
import com.dossiermd.security.TnoCrypto
import com.dossiermd.security.VaultCustody
import com.dossiermd.security.recoveryEscrowRefusalOf
import com.google.gson.JsonElement
import com.google.gson.JsonNull
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.json.JSONObject
import org.junit.After
import org.junit.AfterClass
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import java.io.File

/**
 * The 72-hour recovery escrow contract on Android. Reads the SAME fixture as web
 * `recoveryEscrow.test.ts` and iOS `RecoveryEscrowTests.swift`
 * (`tests/fixtures/recovery_escrow_v1.json`); every table must be read (see [allTablesRead]).
 * TWIN: web/src/lib/recoveryEscrow.test.ts ↔ ios/DossierMDTests/RecoveryEscrowTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class RecoveryEscrowTest {
    companion object {
        private val raw: JsonObject by lazy {
            val file = sequenceOf(
                File("../tests/fixtures/recovery_escrow_v1.json"),
                File("../../tests/fixtures/recovery_escrow_v1.json"),
            ).first { it.exists() }
            JsonParser.parseString(file.readText()).asJsonObject
        }

        /** Tables read by any test in this class. */
        private val consumed = java.util.concurrent.ConcurrentHashMap.newKeySet<String>().apply { addAll(listOf("version", "about")) }

        private fun table(key: String): JsonElement {
            consumed += key
            return raw.get(key) ?: error("fixture has no table $key")
        }

        private fun rows(key: String) = table(key).asJsonArray.map { it.asJsonObject }

        /** Runs once every test has: a key added to the fixture and never read fails here. JUnit 4
         *  orders tests by method name, so [allTablesRead] cannot rely on running last. */
        @AfterClass @JvmStatic fun everyTableIsConsumed() {
            val unread = raw.keySet() - consumed
            assertTrue("fixture tables never read on Android: $unread", unread.isEmpty())
        }
    }

    private fun JsonObject.str(key: String): String? = get(key)?.takeUnless { it.isJsonNull }?.asString

    @Test fun isVersionOneWithTheServersConstants() {
        assertEquals(1, table("version").asInt)
        val c = table("constants").asJsonObject
        assertEquals(c.get("hold_hours").asInt, RECOVERY_ESCROW_HOLD_HOURS)
        assertEquals(c.get("grant_minutes").asInt, RECOVERY_GRANT_MINUTES)
        assertEquals(c.get("device_seed_bytes").asInt, RECOVERY_DEVICE_SEED_BYTES)
    }

    @Test fun holdsEveryStringByteIdentical() {
        val copy = table("copy").asJsonObject
        val expected = copy.keySet().filter { it != "start_points" }.associateWith { copy.get(it).asString }
        assertEquals(expected, RecoveryEscrowCopy.text)
        assertEquals(copy.keySet().toList().filter { it != "start_points" }, RecoveryEscrowCopy.text.keys.toList())
        assertEquals(copy.getAsJsonArray("start_points").map { it.asString }, RecoveryEscrowCopy.start_points)
    }

    @Test fun labelsTheTimeLeft() {
        for (row in rows("time_remaining")) {
            assertEquals(row.toString(), row.str("label"), timeRemainingLabel(row.get("seconds").asLong))
        }
    }

    @Test fun decidesThePhaseFromTheReleaseTime() {
        for (row in rows("phase")) {
            val at = row.get("release_at").asLong
            val now = row.get("now_ms").asLong
            assertEquals(row.toString(), row.str("phase"), recoveryEscrowPhase(at, now).wire)
            assertEquals(row.toString(), row.get("remaining_seconds").asLong, remainingSeconds(at, now))
        }
    }

    @Test fun mapsRefusalsByCodeOnly() {
        for (row in rows("refusals")) {
            val refusal = recoveryEscrowRefusal(row.get("status").asInt, row.get("detail") ?: JsonNull.INSTANCE)
            val copyKey = row.str("copy")
            if (copyKey == null) {
                assertNull(row.toString(), refusal)
            } else {
                assertNotNull(row.toString(), refusal)
                assertEquals(row.toString(), copyKey, refusal!!.copy)
                assertEquals(row.toString(), row.str("outcome"), refusal.outcome.wire)
                assertEquals(row.toString(), RecoveryEscrowCopy.text.getValue(copyKey), refusal.message)
            }
        }
    }

    @Test fun readsThePendingReleaseTime() {
        for (row in rows("pending_release_at")) {
            val expected = row.get("release_at")?.takeUnless { it.isJsonNull }?.asLong
            assertEquals(row.toString(), expected, pendingReleaseAt(row.get("detail")))
        }
    }

    @Test fun offersTheStartOnlyWhenTheServerAndAFamilyAllowIt() {
        for (row in rows("start_offered")) {
            val families = row.getAsJsonArray("families").map { f ->
                f.asJsonObject.get("recovery_escrow")?.takeUnless { it.isJsonNull }?.asBoolean
            }
            assertEquals(row.toString(), row.get("offered").asBoolean, recoveryEscrowOffered(row.get("server_enabled").asBoolean, families))
        }
    }

    @Test fun buildsTheSignedInBanner() {
        for (row in rows("banner")) {
            val banner = holdBanner(row.str("kind"), row.str("release"))
            assertEquals(row.toString(), row.str("text"), banner?.text)
            assertEquals(row.toString(), row.str("button"), banner?.button)
        }
    }

    @Test fun tellsTheOwnerOfReleasedKeys() {
        for (row in rows("released_notice")) {
            val got = keysReleasedNotice(row.str("date")!!, row.str("family")!!, row["active"].asBoolean, row["can_change"].asBoolean, row["change_off"].asBoolean)
            assertEquals(row.str("text"), got)
        }
    }

    @Test fun opensTheGrantWithTheDeviceKey() {
        for (row in rows("grant_unseal")) {
            val kp = TnoCrypto.xwingKeygenDerand(TnoCrypto.b64uDecode(row.str("device_seed")!!))
            assertEquals(row.str("device_public_key"), TnoCrypto.b64uEncode(kp.publicKey))
            val grant = TnoCrypto.unsealRecoveryGrant(
                kp, row.str("user_id")!!, row.str("hold_id")!!, TnoCrypto.b64uDecode(row.str("sealed_grant")!!),
            )
            assertEquals(row.str("grant"), grant)
            // Bound to its hold: another hold id does not open it.
            try {
                TnoCrypto.unsealRecoveryGrant(kp, row.str("user_id")!!, "00000000-0000-4000-8000-000000000000",
                    TnoCrypto.b64uDecode(row.str("sealed_grant")!!))
                fail("a grant opened under another hold")
            } catch (_: Exception) {
            }
        }
    }

    @Test fun opensTheReleasedBundleWithTheDeviceKey() {
        for (row in rows("bundle_unseal")) {
            val kp = TnoCrypto.xwingKeygenDerand(TnoCrypto.b64uDecode(row.str("device_seed")!!))
            val (dk, pv) = TnoCrypto.unsealTier1FromRecoveryRelease(
                kp, row.str("family_id")!!, row.str("hold_id")!!, TnoCrypto.b64uDecode(row.str("sealed_bundle")!!),
            )
            assertEquals(row.str("dk_standard"), TnoCrypto.b64uEncode(dk))
            assertEquals(row.str("priv_vault_seed"), TnoCrypto.b64uEncode(pv))
        }
    }

    // --- the device record and its calls (MockWebServer, in-memory store and sealer) ---

    private val server = MockWebServer()

    @After fun stop() {
        server.shutdown()
    }

    private fun api(): ApiService = Retrofit.Builder()
        .baseUrl(server.url("/api/"))
        .addConverterFactory(GsonConverterFactory.create(AppGson))
        .build()
        .create(ApiService::class.java)

    private fun json(code: Int, body: String) = MockResponse().setResponseCode(code)
        .setHeader("Content-Type", "application/json").setBody(body)

    /** Keeps the seed in memory, "sealed" as hex, the way only this device could open it. */
    private class TestSealer : RecoverySeedSealer {
        var failSeal = false
        var lost = false
        override fun seal(seed: ByteArray): String {
            check(!failSeal)
            return seed.joinToString("") { "%02x".format(it) }
        }
        override fun open(blob: String): ByteArray? =
            if (lost) null else blob.chunked(2).map { it.toInt(16).toByte() }.toByteArray()
    }

    private val holdId = "5f1e2d3c-4b5a-4968-8776-a5b4c3d2e1f0"
    private val userId = "7a6b5c4d-3e2f-4a1b-9c8d-7e6f5a4b3c2d"

    @Test fun aStartKeepsOnlyTheRequestAndTheSealedSeed() = runBlocking {
        val store = MemoryRecoveryRequestStore()
        val sealer = TestSealer()
        val device = RecoveryEscrowDevice(store, sealer) { 1_000L }
        server.enqueue(json(201, """{"hold_id":"$holdId","release_at":1750259200,"user_id":"$userId"}"""))
        val request = device.start(api(), "  Alex@Example.com ", "reset-token-1")
        assertEquals(RecoveryRequest("alex@example.com", userId, holdId, 1_750_259_200L, 1_000L), request)
        val sent = JSONObject(server.takeRequest().body.readUtf8())
        assertEquals(setOf("email", "pub_client_rec", "reset_token"), sent.keys().asSequence().toSet())
        assertEquals("alex@example.com", sent.getString("email"))
        assertEquals("reset-token-1", sent.getString("reset_token"))
        // The public key sent is the stored seed's.
        val seed = sealer.open(store.read()!!.sealedSeed)!!
        assertEquals(RECOVERY_DEVICE_SEED_BYTES, seed.size)
        assertArrayEquals(TnoCrypto.xwingKeygenDerand(seed).publicKey, TnoCrypto.b64uDecode(sent.getString("pub_client_rec")))
        assertEquals(request, device.load())
    }

    @Test fun aRefusedStartKeepsNothingAndNamesANewLink() = runBlocking {
        val store = MemoryRecoveryRequestStore()
        val device = RecoveryEscrowDevice(store, TestSealer())
        server.enqueue(json(400, """{"detail":{"code":"recovery_escrow_refused"}}"""))
        try {
            device.start(api(), "alex@example.com", "spent")
            fail("a refused start succeeded")
        } catch (e: retrofit2.HttpException) {
            assertEquals(RecoveryEscrowOutcome.NEW_LINK, recoveryEscrowRefusalOf(e)?.first?.outcome)
            assertEquals(RecoveryEscrowCopy.error_refused, recoveryEscrowErrorMessage(e, "fallback"))
        }
        assertNull(store.read())
        assertNull(device.load())
    }

    @Test fun aDeviceThatCannotKeepTheKeyStartsNothing() = runBlocking {
        val sealer = TestSealer().apply { failSeal = true }
        val device = RecoveryEscrowDevice(MemoryRecoveryRequestStore(), sealer)
        try {
            device.start(api(), "alex@example.com", "token")
            fail("started without a kept key")
        } catch (e: RecoveryStorageUnavailable) {
            assertEquals(RecoveryEscrowCopy.error_storage, e.message)
        }
        assertEquals(0, server.requestCount)
    }

    private fun seeded(store: MemoryRecoveryRequestStore, sealer: TestSealer): RecoveryRequest {
        val request = RecoveryRequest("alex@example.com", userId, holdId, 1_750_259_200L, 0L)
        store.write(StoredRecoveryRecord(request, sealer.seal(ByteArray(32) { it.toByte() })))
        return request
    }

    @Test fun checkingBeforeTheReleaseKeepsWaitingAndTakesTheServersTime() = runBlocking {
        val store = MemoryRecoveryRequestStore()
        val sealer = TestSealer()
        val request = seeded(store, sealer)
        val device = RecoveryEscrowDevice(store, sealer)
        server.enqueue(json(425, """{"detail":{"code":"recovery_hold_pending","release_at":1750262800,"remaining_seconds":10}}"""))
        assertEquals(RecoveryCheck.Waiting(1_750_262_800L), device.check(api(), request))
        assertEquals(1_750_262_800L, device.load()!!.releaseAt)
        val sent = JSONObject(server.takeRequest().body.readUtf8())
        assertEquals(setOf("email", "hold_id"), sent.keys().asSequence().toSet())
    }

    @Test fun anEndedRequestIsForgottenHere() = runBlocking {
        val store = MemoryRecoveryRequestStore()
        val sealer = TestSealer()
        val request = seeded(store, sealer)
        val device = RecoveryEscrowDevice(store, sealer)
        server.enqueue(json(409, """{"detail":{"code":"recovery_hold_closed"}}"""))
        assertEquals(RecoveryCheck.Closed, device.check(api(), request))
        assertNull(store.read())
    }

    @Test fun aNonDossierMdAnswerIsNotARefusal() = runBlocking {
        val store = MemoryRecoveryRequestStore()
        val sealer = TestSealer()
        val request = seeded(store, sealer)
        val device = RecoveryEscrowDevice(store, sealer)
        server.enqueue(MockResponse().setResponseCode(409).setHeader("Content-Type", "text/html")
            .setBody("""{"detail":{"code":"recovery_hold_closed"}}"""))
        try {
            device.check(api(), request)
            fail("an appliance's answer was read as a refusal")
        } catch (e: retrofit2.HttpException) {
            assertNull(recoveryEscrowRefusalOf(e))
        }
        assertNotNull(store.read())
    }

    @Test fun aLostDeviceKeySendsNothingAtTheFinish() = runBlocking {
        val store = MemoryRecoveryRequestStore()
        val sealer = TestSealer()
        seeded(store, sealer)
        sealer.lost = true
        try {
            RecoveryEscrowDevice(store, sealer).finish(api(), "a new long password", verifyServer = {})
            fail("finished without the device key")
        } catch (e: RecoveryDeviceKeyException) {
            assertEquals(RecoveryEscrowCopy.error_device_key, e.message)
        }
        assertEquals(0, server.requestCount)
        try {
            RecoveryEscrowDevice(MemoryRecoveryRequestStore(), sealer).finish(api(), "a new long password", verifyServer = {})
            fail("finished with no request")
        } catch (_: RecoveryNotWaitingException) {
        }
    }

    private fun sentKey(): String = JSONObject(server.takeRequest().body.readUtf8()).getString("pub_client_rec")

    @Test fun aStartWithNoAnswerKeepsTheWaitingRequestAndReusesItsKeyOnRetry() = runBlocking {
        val store = MemoryRecoveryRequestStore()
        val sealer = TestSealer()
        val waiting = seeded(store, sealer)
        val device = RecoveryEscrowDevice(store, sealer) { 5_000L }
        // The outcome is unknown twice: a proxy's HTML 502, then DossierMD's own 503 (a 5xx says
        // nothing about whether the recovery service opened the hold).
        server.enqueue(MockResponse().setResponseCode(502).setHeader("Content-Type", "text/html").setBody("<html>bad gateway</html>"))
        server.enqueue(json(503, """{"detail":{"code":"recovery_escrow_unavailable"}}"""))
        for (attempt in 1..2) {
            try {
                device.start(api(), "alex@example.com", "reset-token-$attempt")
                fail("a start with no answer succeeded")
            } catch (e: RecoveryStartUnconfirmed) {
                assertEquals(RecoveryEscrowCopy.start_unconfirmed, e.message)
                assertEquals(RecoveryEscrowCopy.start_unconfirmed, recoveryEscrowErrorMessage(e, "fallback"))
            }
            // The confirmed request is untouched; the unanswered start's key is kept as the draft.
            assertEquals(waiting, device.load())
            assertTrue(device.hasUnconfirmedStart())
        }
        val firstKey = sentKey()
        assertEquals(firstKey, sentKey())
        assertNotEquals(TnoCrypto.b64uEncode(TnoCrypto.xwingKeygenDerand(ByteArray(32) { it.toByte() }).publicKey), firstKey)

        // The retry the server confirms sends the same key and replaces the earlier request.
        val newHold = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
        server.enqueue(json(201, """{"hold_id":"$newHold","release_at":1750300000,"user_id":"$userId"}"""))
        val started = device.start(api(), "alex@example.com", "reset-token-3")
        assertEquals(firstKey, sentKey())
        assertEquals(RecoveryRequest("alex@example.com", userId, newHold, 1_750_300_000L, 5_000L), started)
        assertEquals(started, device.load())
        assertTrue(!device.hasUnconfirmedStart())
        val seed = sealer.open(store.read()!!.sealedSeed)!!
        assertArrayEquals(TnoCrypto.xwingKeygenDerand(seed).publicKey, TnoCrypto.b64uDecode(firstKey))
    }

    @Test fun aRefusedStartDropsOnlyTheDraftAndKeepsAWaitingRequest() = runBlocking {
        val store = MemoryRecoveryRequestStore()
        val sealer = TestSealer()
        val waiting = seeded(store, sealer)
        val device = RecoveryEscrowDevice(store, sealer)
        server.enqueue(json(400, """{"detail":{"code":"recovery_escrow_refused"}}"""))
        try {
            device.start(api(), "alex@example.com", "spent")
            fail("a refused start succeeded")
        } catch (_: retrofit2.HttpException) {
        }
        assertEquals(waiting, device.load())
        assertNull(store.read(RecoveryRecordSlot.DRAFT))
        assertTrue(!device.hasUnconfirmedStart())
    }

    @Test fun theFinishChecksTheServersKeysBeforeAskingForTheRelease() = runBlocking {
        val store = MemoryRecoveryRequestStore()
        val sealer = TestSealer()
        val waiting = seeded(store, sealer)
        try {
            RecoveryEscrowDevice(store, sealer).finish(api(), "a new long password", verifyServer = {
                throw VaultCustody.ServerKeyPinMismatchException()
            })
            fail("finished without the server's keys")
        } catch (_: VaultCustody.ServerKeyPinMismatchException) {
        }
        // No release was asked for, so no grant clock started.
        assertEquals(0, server.requestCount)
        assertEquals(waiting, RecoveryEscrowDevice(store, sealer).load())
    }

    @Test fun aReleasedKeyThatFailsTheFamilyCheckIsNamedAsTheKeyNotAPhrase() {
        val mismatch = ResetBundleMismatchException("That recovery phrase doesn't match this family.")
        assertEquals(RecoveryEscrowCopy.error_key_mismatch, recoveryEscrowErrorMessage(mismatch, "fallback"))
    }

    @Test fun theDeviceRecordHoldsOnlyTheRequestAndTheSealedSeedAndSurvivesItsOwnFile() {
        val context = RuntimeEnvironment.getApplication()
        val store = PrefsRecoveryRequestStore(context)
        val record = StoredRecoveryRecord(RecoveryRequest("alex@example.com", userId, holdId, 1L, 2L), "sealed")
        store.write(record)
        assertEquals(record, PrefsRecoveryRequestStore(context).read())
        val saved = JSONObject(context.getSharedPreferences("dm_recovery_escrow_v1", 0).getString("active", null)!!)
        assertEquals(
            setOf("v", "email", "user_id", "hold_id", "release_at", "started_at", "sealed_seed"),
            saved.keys().asSequence().toSet(),
        )
        store.remove()
        assertNull(store.read())
        // The draft has its own key in the same file and never touches the active record.
        store.write(record, RecoveryRecordSlot.ACTIVE)
        val draft = StoredRecoveryRecord(RecoveryRequest("alex@example.com", "", "", 0L, 3L), "sealed-draft")
        store.write(draft, RecoveryRecordSlot.DRAFT)
        assertEquals(record, PrefsRecoveryRequestStore(context).read())
        assertEquals(draft, PrefsRecoveryRequestStore(context).read(RecoveryRecordSlot.DRAFT))
        assertNotNull(context.getSharedPreferences("dm_recovery_escrow_v1", 0).getString("draft", null))
        store.remove(RecoveryRecordSlot.DRAFT)
        assertEquals(record, store.read())
        assertNull(store.read(RecoveryRecordSlot.DRAFT))
        store.remove()
    }

    @Test fun readsTheResetTokenFromAPastedLink() {
        assertEquals("abc-123", resetTokenFromLink("https://dossiermd.example.org/reset#token=abc-123"))
        assertEquals("a/b+c", resetTokenFromLink("https://dossiermd.example.org/reset#token=a%2Fb+c"))
        assertNull(resetTokenFromLink("https://dossiermd.example.org/reset#token=a%20b"))
        assertEquals("q1", resetTokenFromLink("https://dossiermd.example.org/reset?token=q1"))
        assertEquals("bare.Token_1", resetTokenFromLink("  bare.Token_1 "))
        assertNull(resetTokenFromLink(""))
        assertNull(resetTokenFromLink("https://dossiermd.example.org/reset"))
        assertNull(resetTokenFromLink("two words"))
        assertNull(resetTokenFromLink("path/to"))
        assertNull(resetTokenFromLink("https://x.test/reset#token="))
    }
}
