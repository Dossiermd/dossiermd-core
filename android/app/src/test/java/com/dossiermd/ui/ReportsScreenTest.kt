package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Regression coverage: deleting a saved report template used to fire on a bare
 *  `TextButton` tap with zero confirmation. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ReportsScreenTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val templatePath = "families/$FAMILY_ID/report-templates/t1"
    private val reportPath = "families/$FAMILY_ID/members/mem-1/report"
    private val schedulePath = "families/$FAMILY_ID/report-schedules/s1"

    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert"}]""")
            .on(
                "families/$FAMILY_ID/report-templates",
                """[{"id":"t1","member_id":"mem-1","name":"GP visit pack","sections":["profile"],"window_days":90,"created_at":"2026-08-24","selection_policy_version":"doctor-v1"}]""",
            )
            .on(
                "families/$FAMILY_ID/report-schedules",
                """[{"id":"s1","member_id":"mem-1","template_id":"t1","template_name":"Monthly wellness pack","recipient_email":"robert@example.test","cadence":"monthly","active":true,"password_set":true,"next_run_at":"2026-09-24","created_at":"2026-08-24"}]""",
            )
            .on(templatePath, "{}")
            .on(schedulePath, "{}")
            .on(reportPath, """{"member_name":"Robert · full history","generated_at":"2026-08-24","expires_at":"2026-09-24","sections":["profile"]}""")
    }

    @After fun teardown() { api.stop() }

    private fun openBuilder() {
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen { ReportsScreen(vm, testSession()) }
        compose.awaitText("GP visit pack")
        compose.onNodeWithText("Custom report").performClick()
        compose.awaitText("Robert · full history")
    }

    /** ReportsScreen → preview → ReportView → the actual hereditary rows carry onset. */
    @Test fun reportPreviewRendersExactApproximateAndUnknownOnset() {
        api.on(reportPath, """{
            "member_name":"Robert · full history","generated_at":"2026-10-16","expires_at":"2026-10-25",
            "sections":["hereditary"],"hereditary":[
              {"title":"Exact condition","relative_id":"r1","onset_age_years":42,"onset_age_precision":"years"},
              {"title":"Approximate condition","relative_id":"r2","onset_age_years":42,"onset_age_precision":"approximate"},
              {"title":"Unknown condition","relative_id":"r3","onset_age_years":null,"onset_age_precision":"unknown"}]}
        """)
        openBuilder()
        compose.onNodeWithText("Onset at age 42", substring = true).assertExists()
        compose.onNodeWithText("Onset around age 42", substring = true).assertExists()
        compose.onNodeWithText("Onset age unknown", substring = true).assertExists()
    }

    @Test fun deletingATemplateNeedsConfirmationBeforeItWrites() {
        openBuilder()
        compose.onNodeWithText("Delete").performScrollTo().performClick()
        // The tap must open a dialog, not delete immediately.
        Assert.assertFalse(api.requests.contains("DELETE $templatePath"))
        compose.onNodeWithText("Delete this template?").assertIsDisplayed()
        compose.onNodeWithText("GP visit pack").assertExists()

        compose.onNodeWithText("Delete template").performClick()
        compose.waitUntil(5_000) { api.requests.contains("DELETE $templatePath") }
    }

    @Test fun dismissingTheConfirmationLeavesTheTemplateInPlace() {
        openBuilder()
        compose.onNodeWithText("Delete").performScrollTo().performClick()
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText("GP visit pack").assertExists()
        Assert.assertFalse(api.requests.contains("DELETE $templatePath"))
    }

    @Test fun failedTemplateDeleteKeepsDialogOpenWithErrorThenRetrySucceeds() {
        api.on(templatePath, "{}", statusCode = 503)
        openBuilder()
        compose.onNodeWithText("Delete").performScrollTo().performClick()
        compose.onNodeWithText("Delete template").performClick()
        compose.awaitText("Could not delete the template. Try again.")
        // A failed write must keep the confirm dialog open, busy-disabled, with the error shown —
        // never silently close it (the old bug this guards: onConfirm cleared the flag BEFORE the
        // write even started).
        compose.onNodeWithText("Delete this template?").assertIsDisplayed()
        compose.onNodeWithText("GP visit pack").assertExists()
        api.on(templatePath, "{}")
        compose.onNodeWithText("Delete template").performClick()
        // Wait for the DIALOG to close, not just the network request to land: the request is
        // recorded server-side the instant it arrives, which can race the client's own
        // recomposition — a bare request-count check can pass before `confirmDelete` actually
        // flips, making a real "still open" bug look green.
        compose.waitUntil(5_000) {
            compose.onAllNodesWithText("Delete this template?").fetchSemanticsNodes().isEmpty()
        }
    }

    @Test fun deletingAScheduleNeedsConfirmationBeforeItWrites() {
        openBuilder()
        compose.onNodeWithText("Delete schedule").performScrollTo().performClick()
        Assert.assertFalse(api.requests.contains("DELETE $schedulePath"))
        compose.onNodeWithText("Delete this schedule?").assertIsDisplayed()
        compose.onNodeWithText("Monthly wellness pack").assertExists()

        compose.onAllNodesWithText("Delete schedule").onLast().performClick()
        compose.waitUntil(5_000) { api.requests.contains("DELETE $schedulePath") }
    }

    @Test fun policyPausedScheduleKeepsCleanupAndRequiresExplicitResume() {
        api.on("families/$FAMILY_ID/report-schedules",
            """[{"id":"s1","member_id":"mem-1","template_id":"t1","template_name":"Monthly wellness pack","recipient_email":"robert@example.test","cadence":"monthly","active":false,"password_set":true,"last_status":"policy_denied","next_run_at":"2026-09-24","created_at":"2026-08-24"}]""")
        api.onMethod(schedulePath, "PATCH", """{"detail":"feature not available"}""", statusCode = 404)
        openBuilder()
        compose.onNodeWithText(POLICY_DENIED_MESSAGE).assertExists()
        compose.onNodeWithText("Delete schedule").assertExists()
        Assert.assertFalse(api.requests.any { it.startsWith("PATCH") })
        compose.onNodeWithText("Resume").performScrollTo().performClick()
        compose.waitUntil(5_000) { compose.onAllNodesWithText(POLICY_DENIED_MESSAGE).fetchSemanticsNodes().size == 2 }
        Assert.assertEquals(1, api.requests.count { it == "PATCH $schedulePath" })
        compose.onNodeWithText("Resume").assertExists()
    }

    @Test fun failedScheduleDeleteKeepsDialogOpenWithErrorThenRetrySucceeds() {
        api.on(schedulePath, "{}", statusCode = 503)
        openBuilder()
        compose.onNodeWithText("Delete schedule").performScrollTo().performClick()
        compose.onAllNodesWithText("Delete schedule").onLast().performClick()
        compose.awaitText("Could not delete the schedule. Try again.")
        compose.onNodeWithText("Delete this schedule?").assertIsDisplayed()
        compose.onNodeWithText("Monthly wellness pack").assertExists()
        api.on(schedulePath, "{}")
        compose.onAllNodesWithText("Delete schedule").onLast().performClick()
        compose.waitUntil(5_000) {
            compose.onAllNodesWithText("Delete this schedule?").fetchSemanticsNodes().isEmpty()
        }
    }

    @Test fun manualSleepReportShowsLabelledFallbackAndCount() {
        api.on(reportPath, """{"member_name":"Robert · full history","generated_at":"2026-07-21","expires_at":"2026-08-21","sections":["sleep"],"sleep":{"nights_logged":3,"eligible_nights":0,"avg_in_bed_min":480,"in_bed_nights":3,"nights":[]}}""")
        openBuilder()
        compose.awaitText("Time in bed — asleep time not recorded · 8h")
        compose.onNodeWithText("0 eligible asleep nights · 3 timed nights").performScrollTo().assertIsDisplayed()
    }

    @Test fun cachedSleepReportWithholdsOldAsleepMean() {
        api.on(reportPath, """{"member_name":"Robert · full history","generated_at":"2026-07-21","expires_at":"2026-08-21","sections":["sleep"],"sleep":{"nights_logged":1,"avg_duration_min":480,"nights":[]}}""")
        openBuilder()
        compose.awaitText("Asleep time not recorded · —")
        compose.onNodeWithText("Avg time asleep", substring = true).assertDoesNotExist()
    }
}
