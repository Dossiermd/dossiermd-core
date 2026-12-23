package com.dossiermd

import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultCodec
import com.dossiermd.data.offline.VaultDataKey
import com.google.gson.Gson
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import javax.crypto.SecretKey
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * Every vault blob is sealed under a software
 * vault data key (VDK) that the Keystore key only wraps. On an S24 Ultra the StrongBox key opened
 * measurements.bin (731 KB) in 21.5 s, past Home's 20 s read deadline; these pin that the
 * wrapping key now does one unwrap per process, that pre-F1 v1 blobs (the unsent queue above
 * all) still open, and that the VDK lives and dies with the lock and the wipes.
 *
 * The wrapping key here is a software key behind a counting provider — the provider is the only
 * way the vault reaches it, so its call count is the number of Keystore operations.
 */
class OfflineVaultEnvelopeTest {
    @get:Rule val tmp = TemporaryFolder()

    private val wrapping: SecretKey = SecretKeySpec(ByteArray(32) { (it * 3).toByte() }, "AES")
    private val wraps = AtomicInteger()
    private val counting: () -> SecretKey = { wraps.incrementAndGet(); wrapping }

    private fun vault(key: () -> SecretKey = counting) = OfflineVault(tmp.root, key)
    private fun blobFile(user: String, family: String, dataset: String) = File(tmp.root, "$user/$family/$dataset.bin")
    private val keyFile get() = File(tmp.root, VaultDataKey.FILE_NAME)

    private fun entry(n: Int) = OfflineQueue.PendingWrite(
        idempotencyKey = "legacy-$n-aaaaaaaa",
        kind = "measurement",
        familyId = "f",
        pathSuffix = "measurements",
        bodyJson = """{"member_id":"m1","metric_type":"weight","value":$n}""",
        capturedAtEpochMs = 1_000L + n,
    )

    @Test fun aWrittenBlobIsV2UnderTheVdkAndRoundTrips() {
        val v = vault()
        v.write("u", "f", "members", """[{"id":"m1"}]""")
        assertEquals("""[{"id":"m1"}]""", v.read("u", "f", "members")!!.first)

        val blob = blobFile("u", "f", "members").readBytes()
        assertEquals(VaultCodec.VERSION, blob[0])
        assertEquals(2.toByte(), blob[0])
        // Not sealed under the wrapping key, under any version byte.
        val aad = VaultCodec.aad("u", "f", "members")
        assertNull(VaultCodec.open(wrapping, blob, aad))
        assertNull(VaultCodec.open(blob.clone().also { it[0] = 1 }, aad, { wrapping }, { error("v1 needs no VDK") }))

        // vault.key: v1 framing (1 || nonce(12) || 32-byte key + 16-byte tag) under the wrapping key.
        val wrapped = keyFile.readBytes()
        assertEquals(VaultCodec.KEYSTORE_VERSION, wrapped[0])
        assertEquals(1 + 12 + 32 + 16, wrapped.size)
        assertEquals("one wrap to mint the VDK", 1, wraps.get())
    }

    @Test fun aV1BlobSealedWithTheWrappingKeyStillOpensAndBecomesV2WhenRewritten() {
        val file = blobFile("u", "f", "members").apply { parentFile!!.mkdirs() }
        file.writeBytes(
            VaultCodec.sealWith(VaultCodec.KEYSTORE_VERSION, wrapping, """["legacy"]""".toByteArray(), VaultCodec.aad("u", "f", "members")),
        )
        val v = vault()
        assertEquals("""["legacy"]""", v.read("u", "f", "members")!!.first)
        assertFalse("reading a v1 blob needs no VDK", keyFile.exists())

        v.write("u", "f", "members", """["fresh"]""")
        assertEquals(VaultCodec.VERSION, file.readBytes()[0])
        assertEquals("""["fresh"]""", vault().read("u", "f", "members")!!.first)
    }

