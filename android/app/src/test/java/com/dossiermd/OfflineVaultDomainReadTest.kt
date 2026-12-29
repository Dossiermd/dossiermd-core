package com.dossiermd

import com.dossiermd.data.episodeHistory
import com.dossiermd.data.foodEntryHistory
import com.dossiermd.data.ApiService
import com.dossiermd.data.FoodBatchCreateResult
import com.dossiermd.data.FoodEntryBatch
import com.dossiermd.data.FoodEntryOut
import com.dossiermd.data.NEXT_CURSOR_HEADER
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.data.offline.ALL_RECORDS_PAGE
import com.dossiermd.data.offline.FoodHistoryRead
import com.dossiermd.data.offline.FoodProjection
import com.dossiermd.data.offline.FoodSnapshot
import com.dossiermd.data.offline.IncompleteSavedCopyException
import com.dossiermd.data.offline.OfflineFallbackApi
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.SavedCopyUnreadableException
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.foodSnapshot
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.foodWaiting
import com.google.gson.Gson
import java.io.IOException
import java.lang.reflect.Proxy
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlin.coroutines.Continuation
import kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
import kotlinx.coroutines.runBlocking
import okhttp3.Headers
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import retrofit2.HttpException
import retrofit2.Response

/**
 * The daily-tracker datasets ride the read fallback like the original eleven: served from the
 * vault when known offline (no request), filtered by the caller's member / window / pregnancy the
 * way the server would, and a missing dataset is a truthful transport failure — never an empty list
 * a screen could mistake for "nothing logged".
 */
class OfflineVaultDomainReadTest {
    @get:Rule val tmp = TemporaryFolder()
    private val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    private val calls = AtomicInteger()
    // `tmp.root` exists only once the rule has run, and a field initializer runs at CONSTRUCTION,
    // which is strictly before that — reading it there threw "the temporary folder has not yet
    // been created" for every case in this class. Built on first use, inside a test, instead.
    private val vault by lazy { OfflineVault(tmp.root) { key } }

