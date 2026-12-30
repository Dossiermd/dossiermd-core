package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.offline.OfflineQueue
import java.time.Instant
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The shell's offline banner (design frame `states/08-offline-queued-writes.png`):
 * with writes waiting it carries the count and the reassurance line; with an empty queue it
 * keeps dating the snapshot. It follows the live queue, so a capture or a replay updates it
 * without a navigation.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class OfflineBannerTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private val key = SecretKeySpec(ByteArray(32) { 3 }, "AES")
    private val savedAt = Instant.parse("2026-09-07T09:41:00Z").toEpochMilli()
    private val reassurance = "They are saved on this device and will send themselves when you are back on."

    private fun queue() = OfflineQueue(tmp.root, { key }, "user-1")

    private fun entry(n: Int) = OfflineQueue.PendingWrite(
        idempotencyKey = "key-$n-aaaaaaaa",
        kind = "measurement",
        familyId = FAMILY_ID,
        pathSuffix = "measurements",
        bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":$n}""",
        capturedAtEpochMs = 1_000L + n,
    )

    @Before fun setup() { OfflineState.markOnline() }
    @After fun teardown() { OfflineState.markOnline(); OfflineState.hasInternet = false }

    @Test fun aPhoneWithInternetIsToldThatTheServerDoesNotAnswer() {
        OfflineState.markOffline(savedAt)
        OfflineState.hasInternet = true
        compose.renderScreen { OfflineBanner() }
        compose.onNodeWithText("Can't reach your DossierMD server · saved ", substring = true).assertExists()
        compose.onNodeWithText("Offline", substring = true).assertDoesNotExist()
        compose.capture("offline-banner-server-light")
    }

    @Test fun anEmptyQueueKeepsTheSavedTimeLine() {
        OfflineState.markOffline(savedAt)
        val queue = queue()
        compose.renderScreen { OfflineBanner(queuedCount = rememberQueuedWriteCount(queue).count ?: 0) }
        compose.onNodeWithText("Offline · saved ", substring = true).assertExists()
        compose.onNodeWithText("waiting to sync", substring = true).assertDoesNotExist()
        compose.onNodeWithText(reassurance).assertDoesNotExist()
    }

    @Test fun queuedWritesShowTheCountAndTheReassuranceLineAndFollowTheQueue() {
        OfflineState.markOffline(savedAt)
        val queue = queue()
        runBlocking { queue.enqueue(entry(1)) }
        compose.renderScreen { OfflineBanner(queuedCount = rememberQueuedWriteCount(queue).count ?: 0) }
        compose.awaitText("Offline · 1 entry waiting to sync")
        compose.onNodeWithText(reassurance).assertExists()
        compose.onNodeWithText("Offline · saved ", substring = true).assertDoesNotExist()

        runBlocking { queue.enqueue(entry(2)); queue.enqueue(entry(3)) }
        compose.awaitText("Offline · 3 entries waiting to sync")

        // A drain (replay) puts the banner back on the snapshot line in place.
        runBlocking { while (queue.removeFirst() != null) { /* drain */ } }
        compose.awaitText("Offline · saved ")
        compose.onNodeWithText(reassurance).assertDoesNotExist()
    }

    /**
     * A row the server refused is skipped by `peek` for ever, so it will never
     * "send itself". The banner counted it anyway and said so — the one promise
     * [REFUSED_ENTRY_RECEIPT] was written to stop making, restated on the surface the user cannot
     * navigate away from. It is named separately, as what it is.
     */
    @Test fun aRefusedEntryIsNotCountedAsWaitingToSync() {
        OfflineState.markOffline(savedAt)
        val queue = queue()
        runBlocking {
            queue.enqueue(entry(1))
            queue.enqueue(entry(2))
            queue.setFailure(entry(2).idempotencyKey, 422)
        }
        compose.renderScreen { ShellOfflineBanner(queue, retrying = false, onRetry = {}) }
        compose.awaitText("Offline · 1 entry waiting to sync · 1 needs review")
        compose.onNodeWithText("2 entries waiting to sync", substring = true).assertDoesNotExist()
        compose.onNodeWithText(refusedBannerLine(1)).assertExists()

        // Retry sync on the refused row puts it back in the drain — and back under the headline.
        runBlocking { queue.setFailure(entry(2).idempotencyKey, null) }
        compose.awaitText("Offline · 2 entries waiting to sync")
        compose.onNodeWithText("needs review", substring = true).assertDoesNotExist()
    }

    /** Audit 2026-12: a queue that cannot be opened is never "nothing waiting". The shell says the
     *  one fixed line, online (where the strip is otherwise empty) and offline alike, and the
     *  sign-out note says it and still warns. */
    @Test fun aQueueThatCannotBeOpenedSaysTheEntriesAreKept() {
        val line = com.dossiermd.data.offline.QUEUE_CANNOT_OPEN_MESSAGE
        runBlocking { queue().enqueue(entry(1)) }
        val file = java.io.File(tmp.root, "user-1/queue.bin")
        file.writeBytes(file.readBytes().also { it[it.lastIndex] = (it.last().toInt() xor 1).toByte() })
        val queue = queue()
        compose.renderScreen {
            androidx.compose.foundation.layout.Column {
                ShellOfflineBanner(queue, retrying = false, onRetry = {})
                val queued = rememberQueuedWriteCount(queue)
                if (queued.read) androidx.compose.material3.Text("confirm:${queued.needsSignOutConfirm} count:${queued.count}")
                SignOutQueueNote(queued)
            }
        }
        compose.awaitText("confirm:true count:null")
        assertEquals("the banner strip", 1, compose.countOf(line))
        compose.onNodeWithText("Offline", substring = true).assertDoesNotExist()
        // The sign-out confirm says what a sign-out does to them, in the twin's words.
        assertEquals(
            "Entries waiting to be sent can't be opened on this device right now. Signing out deletes them.",
            com.dossiermd.data.offline.QUEUE_CANNOT_OPEN_SIGN_OUT,
        )
        compose.onNodeWithText(com.dossiermd.data.offline.QUEUE_CANNOT_OPEN_SIGN_OUT).assertExists()
    }

    /** Seal [json] as the person's queue file. */
    private fun sealQueue(json: String) {
        val dir = java.io.File(tmp.root, "user-1").apply { mkdirs() }
        val dataKey = com.dossiermd.data.offline.VaultDataKey(tmp.root) { key }.get()
        java.io.File(dir, "queue.bin").writeBytes(
            com.dossiermd.data.offline.VaultCodec.seal(dataKey, json.toByteArray(), com.dossiermd.data.offline.VaultCodec.aad("user-1", "", "queue")),
        )
    }

    /** Entries this build cannot read are counted, listed and discarded only after a confirmation;
     *  the readable one stays queued. TWIN: iOS UnreadableQueueNoticeTests. */
    @Test fun unreadableEntriesAreCountedListedAndDiscardedOnlyAfterAConfirmation() {
        sealQueue("""{"schema_version":1,"entries":[${com.google.gson.Gson().toJson(entry(1))},{"kind":"dose_log","capturedAtEpochMs":${savedAt}},42]}""")
        val file = java.io.File(tmp.root, "user-1/queue.bin")
        val bytes = file.readBytes()
        val queue = queue()
        compose.renderScreen {
            androidx.compose.foundation.layout.Column {
                ShellOfflineBanner(queue, retrying = false, onRetry = {})
                val queued = rememberQueuedWriteCount(queue)
                if (queued.read) androidx.compose.material3.Text("sign out deletes:${queued.count}")
            }
        }
        compose.awaitText("2 entries waiting to be sent can't be read by this app. They are kept.")
        compose.awaitText("sign out deletes:3")

        compose.onNodeWithText(DISCARD_UNREADABLE).performClick()
        compose.awaitText(discardUnreadableBody(com.dossiermd.data.offline.QueueDamage.ENTRIES))
        compose.onNodeWithText("Dose log · ${fmtInstant(savedAt)}").assertExists()
        compose.onNodeWithText("Entry").assertExists()
        compose.onNodeWithText("Cancel").performClick()
        compose.waitForIdle()
        org.junit.Assert.assertArrayEquals("cancelling changes nothing", bytes, file.readBytes())
        compose.onNodeWithText("2 entries waiting to be sent can't be read by this app. They are kept.").assertExists()

        compose.onNodeWithText(DISCARD_UNREADABLE).performClick()
        compose.onNodeWithText("Discard").performClick()
        compose.awaitText("sign out deletes:1")
        compose.onNodeWithText(DISCARD_UNREADABLE).assertDoesNotExist()
        assertEquals(listOf(entry(1)), runBlocking { queue().snapshot() })
    }

    @Test fun anUnreadableFileIsDiscardedAfterAConfirmation() {
        sealQueue("not json")
        compose.renderScreen { ShellOfflineBanner(queue(), retrying = false, onRetry = {}) }
        compose.awaitText(com.dossiermd.data.offline.QUEUE_CANNOT_OPEN_MESSAGE)
        compose.onNodeWithText(DISCARD_UNREADABLE).performClick()
        compose.awaitText(discardUnreadableBody(com.dossiermd.data.offline.QueueDamage.FILE))
        assertTrue(java.io.File(tmp.root, "user-1/queue.bin").exists())
        compose.onNodeWithText("Discard").performClick()
        compose.waitUntil(5_000) { !java.io.File(tmp.root, "user-1/queue.bin").exists() }
        compose.waitUntil(5_000) { compose.countOf(com.dossiermd.data.offline.QUEUE_CANNOT_OPEN_MESSAGE) == 0 }
    }

    /** Nothing waits, but a dead vault key stops every new entry: the strip says so and offers the way out. */
    @Test fun aDeadVaultKeyWithNothingWaitingIsDiscardedAfterAConfirmation() {
        com.dossiermd.data.offline.VaultDataKey(tmp.root) { SecretKeySpec(ByteArray(32) { 9 }, "AES") }.get()
        val keyFile = java.io.File(tmp.root, "vault.key")
        val queue = queue()
        compose.renderScreen {
            androidx.compose.foundation.layout.Column {
                ShellOfflineBanner(queue, retrying = false, onRetry = {})
                val queued = rememberQueuedWriteCount(queue)
                if (queued.read) androidx.compose.material3.Text("confirm:${queued.needsSignOutConfirm}")
            }
        }
        compose.awaitText(UNREADABLE_COPY)
        compose.awaitText("confirm:false")
        compose.onNodeWithText(DISCARD_UNREADABLE_COPY).performClick()
        compose.awaitText(discardUnreadableBody(com.dossiermd.data.offline.QueueDamage.KEY_ONLY))
        compose.onNodeWithText("Cancel").performClick()
        assertTrue(keyFile.exists())
        compose.onNodeWithText(DISCARD_UNREADABLE_COPY).performClick()
        compose.onNodeWithText("Discard").performClick()
        compose.waitUntil(5_000) { compose.countOf(UNREADABLE_COPY) == 0 }
        assertFalse(keyFile.exists())
    }

    /** A key store that does not answer right now is not damage: the line, and no way to delete. */
    @Test fun aQueueThatMayOpenLaterOffersNoDiscard() {
        runBlocking { queue().enqueue(entry(1)) }
        val unavailable = OfflineQueue(tmp.root, { throw java.security.ProviderException("key store busy") }, "user-1")
        unavailable.dataKey.drop()
        compose.renderScreen { ShellOfflineBanner(unavailable, retrying = false, onRetry = {}) }
        compose.awaitText(com.dossiermd.data.offline.QUEUE_CANNOT_OPEN_MESSAGE)
        compose.onNodeWithText(DISCARD_UNREADABLE).assertDoesNotExist()
    }

    /** Byte-identical with iOS UnreadableQueueNotice.swift. */
    @Test fun theDiscardCopy() {
        assertEquals("Discard unreadable entries", DISCARD_UNREADABLE)
        assertEquals("Discard unreadable entries?", DISCARD_UNREADABLE_TITLE)
        assertEquals("Couldn't discard the unreadable entries. Try again.", DISCARD_UNREADABLE_FAILED)
        assertEquals("1 entry waiting to be sent can't be read by this app. It is kept.", unreadableEntriesLine(1))
        assertEquals("2 entries waiting to be sent can't be read by this app. They are kept.", unreadableEntriesLine(2))
        assertEquals(
            "These entries were waiting to be sent, and DossierMD may never have received them. Discarding deletes them from this device, and they can't be recovered. Entries that can be read stay. Check your saved history before you enter any of them again.",
            discardUnreadableBody(com.dossiermd.data.offline.QueueDamage.ENTRIES),
        )
        assertEquals(
            "The entries on this device were waiting to be sent, and DossierMD may never have received them. Discarding deletes all of them from this device, and they can't be recovered. Check your saved history before you enter any of them again.",
            discardUnreadableBody(com.dossiermd.data.offline.QueueDamage.FILE),
        )
        assertEquals("Entry", unreadableEntryLabel(com.dossiermd.data.offline.UnreadableEntry(null, null)))
    }

    @Test fun onlyRefusedEntriesNeverPromiseToSendThemselves() {
        OfflineState.markOffline(savedAt)
        val queue = queue()
        runBlocking {
            queue.enqueue(entry(1))
            queue.setFailure(entry(1).idempotencyKey, 403)
        }
        compose.renderScreen { ShellOfflineBanner(queue, retrying = false, onRetry = {}) }
        // Nothing will send, so the headline keeps dating the snapshot and names the refusal.
        compose.awaitText("Offline · saved ${fmtInstant(savedAt)} · 1 needs review")
        compose.onNodeWithText("waiting to sync", substring = true).assertDoesNotExist()
        compose.onNodeWithText(reassurance).assertDoesNotExist()
        compose.onNodeWithText(refusedBannerLine(1)).assertExists()
    }

    @Test fun theProjectionFollowsTheQueuesOwnReplayRule() {
        val refused = entry(2).copy(failureStatus = 422)
        assertEquals(QueuedWrites(waiting = 1, needsReview = 1), queuedWrites(listOf(entry(1), refused)))
        assertEquals(QueuedWrites(), queuedWrites(emptyList()))
    }

    /**
     * The banner's Retry went straight to `reloadSession` and never armed
     * [OfflineState.retry] — so, unlike every "Try again" on a failed read, it could not let the
     * next read through the known-offline short-circuit or lift the exit dwell. It arms it the
     * way `ListReadError` does, inside the control, so no call site can forget.
     */
    @Test fun theRetryLetsTheNextReadThroughTheShortCircuit() {
        OfflineState.markOffline(savedAt)
        var taps = 0
        compose.renderScreen { OfflineBanner(onRetry = { taps++ }) }
        compose.onNodeWithText("Retry").performClick()
        assertEquals(1, taps)
        assertTrue("the banner's Retry must arm the known-offline escape", OfflineState.retryArmed)
        assertFalse(OfflineState.shortCircuit)
        assertTrue("arming the escape is not a claim to be online", OfflineState.offline)
    }

    @Test fun nothingRendersWhileOnlineEvenWithQueuedWrites() {
        val queue = queue()
        runBlocking { queue.enqueue(entry(1)) }
        compose.renderScreen { OfflineBanner(queuedCount = rememberQueuedWriteCount(queue).count ?: 0) }
        compose.waitForIdle()
        compose.onNodeWithText("Offline", substring = true).assertDoesNotExist()
    }
}
