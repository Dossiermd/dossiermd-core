package com.dossiermd.ui

import kotlinx.coroutines.async

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import okhttp3.mockwebserver.MockResponse
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

// Twins: web PlanLimits.test.tsx ↔ iOS PlanBillingTests.swift.
// Retry stays unresolved through delayed usage and billing, including another failure.
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PlanBillingTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val usagePath = "families/$FAMILY_ID/usage"
    private val billingPath = "families/$FAMILY_ID/billing"
    private val billingUsage = """{"members_used":2,"member_seats":3,"users_used":1,"user_seats":2,"storage_used_bytes":1024,"storage_quota_bytes":2048,"preferred_taxonomy":"none","billing_enabled":true,"plan":"family","plan_status":"past_due","plan_summary":{"mode":"billing","display_name":"Family plan","included_features":[],"excluded_features":[],"upgrade_available":false,"manage_available":true}}"""
    private val offUsage = billingUsage.replace("\"billing_enabled\":true", "\"billing_enabled\":false")
        .replace("\"mode\":\"billing\"", "\"mode\":\"early_access\"").replace("Family plan", "Early access")
    private val billing = """{"plan":"family","status":"active","trial_days":0,"trial_available":false,"has_customer":false,"referral_enabled":false,"promo_enabled":false}"""
    @Before fun setup() {
        api = FakeApi().on(usagePath, billingUsage).on("families/$FAMILY_ID/memberships", "[]")
    }
    @After fun teardown() { api.stop() }

    @Test fun confirmedSettingsUsagePublishesWithoutAnotherRead() = kotlinx.coroutines.runBlocking {
        val read = PlanRead()
        val repo = api.repository()
        api.on(usagePath, "{}")
        read.refresh(repo, testSession())
        val count = api.requests.size
        read.publishConfirmedUsage(com.dossiermd.data.UsageOut(digest_email_enabled = true))
        assertTrue(read.usage?.getOrNull()?.digest_email_enabled == true)
        assertEquals(count, api.requests.size)
    }

    @Test fun stalePlanReadCannotOverwriteConfirmedSettingsUsage() = kotlinx.coroutines.runBlocking {
        val read = PlanRead()
        val repo = api.repository()
        api.on(usagePath, """{"digest_email_enabled":false}""", bodyDelayMs = 400)
        val pending = async { read.refresh(repo, testSession()) }
        kotlinx.coroutines.withTimeout(3_000) {
            while (!api.requests.contains("GET $usagePath")) kotlinx.coroutines.delay(1)
        }
        read.publishConfirmedUsage(com.dossiermd.data.UsageOut(digest_email_enabled = true))
        pending.await()
        assertTrue(read.usage?.getOrNull()?.digest_email_enabled == true)
        assertEquals(1, api.requests.count { it == "GET $usagePath" })
    }

    private fun render(settings: Boolean) {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            if (settings) SettingsScreen(vm, testSession(), initialPanel = "plan")
            else PlanLimitsScreen(vm, testSession(), {}, {})
        }
    }
    private fun transition(settings: Boolean) {
        val reads = AtomicInteger()
        api.onMethodResponse(usagePath, "GET") {
            MockResponse().setHeader("Content-Type", "application/json")
                .setBody(if (reads.incrementAndGet() == 1) billingUsage else offUsage)
        }.on(billingPath, """{"detail":"Billing disabled"}""", 404)
        render(settings)
        compose.awaitText("Early access")
        compose.onNodeWithText("Family plan").assertDoesNotExist()
        compose.onNodeWithText("Payment issue").assertDoesNotExist()
        compose.onNodeWithText("Contact support for plan help.").assertDoesNotExist()
        compose.waitForIdle()
        assertEquals(2, reads.get())
        assertEquals(1, api.requests.count { it == "GET $billingPath" })
    }
    @Test fun planRefreshesUsageOnceOnBilling404() = transition(false)
    @Test fun settingsRefreshesUsageOnceOnBilling404() = transition(true)

    private fun outage(settings: Boolean) {
        api.on(billingPath, """{"detail":"Unavailable"}""", 503)
        render(settings)
        compose.awaitText("Couldn't load payment details.")
        compose.onNodeWithText("Family plan").assertExists()
        for (attempt in 2..3) {
            val usageGate = CountDownLatch(1)
            val billingGate = CountDownLatch(1)
            api.onMethodResponse(usagePath, "GET") {
                check(usageGate.await(15, TimeUnit.SECONDS)) { "Usage gate was not released" }
                MockResponse().setHeader("Content-Type", "application/json").setBody(billingUsage)
            }.onMethodResponse(billingPath, "GET") {
                check(billingGate.await(15, TimeUnit.SECONDS)) { "Billing gate was not released" }
                MockResponse().setHeader("Content-Type", "application/json")
                    .setResponseCode(if (attempt == 2) 503 else 200)
                    .setBody(if (attempt == 2) """{"detail":"Unavailable"}""" else billing)
            }.on("families/$FAMILY_ID/billing/promo", "{}")
            try {
                compose.waitUntil(5_000) {
                    compose.onAllNodes(hasText("Retry payment details") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
                }
                compose.onNodeWithText("Retry payment details").performScrollTo().performClick()
                compose.waitUntil(5_000) {
                    // A request-count poll alone does not drain Robolectric's main looper:
                    // apply Retry's state change and launch the refresh before checking IO.
                    compose.waitForIdle()
                    api.requests.count { it == "GET $usagePath" } == attempt
                }
                compose.onNodeWithText("Family plan").assertExists()
                compose.onNodeWithText("Couldn't load payment details.").assertExists()
                compose.onNodeWithText("Retry payment details").assertIsNotEnabled()
                assertEquals(attempt - 1, api.requests.count { it == "GET $billingPath" })
                usageGate.countDown()
                compose.waitUntil(5_000) {
                    compose.waitForIdle()
                    api.requests.count { it == "GET $billingPath" } == attempt
                }
                compose.onNodeWithText("Family plan").assertExists()
                compose.onNodeWithText("Couldn't load payment details.").assertExists()
                compose.onNodeWithText("Retry payment details").assertIsNotEnabled()
                billingGate.countDown()
                if (attempt == 2) {
                    // Error text alone is stale during retry; enabled Retry proves it settled.
                    compose.waitUntil(5_000) {
                        compose.onAllNodes(hasText("Retry payment details") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
                    }
                    compose.onNodeWithText("Couldn't load payment details.").assertExists()
                } else {
                    // The held phases above prove that a pending retry cannot clear the error.
                    compose.waitUntil(5_000) {
                        compose.onAllNodesWithText("Couldn't load payment details.").fetchSemanticsNodes().isEmpty()
                    }
                    compose.onNodeWithText("Retry payment details").assertDoesNotExist()
                    compose.onNodeWithText("Family plan").assertExists()
                }
                assertEquals(attempt, api.requests.count { it == "GET $billingPath" })
            } finally {
                usageGate.countDown()
                billingGate.countDown()
            }
        }
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
    @Test fun planOutageRetainsKnownPlanAndRetries() = outage(false)
    @Test fun settingsOutageRetainsKnownPlanAndRetries() = outage(true)

    @Test fun unchangedUsageAfter404StaysUnavailableWithoutAReadLoop() {
        api.on(billingPath, """{"detail":"Billing disabled"}""", 404)
        render(false)
        compose.awaitText("Plan details unavailable")
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasText("Retry payment details") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Retry payment details").assertExists()
        compose.onNodeWithText("Family plan").assertDoesNotExist()
        compose.onNodeWithText("Payment issue").assertDoesNotExist()
        compose.waitForIdle()
        assertEquals(2, api.requests.count { it == "GET $usagePath" })
        assertEquals(1, api.requests.count { it == "GET $billingPath" })
    }

    @Test fun failedUsageRefreshAfter404RetainsCountsAndRetryWithoutStalePlan() {
        val reads = AtomicInteger()
        api.onMethodResponse(usagePath, "GET") {
            MockResponse().setHeader("Content-Type", "application/json").apply {
                if (reads.incrementAndGet() == 1) setBody(billingUsage)
                else setResponseCode(503).setBody("""{"detail":"Unavailable"}""")
            }
        }.on(billingPath, """{"detail":"Billing disabled"}""", 404)
        render(false)
        compose.awaitText("Couldn't refresh plan and limits. Showing the last known usage.")
        compose.onNodeWithText("Plan details unavailable").assertExists()
        compose.onNodeWithText("1 used · 1 spare").assertExists()
        compose.onNodeWithText("Retry usage").assertExists()
        assertEquals(2, reads.get())
    }
}
