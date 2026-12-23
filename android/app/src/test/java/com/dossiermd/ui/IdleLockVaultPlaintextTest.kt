package com.dossiermd.ui

import androidx.lifecycle.viewModelScope
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import java.lang.management.ManagementFactory
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.cancel
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper
import org.robolectric.util.ReflectionHelpers

/**
 * The idle lock, and the vault's decrypted read cache it has to take with it.
 *
 * `lockNow()` is reached from `onAppForegrounded()` — the process's ON_START, on the main thread —
 * and used to call `forgetOfflineVaultPlaintext()` there directly. That waits on the vault's
 * monitor, which a reader holds across a whole Keystore decrypt, so a lock that fired while an
 * offline read was decrypting froze the app on its way back from the background. The forget must
 * move off Main WITHOUT weakening the lock: the lock screen still goes up at once, and the
 * plaintext is still dropped, however the rest of the view model's life goes.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class IdleLockVaultPlaintextTest {
    @get:Rule val tmp = TemporaryFolder()

    private val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    /** Every Keystore key fetch — one per authenticated open, so a cache miss is visible. */
    private val opens = AtomicInteger()
    private val stall = AtomicBoolean(false)
    private val entered = CountDownLatch(1)
    private val release = CountDownLatch(1)

    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private lateinit var vault: OfflineVault
    private var vm: MainViewModel? = null
    private val session = testSession()
    private val pin = "246813"

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi()
            .on("families/$FAMILY_ID/usage", """{"members_used":1,"users_used":1}""")
            .on("me", Gson().toJson(session.me))
        // A key fetch that can be held open: the reader that takes it is then INSIDE `read()`,
        // mid-decrypt — the one thing the lock must not wait on. Until F2 that reader held the vault
        // monitor meanwhile; now it holds only its own dataset's read lock, so these tests pin that
        // the lock still never waits on it and that its plaintext still stays out of the cache.
        // The fetch observed is the vault data key's: the Keystore-key provider now runs once
        // per unwrap, not once per open.
        vault = OfflineVault(tmp.root) { key }.also { v ->
            v.dataKey.onUse = {
                opens.incrementAndGet()
                if (stall.get()) {
                    entered.countDown()
                    release.await(STALL_MS, TimeUnit.MILLISECONDS)
                }
            }
        }
        repo = api.repository(vault)
    }

    @After fun teardown() {
        release.countDown()
        vm?.onAppBackgrounded()
        runBlocking { repo.tokens.clear() }
        OfflineState.markOnline()
        ActivePerson.memberId = null
        api.stop()
    }

    @Test fun anIdleLockDoesNotWaitOnAnOfflineReadMidDecrypt() {
        val model = unlockedPastTheIdleTimeout()
        val cold = coldDatasetBeingDecrypted()

        val started = System.nanoTime()
        model.onAppForegrounded()
        val heldMs = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)
        // The lock screen goes up now, not once the decrypt finishes.
        val lockedAtOnce = model.locked

        stall.set(false)
        release.countDown()
        cold.join(STALL_MS + 5_000)
        assertTrue(
            "onAppForegrounded() held the main thread for $heldMs ms behind a vault decrypt it has " +
                "nothing to do with",
            heldMs < STALL_MS / 2,
        )
        assertTrue("the idle lock was not published straight away", lockedAtOnce)
        assertPlaintextForgotten()
    }

    /** The forget left Main, but it must not become optional: an unstarted coroutine in a cancelled
     *  scope never runs, and the process-wide vault would then carry the record under the lock. */
    @Test fun theLockStillForgetsThePlaintextWhenTheViewModelScopeIsGone() {
        val model = unlockedPastTheIdleTimeout()
        model.viewModelScope.cancel()

        model.onAppForegrounded()

        assertTrue(model.locked)
        assertPlaintextForgotten()
    }

    /** An original opened in another app used to stay decrypted in the cache until sign-out. */
    @Test fun aStartAndALockDeleteOldOpenedFiles() {
        val docs = LocalPhi.cacheDir(androidx.test.core.app.ApplicationProvider.getApplicationContext(), "docs")
        fun opened(name: String, ageMs: Long) = java.io.File(docs, name).apply {
            writeText("original")
            assertTrue(setLastModified(System.currentTimeMillis() - ageMs))
        }
        val beforeStart = opened("before-start.bin", 2 * LocalPhi.OPENED_FILE_MS)
        val model = unlockedPastTheIdleTimeout()
        waitFor(5_000) { !beforeStart.exists() }

        val old = opened("old.bin", 2 * LocalPhi.OPENED_FILE_MS)
        val recent = opened("recent.bin", 0)
        model.onAppForegrounded()
        assertTrue(model.locked)
        waitFor(5_000) { !old.exists() }
        assertTrue("another app may still be reading a file shared just now", recent.exists())
        recent.delete()
    }

    /**
     * T156: a read queued on the vault monitor behind the lock's forget ran AFTER it and cached its
     * plaintext again, so the locked phone carried a decrypted dataset until the next forget.
     *
     * The deterministic form of that race: which of two blocked threads takes a monitor next is not
     * FIFO, so rather than schedule them, run the read straight after the forget — the order the
     * losing interleaving produces. It still answers (the caller asked for it), but nothing stays in
     * memory until the unlock unseals the cache. The lock seals first, as `lockNow` does.
     */
    @Test fun aReadAfterTheLockDoesNotReCachePlaintext() {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(session.me))

        vault.sealOpened()
        vault.forgetOpened()
        val read = vault.read("user-1", FAMILY_ID, VaultDatasets.ME)

        assertEquals("the read still answers under the lock", Gson().toJson(session.me), read?.first)
        assertEquals("a read after the lock put plaintext back in memory", 0, vault.openedCount())

        vault.unsealOpened()
        vault.read("user-1", FAMILY_ID, VaultDatasets.ME)
        assertEquals("after the unlock the cache works again", 1, vault.openedCount())
    }

    /**
     * The other order: the lock hands its forget off Main, where it waits on the vault
     * monitor. A PIN unlock that finished first unsealed the cache, and the forget that landed after
     * it sealed it again — for the whole unlocked session, so every read decrypted again.
     *
     * Before F2 any offline read held that monitor across its decrypt; since F2 only a saved record
     * explanation's read does (RecordExplanationCache fences with it), so the order is still
     * reachable. Forced here deterministically: the test holds the monitor across the lock and the
     * unlock, and lets the forget in only once the unlock has finished. Reintroducing a seal inside
     * `forgetOpened` fails the last assertion.
     */
    @Test fun aForgetThatLandsAfterAQuickUnlockDoesNotSealTheUnlockedSession() {
        val model = unlockedPastTheIdleTimeout()
        val monitorHeld = CountDownLatch(1)
        val letGo = CountDownLatch(1)
        val holder = Thread {
            synchronized(vault) { monitorHeld.countDown(); letGo.await(30, TimeUnit.SECONDS) }
        }.apply { start() }
        try {
            assertTrue(monitorHeld.await(5, TimeUnit.SECONDS))
            model.onAppForegrounded()
            assertTrue(model.locked)
            model.unlockWithPin(pin)
            waitFor(20_000) { !model.unlocking && !model.locked }
            assertTrue("precondition: the forget is still waiting on the monitor", holder.isAlive)
        } finally {
            letGo.countDown()
        }
        holder.join(5_000)
        // The late forget has run once nothing is blocked on the vault's monitor any more. The
        // cache count cannot say so: it is already 0 when the lock emptied the cache first, and
        // a read that overlapped the forget cached nothing (the forget moves the epoch), which
        // failed once on a loaded runner (hosted rerun 41421823392).
        val blockedOnVault = {
            val id = System.identityHashCode(vault)
            ManagementFactory.getThreadMXBean().dumpAllThreads(false, false).any {
                it.threadState == Thread.State.BLOCKED && it.lockInfo?.identityHashCode == id
            }
        }
        waitFor(5_000) { !blockedOnVault() }
        synchronized(vault) { } // the forget that just acquired the monitor has finished
        vault.read("user-1", FAMILY_ID, VaultDatasets.ME)
        assertEquals("a late forget sealed the unlocked session's cache", 1, vault.openedCount())
    }

    /** The vault half of the same order: a forget after the unseal empties the cache, never seals it. */
    @Test fun aForgetAfterTheUnsealLeavesTheCacheWorking() {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(session.me))

        vault.unsealOpened()
        vault.forgetOpened()
        vault.read("user-1", FAMILY_ID, VaultDatasets.ME)

        assertEquals("a forget sealed the cache", 1, vault.openedCount())
    }

    /** The unlock unseals the cache it sealed: through the real PIN unlock, not the vault alone. */
    @Test fun theUnlockUnsealsTheCacheTheLockSealed() {
        val model = unlockedPastTheIdleTimeout()
        model.onAppForegrounded()
        waitFor(5_000) { model.locked && vault.openedCount() == 0 }
        vault.read("user-1", FAMILY_ID, VaultDatasets.ME)
        assertEquals("sealed while locked", 0, vault.openedCount())

        model.unlockWithPin(pin)
        waitFor(20_000) { !model.unlocking && !model.locked }

        // The lock empties the cache off the main thread, so that may still land after a first read here;
        // a cache left sealed stays empty however often it is read.
        waitFor(5_000) {
            vault.read("user-1", FAMILY_ID, VaultDatasets.ME)
            vault.openedCount() >= 1
        }
    }

    /**
     * Launcher shortcuts are labelled with condition names. With a lock armed they go when the
     * app backgrounds and when the lock engages — the long-press menu and a pinned copy are readable
     * without passing the lock — and the shell publishes them again only once unlocked and in front.
     */
    @Test fun theArmedLockTakesTheLauncherShortcutLabelsWithIt() {
        val context = androidx.test.core.app.ApplicationProvider.getApplicationContext<android.content.Context>()
        val manager = context.getSystemService(android.content.pm.ShortcutManager::class.java)
        // A fresh id each round: Robolectric's ShortcutManager drops a pin's PINNED flag when a dynamic
        // shortcut with its id replaces it, which a real launcher does not (the rebuild path itself is
        // pinned by HubLauncherShortcutsTest).
        fun publishHubShortcut(id: String) {
            val shortcut = androidx.core.content.pm.ShortcutInfoCompat.Builder(context, id)
                .setShortLabel("Personal asthma title")
                .setIntent(android.content.Intent(context, com.dossiermd.MainActivity::class.java)
                    .setAction(android.content.Intent.ACTION_VIEW))
                .build()
            androidx.core.content.pm.ShortcutManagerCompat.setDynamicShortcuts(context, listOf(shortcut))
            assertTrue(manager.requestPinShortcut(manager.dynamicShortcuts.single { it.id == id }, null))
        }
        fun assertNoConditionNames(where: String) {
            assertTrue("$where left dynamic shortcuts", manager.dynamicShortcuts.isEmpty())
            assertTrue("$where left a pinned condition name",
                manager.pinnedShortcuts.none { it.shortLabel.toString() == "Personal asthma title" })
        }
        try {
            val model = unlockedPastTheIdleTimeout()
            assertTrue("a locked-app-away shell must not publish", !model.launcherShortcutsAllowed)
            publishHubShortcut("hub-a")
            model.onAppForegrounded() // past the timeout: lockNow()
            assertTrue(model.locked)
            assertNoConditionNames("lockNow()")
            assertTrue(!model.launcherShortcutsAllowed)

            model.unlockWithPin(pin)
            waitFor(20_000) { !model.unlocking && !model.locked }
            assertTrue("unlocked and in front: the shell rebuilds them", model.launcherShortcutsAllowed)
            publishHubShortcut("hub-b")
            model.onAppBackgrounded()
            assertNoConditionNames("backgrounding with a lock armed")
            assertTrue(!model.launcherShortcutsAllowed)
        } finally {
            HubLauncherShortcuts.clear(context)
        }
    }

    // --- harness ------------------------------------------------------------------------------

    /** Signed in from the vault behind a PIN lock (the recipe `MainViewModelOfflineUnlockTest`
     *  uses), then backgrounded for longer than the idle timeout. */
    private fun unlockedPastTheIdleTimeout(): MainViewModel {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(session.me))
        vault.write(
            "user-1",
            FAMILY_ID,
            VaultDatasets.MEMBERS,
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
        )
        vault.write("user-1", FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{}")
        runBlocking {
            com.dossiermd.data.NativeRefreshFixtures.armPinSession(repo.tokens,
                com.dossiermd.data.TokenPair("access", "header.payload.signature"), pin)
            repo.tokens.clearMemory()
        }
        val model = testViewModel(repo)
        vm = model
        waitFor(5_000) { model.locked }
        api.stop()
        model.unlockWithPin(pin)
        waitFor(20_000) { !model.unlocking && model.auth is AuthState.LoggedIn && !model.locked }

        model.onAppBackgrounded()
        ReflectionHelpers.setField(
            model,
            "backgroundedAt",
            // An hour ago on both lock clocks (the lock keeps wall + monotonic time, not one Long).
            com.dossiermd.data.lockClock(model.getApplication<android.app.Application>()).let {
                it.copy(wallMs = it.wallMs - 60 * 60_000L, monotonicMs = it.monotonicMs - 60 * 60_000L)
            },
        )
        // Something decrypted and cached for the lock to forget.
        assertTrue(vault.read("user-1", FAMILY_ID, VaultDatasets.ME) != null)
        return model
    }

    /** A reader inside `read()`, parked mid-decrypt (holding only its dataset's read lock since F2). */
    private fun coldDatasetBeingDecrypted(): Thread {
        vault.write("user-1", FAMILY_ID, "journal", "[]")
        stall.set(true)
        val reader = Thread { vault.read("user-1", FAMILY_ID, "journal") }.apply { start() }
        assertTrue("the reader never reached its decrypt", entered.await(5, TimeUnit.SECONDS))
        return reader
    }

    /** A dataset read before the lock is served from memory until the lock forgets it; after, it
     *  has to be opened under the device key again. */
    private fun assertPlaintextForgotten() {
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5)
        while (true) {
            val before = opens.get()
            vault.read("user-1", FAMILY_ID, VaultDatasets.ME)
            if (opens.get() > before) return
            assertTrue(
                "the lock left the decrypted record in the vault's memory",
                System.nanoTime() < deadline,
            )
            Thread.sleep(10)
        }
    }

    private fun waitFor(timeoutMs: Long, condition: () -> Boolean) {
        val deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(timeoutMs)
        while (true) {
            ShadowLooper.idleMainLooper()
            if (condition()) return
            assertTrue("timed out after $timeoutMs ms", System.nanoTime() < deadline)
            Thread.sleep(10)
        }
    }

    private companion object {
        /** How long the held decrypt lasts. Bounded, so an unfixed lock (which waits it out on the
         *  test's main thread) fails the run instead of hanging it. */
        const val STALL_MS = 3_000L
    }
}
