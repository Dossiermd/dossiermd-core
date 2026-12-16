package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PopulatedCollectionRoutesTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val session = androidx.compose.runtime.mutableStateOf(testSession())
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"
    private val name = "Synthetic imaging study"
    private val docs = listOf("slice-1", "slice-2").map { DocumentOut(it, "mem-1", collection_id = "study", filename = "$it.dcm", content_type = "application/dicom", document_type = "imaging", document_date = "2026-09-01", scan_status = "clean", size_bytes = dicom().size.toLong()) }
    private val collection = CollectionDetailOut("study", "mem-1", name, "imaging", "2026-09-01", 2, docs.sumOf { it.size_bytes }, documents = docs)
    @Before fun setup() {
        session.value = testSession(); ActivePerson.memberId = "mem-1"; PendingNav.route = null; PendingAdd.target = null
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/notifications", "[]").on("$base/usage", "{}").on("$base/records", "[]")
            .on("$base/documents", "[]")
            .on("$base/collections", gson.toJson(listOf(CollectionOut("study", "mem-1", name, "imaging", "2026-09-01", 2, docs.sumOf { it.size_bytes }))))
            .on("$base/collections/study", gson.toJson(collection))
        docs.forEach { api.onBytes("$base/documents/${it.id}/content", dicom()).on("$base/documents/${it.id}/share-links", "[]") }
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null }
    private fun openCollection(large: Boolean = false, dark: Boolean = false) {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if (dark) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            MainShell(vm, AuthState.LoggedIn(session.value), foregroundServices = false, initialDestination = "documents")
        }
        compose.awaitText(name)
        compose.onNodeWithText(name).performClick()
    }
    private fun ready() {
        compose.awaitText("slice-2.dcm")
        // The writer's "Link a record" appears once the owner's records read lands. waitForIdle
        // does not wait for that read, so a capture raced it: the golden lacked the action, and a
        // loaded CI runner sometimes showed it (it failed twice). Settle it first.
        compose.awaitText("Link a record")
        compose.onNodeWithContentDescription("Back").assertIsDisplayed()
        // The shell makes a collection detail a standalone
        // screen: `showShellNavigation` hides the whole bottom bar here (its own Back affordance
        // above replaces it), so no "More" tab node exists to select.
        compose.onNode((hasText("More") or hasContentDescription("More")) and isSelectable()).assertDoesNotExist()
    }
    private fun assertFileMetadata() {
        // Type and bytes moved out of the subtitle; each real file row still exposes all
        // three fields with its full filename and unchanged open/long-press action.
        docs.forEach { doc ->
            compose.onNodeWithText(doc.filename).assert(
                hasText(fmtDate(doc.document_date!!)) and
                    hasText(formatBytes(doc.size_bytes)) and hasText("DICOM"),
            )
        }
    }
    private fun decoded(filename: String) { compose.waitUntil(20_000) { compose.onAllNodesWithContentDescription(filename).fetchSemanticsNodes().isNotEmpty() } }
    private fun noWrites() { Assert.assertTrue(api.requests.all { it.startsWith("GET ") }) }
    @Test fun lightCollectionSeriesAndIndividualFileOpenAndBackPreserveOnDemandReads() {
        openCollection(); ready()
        Assert.assertTrue(api.requests.none { it.endsWith("/content") })
        assertFileMetadata()
        compose.capture("actual-shell-collection-populated")
        compose.onNodeWithText("View image series (2 slices)").performClick()
        decoded("slice-1.dcm")
        compose.captureDialog("actual-shell-collection-image-series")
        compose.onNodeWithContentDescription("Previous slice").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Next slice").performClick(); decoded("slice-2.dcm")
        compose.onNodeWithContentDescription("Next slice").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Previous slice").performClick(); decoded("slice-1.dcm")
        // The accessible scrubber is an independent path from the next/previous buttons.
        val scrubber = compose.onNode(SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsActions.SetProgress))
        scrubber.performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.SetProgress) { it(1f) }
        decoded("slice-2.dcm")
        scrubber.performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.SetProgress) { it(0f) }
        decoded("slice-1.dcm")
        Assert.assertEquals(1, api.requests.count { it == "GET $base/documents/slice-1/content" })
        Assert.assertEquals(1, api.requests.count { it == "GET $base/documents/slice-2/content" })
        compose.onNodeWithContentDescription("Close").performClick()
        compose.onNodeWithText("slice-2.dcm").performClick(); decoded("slice-2.dcm")
        compose.onNodeWithContentDescription("Close").performClick()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Documents")
        noWrites()
    }
    @Test fun largeDarkFileActionsSupportShareAndDeleteCancellation() {
        openCollection(large = true, dark = true); ready()
        assertFileMetadata()
        compose.waitForIdle()
        compose.capture("actual-shell-collection-populated-large-dark")
        compose.onNodeWithText("slice-1.dcm").performTouchInput { longClick() }
        compose.awaitText("Share with a temporary link")
        compose.captureDialog("actual-shell-collection-file-actions-large-dark")
        compose.onNodeWithText("Share with a temporary link").performScrollTo().performClick()
        compose.awaitText("Share document")
        compose.onNodeWithText("Close", substring = false).performClick()
        compose.onNodeWithText("slice-1.dcm").performTouchInput { longClick() }
        compose.onNodeWithText("Delete document", substring = false).performScrollTo().performClick()
        compose.awaitText("Delete this document?")
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onNodeWithText("slice-1.dcm").assertExists()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText("Documents")
        noWrites()
    }
    @Test fun failedCollectionReadCanRetryWithoutPretendingItIsEmpty() {
        api.on("$base/collections/study", "{}", 503)
        openCollection()
        compose.awaitText("Could not load this collection. Try again.")
        compose.onNodeWithText("No files in this collection.").assertDoesNotExist()
        compose.capture("actual-shell-collection-read-failure")
        api.on("$base/collections/study", gson.toJson(collection))
        compose.onNodeWithText("Try again").performClick(); ready()
        noWrites()
    }
    @Test fun accountChangeClosesOldImageAndClearsMetadataBeforeDeniedRead() {
        openCollection(); ready()
        compose.onNodeWithText("View image series (2 slices)").performClick(); decoded("slice-1.dcm")
        api.on("$base/collections/study", "{}", 403)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "other-synthetic-account")) }
        compose.onNodeWithContentDescription("slice-1.dcm").assertDoesNotExist()
        compose.onNodeWithText("slice-2.dcm").assertDoesNotExist()
        // A 403 belongs to the shared route boundary, not the local recoverable-read card.
        compose.awaitText("Could not load documents")
        compose.onNodeWithText("Try again", substring = false).assertExists()
        compose.onNodeWithText("Could not load this collection. Try again.", substring = false)
            .assertDoesNotExist()
        noWrites()
    }
    @Test fun missingCollectionDiffersFromSuccessfulEmptyCollection() {
        api.on("$base/collections/study", "{}", 404)
        openCollection()
        compose.awaitText("This collection could not be found.")
        compose.onNodeWithText("Try again").assertDoesNotExist()
        compose.onNodeWithText("No files in this collection.").assertDoesNotExist()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.awaitText(name)
        api.on("$base/collections/study", gson.toJson(collection.copy(documents = emptyList(), document_count = 0)))
        compose.onNodeWithText(name).performClick()
        compose.awaitText("No files in this collection.")
        compose.onNodeWithText("View image series (2 slices)").assertDoesNotExist()
        noWrites()
    }
    private fun dicom(): ByteArray = testDicomPart10(2, 2, byteArrayOf(0, 80, 160.toByte(), 255.toByte()))
}
