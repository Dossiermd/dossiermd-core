package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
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
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class OfflineResponsivenessTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault

    @Before fun setup() {
        api = FakeApi().strict()
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 9 }, "AES") }
        seedBaseVault()
        OfflineState.markOffline(123L)
    }

    private fun seedBaseVault() {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write(
            "user-1",
            FAMILY_ID,
            VaultDatasets.MEMBERS,
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
        )
        vault.write("user-1", FAMILY_ID, VaultDatasets.NOTIFICATIONS, "[]")
    }

    private fun offlineViewModel(extraVaultData: () -> Unit = {}): MainViewModel {
        val vm = testViewModel(api.repository(vault))
        compose.waitUntil(5_000) {
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
            vm.auth == AuthState.LoggedOut
        }
        seedBaseVault()
        extraVaultData()
        OfflineState.markOffline(123L)
        return vm
    }

    @After fun teardown() {
        OfflineState.markOnline()
        api.stop()
    }

    @Test fun serverOnlyRouteDoesNotStartRequestsWhileKnownOffline() {
        val vm = offlineViewModel()
        compose.renderScreen {
            MainShell(
                vm,
                AuthState.LoggedIn(testSession()),
                foregroundServices = false,
                initialDestination = Dest.Reports.route,
            )
        }
        // The wall is the shared failed-read archetype under the destination's own title.
        compose.onNodeWithText("Reports").assertExists()
        compose.onNodeWithText("You're offline").assertExists()
        assertTrue("Known-offline route started requests: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun homeRendersTheVaultedDashboardWhileKnownOffline() {
        // The readings Today shows ride the snapshot, so offline Today shows them rather than
        // "Nothing new to show" over a 90-day copy of record. (Home drew the latest blood pressure;
        // Today's figure from the same vaulted readings is its day-so-far glucose tile.)
        val vm = offlineViewModel {
            vault.write("user-1", FAMILY_ID, VaultDatasets.RECORDS, """{"rows":[],"complete":true}""")
            vault.write(
                "user-1", FAMILY_ID, VaultDatasets.MEASUREMENTS,
                """[{"id":"bp1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg",
                    "measured_at":"${bpDay(5)}","value":118,"value2":74},
                   {"id":"bp2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg",
                    "measured_at":"${bpDay(1)}","value":124,"value2":79},
                   {"id":"g1","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L",
                    "measured_at":"${bpDay(1)}","value":6.4}]""",
            )
            vault.write("user-1", FAMILY_ID, VaultDatasets.EVENTS, "[]")
            vault.write("user-1", FAMILY_ID, VaultDatasets.SUPPLEMENTS, "[]")
            vault.write("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES, "[]")
        }
        compose.renderScreen {
            MainShell(
                vm,
                AuthState.LoggedIn(testSession(onboarding = mapOf("welcome" to "done"))),
                foregroundServices = false,
                initialDestination = Dest.Home.route,
            )
        }
        compose.awaitText("Glucose")
        compose.awaitText("6.4")
        compose.onNodeWithText("Nothing new to show").assertDoesNotExist()
        assertTrue("Known-offline Today started requests: ${api.requests}", api.requests.isEmpty())
    }

    /** Inside the vault's 30-day Home window whatever day the suite runs on. */
    private fun bpDay(daysAgo: Long): String =
        java.time.LocalDate.now(displayZone()).minusDays(daysAgo)
            .atTime(8, 0).atZone(displayZone()).toInstant().toString()

    @Test fun personTimelineUsesTheSavedRosterWithoutStartingARequest() {
        val datasets = listOf(
            VaultDatasets.MEASUREMENTS,
            VaultDatasets.SLEEP_ENTRIES,
            VaultDatasets.SUPPLEMENTS,
            VaultDatasets.SUPPLEMENT_INTAKES,
            VaultDatasets.DOSES,
        )
        val vm = offlineViewModel { datasets.forEach { vault.write("user-1", FAMILY_ID, it, "[]") } }
        compose.renderScreen {
            MainShell(
                vm,
                AuthState.LoggedIn(testSession()),
                foregroundServices = false,
                initialDestination = "person/mem-1/timeline",
            )
        }
        compose.awaitText("Entries from unavailable sources may be missing.")
        assertTrue("Known-offline timeline started requests: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun supportedQuickLogQueuesWithoutStartingARequest() = runBlocking {
        val repo = api.repository(vault)
        val outcome = repo.logMeasurement(
            FAMILY_ID,
            MeasurementCreate(
                "mem-1",
                "weight",
                71.2,
                unit = "kg",
                measured_at = "2026-09-14T08:30:00Z",
            ),
        )
        assertEquals(QuickLogOutcome.SAVED_OFFLINE, outcome)
        assertEquals("measurement", repo.offlineQueue()!!.snapshot().single().kind)
        assertTrue("Known-offline quick log started a request: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun aQuickLogThatDoesNotAnswerIsQueuedAtTheWriteDeadlineAndTheNextOneStaysOffTheWire() = runBlocking {
        // Capture returns before the sender deadline; only the sender waits on the network.
        OfflineState.markOnline()
        // A network that associates but does not answer: the headers arrive, the body does not.
        // The body lands after 8 s — inside FakeApi.service()'s 10 s OkHttp read timeout, so
        // without the write deadline this call would have waited the full 8 s and returned
        // SYNCED. (8 s rather than "never" so MockWebServer's shutdown does not have to wait on
        // a sleeping connection past its own 5 s budget.)
        api.onMethod("families/$FAMILY_ID/measurements", "POST", "{}", statusCode = 201, bodyDelayMs = 8_000)
        val repo = api.signedInRepository(vault)
        val body = MeasurementCreate("mem-1", "weight", 71.2, unit = "kg", measured_at = "2026-09-14T08:30:00Z")

        val started = System.nanoTime()
        val first = repo.logMeasurement(FAMILY_ID, body)
        val elapsedMs = (System.nanoTime() - started) / 1_000_000

        assertEquals(QuickLogOutcome.CAPTURED, first)
        assertTrue("local capture waited ${elapsedMs}ms on the stalled server", elapsedMs < 2_000)
        assertTrue(repo.offlineQueue()!!.snapshot().single().willReplay)
        kotlinx.coroutines.withTimeout(7_500) { while (!OfflineState.offline) kotlinx.coroutines.delay(10) }
        assertEquals("the first write must have been attempted once", listOf("POST families/$FAMILY_ID/measurements"), api.requests.toList())
        assertTrue("a queued write must mark the app known-offline", OfflineState.offline)

        // The NEXT quick log short-circuits through KnownOfflineApi: no request, no wait.
        val again = System.nanoTime()
        val second = repo.logMeasurement(FAMILY_ID, body.copy(value = 71.4))
        val secondMs = (System.nanoTime() - again) / 1_000_000
        assertEquals(QuickLogOutcome.SAVED_OFFLINE, second)
        assertTrue("the second write waited ${secondMs}ms on a network already known to be down", secondMs < 2_000)
        assertEquals(1, api.requests.size)
        val queued = repo.offlineQueue()!!.snapshot()
        assertEquals(listOf("measurement", "measurement"), queued.map { it.kind })
        assertEquals(2, queued.map { it.idempotencyKey }.toSet().size)
    }

    @Test fun aStalledWriteReplaysUnderTheKeyTheServerAlreadySaw() = runBlocking {
        // The deadline abandons the REQUEST, not the server: this route
        // answers at 8 s, two seconds after the client gave up, so on a congested network the row
        // is committed while the client is already queueing a copy of it. That copy is only safe
        // if it replays under the SAME Idempotency-Key the first attempt carried — minting a
        // fresh one for the queued copy is what turns one reading into two.
        OfflineState.markOnline()
        api.onMethod("families/$FAMILY_ID/measurements", "POST", "{}", statusCode = 201, bodyDelayMs = 8_000)
        val repo = api.signedInRepository(vault)

        val outcome = repo.logMeasurement(
            FAMILY_ID,
            MeasurementCreate("mem-1", "weight", 71.2, unit = "kg", measured_at = "2026-09-14T08:30:00Z"),
        )

        assertEquals(QuickLogOutcome.CAPTURED, outcome)
        kotlinx.coroutines.withTimeout(7_500) { while (!OfflineState.offline) kotlinx.coroutines.delay(10) }
        val sent = api.requestIdempotencyKeys.toList()
        assertEquals("the first attempt must carry a key of its own: $sent", 1, sent.size)
        assertEquals("families/$FAMILY_ID/measurements", sent.single().first)
        assertEquals(
            "the queued copy must replay under the key the server already saw",
            sent.single().second,
            repo.offlineQueue()!!.snapshot().single().idempotencyKey,
        )
    }

    @Test fun exactClinicalAnalyticsFailLocallyWithoutStartingRawRequests() = runBlocking {
        val repo = api.repository(vault)
        val today = LocalDate.of(2026, 9, 17)

        val reads = listOf(
            runCatching { loadExerciseHistory(repo, FAMILY_ID, "mem-1", today) },
            runCatching { loadExerciseHeartRates(repo, FAMILY_ID, "mem-1", today) },
            runCatching { loadEpisodeHistory(repo, FAMILY_ID, "mem-1") },
            runCatching { loadEpisodeFactors(repo, FAMILY_ID, "mem-1", today) },
        )

        assertTrue("Known-offline exact reads must fail locally", reads.all { it.isFailure })
        assertTrue("Known-offline exact reads started requests: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun familyHistoryDoesNotStartRawRequestsWhileKnownOffline() {
        vault.write("user-1", FAMILY_ID, VaultDatasets.RECORDS, """{"rows":[],"complete":true}""")
        val repo = api.repository(vault)

        compose.renderScreen { FamilyHistoryScreen(repo, testSession()) }

        compose.awaitText("We can't tell you about the hereditary conditions in this family yet")
        assertTrue("Known-offline family history started requests: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun planUsageDoesNotStartRawRequestsWhileKnownOffline() {
        val vm = offlineViewModel()

        compose.renderScreen { PlanUsageScreen(vm, testSession(), {}, {}) }

        compose.awaitText("Couldn't load seat users.")
        assertTrue("Known-offline plan usage started requests: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun logReadingOpensWithoutStartingRequestsWhileKnownOffline() {
        val repo = api.repository(vault)

        compose.renderScreen {
            AddMeasurementDialog(
                "mem-1",
                {},
                {},
                lockedMetric = "blood_pressure",
                repo = repo,
                familyId = FAMILY_ID,
            )
        }

        compose.onNodeWithText("Log a reading").assertExists()
        assertTrue("Known-offline log-reading form started requests: ${api.requests}", api.requests.isEmpty())
    }
}
