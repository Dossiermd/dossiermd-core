package com.dossiermd.ui

import com.dossiermd.MutableRetryClock
import com.dossiermd.data.JournalEntryUpsert
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.VaultSync
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/** A whole-day journal PUT built on a day the app could not read is a silent replace of whatever
 *  the server holds. */
class JournalOfflineSafetyTest {
    @get:Rule val tmp = TemporaryFolder()

    // Twin: iOS OfflineQueueTests.testParkedJournalCaptureCannotUnlockSaveAfterFailedRead.
    @Test fun `a clock or age parked journal capture cannot unlock save after a failed read`() = runBlocking {
        val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
        for (reason in listOf("clock", "expired")) {
            val clock = MutableRetryClock()
            val dir = tmp.newFolder()
            val queue = OfflineQueue(dir, { key }, "user", retryClock = clock)
            val body = JournalEntryUpsert(member_id = "mem-1", entry_date = "2026-09-22", text = "My local words.")
            val capture = OfflineQueue.PendingWrite("journal-key-1", "journal_entry", "family",
                "journal-entries", Gson().toJson(body), clock.wall, method = "PUT")
            queue.enqueue(capture)
            val live = queuedJournalEntries(queue.projectionSnapshot(), "family", "mem-1").single()
            assertTrue(live.willReplay)
            clock.wall += if (reason == "clock") -2 * 86_400_000L else 358L * 86_400_000
            assertNull(queue.prepareForSend(capture.idempotencyKey, clock.wall))

            // Reopen the encrypted queue so the test covers the actual persisted park.
            val parked = OfflineQueue(dir, { key }, "user", retryClock = clock).projectionSnapshot()
            assertEquals(reason, parked.single().retryBlockedReason)
            assertNull(parked.single().failureStatus)
            assertFalse(parked.single().willReplay)
            val projected = queuedJournalEntries(parked, "family", "mem-1").single()
            assertEquals(body, projected.body)
            assertFalse("the decoded row must keep the queue's replay decision", projected.willReplay)
            val unread = Result.failure<List<com.dossiermd.data.JournalEntryOut>>(java.io.IOException("offline"))
            assertFalse(journalSaveEnabled(unread, "a new body"))
            assertEquals(JOURNAL_UNREADABLE_DAY, journalEditorNotice(unread))
        }
    }

    @Test fun `an online journal save tops up the vault copy of that day`() {
        // Without this the offline editor opens blank on a day the server already holds text,
        // and the user "writes today's entry" over their own earlier one.
        assertEquals(VaultDatasets.JOURNAL_ENTRIES, VaultSync.datasetForQuickLog("journal_entry"))
    }

    @Test fun `save is only enabled when the day was actually read`() {
        // A Result.failure is non-null, so `entriesState != null` treated a FAILED read as a
        // loaded, empty day. Only a success may be used as the base of a whole-day replace.
        assertFalse(journalSaveEnabled(entriesState = null, text = "something"))
        assertFalse(journalSaveEnabled(entriesState = Result.failure(java.io.IOException("offline")), text = "something"))
        assertTrue(journalSaveEnabled(entriesState = Result.success(emptyList()), text = "something"))
        assertFalse(journalSaveEnabled(entriesState = Result.success(emptyList()), text = "   "))
    }

    @Test fun `a mood-only entry is still savable once the day has been read`() {
        // The real Save gate is "text OR mood OR tags OR a linked condition" — narrowing it to
        // text alone would quietly drop the mood-only day the streak is built on.
        assertTrue(journalSaveEnabled(Result.success(emptyList()), "   ", hasOtherContent = true))
        assertFalse(journalSaveEnabled(Result.failure(java.io.IOException("offline")), "   ", hasOtherContent = true))
    }

    @Test fun `a read that has not answered yet is never reported as a failure`() {
        // Claiming "can't be opened" while the read is in flight is a false statement held on
        // screen for up to the 20 s read deadline — the exact class of bug this guards against.
        assertEquals(JOURNAL_DAY_LOADING, journalEditorNotice(entriesState = null))
        assertEquals(
            JOURNAL_UNREADABLE_DAY,
            journalEditorNotice(Result.failure(java.io.IOException("offline"))),
        )
        assertNull(journalEditorNotice(Result.success(emptyList())))
    }

    @Test fun `two captures in the same millisecond re-seed the editor from the LATER body`() {
        // maxByOrNull keeps the FIRST maximum, so the editor showed the older body while the FIFO
        // replayed the newer one last — the two disagreed about what the day says.
        fun capture(key: String, at: Long, text: String) =
            QueuedWrite(key, at, null, JournalEntryUpsert(member_id = "mem-1", entry_date = "2026-09-22", text = text),
                willReplay = true)
        val sameMs = listOf(capture("a", 7_000L, "first"), capture("b", 7_000L, "amended"))

        assertEquals("amended", latestJournalCapturePerDay(sameMs)["2026-09-22"]!!.body.text)
        // And the ordinary case still picks the later stamp regardless of queue position.
        val outOfOrder = listOf(capture("b", 9_000L, "amended"), capture("a", 7_000L, "first"))
        assertEquals("amended", latestJournalCapturePerDay(outOfOrder)["2026-09-22"]!!.body.text)
    }
}
