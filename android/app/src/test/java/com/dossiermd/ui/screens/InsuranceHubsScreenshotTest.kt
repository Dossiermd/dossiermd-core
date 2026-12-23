package com.dossiermd.ui.screens

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.*
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.ui.*
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class InsuranceHubsScreenshotTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("families/$FAMILY_ID/usage", """{"preferred_taxonomy":"none"}""")
            .on("families/$FAMILY_ID/condition-catalog", """{"concepts":[]}""")
    }
    @After fun teardown() { ActivePerson.memberId = null; api.stop() }

    private fun insuranceFixtures() {
        api.on("families/$FAMILY_ID/insurance-policies", """[
            {"id":"p1","insurer":"Meridian Health","plan_name":"Family","policy_number":"MH-4471-093","renewal_date":"2027-01-01","deductible":2000,"out_of_pocket_max":5000,"currency":"GBP"},
            {"id":"p2","insurer":"Dental","plan_name":"Brightsmile","policy_number":"BS-2210","renewal_date":"2027-04-01","currency":"GBP"}
        ]""")
        api.on("families/$FAMILY_ID/insurance-claims", """[
            {"id":"c1","description":"MRI lumbar spine","provider":"St Mary's","status":"submitted","service_date":"2026-08-14","billed_amount":820,"currency":"GBP"},
            {"id":"c2","description":"Endocrinology follow-up","provider":"Clinic","status":"paid","service_date":"2026-08-02","billed_amount":145,"currency":"GBP"},
            {"id":"c3","description":"Physiotherapy × 6","provider":"Physio","status":"denied","service_date":"2026-07-21","notes":"Out of network","currency":"GBP"}
        ]""")
        api.on("families/$FAMILY_ID/medical-expenses", """[{"id":"e1","policy_id":"p1","expense_date":"2026-08-01","category":"deductible","amount":1400,"currency":"GBP","reimbursable":false}]""")
    }

    @Test fun insuranceSummaryAndPolicyEditor() {
        insuranceFixtures()
        val repo = api.repository()
        compose.renderScreen { InsuranceScreen(repo, testSession(), today = { java.time.LocalDate.of(2026, 9, 7) }) }
        compose.awaitText("Meridian Health — Family")
        compose.shows("70%")
        compose.shows("MRI lumbar spine")
        compose.capture("insurance-redesign")
        compose.onNodeWithText("Manage policies", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Add policy").performClick()
        compose.awaitText("Add a policy")
        compose.captureDialog("insurance-policy-editor-redesign")
    }

    @Test fun insuranceDarkSummary() {
        insuranceFixtures()
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK) { InsuranceScreen(repo, testSession(), today = { java.time.LocalDate.of(2026, 9, 7) }) }
        compose.awaitText("Meridian Health — Family")
        compose.shows("Paid")
        compose.capture("insurance-redesign-dark")
    }

    private fun hubsFixtures() {
        ActivePerson.memberId = "mem-1"
        OfflineState.markOnline()
        HubShortcutFavorites.clear()
        api.on("families/$FAMILY_ID/members/mem-1/hubs", """[
            {"id":"r:diabetes:0","member_id":"mem-1","record_id":"diabetes","is_virtual":true,"title":"Diabetes tracking","tile_count":8,"position":0,"template_key":"diabetes"},
            {"id":"energy-hub","member_id":"mem-1","title":"My energy","tile_count":3,"position":1},
            {"id":"hidden-hub","member_id":"mem-1","title":"Old asthma hub","tile_count":2,"hidden":true,"position":2}
        ]""")
            .on("families/$FAMILY_ID/hub-templates", """[{"key":"asthma","label":"Asthma","title":"Asthma tracking","tiles":[]}]""")
            .on("families/$FAMILY_ID/records", """[{"id":"diabetes","member_id":"mem-1","record_type":"condition","title":"Type 2 diabetes","occurred_on":"2019-03-01"}]""")
    }

    private fun hubsSession() = testSession().copy(featureFlags = mapOf("hub_builder" to true))

    private fun awaitResolvedHubs() {
        compose.awaitText("Diabetes tracking")
        compose.awaitText("My energy")
        compose.awaitText("8 tiles · From a template")
        compose.waitForIdle()
    }

    @Test fun serverHubsOpenByIdAndOfferTemplateCreation() {
        hubsFixtures()
        var opened: String? = null
        val repo = api.repository()
        compose.renderScreen { HubsScreen(repo, hubsSession(), onOpenHub = { opened = it }) }
        awaitResolvedHubs()
        compose.onNodeWithText("Old asthma hub").assertDoesNotExist()
        compose.shows(HubCopy.SHOW_HIDDEN)
        compose.capture("condition-hubs-redesign")
        compose.onNodeWithText("Diabetes tracking").performClick()
        Assert.assertEquals("r:diabetes:0", opened)
        compose.onNodeWithText(HubCopy.NEW_HUB).performScrollTo().performClick()
        compose.awaitText("Asthma")
        compose.onNodeWithText("Asthma").performScrollTo().performClick()
        compose.awaitText("This dashboard will be called “Asthma tracking”. The template is a starting layout. You can customize its available tiles.")
        compose.onNode(hasText("Name") and hasSetTextAction()).assertExists()
        compose.onNodeWithText("Create").assertIsDisplayed().assertIsEnabled()
        compose.captureDialog("condition-hub-add-redesign")
        compose.onNodeWithText(HubCopy.CANCEL).assertIsDisplayed().performClick()
        compose.onNode(isDialog()).assertDoesNotExist()
        Assert.assertEquals("r:diabetes:0", opened)
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    @Test fun hubsDarkLargeTextKeepsRowNavigation() {
        hubsFixtures()
        val repo = api.repository()
        var opened: String? = null
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) {
            HubsScreen(repo, hubsSession(), onOpenHub = { opened = it })
        }
        awaitResolvedHubs()
        compose.onNodeWithText("Diabetes tracking").performScrollTo().assertIsDisplayed()
        compose.capture("condition-hubs-redesign-dark-large-text")
        compose.onNodeWithText("Diabetes tracking").performClick()
        Assert.assertEquals("r:diabetes:0", opened)
    }
}
