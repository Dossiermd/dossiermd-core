package com.dossiermd.notify

import android.app.Application
import android.app.Notification
import android.app.NotificationManager
import android.content.Context
import androidx.test.core.app.ApplicationProvider
import androidx.work.Configuration
import androidx.work.Data
import androidx.work.ForegroundUpdater
import androidx.work.ListenableWorker
import androidx.work.ProgressUpdater
import androidx.work.WorkerFactory
import androidx.work.WorkerParameters
import androidx.work.WorkInfo
import androidx.work.WorkManager
import androidx.work.impl.utils.taskexecutor.WorkManagerTaskExecutor
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Me
import com.dossiermd.data.MemberDto
import com.dossiermd.data.NextDueOut
import com.dossiermd.data.NotificationOut
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.UnitDto
import com.dossiermd.data.UsageOut
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.ReplayWorker
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.realApp
import com.dossiermd.ui.testSession
import java.io.Closeable
import java.nio.file.Files
import java.time.Clock
import java.time.Instant
import java.time.ZoneOffset
import java.util.UUID
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executor
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import com.dossiermd.awaitWithTimeout
import com.dossiermd.awaitRetiredWithTimeout
import com.dossiermd.joinWithTimeout
import com.dossiermd.runBlockingWithTimeout
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.test.runTest
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.Implementation
import org.robolectric.annotation.Implements
import org.robolectric.shadows.ShadowNotificationManager

// TWIN: iOS ReminderPollTests / ReplayDrainTests. Real workers, parked API/OS boundaries.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = Application::class,
    shadows = [ReminderPollTest.Delivery::class])
class ReminderPollTest {
    @Implements(NotificationManager::class)
    class Delivery : ShadowNotificationManager() {
        @Implementation public override fun notify(tag: String?, id: Int, notification: Notification) {
            insideNotify?.invoke(id)
            super.notify(tag, id, notification)
        }
        companion object { @Volatile var insideNotify: ((Int) -> Unit)? = null }
    }

    @Test fun oldWorkCannotPublishAfterAnyExit() = runTest {
        for (exit in Exit.entries) for (point in ParkPoint.entries) {
            ReminderPollFixture().use { f ->
                f.seedShown("seed-old")
                val work = f.start(point, ignoreCancellation = true)
                f.awaitEntered(work)
                f.begin(exit)
                f.finishTeardown()
                f.release.complete(Unit)
                work.awaitRetiredWithTimeout()
                assertTrue("$exit/$point", f.shadeIds().isEmpty())
                assertTrue("$exit/$point", f.tokens.shownNotificationIds().isEmpty())
                assertEquals("$exit/$point", 0, f.armedOldWakes())
            }
        }
    }

    @Test fun familyABACannotReuseTheFirstLease() = runTest {
        ReminderPollFixture().use { f ->
            val first = f.lease()
            val entered = CountDownLatch(1)
            val release = CountDownLatch(1)
            f.publication.delivery.beforeEffect = { entered.countDown(); check(release.await(10, TimeUnit.SECONDS)) }
            val old = f.scope.async { f.publication.publish("same-id", first) { error("retired ABA lease published") } }
            try {
                assertTrue(entered.await(10, TimeUnit.SECONDS))
                f.adopt("family-2")
                f.adopt(FAMILY_ID)
                f.publication.delivery.beforeEffect = null
                assertTrue(f.publication.publish("same-id", f.lease()) { f.notify("same-id"); true })
            } finally { release.countDown() }
            assertFalse(old.awaitWithTimeout())
            assertEquals(setOf("same-id"), f.tokens.shownNotificationIds())
            assertEquals(setOf("same-id".hashCode()), f.shadeIds())
        }
    }

    @Test fun sameSessionRotationStillPosts() = runTest {
        ReminderPollFixture().use { f ->
            val lease = f.lease()
            val work = f.start(ParkPoint.FEED, ignoreCancellation = false)
            f.awaitEntered(work)
            assertTrue(f.tokens.saveRefreshed(requireNotNull(f.tokens.refreshOwner()), TokenPair("rotated", "rotated-refresh")))
            f.release.complete(Unit)
            work.awaitWithTimeout()
            assertEquals(lease, f.lease())
            assertEquals(setOf("n-$FAMILY_ID"), f.tokens.shownNotificationIds())
            assertEquals(setOf("n-$FAMILY_ID".hashCode()), f.shadeIds())
            assertEquals(listOf(3_630_000L), f.armedWakeDelays())
        }
    }

