package com.dossiermd

import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.offline.*
import com.dossiermd.ui.OfflineState
import java.io.IOException
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.Executors
import javax.crypto.spec.SecretKeySpec
import kotlin.time.Duration.Companion.seconds
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runTest
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class WorkoutSubmissionTest {
    @get:Rule val tmp = TemporaryFolder()
    private val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    private val clock = MutableRetryClock()
    private fun queue() = OfflineQueue(tmp.root, { key }, "u", retryClock = clock)
    private val entry = OfflineQueue.PendingWrite("stable-workout-key", "workout", "f", "workout-sessions",
        """{"member_id":"m","performed_on":"2026-09-18","started_at":"2026-09-18T08:00:00Z","ended_at":"2026-09-18T08:30:00Z","exercises":[{"name":"Squat","sets":[{"reps":8,"weight":40}]}]}""", 1_792_152_000_000L)

    @Test fun workout_waits_for_replay_lease_and_rechecks_age() = runBlocking {
        for (offset in listOf(0L, -1L)) {
            val q = OfflineQueue(tmp.newFolder(), { key }, "u", retryClock = clock)
            clock.wall = entry.capturedAtEpochMs
            q.sendMutex.lock()
            var sends = 0
            val waiting = async {
                captureWorkout(q, entry, true, { true }) { sent ->
                    sends++; assertEquals(entry.bodyJson, sent.bodyJson); assertEquals(entry.capturedAtEpochMs, sent.capturedAtEpochMs); 201
                }
            }
            kotlinx.coroutines.withTimeout(5000) { while (q.snapshot().isEmpty()) kotlinx.coroutines.delay(1) }
            assertEquals(0, sends)
            clock.wall += 358L * 86_400_000 + offset
            q.sendMutex.unlock()
            val outcome = waiting.await()
            assertEquals(if (offset == 0L) 0 else 1, sends)
            assertEquals(if (offset == 0L) QuickLogOutcome.SAVED_OFFLINE else QuickLogOutcome.SYNCED, outcome)
            if (offset == 0L) {
                val parked = q.snapshot().single()
                assertEquals("expired", parked.retryBlockedReason); assertEquals(entry.bodyJson, parked.bodyJson)
                assertEquals(entry.capturedAtEpochMs, parked.capturedAtEpochMs)
            }
        }
    }

    @Test fun workout_first_lease_wait_observes_monotonic_age_and_wall_rollback() = runBlocking {
        for (rollback in listOf(false, true)) {
            val fixed = MutableRetryClock()
            val q = OfflineQueue(tmp.newFolder(), { key }, "u", retryClock = fixed)
            q.sendMutex.lock()
            var sends = 0
            val waiting = async { captureWorkout(q, entry, true, { true }) { sends++; 201 } }
            kotlinx.coroutines.withTimeout(5000) { while (q.snapshot().isEmpty()) kotlinx.coroutines.delay(1) }
            fixed.wall += if (rollback) -2 * 86_400_000L else 3_600_000
            fixed.mono += 358L * 86_400_000
            q.sendMutex.unlock()
            assertEquals(QuickLogOutcome.SAVED_OFFLINE, waiting.await())
            assertEquals(0, sends)
            assertEquals(if (rollback) "clock" else "expired", q.snapshot().single().retryBlockedReason)
            assertTrue(q.sendMutex.tryLock()); q.sendMutex.unlock()
        }
    }

    @Test fun workout_rechecks_owner_after_waiting_for_lease() = runBlocking {
        val q = queue()
        q.sendMutex.lock()
        var current = true; var sends = 0
        val waiting = async { captureWorkout(q, entry, true, { current }) { sends++; 201 } }
        kotlinx.coroutines.withTimeout(5000) { while (q.snapshot().isEmpty()) kotlinx.coroutines.delay(1) }
        current = false; q.sendMutex.unlock()
        try { waiting.await(); fail("old owner must cancel") } catch (_: kotlinx.coroutines.CancellationException) { }
        assertEquals(0, sends)
        assertTrue(OfflineQueue(tmp.root, { key }, "replacement", retryClock = clock).snapshot().isEmpty())
        assertTrue(q.sendMutex.tryLock()); q.sendMutex.unlock()
    }

    @Test fun workout_sends_stored_capture_and_preserves_origin() = runBlocking {
        val q = queue(); var sends = 0
        captureWorkout(q, entry, true, { true }) { sent ->
            sends++; assertEquals(q.snapshot().single(), sent); throw IOException("response lost")
        }
        val original = q.snapshot().single()
        clock.wall += 1000
        val reopened = queue()
        assertEquals(QuickLogOutcome.SAVED_OFFLINE, captureWorkout(reopened, entry.copy(capturedAtEpochMs = clock.wall), true, { true }) { sends++; 201 })
        try { captureWorkout(reopened, entry.copy(bodyJson = "{}"), true, { true }) { sends++; 201 }; fail("body mismatch") }
        catch (_: IllegalArgumentException) { }
        assertEquals(1, sends)
        val replay = reopened.prepareForSend(entry.idempotencyKey, clock.wall)!!
        assertEquals(original.bodyJson, replay.bodyJson); assertEquals(original.idempotencyKey, replay.idempotencyKey)
        assertEquals(original.capturedAtEpochMs, replay.capturedAtEpochMs)
    }

    @Test fun workout_refused_by_the_app_lock_waits_and_is_not_an_outage() = runBlocking {
        com.dossiermd.ui.OfflineState.markOnline()
        val q = queue()
        val outcome = captureWorkout(q, entry, true, { true }) { throw com.dossiermd.data.offline.AppLockedException() }
        assertEquals(QuickLogOutcome.SAVED_OFFLINE, outcome)
        assertTrue(q.snapshot().single().willReplay)
        assertEquals(false, com.dossiermd.ui.OfflineState.offline)
    }

    @Test fun workout_clock_or_parking_io_failure_never_dispatches() = runBlocking {
        for (capture in listOf(0L, clock.wall + 2 * 86_400_000L)) {
            val q = OfflineQueue(tmp.newFolder(), { key }, "u", retryClock = clock)
            var sends = 0
            val result = captureWorkout(q, entry.copy(capturedAtEpochMs = capture), true, { true }) { sends++; 201 }
            assertEquals(QuickLogOutcome.SAVED_OFFLINE, result); assertEquals(0, sends)
            assertEquals("clock", q.snapshot().single().retryBlockedReason)
        }
        val q = queue()
        q.sendMutex.lock()
        var sends = 0
        val waiting = async { runCatching { captureWorkout(q, entry, true, { true }) { sends++; 201 } } }
        kotlinx.coroutines.withTimeout(5000) { while (q.snapshot().isEmpty()) kotlinx.coroutines.delay(1) }
        clock.wall += 358L * 86_400_000
        q.dataKey.onUse = { throw IOException("seal unavailable") }
        q.sendMutex.unlock()
        assertTrue(waiting.await().exceptionOrNull() is IOException)
        q.dataKey.onUse = null
        assertEquals(0, sends); assertFalse(OfflineState.offline)
        assertEquals(entry.bodyJson, queue().snapshot().single().bodyJson)
        assertTrue(q.sendMutex.tryLock()); q.sendMutex.unlock()
    }

    // A capture that could not reach DossierMD marks the process-wide offline flag.
    @Before fun startOnline() = OfflineState.markOnline()
    @After fun resetOnline() = OfflineState.markOnline()

    /**
     * The workout send is bounded like a quick-log attempt. It used to run
     * bare on the unwrapped client, so on a network that associates but never routes the "Workout
     * complete" dialog — whose dismiss, Done and "Keep editing" are all dead while it saves — sat
     * through the socket timeouts, and nothing marked the app offline, so the next save on the same
     * dead network paid them again. The capture is durable before the send, so giving up loses
     * nothing: the replay carries the same key.
     *
     * Virtual time is safe here: the capture's only hop to `Dispatchers.IO` finishes before the
     * deadline's timer exists, so there is no timer for the virtual clock to jump while real work
     * runs. The runTest timeout turns the old behaviour — a stall with no end — into a failure.
     */
    @Test fun aStalledSendIsCapturedAtTheWriteDeadlineAndMarksOffline() = runTest(timeout = 15.seconds) {
        val outcome = captureWorkout(queue(), entry, true, { true }) { awaitCancellation() }

        assertEquals(QuickLogOutcome.SAVED_OFFLINE, outcome)
        assertEquals("the send is abandoned at the write deadline", OfflinePolicy.WRITE_DEADLINE_MS, currentTime)
        assertEquals(entry.copy(lastObservedAtEpochMs = clock.wall), queue().snapshot().single())
        assertTrue("a timed-out workout marks the app known-offline", OfflineState.offline)
    }

    /** A 5xx is DossierMD not answering, the same as a dropped connection: the capture stays queued
     *  and the app goes known-offline, as a quick-log does, so the next save does not pay for the
     *  same outage again. */
    @Test fun aServerErrorIsSavedOnTheDeviceAndMarksOffline() = runBlocking {
        val outcome = captureWorkout(queue(), entry, true, { true }) { 503 }

        assertEquals(QuickLogOutcome.SAVED_OFFLINE, outcome)
        assertEquals(entry.copy(lastObservedAtEpochMs = clock.wall), queue().snapshot().single())
        assertTrue("a server outage marks the app known-offline", OfflineState.offline)
    }

    /**
     * [OfflinePolicy.WRITE_DEADLINE_MS] is sized for a tiny quick-log POST. A two-hour run's GPS route
     * is hundreds of KB, and on a slow but WORKING uplink it was abandoned at 6 s — saved on the device
     * and the whole app flipped offline after every long run. A body that large gets the budget every
     * other user-blocking write gets.
     */
    @Test fun aWorkoutCarryingARouteGetsTheLongerFormWriteDeadline() = runTest(timeout = 30.seconds) {
        val points = (1..1_500).joinToString(",") { """{"lat":51.5007,"lng":-0.1246,"ele":12.0,"t":${1_789_000_000 + it}}""" }
        val routed = entry.copy(
            idempotencyKey = "routed-workout-key",
            bodyJson = """{"member_id":"m","performed_on":"2026-09-18","activity_type":"run","route":[$points]}""",
        )

        val outcome = captureWorkout(queue(), routed, true, { true }) { kotlinx.coroutines.delay(8_000); 201 }

        assertEquals("a route still sending at 8 s must be allowed to finish", QuickLogOutcome.SYNCED, outcome)
        assertEquals(8_000L, currentTime)
        assertFalse(OfflineState.offline)
    }

    /**
     * Every queue call in the capture opens or re-seals the WHOLE queue file with AES-GCM and
     * fsyncs it, and both callers run on the Compose main dispatcher — online too, where one save
     * opens the file, seals it with the workout and re-seals it without.
     * A named single thread stands in for Main; the queue asks for its key on the thread doing the
     * crypto, so that is where the proof is taken.
     */
    @Test fun theCaptureNeverTouchesTheQueueFileOnTheCallersThread() {
        runBlocking { queue().enqueue(entry.copy(idempotencyKey = "earlier-capture")) }
        // Identity, not name: coroutine debug mode renames a thread while a coroutine runs on it.
        val keyThreads = CopyOnWriteArrayList<Thread>()
        // The blob crypto runs on the vault data key, so that is where the thread is recorded.
        val recording = OfflineQueue(tmp.root, { key }, "u", retryClock = clock).also { it.dataKey.onUse = { keyThreads += Thread.currentThread() } }
        lateinit var callerThread: Thread
        val caller = Executors.newSingleThreadExecutor { Thread(it, "caller-main").also { t -> callerThread = t } }
            .asCoroutineDispatcher()

        val outcome = caller.use { runBlocking(it) { captureWorkout(recording, entry, true, { true }) { 201 } } }

        val names = keyThreads.map { it.name }
        assertEquals(QuickLogOutcome.SYNCED, outcome)
        assertEquals("opened, captured, age checked, removed: $names", 4, keyThreads.size)
        assertTrue("queue crypto ran on the caller's thread: $names", keyThreads.none { it === callerThread })
        assertEquals(listOf("earlier-capture"), runBlocking { queue().snapshot() }.map { it.idempotencyKey })
    }

    @Test fun responseLossRetainsExactEncryptedCaptureAndRestartReusesIt() = runBlocking {
        val q = queue()
        val outcome = captureWorkout(q, entry, true, { true }) { sent ->
            assertEquals(entry.copy(lastObservedAtEpochMs = clock.wall), queue().snapshot().single()) // durable BEFORE first POST
            assertEquals(entry.copy(lastObservedAtEpochMs = clock.wall), sent)
            throw IOException("response lost")
        }
        assertEquals(QuickLogOutcome.SAVED_OFFLINE, outcome)
        val reopened = queue()
        assertEquals(entry.copy(lastObservedAtEpochMs = clock.wall), reopened.snapshot().single())
        var repeatedPosts = 0
        captureWorkout(reopened, entry.copy(capturedAtEpochMs = 5678), true, { true }) { repeatedPosts++; 201 }
        assertEquals(0, repeatedPosts) // crash before clearing draft is already captured
        assertEquals(entry.copy(lastObservedAtEpochMs = clock.wall), reopened.snapshot().single())
    }
    @Test fun receiptOnlySuccessRemovesCapture() = runBlocking {
        assertEquals(QuickLogOutcome.SYNCED, captureWorkout(queue(), entry, true, { true }) { 201 })
        assertTrue(queue().snapshot().isEmpty())
    }
    @Test fun initialRejectionLeavesNoQueuedWrite() = runBlocking {
        val result = runCatching { captureWorkout(queue(), entry, true, { true }) { 422 } }
        assertTrue(result.exceptionOrNull() is WorkoutRejected)
        assertTrue(queue().snapshot().isEmpty())
    }
    /**
     * A 401 is "this session", never "this body" — the replay rule below. It sat inside the 4xx
     * branch, so a workout whose session DossierMD refused after the refresh was deleted from the
     * queue (the only copy) and reported as a refused workout. Twin of iOS
     * `WorkoutSubmissionTests.testA401AfterAFailedRefreshKeepsTheWorkoutQueued`.
     */
    @Test fun a401AfterTheRefreshKeepsTheWorkoutQueued() = runBlocking {
        val outcome = captureWorkout(queue(), entry, true, { true }) { 401 }

        assertEquals(QuickLogOutcome.SAVED_OFFLINE, outcome)
        val kept = queue().snapshot().single()
        assertEquals(entry.copy(lastObservedAtEpochMs = clock.wall), kept)
        assertNull("a 401 must leave the capture live for the drain", kept.failureStatus)
    }
    @Test fun replayRejectionRetainsPayloadSkipsFailedAndCanRetry() = runBlocking {
        for (status in listOf(422, 403)) {
            val q = queue(); q.enqueue(entry)
            val next = entry.copy(idempotencyKey = "next-workout-key")
            q.enqueue(next)
            applyReplayResponse(q, entry, status)
            assertEquals(entry.bodyJson, queue().snapshot().first().bodyJson)
            assertEquals(status, queue().snapshot().first().failureStatus)
            assertEquals(next, q.peek())
            applyReplayResponse(q, next, 201)
            assertNull(q.peek())
            q.setFailure(entry.idempotencyKey, null)
            assertEquals(entry, q.peek())
            q.remove(entry.idempotencyKey)
        }
    }
    @Test fun replayRejectionRetainsEveryKindNotJustWorkouts() = runBlocking {
        // Regression: `applyReplayResponse` deleted a rejected entry for every kind except
        // "workout", and the queue is the only copy — the capture path told the user "Saved on
        // this device". So an ordinary multi-device 4xx (403 after a role change, 404 because
        // the member or supplement was deleted elsewhere, 422 from a fast clock) destroyed a
        // medical entry, with the sole trace a notification that early-returns when
        // POST_NOTIFICATIONS is denied.
        val kinds = listOf(
            "measurement" to "measurements",
            "dose" to "doses",
            "supplement_intake" to "supplements/s1/log",
            "cycle_log" to "cycle-logs",
            "journal_entry" to "journal",
        )
        for ((kind, path) in kinds) {
            val q = queue()
            val row = OfflineQueue.PendingWrite("key-$kind", kind, "f", path, """{"member_id":"m"}""", 99L)
            q.enqueue(row)
            applyReplayResponse(q, row, 422)
            val retained = q.snapshot().singleOrNull()
            assertNotNull("$kind was deleted instead of retained", retained)
            assertEquals("$kind lost its body", row.bodyJson, retained!!.bodyJson)
            assertEquals("$kind lost its failure status", 422, retained.failureStatus)
            // A retained row must not block the drain behind it.
            assertNull("$kind blocks peek", q.peek())
            // ...and the user's Retry must put it back in line (what RefusedEntryActions does).
            q.setFailure(row.idempotencyKey, null)
            assertEquals(row, q.peek())
            q.remove(row.idempotencyKey)
            assertTrue(q.snapshot().isEmpty())
        }
    }

    @Test fun a401IsNotABodyRejectionAndKeepsTheEntryReplayable() = runBlocking {
        // 401 means "this session", never "this body" — the entry must stay live, not be parked
        // as Needs review where only a human could release it.
        val q = queue()
        val row = OfflineQueue.PendingWrite("key-401", "measurement", "f", "measurements", "{}", 1L)
        q.enqueue(row)
        assertFalse(applyReplayResponse(q, row, 401))
        assertEquals(row, q.peek())
        assertNull(q.snapshot().single().failureStatus)
    }

    @Test fun staleOwnerCannotSendOrPublishSuccess() = runBlocking {
        var sends = 0
        assertTrue(runCatching { captureWorkout(queue(), entry, true, { false }) { sends++; 201 } }.isFailure)
        assertEquals(0, sends)
        var owner = true
        assertTrue(runCatching { captureWorkout(queue(), entry, true, { owner }) { owner = false; 201 } }.isFailure)
        assertEquals(entry.copy(lastObservedAtEpochMs = clock.wall), queue().snapshot().single())
    }
}
