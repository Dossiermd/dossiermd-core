package com.dossiermd.ui.screens

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.ui.*
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [35], application = android.app.Application::class)
class DocumentLifecycleRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val filename = "Discharge summary.pdf"
    private val libraryTitle = "Discharge summary"
    private val document = """{"id":"doc-1","member_id":"mem-1","filename":"Discharge summary.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"discharge_summary","size_bytes":245760,"extracted_count":0,"parse_status":"parsed","linked_record_ids":[],"tags":[],"exclude_from_processing":false}"""
    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/documents", "[$document]").on("$base/documents/doc-1", document)
            .on("$base/collections", "[]").on("$base/records", "[]")
    }
    @After fun teardown() { OfflineState.markOnline(); api.stop() }
    private fun library(theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f, role: String = "owner") {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = fontScale) { DocumentsScreen(vm, testSession(role = role), {}) }
    }
    private fun openDelete(libraryHost: Boolean = true) {
        // Dialog screenshots include their host window: await the complete known library
        // before opening so a later person/count read cannot change the dimmed background.
        if (libraryHost) {
            compose.awaitText("1 file across 1 person")
            compose.awaitText("Robert")
        }
        // A read that redraws the row in the middle of the long press cancels it.
        compose.settleFakeApi()
        compose.onNodeWithText(if (libraryHost) libraryTitle else filename).performTouchInput { longClick() }
        compose.awaitText("Delete document")
        compose.onNodeWithText("Delete document").performScrollTo().performClick()
        compose.awaitText("Delete this document?")
    }
    private fun deletes() = api.requests.count { it == "DELETE $base/documents/doc-1" }

    @Test fun cancellationNeverDeletesAndSuccessfulDeleteReloadsLibrary() {
        library()
        compose.awaitText(libraryTitle)
        openDelete()
        compose.captureDialog("document-delete-confirmation")
        Assert.assertEquals(0, deletes())
        compose.onNodeWithText("Cancel").performClick()
        compose.shows(libraryTitle)
        Assert.assertEquals(0, deletes())
        openDelete()
        api.on("$base/documents/doc-1", "", 204).on("$base/documents", "[]")
        compose.onNodeWithText("Delete document").performClick()
        compose.awaitText("Nothing filed yet")
        Assert.assertEquals(1, deletes())
        Assert.assertTrue(api.requests.count { it == "GET $base/documents" } >= 2)
    }
    @Test fun failedDeleteRetainsFileAndSupportsRetryAtLargeText() {
        library(ThemeMode.DARK, 2f)
        compose.awaitText(libraryTitle)
        openDelete()
        api.on("$base/documents/doc-1", "{}", 503)
        compose.onNodeWithText("Delete document").performClick()
        compose.awaitText("Couldn't delete this document. Try again.")
        compose.shows(libraryTitle)
        compose.captureDialog("document-delete-error-large-dark")
        api.on("$base/documents/doc-1", "", 204).on("$base/documents", "[]")
        compose.onNodeWithText("Delete document").performClick()
        compose.awaitText("Nothing filed yet")
        Assert.assertEquals(2, deletes())
    }
    @Test fun viewOnlyHasNoDeleteAction() {
        library(role = "viewer")
        compose.awaitText(libraryTitle)
        compose.onNodeWithText(libraryTitle).performTouchInput { longClick() }
        compose.onNodeWithText("Delete document").assertDoesNotExist()
        Assert.assertEquals(0, deletes())
    }
    @Test fun offlineTransitionDisablesPendingConfirmation() {
        library()
        compose.awaitText(libraryTitle)
        openDelete()
        compose.runOnIdle { OfflineState.markOffline(1) }
        compose.onNodeWithText("Delete document").assertIsNotEnabled()
        compose.onNodeWithText("Cancel").performClick()
        Assert.assertEquals(0, deletes())
    }
    @Test fun populatedOfflineDisablesPinnedWritesWithoutHidingTheLibrary() {
        library()
        compose.awaitText(libraryTitle)
        compose.runOnIdle { OfflineState.markOffline(1) }
        compose.onNodeWithText(libraryTitle).assertIsDisplayed()
        compose.onNodeWithText("Scan document", substring = false).assertIsDisplayed().assertIsNotEnabled()
        compose.onNodeWithText("Upload", substring = false).assertIsDisplayed().assertIsNotEnabled()
        Assert.assertTrue(api.requestBodies.none { it.first != "GET" })
    }

    @Test fun detailReturnsOnlyAfterConfirmedDeletion() {
        var backCount = 0
        val repo = api.repository()
        compose.renderScreen { DocumentDetailScreen(repo, testSession(), "doc-1", { backCount++ }) }
        compose.awaitText("Manage document")
        compose.onNodeWithText("Manage document").performScrollTo().performClick()
        compose.onAllNodesWithText(filename).onLast().performScrollTo().performTouchInput { longClick() }
        compose.onNodeWithText("Delete document").performScrollTo().performClick()
        Assert.assertEquals(0, backCount)
        api.on("$base/documents/doc-1", "", 204)
        compose.onNodeWithText("Delete document").performClick()
        compose.waitUntil(20_000) { backCount == 1 }
        Assert.assertEquals(1, deletes())
    }
    @Test fun collectionDeletionReloadsSliceCount() {
        val collection = """{"id":"col-1","member_id":"mem-1","name":"Imaging study","document_type":"imaging","document_count":1,"size_bytes":245760,"linked_record_ids":[],"documents":[$document]}"""
        api.on("$base/collections/col-1", collection)
        val repo = api.repository()
        compose.renderScreen { CollectionDetailScreen(repo, testSession(), "col-1", {}) }
        compose.awaitText(filename)
        openDelete(libraryHost = false)
        api.on("$base/documents/doc-1", "", 204)
        api.on("$base/collections/col-1", collection.replace("[$document]", "[]").replace("\"document_count\":1", "\"document_count\":0"))
        compose.onNodeWithText("Delete document").performClick()
        compose.awaitText("No files in this collection.")
        Assert.assertTrue(api.requests.count { it == "GET $base/collections/col-1" } >= 2)
    }
    @Test fun emptyLibraryLightOffersActualScanRoute() {
        api.on("$base/documents", "[]")
        library()
        compose.awaitText("Nothing filed yet")
        compose.capture("documents-empty")
        compose.onNodeWithText("More document actions").performClick()
        compose.onNodeWithText("Upload collection / study").assertExists()
        compose.onNodeWithText("Review extracted readings").assertExists()
        compose.onNodeWithText("Fewer document actions").performClick()
        compose.onNodeWithText("Scan a document").performClick()
        compose.awaitText("Add a document")
        compose.onNodeWithText("Continue to scan").assertExists()
    }
    @Test fun emptyLibraryDarkOffersActualFileRoute() {
        api.on("$base/documents", "[]")
        library(ThemeMode.DARK)
        compose.awaitText("Nothing filed yet")
        compose.capture("documents-empty-dark")
        compose.onNodeWithText("Choose a file").performClick()
        compose.awaitText("Add a document")
        compose.onNodeWithText("Choose file").assertExists()
    }
    @Test fun emptyLibraryLargeAndViewerKeepTruthfulActions() {
        api.on("$base/documents", "[]")
        library(fontScale = 2f, role = "viewer")
        compose.awaitText("Nothing filed yet")
        compose.capture("documents-empty-large-viewer")
        compose.onNodeWithText("Scan a document").assertDoesNotExist()
        compose.onNodeWithText("Choose a file").assertDoesNotExist()
    }
    @Test fun filterEmptyIsNotAnEmptyLibraryAndCanReset() {
        api.on("$base/documents", "[]")
        library()
        compose.awaitText("Nothing filed yet")
        compose.onNodeWithContentDescription("Document filters and actions").performClick()
        compose.onNodeWithText("Lab report").performScrollTo().performClick()
        compose.awaitText("No documents match these filters")
        compose.onNodeWithText("Nothing filed yet").assertDoesNotExist()
        api.on("$base/documents", "[$document]")
        compose.onNodeWithText("Clear filters").performClick()
        compose.awaitText(libraryTitle)
    }
    @Test fun changedAccountClearsMetadataAndPendingPreviewBeforeNewRead() {
        val initial = testSession()
        val session = androidx.compose.runtime.mutableStateOf(initial)
        val repo = api.repository()
        OfflineState.markOffline(null)
        compose.renderScreen { DocumentDetailScreen(repo, session.value, "doc-1", {}) }
        compose.awaitText(libraryTitle)
        compose.onNodeWithText(filename).assertDoesNotExist()
        compose.onNodeWithContentDescription("Summary").assertExists()
        compose.onNodeWithText("Load when online").performScrollTo().performClick()
        compose.onNodeWithText("Cancel waiting").assertExists()
        api.on("$base/documents/doc-1", "{}", 403)
        compose.runOnIdle { session.value = initial.copy(me = initial.me.copy(id = "another-account")) }
        compose.onNodeWithText(libraryTitle, substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Summary").assertDoesNotExist()
        compose.onNodeWithText("Cancel waiting").assertDoesNotExist()
        compose.awaitText("Could not load this document. Try again.")
        compose.onNodeWithText(libraryTitle, substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Summary").assertDoesNotExist()
        compose.onNodeWithText("Cancel waiting").assertDoesNotExist()
        Assert.assertEquals(2, api.requests.count { it == "GET $base/documents/doc-1" })
        Assert.assertTrue(api.requests.none { it.contains("/content") })
    }

}