    @Test fun aV1QueueFileStillLoadsItsEntriesAndReplays() = runBlocking {
        val legacy = listOf(entry(1), entry(2))
        val queueFile = File(tmp.root, "user-1/queue.bin").apply { parentFile!!.mkdirs() }
        queueFile.writeBytes(
            VaultCodec.sealWith(VaultCodec.KEYSTORE_VERSION, wrapping, Gson().toJson(legacy).toByteArray(), VaultCodec.aad("user-1", "", "queue")),
        )

        assertEquals(legacy, OfflineQueue(tmp.root, counting, "user-1").snapshot())
        val q = vault().queue("user-1")
        assertEquals(legacy.first(), q.peek())
        // The replay removes the head: the file is re-sealed v2 and still holds the rest.
        assertEquals(legacy.first(), q.removeFirst())
        assertEquals(VaultCodec.VERSION, queueFile.readBytes()[0])
        assertEquals(listOf(legacy[1]), OfflineQueue(tmp.root, counting, "user-1").snapshot())
    }

    @Test fun aTamperedOrMisboundV2BlobReadsAsNoSnapshot() {
        val v = vault()
        v.write("u", "f", "members", "secret")
        val file = blobFile("u", "f", "members")
        val good = file.readBytes()

        // Copied to another dataset / family / user: AAD mismatch.
        for (target in listOf("u/f/records.bin", "u/g/members.bin", "w/f/members.bin")) {
            File(tmp.root, target).apply { parentFile!!.mkdirs() }.writeBytes(good)
        }
        assertNull(v.read("u", "f", "records"))
        assertNull(v.read("u", "g", "members"))
        assertNull(v.read("w", "f", "members"))

        // Ciphertext and nonce tamper.
        file.writeBytes(good.clone().also { it[it.lastIndex] = (it.last().toInt() xor 1).toByte() })
        assertNull(v.read("u", "f", "members"))
        file.writeBytes(good.clone().also { it[3] = (it[3].toInt() xor 1).toByte() })
        assertNull(v.read("u", "f", "members"))
        // A v2 blob relabelled v1 goes to the wrapping key and fails there too.
        file.writeBytes(good.clone().also { it[0] = VaultCodec.KEYSTORE_VERSION })
        assertNull(v.read("u", "f", "members"))
    }

    @Test fun anUnknownVersionByteReadsAsNoSnapshot() {
        val v = vault()
        v.write("u", "f", "members", "secret")
        val file = blobFile("u", "f", "members")
        val good = file.readBytes()
        for (version in listOf<Byte>(0, 3, 0x7f, -1)) {
            file.writeBytes(good.clone().also { it[0] = version })
            assertNull("version $version", v.read("u", "f", "members"))
        }
        val aad = VaultCodec.aad("u", "f", "members")
        assertNull(VaultCodec.open(good.clone().also { it[0] = 3 }, aad, { wrapping }, { error("no key for v3") }))
    }

    @Test fun twentyColdReadsAcrossTwentyDatasetsUnwrapTheVdkOnce() {
        val datasets = (1..20).map { "ds$it" }
        vault().apply { datasets.forEach { write("u", "f", it, """["$it"]""") } }
        assertEquals("seeding mints the VDK: one wrap", 1, wraps.get())

        // A fresh instance is a fresh process; each dataset read once, so every read decrypts.
        // (Not sealed: a sealed vault deliberately re-unwraps per operation.)
        wraps.set(0)
        val cold = vault()
        datasets.forEach { ds -> assertEquals("""["$ds"]""", cold.read("u", "f", ds)!!.first) }
        assertEquals("20 reads touched the wrapping key more than once", 1, wraps.get())
    }

    /** The VDK follows the plaintext cache's lock rule: under the app lock (sealed, then forgotten)
     *  a v2 read, write or queue replay still gets the key, but nothing holds it afterwards. Before
     *  this, the first headless v2 operation after the lock re-held the VDK until the next lock
     *  after an unlock. Each operation below that
     *  reaches the wrapping key proves the one before it kept nothing. */
    @Test fun whileSealedTheVdkIsUsedButNeverHeld() = runBlocking {
        vault().write("u", "f", "members", "a")
        val v = vault()
        assertNotNull(v.read("u", "f", "members"))
        v.sealOpened()
        v.forgetOpened()
        wraps.set(0)

        assertEquals("a sealed read still answers", "a", v.read("u", "f", "members")!!.first)
        assertEquals(1, wraps.get())
        v.read("u", "f", "members")
        assertEquals("a read under the lock kept the VDK", 2, wraps.get())
        v.write("u", "f", "journal", "[]")
        assertEquals(3, wraps.get())
        v.read("u", "f", "journal")
        assertEquals("a write under the lock kept the VDK", 4, wraps.get())
        v.queue("u").enqueue(entry(1))
        v.read("u", "f", "members")
        assertEquals("a queue write under the lock kept the VDK", 6, wraps.get())

        // The unlock lets it be held again.
        v.unsealOpened()
        v.read("u", "f", "members")
        v.read("u", "f", "journal")
        v.write("u", "f", "journal", "[1]")
        assertEquals("after the unlock the VDK is held again", 7, wraps.get())
    }

