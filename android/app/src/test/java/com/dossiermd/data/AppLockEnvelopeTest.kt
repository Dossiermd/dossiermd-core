package com.dossiermd.data

import javax.crypto.Cipher
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * The biometric lock's two-layer envelope. The Keystore key wraps a
 * random data key K and K seals the refresh token, so a rotation while unlocked can be re-sealed
 * under K with no BiometricPrompt: before it, a v1 blob kept the arming day's token and every
 * unlock failed 30 days later, wiping the offline vault and the unsent queue.
 *
 * Robolectric has no hardware Keystore, so a plain AES-GCM cipher stands in for the authed one
 * BiometricPrompt hands back (the envelope takes ANY authenticated cipher). Robolectric only for
 * android.util.Base64.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class AppLockEnvelopeTest {
    private val keystoreKey = SecretKeySpec(ByteArray(32) { 7 }, "AES")
    private val refresh = "header.payload.signature"
    private val rotated = "rotated.fresh.refresh"

    private fun keystoreEncrypt(): Cipher =
        Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, keystoreKey) }

    /** What the unlock builds from the blob, exactly as MainViewModel.unlock does. */
    private fun keystoreDecrypt(blob: String): Cipher =
        Cipher.getInstance("AES/GCM/NoPadding").apply {
            init(Cipher.DECRYPT_MODE, keystoreKey, GCMParameterSpec(128, AppLock.ivOf(blob)))
        }

    private fun segments(blob: String) = blob.removePrefix("v2:").split(":")

    @Test fun sealV2ThenOpenV2RoundTrips() {
        val sealed = AppLock.sealV2(keystoreEncrypt(), refresh.toByteArray())

        val opened = AppLock.openV2(keystoreDecrypt(sealed.blob), sealed.blob)

        assertEquals(refresh, String(opened.refresh))
        assertArrayEquals("the unlock must hand back the key the blob was sealed under", sealed.dataKey, opened.dataKey)
        assertEquals(32, opened.dataKey.size)
        assertEquals(4, segments(sealed.blob).size)
    }

    @Test fun resealV2KeepsTheWrapAndUsesAFreshDataIv() {
        val sealed = AppLock.sealV2(keystoreEncrypt(), refresh.toByteArray())

        val resealed = requireNotNull(AppLock.resealV2(sealed.dataKey, sealed.blob, rotated.toByteArray()))

        val before = segments(sealed.blob)
        val after = segments(resealed)
        assertTrue(AppLock.isV2(resealed))
        assertEquals("the Keystore wrap must not change: re-wrapping needs a prompt", before[0], after[0])
        assertEquals(before[1], after[1])
        assertNotEquals("a GCM nonce was reused under the data key", before[2], after[2])
        // The same prompt-free unlock opens it, to the rotated token.
        assertEquals(rotated, String(AppLock.openV2(keystoreDecrypt(resealed), resealed).refresh))
    }

    @Test fun resealV2RefusesAKeyThatDoesNotOpenTheCurrentBlob() {
        val sealed = AppLock.sealV2(keystoreEncrypt(), refresh.toByteArray())
        val other = AppLock.sealV2(keystoreEncrypt(), refresh.toByteArray())

        assertNull(AppLock.resealV2(other.dataKey, sealed.blob, rotated.toByteArray()))
        // A v1 blob has no data key to open, so it is never re-sealed in place.
        assertNull(AppLock.resealV2(sealed.dataKey, AppLock.seal(keystoreEncrypt(), refresh.toByteArray()), rotated.toByteArray()))
    }

    @Test fun aV1BlobIsNotV2() {
        val v1 = AppLock.seal(keystoreEncrypt(), refresh.toByteArray())

        assertFalse(AppLock.isV2(v1))
        assertTrue(AppLock.isV2(AppLock.sealV2(keystoreEncrypt(), refresh.toByteArray()).blob))
        // v1 still opens as v1.
        assertEquals(refresh, String(AppLock.open(keystoreDecrypt(v1), v1)))
    }

    @Test fun ivOfAV2BlobIsTheWrapIv() {
        val cipher = keystoreEncrypt()
        val wrapIv = cipher.iv.copyOf()

        val sealed = AppLock.sealV2(cipher, refresh.toByteArray())

        assertArrayEquals("the unlock would build its Keystore cipher with the wrong IV", wrapIv, AppLock.ivOf(sealed.blob))
    }
}
