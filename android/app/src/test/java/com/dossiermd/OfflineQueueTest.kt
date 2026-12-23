package com.dossiermd

import com.dossiermd.data.offline.OfflineQueue
import java.io.File
import javax.crypto.SecretKey
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * Tests for the durable offline write queue: FIFO order,
 * persistence across reinstantiation (the file survives a process death), and a concurrency
 * smoke. Runs on the JVM with a temp dir + software key (the [PinLockTest] pattern).
 */
class OfflineQueueTest {
    @get:Rule
    val tmp = TemporaryFolder()

    private val key: SecretKey = SecretKeySpec(ByteArray(32) { (it * 7).toByte() }, "AES")

    private fun queue(userId: String = "user-1") = OfflineQueue(tmp.root, { key }, userId)

    private fun entry(n: Int, kind: String = "measurement") = OfflineQueue.PendingWrite(
        idempotencyKey = "key-$n-aaaaaaaa", // ≥8 chars of [A-Za-z0-9_-], like a real UUID
        kind = kind,
        familyId = "family-1",
        pathSuffix = if (kind == "supplement_intake") "supplements/s$n/log" else "measurements",
        bodyJson = """{"member_id":"m1","metric_type":"weight","value":$n}""",
        capturedAtEpochMs = 1_000L + n,
    )

    @Test fun retryAgeParkSurvivesReopenAndCannotBeRearmed() = runBlocking {
        val clock = MutableRetryClock()
        val q = OfflineQueue(tmp.root, { key }, "age", retryClock = clock)
        val original = entry(1).copy(capturedAtEpochMs = clock.wall)
        q.enqueue(original)
        assertEquals(original.bodyJson, q.prepareForSend(original.idempotencyKey, clock.wall)?.bodyJson)
        clock.wall += 358L * 86_400_000
        assertNull(q.prepareForSend(original.idempotencyKey, clock.wall))
        val reopened = OfflineQueue(tmp.root, { key }, "age", retryClock = clock)
        val parked = reopened.projectionSnapshot().single()
        assertEquals("expired", parked.retryBlockedReason)
        assertEquals(original.bodyJson, parked.bodyJson)
        assertEquals(original.capturedAtEpochMs, parked.capturedAtEpochMs)
        assertEquals(false, parked.willReplay)
        reopened.setFailure(original.idempotencyKey, null)
        reopened.enqueue(original.copy(capturedAtEpochMs = clock.wall))
        assertNull(reopened.prepareForSend(original.idempotencyKey, clock.wall + 1))
        assertEquals("expired", reopened.snapshot().single().retryBlockedReason)
    }

    @Test fun retryUsesFirstCaptureAndNondecreasingWallAcrossRestart() = runBlocking {
        val clock = MutableRetryClock()
        val q = OfflineQueue(tmp.root, { key }, "age", retryClock = clock)
        val original = entry(1).copy(capturedAtEpochMs = clock.wall)
        q.enqueue(original)
        q.setFailure(original.idempotencyKey, 422)
        clock.wall += 1000
        q.enqueue(original.copy(capturedAtEpochMs = clock.wall))
        assertEquals(original.capturedAtEpochMs, q.prepareForSend(original.idempotencyKey, clock.wall)?.capturedAtEpochMs)
        try { q.enqueue(original.copy(bodyJson = "{}")); org.junit.Assert.fail("body changed") }
        catch (_: IllegalArgumentException) { }
        val reopened = OfflineQueue(tmp.root, { key }, "age", retryClock = clock)
        assertNull(reopened.prepareForSend(original.idempotencyKey, clock.wall - 2 * 86_400_000L))
        assertEquals("clock", reopened.snapshot().single().retryBlockedReason)
    }

    /** TWIN: iOS testASmallClockCorrectionNeverParksAnEntry. */
    @Test fun aSmallClockCorrectionNeverParksAnEntry() = runBlocking {
        val clock = MutableRetryClock()
        val q = OfflineQueue(tmp.root, { key }, "age", retryClock = clock)
        val original = entry(1).copy(capturedAtEpochMs = clock.wall)
        q.enqueue(original)
        repeat(3) { // Before the first send, then between two attempts.
            clock.wall -= 1_000; clock.mono += 5_000
            assertEquals(original.bodyJson, q.prepareForSend(original.idempotencyKey, clock.wall)?.bodyJson)
        }
        val reopened = OfflineQueue(tmp.root, { key }, "age", retryClock = clock)
        clock.wall -= 1_000
        assertEquals(original.bodyJson, reopened.prepareForSend(original.idempotencyKey, clock.wall)?.bodyJson)
        assertTrue(reopened.snapshot().single().willReplay)
        // Many small steps back never add up to more than the one day allowed.
        clock.wall -= 86_400_000
        assertNull(reopened.prepareForSend(original.idempotencyKey, clock.wall))
        assertEquals("clock", reopened.snapshot().single().retryBlockedReason)
    }

