package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.UsageOut
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import java.io.IOException
import java.time.LocalDate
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

/**
 * Known-offline, through the REAL shell: the routes whose datasets now ride the vault open with
 * their saved history instead of the "Internet connection required" wall, and start no request.
 * Companion to [OfflineRouteGateTest] (the pure allowlist) and [OfflineResponsivenessTest].
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class OfflineDomainRoutesTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private val today: LocalDate = LocalDate.now(displayZone())

    @Before fun setup() {
        ActivePerson.memberId = null; PendingAdd.target = null; PendingNav.route = null
        api = FakeApi().strict()
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 5 }, "AES") }
        seedBaseVault()
        OfflineState.markOffline(123L)
    }

    @After fun teardown() {
        try { api.assertNoUnmatchedRequests() }
        finally { OfflineState.markOnline(); api.stop(); ActivePerson.memberId = null; PendingAdd.target = null; PendingNav.route = null }
    }

    private fun seedBaseVault() {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
        vault.write("user-1", FAMILY_ID, VaultDatasets.NOTIFICATIONS, "[]")
        vault.write("user-1", FAMILY_ID, VaultDatasets.RECORDS, """{"rows":[],"complete":true}""")
        listOf(VaultDatasets.MEASUREMENTS, VaultDatasets.SUPPLEMENTS, VaultDatasets.SUPPLEMENT_INTAKES,
            VaultDatasets.DOSES, VaultDatasets.SLEEP_ENTRIES, VaultDatasets.EVENTS).forEach { vault.write("user-1", FAMILY_ID, it, "[]") }
    }

    /** A real view model whose tokenless restore has settled, then the snapshot re-seeded (restore clears it). */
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

    private fun assertOpenedFromTheVault() {
        compose.onNodeWithText("Internet connection required").assertDoesNotExist()
        assertTrue("Known-offline route started requests: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun soloPeopleRouteOpensThePersonPageFromTheSavedRoster() {
        val vm = offlineViewModel()
        // A 1-seat unit: the People route IS the person's page (AppRoot redirects to person/{memberId}).
        // People left the bar, but the route still answers search and deep links.
        val solo = testSession(usage = UsageOut(members_used = 1, member_seats = 1, users_used = 1, user_seats = 1))
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(solo), foregroundServices = false, initialDestination = Dest.People.route)
        }
        compose.awaitText("Robert Ellison")
        compose.onNodeWithText("Couldn't load this person's profile.").assertDoesNotExist()
        assertOpenedFromTheVault()
        assertEquals("mem-1", ActivePerson.memberId)
    }

    /** The way a one-person unit reaches its profile now: Records' profile row, offline. */
    @Test fun soloRecordsProfileRowOpensThePersonPageFromTheSavedRoster() {
        val vm = offlineViewModel()
        val solo = testSession(usage = UsageOut(members_used = 1, member_seats = 1, users_used = 1, user_seats = 1))
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(solo), foregroundServices = false, initialDestination = RECORDS_ROUTE)
        }
        compose.awaitText("Profile & emergency info")
        compose.onNodeWithText("Profile & emergency info").performScrollTo().performClick()
        compose.awaitText("Robert Ellison")
        compose.onNodeWithText("Couldn't load this person's profile.").assertDoesNotExist()
        assertOpenedFromTheVault()
        assertEquals("mem-1", ActivePerson.memberId)
    }

    @Test fun journalOpensWithItsVaultedEntries() {
        val vm = offlineViewModel {
            vault.write("user-1", FAMILY_ID, VaultDatasets.JOURNAL_ENTRIES, """[
                {"id":"j1","member_id":"mem-1","entry_date":"${today.minusDays(1)}","text":"Slept badly, headache by noon","mood":2,"tags":[],"record_ids":[]}]""")
        }
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false, initialDestination = "journal/mem-1")
        }
        // The saved days live behind the journal's history accordion, which opens closed, so open
        // it the way a reader would — the assertion is that the VAULT fed the list, not that the
        // list is expanded by default.
        compose.awaitText("History & mood insights")
        compose.onNodeWithText("History & mood insights", substring = true).performScrollTo().performClick()
        compose.awaitText("Slept badly, headache by noon")
        assertOpenedFromTheVault()
    }

    @Test fun conditionHubOpensFromTheVaultedLayoutAndLastData() {
        val vm = offlineViewModel {
            vault.write("user-1", FAMILY_ID, VaultDatasets.RECORDS,
                """{"complete":true,"rows":[{"id":"rec-1","member_id":"mem-1","record_type":"condition","title":"Migraine","occurred_on":"2024-01-10"}]}""")
            vault.write("user-1", FAMILY_ID, VaultDatasets.EPISODES, "[]")
            vault.write("user-1", FAMILY_ID, VaultDatasets.hubList("mem-1"),
                """[{"id":"migraine-hub","member_id":"mem-1","record_id":"rec-1","title":"Migraine tracking","tile_count":1}]""")
            vault.write("user-1", FAMILY_ID, VaultDatasets.hubLayout("migraine-hub"),
                """{"id":"migraine-hub","member_id":"mem-1","record_id":"rec-1","title":"Migraine tracking","version":1,"default_window":{"preset":"90d"},"tiles":[{"id":"note","kind":"note","text":"My saved migraine plan"}]}""")
            vault.write("user-1", FAMILY_ID, VaultDatasets.hubData("migraine-hub", "90d"),
                """{"window":{"start":"2026-08-01T00:00:00Z","end":"2026-09-28T23:59:59Z","preset":"90d"},"tz":"UTC","generated_at":"2026-09-28T12:00:00Z","tiles":[]}""")
        }
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false, initialDestination = "condition/rec-1")
        }
        compose.awaitText("My saved migraine plan")
        compose.awaitText("Saved view:")
        compose.onNodeWithText("Couldn't load this hub").assertDoesNotExist()
        assertOpenedFromTheVault()
    }

    @Test fun episodeHistoryReadsTheVaultWhenKnownOffline() = runBlocking {
        vault.write("user-1", FAMILY_ID, VaultDatasets.EPISODES,
            """[{"id":"e1","member_id":"mem-1","started_at":"2026-09-06T06:30:00Z","kind":"migraine"},{"id":"e2","member_id":"mem-2","started_at":"2026-09-06T07:00:00Z","kind":"headache"}]""")
        val repo = api.repository(vault)
        assertEquals(listOf("e1"), loadEpisodeHistory(repo, FAMILY_ID, "mem-1").items.map { it.id })
        assertTrue(api.requests.isEmpty())
    }

    @Test fun episodeHistoryWithoutASnapshotFailsLocallyRatherThanReadingEmpty() = runBlocking {
        val repo = api.repository(vault)
        val failure = runCatching { loadEpisodeHistory(repo, FAMILY_ID, "mem-1") }.exceptionOrNull()
        assertTrue("expected a transport failure, got $failure", failure is IOException)
        assertTrue(api.requests.isEmpty())
    }
}