    /** A VDK MINTED under the lock (the first v2 write after a wipe, say) is not held either. */
    @Test fun aVdkMintedWhileSealedIsNotHeld() {
        val v = vault().apply { sealOpened() }
        v.write("u", "f", "members", "a")
        assertEquals("the mint wraps once", 1, wraps.get())
        assertEquals("a", v.read("u", "f", "members")!!.first)
        assertEquals("the minted VDK was kept under the lock", 2, wraps.get())
    }

    @Test fun concurrentFirstUsesMintOneVdk() {
        val pool = Executors.newFixedThreadPool(8)
        val start = CountDownLatch(1)
        try {
            // Two holders over one directory (a vault and a standalone queue, say), four threads each.
            val holders = listOf(VaultDataKey(tmp.root, counting), VaultDataKey(tmp.root, counting))
            val keys = (0 until 8).map { i -> pool.submit<ByteArray> { start.await(); holders[i % 2].get().encoded } }
            start.countDown()
            val encoded = keys.map { it.get(5, TimeUnit.SECONDS) }
            assertTrue("two VDKs were minted", encoded.all { it.contentEquals(encoded.first()) })
            // One wrap (the mint) plus at most one unwrap by the second holder.
            assertTrue("wraps=${wraps.get()}", wraps.get() <= 2)
        } finally { pool.shutdownNow() }
    }

    @Test fun forgetOpenedDropsTheVdkSoTheNextReadUnwrapsAgain() {
        vault().write("u", "f", "members", "a")
        wraps.set(0)
        val v = vault()
        assertNotNull(v.read("u", "f", "members"))
        assertEquals(1, wraps.get())
        v.forgetOpened()
        assertEquals("a", v.read("u", "f", "members")!!.first)
        assertEquals("the lock left the VDK in memory", 2, wraps.get())
    }

    @Test fun wipeAllDeletesVaultKeyAndLeavesNoCachedVdk() {
        val v = vault()
        v.write("u", "f", "members", "a")
        val before = keyFile.readBytes()
        v.wipeAll()
        assertFalse(keyFile.exists())

        wraps.set(0)
        v.write("u", "f", "members", "b")
        assertEquals("a fresh VDK is minted and wrapped", 1, wraps.get())
        assertFalse(keyFile.readBytes().contentEquals(before))
        assertEquals("b", vault().read("u", "f", "members")!!.first)
    }

    @Test fun wipingOneUserAndHoldingKeepTheVdk() {
        val v = vault()
        v.write("u", "f", "members", "a")
        v.write("w", "f", "members", "b")
        v.setActiveScope("w", "f")
        wraps.set(0)
        v.wipe("u")
        v.hold()
        assertEquals("b", v.read("w", "f", "members")!!.first)
        assertEquals(0, wraps.get())
        assertTrue(keyFile.exists())
    }

    /** Audit 2026-12: a `vault.key` that does not open used to be replaced by a fresh one, which
     *  orphaned every v2 blob and the unsent queue. It is "cannot open": kept byte for byte, a read
     *  is "no snapshot", a write fails, and only a deliberate wipe makes room for a new key. */
    @Test fun anUnwrappableVaultKeyIsKeptAndNeverReplacedUntilADeliberateWipe() {
        vault().write("u", "f", "members", "old")
        val oldKeyFile = keyFile.readBytes()

        // A different wrapping key: the stored wrapped key fails its check.
        val other = SecretKeySpec(ByteArray(32) { 9 }, "AES")
        val v = vault { other }
        assertNull(v.read("u", "f", "members"))
        assertTrue(
            runCatching { v.write("u", "f", "members", "new") }.exceptionOrNull()
                is com.dossiermd.data.offline.VaultKeyCannotOpenException,
        )
        assertArrayEquals("vault.key was replaced", oldKeyFile, keyFile.readBytes())
        // The right key still opens what was there: nothing was orphaned.
        assertEquals("old", vault().read("u", "f", "members")!!.first)

        v.wipeAll()
        v.write("u", "f", "members", "new")
        assertEquals("new", vault { other }.read("u", "f", "members")!!.first)
    }