    /** TWIN: iOS testTheSameKeyTakesOnlyTheExactSameBody, same vectors. */
    @Test fun theSameKeyTakesOnlyTheExactSameBody() = runBlocking {
        for ((first, second, same) in listOf(
            Triple("""{"value":1}""", """{"value":1}""", true),
            Triple("""{"value":1}""", """{"value":1.0}""", false),
            Triple("""{"value":true}""", """{"value":1}""", false),
            Triple("{\"text\":\"\u00e9\"}", "{\"text\":\"e\u0301\"}", false),
        )) {
            val q = OfflineQueue(tmp.newFolder(), { key }, "u1")
            q.enqueue(entry(1).copy(bodyJson = first))
            val accepted = runCatching { q.enqueue(entry(1).copy(bodyJson = second)) }.isSuccess
            assertEquals("$first then $second", same, accepted)
            assertEquals(first, q.snapshot().single().bodyJson)
        }
    }

    @Test fun retryUsesMonotonicAgeAndRejectsDiscontinuity() = runBlocking {
        for (elapsed in listOf(358L * 86_400_000, -1L)) {
            val clock = MutableRetryClock()
            val q = OfflineQueue(tmp.newFolder(), { key }, "age", retryClock = clock)
            val original = entry(1).copy(capturedAtEpochMs = clock.wall)
            q.enqueue(original)
            q.prepareForSend(original.idempotencyKey, clock.wall)
            clock.wall += 3_600_000
            clock.mono += elapsed
            assertNull(q.prepareForSend(original.idempotencyKey, clock.wall))
            assertEquals(if (elapsed < 0) "clock" else "expired", q.snapshot().single().retryBlockedReason)
        }
    }

    @Test fun firstDispatchCountsTimeWaitingSinceEnqueueOrOpen() = runBlocking {
        for (state in listOf("live", "reopen", "refusal")) {
            val clock = MutableRetryClock()
            val root = tmp.newFolder()
            val original = entry(1).copy(capturedAtEpochMs = clock.wall)
            val initial = OfflineQueue(root, { key }, "age", retryClock = clock)
            initial.enqueue(original)
            if (state == "refusal") initial.setFailure(original.idempotencyKey, 422)
            val q = if (state != "live") OfflineQueue(root, { key }, "age", retryClock = clock) else initial
            q.snapshot() // observe capture before waiting for the first sender lease
            if (state == "refusal") q.enqueue(original)
            clock.wall += 3_600_000; clock.mono += 358L * 86_400_000
            assertNull(q.prepareForSend(original.idempotencyKey, clock.wall))
            assertEquals("expired", q.snapshot().single().retryBlockedReason)
        }
    }

    @Test fun acknowledgedCaptureCannotBecomeExpiredPendingWork() = runBlocking {
        val clock = MutableRetryClock()
        val q = OfflineQueue(tmp.root, { key }, "age", retryClock = clock)
        val original = entry(1).copy(capturedAtEpochMs = clock.wall - 358L * 86_400_000)
        q.enqueue(original); q.acknowledge(original.idempotencyKey, "saved-reading")
        assertNull(q.prepareForSend(original.idempotencyKey, clock.wall))
        q.enqueue(original.copy(capturedAtEpochMs = clock.wall))
        val ack = q.projectionSnapshot().single()
        assertEquals("saved-reading", ack.confirmedId); assertNull(ack.retryBlockedReason)
        assertEquals(false, ack.willReplay)
        clock.wall += 30L * 86_400_000
        assertTrue(q.projectionSnapshot().isEmpty())
    }

    @Test fun failedParkingPersistCannotAuthorizeASendOrLoseTheOriginal() = runBlocking {
        val clock = MutableRetryClock()
        val q = OfflineQueue(tmp.root, { key }, "age", retryClock = clock)
        val original = entry(1).copy(capturedAtEpochMs = clock.wall)
        q.enqueue(original)
        q.dataKey.onUse = { error("seal unavailable") }
        var sends = 0
        try { q.prepareForSend(original.idempotencyKey, clock.wall + 358L * 86_400_000)?.let { sends++ }; org.junit.Assert.fail("persist must fail") }
        catch (_: IllegalStateException) { }
        finally { q.dataKey.onUse = null }
        assertEquals(0, sends)
        assertEquals(original, OfflineQueue(tmp.root, { key }, "age", retryClock = clock).snapshot().single())
    }

    @Test fun aReplacementTakesTheUnsentEntrysPlaceInOneWrite() = runBlocking {
        val q = queue()
        listOf(1, 2, 3).forEach { q.enqueue(entry(it)) }
        val newer = entry(4)
        q.enqueueNow(newer, replaces = entry(2).idempotencyKey)
        assertEquals(listOf(entry(1), newer, entry(3)), q.snapshot())
        assertEquals(listOf(entry(1), newer, entry(3)), queue().snapshot())
        q.enqueueNow(newer, replaces = entry(2).idempotencyKey)
        assertEquals("the same save again changes nothing", 3, q.size())
    }

