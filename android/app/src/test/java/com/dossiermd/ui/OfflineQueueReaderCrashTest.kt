package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultCodec
import com.google.gson.Gson
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean
import javax.crypto.SecretKey
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Regression coverage for the 2026-09-28 offline-cold-start hardening: [OfflineQueue.ensureLoaded]
 * deliberately THROWS on a non-authentication cipher error (a transient StrongBox failure over an
 * unsent v1 `queue.bin`) instead of reading the queue as empty, so an unsent write is never sealed
 * over. Four Compose readers called `size()`/`snapshot()` with no guard, so that throw crashed the
 * composition. [readQueueOrKeep] (ui/OfflineState.kt) is the shared fix; these tests pin its
 * contract directly and through two of its real callers, [rememberQueuedWriteCount] and
 * [rememberQueuedWrites] — `SupplementsScreen`'s per-regimen counts and `EntryFeedState.kt`'s
 * `rememberPendingWrites` share the identical helper and call shape (see
 * `ChangeEmailSessionTest.aQueueLoadThatThrowsShowsTheCautiousWarningInstead` for an end-to-end
 * check through a real screen).
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class OfflineQueueReaderCrashTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private fun entry(n: Int) = OfflineQueue.PendingWrite(
        idempotencyKey = "key-$n-cccccccc",
        kind = "measurement",
        familyId = FAMILY_ID,
        pathSuffix = "measurements",
        bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":$n}""",
        capturedAtEpochMs = 1_000L + n,
    )

    /** Seals a pre-F1 v1 `queue.bin` directly (bypassing [OfflineQueue], which only ever writes v2)
     *  so the NEXT load has something to fail on — an empty/absent file never throws. */
    private fun sealLegacyQueueBin(userId: String, key: SecretKey, entries: List<OfflineQueue.PendingWrite>) {
        val file = File(File(tmp.root, userId), "queue.bin")
        file.parentFile?.mkdirs()
        file.writeBytes(
            VaultCodec.sealWith(
                VaultCodec.KEYSTORE_VERSION,
                key,
                Gson().toJson(entries).toByteArray(Charsets.UTF_8),
                VaultCodec.aad(userId, "", "queue"),
            ),
        )
    }

    // ---- readQueueOrKeep (the shared helper) ----------------------------------------------

    @Test fun aNullQueueAnswersTheDefaultNotTheCurrentValue() = runBlocking {
        // No vault wired is a KNOWN state ("nothing to lose"), not a failed read — must not be
        // confused with a throw, which keeps `current` instead.
        assertEquals(0, readQueueOrKeep<Int>(null, current = 7, default = 0) { it.size() })
    }

    @Test fun aThrowingLoadKeepsCurrentInsteadOfCrashingOrFallingBackToDefault() = runBlocking {
        val realKey = SecretKeySpec(ByteArray(32) { 7 }, "AES")
        sealLegacyQueueBin("user-1", realKey, listOf(entry(1)))
        // A 7-byte AES key makes `Cipher.init` throw InvalidKeyException — a cipher error, not an
        // auth failure (see OfflineVaultEnvelopeTest.aNonAuthCipherErrorOnAV1QueueThrowsAndLosesNoEntry).
        val poisoned = OfflineQueue(tmp.root, { SecretKeySpec(ByteArray(7), "AES") }, "user-1")
        val result = readQueueOrKeep(poisoned, current = 5, default = 0) { it.size() }
        assertEquals("a throw must keep the last known value, not 0 and not crash", 5, result)
    }

    @Test fun aSuccessfulLoadReturnsTheFreshValue() = runBlocking {
        val key = SecretKeySpec(ByteArray(32) { 7 }, "AES")
        val queue = OfflineQueue(tmp.root, { key }, "user-1")
        queue.enqueue(entry(1))
        queue.enqueue(entry(2))
        assertEquals(2, readQueueOrKeep(queue, current = 0, default = 0) { it.size() })
    }

    @Test fun aCancellationIsNeverSwallowed() {
        val queue = OfflineQueue(tmp.root, { SecretKeySpec(ByteArray(32) { 7 }, "AES") }, "user-1")
        val thrown = runCatching {
            runBlocking { readQueueOrKeep<Int>(queue, current = 0, default = 0) { throw CancellationException("stop") } }
        }.exceptionOrNull()
        assertTrue("a cancellation must propagate, never read as a failed load", thrown is CancellationException)
    }

    // ---- rememberQueuedWriteCount: the sign-out warnings' one source of truth -------------

    @Test fun rememberQueuedWriteCountSurvivesAThrowingLoadAsUnknownNotZero() {
        val realKey = SecretKeySpec(ByteArray(32) { 7 }, "AES")
        val broken = AtomicBoolean(true)
        sealLegacyQueueBin("user-1", realKey, listOf(entry(1)))
        val vault = OfflineVault(tmp.root) { if (broken.get()) SecretKeySpec(ByteArray(7), "AES") else realKey }
        vault.setActiveScope("user-1", FAMILY_ID)
        val queue = vault.queue("user-1")

        compose.setContent { val q = rememberQueuedWriteCount(queue); Text("read:${q.read} count:${q.count}") }
        // Never crashed getting here, and never read the unreadable queue as "nothing queued"
        // (polling, not waitForIdle: the load hops to a real Dispatchers.IO thread).
        compose.waitUntil(5_000) { compose.countOf("read:true count:null") > 0 }
        compose.onNodeWithText("count:0").assertDoesNotExist()

        // The key recovers and something else drives a real load (an enqueue) — the queue was
        // never marked `loaded`, so this is a genuine re-read, not a cached miss. The count
        // catches up on the next revision tick.
        broken.set(false)
        runBlocking { queue.enqueue(entry(2)) }
        compose.waitUntil(5_000) { compose.countOf("count:2") > 0 }
    }

    /** "Not read yet" and "can't tell" shared one null, so a sign-out
     *  dialog opened before an EMPTY queue's first read landed warned that entries "may not have
     *  been sent yet". Unread is its own state: the note says it is checking (not a warning), a
     *  sign-out still confirms, and the empty queue then settles as a known 0 with no warning. */
    @Test fun anUnreadQueueSaysCheckingNotTheUnknownWarningAndSettlesToAKnownZero() {
        assertTrue(QueuedWriteCount(read = false, count = null).needsSignOutConfirm)
        assertTrue(QueuedWriteCount(read = true, count = null).needsSignOutConfirm)
        assertTrue(QueuedWriteCount(read = true, count = 2).needsSignOutConfirm)
        assertFalse(QueuedWriteCount(read = true, count = 0).needsSignOutConfirm)

        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val queue = vault.queue("user-1")
        val unread = androidx.compose.runtime.mutableStateOf(true)
        compose.setContent {
            val live = rememberQueuedWriteCount(queue)
            Column {
                SignOutQueueNote(if (unread.value) QueuedWriteCount(read = false, count = null) else live)
                Text("read:${live.read} count:${live.count}")
            }
        }
        compose.onNodeWithText(SIGN_OUT_QUEUE_CHECKING).assertExists()
        compose.onNodeWithText(unsentEntriesWarning(null)!!).assertDoesNotExist()

        compose.waitUntil(5_000) { compose.countOf("read:true count:0") > 0 }
        unread.value = false
        compose.waitForIdle()
        compose.onNodeWithText(SIGN_OUT_QUEUE_CHECKING).assertDoesNotExist()
        compose.onNodeWithText(unsentEntriesWarning(null)!!).assertDoesNotExist()
    }

    @Test fun rememberQueuedWriteCountReadsANeverWiredVaultAsZeroNotUnknown() {
        compose.setContent { Text("count:${rememberQueuedWriteCount(null).count}") }
        compose.awaitText("count:0")
    }

    // ---- rememberQueuedWrites: the offline banner's split --------------------------------

    @Test fun rememberQueuedWritesSurvivesAThrowingLoadWithoutCrashing() {
        val realKey = SecretKeySpec(ByteArray(32) { 7 }, "AES")
        sealLegacyQueueBin("user-1", realKey, listOf(entry(1)))
        val poisoned = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(7), "AES") }
        poisoned.setActiveScope("user-1", FAMILY_ID)
        val queue = poisoned.queue("user-1")

        compose.setContent {
            val writes = rememberQueuedWrites(queue)
            Text("waiting:${writes.waiting} review:${writes.needsReview}")
        }
        // The default split (nothing known yet) — the important thing is this line is reached
        // at all, i.e. the throw never escaped the composition.
        compose.awaitText("waiting:0 review:0")
    }

    // ---- rememberPendingWrites (EntryFeedState.kt): the entry feed's queued rows ----------

    @Test fun rememberPendingWritesSurvivesAThrowingLoadWithoutCrashing() {
        val realKey = SecretKeySpec(ByteArray(32) { 7 }, "AES")
        val broken = AtomicBoolean(true)
        sealLegacyQueueBin("user-1", realKey, listOf(entry(1)))
        val vault = OfflineVault(tmp.root) { if (broken.get()) SecretKeySpec(ByteArray(7), "AES") else realKey }
        vault.setActiveScope("user-1", FAMILY_ID)
        val api = FakeApi()
        val repo = api.repository(vault)

        compose.setContent {
            val pending = rememberPendingWrites(repo, FAMILY_ID, "user-1")
            Text("pending:${pending.size}")
        }
        compose.awaitText("pending:0") // never crashed; kept the (empty) initial default

        broken.set(false)
        runBlocking { requireNotNull(repo.offlineQueue()).enqueue(entry(2)) }
        // The reopened legacy entry(1) plus the new entry(2): the throw lost nothing durable.
        compose.waitUntil(5_000) { compose.countOf("pending:2") > 0 }
        api.stop()
    }
}
