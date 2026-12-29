package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MeasurementOut
import com.google.gson.Gson
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.time.LocalDate

/** Real GET/render paths: Gson omits constructors, so an absent source is runtime-null. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MeasurementSourceRenderTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val original = """{"id":"bp-unknown","member_id":"mem-1","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-08T08:00:00Z","value":128,"value2":82,"source_label":"Meter","source_app":"Companion","canonical_value":128,"canonical_value2":82,"canonical_unit":"mmHg","canonical_status":"ready","canonical_version":1}"""

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; OfflineState.markOnline()
        val person = """{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"}"""
        api = FakeApi().on("$base/members", "[$person]")
            .on("$base/members/mem-1", person)
            // Deliberately bypass canonicalReadingsJson: source MUST remain absent on the wire.
            .on("$base/measurements", "[$original]")
            .on("$base/metric-ranges", "[]")
            .on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
        assertNull(Gson().fromJson(original, MeasurementOut::class.java).source)
    }

    @After fun cleanup() { api.stop(); ActivePerson.clear(); OfflineState.markOnline() }

    @Test fun recent_row_without_source_has_no_label_or_delete_swipe() {
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MeasurementsScreen(vm, testSession(onboarding = mapOf("measurements" to "done")),
                preselectMetric = "blood_pressure", currentDay = LocalDate.parse("2026-09-08"),
                currentTimeMillis = Instant.parse("2026-09-08T12:00:00Z").toEpochMilli(),
                onLogReading = { _, _, _ -> })
        }
        assertUnknownRow()
    }

    @Test fun profile_row_without_source_has_no_label() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-1", {}) }
        openRecentReadings()
        assertUnknownRow()
    }

    @Test fun data_table_without_source_has_no_label_or_delete_swipe() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { MeasurementDataScreen(vm, testSession()) }
        assertUnknownRow()
        // The explicit corrective action remains available; only the gesture needs provenance.
        compose.onNodeWithText("Edit", substring = false).assertExists()
        compose.onNodeWithText("Delete", substring = false).assertExists()
    }

    @Test fun one_metric_shows_both_spellings_the_server_stores() {
        // Health Connect's resting heart rate is a custom series; a typed one has its own type.
        fun row(id: String, type: String, custom: String, day: Int, value: Int) =
            """{"id":"$id","member_id":"mem-1","metric_type":"$type","custom_metric":$custom,"unit":"bpm","measured_at":"2026-09-0${day}T08:00:00Z","value":$value,"canonical_value":$value,"canonical_unit":"bpm","canonical_status":"ready","canonical_version":1}"""
        val typed = row("typed", "resting_heart_rate", "null", 7, 61)
        val synced = row("synced", "other", "\"resting_heart_rate\"", 6, 58)
        // The chips come from recent readings only; the synced one is older than their window.
        api.on("$base/measurements", "[$original,$typed]")
            .onQuery("$base/measurements", mapOf("metric_type" to "resting_heart_rate"), "[$typed]")
            .onQuery("$base/measurements", mapOf("metric_type" to "other", "custom_metric" to "resting_heart_rate"), "[$synced]")
        val vm = testViewModel(api.repository())
        compose.renderScreen { MeasurementDataScreen(vm, testSession()) }
        compose.awaitText("128/82 mmHg")
        compose.onNode(hasText("Resting heart rate") and hasClickAction()).performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("128/82 mmHg").fetchSemanticsNodes().isEmpty() }
        compose.awaitText("61 bpm")
        compose.awaitText("58 bpm")
    }

    private fun routeLinkedReading() {
        api.on("$base/measurements", "[${original.replace("\"source_label\":\"Meter\"", "\"source\":\"lab_import\",\"document_id\":\"doc-1\"")}]")
            .on("$base/documents/doc-1", """{"id":"doc-1","member_id":"mem-1","filename":"scan-0031.pdf","display_name":"Clinic letter","content_type":"application/pdf","document_type":"letter","size_bytes":10,"linked_record_ids":[],"tags":[],"exclude_from_processing":false,"scan_status":"clean"}""")
    }

    @Test fun recent_row_opens_the_document_it_was_read_from() {
        routeLinkedReading()
        val vm = testViewModel(api.repository())
        val opened = mutableListOf<String>()
        compose.renderScreen {
            MeasurementsScreen(vm, testSession(onboarding = mapOf("measurements" to "done")),
                preselectMetric = "blood_pressure", currentDay = LocalDate.parse("2026-09-08"),
                currentTimeMillis = Instant.parse("2026-09-08T12:00:00Z").toEpochMilli(),
                onLogReading = { _, _, _ -> }, onNavigate = { opened += it })
        }
        compose.awaitText("From Clinic letter")
        compose.onNodeWithText("From Clinic letter").performClick()
        assertEquals(listOf("document/doc-1"), opened)
    }

    @Test fun data_table_opens_the_document_a_reading_was_read_from() {
        routeLinkedReading()
        val vm = testViewModel(api.repository())
        val opened = mutableListOf<String>()
        compose.renderScreen { MeasurementDataScreen(vm, testSession(), onOpenDocument = { opened += it }) }
        compose.awaitText("From Clinic letter")
        compose.onNodeWithText("From Clinic letter").performClick()
        assertEquals(listOf("doc-1"), opened)
    }

    @Test fun profile_row_opens_the_document_it_was_read_from() {
        routeLinkedReading()
        val vm = testViewModel(api.repository())
        val opened = mutableListOf<String>()
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-1", {}, onOpenDocument = { opened += it }) }
        openRecentReadings()
        compose.awaitText("From Clinic letter")
        compose.onNodeWithText("From Clinic letter").performClick()
        assertEquals(listOf("doc-1"), opened)
    }

    @Test fun readings_of_one_document_ask_for_it_once() {
        val row = original.replace("\"source_label\":\"Meter\"", "\"source\":\"lab_import\",\"document_id\":\"doc-1\"")
        routeLinkedReading()
        api.on("$base/measurements", "[$row,${row.replace("\"id\":\"", "\"id\":\"second-")}]")
        val vm = testViewModel(api.repository())
        compose.renderScreen { MeasurementDataScreen(vm, testSession()) }
        compose.waitUntil(10_000) { compose.onAllNodesWithText("From Clinic letter").fetchSemanticsNodes().size == 2 }
        assertEquals(1, api.requests.count { it.endsWith("/documents/doc-1") })
    }

    @Test fun no_link_to_a_document_that_was_deleted() {
        routeLinkedReading()
        api.on("$base/documents/doc-1", """{"detail":"document not found"}""", 404)
        val vm = testViewModel(api.repository())
        compose.renderScreen { MeasurementDataScreen(vm, testSession()) }
        compose.awaitText("128/82 mmHg")
        compose.waitUntil(10_000) { api.requests.any { it.endsWith("/documents/doc-1") } &&
            compose.onAllNodesWithText("From a document").fetchSemanticsNodes().isEmpty() }
    }

    @Test fun no_document_link_when_documents_are_off() {
        routeLinkedReading()
        val vm = testViewModel(api.repository())
        val session = testSession()
        compose.renderScreen { MeasurementDataScreen(vm, session.copy(featureFlags = session.featureFlags + ("documents" to false))) }
        compose.awaitText("128/82 mmHg")
        compose.onNodeWithText("From", substring = true).assertDoesNotExist()
        assertTrue(api.requests.none { it.endsWith("/documents/doc-1") })
    }

    private fun openRecentReadings() {
        compose.awaitText("▸  Charts and recent readings")
        compose.onNodeWithText("▸  Charts and recent readings", substring = false).performScrollTo().performClick()
    }

    private fun assertUnknownRow() {
        compose.awaitText("128/82 mmHg")
        val date = fmtInstant(measuredMillis("2026-09-08T08:00:00Z"))
        // Title and subtitle are separate siblings. Keep the date constraint to exclude the
        // profile snapshot.
        val dated = hasText(date, substring = false)
        compose.onNode(hasText("128/82 mmHg", substring = false) and (dated or hasAnySibling(dated)))
            .performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Manual", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Meter", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Companion", substring = true).assertDoesNotExist()
        compose.onAllNodes(SemanticsMatcher.keyIsDefined(SemanticsActions.CustomActions) and
            hasAnyDescendant(hasText("128/82 mmHg", substring = true))).assertCountEquals(0)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }
}
