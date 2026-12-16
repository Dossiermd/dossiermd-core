package com.dossiermd

import com.dossiermd.data.PinBlobWrap
import com.dossiermd.data.PinLock
import com.dossiermd.data.pinLockoutSeconds
import com.dossiermd.data.pinWaitMessage
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

// Twin: iOS PinAttemptsTests.swift (same vectors).
class PinAttemptsTest {
    @Test
    fun wrong_pins_wait_longer_after_the_free_attempts() {
        assertEquals(listOf(0L, 0L, 0L, 0L, 0L, 30L, 60L, 120L, 240L, 480L, 960L, 1920L, 3600L, 3600L),
            (0..13).map(::pinLockoutSeconds))
        assertEquals(3600L, pinLockoutSeconds(1000))
    }

    @Test
    fun the_wait_message_rounds_minutes_up() {
        assertEquals("Too many incorrect PINs. Try again in 30 seconds.", pinWaitMessage(30))
        assertEquals("Too many incorrect PINs. Try again in 1 minute.", pinWaitMessage(60))
        assertEquals("Too many incorrect PINs. Try again in 2 minutes.", pinWaitMessage(61))
    }

    @Test
    fun every_pin_blob_carries_the_outer_seal() {
        val marker = object : PinBlobWrap {
            override fun wrap(blob: String) = "outer:$blob"
            override fun unwrap(blob: String) = if (blob.startsWith("outer:")) blob.removePrefix("outer:") else null
        }
        PinLock.outer = marker
        try {
            val real = PinLock.seal("246813", "refresh".toByteArray())
            val duress = PinLock.sealFillerDuress()
            assertTrue(real.startsWith("outer:") && duress.startsWith("outer:"))
            assertEquals(PinLock.Result.REAL, PinLock.classify("246813", real, duress).first)
            // Without the outer seal (a copy guessed off the device) nothing opens.
            assertNull(PinLock.open("246813", real.removePrefix("outer:")))
        } finally {
            PinLock.outer = PinBlobWrap.None
        }
    }
}
