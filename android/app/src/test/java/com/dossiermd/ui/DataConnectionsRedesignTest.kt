package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.health.HealthConnectAccess
import com.dossiermd.ui.theme.ThemeMode
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DataConnectionsRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val integrationFlags = mapOf(
        "integration_health_connect" to true,
        "integration_oura" to true,
        "integration_file_import" to true,
    )
    private val source = """[{"id":"source-1","member_id":"mem-1","kind":"google_health","label":"Pixel 9 · Health Connect","reading_count":42,"last_synced_at":"2026-08-30T08:40:00Z"}]"""
    private val integration = """{"id":"wear-1","member_id":"mem-1","member_name":"Maya Ellison","provider":"oura","status":"active","reading_count":120,"last_synced_at":"2026-08-30T08:40:00Z"}"""
    private val incoming = """{"id":"incoming","status":"pending","direction":"incoming","other_family_id":"fam-2","other_family_name":"Harris household","relationship_label":"Maya's sister"}"""
    private val accepted = """{"id":"accepted","status":"accepted","direction":"outgoing","other_family_id":"fam-3","other_family_name":"Ellison relatives","relationship_label":"Robert's parents","created_at":"2026-01-15"}"""
    private val access = HealthConnectAccess(true, false, true, listOf("Steps", "Heart rate", "Resting heart rate", "Heart rate variability", "Weight", "Height", "Body fat", "Basal metabolic rate", "Blood pressure", "Oxygen saturation", "Body temperature", "Respiratory rate", "Blood glucose", "VO₂ max", "Sleep session", "Exercise session", "Distance", "Total calories burned", "Active calories burned", "Floors climbed", "Hydration").map { it to true })

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
        api.on("families/$FAMILY_ID/health-sources", source)
        api.on("families/$FAMILY_ID/measurements", "[]")
        api.on("families/$FAMILY_ID/integrations", "[$integration]")
        api.on("units/$FAMILY_ID/connections", "[$incoming,$accepted]")
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null }

    @Test fun healthLight() = health("screen-health-connect")
    @Test fun healthDark() = health("screen-health-connect-dark", ThemeMode.DARK)
    @Test fun healthLarge() {
        health("screen-health-connect-large-text", scale = 2f)
        compose.onNodeWithText("No reading in past 7 days (21)", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Blood pressure").performScrollTo().assertIsDisplayed()
    }
    @Test fun healthPartialPermissionIsHonest() {
        health(null, snapshot = access.copy(allPermissions = false, types = access.types.mapIndexed { i, p -> p.first to (i == 0) }))
        compose.shows("SOME PERMISSIONS GRANTED")
        compose.onNodeWithText("Not shared: blood pressure,", substring = true).assertExists()
        compose.capture("screen-health-connect-partial")
    }
    @Test fun healthMissingSelfDisablesSync() {
        health(null, self = null)
        compose.onNodeWithText("Sync now").assertIsNotEnabled()
        assertTrue(api.requests.none { it.contains("health-sources") })
    }
    @Test fun healthReadOnlyHasNoSyncAction() {
        health(null, role = "viewer")
        compose.onNodeWithText("Sync now").assertDoesNotExist()
        assertTrue(api.requests.none { it.startsWith("POST") })
    }
    private fun health(name: String?, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f,
                       snapshot: HealthConnectAccess = access, self: String? = "mem-1", role: String = "owner") {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = scale) {
            VitalsScreen(vm, testSession(role = role, selfMemberId = self), {}, accessReader = { snapshot })
        }
        compose.awaitText("What we read")
        if (self != null) { compose.awaitText("Total readings encrypted and filed"); compose.onNodeWithText("42").assertExists() }
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Loading recent readings…").fetchSemanticsNodes().isEmpty() }
        name?.let { compose.capture(it) }
    }

    @Test fun integrationsLight() = integrations("screen-integrations")
    @Test fun integrationsDark() = integrations("screen-integrations-dark", ThemeMode.DARK)
    @Test fun integrationsLarge() = integrations("screen-integrations-large-text", scale = 2f)
    @Test fun integrationsImportUsesRealCallback() {
        var opened = false
        integrations(null, onImport = { opened = true })
        compose.onNodeWithText("Import a file instead").performClick()
        assertTrue(opened)
    }
    @Test fun integrationsFailedRemovalRetainsSourceAndRetries() {
        val path = "families/$FAMILY_ID/integrations/wear-1"
        api.on(path, "{}", statusCode = 503)
        integrations(null)
        compose.onNodeWithText("Remove").performScrollTo().performClick()
        compose.onNodeWithText("Remove connection").performClick()
        compose.awaitText("Couldn't remove Oura. Try again.")
        // A failed write must keep the confirm dialog open, busy-disabled, with the error shown —
        // never silently close it as if nothing had gone wrong. Retrying re-uses the SAME dialog
        // (no need to reopen it via the outer "Remove" trigger).
        compose.onNodeWithText("Remove Oura?").assertExists()
        compose.onNodeWithText("Oura · Maya Ellison").assertExists()
        api.on(path, "{}")
        compose.onNodeWithText("Remove connection").performClick()
        compose.awaitText("Removed Oura connection.")
        compose.onNodeWithText("Remove Oura?").assertDoesNotExist()
        assertTrue(api.requests.count { it == "DELETE $path" } == 2)
    }
    @Test fun integrationsOperatorOffHidesPhonePermissionSurface() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            IntegrationsScreen(vm, testSession(featureFlags = integrationFlags + ("integration_health_connect" to false)))
        }
        compose.awaitText("Pixel 9 · Health Connect")
        compose.awaitText("Oura · Maya Ellison")
        compose.onNodeWithText("Manage in Health Connect").assertDoesNotExist()
        compose.onNodeWithText("0 apps at the last phone sync", substring = true).assertDoesNotExist()
    }
    @Test fun integrationsViewerCannotManageProvider() {
        integrations(null, role = "viewer")
        compose.onNodeWithText("Remove").assertDoesNotExist()
        compose.onNodeWithText("Sync now").assertDoesNotExist()
        compose.onNodeWithText("Import a file instead").assertDoesNotExist()
    }
    @Test fun integrationsCountGlucoseReadingsThatWereLost() {
        val repo = api.repository()
        val at = java.time.Instant.now().minusSeconds(60 * 60)
        runBlocking {
            com.dossiermd.notify.armBroadcast(repo.tokens)
            repeat(com.dossiermd.data.BUFFER_MAX + 12) {
                val reading = com.dossiermd.data.GlucoseReading(at.plusSeconds(it * 60L), 120.0)
                repo.tokens.appendCgmBroadcastReading(reading, at.toEpochMilli())
            }
            repo.tokens.setCgmGlanceAt(at.toEpochMilli())
        }
        try {
            val vm = testViewModel(repo)
            compose.renderScreen { IntegrationsScreen(vm, testSession(featureFlags = integrationFlags)) }
            compose.awaitText("Connect apps and devices")
            compose.onNodeWithText("Connect apps and devices").performScrollTo().performClick()
            compose.awaitText("12 readings could not be saved and were dropped, the latest on ")
            compose.awaitText("Last reading received ")
        } finally {
            // The DataStore is per process: a sign-in left here fails the cold start of later classes.
            runBlocking {
                repo.tokens.clearCgm()
                repo.tokens.clear()
            }
        }
    }
    // No back chevron on any of the three More · Data/System/Sharing leaves.
    @Test fun integrationsBackChevronCallsOnBack() {
        val vm = testViewModel(api.repository())
        var backCount = 0
        compose.renderScreen { IntegrationsScreen(vm, testSession(featureFlags = integrationFlags), onBack = { backCount++ }) }
        compose.awaitText("Oura · Maya Ellison")
        compose.onNodeWithContentDescription("Back").performClick()
        assertTrue(backCount == 1)
    }
    // Provenance the DTO already carries (HealthSourceOut.kind) is shown on the row.
    @Test fun registeredSourceShowsItsKindChip() {
        integrations(null)
        compose.onNodeWithText("Google Health").assertExists()
    }
    private fun integrations(name: String?, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f,
                             role: String = "owner", onImport: () -> Unit = {}) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = scale) {
            IntegrationsScreen(vm, testSession(role = role, featureFlags = integrationFlags), onImport)
        }
        compose.awaitText("Pixel 9 · Health Connect")
        compose.awaitText("Oura · Maya Ellison")
        name?.let { compose.capture(it) }
    }

    @Test fun connectionsLight() = connections("screen-connections")
    @Test fun connectionsDark() = connections("screen-connections-dark", ThemeMode.DARK)
    @Test fun connectionsLargeAndDisconnectDialog() {
        connections("screen-connections-large-text", scale = 2f)
        compose.onNodeWithText("Disconnect").performScrollTo().performClick()
        compose.awaitText("Keep & disconnect")
        compose.captureDialog("screen-connections-disconnect-large-text")
        compose.onNodeWithText("Keep & disconnect").assertIsDisplayed()
    }
    @Test fun disconnectDialogLight() = disconnectDialog("screen-connections-disconnect")
    @Test fun disconnectDialogDark() = disconnectDialog("screen-connections-disconnect-dark", ThemeMode.DARK)
    private fun disconnectDialog(name: String, theme: ThemeMode = ThemeMode.LIGHT) {
        connections(null, theme)
        compose.onNodeWithText("Disconnect").performScrollTo().performClick()
        // Keep their people and still take back the shares.
        compose.onNodeWithContentDescription("Also revoke records you shared with", substring = true).performScrollTo().performClick()
        compose.waitForIdle()
        compose.captureDialog(name)
    }
    @Test fun connectionAcceptFailureCanRetry() {
        val path = "connections/incoming/accept"
        api.on(path, "{}", statusCode = 503)
        connections(null)
        compose.onNodeWithText("Accept").performClick()
        compose.onNodeWithText("Accept & connect").performClick()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        api.on(path, incoming)
        compose.onNodeWithText("Accept & connect").performClick()
        compose.waitUntil(20_000) { api.requests.count { it == "POST $path" } == 2 }
    }
    @Test fun connectionDisconnectPreservesChosenModeAfterARefusal() {
        val path = "connections/accepted/revoke"
        api.on(path, """{"detail":"Not now"}""", statusCode = 422)
        connections(null)
        compose.onNodeWithText("Disconnect").performScrollTo().performClick()
        compose.onNodeWithText("Keep & disconnect").performClick()
        compose.waitUntil(20_000) { api.requests.count { it == "POST $path" } == 1 }
        compose.settleFakeApi()
        compose.onNodeWithText("Keep & disconnect").assertExists()
        api.on(path, accepted)
        compose.onNodeWithText("Keep & disconnect").performClick()
        compose.waitUntil(20_000) { api.requestUrls.count { it.contains("$path?") && it.contains("mode=preserve&revoke_shares=false") } == 2 }
    }
    @Test fun connectionViewerCannotAcceptOrDisconnect() {
        connections(null, role = "viewer")
        compose.onNodeWithText("Accept").assertDoesNotExist()
        compose.onNodeWithText("Disconnect").assertDoesNotExist()
    }
    // No back chevron on any of the three More · Data/System/Sharing leaves.
    @Test fun connectionsBackChevronCallsOnBack() {
        val repo = api.repository()
        var backCount = 0
        compose.renderScreen { ConnectionsScreen(repo, testSession(), onBack = { backCount++ }) }
        compose.awaitText("Ellison relatives")
        compose.onNodeWithContentDescription("Back").performClick()
        assertTrue(backCount == 1)
    }
    // Provenance the DTO already carries (ConnectionOut.created_at) is shown on the row.
    @Test fun acceptedConnectionShowsSinceDate() {
        connections(null)
        compose.onNodeWithText("Since", substring = true).assertExists()
    }
    private fun connections(name: String?, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, role: String = "owner") {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = scale) { ConnectionsScreen(repo, testSession(role = role)) }
        compose.awaitText("Harris household")
        compose.awaitText("Ellison relatives")
        name?.let { compose.capture(it) }
    }
}
