package com.dossiermd

import com.dossiermd.data.ApiService
import com.dossiermd.data.offline.OfflineFallbackApi
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.ui.OfflineState
import java.io.File
import java.io.IOException
import java.lang.reflect.Proxy
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class OfflineVaultReadCacheTest {
    @get:Rule val tmp = TemporaryFolder()
    private val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    private val opens = AtomicInteger()
    // Counts blob crypto on the vault data key: the Keystore-key provider now runs once per
    // unwrap, not once per blob, so it no longer measures the decrypts this suite is about.
    private fun reader() = OfflineVault(tmp.root) { key }.also { it.dataKey.onUse = { opens.incrementAndGet() } }
    private fun seed(user: String = "u", family: String = "f", dataset: String = "members", value: String = "[]") {
        OfflineVault(tmp.root) { key }.write(user, family, dataset, value)
    }
    @Test fun unchangedBlobDecryptsOnceAndRetainsOriginalSyncTime() {
        seed(value = "synthetic ".repeat(100_000))
        val vault = reader()
        val first = vault.read("u", "f", "members")!!
        assertEquals(first, vault.read("u", "f", "members"))
        assertEquals(1, opens.get())
    }
    /** Since the per-dataset read locks took the monitor off [OfflineVault.read], the `synced_at`
     *  stamp was read AFTER the decrypt, so a write landing mid-read paired the old data with the
     *  new stamp and the offline banner called a stale snapshot fresh. The write here lands inside
     *  the read's decrypt (the VDK hook runs after the blob was read); the read must return the
     *  old data with the old stamp. */
    @Test fun aWriteLandingMidReadNeverPairsOldDataWithTheNewStamp() {
        seed(value = "old")
        val oldStamp = org.json.JSONObject(File(tmp.root, "u/f/manifest.json").readText()).getLong("members")
        val vault = OfflineVault(tmp.root) { key }
        val wrote = AtomicBoolean(false)
        vault.dataKey.onUse = {
            if (wrote.compareAndSet(false, true)) {
                Thread.sleep(5) // a later clock tick than the first stamp
                vault.write("u", "f", "members", "new")
            }
        }

        val (json, syncedAt) = vault.read("u", "f", "members")!!

        assertTrue("the write never ran inside the read", wrote.get())
        assertEquals("old", json)
        assertEquals("old data was reported with the new write's stamp", oldStamp, syncedAt)
        vault.dataKey.onUse = null
        assertEquals("new", vault.read("u", "f", "members")!!.first)
    }

    /** A reader that resolved the OLD scope before a family switch, and
     *  took its epoch after the switch's drop, cached the old family's plaintext past the switch.
     *  A read of a scope that is no longer active answers but caches nothing; the active scope
     *  still caches. */
    @Test fun aReadOfAScopeNoLongerActiveAnswersButIsNotCached() {
        seed(family = "f1", value = "one")
        seed(family = "f2", value = "two")
        val vault = reader()
        vault.setActiveScope("u", "f1")
        vault.setActiveScope("u", "f2")

        assertEquals("one", vault.read("u", "f1", "members")!!.first)
        assertEquals("the old family's plaintext outlived the switch", 0, vault.openedCount())

        assertEquals("two", vault.read("u", "f2", "members")!!.first)
        assertEquals(1, vault.openedCount())
    }

    @Test fun concurrentReadersShareOneAuthenticatedOpen() {
        seed()
        val vault = reader()
        val executor = Executors.newFixedThreadPool(4)
        val start = CountDownLatch(1)
        try {
            val futures = (1..4).map { executor.submit<Pair<String, Long>?> { start.await(); vault.read("u", "f", "members") } }
            start.countDown()
            val values = futures.map { it.get(5, TimeUnit.SECONDS) }
            assertTrue(values.all { it == values.first() && it != null })
            assertEquals(1, opens.get())
        } finally { executor.shutdownNow() }
    }
    /** `queue()` is reached from composition (`DossierMDRepository.offlineQueue()`, several
     *  sites un-remembered), so it must never wait behind a reader holding the vault's blob
     *  monitor across a StrongBox decrypt — offline, the entry feed fans ~a dozen of those out at
     *  once and the main thread froze behind them. */
    @Test fun queueLookupDoesNotWaitOnAnInFlightBlobDecrypt() {
        seed()
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val vault = OfflineVault(tmp.root) { entered.countDown(); release.await(10, TimeUnit.SECONDS); key }
        val executor = Executors.newFixedThreadPool(2)
        try {
            val reader = executor.submit<Pair<String, Long>?> { vault.read("u", "f", "members") }
            assertTrue("the reader never reached the decrypt", entered.await(5, TimeUnit.SECONDS))
            val lookup = executor.submit<OfflineQueue> { vault.queue("u") }
            val queue = try {
                lookup.get(1, TimeUnit.SECONDS)
            } catch (_: TimeoutException) {
                fail("queue() waited on a blob decrypt it has nothing to do with"); null
            }
            // Still one shared instance per user, and the reader is still inside the decrypt.
            assertSame(queue, vault.queue("u"))
            assertFalse(reader.isDone)
            release.countDown()
            assertNotNull(reader.get(5, TimeUnit.SECONDS))
        } finally { release.countDown(); executor.shutdownNow() }
    }

    /** The same rule for `scopeStamp()`: `rememberRecordExplanation` reads it in composition on
     *  every screen that offers "Understand this record" (Documents, Labs, Person, Supplements), and
     *  the reader on every recomposition. It was `@Synchronized` on the blob monitor, so the main
     *  thread waited out any offline read's secure-element decrypt. The stamp must still move on a
     *  hold, which serves nothing. */
    @Test fun scopeStampDoesNotWaitOnAnInFlightBlobDecrypt() {
        seed()
        val stall = AtomicBoolean(false)
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val vault = OfflineVault(tmp.root) {
            if (stall.get()) { entered.countDown(); release.await(10, TimeUnit.SECONDS) }
            key
        }
        vault.setActiveScope("u", "f")
        val before = vault.scopeStamp()
        stall.set(true)
        val executor = Executors.newFixedThreadPool(2)
        try {
            val reader = executor.submit<Pair<String, Long>?> { vault.read("u", "f", "members") }
            assertTrue("the reader never reached the decrypt", entered.await(5, TimeUnit.SECONDS))
            val lookup = executor.submit<OfflineVault.ScopeStamp> { vault.scopeStamp() }
            val stamp = try {
                lookup.get(1, TimeUnit.SECONDS)
            } catch (_: TimeoutException) {
                fail("scopeStamp() waited on a blob decrypt it has nothing to do with"); null
            }
            assertEquals(before, stamp)
            assertFalse(reader.isDone)
            release.countDown()
            assertNotNull(reader.get(5, TimeUnit.SECONDS))
        } finally { release.countDown(); executor.shutdownNow() }
        vault.hold()
        assertNotEquals(before, vault.scopeStamp())
        assertNull(vault.scopeStamp().scope)
    }

    /** The invariant `queue()` must keep once it no longer shares the blob monitor: an instance
     *  looked up while a wipe is between invalidating the old queues and deleting the files would
     *  load the PRE-wipe queue, and — dropped from the map un-invalidated — write it straight back
     *  after the wipe (a duress wipe resurrecting the entries it destroyed). The wipe is paused
     *  deterministically: an enqueue stalled mid-seal holds its queue's lock, and `wipeAll`
     *  invalidates that queue before it deletes anything. */
    @Test fun aQueueLookedUpDuringAWipeCannotWriteThePreWipeQueueBack() = runBlocking {
        fun pending(n: Int) = OfflineQueue.PendingWrite("wipe-race-$n-aaaa", "measurement", "f",
            "measurements", """{"value":$n}""", n.toLong())
        OfflineQueue(tmp.root, { key }, "v").enqueue(pending(1)) // v's queue, on disk before the wipe
        val stall = AtomicBoolean(false)
        val entered = CountDownLatch(1)
        val release = CountDownLatch(1)
        val vault = OfflineVault(tmp.root) {
            if (stall.compareAndSet(true, false)) { entered.countDown(); release.await(10, TimeUnit.SECONDS) }
            key
        }
        val busy = vault.queue("u")
        stall.set(true)
        val persisting = FutureTask<Unit> { runBlocking { busy.enqueue(pending(2)) } }
        val lookup = FutureTask<OfflineQueue> {
            vault.queue("v").also { runBlocking { it.snapshot() } } // a mounted view reads it at once
        }
        try {
            Thread(persisting).start()
            assertTrue("the enqueue never reached its seal", entered.await(5, TimeUnit.SECONDS))
            val wiper = Thread { vault.wipeAll() }.apply { start() }
            awaitState("wipeAll never reached the stalled queue") { wiper.state == Thread.State.BLOCKED }
            val looker = Thread(lookup).apply { start() }
            awaitState("the lookup neither returned nor waited") { lookup.isDone || looker.state == Thread.State.BLOCKED }
            release.countDown()
            wiper.join(5_000)
            persisting.get(5, TimeUnit.SECONDS)
            val queue = lookup.get(5, TimeUnit.SECONDS)
            runCatching { queue.enqueue(pending(3)) }

            val onDisk = OfflineQueue(tmp.root, { key }, "v").snapshot().map { it.idempotencyKey }
            assertFalse("the wiped entry came back: $onDisk", pending(1).idempotencyKey in onDisk)
            assertSame("the lookup handed out a queue the wipe had already dropped", queue, vault.queue("v"))
        } finally { release.countDown() }
    }

    private fun awaitState(message: String, reached: () -> Boolean) {
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5)
        while (!reached()) {
            assertTrue(message, System.nanoTime() < deadline)
            Thread.sleep(5)
        }
    }

    @Test fun writesScopeChangesAndWipesInvalidateCachedPlaintext() {
        seed(); val vault = reader(); vault.setActiveScope("u", "f")
        vault.read("u", "f", "members"); assertEquals(1, opens.get())
        vault.write("u", "f", "members", "updated")
        val afterSeal = opens.get()
        assertEquals("updated", vault.read("u", "f", "members")!!.first)
        assertEquals(afterSeal + 1, opens.get())
        vault.setActiveScope("other", "family")
        vault.read("u", "f", "members")
        assertEquals(afterSeal + 2, opens.get())
        vault.wipe("u"); assertNull(vault.read("u", "f", "members"))
        seed(); vault.read("u", "f", "members")
        vault.wipeAll(); assertNull(vault.read("u", "f", "members"))
    }
    @Test fun forgettingOpenedPlaintextKeepsTheSnapshotAndForcesAFreshOpen() {
        // The app lock wipes the session tokens; the decrypted datasets must go with them, but
        // the encrypted snapshot must survive so the app still opens offline after the unlock.
        seed(value = """[{"id":"m","display_name":"Locked-away person"}]""")
        val vault = reader()
        assertNotNull(vault.read("u", "f", "members"))
        assertEquals(1, opens.get())
        vault.forgetOpened()
        val after = vault.read("u", "f", "members")
        assertTrue(after!!.first.contains("Locked-away person"))
        assertEquals(2, opens.get())
    }
    @Test fun openedPlaintextIsBoundedSoASessionCannotAccumulateEveryDataset() {
        val datasets = (0..8).map { "ds$it" }
        datasets.forEach { seed(dataset = it, value = """["$it"]""") }
        val vault = reader()
        datasets.forEach { assertNotNull(vault.read("u", "f", it)) }
        assertEquals(datasets.size, opens.get())
        // The most recent is still cached...
        vault.read("u", "f", datasets.last())
        assertEquals(datasets.size, opens.get())
        // ...but the eldest was evicted by the bound, so it has to be decrypted again.
        assertEquals("""["ds0"]""", vault.read("u", "f", datasets.first())!!.first)
        assertEquals(datasets.size + 1, opens.get())
    }
    /** Walk up from the module dir the way [com.dossiermd.ui.ProcessGlobalLeakGuardTest] does. */
    private fun mainViewModelSource(): File {
        var dir: File? = File(".").absoluteFile
        while (dir != null) {
            val file = File(dir, "src/main/java/com/dossiermd/ui/MainViewModel.kt")
            if (file.isFile) return file
            dir = dir.parentFile
        }
        error("Could not locate MainViewModel.kt by walking up from " + File(".").absolutePath)
    }
    /** The other half of the lock, and the half [OfflineVault.forgetOpened] exists for: wiping
     *  the session tokens while this cache still holds the decrypted datasets leaves a LOCKED
     *  phone carrying the medical record. No assertion can reach that decision — `lockNow` is
     *  private on an AndroidViewModel and only the Robolectric screen harness can drive it — so
     *  this is a source scan, the instrument `ProcessGlobalLeakGuardTest` uses for exactly that. */
    @Test fun lockingTheAppForgetsTheVaultPlaintextAlongsideTheSessionTokens() {
        val lines = mainViewModelSource().readLines()
        val start = lines.indexOfFirst { it.contains("private fun lockNow()") }
        assertTrue("MainViewModel no longer declares lockNow() — re-point this guard", start >= 0)
        val end = lines.drop(start + 1).indexOfFirst { it.trimEnd() == "    }" }
        assertTrue("Could not find the end of lockNow() — re-point this guard", end >= 0)
        val body = lines.subList(start + 1, start + 1 + end).joinToString("\n")
        assertTrue("lockNow() must drop the in-memory session tokens", body.contains("clearMemory()"))
        assertTrue(
            "lockNow() wipes the session tokens but leaves the vault's decrypted datasets in " +
                "memory — a locked phone would still be carrying the record it has already read",
            body.contains("forgetOfflineVaultPlaintext()"),
        )
    }
    @Test fun sameSizeAndTimestampTamperingCannotReuseAuthenticatedPlaintext() {
        seed(value = "secret fixture")
        val vault = reader(); assertNotNull(vault.read("u", "f", "members"))
        val file = File(tmp.root, "u/f/members.bin")
        val stamp = file.lastModified()
        val bytes = file.readBytes(); bytes[bytes.lastIndex] = (bytes.last().toInt() xor 1).toByte()
        file.writeBytes(bytes); assertTrue(file.setLastModified(stamp))
        assertNull(vault.read("u", "f", "members"))
        assertEquals(2, opens.get())
    }
    @Test fun copiedCiphertextNeverReusesAnotherScopeOrDatasetEntry() {
        seed(); val vault = reader(); assertNotNull(vault.read("u", "f", "members"))
        val source = File(tmp.root, "u/f/members.bin")
        for (target in listOf("other/f/members.bin", "u/other/members.bin", "u/f/records.bin")) {
            val file = File(tmp.root, target); file.parentFile!!.mkdirs(); source.copyTo(file)
        }
        assertNull(vault.read("other", "f", "members"))
        assertNull(vault.read("u", "other", "members"))
        assertNull(vault.read("u", "f", "records"))
    }
    @Test fun fallbackDecryptsOffCallerThreadAndPreservesSnapshotAge() = runBlocking {
        seed(value = """[{"id":"m","display_name":"Synthetic person"}]""")
        val caller = Thread.currentThread()
        var cryptoThread: Thread? = null
        val vault = OfflineVault(tmp.root) { cryptoThread = Thread.currentThread(); key }
        vault.setActiveScope("u", "f")
        val api = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, args ->
            check(method.name == "members") { "Unexpected API call: ${method.name}" }
            // A Java proxy wraps a directly thrown checked IOException because the JVM
            // suspend signature has no throws clause. Deliver it through the continuation,
            // as Retrofit does, so fallback sees the actual transport failure.
            @Suppress("UNCHECKED_CAST")
            val continuation = args!!.last() as kotlin.coroutines.Continuation<Any?>
            continuation.resumeWith(Result.failure(IOException("Synthetic disconnected fixture")))
            kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
        } as ApiService
        try {
            val rows = OfflineFallbackApi(api, vault).members("f")
            assertEquals("m", rows.single().id)
            assertNotNull(cryptoThread)
            assertNotSame("Bulk keystore operations must not block the UI caller", caller, cryptoThread)
        } finally { OfflineState.markOnline() }
    }

    @Test fun knownOfflineReadUsesVaultWithoutCallingNetwork() = runBlocking {
        seed(value = """[{"id":"m","display_name":"Saved person"}]""")
        val vault = reader().also { it.setActiveScope("u", "f") }
        val calls = AtomicInteger()
        val api = Proxy.newProxyInstance(ApiService::class.java.classLoader, arrayOf(ApiService::class.java)) { _, method, args ->
            check(method.name == "members") { "Unexpected API call: ${method.name}" }
            calls.incrementAndGet()
            @Suppress("UNCHECKED_CAST")
            val continuation = args!!.last() as kotlin.coroutines.Continuation<Any?>
            continuation.resumeWith(Result.failure(IOException("Network must not be touched while known offline")))
            kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
        } as ApiService
        OfflineState.markOffline(123L)
        try {
            val rows = OfflineFallbackApi(api, vault).members("f")
            assertEquals("Saved person", rows.single().display_name)
            assertEquals(0, calls.get())
        } finally { OfflineState.markOnline() }
    }

    /** `hold()` emptied the cache BEFORE the active pointer went. `read`
     *  takes no monitor, so a read in that window — the fallback still resolving the held user's
     *  scope — cached their plaintext for a signed-out app. The drop now runs last; the read is put
     *  into the window through `onHoldRecorded`. */
    @Test fun aReadWhileHoldIsClearingTheScopeLeavesNothingCached() {
        seed()
        val vault = reader()
        vault.setActiveScope("u", "f")
        var readInWindow: Pair<String, Long>? = null
        vault.onHoldRecorded = { readInWindow = vault.read("u", "f", "members") }
        vault.hold()
        assertNotNull("the hook never read inside hold()", readInWindow)
        assertEquals("u", vault.heldUser())
        assertEquals("a held user's plaintext outlived the sign-out", 0, vault.openedCount())
    }
}
