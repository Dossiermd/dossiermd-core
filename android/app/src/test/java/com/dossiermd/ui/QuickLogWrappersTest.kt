package com.dossiermd.ui

import com.dossiermd.MutableRetryClock
import com.dossiermd.data.CycleLogCreate
import com.dossiermd.data.DailyCheckinCreate
import com.dossiermd.data.DoseLogCreate
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EpisodeCreate
import com.dossiermd.data.FoodEntryCreate
import com.dossiermd.data.IntimacyLogCreate
import com.dossiermd.data.JournalEntryUpsert
import com.dossiermd.data.MealPresetLog
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.NewbornLogCreate
import com.dossiermd.data.Nutrients
import com.dossiermd.data.PregnancyLogCreate
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.SleepEntryCreate
import com.dossiermd.data.StandTestCreate
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.offline.CaptureIdentity
import com.dossiermd.data.offline.OfflineVault
import com.google.gson.JsonParser
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * The frozen quick-log contract for the ten entry flows that used to call `repo.api.<x>`
 * directly and lose the entry offline. Each wrapper is
 * `quickLog(kind, path[, method])` and nothing else, so this pins — for every adopter — the
 * queue kind, the replay path, the method, the immediate online endpoint, and that an HTTP
 * rejection retains a non-replaying receipt. Only a response with an ID acknowledges a capture.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class QuickLogWrappersTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val temp = TemporaryFolder()

    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private val clock = MutableRetryClock()
    private val base = "families/$FAMILY_ID"

    private class Case(
        val kind: String,
        val method: String,
        val path: String,
        val call: suspend (DossierMDRepository) -> QuickLogOutcome,
    )

    private val cases = listOf(
        Case("intimacy", "POST", "intimacy-log") {
            it.logIntimacy(FAMILY_ID, IntimacyLogCreate("mem-1", "2026-09-18", sexual_activity = "protected"))
        },
        Case("food_entry", "POST", "food-entries") {
            it.logFood(FAMILY_ID, FoodEntryCreate("mem-1", "2026-09-18", meal = "breakfast", name = "Porridge", nutrients = Nutrients(calories = 320.0)))
        },
        Case("meal_preset_log", "POST", "meal-presets/preset-7/log") {
            it.logMealPreset(FAMILY_ID, "preset-7", MealPresetLog("mem-1", "2026-09-18"))
        },
        Case("checkin", "POST", "daily-checkins") {
            it.logCheckin(FAMILY_ID, DailyCheckinCreate("mem-1", "2026-09-18", stress = 3))
        },
        Case("stand_test", "POST", "stand-tests") {
            it.logStandTest(FAMILY_ID, StandTestCreate("mem-1", "2026-09-18T08:30:00Z", supine_hr = 64))
        },
        Case("episode", "POST", "episodes") {
            it.logEpisode(FAMILY_ID, EpisodeCreate("mem-1", "2026-09-18T08:30:00Z", kind = "migraine", severity = 4))
        },
        Case("journal_entry", "PUT", "journal-entries") {
            it.saveJournalEntry(FAMILY_ID, JournalEntryUpsert("mem-1", "2026-09-18", text = "Slept badly", mood = 2))
        },
        Case("cycle_log", "POST", "cycle-logs") {
            it.logCycleDay(FAMILY_ID, CycleLogCreate("mem-1", "2026-09-18", flow = "light"))
        },
        Case("newborn_log", "POST", "newborn-logs") {
            it.logNewborn(FAMILY_ID, NewbornLogCreate("mem-2", kind = "feed", started_at = "2026-09-18T08:30:00Z", side = "left"))
        },
        Case("pregnancy_log", "POST", "pregnancy-logs") {
            it.logPregnancyEvent(FAMILY_ID, PregnancyLogCreate("preg-1", kind = "kick", started_at = "2026-09-18T08:30:00Z", count = 10))
        },
    )

    /**
     * The list paths a SYNCED capture re-reads. Compared as a multiset, not a sequence: see the
     * assertion in [onlineEveryWrapperCapturesThenHitsItsOwnEndpointWithItsMethod].
     *
     * A later change gave `quickLog` a per-dataset vault top-up (`VaultSync.datasetForQuickLog` →
     * `refreshDataset`) so the offline copy is never one write behind: a kind that maps to a
     * vaulted dataset re-reads that one dataset immediately instead of waiting for the next
     * throttled whole-vault sweep. `episode`, `cycle_log` and `newborn_log` map to a FAMILY-WIDE
     * dataset — one request each; `food_entry` and `meal_preset_log` both read the food diary. `journal_entry` maps to the roster-shaped `journal_entries`, so
     * it reads the member list first and then one journal window per person (a stale
     * journal snapshot is not a slow list, it is a whole day of writing replaced). Check-in, stand
     * test and pregnancy are still sweep-only, which is a recorded follow-up rather than a defect.
     * Keep this list in step with `datasetForQuickLog`, or a new top-up silently becomes an
     * unmatched request.
     */
    private val TOP_UP_PATHS = listOf("episodes", "members", "journal-entries", "cycle-logs", "newborn-logs", "food-entries", "food-entries")

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().strict()
        vault = OfflineVault(temp.root, { SecretKeySpec(ByteArray(32) { 5 }, "AES") }, retryClock = clock)
        vault.setActiveScope("user-1", FAMILY_ID)
    }

    @After fun teardown() {
        OfflineState.markOnline()
        api.stop()
    }

    /** The top-ups are fire-and-forget on `Dispatchers.IO`, and the roster-shaped journal one is
     *  two requests deep, so the last of them can still be in flight when the captures are done.
     *  Wait for the expected count instead of racing it. */
    private fun awaitGets(count: Int) {
        val deadline = System.currentTimeMillis() + 5_000
        while (api.requests.count { it.startsWith("GET ") } < count && System.currentTimeMillis() < deadline) {
            Thread.sleep(10)
        }
    }

    private suspend fun awaitSender(repo: DossierMDRepository) {
        kotlinx.coroutines.withTimeout(5_000) {
            while (repo.offlineQueue()!!.snapshot().any { it.willReplay }) kotlinx.coroutines.delay(10)
        }
    }

    @Test fun knownOfflineEveryWrapperQueuesItsKindPathAndMethodWithoutARequest() = runBlocking {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.signedInRepository(vault)
        for (case in cases) {
            assertEquals(case.kind, QuickLogOutcome.SAVED_OFFLINE, case.call(repo))
        }
        val queued = repo.offlineQueue()!!.snapshot()
        assertEquals(cases.map { it.kind }, queued.map { it.kind })
        assertEquals(cases.map { it.path }, queued.map { it.pathSuffix })
        assertEquals(cases.map { it.method }, queued.map { it.method })
        assertTrue(queued.all { it.familyId == FAMILY_ID })
        assertEquals("every capture has its own key", cases.size, queued.map { it.idempotencyKey }.toSet().size)
        assertTrue(queued.all { it.idempotencyKey.matches(Regex("[0-9a-f]{8}-[0-9a-f-]{27}")) })
        // The body already carries its own date/time — the capture replays as the day the user chose.
        assertEquals("2026-09-18", JsonParser.parseString(queued[0].bodyJson).asJsonObject["logged_on"].asString)
        assertEquals("2026-09-18", JsonParser.parseString(queued[6].bodyJson).asJsonObject["entry_date"].asString)
        assertEquals("2026-09-18T08:30:00Z", JsonParser.parseString(queued[8].bodyJson).asJsonObject["started_at"].asString)
        assertTrue("known-offline writes reached the network: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun onlineEveryWrapperCapturesThenHitsItsOwnEndpointWithItsMethod() = runBlocking {
        for (case in cases) api.onMethod("$base/${case.path}", case.method, """{"id":"saved-${case.kind}"}""")
        for (dataset in TOP_UP_PATHS) api.onMethod("$base/$dataset", "GET", "[]")
        // The journal top-up walks the roster, so the member list has to hold someone or the
        // per-person read it exists to make never happens.
        api.onMethod("$base/members", "GET", """[{"id":"mem-1","display_name":"Ada"}]""")
        val repo = api.signedInRepository(vault)
        for (case in cases) {
            assertEquals(case.kind, QuickLogOutcome.CAPTURED, case.call(repo))
        }
        awaitSender(repo)
        assertEquals(
            "every wrapper hits its own endpoint with its own method",
            cases.map { "${it.method} $base/${it.path}" },
            api.requests.filterNot { it.startsWith("GET ") },
        )
        awaitGets(TOP_UP_PATHS.size)
        val gets = api.requests.filter { it.startsWith("GET ") }
        // Each top-up is its own fire-and-forget coroutine on `Dispatchers.IO`, so two of them can
        // interleave and the CROSS-top-up order is not a promise the code makes. Compare the
        // multiset — which still catches a missing, duplicated or unexpected re-read — and then
        // pin the one ordering that IS guaranteed and worth pinning: the roster is read before the
        // per-person journal reads it shapes.
        assertEquals(TOP_UP_PATHS.map { "GET $base/$it" }.sorted(), gets.sorted())
        assertTrue(
            "the roster must be fetched before the per-person journal read: $gets",
            gets.indexOf("GET $base/members") < gets.indexOf("GET $base/journal-entries"),
        )
        // The FIRST attempt carries the key too, so a write the server commits after the
        // client's 6 s deadline replays as a receipt rather than a second row. One distinct key
        // per write; a wrapper that forgot to forward it drops out of this list entirely.
        assertEquals(
            "every wrapper's first attempt carries an Idempotency-Key",
            cases.map { "$base/${it.path}" },
            api.requestIdempotencyKeys.map { it.first },
        )
        assertEquals(cases.size, api.requestIdempotencyKeys.map { it.second }.toSet().size)
        assertTrue(repo.offlineQueue()!!.snapshot().isEmpty())
        val receipts = repo.offlineQueue()!!.projectionSnapshot()
        assertEquals(cases.map { "saved-${it.kind}" }, receipts.map { it.confirmedId })
        assertTrue(receipts.all { it.capturedAtEpochMs == clock.wall && it.lastObservedAtEpochMs == clock.wall })
        assertTrue("a healthy write must not mark the app offline", !OfflineState.offline)
        api.assertNoUnmatchedRequests()
    }

    @Test fun theFourOriginalQuickLogsCarryAKeyOnTheirFirstAttemptToo() = runBlocking {
        // `cases` covers the ten kinds added with the wrapper contract; measurement, dose, sleep
        // and supplement intake predate it and thread the key through the same `quickLog`. Pinned
        // here because the header lives on each typed endpoint, so one missing annotation is one
        // kind silently back to duplicating on a slow network.
        api.onMethod("$base/measurements", "POST", """{"id":"saved-measurement"}""")
        api.onMethod("$base/doses", "POST", """{"id":"saved-dose"}""")
        api.onMethod("$base/sleep-entries", "POST", """{"id":"saved-sleep"}""")
        api.onMethod("$base/supplements/sup-1/log", "POST", """{"id":"saved-intake"}""")
        for (dataset in listOf("measurements", "doses", "sleep-entries", "supplement-intakes")) {
            api.onMethod("$base/$dataset", "GET", "[]")
        }
        val repo = api.signedInRepository(vault)

        assertEquals(QuickLogOutcome.CAPTURED, repo.logMeasurement(FAMILY_ID, MeasurementCreate("mem-1", "weight", 71.2, unit = "kg", measured_at = "2026-09-18T08:30:00Z")))
        assertEquals(QuickLogOutcome.CAPTURED, repo.logDose(FAMILY_ID, DoseLogCreate("mem-1", "Paracetamol", taken_at = "2026-09-18T08:30:00Z")))
        assertEquals(QuickLogOutcome.CAPTURED, repo.logSleep(FAMILY_ID, SleepEntryCreate("mem-1", "2026-09-18", duration_min = 431.0)))
        assertEquals(QuickLogOutcome.CAPTURED, repo.logSupplementIntake(FAMILY_ID, "sup-1", SupplementIntakeCreate(taken_on = "2026-09-18")))

        awaitSender(repo)
        assertEquals(
            listOf("$base/measurements", "$base/doses", "$base/sleep-entries", "$base/supplements/sup-1/log"),
            api.requestIdempotencyKeys.map { it.first },
        )
        assertEquals(4, api.requestIdempotencyKeys.map { it.second }.toSet().size)
        assertEquals(
            listOf("saved-measurement", "saved-dose", "saved-sleep", "saved-intake"),
            repo.offlineQueue()!!.projectionSnapshot().map { it.confirmedId },
        )
    }

    @Test fun onlineMissingIdKeepsTheCaptureAndReleasesTheSenderWithoutWorkManager() = runBlocking {
        api.onMethod("$base/measurements", "POST", "{}")
        api.onMethod("$base/measurements", "GET", "[]")
        // This harness deliberately has no appContext or WorkManager. The direct sender must
        // still reach HTTP; an empty success is an unknown outcome, not an unsent request.
        val repo = api.signedInRepository(vault)
        val queue = repo.offlineQueue()!!
        val body = MeasurementCreate("mem-1", "weight", 71.2, unit = "kg", measured_at = "2026-09-18T08:30:00Z")
        val identity = CaptureIdentity("missing-id-online", capturedAtEpochMs = clock.wall)
        queue.sendMutex.lock()
        val original = try {
            assertEquals(QuickLogOutcome.CAPTURED, kotlinx.coroutines.withContext(identity) {
                repo.logMeasurement(FAMILY_ID, body, confirmOffline = false)
            })
            assertTrue(api.requests.isEmpty())
            queue.snapshot().single()
        } finally { queue.sendMutex.unlock() }
        kotlinx.coroutines.withTimeout(5_000) {
            while (api.requests.none { it == "POST $base/measurements" }) kotlinx.coroutines.delay(10)
            // The request proves the sender acquired the lease; wait for it to finish decoding.
            queue.sendMutex.lock()
            queue.sendMutex.unlock()
        }
        val retained = original.copy(lastObservedAtEpochMs = clock.wall)
        assertEquals(retained, queue.snapshot().single())
        assertEquals(listOf("POST" to "$base/measurements"), api.requestBodies.map { it.first to it.second })
        assertEquals(original.bodyJson, api.requestBodies.single().third)
        assertEquals(listOf("$base/measurements" to original.idempotencyKey), api.requestIdempotencyKeys.toList())
        assertTrue(!OfflineState.offline)
        queue.forget()
        assertEquals(retained, queue.snapshot().single())

        // Recover the same captured write with a valid receipt, retaining its original key/body.
        api.onMethod("$base/measurements", "POST", """{"id":"saved-measurement","idempotent_replay":true}""")
        assertEquals(QuickLogOutcome.CAPTURED, kotlinx.coroutines.withContext(identity) {
            repo.logMeasurement(FAMILY_ID, body, confirmOffline = false)
        })
        awaitSender(repo)
        assertEquals("saved-measurement", queue.projectionSnapshot().single().confirmedId)
        assertEquals(listOf(original.idempotencyKey, original.idempotencyKey), api.requestIdempotencyKeys.map { it.second })
        assertEquals(listOf(original.bodyJson, original.bodyJson), api.requestBodies.filter { it.first == "POST" }.map { it.third })
        awaitGets(1)
        api.assertNoUnmatchedRequests()
    }

    @Test fun anHttpRejectionKeepsAVisibleNonReplayableCaptureReceipt() = runBlocking {
        // Capture is durable first; validation refusal remains visible and can never replay.
        api.onMethod("$base/intimacy-log", "POST", """{"detail":"logged_on in the future"}""", 422)
        api.onMethod("$base/journal-entries", "PUT", """{"detail":"text too long"}""", 422)
        val repo = api.signedInRepository(vault)
        assertEquals(QuickLogOutcome.CAPTURED, cases[0].call(repo))
        assertEquals(QuickLogOutcome.CAPTURED, cases[6].call(repo))
        awaitSender(repo)
        val receipts = repo.offlineQueue()!!.snapshot()
        assertEquals(listOf("intimacy", "journal_entry"), receipts.map { it.kind })
        assertTrue(receipts.all { it.failureStatus == 422 && !it.willReplay })
        assertTrue("an HTTP rejection is not offline", !OfflineState.offline)
    }
}
