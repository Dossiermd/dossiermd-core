package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.HubCreate
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class MoreActionRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val provider = """{"id":"p1","name":"Dr Arora","specialty":"General practice","phone":"020 1234 5678","record_ids":[]}"""
    private val condition = """{"id":"r1","member_id":"mem-1","record_type":"condition","title":"Hypertension","details":{}}"""
    @Before fun setup() {
        ActivePerson.memberId="mem-1"
        api=FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"birth_date":"1970-01-01","sex":"male"}]""")
            .on("$base/records", "[$condition]").on("$base/usage", """{"preferred_taxonomy":"none"}""")
            .on("$base/condition-catalog", """{"concepts":[]}""")
            .on("$base/care-providers", "[$provider]").on("$base/care-providers/p1", provider)
            .on("$base/events", "[]").on("$base/hereditary-risk", "[]")
            .on("$base/lab-panels", "[]").on("$base/immunizations", "[]").on("$base/episodes", "[]")
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId=null }
    @Test fun providerEditRetainsDraftOnFailureAndRetries() {
        val repo=api.repository()
        compose.renderScreen(theme=ThemeMode.DARK,fontScale=2f) { CareTeamScreen(repo,testSession()) }
        compose.awaitText("Dr Arora")
        compose.onNodeWithText("Dr Arora").performClick()
        compose.onNodeWithContentDescription("Edit Dr Arora").performScrollTo().performClick()
        compose.onNodeWithText("Name").performTextReplacement("Dr Arora updated")
        api.on("$base/care-providers/p1", "{}",503)
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Could not save this provider. Your details are still here.")
        compose.onNodeWithText("Dr Arora updated").assertExists()
        compose.captureDialog("care-provider-save-error-large-dark")
        api.on("$base/care-providers/p1", provider, bodyDelayMs = 5_000)
        api.on("$base/care-providers", "[${provider.replace("Dr Arora","Dr Arora updated")}]")
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Dr Arora updated", substring = false).assert(hasSetTextAction().not())
        compose.onNodeWithText("Whole family", substring = false).assertIsNotEnabled()
        compose.waitUntilShowing(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        compose.awaitText("Dr Arora updated")
        Assert.assertEquals(2,api.requests.count { it=="PATCH $base/care-providers/p1" })
    }
    @Test fun providerRemovalFailureKeepsConfirmationAndRow() {
        val repo=api.repository()
        compose.renderScreen { CareTeamScreen(repo,testSession()) }
        compose.awaitText("Dr Arora");compose.onNodeWithText("Dr Arora").performClick()
        compose.onNodeWithContentDescription("Remove Dr Arora").performScrollTo().performClick()
        api.on("$base/care-providers/p1","{}",503)
        compose.onNodeWithText("Remove",substring=false).performClick()
        compose.awaitText("Could not remove this provider. Try again.")
        compose.onNodeWithText("Remove this provider?").assertExists()
        api.on("$base/care-providers/p1","",204).on("$base/care-providers","[]")
        compose.onNodeWithText("Remove",substring=false).performClick()
        compose.awaitText("No providers yet")
    }
    @Test fun creatingTemplateHubRetainsDraftUntilSuccessfulWrite() {
        OfflineState.markOnline()
        val path="$base/members/mem-1/hubs"
        api.on(path, """[{"id":"existing-hub","member_id":"mem-1","title":"My current hub","tile_count":1}]""")
            .on("$base/hub-templates", """[{"key":"asthma","label":"Asthma","title":"Asthma tracking","tiles":[]}]""")
            .onMethod(path,"POST","{}",statusCode=503)
        val repo=api.repository()
        var opened: String? = null
        val session=testSession().copy(featureFlags=mapOf("hub_builder" to true))
        compose.renderScreen { HubsScreen(repo,session,onOpenHub={ opened=it }) }
        compose.awaitText("My current hub")
        compose.onNodeWithText(HubCopy.NEW_HUB).performClick()
        compose.awaitText("Asthma")
        compose.onNodeWithText("Asthma").performScrollTo().performClick()
        compose.onNode(hasText("Name") and hasSetTextAction()).performTextInput("My breathing hub")
        compose.onNodeWithText("Hypertension").performScrollTo().performClick()
        compose.onNodeWithText("Create",substring=false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNode(hasText("Name") and hasText("My breathing hub")).assertExists()
        compose.onNode(hasText("Asthma",substring=false) and isSelected()).assertExists()
        compose.onNode(hasText("Hypertension",substring=false) and isSelected()).assertExists()
        Assert.assertNull(opened)
        api.onMethod(path,"POST","""{"id":"created-hub","member_id":"mem-1","record_id":"r1","template_key":"asthma","title":"My breathing hub","version":1,"default_window":{"preset":"90d"},"tiles":[]}""",statusCode=201)
        compose.retryUnknownWrite()
        compose.waitUntilShowing(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals("created-hub",opened)
        val bodies=api.requestBodies.filter { it.first=="POST" && it.second==path }.map { it.third }
        Assert.assertEquals(2,bodies.size)
        Assert.assertEquals(bodies.first(),bodies.last())
        Assert.assertEquals(HubCreate(mode="template",title="My breathing hub",template_key="asthma",record_id="r1"),Gson().fromJson(bodies.last(),HubCreate::class.java))
        Assert.assertTrue(api.requests.none { it=="POST $base/records" })
    }
    @Test fun medicalHistoryKeepsNewRecordAfterFailedSave() {
        val vm=testViewModel(api.repository())
        compose.renderScreen { MedicalHistoryScreen(vm,testSession(),"mem-1") }
        compose.awaitText("Hypertension")
        compose.onNodeWithText("Add a record").performClick()
        compose.awaitText("Keep private")
        compose.onNodeWithText("Title").performTextInput("Review diagnosis")
        api.on("$base/records","{}",503)
        compose.onNodeWithText("Save",substring=false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Review diagnosis").assertExists()
        api.on("$base/records","[$condition]").onMethod("$base/records","POST",condition)
        compose.retryUnknownWrite()
        compose.waitUntilShowing(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2,api.requests.count { it=="POST $base/records" })
    }
    @Test fun screeningScheduleKeepsChosenDateAfterServerFailure() {
        val repo=api.repository()
        compose.renderScreen { ScreeningScreen(repo,testSession(),"mem-1") }
        compose.awaitText("Details & scheduling")
        // Scheduling lives on the row's own detail now; the disclosure no
        // longer holds a second copy of the same list.
        compose.onAllNodesWithText("Bowel cancer screening",substring=true).onFirst().performScrollTo().performClick()
        compose.onAllNodesWithText("Schedule",substring=false).onFirst().performScrollTo().performClick()
        // DateField is intentionally read-only; enter through its native picker.
        compose.onNodeWithText("Date",substring=false).performTouchInput { click() }
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction()).performTextInput("01012099")
        compose.onNodeWithText("OK").performClick()
        api.on("$base/events","{}",503)
        compose.onNode(hasText("Schedule",substring=false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText(fmtDate("2099-01-01")).assertExists()
        api.on("$base/events","{}").onMethod("$base/events","POST","""{"id":"ev-1","member_id":"mem-1","event_type":"screening","scheduled_for":"2099-01-01","status":"scheduled","title":"Bowel cancer screening"}""",201).onQuery("$base/events",emptyMap(),"[]")
        compose.retryUnknownWrite()
        compose.waitUntilShowing(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2,api.requests.count { it=="POST $base/events" })
        val submitted = api.requestBodies.filter { it.first == "POST" && it.second == "$base/events" }
        Assert.assertTrue(submitted.all { it.third.contains("\"scheduled_for\":\"2099-01-01\"") })
        api.assertOneCreateKey("$base/events")
    }
}