    @Test fun onlyAnEntryThatStillWaitsIsReplaced() = runBlocking {
        val q = queue()
        q.enqueue(entry(1)); q.enqueue(entry(2, "journal_entry"))
        q.setFailure(entry(1).idempotencyKey, 422, "{}")
        q.acknowledge(entry(2).idempotencyKey, "sent")
        val before = queue().projectionSnapshot()
        for (gone in listOf(entry(1).idempotencyKey, entry(2).idempotencyKey, "never-queued")) {
            assertTrue(runCatching { q.enqueueNow(entry(3), replaces = gone) }.exceptionOrNull() is com.dossiermd.data.offline.UnsentEntryGone)
        }
        assertEquals(before, queue().projectionSnapshot())
    }

    /** A dose is on disk from the tick, but nothing sends or shows it while Undo is open. */
    @Test fun aHeldDoseIsOnDiskButNeitherSentNorShown() = runBlocking {
        val clock = MutableRetryClock()
        val q = OfflineQueue(tmp.root, { key }, "held", retryClock = clock)
        val doses = listOf(entry(1, "supplement_intake"), entry(2, "supplement_intake"))
        q.holdNow(doses)
        assertNull(q.peek())
        assertNull(q.prepareForSend(doses[0].idempotencyKey, clock.wall))
        assertTrue(q.snapshot().isEmpty()); assertTrue(q.projectionSnapshot().isEmpty()); assertEquals(0, q.size())
        assertTrue(q.openedProjection().orEmpty().isEmpty())
        assertEquals("sign-out still counts them", doses, (q.open() as com.dossiermd.data.offline.QueueOpen.Entries).entries)
        q.forget()
        assertNull("a lock does not close the window", q.peek())
        // The process died inside the window: nothing is held in the next one, and the drain sends it.
        val reopened = OfflineQueue(tmp.root, { key }, "held", retryClock = clock)
        assertEquals(doses, reopened.snapshot())
        assertEquals(doses[0], reopened.peek())
    }

    @Test fun savingAHeldDoseForGoodReleasesIt() = runBlocking {
        val clock = MutableRetryClock()
        val q = OfflineQueue(tmp.root, { key }, "held", retryClock = clock)
        val dose = entry(1, "supplement_intake").copy(capturedAtEpochMs = clock.wall)
        q.holdNow(listOf(dose)); q.enqueue(dose)
        assertEquals(dose, q.peek())
        assertEquals(listOf(dose), q.openedProjection())
        assertEquals(dose.bodyJson, q.prepareForSend(dose.idempotencyKey, clock.wall)?.bodyJson)
        assertFalse("too late to undo", q.discardHeld(setOf(dose.idempotencyKey)))
        q.holdNow(listOf(dose))
        assertEquals("a late tick never holds a saved dose", dose.idempotencyKey, q.peek()?.idempotencyKey)
        assertEquals(1, q.size())
    }

    @Test fun undoingAHeldDoseLeavesNothingOnDisk() = runBlocking {
        val q = queue()
        val dose = entry(1, "supplement_intake")
        q.enqueue(entry(2)); q.holdNow(listOf(dose))
        assertTrue(q.discardHeld(setOf(dose.idempotencyKey)))
        assertEquals(listOf(entry(2)), q.snapshot())
        assertEquals(listOf(entry(2)), queue().snapshot())
    }

    @Test fun aHoldNobodyEndedLapsesByItself() = runBlocking {
        val clock = MutableRetryClock()
        val q = OfflineQueue(tmp.root, { key }, "held", retryClock = clock)
        val dose = entry(1, "supplement_intake")
        q.holdNow(listOf(dose))
        clock.mono += 59_999
        assertNull(q.peek())
        clock.mono += 1
        assertEquals(dose, q.peek())
        assertFalse(q.discardHeld(setOf(dose.idempotencyKey)))
    }

    @Test fun aFailedHoldOrUndoNeverLeavesTheDoseSendable() = runBlocking {
        val q = queue()
        val dose = entry(1, "supplement_intake")
        q.enqueue(entry(3)); q.holdNow(listOf(entry(2, "supplement_intake")))
        q.dataKey.onUse = { error("seal unavailable") }
        assertTrue(runCatching { q.holdNow(listOf(dose)) }.isFailure)
        assertFalse("the person is told it may still be saved", q.discardHeld(setOf(entry(2).idempotencyKey)))
        q.dataKey.onUse = null
        assertEquals(listOf(entry(3)), q.snapshot())
        q.enqueue(dose)
        assertEquals("the next save drops the undone dose from the file", listOf(entry(3), dose), queue().snapshot())
    }

