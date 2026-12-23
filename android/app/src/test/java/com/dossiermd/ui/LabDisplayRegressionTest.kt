package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import java.util.Locale
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class LabDisplayRegressionTest {
    @get:Rule val compose = createComposeRule()
    private val gson = Gson()
    private var api: FakeApi? = null
    private lateinit var previousLocale: Locale

    @Before fun setup() { previousLocale = Locale.getDefault(); Locale.setDefault(Locale.UK) }
    @After fun cleanup() { api?.stop(); Locale.setDefault(previousLocale); OfflineState.markOnline() }

    @Test fun sleepDurationTicksRetainHoursAndMinutes() {
        val nights = gson.fromJson("""[
            {"id":"a","member_id":"mem-1","night_of":"2026-10-14","duration_basis":"reported","duration_min":420},
            {"id":"b","member_id":"mem-1","night_of":"2026-10-15","duration_basis":"reported","duration_min":480}
        ]""", Array<SleepEntryOut>::class.java).toList()
        compose.renderScreen { SleepTrendCard(nights) }
        // Canvas draws these same labels; include the midpoint in its accessible axis description.
        compose.onNodeWithContentDescription("Y axis: 8h, 7h 30m, 7h", substring = true).assertExists()
    }

    @Test fun personLabRangesRoundWhileVitalRangesStayUnchanged() {
        val result = LabResultOut("a", "hba1c", value = 6.24, unit = "%", ref_low = 4.05, ref_high = 6.15, flag = "critical_high")
        val panel = LabPanelOut("p", "mem-1", panel_type = "hba1c", panel_name = "HbA1c", collected_on = "2026-10-15", results = listOf(result))
        val reading = MeasurementOut("r", "mem-1", "weight", "kg", "2026-10-15T12:00:00Z", 72.0,
            canonical_value = 72.0, canonical_unit = "kg", canonical_status = "ready", canonical_version = 1)
        val range = MetricRangeOut("band", "mem-1", "weight", unit = "kg", low = 60.05, high = 80.15)
        // A vital's range is the server-delivered policy of its latest reading, shown as delivered.
        val fake = FakeApi().onSummaryPolicies(FAMILY_ID) { _, metric -> if (metric == "weight") testDelivered("kg", 60.05, 80.15) else null }
        api = fake
        val repo = fake.repository()
        compose.renderScreen { PersonVitalStories(Result.success(listOf(reading)), Result.success(listOf(panel)),
            Result.success(listOf(range)), {}, {}, {}, repo = repo, familyId = FAMILY_ID) }
        // A measurement band prints like its reading (fmtReadingValue); the delivered values are untouched.
        compose.awaitText("range ${fmtReadingValue(60.05)}–${fmtReadingValue(80.15)}")
        compose.onNodeWithText("range 4.1–6.2").assertExists()
        assertEquals(60.05, range.low!!, 0.0)
        assertEquals(80.15, range.high!!, 0.0)
        assertEquals(4.05, result.ref_low!!, 0.0)
        assertEquals(6.15, result.ref_high!!, 0.0)
        assertEquals("critical_high", result.flag)
    }

    @Test fun documentPreviewRoundsButReviewAndSaveKeepParsedPrecision() {
        OfflineState.markOnline()
        val base = "families/$FAMILY_ID"
        val candidate = ExtractedLabResult("hba1c", "HbA1c", 6.24, "%", 4.05, 6.15)
        val doc = DocumentOut("doc", "mem-1", filename = "Synthetic lab.txt", content_type = "text/plain", document_type = "lab_report", scan_status = "clean")
        val fake = FakeApi()
            .on("$base/documents", gson.toJson(listOf(doc)))
            .on("$base/documents/doc", gson.toJson(doc))
            .on("$base/lab-panels", "[]")
            .on("$base/lab-catalog", gson.toJson(LabCatalog()))
            .onMethod("$base/documents/doc/extract", "POST", """{"member_id":"mem-1","text_preview":"","candidates":[]}""")
            .onMethod("$base/documents/doc/lab-extract", "POST", gson.toJson(DocumentLabExtract(
                member_id = "mem-1", collected_on = "2026-10-15", candidates = listOf(candidate))))
            .onMethod("$base/lab-panels", "POST", gson.toJson(LabPanelOut("saved", "mem-1", panel_type = "custom", panel_name = "Panel", collected_on = "2026-10-15")), 201)
        api = fake
        val repo = fake.repository()
        compose.renderScreen { ParseDocumentScreen(repo, testSession(), "doc") }
        compose.awaitText("HbA1c: 6.2 %")
        compose.onNodeWithText("Review 1 lab result").performScrollTo().performClick()
        compose.awaitText("Save results")
        compose.onNodeWithText("6.24", substring = false).assertExists()
        compose.onNodeWithText("4.05", substring = false).assertExists()
        compose.onNodeWithText("6.15", substring = false).assertExists()
        compose.onNodeWithText("Save results").performClick()
        compose.awaitText("Saved as a lab panel")
        val body = fake.requestBodies.single { it.first == "POST" && it.second == "$base/lab-panels" }.third
        val saved = gson.fromJson(body, LabPanelCreate::class.java).results.single()
        assertEquals(6.24, saved.value!!, 0.0)
        assertEquals(4.05, saved.ref_low!!, 0.0)
        assertEquals(6.15, saved.ref_high!!, 0.0)
        assertEquals(6.24, candidate.value!!, 0.0)
    }
}
