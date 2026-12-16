package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentRowHierarchyTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private var selected: String? = null
    @Before fun setup() {
        OfflineState.markOnline()
        val base = "families/$FAMILY_ID"
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison"}]""")
            .on("$base/collections", "[]").on("$base/records", "[]")
            .on("$base/documents", """[
            {"id":"lab","member_id":"mem-1","filename":"HbA1c panel.pdf","content_type":"application/pdf","size_bytes":2048,"document_type":"lab_report","linked_record_ids":[],"tags":[],"document_date":"2026-08-24","extracted_count":1},
            {"id":"letter","member_id":"mem-1","filename":"Referral letter.pdf","content_type":"application/pdf","size_bytes":4096,"document_type":"letter","linked_record_ids":[],"tags":[],"document_date":"2026-08-20"}]
            """)
    }
    @After fun close() { OfflineState.markOnline(); api.stop() }
    private fun open(large: Boolean = false, role: String = "owner") {
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            DocumentsScreen(vm, testSession(role = role), {}, onOpenDocument = { selected = it })
        }
        compose.awaitText("2 files across 1 person")
        compose.awaitText("Maya")
    }
    @Test fun normalRowsUseBadgesAndTruthfulFileMetadataAndKeepActions() = capture(false)
    @Test fun darkDoubleTextReflowsMetadataWithoutLosingTheTitle() = capture(true)
    private fun capture(large: Boolean) {
        open(large)
        // The badge SHOUTS but announces itself in sentence case: `StatusTag` uppercases the
        // glyphs and keeps the given string as the accessible name.
        compose.onNodeWithText("Lab", substring = false).assertExists()
        compose.onNodeWithText("Letter", substring = false).assertExists()
        compose.onNodeWithText("2 KB", substring = false).assertExists()
        compose.onAllNodesWithText("PDF", substring = false).assertCountEquals(2)
        compose.onNodeWithText("reading(s)", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Scan document").assertIsDisplayed()
        compose.onNodeWithText("HbA1c panel").performScrollTo().assertIsDisplayed()
        val title = compose.onNodeWithText("HbA1c panel", useUnmergedTree = true).getUnclippedBoundsInRoot()
        val badge = compose.onNodeWithText("Lab", substring = false, useUnmergedTree = true).getUnclippedBoundsInRoot()
        if (large) Assert.assertTrue(badge.bottom <= title.top)
        else Assert.assertTrue(badge.right <= title.left)
        compose.capture(if (large) "documents-row-hierarchy-dark-large" else "documents-row-hierarchy-light")
        compose.onNodeWithText("HbA1c panel").performClick()
        Assert.assertEquals("lab", selected)
        compose.onNodeWithText("HbA1c panel").performTouchInput { longClick() }
        compose.awaitText("View details")
        Assert.assertTrue(api.requests.none { it.endsWith("/content") })
    }
    @Test fun ownerCanSwipeOrUseAccessibilityActionToOpenDeleteConfirmation() {
        open()
        val row = compose.onNodeWithTag("document-row-lab")
        row.performTouchInput { swipeLeft() }
        compose.awaitText("Delete this document?")
        compose.onNodeWithText("Cancel").performClick()
        val actions = row.fetchSemanticsNode().config[
            androidx.compose.ui.semantics.SemanticsActions.CustomActions
        ]
        val deleteAction = actions.single { it.label == "Delete" }
        compose.runOnIdle { Assert.assertTrue(deleteAction.action()) }
        compose.awaitText("Delete this document?")
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText("Delete this document?").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("DELETE ") })
    }

    @Test fun readOnlyRowKeepsOpenButDoesNotExposeWriteActions() {
        open(role = "viewer")
        compose.onNodeWithText("HbA1c panel").performClick()
        Assert.assertEquals("lab", selected)
        compose.onNodeWithText("HbA1c panel").performTouchInput { longClick() }
        compose.onNodeWithText("View details").assertDoesNotExist()
        val actions = compose.onNodeWithTag("document-row-lab").fetchSemanticsNode().config
        Assert.assertFalse(actions.contains(androidx.compose.ui.semantics.SemanticsActions.CustomActions))
        compose.onNodeWithTag("document-row-lab").performTouchInput { swipeLeft() }
        compose.onNodeWithText("Delete this document?").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("DELETE ") })
    }
}
