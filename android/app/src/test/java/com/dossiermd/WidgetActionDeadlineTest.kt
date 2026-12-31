package com.dossiermd

import android.content.Context
import android.content.ContextWrapper
import androidx.glance.GlanceId
import androidx.glance.action.ActionParameters
import androidx.glance.action.actionParametersOf
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventOut
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.Me
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.realApp
import com.dossiermd.ui.testSession
import com.dossiermd.widget.DosesSnap
import com.dossiermd.widget.LogDoseAction
import com.dossiermd.widget.LogWaterAction
import com.dossiermd.widget.MedSnap
import com.dossiermd.widget.WEAR_LOG_TAG
import com.dossiermd.widget.WidgetDoseGuard
import com.dossiermd.widget.WidgetSnapshot
import com.dossiermd.widget.refreshWidget
import com.google.gson.Gson
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeoutOrNull
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLog
import org.robolectric.shadows.ShadowLooper
import org.robolectric.shadows.ShadowToast

/**
 * The home-screen widget's one-tap writes — "+250 ml", tap-to-tick a dose — on a network that is
 * slow, absent, or answered by a server that is down.
 *
 * Glance runs an `ActionCallback` inside the receiver's `goAsync()` window and finishes the
 * broadcast only when `onAction` returns. The tap used to follow its write with an UNBOUNDED
 * session load and widget rebuild over the raw client — about eleven sequential reads, no vault
 * fallback, no known-offline short-circuit — so on a network that associates but never routes the
 * broadcast was held until the system declared a background ANR. Manifest broadcasts are served one
 * at a time, so a second tap on the same dose queued behind it and logged the dose twice. And every
 * failure was swallowed by `runCatching`: a refused write re-rendered the unchanged tile and said
 * nothing at all, on the one surface that has no screen to show an error on.
 *
 * Driven for real: a Robolectric app over the real repository and Retrofit, with only the calls a
 * case needs to stall or fail replaced.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class WidgetActionDeadlineTest {
    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private val appContext: android.app.Application
        get() = ApplicationProvider.getApplicationContext()

    @Before fun setup() {
        ShadowToast.reset()
        ShadowLog.reset()
        OfflineState.markOnline()
    }

    @After fun teardown() {
        if (this::api.isInitialized) api.stop()
        // The session store is delegated per PROCESS, so a token or snapshot left behind here is a
        // session for every class that runs after this one in the same fork.
        runBlocking {
            TokenStore(appContext).clear()
            TokenStore(appContext).clearWidgetSnapshot()
        }
        OfflineState.markOnline()
    }

    /** The actions resolve the repository off `applicationContext`, so hand them one that has it. */
    private fun contextWithApp(repo: DossierMDRepository): Context {
        val app = realApp(repo)
        return object : ContextWrapper(appContext) {
            override fun getApplicationContext(): Context = app
        }
    }

    /** A signed-in repository whose widget snapshot names the family and person to write for. */
    private fun signedIn(service: ApiService, vault: OfflineVault? = null): DossierMDRepository {
        val repo = DossierMDRepository(service, TokenStore(appContext), HealthConnectManager(appContext), vault = vault)
        runBlocking {
            repo.tokens.save(TokenPair("access", "refresh"))
            repo.tokens.setWidgetSnapshot(WidgetSnapshot(familyId = FAMILY_ID, memberId = "mem-1").toJson())
        }
        return repo
    }

    private val glanceId = object : GlanceId {}

    @Test
    fun expiredAppLockRefusesBothWidgetActionsWithLiveTokens() = runBlocking {
        api = FakeApi()
        val repo = signedIn(api.service())
        repo.tokens.setMemoryTokens("access", "refresh")
        repo.tokens.enablePinLock("sealed", "duress")
        repo.tokens.setLockDueAtMs(System.currentTimeMillis())
        assertTrue(repo.hasSession())
        val ctx = contextWithApp(repo)

        LogWaterAction().onAction(ctx, glanceId, water())
        LogDoseAction().onAction(ctx, glanceId, dose("sup-locked"))

        assertTrue("an expired app lock must cause no network reads or writes", api.requests.isEmpty())
    }

    private fun water(ml: Int = 250) = actionParametersOf(ActionParameters.Key<Int>("amount_ml") to ml)

    private fun dose(supplementId: String) =
        actionParametersOf(ActionParameters.Key<String>("supplement_id") to supplementId)

    /**
     * Run one tap the way Glance does — off the main thread — and return how long the broadcast
     * was held, or null if it was still held after [boundMs].
     *
     * The main looper is drained while we wait (the toast is posted to it) WITHOUT advancing the
     * clock: `idleMainLooper(duration)` would move `elapsedRealtime` and could expire a repeat
     * window mid-test. A tap still running at the bound is cancelled so it cannot leak into the
     * next test.
     */
    private fun tap(boundMs: Long, block: suspend () -> Unit): Long? {
        val done = java.util.concurrent.CountDownLatch(1)
        val started = System.nanoTime()
        val job = CoroutineScope(Dispatchers.Default).launch {
            try {
                block()
            } finally {
                done.countDown()
            }
        }
        val until = started + boundMs * 1_000_000L
        while (System.nanoTime() < until) {
            if (done.count == 0L) {
                ShadowLooper.idleMainLooper()
                return (System.nanoTime() - started) / 1_000_000L
            }
            ShadowLooper.idleMainLooper()
            Thread.sleep(25)
        }
        job.cancel()
        return null
    }

    private fun posts(path: String) = api.requests.count { it == "POST $path" }

    /**
     * The broadcast is released on a budget however long the server takes to answer the rebuild.
     *
     * The write itself succeeds; it is the session load that follows it that never answers — the
     * shape of a network that associates but never routes, where no request fails fast.
     */
    @Test
    fun aStalledRefreshReleasesTheBroadcastWithinBudget() {
        api = FakeApi().onMethod("families/$FAMILY_ID/measurements", "POST", MEASUREMENT_JSON)
        val stalls = object : ApiService by api.service() {
            override suspend fun me(): Me = awaitCancellation()
        }
        val ctx = contextWithApp(signedIn(stalls))

        val held = tap(OfflinePolicy.WRITE_DEADLINE_MS + OfflinePolicy.SESSION_DEADLINE_MS + 2_000) {
            LogWaterAction().onAction(ctx, glanceId, water())
        }

        assertNotNull(
            "a widget tap must release its broadcast within the write deadline plus the refresh budget",
            held,
        )
        assertEquals("the glass was logged exactly once", 1, posts("families/$FAMILY_ID/measurements"))
        // The tile could not be rebuilt to show the glass, so the tap says so itself — an unchanged
        // tile after a write that worked is what invites the second tap.
        assertEquals(
            "Logged — the widget will catch up on the next sync",
            ShadowToast.getTextOfLatestToast(),
        )
    }

    /** #657: a sign-out while the tile is being rebuilt leaves the next person's widgets alone. */
    @Test
    fun aSignOutDuringTheRebuildLeavesTheNextPersonsWidgetsAlone() {
        api = FakeApi().onMethod("families/$FAMILY_ID/measurements", "POST", MEASUREMENT_JSON)
        lateinit var repo: DossierMDRepository
        val next = WidgetSnapshot(familyId = "fam-next", memberId = "mem-next").toJson()
        val signsOut = object : ApiService by api.service() {
            override suspend fun me(): Me {
                // Its own coroutine, as the sign-out screen's is.
                runBlocking {
                    repo.tokens.clear()
                    repo.tokens.save(TokenPair("next-access", "next-refresh"))
                    repo.tokens.setWidgetSnapshot(next)
                }
                throw java.io.IOException("cut off by the sign-out")
            }
        }
        repo = signedIn(signsOut)
        val ctx = contextWithApp(repo)

        assertNotNull(tap(10_000) { LogWaterAction().onAction(ctx, glanceId, water()) })

        assertEquals(next, runBlocking { repo.tokens.widgetSnapshot() })
        assertNull("nothing is said about the last person's glass", ShadowToast.getTextOfLatestToast())
    }

    /** A refusal that lands after a sign-out is not shown to whoever holds the phone by then. */
    @Test
    fun aWriteRefusedAfterASignOutSaysNothing() {
        api = FakeApi()
        lateinit var repo: DossierMDRepository
        val signsOut = object : ApiService by api.service() {
            override suspend fun createMeasurement(
                familyId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.MeasurementCreateReceipt {
                runBlocking { repo.tokens.clear() }
                throw IllegalStateException("refused")
            }
        }
        repo = signedIn(signsOut)
        val ctx = contextWithApp(repo)

        assertNotNull(tap(10_000) { LogWaterAction().onAction(ctx, glanceId, water()) })

        assertNull(ShadowToast.getTextOfLatestToast())
    }

    /**
     * With the offline queue wired in, as it always is on a phone, a tap that reaches the server
     * rebuilds the tile. The queue answered "captured" before the write was sent, so the rebuild was
     * skipped and the widget kept its old total after every glass.
     */
    @Test
    fun aGlassSentThroughTheOfflineQueueShowsOnTheTile() {
        val at = java.time.Instant.now()
        val row = MEASUREMENT_JSON.replace("2026-09-23T12:00:00Z", at.toString())
            .replace("}", ""","canonical_status":"custom","canonical_version":1}""")
        api = FakeApi().onMethod("families/$FAMILY_ID/measurements", "POST", row)
            .onMethod("families/$FAMILY_ID/measurements", "GET", "[$row]")
            .on("me", Gson().toJson(testSession().me))
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .on("feature-flags", "{}")
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope(testSession().me.id, FAMILY_ID)
        val repo = signedIn(api.service(), vault)

        assertNotNull(tap(15_000) { LogWaterAction().onAction(contextWithApp(repo), glanceId, water()) })

        assertEquals(1, posts("families/$FAMILY_ID/measurements"))
        assertEquals(250, WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() }).water?.loggedMl)
        assertNotNull("a glass belongs to its day", runBlocking { repo.offlineQueue()!!.projectionSnapshot() }.single().dayStartMs)
    }

    /** A glass the replay drain sent before the tap's own sender got the lease is on the server too. */
    @Test
    fun aGlassTheReplayDrainSentFirstStillRebuildsTheTile() {
        val meCalls = AtomicInteger()
        api = FakeApi()
        val counting = object : ApiService by api.service() {
            override suspend fun me(): Me {
                meCalls.incrementAndGet()
                throw java.io.IOException("not needed here")
            }
        }
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = signedIn(counting, vault)
        val queue = repo.offlineQueue()!!
        runBlocking { queue.sendMutex.lock() }
        val drain = CoroutineScope(Dispatchers.Default).launch {
            while (queue.snapshot().isEmpty()) kotlinx.coroutines.delay(10)
            queue.acknowledge(queue.snapshot().single().idempotencyKey, "row-1")
            queue.sendMutex.unlock()
        }

        assertNotNull(tap(10_000) { LogWaterAction().onAction(contextWithApp(repo), glanceId, water()) })

        runBlocking { drain.join() }
        assertEquals("the glass is not sent twice", 0, posts("families/$FAMILY_ID/measurements"))
        assertTrue("the tile is rebuilt from the server", meCalls.get() > 0)
    }

    /** With the offline queue wired in, a dose the server refuses is not ticked off and is kept for review. */
    @Test
    fun aDoseRefusedThroughTheOfflineQueueIsNotCounted() {
        api = FakeApi().onMethod(
            "families/$FAMILY_ID/supplements/sup-refused/log",
            "POST",
            """{"detail":"Supplement not found"}""",
            statusCode = 404,
        )
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        signedIn(api.service())
        val repo = DossierMDRepository(
            api.service(), TokenStore(appContext), HealthConnectManager(appContext), vault = vault, appContext = appContext,
        )
        val due = oneDoseDue("sup-refused").toJson()
        runBlocking { repo.tokens.setWidgetSnapshot(due) }
        val ctx = contextWithApp(repo)

        repeat(2) { assertNotNull(tap(10_000) { LogDoseAction().onAction(ctx, glanceId, dose("sup-refused")) }) }

        assertEquals("the dose is still due", due, runBlocking { repo.tokens.widgetSnapshot() })
        // The entry is kept, so "try again" would invite a second record of the same dose.
        assertEquals(
            "Entry couldn't sync (404). It is saved on this device and needs review.",
            ShadowToast.getTextOfLatestToast(),
        )
        assertEquals("a double-tap keeps one entry", 1, runBlocking { repo.offlineQueue()!!.snapshot() }.size)
    }

    /**
     * The tap on a bad network: the write is captured into the offline queue, and the rebuild is
     * not even attempted — the write just proved the server unreachable, and the server's snapshot
     * could not show a queued entry anyway. Asking it again only held the broadcast.
     */
    @Test
    fun aTapCapturedOfflineReleasesTheBroadcastWithoutAskingTheServerAgain() {
        api = FakeApi()
        val meCalls = AtomicInteger()
        val offline = object : ApiService by api.service() {
            override suspend fun createMeasurement(
                familyId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.MeasurementCreateReceipt = throw java.net.ConnectException("Failed to connect")

            override suspend fun me(): Me {
                meCalls.incrementAndGet()
                awaitCancellation()
            }
        }
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = signedIn(offline, vault)
        val ctx = contextWithApp(repo)

        val held = tap(OfflinePolicy.WRITE_DEADLINE_MS + OfflinePolicy.SESSION_DEADLINE_MS + 2_000) {
            LogWaterAction().onAction(ctx, glanceId, water())
        }

        assertNotNull("the tap must release its broadcast", held)
        assertEquals("the glass is durable in the offline queue", 1, runBlocking { repo.offlineQueue()!!.snapshot() }.size)
        assertEquals("a tap already captured offline must not wait on the server to repaint", 0, meCalls.get())
    }

    /**
     * A tap captured offline must not latch the widget's process offline. The widget runs with no
     * screen, so nothing would ever clear the flag: every later tap in that process was
     * short-circuited and queued without trying the network, "Saved offline" on a network that had
     * come back, until the process died. Both widget writes are headless.
     */
    @Test
    fun aTapCapturedOfflineLeavesTheNextTapFreeToTryTheNetwork() {
        api = FakeApi()
        val waterAttempts = AtomicInteger()
        val offline = object : ApiService by api.service() {
            override suspend fun createMeasurement(
                familyId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.MeasurementCreateReceipt {
                waterAttempts.incrementAndGet()
                throw java.net.ConnectException("Failed to connect")
            }

            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt = throw java.net.ConnectException("Failed to connect")
        }
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = signedIn(offline, vault)
        val ctx = contextWithApp(repo)
        val budget = OfflinePolicy.WRITE_DEADLINE_MS + OfflinePolicy.SESSION_DEADLINE_MS + 2_000

        repeat(2) {
            assertNotNull(tap(budget) { LogWaterAction().onAction(ctx, glanceId, water()) })
            assertFalse("a widget capture must not mark this process offline", OfflineState.offline)
        }
        // The send runs detached, behind the queue's send lease, and a tap stops waiting for it at the
        // write deadline. Give the second one as long again before counting.
        val sent = System.nanoTime() + java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(OfflinePolicy.WRITE_DEADLINE_MS)
        while (waterAttempts.get() < 2 && System.nanoTime() < sent) Thread.sleep(20)
        assertEquals("the second glass must try the network again", 2, waterAttempts.get())

        assertNotNull(tap(budget) { LogDoseAction().onAction(ctx, glanceId, dose("sup-offline")) })
        assertFalse("a dose tick captured offline must not mark this process offline", OfflineState.offline)
        assertEquals("every tap is durable in the offline queue", 3, runBlocking { repo.offlineQueue()!!.snapshot() }.size)
    }

    /** The widget half: a write that neither synced nor queued is said aloud, not repainted over. */
    @Test
    fun aRefusedWaterTapSaysSoInsteadOfRepaintingSilently() {
        api = FakeApi().onMethod(
            "families/$FAMILY_ID/measurements",
            "POST",
            """{"detail":[{"loc":["body","value"],"msg":"too large"}]}""",
            statusCode = 422,
        )
        val ctx = contextWithApp(signedIn(api.service()))

        assertNotNull(tap(10_000) { LogWaterAction().onAction(ctx, glanceId, water()) })

        assertEquals("Couldn't log water — open DossierMD to try again", ShadowToast.getTextOfLatestToast())
        assertEquals("a refused write says one thing, never a success as well", 1, ShadowToast.shownToastCount())
    }

    /**
     * A dose the server refused (deleted on another device) is said aloud, and — because nothing
     * was logged — the same tap is servable again at once. The re-entry guard must never swallow
     * the retry of a tap that recorded nothing.
     */
    @Test
    fun aRefusedDoseIsSaidAloudAndCanBeRetriedAtOnce() {
        api = FakeApi().onMethod(
            "families/$FAMILY_ID/supplements/sup-gone/log",
            "POST",
            """{"detail":"Supplement not found"}""",
            statusCode = 404,
        )
        val ctx = contextWithApp(signedIn(api.service()))

        assertNotNull(tap(10_000) { LogDoseAction().onAction(ctx, glanceId, dose("sup-gone")) })
        assertEquals("Couldn't log that dose — open DossierMD to try again", ShadowToast.getTextOfLatestToast())

        assertNotNull(tap(10_000) { LogDoseAction().onAction(ctx, glanceId, dose("sup-gone")) })
        assertEquals("a tap that logged nothing must be retryable", 2, posts("families/$FAMILY_ID/supplements/sup-gone/log"))
    }

    /**
     * The duplicate-dose shape: manifest broadcasts are served one at a time, so the second half of
     * a double-tap is not dropped by the system — it is queued, and delivered the moment the first
     * tap releases the broadcast. Sequential calls are exactly that delivery order.
     */
    @Test
    fun aRepeatTapOnTheSameDoseIsNotLoggedTwice() {
        api = FakeApi().onMethod(
            "families/$FAMILY_ID/supplements/sup-1/log",
            "POST",
            """{"id":"int-1","supplement_id":"sup-1","member_id":"mem-1","taken_on":"2026-09-23"}""",
        )
        val ctx = contextWithApp(signedIn(api.service()))

        assertNotNull(tap(10_000) { LogDoseAction().onAction(ctx, glanceId, dose("sup-1")) })
        assertNotNull(tap(10_000) { LogDoseAction().onAction(ctx, glanceId, dose("sup-1")) })

        assertEquals("a double-tap must not record the dose twice", 1, posts("families/$FAMILY_ID/supplements/sup-1/log"))
    }

    /**
     * Water is deliberately NOT guarded: every "+250 ml" is a glass of its own, and the widget's
     * rule is that a pocket-tap costs one extra glass, never a lost one. Pinned so a guard added
     * for doses never grows to cover it.
     */
    @Test
    fun aSecondWaterTapIsNeverDropped() {
        api = FakeApi().onMethod("families/$FAMILY_ID/measurements", "POST", MEASUREMENT_JSON)
        val ctx = contextWithApp(signedIn(api.service()))

        assertNotNull(tap(10_000) { LogWaterAction().onAction(ctx, glanceId, water()) })
        assertNotNull(tap(10_000) { LogWaterAction().onAction(ctx, glanceId, water()) })

        assertEquals("two taps are two glasses", 2, posts("families/$FAMILY_ID/measurements"))
    }

    /**
     * A rebuild abandoned at its deadline publishes nothing.
     *
     * Every fetch in `refreshWidget` swallows its own failure — the cancellation included — so a
     * rebuild cancelled mid-flight used to run on to the end with whatever slices it had, and push
     * that half-empty snapshot to the watch. Bounding the rebuild is what makes that reachable, so
     * the bound and this guard land together.
     */
    @Test
    fun aRebuildAbandonedAtItsDeadlinePublishesNothing() {
        api = FakeApi()
        val stalls = object : ApiService by api.service() {
            override suspend fun events(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
                viewerTz: String?,
                includeOff: Boolean?,
            ): List<EventOut> = awaitCancellation()
        }
        val repo = signedIn(stalls)
        runBlocking {
            repo.tokens.setWidgetSnapshot(
                WidgetSnapshot(familyId = FAMILY_ID, memberId = "mem-1", eventsTotal = 7).toJson(),
            )
        }
        val ctx = contextWithApp(repo)

        assertNotNull(
            tap(10_000) { withTimeoutOrNull(300) { refreshWidget(ctx, repo, testSession()) } },
        )

        assertTrue(
            "a cancelled rebuild must not publish a partial snapshot to the widgets or the watch",
            ShadowLog.getLogsForTag(WEAR_LOG_TAG).none { it.msg.startsWith("snapshot rebuilt") },
        )
        assertEquals(
            "the last good snapshot stays in place",
            7,
            WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() }).eventsTotal,
        )
    }

    // --- a dose the tile could not confirm (review) ------------------------------------
    // Ids are unique per test here too: the dose guard's served window is process-wide.

    /**
     * A synced dose whose rebuild did not land is ticked off locally.
     *
     * The rebuild runs on the unlock's budget, and on a slow link — or for a CGM-heavy account — it
     * does not land in time. The tile then re-rendered the unchanged cache: "○ Metformin", still
     * bound to log it, and the server does not dedupe intakes, so the next deliberate tap on it
     * recorded the dose a second time.
     */
    @Test
    fun aSyncedDoseTheTileCouldNotConfirmIsTickedOffLocally() {
        api = FakeApi().onMethod("families/$FAMILY_ID/supplements/sup-sync-local/log", "POST", INTAKE_JSON)
        val stalls = object : ApiService by api.service() {
            override suspend fun me(): Me = awaitCancellation()
        }
        val repo = signedIn(stalls)
        runBlocking { repo.tokens.setWidgetSnapshot(oneDoseDue("sup-sync-local").toJson()) }
        val ctx = contextWithApp(repo)

        assertNotNull(
            tap(OfflinePolicy.WRITE_DEADLINE_MS + OfflinePolicy.SESSION_DEADLINE_MS + 2_000) {
                LogDoseAction().onAction(ctx, glanceId, dose("sup-sync-local"))
            },
        )

        val stored = WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() })
        assertTrue("a logged dose must not stay on the tile as due, bound to log it again", stored.meds.single().taken)
        assertEquals(DosesSnap(taken = 1, target = 1), stored.doses)
    }

    /**
     * A cache stamped in the future — a clock that ran ahead and was set back — is not a rebuild
     * that read the write: the dose is still ticked off, or the tile looked unchanged after a write
     * that worked, and invited the second tap the server does not dedupe.
     */
    @Test
    fun aCacheStampedInTheFutureDoesNotPassForTheTapsRebuild() {
        api = FakeApi().onMethod("families/$FAMILY_ID/supplements/sup-future/log", "POST", INTAKE_JSON)
        val stalls = object : ApiService by api.service() {
            override suspend fun me(): Me = awaitCancellation()
        }
        val repo = signedIn(stalls)
        val ahead = oneDoseDue("sup-future").let { it.copy(syncedAt = it.syncedAt + 3_600_000L) }
        runBlocking { repo.tokens.setWidgetSnapshot(ahead.toJson()) }
        val ctx = contextWithApp(repo)

        assertNotNull(
            tap(OfflinePolicy.WRITE_DEADLINE_MS + OfflinePolicy.SESSION_DEADLINE_MS + 2_000) {
                LogDoseAction().onAction(ctx, glanceId, dose("sup-future"))
            },
        )

        val stored = WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() })
        assertTrue("the logged dose is ticked off", stored.meds.single().taken)
        assertEquals(DosesSnap(taken = 1, target = 1), stored.doses)
    }

    /** The same for a tap captured offline, whose rebuild is skipped by design. */
    @Test
    fun aDoseCapturedOfflineIsTickedOffLocally() {
        val repo = offlineRepo()
        runBlocking { repo.tokens.setWidgetSnapshot(oneDoseDue("sup-offline-local").toJson()) }
        val ctx = contextWithApp(repo)

        assertNotNull(tap(10_000) { LogDoseAction().onAction(ctx, glanceId, dose("sup-offline-local")) })

        assertEquals("the dose is durable in the offline queue", 1, runBlocking { repo.offlineQueue()!!.snapshot() }.size)
        val stored = WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() })
        assertTrue("a queued dose must not stay on the tile as due", stored.meds.single().taken)
    }

    /**
     * A dose captured offline starts the repeat window too. It is as served as a synced one — it
     * will replay — and every queued entry carries its own idempotency key, so the second half of an
     * offline double-tap would replay as a second intake.
     */
    @Test
    fun anOfflineDoubleTapQueuesOneDose() {
        val repo = offlineRepo()
        runBlocking { repo.tokens.setWidgetSnapshot(oneDoseDue("sup-offline-double").toJson()) }
        val ctx = contextWithApp(repo)

        assertNotNull(tap(10_000) { LogDoseAction().onAction(ctx, glanceId, dose("sup-offline-double")) })
        assertNotNull(tap(10_000) { LogDoseAction().onAction(ctx, glanceId, dose("sup-offline-double")) })

        assertEquals(
            "a double-tap captured offline must queue one dose, not two",
            1,
            runBlocking { repo.offlineQueue()!!.snapshot() }.size,
        )
    }

    /**
     * A rebuild that published as its deadline fired is not counted again.
     *
     * `withTimeoutOrNull` answers null whenever its deadline fires, even when the block runs on and
     * publishes — and the rebuild's publishing tail swallows the cancellation. The tap then counted
     * the dose into a snapshot the server had already counted it in: a twice-daily regimen ticked
     * off, and its tally completed, after its FIRST dose.
     */
    @Test
    fun aRebuildThatPublishedAsItsDeadlineFiredIsNotCountedAgain() {
        api = FakeApi().onMethod("families/$FAMILY_ID/supplements/sup-landed-late/log", "POST", INTAKE_JSON)
        lateinit var repo: DossierMDRepository
        val publishesThenStalls = object : ApiService by api.service() {
            // The rebuild's publish, just before the deadline: the server's own count, stamped now.
            override suspend fun me(): Me {
                repo.tokens.setWidgetSnapshot(
                    twiceDaily("sup-landed-late", dosesToday = 1).copy(syncedAt = System.currentTimeMillis()).toJson(),
                )
                awaitCancellation()
            }
        }
        repo = signedIn(publishesThenStalls)
        runBlocking { repo.tokens.setWidgetSnapshot(twiceDaily("sup-landed-late", dosesToday = 0).toJson()) }
        val ctx = contextWithApp(repo)

        assertNotNull(
            tap(OfflinePolicy.WRITE_DEADLINE_MS + OfflinePolicy.SESSION_DEADLINE_MS + 2_000) {
                LogDoseAction().onAction(ctx, glanceId, dose("sup-landed-late"))
            },
        )

        val stored = WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() })
        assertEquals("the server's count already holds this dose", 1, stored.meds.single().dosesToday)
        assertFalse("one dose of two is not the day's last", stored.meds.single().taken)
        assertEquals(DosesSnap(taken = 1, target = 2), stored.doses)
    }

    /**
     * A rebuild that could not read the day publishes nothing, and says so — so the tap still counts
     * its dose in. Taking "the rebuild ran" for "the rebuild landed" left the dose due on the tile.
     */
    @Test
    fun aDoseWhoseRebuildCouldNotReadTheDayIsStillTickedOffLocally() {
        api = FakeApi()
            .onMethod("families/$FAMILY_ID/supplements/sup-day-unread/log", "POST", INTAKE_JSON)
            .on("me", Gson().toJson(testSession().me))
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .on("feature-flags", "{}")
            .on("families/$FAMILY_ID/supplements", "<html>Bad Gateway</html>", statusCode = 502)
        val repo = signedIn(api.service())
        runBlocking { repo.tokens.setWidgetSnapshot(oneDoseDue("sup-day-unread").toJson()) }
        val ctx = contextWithApp(repo)

        assertNotNull(
            tap(OfflinePolicy.WRITE_DEADLINE_MS + OfflinePolicy.SESSION_DEADLINE_MS + 2_000) {
                LogDoseAction().onAction(ctx, glanceId, dose("sup-day-unread"))
            },
        )

        val stored = WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() })
        assertEquals("a logged dose must not stay on the tile as due", listOf(true), stored.meds.map { it.taken })
    }

    /**
     * A rebuild already running when the dose was tapped, that read the dose in after the write
     * landed, is not counted again.
     *
     * The tap trusts a stored snapshot to hold its dose only when it is stamped from `rebuildFrom` on,
     * and a rebuild is stamped when it BEGINS. A ReminderWorker or CGM rebuild that began before the
     * tap but read the medications five reads later — after the write had committed — stored the
     * server's count, dose included, under the earlier stamp; the tap's own rebuild missed its
     * deadline and counted the dose in a second time: a twice-daily regimen shown done after its
     * first dose, the evening one apparently taken.
     */
    @Test
    fun aConcurrentRebuildThatReadTheDoseAfterItsWriteIsNotCountedAgain() {
        api = FakeApi().onMethod("families/$FAMILY_ID/supplements/sup-concurrent/log", "POST", INTAKE_JSON)
        val base = api.service()
        val readingTheDay = CompletableDeferred<Unit>()
        val committed = CompletableDeferred<Unit>()
        val server = object : ApiService by base {
            // The server's count: the dose is in it from the moment its write commits.
            override suspend fun supplements(
                familyId: String,
                memberId: String?,
                includeInactive: Boolean,
                kind: String?,
            ): List<SupplementOut> = listOf(
                SupplementOut(
                    id = "sup-concurrent",
                    member_id = "mem-1",
                    name = "Amoxicillin",
                    frequency = "twice_daily",
                    reminder_times = listOf("08:00", "20:00"),
                    doses_today = if (committed.isCompleted) 1 else 0,
                    target_per_day = 2,
                ),
            )

            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt =
                base.logSupplement(familyId, supplementId, idempotencyKey, body).also { committed.complete(Unit) }

            // The worker's rebuild is still reading the day when the tap's write lands.
            override suspend fun events(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
                viewerTz: String?,
                includeOff: Boolean?,
            ): List<EventOut> {
                readingTheDay.complete(Unit)
                committed.await()
                return emptyList()
            }

            // The tap's own rebuild never lands.
            override suspend fun me(): Me = awaitCancellation()
        }
        val repo = signedIn(server)
        runBlocking { repo.tokens.setWidgetSnapshot(twiceDaily("sup-concurrent", dosesToday = 0).toJson()) }
        val ctx = contextWithApp(repo)
        val worker = CoroutineScope(Dispatchers.Default).launch { refreshWidget(ctx, repo, testSession()) }
        try {
            assertNotNull("the worker's rebuild must be under way first", tap(5_000) { readingTheDay.await() })

            assertNotNull(
                tap(OfflinePolicy.WRITE_DEADLINE_MS + OfflinePolicy.SESSION_DEADLINE_MS + 2_000) {
                    LogDoseAction().onAction(ctx, glanceId, dose("sup-concurrent"))
                },
            )
            assertNotNull("the worker's rebuild must finish", tap(5_000) { worker.join() })
        } finally {
            worker.cancel()
        }

        val stored = WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() })
        assertEquals("one dose logged is one dose counted", 1, stored.meds.single().dosesToday)
        assertFalse("one dose of two is not the day's last", stored.meds.single().taken)
        assertEquals(DosesSnap(taken = 1, target = 2), stored.doses)
    }

    /**
     * A rebuild that read the medications before the dose was logged, and publishes after the tap
     * counted it in, does not undo that count.
     *
     * The tap's own rebuild missed its deadline, so it counted the dose into the cached snapshot. A
     * ReminderWorker or CGM rebuild already running read the doses BEFORE the write committed and
     * published afterwards: its pre-tap "0 of 1" went over the local count, and the dose the user had
     * just ticked off showed due again — bound to log it a second time — until the next rebuild.
     */
    @Test
    fun anOlderRebuildNeverUndoesATapsCount() {
        api = FakeApi().onMethod("families/$FAMILY_ID/supplements/sup-undone/log", "POST", INTAKE_JSON)
        val base = api.service()
        val readingTheDay = CompletableDeferred<Unit>()
        val counted = CompletableDeferred<Unit>()
        val committed = CompletableDeferred<Unit>()
        val server = object : ApiService by base {
            // The worker reads the doses first — before the tap's write commits.
            override suspend fun supplements(
                familyId: String,
                memberId: String?,
                includeInactive: Boolean,
                kind: String?,
            ): List<SupplementOut> = listOf(
                SupplementOut(
                    id = "sup-undone",
                    member_id = "mem-1",
                    name = "Metformin",
                    frequency = "daily",
                    reminder_times = listOf("08:00"),
                    doses_today = if (committed.isCompleted) 1 else 0,
                    target_per_day = 1,
                ),
            )

            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt =
                base.logSupplement(familyId, supplementId, idempotencyKey, body).also { committed.complete(Unit) }

            // ...and is still reading the day until after the tap has counted the dose in.
            override suspend fun events(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
                viewerTz: String?,
                includeOff: Boolean?,
            ): List<EventOut> {
                readingTheDay.complete(Unit)
                counted.await()
                return emptyList()
            }

            // The tap's own rebuild never lands.
            override suspend fun me(): Me = awaitCancellation()
        }
        val repo = signedIn(server)
        runBlocking { repo.tokens.setWidgetSnapshot(oneDoseDue("sup-undone").toJson()) }
        val ctx = contextWithApp(repo)
        val worker = CoroutineScope(Dispatchers.Default).launch { refreshWidget(ctx, repo, testSession()) }
        try {
            assertNotNull("the worker's rebuild must be under way first", tap(5_000) { readingTheDay.await() })
            assertNotNull(
                tap(OfflinePolicy.WRITE_DEADLINE_MS + OfflinePolicy.SESSION_DEADLINE_MS + 2_000) {
                    LogDoseAction().onAction(ctx, glanceId, dose("sup-undone"))
                },
            )
            assertTrue(
                "the tap counted its dose in",
                WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() }).meds.single().taken,
            )
            counted.complete(Unit)
            assertNotNull("the worker's rebuild must finish", tap(5_000) { worker.join() })
        } finally {
            worker.cancel()
        }

        val stored = WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() })
        assertTrue("an older rebuild must not show the logged dose as due again", stored.meds.single().taken)
        assertEquals(DosesSnap(taken = 1, target = 1), stored.doses)
    }

    @Test
    fun anOlderRebuildThatReadTheDoseNeverCountsItTwice() {
        // The sibling of the case above: the worker began before the tap's write was answered, but its
        // medications read reached the server after the commit — so it already holds the dose. The
        // tap's count, re-applied on top as "one more", showed a twice-daily regimen done after one dose.
        api = FakeApi().onMethod("families/$FAMILY_ID/supplements/sup-crossed/log", "POST", INTAKE_JSON)
        val base = api.service()
        val readingTheDay = CompletableDeferred<Unit>()
        val counted = CompletableDeferred<Unit>()
        val server = object : ApiService by base {
            // The read crossed the write: the server already counts the dose.
            override suspend fun supplements(
                familyId: String,
                memberId: String?,
                includeInactive: Boolean,
                kind: String?,
            ): List<SupplementOut> = listOf(
                SupplementOut(
                    id = "sup-crossed",
                    member_id = "mem-1",
                    name = "Amoxicillin",
                    frequency = "twice_daily",
                    reminder_times = listOf("08:00", "20:00"),
                    doses_today = 1,
                    target_per_day = 2,
                ),
            )

            override suspend fun events(
                familyId: String,
                memberId: String?,
                start: String?,
                end: String?,
                limit: Int?,
                viewerTz: String?,
                includeOff: Boolean?,
            ): List<EventOut> {
                readingTheDay.complete(Unit)
                counted.await()
                return emptyList()
            }

            // The tap's own rebuild never lands.
            override suspend fun me(): Me = awaitCancellation()
        }
        val repo = signedIn(server)
        runBlocking { repo.tokens.setWidgetSnapshot(twiceDaily("sup-crossed", dosesToday = 0).toJson()) }
        val ctx = contextWithApp(repo)
        val worker = CoroutineScope(Dispatchers.Default).launch { refreshWidget(ctx, repo, testSession()) }
        try {
            assertNotNull("the worker's rebuild must be under way first", tap(5_000) { readingTheDay.await() })
            assertNotNull(
                tap(OfflinePolicy.WRITE_DEADLINE_MS + OfflinePolicy.SESSION_DEADLINE_MS + 2_000) {
                    LogDoseAction().onAction(ctx, glanceId, dose("sup-crossed"))
                },
            )
            assertEquals(
                "the tap counted its dose in",
                1,
                WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() }).meds.single().dosesToday,
            )
            counted.complete(Unit)
            assertNotNull("the worker's rebuild must finish", tap(5_000) { worker.join() })
        } finally {
            worker.cancel()
        }

        val stored = WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() })
        val row = stored.meds.single()
        assertEquals("one dose, counted once", 1, row.dosesToday)
        assertFalse("the second dose is still due", row.taken)
        assertEquals(DosesSnap(taken = 1, target = 2), stored.doses)
    }

    /** A Meds widget with one twice-daily dose, [dosesToday] of it taken; its age unknown. */
    private fun twiceDaily(supplementId: String, dosesToday: Int) = WidgetSnapshot(
        familyId = FAMILY_ID,
        memberId = "mem-1",
        doses = DosesSnap(taken = dosesToday, target = 2),
        meds = listOf(
            MedSnap(supplementId, "08:00", "Amoxicillin", taken = false, dosesToday = dosesToday, perDay = 2),
        ),
    )

    /** Signed in with a vault, on a network that refuses every connection. */
    private fun offlineRepo(): DossierMDRepository {
        api = FakeApi()
        val offline = object : ApiService by api.service() {
            override suspend fun logSupplement(
                familyId: String,
                supplementId: String,
                idempotencyKey: String?,
                body: okhttp3.RequestBody,
            ): com.dossiermd.data.CreateReceipt = throw java.net.ConnectException("Failed to connect")
        }
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        return signedIn(offline, vault)
    }

    /** A Meds widget with one once-daily dose still due today. */
    private fun oneDoseDue(supplementId: String) = WidgetSnapshot(
        familyId = FAMILY_ID,
        memberId = "mem-1",
        doses = DosesSnap(taken = 0, target = 1),
        meds = listOf(MedSnap(supplementId, "08:00", "Metformin", taken = false, dosesToday = 0, perDay = 1)),
        syncedAt = System.currentTimeMillis(),
    )

    // --- the dose guard's windows, at the level they are decided --------------------------------
    // Ids here are unique to each test: the guard is process-wide and Robolectric restarts its
    // clock at the same value for every test, so a shared id would carry a window across tests.

    @Test
    fun aServedDoseRefusesTapsUntilItsRepeatWindowPasses() {
        assertTrue(WidgetDoseGuard.begin("g-served", nowMs = 1_000))
        // Stamped at RELEASE — after the rebuild — because that is when a queued tap arrives.
        WidgetDoseGuard.finish("g-served", served = true, nowMs = 5_000)
        assertFalse(
            "the queued second half of a double-tap arrives just after release",
            WidgetDoseGuard.begin("g-served", nowMs = 5_010),
        )
        assertTrue(
            "a later tap must be servable again — a tap that does nothing at all is its own bug",
            WidgetDoseGuard.begin("g-served", nowMs = 5_000 + WidgetDoseGuard.REPEAT_WINDOW_MS),
        )
        WidgetDoseGuard.finish("g-served", served = false)
    }

    @Test
    fun anUnservedDoseIsReleasedAtOnceAndAnInFlightOneIsNot() {
        assertTrue(WidgetDoseGuard.begin("g-flight", nowMs = 1_000))
        assertFalse(
            "a second tap while the first is still writing must be dropped",
            WidgetDoseGuard.begin("g-flight", nowMs = 1_010),
        )
        WidgetDoseGuard.finish("g-flight", served = false, nowMs = 1_020)
        assertTrue(
            "a tap that logged nothing must be retryable at once",
            WidgetDoseGuard.begin("g-flight", nowMs = 1_030),
        )
        WidgetDoseGuard.finish("g-flight", served = false)
    }

    @Test
    fun theServedMemoryIsBounded() {
        for (n in 0..WidgetDoseGuard.MAX_REMEMBERED + 1) {
            WidgetDoseGuard.begin("g-bound-$n", nowMs = 2_000)
            WidgetDoseGuard.finish("g-bound-$n", served = true, nowMs = 2_000)
        }
        assertTrue(
            "the oldest served supplement must be forgotten, not remembered for the process's life",
            WidgetDoseGuard.begin("g-bound-0", nowMs = 2_001),
        )
        WidgetDoseGuard.finish("g-bound-0", served = false)
    }

    /** A locked app still writes nothing, and says nothing about a write it never attempted. */
    @Test
    fun aTapWithNoSessionWritesNothing() {
        api = FakeApi()
        val ctx = contextWithApp(
            DossierMDRepository(api.service(), TokenStore(appContext), HealthConnectManager(appContext)),
        )

        assertNotNull(tap(10_000) { LogWaterAction().onAction(ctx, glanceId, water()) })

        assertTrue("nothing may be posted without a session", api.requests.none { it.startsWith("POST") })
        assertNull(ShadowToast.getTextOfLatestToast())
    }

    private companion object {
        const val INTAKE_JSON =
            """{"id":"int-1","supplement_id":"sup-sync-local","member_id":"mem-1","taken_on":"2026-09-23"}"""

        const val MEASUREMENT_JSON =
            """{"id":"m-1","member_id":"mem-1","metric_type":"other","custom_metric":"hydration",""" +
                """"value":250,"unit":"ml","measured_at":"2026-09-23T12:00:00Z"}"""
    }
}
