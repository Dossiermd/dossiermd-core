package com.dossiermd.data

import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.records.metadata.Metadata
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.response.ReadRecordsResponse
import androidx.health.connect.client.units.Mass
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.OfflineState
import com.dossiermd.ui.testSession
import java.io.File
import java.lang.reflect.InvocationHandler
import java.lang.reflect.Proxy
import java.time.Duration
import java.time.Instant
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * The background uploaders — Health Connect, on-device CGM, screen time — in a process left
 * marked offline.
 *
 * `repo.api` is `OfflineFallbackApi(KnownOfflineApi(…))` once the vault is wired, and
 * `KnownOfflineApi` fails every call with "DossierMD is offline" while [OfflineState] is up, without
 * trying. Only the recovery loop or a screen's Retry ever clears that flag, so a process whose screen
 * has gone (a worker run, a broadcast) can hold it for as long as it lives. A headless writer that
 * goes through `repo.api` then fails on a network that is fine, every run, and the readings wait for
 * a foreground that may be hours away. Each of these writers has its own deadline and its own retry,
 * so it always makes the attempt — over `rawApi`, the way the replay worker and the vault refresher do.
 *
 * `CgmBroadcastOfflineLatchTest` pins the CGM half end to end.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class HeadlessWriterRawApiTest {
    @get:Rule val tmp = TemporaryFolder()
    private val api = FakeApi()
    private lateinit var repo: DossierMDRepository

    @Before fun setUp() {
        OfflineState.markOnline()
        // Wired with a vault, as production is: `repo.api` is the known-offline wrapper.
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 3 }, "AES") }
        repo = api.repository(vault)
        runBlocking {
            repo.tokens.clearLastSync()
            repo.tokens.setHealthFirstSyncStarted(false)
            repo.tokens.clearHealthSourceId()
        }
        api.onMethod(
            "families/$FAMILY_ID/health-sources", "POST",
            """{"id":"src-9","member_id":"mem-1","kind":"google_health","label":"Android · Health Connect"}""",
            201,
        )
        useHealthConnect()
    }

    @After fun tearDown() {
        OfflineState.markOnline()
        runBlocking { repo.tokens.clear() }
        api.stop()
    }

    private fun useHealthConnect() {
        val weighedAt = Instant.now().minus(Duration.ofDays(2))
        val handler = InvocationHandler { _, method, args ->
            when (method.name) {
                // syncHealth snapshots the grants once and skips ungranted types; grant them all.
                "getPermissionController" -> Proxy.newProxyInstance(
                    method.returnType.classLoader, arrayOf(method.returnType),
                ) { _, _, _ -> repo.health.permissions }
                "readRecords" -> {
                    val records: List<Record> = when ((args!![0] as ReadRecordsRequest<*>).recordType) {
                        WeightRecord::class ->
                            listOf(WeightRecord(weighedAt, null, Mass.kilograms(70.0), Metadata.manualEntry()))
                        else -> emptyList()
                    }
                    ReadRecordsResponse::class.java.getConstructor(List::class.java, String::class.java)
                        .newInstance(records, null)
                }
                "toString" -> "FakeHealthConnect"
                "hashCode" -> 0
                "equals" -> false
                else -> throw UnsupportedOperationException(method.name)
            }
        }
        val client = Proxy.newProxyInstance(
            HealthConnectClient::class.java.classLoader, arrayOf(HealthConnectClient::class.java), handler,
        ) as HealthConnectClient
        HealthConnectManager::class.java.getDeclaredField("client\$delegate")
            .apply { isAccessible = true }
            .set(repo.health, lazyOf(client))
    }

    @Test fun aHealthConnectSyncInAProcessLeftOfflineStillRegistersItsSourceAndSendsItsReadings() {
        OfflineState.markOffline(null)

        runBlocking { repo.syncHealth(testSession()) }

        assertTrue(
            "the Health Connect source must be registered over the network (requests: ${api.requests})",
            api.requests.contains("POST families/$FAMILY_ID/health-sources"),
        )
        assertTrue(
            "the readings must be sent over the network (requests: ${api.requests})",
            api.requests.contains("POST families/$FAMILY_ID/measurements/batch"),
        )
        assertEquals("src-9", runBlocking { repo.tokens.healthSourceId() })
    }

    /**
     * "Re-import" is a wipe then a first sync, and that first sync sends every reading with
     * `overwrite=false` — the server dedups only rows flagged overwrite. Its batch goes over `rawApi`,
     * so the wipe must too: through the known-offline wrapper the DELETE failed without leaving the
     * device, the failure was swallowed, and a year of readings was stored a second time on top of
     * the rows that were never deleted.
     */
    @Test fun aReImportInAProcessLeftOfflineDeletesTheOldReadingsBeforeItResendsThem() {
        OfflineState.markOffline(null)

        runBlocking { repo.resyncHealthFromScratch(testSession()) }

        val sent = api.requests.toList()
        val delete = sent.indexOf("DELETE families/$FAMILY_ID/measurements")
        val batch = sent.indexOf("POST families/$FAMILY_ID/measurements/batch")
        assertTrue("the old readings must be deleted over the network (requests: $sent)", delete >= 0)
        assertTrue("the readings must be re-sent after the delete, not before (requests: $sent)", batch > delete)
        assertTrue(
            "the wipe must stay scoped to this device's source, never every health_app reading",
            api.requestUrls.any { "/measurements?" in it && "source_id=src-9" in it },
        )
    }

    /** The wipe is the precondition of the re-post, not a best effort: unconfirmed, sending a first
     *  sync would duplicate everything still on the server. So nothing is sent and the cursor stays. */
    @Test fun aReImportWhoseDeleteFailsSendsNoReadingsAndKeepsTheCursor() {
        runBlocking { repo.tokens.setLastSync("2026-09-01T00:00:00Z") }
        api.onMethod("families/$FAMILY_ID/measurements", "DELETE", """{"detail":"unavailable"}""", 503)

        val result = runCatching { runBlocking { repo.resyncHealthFromScratch(testSession()) } }

        assertTrue("the failed delete must reach the caller, got $result", result.isFailure)
        assertFalse(
            "no reading may be re-sent over rows that were never deleted (requests: ${api.requests})",
            api.requests.contains("POST families/$FAMILY_ID/measurements/batch"),
        )
        assertEquals("2026-09-01T00:00:00Z", runBlocking { repo.tokens.lastSync() })
    }

    /** Without this device's source id the DELETE is unscoped, and the server then wipes every
     *  health_app reading — file imports included, which "Re-import" never re-sends. */
    @Test fun aReImportThatCannotResolveItsSourceDeletesNothing() {
        api.onMethod("families/$FAMILY_ID/health-sources", "POST", """{"detail":"unavailable"}""", 503)

        val result = runCatching { runBlocking { repo.resyncHealthFromScratch(testSession()) } }

        assertTrue("the failed source lookup must reach the caller, got $result", result.isFailure)
        assertFalse(
            "an unscoped delete wipes file imports too (requests: ${api.requests})",
            api.requests.contains("DELETE families/$FAMILY_ID/measurements"),
        )
    }

    /**
     * The same rule at every headless writer, including screen time, whose reader needs a usage-
     * access grant Robolectric cannot give. None of these is a vaulted read, so the wrapper offers
     * them nothing but the short-circuit.
     */
    @Test fun noBackgroundUploaderGoesThroughTheKnownOfflineWrapper() {
        val source = moduleFile("src/main/java/com/dossiermd/data/DossierMDRepository.kt").readLines()
            .filterNot { it.trim().startsWith("//") || it.trim().startsWith("*") }
        val wrapped = Regex("""(?<![A-Za-z])api\.(batch|healthSources|registerHealthSource)\(""")
        assertEquals(
            "a background upload through repo.api fails on a working network while the app is marked offline",
            emptyList<String>(),
            source.filter { wrapped.containsMatchIn(it) }.map { it.trim() },
        )
    }

    private fun moduleFile(relative: String): File {
        var dir = File(".").absoluteFile
        repeat(8) {
            if (File(dir, "src/main/AndroidManifest.xml").isFile) return File(dir, relative)
            dir = dir.parentFile ?: return@repeat
        }
        error("could not find the :app module dir from ${File(".").absolutePath}")
    }
}
