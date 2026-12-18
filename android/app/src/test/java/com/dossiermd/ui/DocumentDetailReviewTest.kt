package com.dossiermd.ui

import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The document detail holds the one review section and every linked lab panel with automatic
 * extraction OFF, and sends no extraction request (/extract, /lab-extract, /reparse).
 * TWIN: web DocumentPage.test.tsx "review with extraction off" ↔ iOS DocumentDetail.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [35], application = android.app.Application::class)
class DocumentDetailReviewTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val path = "$base/documents/doc-1"
    private fun document(version: Int, reviewed: Boolean = false) =
        """{"id":"doc-1","member_id":"mem-1","filename":"Clinic letter.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"letter","size_bytes":2048,"extracted_count":0,"parse_status":"parsed","linked_record_ids":[],"tags":[],"exclude_from_processing":false,"extraction_review_version":$version,""" +
            (if (reviewed) """"extraction_reviewed_at":"2026-09-02T10:00:00Z","extraction_review_method":"explicit"}""" else """"extraction_reviewed_at":null}""")
    private val panel = """{"id":"panel-2","member_id":"mem-2","document_id":"doc-1","panel_type":"custom","panel_name":"Partner bloods","collected_on":"2026-09-01","results":[{"id":"r1","analyte":"synthetic","value":1,"flag":"normal"}]}"""
    private val offSession = testSession(featureFlags = TEST_FEATURE_FLAGS + ("lab_extraction" to false))

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Sam Ellison","is_self":false}]""")
            .on("$base/documents", "[${document(4)}]").on(path, document(4))
            .on("$base/collections", "[]").on("$base/records", "[]")
            .on("$base/lab-panels", "[$panel]")
            .on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
    }
    @After fun teardown() { OfflineState.markOnline(); api.stop() }
    private fun render() {
        val repo = api.repository()
        compose.renderScreen { DocumentDetailScreen(repo, offSession, "doc-1", {}) }
    }
    private fun noExtraction() {
        Assert.assertTrue(api.requests.toList().none { it.endsWith("/extract") || it.endsWith("/lab-extract") || it.endsWith("/reparse") })
    }
    private fun patches() = api.requestBodies.filter { it.first == "PATCH" && it.second == path }.map { it.third }

    @Test fun reviewAndLinkedPanelWorkWithExtractionOff() {
        api.onMethod(path, "PATCH", document(4, reviewed = true), 200)
        render()
        compose.awaitText("Text read")
        compose.awaitText(MARK_REVIEW_COMPLETE)
        compose.waitUntil(10_000) { runCatching { compose.onNodeWithTag("document.review.mark").assertIsEnabled(); true }.getOrDefault(false) }
        compose.onNodeWithTag("document.review.mark").performScrollTo().performClick()
        compose.awaitText(REVIEW_MARKED_COMPLETE)
        Assert.assertTrue(patches().single().contains("\"review_version\":4"))
        api.onMethod(path, "PATCH", document(5), 200)
        compose.onNodeWithTag("document.review.reopen").performScrollTo().performClick()
        compose.waitUntil(10_000) { patches().size == 2 }
        Assert.assertTrue(patches().last().contains("\"extraction_reviewed\":false"))

        api.onMethod("$base/lab-panels/panel-2", "PATCH", panel.replace("Partner bloods", "Partner bloods edited"), 200)
        compose.awaitText("Edit saved panel: Partner bloods")
        compose.onNodeWithText("Edit saved panel: Partner bloods").performScrollTo().performClick()
        compose.awaitText("Save changes")
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Edit saved panel: Partner bloods edited")
        Assert.assertEquals(1, api.requests.count { it == "PATCH $base/lab-panels/panel-2" })
        // The family's whole panel list, never one person's.
        Assert.assertTrue(api.requestUrls.filter { it.contains("/lab-panels?") }.none { it.contains("member_id=") })
        noExtraction()
    }

    @Test fun refreshReviewReReadsMetadataOnlyThenReviewsAtTheNewVersion() {
        api.onMethod(path, "PATCH", """{"detail":{"code":"document_review_changed","message":"changed"}}""", 409)
        render()
        compose.awaitText(MARK_REVIEW_COMPLETE)
        compose.waitUntil(10_000) { runCatching { compose.onNodeWithTag("document.review.mark").assertIsEnabled(); true }.getOrDefault(false) }
        compose.onNodeWithTag("document.review.mark").performScrollTo().performClick()
        compose.awaitText(REFRESH_REVIEW)
        api.on(path, document(6))
        api.onMethod(path, "PATCH", document(6, reviewed = true), 200)
        compose.onNodeWithTag("document.review.refresh").performScrollTo().performClick()
        compose.waitUntil(10_000) { runCatching { compose.onNodeWithTag("document.review.mark").assertIsEnabled(); true }.getOrDefault(false) }
        compose.onNodeWithTag("document.review.mark").performScrollTo().performClick()
        compose.awaitText(REVIEW_MARKED_COMPLETE)
        Assert.assertTrue(patches().last().contains("\"review_version\":6"))
        noExtraction()
    }
}