    /** The phone runs ten minutes fast, so by its clock the next reminder is already past. */
    @Test fun aPhoneClockThatRunsAheadStillWakesAtTheServersTime() = runTest {
        ReminderPollFixture().use { f ->
            f.clock = Clock.fixed(Instant.parse("2026-10-19T12:08:00Z"), ZoneOffset.UTC)
            f.serverDate = "Mon, 19 Oct 2026 11:58:00 GMT"
            val work = f.start(ParkPoint.NEXT_DUE, ignoreCancellation = false)
            f.awaitEntered(work)
            f.release.complete(Unit)
            work.awaitWithTimeout()
            assertEquals(listOf(150_000L), f.armedWakeDelays())
        }
    }

    @Test fun notifyAndShownCommitCannotStraddleTeardown() = runTest {
        ReminderPollFixture().use { f ->
            // Park on the IO dispatcher immediately before publication acquires its monitor.
            val entered = CountDownLatch(1)
            val release = CountDownLatch(1)
            val lease = f.lease()
            f.publication.delivery.beforeEffect = { entered.countDown(); assertTrue(release.await(10, TimeUnit.SECONDS)) }
            val write = f.scope.async { f.publication.publish("late", lease) { f.notify("late"); true } }
            try {
                assertTrue(entered.await(10, TimeUnit.SECONDS))
                f.begin(Exit.FAMILY)
                f.finishTeardown()
            } finally { release.countDown() }
            assertFalse(write.awaitWithTimeout())
            assertTrue(f.shadeIds().isEmpty())
            assertTrue(f.tokens.shownNotificationIds().isEmpty())
        }
    }

    @Test fun teardownWaitsForNotifyAlreadyInsideTheMonitor() = runTest {
        ReminderPollFixture().use { f ->
            val entered = CountDownLatch(1)
            val release = CountDownLatch(1)
            val retiring = CountDownLatch(1)
            val lease = f.lease()
            val write = f.scope.async {
                f.publication.publish("accepted", lease) {
                    entered.countDown()
                    assertTrue(release.await(10, TimeUnit.SECONDS))
                    f.notify("accepted"); true
                }
            }
            assertTrue(entered.await(10, TimeUnit.SECONDS))
            val drain = f.scope.async { retiring.countDown(); f.publication.retire().finish() }
            try {
                assertTrue(retiring.await(10, TimeUnit.SECONDS))
                assertFalse("notify still owns the commit monitor", drain.isCompleted)
            } finally { release.countDown() }
            assertTrue(write.awaitWithTimeout())
            drain.awaitWithTimeout()
            assertTrue(f.shadeIds().isEmpty())
            assertTrue(f.tokens.shownNotificationIds().isEmpty())
        }
    }

    @Test fun equalGenerationsFromDifferentTokenStoresCannotShareALease() = runTest {
        ReminderPollFixture().use { f ->
            val first = TokenStore(f.context, apiBase = { f.api.baseUrl })
            val second = TokenStore(f.context, apiBase = { f.api.baseUrl })
            val scope = ReminderScope("user-1", FAMILY_ID)
            assertTrue(first.reminderPublication.bind(scope, requireNotNull(first.reminderAdoptionIdentity())))
            assertTrue(second.reminderPublication.bind(scope, requireNotNull(second.reminderAdoptionIdentity())))
            val a = requireNotNull(first.reminderPublication.capture())
            val b = requireNotNull(second.reminderPublication.capture())
            assertEquals(a.identity, b.identity)
            assertEquals(a.teardownGeneration, b.teardownGeneration)
            assertFalse(second.reminderPublication.publish("foreign", a) { error("another store's lease published") })
            assertTrue(second.reminderPublication.publish("owned", b) { f.notify("owned"); true })
            assertEquals(setOf("owned"), f.tokens.shownNotificationIds())
        }
    }

