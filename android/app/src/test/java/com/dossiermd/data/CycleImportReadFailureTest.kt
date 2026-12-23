package com.dossiermd.data

import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.records.MenstruationFlowRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.metadata.Metadata
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.response.ReadRecordsResponse
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.cycleImportSummary
import java.lang.reflect.InvocationHandler
import java.lang.reflect.Proxy
import java.net.SocketTimeoutException
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response

/**
 * The Health Connect cycle import merges onto the day the user already logged.
 *
 * `POST /cycle-logs` is a whole-day REPLACE: every field the body leaves out is written as null, and
 * `exclude_from_processing` ("Keep private") is set to whatever the body says. So the import reads
 * the existing days first and carries the user's own symptoms, mood, notes and privacy choice
 * across. That read used to be `runCatching { … }.getOrDefault(emptyList())`: when it failed, the
 * import carried on as if the person had logged nothing, and replaced each day with Health Connect's
 * values alone — the manual symptoms and notes gone, and a day kept private made shareable again.
 *
 * Runs the real [DossierMDRepository.importCycleFromHealthConnect] with Health Connect as a
 * [HealthConnectClient] proxy behind the real [HealthConnectManager] (the HealthSyncCursorTest
 * seam) and the two cycle endpoints overridden in-process.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class CycleImportReadFailureTest {
    private val api = FakeApi()
    private lateinit var repo: DossierMDRepository

    // One period day inside the import window, on a date the user has already annotated by hand.
    private val flowAt = Instant.now().minus(Duration.ofDays(3))
    private val day = flowAt.atZone(ZoneId.systemDefault()).toLocalDate().toString()

    /** The flow records Health Connect holds; the one annotated day unless a test adds more. */
    @Volatile private var flowTimes: List<Instant> = listOf(flowAt)

    /** What `POST /cycle-logs` does for a day (ISO date): null saves it. */
    @Volatile private var saveFailure: (String) -> Throwable? = { null }

    /** What `GET /cycle-logs` does: null answers with [existing]. */
    @Volatile private var readFailure: Throwable? = null
    @Volatile private var existing = listOf(
        CycleLogOut(
            id = "c1", member_id = "mem-1", logged_on = "",
            symptoms = listOf("cramps"), mood = "low", notes = "Took the day off",
            exclude_from_processing = true,
        ),
    )
    /** Runs while `GET /cycle-logs` is answered. */
    @Volatile private var onRead: () -> Unit = {}
    private val written = java.util.concurrent.CopyOnWriteArrayList<CycleLogCreate>()

    @Before fun setUp() {
        repo = api.repository()
        useHealthConnect()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun cycleLogs(familyId: String, memberId: String?, since: String?, limit: Int?, intimacyOnly: Boolean?, until: String?): List<CycleLogOut> {
                readFailure?.let { throw it }
                onRead()
                return existing.map { it.copy(logged_on = day) }
            }
            override suspend fun logCycle(familyId: String, idempotencyKey: String?, body: CycleLogCreate): CycleLogOut {
                // Like Retrofit, which never sends a request its coroutine was cancelled before.
                currentCoroutineContext().ensureActive()
                saveFailure(body.logged_on)?.let { throw it }
                written += body
                return CycleLogOut("c1", body.member_id, body.logged_on, flow = body.flow)
            }
        })
    }

    @After fun tearDown() = api.stop()

    private fun useHealthConnect() {
        val handler = InvocationHandler { _, method, args ->
            when (method.name) {
                "readRecords" -> {
                    val records: List<Record> = when ((args!![0] as ReadRecordsRequest<*>).recordType) {
                        MenstruationFlowRecord::class -> flowTimes.map {
                            MenstruationFlowRecord(
                                time = it,
                                zoneOffset = null,
                                metadata = Metadata.manualEntry(),
                                flow = MenstruationFlowRecord.FLOW_MEDIUM,
                            )
                        }
                        else -> emptyList()
                    }
                    // Kotlin-internal constructor; public in the bytecode.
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

    private fun import() = runBlocking {
        repo.importCycleFromHealthConnect(
            "fam-1", "mem-1", Instant.now().minus(Duration.ofDays(30)), Instant.now(),
        )
    }

    @Test fun aFailedReadOfTheExistingDaysAbortsTheImportInsteadOfOverwritingThem() {
        readFailure = SocketTimeoutException("timeout")

        val outcome = runCatching { import() }

        assertTrue("the failed read must reach the caller, got $outcome", outcome.exceptionOrNull() is SocketTimeoutException)
        assertEquals(
            "a day was replaced without knowing what the user had logged on it",
            emptyList<CycleLogCreate>(),
            written.toList(),
        )
    }

    @Test fun anImportedDayKeepsTheUsersOwnFieldsAndItsKeepPrivateChoice() {
        assertEquals(CycleImportResult(found = 1, imported = 1), import())

        val day = written.single()
        assertEquals("medium", day.flow)
        assertEquals(listOf("cramps"), day.symptoms)
        assertEquals("low", day.mood)
        assertEquals("Took the day off", day.notes)
        assertTrue("the whole-day replace made a private day shareable again", day.exclude_from_processing == true)
    }

    /** A day nothing was logged on carries no choice: the server applies "Private by default". */
    @Test fun aNewImportedDayLeavesKeepPrivateToTheServer() {
        existing = emptyList()
        import()
        org.junit.Assert.assertNull(written.single().exclude_from_processing)
    }

    private fun httpError(code: Int) = HttpException(
        Response.error<Any>(code, "<html>Bad gateway</html>".toResponseBody("text/html".toMediaType())),
    )

    @Test fun aDayThatCouldNotBeSavedIsNeverReportedAsNoData() {
        // Two days in Health Connect, and every save answers 503 (the server restarting, or the
        // offline wrapper refusing each write). The saves used to be `runCatching { … }.isSuccess`,
        // so the import returned 0 and the screen said "No cycle data found" about days it had found.
        flowTimes = listOf(flowAt, flowAt.minus(Duration.ofDays(1)))
        saveFailure = { httpError(503) }

        val outcome = runCatching { import() }

        assertTrue("found days that were not saved must reach the caller as a failure, got $outcome", outcome.isFailure)
        assertEquals(503, (outcome.exceptionOrNull() as? HttpException)?.code())
    }

    // TWIN: iOS HealthSyncCursorTests.swift, the cycle import case.
    @Test fun aSignOutDuringTheImportSavesNoDay() {
        onRead = { nextPersonSignsIn(repo.tokens) }

        val outcome = runCatching { import() }

        assertTrue("the import outlived its login: $outcome", outcome.exceptionOrNull() is LoginEndedException)
        assertEquals(emptyList<CycleLogCreate>(), written)
        runBlocking { repo.tokens.clear() }
    }

    @Test fun aPartialImportSaysHowManyLanded() {
        val otherDay = flowAt.minus(Duration.ofDays(1))
        flowTimes = listOf(flowAt, otherDay)
        val lost = otherDay.atZone(ZoneId.systemDefault()).toLocalDate().toString()
        saveFailure = { if (it == lost) httpError(503) else null }

        val result = import()

        assertEquals(CycleImportResult(found = 2, imported = 1), result)
        assertEquals("Imported 1 of 2 day(s) from Health Connect. The rest could not be saved — try again.", cycleImportSummary(result, 30))
    }

    @Test fun theSummaryOnlySaysNoDataWhenHealthConnectHadNone() {
        assertEquals("Imported 2 day(s) from Health Connect.", cycleImportSummary(CycleImportResult(found = 2, imported = 2), 30))
        assertEquals(
            "No cycle data found in Health Connect for the last 30 days.",
            cycleImportSummary(CycleImportResult(found = 0, imported = 0), 30),
        )
        assertFalse(cycleImportSummary(CycleImportResult(found = 2, imported = 1), 30).startsWith("No cycle data"))
    }
}
