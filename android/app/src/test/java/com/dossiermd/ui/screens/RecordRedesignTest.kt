package com.dossiermd.ui.screens

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.*
import com.dossiermd.ui.theme.Tone
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RecordRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { api = FakeApi(); ActivePerson.memberId = null }
    @After fun teardown() { api.stop() }
    @Test fun severeAllergiesAreFirstAndNotDuplicated() {
        val mild = RecordOut("m", "mem-1", "allergy", title = "Pollen", details = mapOf("severity" to "mild"))
        val severe = RecordOut("s", "mem-1", "allergy", title = "Peanuts", details = mapOf("severity" to "life-threatening"))
        val resolved = severe.copy(id = "r", title = "Past allergy", ended_on = "2020-01-01")
        val sections = allergyRecordSections(listOf(mild, resolved, severe)) {}
        Assert.assertEquals(Tone.CLAY, sections.first().tone)
        Assert.assertEquals("Peanuts", sections.first().rows.single().title)
        Assert.assertEquals(3, sections.sumOf { it.rows.size })
    }
    @Test fun allergyRowOpensDetailsAndPreservesEditing() {
        api.on("families/$FAMILY_ID/records", """[{"id":"r1","member_id":"mem-1","record_type":"allergy","title":"Peanuts","body":"Carry prescribed medication","details":{"severity":"severe","reaction":"Anaphylaxis"}}]""")
        val repo = api.repository()
        compose.renderScreen { AllergiesScreen(repo, testSession()) }
        compose.awaitText("Peanuts")
        compose.shows("Emergency — severe allergies")
        compose.capture("allergies-redesign")
        // The allergy detail is a pushed pane of labelled rows now,
        // not an AlertDialog of raw "severity: severe" strings.
        compose.onNodeWithText("Peanuts").performClick()
        compose.shows("Carry prescribed medication")
        compose.shows("SEVERITY")
        compose.shows("Severe")
        compose.shows("Edit")
        compose.capture("allergy-details-redesign")
    }
    @Test fun geneticsSummaryRetainsDetailsAndEditAction() {
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("families/$FAMILY_ID/genetic-variants", """[{"id":"v1","member_id":"mem-1","gene":"BRCA1","variant":"c.68_69delAG","classification":"Pathogenic","notes":"Discuss the laboratory report","exclude_from_processing":true}]""")
        val repo = api.repository()
        compose.renderScreen { GeneticsScreen(repo, testSession()) }
        compose.awaitText("BRCA1 c.68_69delAG")
        compose.capture("genetics-redesign")
        compose.onNodeWithText("BRCA1 c.68_69delAG").performClick()
        compose.shows("Discuss the laboratory report")
        compose.onNodeWithContentDescription("Edit BRCA1").assertExists()
    }

}