    @Test fun legacyAgeDecodingKeepsEveryEncryptedCapture() = runBlocking {
        val clock = MutableRetryClock()
        for (age in listOf(null, "null", "\"bad\"", "1.5", "9223372036854775808", "1792152000000")) {
            val root = tmp.newFolder()
            val raw = """[{"idempotencyKey":"legacy-age-key","kind":"measurement","familyId":"family-1","pathSuffix":"measurements","bodyJson":"{}"${age?.let { ",\"capturedAtEpochMs\":$it" } ?: ""}}]"""
            val file = File(root, "age/queue.bin").also { it.parentFile.mkdirs() }
            file.writeBytes(com.dossiermd.data.offline.VaultCodec.sealWith(com.dossiermd.data.offline.VaultCodec.KEYSTORE_VERSION, key, raw.toByteArray(), com.dossiermd.data.offline.VaultCodec.aad("age", "", "queue")))
            val q = OfflineQueue(root, { key }, "age", retryClock = clock)
            assertEquals(1, q.snapshot().size)
            val prepared = q.prepareForSend("legacy-age-key", clock.wall)
            if (age == "1792152000000") assertTrue(prepared != null)
            else { assertNull(prepared); assertEquals("clock", q.snapshot().single().retryBlockedReason) }
        }
    }

    @Test fun anExtractedReadingKeepsItsDocumentRouteAcrossRestartWithoutChangingTheReplayBody() = runBlocking {
        val captured = entry(1).copy(sourceDocumentId = "document-1")
        queue().enqueue(captured)
        queue().setFailure(captured.idempotencyKey, 422, "correct the unit")
        val reopened = queue().snapshot().single()
        assertEquals("document-1", reopened.sourceDocumentId)
        assertEquals(captured.bodyJson, reopened.bodyJson)
        assertEquals(false, reopened.willReplay)
        assertEquals("correct the unit", reopened.failureBody)
    }

    @Test fun aKnownRefusalStaysParkedInMemoryWhileItsReceiptCannotBeSealed() = runBlocking {
        val q = queue()
        q.enqueue(entry(1))
        q.dataKey.onUse = { error("Device key temporarily unavailable") }
        try {
            try { q.setFailure(entry(1).idempotencyKey, 422, "reason"); org.junit.Assert.fail("fixture must fail sealing") }
            catch (_: IllegalStateException) { }
            assertNull(q.peek())
            assertEquals(false, q.snapshot().single().willReplay)
            assertEquals(entry(1).bodyJson, q.snapshot().single().bodyJson)
            assertEquals("reason", q.openedProjection()!!.single().failureBody)
        } finally { q.dataKey.onUse = null }
        q.setFailure(entry(1).idempotencyKey, 422, "reason")
        assertEquals(422, queue().snapshot().single().failureStatus)
        assertNull(queue().peek())
    }

    @Test fun aColdCaptureInventoryIsUnknownUntilTheQueueHasOpened() = runBlocking {
        queue().enqueue(entry(1))
        val reopened = queue()
        val read = com.dossiermd.ui.captureRead(reopened, null)
        val model = com.dossiermd.data.offline.PendingProjection<Int>()
        assertNull(model.baseline(listOf(250), !read.ready))
        reopened.projectionSnapshot()
        assertTrue(com.dossiermd.ui.captureRead(reopened, null).ready)
    }

    @Test fun aRenderDoesNotWaitForAnUnopenedQueueToDecrypt(): Unit = runBlocking {
        val gate = java.util.concurrent.CountDownLatch(1)
        val opening = java.util.concurrent.CountDownLatch(1)
        val stall = java.util.concurrent.atomic.AtomicBoolean(false)
        val q = OfflineQueue(tmp.root, {
            if (stall.get()) { opening.countDown(); gate.await() }
            key
        }, "user-1")
        q.enqueue(entry(1)); q.forget(); stall.set(true)
        val pool = java.util.concurrent.Executors.newFixedThreadPool(2)
        try {
            val loading = pool.submit<List<OfflineQueue.PendingWrite>> { runBlocking { q.projectionSnapshot() } }
            assertTrue(opening.await(3, java.util.concurrent.TimeUnit.SECONDS))
            val render = pool.submit<List<OfflineQueue.PendingWrite>?> { q.openedProjection() }
            assertNull(render.get(1, java.util.concurrent.TimeUnit.SECONDS))
            gate.countDown(); loading.get(3, java.util.concurrent.TimeUnit.SECONDS)
        } finally { gate.countDown(); pool.shutdownNow() }
    }

