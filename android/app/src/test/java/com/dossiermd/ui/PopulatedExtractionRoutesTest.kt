package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PopulatedExtractionRoutesTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val session = androidx.compose.runtime.mutableStateOf(testSession())
    private val base = "families/$FAMILY_ID"
    private val path = "$base/documents/review-fixture"
    private val document = """{"id":"review-fixture","member_id":"mem-1","filename":"Clinic readings.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"lab","document_date":"2026-09-01","size_bytes":4096,"linked_record_ids":[],"tags":[],"exclude_from_processing":false}"""
    private val extraction = """{"member_id":"mem-1","text_preview":"Synthetic clinical extract. Weight 71 kg. End of source.","candidates":[{"metric_type":"weight","value":71,"unit":"kg","label":"Weight","context":"Weight 71 kg","source":"regex","confidence":0.7,"measured_at":"2026-09-01T08:30:00"}]}"""
    @Before fun setup() {
        session.value = testSession(); ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/notifications", "[]").on("$base/usage", "{}")
            .on("$base/documents", "[$document]").on(path, document).on("$base/records", "[]")
            .on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
            .on("$base/lab-panels", "[]")
            .on("$path/extract", extraction)
            .on("$path/lab-extract", """{"member_id":"mem-1","candidates":[]}""")
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null }
    private fun render(large: Boolean = false, dark: Boolean = false, direct: Boolean = false) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if (dark) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            MainShell(vm, AuthState.LoggedIn(session.value), foregroundServices = false,
                initialDestination = if (direct) "extract/review-fixture" else "document/review-fixture")
        }
        if (!direct) {
            compose.awaitText("Review extracted readings")
            compose.onNodeWithText("Review extracted readings").performScrollTo().performClick()
        }
    }
    private fun ready() { compose.awaitText("Likely") }
    private fun noImport() { Assert.assertTrue(api.requests.none { it == "POST $base/measurements" || it == "POST $base/lab-panels" }) }
    /** Opens the header's overflow menu ("View original document" no longer sits as a
     *  full-width button in the body). "Extract lab results" stays a visible in-body link, so it
     *  needs no menu. */
    private fun openDocumentActionsMenu() {
        compose.onNodeWithContentDescription("Document actions").performClick()
    }
    /** Triggers the candidate card's swipe-to-dismiss through its accessibility custom action
     *  ("Dismiss" is a swipe action, not a text button) — the same route a screen reader
     *  has, and reliable under a paused clock where a real swipe gesture is not. */
    private fun dismissCandidate() {
        compose.onNode(SemanticsMatcher.keyIsDefined(SemanticsActions.CustomActions))
            .fetchSemanticsNode().config[SemanticsActions.CustomActions].first { it.label == "Dismiss" }.action()
    }
    @Test fun reviewFindEditSkipDismissAndDiscardRemainExplicitWithoutSaving() {
        render(); ready(); compose.capture("actual-shell-extraction-review")
        compose.onNodeWithText("Find in document").performScrollTo().performClick()
        compose.onNodeWithText("Synthetic clinical extract. Weight 71 kg. End of source.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Hide document text").performClick()
        compose.onNodeWithText("Show full document text").performClick()
        compose.onNodeWithText("Value", substring = false).performScrollTo().performTextReplacement("71.5")
        // One switch instead of the Import/Skip chip pair.
        compose.onNode(isToggleable()).performScrollTo().performClick()
        compose.onNodeWithText("Import 0 readings").assertIsNotEnabled()
        compose.onNode(isToggleable()).performScrollTo().performClick()
        compose.onNodeWithText("Import 1 reading").assertIsEnabled()
        dismissCandidate()
        compose.awaitText("No results recognised. You can read the original document and add lab results by hand.")
        compose.onNodeWithText("Discard", substring = false).performClick()
        compose.awaitText("Load PDF preview")
        noImport()
    }
    @Test fun failedExtractionRetriesAndLargeDarkBackReturnsToDocument() {
        api.on("$path/extract", "{}", 503)
        render(large = true, dark = true)
        compose.awaitText("Retry extraction")
        compose.capture("actual-shell-extraction-error-large-dark")
        api.on("$path/extract", extraction)
        compose.onNodeWithText("Retry extraction").performScrollTo().performClick()
        ready(); compose.capture("actual-shell-extraction-review-large-dark")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Load PDF preview")
        Assert.assertEquals(2, api.requests.count { it == "POST $path/extract" })
        noImport()
    }
    @Test fun directMetadataFailureCanRetryAndNeverStartsExtractionEarly() {
        api.on(path, "{}", 503)
        render(direct = true)
        compose.awaitText("This document couldn't be loaded. Try again.")
        Assert.assertTrue(api.requests.none { it == "POST $path/extract" })
        api.on(path, document)
        compose.onNodeWithText("Try again").performClick(); ready()
        noImport()
    }
    @Test fun originalOpenFailureStaysVisibleAndImportFailureRetainsEditedValue() {
        render(); ready()
        api.on("$path/content", "{}", 503)
        openDocumentActionsMenu()
        compose.onNodeWithText("View original document").performClick()
        compose.awaitText("Preview unavailable. Try again, or try opening the original document below.")
        compose.onNodeWithText("Close").performClick()
        compose.onNodeWithText("Value", substring = false).performScrollTo().performTextReplacement("72.5")
        api.onMethod("$base/measurements", "POST", "{}", 503)
        compose.onNodeWithText("Import 1 reading").performClick()
        // The import is one keyed attempt, and a 5xx is an unknown outcome — kept with
        // Retry, which resends the same key and bytes.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("72.5").assertExists()
        api.onMethod("$base/measurements", "POST", """{"id":"reading","member_id":"mem-1","metric_type":"weight","value":72.5,"unit":"kg","measured_at":"2026-09-01T08:30:00"}""", 200)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Saved 1 reading.")
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == "$base/measurements" }
        Assert.assertEquals(2, writes.size)
        Assert.assertTrue(writes.all { it.third.contains("72.5") && it.third.contains("2026-09-01T08:30:00") })
    }
    /** No way out while readings save — not the review's own Back, and not the shell's either, which a
     *  screen's null onBack would otherwise fall back to (a document is a Records drill-down). */
    @Test fun noBackWhileReadingsSave() {
        render(); ready()
        api.onMethod("$base/measurements", "POST", """{"id":"reading","member_id":"mem-1","metric_type":"weight","value":71,"unit":"kg","measured_at":"2026-09-01T08:30:00"}""", 200, bodyDelayMs = 4_000)
        compose.onNodeWithText("Import 1 reading").performClick()
        compose.waitUntil(10_000) { api.requests.any { it == "POST $base/measurements" } }
        compose.onAllNodesWithContentDescription("Back").assertCountEquals(0)
        // The save settles (either way) and the review's own Back returns.
        compose.waitUntil(20_000) { compose.onAllNodesWithContentDescription("Back").fetchSemanticsNodes().isNotEmpty() }
    }
    // The panel create is a keyed attempt, so a 5xx is an unknown outcome (Retry resends it).
    @Test fun extractedLabEditorRetainsChangesAfterFailedSaveAndRetries() = labFailureRetry(503, "{}",
        KEYED_WRITE_UNKNOWN, capture = true)
    @Test fun extractedLabEditorShowsTheJson422Reason() = labFailureRetry(422,
        """{"detail":"each analyte may appear only once per panel"}""",
        "each analyte may appear only once per panel", capture = false)

    private fun labFailureRetry(status: Int, body: String, message: String, capture: Boolean) {
        api.on("$path/lab-extract", """{"member_id":"mem-1","text_preview":"Haemoglobin 13.4 g/dL","panel_type_guess":"custom","collected_on":"2026-09-01","candidates":[{"analyte":"haemoglobin","analyte_label":"Haemoglobin","value":13.4,"unit":"g/dL","label":"Haemoglobin","context":"Haemoglobin 13.4 g/dL","source":"regex","confidence":1.0}]}""")
        render(dark = true); ready()
        // Now a visible link, not folded into the overflow menu.
        compose.onNodeWithText("Extract lab results").performClick()
        compose.awaitText("Save results")
        compose.onNodeWithText("Panel name").performScrollTo().performTextReplacement("Reviewed synthetic panel")
        api.onMethod("$base/lab-panels", "POST", body, status)
        compose.onNodeWithText("Save results").performClick(); compose.awaitText(message)
        compose.onNodeWithText("Reviewed synthetic panel").assertExists()
        if (capture) compose.captureDialog("actual-shell-extraction-lab-save-error-dark")
        api.onMethod("$base/lab-panels", "POST", """{"id":"panel","member_id":"mem-1","document_id":"review-fixture","panel_type":"custom","panel_name":"Reviewed synthetic panel","collected_on":"2026-09-01","results":[]}""", 200)
        // An unknown outcome locks the draft: Retry resends it. A refusal leaves it correctable.
        compose.onNodeWithText(if (status >= 500) "Retry" else "Save results", substring = false).performClick()
        compose.awaitText("Lab panel saved.")
        Assert.assertEquals(2, api.requests.count { it == "POST $base/lab-panels" })
        api.assertOneCreateKey("$base/lab-panels")
        compose.awaitText("Saved as a lab panel")
        compose.onAllNodesWithText("Extract lab results").assertCountEquals(0)
        compose.onAllNodesWithText("Review 1 lab result").assertCountEquals(0)
        compose.onNodeWithText("Edit saved panel: Reviewed synthetic panel").performScrollTo().performClick()
        compose.awaitText("Save changes")
        compose.onAllNodesWithText("Save results").assertCountEquals(0)
        Assert.assertEquals(2, api.requests.count { it == "POST $base/lab-panels" })
    }

    @Test fun savedPanelEditRetainsJsonFailureAndClearsOptionalTextOnRetry() {
        val saved = """{"id":"panel","member_id":"mem-1","document_id":"review-fixture","panel_type":"custom","panel_name":"Saved bloods","collected_on":"2026-09-01","lab_name":"Synthetic lab","notes":"Synthetic notes","results":[{"id":"result","analyte":"synthetic","value":1,"flag":"normal"}]}"""
        api.on("$base/lab-panels", "[$saved]")
        render(direct = true)
        compose.awaitText("Saved as a lab panel")
        compose.onNodeWithText("Edit saved panel: Saved bloods").performScrollTo().performClick()
        compose.awaitText("Save changes")
        compose.onNodeWithText("Lab / provider (optional)").performScrollTo().performTextReplacement("")
        compose.onNodeWithText("Notes (optional)").performScrollTo().performTextReplacement("")
        val panelPath = "$base/lab-panels/panel"
        api.onMethod(panelPath, "PATCH", """{"detail":"Synthetic validation reason"}""", 422)
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Synthetic validation reason")
        api.onMethod(panelPath, "PATCH", saved.replace("Saved bloods", "Updated bloods"), 200)
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Edit saved panel: Updated bloods")
        val writes = api.requestBodies.filter { it.first == "PATCH" && it.second == panelPath }
        Assert.assertEquals(2, writes.size)
        writes.forEach { (_, _, json) ->
            val body = com.google.gson.JsonParser.parseString(json).asJsonObject
            Assert.assertTrue(body.has("lab_name") && body["lab_name"].isJsonNull)
            Assert.assertTrue(body.has("notes") && body["notes"].isJsonNull)
        }
        noImport()
    }

    @Test fun labOnlyReportOffersResultsWithoutSavingOrNeedingAnotherExtraction() {
        api.on("$path/extract", """{"member_id":"mem-1","text_preview":"HbA1c 42 mmol/mol","candidates":[]}""")
            .on("$path/lab-extract", """{"member_id":"mem-1","panel_type_guess":"custom","candidates":[{"analyte":"hba1c","analyte_label":"HbA1c","value":42,"unit":"mmol/mol","ref_low":20,"ref_high":41,"label":"HbA1c","context":"HbA1c 42 mmol/mol","source":"regex","confidence":1.0}]}""")
        render()
        compose.awaitText("Review 1 lab result")
        compose.onNodeWithText("Review 1 lab result").performScrollTo().performClick()
        compose.awaitText("Save results")
        compose.onNodeWithText("mmol/mol").assertExists()
        noImport()
        Assert.assertEquals(1, api.requests.count { it == "POST $path/lab-extract" })
    }

    @Test fun reportWithoutPrintedRangesNeverSavesAPercentLimitWithMmolPerMol() {
        api.on("$base/lab-catalog", """{"analytes":[{"key":"hba1c","label":"HbA1c","unit":"%","ref_high":5.7}],"panels":[{"key":"custom","label":"Test results","analytes":[]}]}""")
            .on("$path/extract", """{"member_id":"mem-1","candidates":[]}""")
            .on("$path/lab-extract", """{"member_id":"mem-1","panel_type_guess":"custom","collected_on":"2026-09-01","candidates":[{"analyte":"hba1c","analyte_label":"HbA1c","value":35,"unit":"mmol/mol","label":"HbA1c","context":"HbA1c 35 mmol/mol","source":"regex","confidence":1.0}]}""")
        render()
        compose.awaitText("Review 1 lab result")
        compose.onNodeWithText("Review 1 lab result").performScrollTo().performClick()
        compose.awaitText("Save results")
        compose.onNodeWithText("Ref. high").performScrollTo()
        Assert.assertEquals("", compose.onNodeWithText("Ref. high").fetchSemanticsNode()
            .config[androidx.compose.ui.semantics.SemanticsProperties.EditableText].text)
        compose.onAllNodesWithText("High").assertCountEquals(0)
        noImport()
        api.onMethod("$base/lab-panels", "POST", """{"id":"panel","member_id":"mem-1","document_id":"review-fixture","panel_type":"custom","panel_name":"Blood test","collected_on":"2026-09-01","results":[]}""", 200)
        compose.onNodeWithText("Save results").performClick()
        compose.awaitText("Saved as a lab panel")
        val body = api.requestBodies.single { it.first == "POST" && it.second == "$base/lab-panels" }.third
        val result = com.google.gson.JsonParser.parseString(body).asJsonObject.getAsJsonArray("results")[0].asJsonObject
        Assert.assertEquals("mmol/mol", result.get("unit").asString)
        Assert.assertTrue(!result.has("ref_high") || result.get("ref_high").isJsonNull)
    }

    @Test fun aResultPrintedOnlyAsALimitIsPreviewedAsPrinted() {
        api.on("$path/extract", """{"member_id":"mem-1","candidates":[]}""")
            .on("$path/lab-extract", """{"member_id":"mem-1","candidates":[{"analyte":"crp","analyte_label":"CRP","value":null,"value_text":"< 0.5","ref_text":"< 5","unit":"mg/L"}]}""")
        render()
        compose.awaitText("CRP: < 0.5 mg/L")
    }

    @Test fun manualLabEntryRemainsAvailableWhenSuggestionsAreUnavailable() {
        session.value = testSession(featureFlags = TEST_FEATURE_FLAGS + ("lab_extraction" to false))
        api.on(path, document.dropLast(1) + """, "parse_status":"parsed", "extracted_count":6}""")
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            MainShell(vm, AuthState.LoggedIn(session.value), foregroundServices = false,
                initialDestination = "document/review-fixture")
        }
        compose.awaitText("Add lab results by hand")
        compose.onNodeWithText("Add lab results by hand").performScrollTo().performClick()
        compose.awaitText("Save results")
        Assert.assertTrue(api.requests.none { it == "POST $path/extract" || it == "POST $path/lab-extract" })
        noImport()
    }

    @Test fun manualLabSaveFailureRetainsDraftAndRetryUpdatesTheDocumentReview() {
        render(); ready()
        compose.onNodeWithText("Add lab results by hand").performScrollTo().performClick()
        compose.awaitText("Save results")
        compose.onNodeWithText("Analyte name").performScrollTo().performTextInput("Synthetic marker")
        compose.onNode(hasText("Value", substring = false) and hasAnyAncestor(isDialog())).performScrollTo().performTextInput("2.5")
        compose.onNodeWithText("Panel name", substring = false).performScrollTo().performTextReplacement("Manual synthetic panel")
        api.onMethod("$base/lab-panels", "POST", """{"detail":"Synthetic server diagnostic"}""", 503)
        compose.onNodeWithText("Save results").performClick()
        // A 5xx on the keyed panel create is an unknown outcome; Retry resends it.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Manual synthetic panel").assertExists()
        compose.onNodeWithText("2.5", substring = false).assertExists()
        api.onMethod("$base/lab-panels", "POST", """{"id":"manual-panel","member_id":"mem-1","document_id":"review-fixture","panel_type":"custom","panel_name":"Manual synthetic panel","collected_on":"2026-09-01","results":[]}""", 201)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Saved as a lab panel")
        compose.onAllNodesWithText("Add lab results by hand").assertCountEquals(0)
        compose.awaitText("Edit saved panel: Manual synthetic panel")
        compose.awaitText(ADD_ANOTHER_LAB_PANEL)
        Assert.assertEquals(2, api.requests.count { it == "POST $base/lab-panels" })
        api.assertOneCreateKey("$base/lab-panels")
    }

    @Test fun reloadedDocumentUsesLinkedPanelInsteadOfOfferingDuplicateSuggestions() {
        val saved = """{"id":"panel","member_id":"mem-1","document_id":"review-fixture","panel_type":"custom","panel_name":"Saved bloods","collected_on":"2026-09-01","results":[]}"""
        api.on("$base/lab-panels", "[$saved]")
            .on("$path/lab-extract", """{"member_id":"mem-1","candidates":[{"analyte":"hba1c","analyte_label":"HbA1c","value":35,"unit":"mmol/mol"}]}""")
        render(direct = true)
        compose.awaitText("Saved as a lab panel")
        compose.onAllNodesWithText("Review 1 lab result").assertCountEquals(0)
        compose.onAllNodesWithText("Extract lab results").assertCountEquals(0)
        compose.awaitText("Edit saved panel: Saved bloods")
        noImport()
    }

    @Test fun unreadableSavedPanelsBlockDuplicateCreationAndCanRetry() {
        api.on("$base/lab-panels", "{}", 503)
        render(direct = true)
        compose.awaitText("Couldn't check saved lab panels. Try again.")
        compose.onAllNodesWithText("Extract lab results").assertCountEquals(0)
        noImport()
        compose.settleFakeApi()
        val extractions = api.requests.count { it.contains("/extract") }
        api.on("$base/lab-panels", "[]")
        // "Try again" re-reads only the panel list, never the extraction.
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Extract lab results")
        Assert.assertEquals(extractions, api.requests.count { it.contains("/extract") })
        noImport()
    }

    @Test fun everyPanelLinkedToTheDocumentIsListedAndEditsItsOwnPerson() {
        val mine = """{"id":"panel-1","member_id":"mem-1","document_id":"review-fixture","panel_type":"custom","panel_name":"Morning bloods","collected_on":"2026-09-01","results":[{"id":"r1","analyte":"synthetic","value":1,"flag":"normal"}]}"""
        val theirs = """{"id":"panel-2","member_id":"mem-2","document_id":"review-fixture","panel_type":"custom","panel_name":"Partner bloods","collected_on":"2026-09-01","results":[{"id":"r2","analyte":"synthetic","value":2,"flag":"normal"}]}"""
        val other = """{"id":"panel-3","member_id":"mem-1","document_id":"another","panel_type":"custom","panel_name":"Unrelated bloods","collected_on":"2026-09-01","results":[]}"""
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Sam Ellison","is_self":false}]""")
            .on("$base/lab-panels", "[$mine,$theirs,$other]")
        render(direct = true)
        compose.awaitText("Saved as 2 lab panels")
        compose.awaitText("Edit saved panel: Morning bloods")
        compose.onAllNodesWithText("Edit saved panel: Unrelated bloods").assertCountEquals(0)
        compose.onAllNodesWithText("Extract lab results").assertCountEquals(0)
        // The family-wide list, never one person's.
        Assert.assertTrue(api.requestUrls.filter { it.contains("/lab-panels?") }.none { it.contains("member_id=") })
        compose.awaitText(ADD_ANOTHER_LAB_PANEL)
        val panelPath = "$base/lab-panels/panel-2"
        api.onMethod(panelPath, "PATCH", theirs.replace("Partner bloods", "Partner bloods updated"), 200)
        compose.onNodeWithText("Edit saved panel: Partner bloods").performScrollTo().performClick()
        compose.awaitText("Save changes")
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Edit saved panel: Partner bloods updated")
        Assert.assertEquals(1, api.requests.count { it == "PATCH $panelPath" })
        Assert.assertEquals("mem-1", ActivePerson.memberId)
        noImport()
    }
    @Test fun accountChangeClearsEditedCandidatesAndRespectsNewProcessingExclusion() {
        render(); ready()
        compose.onNodeWithText("Value", substring = false).performScrollTo().performTextReplacement("77.7")
        api.on(path, document.replace("\"exclude_from_processing\":false", "\"exclude_from_processing\":true"))
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "other-synthetic-account")) }
        compose.onNodeWithText("77.7").assertDoesNotExist()
        compose.awaitText("This document is excluded from processing.")
        Assert.assertEquals(1, api.requests.count { it == "POST $path/extract" })
        noImport()
    }
}
