package com.dossiermd.ui

import com.dossiermd.data.ApiService
import com.dossiermd.data.RecordOut
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.VaultSync
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * One stalled dataset fetch must not hold the vault sweep (the bounding half).
 *
 * The sweep is single-flight, and every `refreshVaultSoon` is dropped while it runs. A dataset
 * fetch was bounded only by OkHttp's 10 s inactivity timer, so a response that kept trickling in
 * (or a stack that never fired a timer at all) held the sweep for as long as it lasted: the
 * snapshot stayed stale and every refresh request in the meantime was thrown away. Each fetch now
 * has a stall backstop; expiry is a per-dataset failure like any other — that file keeps its
 * previous copy and the sweep moves on to the next dataset.
 *
 * Real time, with the backstop shortened through the test seam: the stalled fetch never answers,
 * so only the bound can end it. Same Robolectric setup as [VaultSyncDatasetsTest].
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class VaultSweepFetchBoundTest {
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private val previous = """[{"id":"kept","member_id":"m1","record_type":"condition","title":"Asthma"}]"""

    @Before fun setup() {
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.RECORDS, previous)
        api = FakeApi().on("families/$FAMILY_ID/supplements", """[{"id":"sup-1","member_id":"m1","name":"Iron"}]""")
    }

    @After fun teardown() {
        VaultSync.fetchDeadlineMs = OfflinePolicy.LONG_REQUEST_DEADLINE_MS
        api.stop()
    }

    /** A records read that never answers — and, unlike a MockWebServer body delay, is not rescued
     *  by the socket's own read timeout, which a trickling link never trips. */
    private fun stalledRecords(): ApiService {
        val live = api.service()
        return object : ApiService by live {
            override suspend fun records(familyId: String, memberId: String?, limit: Int?, offset: Int?): List<RecordOut> =
                awaitCancellation()
        }
    }

    @Test fun aStalledDatasetFailsAloneAndTheSweepGoesOn() {
        VaultSync.fetchDeadlineMs = 200
        val written = runBlocking { withTimeout(10_000) { VaultSync.refresh(stalledRecords(), vault, testSession()) } }

        assertTrue("the sweep must finish and write the datasets that answered", written > 0)
        assertEquals(
            "a fetch that ran out of time keeps the previous copy",
            previous,
            vault.read("user-1", FAMILY_ID, VaultDatasets.RECORDS)?.first,
        )
        assertNotNull(
            "the dataset fetched after the stalled one is still refreshed",
            vault.read("user-1", FAMILY_ID, VaultDatasets.SUPPLEMENTS),
        )
    }

    @Test fun aStalledSingleDatasetTopUpEndsAndLeavesItsFile() {
        VaultSync.fetchDeadlineMs = 200
        runBlocking {
            withTimeout(10_000) {
                VaultSync.refreshDataset(stalledRecords(), vault, "user-1", FAMILY_ID, VaultDatasets.RECORDS)
            }
        }
        assertEquals(previous, vault.read("user-1", FAMILY_ID, VaultDatasets.RECORDS)?.first)
    }

    /** A stall backstop, not a latency target: a large measurements dataset on a slow link that
     *  keeps moving must still finish. */
    @Test fun theBackstopIsTheLongRequestDeadline() {
        assertEquals(OfflinePolicy.LONG_REQUEST_DEADLINE_MS, VaultSync.fetchDeadlineMs)
    }
}
