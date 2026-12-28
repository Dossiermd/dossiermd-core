package com.dossiermd.ui

import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import javax.crypto.spec.SecretKeySpec

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class CachedMeasurementsTest {
    @get:Rule val temporary = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private var changeScopeDuringRead = false
    private val account = "account-1"
    private val row = """[{"id":"reading-1","member_id":"mem-1","metric_type":"weight","value":72.5,"unit":"kg","measured_at":"2026-09-07T10:00:00Z","source":"manual"}]"""
    @Before fun setup() {
        api = FakeApi()
        // The scope moves at the blob's key fetch — the vault data key's since F1, as the
        // Keystore-key provider now runs once per unwrap rather than once per read.
        vault = OfflineVault(temporary.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }.also { v ->
            v.dataKey.onUse = { if (changeScopeDuringRead) v.setActiveScope("another-account", FAMILY_ID) }
        }
        vault.setActiveScope(account, FAMILY_ID)
    }
    @After fun close() { api.stop() }
    private fun write(json: String = row) = vault.write(account, FAMILY_ID, VaultDatasets.MEASUREMENTS, json)

    @Test fun returnsStoredSampleAndTimestampWithoutNetworkOrRestamping() = runBlocking {
        write()
        val storedAt = vault.read(account, FAMILY_ID, VaultDatasets.MEASUREMENTS)!!.second
        val result = api.repository(vault).cachedMeasurements(account, FAMILY_ID, "mem-1")!!
        Assert.assertEquals("reading-1", result.first.single().id)
        Assert.assertEquals(storedAt, result.second)
        Assert.assertEquals(storedAt, vault.read(account, FAMILY_ID, VaultDatasets.MEASUREMENTS)!!.second)
        Assert.assertTrue(api.requests.isEmpty())
    }
    @Test fun rejectsDifferentAccountOrFamilyEvenWhenOldDatasetExists() = runBlocking {
        write()
        val repo = api.repository(vault)
        Assert.assertNull(repo.cachedMeasurements("another-account", FAMILY_ID, "mem-1"))
        Assert.assertNull(repo.cachedMeasurements(account, "another-family", "mem-1"))
        vault.setActiveScope("another-account", FAMILY_ID)
        Assert.assertNull(repo.cachedMeasurements(account, FAMILY_ID, "mem-1"))
    }
    @Test fun aRefusedPersonsReadingsAreRefusedNotEmpty() = runBlocking {
        write()
        vault.refusedPeople.refuse(account, FAMILY_ID, "mem-1", 403)
        val error = runCatching { api.repository(vault).cachedMeasurements(account, FAMILY_ID, "mem-1") }.exceptionOrNull()
        Assert.assertEquals(403, (error as retrofit2.HttpException).code())
    }
    @Test fun missingMalformedAndIncompleteDatasetsAreNotSuccessfulEmptyReads() = runBlocking {
        val repo = api.repository(vault)
        Assert.assertNull(repo.cachedMeasurements(account, FAMILY_ID, "mem-1"))
        for (invalid in listOf("not JSON", "null", "[null]", "[{}]")) {
            write(invalid)
            Assert.assertNull(repo.cachedMeasurements(account, FAMILY_ID, "mem-1"))
        }
        write("[]")
        Assert.assertTrue(repo.cachedMeasurements(account, FAMILY_ID, "mem-1")!!.first.isEmpty())
    }
    @Test fun authenticatedCiphertextFailureIsUnreadableNotEmpty() = runBlocking {
        write()
        val file = temporary.root.resolve("$account/$FAMILY_ID/${VaultDatasets.MEASUREMENTS}.bin")
        val bytes = file.readBytes()
        bytes[bytes.lastIndex] = (bytes.last().toInt() xor 1).toByte()
        file.writeBytes(bytes)
        val error = runCatching { api.repository(vault).cachedMeasurements(account, FAMILY_ID, "mem-1") }.exceptionOrNull()
        Assert.assertTrue("$error", error is com.dossiermd.data.offline.SavedCopyUnreadableException)
    }
    @Test fun identityChangeDuringReadCannotReturnPreviousAccountsSample() = runBlocking {
        write()
        changeScopeDuringRead = true
        Assert.assertNull(api.repository(vault).cachedMeasurements(account, FAMILY_ID, "mem-1"))
    }
    @Test fun cacheSnapshotExcludesNextMidnightAndOtherPeople() {
        val win = measurementFetchBounds(TimeRangeSel("custom", "2026-10-16", "2026-10-16"), java.time.ZoneId.of("Asia/Kathmandu"))
        fun reading(id: String, at: String, person: String = "mem-1") = com.google.gson.Gson().fromJson(
            """{"id":"$id","member_id":"$person","metric_type":"weight","unit":"kg","value":72.5,"source":"manual","measured_at":"$at"}""",
            com.dossiermd.data.MeasurementOut::class.java,
        )
        val rows = listOf(reading("before", win.startInstant.minusNanos(1000).toString()),
            reading("start", win.start), reading("last", win.endExclusiveInstant.minusNanos(1000).toString()),
            reading("next", win.end), reading("other", win.start, "mem-2"))
        val day = java.time.LocalDate.of(2026, 10, 16)
        val query = MeasurementsQuery(account, FAMILY_ID, "mem-1", win.start, win.end, win.start,
            day, day, Grain.RAW, "weight", tz = win.tz)
        val snapshot = cachedMeasurementsSnapshot(query, rows, 123L)
        Assert.assertEquals(listOf("start", "last"), snapshot.readings.map { it.id })
        Assert.assertEquals(123L, snapshot.cachedAt)
        Assert.assertNotEquals(query, query.copy(tz = "UTC"))
    }

}