    /** A `vault.key` too short to hold a nonce and a tag (a truncated
     *  write) passed `openStrict`'s length check, and some providers throw a non-auth exception for
     *  ciphertext shorter than the tag — which `get()` rethrows as a Keystore error on every call,
     *  failing every write and queue persist. It is now malformed, rejected BEFORE the cipher: the
     *  wrapping key is asked only for the fresh mint, whatever the provider would have thrown. */
    @Test fun aVaultKeyTooShortToHoldATagIsKeptAndNeverReachesTheCipher() {
        tmp.root.mkdirs()
        val short = ByteArray(VaultCodec.MIN_FRAME_BYTES - 1).also { it[0] = VaultCodec.KEYSTORE_VERSION }
        keyFile.writeBytes(short)
        val v = vault()

        // Malformed is "cannot open", never "absent": nothing is minted over it.
        assertTrue(
            runCatching { v.write("u", "f", "members", "fresh") }.exceptionOrNull()
                is com.dossiermd.data.offline.VaultKeyCannotOpenException,
        )
        assertEquals("the short file must not reach the cipher, and nothing is minted", 0, wraps.get())
        assertArrayEquals(short, keyFile.readBytes())
    }

    /** A Keystore error fetching or unwrapping the key must read as "no snapshot",
     *  as a Keystore cipher error did before F1. Escaping `read` as a non-IO exception, it replaced
     *  the transport failure the read fallback rethrows, so the screen no longer said "offline". */
    @Test fun aKeystoreErrorDuringAReadIsNoSnapshotAndTheFallbackStillReportsTheTransportFailure() = runBlocking {
        vault().apply { write("u", "f", "members", """[{"id":"m","display_name":"Saved person"}]""") }
        val v1 = blobFile("u", "f", "legacy").apply { parentFile!!.mkdirs() }
        v1.writeBytes(VaultCodec.sealWith(VaultCodec.KEYSTORE_VERSION, wrapping, "[]".toByteArray(), VaultCodec.aad("u", "f", "legacy")))
        val keyBytes = keyFile.readBytes()

        val broken = vault { throw java.security.ProviderException("keystore unavailable") }
        assertNull("the v2 blob's unwrap failure escaped read", broken.read("u", "f", "members"))
        assertNull("the v1 blob's key failure escaped read", broken.read("u", "f", "legacy"))
        assertArrayEquals("a Keystore error is not key loss", keyBytes, keyFile.readBytes())

        broken.setActiveScope("u", "f")
        val api = java.lang.reflect.Proxy.newProxyInstance(
            com.dossiermd.data.ApiService::class.java.classLoader, arrayOf(com.dossiermd.data.ApiService::class.java),
        ) { _, method, args ->
            check(method.name == "members") { "Unexpected API call: ${method.name}" }
            @Suppress("UNCHECKED_CAST")
            val continuation = args!!.last() as kotlin.coroutines.Continuation<Any?>
            continuation.resumeWith(Result.failure(java.io.IOException("Synthetic disconnected fixture")))
            kotlin.coroutines.intrinsics.COROUTINE_SUSPENDED
        } as com.dossiermd.data.ApiService
        try {
            val thrown = runCatching { com.dossiermd.data.offline.OfflineFallbackApi(api, broken).members("f") }.exceptionOrNull()
            assertTrue("expected the transport failure, got $thrown", thrown is java.io.IOException)
        } finally { com.dossiermd.ui.OfflineState.markOnline() }
    }

