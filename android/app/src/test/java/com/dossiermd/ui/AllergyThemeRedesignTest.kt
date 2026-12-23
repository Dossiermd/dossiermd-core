package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Actual shell/navigation and severe allergy cards under the reference theme variants. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AllergyThemeRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]""")
        api.on("families/$FAMILY_ID/usage", "{}")
        api.on("families/$FAMILY_ID/records", """[
          {"id":"severe","member_id":"mem-1","record_type":"allergy","title":"Peanuts","body":"Carry prescribed medication","details":{"severity":"life-threatening","reaction":"Anaphylaxis"}},
          {"id":"mild","member_id":"mem-1","record_type":"allergy","title":"Pollen","details":{"severity":"mild","reaction":"Sneezing and itchy eyes"}},
          {"id":"food","member_id":"mem-1","record_type":"intolerance","title":"Lactose","details":{"reaction":"Digestive discomfort"}},
          {"id":"past","member_id":"mem-1","record_type":"allergy","title":"Childhood egg allergy","ended_on":"2020-01-01"}
        ]""")
    }
    @After fun close() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null }
    private fun render(name: String, mode: ThemeMode, contrast: Boolean, scale: Float = 1f) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = mode, fontScale = scale) {
            DossierMDTheme(mode = mode, highContrast = contrast) {
                MainShell(vm, AuthState.LoggedIn(testSession()), foregroundServices = false,
                    initialDestination = Dest.Allergies.route)
            }
        }
        compose.awaitText("Peanuts")
        compose.onNodeWithText("Emergency — severe allergies").assertIsDisplayed()
        compose.onNodeWithText("Peanuts").assertIsDisplayed()
        compose.capture(name)
        compose.onNodeWithText("Peanuts").performClick()
        // At phone width the detail is a pushed pane of labelled rows,
        // not a read-only AlertDialog whose only action was "Close". The treatment is labelled
        // rather than printed as a bare sentence, and the way back is the header chevron.
        compose.awaitText("WHAT TO DO")
        compose.onNodeWithText("Carry prescribed medication").assertExists()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Lactose").performScrollTo().assertIsDisplayed()
    }
    @Test fun darkAllergyEmergencyCard() = render("actual-shell-allergies-dark", ThemeMode.DARK, false)
    @Test fun highContrastAllergyEmergencyCard() = render("actual-shell-allergies-high-contrast", ThemeMode.LIGHT, true)
    @Test fun darkHighContrastAllergyEmergencyCard() = render("actual-shell-allergies-dark-high-contrast", ThemeMode.DARK, true)
    @Test fun enlargedHighContrastAllergyEmergencyCard() = render("actual-shell-allergies-large-high-contrast", ThemeMode.LIGHT, true, 2f)
}
