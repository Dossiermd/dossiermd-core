package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.ThemeMode
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PlanUsageRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val usage = """{"members_used":4,"member_seats":5,"users_used":2,"user_seats":3,"storage_used_bytes":2147483648,"storage_quota_bytes":10737418240,"preferred_taxonomy":"snomed","billing_enabled":true,"plan":"family","plan_status":"active","current_period_end":"2026-10-01T12:00:00Z","plan_summary":{"mode":"billing","display_name":"Family plan","included_features":[],"excluded_features":[],"upgrade_available":false,"manage_available":true}}"""
    @Before fun setup() {
        api = FakeApi()
        api.on("families/$FAMILY_ID/usage", usage)
        api.on("families/$FAMILY_ID/billing", "{}")
        api.on("families/$FAMILY_ID/memberships", """[{"user_id":"user-1","email":"robert@example.com","display_name":"Robert Ellison","role":"owner","is_self":true},{"user_id":"user-2","email":"maya@example.com","display_name":"Maya Ellison","role":"viewer"}]""")
    }
    @After fun teardown() = api.stop()
    @Test fun usageLight() = render("screen-plan-usage")
    @Test fun usageDark() = render("screen-plan-usage-dark", ThemeMode.DARK)
    @Test fun usageLarge() = render("screen-plan-usage-large-text", scale = 2f)
    @Test fun usageInviteRoutesWithoutPurchase() {
        var opened = false
        render(null, onInvite = { opened = true })
        compose.onNodeWithText("Invite a co-member").performClick()
        assertTrue(opened)
        compose.onNodeWithText("Change plan").assertDoesNotExist()
        assertTrue(api.requests.none { it.startsWith("POST") })
    }
    @Test fun usageFailureRetriesRealEndpoint() {
        api.on("families/$FAMILY_ID/usage", "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen { PlanUsageScreen(vm, testSession(), {}, {}) }
        compose.awaitText("Couldn't load usage.")
        api.on("families/$FAMILY_ID/usage", usage)
        compose.onNodeWithText("Retry usage").performClick()
        compose.awaitText("of 5")
    }
    @Test fun usageUnlimitedAndZeroRemainFactual() {
        api.on("families/$FAMILY_ID/usage", """{"members_used":7,"member_seats":0,"users_used":2,"storage_used_bytes":0,"storage_quota_bytes":0}""")
        api.on("families/$FAMILY_ID/memberships", "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen { PlanUsageScreen(vm, testSession(role = "viewer"), {}, {}) }
        compose.awaitText("Unlimited")
        compose.shows("7")
        compose.shows("Over allowance")
        compose.onNodeWithText("Invite a co-member").assertDoesNotExist()
        compose.awaitText("No users returned for this household.")
        compose.capture("screen-plan-usage-zero-unlimited")
    }
    // The Tracked people quota card gets the same trailing spare figure the Seats card
    // one row below already computes (usage fixture: members_used=4, member_seats=5).
    @Test fun trackedPeopleShowsItsOwnSpareFigureLikeTheSeatsCardBelowIt() {
        render(null)
        compose.onNodeWithText("1 spare", substring = false).assertExists()
    }

    // past_due/unpaid gets its own loud card naming the host, not a clause buried in
    // the muted header line.
    @Test fun pastDuePaymentIssueOffersSupportWithoutExternalPurchase() {
        api.on(
            "families/$FAMILY_ID/usage",
            usage.replace("\"plan_status\":\"active\"", "\"plan_status\":\"past_due\""),
        )
        val vm = testViewModel(api.repository())
        compose.renderScreen { PlanUsageScreen(vm, testSession(), {}, {}) }
        compose.awaitText("Payment issue")
        compose.onNodeWithText("Contact support for plan help.", substring = false).assertExists()
        compose.onNodeWithText("Manage your payment method", substring = true).assertDoesNotExist()
        // Not folded into the header's plan/renewal line any more: exactly the one
        // mention, the loud card's own title (`SectionCard`'s semantics text is now
        // natural case, so a bare `assertDoesNotExist` would also catch the card itself).
        compose.onAllNodesWithText("Payment issue", substring = true).assertCountEquals(1)
    }

    @Test fun storageQuotasUseReadableGigabytes() {
        assertEquals("2 GB", formatBytes(2_147_483_648))
        assertEquals("10 GB", formatBytes(10_737_418_240))
    }

    @Test fun referenceQuotaHierarchyUsesOneTrackedPeopleCard() {
        render(null)
        compose.onNodeWithText("Tracked people", substring = false).assertExists()
        compose.onNodeWithText("Users", substring = false).assertDoesNotExist()
    }

    @Test fun quotaFractionHandlesAllLimitsWithoutChangingReportedCounts() {
        assertNull(usageFraction(9, null))
        assertEquals(0f, usageFraction(0, 0))
        assertEquals(1f, usageFraction(9, 0))
        assertEquals(1f, usageFraction(12, 10))
        assertEquals(.5f, usageFraction(5, 10))
        assertEquals(1f, usageFraction(Long.MAX_VALUE, 1))
    }
    @Test fun billingStatusPreservesTrialCancellationAndPaymentMeaning() {
        val base = com.google.gson.Gson().fromJson(usage, UsageOut::class.java).copy(current_period_end = null, trial_ends_at = null)
        assertEquals("Trial", planUsageStatus(base.copy(plan_status = "trialing")))
        assertEquals("Active", planUsageStatus(base.copy(plan_status = "active")))
        assertEquals("Cancels at the end of this billing period", planUsageStatus(base.copy(plan_status = "active", cancel_at_period_end = true)))
        assertEquals("Subscription ended — on the free plan", planUsageStatus(base.copy(plan_status = "canceled")))
        assertNull(planUsageStatus(base.copy(billing_enabled = false, plan_status = "active")))
    }
    // past_due/unpaid gets its own loud card (PlanUsagePanel), not a clause folded into
    // the muted header line planUsageStatus feeds.
    @Test fun paymentIssueIsItsOwnSignalNotFoldedIntoTheHeaderLine() {
        val base = com.google.gson.Gson().fromJson(usage, UsageOut::class.java).copy(current_period_end = null, trial_ends_at = null)
        assertNull(planUsageStatus(base.copy(plan_status = "past_due")))
        assertNull(planUsageStatus(base.copy(plan_status = "unpaid")))
        assertTrue(planPaymentIssue(base.copy(plan_status = "past_due")))
        assertTrue(planPaymentIssue(base.copy(plan_status = "unpaid")))
        assertFalse(planPaymentIssue(base.copy(plan_status = "active")))
        assertFalse(planPaymentIssue(base.copy(billing_enabled = false, plan_status = "past_due")))
    }
    private fun render(name: String?, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, onInvite: () -> Unit = {}) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = scale) { PlanUsageScreen(vm, testSession(), {}, onInvite) }
        compose.awaitText("of 5")
        compose.awaitText("Maya Ellison")
        // The coding-system row left the quota stack. It is a
        // read-only settings VALUE, not a usage figure, and is now an editable picker in
        // Settings → Units, dates & time. The stack is storage → tracked people → seats.
        compose.onNodeWithText("SNOMED", substring = true).assertDoesNotExist()
        name?.let { compose.capture(it) }
    }
}