    @Test fun aGetBeforeTheCaptureObserverCannotCountItsWaterTwice() = runBlocking {
        val q = queue()
        val model = com.dossiermd.data.offline.PendingProjection<com.dossiermd.data.MeasurementOut>()
        val saved = com.dossiermd.data.MeasurementOut("before", "member", "other", "ml", "2026-10-08T08:00:00Z", 250.0, custom_metric = "hydration")
        model.baseline(listOf(saved), false)
        val capture = entry(1).copy(bodyJson = """{"member_id":"member","metric_type":"other","custom_metric":"hydration","unit":"ml","value":250,"measured_at":"2026-10-08T08:00:00Z"}""")
        // The mounted observer has not processed the durable enqueue yet.
        val observed = emptyList<OfflineQueue.PendingWrite>()
        q.enqueue(capture)
        val current = q.openedProjection() ?: observed
        val baseline = model.baseline(listOf(saved, saved.copy(id = "server-capture")), current.any { it.willReplay })
        val laterObserved = q.projectionSnapshot()
        val rows = com.dossiermd.data.offline.projectHydration(baseline.orEmpty(), model.update(laterObserved, baseline.orEmpty().map { it.id }.toSet()), "family-1", "member", "2026-10-08")
        assertEquals(500.0, rows.sumOf { it.value }, 0.001)
        q.forget()
        assertNull(q.openedProjection()) // never reopens crypto/files on the UI thread
    }

    @Test fun aServerConfirmedKindWithNoSavedCopyHandsOffWithoutAnUnboundedDurableReceipt() = runBlocking {
        val q = queue()
        val workout = entry(1, "workout")
        q.enqueue(workout)
        q.acknowledge(workout.idempotencyKey, "server-workout")
        assertEquals("server-workout", q.projectionSnapshot().single().confirmedId)
        assertTrue(queue().projectionSnapshot().isEmpty())
    }

    // TWIN: iOS OfflineQueueTests.testConfirmedFoodStaysUntilTheSavedDiaryAnswersForIt.
    @Test fun confirmedFoodStaysUntilTheSavedDiaryAnswersForIt() = runBlocking {
        val clock = MutableRetryClock()
        val q = OfflineQueue(tmp.root, { key }, "food", retryClock = clock)
        val held = entry(1, "food_entry")
        val deleted = entry(2, "meal_preset_log")
        listOf(held, deleted).forEach { q.enqueue(it); q.acknowledge(it.idempotencyKey, "server-${it.kind}") }
        val acknowledged = q.projectionSnapshot().first().acknowledgedAtEpochMs!!
        fun diary(sentAt: Long, ids: List<String>) = """{"rows":[${ids.joinToString { """{"id":"$it","member_id":"m1","logged_on":"2026-08-30","meal":"lunch","name":"Soup","nutrients":{"calories":100}}""" }}],"start":"2026-08-01","end":"2026-08-31","fetched_at":$sentAt}"""
        suspend fun read(json: String) = listOf("food_entry", "meal_preset_log").forEach { q.reconcileSnapshot(it, "family-1", json) }

        // An unreadable copy, and a read already on the wire when the server confirmed, settle nothing.
        read("[]")
        read(diary(acknowledged - 1, emptyList()))
        assertEquals(2, OfflineQueue(tmp.root, { key }, "food", retryClock = clock).projectionSnapshot().size)
        // The row is in the copy: only that capture is done.
        read(diary(acknowledged - 1, listOf("server-food_entry")))
        assertEquals(listOf("meal_preset_log"), OfflineQueue(tmp.root, { key }, "food", retryClock = clock).projectionSnapshot().map { it.kind })
        // A read sent after the confirmation, without the row: it was deleted since.
        read(diary(acknowledged + 1, emptyList()))
        assertTrue(OfflineQueue(tmp.root, { key }, "food", retryClock = clock).projectionSnapshot().isEmpty())
    }

    @Test fun aVaultedNonProjectedConfirmationSurvivesRestartUntilDurableHandoff() = runBlocking {
        val q = queue()
        val episode = entry(1, "episode")
        q.enqueue(episode)
        q.acknowledge(episode.idempotencyKey, "server-episode")
        assertTrue(q.snapshot().isEmpty()) // acknowledged entries are hidden from the pending inventory
        assertEquals("server-episode", q.projectionSnapshot().single().confirmedId)
        assertEquals("server-episode", queue().projectionSnapshot().single().confirmedId)
    }


    @Test fun acknowledgedVaultedKindsRemainVisibleAfterFailedRefreshAndRestart() = runBlocking {
        val q = queue()
        val kinds = listOf("journal_entry", "newborn_log", "dose", "episode", "checkin", "stand_test", "cycle_log", "pregnancy_log")
        kinds.forEachIndexed { i, kind -> q.enqueue(entry(i, kind)); q.acknowledge(entry(i, kind).idempotencyKey, "server-$kind") }
        // A follow-up GET failed: no dataset was published. Reopening must keep the content.
        val reopened = queue()
        assertEquals(kinds.toSet(), reopened.projectionSnapshot().map { it.kind }.toSet())
        assertTrue(reopened.projectionSnapshot().none { it.willReplay })
        assertEquals(kinds.mapIndexed { i, kind -> entry(i, kind).bodyJson }, reopened.projectionSnapshot().map { it.bodyJson })
    }


