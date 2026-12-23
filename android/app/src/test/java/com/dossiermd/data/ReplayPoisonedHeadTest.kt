package com.dossiermd.data

import com.dossiermd.MutableRetryClock
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.ReplayOutcome
import com.dossiermd.data.offline.drainOfflineQueue
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.OfflineState
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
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

/**
 * One entry the server keeps failing must not hold every entry behind it.
 *
 * A 5xx at replay leaves the entry live and asks WorkManager to try again — right for an outage,
 * which is what a 5xx usually is. But the drain sent entries strictly in order, so a body the server
 * fails DETERMINISTICALLY (a regression that 500s one metric, a route the proxy times out on) sat at
 * the head for ever: every drain sent it, got the 500, and stopped, and every reading captured after
 * it waited behind it at a backoff that grows to five hours. And since a 5xx at capture time is now
 * queued too, that head can be a write the user was told was "saved on this device".
 *
 * So a 5xx passes over its entry, once, to the next one that may go first. If DossierMD answers
 * that, the 5xx was about the entry, not the server: it counts a strike, and after a few the entry is
 * parked as "Needs review" like a refusal. When no other entry gets an answer, one read of `/me`
 * decides instead, so an entry that is alone in the queue does not wait for ever either.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ReplayPoisonedHeadTest {
    @get:Rule val tmp = TemporaryFolder()
    private val server = MockWebServer()
    private val clock = MutableRetryClock()
    private lateinit var repo: DossierMDRepository
    private lateinit var vault: OfflineVault

    /** Idempotency key → the status the server answers it with; anything unlisted is created. */
    private val answers = ConcurrentHashMap<String, Int>()
    /** Every key sent, in order. */
    private val sent = CopyOnWriteArrayList<String>()
    /** Keys answered with the restore/replay refusal body. */
    private val restoring = ConcurrentHashMap.newKeySet<String>()
    /** Keys answered with a tno_v3 428 vault refusal, by its `detail.code`. */
    private val vaultCodes = ConcurrentHashMap<String, String>()
    /** Keys a proxy answers with its own HTML page. */
    private val pages = ConcurrentHashMap.newKeySet<String>()
    /** What `/me` answers. Down unless a test says otherwise. */
    private var me: () -> MockResponse = { MockResponse().setResponseCode(503) }
    private var meReads = 0

    @Before fun setup() {
        OfflineState.markOnline()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                if (request.path == "/me") { meReads++; return me() }
                // The session read after a finished drain carries no key; it stays unanswered here.
                val key = request.getHeader("Idempotency-Key") ?: return MockResponse().setResponseCode(503)
                sent += key
                val code = answers[key] ?: 201
                val body = when {
                    code in 200..299 -> """{"id":"row-$key"}"""
                    vaultCodes.containsKey(key) ->
                        """{"detail":{"code":"${vaultCodes[key]}","family_id":"$FAMILY"}}"""
                    key in restoring ->
                        """{"detail":{"code":"restore_replay_pending","message":"Your records are being restored. Please try again shortly."}}"""
                    else -> """{"detail":"Internal Server Error"}"""
                }
                if (key in pages) return page(code)
                return MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json")
                    .setBody(body)
            }
        }
        vault = OfflineVault(tmp.root, { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }, retryClock = clock)
        vault.setActiveScope("user-1", FAMILY)
        val service = Retrofit.Builder()
            .baseUrl(server.url("/"))
            .addConverterFactory(GsonConverterFactory.create(AppGson))
            .build()
            .create(ApiService::class.java)
        val ctx = RuntimeEnvironment.getApplication()
        repo = DossierMDRepository(service, TokenStore(ctx), HealthConnectManager(ctx), vault = vault)
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
    }

    @After fun teardown() {
        runBlocking { repo.tokens.clear() }
        OfflineState.markOnline()
        server.shutdown()
    }

    private fun page(code: Int) = MockResponse().setResponseCode(code).setHeader("Content-Type", "text/html")
        .setBody("<html>proxy</html>")

    private fun dossierMDAnswers(userId: String = "user-1") {
        me = {
            MockResponse().setHeader("Content-Type", "application/json")
                .setBody("""{"id":"$userId","email":"a@example.com","display_name":"A","units":[{"id":"$FAMILY","name":"Family","is_personal":true,"role":"owner"}]}""")
        }
    }

    private fun reading(key: String) = OfflineQueue.PendingWrite(
        idempotencyKey = key,
        kind = "measurement",
        familyId = FAMILY,
        pathSuffix = "measurements",
        bodyJson = """{"member_id":"mem-1","metric_type":"glucose","value":5.4}""",
        capturedAtEpochMs = 1_792_152_000_000L,
    )

    private fun journalDay(key: String, text: String) = OfflineQueue.PendingWrite(
        idempotencyKey = key,
        kind = "journal_entry",
        familyId = FAMILY,
        pathSuffix = "members/mem-1/journal-entries/2026-09-22",
        bodyJson = """{"member_id":"mem-1","entry_date":"2026-09-22","text":"$text"}""",
        capturedAtEpochMs = 1_792_152_000_000L,
        method = "PUT",
    )

    private suspend fun enqueue(vararg entries: OfflineQueue.PendingWrite) = entries.forEach { repo.offlineQueue()!!.enqueue(it) }

    private suspend fun queued() = repo.offlineQueue()!!.snapshot()

    private suspend fun drain(): Pair<ReplayOutcome, Int> {
        var refused = 0
        val outcome = drainOfflineQueue(repo) { refused += it }
        return outcome to refused
    }

    @Test fun aHeadTheServerFailsDoesNotHoldBackTheEntriesBehindIt() = runBlocking {
        answers["poisoned-head"] = 500
        enqueue(reading("poisoned-head"), reading("glucose-0800"), reading("glucose-0900"))

        val (outcome, refused) = drain()

        assertEquals(listOf("poisoned-head", "glucose-0800", "glucose-0900"), sent.toList())
        val left = queued().single()
        assertEquals("poisoned-head", left.idempotencyKey)
        assertTrue("one strike is not a verdict: it stays in the drain", left.willReplay)
        assertEquals(ReplayOutcome.RETRY_LATER, outcome)
        assertEquals(0, refused)
    }

    /** Records being restored answer EVERY entry with the exact JSON 503.
     *  The drain stops at once — no pass-over to the next entry, no server-failure strike toward
     *  "Needs review" — and every queued entry survives live, with nothing refused.
     *  Twin: iOS ReplayDrainTests.testRestoreReplay503KeepsEveryQueuedEntryLive. */
    @Test fun aRestoreReplay503KeepsEveryQueuedEntryLive() = runBlocking {
        listOf("a", "b").forEach { answers["restore-$it"] = 503; restoring += "restore-$it" }
        enqueue(reading("restore-a"), reading("restore-b"))

        val (outcome, refused) = drain()

        assertEquals("the first exact refusal stops the drain", listOf("restore-a"), sent.toList())
        assertEquals(ReplayOutcome.RETRY_LATER, outcome)
        assertEquals(0, refused)
        val left = queued()
        assertEquals(listOf("restore-a", "restore-b"), left.map { it.idempotencyKey })
        assertTrue(left.all { it.willReplay })

        // Recovery finishes: the next drain sends both, in order, with no strike carried over.
        answers.clear()
        val (after, _) = drain()
        assertEquals(ReplayOutcome.DONE, after)
        assertTrue(queued().isEmpty())
    }

    /** tno_v3: a queued write replayed while this device holds no vault keys answers 428
     *  `vault_locked` (or a sibling code). That is not a refusal of the entry: the drain stops at
     *  once, nothing is parked as "Needs review", nothing is reported, the session survives, and the
     *  next drain with keys sends every entry in order.
     *  Twin: iOS ReplayDrainTests.testVaultKeys428KeepsEveryQueuedEntryLive. */
    @Test fun aVaultKeys428KeepsEveryQueuedEntryLive() = runBlocking {
        for (code in listOf(
            "vault_locked", "vault_grant_stale", "vault_private_key_required", "vault_pending_batches",
            "vault_key_epoch_mismatch",
        )) {
            sent.clear(); answers.clear(); vaultCodes.clear()
            listOf("a", "b").forEach { answers["$code-$it"] = 428; vaultCodes["$code-$it"] = code }
            enqueue(reading("$code-a"), reading("$code-b"))

            val (outcome, refused) = drain()

            assertEquals("$code: the first 428 stops the drain", listOf("$code-a"), sent.toList())
            assertEquals(ReplayOutcome.RETRY_LATER, outcome)
            assertEquals("$code: nothing is reported as refused", 0, refused)
            val left = queued()
            assertEquals(listOf("$code-a", "$code-b"), left.map { it.idempotencyKey })
            assertTrue("$code: parks nothing, strikes nothing",
                left.all { it.willReplay && it.serverFailures == 0 && it.failureStatus == null })
            assertTrue("$code: never ends the session", repo.hasSession())

            // Keys are back: the next drain sends both, in order.
            answers.clear(); vaultCodes.clear()
            assertEquals(ReplayOutcome.DONE, drain().first)
            assertTrue(queued().isEmpty())
        }
    }

    /** The unlock that brings the keys back runs a drain the 428 stopped, at once and only once;
     *  an unlock with no such stop asks for nothing. TWIN: iOS ReplayDrainTests
     *  `testVaultUnlockKicksAReplayTheVaultKeys428Stopped`. */
    @Test fun aVaultUnlockKicksTheReplayA428ForKeysStopped() = runBlocking {
        var replays = 0
        repo.scheduleSessionReplay = { replays++ }
        enqueue(reading("plain"))
        assertEquals(ReplayOutcome.DONE, drain().first)
        repo.onVaultUnlocked()
        assertEquals("no 428 stopped a drain: nothing to kick", 0, replays)

        answers["keys-a"] = 428; vaultCodes["keys-a"] = "vault_locked"
        enqueue(reading("keys-a"))
        assertEquals(ReplayOutcome.RETRY_LATER, drain().first)
        assertEquals(0, replays)

        repo.onVaultUnlocked()
        assertEquals("the unlock asks for a replay", 1, replays)
        repo.onVaultUnlocked()
        assertEquals("once per stop", 1, replays)
    }

    /** Audit 2026-12: a queue file that cannot be opened is not an empty queue and not a crash.
     *  The drain sends nothing, ends without a retry, and leaves the file exactly as it was. */
    @Test fun aQueueThatCannotBeOpenedSendsNothingAndIsKept() = runBlocking {
        enqueue(reading("kept-a"), reading("kept-b"))
        val file = java.io.File(tmp.root, "user-1/queue.bin")
        val corrupt = file.readBytes().also { it[it.lastIndex] = (it.last().toInt() xor 1).toByte() }
        file.writeBytes(corrupt)
        repo.offlineQueue()!!.forget()

        val (outcome, refused) = drain()

        assertEquals(ReplayOutcome.DONE, outcome)
        assertEquals(0, refused)
        assertTrue(sent.isEmpty())
        assertTrue(java.util.Arrays.equals(corrupt, file.readBytes()))
        assertEquals(com.dossiermd.data.offline.QueueOpen.CannotOpen(com.dossiermd.data.offline.QueueDamage.FILE), repo.offlineQueue()!!.open())
        assertTrue(repo.hasSession())
    }

    /** Any other 428 is still DossierMD's refusal of the entry and parks it for review. */
    @Test fun aNonVaultJson428StillParksItsEntry() = runBlocking {
        answers["other-428"] = 428
        enqueue(reading("other-428"))

        val (outcome, refused) = drain()

        assertEquals(ReplayOutcome.DONE, outcome)
        assertEquals(1, refused)
        assertEquals(428, queued().single().failureStatus)
    }

    @Test fun anOutageStillStopsTheDrainAfterOneProbe() = runBlocking {
        listOf("a", "b", "c").forEach { answers["outage-$it"] = 503 }
        enqueue(reading("outage-a"), reading("outage-b"), reading("outage-c"))

        val (outcome, refused) = drain()

        // Two 5xx in a row is DossierMD down, not two bad entries: nothing more is sent into it.
        assertEquals(listOf("outage-a", "outage-b"), sent.toList())
        assertEquals(ReplayOutcome.RETRY_LATER, outcome)
        assertEquals(0, refused)
        assertTrue("an outage parks nothing", queued().all { it.willReplay && it.serverFailures == 0 })
    }

    /** TWIN: iOS ReplayDrainTests.testASoleEntryTheServerAlwaysFailsIsParked. */
    @Test fun aSoleEntryTheServerAlwaysFailsIsParked() = runBlocking {
        answers["alone"] = 500
        dossierMDAnswers()
        enqueue(reading("alone"))

        assertEquals(listOf(ReplayOutcome.RETRY_LATER to 0, ReplayOutcome.RETRY_LATER to 0, ReplayOutcome.DONE to 1),
            List(3) { drain() })

        assertEquals(500, queued().single().failureStatus)
        assertEquals("one read of the account per drain", 3, meReads)
    }

    /** TWIN: iOS ReplayDrainTests.testParkingAnEntryLetsTheOnesHeldBehindItGo. */
    @Test fun parkingAnEntryLetsTheOnesHeldBehindItGo() = runBlocking {
        answers["day-first"] = 500
        dossierMDAnswers()
        enqueue(journalDay("day-first", "first"), journalDay("day-amended", "amended"))

        repeat(3) { drain() }

        assertEquals(listOf("day-first", "day-first", "day-first", "day-amended"), sent.toList())
        assertEquals(listOf("day-first"), queued().map { it.idempotencyKey })
        assertFalse(queued().single().willReplay)
    }

    /** TWIN: iOS ReplayDrainTests.testAFailedCheckParksNothing. */
    @Test fun aFailedCheckParksNothing() = runBlocking {
        answers["alone"] = 500
        enqueue(reading("alone"))
        val down = listOf<() -> MockResponse>({ MockResponse().setResponseCode(503) }, { page(200) }, { page(403) },
            { MockResponse().setHeader("Content-Type", "application/json").setBody("{}") })
        for (answer in down) {
            me = answer
            repeat(3) { assertEquals(ReplayOutcome.RETRY_LATER to 0, drain()) }
        }
        dossierMDAnswers(userId = "someone-else")
        repeat(3) { assertEquals(ReplayOutcome.RETRY_LATER to 0, drain()) }

        assertTrue(queued().single().let { it.willReplay && it.serverFailures == 0 })
    }

    /** A page a proxy gives for one body every time (413) no longer holds what is behind it, and it
     *  is parked by the same count as a 5xx, not at the first page.
     *  TWIN: iOS ReplayDrainTests.testAPageAProxyAlwaysGivesParksItsEntryAndSendsTheRest. */
    @Test fun aPageAProxyAlwaysGivesParksItsEntryAndSendsTheRest() = runBlocking {
        for (code in listOf(403, 404, 405, 413)) {
            sent.clear()
            answers["page-$code"] = code; pages += "page-$code"
            dossierMDAnswers()
            enqueue(reading("page-$code"), reading("behind-$code"))

            assertEquals(ReplayOutcome.RETRY_LATER to 0, drain())
            assertEquals(listOf("page-$code", "behind-$code"), sent.toList())
            assertTrue(queued().last().willReplay)
            drain()
            assertEquals(ReplayOutcome.DONE to 1, drain())
            assertEquals("a page is not DossierMD's refusal, so Retry stays", 502, queued().last().failureStatus)
        }
    }

    /** "Slow down" and "sign in" pages are not about the entry.
     *  TWIN: iOS ReplayDrainTests.testAPageAboutTheMomentCountsNothing. */
    @Test fun aPageAboutTheMomentCountsNothing() = runBlocking {
        dossierMDAnswers()
        enqueue(reading("head"), reading("behind"))
        pages += "head"
        for (code in listOf(401, 408, 429)) {
            sent.clear(); answers["head"] = code
            repeat(3) { assertEquals(ReplayOutcome.RETRY_LATER to 0, drain()) }
            // OkHttp sends a 408 again by itself.
            assertEquals("$code stops the drain", setOf("head"), sent.toSet())
        }
        assertEquals(0, meReads)
        assertTrue(queued().all { it.willReplay && it.serverFailures == 0 })
    }

    /** Two entries that always fail used to hold everything behind them for ever. Each drain blames
     *  the first one only. TWIN: iOS ReplayDrainTests.testTwoEntriesThatAlwaysFailAreParkedInTurn. */
    @Test fun twoEntriesThatAlwaysFailAreParkedInTurn() = runBlocking {
        answers["bad-a"] = 500; answers["bad-b"] = 500
        dossierMDAnswers()
        enqueue(reading("bad-a"), reading("bad-b"), reading("good"))

        repeat(3) { assertEquals(ReplayOutcome.RETRY_LATER, drain().first) }
        assertEquals(listOf(500, null, null), queued().map { it.failureStatus })
        assertEquals(listOf(3, 0, 0), queued().map { it.serverFailures })
        repeat(3) { drain() }
        assertEquals(listOf("bad-a" to 500, "bad-b" to 500), queued().map { it.idempotencyKey to it.failureStatus })
    }

    /** A 503 means "not now" (the key service is busy, say) while the account still reads.
     *  TWIN: iOS ReplayDrainTests.testABusyServerCountsNothing. */
    @Test fun aBusyServerCountsNothing() = runBlocking {
        answers["busy-a"] = 503; answers["busy-b"] = 503
        dossierMDAnswers()
        enqueue(reading("busy-a"))
        repeat(3) { assertEquals(ReplayOutcome.RETRY_LATER to 0, drain()) }
        enqueue(reading("busy-b"))
        repeat(3) { assertEquals(ReplayOutcome.RETRY_LATER to 0, drain()) }
        assertTrue(queued().all { it.willReplay && it.serverFailures == 0 })
    }

    /** TWIN: iOS ReplayDrainTests.testASwitchOfFamilyDuringTheCheckCountsNothing. */
    @Test fun aSwitchOfFamilyDuringTheCheckCountsNothing() = runBlocking {
        answers["alone"] = 500
        enqueue(reading("alone"))
        dossierMDAnswers()
        val answered = me
        me = { vault.setActiveScope("user-1", "fam-2"); answered() }

        drain()

        assertEquals("the queue is per person, so the switch keeps it", 0, queued().single().serverFailures)
    }

    @Test fun anEntryTheServerKeepsFailingWhileAcceptingOthersIsParkedForReview() = runBlocking {
        answers["poisoned-head"] = 500
        enqueue(reading("poisoned-head"))
        val outcomes = mutableListOf<ReplayOutcome>()
        var refused = 0
        repeat(3) { round ->
            enqueue(reading("later-$round"))
            drain().let { (outcome, count) -> outcomes += outcome; refused += count }
        }

        val parked = queued().single()
        assertEquals("poisoned-head", parked.idempotencyKey)
        assertEquals(500, parked.failureStatus)
        assertFalse("parked: it no longer replays, and no longer blocks anything", parked.willReplay)
        assertEquals(listOf(ReplayOutcome.RETRY_LATER, ReplayOutcome.RETRY_LATER, ReplayOutcome.DONE), outcomes)
        assertEquals("the user is told once, when it needs them", 1, refused)
    }

    @Test fun aSameDayJournalSaveIsNeverSentAheadOfTheOneBeforeIt() = runBlocking {
        // A journal save is a whole-day replace: sending the later one first, then the earlier one on
        // a later drain, would leave the OLDER text as the day's entry.
        answers["day-first"] = 500
        enqueue(journalDay("day-first", "first"), journalDay("day-amended", "amended"), reading("glucose-0800"))

        val (outcome, _) = drain()

        assertEquals(listOf("day-first", "glucose-0800"), sent.toList())
        assertEquals(listOf("day-first", "day-amended"), queued().map { it.idempotencyKey })
        assertEquals(ReplayOutcome.RETRY_LATER, outcome)
    }

    @Test fun retryingAParkedEntryStartsItsCountAgain() = runBlocking {
        val queue = repo.offlineQueue()!!
        enqueue(reading("poisoned-head"))
        repeat(3) { queue.recordServerFailure("poisoned-head", 500, 3) }
        assertEquals(500, queued().single().failureStatus)

        // What "Retry sync" does (RefusedEntryActions).
        queue.setFailure("poisoned-head", null)

        val retried = queued().single()
        assertNull(retried.failureStatus)
        assertEquals(0, retried.serverFailures)
        assertFalse("one more failure must not park it straight back", queue.recordServerFailure("poisoned-head", 500, 3))
    }

    private companion object {
        const val FAMILY = "fam-poison"
    }
}
