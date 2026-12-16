package com.dossiermd.widget

import com.dossiermd.data.MetricRangeUpsert
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.data.offline.VaultSync
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.SessionHarnessCleanupRule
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
import org.robolectric.annotation.Config
import javax.crypto.spec.SecretKeySpec

/**
 * The widget's saved policy status (status, band, target, summary delta) retires
 * on the same changes that retire the saved summaries it came from — a target write or delete, a
 * measurement/record/roster refresh and a replay drain — while its facts stay.
 * TWIN: iOS DossierMDTests/WidgetPolicyRetirementTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class WidgetPolicyRetirementTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi

    private val labelled = VitalSnap(
        key = "blood_pressure", label = "BLOOD PRESSURE", value = "142/88", unit = "mmHg", delta = "+2",
        deltaTone = "warn", status = "HIGH", tone = "clay", series = listOf(138.0, 140.0, 142.0),
        bandLow = 90.0, bandHigh = 120.0, target = 110.0, latest = 142.0,
    )
    private val unitReview = labelled.copy(key = "weight", status = "unavailable", bandLow = null, bandHigh = null, target = null)
    private fun snapshot(family: String = FAMILY_ID) = WidgetSnapshot(familyId = family, memberId = "mem-1", vitals = listOf(labelled, unitReview))

    @Before fun setUp() { api = FakeApi() }
    @After fun tearDown() { api.stop() }

    @Test fun withoutPolicyStatusKeepsTheFactsAndDropsEveryPolicyDecision() {
        val retired = snapshot().withoutPolicyStatus()
        val bp = retired.vitals.first()
        assertEquals(listOf("142/88", "mmHg", "BLOOD PRESSURE"), listOf(bp.value, bp.unit, bp.label))
        assertEquals(labelled.series, bp.series)
        assertEquals(142.0, bp.latest!!, 0.0)
        assertEquals(listOf("", "", "muted"), listOf(bp.status, bp.delta, bp.deltaTone))
        assertNull(bp.bandLow); assertNull(bp.bandHigh); assertNull(bp.target)
        // A unit-review status is a fact about the reading, not a policy.
        assertEquals("unavailable", retired.vitals[1].status)
        // It survives the snapshot's own serialization.
        assertEquals(retired.vitals, WidgetSnapshot.parse(retired.toJson()).vitals)
    }

    private fun vault() = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }

    private fun awaitStatus(repo: com.dossiermd.data.DossierMDRepository, expected: String) {
        val deadline = System.currentTimeMillis() + 5_000
        while (System.currentTimeMillis() < deadline) {
            val now = WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() })
            if (now.vitals.firstOrNull()?.status == expected) return
            Thread.sleep(20)
        }
        throw AssertionError("widget status never became '$expected'")
    }

    @Test fun aPersonalTargetWriteRetiresTheWidgetsSavedStatus() {
        val v = vault()
        v.setActiveScope("user-1", FAMILY_ID)
        val repo = api.repository(v)
        runBlocking { repo.tokens.setWidgetSnapshot(snapshot().toJson()) }
        api.onMethod("families/$FAMILY_ID/metric-ranges", "PUT",
            """{"id":"r-1","member_id":"mem-1","metric_type":"blood_pressure","low":100,"high":130}""")
        runBlocking { repo.api.setMetricRange(FAMILY_ID, MetricRangeUpsert(member_id = "mem-1", metric_type = "blood_pressure", low = 100.0, high = 130.0)) }
        awaitStatus(repo, "")
        val after = WidgetSnapshot.parse(runBlocking { repo.tokens.widgetSnapshot() })
        assertEquals("142/88", after.vitals.first().value)
        assertNull(after.vitals.first().bandHigh)
    }

    @Test fun aConfirmedMeasurementRefreshRetiresTheWidgetsSavedStatus() {
        val v = vault()
        v.setActiveScope("user-1", FAMILY_ID)
        val repo = api.repository(v)
        runBlocking { repo.tokens.setWidgetSnapshot(snapshot().toJson()) }
        runBlocking { VaultSync.refreshDataset(repo.rawApi, v, "user-1", FAMILY_ID, VaultDatasets.MEASUREMENTS) }
        awaitStatus(repo, "")
    }

    @Test fun anotherFamilysSnapshotAndAnUnchangedOneAreLeftAlone() = runBlocking {
        val repo = api.repository(vault())
        repo.tokens.setWidgetSnapshot(snapshot("other-family").toJson())
        assertFalse(repo.retireWidgetPolicyStatus(FAMILY_ID))
        assertEquals("HIGH", WidgetSnapshot.parse(repo.tokens.widgetSnapshot()).vitals.first().status)
        repo.tokens.setWidgetSnapshot(snapshot().toJson())
        assertTrue(repo.retireWidgetPolicyStatus(FAMILY_ID))
        // Already retired: nothing left to change, no second write.
        assertFalse(repo.retireWidgetPolicyStatus(FAMILY_ID))
    }
}
