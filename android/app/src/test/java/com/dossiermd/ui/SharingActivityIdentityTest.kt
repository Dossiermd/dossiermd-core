package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SharingActivityIdentityTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val connections = "units/$FAMILY_ID/connections"
    private val audit = "families/$FAMILY_ID/audit"
    private val oldConnection = """{"id":"old-link","status":"accepted","direction":"outgoing","other_family_id":"other-family","other_family_name":"Previous household","relationship_label":"Relative"}"""
    private val activity = """[{"id":"old-entry","created_at":"2026-09-08T10:30:00Z","actor_type":"user","actor_label":"Previous account","action":"record_update","resource":"records/private","reason":"Previous private reason"}]"""
    @Before fun setup() { api = FakeApi() }
    @After fun cleanup() { api.stop() }

    @Test fun sameFamilyAccountChangeDropsDisconnectAndRetriesOnlyNewRoster() = connectionsReset(false)
    @Test fun sameAccountRoleChangeDropsDisconnectAndHidesManagementAtTwoTimesText() = connectionsReset(true)

    private fun connectionsReset(changeRole: Boolean) {
        api.on(connections, "[$oldConnection]")
        val session = mutableStateOf(testSession())
        val repo = api.repository()
        compose.renderScreen(theme = if (changeRole) ThemeMode.DARK else ThemeMode.LIGHT,
            fontScale = if (changeRole) 2f else 1f) { ConnectionsScreen(repo, session.value) }
        compose.awaitText("Previous household")
        compose.onNodeWithText("Disconnect", substring = false).performScrollTo().performClick()
        compose.onNode(isDialog()).assertExists()
        api.on(connections, "{}", statusCode = 403)
        compose.runOnIdle {
            session.value = if (changeRole) session.value.copy(role = "viewer")
                else session.value.copy(me = session.value.me.copy(id = "new-account"))
        }
        compose.awaitText("Retry connections")
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.onNodeWithText("Previous household").assertDoesNotExist()
        compose.capture(if (changeRole) "connections-identity-reset-dark-large" else "connections-identity-reset-light")
        val newConnection = oldConnection.replace("old-link", "new-link").replace("Previous household", "Current household")
        api.on(connections, "[$newConnection]", statusCode = 200)
        compose.onNodeWithText("Retry connections").performClick()
        compose.awaitText("Current household")
        compose.onNodeWithText("Previous household").assertDoesNotExist()
        if (changeRole) compose.onNodeWithText("Disconnect", substring = false).assertDoesNotExist()
        Assert.assertEquals(3, api.requests.count { it == "GET $connections" })
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }

    @Test fun sameFamilyAccountChangeDropsPrivateDetailBeforeReadRetry() = auditReset(false)
    @Test fun sameFamilyAccountChangeDropsExportConfirmationAtTwoTimesText() = auditReset(true)

    private fun auditReset(export: Boolean) {
        api.on(audit, activity)
        val session = mutableStateOf(testSession())
        val repo = api.repository()
        var exports = 0
        compose.renderScreen(theme = if (export) ThemeMode.DARK else ThemeMode.LIGHT,
            fontScale = if (export) 2f else 1f) {
            AuditScreen(repo, session.value, now = { Instant.parse("2026-09-08T18:00:00Z") }, onExportJson = { exports++ })
        }
        compose.awaitText("Record updated")
        compose.onNodeWithText(if (export) "Export" else "Record updated").performClick()
        compose.onNode(isDialog()).assertExists()
        if (!export) compose.onNodeWithText("Previous private reason").assertExists()
        api.on(audit, "{}", statusCode = 403)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "new-account")) }
        compose.awaitText("Could not load activity")
        compose.onNodeWithText(
            "Access to the activity log was rejected. Retry before showing audit details again.",
            substring = false,
        ).assertExists()
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.onNodeWithText("Previous private reason").assertDoesNotExist()
        compose.onNodeWithText("Previous account").assertDoesNotExist()
        compose.capture(if (export) "audit-identity-reset-dark-large" else "audit-identity-reset-light")
        api.on(audit, activity.replace("Previous account", "Current account").replace("record_update", "document_read"), statusCode = 200)
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("Document viewed")
        // The row subtitle is now "actor · reason", not the bare actor alone.
        compose.onNodeWithText("Current account", substring = true).assertExists()
        compose.onNodeWithText("Record updated").assertDoesNotExist()
        Assert.assertEquals(3, api.requests.count { it == "GET $audit" })
        Assert.assertEquals(0, exports)
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }
}
