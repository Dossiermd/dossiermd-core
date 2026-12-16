package com.dossiermd.data

import android.os.Looper
import java.lang.management.ManagementFactory
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config

/**
 * No `mm_session` edit may need the main looper.
 *
 * DataStore 1.1.1 runs an edit's transform in the CALLER's context and runs one store's edits one
 * at a time. The app launches preference writes (theme, date style, the account timezone) from the
 * main dispatcher, so such a write's transform waits for the main looper, and every later edit of
 * the store waits behind it. `TokenStore` holds its session monitor across its own edits on an IO
 * thread, and the main thread takes that monitor too (lock, unlock, `refreshOwner`). With a Main
 * write queued first, the IO thread waits for Main while Main waits for the monitor: the app froze
 * until it was force-quit, and a test fork wedged for 1132 s.
 *
 * The looper is paused and never idled while a test runs, which is what a busy or blocked main
 * thread looks like to that queued transform. Each wait is bounded, so a regression fails here
 * rather than hanging the fork.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class TokenStoreMainLooperTest {
    private val tokens = TokenStore(RuntimeEnvironment.getApplication())
    private val jobs = mutableListOf<Job>()

    // The store is one DataStore per process. Let whatever a regression left queued behind the
    // looper finish, so the next class does not inherit a wedged store, then wipe it.
    @After fun cleanup() {
        // Idled in a loop, not joined: each write resumes on Main when it finishes, and a join
        // here would block the very looper that resumption is posted to.
        val until = System.currentTimeMillis() + 10_000
        while (jobs.any { it.isActive } && System.currentTimeMillis() < until) {
            shadowOf(Looper.getMainLooper()).idle()
            Thread.sleep(5)
        }
        runBlocking { kotlinx.coroutines.withTimeout(10_000) { tokens.clear() } }
    }

    /** A preference write from the main dispatcher, queued before this returns: Main.immediate runs
     *  it inline up to the DataStore edit, as `persistDisplayPrefs` does from a view model. */
    private fun queueMainWrite(write: suspend TokenStore.() -> Unit) {
        jobs += CoroutineScope(Dispatchers.Main.immediate).launch { tokens.write() }
    }

    @Test fun aClearOffMainIsNotHeldBehindAMainLaunchedEdit() {
        runBlocking { kotlinx.coroutines.withTimeout(10_000) { tokens.save(TokenPair("access", "refresh")) } }
        queueMainWrite { setThemeMode("DARK") }

        val failure = java.util.concurrent.atomic.AtomicReference<Throwable?>()
        val clearing = Thread {
            runCatching { runBlocking { kotlinx.coroutines.withTimeout(10_000) { tokens.clear() } } }
                .onFailure { failure.set(it) }
        }.apply { isDaemon = true; start() }
        clearing.join(5_000)

        assertFalse("A sign-out waited on a preference write that needs the main looper", clearing.isAlive)
        failure.get()?.let { throw it }
    }

    @Test fun aSaveOffMainDoesNotWedgeAMainThreadOwnerRead() {
        queueMainWrite { discardLegacyFormatPreferences() }
        val monitor = sessionMonitor()
        val failure = java.util.concurrent.atomic.AtomicReference<Throwable?>()
        val saving = Thread {
            runCatching { runBlocking { kotlinx.coroutines.withTimeout(10_000) { tokens.save(TokenPair("access", "refresh")) } } }
                .onFailure { failure.set(it) }
        }
            .apply { isDaemon = true; start() }
        // Let the save take the session monitor for its edit (or finish) before Main asks for it.
        val until = System.currentTimeMillis() + 2_000
        while (saving.isAlive && monitorHolder(monitor) == null && System.currentTimeMillis() < until) Thread.sleep(1)

        // The main thread cannot be rescued from a monitor it is waiting on, so the watchdog
        // interrupts the thread holding it instead: its runBlocking cancels the edit and lets go.
        val done = java.util.concurrent.CountDownLatch(1)
        val wedged = AtomicBoolean(false)
        val watchdog = Thread {
            if (!done.await(5, java.util.concurrent.TimeUnit.SECONDS)) {
                wedged.set(true)
                monitorHolder(monitor)?.interrupt()
            }
        }.apply { isDaemon = true; start() }
        val owner = tokens.refreshOwner()
        done.countDown()
        watchdog.join(6_000)
        saving.join(5_000)

        assertFalse("The main thread waited on the session monitor behind a queued Main-context edit", wedged.get())
        assertFalse("The save did not finish within its bound", saving.isAlive)
        failure.get()?.let { throw it }
        assertNotNull("The save never published", owner)
    }

    /** The monitor every `TokenStore` session read and mutation serialises on. Reflection, because
     *  the store deliberately exposes no way to hold it. */
    private fun sessionMonitor(): Any =
        TokenStore::class.java.getDeclaredField("sessionMutationLock").apply { isAccessible = true }.get(tokens)!!

    /** The thread holding [monitor] right now, or null. */
    private fun monitorHolder(monitor: Any): Thread? {
        val target = System.identityHashCode(monitor)
        val mx = ManagementFactory.getThreadMXBean()
        val id = mx.dumpAllThreads(true, false).firstOrNull { info ->
            info.lockedMonitors.any { it.identityHashCode == target }
        }?.threadId ?: return null
        return Thread.getAllStackTraces().keys.firstOrNull { it.id == id }
    }
}
