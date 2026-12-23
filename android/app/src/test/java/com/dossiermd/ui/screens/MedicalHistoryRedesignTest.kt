package com.dossiermd.ui.screens

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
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

    @Test fun sectionsKeepDiagnosesProceduresAndBoundedEpisodesDistinct() {
        val records = listOf(
            RecordOut("resolved", "mem-1", "condition", title = "Past condition", ended_on = "2020-01-01"),
            RecordOut("procedure", "mem-1", "procedure", title = "Cholecystectomy", occurred_on = "2021-02-08"),
            RecordOut("active", "mem-1", "condition", title = "Hypertension"),
        )
        val episodes = listOf(EpisodeOut("e", "mem-1", "2026-01-13T00:00:00Z", "2026-01-19T00:00:00Z", kind = "illness"))
        val sections = medicalHistorySections(records, episodes, { "Robert" })
        Assert.assertEquals(listOf("Conditions & diagnoses", "Surgeries & procedures", "Episodes"), sections.map { it.label })
        Assert.assertEquals("Hypertension", sections.first().rows.first().title)
        Assert.assertEquals(RowTrail.Tag("Ongoing", Tone.OCHRE), sections.first().rows.first().trail)
        Assert.assertEquals(RowTrail.Plain("6 d"), sections.last().rows.single().trail)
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
        // EPISODES is its own read, settled by nothing above; wait for it rather than assume it.
        compose.awaitText("Episodes")
        compose.awaitText("2 d")
        compose.capture("medical-history-redesign")
        // The record detail is a pushed pane with an Edit action now; it
        // was an AlertDialog whose only action was "Close".
        compose.onNodeWithText("Type 2 diabetes").performClick()
        // A pushed pane: it composes after the click, not during it.
        compose.awaitText("Discuss the monitoring plan at review")
        compose.awaitText("Edit")
        compose.capture("medical-history-record-details-redesign")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Full timeline").performScrollTo().performClick()
        // "Annual review" is the only row on this screen produced by the EVENTS read, and nothing
        // above settles it: awaitText("Cholecystectomy") settles records and awaitText("Episodes")
        // settles episodes, so the test thread could reach an idle composition strictly before the
        // events body arrived (awaitText's own KDoc). Alone and across ui.screens.* that read had
        // always landed in time; in the 300-class fork it did not, and the failure reported the
        // node as present in the unmerged tree only — the merged fetch ran first and missed it,
        // then Compose's own error builder re-queried microseconds later and found it.
        // Settle the data before scrolling to it. NOT useUnmergedNode: that would pass by reading
        // a tree no screen reader sees, and would hide a real merged-semantics regression here.
        compose.awaitText("Annual review")
        compose.onNodeWithText("Annual review").performScrollTo().assertExists()
    }

    /**
     * A slow EVENTS read still reaches the full timeline.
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
        compose.onNodeWithText("Full timeline").performScrollTo().performClick()
        compose.awaitText("Annual review")
        compose.onNodeWithText("Annual review").performScrollTo().assertExists()
    }
}
