package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import com.google.gson.JsonParser
import okio.Buffer
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk=[36], application=android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PersonBirthDatePrecisionTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    private val gson=Gson()
    private val base="families/$FAMILY_ID"
    private val member=MemberDto("mem-1","Maya Wilson", is_self=true,user_id="user-1",birth_year=1994,birth_date="1994-05-12")
    @Before fun setup() {
        ActivePerson.memberId="mem-1"; api=FakeApi()
        api.on("$base/members",gson.toJson(listOf(member)))
        api.on("$base/members/mem-1",gson.toJson(member))
        api.on("$base/relationships","[]")
        api.on("$base/lab-panels","[]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId=null }
    private fun open(scale:Float=1f) {
        val vm=testViewModel(api.repository())
        compose.renderScreen(fontScale=scale) { PersonScreen(vm,testSession(),"mem-1",{},showHouseholdRail=false) }
        compose.awaitText("Log manually")
        // The dialog capture includes its dimmed host. Settle every visible clinical read
        // before opening it so a late empty-result response cannot move the host content.
        compose.awaitText("No readings or lab results yet.")
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasProgressBarRangeInfo(androidx.compose.ui.semantics.ProgressBarRangeInfo.Indeterminate))
                .fetchSemanticsNodes().isEmpty()
        }
        compose.waitForIdle()
        compose.onNodeWithText("Edit details").performClick()
    }
    private fun writes()=api.requestBodies.filter { it.first=="PATCH" && it.second=="$base/members/mem-1" }

    @Test fun yearOnlySurvivesFailureAndRetriesAnExplicitDateNull() {
        api.onMethod("$base/members/mem-1","PATCH","{}",503)
        open(2f)
        compose.onNodeWithText("Date of birth (optional)",substring=false).performScrollTo()
        compose.onNodeWithText("Year only",substring=false).performScrollTo().performClick()
        compose.onNodeWithText("Save",substring=false).performClick()
        compose.awaitText("Couldn't save this person.")
        compose.onNodeWithText("Year only",substring=false).assertIsSelected()
        compose.onNodeWithText("Save",substring=false).assertIsDisplayed().assertIsEnabled()
        compose.waitForIdle()
        compose.captureDialog("person-year-only-save-failed-large")
        val changed=member.copy(birth_date=null)
        api.onMethod("$base/members/mem-1","PATCH",gson.toJson(changed),200)
        api.on("$base/members/mem-1",gson.toJson(changed))
        compose.onNodeWithText("Save",substring=false).performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Edit person").fetchSemanticsNodes().isEmpty() }
        val rows=writes(); Assert.assertEquals(2,rows.size); Assert.assertEquals(rows[0].third,rows[1].third)
        val json=JsonParser.parseString(rows.last().third).asJsonObject
        Assert.assertTrue(json.has("birth_date")); Assert.assertTrue(json["birth_date"].isJsonNull)
        Assert.assertEquals(1994,json["birth_year"].asInt)
        Assert.assertFalse(json.has("deceased_on")); Assert.assertFalse(json.has("relationship_label"))
    }

    @Test fun unrelatedNameEditPreservesExistingExactDate() {
        api.onMethod("$base/members/mem-1","PATCH",gson.toJson(member.copy(display_name="Maya Updated")),200)
        open()
        compose.onNodeWithText("Name",substring=false).performTextReplacement("Maya Updated")
        compose.onNodeWithText("Save",substring=false).performClick()
        compose.waitUntil(10_000) { writes().isNotEmpty() }
        val json=JsonParser.parseString(writes().single().third).asJsonObject
        Assert.assertEquals("1994-05-12",json["birth_date"].asString)
        Assert.assertEquals("Maya Updated",json["display_name"].asString)
    }

    @Test fun absentOriginalDateDoesNotIntroduceOptionalNulls() {
        val body=FamilyMemberCreate("Maya",birth_year=1994).toMemberProfileUpdateBody(null)
        val buffer=Buffer();body.writeTo(buffer)
        val json=JsonParser.parseString(buffer.readUtf8()).asJsonObject
        Assert.assertFalse(json.has("birth_date")); Assert.assertFalse(json.has("sex")); Assert.assertFalse(json.has("deceased_on"))
        Assert.assertEquals(1994,json["birth_year"].asInt)
    }
}
