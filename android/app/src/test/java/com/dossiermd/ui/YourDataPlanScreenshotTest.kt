package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class YourDataPlanScreenshotTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/memberships", "[]").on("families/$FAMILY_ID/exports", "[]")
    }
    @After fun teardown() { api.stop() }
    private fun plan(name: String, usage: UsageOut, width: Int = 390, dark: Boolean = false, large: Boolean = false, contrast: Boolean = false, failed: Boolean = false) {
        api.on("families/$FAMILY_ID/usage", Gson().toJson(usage), if (failed) 503 else 200)
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = width, theme = if (dark) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f, highContrast = contrast) {
            PlanLimitsScreen(vm, testSession(role = "viewer"), {}, {}, onOpenSupport = {})
        }
        compose.awaitText(if (failed) "Couldn't load usage." else planSummaryTitle(usage))
        compose.capture(name)
    }
    @Test fun earlyAccessPhone() = plan("portability-plan-early-phone-light", portabilityUsageStates()[0].copy(user_seats = null))
    @Test fun selfHostedTablet() {
        val u = portabilityUsageStates()[0]
        plan("portability-plan-selfhost-tablet-dark", u.copy(member_seats = null, user_seats = null, storage_quota_bytes = null, plan_summary = u.plan_summary!!.copy(mode = "self_hosted", display_name = "Self-hosted")), width = 840, dark = true)
    }
    @Test fun billingContrastLarge() {
        // A billing-mode plan also reads billing status; without it the settled capture shows a read failure.
        api.on("families/$FAMILY_ID/billing", """{"plan":"family","status":"past_due"}""")
        plan("portability-plan-billing-phone-contrast-large", portabilityUsageStates()[2].copy(plan_status = "past_due"), large = true, contrast = true)
        compose.onNodeWithText("Couldn't load payment details.").assertDoesNotExist()
    }
    @Test fun unavailableDarkLarge() = plan("portability-plan-unavailable-phone-dark-large", portabilityUsageStates()[3].copy(plan_summary = null), dark = true, large = true)
    @Test fun retryTablet() = plan("portability-plan-retry-tablet-light", portabilityUsageStates()[0], width = 840, failed = true)
    private fun data(name: String, width: Int = 390, dark: Boolean = false, large: Boolean = false, contrast: Boolean = false, advanced: Boolean = false, protect: Boolean = false) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = width, theme = if (dark) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f, highContrast = contrast) {
            DataExportScreen(vm, testSession(role = "member", usage = portabilityUsageStates()[0],
                featureFlags = mapOf("integration_file_import" to true, "support" to true)), onOpenSupport = {})
        }
        compose.onNodeWithText("Import data").assertExists()
        compose.onNodeWithText("Integrations").assertExists()
        compose.onNodeWithText("Download my archive").assertExists()
        compose.settleFakeApi()
        if (advanced) {
            // ExpandSection prefixes the title with its disclosure arrow.
            val disclosure = compose.onNode(hasText("Advanced — JSON and FHIR", substring = true) and hasClickAction())
            disclosure.performScrollTo().assertIsDisplayed().performClick()
            disclosure.assert(SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.StateDescription, "Expanded"))
            compose.onNodeWithText("JSON includes people, relationships, medical records and document metadata, without original file bytes.").assertExists()
            compose.onNodeWithText("FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.").assertExists()
        }
        if (protect) {
            compose.onNodeWithContentDescription("Protect with a passphrase").performScrollTo().performClick()
            compose.onNodeWithText("Archive passphrase").performScrollTo().performTextInput("correct horse battery")
            compose.onNode(hasText("I'll keep the file and its passphrase safe.") and isToggleable()).performScrollTo().performClick()
            compose.onNodeWithText("Download my archive").performScrollTo().assertIsEnabled()
        }
        if (contrast) compose.onNode(hasText("How restoring works", substring = true) and hasClickAction()).performScrollTo().performClick()
        if (contrast) compose.onNodeWithText("Contact support").performScrollTo().assertIsDisplayed()
        compose.capture(name)
    }
    @Test fun dataPhone() = data("portability-data-phone-light")
    @Test fun dataPhoneDarkProtected() = data("portability-data-phone-dark-protected", dark = true, protect = true)
    @Test fun dataTabletAdvanced() = data("portability-data-tablet-dark", width = 840, dark = true, advanced = true)
    @Test fun dataContrastLarge() = data("portability-data-phone-contrast-large", large = true, contrast = true)
}
