package com.dossiermd

import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultCodec
import com.dossiermd.data.offline.VaultDataKey
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.SecretKey
import javax.crypto.spec.SecretKeySpec
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * No lock is held across a
 * decrypt in `OfflineVault.read`. On an S24 Ultra one 21.5 s StrongBox decrypt of measurements.bin
 * held the vault monitor, so every other dataset's read — `members`, `me` — queued behind it and
 * Home's 20 s read deadline fired first.
 *
 * The slow decrypt here is the real slow one: a pre-F1 v1 blob, which still opens under the
 * Keystore key, behind a wrapping-key provider that parks until released. That provider returns
 * the key and the decrypt then SUCCEEDS, so a wipe or forget that lands meanwhile is exercised
 * against plaintext that really exists (a stall at the VDK fetch would just fail the read).
 */
class OfflineVaultReadConcurrencyTest {
    @get:Rule val tmp = TemporaryFolder()

    private val wrapping: SecretKey = SecretKeySpec(ByteArray(32) { (it * 5).toByte() }, "AES")
    private val keystoreFetches = AtomicInteger()
    private val armed = AtomicBoolean(false)
    private val parked = CountDownLatch(1)
    private val release = CountDownLatch(1)
    private val pool = Executors.newFixedThreadPool(4)

    /** Parks the first Keystore-key fetch after [armed] — the decrypt of the v1 blob A. */
    private val slowKeystore: () -> SecretKey = {
        keystoreFetches.incrementAndGet()
        if (armed.compareAndSet(true, false)) {
            parked.countDown()
            release.await(10, TimeUnit.SECONDS)
        }
        wrapping
    }

    @After fun teardown() {
        release.countDown()
        pool.shutdownNow()
    }

    /** A vault with `members` (v2, under the VDK — already held) and `measurements` (a v1 blob). */
    private fun seeded(): OfflineVault = OfflineVault(tmp.root, slowKeystore).also { v ->
        v.setActiveScope("u", "f")
        v.write("u", "f", "members", """[{"id":"m"}]""")
        val a = File(tmp.root, "u/f/measurements.bin")
        a.writeBytes(
            VaultCodec.sealWith(
                VaultCodec.KEYSTORE_VERSION, wrapping, """[{"value":72.5}]""".toByteArray(),
                VaultCodec.aad("u", "f", "measurements"),
            ),
        )
    }

    /** Starts a read of A and returns once it is parked inside its decrypt. */
    private fun readOfAParked(vault: OfflineVault): Future<Pair<String, Long>?> {
        armed.set(true)
        val a = pool.submit<Pair<String, Long>?> { vault.read("u", "f", "measurements") }
        assertTrue("the read of A never reached its decrypt", parked.await(5, TimeUnit.SECONDS))
        return a
    }

    private fun <T> within(what: String, task: () -> T): T {
        val f = pool.submit<T> { task() }
        return try {
            f.get(2, TimeUnit.SECONDS)
        } catch (_: TimeoutException) {
            fail("$what waited on a decrypt of another dataset"); throw AssertionError()
        }
    }

    @Test fun aReadOfBCompletesWhileAReadOfAIsBlockedMidDecrypt() {
        val vault = seeded()
        val a = readOfAParked(vault)

        val b = within("the read of members") { vault.read("u", "f", "members") }

        assertEquals("""[{"id":"m"}]""", b!!.first)
        assertFalse("precondition: A was still decrypting", a.isDone)
        release.countDown()
        assertEquals("""[{"value":72.5}]""", a.get(5, TimeUnit.SECONDS)!!.first)
    }

    @Test fun twoConcurrentReadsOfADecryptItOnce() {
        val vault = seeded()
        val before = keystoreFetches.get()
        val first = readOfAParked(vault)
        val secondThread = java.util.concurrent.atomic.AtomicReference<Thread>()
        val second = pool.submit<Pair<String, Long>?> {
            secondThread.set(Thread.currentThread())
            vault.read("u", "f", "measurements")
        }
        // The second reader waits on A's own lock rather than decrypting A a second time.
        val deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5)
        while (secondThread.get()?.state != Thread.State.BLOCKED) {
            assertTrue("the second read of A neither waited nor finished", System.nanoTime() < deadline)
            Thread.sleep(5)
        }
        release.countDown()

