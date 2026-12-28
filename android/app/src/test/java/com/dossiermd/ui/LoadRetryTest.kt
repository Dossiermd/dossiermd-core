package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.material3.TextField
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.assertTextEquals
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runTest
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper
import java.util.concurrent.TimeUnit

/**
 * A retry the user asked for must visibly re-run, and a read must always be bounded.
 *
 * "Try again" produced no visible change and no new request, Documents
 * hung on a skeleton forever, and a retry issued while the known-offline flag was still set never
 * reached the network. The three of them together are why a transient error read as permanent.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class LoadRetryTest {
    @get:Rule val compose = createComposeRule()

    @After fun cleanup() { OfflineState.markOnline(); OfflineState.nowMs = System::currentTimeMillis }

    // --- the rule itself, without Compose ------------------------------------------------

    @Test fun `an explicit retry clears the retained failure`() {
        val runs = LoadRetryState()
        runs.record(Result.failure<String>(java.io.IOException("boom")))
        assertTrue(runs.isFailed)
        runs.onExplicitRetry()
        assertFalse("the screen must return to a skeleton, not keep the old error", runs.isFailed)
        assertTrue(runs.shouldFlashSkeleton)
    }

    @Test fun `a recovery sweep keeps what is on screen`() {
        val runs = LoadRetryState()
        runs.record(Result.success("data"))
        runs.onRecoverySweep()
        assertFalse(runs.shouldFlashSkeleton)
    }

    @Test fun `only a re-read behind a failure returns to the skeleton`() {
        val runs = LoadRetryState()
        assertFalse("the first run is already showing a skeleton", runs.beginRun("a-query"))
        runs.record(Result.success("data"))
        assertFalse(
            "a return-online sweep re-reads behind the data already on screen",
            runs.beginRun("a-query"),
        )
        assertFalse(
            "a save that refreshes the screen must not blink it back to a skeleton",
            runs.beginRun("a-query-after-a-save"),
        )
        runs.record(Result.failure<String>(java.io.IOException("boom")))
        assertFalse(
            "a sweep is not the user asking, so the error page is not torn down under them",
            runs.beginRun("a-query-after-a-save"),
        )
        assertTrue("the user tapped Try again", runs.beginRun("a-query-after-a-retry"))
    }

    @Test fun `an explicit retry suspends the short-circuit without claiming to be online`() {
        OfflineState.markOffline(1_234)
        val version = OfflineState.recoveryVersion
        OfflineState.retry()
        assertTrue(
            "the reissued calls must reach the network instead of being failed inside the app",
            OfflineState.retryArmed,
        )
        assertTrue(
            "nothing has answered yet — claiming to be online would disarm markOnline's own guard",
            OfflineState.offline,
        )
        assertEquals(
            "nothing has answered yet, so a retry is not a recovery sweep",
            version,
            OfflineState.recoveryVersion,
        )
    }

    @Test fun `a retry followed by a genuine success still sweeps every mounted read`() {
        // The regression this guards: clearing `offline` in retry() disarmed `markOnline`'s own
        // `if (offline)` guard, so the next real success bumped nothing and every OTHER mounted
        // read — plus the SSE re-subscribe in RecoveryStreamEffect — silently stopped sweeping
        // (recovery refreshes mounted reads).
        OfflineState.markOffline(1_234)
        val version = OfflineState.recoveryVersion
        OfflineState.retry()
        OfflineState.markOnline()
        assertEquals("the success after a retry is still a recovery", version + 1, OfflineState.recoveryVersion)
        assertFalse(OfflineState.offline)
        assertFalse(OfflineState.retryArmed)
        assertEquals("a recovery clears the dated snapshot", null, OfflineState.snapshotAt)
    }

    @Test fun `a failed retry puts the short-circuit straight back`() {
        OfflineState.markOffline(1_234)
        OfflineState.retry()
        // The vaulted read fell back to the snapshot: answered, by a failure. Without this the
        // short-circuit would stay suspended and every later read would pay a socket timeout to
        // learn what the vault already knows.
        OfflineState.markOffline(1_234)
        assertFalse(OfflineState.retryArmed)
        assertTrue(OfflineState.offline)
    }

    @Test fun `an unanswered retry expires instead of leaving the short-circuit off`() {
        // Several failure paths reach NEITHER mark, so the explicit clears above cannot be the only
        // bound: `cached(...) ?: throw failure` throws before `markOffline`, an HttpException 5xx
        // is not the IOException the fallback catches, and the recovery loop never marks on a
        // failed attempt. A token left armed is the stall the short-circuit exists to prevent,
        // so it expires on its own after the longest attempt it could have opened.
        var now = 10_000L
        OfflineState.nowMs = { now }
        OfflineState.markOffline(1_234)
        OfflineState.retry()
        assertTrue(OfflineState.retryArmed)
        assertFalse("a retry suspends the short-circuit", OfflineState.shortCircuit)

        now += OfflinePolicy.READ_DEADLINE_MS - 1
        assertTrue("still inside the window the attempt could run for", OfflineState.retryArmed)

        now += 1
        assertFalse("nothing answered: the token must not outlive the attempt", OfflineState.retryArmed)
        assertTrue("and the short-circuit is back on, unasked", OfflineState.shortCircuit)
        assertTrue("expiring is not a recovery", OfflineState.offline)
    }

    @Test fun `a retry on a healthy network changes nothing at all`() {
        OfflineState.markOnline()
        val version = OfflineState.recoveryVersion
        OfflineState.retry()
        assertFalse("an ordinary Try again must not arm the short-circuit bypass", OfflineState.retryArmed)
        assertFalse(OfflineState.offline)
        assertEquals(version, OfflineState.recoveryVersion)
    }

    @Test fun `a retry leaves the recovery backoff loop running`() {
        // MainViewModel's loop stops itself at `if (!OfflineState.offline) return@launch`, and the
        // snapshotFlow that would restart it only fires on `offline == true`. A retry that cleared
        // the flag therefore killed the backoff on its next failed attempt — on a route whose
        // reads are not vaulted, nothing would ever have restarted it.
        OfflineState.markOffline(1_234)
        OfflineState.retry()
        assertTrue("the backoff loop's own stop condition must not fire on a retry", OfflineState.offline)
    }

    @Test fun `a read that never answers settles as a transport failure at the read deadline`() = runTest {
        val settled = boundedRead { awaitCancellation() }
        assertTrue("an unbounded read is a screen that never leaves its skeleton", settled.isFailure)
        val error = settled.exceptionOrNull()
        assertTrue("got $error", error is java.io.InterruptedIOException)
        assertTrue(
            "the deadline must read as a transport failure everywhere downstream",
            OfflinePolicy.isTransportFailure(error),
        )
        assertEquals(
            "the bound is the shared read deadline, not some other number",
            OfflinePolicy.READ_DEADLINE_MS,
            currentTime,
        )
    }

    @Test fun `a read given its own deadline settles at that deadline and says so`() = runTest {
        val settled = boundedRead(deadlineMs = 5_000L) { awaitCancellation() }
        val error = settled.exceptionOrNull()
        assertTrue("got $error", error is java.io.InterruptedIOException)
        assertEquals("the caller's bound, not the screen default", 5_000L, currentTime)
        assertEquals("the message names the bound that fired", "read timed out after 5000 ms", error?.message)
    }

    /**
     * The third class of short-circuit: a read block that tests the state ITSELF, before calling
     * `rawApi`. Neither Retrofit wrapper ever sees those calls, so plumbing `retryArmed` into the
     * wrappers alone left every one of them guaranteed to reproduce the error it was tapped on.
     * `readFamilyRecords` stands for the class (Tree, Condition hubs, More's hereditary summary).
     */
    @Test fun `a read block that gates itself honours the retry too`() = kotlinx.coroutines.runBlocking {
        val api = FakeApi().on("families/$FAMILY_ID/records", "[]")
        try {
            val repo = api.repository()
            OfflineState.markOffline(1_234)
            val refused = runCatching { readFamilyRecords(repo, FAMILY_ID) }.exceptionOrNull()
            assertTrue("gated: refused without trying, got $refused", refused is java.io.IOException)
            assertTrue("a gated read must not touch the network: ${api.requests}", api.requests.isEmpty())

            OfflineState.retry()
            assertEquals(emptyList<com.dossiermd.data.RecordOut>(), readFamilyRecords(repo, FAMILY_ID))
            assertTrue("the retry must actually be attempted", api.requests.isNotEmpty())
            assertTrue("and attempting is not claiming to be online", OfflineState.offline)
        } finally {
            api.stop()
        }
    }

    // --- load() --------------------------------------------------------------------------

    @Test fun `a retry after a failure returns the screen to its skeleton and reads again`() {
        val gates = ArrayDeque<CompletableDeferred<Unit>>()
        var attempts = 0
        val seen = mutableListOf<String>()
        var retry: (() -> Unit)? = null
        compose.renderScreen {
            var refresh by remember { mutableIntStateOf(0) }
            retry = { refresh++ }
            val data by load(refresh) {
                val gate = CompletableDeferred<Unit>()
                synchronized(gates) { gates.addLast(gate) }
                attempts++
                gate.await()
                throw java.io.IOException("DossierMD is offline")
            }
            val label = when {
                data == null -> "skeleton"
                data?.isFailure == true -> "failed"
                else -> "loaded"
            }
            SideEffect { if (seen.lastOrNull() != label) seen += label }
            Text(label)
        }
        compose.onNodeWithText("skeleton").assertExists()
        compose.runOnIdle { assertEquals(1, attempts) }
        compose.runOnIdle { synchronized(gates) { gates.removeFirst() }.complete(Unit) }
        compose.awaitText("failed")

        // The user taps "Try again".
        compose.runOnIdle { retry!!() }
        compose.awaitText("skeleton")
        compose.runOnIdle { assertEquals("a retry must issue a new request", 2, attempts) }
        assertEquals(listOf("skeleton", "failed", "skeleton"), seen)
    }

    @Test fun `a changed key exposes activity without replacing a retained success`() {
        val held = CompletableDeferred<Unit>()
        var retry: (() -> Unit)? = null
        var attempts = 0
        compose.renderScreen {
            var refresh by remember { mutableIntStateOf(0) }
            val inFlight = remember { mutableStateOf(false) }
            retry = { refresh++ }
            val data by load(refresh, inFlight = inFlight) {
                attempts++
                if (attempts > 1) held.await()
                "retained success"
            }
            Column {
                Text(data?.getOrNull() ?: "skeleton")
                Text(if (inFlight.value) "checking" else "settled")
            }
        }
        compose.awaitText("settled")
        try {
            compose.runOnIdle { retry!!() }
            compose.awaitText("checking")
            compose.onNodeWithText("retained success").assertExists()
            compose.onNodeWithText("skeleton").assertDoesNotExist()
            assertEquals(2, attempts)
            held.complete(Unit)
            compose.awaitText("settled")
        } finally {
            held.complete(Unit)
        }
    }

    @Test fun `the sweep after a retry reaches a read the user did not tap`() {
        // The whole point: one screen's "Try again" must not cost every OTHER mounted
        // read its recovery sweep. Two reads are mounted; only one is retried.
        OfflineState.markOffline(1_234)
        var tappedReads = 0
        var otherReads = 0
        var tapRetry: (() -> Unit)? = null
        compose.renderScreen {
            var refresh by remember { mutableIntStateOf(0) }
            // Exactly what ListReadError's "Try again" now does.
            tapRetry = { OfflineState.retry(); refresh++ }
            val tapped by load(refresh) { tappedReads++; "tapped" }
            val other by load("a-section-the-user-did-not-tap") { otherReads++; "other" }
            Column {
                Text(tapped?.getOrNull() ?: "…")
                Text(other?.getOrNull() ?: "…", Modifier.testTag("other"))
            }
        }
        compose.runOnIdle { assertEquals(1, tappedReads); assertEquals(1, otherReads) }
        compose.runOnIdle { tapRetry!!() }
        compose.runOnIdle {
            assertEquals("the tapped read re-runs", 2, tappedReads)
            assertEquals("the one the user did not tap does not, yet", 1, otherReads)
        }
        // The reissued call reached the network and answered: an ordinary recovery.
        compose.runOnIdle { OfflineState.markOnline() }
        compose.runOnIdle {
            assertEquals("the sweep must reach the read the user did not tap", 2, otherReads)
        }
    }

    @Test fun `a refresh behind a good answer keeps it on screen`() {
        // The narrowing that keeps a save's in-place receipt — and the content it sits in — on
        // screen: a refresh key moved by a successful write is not a user asking to read again.
        val gate = CompletableDeferred<Unit>()
        var reads = 0
        var refreshBump: (() -> Unit)? = null
        val seen = mutableListOf<String>()
        compose.renderScreen {
            var refresh by remember { mutableIntStateOf(0) }
            refreshBump = { refresh++ }
            val data by load(refresh) {
                reads++
                if (reads >= 2) gate.await()
                "Saved reading"
            }
            val label = if (data == null) "skeleton" else "Saved reading"
            SideEffect { if (seen.lastOrNull() != label) seen += label }
            Text(label)
        }
        compose.awaitText("Saved reading")
        compose.runOnIdle { refreshBump!!() }
        compose.runOnIdle { assertEquals(2, reads) }
        compose.onNodeWithText("Saved reading").assertExists()
        compose.runOnIdle { gate.complete(Unit) }
        compose.waitForIdle()
        assertEquals(listOf("skeleton", "Saved reading"), seen)
    }

    @Test fun `a recovery sweep keeps the last good value instead of flashing a skeleton`() {
        OfflineState.markOffline(1_234)
        val secondRead = CompletableDeferred<Unit>()
        var reads = 0
        compose.renderScreen {
            val data by load("same-person") {
                reads++
                if (reads >= 2) secondRead.await()
                if (OfflineState.offline) "Saved reading" else "Live reading"
            }
            Column {
                data?.getOrNull()?.let { reading ->
                    // The draft belongs to the mounted editor, not to the resource refresh key.
                    var draft by remember { mutableStateOf("") }
                    Text(reading)
                    TextField(draft, { draft = it }, Modifier.testTag("draft"))
                }
                if (data == null) Text("skeleton")
            }
        }
        compose.onNodeWithText("Saved reading").assertExists()
        compose.onNodeWithTag("draft").performTextInput("unsaved note")

        compose.runOnIdle { OfflineState.markOnline() }
        // The saved copy stays on screen while the live read runs behind it: a sweep is not a
        // retry, and the editor under it is never torn down.
        compose.runOnIdle { assertEquals(2, reads) }
        compose.onNodeWithText("Saved reading").assertExists()
        compose.onNodeWithTag("draft").assertTextEquals("unsaved note")

        compose.runOnIdle { secondRead.complete(Unit) }
        compose.awaitText("Live reading")
        compose.onNodeWithTag("draft").assertTextEquals("unsaved note")
    }

    // --- Documents' own read -------------------------------------------------------------

    @Test fun documentSliceGivesUpAtTheReadDeadline() {
        // Documents re-implemented `load()` WITHOUT the read deadline, so a network that
        // associates but never routes held the library on a skeleton indefinitely instead of
        // failing honestly and offering the retry.
        var settled: Result<String>? = null
        compose.renderScreen {
            val slice = documentSlice(identity = "library", refresh = 0) {
                kotlinx.coroutines.delay(OfflinePolicy.READ_DEADLINE_MS * 10)
                "live"
            }
            settled = slice.settled
            Text(if (slice.settled == null) "Waiting" else "Settled")
        }
        compose.onNodeWithText("Waiting").assertExists()
        val until = System.nanoTime() + TimeUnit.SECONDS.toNanos(35)
        compose.waitUntil(45_000) {
            // Delay backing differs between the composition dispatcher and the looper; pump both.
            ShadowLooper.idleMainLooper(1_000, TimeUnit.MILLISECONDS)
            settled != null || System.nanoTime() > until
        }
        val error = settled?.exceptionOrNull()
        assertTrue("Documents must give up at the deadline, got $settled", error is java.io.InterruptedIOException)
    }

    @Test fun aSweepKeepsTheLibraryThroughAFailureButNotARefusal() {
        var answer: () -> String = { "Library" }
        compose.renderScreen {
            val slice = documentSlice(identity = "library", refresh = 0) { answer() }
            Text(slice.settled?.fold({ it }, { "Refused" }) ?: "Waiting")
        }
        compose.awaitText("Library")
        var reads = 0
        answer = { reads++; throw java.io.IOException("reset") }
        compose.runOnIdle { OfflineState.refreshReads() }
        compose.waitForIdle()
        assertEquals(1, reads)
        compose.onNodeWithText("Library").assertExists()
        answer = {
            throw retrofit2.HttpException(retrofit2.Response.error<Any>(403, "{}".toResponseBody("application/json".toMediaType())))
        }
        compose.runOnIdle { OfflineState.refreshReads() }
        compose.awaitText("Refused")
    }
}
