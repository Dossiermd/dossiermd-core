package com.dossiermd.ui

import androidx.work.ExistingWorkPolicy
import com.dossiermd.MutableRetryClock
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.ReplayOutcome
import com.dossiermd.data.offline.ReplayTrigger
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.drainOfflineQueue
import com.dossiermd.data.offline.refusedSyncNotificationBody
import com.dossiermd.data.offline.refusedSyncNotificationTitle
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response

/**
 * What a queued write waits for after the network comes back.
 *
 * Two rules, both of which used to cost the user hours of delay or their whole vault:
 *  1. A drain with no usable session is DONE, never a retry. WorkManager doubles the backoff of
 *     a retried one-shot (30 s → hours), and a phone that spends a locked night connected came
 *     back with its entries still an hour from sending. The next unlock/foreground re-schedules.
 *  2. That re-schedule uses REPLACE, or it would KEEP the very instance that is backing off.
 *
 * The worker itself needs WorkManager, which is not initialised in this suite; the drain is
 * therefore a plain function and this pins it, over a real Retrofit client (the
 * `applyReplayResponse` precedent in `ReplayDispatchTest`).
 *
 * `isApiRejection` is pinned here rather than in `OfflinePolicyTest` only to keep this change's
 * edits off a shared file; its home — and its iOS twin — is that test (tracked as an issue).
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class SessionReplayPolicyTest {
    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private lateinit var vault: OfflineVault
    private val clock = MutableRetryClock()

    private val entry = OfflineQueue.PendingWrite(
        idempotencyKey = "queued-key-0",
        kind = "measurement",
        familyId = FAMILY_ID,
        pathSuffix = "measurements",
        bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":71.2}""",
        capturedAtEpochMs = 1_792_152_000_000L,
    )

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
            .on("me", Gson().toJson(testSession().me))
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("feature-flags", "{}")
        vault = OfflineVault(tmp.root, { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }, retryClock = clock)
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(testSession().me))
        repo = api.repository(vault)
        runBlocking { repo.offlineQueue()!!.enqueue(entry) }
    }

    @After fun teardown() {
        runBlocking { repo.tokens.clear() }
        OfflineState.markOnline()
        api.stop()
    }

    @Test fun aDrainWithoutASessionIsDoneSoTheBackoffDoesNotGrow() = runBlocking {
        val outcome = drainOfflineQueue(repo) { error("Nothing was rejected") }

        assertEquals(ReplayOutcome.DONE, outcome)
        assertTrue("A locked app must not send anything: ${api.requests}", api.requests.isEmpty())
        // Kept, not dropped — the next unlock or foreground drains it.
        assertEquals(listOf(entry), repo.offlineQueue()!!.snapshot())
    }

    @Test fun aDrainWithASessionSendsTheEntryVerbatimAndDequeuesIt() = runBlocking {
        repo.tokens.save(TokenPair("access", "refresh"))
        api.onMethod("families/$FAMILY_ID/measurements", "POST", """{"id":"srv-1"}""", statusCode = 201)

        val outcome = drainOfflineQueue(repo) { error("Nothing was rejected") }

        assertEquals(ReplayOutcome.DONE, outcome)
        assertTrue(repo.offlineQueue()!!.snapshot().isEmpty())
        assertEquals(
            listOf("families/$FAMILY_ID/measurements" to entry.idempotencyKey),
            api.requestIdempotencyKeys.toList(),
        )
        assertEquals(entry.bodyJson, api.requestBodies.single { it.first == "POST" }.third)
    }

    @Test fun aServerErrorStillAsksWorkManagerToRetry() = runBlocking {
        repo.tokens.save(TokenPair("access", "refresh"))
        api.onMethod("families/$FAMILY_ID/measurements", "POST", """{"detail":"down"}""", statusCode = 503)
        clock.wall += 1_000
        clock.mono += 1_000

        val outcome = drainOfflineQueue(repo) { error("A 5xx is not a rejection") }

        assertEquals(ReplayOutcome.RETRY_LATER, outcome)
        // The pre-send observation survives an unknown outcome, so a later clock rollback is unsafe.
        assertEquals(listOf(entry.copy(lastObservedAtEpochMs = clock.wall)), repo.offlineQueue()!!.snapshot())
        assertEquals(listOf("families/$FAMILY_ID/measurements" to entry.idempotencyKey), api.requestIdempotencyKeys.toList())
        val reopened = OfflineVault(tmp.root, { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }, retryClock = clock)
        assertEquals(listOf(entry.copy(lastObservedAtEpochMs = clock.wall)), reopened.queue("user-1").snapshot())
    }

    @Test fun aSessionBecomingUsableReplacesTheBackingOffReplay() {
        assertEquals(ExistingWorkPolicy.REPLACE, ReplayTrigger.SESSION_READY.policy)
        // A capture keeps an in-flight drain rather than restarting it mid-queue.
        assertEquals(ExistingWorkPolicy.KEEP, ReplayTrigger.CAPTURE.policy)
    }

    @Test fun aUserTappedRetryReplacesTheBackingOffReplayToo() {
        // "Retry sync" used to schedule with the CAPTURE default, so the tap was KEPT behind the
        // replay instance already in exponential backoff (30 s doubling — hours after a few
        // attempts) and the row read "Queued" for ever with nothing having happened.
        assertEquals(ExistingWorkPolicy.REPLACE, ReplayTrigger.USER_RETRY.policy)
    }

    // --- the refusal report reaches every exit of the drain -----------------------------------

    @Test fun aRefusalFollowedByAServerErrorIsStillReported() = runBlocking {
        repo.tokens.save(TokenPair("access", "refresh"))
        val queue = repo.offlineQueue()!!
        queue.enqueue(
            entry.copy(
                idempotencyKey = "queued-key-1",
                kind = "dose",
                pathSuffix = "doses",
                bodyJson = """{"member_id":"mem-1","supplement_id":"sup-1"}""",
            ),
        )
        api.onMethod("families/$FAMILY_ID/measurements", "POST", """{"detail":"bad"}""", statusCode = 422)
        api.onMethod("families/$FAMILY_ID/doses", "POST", """{"detail":"down"}""", statusCode = 503)

        var reported = 0
        val outcome = drainOfflineQueue(repo) { reported += it }

        assertEquals(ReplayOutcome.RETRY_LATER, outcome)
        // The 5xx used to return before the refusal was ever reported — and the NEXT drain began
        // counting at 0, because `peek` skips the entry it had just parked. So the user was told
        // on no run at all that an entry had been refused.
        assertEquals(1, reported)
        assertEquals(422, queue.snapshot().first().failureStatus)
        // Retained, both of them: the refused one parked, the 5xx one still live.
        assertEquals(2, queue.snapshot().size)
    }

    @Test fun aRefusedWorkoutIsReviewedInAppRatherThanNotified() = runBlocking {
        repo.tokens.save(TokenPair("access", "refresh"))
        val queue = repo.offlineQueue()!!
        queue.remove(entry.idempotencyKey)
        queue.enqueue(
            entry.copy(
                idempotencyKey = "queued-workout-0",
                kind = "workout",
                pathSuffix = "workout-sessions",
                bodyJson = """{"member_id":"mem-1","performed_on":"2026-09-18","exercises":[]}""",
            ),
        )
        api.onMethod("families/$FAMILY_ID/workout-sessions", "POST", """{"detail":"bad"}""", statusCode = 422)

        val outcome = drainOfflineQueue(repo) {
            error("A refused workout is reviewable on the Exercise screen, not notified")
        }

        assertEquals(ReplayOutcome.DONE, outcome)
        assertEquals(422, queue.snapshot().single().failureStatus)
    }

    @Test fun theRefusalNotificationNeverTellsTheUserToReEnterARetainedEntry() {
        // The entry is RETAINED and drawn as "Needs review" with Retry / Discard. The old copy
        // said it "was discarded. Please re-enter it." — follow that, then tap Retry sync on the
        // row still sitting there, and the day has two entries.
        for (count in listOf(1, 4)) {
            val text = refusedSyncNotificationTitle(count) + " " + refusedSyncNotificationBody(count)
            assertFalse(text, text.contains("discarded"))
            assertFalse(text, text.contains("re-enter"))
            assertTrue(text, text.contains("still saved on this device"))
        }
        assertEquals("The server wouldn't accept an entry", refusedSyncNotificationTitle(1))
        assertEquals("The server wouldn't accept 4 entries", refusedSyncNotificationTitle(4))
        assertEquals("It's still saved on this device. Open DossierMD to retry it or discard it.", refusedSyncNotificationBody(1))
        assertEquals("They're still saved on this device. Open DossierMD to retry them or discard them.", refusedSyncNotificationBody(4))
    }

    // --- Whose 403 is it? --------------------------------------------------------------

    private fun http403(body: String, contentType: String) =
        HttpException(Response.error<Any>(403, body.toResponseBody(contentType.toMediaType())))

    @Test fun aCaptivePortalsHtml403IsNotTheApisOwnRejection() {
        val portal = http403("<html><body>Connect to Wi-Fi</body></html>", "text/html")
        // It IS a 403 — the plain rule still says so, which is why the recovery loop needed a
        // second question before acting on one.
        assertTrue(OfflinePolicy.isSessionRejected(portal))
        assertFalse(OfflinePolicy.isApiRejection(portal))
    }

    @Test fun theApisOwnJson403IsARejection() {
        assertTrue(OfflinePolicy.isApiRejection(http403("""{"detail":"Forbidden"}""", "application/json")))
        assertTrue(
            OfflinePolicy.isApiRejection(
                HttpException(
                    Response.error<Any>(401, """{"detail":"x"}""".toResponseBody("application/json".toMediaType())),
                ),
            ),
        )
    }

    @Test fun aTransportFailureIsNeitherKindOfRejection() {
        val offline = java.io.IOException("DossierMD is offline")
        assertFalse(OfflinePolicy.isSessionRejected(offline))
        assertFalse(OfflinePolicy.isApiRejection(offline))
        assertFalse(OfflinePolicy.isApiRejection(null))
    }
}
