package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * On the real ParseDocumentScreen: review is never marked automatically, the one explicit
 * action sends the version pinned from a LIVE document read, a suggestion stamped with another
 * version (or the server's 409) retires it until "Refresh suggestions" re-reads the document, and
 * viewers see no action. TWIN: web ParseDocumentPage.test.tsx "document review" (iOS has the pure DocumentReviewTests.swift
 * only; tracked as an issue).
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentReviewScreenTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    private val base = "families/$FAMILY_ID"
    private val path = "$base/documents/doc-1"
    private fun document(version: Int = 7, reviewedAt: String? = null, method: String? = null, parse: String = "parsed") =
        """{"id":"doc-1","member_id":"mem-1","filename":"Synthetic.pdf","content_type":"application/pdf","document_type":"lab","size_bytes":10,"linked_record_ids":[],"tags":[],"exclude_from_processing":false,"scan_status":"clean","parse_status":"$parse","extraction_review_version":$version,"extraction_reviewed_at":${reviewedAt?.let { "\"$it\"" } ?: "null"},"extraction_review_method":${method?.let { "\"$it\"" } ?: "null"}}"""
    private fun extraction(version: Int = 7, empty: Boolean = false) = """{"member_id":"mem-1","text_preview":"","extraction_review_version":$version,"candidates":${if (empty) "[]" else """[
        {"metric_type":"weight","value":71,"unit":"kg","label":"Synthetic weight","context":"","measured_at":"2026-09-01T08:30:00","source":"regex","confidence":1}]"""}}"""
    private fun labs(version: Int = 7) = """{"member_id":"mem-1","candidates":[],"extraction_review_version":$version}"""
    private val reading = """{"id":"reading","member_id":"mem-1","metric_type":"weight","value":71,"unit":"kg","measured_at":"2026-09-01T08:30:00"}"""
    private lateinit var api: FakeApi

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"; PendingNav.route = null; OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Synthetic patient","is_self":true}]""")
            .on("$base/records", "[]").on("$base/notifications", "[]").on("$base/usage", "{}")
            .on("$base/documents", "[${document()}]").on(path, document())
            .on("$base/lab-panels", "[]").on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
            .on("$path/extract", extraction()).on("$path/lab-extract", labs())
            .onMethod("$base/measurements", "POST", reading, 200)
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null; OfflineState.markOnline() }

    private fun render(role: String = "owner") {
        val repo = api.repository()
        val session = mutableStateOf(testSession(role = role))
        compose.renderScreen { ParseDocumentScreen(repo, session.value, "doc-1") }
    }
    private fun patches() = api.requestBodies.filter { it.first == "PATCH" && it.second == path }.map { JsonParser.parseString(it.third) }
    private fun awaitMarkEnabled() {
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasTestTag("document.review.mark") and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
    }

    @Test fun importingReadingsSendsNoDocumentUpdate() {
        render()
        compose.awaitText("Import 1 reading")
        compose.onNodeWithText("Import 1 reading").performClick()
        compose.awaitText("Saved 1 reading.")
        awaitMarkEnabled()
        Assert.assertEquals(emptyList<Any>(), patches())
    }

    @Test fun markReviewCompleteSendsThePinnedVersionEvenWithNothingFound() {
        api.on("$path/extract", extraction(empty = true))
            .onMethod(path, "PATCH", document(reviewedAt = "2026-09-02T10:00:00Z", method = "explicit"), 200)
        render()
        compose.awaitText(REVIEW_HELPER)
        awaitMarkEnabled()
        compose.onNodeWithTag("document.review.mark").performScrollTo().performClick()
        compose.awaitText(REVIEW_MARKED_COMPLETE)
        Assert.assertEquals(listOf(JsonParser.parseString("""{"extraction_reviewed":true,"review_version":7}""")), patches())
        compose.onNodeWithTag("document.review.reopen").assertExists()
    }

    @Test fun aSuggestionWithAnotherVersionSendsNothingUntilRefreshRereadsTheDocument() {
        api.on("$path/lab-extract", labs(version = 8))
        render()
        compose.awaitText(REVIEW_CHANGED_MESSAGE)
        compose.onNodeWithTag("document.review.mark").assertIsNotEnabled()
        Assert.assertEquals(emptyList<Any>(), patches())
        val reads = api.requests.count { it == "GET $path" }
        api.on(path, document(version = 8)).on("$path/extract", extraction(version = 8))
            .onMethod(path, "PATCH", document(version = 8, reviewedAt = "2026-09-02T10:00:00Z", method = "explicit"), 200)
        compose.onNodeWithTag("document.review.refresh").performScrollTo().performClick()
        awaitMarkEnabled()
        Assert.assertTrue("refresh re-reads the document", api.requests.count { it == "GET $path" } > reads)
        compose.onNodeWithTag("document.review.mark").performScrollTo().performClick()
        compose.awaitText(REVIEW_MARKED_COMPLETE)
        Assert.assertEquals(listOf(JsonParser.parseString("""{"extraction_reviewed":true,"review_version":8}""")), patches())
    }

    @Test fun theServersChangedRefusalRetiresTheActionAndIsNeverRetried() {
        api.onMethod(path, "PATCH", """{"detail":{"code":"document_review_changed","message":"server"}}""", 409)
        render()
        awaitMarkEnabled()
        compose.onNodeWithTag("document.review.mark").performScrollTo().performClick()
        compose.awaitText(REVIEW_CHANGED_MESSAGE)
        compose.onNodeWithTag("document.review.mark").assertIsNotEnabled()
        Assert.assertEquals(1, patches().size)
    }

    @Test fun theUpgradeRefusalSaysToUpdateTheApp() {
        api.onMethod(path, "PATCH", """{"detail":{"code":"review_upgrade_required","message":"server"}}""", 409)
        render()
        awaitMarkEnabled()
        compose.onNodeWithTag("document.review.mark").performScrollTo().performClick()
        compose.awaitText(REVIEW_UPGRADE_MESSAGE)
        Assert.assertEquals(1, patches().size)
    }

    @Test fun reopenSendsOnlyTheFlagAndChangesStateOnlyAfterSuccess() {
        val reviewed = document(reviewedAt = "2026-09-02T10:00:00Z", method = "explicit")
        api.on(path, reviewed).onMethod(path, "PATCH", document(), 200, bodyDelayMs = 1_500)
        render()
        compose.awaitText(REVIEW_MARKED_COMPLETE)
        compose.onNodeWithTag("document.review.reopen").performScrollTo().performClick()
        compose.waitUntil(10_000) { patches().isNotEmpty() }
        compose.onNodeWithText(REVIEW_MARKED_COMPLETE).assertExists()
        compose.waitUntil(10_000) { compose.onAllNodesWithTag("document.review.mark").fetchSemanticsNodes().isNotEmpty() }
        Assert.assertEquals(listOf(JsonParser.parseString("""{"extraction_reviewed":false}""")), patches())
    }

    // Visibility parity with web: the action exists once metadata says parsed/skipped, even where
    // no suggestion loads (a document excluded from processing) or the extraction was denied.
    @Test fun aDocumentExcludedFromProcessingCanStillBeMarkedWithNoPreviewRead() {
        val excluded = document(parse = "skipped").replace("\"exclude_from_processing\":false", "\"exclude_from_processing\":true")
        api.on(path, excluded).on("$base/documents", "[$excluded]")
            .onMethod(path, "PATCH", document(parse = "skipped", reviewedAt = "2026-09-02T10:00:00Z", method = "explicit"), 200)
        render()
        compose.awaitText("This document is excluded from processing.")
        awaitMarkEnabled()
        compose.onNodeWithTag("document.review.mark").performScrollTo().performClick()
        compose.awaitText(REVIEW_MARKED_COMPLETE)
        Assert.assertEquals(listOf(JsonParser.parseString("""{"extraction_reviewed":true,"review_version":7}""")), patches())
        Assert.assertTrue("no preview is read", api.requests.none { it.contains("extract") })
    }

    @Test fun aDeniedExtractionKeepsTheReviewAction() {
        api.on("$path/extract", """{"detail":{"code":"private_source","message":"server"}}""", statusCode = 409)
            .onMethod(path, "PATCH", document(reviewedAt = "2026-09-02T10:00:00Z", method = "explicit"), 200)
        render()
        compose.awaitText("This document contains private information and cannot be processed.")
        awaitMarkEnabled()
        compose.onNodeWithTag("document.review.mark").performScrollTo().performClick()
        compose.awaitText(REVIEW_MARKED_COMPLETE)
        Assert.assertEquals(listOf(JsonParser.parseString("""{"extraction_reviewed":true,"review_version":7}""")), patches())
    }

    @Test fun aViewerSeesTheStatusButNoAction() {
        api.on(path, document(reviewedAt = "2026-09-02T10:00:00Z", method = "legacy_unknown"))
        render(role = "viewer")
        compose.awaitText(PREVIOUSLY_REVIEWED)
        compose.onNodeWithTag("document.review.reopen").assertDoesNotExist()
        compose.onNodeWithTag("document.review.mark").assertDoesNotExist()
        Assert.assertEquals(emptyList<Any>(), patches())
    }
}
