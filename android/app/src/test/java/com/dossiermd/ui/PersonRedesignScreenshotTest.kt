package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PersonRedesignScreenshotTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() {
        api = FakeApi()
        api.on("families/$FAMILY_ID/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","relationship_label":"Father","birth_date":"1958-04-03","sex":"male","is_self":false}""")
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert Ellison"},{"id":"mem-2","display_name":"Maya Ellison"},{"id":"mem-3","display_name":"Nadia Ellison"},{"id":"mem-4","display_name":"Theo Ellison"}]""")
        api.on("families/$FAMILY_ID/measurements", canonicalReadingsJson("""[
          {"id":"bp1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-02-14T08:00:00Z","value":132,"value2":84},
          {"id":"bp2","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-02-15T08:00:00Z","value":138,"value2":86},
          {"id":"bp3","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-02-16T08:00:00Z","value":142,"value2":88},
          {"id":"g1","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L","measured_at":"2026-02-14T08:00:00Z","value":6.8},
          {"id":"g2","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L","measured_at":"2026-02-15T08:00:00Z","value":7.9},
          {"id":"g3","member_id":"mem-1","metric_type":"blood_glucose","unit":"mmol/L","measured_at":"2026-02-16T08:00:00Z","value":7.4}
        ]"""))
        api.on("families/$FAMILY_ID/metric-ranges", """[{"id":"r1","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","low":110,"high":135}]""")
        // Robert's personal systolic range reaches the card as the summary's delivered policy.
        api.onSummaryPolicies(FAMILY_ID) { m, metric ->
            if (m == "mem-1" && metric == "blood_pressure") testDelivered("mmHg", 110.0, 135.0, label = "Personal target") else testGeneralRange(metric)
        }
        api.on("families/$FAMILY_ID/lab-panels", """[{"id":"panel","member_id":"mem-1","panel_type":"hba1c","panel_name":"HbA1c","collected_on":"2026-02-14","results":[{"id":"result","analyte":"hba1c","value":6.8,"unit":"%","ref_low":4,"ref_high":7,"flag":"normal"}]}]""")
        val a1cPanels = listOf(7.6, 7.4, 7.2, 7.1, 6.9, 6.8).mapIndexed { index, value ->
            """{"id":"panel$index","member_id":"mem-1","panel_type":"hba1c","panel_name":"HbA1c","collected_on":"2025-${(index + 1).toString().padStart(2, '0')}-14","results":[{"id":"result$index","analyte":"hba1c","value":$value,"unit":"%","ref_low":4,"ref_high":7,"flag":"normal"}]}"""
        }
        api.on("families/$FAMILY_ID/lab-panels", "[${a1cPanels.joinToString(",")}]")
        api.onQuery("families/$FAMILY_ID/supplements", mapOf("kind" to "medication"), """[{"id":"med","member_id":"mem-1","kind":"medication","name":"Lisinopril","active":true,"dose":10,"dose_unit":"mg","frequency":"daily","target_per_day":1,"doses_today":0,"adherence_30d":0.9}]""")
        api.onQuery("families/$FAMILY_ID/supplements", mapOf("kind" to "supplement"), """[{"id":"sup","member_id":"mem-1","kind":"supplement","name":"Vitamin D3","active":true,"dose":1000,"dose_unit":"IU","frequency":"daily","target_per_day":1,"doses_today":1,"taken_today":true,"adherence_30d":1.0}]""")
    }
    @After fun teardown() { api.stop() }

    /** Each story's status comes from its own summary read, after the value and range have landed. Until
     *  all of them answer the page says "Targets unavailable" and a card has no chip, which a capture
     *  must not bake in (a slow CI runner caught it mid-load; the notice shifts the whole page). */
    private fun awaitVitalStatuses() =
        compose.waitUntil(timeoutMillis = 20_000) { compose.countOf("Targets unavailable") == 0 }

    @Test fun `person uses stories and four functional domain tabs`() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 892) {
            PersonScreen(vm, testSession(usage = UsageOut(members_used=4, member_seats=6)), "mem-1", {}, today = java.time.LocalDate.of(2026, 9, 7))
        }
        compose.awaitText("142/88  mmHg")
        compose.awaitText("systolic range 110–135")
        compose.awaitText("Theo")
        compose.awaitText("6.8  %") // lab-panels, a different read from the awaits above
        compose.awaitText("7.4  mmol/L")
        compose.onNodeWithText("Add a reading", substring = false).assertDoesNotExist()
        compose.shows("Log manually")
        awaitVitalStatuses()
        compose.capture("screen-person-vitals")
        compose.onNodeWithText("Meds").performClick()
        compose.awaitText("Lisinopril")
        // A SEPARATE request from Lisinopril's: the medications and supplements reads are
        // two independent `load(memberId)` calls (kind=medication / kind=supplement), so
        // awaiting one says nothing about the other. `shows` is synchronous, which made this
        // line a latent race that only surfaced when the suite's class ordering changed.
        compose.awaitText("Vitamin D3")
        compose.awaitText("No doses logged.")
        compose.capture("screen-person-meds")
        compose.onNodeWithText("Labs").performClick()
        compose.awaitText("Lab results")
        compose.onNodeWithText("Docs").performClick()
        compose.awaitText("No documents yet.")
    }
    @Test fun `linked profile never shows local health tabs or capture actions`() {
        api.on("families/$FAMILY_ID/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","linked_unit_name":"Robert's account"}""")
        val vm = testViewModel(api.repository())
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-1", {}) }
        compose.awaitText("Go to Connections")
        compose.onNodeWithText("Vitals").assertDoesNotExist()
        compose.onNodeWithText("Log manually").assertDoesNotExist()
    }

    @Test fun `viewer keeps read tabs without capture actions`() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { PersonScreen(vm, testSession(role = "viewer"), "mem-1", {}) }
        compose.awaitText("142/88  mmHg")
        compose.awaitText("systolic range 110–135")
        compose.awaitText("Theo")
        compose.onNodeWithText("Log manually").assertDoesNotExist()
        compose.onNodeWithText("Speak an entry").assertDoesNotExist()
        compose.shows("Vitals")
    }

    @Test fun `person dark renders populated vitals`() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = ThemeMode.DARK, widthDp = 412, heightDp = 892) {
            PersonScreen(vm, testSession(usage = UsageOut(members_used=4, member_seats=6)), "mem-1", {}, today = java.time.LocalDate.of(2026, 9, 7))
        }
        compose.awaitText("142/88  mmHg")
        compose.awaitText("systolic range 110–135")
        compose.awaitText("Theo")
        awaitVitalStatuses()
        compose.capture("screen-person-vitals-dark")
    }

    @Test fun `person large type preserves vital values and entry controls`() {
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 892, fontScale = 2f) {
            PersonScreen(vm, testSession(usage = UsageOut(members_used=4, member_seats=6)), "mem-1", {}, today = java.time.LocalDate.of(2026, 9, 7))
        }
        compose.awaitText("142/88  mmHg")
        compose.awaitText("systolic range 110–135")
        compose.awaitText("Theo")
        compose.shows("Log manually")
        awaitVitalStatuses()
        compose.capture("screen-person-vitals-large")
    }

    @Test fun `failed ranges preserve actual values and independently verified lab range`() {
        // The range comes from the summary's delivered policy, so that is the read that fails.
        api.on("families/$FAMILY_ID/metric-ranges", """{"detail":"Unavailable"}""", statusCode = 503)
        api.onSummaryUnavailable(FAMILY_ID)
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 892) {
            PersonScreen(vm, testSession(), "mem-1", {}, today = java.time.LocalDate.of(2026, 9, 7))
        }
        compose.awaitText("Targets unavailable. Measurement values are shown without range status.")
        compose.awaitText("142/88  mmHg") // measurements
        compose.awaitText("6.8  %") // lab-panels
        compose.awaitText("range 4.0–7.0")
        compose.onNodeWithText("Systolic High").assertDoesNotExist()
        compose.onNodeWithText("systolic range 90–120").assertDoesNotExist()
        compose.onNodeWithText("systolic range 110–135").assertDoesNotExist()
    }

}
