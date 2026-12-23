package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.PlanFeatureOut
import com.dossiermd.data.UsageOut
import com.dossiermd.data.UsagePlanSummaryOut
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.assertTrue
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

// Twins: web PlanLimits.test.tsx ↔ iOS PlanFeatureHighlightsTests.
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PlanFeatureHighlightsTest {
    @get:Rule val compose = createComposeRule()

    @Test fun bothEmptyHidesTheWholeSection() = checkHighlights(false, false)
    @Test fun includedOnlyHidesTheExcludedHeading() = checkHighlights(true, false)
    @Test fun excludedOnlyHidesTheIncludedHeading() = checkHighlights(false, true)
    @Test fun bothPopulatedShowsBothHeadingsAndLists() = checkHighlights(true, true)

    private fun renderHighlights(
        included: Boolean, excluded: Boolean, billing: Boolean = false,
        onOpenSupport: (() -> Unit)? = null,
    ) {
        val usage = UsageOut(
            billing_enabled = billing,
            plan_summary = UsagePlanSummaryOut(
                mode = if (billing) "billing" else "early_access",
                display_name = if (billing) "Family plan" else "Early access",
                included_features = if (included) listOf(
                    PlanFeatureOut("measurements", "Measurements"),
                    PlanFeatureOut("documents", "Documents"),
                ) else emptyList(),
                excluded_features = if (excluded) listOf(
                    PlanFeatureOut("voice", "Voice — unavailable on this instance"),
                    PlanFeatureOut("caregiver", "Caregiver overview — Not included in this plan"),
                ) else emptyList(),
            ),
        )
        compose.renderScreen {
            ScreenColumn("Plan & limits") {
                PlanSummaryCard(Result.success(usage), {}, summary = true, onOpenSupport = onOpenSupport)
            }
        }
    }

    private fun checkHighlights(included: Boolean, excluded: Boolean) {
        renderHighlights(included, excluded)
        compose.onNodeWithText("Early access").assertExists()
        compose.onNodeWithText("Backup and export are available on every plan.").assertExists()
        for ((label, shown) in listOf(
            "Feature highlights" to (included || excluded),
            "Included" to included,
            "Measurements" to included,
            "Documents" to included,
            "Not included or unavailable" to excluded,
            "Voice — unavailable on this instance" to excluded,
            "Caregiver overview — Not included in this plan" to excluded,
        )) {
            if (shown) compose.onNodeWithText(label).performScrollTo().assertIsDisplayed()
            else compose.onNodeWithText(label).assertDoesNotExist()
        }
    }

    @Test fun emptyHighlightsKeepBillingSupportAvailable() {
        var opened = false
        renderHighlights(false, false, billing = true, onOpenSupport = { opened = true })
        compose.onNodeWithText("Feature highlights").assertDoesNotExist()
        compose.onNodeWithText("Contact support for plan help.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Contact support").performScrollTo().performClick()
        assertTrue(opened)
    }
}
