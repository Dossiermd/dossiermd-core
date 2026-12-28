package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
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
import java.time.ZoneOffset
import javax.crypto.spec.SecretKeySpec

/**
 * The saved copy holds only recent readings. A screen that asks for all of them says so offline, and
 * never that there are none. TWIN: iOS DossierMDTests/FailedReadEmptyStateTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class OnlyRecentReadingsTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private lateinit var repo: DossierMDRepository
    private val session = testSession(onboarding = mapOf("welcome" to "done", "measurements" to "done"))
    private val today: LocalDate = LocalDate.now(ZoneOffset.UTC)
    private val adult = """{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"sex":"male","birth_date":"1984-03-01"}"""
    private val child = """{"id":"mem-3","display_name":"Theo Ellison","sex":"male","birth_date":"${today.minusYears(3)}"}"""

    @Before fun setUp() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi().on("families/$FAMILY_ID/members", "[$adult,$child]").on("families/$FAMILY_ID/measurements", "[]")
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        repo = api.repository(vault)
    }

    @After fun tearDown() {
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }

    private fun goOffline(readings: String = "[]") {
        vault.setActiveScope(session.me.id, FAMILY_ID)
        vault.write(session.me.id, FAMILY_ID, VaultDatasets.MEMBERS, "[$adult,$child]")
        vault.write(session.me.id, FAMILY_ID, VaultDatasets.MEASUREMENTS, readings)
        OfflineState.markOffline(null)
    }

    private fun show(content: @Composable () -> Unit) = compose.renderScreen(heightDp = 900) { content() }
    private fun weight(memberId: String) =
        """[{"id":"w1","member_id":"$memberId","metric_type":"weight","unit":"kg","measured_at":"${today.minusDays(10)}T09:00:00+00:00","value":14.2,"canonical_value":14.2,"canonical_unit":"kg","canonical_status":"ready","canonical_version":1,"source":"manual"}]"""

    @Test fun growthNeverTellsAnAdultOfflineThatThereAreNoChildhoodReadings() {
        goOffline(weight("mem-1"))
        show { GrowthScreen(repo, session, preselectMemberId = "mem-1") }
        compose.awaitText("Growth curves stop at age 20. $ONLY_RECENT_READINGS")
        assertEquals(0, compose.countOf("there are no readings"))
        compose.capture("growth-adult-offline")
    }

    @Test fun growthSaysOfflineThatAChildsChartHoldsOnlyRecentReadings() {
        goOffline(weight("mem-3"))
        show { GrowthScreen(repo, session, preselectMemberId = "mem-3") }
        compose.awaitText(ONLY_RECENT_READINGS)
        compose.awaitText("14.2 kg")
        compose.capture("growth-child-offline")
    }

    @Test fun growthWithNoSavedReadingSpeaksOnlyOfThisDevice() {
        goOffline()
        show { GrowthScreen(repo, session, preselectMemberId = "mem-3") }
        compose.awaitText("No weight-for-age readings saved on this device.")
        assertEquals(0, compose.countOf("in range yet"))
    }

    @Test fun growthOnlineStillSaysThereAreNone() {
        show { GrowthScreen(repo, session, preselectMemberId = "mem-3") }
        compose.awaitText("No weight-for-age readings in range yet.")
        assertEquals(0, compose.countOf(ONLY_RECENT_READINGS))
    }

    @Test fun theReadingsTableNeverSaysNoneOffline() {
        val vm = compose.loggedInTestViewModel(repo, session)
        goOffline()
        ActivePerson.memberId = "mem-1"
        show { MeasurementDataScreen(vm, session) }
        compose.awaitText(ONLY_RECENT_READINGS)
        compose.awaitText("0 saved readings")
        assertEquals(0, compose.countOf("No readings."))
        compose.capture("measurement-data-offline")
    }

    @Test fun aPeopleCardNeverSaysNoneYetOffline() = runBlocking {
        val person = MemberDto(id = "mem-1", display_name = "Robert Ellison")
        assertEquals("None yet", readPeoplePrimary(repo, FAMILY_ID, person, "weight", session.me).value)
        goOffline()
        assertTrue(runCatching { readPeoplePrimary(repo, FAMILY_ID, person, "weight", session.me) }.isFailure)
        goOffline(weight("mem-1"))
        assertEquals("14.2 kg", readPeoplePrimary(repo, FAMILY_ID, person, "weight", session.me).value)
    }
}
