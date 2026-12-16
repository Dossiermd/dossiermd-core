package com.dossiermd

import com.dossiermd.data.PendingUploads
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PendingUploadsTest {
    private val mb = 1024 * 1024

    @After fun reset() = PendingUploads.clear()

    @Test fun put_get_round_trips_and_evict_removes() {
        assertTrue(PendingUploads.put("a", ByteArray(3) { 1 }, "image/png"))
        val got = PendingUploads.get("a")!!
        assertEquals(3, got.first.size)
        assertEquals("image/png", got.second)
        PendingUploads.evict("a")
        assertNull(PendingUploads.get("a"))
    }

    @Test fun refuses_an_entry_over_the_per_file_cap() {
        assertEquals(25 * mb, PendingUploads.PENDING_UPLOAD_MAX_BYTES)
        assertFalse(PendingUploads.put("big", ByteArray(26 * mb), "application/pdf"))
        assertNull(PendingUploads.get("big"))
    }

    @Test fun evicts_the_oldest_past_the_total_cap() {
        assertEquals(100 * mb, PendingUploads.PENDING_UPLOADS_TOTAL_BYTES)
        for (i in 0 until 5) PendingUploads.put("f$i", ByteArray(24 * mb), "application/pdf")
        assertNull(PendingUploads.get("f0"))
        assertNotNull(PendingUploads.get("f1"))
        assertNotNull(PendingUploads.get("f4"))
    }

    @Test fun clear_empties_the_cache() {
        PendingUploads.put("x", ByteArray(1), "image/png")
        PendingUploads.clear()
        assertNull(PendingUploads.get("x"))
    }
}
