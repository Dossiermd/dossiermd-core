package com.dossiermd.ui.screens

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.hasAnyDescendant
import androidx.compose.ui.test.hasScrollToNodeAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performScrollToNode
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.*
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.theme.Tone
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MedicalHistoryRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { api = FakeApi(); ActivePerson.memberId = null }
    @After fun teardown() { ActivePerson.memberId = null; api.stop() }

    @Test fun conditionsAndAllergiesAreTheTwoCardsAboveTheTimeline() {
        val records = listOf(
            RecordOut("resolved", "mem-1", "condition", title = "Past condition", ended_on = "2020-01-01"),
            RecordOut("procedure", "mem-1", "procedure", title = "Cholecystectomy", occurred_on = "2021-02-08"),
            RecordOut("active", "mem-1", "condition", title = "Hypertension", occurred_on = "2017-11-01"),
            RecordOut("mild", "mem-1", "intolerance", title = "Lactose"),
            RecordOut("severe", "mem-1", "allergy", title = "Peanuts", details = mapOf("severity" to "severe", "reaction" to "Anaphylaxis")),
        )
        val sections = medicalHistorySections("mem-1", records)
        Assert.assertEquals(listOf("Conditions", "Allergies"), sections.map { it.label })
        Assert.assertEquals(listOf("Hypertension"), sections[0].rows.map { it.title })
        Assert.assertEquals("Since ${fmtDate("2017-11-01")}", sections[0].rows.single().subtitle)
        Assert.assertEquals(RowTrail.Tag("Ongoing", Tone.OCHRE), sections[0].rows.single().trail)
        Assert.assertEquals(listOf("Peanuts" to "Anaphylaxis · Severe", "Lactose" to "Intolerance"), sections[1].rows.map { it.title to it.subtitle })

        val all = medicalHistorySections("mem-1", records, showResolved = true).first().rows
        Assert.assertEquals(listOf("Hypertension", "Past condition"), all.map { it.title })
        Assert.assertEquals(RowTrail.Tag("Resolved", Tone.MUTED), all.last().trail)
    }

    @Test fun anUnfinishedReadNeverSaysThereAreNone() {
        Assert.assertEquals(emptyList<String>(), medicalHistorySections("mem-1", emptyList(), complete = false).map { it.label })
        Assert.assertEquals(listOf("Conditions", "Allergies"), medicalHistorySections("mem-1", emptyList()).map { it.label })
    }

    /** Resolved entries were read and the rest was not: a current allergy may be in the part that is missing. */
    @Test fun aPartlyReadHistoryNeverSaysNoneCurrent() {
        val over = listOf(
            RecordOut("a", "mem-1", "allergy", title = "Peanuts", ended_on = "2020-02-01"),
            RecordOut("c", "mem-1", "condition", title = "Asthma", ended_on = "2020-02-01"),
        )
        val complete = androidx.compose.runtime.mutableStateOf(false)
        compose.setContent { com.dossiermd.ui.design.RecordListBody(medicalHistorySections("mem-1", over, complete = complete.value)) }
        Assert.assertEquals(0, compose.countOf("None current."))
        compose.runOnIdle { complete.value = true }
        compose.waitForIdle()
        Assert.assertEquals(2, compose.countOf("None current."))
    }

    @Test fun backFromARecordReturnsToItsPlaceInTheTimeline() {
        val rows = (1..40).joinToString(",") {
            """{"id":"p$it","member_id":"mem-1","record_type":"procedure","title":"Procedure $it","occurred_on":"${2026 - it}-02-08"}"""
        }
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("families/$FAMILY_ID/usage", """{"preferred_taxonomy":"none"}""")
            .on("families/$FAMILY_ID/records", "[$rows]")
            .on("families/$FAMILY_ID/episodes", "[]")
            .on("families/$FAMILY_ID/events", "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen { MedicalHistoryScreen(vm, testSession()) }
        compose.awaitText("Procedure 1")
        compose.onNode(hasScrollToNodeAction() and hasAnyDescendant(hasText("Procedure 1"))).performScrollToNode(hasText("Procedure 30"))
        compose.onNodeWithText("Procedure 30").performClick()
        compose.onNodeWithContentDescription("Back").assertExists()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.waitForIdle()
        compose.onNodeWithText("Procedure 30").assertIsDisplayed()
        compose.onNodeWithText("Procedure 1").assertDoesNotExist()
    }

    @Test fun aLeftOutPrivateEntryIsNeverReadAsNoneCurrent() {
        com.dossiermd.ui.PrivateOmitted.clear()
        com.dossiermd.ui.PrivateOmitted.note("/families/$FAMILY_ID/records?member_id=mem-1", omitted = true)
        val over = RecordOut("a", "mem-1", "allergy", title = "Peanuts", ended_on = "2020-02-01")
        try {
            compose.setContent { com.dossiermd.ui.design.RecordListBody(medicalHistorySections("mem-1", listOf(over))) }
            Assert.assertEquals(2, compose.countOf("None shown. Private entries are left out."))
            Assert.assertEquals(0, compose.countOf("None current."))
        } finally { com.dossiermd.ui.PrivateOmitted.clear() }
    }

    @Test fun aRecordsFactsReadAsLabelsAndNeverShowReservedKeys() {
        val condition = RecordOut("c", "mem-1", "condition", title = "Type 1 diabetes", occurred_on = "2026-06-11",
            code_system = "ICD-10", code = "E10", code_display = "Type 1 diabetes", body = "Diagnosed at the clinic")
        Assert.assertEquals(listOf("Since", "Code", "Notes"), recordFacts(condition).map { it.first })
        Assert.assertEquals(fmtDate("2026-06-11"), recordFacts(condition).first().second)
        val allergy = RecordOut("a", "mem-1", "allergy", title = "Peanuts", body = "Use the pen",
            details = mapOf("severity" to "life-threatening", "reaction" to "Anaphylaxis", "pattern" to "perennial"))
        Assert.assertEquals(listOf("Reaction" to "Anaphylaxis", "Pattern" to "Perennial (year-round)", "What to do" to "Use the pen"), recordFacts(allergy).take(3))
        Assert.assertEquals("Life-threatening" to Tone.CLAY, recordTag(allergy))
        val over = allergy.copy(ended_on = "2020-02-01")
        Assert.assertEquals("Resolved" to Tone.MUTED, recordTag(over))
        Assert.assertTrue("Severity" to "Life-threatening" in recordFacts(over))
        val visit = RecordOut("i", "mem-1", "incident", title = "Fall", details = mapOf("er_visit" to "true"))
        Assert.assertTrue("A&E / ER visit" to "Yes" in recordFacts(visit))
    }

    @Test fun populatedHistoryRetainsRecordDetailsAndFullTimeline() {
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("families/$FAMILY_ID/usage", """{"preferred_taxonomy":"none"}""")
            .on("families/$FAMILY_ID/records", """[
                {"id":"c1","member_id":"mem-1","record_type":"condition","title":"Type 2 diabetes","occurred_on":"2019-03-01","body":"Discuss the monitoring plan at review"},
                {"id":"c2","member_id":"mem-1","record_type":"condition","title":"Hypertension","occurred_on":"2017-11-01"},
                {"id":"p1","member_id":"mem-1","record_type":"procedure","title":"Cholecystectomy","occurred_on":"2021-02-08","details":{"facility":"St Mary's"}}
            ]""")
            .on("families/$FAMILY_ID/episodes", """[{"id":"e1","member_id":"mem-1","kind":"migraine","started_at":"2026-08-02T00:00:00Z","ended_at":"2026-08-04T00:00:00Z","notes":"Resolved after two days"}]""")
            .on("families/$FAMILY_ID/events", """[{"id":"a1","member_id":"mem-1","event_type":"appointment","title":"Annual review","scheduled_for":"2026-08-01T10:00:00Z","status":"completed"}]""")
        val vm = testViewModel(api.repository())
        compose.renderScreen { MedicalHistoryScreen(vm, testSession()) }
        compose.awaitText("Cholecystectomy")
        // Episodes and events are their own reads, settled by nothing above; wait for them.
        compose.awaitText("Migraine")
        compose.awaitText("Annual review")
        compose.capture("medical-history-redesign")
        compose.onAllNodesWithText("Type 2 diabetes").onFirst().performClick()
        // A pushed pane: it composes after the click, not during it.
        compose.awaitText("Discuss the monitoring plan at review")
        compose.onNodeWithContentDescription("Edit").assertExists()
        compose.capture("medical-history-record-details-redesign")
        compose.onNodeWithContentDescription("Back").performClick()
        // A timeline row opens its record too, and a filter leaves only its kind.
        compose.awaitText("Cholecystectomy")
        compose.onNodeWithText("Cholecystectomy").performClick()
        compose.awaitText("St Mary's")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Procedures")
        compose.onNodeWithText("Procedures").performClick()
        compose.onNodeWithText("Cholecystectomy").assertExists()
        compose.onNodeWithText("Migraine").assertDoesNotExist()
    }

    /**
     * A slow EVENTS read still reaches the timeline.
     *
     * Regression for the 2026-09-19 full-sweep failure. The events read is the ONLY source of an
     * appointment row, and the test above settled records and episodes but never events — so on a
     * loaded fork the assertion could run before the body arrived. `bodyDelayMs` reproduces that
     * deterministically instead of relying on machine load.
     */
    @Test fun aSlowEventsReadStillReachesTheFullTimeline() {
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("families/$FAMILY_ID/usage", """{"preferred_taxonomy":"none"}""")
            .on("families/$FAMILY_ID/records", """[
                {"id":"c1","member_id":"mem-1","record_type":"condition","title":"Type 2 diabetes","occurred_on":"2019-03-01"}
            ]""")
            .on("families/$FAMILY_ID/episodes", "[]")
            .on(
                "families/$FAMILY_ID/events",
                """[{"id":"a1","member_id":"mem-1","event_type":"appointment","title":"Annual review","scheduled_for":"2026-08-01T10:00:00Z","status":"completed"}]""",
                bodyDelayMs = 600,
            )
        val vm = testViewModel(api.repository())
        compose.renderScreen { MedicalHistoryScreen(vm, testSession()) }
        compose.awaitText("Type 2 diabetes")
        compose.awaitText("Annual review")
        compose.onNodeWithText("Annual review").performScrollTo().assertExists()
    }
}