    /** Every call fails as a transport failure delivered through the continuation (as Retrofit does). */
    private fun deadApi(): ApiService = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, _, args ->
        calls.incrementAndGet()
        @Suppress("UNCHECKED_CAST")
        val continuation = args!!.last() as Continuation<Any?>
        continuation.resumeWith(Result.failure(IOException("Synthetic disconnected fixture")))
        COROUTINE_SUSPENDED
    } as ApiService

    /** Every call answers [value] — the live server for the online-path checks. */
    private fun liveApi(value: Any?): ApiService = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, _, args ->
        calls.incrementAndGet()
        @Suppress("UNCHECKED_CAST")
        val continuation = args!!.last() as Continuation<Any?>
        continuation.resumeWith(Result.success(value))
        COROUTINE_SUSPENDED
    } as ApiService

    private fun seed(dataset: String, json: String) = vault.write("u", "f", dataset, json)

    private fun seedTrackers() {
        vault.setActiveScope("u", "f")
        seed(VaultDatasets.MEMBERS, """[{"id":"m1","display_name":"Saved person","is_self":true},{"id":"m2","display_name":"Other person"}]""")
        seed(VaultDatasets.JOURNAL_ENTRIES, """[
            {"id":"j1","member_id":"m1","entry_date":"2026-09-06","text":"in window","tags":[],"record_ids":[]},
            {"id":"j0","member_id":"m1","entry_date":"2026-08-01","text":"before window","tags":[],"record_ids":[]},
            {"id":"j2","member_id":"m2","entry_date":"2026-09-06","text":"someone else","tags":[],"record_ids":[]}]""")
        seed(VaultDatasets.CYCLE_LOGS, """[
            {"id":"c1","member_id":"m1","logged_on":"2026-09-05","flow":"light","symptoms":[]},
            {"id":"c0","member_id":"m1","logged_on":"2026-01-05","flow":"heavy","symptoms":[]},
            {"id":"c2","member_id":"m2","logged_on":"2026-09-05","symptoms":[]}]""")
        seed(VaultDatasets.NEWBORN_LOGS, """[
            {"id":"n1","member_id":"m1","kind":"bottle","started_at":"2026-09-06T05:10:00Z","volume_ml":90.0},
            {"id":"n2","member_id":"m2","kind":"diaper","started_at":"2026-09-06T06:00:00Z","diaper":"wet"}]""")
        seed(VaultDatasets.EPISODES, """[
            {"id":"e1","member_id":"m1","started_at":"2026-09-06T06:30:00Z","kind":"migraine"},
            {"id":"e0","member_id":"m1","started_at":"2026-06-01T06:30:00Z","kind":"migraine"},
            {"id":"e2","member_id":"m2","started_at":"2026-09-06T06:30:00Z","kind":"headache"}]""")
        seed(VaultDatasets.PREGNANCIES, """[
            {"id":"preg-1","member_id":"m1","started_on":"2026-03-01","active":true},
            {"id":"preg-2","member_id":"m2","started_on":"2025-01-01","active":false}]""")
        seed(VaultDatasets.PREGNANCY_LOGS, """[
            {"id":"pl1","member_id":"m1","pregnancy_id":"preg-1","kind":"kick_session","started_at":"2026-09-06T20:00:00Z","count":10},
            {"id":"pl2","member_id":"m2","pregnancy_id":"preg-2","kind":"contraction","started_at":"2025-09-06T20:00:00Z"}]""")
        seed(VaultDatasets.DAILY_CHECKINS, """[
            {"id":"d1","member_id":"m1","logged_on":"2026-09-06","stress":3,"toggles":{}},
            {"id":"d2","member_id":"m2","logged_on":"2026-09-06","stress":1,"toggles":{}}]""")
        seed(VaultDatasets.STAND_TESTS, """[
            {"id":"s1","member_id":"m1","taken_at":"2026-09-06T08:15:00Z","supine_hr":64,"readings":[],"symptoms":[]},
            {"id":"s2","member_id":"m2","taken_at":"2026-09-06T08:15:00Z","supine_hr":70,"readings":[],"symptoms":[]}]""")
    }

    @After fun online() = OfflineState.markOnline()

    @Test fun knownOfflineDomainListsAreServedAndFilteredFromTheVaultWithoutARequest() = runBlocking {
        seedTrackers()
        OfflineState.markOffline(123L)
        val api = OfflineFallbackApi(deadApi(), vault)

        assertEquals(listOf("j1"), api.journalEntries("f", "m1", start = "2026-08-15", end = "2026-09-07").map { it.id })
        assertEquals(listOf("j1", "j0"), api.journalEntries("f", "m1").map { it.id })
        assertEquals(listOf("c1"), api.cycleLogs("f", "m1", since = "2026-06-01").map { it.id })
        assertEquals(listOf("c1", "c0", "c2"), api.cycleLogs("f").map { it.id })
        // History pages: offline the snapshot is ONE terminal page — no cursor.
        val newborn = api.newbornLogs("f", "m1")
        assertEquals(listOf("n1"), newborn.body()!!.map { it.id })
        assertEquals(null, newborn.headers()[com.dossiermd.data.NEXT_CURSOR_HEADER])
        assertEquals(listOf("e1"), api.episodes("f", "m1", start = "2026-07-01T00:00:00Z").body()!!.map { it.id })
        assertEquals(listOf("e1", "e0"), api.episodes("f", "m1").body()!!.map { it.id })
        assertEquals(listOf("preg-1"), api.pregnancies("f", "m1").body()!!.map { it.id })
        assertEquals(listOf("pl1"), api.pregnancyLogs("f", "preg-1").body()!!.map { it.id })
        // …and the collector reads that page as the complete saved history.
        val collected = api.episodeHistory("f", "m1")
        assertTrue(collected.complete)
        assertEquals(listOf("e1", "e0"), collected.items.map { it.id })
        assertEquals(listOf("d1"), api.dailyCheckins("f", "m1").map { it.id })
        assertEquals(listOf("s1"), api.standTests("f", "m1").map { it.id })
        assertEquals("Known-offline reads must not touch the network", 0, calls.get())
        // Serving a saved list re-dates the banner to when THAT dataset was snapshotted — the
        // point of "data as of" — not to whatever the caller last handed markOffline.
        assertEquals(vault.read("u", "f", VaultDatasets.STAND_TESTS)!!.second, OfflineState.snapshotAt)
    }

    /** The saved measurements are the whole 90 days, so offline they are a complete index. */
    @Test fun offlineTheSavedReadingsAreTheWholeIndexOfThatPerson() = runBlocking {
        vault.setActiveScope("u", "f")
        seed(VaultDatasets.MEASUREMENTS, """[
            {"id":"r1","member_id":"m1","metric_type":"weight","unit":"kg","value":70,"source":"manual","measured_at":"2026-09-06T08:00:00Z"},
            {"id":"r2","member_id":"m2","metric_type":"weight","unit":"kg","value":80,"source":"manual","measured_at":"2026-09-06T08:00:00Z"}]""")
        val got = OfflineFallbackApi(deadApi(), vault).measurementIndex("f", "m1")
        assertTrue(got.complete)
        assertEquals(listOf("r1"), got.readings.map { it.id })
        assertTrue(OfflineState.offline)
    }

    private fun seedFood() {
        vault.setActiveScope("u", "f")
        seed(VaultDatasets.FOOD_ENTRIES, """{"rows":[
            {"id":"f1","member_id":"m1","logged_on":"2026-09-06","meal":"lunch","name":"Soup","nutrients":{"calories":300}},
            {"id":"f0","member_id":"m1","logged_on":"2026-08-10","meal":"lunch","name":"Rice","nutrients":{"calories":200}},
            {"id":"f2","member_id":"m2","logged_on":"2026-09-06","meal":"lunch","name":"Stew","nutrients":{"calories":500}}],
            "start":"2026-08-08","end":"2026-09-07","fetched_at":1000}""")
    }

    /** TWIN: iOS FoodDiaryOfflineTests. A day the copy does not hold is a failed read, never an empty one. */
    @Test fun theSavedFoodDiaryAnswersOnlyForTheDaysItHolds() = runBlocking {
        seedFood()
        OfflineState.markOffline(123L)
        val api = OfflineFallbackApi(deadApi(), vault)
        suspend fun ids(start: String, end: String) =
            api.foodEntryHistory("f", "m1", start, end).completeOrThrow().map { it.id }
        suspend fun refused(read: suspend () -> Unit) =
            assertTrue(runCatching { read() }.exceptionOrNull() is IOException)

        assertEquals(listOf("f1", "f0"), ids("2026-08-08", "2026-09-07"))
        assertEquals("a day inside the copy with no food IS empty", emptyList<String>(), ids("2026-09-07", "2026-09-07"))
        refused { ids("2026-08-07", "2026-09-07") }
        refused { ids("2026-09-08", "2026-09-08") }
        refused { api.foodEntryHistory("f", "m1") }
        // The diary itself: a viewed day inside the copy stays readable when the days before it are not.
        val read = api.foodHistory("f", "m1", "2026-07-30", "2026-08-12")
        assertEquals(listOf("f0"), read.rows.map { it.id })
        assertEquals("2026-08-08", read.start)
        assertEquals(1000L, read.asOf)
        assertEquals(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)!!.second, read.savedAt)
        refused { api.foodHistory("f", "m1", "2026-08-26", "2026-09-08") }
        refused { api.foodHistory("f", "m1", "2026-07-20", "2026-08-02") }
        assertEquals(0, calls.get())

        for (unreadable in listOf("[]", "{}", "not json", """{"rows":[]}""", """{"rows":[],"start":"2026-08-08","end":"2026-09-07"}""")) {
            seed(VaultDatasets.FOOD_ENTRIES, unreadable)
            assertTrue(runCatching { api.foodHistory("f", "m1", "2026-09-01", "2026-09-06") }.exceptionOrNull() is SavedCopyUnreadableException)
            assertTrue(runCatching { ids("2026-09-06", "2026-09-06") }.exceptionOrNull() is SavedCopyUnreadableException)
        }
    }

    @Test fun signingOutOrChangingAccountLeavesNoFoodDiary() = runBlocking {
        seedFood()
        OfflineState.markOffline(123L)
        val api = OfflineFallbackApi(deadApi(), vault)
        vault.setActiveScope("other", "f")
        assertTrue(runCatching { api.foodHistory("f", "m1", "2026-09-01", "2026-09-06") }.isFailure)
        vault.setActiveScope("u", "f")
        assertEquals(1, api.foodHistory("f", "m1", "2026-09-01", "2026-09-06").rows.size)
        vault.wipeAll()
        assertEquals(null, vault.read("u", "f", VaultDatasets.FOOD_ENTRIES))
        assertTrue(runCatching { api.foodHistory("f", "m1", "2026-09-01", "2026-09-06") }.isFailure)
        assertFalse(tmp.root.walkTopDown().any { it.name.contains(VaultDatasets.FOOD_ENTRIES) })
    }

    private fun savedFood() = foodSnapshot(vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)!!.first)!!

    private fun food(id: String, calories: Int, day: String = "2026-09-06") = Gson().fromJson(
        """{"id":"$id","member_id":"m1","logged_on":"$day","meal":"lunch","name":"$id","nutrients":{"calories":$calories}}""", FoodEntryOut::class.java)

    private fun capture(key: String, confirmedId: String? = null, acknowledgedAt: Long? = null) = OfflineQueue.PendingWrite(
        idempotencyKey = key, kind = "food_entry", familyId = "f", pathSuffix = "food-entries",
        bodyJson = """{"member_id":"m1","logged_on":"2026-09-06"}""", capturedAtEpochMs = 1,
        confirmedId = confirmedId, acknowledgedAtEpochMs = acknowledgedAt)

    /** TWIN: iOS FoodDiaryOfflineTests.testAnOlderAnswerNeverReplacesALaterSavedDiary. */
    @Test fun anOlderAnswerNeverReplacesALaterSavedDiary() {
        seedFood()
        fun answer(sentAt: Long) = """{"rows":[],"start":"2026-08-08","end":"2026-09-07","fetched_at":$sentAt}"""
        seed(VaultDatasets.FOOD_ENTRIES, answer(999))
        assertEquals(3, savedFood().rows.size)
        seed(VaultDatasets.FOOD_ENTRIES, answer(1001))
        assertEquals(0, savedFood().rows.size)
        // The clock was moved back since: the stored time proves nothing.
        seed(VaultDatasets.FOOD_ENTRIES, answer(Long.MAX_VALUE))
        seed(VaultDatasets.FOOD_ENTRIES, answer(1002))
        assertEquals(1002L, savedFood().fetched_at)
    }

    /** TWIN: iOS testAnEarlierDaysCopyStillOffersTheFoodItHas. */
    @Test fun anEarlierDaysCopyStillOffersTheFoodItHas() = runBlocking {
        seedFood()
        OfflineState.markOffline(123L)
        val api = OfflineFallbackApi(deadApi(), vault)
        assertEquals(listOf("f1", "f0"), api.foodHistory("f", "m1", "2026-07-10", "2026-09-08", partial = true).rows.map { it.id })
        assertTrue(runCatching { api.foodHistory("f", "m1", "2026-07-10", "2026-09-08") }.isFailure)
    }

    /** TWIN: iOS testAnOlderPageThatFailsIsNeverAWholeDiary. */
    @Test fun anOlderPageThatFailsIsNeverAWholeDiary() = runBlocking {
        seedFood()
        OfflineState.markOnline()
        val api = OfflineFallbackApi(object : ApiService by deadApi() {
            override suspend fun foodEntries(familyId: String, memberId: String?, start: String?, end: String?, limit: Int, cursor: String?): Response<List<FoodEntryOut>> {
                if (cursor != null) throw IOException("the older page never arrived")
                return Response.success(listOf(food("new", 100)), Headers.headersOf(NEXT_CURSOR_HEADER, "older"))
            }
        }, vault)
        assertTrue(runCatching { api.foodHistory("f", "m1", "2026-08-08", "2026-09-06") }.isFailure)
        val newest = api.foodHistory("f", "m1", "2026-08-08", "2026-09-06", partial = true)
        assertEquals(listOf("new"), newest.rows.map { it.id })
        assertEquals(null, newest.savedAt)
    }

    /** TWIN: iOS testAConfirmedDeleteOrBatchChangesTheSavedDiaryAtOnce. */
    @Test fun aConfirmedDeleteOrBatchChangesTheSavedDiaryAtOnce() = runBlocking {
        seedFood()
        val manifest = tmp.root.walkTopDown().first { it.name == "manifest.json" }
        manifest.writeText(manifest.readText().replace(Regex("\"food_entries\":\\d+"), "\"food_entries\":1100"))
        val queue = vault.queue("u")
        queue.enqueue(capture("deleted-row-1"))
        queue.acknowledge("deleted-row-1", "f1")
        OfflineFallbackApi(liveApi(Unit), vault).deleteFood("f", "f1")
        assertEquals(listOf("f0", "f2"), savedFood().rows.map { it.id })
        assertEquals("the read's own time stays: this was not a read", 1000L, savedFood().fetched_at)
        assertTrue("its receipt would add it back", queue.projectionSnapshot().isEmpty())

        assertEquals("nor was the copy synced", 1100L, vault.read("u", "f", VaultDatasets.FOOD_ENTRIES)!!.second)
        // A sweep sent before the delete lands after it: it still has the row, and food logged elsewhere.
        val deletedAt = savedFood().edits!!.single().at
        fun sweep(sentAt: Long, vararg rows: FoodEntryOut) =
            seed(VaultDatasets.FOOD_ENTRIES, Gson().toJson(FoodSnapshot(rows.toList(), "2026-08-08", "2026-09-07", sentAt)))
        sweep(deletedAt - 2, food("f1", 410), food("f0", 200), food("f2", 500))
        assertEquals(listOf("f0", "f2"), savedFood().rows.map { it.id })
        assertEquals(deletedAt - 2, savedFood().fetched_at)

        val logged = FoodBatchCreateResult.Created(listOf(food("f0", 1), food("f7", 90), food("later", 5, day = "2026-09-08")))
        OfflineFallbackApi(liveApi(logged), vault).logFoodBatch("f", FoodEntryBatch("m1", "2026-09-06", entries = emptyList()), "batch-key-1")
        assertEquals(listOf("f2", "f0", "f7"), savedFood().rows.map { it.id })
        // The screen's last live answer is newer than the copy but older than its edits: it keeps food
        // the copy never held, and takes the edits.
        OfflineState.markOffline(null)
        val screen = FoodProjection()
        screen.adopt(FoodHistoryRead(listOf(food("f1", 410), food("elsewhere", 70)), "2026-08-08", deletedAt - 1), awaitingIdentity = false)
        val copy = OfflineFallbackApi(deadApi(), vault).foodHistory("f", "m1", "2026-08-08", "2026-09-06")
        assertEquals(listOf("elsewhere", "f0", "f7"), screen.adopt(copy, awaitingIdentity = false)!!.rows.map { it.id })
        OfflineState.markOnline()
        // Another account's answer changes nothing here.
        vault.setActiveScope("other", "f")
        OfflineFallbackApi(liveApi(Unit), vault).deleteFood("f", "f2")
        vault.setActiveScope("u", "f")
        assertEquals(listOf("f2", "f0", "f7"), savedFood().rows.map { it.id })

        // The first delete's answer was lost: DossierMD's own 404 means the row is gone.
        val gone = OfflineFallbackApi(object : ApiService by deadApi() {
            override suspend fun deleteFood(familyId: String, entryId: String) =
                throw HttpException(Response.error<Unit>("{}".toResponseBody("application/json".toMediaType()),
                    okhttp3.Response.Builder().code(404).message("gone").protocol(Protocol.HTTP_1_1)
                        .header("Content-Type", "application/json").request(Request.Builder().url("https://example.test/").build()).build()))
        }, vault)
        assertTrue(runCatching { gone.deleteFood("f", "f7") }.exceptionOrNull() is HttpException)
        assertEquals(listOf("f2", "f0"), savedFood().rows.map { it.id })
    }

    /** TWIN: iOS testTheDiaryOnScreenCountsEveryCaptureOnce. */
    @Test fun theDiaryOnScreenCountsEveryCaptureOnce() {
        fun read(sentAt: Long, vararg ids: String) = FoodHistoryRead(ids.map { food(it, 100) }, "2026-08-08", sentAt)
        val screen = FoodProjection()
        fun ids(read: FoodHistoryRead?) = read?.rows?.map { it.id }
        fun waiting(vararg writes: OfflineQueue.PendingWrite) = screen.waiting(writes.toList()).map { it.idempotencyKey }.sorted()

        assertEquals(listOf("f1"), ids(screen.adopt(read(1000, "f1"), awaitingIdentity = false)))
        // One capture is confirmed while another has no answer yet. The newer read holds the first, but
        // is not adopted, so the first must still be added.
        val confirmed = capture("confirmed", "f2", 1500)
        val unanswered = capture("unanswered")
        assertEquals(listOf("f1"), ids(screen.adopt(read(2000, "f1", "f2"), awaitingIdentity = true)))
        assertEquals(listOf("confirmed", "unanswered"), waiting(confirmed, unanswered))
        // Its receipt can leave the queue first; the food does not blink out.
        assertEquals(listOf("confirmed", "unanswered"), waiting(unanswered))
        assertEquals(listOf("f1", "f2"), ids(screen.adopt(read(2000, "f1", "f2"), awaitingIdentity = false)))
        assertEquals(emptyList<String>(), waiting())
        // A saved copy read before that answer never replaces it.
        assertEquals(listOf("f1", "f2"), ids(screen.adopt(read(1000, "f1").copy(savedAt = 1100), awaitingIdentity = false)))
        // A removed row stays away, whatever answers later, and so does its capture.
        screen.remove("f2")
        assertEquals(listOf("f1"), ids(screen.adopt(read(2000, "f1", "f2"), awaitingIdentity = false)))
        assertEquals(emptyList<String>(), waiting(confirmed))
        assertEquals(null, screen.adopt(null, awaitingIdentity = false, failed = true))
        // The clock ran ahead when this answer was read: it never blocks a later one.
        screen.adopt(read(Long.MAX_VALUE, "f1"), awaitingIdentity = false)
        assertEquals(listOf("f3"), ids(screen.adopt(read(3000, "f3"), awaitingIdentity = false)))
        // The screen keeps its own answer when a refresh ends at the saved copy. A copy read later wins.
        screen.offer(read(3500, "f3", "f4").copy(savedAt = 3600))
        assertEquals(listOf("f3", "f4"), ids(screen.adopt(read(3000, "f3"), awaitingIdentity = false)))
        assertEquals(listOf("f5"), ids(screen.adopt(read(4000, "f5"), awaitingIdentity = false)))
        // Unless it reaches less far back than the days on screen.
        screen.offer(read(4500, "f6").copy(start = "2026-09-05", savedAt = 4600))
        assertEquals(listOf("f5"), ids(screen.adopt(read(4000, "f5"), awaitingIdentity = false)))
        // Today's own window moves on at midnight.
        assertEquals(listOf("f7"), ids(screen.adopt(read(5000, "f7").copy(start = "2026-08-09"), awaitingIdentity = false)))
    }

    /** TWIN: iOS testAWaitingSavedMealIsNamedForItsOwnPersonAndDay. */
    @Test fun theWaitingNoteStaysUntilTheReadHoldsTheFood() {
        val days = "2026-09-06".."2026-09-06"
        val sent = Gson().toJson(mapOf("member_id" to "m1", "logged_on" to "2026-09-06", "meal" to "lunch", "name" to "Toast",
            "nutrients" to mapOf("calories" to 100)))
        fun note(write: OfflineQueue.PendingWrite, read: FoodHistoryRead?) = foodWaiting(listOf(write.copy(bodyJson = sent)), "f", "m1", days, read)
        fun read(sentAt: Long, vararg ids: String) = FoodHistoryRead(ids.map { food(it, 100) }, "2026-09-06", sentAt)
        assertTrue(note(capture("waiting"), read(1000)))
        assertTrue(note(capture("confirmed", "f5", 2000), read(1000)))
        assertFalse(note(capture("confirmed", "f5", 2000), read(1000, "f5")))
        assertFalse("deleted since", note(capture("confirmed", "f5", 2000), read(3000)))
        assertFalse(note(capture("refused").copy(failureStatus = 422), read(1000)))
        assertFalse("parked: it will not send by itself", note(capture("parked").copy(retryBlockedReason = "clock"), read(1000)))
    }

    /** A surface over a whole window reads as failed when the copy starts inside it. */
    @Test fun aWindowTheSavedDiaryDoesNotReachIsAFailedRead() {
        val read = FoodHistoryRead(emptyList(), "2026-08-08", 1)
        assertEquals(read, read.requireFrom("2026-08-08"))
        assertTrue(runCatching { read.requireFrom("2026-08-07") }.exceptionOrNull() is IOException)
    }

    @Test fun aFoodWriteThatIsNotACaptureAsksForTheDiaryAgain() = runBlocking {
        OfflineState.markOnline()
        val changed = mutableListOf<String>()
        OfflineFallbackApi(liveApi(Unit), vault, changed = { changed += it }).deleteFood("f", "f1")
        assertEquals(listOf(VaultDatasets.FOOD_ENTRIES), changed)
        runCatching { OfflineFallbackApi(deadApi(), vault, changed = { changed += it }).deleteFood("f", "f1") }
        assertEquals("a delete that did not land changes nothing", 1, changed.size)
    }

    @Test fun aTransportFailureFallsBackToTheVaultAndRaisesTheOfflineState() = runBlocking {
        seedTrackers()
        OfflineState.markOnline()
        val rows = OfflineFallbackApi(deadApi(), vault).journalEntries("f", "m1", start = "2026-09-01", end = "2026-09-07")
        assertEquals(listOf("j1"), rows.map { it.id })
        assertEquals("network-first: the live read was attempted once", 1, calls.get())
        assertTrue(OfflineState.offline)
    }

    /**
     * A retry the user asked for must reach the network here too.
     *
     * The known-offline branch above answers a vaulted read straight from the snapshot without
     * touching the network, so a "Try again" on one of these lists could only ever hand back the
     * same saved rows and the same "saved at" date. [OfflineState.retry] suspends
     * that branch for one round — and, crucially, does NOT clear [OfflineState.offline], so the
     * outcome below is still an ordinary `markOffline` / `markReachable`.
     */
    @Test fun aRetryTakesTheNetworkFirstPathAndItsFailurePutsTheSnapshotBack() = runBlocking {
        seedTrackers()
        OfflineState.markOffline(123L)
        val api = OfflineFallbackApi(deadApi(), vault)
        OfflineState.retry()

        assertEquals(listOf("j1", "j0"), api.journalEntries("f", "m1").map { it.id })
        assertEquals("the retry must actually be attempted", 1, calls.get())
        assertTrue("a failed retry is still offline", OfflineState.offline)
        assertFalse("answered: the short-circuit goes straight back on", OfflineState.retryArmed)

        // And the next read is served from the snapshot again, with no second attempt.
        assertEquals(listOf("j1", "j0"), api.journalEntries("f", "m1").map { it.id })
        assertEquals(1, calls.get())
    }

    @Test fun aRetryThatSucceedsIsAnOrdinaryRecovery() = runBlocking {
        seedTrackers()
        OfflineState.markOffline(123L)
        val version = OfflineState.recoveryVersion
        val api = OfflineFallbackApi(liveApi(MemberDto("m1", "Live person")), vault)
        OfflineState.retry()

        assertEquals("Live person", api.member("f", "m1").display_name)
        assertFalse(OfflineState.offline)
        assertFalse(OfflineState.retryArmed)
        assertEquals(
            "the success after a retry must still sweep every mounted read",
            version + 1,
            OfflineState.recoveryVersion,
        )
    }

    @Test fun aDatasetNeverSyncedIsATransportFailureNotAnEmptyList() = runBlocking {
        vault.setActiveScope("u", "f")
        seed(VaultDatasets.MEMBERS, """[{"id":"m1","display_name":"Saved person"}]""")
        OfflineState.markOffline(123L)
        val api = OfflineFallbackApi(deadApi(), vault)
        val failure = runCatching { api.episodes("f", "m1") }.exceptionOrNull()
        assertTrue("expected IOException, got $failure", failure is IOException)
        assertTrue(runCatching { api.dailyCheckins("f", "m1") }.exceptionOrNull() is IOException)
        assertEquals(0, calls.get())
    }

    @Test fun onePersonIsServedFromTheVaultedRosterAndAnUnknownIdFails() = runBlocking {
        seedTrackers()
        OfflineState.markOffline(123L)
        val api = OfflineFallbackApi(deadApi(), vault)
        assertEquals("Saved person", api.member("f", "m1").display_name)
        assertTrue(runCatching { api.member("f", "nobody") }.exceptionOrNull() is IOException)
        assertEquals(0, calls.get())
    }

    @Test fun onePersonOnlineComesFromTheServerNotTheSnapshot() = runBlocking {
        seedTrackers()
        OfflineState.markOnline()
        val live = MemberDto("m1", "Live person")
        val api = OfflineFallbackApi(liveApi(live), vault)
        assertEquals("Live person", api.member("f", "m1").display_name)
        assertEquals(1, calls.get())
        assertFalse(OfflineState.offline)
    }

    // TWIN: iOS ReadFailureTests.testACopyThatLacksPrivateEntriesSaysSoWithItsRows.
    @Test fun aCopyThatLacksPrivateEntriesSaysSoWithItsRows() = runBlocking {
        val api = OfflineFallbackApi(deadApi(), vault)
        vault.setActiveScope("u", "f")
        for (omitted in listOf(true, false)) {
            com.dossiermd.data.offline.VaultSync.writeCopy(vault, "u", "f", VaultDatasets.RECORDS, """{"rows":[],"complete":true}""", omitted)
            val read = com.dossiermd.ui.withReadObservation("records", "m1") { api.records("f", "m1") }
            assertEquals(omitted, read.observation.privateLeftOut)
        }
        com.dossiermd.ui.PrivateOmitted.clear()
    }

    // TWIN: iOS ReadFailureTests.testASavedCopyThatStopsAtItsLimitNeverAnswersAReadThatNeedsEveryRecord.
    @Test fun aSavedCopyThatStopsAtItsLimitNeverAnswersAReadThatNeedsEveryRecord() = runBlocking {
        fun rows(complete: Boolean) = (0 until 2 * ALL_RECORDS_PAGE).joinToString(",", """{"complete":$complete,"rows":[""", "]}") {
            """{"id":"r$it","member_id":"${if (it % ALL_RECORDS_PAGE == 0) "m1" else "m2"}","record_type":"allergy","title":"Peanuts"}"""
        }
        val api = OfflineFallbackApi(deadApi(), vault)
        vault.setActiveScope("u", "f")
        for (knownOffline in listOf(true, false)) {
            fun connection() { if (knownOffline) OfflineState.markOffline(1L) else OfflineState.markOnline() }
            seed(VaultDatasets.RECORDS, rows(complete = false))
            connection()
            assertTrue(runCatching { api.allRecords("f", "m1") }.exceptionOrNull() is IncompleteSavedCopyException)
            // A read that does not claim every record still has the copy.
            connection()
            assertEquals(listOf("r0", "r2000"), api.records("f", "m1").map { it.id })
            seed(VaultDatasets.RECORDS, rows(complete = true))
            connection()
            assertEquals(listOf("r0", "r2000"), api.allRecords("f", "m1").map { it.id })
            connection()
            assertEquals(2 * ALL_RECORDS_PAGE, api.allRecords("f", null).size)
            // A later page is never spliced in from the copy.
            connection()
            assertTrue(runCatching { api.records("f", "m1", ALL_RECORDS_PAGE, ALL_RECORDS_PAGE - 1) }.isFailure)
        }
    }

    // TWIN: iOS OfflineResponsivenessTests.testSingleRecordRemainsReadableWhileAssociationsAreUnavailable.
    @Test fun singleRecordUsesTheExistingScopedSnapshotWhileLinksRemainUnavailable() = runBlocking {
        vault.setActiveScope("u", "f")
        seed(VaultDatasets.RECORDS, """{"complete":true,"rows":[{"id":"record-a","member_id":"m1","record_type":"condition","title":"Saved asthma","body":"Saved record body"}]}""")
        OfflineState.markOffline(123L)
        val api = OfflineFallbackApi(deadApi(), vault)
        val row = api.record("f", "record-a")
        assertEquals("Saved asthma", row.title)
        assertEquals("Saved record body", row.body)
        assertEquals(0, calls.get())
        assertTrue(runCatching { api.recordDocumentLinks("f", "record-a") }.isFailure)
        assertEquals("Saved asthma", api.record("f", "record-a").title)
        assertTrue(runCatching { api.record("f", "missing") }.isFailure)
        vault.setActiveScope("u", "other-family")
        assertTrue(runCatching { api.record("f", "record-a") }.isFailure)
        vault.setActiveScope("other-user", "f")
        assertTrue(runCatching { api.record("f", "record-a") }.isFailure)
    }

    // TWIN: iOS OfflineResponsivenessTests.testSavedCareTeamIsOnePageAndEveryChangeIsReadAgain.
    @Test fun theSavedCareTeamIsOnePageAndEveryChangeIsReadAgain() = runBlocking {
        vault.setActiveScope("u", "f")
        fun provider(id: String, member: String) = """{"id":"$id","member_id":"$member","name":"Rosa Whitaker","roles":["emergency_contact"],"record_ids":[]}"""
        seed(VaultDatasets.CARE_PROVIDERS, "[${provider("a", "m1")},${provider("b", "m2")}]")
        OfflineState.markOffline(1L)
        val offline = OfflineFallbackApi(deadApi(), vault)
        val page = offline.careProviders("f", "m1")
        assertEquals(listOf("a"), page.body()!!.map { it.id })
        assertEquals(null, page.headers()[NEXT_CURSOR_HEADER])
        assertTrue(runCatching { offline.careProviders("f", "m1", cursor = "next") }.isFailure)

        OfflineState.markOnline()
        val changed = mutableListOf<String>()
        fun saved() = Gson().fromJson(vault.read("u", "f", VaultDatasets.CARE_PROVIDERS)!!.first, Array<com.dossiermd.data.CareProviderOut>::class.java)
            .map { it.id to it.member_id }
        val row = Gson().fromJson(provider("a", "m3"), com.dossiermd.data.CareProviderOut::class.java)
        val body = com.dossiermd.data.CareProviderCreate(member_id = "m1", name = "Rosa Whitaker")
        val live = OfflineFallbackApi(liveApi(row), vault, changed = { changed += it })
        live.createCareProvider("f", body)
        live.updateCareProvider("f", "a", body)
        assertEquals("the copy has the change before it is read again", listOf("b" to "m2", "a" to "m3"), saved())
        OfflineFallbackApi(liveApi(Unit), vault, changed = { changed += it }).deleteCareProvider("f", "a")
        assertEquals(listOf("b" to "m2"), saved())
        assertEquals(List(3) { VaultDatasets.CARE_PROVIDERS }, changed)

        // The answer to a delete was lost, and the second try says the contact is already gone.
        val gone = object : ApiService by liveApi(Unit) {
            override suspend fun deleteCareProvider(familyId: String, providerId: String): Unit =
                throw retrofit2.HttpException(retrofit2.Response.error<Any>(404, "{}".toResponseBody("application/json".toMediaType())))
        }
        assertTrue(runCatching { OfflineFallbackApi(gone, vault).deleteCareProvider("f", "b") }.isFailure)
        assertEquals(emptyList<Any>(), saved())

        // A change that can't be stored leaves no old number behind.
        seed(VaultDatasets.CARE_PROVIDERS, "[${provider("a", "m1")}]")
        val blocked = java.io.File(tmp.root.walkTopDown().first { it.name == "${VaultDatasets.CARE_PROVIDERS}.bin" }.path + ".tmp").apply { mkdirs() }
        live.updateCareProvider("f", "a", body)
        assertFalse(vault.hasSnapshot("u", "f", VaultDatasets.CARE_PROVIDERS))
        assertTrue(blocked.delete())
    }

    // TWIN: iOS OfflineResponsivenessTests.testRecordAndMedicationChangesAreInTheSavedCopyAndReadAgain.
    @Test fun recordAndMedicationChangesAreInTheSavedCopyAndReadAgain() = runBlocking {
        vault.setActiveScope("u", "f")
        fun record(id: String, title: String) = """{"id":"$id","member_id":"m1","record_type":"allergy","title":"$title"}"""
        fun medication(id: String, name: String) = """{"id":"$id","member_id":"m1","kind":"medication","name":"$name"}"""
        seed(VaultDatasets.RECORDS, """{"rows":[${record("a", "Peanuts")}],"complete":true}""")
        seed(VaultDatasets.SUPPLEMENTS, "[${medication("s", "Metformin")}]")
        val changed = mutableListOf<String>()
        fun live(value: Any?) = OfflineFallbackApi(liveApi(value), vault, changed = { changed += it })
        val json = "{}".toRequestBody("application/json".toMediaType())
        fun saved(dataset: String): String = vault.read("u", "f", dataset)!!.first
        val newRecord = Gson().fromJson(record("b", "Penicillin"), RecordOut::class.java)
        live(newRecord).createRecord("f", json)
        live(newRecord.copy(title = "Latex")).updateRecord("f", "b", json)
        live(Unit).deleteRecord("f", "a")
        val copy = Gson().fromJson(saved(VaultDatasets.RECORDS), com.dossiermd.data.offline.RecordsSnapshot::class.java)
        assertEquals(listOf("Latex"), copy.rows.map { it.title })
        assertTrue(copy.complete)
        assertEquals(List(3) { VaultDatasets.RECORDS }, changed)
        changed.clear()
        val medicine = Gson().fromJson(medication("t", "Ramipril"), com.dossiermd.data.SupplementOut::class.java)
        live(medicine).addSupplement("f", json)
        live(Gson().fromJson(medication("t", "Ramipril 5 mg"), com.dossiermd.data.SupplementOut::class.java)).recordSupplyStock("f", "t", json)
        live(Unit).deleteSupplement("f", "s")
        assertEquals(listOf("Ramipril 5 mg"), Gson().fromJson(saved(VaultDatasets.SUPPLEMENTS), Array<com.dossiermd.data.SupplementOut>::class.java).map { it.name })
        assertEquals(List(3) { VaultDatasets.SUPPLEMENTS }, changed)
    }

    // TWIN: iOS OfflineFallbackDeadlineTests.testAConnectionLostBetweenPagesOfRecordsServesTheWholeCopy.
    @Test fun aConnectionLostBetweenPagesOfRecordsServesTheWholeCopy() = runBlocking {
        vault.setActiveScope("u", "f")
        seed(VaultDatasets.RECORDS, """{"complete":true,"rows":[{"id":"saved","member_id":"m1","record_type":"allergy","title":"Peanuts"}]}""")
        val lost = object : ApiService by deadApi() {
            override suspend fun records(familyId: String, memberId: String?, limit: Int?, offset: Int?): List<RecordOut> {
                if (offset != 0) throw IOException("Synthetic lost connection")
                return (0 until limit!!).map { RecordOut(id = "r$it", member_id = "m1", record_type = "note", title = "Note") }
            }
        }
        assertEquals(listOf("saved"), OfflineFallbackApi(lost, vault).allRecords("f", "m1").map { it.id })
        assertTrue(OfflineState.offline)
    }

    @Test fun recordsThatKeepMovingAreAFailedReadAndNotALostConnection() = runBlocking {
        vault.setActiveScope("u", "f")
        seed(VaultDatasets.RECORDS, """{"complete":true,"rows":[{"id":"saved","member_id":"m1","record_type":"allergy","title":"Peanuts"}]}""")
        var next = 0
        val moving = object : ApiService by deadApi() {
            override suspend fun records(familyId: String, memberId: String?, limit: Int?, offset: Int?): List<RecordOut> =
                List(limit!!) { RecordOut(id = "r${next++}", member_id = "m1", record_type = "note", title = "Note") }
        }
        assertTrue(runCatching { OfflineFallbackApi(moving, vault).allRecords("f", null) }.exceptionOrNull() is com.dossiermd.ui.RecordsChangedException)
        assertFalse(OfflineState.offline)
    }

    /** A saved copy can be older than a record, so a read of it is never [com.dossiermd.ui.RecordsRead.live]. */
    @Test fun aWholeSavedCopyIsCompleteButNotLive() = runBlocking {
        vault.setActiveScope("u", "f")
        seed(VaultDatasets.RECORDS, """{"complete":true,"rows":[]}""")
        val saved = com.dossiermd.ui.readRecordsOrSaved(OfflineFallbackApi(deadApi(), vault), "f", "m1")
        assertTrue(saved.complete)
        assertFalse(saved.live)
        OfflineState.markOnline()
        val live = object : ApiService by deadApi() {
            override suspend fun records(familyId: String, memberId: String?, limit: Int?, offset: Int?) = emptyList<RecordOut>()
        }
        assertTrue(com.dossiermd.ui.readRecordsOrSaved(OfflineFallbackApi(live, vault), "f", "m1").live)
    }
}
