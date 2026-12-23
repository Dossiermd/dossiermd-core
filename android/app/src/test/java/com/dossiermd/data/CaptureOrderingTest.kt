package com.dossiermd.data

import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.ReplayOutcome
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.VaultSync
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.drainOfflineQueue
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.OfflineState
import com.google.gson.JsonParser
import java.util.concurrent.CopyOnWriteArrayList
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/** TWIN: iOS CaptureOrderingTests. Exercise repository senders and replay over the real queue. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class CaptureOrderingTest {
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository
    private val texts = CopyOnWriteArrayList<String>()
    @Volatile private var online = false

    @Before fun setup() {
        OfflineState.markOnline()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (request.method == "PUT") {
                    if (!online) return MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json").setBody("{}")
                    texts += JsonParser.parseString(request.body.readUtf8()).asJsonObject["text"].asString
                    return MockResponse().setHeader("Content-Type", "application/json").setBody("""{"id":"journal-day","member_id":"m","entry_date":"2026-10-08"}""")
                }
                return MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json").setBody("{}")
            }
        }
        vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope("user-1", "family-1")
        val api = Retrofit.Builder().baseUrl(server.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
        val ctx = RuntimeEnvironment.getApplication()
        repo = DossierMDRepository(api, TokenStore(ctx, apiBase = { server.url("/").toString() }), HealthConnectManager(ctx), vault = vault)
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
    }

    @After fun teardown() {
        runBlocking { repo.tokens.clear() }
        OfflineState.markOnline()
        server.shutdown()
    }


    // TWIN: CaptureOrderingTests.testUnreadableOwnerAfter401KeepsCapturedWriteReplayable.
    @Test fun unreadableOwnerAfter401KeepsCapturedWriteReplayable() = runBlocking {
        val tokens = repo.tokens
        val before = requireNotNull(tokens.refreshOwner())
        val service = Retrofit.Builder().baseUrl(server.url("/"))
            .client(Network.build(tokens, server.url("/").toString()).api).addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
        repo = DossierMDRepository(service, tokens, HealthConnectManager(RuntimeEnvironment.getApplication()), vault = vault)
        val attempted = java.util.concurrent.CountDownLatch(1)
        val requests = CopyOnWriteArrayList<String>()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                requests += request.path!!
                tokens.beforeCredentialRead = { throw java.io.IOException("fixture") }
                attempted.countDown()
                return MockResponse().setResponseCode(401).setHeader("Content-Type", "application/json").setBody("{\"detail\":\"token expired\"}")
            }
        }
        try {
            val receipt = com.dossiermd.ui.captureWithReceipt {
                repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id = "m", entry_date = "2026-10-08", text = "kept"))
            }
            assertEquals(true, attempted.await(5, java.util.concurrent.TimeUnit.SECONDS))
            val queue = repo.offlineQueue()!!
            queue.sendMutex.lock(); queue.sendMutex.unlock()
            val captured = queue.snapshot().single()
            assertEquals(receipt.key, captured.idempotencyKey)
            assertEquals(true, captured.willReplay)
            assertEquals(null, captured.failureStatus)
            assertEquals(false, tokens.isCurrentRejection())
            assertEquals(1, requests.size)
        } finally { tokens.beforeCredentialRead = {} }
        // Recovery revalidates the sealed/current record before a memory-only owner is usable.
        assertEquals(true, tokens.credentialState() is CredentialLoadState.Present)
        assertEquals(true, tokens.refreshOwner() == before)
    }

    @Test fun refusedSendWithFailedReceiptStorageKeepsTheOriginalCapture() = runBlocking {
        val queue = repo.offlineQueue()!!
        val keys = CopyOnWriteArrayList<String>()
        val failOnce = java.util.concurrent.atomic.AtomicBoolean(false)
        queue.dataKey.onUse = { if (failOnce.compareAndSet(true, false)) error("Receipt key unavailable") }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (request.method == "PUT") {
                    keys += request.getHeader("Idempotency-Key")!!
                    failOnce.set(true)
                    return MockResponse().setResponseCode(422).setHeader("Content-Type", "application/json").setBody("""{"detail":"fix this entry"}""")
                }
                return MockResponse().setResponseCode(503)
            }
        }
        repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id = "m", entry_date = "2026-10-08", text = "kept"))
        withTimeout(5_000) { while (keys.isEmpty()) delay(10) }
        queue.sendMutex.lock(); queue.sendMutex.unlock()
        try {
            val captured = queue.snapshot().single()
            assertEquals(keys.single(), captured.idempotencyKey)
            assertEquals(false, captured.willReplay)
            assertEquals(422, captured.failureStatus)
            queue.forget()
            assertEquals(422, queue.snapshot().single().failureStatus)
            assertEquals(false, OfflineState.offline)
            assertEquals("kept", JsonParser.parseString(captured.bodyJson).asJsonObject["text"].asString)
        } finally { queue.dataKey.onUse = null }
    }

    @Test fun reviewingAnUnchangedRefusalRetainsItsKeyAndACorrectionReplacesOnlyAfterCapture() = runBlocking {
        OfflineState.markOffline(null)
        val queue = repo.offlineQueue()!!
        val body = JournalEntryUpsert(member_id = "m", entry_date = "2026-10-08", text = "draft")
        var userRetries = 0
        repo.scheduleUserRetry = { userRetries++ }
        val first = com.dossiermd.ui.recaptureReviewed(repo, null, body) { repo.saveJournalEntry("family-1", body) }
        assertEquals("a first capture keeps a drain that is already waiting", 0, userRetries)
        queue.sendMutex.lock(); queue.sendMutex.unlock()
        queue.setFailure(first.key, 422, "reason")
        val refused = queue.snapshot().single()
        val retry = com.dossiermd.ui.recaptureReviewed(repo, refused, body) { repo.saveJournalEntry("family-1", body) }
        assertEquals(first.key, retry.key)
        assertEquals(1, userRetries)
        assertEquals(true, queue.snapshot().single().willReplay)
        queue.sendMutex.lock(); queue.sendMutex.unlock()
        queue.setFailure(first.key, 422, "reason")
        val corrected = body.copy(text = "corrected")
        val correction = com.dossiermd.ui.recaptureReviewed(repo, queue.snapshot().single(), corrected) { repo.saveJournalEntry("family-1", corrected) }
        org.junit.Assert.assertNotEquals(first.key, correction.key)
        assertEquals(2, userRetries)
        assertEquals(correction.key, queue.snapshot().single().idempotencyKey)
        assertEquals("corrected", JsonParser.parseString(queue.snapshot().single().bodyJson).asJsonObject["text"].asString)
        queue.sendMutex.lock(); queue.sendMutex.unlock()
        queue.setFailure(correction.key, 422, "reason")
        val kept = queue.snapshot().single()
        queue.dataKey.onUse = { error("Capture key unavailable") }
        try {
            try {
                com.dossiermd.ui.recaptureReviewed(repo, kept, body) { repo.saveJournalEntry("family-1", body) }
                org.junit.Assert.fail("a failed durable capture cannot replace the refused draft")
            } catch (_: com.dossiermd.data.offline.CaptureStorageException) { /* Encryption fixture deliberately refused: a typed local-storage failure. */ }
            assertEquals(kept, queue.snapshot().single())
            assertEquals("nothing new was captured", 2, userRetries)
        } finally { queue.dataKey.onUse = null }
        com.dossiermd.ui.replaceReviewed(repo, queue.snapshot().single()) { repo.saveJournalEntry("family-1", body) }
        assertEquals(3, userRetries)
        assertEquals("draft", JsonParser.parseString(queue.snapshot().single().bodyJson).asJsonObject["text"].asString)
    }

    @Test fun correctedCaptureQueuedBeforeALateThrowStillRemovesTheRefusedCopy() = runBlocking {
        val queue = repo.offlineQueue()!!
        val body = JournalEntryUpsert(member_id = "m", entry_date = "2026-10-08", text = "draft")
        val first = com.dossiermd.ui.captureWithReceipt { repo.saveJournalEntry("family-1", body) }
        queue.sendMutex.lock(); queue.sendMutex.unlock()
        queue.setFailure(first.key, 422, "reason")
        val corrected = body.copy(text = "corrected")
        try {
            com.dossiermd.ui.recaptureReviewed(repo, queue.snapshot().single(), corrected) {
                repo.saveJournalEntry("family-1", corrected)
                error("late failure after the durable capture")
            }
            org.junit.Assert.fail("the late failure must propagate")
        } catch (_: IllegalStateException) { }
        val left = queue.snapshot()
        assertEquals(1, left.size)
        assertEquals("corrected", JsonParser.parseString(left.single().bodyJson).asJsonObject["text"].asString)
    }

    @Test fun acceptedSendWithFailedAckStorageStaysReplayableWithoutDeclaringAnOutage() = runBlocking {
        val keys = CopyOnWriteArrayList<String>()
        val bodies = CopyOnWriteArrayList<String>()
        val queue = repo.offlineQueue()!!
        val failOnce = java.util.concurrent.atomic.AtomicBoolean(false)
        queue.dataKey.onUse = { if (failOnce.compareAndSet(true, false)) error("ACK key unavailable") }
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (request.method == "PUT") {
                    keys += request.getHeader("Idempotency-Key")!!
                    bodies += request.body.readUtf8()
                    if (keys.size == 1) failOnce.set(true) // Only the durable ACK write fails.
                    return MockResponse().setHeader("Content-Type", "application/json").setBody("""{"id":"journal-day"}""")
                }
                return MockResponse().setResponseCode(503).setHeader("Content-Type", "application/json").setBody("{}")
            }
        }
        repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id = "m", entry_date = "2026-10-08", text = "accepted"))
        withTimeout(5_000) { while (keys.isEmpty()) delay(10) }
        queue.sendMutex.lock(); queue.sendMutex.unlock()
        try {
            assertEquals(true, queue.snapshot().single().willReplay)
            assertEquals(false, OfflineState.offline)
        } finally { queue.dataKey.onUse = null }
        drainOfflineQueue(repo) {}
        assertEquals(2, keys.size)
        assertEquals(keys.first(), keys.last())
        assertEquals(bodies.first(), bodies.last())
        assertEquals("journal-day", queue.projectionSnapshot().single().confirmedId)
    }

    @Test fun journalAckWithFailedFollowUpReadRemainsVisibleAfterRestart() = runBlocking {
        online = true
        vault.write("user-1", "family-1", VaultDatasets.JOURNAL_ENTRIES,
            """[{"id":"journal-day","member_id":"m","entry_date":"2026-10-08","text":"old"}]""")
        repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id = "m", entry_date = "2026-10-08", text = "accepted"))
        val queue = repo.offlineQueue()!!
        withTimeout(5_000) { while (queue.projectionSnapshot().none { it.confirmedId != null }) delay(10) }
        queue.sendMutex.lock(); queue.sendMutex.unlock()
        queue.forget() // lock/restart loses every in-memory receipt
        assertEquals("accepted", JsonParser.parseString(queue.projectionSnapshot().single().bodyJson).asJsonObject["text"].asString)
    }

    @Test fun staleJournalDayIdCannotRetireTheAcceptedRevision() = runBlocking {
        val queue = repo.offlineQueue()!!
        val body = """{"member_id":"m","entry_date":"2026-10-08","text":"accepted","tags":[],"record_ids":[]}"""
        queue.enqueue(OfflineQueue.PendingWrite("journal-revision", "journal_entry", "family-1", "journal-entries", body, System.currentTimeMillis(), method = "PUT"))
        queue.acknowledge("journal-revision", "journal-day")
        // Return the old content under the same ID from the real refresh path.
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) = MockResponse().setHeader("Content-Type", "application/json").setBody(
                if (request.path!!.endsWith("/members")) """[{"id":"m","display_name":"Member"}]"""
                else """[{"id":"journal-day","member_id":"m","entry_date":"2026-10-08","text":"old","tags":[],"record_ids":[]}]""")
        }
        VaultSync.refreshDataset(repo.rawApi, vault, "user-1", "family-1", VaultDatasets.JOURNAL_ENTRIES)
        queue.forget()
        assertEquals(body, queue.projectionSnapshot().single().bodyJson)
    }

    @Test fun replayWaitingForALeaseNeverDrainsTheReplacementQueue() = runBlocking {
        val oldQueue = repo.offlineQueue()!!
        oldQueue.sendMutex.lock()
        val waiting = async(start = CoroutineStart.UNDISPATCHED) { drainOfflineQueue(repo) {} }
        vault.setActiveScope("user-2", "family-2")
        val replacement = repo.offlineQueue()!!
        replacement.enqueue(OfflineQueue.PendingWrite("replacement-key", "measurement", "family-2", "measurements", "{}", System.currentTimeMillis()))
        replacement.sendMutex.lock()
        try {
            oldQueue.sendMutex.unlock()
            assertEquals(ReplayOutcome.DONE, withTimeout(5_000) { waiting.await() })
            assertEquals(0, server.requestCount)
            assertEquals("replacement-key", replacement.snapshot().single().idempotencyKey)
        } finally { replacement.sendMutex.unlock() }
    }

    @Test fun onlineJournalEditCannotOvertakeTheEarlierOfflineEdit() = runBlocking {
        repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id = "m", entry_date = "2026-10-08", text = "A"))
        withTimeout(5_000) { while (!OfflineState.offline) delay(10) }
        online = true
        OfflineState.markOnline()
        repo.saveJournalEntry("family-1", JournalEntryUpsert(member_id = "m", entry_date = "2026-10-08", text = "B"))
        delay(200) // Let the direct sender contend before foreground replay, as in recovery.
        drainOfflineQueue(repo) {}
        assertEquals(listOf("A", "B"), texts.toList())
        assertEquals("B", texts.last())
    }
}