        assertEquals(first.get(5, TimeUnit.SECONDS), second.get(5, TimeUnit.SECONDS))
        assertEquals("A was decrypted twice", before + 1, keystoreFetches.get())
        assertEquals(1, vault.openedCount())
    }

    @Test fun wipeAllDuringAsDecryptLeavesNothingCached() {
        val vault = seeded()
        val a = readOfAParked(vault)

        within("wipeAll") { vault.wipeAll() }
        release.countDown()
        a.get(5, TimeUnit.SECONDS)

        assertEquals("a decrypt that straddled the wipe cached its plaintext", 0, vault.openedCount())
        assertFalse(File(tmp.root, "u/f/measurements.bin").exists())
    }

    /** The same wipe, with the read parked at its VDK fetch: it must not mint a fresh `vault.key`
     *  into the vault the wipe has just emptied (a duress wipe leaving a key file behind). */
    @Test fun aReadRacingWipeAllMintsNoKeyIntoTheEmptiedVault() {
        val vault = OfflineVault(tmp.root) { wrapping }
        vault.write("u", "f", "members", "[]")
        val stall = AtomicBoolean(true)
        val atFetch = CountDownLatch(1)
        vault.dataKey.onUse = {
            if (stall.compareAndSet(true, false)) { atFetch.countDown(); release.await(10, TimeUnit.SECONDS) }
        }
        val read = pool.submit<Pair<String, Long>?> { vault.read("u", "f", "members") }
        assertTrue(atFetch.await(5, TimeUnit.SECONDS))

        within("wipeAll") { vault.wipeAll() }
        release.countDown()

        assertNull(read.get(5, TimeUnit.SECONDS))
        assertFalse("a read minted a vault key after the wipe", File(tmp.root, VaultDataKey.FILE_NAME).exists())
        assertEquals(0, vault.openedCount())
    }

    @Test fun sealOpenedDuringAsDecryptIsNotCached() {
        val vault = seeded()
        val a = readOfAParked(vault)

        vault.sealOpened()
        release.countDown()

        assertEquals("the read still answers under the lock", """[{"value":72.5}]""", a.get(5, TimeUnit.SECONDS)!!.first)
        assertEquals("a read that finished under the lock cached plaintext", 0, vault.openedCount())
    }

    /** The lock rule's other order, now that the forget no longer waits the decrypt out: the lock seals and
     *  forgets while A decrypts, and a quick unlock unseals before A finishes. [sealed] is false by
     *  then, so only the epoch keeps A's plaintext — read before the lock — out of the cache. */
    @Test fun aForgetMidDecryptKeepsItOutEvenAfterAQuickUnseal() {
        val vault = seeded()
        val a = readOfAParked(vault)

        vault.sealOpened()
        within("forgetOpened") { vault.forgetOpened() }
        vault.unsealOpened()
        release.countDown()
        a.get(5, TimeUnit.SECONDS)

        assertEquals(0, vault.openedCount())
        // ...and the unlocked session caches again.
        vault.read("u", "f", "members")
        assertEquals(1, vault.openedCount())
    }

    /** The scope switches, the wipes and the lookups proceed while A decrypts — they may
     *  serialise with each other, never with a read. The last scope change keeps A out of the cache. */
    @Test fun scopeOpsAndWipesDoNotWaitOnADecrypt() {
        val vault = seeded()
        val a = readOfAParked(vault)

        within("setActiveScope") { vault.setActiveScope("u", "g") }
        within("publishForQueue") { vault.publishForQueue(vault.queue("u"), "u", "g") {} }
        within("hold") { vault.hold() }
        within("activeScope (miss)") { vault.activeScope() }
        within("release") { vault.release("u") }
        within("wipe") { vault.wipe("someone-else") }
        within("wipeAll") { vault.wipeAll() }
        assertFalse("precondition: A was still decrypting", a.isDone)

        release.countDown()
        a.get(5, TimeUnit.SECONDS)
        assertEquals(0, vault.openedCount())
    }
}
