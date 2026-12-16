package com.dossiermd.ui

import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ConnectionCodeScreenshotTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val path = "units/$FAMILY_ID/connection-code"
    @Before fun setup() {
        OfflineState.markOnline()
        DateFormatPrefs.timeZone = "Europe/London"
        DateFormatPrefs.dateStyle = "dmy"; DateFormatPrefs.timeStyle = "h24"
        api = FakeApi().on("units/$FAMILY_ID/connections", "[]")
            .onMethod(path, "GET", """{"exists":true,"expires_at":"2099-11-17T12:00:00Z","revoked_at":null}""")
            .onMethod(path, "POST", """{"code":"DC1-0123-4567-89AB-CDEF-GHJK","expires_at":"2099-11-17T12:00:00Z"}""", 201)
    }
    @After fun teardown() { api.stop(); DateFormatPrefs.timeZone = null; DateFormatPrefs.dateStyle = "auto"; DateFormatPrefs.timeStyle = "auto" }

    @Test fun metadataOnlyRevisitHasNoRawCode() {
        val repo = api.repository()
        compose.renderScreen(heightDp = 1300) { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.awaitText(CONNECTION_COPY.getValue("revisit"))
        Assert.assertEquals(0, compose.countOf("Copy code"))
        compose.capture("screen-connection-code-revisit")
    }
    @Test fun issuedCodeAndStopConfirmationAtLargeText() {
        api.onMethod(path, "GET", """{"exists":false}""")
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 1.3f, heightDp = 1600) { ConnectionsScreen(repo, testSession()) }
        compose.onNodeWithText("Connect with a relative").performScrollTo().performClick()
        compose.awaitText("Create code")
        compose.waitUntil(5_000) { runCatching { compose.onNodeWithText("Create code").assertIsEnabled(); true }.getOrDefault(false) }
        compose.onNodeWithText("Create code").performScrollTo().performClick()
        compose.awaitText("DC1-0123-4567-89AB-CDEF-GHJK")
        // The taps on "Connect with a relative" and "Create code" leave ripples that fade on wall time,
        // so without this the capture's phase followed how long the code request took (a CI flake).
        compose.settlePlatformRipples()
        compose.capture("screen-connection-code-issued-dark-large")
        compose.onNodeWithText("Stop sharing this code").performScrollTo().performClick()
        compose.settlePlatformRipples()
        compose.captureDialog("dialog-connection-code-stop-dark-large")
    }
    @Test fun memberHasNoDiscoveryTools() {
        val repo = api.repository()
        compose.renderScreen { ConnectionsScreen(repo, testSession(role = "member")) }
        compose.awaitText("No connections yet.")
        Assert.assertFalse(api.requests.any { it.contains("connection-code") })
        compose.capture("screen-connections-member")
    }
}
