package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.IOException
import java.time.Instant
import java.time.LocalDate
import javax.crypto.spec.SecretKeySpec

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class MeasurementsOfflineReadTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose=createComposeRule()
    @get:Rule val temp=TemporaryFolder()
    private lateinit var api:FakeApi
    private lateinit var vault:OfflineVault
    private lateinit var repo:DossierMDRepository
    private var rawMeasurementCalls=0
    private val session=testSession(onboarding=mapOf("measurements" to "done"))
    private val day=LocalDate.of(2026,9,8)
    private val body=canonicalReadingsJson("""[{"id":"cached-bp","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","value":128,"value2":82,"source":"manual","measured_at":"2026-09-08T08:00:00Z"}]""")
    @Before fun setup() {
        ActivePerson.memberId=null
        api=FakeApi()
        vault=OfflineVault(temp.root) { SecretKeySpec(ByteArray(32){7},"AES") }
        seedSnapshot()
        api.on("families/$FAMILY_ID/members","""[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        api.on("families/$FAMILY_ID/measurements",canonicalReadingsJson(body))
        api.on("families/$FAMILY_ID/measurements/daily","""{"coverage":{"complete":true},"days":[]}""")
        repo=api.repository(vault)
    }
    private fun seedSnapshot() {
        vault.setActiveScope(session.me.id,FAMILY_ID)
        vault.write(session.me.id,FAMILY_ID,VaultDatasets.MEASUREMENTS,body)
        // The encrypted dataset is real; pin its manifest timestamp for repeatable provenance captures.
        java.io.File(temp.root,"${session.me.id}/$FAMILY_ID/manifest.json").writeText(
            """{"measurements":1788851100000}""")
    }
    @After fun close() { api.stop();ActivePerson.memberId=null;OfflineState.markOnline() }
    private fun disconnect() {
        val delegate=repo.rawApi
        repo.rebindApi(object:ApiService by delegate {
            override suspend fun measurements(familyId:String,memberId:String?,metricType:String?,start:String?,end:String?,limit:Int?,offset:Int?,maxPoints:Int?,customMetric:String?, tz: String):List<MeasurementOut> {
                rawMeasurementCalls++
                throw IOException("transport unavailable")
            }
        })
    }
    private fun query()=MeasurementsQuery(session.me.id,FAMILY_ID,"mem-1","2026-06-10T00:00:00Z","2026-09-09T00:00:00Z",
        "2026-06-10T00:00:00Z",day.minusDays(90),day,Grain.HOUR,"blood_pressure")
    @Test fun transportFailureShowsDatedSampleWithoutStatisticsOrFirstRun() {
        val vm=compose.loggedInTestViewModel(repo,session)
        // Tokenless restore clears private state; seed this signed-in fixture only after it settles.
        seedSnapshot()
        disconnect()
        compose.renderScreen {
            MeasurementsScreen(vm,session,preselectMetric="blood_pressure",currentDay=day, currentTimeMillis=Instant.parse("2026-09-08T12:00:00Z").toEpochMilli(),
                onLogReading = { _, _, _ -> },
                readClock={Instant.parse("2026-09-08T12:00:00Z").toEpochMilli()})
        }
        compose.awaitText("Offline copy")
        compose.awaitText("128/82")
        compose.onNodeWithText("No readings yet").assertDoesNotExist()
        compose.onNodeWithText("Range ",substring=true).assertDoesNotExist()
        compose.capture("measurements-offline-sampled-read-state")
        // An offline copy has no ranges: it can neither say whether the metric is pinned nor edit
        // the band, so it offers neither.
        compose.onNodeWithText("Target range").assertDoesNotExist()
        compose.onNodeWithContentDescription("Pin to Track").assertDoesNotExist()
        compose.onNodeWithContentDescription("Unpin from Track").assertDoesNotExist()
        compose.onNodeWithText("7-day moving average").assertDoesNotExist()
        compose.onNodeWithText("Chart notes",substring=false).performScrollTo().performClick()
        compose.awaitText("Chart notes are unavailable")
        compose.onNodeWithText("No notes on this chart yet.").assertDoesNotExist()
    }
    @Test fun knownOfflineSnapshotDoesNotAttemptRawQueries() = runBlocking {
        disconnect()
        OfflineState.markOffline(1788851100000)
        val snapshot=readMeasurements(repo,query())
        Assert.assertEquals("cached-bp",snapshot.readings.single().id)
        Assert.assertEquals(0,rawMeasurementCalls)
    }
    @Test fun cachedSnapshotUsesStoredTimeAndNeverConfirmsHistoryEmpty() = runBlocking {
        disconnect()
        val expected=vault.read(session.me.id,FAMILY_ID,VaultDatasets.MEASUREMENTS)!!.second
        val snapshot=readMeasurements(repo,query())
        Assert.assertEquals(expected,snapshot.cachedAt)
        Assert.assertNull(snapshot.historyEmpty)
        Assert.assertTrue(snapshot.ranges.isEmpty())
        Assert.assertNull(snapshot.rollup.getOrNull())
        val emptyWindow=readMeasurements(repo,query().copy(start="2026-01-01",end="2026-01-02"))
        Assert.assertTrue(emptyWindow.readings.isEmpty())
        Assert.assertNull(emptyWindow.historyEmpty)
    }
    @Test fun cachedWindowUsesInstantsForOffsetBoundariesAndOrdering() {
        val rows=listOf(
            MeasurementOut("inside-offset","mem-1","weight","kg","2026-09-09T00:30:00+02:00",72.0,source="manual"),
            MeasurementOut("outside-offset","mem-1","weight","kg","2026-09-08T23:00:00-01:00",73.0,source="manual"),
            MeasurementOut("inside-later","mem-1","weight","kg","2026-09-08T23:30:00Z",74.0,source="manual"),
        )
        val snapshot=cachedMeasurementsSnapshot(query().copy(
            start="2026-09-08T00:00:00Z",end="2026-09-09T00:00:00Z",requestedMetric="weight"
        ),rows,123L)
        Assert.assertEquals(listOf("inside-later","inside-offset"),snapshot.feed.map { it.id })
        Assert.assertFalse(snapshot.readings.any { it.id=="outside-offset" })
    }

    @Test fun kathmanduOfflineCopyNeverCallsASampleEveryReading() {
        val oldZone = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.timeZone = "Asia/Kathmandu"
            val vm = compose.loggedInTestViewModel(repo, session)
            seedSnapshot(); disconnect()
            compose.renderScreen {
                MeasurementsScreen(vm, session, preselectMetric="blood_pressure", currentDay=day, currentTimeMillis=Instant.parse("2026-09-08T12:00:00Z").toEpochMilli(),
                    onLogReading = { _, _, _ -> }, readClock={Instant.parse("2026-09-08T12:00:00Z").toEpochMilli()})
            }
            compose.awaitText("Offline copy")
            compose.onNodeWithText("Showing every reading", substring=true).assertDoesNotExist()
            compose.onNodeWithText("Show anyway").assertDoesNotExist()
        } finally { DateFormatPrefs.timeZone = oldZone }
    }

    @Test fun window422NeverFallsBackToTheVaultOrWipesItsSnapshot() = runBlocking {
        val before = vault.read(session.me.id, FAMILY_ID, VaultDatasets.MEASUREMENTS)!!
        api.on("families/$FAMILY_ID/measurements", """{"detail":{"code":"measurement_window_invalid"}}""", 422)
        val error = runCatching { readMeasurements(repo, query()) }.exceptionOrNull()
        Assert.assertEquals(422, (error as? retrofit2.HttpException)?.code())
        Assert.assertFalse(OfflineState.offline)
        Assert.assertEquals(before, vault.read(session.me.id, FAMILY_ID, VaultDatasets.MEASUREMENTS))
    }

    @Test fun existingOnlineSnapshotIsNotDowngradedToVaultAndAccessErrorsNeverFallBack() = runBlocking {
        disconnect()
        Assert.assertTrue(runCatching { readMeasurements(repo,query(),allowCache=false) }.exceptionOrNull() is IOException)
        repo.rebindApi(api.service())
        api.on("families/$FAMILY_ID/measurements","{}",403)
        val error=runCatching { readMeasurements(repo,query()) }.exceptionOrNull()
        Assert.assertEquals(403,(error as? retrofit2.HttpException)?.code())
    }
}