    @Test fun deniedSubmissionDoesNotRecordShownId() = runTest {
        ReminderPollFixture().use { f ->
            assertFalse(f.publication.publish("denied", f.lease()) { false })
            assertTrue(f.tokens.shownNotificationIds().isEmpty())
        }
    }

    @Test fun lateWorkerCannotBindAfterHeadlessBootstrap() = runTest {
        ReminderPollFixture(adopted = false).use { f ->
            val work = f.start(ParkPoint.SESSION, ignoreCancellation = true)
            f.awaitEntered(work)
            f.begin(Exit.FAMILY)
            f.finishTeardown()
            f.release.complete(Unit)
            work.awaitRetiredWithTimeout()
            assertNull(f.publication.capture())
            assertTrue(f.shadeIds().isEmpty())
            assertEquals(0, f.armedOldWakes())
        }
    }

    @Test fun newHeadlessSessionCanBindAndPoll() = runTest {
        ReminderPollFixture(adopted = false).use { f ->
            f.runLive()
            assertEquals(FAMILY_ID, f.lease().scope.familyId)
            assertEquals(listOf(FAMILY_ID), f.feeds.toList())
            assertEquals(setOf("n-$FAMILY_ID"), f.tokens.shownNotificationIds())
            assertEquals(listOf(3_630_000L), f.armedWakeDelays())
        }
    }

    @Test fun liveNextDueArmsTheSameFutureFixture() = runTest {
        ReminderPollFixture().use { f ->
            val work = f.start(ParkPoint.NEXT_DUE, ignoreCancellation = true)
            f.awaitEntered(work)
            f.release.complete(Unit)
            work.awaitWithTimeout()
            assertEquals(listOf(3_630_000L), f.armedWakeDelays())
        }
    }

    @Test fun oldNextDueCannotReplaceTheNewFamilysWake() = runTest {
        ReminderPollFixture().use { f ->
            val old = f.start(ParkPoint.NEXT_DUE, ignoreCancellation = true)
            f.awaitEntered(old)
            f.adopt("family-2")
            f.runLive()
            val newWakes = f.active("reminder-next-due").map { it.id }
            f.release.complete(Unit)
            old.awaitRetiredWithTimeout()
            assertEquals(newWakes, f.active("reminder-next-due").map { it.id })
            assertEquals(listOf(3_630_000L), f.armedWakeDelays())
            assertEquals(setOf("n-family-2"), f.tokens.shownNotificationIds())
        }
    }

    @Test fun productionWorkerUsesAdoptedNonDefaultFamily() = runTest {
        ReminderPollFixture().use { f ->
            f.adopt("family-2")
            f.runLive()
            assertEquals(listOf("family-2"), f.members.toList())
            assertEquals(listOf("family-2"), f.feeds.toList())
            assertEquals(listOf("family-2"), f.nextDue.toList())
            assertEquals(setOf("n-family-2"), f.tokens.shownNotificationIds())
            assertEquals(setOf("n-family-2".hashCode()), f.shadeIds())
            assertEquals(listOf(3_630_000L), f.armedWakeDelays())
        }
    }

    @Test fun aRemovedAdoptedFamilyCannotPublishTheRepositoryFallback() = runTest {
        ReminderPollFixture().use { f ->
            f.adopt("family-2")
            f.availableFamilies = listOf(testSession().me.units.single())
            f.runLive()
            assertTrue(f.feeds.isEmpty())
            assertTrue(f.nextDue.isEmpty())
            assertTrue(f.shadeIds().isEmpty())
        }
    }

    @Test fun staleResumeCannotRecreatePeriodicOrImmediateWork() = runTest {
        ReminderPollFixture().use { f ->
            val old = f.lease()
            val entered = CountDownLatch(1)
            val release = CountDownLatch(1)
            f.publication.delivery.beforeEffect = { entered.countDown(); check(release.await(10, TimeUnit.SECONDS)) }
            val resume = f.scope.async { resumeReminderPolling(f.app, f.repo, old) }
            try {
                assertTrue(entered.await(10, TimeUnit.SECONDS))
                f.adopt("family-2")
            } finally { release.countDown() }
            resume.awaitWithTimeout()
            assertTrue(f.active("mm-reminders").isEmpty())
            assertTrue(f.active("mm-reminders-now").isEmpty())
        }
    }

