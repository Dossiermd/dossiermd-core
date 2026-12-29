package com.dossiermd.notify

import android.content.BroadcastReceiver
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.onOpaqueSignIn
import com.dossiermd.ui.resetOpaqueSignIn
import com.dossiermd.ui.realApp
import com.dossiermd.ui.runSessionIo
import java.util.concurrent.Future
import java.util.concurrent.atomic.AtomicBoolean
import javax.crypto.spec.SecretKeySpec
import com.dossiermd.awaitWithTimeout
import com.dossiermd.joinWithTimeout
import com.dossiermd.runBlockingWithTimeout
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import org.junit.Assert.assertNull
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.shadow.api.Shadow
import org.robolectric.shadows.ShadowBroadcastPendingResult
import org.robolectric.shadows.ShadowBroadcastReceiver
import org.robolectric.util.ReflectionHelpers
import org.robolectric.util.ReflectionHelpers.ClassParameter

/**
 * The "✓ Taken" action on a medication reminder.
 *
 * This receiver had NO test, and the defect it shipped with was an ordering one: it cancelled the
 * notification before discovering whether it could write. With an app lock armed the tokens live
 * in memory only, so after the process dies `hasSession()` is false — the normal state for a
 * background reminder — and the tap dismissed the reminder, logged nothing, and `ReminderWorker`
 * never re-posts it because the id is already recorded as shown. The dose vanished from adherence
 * with no trace, on the one surface that exists to stop that happening.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class,
    shadows = [SupplementActionReceiverTest.ActionNotifications::class])
class SupplementActionReceiverTest {
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private var actionStamp: String? = null
    private val pendingBroadcasts = mutableListOf<Future<*>>()

    @After fun close() {
        try {
            assertTrue("every receiver broadcast must finish before teardown", await { pendingBroadcasts.all { it.isDone } })
        } finally {
            OfflineState.markOnline()
            resetOpaqueSignIn()
            if (this::api.isInitialized) {
                api.stop()
                // The session store is delegated per PROCESS (preferencesDataStore("mm_session")), so a
                // token left behind here is a session for every class that runs after this one in the
                // same fork.
                runBlockingWithTimeout {
                    val cleanup = TokenStore(ApplicationProvider.getApplicationContext<android.app.Application>())
                    cleanup.clear(); cleanup.reminderPublication.currentRetirement?.finish()
                }
            }
        }
    }

    /** The receiver resolves its repository off `applicationContext`, so hand it one that has it. */
    private fun contextWithApp(repo: com.dossiermd.data.DossierMDRepository): Context {
        val app = realApp(repo)
        return object : ContextWrapper(ApplicationProvider.getApplicationContext<android.app.Application>()) {
            override fun getApplicationContext(): Context = app
        }
    }

    private fun intent(notifId: Int = 7, supplementId: String = "sup-1") =
        Intent(SupplementActionReceiver.ACTION_LOG_SUPPLEMENT).apply {
            putExtra(SupplementActionReceiver.EXTRA_OWNER, actionStamp)
            putExtra(SupplementActionReceiver.EXTRA_NOTIF_ID, notifId)
            putExtra(SupplementActionReceiver.EXTRA_FAMILY_ID, FAMILY_ID)
            putExtra(SupplementActionReceiver.EXTRA_SUPPLEMENT_ID, supplementId)
        }

    /** Supply the PendingResult the OS provides and finish synchronous guard refusals too. */
    private fun deliver(context: Context, intent: Intent): Future<*> {
        val receiver = SupplementActionReceiver()
        val pending = ReflectionHelpers.callStaticMethod<BroadcastReceiver.PendingResult>(
            ShadowBroadcastPendingResult::class.java, "create",
            ClassParameter.from(Int::class.javaPrimitiveType!!, 0),
            ClassParameter.from(String::class.java, null),
            ClassParameter.from(android.os.Bundle::class.java, null),
            ClassParameter.from(Boolean::class.javaPrimitiveType!!, false),
        )
        ReflectionHelpers.callInstanceMethod<Void>(
            BroadcastReceiver::class.java, receiver, "setPendingResult",
            ClassParameter.from(BroadcastReceiver.PendingResult::class.java, pending),
        )
        val completion = ReflectionHelpers.callInstanceMethod<Future<*>>(Shadow.extract<Any>(pending), "getFuture")
        pendingBroadcasts += completion
        Shadow.extract<ShadowBroadcastReceiver>(receiver).onReceive(context, intent, AtomicBoolean(false))
        return completion
    }

    /** POSTs the receiver's write actually made, so a "wrote nothing" assertion is a count. */
    private fun logPosts(supplementId: String) =
        api.requests.count { it == "POST families/$FAMILY_ID/supplements/$supplementId/log" }

    /**
     * The receiver writes on an IO coroutine, so every outcome here has to be polled for.
     *
     * The main looper is drained WITHOUT advancing the clock: `idleMainLooper(duration)` moves
     * `elapsedRealtime` forward, which would expire the guard's repeat window mid-test and make
     * the double-log assertion below pass for the wrong reason.
     */
    private fun await(seconds: Long = 10, check: () -> Boolean): Boolean {
        val until = System.nanoTime() + seconds * 1_000_000_000L
        while (System.nanoTime() < until) {
            if (check()) return true
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            Thread.sleep(25)
        }
        return check()
    }

    @Test
    fun aBackgroundExpiredLockWithLiveTokensRefusesTheNotificationWrite() {
        api = FakeApi()
        val repo = api.repository()
        runBlockingWithTimeout {
            repo.tokens.save(TokenPair("access", "refresh"))
            repo.tokens.setMemoryTokens("access", "refresh")
            repo.tokens.enablePinLock("sealed", "duress")
            repo.tokens.setLockDueAtMs(System.currentTimeMillis())
            assertTrue(repo.hasSession())
            adopt(repo)
        }
        val ctx = contextWithApp(repo)
        val manager = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as android.app.NotificationManager
        manager.notify(71, android.app.Notification.Builder(ctx, "reminders").build())

        deliver(ctx, intent(notifId = 71))
        assertTrue(await { TakenActionGuard.begin(71, nowMs = 0) })
        TakenActionGuard.finish(71, served = false, nowMs = 0)

        assertTrue("an expired lock must not send an intake", api.requests.isEmpty())
        assertEquals("the reminder must survive for logging after unlock", 1, shadowOf(manager).size())
    }

    @Test
    fun aTapWithNoSessionLeavesTheNotificationStandingAndWritesNothing() {
        api = FakeApi()
        val ctx = contextWithApp(api.repository())
        val manager = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as android.app.NotificationManager
        // Stand in for a reminder already on screen.
        manager.notify(7, android.app.Notification.Builder(ctx, "reminders").build())
        assertEquals(1, shadowOf(manager).size())

        deliver(ctx, intent())
        // The attempt runs on an IO coroutine, so "nothing was posted" is only a claim once that
        // attempt is OVER — asserting straight after `onReceive` returns passes before the write
        // could even have been tried, which is a test that cannot fail. The guard releases an
        // unserved id in its `finally`, so being able to take the slot back is exactly the signal
        // that the attempt finished; hand it straight back so the id is left as it was found.
        assertTrue(
            "the receiver must finish its attempt before this test can assert it wrote nothing",
            await { TakenActionGuard.begin(7, nowMs = 0) },
        )
        TakenActionGuard.finish(7, served = false, nowMs = 0)

        // No token → nothing written, and crucially the reminder survives so the body tap still
        // opens the app and the dose can still be logged.
        assertTrue(
            "the intake must not be posted without a session",
            api.requestBodies.none { it.second.contains("/log") },
        )
        assertEquals("the notification must survive an unservable tap", 1, shadowOf(manager).size())
    }

    @Test
    fun aServedTapCancelsTheReminderAndASecondTapCannotLogTheDoseTwice() {
        api = FakeApi().onMethod(
            "families/$FAMILY_ID/supplements/sup-2/log",
            "POST",
            """{"id":"int-1","supplement_id":"sup-2","member_id":"mem-1","taken_on":"2026-09-20"}""",
        )
        val repo = api.repository()
        runBlockingWithTimeout { repo.tokens.save(TokenPair("access", "refresh")); adopt(repo) }
        val ctx = contextWithApp(repo)
        val manager = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as android.app.NotificationManager
        manager.notify(8, android.app.Notification.Builder(ctx, "reminders").build())

        deliver(ctx, intent(notifId = 8, supplementId = "sup-2"))
        assertTrue("the ✓ Taken tap must reach the server", await { logPosts("sup-2") == 1 })
        assertTrue("a recorded dose dismisses its reminder", await { shadowOf(manager).size() == 0 })

        // The guard releases the id on success now, so what stops the second half of a double-tap
        // is the repeat window — the notification's own cancellation is not instant enough.
        deliver(ctx, intent(notifId = 8, supplementId = "sup-2"))
        assertFalse(
            "a double-tap must not record the dose twice",
            await(seconds = 2) { logPosts("sup-2") > 1 },
        )
    }

    /**
     * The reminder action is headless: a dose captured offline must not latch the process offline.
     * A notification action runs in a process that may never show a screen, so nothing would clear
     * the flag, and every later tap there was queued without trying the network until the process
     * died. The dose itself is recorded (queued), so its reminder still goes.
     */
    @Test
    fun aTakenTapCapturedOfflineDoesNotLatchTheProcessOffline() {
        api = FakeApi().onMethod(
            "families/$FAMILY_ID/supplements/sup-3/log",
            "POST",
            """{"detail":"Service unavailable"}""",
            statusCode = 503,
        )
        val app = ApplicationProvider.getApplicationContext<android.app.Application>()
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = DossierMDRepository(api.service(), TokenStore(app), HealthConnectManager(app), vault = vault)
        runBlockingWithTimeout { repo.tokens.save(TokenPair("access", "refresh")); adopt(repo) }
        val ctx = contextWithApp(repo)
        val manager = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as android.app.NotificationManager
        manager.notify(9, android.app.Notification.Builder(ctx, "reminders").build())

        deliver(ctx, intent(notifId = 9, supplementId = "sup-3"))

        assertTrue("a dose captured offline is recorded, so its reminder goes", await { shadowOf(manager).size() == 0 })
        assertEquals(1, runBlockingWithTimeout { repo.offlineQueue()!!.snapshot() }.size)
        assertFalse("a headless capture must not mark the process offline", OfflineState.offline)
    }

    /** A new process holds no family keys until something restores them, and without them the server
     *  answers 428. The tap restores them first; still refused, the dose waits in the queue. */
    @Test
    fun aTakenTapWithoutTheFamilyKeysIsRecordedAndWaitsForThem() {
        api = FakeApi().onMethod(
            "families/$FAMILY_ID/supplements/sup-4/log",
            "POST",
            """{"detail":{"code":"vault_locked","family_id":"$FAMILY_ID"}}""",
            statusCode = 428,
        )
        val app = ApplicationProvider.getApplicationContext<android.app.Application>()
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = DossierMDRepository(api.service(), TokenStore(app), HealthConnectManager(app), vault = vault, appContext = app)
        runBlockingWithTimeout { repo.tokens.save(TokenPair("access", "refresh")); adopt(repo) }
        val postsWhenRestored = java.util.concurrent.CopyOnWriteArrayList<Int>()
        repo.scheduleSessionReplay = { postsWhenRestored += logPosts("sup-4") }
        repo.noteReplayAwaitsVaultKeys()
        val ctx = contextWithApp(repo)
        val manager = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as android.app.NotificationManager
        manager.notify(10, android.app.Notification.Builder(ctx, "reminders").build())

        runBlockingWithTimeout {
            withKeysInMemory {
                deliver(ctx, intent(notifId = 10, supplementId = "sup-4"))
                assertTrue("the dose is recorded, so its reminder goes", await { shadowOf(manager).size() == 0 })
                assertTrue(await { logPosts("sup-4") == 1 })
            }
            val queue = repo.offlineQueue()!!
            queue.sendMutex.lock(); queue.sendMutex.unlock()
            val kept = queue.snapshot().single()
            assertTrue("waiting for keys is not a refusal", kept.willReplay)
            assertNull(kept.failureStatus)
        }
        assertEquals("the keys come back before the dose is sent", listOf(0), postsWhenRestored)
    }

    private suspend fun adopt(repo: DossierMDRepository, userId: String = "user-1", familyId: String = FAMILY_ID) {
        val p = repo.tokens.reminderPublication
        p.currentRetirement?.finish()
        assertTrue(p.bind(ReminderScope(userId, familyId), requireNotNull(repo.tokens.reminderAdoptionIdentity())))
        actionStamp = requireNotNull(p.capture()).requestOwnerStamp
    }

    @org.robolectric.annotation.Implements(android.app.NotificationManager::class)
    class ActionNotifications : org.robolectric.shadows.ShadowNotificationManager() {
        @org.robolectric.annotation.Implementation
        public override fun notify(tag: String?, id: Int, notification: android.app.Notification) {
            notifyCalls += id; super.notify(tag, id, notification)
        }
        @org.robolectric.annotation.Implementation
        public override fun cancel(tag: String?, id: Int) { cancelCalls += id; super.cancel(tag, id) }
        companion object {
            val notifyCalls = java.util.concurrent.CopyOnWriteArrayList<Int>()
            val cancelCalls = java.util.concurrent.CopyOnWriteArrayList<Int>()
        }
    }

    // TWIN: iOS ReminderPollTests' retained A action during B's real post-save /me read.
    @Test fun retainedTakenIsRejectedWhileNewLoginSessionReadIsParked() {
        // The app signs in with OPAQUE and never posts to the legacy auth/login.
        api = FakeApi().strict().onOpaqueSignIn("test-password",
            """{"access_token":"b-access","refresh_token":"b-refresh","token_type":"bearer"}""")
            .on("families/$FAMILY_ID/members", "[]").on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", "{}")
        val repo = api.repository()
        runBlockingWithTimeout { repo.tokens.save(TokenPair("a-access", "a-refresh")); adopt(repo) }
        val retainedStamp = actionStamp
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        api.onMethodResponse("me", "GET") {
            entered.countDown()
            check(release.await(10, java.util.concurrent.TimeUnit.SECONDS))
            okhttp3.mockwebserver.MockResponse().setBody(com.google.gson.Gson().toJson(
                com.dossiermd.ui.testSession().me.copy(id = "user-2")))
        }
        val owned = kotlinx.coroutines.CoroutineScope(kotlinx.coroutines.SupervisorJob() + kotlinx.coroutines.Dispatchers.IO)
        val login = owned.async { repo.login("fictional@example.com", "test-password") }
        try {
            assertTrue(entered.await(10, java.util.concurrent.TimeUnit.SECONDS))
            runBlockingWithTimeout { requireNotNull(repo.tokens.reminderPublication.currentRetirement).finish() }
            assertNull(repo.tokens.reminderPublication.capture())
            assertTrue(runBlockingWithTimeout { repo.hasSession() })
            val before = listOf(logPosts("sup-1"), ActionNotifications.notifyCalls.size, ActionNotifications.cancelCalls.size)
            for (stamp in listOf(retainedStamp, null)) {
                actionStamp = stamp
                deliver(contextWithApp(repo), intent(notifId = 751)).get(10, java.util.concurrent.TimeUnit.SECONDS)
            }
            assertEquals(before, listOf(logPosts("sup-1"), ActionNotifications.notifyCalls.size, ActionNotifications.cancelCalls.size))
            release.countDown()
            runSessionIo { login.awaitWithTimeout(); adopt(repo, userId = "user-2") }
            assertEquals(before, listOf(logPosts("sup-1"), ActionNotifications.notifyCalls.size, ActionNotifications.cancelCalls.size))
        } finally {
            release.countDown()
            try { runSessionIo { login.joinWithTimeout() } }
            finally { owned.cancel() }
        }
    }

    @Test fun retainedTakenIsRejectedDuringRetirement() {
        api = FakeApi().strict()
        val ctx = ApplicationProvider.getApplicationContext<android.app.Application>()
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        // Install the parked delivery only after the setup save's own retirement has drained.
        val tokens = TokenStore(ctx)
        val repo = DossierMDRepository(api.service(), tokens, HealthConnectManager(ctx))
        runBlockingWithTimeout { tokens.save(TokenPair("access", "refresh")); adopt(repo) }
        tokens.reminderPublication.delivery.beforeClear = {
            entered.countDown(); check(release.await(10, java.util.concurrent.TimeUnit.SECONDS))
        }
        val retirement = tokens.reminderPublication.retire()
        try {
            assertTrue(entered.await(10, java.util.concurrent.TimeUnit.SECONDS))
            assertFalse(retirement.isFinished)
            val before = listOf(logPosts("sup-1"), ActionNotifications.notifyCalls.size, ActionNotifications.cancelCalls.size)
            deliver(contextWithApp(repo), intent(notifId = 752)).get(10, java.util.concurrent.TimeUnit.SECONDS)
            assertEquals(before, listOf(logPosts("sup-1"), ActionNotifications.notifyCalls.size, ActionNotifications.cancelCalls.size))
        } finally {
            release.countDown()
            try { runBlockingWithTimeout { retirement.finish() } }
            finally { tokens.reminderPublication.delivery.beforeClear = null }
        }
        val owner = tokens.reminderPublication.captureActionOwner(FAMILY_ID, null)
        assertFalse(tokens.reminderPublication.isCurrent(owner))
    }

    @Test fun unchangedColdStartTakenCanStillRecordOffline() {
        api = FakeApi().onMethod("families/$FAMILY_ID/supplements/sup-1/log", "POST", "{}", statusCode = 503)
        val ctx = ApplicationProvider.getApplicationContext<android.app.Application>()
        runBlockingWithTimeout {
            val setup = TokenStore(ctx)
            setup.save(TokenPair("access", "refresh")); setup.reminderPublication.currentRetirement?.finish()
        }
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = DossierMDRepository(api.service(), TokenStore(ctx), HealthConnectManager(ctx), vault = vault)
        actionStamp = null
        val beforeNotify = ActionNotifications.notifyCalls.size
        val beforeCancel = ActionNotifications.cancelCalls.size
        deliver(contextWithApp(repo), intent(notifId = 753)).get(10, java.util.concurrent.TimeUnit.SECONDS)
        runBlockingWithTimeout {
            val sender = ReflectionHelpers.getField<kotlinx.coroutines.CoroutineScope>(repo, "vaultScope")
            kotlinx.coroutines.withTimeout(10_000) { sender.coroutineContext[kotlinx.coroutines.Job]!!.children.toList().forEach { it.joinWithTimeout() } }
        }
        assertEquals(1, runBlockingWithTimeout { repo.offlineQueue()!!.snapshot().size })
        assertEquals(beforeNotify, ActionNotifications.notifyCalls.size)
        assertEquals(beforeCancel + 1, ActionNotifications.cancelCalls.size)
        val old = repo.tokens.reminderPublication.captureActionOwner(FAMILY_ID, null)
        assertTrue(repo.tokens.reminderPublication.isCurrent(old))
        runBlockingWithTimeout { repo.tokens.reminderPublication.retire().finish() }
        assertFalse(repo.tokens.reminderPublication.isCurrent(old))
    }

    /** Filed as "taken now", last night's dose would count as an extra one today. */
    @Test fun aTakenTapIsFiledOnTheDayTheNoticeWasFor() {
        api = FakeApi().onMethod("families/$FAMILY_ID/supplements/sup-1/log", "POST", "{}", statusCode = 503)
        val ctx = ApplicationProvider.getApplicationContext<android.app.Application>()
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = DossierMDRepository(api.service(), TokenStore(ctx), HealthConnectManager(ctx), vault = vault)
        runBlockingWithTimeout { repo.tokens.save(TokenPair("access", "refresh")); adopt(repo) }
        val today = java.time.LocalDate.now()
        val days = listOf(today.minusDays(1), today, today.plusDays(1)).map { it.toString() }
        days.forEachIndexed { i, day ->
            deliver(contextWithApp(repo), intent(notifId = 760 + i).putExtra(SupplementActionReceiver.EXTRA_DUE_ON, day)
                .putExtra(SupplementActionReceiver.EXTRA_REMINDER_TIME, "08:00"))
                .get(10, java.util.concurrent.TimeUnit.SECONDS)
        }
        val filed = runBlockingWithTimeout { repo.offlineQueue()!!.snapshot() }
            .map { com.google.gson.Gson().fromJson(it.bodyJson, com.dossiermd.data.SupplementIntakeCreate::class.java) }
        assertEquals(listOf(days[0], days[1], null), filed.map { it.taken_on })
        assertEquals("the reminder it answers", days.map { "08:00" to it }, filed.map { it.reminder_time to it.reminder_on })
        assertEquals("yesterday's time is not known", listOf(false, true, true), filed.map { it.taken_at != null })
    }

    /** These two zones never share a date, so the device's own zone can match at most one of them. */
    @Test fun aTapThatStartsTheAppUsesTheStoredAccountZone() {
        listOf("Pacific/Kiritimati", "Pacific/Pago_Pago").forEachIndexed { i, zone ->
            api = FakeApi().onMethod("families/$FAMILY_ID/supplements/sup-1/log", "POST", "{}", statusCode = 503)
            val ctx = ApplicationProvider.getApplicationContext<android.app.Application>()
            val vault = OfflineVault(java.io.File(tmp.root, "zone-$i")) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
            vault.setActiveScope("user-1", FAMILY_ID)
            val repo = DossierMDRepository(api.service(), TokenStore(ctx), HealthConnectManager(ctx), vault = vault)
            runBlockingWithTimeout {
                repo.tokens.save(TokenPair("access", "refresh")); adopt(repo)
                val generation = repo.tokens.displayGeneration()
                assertTrue(repo.tokens.cacheAccountDisplay(
                    com.dossiermd.data.AccountDisplaySnapshot(userId = "user-1", country = "NZ", dateStyle = null, timeStyle = null, timezone = zone),
                    generation, repo.tokens.reserveFormatRevision(generation)))
            }
            val today = java.time.LocalDate.now(java.time.ZoneId.of(zone))
            val days = listOf(today.minusDays(1), today).map { it.toString() }
            days.forEachIndexed { n, day ->
                deliver(contextWithApp(repo), intent(notifId = 770 + 2 * i + n).putExtra(SupplementActionReceiver.EXTRA_DUE_ON, day))
                    .get(10, java.util.concurrent.TimeUnit.SECONDS)
            }
            val filed = runBlockingWithTimeout { repo.offlineQueue()!!.snapshot() }
                .map { com.google.gson.Gson().fromJson(it.bodyJson, com.dossiermd.data.SupplementIntakeCreate::class.java) }
            assertEquals(zone, days, filed.map { it.taken_on })
            assertEquals(zone, listOf(false, true), filed.map { it.taken_at != null })
        }
    }

    @Test fun queuedTakenCannotLogOrCancelAfterFamilyOrAccountAdoption() {
        for (newScope in listOf(ReminderScope("user-1", "family-2"), ReminderScope("user-2", FAMILY_ID))) {
            api = FakeApi().strict()
            val repo = api.repository()
            runBlockingWithTimeout { repo.tokens.save(TokenPair("access", "refresh")); adopt(repo) }
            val entered = java.util.concurrent.CountDownLatch(1)
            val release = java.util.concurrent.CountDownLatch(1)
            repo.tokens.reminderPublication.delivery.beforeEffect = { entered.countDown(); check(release.await(10, java.util.concurrent.TimeUnit.SECONDS)) }
            val before = listOf(ActionNotifications.notifyCalls.size, ActionNotifications.cancelCalls.size)
            val pending = deliver(contextWithApp(repo), intent(notifId = 754))
            try {
                assertTrue(entered.await(10, java.util.concurrent.TimeUnit.SECONDS))
                runBlockingWithTimeout { repo.tokens.reminderPublication.retire().finish(); adopt(repo, newScope.userId, newScope.familyId) }
            } finally { release.countDown() }
            pending.get(10, java.util.concurrent.TimeUnit.SECONDS)
            assertEquals(0, logPosts("sup-1"))
            assertEquals(before, listOf(ActionNotifications.notifyCalls.size, ActionNotifications.cancelCalls.size))
            repo.tokens.reminderPublication.delivery.beforeEffect = null
            api.stop()
        }
    }

    // TWIN: iOS ReminderPollTests.testTakenCompletionCannotPutBackAfterTeardown checks late
    // action responses; Android must also protect a newer owner's same-ID notice from cancel.
    @Test fun completedTakenCannotCancelNewSameIdReminderAfterFamilyOrAccountAdoption() {
        for ((index, newScope) in listOf(ReminderScope("user-1", "family-2"), ReminderScope("user-2", FAMILY_ID)).withIndex()) {
            api = FakeApi().strict()
            val repo = api.repository()
            runBlockingWithTimeout { repo.tokens.save(TokenPair("access", "refresh")); adopt(repo) }
            val publication = repo.tokens.reminderPublication
            val oldStamp = actionStamp
            val entered = java.util.concurrent.CountDownLatch(1)
            val release = java.util.concurrent.CountDownLatch(1)
            api.onMethodResponse("families/$FAMILY_ID/supplements/sup-1/log", "POST") {
                entered.countDown()
                check(release.await(10, java.util.concurrent.TimeUnit.SECONDS))
                okhttp3.mockwebserver.MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json")
                    .setBody("""{"id":"int-1","supplement_id":"sup-1","member_id":"mem-1","taken_on":"2026-10-20"}""")
            }
            val ctx = contextWithApp(repo)
            val manager = ctx.getSystemService(android.app.NotificationManager::class.java)
            val id = "completed-taken-$index"
            val notifId = id.hashCode()
            manager.notify(notifId, android.app.Notification.Builder(ctx, CHANNEL_REMINDERS).build())
            val pending = deliver(ctx, intent(notifId = notifId))
            try {
                assertTrue(entered.await(10, java.util.concurrent.TimeUnit.SECONDS))
                assertEquals(1, logPosts("sup-1"))
                assertFalse("the intake response must still be parked", pending.isDone)
                runBlockingWithTimeout { publication.retire().finish(); adopt(repo, newScope.userId, newScope.familyId) }
                val lease = requireNotNull(publication.capture())
                assertFalse(oldStamp == lease.requestOwnerStamp)
                assertTrue(runBlockingWithTimeout {
                    publication.publish(id, lease) {
                        manager.notify(notifId, android.app.Notification.Builder(ctx, CHANNEL_REMINDERS)
                            .setContentTitle("New owner's reminder").build())
                        true
                    }
                })
                assertEquals(setOf(notifId), manager.activeNotifications.map { it.id }.toSet())
                val beforeCancel = ActionNotifications.cancelCalls.size
                // Reaching this seam proves the successful response reached the final cancel
                // branch, rather than a failure silently leaving the newer notification alone.
                val finalCancel = java.util.concurrent.CountDownLatch(1)
                publication.delivery.beforeEffect = { finalCancel.countDown() }
                release.countDown()
                pending.get(10, java.util.concurrent.TimeUnit.SECONDS)
                assertEquals("the successful intake must reach the final ownership fence", 0L, finalCancel.count)
                assertEquals(beforeCancel, ActionNotifications.cancelCalls.size)
                val remaining = manager.activeNotifications.single()
                assertEquals(notifId, remaining.id)
                assertEquals("New owner's reminder", remaining.notification.extras.getCharSequence(android.app.Notification.EXTRA_TITLE))
                assertEquals(setOf(id), runBlockingWithTimeout { repo.tokens.shownNotificationIds() })
                assertEquals(1, logPosts("sup-1"))
                api.assertNoUnmatchedRequests()
            } finally {
                release.countDown()
                try { pending.get(10, java.util.concurrent.TimeUnit.SECONDS) }
                finally { publication.delivery.beforeEffect = null; api.stop() }
            }
        }
    }

    @Test fun mismatchedBoundStampCannotLogOrCancelAndARefusalKeepsItsReminder() {
        api = FakeApi().onMethod("families/$FAMILY_ID/supplements/sup-1/log", "POST", "{}", statusCode = 404)
        val repo = api.repository()
        runBlockingWithTimeout { repo.tokens.save(TokenPair("access", "refresh")); adopt(repo) }
        val stamp = actionStamp
        val ctx = contextWithApp(repo)
        val manager = ctx.getSystemService(android.app.NotificationManager::class.java)
        manager.notify(755, android.app.Notification.Builder(ctx, CHANNEL_REMINDERS).build())
        actionStamp = "other-owner"
        deliver(ctx, intent(notifId = 755)).get(10, java.util.concurrent.TimeUnit.SECONDS)
        assertEquals(0, logPosts("sup-1"))
        actionStamp = stamp
        deliver(ctx, intent(notifId = 755)).get(10, java.util.concurrent.TimeUnit.SECONDS)
        assertEquals(1, logPosts("sup-1"))
        assertTrue(manager.activeNotifications.any { it.id == 755 })
    }

    /**
     * The guard leak, at the level it is decided.
     *
     * The released-on-failure-only guard held a SERVED id for the life of the process, so the
     * whole action silently became a no-op for that id: `begin` refused it, and the receiver
     * returned before logging, cancelling or reporting anything. Notification ids are derived
     * (`notification.id.hashCode()`), so a re-post or a collision reaches exactly this path.
     */
    @Test
    fun aServedNotificationIdIsReleasedOnceItsRepeatWindowPasses() {
        assertTrue(TakenActionGuard.begin(901, nowMs = 1_000))
        TakenActionGuard.finish(901, served = true, nowMs = 1_100)
        assertFalse(
            "a tap moments after the dose was recorded is the second half of a double-tap",
            TakenActionGuard.begin(901, nowMs = 1_500),
        )
        assertTrue(
            "a re-posted id must be servable again — a tap that does nothing at all is the bug",
            TakenActionGuard.begin(901, nowMs = 1_100 + TakenActionGuard.REPEAT_WINDOW_MS),
        )
    }

    @Test
    fun anUnservedTapIsReleasedImmediatelyAndAnInFlightOneIsNot() {
        assertTrue(TakenActionGuard.begin(902, nowMs = 1_000))
        assertFalse(
            "a second tap while the write is still running must be dropped",
            TakenActionGuard.begin(902, nowMs = 1_010),
        )
        TakenActionGuard.finish(902, served = false, nowMs = 1_020)
        assertTrue(
            "a tap that logged nothing must be retryable at once — the notification is still there",
            TakenActionGuard.begin(902, nowMs = 1_030),
        )
    }

    @Test
    fun theServedMemoryIsBounded() {
        // What the old guard could not do: forget. Every id here is served and never re-posted,
        // which on a long-lived process is how the set grew without bound.
        val first = 910
        for (n in 0..TakenActionGuard.MAX_REMEMBERED + 1) {
            TakenActionGuard.begin(first + n, nowMs = 2_000)
            TakenActionGuard.finish(first + n, served = true, nowMs = 2_000)
        }
        assertTrue(
            "the oldest served id must be evicted, not remembered for the life of the process",
            TakenActionGuard.begin(first, nowMs = 2_001),
        )
    }
}
