package com.dossiermd.ui

import com.dossiermd.data.ApiService
import com.dossiermd.data.MeasurementDailyOut
import com.dossiermd.data.MeasurementDailyResponse
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MetricRangeOut
import com.dossiermd.data.RollupCoverage
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import java.time.LocalDate
import java.util.concurrent.atomic.AtomicBoolean
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * The Measurements screen's own cache fallback must win the race with the `scopedRead` wrapped
 * around it — the Measurements twin of `OfflineFallbackDeadlineTest`.
 *
 * `readMeasurements` does not go through `OfflineFallbackApi`: it reads `rawApi` and falls back to
 * `cachedMeasurements` itself when its own network attempt times out. That attempt is therefore an
 * INNER bound, and `scopedRead` (MeasurementsScreen) installs its [OfflinePolicy.READ_DEADLINE_MS]
 * timer first. At a tie the screen's timer fires first and cancels the cache read before it starts,
 * so a CGM user on a network that never answers gets a failed read with 90 days of saved readings
 * on disk.
 *
 * The GAP matters as much as the order. The cache answer has to read, decrypt and parse the
 * largest dataset in the vault inside what the outer bound leaves — behind other readers on the
 * vault's monitor, and on StrongBox in slow secure-element chunks. The attempt used to stop at 18 s,
 * leaving 2 s for that; it is [OfflinePolicy.VAULT_ATTEMPT_DEADLINE_MS] now, the budget every other
 * vaulted read gets.
 *
 * REAL time on purpose, for the reason `OfflineFallbackDeadlineTest` gives: the cache read hops to
 * `Dispatchers.IO`, and a virtual clock would jump to the outer deadline while it runs.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementsReadDeadlineTest {
    @get:Rule val temp = TemporaryFolder()
    private val api = FakeApi()
    private val account = "user-1"
    private val saved = """[{"id":"cached-weight","member_id":"mem-1","metric_type":"weight","unit":"kg","value":71.2,"source":"manual","measured_at":"2026-09-08T08:00:00Z"}]"""

    // The flag is process-wide: a class that left it set would short-circuit past the race below.
    @Before fun open() = OfflineState.markOnline()

    @After fun close() {
        api.stop()
        OfflineState.markOnline()
    }

    private val query = MeasurementsQuery(
        account, FAMILY_ID, "mem-1", "2026-06-10T00:00:00Z", "2026-09-09T00:00:00Z", "2026-06-10T00:00:00Z",
        LocalDate.of(2026, 6, 10), LocalDate.of(2026, 9, 8), Grain.RAW, "weight",
    )

    /** A repository whose vault holds [saved] and whose network accepts and never answers. */
    private fun stalledRepository(vault: OfflineVault): com.dossiermd.data.DossierMDRepository {
        vault.setActiveScope(account, FAMILY_ID)
        vault.write(account, FAMILY_ID, VaultDatasets.MEASUREMENTS, saved)
        val repo = api.repository(vault)
        val delegate = repo.rawApi
        // The "associates but never routes" network. Cancellable, as Retrofit's suspend adapter is.
        repo.rebindApi(object : ApiService by delegate {
            override suspend fun measurements(
                familyId: String, memberId: String?, metricType: String?, start: String?, end: String?,
                limit: Int?, offset: Int?, maxPoints: Int?, customMetric: String?, tz: String,
            ): List<MeasurementOut> = awaitCancellation()

            override suspend fun metricRanges(familyId: String, memberId: String?): List<MetricRangeOut> =
                awaitCancellation()
        })
        return repo
    }

    @Test fun aStalledReadAnswersFromTheCacheInsideTheScreensOwnDeadline() = runBlocking {
        val repo = stalledRepository(OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") })

        // Exactly the bound scopedRead puts round this read (ui/ScopedReadState.kt).
        val snapshot = withTimeout(OfflinePolicy.READ_DEADLINE_MS) { readMeasurements(repo, query) }

        assertNotNull("the saved copy must answer, not a timeout", snapshot.cachedAt)
        assertEquals(listOf("cached-weight"), snapshot.readings.map { it.id })
        // As OfflineFallbackApi does: without it the app never enters offline mode, and every later
        // open of this screen waits out the whole attempt again.
        assertTrue("a stalled read answered from the cache must mark the app offline", OfflineState.offline)
    }

    @Test fun aSlowDecryptStillFitsInsideTheScreensDeadline() = runBlocking {
        // The first read after an unlock (`forgetOpened` emptied the plaintext cache) of the largest
        // dataset, on a secure element that takes seconds over it.
        val slow = AtomicBoolean(false)
        val repo = stalledRepository(OfflineVault(temp.root) {
            if (slow.get()) Thread.sleep(SLOW_DECRYPT_MS)
            SecretKeySpec(ByteArray(32) { 7 }, "AES")
        })
        slow.set(true)

        val snapshot = withTimeout(OfflinePolicy.READ_DEADLINE_MS) { readMeasurements(repo, query) }

        assertNotNull("a slow decrypt lost the race to the screen's deadline", snapshot.cachedAt)
        assertEquals(listOf("cached-weight"), snapshot.readings.map { it.id })
    }

    /**
     * Sparse-to-raw promotion on this read: a bucketed window of three readings is re-read raw AFTER the
     * bucket read, inside the vault attempt's deadline. A promotion read that never answers must
     * keep the buckets — it used to run into that deadline, which reads as "could not reach
     * DossierMD": the saved copy answered and the whole app was marked offline over an optional
     * read. REAL time, like the cases above (≈11 s).
     */
    @Test fun aStalledPromotionKeepsTheBucketsAndNeverMarksTheAppOffline() = runBlocking {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope(account, FAMILY_ID)
        vault.write(account, FAMILY_ID, VaultDatasets.MEASUREMENTS, saved)
        val repo = api.repository(vault)
        val delegate = repo.rawApi
        val reading = MeasurementOut("w-1", "mem-1", "weight", "kg", "2026-09-01T08:00:00Z", 71.0, source = "manual")
        val promotionAsked = AtomicBoolean(false)
        repo.rebindApi(object : ApiService by delegate {
            override suspend fun measurements(
                familyId: String, memberId: String?, metricType: String?, start: String?, end: String?,
                limit: Int?, offset: Int?, maxPoints: Int?, customMetric: String?, tz: String,
            ): List<MeasurementOut> {
                // The promotion: this series, raw, capped at RAW_PROMOTE_MAX_READINGS. It never answers.
                if (metricType != null && maxPoints == RAW_PROMOTE_MAX_READINGS) {
                    promotionAsked.set(true)
                    awaitCancellation()
                }
                return listOf(reading)
            }

            override suspend fun metricRanges(familyId: String, memberId: String?): List<MetricRangeOut> = emptyList()

            override suspend fun measurementsDaily(
                familyId: String, memberId: String?, metricType: String?, customMetric: String?,
                grain: String?, start: String?, end: String?, limit: Int?,
            ): MeasurementDailyResponse = MeasurementDailyResponse(
                RollupCoverage(complete = true),
                listOf(MeasurementDailyOut("mem-1", "weight", day = "2026-09-01", grain = "hour", hour = 8,
                    count = 3, mean = 71.0, total = 213.0, unit = "kg")),
            )
        })
        val window = query.copy(grain = Grain.HOUR)

        val snapshot = withTimeout(OfflinePolicy.READ_DEADLINE_MS) { readMeasurements(repo, window) }

        assertTrue("three readings in the window must be offered for promotion", promotionAsked.get())
        assertNull("a stalled optional read must not answer from the saved copy", snapshot.cachedAt)
        assertNull("the stalled promotion yields no raw series", snapshot.promoted)
        assertEquals(listOf(3), snapshot.rollup.getOrNull()?.days?.map { it.count })
        assertFalse("an optional read's expiry must never mark the app offline", OfflineState.offline)
    }

    private companion object {
        // Well inside the 8 s the vault attempt leaves, and more than the 2 s the old 18 s attempt did.
        const val SLOW_DECRYPT_MS = 3_000L
    }
}