    @Test fun ownerStampDistinguishesRetainedPendingIntentsForTheSameReminder() = runTest {
        ReminderPollFixture().use { f ->
            f.runLive()
            val manager = f.context.getSystemService(NotificationManager::class.java)
            val oldPending = manager.activeNotifications.single().notification.actions.single().actionIntent
            val oldStamp = org.robolectric.Shadows.shadowOf(oldPending).savedIntent.getStringExtra(SupplementActionReceiver.EXTRA_OWNER)
            f.adopt("family-2"); f.adopt(FAMILY_ID)
            f.runLive()
            val newPending = manager.activeNotifications.single().notification.actions.single().actionIntent
            assertNotEquals(oldPending, newPending)
            assertEquals(oldStamp, org.robolectric.Shadows.shadowOf(oldPending).savedIntent.getStringExtra(SupplementActionReceiver.EXTRA_OWNER))
            assertEquals(f.lease().requestOwnerStamp,
                org.robolectric.Shadows.shadowOf(newPending).savedIntent.getStringExtra(SupplementActionReceiver.EXTRA_OWNER))
        }
    }

    @Test fun aWorkerDeniedNotificationPermissionDoesNotRecordShownIds() = runTest {
        ReminderPollFixture().use { f ->
            org.robolectric.Shadows.shadowOf(f.context as Application).denyPermissions(android.Manifest.permission.POST_NOTIFICATIONS)
            f.runLive()
            assertTrue(f.shadeIds().isEmpty())
            assertTrue(f.tokens.shownNotificationIds().isEmpty())
        }
    }

    @Test fun liveReplayPostsOneNoticeAndRetainsTheRefusedRowWithoutShownIds() = runTest {
        ReminderPollFixture().use { f ->
            f.refusedReplay()
            assertEquals(setOf(48_0043), f.shadeIds())
            assertEquals(404, f.repo.offlineQueue()!!.snapshot().single().failureStatus)
            assertTrue(f.tokens.shownNotificationIds().isEmpty())
        }
    }

    @Test fun aDoseTheFeedNoLongerListsLeavesTheShade() = runTest {
        ReminderPollFixture().use { f ->
            f.runLive()
            f.notify("appointment") // CHANNEL_REMINDERS: not this rule's
            f.runLive()
            assertEquals("still listed", setOf("n-$FAMILY_ID".hashCode(), "appointment".hashCode()), f.shadeIds())
            f.offline = true
            f.runLive()
            assertEquals("an unread feed proves nothing", 2, f.shadeIds().size)
            f.offline = false; f.feedEmpty = true
            f.runLive()
            assertEquals(setOf("appointment".hashCode()), f.shadeIds())
            f.feedEmpty = false
            f.runLive()
            assertEquals("a snoozed dose comes back", 2, f.shadeIds().size)
        }
    }

    /** A sign-in cut off before the last session's notices were cleared: the next start clears them, and
     *  a "✓ Taken" on one of them is refused. */
    @Test fun aSignInCutOffBeforeTheCleanupFinishesItOnTheNextStart() = runTest {
        ReminderPollFixture().use { f ->
            f.runLive()
            val oldStamp = f.lease().requestOwnerStamp
            // The clean-up is parked where the process would have died, just before the shade is cleared.
            val release = CountDownLatch(1)
            f.publication.delivery.beforeClear = { release.await(10, TimeUnit.SECONDS) }
            try {
                withContext(Dispatchers.IO) { f.tokens.save(TokenPair("access-2", "header.payload.signature-2")) }
                assertEquals(setOf("n-$FAMILY_ID".hashCode()), f.shadeIds())
                val next = TokenStore(f.context, apiBase = { f.api.baseUrl })
                assertTrue(f.shadeIds().isEmpty())
                assertTrue(next.shownNotificationIds().isEmpty())
                assertNotNull(next.reminderIdentity())
                assertEquals(ReminderActionOwner.Rejected, next.reminderPublication.captureActionOwner(FAMILY_ID, oldStamp))
                assertTrue(next.reminderPublication.bind(ReminderScope("user-1", FAMILY_ID), requireNotNull(next.reminderAdoptionIdentity())))
                assertEquals(ReminderActionOwner.Rejected, next.reminderPublication.captureActionOwner(FAMILY_ID, oldStamp))
            } finally { release.countDown() }
            f.finishTeardown()
        }
    }

