package com.dossiermd.wear

import android.content.ComponentName
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.content.ServiceConnection
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * The watch's only piece of state: the payload the phone last pushed.
 *
 * `WearSnapshotTest` pins the PARSE in isolation; this pins the STORE around it — that what the
 * Data Layer listener writes is what the complications read back, and that clearing it really
 * clears it. The duress wipe is a write of `null` through this exact path, so a store that
 * silently kept the previous value would leave health data on a wrist that was supposed to be
 * emptied.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36])
class WearStoreTest {

    private val context: Context get() = RuntimeEnvironment.getApplication()

    private val payload = """
        {"v":2,
         "readiness":{"score":72,"band":"good"},
         "doses":{"taken":2,"target":5},
         "nextReminderTime":"09:00"}
    """.trimIndent()

    // --- round trip ---

    @Test
    fun `what the listener writes is what the complications read`() {
        writeWearPayload(context, payload)

        val snap = readWearSnapshot(context)
        assertEquals(72, snap.readinessScore)
        assertEquals("good", snap.readinessBand)
        assertEquals(2, snap.dosesTaken)
        assertEquals(5, snap.dosesTarget)
        assertEquals("09:00", snap.nextReminderTime)
    }

    @Test
    fun `a second push replaces the first rather than merging into it`() {
        writeWearPayload(context, payload)
        writeWearPayload(context, """{"v":2,"readiness":{"score":31,"band":"low"}}""")

        val snap = readWearSnapshot(context)
        assertEquals(31, snap.readinessScore)
        // Yesterday's dose tally must not survive today's push.
        assertNull(snap.dosesTaken)
        assertNull(snap.nextReminderTime)
    }

    // --- the wipe ---

    @Test
    fun `writing null clears the wrist`() {
        writeWearPayload(context, payload)
        writeWearPayload(context, null)

        assertEquals(WearSnapshot(), readWearSnapshot(context))
    }

    @Test
    fun `an unreadable payload reads as nothing rather than as the previous one`() {
        writeWearPayload(context, payload)
        writeWearPayload(context, "not json")

        // Falling back to the last good payload would be the tempting bug: it would leave a stale
        // score on the watch face indefinitely, with nothing to say it was stale.
        assertEquals(WearSnapshot(), readWearSnapshot(context))
    }

    @Test
    fun `an unwritten store reads as nothing`() {
        assertEquals(WearSnapshot(), readWearSnapshot(context))
    }

    // --- refresh ---

    @Test
    fun `asking every surface to re-read survives a context that refuses`() {
        // Called from onDataChanged, off the Data Layer callback. On a real watch this is where
        // Play Services being absent, stale or permission-restricted shows up, and an exception
        // would kill the ONLY inbound path the watch has — so every call inside is swallowed.
        //
        // A plain context proves nothing here (nothing throws under Robolectric anyway), so this
        // hands it a context that throws on every dispatch primitive. The `reached` assertion is
        // what keeps the test honest: without it, a refresh path that never touched the context
        // would pass as "survived".
        writeWearPayload(context, payload)
        val hostile = HostileContext(context)

        refreshWearSurfaces(hostile)

        assertTrue(
            "the refresh never dispatched anything — this test would be vacuous",
            hostile.reached,
        )
    }

    /** Throws on every way a component can be poked, recording that it was actually asked. */
    private class HostileContext(base: Context) : ContextWrapper(base) {
        var reached = false

        // Returning `this` keeps the hostility from being escaped via applicationContext.
        override fun getApplicationContext(): Context = this

        private fun refuse(what: String): Nothing {
            reached = true
            throw SecurityException("refused: $what")
        }

        override fun sendBroadcast(intent: Intent?) = refuse("sendBroadcast")

        override fun sendBroadcast(intent: Intent?, receiverPermission: String?) =
            refuse("sendBroadcast+permission")

        override fun startService(service: Intent?): ComponentName = refuse("startService")

        override fun bindService(service: Intent, conn: ServiceConnection, flags: Int): Boolean =
            refuse("bindService")
    }
}
