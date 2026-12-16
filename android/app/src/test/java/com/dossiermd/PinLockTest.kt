package com.dossiermd

import com.dossiermd.data.PinLock
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Security-core tests for the PIN app-lock + duress. PinLock is
 * pure JVM crypto (PBKDF2 + AES-GCM), so the whole classification path — the part that must never
 * be wrong — is exercised here without a device.
 */
class PinLockTest {
    private val realRefresh = "header.payload.signature".toByteArray()

    @Test
    fun realPinRoundTrips() {
        val blob = PinLock.seal("1234", realRefresh)
        assertArrayEquals(realRefresh, PinLock.open("1234", blob))
    }

    @Test
    fun wrongPinReturnsNull() {
        val blob = PinLock.seal("1234", realRefresh)
        assertNull(PinLock.open("0000", blob))
        assertNull(PinLock.open("12345", blob))
        assertNull(PinLock.open("", blob))
    }

    @Test
    fun classifyDistinguishesRealDuressAndWrong() {
        val realBlob = PinLock.seal("2468", realRefresh)
        val duressBlob = PinLock.sealDuress("1379")

        val (real, payload) = PinLock.classify("2468", realBlob, duressBlob)
        assertEquals(PinLock.Result.REAL, real)
        assertArrayEquals(realRefresh, payload)

        val (duress, dpayload) = PinLock.classify("1379", realBlob, duressBlob)
        assertEquals(PinLock.Result.DURESS, duress)
        assertNull(dpayload) // the decoy path never yields the real secret

        val (wrong, _) = PinLock.classify("0000", realBlob, duressBlob)
        assertEquals(PinLock.Result.WRONG, wrong)
    }

    @Test
    fun fillerDuressNeverMatchesAnyRealisticPin() {
        // When no duress PIN is set we still store a filler blob so the artifact set is identical.
        // No user-typable PIN may ever classify as DURESS against it.
        val realBlob = PinLock.seal("2468", realRefresh)
        val filler = PinLock.sealFillerDuress()
        for (pin in listOf("2468", "0000", "1234", "9999", "000000", "picket-fence")) {
            val (result, _) = PinLock.classify(pin, realBlob, filler)
            assertNotEquals("PIN $pin must not open the filler duress blob", PinLock.Result.DURESS, result)
        }
        // The real PIN still wins.
        assertEquals(PinLock.Result.REAL, PinLock.classify("2468", realBlob, filler).first)
    }

    @Test
    fun sealsAreSaltedSoIdenticalInputsDiffer() {
        // Random salt+IV per seal → two seals of the same PIN+plaintext are different ciphertext
        // (no equality oracle), yet both still open.
        val a = PinLock.seal("1234", realRefresh)
        val b = PinLock.seal("1234", realRefresh)
        assertNotEquals(a, b)
        assertArrayEquals(realRefresh, PinLock.open("1234", a))
        assertArrayEquals(realRefresh, PinLock.open("1234", b))
    }

    @Test
    fun malformedBlobOpensToNullNotCrash() {
        assertNull(PinLock.open("1234", "garbage"))
        assertNull(PinLock.open("1234", "a:b"))
        assertNull(PinLock.open("1234", "a:b:c"))
        assertEquals(PinLock.Result.WRONG, PinLock.classify("1234", "nonsense", "also:bad:blob").first)
    }
}