    /** `wipeOfflineVault()` drops the VDK again AFTER `VaultKey.delete()`. A write that
     *  lands between `wipeAll` and the key delete re-mints a VDK under the old Keystore key; held on,
     *  it goes on sealing blobs that no `vault.key` the new Keystore key can open will ever name.
     *  Driven here with the Keystore key swapped for a regenerated one, as the delete leaves it. */
    @Test fun droppingTheVdkAfterTheKeystoreKeyIsReplacedMintsUnderTheNewKey() {
        var current: SecretKey = wrapping
        val v = vault { current }
        v.wipeAll()
        v.write("u", "f", "members", "racing write") // lands between wipeAll and the key delete
        current = SecretKeySpec(ByteArray(32) { 42 }, "AES") // VaultKey.delete(); the next get() regenerates

        // Without the drop the old VDK keeps sealing, and a restart cannot open what it wrote.
        v.write("u", "f", "members", "orphaned")
        assertNull(vault { current }.read("u", "f", "members"))

        // The wipe drops the VDK and removes its file: a `vault.key` wrapped under the deleted
        // Keystore key can never open, and one that does not open is never replaced by a write.
        v.dataKey.drop()
        v.dataKey.deleteFile()
        v.write("u", "f", "members", "after the drop")
        assertEquals("after the drop", vault { current }.read("u", "f", "members")!!.first)
    }

    /** The drop's place in `wipeOfflineVault()` can't be raced deterministically on the JVM (no
     *  seam between `VaultKey.delete()` and it), so its order is pinned by source scan — the
     *  instrument `OfflineVaultReadCacheTest` uses for `lockNow()`. */
    @Test fun wipeOfflineVaultDropsTheVdkAfterDeletingTheKeystoreKey() {
        var dir: File? = File(".").absoluteFile
        var source: File? = null
        while (dir != null && source == null) {
            source = File(dir, "src/main/java/com/dossiermd/data/DossierMDRepository.kt").takeIf { it.isFile }
            dir = dir.parentFile
        }
        val lines = requireNotNull(source) { "DossierMDRepository.kt not found" }.readLines()
        val start = lines.indexOfFirst { it.contains("suspend fun wipeOfflineVault()") }
        assertTrue("wipeOfflineVault() moved — re-point this guard", start >= 0)
        val end = lines.drop(start + 1).indexOfFirst { it.trimEnd() == "    }" }
        val body = lines.subList(start + 1, start + 1 + end).joinToString("\n")
        assertTrue("the deletion hook must still default to deleting the Keystore key",
            lines.any { it.contains("private val deleteVaultKey: () -> Unit = { VaultKey.delete() }") })
        val delete = body.indexOf("deleteVaultKey()")
        val drop = body.indexOf("dataKey?.drop()")
        assertTrue("wipeOfflineVault() no longer deletes the Keystore key", delete >= 0)
        assertTrue("wipeOfflineVault() must drop the VDK after deleting the Keystore key", drop > delete)
    }

    @Test fun aKeystoreFailureDuringUnwrapNeverReplacesVaultKeyOrLosesTheQueue() = runBlocking {
        vault().queue("user-1").enqueue(entry(1))
        val keyBytes = keyFile.readBytes()

        val unavailable = AtomicBoolean(true)
        val flaky: () -> SecretKey = { check(!unavailable.get()) { "keystore unavailable" }; wrapping }
        val q = OfflineQueue(tmp.root, flaky, "user-1")
        assertTrue(runCatching { q.snapshot() }.isFailure)
        assertArrayEquals("a transient failure re-minted the VDK", keyBytes, keyFile.readBytes())
        assertTrue(runCatching { vault(flaky).read("u", "f", "members") }.isSuccess) // absent file: no key needed

        unavailable.set(false)
        assertEquals(listOf(entry(1)), q.snapshot())
    }

    private fun sealLegacyQueue(entries: List<OfflineQueue.PendingWrite>): File =
        File(tmp.root, "user-1/queue.bin").apply {
            parentFile!!.mkdirs()
            writeBytes(VaultCodec.sealWith(VaultCodec.KEYSTORE_VERSION, wrapping, Gson().toJson(entries).toByteArray(), VaultCodec.aad("user-1", "", "queue")))
        }

    private fun sealLegacyBlob(dataset: String, json: String) =
        blobFile("u", "f", dataset).apply { parentFile!!.mkdirs() }
            .writeBytes(VaultCodec.sealWith(VaultCodec.KEYSTORE_VERSION, wrapping, json.toByteArray(), VaultCodec.aad("u", "f", dataset)))

