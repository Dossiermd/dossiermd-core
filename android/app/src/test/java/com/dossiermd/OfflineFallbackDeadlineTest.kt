package com.dossiermd

import com.dossiermd.data.ApiService
import com.dossiermd.data.MemberDto
import com.dossiermd.data.offline.OfflineFallbackApi
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.OFFLINE_WRITE_MESSAGE
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.boundedRead
import com.dossiermd.ui.friendlyWriteError
import java.lang.reflect.Proxy
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.runTest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * The vault must win the deadline race with the screen that is waiting on it.
 *
 * `OfflineFallbackApi.fallback` bounds its network attempt so that a read which never answers
 * falls back to the encrypted snapshot and marks the app offline. That inner bound used to be the
 * SAME constant every screen call site wraps around it ([OfflinePolicy.READ_DEADLINE_MS]) — and the
 * screen's timer starts strictly earlier, so the screen's timeout always fired first, cancelled the
 * fallback mid-attempt, and the `catch (e: IOException)` at `OfflineFallbackApi:103` never saw it
 * (a `CancellationException` is not an `IOException`).
 *
 * The consequence was the exact condition the vault was built for: on a network that associates but
 * never routes, a complete snapshot sat on disk unread, `markOffline` never ran, so nothing
 * short-circuited and every subsequent read paid the full deadline again.
 *
 * Twin: `ios/DossierMD/Data/Offline/OfflinePolicy.swift` — the ordering invariant is the twin, not
 * just the numbers.
 */
class OfflineFallbackDeadlineTest {
    @get:Rule val tmp = TemporaryFolder()
    private val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    private val vault by lazy { OfflineVault(tmp.root) { key } }

    // The flag is process-wide. A class that left it set would send the stall below straight down the
    // short-circuit branch, and the deadline race this class pins would never be run.
    @Before fun startOnline() = OfflineState.markOnline()
    @After fun online() = OfflineState.markOnline()

    /**
     * The "associates but never routes" network: the call is accepted and never answered.
     *
     * The stall must be CANCELLABLE, as Retrofit's suspend adapter is (`suspendCancellableCoroutine`
     * → `Call.cancel()`). A raw `COROUTINE_SUSPENDED` from a proxy is not: no timeout can ever
     * resume it, so `withTimeout` waits for it for ever and the test hangs instead of failing.
     * Every other endpoint throws, so an unexpected call fails loudly rather than stalling too.
     */
    private fun stalledApi(): ApiService {
        val unexpected = Proxy.newProxyInstance(
            ApiService::class.java.classLoader,
            arrayOf(ApiService::class.java),
        ) { _, method, _ -> throw UnsupportedOperationException("unexpected call: ${method.name}") } as ApiService
        return object : ApiService by unexpected {
            override suspend fun members(familyId: String): List<MemberDto> = awaitCancellation()
        }
    }

    @Test
    fun `the vault attempt is strictly shorter than every screen read deadline`() {
        // Strictly less, not less-or-equal: the screen's timer starts first, so a tie loses.
        assertTrue(OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS < OfflinePolicy.READ_DEADLINE_MS)
        // MeasurementsRead.kt's 18 s is NOT an outer bound round this fallback: it reads `rawApi`
        // and runs its own cache fallback, so it is itself an inner bound, nested inside
        // scopedRead's READ_DEADLINE_MS. That ordering is pinned by MeasurementsReadDeadlineTest.
    }

    /**
     * REAL time on purpose (~[OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS] of wall clock). The snapshot
     * read hops to `Dispatchers.IO`, and under `runTest` the virtual clock treats the test as idle
     * while that real thread works — so it jumps straight to the outer deadline and the screen's
     * timer "wins" a race it would lose by seconds on a device. That false failure is exactly the
     * shape of the bug, so this test must not be able to produce it.
     */
    @Test
    fun `a stalled read answers from the snapshot and marks the app offline`() = runBlocking {
        vault.setActiveScope("u", "f")
        vault.write("u", "f", VaultDatasets.MEMBERS, """[{"id":"m1","display_name":"Saved person","is_self":true}]""")
        val api = OfflineFallbackApi(stalledApi(), vault)

        val result = boundedRead { api.members("f") }

        // Before the fix this was Result.failure(InterruptedIOException) and `offline` stayed false.
        assertEquals(listOf("m1"), result.getOrThrow().map { it.id })
        assertTrue("a stalled read must latch offline mode", OfflineState.offline)
    }

    /**
     * With no snapshot to answer from, the fallback's own deadline is the failure the screen is
     * handed — and it has to read as what it is. It used to be a plain `IOException("read timed
     * out …")`, which `OfflinePolicy.isTransportFailure` does not recognise, so `friendlyWriteError`
     * showed the user the raw "read timed out after 12000 ms" instead of "you're offline".
     *
     * Virtual time is safe here, unlike above: there is no outer timer to race, and with nothing
     * ever saved the snapshot lookup returns before it would hop to `Dispatchers.IO`.
     */
    @Test
    fun `a stalled read with no snapshot still reads as could not reach DossierMD`() = runTest {
        val api = OfflineFallbackApi(stalledApi(), vault)

        val error = runCatching { api.members("f") }.exceptionOrNull()

        assertTrue("got $error", OfflinePolicy.isTransportFailure(error))
        assertEquals(OFFLINE_WRITE_MESSAGE, friendlyWriteError(error!!, "Couldn't load this."))
    }
}