    /** The usual sign-in, after a sign-out: nothing is left to clear, so the next start keeps its notices. */
    @Test fun aFinishedSignInLeavesNothingToClear() = runTest {
        ReminderPollFixture().use { f ->
            f.runLive()
            TokenStore(f.context, apiBase = { f.api.baseUrl }).also {
                assertEquals(setOf("n-$FAMILY_ID".hashCode()), f.shadeIds())
                assertTrue(it.reminderPublication.captureActionOwner(FAMILY_ID, "earlier") is ReminderActionOwner.Unbound)
            }
            // Straight over a live session: its own clean-up removes the mark.
            withContext(Dispatchers.IO) { f.tokens.save(TokenPair("access-2", "header.payload.signature-2")) }
            f.finishTeardown()
            f.notify("new")
            TokenStore(f.context, apiBase = { f.api.baseUrl })
            assertEquals(setOf("new".hashCode()), f.shadeIds())
        }
    }

    @Test fun unadoptedReplayRetainsTheRowWithoutAnOsNotice() = runTest {
        ReminderPollFixture(adopted = false).use { f ->
            f.refusedReplay()
            assertTrue(f.shadeIds().isEmpty())
            assertEquals(404, f.repo.offlineQueue()!!.snapshot().single().failureStatus)
        }
    }

    @Test fun retiredReplayCannotPostItsRefusalNotice() = runTest {
        for (exit in Exit.entries) ReminderPollFixture().use { f ->
            val entered = CountDownLatch(1)
            val release = CountDownLatch(1)
            f.publication.delivery.beforeEffect = { entered.countDown(); assertTrue(release.await(10, TimeUnit.SECONDS)) }
            val work = f.scope.async { f.refusedReplay() }
            try {
                assertTrue(entered.await(10, TimeUnit.SECONDS))
                f.begin(exit)
                f.finishTeardown()
            } finally { release.countDown() }
            work.awaitWithTimeout()
            assertTrue("$exit", f.shadeIds().isEmpty())
            assertTrue(f.tokens.shownNotificationIds().isEmpty())
        }
    }

    @Test fun replayNotifyInsideTheMonitorIsClearedBeforeTeardownFinishes() = runTest {
        ReminderPollFixture().use { f ->
            val entered = CountDownLatch(1)
            val release = CountDownLatch(1)
            val retiring = CountDownLatch(1)
            Delivery.insideNotify = { id ->
                if (id == 48_0043) { entered.countDown(); assertTrue(release.await(10, TimeUnit.SECONDS)) }
            }
            val work = f.scope.async { f.refusedReplay() }
            assertTrue(entered.await(10, TimeUnit.SECONDS))
            val drain = f.scope.async { retiring.countDown(); f.publication.retire().finish() }
            try {
                assertTrue(retiring.await(10, TimeUnit.SECONDS))
                assertFalse(drain.isCompleted)
            } finally { release.countDown() }
            work.awaitWithTimeout(); drain.awaitWithTimeout()
            assertTrue(f.shadeIds().isEmpty())
            assertTrue(f.tokens.shownNotificationIds().isEmpty())
        }
    }
}

internal enum class Exit { LOGOUT, LOCK, FAMILY, DURESS }
internal enum class ParkPoint { SESSION, FEED, WIDGETS, NEXT_DUE }

/** Real repository/default family selection, real Worker, real NotificationManager and WM database.
 *  API suspension is the only fake; a NonCancellable answer proves cancellation alone is insufficient. */
