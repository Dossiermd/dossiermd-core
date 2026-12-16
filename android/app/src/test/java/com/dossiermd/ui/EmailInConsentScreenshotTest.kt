package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class EmailInConsentScreenshotTest {
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi().strict()
    private lateinit var repo: DossierMDRepository

    @Before fun setup() {
        OfflineState.markOnline()
        android.os.SystemClock.setCurrentTimeMillis(java.time.Instant.parse("2026-10-19T12:00:00Z").toEpochMilli())
    }
    @After fun cleanup() {
        try { if (::repo.isInitialized) compose.clearSessionStore(repo.tokens) }
        finally { api.stop(); OfflineState.markOnline() }
    }

    private fun capture(state: String, width: Int, theme: ThemeMode, highContrast: Boolean, scale: Float, name: String) {
        api.on("me/inbound-address", emailInFixture(available = state != "unavailable", stale = state == "re-consent"))
            .on("me/trusted-senders", "[]")
        repo = api.repository()
        compose.runSessionIo { repo.tokens.save(TokenPair("access", "refresh")) }
        // Large phone text needs room for the state notice and the complete action group.
        val height = if (width < 600 && scale > 1f) 1200 else 900
        compose.renderScreen(widthDp = width, heightDp = height, fontScale = scale) {
            DossierMDTheme(mode = theme, highContrast = highContrast) {
                ScreenColumn("Settings") { EmailInSettings(repo, testSession().copy(featureFlags = mapOf("email_in" to true)), {}, onOpenInbox = {}) }
            }
        }
        compose.awaitText(EMAIL_IN_TEST_DISCLOSURE)
        compose.waitUntil(10_000) { api.requests.contains("GET me/trusted-senders") }
        compose.awaitNoLoader()
        if (state == "unavailable") {
            compose.onNodeWithText(EMAIL_IN_UNAVAILABLE_NOTE).assertExists()
            compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).assertDoesNotExist()
            compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).assertDoesNotExist()
            compose.onNodeWithText("Retry").performScrollTo().assertIsDisplayed()
        } else {
            if (state == "re-consent") compose.onNodeWithText(EMAIL_IN_PAUSED_NOTE).assertExists()
            compose.onNodeWithText(EMAIL_IN_CONSENT_LABEL).performScrollTo().assertIsDisplayed().assertIsOff().assertHeightIsAtLeast(48.dp)
            compose.onAllNodes(isToggleable(), useUnmergedTree = true).assertCountEquals(1)
            compose.onNodeWithText(EMAIL_IN_ENABLE_LABEL).performScrollTo().assertIsDisplayed().assertIsNotEnabled()
            compose.onNodeWithText(EMAIL_IN_NOT_NOW).performScrollTo().assertIsDisplayed()
        }
        compose.onNodeWithText("Open Inbox").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("Copy Your address").assertDoesNotExist()
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
        api.assertNoUnmatchedRequests()
        val stateNote = when (state) {
            "unavailable" -> EMAIL_IN_UNAVAILABLE_NOTE
            "re-consent" -> EMAIL_IN_PAUSED_NOTE
            else -> EMAIL_IN_SETUP_OFF_NOTE
        }
        // Frame the state, not the card heading. Recheck after the LAST scroll so screenshots
        // cannot pass by showing the notice and its controls at different scroll positions.
        compose.onNodeWithText(stateNote).performScrollTo()
        val controls = if (state == "unavailable") listOf("Retry")
            else listOf(EMAIL_IN_CONSENT_LABEL, EMAIL_IN_ENABLE_LABEL, EMAIL_IN_NOT_NOW)
        (listOf(stateNote, "Open Inbox") + controls + if (state == "re-consent") listOf("Turn off") else emptyList()).forEach(::assertInFrame)
        compose.captureExact(name)
    }

    private fun assertInFrame(label: String) {
        val node = compose.onNodeWithText(label).assertIsDisplayed()
        val bounds = node.getUnclippedBoundsInRoot()
        val frame = compose.onRoot().getUnclippedBoundsInRoot()
        Assert.assertTrue("Clipped capture content: $label", bounds.left >= frame.left && bounds.top >= frame.top && bounds.right <= frame.right && bounds.bottom <= frame.bottom)
    }

    @Test fun EmailInConsentPhoneLight() = capture("consent", 412, ThemeMode.LIGHT, false, 1f, "email-in-consent-phone-light")
    @Test fun EmailInConsentPhoneLightLarge() = capture("consent", 412, ThemeMode.LIGHT, false, 2f, "email-in-consent-phone-light-large")
    @Test fun EmailInConsentPhoneDark() = capture("consent", 412, ThemeMode.DARK, false, 1f, "email-in-consent-phone-dark")
    @Test fun EmailInConsentPhoneDarkLarge() = capture("consent", 412, ThemeMode.DARK, false, 2f, "email-in-consent-phone-dark-large")
    @Test fun EmailInConsentPhoneHighContrast() = capture("consent", 412, ThemeMode.LIGHT, true, 1f, "email-in-consent-phone-high-contrast")
    @Test fun EmailInConsentPhoneHighContrastLarge() = capture("consent", 412, ThemeMode.LIGHT, true, 2f, "email-in-consent-phone-high-contrast-large")
    @Test fun EmailInConsentTabletLight() = capture("consent", 840, ThemeMode.LIGHT, false, 1f, "email-in-consent-tablet-light")
    @Test fun EmailInConsentTabletLightLarge() = capture("consent", 840, ThemeMode.LIGHT, false, 2f, "email-in-consent-tablet-light-large")
    @Test fun EmailInConsentTabletDark() = capture("consent", 840, ThemeMode.DARK, false, 1f, "email-in-consent-tablet-dark")
    @Test fun EmailInConsentTabletDarkLarge() = capture("consent", 840, ThemeMode.DARK, false, 2f, "email-in-consent-tablet-dark-large")
    @Test fun EmailInConsentTabletHighContrast() = capture("consent", 840, ThemeMode.LIGHT, true, 1f, "email-in-consent-tablet-high-contrast")
    @Test fun EmailInConsentTabletHighContrastLarge() = capture("consent", 840, ThemeMode.LIGHT, true, 2f, "email-in-consent-tablet-high-contrast-large")
    @Test fun EmailInReConsentPhoneLight() = capture("re-consent", 412, ThemeMode.LIGHT, false, 1f, "email-in-re-consent-phone-light")
    @Test fun EmailInReConsentPhoneLightLarge() = capture("re-consent", 412, ThemeMode.LIGHT, false, 2f, "email-in-re-consent-phone-light-large")
    @Test fun EmailInReConsentPhoneDark() = capture("re-consent", 412, ThemeMode.DARK, false, 1f, "email-in-re-consent-phone-dark")
    @Test fun EmailInReConsentPhoneDarkLarge() = capture("re-consent", 412, ThemeMode.DARK, false, 2f, "email-in-re-consent-phone-dark-large")
    @Test fun EmailInReConsentPhoneHighContrast() = capture("re-consent", 412, ThemeMode.LIGHT, true, 1f, "email-in-re-consent-phone-high-contrast")
    @Test fun EmailInReConsentPhoneHighContrastLarge() = capture("re-consent", 412, ThemeMode.LIGHT, true, 2f, "email-in-re-consent-phone-high-contrast-large")
    @Test fun EmailInReConsentTabletLight() = capture("re-consent", 840, ThemeMode.LIGHT, false, 1f, "email-in-re-consent-tablet-light")
    @Test fun EmailInReConsentTabletLightLarge() = capture("re-consent", 840, ThemeMode.LIGHT, false, 2f, "email-in-re-consent-tablet-light-large")
    @Test fun EmailInReConsentTabletDark() = capture("re-consent", 840, ThemeMode.DARK, false, 1f, "email-in-re-consent-tablet-dark")
    @Test fun EmailInReConsentTabletDarkLarge() = capture("re-consent", 840, ThemeMode.DARK, false, 2f, "email-in-re-consent-tablet-dark-large")
    @Test fun EmailInReConsentTabletHighContrast() = capture("re-consent", 840, ThemeMode.LIGHT, true, 1f, "email-in-re-consent-tablet-high-contrast")
    @Test fun EmailInReConsentTabletHighContrastLarge() = capture("re-consent", 840, ThemeMode.LIGHT, true, 2f, "email-in-re-consent-tablet-high-contrast-large")
    @Test fun EmailInUnavailablePhoneLight() = capture("unavailable", 412, ThemeMode.LIGHT, false, 1f, "email-in-unavailable-phone-light")
    @Test fun EmailInUnavailablePhoneLightLarge() = capture("unavailable", 412, ThemeMode.LIGHT, false, 2f, "email-in-unavailable-phone-light-large")
    @Test fun EmailInUnavailablePhoneDark() = capture("unavailable", 412, ThemeMode.DARK, false, 1f, "email-in-unavailable-phone-dark")
    @Test fun EmailInUnavailablePhoneDarkLarge() = capture("unavailable", 412, ThemeMode.DARK, false, 2f, "email-in-unavailable-phone-dark-large")
    @Test fun EmailInUnavailablePhoneHighContrast() = capture("unavailable", 412, ThemeMode.LIGHT, true, 1f, "email-in-unavailable-phone-high-contrast")
    @Test fun EmailInUnavailablePhoneHighContrastLarge() = capture("unavailable", 412, ThemeMode.LIGHT, true, 2f, "email-in-unavailable-phone-high-contrast-large")
    @Test fun EmailInUnavailableTabletLight() = capture("unavailable", 840, ThemeMode.LIGHT, false, 1f, "email-in-unavailable-tablet-light")
    @Test fun EmailInUnavailableTabletLightLarge() = capture("unavailable", 840, ThemeMode.LIGHT, false, 2f, "email-in-unavailable-tablet-light-large")
    @Test fun EmailInUnavailableTabletDark() = capture("unavailable", 840, ThemeMode.DARK, false, 1f, "email-in-unavailable-tablet-dark")
    @Test fun EmailInUnavailableTabletDarkLarge() = capture("unavailable", 840, ThemeMode.DARK, false, 2f, "email-in-unavailable-tablet-dark-large")
    @Test fun EmailInUnavailableTabletHighContrast() = capture("unavailable", 840, ThemeMode.LIGHT, true, 1f, "email-in-unavailable-tablet-high-contrast")
    @Test fun EmailInUnavailableTabletHighContrastLarge() = capture("unavailable", 840, ThemeMode.LIGHT, true, 2f, "email-in-unavailable-tablet-high-contrast-large")
}