    /** A StrongBox key can fail INSIDE `cipher.init`/`doFinal`
     *  (ProviderException, InvalidKeyException, IllegalBlockSizeException) — transiently, when the
     *  secure element is out of operation slots. The dual-read collapsed that to null, the v1
     *  `queue.bin` loaded as empty for the process, and the next enqueue sealed `[new]` over the
     *  unsent entries. A 7-byte AES key makes `cipher.init` throw InvalidKeyException: a cipher
     *  error, not an auth failure. */
    @Test fun aNonAuthCipherErrorOnAV1QueueThrowsAndLosesNoEntry() = runBlocking {
        val legacy = listOf(entry(1), entry(2))
        val file = sealLegacyQueue(legacy)
        val sealedBytes = file.readBytes()

        val broken = AtomicBoolean(true)
        val flaky: () -> SecretKey = { if (broken.get()) SecretKeySpec(ByteArray(7), "AES") else wrapping }
        val q = OfflineQueue(tmp.root, flaky, "user-1")
        val thrown = runCatching { q.snapshot() }.exceptionOrNull()
        assertTrue("expected the cipher error, got $thrown", thrown is java.security.InvalidKeyException)
        assertTrue("the failed load was taken as empty", runCatching { q.enqueue(entry(3)) }.isFailure)
        assertArrayEquals("the unsent queue was overwritten", sealedBytes, file.readBytes())

        broken.set(false)
        q.enqueue(entry(3))
        assertEquals(legacy + entry(3), q.snapshot())
        assertEquals(legacy + entry(3), OfflineQueue(tmp.root, counting, "user-1").snapshot())
    }

    /** The other half of the rule: a v1 queue that FAILS ITS AUTH CHECK is provably unopenable. It
     *  used to read as empty; it is "cannot open" and kept. A snapshot read keeps
     *  "unopenable reads as no snapshot" for a cipher error too. */
    @Test fun aTamperedV1QueueIsCannotOpenAndACipherErrorIsNoSnapshot() = runBlocking {
        val file = sealLegacyQueue(listOf(entry(1)))
        file.writeBytes(file.readBytes().also { it[it.lastIndex] = (it.last().toInt() xor 1).toByte() })
        val tampered = file.readBytes()
        val q = OfflineQueue(tmp.root, counting, "user-1")
        assertEquals(com.dossiermd.data.offline.QueueOpen.CannotOpen(com.dossiermd.data.offline.QueueDamage.FILE), q.open())
        assertTrue(runCatching { q.enqueue(entry(2)) }.exceptionOrNull() is com.dossiermd.data.offline.QueueCannotOpenException)
        assertArrayEquals(tampered, file.readBytes())

        sealLegacyBlob("legacy", "[]")
        assertNull(vault { SecretKeySpec(ByteArray(7), "AES") }.read("u", "f", "legacy"))
        assertEquals("[]", vault().read("u", "f", "legacy")!!.first)
    }

    /** Reads of different datasets decrypt at once, so the
     *  first launch after the envelope upgrade (every blob still v1, under the StrongBox key) put a dozen
     *  secure-element decrypts in flight — what exhausts its operation slots. The legacy path is
     *  one-at-a-time process-wide again: a latch in the key provider shows a second v1 open never
     *  starts while the first is inside. v2 opens stay concurrent (OfflineVaultReadConcurrencyTest). */
    @Test fun twoV1OpensOfDifferentDatasetsNeverOverlap() {
        sealLegacyBlob("a", """["a"]""")
        sealLegacyBlob("b", """["b"]""")
        val inside = AtomicInteger()
        val maxInside = AtomicInteger()
        val firstIn = CountDownLatch(1)
        val release = CountDownLatch(1)
        val v = vault {
            maxInside.accumulateAndGet(inside.incrementAndGet(), ::maxOf)
            firstIn.countDown()
            release.await(5, TimeUnit.SECONDS)
            inside.decrementAndGet()
            wrapping
        }
        val pool = Executors.newFixedThreadPool(2)
        try {
            val a = pool.submit<Pair<String, Long>?> { v.read("u", "f", "a") }
            assertTrue(firstIn.await(5, TimeUnit.SECONDS))
            val b = pool.submit<Pair<String, Long>?> { v.read("u", "f", "b") }
            Thread.sleep(300) // unserialized, b's read would be inside the provider by now
            assertEquals("a second v1 open started while the first was in flight", 1, maxInside.get())
            release.countDown()
            assertEquals("""["a"]""", a.get(5, TimeUnit.SECONDS)!!.first)
            assertEquals("""["b"]""", b.get(5, TimeUnit.SECONDS)!!.first)
            assertEquals(1, maxInside.get())
        } finally { release.countDown(); pool.shutdownNow() }
    }
}