internal class ReminderPollFixture(adopted: Boolean = true, appContext: Context? = null) : Closeable {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    val context: Context = ApplicationProvider.getApplicationContext<Application>()
    val api = FakeApi().strict()
    val tokens = TokenStore(context, apiBase = { api.baseUrl })
    val publication get() = tokens.reminderPublication
    var entered = CompletableDeferred<Unit>()
        private set
    var release = CompletableDeferred<Unit>()
        private set
    private var parked: ParkPoint? = null
    var currentUserId = "user-1"
    private var ignoreCancellation = false
    private val workers = mutableListOf<Deferred<ListenableWorker.Result>>()
    private val gateTimeouts = java.util.concurrent.ConcurrentLinkedQueue<ParkPoint>()
    val members = java.util.concurrent.CopyOnWriteArrayList<String>()
    val feeds = java.util.concurrent.CopyOnWriteArrayList<String>()
    val nextDue = java.util.concurrent.CopyOnWriteArrayList<String>()
    /** What the regimen read answers; null fails it. */
    @Volatile var regimen: List<SupplementOut>? = null
    @Volatile var offline = false
    @Volatile var removedFromFamily = false
    @Volatile var doseTime: String? = null
    @Volatile var dueOn: String? = null
    /** The doses the server holds for the day asked about. */
    @Volatile var intakes: List<SupplementIntakeOut> = emptyList()
    @Volatile var stalled = false
    @Volatile var regimenStalled = false
    @Volatile var feedEmpty = false
    /** The next-due answer's `Date` header; null leaves it out. */
    @Volatile var serverDate: String? = null
    var availableFamilies = testSession().me.units + UnitDto("family-2", "Other fictional family")
    private val dir = Files.createTempDirectory("reminder-poll-").toFile()
    val vault = OfflineVault(dir) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
    private val service = object : ApiService by api.service() {
        override suspend fun me(): Me { gate(ParkPoint.SESSION); return testSession().me.copy(id = currentUserId, units = availableFamilies) }
        override suspend fun members(familyId: String): List<MemberDto> {
            members += familyId
            return listOf(MemberDto("mem-1", "Fictional patient", is_self = true),
                MemberDto("mem-2", "Fictional relative", is_deceased = true))
        }
        override suspend fun featureFlags(familyId: String?) = emptyMap<String, Boolean>()
        override suspend fun usage(familyId: String) = UsageOut()
        override suspend fun notifications(familyId: String): List<NotificationOut> {
            feeds += familyId; gate(ParkPoint.FEED)
            if (stalled) kotlinx.coroutines.awaitCancellation()
            if (offline) throw java.io.IOException("fixture is offline")
            if (removedFromFamily) throw retrofit2.HttpException(retrofit2.Response.error<Any>(403,
                """{"detail":"not a member of this family"}""".toResponseBody("application/json".toMediaType())))
            if (feedEmpty) return emptyList()
            return listOf(NotificationOut(id = "n-$familyId", kind = "reminder", read = false,
                event_type = "supplement", supplement_id = "sup-1", due_on = dueOn ?: clock.instant().toString().take(10), scheduled_time = doseTime))
        }
        override suspend fun supplements(familyId: String, memberId: String?, includeInactive: Boolean, kind: String?): List<SupplementOut> {
            gate(ParkPoint.WIDGETS)
            if (regimenStalled) kotlinx.coroutines.awaitCancellation()
            regimen?.let { return it }
            // Refresh stops here; it is not the notification publication being tested.
            throw java.io.IOException("fixture widget snapshot unavailable")
        }
        override suspend fun supplementIntakes(familyId: String, supplementId: String?, memberId: String?, start: String?,
            end: String?, limit: Int?, dayTimezone: String?) = intakes.filter { it.taken_on == start && start == end }
        override suspend fun nextDue(familyId: String): retrofit2.Response<NextDueOut> {
            nextDue += familyId; gate(ParkPoint.NEXT_DUE)
            return retrofit2.Response.success(NextDueOut("2026-10-19T12:00:00Z"),
                serverDate?.let { okhttp3.Headers.headersOf("Date", it) } ?: okhttp3.Headers.headersOf())
        }
    }
    val repo = DossierMDRepository(service, tokens, HealthConnectManager(context), vault = vault, appContext = appContext,
        refreshClients = api.refreshClients(tokens))
    val app = realApp(repo)
    var clock: Clock = Clock.fixed(Instant.parse("2026-10-19T11:00:00Z"), ZoneOffset.UTC)
    private val wm: WorkManager
    init {
        // The default repository session read remains real. Disable only its independent snapshot
        // sweep, whose duplicate feed reads would steal the poll's gate. Own/join it in cleanup.
        org.robolectric.util.ReflectionHelpers.getField<CoroutineScope>(repo, "vaultScope").cancel()
        OfflineState.markOnline()
        wm = try { WorkManager.getInstance(context) } catch (_: IllegalStateException) {
            WorkManager.initialize(context, Configuration.Builder().build())
            WorkManager.getInstance(context)
        }
        runBlockingWithTimeout(Dispatchers.IO) {
            wm.cancelAllWork().result.get(10, TimeUnit.SECONDS)
            tokens.clear(); tokens.reminderPublication.currentRetirement?.finish()
            tokens.save(TokenPair("access", "header.payload.signature")); publication.currentRetirement?.finish()
            vault.setActiveScope("user-1", FAMILY_ID)
            if (adopted) adopt(FAMILY_ID)
        }
        ensureNotificationChannel(context)
        org.robolectric.Shadows.shadowOf(context as Application).grantPermissions(android.Manifest.permission.POST_NOTIFICATIONS)
    }
    private suspend fun gate(point: ParkPoint) {
        if (parked != point) return
        parked = null
        entered.complete(Unit)
        try {
            if (ignoreCancellation) withContext(NonCancellable) { release.awaitWithTimeout() } else release.awaitWithTimeout()
        } catch (deadline: TimeoutCancellationException) {
            // A worker cancelled by retirement retains its original cancellation cause, hiding
            // this later timeout from Deferred.await. Keep independent failure evidence.
            gateTimeouts += point
            throw deadline
        }
    }
    fun start(point: ParkPoint, ignoreCancellation: Boolean): Deferred<ListenableWorker.Result> {
        park(point, ignoreCancellation)
        return scope.async { ReminderWorker(app, reminderWorkerParameters(), clock).doWork() }.also { workers += it }
    }
    suspend fun awaitEntered(work: Deferred<ListenableWorker.Result>) {
        val point = parked
        // loadSession publishes preferences on Main before the feed/widgets/next-due calls.
        // These workers run on IO; runTest alone never drains Robolectric's paused Main looper.
        awaitMainCondition("Worker did not reach $point") { entered.isCompleted || work.isCompleted }
        if (!entered.isCompleted) {
            work.awaitWithTimeout()
            error("Worker completed before reaching $point")
        }
    }
    private fun awaitMainCondition(message: String, condition: () -> Boolean) {
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(10)
        while (!condition() && System.nanoTime() < deadline) {
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            Thread.sleep(10)
        }
        assertTrue(message, condition())
    }
    fun park(point: ParkPoint, ignoreCancellation: Boolean = true) {
        entered = CompletableDeferred()
        release = CompletableDeferred()
        parked = point; this.ignoreCancellation = ignoreCancellation
    }
    suspend fun runLive() { ReminderWorker(app, reminderWorkerParameters(), clock).doWork() }
    /** The receiver's work, on IO like the real one so its Main hops can be drained. */
    suspend fun runAlarm(budgetMs: Long) {
        val run = scope.async { runDoseAlarm(app, repo, clock, budgetMs) }
        awaitMainCondition("Dose alarm did not finish") { run.isCompleted }
        run.awaitWithTimeout()
    }
    fun awaitParked() = awaitMainCondition("Nothing reached the gate") { entered.isCompleted }
    fun lease() = requireNotNull(publication.capture())
    suspend fun seedShown(id: String) { tokens.addShownNotificationIds(listOf(id)) }
    fun notify(id: String) {
        context.getSystemService(NotificationManager::class.java).notify(id.hashCode(),
            Notification.Builder(context, CHANNEL_REMINDERS).setSmallIcon(android.R.drawable.ic_dialog_info).build())
    }
    fun shadeIds() = context.getSystemService(NotificationManager::class.java).activeNotifications.map { it.id }.toSet()
    suspend fun begin(exit: Exit) {
        when (exit) {
            Exit.LOGOUT -> tokens.clear()
            Exit.FAMILY -> { publication.retire() }
            Exit.LOCK, Exit.DURESS -> {
                tokens.setMemoryTokens("access", "refresh")
                tokens.enablePinLock("sealed", "duress")
                tokens.clearMemory(sessionEnding = exit == Exit.DURESS)
            }
        }
    }
    suspend fun finishTeardown() = withContext(Dispatchers.IO) {
        withTimeout(10_000) { requireNotNull(publication.currentRetirement).finish() }
    }
    suspend fun adopt(familyId: String) = withContext(Dispatchers.IO) {
        withTimeout(10_000) {
            if (publication.capture()?.scope?.familyId?.let { it != familyId } == true) publication.retire()
            publication.currentRetirement?.finish()
            assertTrue(publication.bind(ReminderScope("user-1", familyId), requireNotNull(tokens.reminderAdoptionIdentity())))
        }
    }
    fun active(name: String): List<WorkInfo> = wm.getWorkInfosForUniqueWork(name).get(10, TimeUnit.SECONDS).filter { !it.state.isFinished }
    fun armedOldWakes() = active("reminder-next-due").size
    // WorkInfo's public initialDelayMillis (WorkManager 2.9+); the internal WorkDatabase needs Room on the test classpath.
    fun armedWakeDelays(): List<Long> = active("reminder-next-due").map { it.initialDelayMillis }
    suspend fun refusedReplay() {
        api.onMethod("families/$FAMILY_ID/measurements", "POST", """{"detail":"deleted"}""", statusCode = 404)
        repo.offlineQueue()!!.enqueue(OfflineQueue.PendingWrite(
            idempotencyKey = "refused", kind = "measurement", familyId = FAMILY_ID,
            pathSuffix = "measurements", bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":70}""",
            capturedAtEpochMs = 1_788_851_100_000L))
        ReplayWorker(app, reminderWorkerParameters()).doWork()
    }
    override fun close() {
        release.complete(Unit)
        publication.delivery.beforeEffect = null
        ReminderPollTest.Delivery.insideNotify = null
        tokens.onSessionEnding = null
        scope.cancel()
        try {
            // A failed assertion can leave a worker awaiting Main too. Release/cancel first,
            // then pump its finalizers before joining from IO so cleanup cannot repeat the hang.
            awaitMainCondition("Reminder worker cleanup did not finish") { scope.coroutineContext[Job]!!.isCompleted }
            runBlockingWithTimeout(Dispatchers.IO) {
                workers.forEach { it.joinWithTimeout() }
                scope.coroutineContext[Job]!!.joinWithTimeout()
                tokens.clear(); publication.currentRetirement?.finish()
                wm.cancelAllWork().result.get(10, TimeUnit.SECONDS)
                wm.pruneWork().result.get(10, TimeUnit.SECONDS)
                org.robolectric.util.ReflectionHelpers.getField<CoroutineScope>(repo, "vaultScope").coroutineContext[Job]?.joinWithTimeout()
                assertTrue("Parked fake API timed out instead of being released: $gateTimeouts", gateTimeouts.isEmpty())
            }
        } finally {
            scope.cancel()
            vault.wipeAll()
            api.stop()
            dir.deleteRecursively()
            OfflineState.markOnline()
        }
    }
}

internal fun reminderWorkerParameters(): WorkerParameters {
    val direct = Executor { it.run() }
    return WorkerParameters(UUID.randomUUID(), Data.EMPTY, emptyList(), WorkerParameters.RuntimeExtras(), 0, 0,
        direct, direct.asCoroutineDispatcher(), WorkManagerTaskExecutor(direct), object : WorkerFactory() {
            override fun createWorker(appContext: Context, workerClassName: String, workerParameters: WorkerParameters): ListenableWorker? = null
        }, ProgressUpdater { _, _, _ -> error("unused") }, ForegroundUpdater { _, _, _ -> error("unused") })
}
