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

// Twin: iOS BillingEntryPointsTests.swift (same predicate name and vectors). A server with
// no billing shows no plan-status, payment, plan-support, referral or promo entry point on either
// plan mount, and no /billing route is called.
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class BillingEntryPointsTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val usagePath = "families/$FAMILY_ID/usage"
    private val billingPath = "families/$FAMILY_ID/billing"

    private fun usageJson(enabled: Boolean, mode: String?, name: String = "Server label") =
        """{"members_used":2,"member_seats":3,"users_used":1,"user_seats":2,"storage_used_bytes":1024,"storage_quota_bytes":2048,"preferred_taxonomy":"none","billing_enabled":$enabled,"plan":"family","plan_status":"past_due","plan_summary":""" +
            (if (mode == null) "null" else """{"mode":"$mode","display_name":"$name","included_features":[],"excluded_features":[],"upgrade_available":true,"manage_available":true}""") + "}"

    @Before fun setup() {
        // The billing routes would answer with every growth surface on: only the usage answer
        // may keep them off the screen.
        api = FakeApi().on("families/$FAMILY_ID/memberships", "[]")
            .on(billingPath, """{"plan":"family","status":"past_due","referral_enabled":true,"promo_enabled":true}""")
            .on("$billingPath/referral", """{"code":"ABCD2345","link":"https://example.test/r/ABCD2345","referrals":[]}""")
            .on("$billingPath/promo", """{"enrolled":true,"status":"active","checklist":[]}""")
    }
    @After fun teardown() { api.stop() }

    /** The shared vectors: (billing_enabled, plan_summary.mode) → shown. Keep in step with Swift. */
    @Test fun predicateVectors() {
        assertFalse(showsBillingEntryPoints(null))
        val vectors = listOf(
            Triple(false, null, false),
            Triple(true, null, false),
            Triple(false, "self_hosted", false),
            Triple(true, "self_hosted", false),
            Triple(false, "early_access", false),
            Triple(true, "early_access", false),
            Triple(false, "billing", false),
            Triple(true, "future", false),
            Triple(true, "billing", true),
        )
        for ((enabled, mode, shown) in vectors) {
            val u = Gson().fromJson(usageJson(enabled, mode), UsageOut::class.java)
            assertEquals("$enabled/$mode", shown, showsBillingEntryPoints(u))
            assertEquals("$enabled/$mode", shown, planCanUpgrade(u))
            assertEquals("$enabled/$mode", shown, planCanManage(u))
            assertEquals("$enabled/$mode", shown, planPaymentIssue(u))
        }
        // An absent field (an older server, or the core default) is off.
        assertFalse(showsBillingEntryPoints(Gson().fromJson("""{"plan_summary":{"mode":"billing","display_name":"x"}}""", UsageOut::class.java)))
    }

    private fun render(settings: Boolean) {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            if (settings) SettingsScreen(vm, testSession(), initialPanel = "plan")
            else PlanLimitsScreen(vm, testSession(), {}, {}, onOpenSupport = {})
        }
    }

    private val billingOnly = listOf(
        "Payment issue", "Contact support for plan help.", "Contact support",
        "Refer a family", "Your first 3 months on us", "Retry payment details",
    )

    private fun billingOff(settings: Boolean) {
        api.on(usagePath, usageJson(enabled = false, mode = "self_hosted", name = "Self-hosted"))
        render(settings)
        compose.awaitText("Self-hosted")
        compose.waitForIdle()
        for (text in billingOnly) compose.onNodeWithText(text).assertDoesNotExist()
        assertTrue(api.requests.toString(), api.requests.none { it.contains("/billing") })
    }
    @Test fun planScreenShowsNoBillingEntryPointWhenTheServerHasNoBilling() = billingOff(false)
    @Test fun settingsShowsNoBillingEntryPointWhenTheServerHasNoBilling() = billingOff(true)

    @Test fun billingOnStillShowsItsEntryPoints() {
        api.on(usagePath, usageJson(enabled = true, mode = "billing", name = "Family plan"))
        render(settings = false)
        compose.awaitText("Refer a family")
        compose.awaitText("Your first 3 months on us")
        compose.onNodeWithText("Payment issue").assertExists()
        compose.onNodeWithText("Contact support for plan help.").assertExists()
    }
}
