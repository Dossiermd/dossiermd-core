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
            assertTrue(journalQueuedDayCondemnsServerCopy(live))
            clock.wall += if (reason == "clock") -1L else 364L * 86_400_000
            assertNull(queue.prepareForSend(capture.idempotencyKey, clock.wall))

            // Reopen the encrypted queue so the test covers the actual persisted park.
            val parked = OfflineQueue(dir, { key }, "user", retryClock = clock).projectionSnapshot()
            assertEquals(reason, parked.single().retryBlockedReason)
            assertNull(parked.single().failureStatus)
            assertFalse(parked.single().willReplay)
            val projected = queuedJournalEntries(parked, "family", "mem-1").single()
            assertEquals(body, projected.body)
            assertFalse("the decoded row must keep the queue's replay decision", projected.willReplay)
            val condemns = journalQueuedDayCondemnsServerCopy(projected)
            val unread = Result.failure<List<com.dossiermd.data.JournalEntryOut>>(java.io.IOException("offline"))
            assertFalse(journalSaveEnabled(unread, "a new body", hasQueuedDay = condemns))
            assertEquals(JOURNAL_UNREADABLE_DAY, journalEditorNotice(unread, hasQueuedDay = condemns))
        }
    }

    @Test fun `an acknowledged journal capture cannot unlock save after a failed read`() {
        val body = JournalEntryUpsert(member_id = "mem-1", entry_date = "2026-09-22", text = "Saved words.")
        val ack = OfflineQueue.PendingWrite("journal-key-1", "journal_entry", "family",
            "journal-entries", Gson().toJson(body), 1_000L, method = "PUT", confirmedId = "saved-journal")
        val projected = queuedJournalEntries(listOf(ack), "family", "mem-1").single()
        assertFalse(projected.willReplay)
        val unread = Result.failure<List<com.dossiermd.data.JournalEntryOut>>(java.io.IOException("offline"))
        assertFalse(journalSaveEnabled(unread, "a new body",
            hasQueuedDay = journalQueuedDayCondemnsServerCopy(projected)))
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

    @Test fun `a day this device has already queued stays editable`() {
        // The editor seeds from the queued body, so refusing the save would show the person their
        // own words and then refuse them. It would not protect the server's copy either: this
        // device's earlier capture is already going to replace it. Only the body changes.
        val unread = Result.failure<List<com.dossiermd.data.JournalEntryOut>>(java.io.IOException("offline"))
        assertTrue(journalSaveEnabled(unread, "amended", hasQueuedDay = true))
        assertFalse("no queued day means no base — still refused", journalSaveEnabled(unread, "amended"))
        // A read still IN FLIGHT is not a base either, queued or not: the old gate waited for it.
        assertFalse(journalSaveEnabled(null, "amended", hasQueuedDay = true))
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
        // Nothing to explain when the day IS this device's queued capture — Save is offered.
        assertNull(journalEditorNotice(Result.failure(java.io.IOException("offline")), hasQueuedDay = true))
    }

    @Test fun `a REFUSED capture does not condemn the server's copy, so it does not unlock save`() {
        // The escape's whole justification is "this day is already going to be replaced by our own
        // queued body". A 4xx-refused capture is retained as "Needs review" and skipped for ever by
        // OfflineQueue.peek, so it replaces nothing — treating it as a licence to PUT would rebuild
        // Exactly the blind replace: a fresh whole-day replace over a day this device has never read.
        val body = JournalEntryUpsert(member_id = "mem-1", entry_date = "2026-09-22", text = "Refused.")
        fun capture(failureStatus: Int?) = QueuedWrite("key-1", 1_000L, failureStatus, body,
            willReplay = failureStatus == null)

        assertTrue(journalQueuedDayCondemnsServerCopy(capture(null)))
        assertFalse("a 422 the server refused replays never", journalQueuedDayCondemnsServerCopy(capture(422)))
        assertFalse("a 403 after a role change replays never", journalQueuedDayCondemnsServerCopy(capture(403)))
        assertFalse("no capture at all is not a base", journalQueuedDayCondemnsServerCopy(null))
        // A lost connection or an occasional 5xx leaves failureStatus null, so the row is still in the
        // drain and the escape still holds. A body the server failed with a 5xx in three drains while
        // accepting other writes is parked with that status (OfflineQueue.recordServerFailure) and,
        // like a 4xx, replays never.

        // …and the refused day must SAY why Save is withheld rather than just going dead.
        val unread = Result.failure<List<com.dossiermd.data.JournalEntryOut>>(java.io.IOException("offline"))
        val refusedCondemns = journalQueuedDayCondemnsServerCopy(capture(422))
        assertFalse(journalSaveEnabled(unread, "a new body", hasQueuedDay = refusedCondemns))
        assertEquals(JOURNAL_UNREADABLE_DAY, journalEditorNotice(unread, hasQueuedDay = refusedCondemns))
    }

    @Test fun `two captures in the same millisecond re-seed the editor from the LATER body`() {
        // maxByOrNull keeps the FIRST maximum, so the editor showed the older body while the FIFO
        // replayed the newer one last — the two disagreed about what the day says. Reachable by
        // design now that an unread day with a queued write stays editable and can be amended.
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
