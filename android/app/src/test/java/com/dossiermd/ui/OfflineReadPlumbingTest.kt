package com.dossiermd.ui

import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import androidx.compose.foundation.layout.Column
import androidx.compose.material3.Text
import androidx.compose.material3.TextField
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.offline.ConnectivityMonitor
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows.shadowOf
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowNetwork
import org.robolectric.shadows.ShadowLooper
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec

/**
 * Offline READ plumbing.
 *
 * An earlier change made writes survive going offline; these are the four reads-side rules that make the
 * app stop waiting on a network that is not answering, and start showing the snapshot it already
 * holds.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class OfflineReadPlumbingTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi

    @Before fun setup() {
        OfflineState.markOnline()
        ActivePerson.memberId = null
        api = FakeApi()
    }

    @After fun teardown() {
        OfflineState.markOnline()
        ActivePerson.memberId = null
        api.stop()
    }

    // --- The platform tells us the network is gone; we no longer wait to find out --------

    @Test fun aLostNetworkMarksTheAppOfflineWithoutStartingARequest() {
        val app = RuntimeEnvironment.getApplication()
        val shadow = shadowOf(app.getSystemService(ConnectivityManager::class.java))
        // A real repository exists throughout: marking offline must never itself fetch anything.
        api.repository()
        val monitor = ConnectivityMonitor(app)
        monitor.start()
        monitor.start()
        assertEquals("one registration per monitor", 1, shadow.networkCallbacks.size)
        val listener = shadow.networkCallbacks.single()
        val network = ShadowNetwork.newInstance(1)

        listener.onLost(network)
        assertTrue("a lost network must mark the app offline", OfflineState.offline)
        assertTrue("marking offline started requests: ${api.requests}", api.requests.isEmpty())

        // A return is a hint to retry, never proof: markOnline stays owned by the recovery job.
        val validated = NetworkCapabilities()
        shadowOf(validated).addCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
        listener.onCapabilitiesChanged(network, validated)
        assertTrue("only recovery may clear offline mode", OfflineState.offline)

        // Associated but not routing — the hotel/hospital case — is offline too, but only once the
        // grace window has passed: an unvalidated network is also what a hand-off looks like for a
        // second or two, and marking offline there is a false alarm nothing would clear
        // (ConnectivityMonitorTest owns the window's semantics).
        OfflineState.markOnline()
        listener.onCapabilitiesChanged(network, NetworkCapabilities())
        assertFalse("a just-appeared network must not mark the app offline", OfflineState.offline)
        ShadowLooper.idleMainLooper(ConnectivityMonitor.UNVALIDATED_GRACE_MS, TimeUnit.MILLISECONDS)
        assertTrue("an unvalidated network must mark the app offline", OfflineState.offline)

        monitor.stop()
        assertEquals(0, shadow.networkCallbacks.size)
    }

    @Test fun loadGivesUpAtTheReadDeadline() {
        // Before this, `load()` had no deadline at all: ~230 call sites could sit on a network
        // that associates but never routes until OkHttp's own per-read timers fired, twice.
        var state: Result<String>? = null
        compose.renderScreen {
            val produced by load("never-answers") {
                kotlinx.coroutines.delay(OfflinePolicy.READ_DEADLINE_MS * 10)
                "live"
            }
            state = produced
            Text(if (produced == null) "Waiting" else "Settled")
        }
        compose.onNodeWithText("Waiting").assertExists()
        val until = System.nanoTime() + TimeUnit.SECONDS.toNanos(35)
        compose.waitUntil(45_000) {
            // Delay backing differs between the composition dispatcher and the looper; pump both.
            ShadowLooper.idleMainLooper(1_000, TimeUnit.MILLISECONDS)
            state != null || System.nanoTime() > until
        }
        val error = state?.exceptionOrNull()
        assertTrue("load must give up at the deadline, got $state", error is java.io.InterruptedIOException)
        assertTrue(
            "the deadline must read as a transport failure everywhere downstream",
            OfflinePolicy.isTransportFailure(error),
        )
    }

    // --- A return online refreshes every MOUNTED read, scopedRead included --------------

    @Test fun returnOnlineRefreshesAMountedScopedReadWithoutRemountingItsDraft() {
        OfflineState.markOffline(1_234)
        val secondRead = CompletableDeferred<Unit>()
        var reads = 0
        compose.renderScreen {
            val read = scopedRead("same-person", refresh = 0) {
                reads++
                if (reads >= 2) secondRead.await()
                if (OfflineState.offline) "Saved reading" else "Live reading"
            }
            Column {
                read.data?.let { reading ->
                    // The draft belongs to the mounted editor, not to the resource refresh key.
                    var draft by remember { mutableStateOf("") }
                    Text(reading)
                    TextField(draft, { draft = it }, Modifier.testTag("draft"))
                }
                if (read.loading) Text("Refreshing")
            }
        }
        compose.onNodeWithText("Saved reading").assertExists()
        compose.onNodeWithTag("draft").performTextInput("unsaved note")

        compose.runOnIdle { OfflineState.markOnline() }
        // Retained ACROSS the recovery refresh: the saved copy stays on screen while the live read
        // runs behind it, and the editor under it is never torn down.
        compose.awaitText("Refreshing")
        compose.onNodeWithText("Saved reading").assertExists()
        compose.onNodeWithTag("draft").assertTextEquals("unsaved note")

        compose.runOnIdle { secondRead.complete(Unit) }
        compose.awaitText("Live reading")
        compose.onNodeWithTag("draft").assertTextEquals("unsaved note")
        assertEquals("recovery must re-read exactly once", 2, reads)

        // A markOnline that changes nothing must not re-read.
        compose.runOnIdle { OfflineState.markOnline() }
        compose.runOnIdle { assertEquals(2, reads) }
    }

    // --- A successful quick-log tops up the one dataset it invalidated ------------------

    @Test fun aSyncedQuickLogRefreshesItsOwnVaultDatasetPastTheThrottle() {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 5 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val repo = api.signedInRepository(vault)
        val path = "families/$FAMILY_ID/measurements"
        api.onMethod(path, "POST", """{"id":"m1","member_id":"mem-1","metric_type":"weight","value":71.2}""", 201)
        api.on(path, """[{"id":"m1","member_id":"mem-1","metric_type":"weight","value":71.2,"unit":"kg","measured_at":"2026-09-14T08:30:00Z","source":"manual"}]""")

        val body = MeasurementCreate("mem-1", "weight", 71.2, unit = "kg", measured_at = "2026-09-14T08:30:00Z")
        assertEquals(QuickLogOutcome.CAPTURED, runBlocking { repo.logMeasurement(FAMILY_ID, body) })
        assertTrue("the reading just written must land in the snapshot",
            awaitVault(vault, VaultDatasets.MEASUREMENTS) { it.contains("\"id\":\"m1\"") })
        // One dataset, one request — not the whole eleven-dataset sweep.
        assertNull("only the invalidated dataset is refreshed",
            vault.read("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES))

        // And again inside the 5-minute whole-vault throttle: the per-dataset top-up bypasses it,
        // which is the entire point — a reading logged a minute before losing signal must be there.
        api.on(path, """[{"id":"m1","member_id":"mem-1","metric_type":"weight","value":71.2,"unit":"kg","measured_at":"2026-09-14T08:30:00Z","source":"manual"},
            {"id":"m2","member_id":"mem-1","metric_type":"weight","value":70.9,"unit":"kg","measured_at":"2026-09-15T08:30:00Z","source":"manual"}]""")
        assertEquals(QuickLogOutcome.CAPTURED, runBlocking { repo.logMeasurement(FAMILY_ID, body.copy(value = 70.9)) })
        assertTrue("a second write inside the throttle window must still top up its dataset",
            awaitVault(vault, VaultDatasets.MEASUREMENTS) { it.contains("\"id\":\"m2\"") })
    }

    // --- One vocabulary for the offline state -------------------------------------------

    @Test fun theBannerSaysRetryingWhileRecoveryRuns() {
        OfflineState.markOffline(1_234)
        compose.renderScreen { OfflineBanner(queuedCount = 0, retrying = true, onRetry = {}) }
        compose.onNodeWithText("Retrying…").assertExists()
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
    }

    @Test fun theOfflineRouteWallKeepsItsDestinationTitle() {
        OfflineState.markOffline(1_234)
        compose.renderScreen { OfflineUnavailableRoute(title = "Reports", onRetry = {}) }
        compose.onNodeWithText("Reports").assertExists()
        compose.onNodeWithText("You're offline").assertExists()
        compose.onNodeWithText("Try again").assertExists()
        assertEquals("Reports", destinationLabelForRoute(Dest.Reports.route))
    }

    /** The per-dataset refresh is fire-and-forget on an IO scope; poll for its file. */
    private fun awaitVault(vault: OfflineVault, dataset: String, matches: (String) -> Boolean): Boolean {
        val until = System.nanoTime() + TimeUnit.SECONDS.toNanos(10)
        while (System.nanoTime() < until) {
            if (vault.read("user-1", FAMILY_ID, dataset)?.first?.let(matches) == true) return true
            ShadowLooper.idleMainLooper(50, TimeUnit.MILLISECONDS)
            Thread.sleep(25)
        }
        return false
    }
}
