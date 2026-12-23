package com.dossiermd.ui

import android.os.Looper
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflineVault
import java.lang.management.ManagementFactory
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The workout editor must never wait on [TokenStore]'s session monitor from the main thread.
 *
 * `TokenStore.refreshOwner()` is `synchronized(sessionMutationLock) { runBlocking { DataStore read } }`.
 * The editor called it from composition (to pin the capture owner) and again from the draft autosave,
 * a `collectLatest { delay(400) … }` on the Compose main dispatcher — so every pause in typing a
 * workout did a blocking disk read on Main, and whenever that monitor was held (a token refresh, a
 * sign-out's two DataStore edits, a rejection clearing the session) the UI froze behind it.
 *
 * Rather than time a freeze, these tests hold the real monitor from another thread and watch the
 * main thread's own state: a main thread BLOCKED on exactly that monitor is the defect, whatever
 * the timings of the machine running the suite.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class WorkoutEditorSessionMonitorTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @get:Rule val tmp = org.junit.rules.TemporaryFolder()
    private lateinit var repo: DossierMDRepository
    private lateinit var vault: OfflineVault
    private val key = javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES")
    private val context get() = RuntimeEnvironment.getApplication()
    private val draft = WorkoutDraftData(FAMILY_ID, "mem-1", "2026-09-17", title = "Evening strength",
        exercises = listOf(WorkoutDraftExercise(name = "Squat", sets = listOf(WorkoutDraftSet(completed = true, weight = "40", reps = "8")))),
        submissionKey = "monitor-test-key-0001")

    @Before fun setup() {
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(context) }
        api = FakeApi()
        vault = OfflineVault(tmp.root, { key }).also { it.setActiveScope("user-1", FAMILY_ID) }
        repo = api.repository(vault)
        runBlocking { repo.tokens.save(TokenPair("access-user-1", "refresh-user-1")) }
    }

    @After fun cleanup() {
        api.stop()
        OfflineState.markOnline()
        runBlocking { repo.tokens.clear(); WorkoutDraftStore.clear(context) }
    }

    private fun render() {
        compose.renderScreen {
            WorkoutEditorDialog(repo, FAMILY_ID, "mem-1", draft.day, null, emptyList(),
                initialDraft = draft, onDismiss = {}, onSaved = {})
        }
        compose.awaitText("Log a workout")
    }

    private fun awaitSavedDraftTitle(title: String) = compose.waitUntil(10_000) {
        runBlocking { WorkoutDraftStore.load(context) }?.title == title
    }

    @Test fun openingTheEditorDoesNotWaitOnTheSessionMonitorOnTheMainThread() {
        val watch = MainThreadMonitorWatch(sessionMonitor(repo.tokens))
        try {
            val holder = watch.holdFor(2_000)
            render()
            holder.join()
            // The owner is still pinned — the autosave, which needs it, writes the draft.
            awaitSavedDraftTitle("Evening strength")
        } finally { watch.close() }
        Assert.assertFalse(
            "Composing the workout editor waited on TokenStore's session monitor on the main thread",
            watch.mainThreadWaited,
        )
    }

    @Test fun theDraftAutosaveChecksItsOwnerOffTheMainThread() {
        render()
        awaitSavedDraftTitle("Evening strength")
        val watch = MainThreadMonitorWatch(sessionMonitor(repo.tokens))
        try {
            val holder = watch.holdFor(2_000)
            // A keystroke re-arms the 400 ms autosave, which re-checks the capture owner.
            compose.onNode(hasSetTextAction() and hasText("Evening strength")).performTextReplacement("Morning strength")
            compose.mainClock.advanceTimeBy(1_000)
            awaitSavedDraftTitle("Morning strength")
            holder.join()
        } finally { watch.close() }
        Assert.assertFalse(
            "The draft autosave waited on TokenStore's session monitor on the main thread",
            watch.mainThreadWaited,
        )
    }

    /**
     * Saving calls `DossierMDRepository.logWorkout`, which checks the capture owner at entry and
     * again around the POST. Both callers, the finish dialog and
     * the GPS route save, run it on the Compose main dispatcher, so a held monitor froze the dialog.
     *
     * Called from `Dispatchers.Main` directly rather than by tapping Save: the compose test's
     * effect dispatcher resumes a coroutine on whichever thread resumes it, so after the editor's
     * first IO hop a tapped save no longer runs on the main thread here, as it does on a device.
     */
    @Test fun savingAWorkoutDoesNotWaitOnTheSessionMonitorOnTheMainThread() {
        val path = "families/$FAMILY_ID/workout-sessions"
        api.onMethod(path, "POST", """{"id":"workout-1","idempotent_replay":true}""", 201)
        val body = com.google.gson.Gson().toJson(com.dossiermd.data.WorkoutSessionCreate("mem-1", draft.day,
            title = "Evening strength", exercises = emptyList()))
        var outcome: Result<com.dossiermd.data.QuickLogOutcome>? = null
        val watch = MainThreadMonitorWatch(sessionMonitor(repo.tokens))
        try {
            val holder = watch.holdFor(2_000)
            CoroutineScope(Dispatchers.Main.immediate).launch {
                outcome = runCatching { repo.logWorkout(FAMILY_ID, body, "monitor-test-key-0001") }
            }
            // Each resumption is posted to the main looper, which nothing else idles here.
            val until = System.currentTimeMillis() + 10_000
            while (outcome == null && System.currentTimeMillis() < until) {
                org.robolectric.Shadows.shadowOf(Looper.getMainLooper()).idle()
                Thread.sleep(5)
            }
            holder.join()
        } finally { watch.close() }
        Assert.assertEquals(com.dossiermd.data.QuickLogOutcome.SYNCED, outcome?.getOrThrow())
        Assert.assertFalse(
            "Saving the workout waited on TokenStore's session monitor on the main thread",
            watch.mainThreadWaited,
        )
    }

    @Test fun aDraftDiscardedWhileTheAutosaveWaitedOnItsOwnerIsNotWrittenBack() {
        render()
        awaitSavedDraftTitle("Evening strength")
        val lock = queueMonitor()
        val release = holdMonitor(lock)
        try {
            compose.onNode(hasSetTextAction() and hasText("Evening strength")).performTextReplacement("Morning strength")
            compose.mainClock.advanceTimeBy(1_000)
            // The autosave has passed its "is the draft suppressed?" check and is parked on the owner check.
            compose.waitUntil(5_000) { threadsBlockedOn(lock) > 0 }
            compose.onNodeWithContentDescription("Close the workout editor").performClick()
            compose.onNodeWithText("Discard workout", substring = false).performClick()
            compose.waitUntil(5_000) { runBlocking { WorkoutDraftStore.load(context) } == null }
        } finally { release() }

        // The monitor is free and the parked autosave resumes. It must see the discard rather than
        // write its now-stale json — that brought a thrown-away workout back as "Resume workout".
        val until = System.currentTimeMillis() + 1_500
        compose.waitUntil(10_000) {
            Assert.assertNull("The discarded workout came back as a draft", runBlocking { WorkoutDraftStore.load(context) }?.title)
            System.currentTimeMillis() >= until && threadsBlockedOn(lock) == 0
        }
    }

    /**
     * Holding the monitor through several pauses in typing parks ONE IO thread, not one per pause.
     *
     * Cancelling a coroutine cannot free a thread blocked entering a monitor, so it looked as if
     * every pause would park another IO thread behind a long hold (a sign-out's wipe) —
     * the saturation `TokenStore`'s own kdoc warns about. It does not, because `collectLatest`
     * cancels AND JOINS the previous autosave before starting the next (kotlinx.coroutines
     * `ChannelFlowTransformLatest`), and the parked one cannot finish until its check returns. This
     * pins that: an autosave that ever launched its owner check outside the collector's own
     * coroutine would start parking a thread per pause.
     */
    @Test fun pausesInTypingWhileTheMonitorIsHeldParkOneOwnerCheck() {
        render()
        awaitSavedDraftTitle("Evening strength")
        val lock = queueMonitor()
        val release = holdMonitor(lock)
        var parked = 0
        try {
            var shown = "Evening strength"
            for (next in listOf("Morning strength", "Morning squats", "Morning legs")) {
                compose.onNode(hasSetTextAction() and hasText(shown)).performTextReplacement(next)
                shown = next
                compose.mainClock.advanceTimeBy(1_000)
                compose.waitUntil(5_000) { threadsBlockedOn(lock) > 0 }
            }
            // Give every autosave that is going to reach the monitor the time to get there.
            val until = System.currentTimeMillis() + 1_000
            compose.waitUntil(10_000) {
                parked = maxOf(parked, threadsBlockedOn(lock))
                System.currentTimeMillis() >= until
            }
        } finally { release() }

        Assert.assertEquals("Each pause in typing parked another IO thread on the vault's queue monitor", 1, parked)
        // And the newest text is still what gets saved once the monitor frees.
        awaitSavedDraftTitle("Morning legs")
    }

    /** How many threads are waiting to enter [lock] right now. */
    private fun threadsBlockedOn(lock: Any): Int {
        val target = System.identityHashCode(lock)
        val threads = ManagementFactory.getThreadMXBean()
        return threads.getThreadInfo(threads.allThreadIds).count {
            it?.threadState == Thread.State.BLOCKED && it.lockInfo?.identityHashCode == target
        }
    }

    /** Takes [lock] on another thread until the returned function is called (or 20 s pass). */
    private fun holdMonitor(lock: Any): () -> Unit {
        val held = CountDownLatch(1)
        val release = CountDownLatch(1)
        Thread { synchronized(lock) { held.countDown(); release.await(20, TimeUnit.SECONDS) } }
            .apply { isDaemon = true; start() }
        check(held.await(5, TimeUnit.SECONDS)) { "could not take the monitor" }
        return { release.countDown() }
    }

    /** The monitor every `TokenStore` session read and mutation serialises on. Reflection, because
     *  the store deliberately exposes no way to hold it — and holding the REAL one is the point. */
    private fun sessionMonitor(tokens: TokenStore): Any =
        TokenStore::class.java.getDeclaredField("sessionMutationLock").apply { isAccessible = true }.get(tokens)!!

    /** The monitor the autosave's owner check enters to compare the login's queue. */
    private fun queueMonitor(): Any =
        OfflineVault::class.java.getDeclaredField("queueMembership").apply { isAccessible = true }.get(vault)!!

    /** Samples the main thread's state and records whether it was ever blocked on [lock]. */
    private class MainThreadMonitorWatch(private val lock: Any) : AutoCloseable {
        private val main = Looper.getMainLooper().thread
        private val threads = ManagementFactory.getThreadMXBean()
        private val target = System.identityHashCode(lock)
        @Volatile private var running = true
        @Volatile var mainThreadWaited = false
            private set
        private val sampler = Thread {
            while (running) {
                val info = threads.getThreadInfo(main.id)
                if (info?.threadState == Thread.State.BLOCKED && info.lockInfo?.identityHashCode == target) {
                    mainThreadWaited = true
                }
                Thread.sleep(1)
            }
        }.apply { isDaemon = true; start() }

        /** Take [lock] on another thread and keep it for [millis] — a slow refresh, a sign-out's
         *  DataStore edits. Returns once the lock is actually held. */
        fun holdFor(millis: Long): Thread {
            val held = CountDownLatch(1)
            val holder = Thread { synchronized(lock) { held.countDown(); Thread.sleep(millis) } }
                .apply { isDaemon = true; start() }
            check(held.await(5, TimeUnit.SECONDS)) { "could not take the monitor" }
            return holder
        }

        override fun close() { running = false; sampler.join(5_000) }
    }
}
