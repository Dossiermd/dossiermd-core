package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DocumentsPartialFailureTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val document = """[{"id":"d1","member_id":"mem-1","filename":"Discharge summary.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"discharge_summary","size_bytes":1024,"linked_record_ids":[],"tags":[],"exclude_from_processing":false}]"""
    private val collection = """[{"id":"c1","member_id":"mem-1","name":"Imaging study","document_type":"imaging","document_count":3,"size_bytes":4096,"linked_record_ids":[]}]"""
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert"}]""")
            .on("$base/records", "[]")
    }
    @After fun stop() { OfflineState.markOnline(); api.stop() }
    private fun render(large: Boolean = false, onDocument: (String) -> Unit = {}, onCollection: (String) -> Unit = {}, session: com.dossiermd.data.Session = testSession()) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            DocumentsScreen(vm, session, onCollection, onOpenDocument = onDocument)
        }
    }
    private fun reads(path: String) = api.requests.count { it == "GET $base/$path" }
    @Test fun viewerNeverRequestsInboxCountsAndKeepsLibrary() {
        api.on("$base/documents", document).on("$base/collections", collection)
            .on("$base/inbox/counts", "{}", statusCode = 403)
        render(session = testSession(role = "viewer").copy(featureFlags = TEST_FEATURE_FLAGS + ("email_in" to true)))
        compose.awaitText("Discharge summary")
        compose.awaitText("Imaging study")
        assertEquals(0, reads("inbox/counts"))
        compose.onNodeWithText("Couldn't load — pull again later.").assertDoesNotExist()
    }
    @Test fun inboxCountForbiddenDoesNotHideEditorLibrary() {
        api.on("$base/documents", document).on("$base/collections", collection)
            .on("$base/inbox/counts", "{}", statusCode = 403)
        render(session = testSession().copy(featureFlags = TEST_FEATURE_FLAGS + ("email_in" to true)))
        compose.awaitText("Couldn't load — pull again later.")
        compose.awaitText("Discharge summary")
        compose.awaitText("Imaging study")
        assertEquals(1, reads("inbox/counts"))
        compose.onNodeWithText("Your library is hidden until access is restored.").assertDoesNotExist()
    }
    @Test fun inboxRefreshReadsCountsWithoutReloadingDocumentsOrCollections() {
        api.on("$base/documents", document).on("$base/collections", collection)
            .on("$base/inbox/counts", """{"ready":1}""")
        render(session = testSession().copy(featureFlags = TEST_FEATURE_FLAGS + ("email_in" to true)))
        compose.awaitText("Discharge summary")
        compose.awaitText("Imaging study")
        compose.awaitText("1 forwarded email to file")
        compose.runOnIdle { InboxRefresh.bump() }
        compose.waitForIdle()
        compose.waitUntil(5_000) { reads("inbox/counts") == 2 }
        compose.waitForIdle()
        assertEquals(1, reads("documents"))
        assertEquals(1, reads("collections"))
    }
    @Test fun documentsRefreshReloadsDocumentsAndCollectionsWithoutReadingCounts() {
        api.on("$base/documents", document).on("$base/collections", collection)
            .on("$base/inbox/counts", """{"ready":1}""")
        render(session = testSession().copy(featureFlags = TEST_FEATURE_FLAGS + ("email_in" to true)))
        compose.awaitText("Discharge summary")
        compose.awaitText("Imaging study")
        compose.awaitText("1 forwarded email to file")
        compose.runOnIdle { DocumentsRefresh.bump() }
        compose.waitForIdle()
        compose.waitUntil(5_000) { reads("documents") == 2 && reads("collections") == 2 }
        assertEquals(1, reads("inbox/counts"))
    }
    @Test fun dualFailureDoesNotClaimZeroOrAvailableRows() = dualFailure(false)
    @Test fun dualFailureDoubleTextKeepsOneCompleteRecovery() = dualFailure(true)
    private fun dualFailure(large: Boolean) {
        api.on("$base/documents", "{}", statusCode = 503).on("$base/collections", "{}", statusCode = 503)
        render(large)
        compose.awaitText("Could not load documents")
        compose.onNodeWithText("available files", substring = true).assertDoesNotExist()
        compose.onNodeWithText("still available", substring = true).assertDoesNotExist()
        compose.onNodeWithText("HTTP 503").assertExists()
        compose.onNodeWithText("Try again", substring = false).assertIsDisplayed().assertIsEnabled()
        compose.onNodeWithText("Scan document").assertIsDisplayed()
        compose.capture(if (large) "documents-dual-failure-dark-large" else "documents-dual-failure-light")
        api.on("$base/collections", collection).on("$base/documents", document)
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText("4 files across 1 person")
        assertEquals(2, reads("documents"))
        assertEquals(2, reads("collections"))
        compose.onNodeWithText("Could not load documents").assertDoesNotExist()
        assertTrue(api.requestBodies.none { it.first != "GET" })
    }
    @Test fun collectionFailureRetainsAvailableDocumentAndExactOpenAction() {
        api.on("$base/documents", document).on("$base/collections", "{}", statusCode = 503)
        var opened = ""
        render(onDocument = { opened = it })
        compose.awaitText("1 available file across 1 person")
        compose.awaitText("Discharge summary")
        compose.awaitText("Robert")
        compose.awaitText("The files below are still available.")
        compose.capture("documents-collection-failure-light")
        compose.onNodeWithText("Discharge summary").performScrollTo().performClick()
        assertEquals("d1", opened)
        assertTrue(api.requests.none { it.endsWith("/content") })
    }
    @Test fun documentFailureDoubleTextRetainsCollectionAndExactOpenAction() {
        api.on("$base/documents", "{}", statusCode = 503).on("$base/collections", collection)
        var opened = ""
        render(large = true, onCollection = { opened = it })
        compose.awaitText("3 available files across 1 person")
        compose.awaitText("Imaging study")
        compose.awaitText("Robert")
        compose.awaitText("Collections are still available.")
        compose.capture("documents-document-failure-dark-large")
        compose.onNodeWithText("Imaging study").performScrollTo().performClick()
        assertEquals("c1", opened)
        assertTrue(api.requestBodies.none { it.first != "GET" })
    }
}