    @Test fun anOutOfWindowIntakeAcknowledgementHasABoundedDiskLifetime() = runBlocking {
        val old = entry(1, "supplement_intake").copy(
            bodyJson = """{"taken_on":"${java.time.LocalDate.now().minusDays(90)}","source":"manual"}""",
            capturedAtEpochMs = System.currentTimeMillis() - 31L * 86_400_000, confirmedId = "server-old-intake")
        queue().enqueue(old) // persisted legacy ACK: never present in a 30-day snapshot
        assertTrue(queue().projectionSnapshot().isEmpty())
        assertTrue(queue().projectionSnapshot().isEmpty()) // durable across another restart
    }

    @Test fun aDownsampledMeasurementAcknowledgementHasABoundedDiskLifetime() = runBlocking {
        val q = queue()
        q.enqueue(entry(1).copy(capturedAtEpochMs = System.currentTimeMillis() - 31L * 86_400_000, confirmedId = "omitted-by-sampling"))
        q.reconcile("measurement", "family-1", setOf("different-sampled-id"))
        assertTrue(queue().projectionSnapshot().isEmpty())
    }

    @Test fun retirementNeverDropsOldUnsentOrRefusedCapturesAndAckStartsANewHandoffWindow() = runBlocking {
        val q = queue()
        val old = System.currentTimeMillis() - 90L * 86_400_000
        q.enqueue(entry(1).copy(capturedAtEpochMs = old))
        q.enqueue(entry(2).copy(capturedAtEpochMs = old, failureStatus = 422))
        q.enqueue(entry(3).copy(capturedAtEpochMs = old))
        q.acknowledge(entry(3).idempotencyKey, "just-accepted")
        val reopened = queue().projectionSnapshot()
        assertEquals(3, reopened.size)
        assertEquals("just-accepted", reopened.last().confirmedId)
    }

    @Test fun confirmedCaptureSurvivesRestartUntilVaultHandoffAndDoesNotReplay() = runBlocking {
        val q = queue()
        q.enqueue(entry(1))
        q.acknowledge(entry(1).idempotencyKey, "server-1")
        val reopened = queue()
        assertNull(reopened.peek())
        assertEquals(0, reopened.size())
        assertEquals("server-1", reopened.projectionSnapshot().single().confirmedId)
        reopened.reconcile("measurement", "family-1", emptySet())
        assertEquals(1, reopened.projectionSnapshot().size)
        assertTrue(reopened.awaitingHistory(entry(1).idempotencyKey))
        reopened.reconcile("measurement", "family-1", setOf("server-1"))
        assertFalse(reopened.awaitingHistory(entry(1).idempotencyKey))
        assertTrue(queue().projectionSnapshot().isEmpty()) // the vault now owns the row
        assertEquals("server-1", reopened.projectionSnapshot().single().confirmedId) // conflated observer can still reconcile
        reopened.invalidate()
        assertTrue(reopened.projectionSnapshot().isEmpty())
    }

    @Test
    fun failedPersistDoesNotPublishPhantomWrite() = runBlocking {
        val blocked = File(tmp.root, "blocked").apply { writeText("not a directory") }
        val q = OfflineQueue(blocked, { key }, "user-1")
        assertTrue(runCatching { q.enqueue(entry(1, "workout")) }.isFailure)
        assertEquals(emptyList<OfflineQueue.PendingWrite>(), q.snapshot())
        assertEquals(0L, q.revision.value)
    }

    @Test
    fun crashAfterEnqueueCanResumeSameKeyWithoutAnotherWrite() = runBlocking {
        val captured = entry(1, "workout").copy(pathSuffix = "workout-sessions", bodyJson =
            """{"member_id":"m1","performed_on":"2026-09-18","started_at":"2026-09-18T08:00:00Z","ended_at":"2026-09-18T08:30:00Z","exercises":[{"name":"Squat","sets":[{"reps":8,"weight":40}]}]}""")
        queue().enqueue(captured)
        val reopened = queue()
        reopened.enqueue(captured)
        assertEquals(listOf(captured), reopened.snapshot())
        assertEquals(listOf(captured), queue().snapshot())
    }

    @Test
    fun savingARefusedEntryAgainPutsItBackInLineSoTheOfflineReceiptIsTrue() = runBlocking {
        // The workout editor keeps ONE submissionKey for the life of a capture, so "fix it and
        // save again" lands back on the entry already in the queue. `enqueue` used to be a pure
        // no-op there, leaving `failureStatus` set — and `peek` skips a failed entry, so the
        // write the UI had just promised ("it will send when you're back online") was never sent
        // on any drain, ever, and the row stayed "Needs review" for good.
        val q = queue()
        q.enqueue(entry(1, "workout"))
        q.setFailure("key-1-aaaaaaaa", 422)
        assertNull("a refused entry is skipped by the drain", q.peek())
        val refusedRevision = q.revision.value

        q.enqueue(entry(1, "workout"))

        assertEquals(entry(1, "workout"), q.peek())
        assertEquals(1, q.size()) // re-armed, never duplicated
        // Persisted, not merely cleared in memory: a restart must not resurrect the refusal.
        assertNull(queue().snapshot().single().failureStatus)
        assertTrue(refusedRevision < q.revision.value) // mounted views re-read the row
        // The capture stamp is provenance and stays put — this is the same captured write.
        assertEquals(1_001L, q.snapshot().single().capturedAtEpochMs)

        // Nothing left to change → no needless re-seal of the whole file.
        val settled = q.revision.value
        q.enqueue(entry(1, "workout"))
        assertEquals(settled, q.revision.value)
    }

