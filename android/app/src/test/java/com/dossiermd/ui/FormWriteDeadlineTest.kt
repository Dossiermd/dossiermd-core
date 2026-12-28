package com.dossiermd.ui

import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody

/**
 * `FormWriteState.run` — the one launcher behind every `rememberFormWrite` editor and the ~30
 * confirm dialogs that (deliberately, `ConfirmDialogTest`) cannot be dismissed while busy.
 *
 * It used to launch `write()` with no bound at all. OkHttp's per-route socket timeouts do not
 * bound DNS, and a trickling link resets the read timeout on every byte, so on the networks this
 * app has to survive a save could hold `busy` — and with it every exit from the dialog — for as
 * long as the link kept breathing. The deadline is the fix; the dialogs' double-submit guard is
 * correct and stays.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class FormWriteDeadlineTest {
    private val keyedOwner = WriteOwner(1L, "user-1", "family-1", "mem-1", "measurements")
    private val originalJson = """{"member_id":"mem-1","value":72.5,"measured_at":"2026-10-16T08:15:00Z","notes":"Fictional note"}"""

    @Test fun reviewedNewEntryRetiresOnlyParkedAttemptsWithoutDispatch() = runTest {
        for (status in listOf(404, 409, 422, 503)) {
            val state = FormWriteState(this)
            val attempt = WriteSnapshot(keyedOwner, originalJson, "review-key-0001", System.currentTimeMillis())
            var sends = 0
            state.runKeyed(attempt, write = {
                sends++
                throw retrofit2.HttpException(retrofit2.Response.error<Unit>(status,
                    "{}".toResponseBody("application/json".toMediaType())))
            }) {}
            runCurrent()
            state.startNewAfterReview()
            assertEquals(1, sends)
            if (status in listOf(404, 409)) {
                assertNull(state.snapshot); assertNull(state.error)
                assertFalse(state.editsLocked); assertEquals(WritePhase.EDITING, state.phase)
            } else assertEquals(attempt, state.snapshot)
        }
    }

    @Test fun uploadSnapshotRetainsPartsUsesLongDeadlineAndNeverSerializesTheDraft() = runTest {
        val clock = com.dossiermd.MutableRetryClock()
        val bytes = byteArrayOf(1, 2, 3)
        val parts = mutableListOf(WriteUploadPart("file", "fictional.bin", "application/octet-stream", okio.ByteString.of(*bytes)))
        val original = WriteSnapshot(keyedOwner, originalJson, "upload-key-0001", clock.wall, WriteUpload(parts))
        bytes[0] = 99; parts.clear()
        val state = FormWriteState(this, retryClock = clock)
        val sent = mutableListOf<WriteSnapshot>()
        state.runKeyed(original, write = {
            sent.add(it)
            delay(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 1)
            if (sent.size == 1) throw java.io.IOException("lost")
            com.dossiermd.data.QuickLogOutcome.SYNCED
        }) {}
        state.runKeyed(original, write = { error("double submit") }) {}
        runCurrent()
        assertNull("Upload bytes/passwords are mounted memory only", state.saveAttempt())
        advanceTimeBy(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 2); runCurrent()
        assertEquals(WritePhase.UNKNOWN, state.phase)
        assertEquals(1, state.failureRevision)
        assertEquals(listOf<Byte>(1, 2, 3), state.snapshot!!.upload!!.parts.single().bytes.toByteArray().toList())
        assertEquals("fictional.bin", state.snapshot!!.upload!!.parts.single().filename)
        assertTrue(state.editsLocked)
        state.retry(); state.retry(); runCurrent()
        advanceTimeBy(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 2); runCurrent()
        assertEquals(listOf(original, original), sent)
        assertEquals(WritePhase.CONFIRMED, state.phase)
    }

    @Test fun uploadAgeAndOwnerGuardsRemainTheCanonicalGuards() = runTest {
        for (age in listOf(0L, -2L * 86_400_000, 6L * 86_400_000)) {
            val clock = com.dossiermd.MutableRetryClock()
            var current = true
            val state = FormWriteState(this, retryClock = clock, isCurrent = { current })
            val original = WriteSnapshot(keyedOwner, originalJson, "upload-key-0001",
                if (age == 0L) 0 else clock.wall,
                WriteUpload(listOf(WriteUploadPart("file", "fictional.bin", "image/png", okio.ByteString.of(1, 2, 3)))))
            var sends = 0
            state.runKeyed(original, write = { sends++; throw java.io.IOException("lost") }) {}
            runCurrent()
            if (age == 0L) { assertEquals(0, sends); assertEquals(WritePhase.PARKED, state.phase) }
            else {
                clock.wall += age; state.retry(); runCurrent()
                assertEquals(1, sends); assertEquals(WritePhase.PARKED, state.phase)
            }
            current = false; state.invalidate()
            assertNull(state.snapshot); assertNull(state.error)
        }
    }

    @Test fun canonicalRunnerCarriesFrozenBytesAndScopeToTheRepository() = runTest {
        val clock = com.dossiermd.MutableRetryClock()
        val state = FormWriteState(this, retryClock = clock)
        val original = WriteSnapshot(keyedOwner, originalJson, "capture-key-0001", clock.wall)
        state.runKeyed(original, write = {
            val identity = requireNotNull(kotlinx.coroutines.currentCoroutineContext()[com.dossiermd.data.offline.CaptureIdentity])
            assertEquals(original.bodyJson, identity.frozenBodyJson)
            assertEquals(original.key, identity.idempotencyKey)
            assertEquals(original.owner.familyId, identity.familyId)
            assertEquals(original.owner.endpoint, identity.endpoint)
            assertEquals(original.owner.userId, identity.userId)
            com.dossiermd.data.QuickLogOutcome.CAPTURED
        }) {}
        runCurrent()
        assertEquals(WritePhase.QUEUED, state.phase)
    }

    @Test fun postAcknowledgementCallbackFailureCannotExposeCreateRetry() = runTest {
        val callbackFailure = IllegalStateException("read refresh failed")
        val failures = mutableListOf<Throwable>()
        val job = kotlinx.coroutines.SupervisorJob()
        val state = FormWriteState(CoroutineScope(StandardTestDispatcher(testScheduler) + job +
            kotlinx.coroutines.CoroutineExceptionHandler { _, error -> failures.add(error) }))
        var sends = 0
        try {
            state.runKeyed(WriteSnapshot(keyedOwner, originalJson, "capture-key-0001", System.currentTimeMillis()),
                write = { sends++; com.dossiermd.data.QuickLogOutcome.SYNCED }) { throw callbackFailure }
            runCurrent()
            assertEquals(WritePhase.CONFIRMED, state.phase)
            assertNull(state.snapshot); assertNull(state.error); assertFalse(state.canRetry)
            state.retry(); runCurrent()
            assertEquals(1, sends)
            assertTrue("A post-ACK read callback must not crash the Compose scope", failures.isEmpty())
        } finally { job.cancel() }
    }

    @Test fun restoredInFlightAttemptKeepsOwnerBytesKeyAndOriginalRetryAge() = runTest {
        val clock = com.dossiermd.MutableRetryClock()
        val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
        val old = FormWriteState(this, retryClock = clock)
        old.runKeyed(original, write = { awaitCancellation() }) {}
        // Saving while SUBMITTING must restore as unknown, never as a fresh editable form.
        val saved = requireNotNull(old.saveAttempt())
        old.invalidate()
        val restored = FormWriteState(this, retryClock = clock, isCurrent = { it == keyedOwner })
        restored.restoreAttempt(saved)
        assertEquals(original, restored.snapshot)
        assertTrue(restored.editsLocked); assertEquals(WritePhase.UNKNOWN, restored.phase)
        var sends = 0
        restored.bindKeyed({ sends++; assertEquals(original, it); com.dossiermd.data.QuickLogOutcome.SYNCED }) {}
        // Monotonic age must survive even if the wall clock has not advanced.
        clock.mono += OfflinePolicy.FORM_RETRY_MAX_AGE_MS
        restored.retry(); runCurrent()
        assertEquals(0, sends); assertEquals(WritePhase.PARKED, restored.phase)
        val otherOwner = FormWriteState(this, retryClock = clock, isCurrent = { false })
        otherOwner.restoreAttempt(saved)
        assertNull(otherOwner.snapshot); assertFalse(otherOwner.canRetry)
    }

    @Test fun restorationPreservesDefiniteCorrectionAndSpentKeyPolicy() = runTest {
        for (status in listOf(404, 409, 422)) {
            val clock = com.dossiermd.MutableRetryClock()
            val state = FormWriteState(this, retryClock = clock)
            val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
            state.runKeyed(original, write = {
                throw retrofit2.HttpException(retrofit2.Response.error<Unit>(status,
                    """{"detail":"Check value"}""".toResponseBody("application/json".toMediaType())))
            }) {}
            runCurrent()
            val restored = FormWriteState(this, retryClock = clock)
            restored.restoreAttempt(requireNotNull(state.saveAttempt()))
            assertEquals(original, restored.snapshot)
            assertEquals(state.phase, restored.phase)
            assertEquals(state.editsLocked, restored.editsLocked)
            assertEquals(status == 422, restored.canReplay)
            // The refusal unlocked the fields: their own button sends them, never a Retry of the old body.
            assertFalse(restored.canRetry)
        }
    }

    @Test fun onlyPreDispatchOfflineSentinelAllowsCorrection() = runTest {
        // TWIN: Swift WriteSubmitTests.testOnlyPreDispatchOfflineSentinelAllowsCorrection.
        for (failure in listOf(com.dossiermd.data.offline.KnownOfflineException(), java.io.IOException("DossierMD is offline"))) {
            val clock = com.dossiermd.MutableRetryClock()
            val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
            val state = FormWriteState(this, retryClock = clock)
            state.runKeyed(original, write = { throw failure }) {}
            runCurrent()
            val preDispatch = failure is com.dossiermd.data.offline.KnownOfflineException
            assertEquals(!preDispatch, state.editsLocked)
            assertEquals(if (preDispatch) WritePhase.FAILED else WritePhase.UNKNOWN, state.phase)
            val changed = original.copy(bodyJson = """{"value":99}""")
            var sent: WriteSnapshot? = null
            state.runKeyed(changed, write = { sent = it; com.dossiermd.data.QuickLogOutcome.SYNCED }) {}
            runCurrent()
            assertEquals(if (preDispatch) changed else original, sent)
        }
    }

    @Test fun keyedUnknownRetriesTheFrozenAttemptAndExcludesDoubleTaps() = runTest {
        val clock = com.dossiermd.MutableRetryClock()
        val state = FormWriteState(this, retryClock = clock)
        val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
        val sent = mutableListOf<WriteSnapshot>()
        state.runKeyed(original, write = {
            sent.add(it)
            if (sent.size == 1) throw java.net.SocketException("lost response")
            delay(1)
            com.dossiermd.data.QuickLogOutcome.SYNCED
        }) {}
        runCurrent()
        assertEquals(original.key, state.snapshot!!.key)
        assertEquals(originalJson, state.snapshot!!.bodyJson)
        assertTrue(state.editsLocked)
        assertEquals(WritePhase.UNKNOWN, state.phase)
        assertEquals(KEYED_WRITE_UNKNOWN, state.error)
        state.retry(); state.retry()
        runCurrent(); advanceTimeBy(2); runCurrent()
        assertEquals(2, sent.size)
        assertEquals(sent[0], sent[1])
        assertEquals(WritePhase.CONFIRMED, state.phase)
        assertNull(state.snapshot)
    }

    @Test fun keyedCaptureRetiresOnlyAfterDurableHandoff() = runTest {
        for (outcome in com.dossiermd.data.QuickLogOutcome.entries) {
            val clock = com.dossiermd.MutableRetryClock()
            val state = FormWriteState(this, retryClock = clock)
            val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
            state.runKeyed(original, write = { outcome }) {}
            assertTrue(state.busy)
            runCurrent()
            assertNull(state.snapshot)
            assertEquals(if (outcome == com.dossiermd.data.QuickLogOutcome.SYNCED) WritePhase.CONFIRMED else WritePhase.QUEUED, state.phase)
        }
    }

    /** TWIN: iOS testAKeyedRetrySurvivesSmallClockCorrections. */
    @Test fun aKeyedRetrySurvivesSmallClockCorrections() = runTest {
        val clock = com.dossiermd.MutableRetryClock()
        val state = FormWriteState(this, retryClock = clock)
        var sends = 0
        state.runKeyed(WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall),
            write = { sends++; throw java.net.SocketException("lost") }) {}
        runCurrent()
        repeat(3) {
            clock.wall -= 1_000; clock.mono += 5_000
            state.retry(); runCurrent()
        }
        assertEquals(4, sends)
        assertTrue(state.canRetry)
    }

    @Test fun keyedRetryParksAtSixDaysOrClockRollbackWithoutDispatch() = runTest {
        for (rollback in listOf(false, true)) {
            val clock = com.dossiermd.MutableRetryClock()
            val state = FormWriteState(this, retryClock = clock)
            var sends = 0
            val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
            state.runKeyed(original, write = { sends++; throw java.net.SocketException("lost") }) {}
            runCurrent()
            if (rollback) clock.wall -= 2 * 86_400_000L else { clock.wall += OfflinePolicy.FORM_RETRY_MAX_AGE_MS; clock.mono += OfflinePolicy.FORM_RETRY_MAX_AGE_MS }
            state.retry(); runCurrent()
            assertEquals(1, sends)
            assertEquals(WritePhase.PARKED, state.phase)
            assertFalse(state.canRetry)
            assertEquals(original, state.snapshot)
        }
    }

    @Test fun keyedOwnerChangeSuppressesLatePublicationAndRetry() = runTest {
        val clock = com.dossiermd.MutableRetryClock()
        var current = true
        val state = FormWriteState(this, retryClock = clock, isCurrent = { current })
        val answer = kotlinx.coroutines.CompletableDeferred<com.dossiermd.data.QuickLogOutcome>()
        var successes = 0
        state.runKeyed(WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall),
            write = { answer.await() }) { successes++ }
        runCurrent()
        current = false
        answer.complete(com.dossiermd.data.QuickLogOutcome.SYNCED); runCurrent()
        assertEquals(0, successes)
        assertNull(state.snapshot); assertNull(state.error)
        assertFalse(state.canRetry)
    }

    @Test fun keyedDeadlineIsUnknownAndLocalCaptureFailureAllowsCorrectionWithSameKey() = runTest {
        val clock = com.dossiermd.MutableRetryClock()
        val state = FormWriteState(this, retryClock = clock)
        val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
        state.runKeyed(original, write = { throw com.dossiermd.data.offline.CaptureStorageException() }) {}
        runCurrent()
        assertEquals(WritePhase.FAILED, state.phase)
        assertFalse(state.editsLocked)
        assertEquals(original, state.snapshot)
        assertEquals("Could not save on this device. Your details are still here.", state.error)
        state.runKeyed(original, write = { throw com.dossiermd.data.offline.CaptureStorageException(com.dossiermd.data.offline.VAULT_KEY_DAMAGED_MESSAGE) }) {}
        runCurrent()
        assertEquals("the form says what to do about a damaged key", com.dossiermd.data.offline.VAULT_KEY_DAMAGED_MESSAGE, state.error)
        state.runKeyed(original.copy(bodyJson = """{"value":73}"""), write = { awaitCancellation() }) {}
        advanceTimeBy(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 1)
        assertEquals(WritePhase.UNKNOWN, state.phase)
        assertEquals(original.key, state.snapshot!!.key)
        assertEquals(3, state.failureRevision)
    }

    @Test fun keyedHttpPolicyRetainsIdentityAndNeverUnlocksAnEarlierUnknown() = runTest {
        for (status in listOf(403, 404, 409, 422, 429, 500, 503)) {
            val clock = com.dossiermd.MutableRetryClock()
            val state = FormWriteState(this, retryClock = clock)
            val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
            var calls = 0
            state.runKeyed(original, write = {
                calls++
                throw retrofit2.HttpException(retrofit2.Response.error<Unit>(status,
                    """{"detail":"Check value"}""".toResponseBody("application/json".toMediaType())))
            }) {}
            runCurrent()
            assertEquals(original, state.snapshot)
            assertEquals(status !in listOf(404, 409, 422), state.canRetry)
            assertEquals(status !in listOf(404, 409), state.canReplay)
            assertEquals(status == 422, !state.editsLocked)
            assertEquals(if (status >= 500) WritePhase.UNKNOWN else if (status in listOf(404, 409)) WritePhase.PARKED else WritePhase.FAILED, state.phase)
            if (status in listOf(404, 409)) { state.retry(); runCurrent(); assertEquals(1, calls) }
        }
        val clock = com.dossiermd.MutableRetryClock()
        val state = FormWriteState(this, retryClock = clock)
        val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
        var calls = 0
        state.runKeyed(original, write = {
            if (++calls == 1) throw java.net.SocketException("lost")
            throw retrofit2.HttpException(retrofit2.Response.error<Unit>(422,
                """{"detail":"Check value"}""".toResponseBody("application/json".toMediaType())))
        }) {}
        runCurrent(); state.retry(); runCurrent()
        assertTrue(state.editsLocked); assertEquals(WritePhase.UNKNOWN, state.phase)
        assertEquals(original, state.snapshot)
    }

    /** (TWIN: iOS WriteSubmitTests.testAGatewayNotFoundOrConflictIsAnUnknownOutcome):
     *  only DossierMD's own JSON 404/409 spends the key; a gateway page with that status leaves
     *  the outcome unknown, with Retry of the same key. */
    @Test fun aGatewayNotFoundOrConflictIsAnUnknownOutcome() = runTest {
        for (status in listOf(404, 409)) {
            val clock = com.dossiermd.MutableRetryClock()
            val state = FormWriteState(this, retryClock = clock)
            val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
            var calls = 0
            state.runKeyed(original, write = {
                calls++
                throw retrofit2.HttpException(retrofit2.Response.error<Unit>(status,
                    "<html>Gateway</html>".toResponseBody("text/html".toMediaType())))
            }) {}
            runCurrent()
            assertEquals(WritePhase.UNKNOWN, state.phase)
            assertEquals(KEYED_WRITE_UNKNOWN, state.error)
            assertTrue(state.canRetry); assertTrue(state.editsLocked)
            state.retry(); runCurrent()
            assertEquals(2, calls)
            assertEquals(original, state.snapshot)
        }
    }

    /** (TWIN: iOS WriteSubmitTests.testAPartialRefusalStaysLockedWithRetry):
     *  part of the attempt is stored (a routine copy whose cleanup was refused). It fails, stays
     *  locked — a changed body never rides the same key — and Retry resends the frozen attempt. */
    @Test fun aPartialRefusalStaysLockedWithRetry() = runTest {
        val clock = com.dossiermd.MutableRetryClock()
        val state = FormWriteState(this, retryClock = clock)
        val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
        val sent = mutableListOf<WriteSnapshot>()
        state.runKeyed(original, write = { frozen ->
            sent += frozen
            if (sent.size == 1) throw PartialWriteRefusal(ROUTINE_CLEANUP_REFUSED)
            if (sent.size == 2) throw retrofit2.HttpException(retrofit2.Response.error<Unit>(429,
                "{}".toResponseBody("application/json".toMediaType())))
            com.dossiermd.data.QuickLogOutcome.SYNCED
        }) {}
        runCurrent()
        assertEquals(WritePhase.FAILED, state.phase)
        assertEquals(ROUTINE_CLEANUP_REFUSED, state.error)
        assertTrue(state.editsLocked); assertTrue(state.canRetry); assertTrue(state.unconfirmed)
        state.retry(); runCurrent()
        assertTrue("the stored part is still there after its Retry is refused", state.unconfirmed)
        state.runKeyed(original.copy(bodyJson = """{"value":99}"""), write = { frozen -> sent += frozen; com.dossiermd.data.QuickLogOutcome.SYNCED }) {}
        runCurrent()
        assertEquals(listOf(original, original, original), sent)
    }

    /** What leaving the form asks about (TWIN: iOS WriteSubmitTests.testOnlyAnAttemptThatMayBeStoredIsUnconfirmed,
     *  web useFormWrite.test): a send under way or without an answer, never a refusal alone. */
    @Test fun onlyAnAttemptThatMayBeStoredIsUnconfirmed() = runTest {
        fun refused(status: Int) = retrofit2.HttpException(retrofit2.Response.error<Unit>(status,
            "{}".toResponseBody("application/json".toMediaType())))
        for (status in listOf(403, 409, 422)) {
            val answers = ArrayDeque(listOf(refused(status), java.net.SocketException("lost"), refused(status)))
            val clock = com.dossiermd.MutableRetryClock()
            val original = WriteSnapshot(keyedOwner, originalJson, "reading-key-0001", clock.wall)
            val state = FormWriteState(this, retryClock = clock)
            assertFalse(state.unconfirmed)
            state.runKeyed(original, write = { throw answers.removeFirst() }) {}
            assertTrue("$status under way", state.unconfirmed)
            runCurrent()
            assertFalse("$status", state.unconfirmed)
            if (status == 409) continue // a spent key is never sent again
            state.retry(); runCurrent()
            assertTrue("$status, then lost", state.unconfirmed)
            state.retry(); runCurrent()
            assertTrue("$status after a lost answer", state.unconfirmed)
        }
    }

    /** The definite refusals that store nothing (TWIN: iOS
     *  `isDefiniteRefusal`, web `isDefiniteRefusal`) — DossierMD's JSON 400/403/413/415/422/429. */
    @Test fun definiteRefusalsAreDossierMDsOwnJsonFourHundreds() {
        fun http(status: Int, type: String) = retrofit2.HttpException(retrofit2.Response.error<Unit>(status,
            "{}".toResponseBody(type.toMediaType())))
        for (status in listOf(400, 403, 413, 415, 422, 429)) assertTrue("$status", isDefiniteRefusal(http(status, "application/json")))
        for (status in listOf(401, 404, 409, 500, 503)) assertFalse("$status", isDefiniteRefusal(http(status, "application/json")))
        assertFalse(isDefiniteRefusal(http(400, "text/html")))
        assertFalse(isDefiniteRefusal(java.net.SocketException("lost")))
    }

    @Test fun labEncodingFailureIsMappedInsideTheBoundedWrite() = runTest {
        val job = Job()
        val form = FormWriteState(CoroutineScope(StandardTestDispatcher(testScheduler) + job),
            failureMessage = ::labPanelWriteError)
        try {
            form.run("Could not save results. Try again.", write = {
                com.dossiermd.data.LabPanelUpdate(results = listOf(com.dossiermd.data.LabResultIn(
                    analyte = "synthetic", value = Double.NaN))).toBody()
            }) { fail("Non-finite JSON cannot be acknowledged") }
            runCurrent()
            assertFalse(form.busy)
            assertEquals("Could not save results. Try again.", form.error)
            form.run("Could not save results. Try again.", write = { awaitCancellation() }) {}
            advanceTimeBy(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 1)
            assertEquals(UNCONFIRMED_WRITE_MESSAGE, form.error)
        } finally { job.cancel() }
    }

    private fun TestScope.form(job: Job, transfer: Boolean = false) =
        FormWriteState(CoroutineScope(StandardTestDispatcher(testScheduler) + job), transfer)

    @Test fun aWriteThatNeverAnswersReleasesTheFormAtTheDeadline() = runTest {
        val job = Job()
        val form = form(job)
        var succeeded = 0
        try {
            form.run("Couldn't save the record.", write = { awaitCancellation() }) { succeeded++ }

            advanceTimeBy(OfflinePolicy.FORM_WRITE_DEADLINE_MS - 1)
            assertTrue("a write inside its deadline is still saving", form.busy)
            assertNull(form.error)

            advanceTimeBy(2)
            assertFalse("busy must clear at the deadline, or the dialog keeps every exit disabled", form.busy)
            // The request was abandoned, not refused: the server may still commit it, and none of
            // these writes carries an Idempotency-Key. "You're offline… your details are still
            // here" invites the retry that duplicates it.
            assertNotEquals("a deadline is not proof the write failed", OFFLINE_WRITE_MESSAGE, form.error)
            assertEquals(UNCONFIRMED_WRITE_MESSAGE, form.error)
            assertEquals(0, succeeded)

            // The double-submit latch is released, so the user's retry is accepted.
            form.run("Couldn't save the record.", write = {}) { succeeded++ }
            runCurrent()
            assertEquals(1, succeeded)
            assertNull(form.error)
        } finally {
            job.cancel()
        }
    }

    /** `quickLog` captures a write into the offline queue from its `CancellationException` arm
     *  when the composition that launched it is disposed, and relies on `run` rethrowing that
     *  cancellation rather than reporting it. Catching the deadline's timeout must not change it. */
    @Test fun aDisposalCancellationIsStillRethrown() = runTest {
        val job = Job()
        val form = form(job)
        var seen: CancellationException? = null
        form.run(
            "Couldn't save the record.",
            write = {
                try {
                    awaitCancellation()
                } catch (e: CancellationException) {
                    seen = e
                    throw e
                }
            },
        ) { fail("a disposed write never succeeds") }
        runCurrent()
        assertTrue(form.busy)

        job.cancel() // the composition that owns the scope went away mid-write
        runCurrent()

        assertNotNull("the write saw the disposal", seen)
        assertFalse("a disposal is not a timeout", seen is TimeoutCancellationException)
        assertNull("leaving a screen is not a failure to report", form.error)
        assertFalse(form.busy)
    }

    /** A form that saves through `quickLog` nests the quick-log write deadline inside this one.
     *  The inner deadline must fire first so the entry is captured and queued — if the outer one
     *  won (or tied: its timer is installed first), the user would be told the save failed and
     *  the entry would be in neither the list nor the queue. */
    @Test fun aQuickLogCaptureNestedInAFormWriteStillWins() = runTest {
        val job = Job()
        val form = form(job)
        var captured = false
        var succeeded = false
        try {
            form.run(
                "Couldn't save the reading.",
                write = {
                    // quickLog's shape: the network attempt is bounded, then the entry is queued.
                    val sent = withTimeoutOrNull(OfflinePolicy.WRITE_DEADLINE_MS) { awaitCancellation() }
                    if (sent == null) captured = true
                },
            ) { succeeded = true }

            advanceTimeBy(OfflinePolicy.WRITE_DEADLINE_MS + 1)

            assertTrue(captured)
            assertTrue(succeeded)
            assertNull(form.error)
            assertFalse(form.busy)
        } finally {
            job.cancel()
        }
    }

    /** The same nesting, but the quick-log starts LATE — after a pre-step such as nutrition's
     *  "Save to my foods" catalogue write — so the form's deadline lands inside the quick-log's
     *  own attempt. `quickLog`'s cancellation arm captures the entry into the queue anyway (it
     *  cannot tell a deadline from a disposal) and rethrows. The entry WILL replay, so the form
     *  must never tell the user the save failed, or they add it again. */
    @Test fun aLateQuickLogCaptureIsNotReportedAsAFailure() = runTest {
        val job = Job()
        val form = form(job)
        var captured = false
        var succeeded = false
        try {
            form.run(
                "Couldn't add this food.",
                write = {
                    delay(OfflinePolicy.FORM_WRITE_DEADLINE_MS - OfflinePolicy.WRITE_DEADLINE_MS + 1_000)
                    // quickLog's shape, BOTH arms: the bounded attempt, then capture on its own
                    // timeout — and capture on any cancellation before rethrowing it.
                    try {
                        val sent = withTimeoutOrNull(OfflinePolicy.WRITE_DEADLINE_MS) { awaitCancellation() }
                        if (sent == null) captured = true
                    } catch (e: CancellationException) {
                        captured = true
                        throw e
                    }
                },
            ) { succeeded = true }

            advanceTimeBy(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 1)

            assertTrue("the entry is in the queue and will replay", captured)
            assertFalse(form.busy)
            assertNotEquals("a queued entry is not a failed save", OFFLINE_WRITE_MESSAGE, form.error)
            assertNotEquals("a queued entry is not a failed save", "Couldn't add this food.", form.error)
            assertEquals(UNCONFIRMED_WRITE_MESSAGE, form.error)
        } finally {
            job.cancel()
        }
    }

    /** Opening a document is a whole-document DOWNLOAD behind the same busy/error state, not a
     *  form write. A 6 MB PDF on a 150 KB/s link takes ~40 s; the 20 s form deadline made every
     *  such document unopenable (and discarded the finished download). */
    @Test fun aDocumentOpenOutlivesTheFormWriteDeadline() = runTest {
        val job = Job()
        val form = form(job, transfer = true)
        var opened = 0
        try {
            form.run("Couldn't open this document. Try again.", write = {
                delay(2 * OfflinePolicy.FORM_WRITE_DEADLINE_MS) // a slow-but-progressing download
            }) { opened++ }

            advanceTimeBy(2 * OfflinePolicy.FORM_WRITE_DEADLINE_MS + 1)

            assertNull(form.error)
            assertEquals(1, opened)
            assertFalse(form.busy)
        } finally {
            job.cancel()
        }
    }

    /** A document open is still bounded — by the long-request deadline — and its expiry is "we
     *  couldn't reach DossierMD": a download wrote nothing, so there is nothing to check, and it
     *  has no "details" to keep either ([OFFLINE_WRITE_MESSAGE] said both). */
    @Test fun aDocumentOpenThatNeverFinishesReleasesAtTheLongDeadline() = runTest {
        val job = Job()
        val form = form(job, transfer = true)
        try {
            form.run("Couldn't open this document. Try again.", write = { awaitCancellation() }) {
                fail("a download that never finished did not open")
            }

            advanceTimeBy(OfflinePolicy.LONG_REQUEST_DEADLINE_MS - 1)
            assertTrue(form.busy)
            assertNull(form.error)

            advanceTimeBy(2)
            assertFalse(form.busy)
            assertEquals(TRANSFER_TIMEOUT_MESSAGE, form.error)
        } finally {
            job.cancel()
        }
    }

    @Test fun aLongFilingDeadlineKeepsTheCallerSelectedUnknownOutcomeCopy() = runTest {
        val job = Job()
        val form = FormWriteState(CoroutineScope(StandardTestDispatcher(testScheduler) + job),
            transfer = true, transferFailureMessage = UNCONFIRMED_WRITE_MESSAGE)
        try {
            form.run("Couldn't save.", write = { awaitCancellation() }) { fail("a stalled filing did not finish") }
            advanceTimeBy(OfflinePolicy.LONG_REQUEST_DEADLINE_MS - 1)
            assertTrue(form.busy)
            assertNull(form.error)
            advanceTimeBy(2)
            assertFalse(form.busy)
            assertEquals(UNCONFIRMED_WRITE_MESSAGE, form.error)
        } finally { job.cancel() }
    }

    @Test fun aLongFilingTransportFailureKeepsTheCallerSelectedUnknownOutcomeCopy() = runTest {
        val job = Job()
        val form = FormWriteState(CoroutineScope(StandardTestDispatcher(testScheduler) + job),
            transfer = true, transferFailureMessage = UNCONFIRMED_WRITE_MESSAGE)
        try {
            form.run("Couldn't save.", write = { throw java.net.SocketException("fixture reset") }) {
                fail("a lost filing did not finish")
            }
            runCurrent()
            assertFalse(form.busy)
            assertEquals(UNCONFIRMED_WRITE_MESSAGE, form.error)
        } finally { job.cancel() }
    }

    /** The same transfer failing on the way — the inner `boundedDocumentRead` deadline surfaces
     *  as an `InterruptedIOException`, a dropped link as a socket error — reads the same as its
     *  own deadline, not "You're offline … your details are still here". */
    @Test fun aDocumentOpenThatLosesTheNetworkSaysItCouldNotFinish() = runTest {
        for (failure in listOf(java.io.InterruptedIOException("read timed out"), java.net.SocketException("reset"))) {
            val job = Job()
            val form = form(job, transfer = true)
            try {
                form.run("Couldn't open this document. Try again.", write = { throw failure }) {
                    fail("a download that failed did not open")
                }
                runCurrent()
                assertFalse(form.busy)
                assertEquals("after $failure", TRANSFER_TIMEOUT_MESSAGE, form.error)
            } finally {
                job.cancel()
            }
        }
    }

    /** A transfer that DossierMD answered with a reason is not a lost network: the caller's own
     *  sentence (or the server's) still stands. */
    @Test fun aDocumentOpenThatFailsForAnotherReasonKeepsItsOwnMessage() = runTest {
        val job = Job()
        val form = form(job, transfer = true)
        try {
            form.run("Couldn't open this document. Try again.", write = { throw IllegalStateException() }) {
                fail("a download that failed did not open")
            }
            runCurrent()
            assertEquals("Couldn't open this document. Try again.", form.error)
        } finally {
            job.cancel()
        }
    }

    /** Non-transfer writes keep the offline line for a transport failure: their input IS still here. */
    @Test fun aFormWriteThatLosesTheNetworkStillSaysOffline() = runTest {
        val job = Job()
        val form = form(job)
        try {
            form.run("Couldn't save the record.", write = { throw java.net.SocketException("reset") }) {
                fail("a failed write did not succeed")
            }
            runCurrent()
            assertEquals(OFFLINE_WRITE_MESSAGE, form.error)
        } finally {
            job.cancel()
        }
    }

    @Test fun theFormWriteDeadlineOutlastsTheQuickLogDeadline() {
        assertTrue(OfflinePolicy.FORM_WRITE_DEADLINE_MS > OfflinePolicy.WRITE_DEADLINE_MS)
    }
}
