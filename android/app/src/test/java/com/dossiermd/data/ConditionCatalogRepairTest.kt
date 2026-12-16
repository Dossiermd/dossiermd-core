package com.dossiermd.data

import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.runBlockingWithTimeout
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import okhttp3.mockwebserver.MockResponse
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import java.nio.file.Files
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ConditionCatalogRepairTest {
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private lateinit var dir: java.io.File
    private val route = "families/f1/records/r1/repair-catalog"
    private val result = """{"id":"r1","member_id":"m1","record_type":"allergy","title":"Tree nut allergy","code":"Z91.018","exclude_from_processing":true}"""
    @Before fun setup() {
        OfflineState.markOnline()
        dir = Files.createTempDirectory("catalog-repair").toFile()
        vault = OfflineVault(dir, { SecretKeySpec(ByteArray(32) { 5 }, "AES") })
        vault.setActiveScope("u1", "f1")
        vault.write("u1", "f1", VaultDatasets.RECORDS, "[]")
        api = FakeApi().on(route, result).on("families/f1/records", "[$result]")
    }
    @After fun close() { api.stop(); dir.deleteRecursively(); OfflineState.markOnline() }
    @Test fun explicitPostRefreshesSavedCodingWithoutQueueingOrPatch() = runBlockingWithTimeout {
        val repo = api.repository(vault)
        val updated = repo.repairCatalogRecord("f1", "r1")
        assertEquals("Z91.018", updated.code); assertTrue(updated.exclude_from_processing)
        assertTrue(vault.read("u1", "f1", VaultDatasets.RECORDS)!!.first.contains("Z91.018"))
        assertEquals(listOf("POST"), api.requestBodies.filter { it.second == route }.map { it.first })
        assertFalse(api.requests.any { it.startsWith("PATCH") })
        assertEquals(0, repo.offlineQueue()!!.size())
    }
    @Test fun offlineDoesNotPostOrQueue() = runBlockingWithTimeout {
        val repo = api.repository(vault); OfflineState.markOffline(null)
        assertTrue(runCatching { repo.repairCatalogRecord("f1", "r1") }.isFailure)
        assertTrue(api.requests.isEmpty())
        assertEquals(0, repo.offlineQueue()!!.size())
    }
    @Test fun failedRefreshRetainsCacheForSafeRetry() = runBlockingWithTimeout {
        val repo = api.repository(vault); api.on("families/f1/records", "{}", 503)
        assertTrue(runCatching { repo.repairCatalogRecord("f1", "r1") }.isFailure)
        assertEquals("[]", vault.read("u1", "f1", VaultDatasets.RECORDS)!!.first)
        api.on("families/f1/records", "[$result]", 200)
        assertEquals("Z91.018", repo.repairCatalogRecord("f1", "r1").code)
    }
    @Test fun familyChangeDiscardsLateResponse() = lateResponse("family")
    @Test fun sessionChangeDiscardsLateResponse() = lateResponse("session")
    @Test fun clearedVaultIsNeverRepopulated() = lateResponse("wipe")
    private fun lateResponse(change: String) = runBlockingWithTimeout {
        val entered = CountDownLatch(1); val release = CountDownLatch(1)
        api.onMethodResponse(route, "POST") {
            entered.countDown(); check(release.await(5, TimeUnit.SECONDS))
            MockResponse().setHeader("Content-Type", "application/json").setBody(result)
        }
        val repo = api.repository(vault)
        val pending = async(Dispatchers.IO) { runCatching { repo.repairCatalogRecord("f1", "r1") } }
        try {
            assertTrue(entered.await(5, TimeUnit.SECONDS))
            when (change) {
                "family" -> vault.setActiveScope("u1", "f2")
                "session" -> repo.tokens.clearMemory()
                else -> vault.wipeAll()
            }
        } finally { release.countDown() }
        assertTrue(pending.await().isFailure)
        assertFalse(api.requests.contains("GET families/f1/records"))
        if (change == "wipe") assertNull(vault.read("u1", "f1", VaultDatasets.RECORDS))
        else assertEquals("[]", vault.read("u1", "f1", VaultDatasets.RECORDS)!!.first)
    }
}
