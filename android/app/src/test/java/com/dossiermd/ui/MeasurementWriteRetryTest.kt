package com.dossiermd.ui

import android.annotation.SuppressLint
import androidx.compose.foundation.layout.Column
import androidx.compose.runtime.*
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.unit.height
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.work.Configuration
import androidx.work.impl.WorkManagerImpl
import com.dossiermd.MutableRetryClock
import com.dossiermd.data.*
import com.dossiermd.data.offline.*
import com.dossiermd.ui.theme.ThemeMode
import kotlinx.coroutines.*
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.android.util.concurrent.PausedExecutorService
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.util.concurrent.ConcurrentHashMap
import javax.crypto.spec.SecretKeySpec

/** Real editor → repository → encrypted queue → real replay drain. TWIN: Swift MeasurementWriteRetryTests. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class, shadows = [RecordingReplayWork::class])
@SuppressLint("RestrictedApi")
class MeasurementWriteRetryTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private val clock = MutableRetryClock(wall = System.currentTimeMillis())
    private val key = SecretKeySpec(ByteArray(32) { 7 }, "AES")
    private val workTasks = PausedExecutorService()
    private val workOperations = java.util.concurrent.Executors.newSingleThreadExecutor()
    private val stamp = Instant.parse("2026-10-16T08:15:00Z")
    private val path = "families/$FAMILY_ID/measurements"
    private val members =
        """[{"id":"mem-1","display_name":"Alex","is_self":true,"user_id":"user-1"},{"id":"mem-2","display_name":"Morgan"}]"""
    private var done by mutableIntStateOf(0)
    private val serverRows = ConcurrentHashMap<String, String>()

    @Before fun setup() {
        RecordingReplayWork.scheduled.clear()
        OfflineState.markOnline(); ActivePerson.memberId = "mem-1"
        DateFormatPrefs.timeZone = "Europe/London"
        api = FakeApi().on("families/$FAMILY_ID/members", members)
            .on(path, "[]").on("families/$FAMILY_ID/metric-ranges", "[]")
            // No personal range, so the server delivers the general blood pressure reference.
            .onSummaryPolicies(FAMILY_ID) { _, metric -> if (metric == "blood_pressure") testGeneralBpRange() else null }
        val context = RuntimeEnvironment.getApplication()
        // Pause worker bodies, but let cancellation operations finish before credentials retire.
        WorkManagerImpl.setDelegate(WorkManagerImpl(context, Configuration.Builder()
            .setExecutor(workTasks).setWorkerCoroutineContext(workTasks.asCoroutineDispatcher())
            .setTaskExecutor(workOperations).build()))
    }

    @After fun teardown() {
        try {
            if (::repo.isInitialized) runBlocking {
                stopSessionWorkers(repo)
                repo.tokens.clear()
                repo.tokens.reminderPublication.currentRetirement?.finish()
            }
        } finally {
            WorkManagerImpl.setDelegate(null); workTasks.shutdownNow(); workOperations.shutdownNow()
            api.stop(); OfflineState.markOnline(); ActivePerson.memberId = null
            DateFormatPrefs.timeZone = null
        }
    }

    private fun repository(vaulted: Boolean = true): DossierMDRepository {
        val vault = if (vaulted) OfflineVault(tmp.root, { key }, retryClock = clock)
            .also {
                it.setActiveScope("user-1", FAMILY_ID)
                // Known-offline person reads use the encrypted roster, not the HTTP fixture.
                it.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, members)
            } else null
        return api.repository(vault, OkHttpClient.Builder().retryOnConnectionFailure(false).build()).also {
            runBlocking { it.tokens.save(TokenPair("access", "refresh")) }
        }
    }

    private fun render(theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f) {
        compose.renderScreen(theme = theme, fontScale = fontScale) {
            Column {
                val captures = rememberPendingCaptures(repo, FAMILY_ID, "user-1")
                ParkedCaptureNotice(repo.offlineQueue(), captures.writes, FAMILY_ID)
                CaptureFeedback(repo, captures.writes, FAMILY_ID)
                if (done == 0) PersonReadingScreen(repo, testSession(), "mem-1", { done++ },
                    initialCapturedAt = stamp, initialMetric = "weight")
            }
        }
        compose.awaitText("Save reading")
    }

    private fun enter() {
        compose.onNodeWithContentDescription("Weight value").performTextReplacement("72.5")
        compose.onNodeWithText("Note", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Optional note").performTextReplacement("Fictional note")
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.onNodeWithText("Save reading").performClick()
    }

    private fun loseFirstResponse() {
        api.onMethodResponse(path, "POST") { request ->
            val id = requireNotNull(request.getHeader("Idempotency-Key"))
            val first = serverRows.putIfAbsent(id, request.body.clone().readUtf8()) == null
            if (first) MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST)
            else MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json")
                .setBody("""{"id":"saved-1","idempotent_replay":true}""")
        }
    }

    private fun restorableEditor(): StateRestorationTester {
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            com.dossiermd.ui.theme.DossierMDTheme {
                Column {
                    val captures = rememberPendingCaptures(repo, FAMILY_ID, "user-1")
                    CaptureFeedback(repo, captures.writes, FAMILY_ID)
                    if (done == 0) AddMeasurementDialog("mem-1", {}, {}, defaultMetric = "weight",
                        repo = repo, familyId = FAMILY_ID, userId = "user-1",
                        onCreated = { done++ }, initialCapturedAt = stamp)
                }
            }
        }
        compose.awaitText("Save reading")
        return restoration
    }

    @Test fun recreationAfterVaultlessResponseLossRetriesOriginalBytesAndKey() = runBlocking {
        repo = repository(vaulted = false); loseFirstResponse()
        val restoration = restorableEditor()
        enter(); compose.awaitText(KEYED_WRITE_UNKNOWN)
        val original = api.requestBodies.single { it.first == "POST" }.third
        val originalKey = api.requestIdempotencyKeys.single { it.first == path }.second
        restoration.emulateSavedInstanceStateRestore()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithContentDescription("Weight value").assertIsNotEnabled().assertTextContains("72.5")
        compose.onNodeWithText("Fictional note").assertExists()
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.waitUntilShowing(5_000) { done == 1 }
        Assert.assertEquals(listOf(original, original), api.requestBodies.filter { it.first == "POST" }.map { it.third })
        Assert.assertEquals(listOf(originalKey, originalKey), api.requestIdempotencyKeys.filter { it.first == path }.map { it.second })
        Assert.assertEquals(1, serverRows.size)
    }

    @Test fun recreationDuringSlowEnqueueReconcilesTheOriginalCaptureWithoutAnotherSave() = runBlocking {
        recreateDuringSlowEnqueue(retryBeforeCapture = false)
    }

    @Test fun retryAfterRecreationWhileEnqueueIsStillPendingReusesTheOriginalCapture() = runBlocking {
        recreateDuringSlowEnqueue(retryBeforeCapture = true)
    }

    private suspend fun recreateDuringSlowEnqueue(retryBeforeCapture: Boolean) {
        val started = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val gate = java.util.concurrent.atomic.AtomicBoolean(false)
        val vault = OfflineVault(tmp.root, {
            if (gate.get()) {
                started.countDown()
                check(release.await(5, java.util.concurrent.TimeUnit.SECONDS))
            }
            key
        }, retryClock = clock).also { it.setActiveScope("user-1", FAMILY_ID) }
        repo = api.repository(vault)
        repo.tokens.save(TokenPair("access", "refresh"))
        OfflineState.markOffline(null)
        val restoration = restorableEditor()
        try {
            gate.set(true); enter()
            compose.waitUntilShowing(5_000) { started.count == 0L }
            restoration.emulateSavedInstanceStateRestore()
            compose.onNodeWithContentDescription("Weight value").assertIsNotEnabled().assertTextContains("72.5")
            if (retryBeforeCapture) compose.onNodeWithText("Retry", substring = false).performClick()
            release.countDown()
            compose.waitUntilShowing(5_000) { done == 1 }
            compose.awaitText(MEASUREMENT_CAPTURE_RECEIPT)
            val original = repo.offlineQueue()!!.snapshot().single()
            Assert.assertTrue(original.bodyJson.contains("Fictional note"))
            Assert.assertEquals(clock.wall, original.capturedAtEpochMs)
            Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
            Assert.assertEquals(1, done)
        } finally { release.countDown() }
    }

    @Test fun restorationAfterSessionReplacementDoesNotRestoreThePreviousOwnersAttemptOrDraft() = runBlocking {
        repo = repository(vaulted = false); loseFirstResponse()
        val restoration = restorableEditor()
        enter(); compose.awaitText(KEYED_WRITE_UNKNOWN)
        repo.tokens.clear(); repo.tokens.save(TokenPair("replacement", "replacement"))
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithContentDescription("Weight value").assertIsEnabled()
        compose.onNodeWithText("72.5", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Fictional note").assertDoesNotExist()
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
        Assert.assertEquals(0, done)
        Assert.assertEquals(1, api.requestBodies.count { it.first == "POST" })
    }

    private suspend fun awaitReplayAcknowledgement(queue: OfflineQueue) {
        withTimeout(5_000) {
            while (queue.projectionSnapshot().none { it.confirmedId == "saved-1" }) delay(10)
        }
    }

    @Test fun committedReadingResponseLostRetrySyncShowsOneSavedReading() = runBlocking {
        repo = repository(); loseFirstResponse(); render(); enter()
        compose.awaitText(MEASUREMENT_CAPTURE_RECEIPT)
        compose.waitUntilShowing(5_000) { serverRows.size == 1 && OfflineState.offline }
        val queue = repo.offlineQueue()!!
        val original = queue.snapshot().single()
        Assert.assertEquals(1, done)
        Assert.assertEquals(original.bodyJson, serverRows[original.idempotencyKey])
        compose.onNodeWithText("Retry sync", substring = false).performClick()
        // Advancement depends on the actual button scheduling replacement replay work.
        // Removing USER_RETRY scheduling must fail here, before the worker body can run.
        compose.waitUntilShowing(5_000) { RecordingReplayWork.scheduled.isNotEmpty() }
        val scheduled = RecordingReplayWork.scheduled.single()
        Assert.assertEquals("mm-offline-replay", scheduled.name)
        Assert.assertEquals(androidx.work.ExistingWorkPolicy.REPLACE, scheduled.policy)
        Assert.assertTrue(scheduled.tags.contains(ReplayWorker::class.java.name))
        // WorkManager's executor is paused. Now advance that request's real worker body.
        val drain = launch(Dispatchers.IO) { drainOfflineQueue(repo) {} }
        awaitReplayAcknowledgement(queue)
        Assert.assertEquals(listOf(original.bodyJson, original.bodyJson),
            api.requestBodies.filter { it.first == "POST" && it.second == path }.map { it.third })
        Assert.assertEquals(listOf(original.idempotencyKey, original.idempotencyKey),
            api.requestIdempotencyKeys.filter { it.first == path }.map { it.second })
        Assert.assertEquals(1, serverRows.size)
        Assert.assertEquals("saved-1", queue.projectionSnapshot().single().confirmedId)
        compose.awaitText("Saved")
        Assert.assertTrue(repo.hasSession())
        drain.join()
    }

    @Test fun responseLossRestartReusesEncryptedCapture() = runBlocking {
        repo = repository(); loseFirstResponse()
        val body = MeasurementCreate("mem-1", "weight", 72.5, measured_at = stamp.toString(), notes = "Fictional note")
        val json = com.google.gson.Gson().toJson(body)
        val outcome = withContext(CaptureIdentity("w2a-measurement-0001", capturedAtEpochMs = clock.wall,
            ownerGeneration = repo.tokens.formEpoch.value)) {
            repo.logMeasurement(FAMILY_ID, body, confirmOffline = false, frozenBodyJson = json)
        }
        Assert.assertEquals(QuickLogOutcome.CAPTURED, outcome)
        withTimeout(5_000) { while (!OfflineState.offline || serverRows.size != 1) delay(10) }
        val original = repo.offlineQueue()!!.snapshot().single()
        // A fresh vault/repository over the same encrypted files and software key.
        repo = repository()
        val reopened = repo.offlineQueue()!!
        Assert.assertEquals(original, reopened.snapshot().single())
        val drain = launch(Dispatchers.IO) { drainOfflineQueue(repo) {} }
        awaitReplayAcknowledgement(reopened); drain.join()
        Assert.assertEquals(listOf(json, json), api.requestBodies.filter { it.first == "POST" }.map { it.third })
        Assert.assertEquals(1, serverRows.size)
        val confirmed = reopened.projectionSnapshot().single()
        Assert.assertEquals(original.capturedAtEpochMs, confirmed.capturedAtEpochMs)
        Assert.assertEquals(original.idempotencyKey, confirmed.idempotencyKey)
        Assert.assertFalse(confirmed.willReplay); Assert.assertTrue(repo.hasSession())
    }

    private fun unknown(theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f) {
        repo = repository(vaulted = false)
        api.onMethod(path, "POST", """{"detail":"Synthetic unavailable"}""", 503)
        render(theme, fontScale); enter()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithContentDescription("Weight value").assertIsNotEnabled().assertTextContains("72.5")
        compose.onNodeWithText("Fictional note").assertExists()
        compose.onNodeWithText("Retry", substring = false).assertIsEnabled()
        // ONE live region speaks for the save. The log dialog's capture line is the only other one
        // (its offer/verdict is a polite region), and it never carries the
        // save's outcome.
        val live = SemanticsMatcher.keyIsDefined(SemanticsProperties.LiveRegion)
        compose.onAllNodes(live and hasText(KEYED_WRITE_UNKNOWN)).assertCountEquals(1)
        compose.onAllNodes(live and hasAnyDescendant(hasText(RangeCopy.NO_RANGE_YET))).assertCountEquals(1)
        compose.onAllNodes(live).assertCountEquals(2)
    }

    // While a reading's save is unresolved the whole form is
    // locked, the capture line's "Choose a range" included. TWIN: iOS `.disabled(editsLocked)`.
    @Test fun anUnresolvedSaveDisablesTheRangeOffer() {
        unknown()
        compose.onNodeWithText(RangeCopy.NO_RANGE_YET).assertExists()
        compose.onNodeWithContentDescription("Choose a range for Weight").assertIsNotEnabled()
    }

    @Test fun unknownRetryGolden() { unknown(); compose.capture("measurement-write-unknown-retry") }
    @Test fun unknownRetryLargeDarkGolden() {
        unknown(ThemeMode.DARK, 1.5f); compose.capture("measurement-write-unknown-retry-large-dark")
    }
    @Test fun queuedWaitingSyncGolden() {
        repo = repository(); OfflineState.markOffline(null); render()
        Assert.assertTrue(OfflineState.offline)
        Assert.assertFalse(api.requests.contains("GET families/$FAMILY_ID/members"))
        enter()
        compose.waitUntilShowing(5_000) { done == 1 }
        compose.awaitText(MEASUREMENT_CAPTURE_RECEIPT)
        compose.onNodeWithText("Save reading").assertDoesNotExist()
        compose.onNodeWithText("Retry sync", substring = false).assertIsEnabled()
        val captured = runBlocking { repo.offlineQueue()!!.snapshot().single() }
        val body = com.google.gson.Gson().fromJson(captured.bodyJson, MeasurementCreate::class.java)
        Assert.assertEquals("mem-1", body.member_id)
        Assert.assertEquals(72.5, body.value, 0.0)
        Assert.assertEquals("Fictional note", body.notes)
        Assert.assertTrue(OfflineState.offline)
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" && it.second == path })
        compose.capture("measurement-write-queued-waiting-sync")
    }
    @Test fun expiredReviewGolden() = runBlocking {
        repo = repository()
        val queue = repo.offlineQueue()!!
        queue.enqueue(OfflineQueue.PendingWrite("expired-reading", "measurement", FAMILY_ID, "measurements",
            """{"member_id":"mem-1","metric_type":"weight","value":72.5,"notes":"Fictional note","measured_at":"2026-10-16T08:15:00Z"}""",
            clock.wall - OfflinePolicy.QUEUE_RETRY_MAX_AGE_MS))
        queue.prepareForSend("expired-reading", clock.wall)
        done = 1
        compose.renderScreen {
            val captures = rememberPendingCaptures(repo, FAMILY_ID, "user-1")
            Column { ParkedCaptureNotice(repo.offlineQueue(), captures.writes, FAMILY_ID); CaptureFeedback(repo, captures.writes, FAMILY_ID) }
        }
        compose.awaitText(KEYED_WRITE_EXPIRED)
        compose.onNodeWithText("Retry sync", substring = false).assertDoesNotExist()
        compose.capture("measurement-write-expired-review")

        // An entry too old to send can be removed, one at a time and only after a confirmation.
        compose.onNodeWithText("1 saved entry needs history review").performClick()
        val discard = "Discard Measurement · ${fmtInstant(clock.wall - OfflinePolicy.QUEUE_RETRY_MAX_AGE_MS)}"
        compose.onNodeWithContentDescription(discard).performClick()
        compose.awaitText("Discard this measurement?")
        compose.onNodeWithText("Cancel").performClick()
        Assert.assertEquals(1, queue.snapshot().size)
        compose.onNodeWithContentDescription(discard).performClick()
        compose.awaitText("Discard this measurement?")
        compose.onNode(androidx.compose.ui.test.hasText("Discard") and
            androidx.compose.ui.test.hasContentDescription(discard).not()).performClick()
        compose.waitUntilShowing(5_000) { runBlocking { queue.snapshot().isEmpty() } }
    }

    @Test fun failedEnqueueKeepsEditableFieldsAndDoesNotClaimCapture() = runBlocking {
        repo = repository(); java.io.File(tmp.root, "user-1/queue.bin.tmp").mkdirs(); render(); enter()
        compose.awaitText("Could not save on this device. Your details are still here.")
        compose.onNodeWithContentDescription("Weight value").assertIsEnabled().assertTextContains("72.5")
        compose.onNodeWithText("Fictional note").assertExists()
        Assert.assertEquals(0, done)
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
        Assert.assertTrue(repo.offlineQueue()!!.snapshot().isEmpty())
    }

    @Test fun spentCaptureRequiresReviewAndRetainsItsOriginalDetails() = runBlocking {
        repo = repository()
        api.onMethod(path, "POST", """{"detail":"Replay no longer exists"}""", 404)
        render(); enter()
        compose.awaitText(KEYED_WRITE_SPENT)
        compose.onNodeWithText("Fictional note").assertExists()
        compose.onNodeWithText("Retry sync", substring = false).assertDoesNotExist()
        compose.onNodeWithText("I've checked saved history").performClick()
        compose.awaitText("Starting a new entry could create a duplicate if the earlier save completed.")
        val retained = repo.offlineQueue()!!.snapshot().single()
        Assert.assertEquals(404, retained.failureStatus)
        Assert.assertEquals(1, api.requestBodies.count { it.first == "POST" })
    }

    @Test fun ownerReplacementDuringARealSendClearsDraftAndSuppressesLatePublication() = runBlocking {
        repo = repository(vaulted = false)
        val release = java.util.concurrent.CountDownLatch(1)
        api.onMethodResponse(path, "POST") {
            release.await(5, java.util.concurrent.TimeUnit.SECONDS)
            MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json")
                .setBody("""{"id":"old-owner-reading"}""")
        }
        var user by mutableStateOf("user-1")
        compose.renderScreen {
            Column {
                val captures = rememberPendingCaptures(repo, FAMILY_ID, user)
                CaptureFeedback(repo, captures.writes, FAMILY_ID)
                AddMeasurementDialog("mem-1", {}, {}, defaultMetric = "weight", repo = repo,
                    familyId = FAMILY_ID, userId = user, onCreated = { done++ }, initialCapturedAt = stamp)
            }
        }
        compose.awaitText("Save reading")
        try {
            enter()
            compose.waitUntilShowing(5_000) { api.requestBodies.any { it.first == "POST" } }
            repo.tokens.clear(); repo.tokens.save(TokenPair("replacement-access", "replacement-refresh"))
            compose.runOnIdle { user = "user-2" }
            compose.onNodeWithContentDescription("Weight value").assertIsEnabled()
            compose.onNodeWithText("72.5", substring = false).assertDoesNotExist()
            compose.onNodeWithText("Fictional note").assertDoesNotExist()
            release.countDown()
            compose.waitUntilShowing(5_000) { api.requestBodies.count { it.first == "POST" } == 1 }
            compose.waitForIdle()
            Assert.assertEquals(0, done)
            compose.onNodeWithText("Saved", substring = false).assertDoesNotExist()
            compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
            compose.onNodeWithText(MEASUREMENT_CAPTURE_RECEIPT).assertDoesNotExist()
        } finally { release.countDown() }
    }

    @Test fun multipleLongReceiptsRemainScrollableWithoutHidingTheCurrentScreenAtLargeText(): Unit = runBlocking {
        repo = repository()
        repeat(8) { index ->
            val body = MeasurementCreate("mem-1", "weight", 72.5, notes = "Fictional long note ".repeat(50))
            repo.offlineQueue()!!.enqueue(OfflineQueue.PendingWrite("backlog-$index", "measurement", FAMILY_ID,
                "measurements", com.google.gson.Gson().toJson(body), clock.wall))
        }
        compose.renderScreen(fontScale = 1.5f) {
            Column {
                val captures = rememberPendingCaptures(repo, FAMILY_ID, "user-1")
                CaptureFeedback(repo, captures.writes, FAMILY_ID)
                androidx.compose.material3.TextButton(onClick = {}) { androidx.compose.material3.Text("Current screen action") }
            }
        }
        compose.waitUntilShowing(5_000) { compose.onAllNodesWithText("Retry sync").fetchSemanticsNodes().size == 8 }
        Assert.assertTrue(compose.onNodeWithTag("measurement-capture-feedback").getUnclippedBoundsInRoot().height.value <= 240f)
        compose.onNodeWithText("Current screen action").assertIsDisplayed()
        compose.onAllNodesWithText("Retry sync").onLast().performScrollTo().assertIsDisplayed()
    }
}

/** Observe the public scheduling boundary and forward unchanged; no Room/WorkDatabase access. */
@org.robolectric.annotation.Implements(value = WorkManagerImpl::class, isInAndroidSdk = false)
class RecordingReplayWork {
    @org.robolectric.annotation.RealObject private lateinit var real: WorkManagerImpl
    data class Scheduled(val name: String, val policy: androidx.work.ExistingWorkPolicy, val tags: Set<String>)
    companion object {
        val scheduled = java.util.concurrent.CopyOnWriteArrayList<Scheduled>()
    }
    @org.robolectric.annotation.Implementation
    fun enqueueUniqueWork(name: String, policy: androidx.work.ExistingWorkPolicy,
        work: List<androidx.work.OneTimeWorkRequest>,
    ): androidx.work.Operation {
        scheduled.add(Scheduled(name, policy, work.single().tags))
        return org.robolectric.shadow.api.Shadow.directlyOn(real, WorkManagerImpl::class.java, "enqueueUniqueWork",
            org.robolectric.util.ReflectionHelpers.ClassParameter.from(String::class.java, name),
            org.robolectric.util.ReflectionHelpers.ClassParameter.from(androidx.work.ExistingWorkPolicy::class.java, policy),
            org.robolectric.util.ReflectionHelpers.ClassParameter.from(List::class.java, work))
    }
}