    @Test
    fun wipedVaultRejectsStaleQueueWriterInsteadOfResurrectingPrivatePayload() = runBlocking {
        val vault = com.dossiermd.data.offline.OfflineVault(tmp.root) { key }
        val stale = vault.queue("user-1")
        stale.enqueue(entry(1, "workout"))
        vault.wipeAll()
        assertTrue(runCatching { stale.enqueue(entry(2, "workout")) }.isFailure)
        assertEquals(emptyList<OfflineQueue.PendingWrite>(), queue().snapshot())
    }

    @Test
    fun snapshotDoesNotConsumeOrShareMutableQueueAndSignalsDurableChanges() = runBlocking {
        val q = queue()
        q.enqueue(entry(1))
        val snapshot = q.snapshot()
        assertEquals(1L, q.revision.value)
        q.enqueue(entry(2))
        assertEquals(listOf(entry(1)), snapshot)
        assertEquals(listOf(entry(1), entry(2)), q.snapshot())
        assertEquals(2, queue().snapshot().size)
        q.removeFirst()
        assertEquals(3L, q.revision.value)
        assertEquals(listOf(entry(2)), q.snapshot())
    }

    @Test
    fun fifoOrder() = runBlocking {
        val q = queue()
        assertEquals(0, q.size())
        assertNull(q.peek())
        q.enqueue(entry(1))
        q.enqueue(entry(2))
        q.enqueue(entry(3))
        assertEquals(3, q.size())
        assertEquals("key-1-aaaaaaaa", q.peek()!!.idempotencyKey)
        assertEquals("key-1-aaaaaaaa", q.removeFirst()!!.idempotencyKey)
        assertEquals("key-2-aaaaaaaa", q.removeFirst()!!.idempotencyKey)
        assertEquals(1, q.size())
        assertEquals("key-3-aaaaaaaa", q.peek()!!.idempotencyKey)
    }

    @Test
    fun persistsAcrossReinstantiation() = runBlocking {
        val q1 = queue()
        q1.enqueue(entry(1))
        q1.enqueue(entry(2, kind = "supplement_intake"))
        // A fresh instance over the same dir + key (≈ app restart) reads the same FIFO,
        // entries intact — including the capture-time payload that must replay verbatim.
        val q2 = queue()
        assertEquals(2, q2.size())
        val first = q2.removeFirst()!!
        assertEquals("measurement", first.kind)
        assertEquals("""{"member_id":"m1","metric_type":"weight","value":1}""", first.bodyJson)
        assertEquals(1_001L, first.capturedAtEpochMs)
        val second = q2.removeFirst()!!
        assertEquals("supplements/s2/log", second.pathSuffix)
        // Fully drained → the file is gone, and a third instance sees an empty queue.
        assertEquals(0, queue().size())
        assertTrue(File(File(tmp.root, "user-1"), "queue.bin").exists().not())
    }

    @Test
    fun queuesAreUserScoped() = runBlocking {
        queue("user-1").enqueue(entry(1))
        assertEquals(0, queue("user-2").size())
        assertEquals(1, queue("user-1").size())
    }

    @Test
    fun tamperedQueueFileIsCannotOpenNeverEmpty() = runBlocking {
        val q = queue()
        q.enqueue(entry(1))
        val file = File(File(tmp.root, "user-1"), "queue.bin")
        file.writeBytes(file.readBytes().also { it[it.size - 1] = (it[it.size - 1] + 1).toByte() })
        // Fresh instance: GCM auth fails. That used to read as empty, and the next enqueue sealed a
        // new queue over the unsent entries (audit). It is "cannot open": kept, never counted as 0.
        val reopened = queue()
        assertEquals(com.dossiermd.data.offline.QueueOpen.CannotOpen(com.dossiermd.data.offline.QueueDamage.FILE), reopened.open())
        assertTrue(runCatching { reopened.size() }.exceptionOrNull() is com.dossiermd.data.offline.QueueCannotOpenException)
    }

    @Test
    fun putEntryRoundTripsItsMethodAndCreatesDefaultToPost() = runBlocking {
        // The journal upsert is a PUT, so the queue carries the method
        // and the replay worker dispatches on it. Every create leaves the default in place.
        val put = entry(1).copy(kind = "journal_entry", pathSuffix = "journal-entries", method = "PUT")
        queue().enqueue(put)
        queue().enqueue(entry(2))
        val reopened = queue().snapshot()
        assertEquals(put, reopened[0])
        assertEquals("PUT", reopened[0].method)
        assertEquals("POST", reopened[1].method)
    }

