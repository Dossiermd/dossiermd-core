package com.dossiermd.notify

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import com.dossiermd.data.GlucoseReading
import com.dossiermd.data.TokenStore
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import java.time.Instant
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * The pushed-glucose buffer in a process that was left marked offline.
 *
 * `OfflineState` is a process-wide singleton, and only `MainViewModel`'s recovery loop or a UI
 * Retry ever ends an offline episode. Take the screen away — Back at Home finishes the activity and
 * `onCleared` stops recovery, or a headless worker's vaulted read answered from the snapshot and
 * marked offline with no UI there at all — and the flag stays up for as long as the process
 * lives. GlucoDataHandler's once-a-minute broadcast keeps that process alive indefinitely.
 *
 * Every background CGM write went through `repo.api`, which in production is
 * `OfflineFallbackApi(KnownOfflineApi(...))` — and `KnownOfflineApi` answers every call with
 * "DossierMD is offline" while the flag is up, without trying. So each flush failed instantly on a
 * network that was fine, the debounce restarted, and a 1-minute feed rolled the oldest readings out
 * of the 60-reading buffer: silent loss of glucose data for every user who only receives
 * broadcasts. A background writer has its own debounce and its own deadline; it must always make
 * the attempt, exactly as the replay worker and the vault refresher do over `rawApi`.
 *
 * The repository here is wired with a vault, so `repo.api` is the production composition — every
 * other receiver test builds one without, where the wrapper does not exist.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class CgmBroadcastOfflineLatchTest {
    @get:Rule val tmp = TemporaryFolder()
    private val api = FakeApi()

    @Before fun online() = OfflineState.markOnline()

    @After fun close() {
        OfflineState.markOnline()
        api.stop()
        // The DataStore is per PROCESS: a session or a pending buffer left here leaks into every
        // class that runs after this one in the same fork.
        runBlocking {
            val tokens = TokenStore(ApplicationProvider.getApplicationContext<Context>())
            tokens.clearCgm()
            tokens.clear()
        }
    }

    @Test
    fun aProcessLeftOfflineStillDeliversTheBroadcastBuffer() {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        val tokens = repo.tokens
        runBlocking {
            armBroadcast(tokens)
            // Nine readings waiting in a batch opened six minutes ago: the next broadcast is due.
            val opened = System.currentTimeMillis() - 6 * 60_000L
            repeat(9) { i ->
                val at = opened + i * 30_000L
                tokens.appendCgmBroadcastReading(GlucoseReading(Instant.ofEpochMilli(at), 110.0 + i), at)
            }
        }
        // A screen's read went unanswered and marked the app offline — and then the screen went
        // away. Nothing in this process will ever clear the flag again.
        OfflineState.markOffline(null)

        deliverGlucodata(contextWithApp(repo), mgdl = 142, atMillis = System.currentTimeMillis(), what = "a flush")

        assertTrue(
            "a background flush must reach the server even while the app is marked offline " +
                "(requests: ${api.requests})",
            api.requests.contains("POST families/$FAMILY_ID/measurements/batch"),
        )
        val probe = runBlocking {
            tokens.appendCgmBroadcastReading(GlucoseReading(Instant.now(), 120.0), System.currentTimeMillis())
        }
        assertEquals("the delivered buffer is cleared", 1, probe.pending.size)
    }
}
