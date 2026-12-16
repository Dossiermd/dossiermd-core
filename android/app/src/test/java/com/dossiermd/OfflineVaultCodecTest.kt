package com.dossiermd

import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultCodec
import java.io.File
import javax.crypto.SecretKey
import javax.crypto.spec.SecretKeySpec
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
 * Security-core tests for the offline vault. [VaultCodec] and
 * [OfflineVault] take an injected key + base dir, so the whole framing/AAD/file path — the part
 * that must never be wrong — runs on the JVM with a software AES key, no Keystore/Context.
 * Follows the [PinLockTest] pattern.
 */
class OfflineVaultCodecTest {
    @get:Rule
    val tmp = TemporaryFolder()

    // Fixed software key: the codec doesn't care where the key comes from (the app injects
    // the non-exportable Keystore key via VaultKey).
    private val key: SecretKey = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    private val otherKey: SecretKey = SecretKeySpec(ByteArray(32) { (it + 1).toByte() }, "AES")

    private val aad = VaultCodec.aad("user-1", "family-1", "members")
    private val payload = """[{"id":"m1","display_name":"Ada"}]""".toByteArray()

    // --- codec --------------------------------------------------------------------------

    @Test
    fun sealOpenRoundTrips() {
        val blob = VaultCodec.seal(key, payload, aad)
        assertArrayEquals(payload, VaultCodec.open(key, blob, aad))
    }

    @Test
    fun versionByteLeadsTheBlob() {
        val blob = VaultCodec.seal(key, payload, aad)
        assertEquals(VaultCodec.VERSION, blob[0])
        // An unknown version must refuse to decrypt (the v1/v2 dual-read is pinned in OfflineVaultEnvelopeTest).
        val bumped = blob.clone().also { it[0] = 3 }
        assertNull(VaultCodec.open(key, bumped, aad))
    }

    @Test
    fun aadMismatchFailsDecryption() {
        val blob = VaultCodec.seal(key, payload, aad)
        // A blob moved between users, families, or datasets must fail its GCM auth check.
        assertNull(VaultCodec.open(key, blob, VaultCodec.aad("user-2", "family-1", "members")))
        assertNull(VaultCodec.open(key, blob, VaultCodec.aad("user-1", "family-2", "members")))
        assertNull(VaultCodec.open(key, blob, VaultCodec.aad("user-1", "family-1", "records")))
    }

    @Test
    fun tamperedCiphertextFailsDecryption() {
        val blob = VaultCodec.seal(key, payload, aad)
        val flipped = blob.clone().also { it[it.size - 1] = (it[it.size - 1].toInt() xor 0x01).toByte() }
        assertNull(VaultCodec.open(key, flipped, aad))
        // Nonce tamper too (byte 1..12 is the nonce).
        val nonceFlip = blob.clone().also { it[4] = (it[4].toInt() xor 0x01).toByte() }
        assertNull(VaultCodec.open(key, nonceFlip, aad))
        // And a wrong key.
        assertNull(VaultCodec.open(otherKey, blob, aad))
    }

    @Test
    fun freshNoncePerSeal() {
        // Two seals of the same payload differ (no equality oracle), yet both open.
        val a = VaultCodec.seal(key, payload, aad)
        val b = VaultCodec.seal(key, payload, aad)
        assertFalse(a.contentEquals(b))
        assertArrayEquals(payload, VaultCodec.open(key, a, aad))
        assertArrayEquals(payload, VaultCodec.open(key, b, aad))
    }

    @Test
    fun malformedBlobOpensToNullNotCrash() {
        assertNull(VaultCodec.open(key, ByteArray(0), aad))
        assertNull(VaultCodec.open(key, byteArrayOf(VaultCodec.VERSION), aad))
        assertNull(VaultCodec.open(key, ByteArray(13) { VaultCodec.VERSION }, aad))
    }

    // --- vault files --------------------------------------------------------------------

    private fun vault() = OfflineVault(tmp.root) { key }

    @Test
    fun vaultWriteReadRoundTripsWithSyncedAt() {
        val v = vault()
        val before = System.currentTimeMillis()
        v.write("user-1", "family-1", "members", """[{"id":"m1"}]""")
        val read = v.read("user-1", "family-1", "members")
        assertNotNull(read)
        assertEquals("""[{"id":"m1"}]""", read!!.first)
        assertTrue("manifest synced_at should be stamped", read.second >= before)
        // A dataset that was never written reads as absent.
        assertNull(v.read("user-1", "family-1", "records"))
    }

    @Test
    fun vaultRewriteReplacesAtomically() {
        val v = vault()
        v.write("user-1", "family-1", "members", "old")
        v.write("user-1", "family-1", "members", "new")
        assertEquals("new", v.read("user-1", "family-1", "members")!!.first)
        // No stray temp file left behind.
        val dir = File(File(tmp.root, "user-1"), "family-1")
        assertTrue(dir.listFiles()!!.none { it.name.endsWith(".tmp") })
    }

    @Test
    fun fileCopiedBetweenUsersIsUnreadable() {
        val v = vault()
        v.write("user-1", "family-1", "members", "secret")
        // Simulate an attacker (or bug) copying the blob into another user's vault dir.
        val src = File(File(File(tmp.root, "user-1"), "family-1"), "members.bin")
        val dst = File(File(File(tmp.root, "user-2"), "family-1"), "members.bin")
        dst.parentFile!!.mkdirs()
        src.copyTo(dst)
        assertNull("cross-user copy must fail its AAD binding", v.read("user-2", "family-1", "members"))
    }

    @Test
    fun wipeRemovesOneUserAndWipeAllRemovesEverything() {
        val v = vault()
        v.write("user-1", "family-1", "members", "a")
        v.write("user-2", "family-9", "members", "b")
        v.setActiveScope("user-1", "family-1")
        v.wipe("user-1")
        assertNull(v.read("user-1", "family-1", "members"))
        assertNotNull(v.read("user-2", "family-9", "members"))
        assertNull("wiping the active user clears the scope marker", v.activeScope())
        v.wipeAll()
        assertNull(v.read("user-2", "family-9", "members"))
        assertFalse(tmp.root.exists() && tmp.root.listFiles()!!.isNotEmpty())
    }

    @Test
    fun activeScopeSurvivesReinstantiation() {
        vault().setActiveScope("user-1", "family-1")
        assertEquals("user-1" to "family-1", vault().activeScope())
    }
}