    @Test
    fun legacyEntryPersistedWithoutAMethodDecodesAsPost() = runBlocking {
        // A queue file written before `method` existed has no such key. Gson builds Kotlin data
        // classes without running their constructors, so the Kotlin default would NOT apply and a
        // replay would dispatch on null — the loader has to supply the field for old entries.
        val legacy = """[{"idempotencyKey":"key-1-aaaaaaaa","kind":"measurement","familyId":"family-1",""" +
            """"pathSuffix":"measurements","bodyJson":"{\"member_id\":\"m1\",\"value\":1}","capturedAtEpochMs":1001}]"""
        val file = File(File(tmp.root, "user-1"), "queue.bin")
        file.parentFile.mkdirs()
        // A file that predates `method` is v1, sealed directly under the device key.
        file.writeBytes(
            com.dossiermd.data.offline.VaultCodec.sealWith(
                com.dossiermd.data.offline.VaultCodec.KEYSTORE_VERSION,
                key,
                legacy.toByteArray(Charsets.UTF_8),
                com.dossiermd.data.offline.VaultCodec.aad("user-1", "", "queue"),
            ),
        )
        val loaded = queue().snapshot().single()
        assertEquals("POST", loaded.method)
        assertEquals("key-1-aaaaaaaa", loaded.idempotencyKey)
        assertEquals("""{"member_id":"m1","value":1}""", loaded.bodyJson)
        assertNull(loaded.failureStatus)
    }

    @Test
    fun concurrentEnqueueSmoke() = runBlocking {
        // One shared instance (as handed out by OfflineVault.queue): 32 concurrent enqueues
        // must all land, and the persisted file must reflect all of them.
        val q = queue()
        (1..32).map { n ->
            async(Dispatchers.Default) { q.enqueue(entry(n)) }
        }.awaitAll()
        assertEquals(32, q.size())
        assertEquals(32, queue().size()) // fresh instance re-reads the persisted file
        // Drain fully; every idempotency key is distinct (no lost/duplicated writes).
        val keys = mutableSetOf<String>()
        while (true) keys.add((q.removeFirst() ?: break).idempotencyKey)
        assertEquals(32, keys.size)
    }

    @Test
    fun forgetDropsTheDecryptedBodiesButKeepsTheQueueUsable() = runBlocking {
        // The app lock has to take the queue's plaintext with it: a queued body is a reading or a
        // dose the record does not hold yet. Forgetting is not invalidating — the file stays, and
        // the next call re-reads it under the device key.
        val q = queue()
        q.enqueue(entry(1))
        q.enqueue(entry(2))
        // A key provider that stops answering proves the entries were re-read rather than served
        // from a list that survived the lock.
        var mayDecrypt = true
        val locked = OfflineQueue(tmp.root, { check(mayDecrypt) { "decrypted while locked" }; key }, "user-1")
        assertEquals(2, locked.size()) // loaded once, under the key
        locked.forget()
        mayDecrypt = false
        runCatching { locked.size() }.let { assertTrue("a forgotten queue must re-read from disk", it.isFailure) }
        // ...and a failed open must not leave the queue presenting itself as empty.
        mayDecrypt = true
        assertEquals(2, locked.size())
        assertEquals(listOf("key-1-aaaaaaaa", "key-2-aaaaaaaa"), locked.snapshot().map { it.idempotencyKey })
    }

    @Test
    fun forgetCannotReviveAnInvalidatedQueue() = runBlocking {
        // invalidate() is the wipe/scope-change path: the queue has disowned its file and must not
        // be able to read it back, whatever else happens to the process afterwards.
        val q = queue()
        q.enqueue(entry(1))
        q.invalidate()
        q.forget()
        assertEquals(0, q.size())
        assertNull(q.peek())
    }
    @Test fun refusalDetailAndReminderIdentitySurviveRestartAndRetry() = runBlocking {
        val q = queue()
        val captured = entry(7, "dose").copy(pathSuffix = "doses", notificationId = "reminder-7")
        q.enqueue(captured)
        val detail = """{"detail":{"message":"Already logged","entry_id":"existing"}}"""
        q.setFailure(captured.idempotencyKey, 409, detail)
        val reopened = queue()
        val refused = reopened.snapshot().single()
        assertEquals(detail, refused.failureBody)
        assertEquals("reminder-7", refused.notificationId)
        assertTrue(!refused.willReplay)
        reopened.setFailure(captured.idempotencyKey, null)
        val retry = reopened.snapshot().single()
        assertNull(retry.failureBody)
        assertEquals("reminder-7", retry.notificationId)
        assertTrue(retry.willReplay)
    }

}
