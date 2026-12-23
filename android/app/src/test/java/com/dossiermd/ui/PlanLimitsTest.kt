package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.UsageOut
import com.google.gson.Gson
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PlanLimitsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val earlyAccessUsageJson = """{"members_used":2,"member_seats":3,"users_used":1,"user_seats":null,"storage_used_bytes":1024,"storage_quota_bytes":0,"preferred_taxonomy":"icd10","billing_enabled":false,"plan_summary":{"mode":"early_access","display_name":"Early access","included_features":[{"key":"measurements","label":"Measurements"}],"excluded_features":[{"key":"voice","label":"Voice — unavailable on this instance"}],"upgrade_available":false,"manage_available":false}}"""
    @Before fun setup() {
        api = FakeApi().on("families/$FAMILY_ID/usage", earlyAccessUsageJson)
            .on("families/$FAMILY_ID/memberships", "[]")
    }
    @After fun teardown() { api.stop() }
    @Test fun earlyAccessPlanIsReadableAndHasNoBillingPromise() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { PlanLimitsScreen(vm, testSession(role = "viewer"), {}, {}) }
        compose.awaitText("Early access")
        compose.onNodeWithText("Measurements").assertExists()
        compose.onNodeWithText("Voice — unavailable on this instance").assertExists()
        compose.onNodeWithText("Manage billing").assertDoesNotExist()
        compose.onNodeWithText("Owner manages billing", substring = true).assertDoesNotExist()
        assertTrue(api.requests.none { it.contains("/billing") })
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun missingUnknownAndDisabledModesNeverGrantPurchaseCapability() {
        val base = Gson().fromJson(earlyAccessUsageJson, UsageOut::class.java)
        assertEquals("Plan details unavailable", planSummaryTitle(base.copy(plan_summary = null)))
        for (mode in listOf<String?>(null, "future", "early_access", "self_hosted")) {
            val u = base.copy(billing_enabled = true, plan_summary = base.plan_summary!!.copy(mode = mode, upgrade_available = true, manage_available = true))
            assertFalse(planCanUpgrade(u)); assertFalse(planCanManage(u))
            if (mode == null || mode == "future") assertEquals("Plan details unavailable", planSummaryTitle(u))
        }
        val billing = base.copy(billing_enabled = true, plan_summary = base.plan_summary!!.copy(mode = "billing", upgrade_available = true, manage_available = true))
        assertTrue(planCanUpgrade(billing)); assertTrue(planCanManage(billing))
        assertFalse(planCanUpgrade(billing.copy(billing_enabled = false)))
        assertFalse(planCanManage(billing.copy(plan_summary = billing.plan_summary!!.copy(manage_available = false))))
    }
    @Test fun billingInstantsUseAccountDatesAcrossDstAndFractionalOffsets() {
        val previousDevice = java.util.TimeZone.getDefault()
        val previousZone = DateFormatPrefs.timeZone
        val previousStyle = DateFormatPrefs.dateStyle
        val base = Gson().fromJson(earlyAccessUsageJson, UsageOut::class.java)
        val billing = base.copy(billing_enabled = true, plan = "family", plan_summary = base.plan_summary!!.copy(mode = "billing"))
        java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("America/Los_Angeles"))
        DateFormatPrefs.dateStyle = "dmy"
        try {
            for ((zone, instant, day) in listOf(
                Triple("Europe/London", "2026-03-28T23:30:00Z", "28/03/2026"),
                Triple("Europe/London", "2026-03-29T23:30:00Z", "30/03/2026"),
                Triple("Europe/London", "2026-10-24T23:30:00Z", "25/10/2026"),
                Triple("Europe/London", "2026-10-25T23:30:00Z", "25/10/2026"),
                Triple("Asia/Kathmandu", "2026-10-24T18:30:00Z", "25/10/2026"),
                Triple("America/New_York", "2026-10-25T00:30:00Z", "24/10/2026"),
                Triple("Europe/London", "2026-10-25T00:30:00+01:00", "25/10/2026"),
            )) {
                DateFormatPrefs.timeZone = zone
                assertEquals(day, planBillingDate(instant))
                assertEquals("Trial ends $day", planUsageStatus(billing.copy(plan_status = "trialing", trial_ends_at = instant)))
                assertEquals("Renews $day", planUsageStatus(billing.copy(plan_status = "active", current_period_end = instant)))
                assertEquals("Ends $day", planUsageStatus(billing.copy(plan_status = "active", current_period_end = instant, cancel_at_period_end = true)))
            }
            assertNull(planBillingDate(null)); assertNull(planBillingDate("")); assertNull(planBillingDate("not-a-timestamp"))
        } finally {
            java.util.TimeZone.setDefault(previousDevice); DateFormatPrefs.timeZone = previousZone; DateFormatPrefs.dateStyle = previousStyle
        }
    }
    @Test fun sharedCardRendersAllThreeAccountDateBranches() {
        val previousZone = DateFormatPrefs.timeZone; val previousStyle = DateFormatPrefs.dateStyle
        DateFormatPrefs.timeZone = "Asia/Kathmandu"; DateFormatPrefs.dateStyle = "dmy"
        try {
            val base = Gson().fromJson(earlyAccessUsageJson, UsageOut::class.java)
            val billing = base.copy(billing_enabled = true, plan_summary = base.plan_summary!!.copy(mode = "billing"), trial_ends_at = "2026-10-24T18:30:00Z", current_period_end = "2026-10-24T18:30:00Z")
            compose.renderScreen {
                ScreenColumn("Dates") {
                    for ((status, cancel) in listOf("trialing" to false, "active" to false, "active" to true)) {
                        PlanSummaryCard(Result.success(billing.copy(plan_status = status, cancel_at_period_end = cancel)), {})
                    }
                }
            }
            compose.onNodeWithText("Trial ends 25/10/2026").assertExists()
            compose.onNodeWithText("Renews 25/10/2026").assertExists()
            compose.onNodeWithText("Ends 25/10/2026").assertExists()
        } finally { DateFormatPrefs.timeZone = previousZone; DateFormatPrefs.dateStyle = previousStyle }
    }
}
