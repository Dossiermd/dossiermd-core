package com.dossiermd.ui

import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.DocumentOut
import java.io.IOException
import java.util.concurrent.atomic.AtomicInteger
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** An Inbox attachment is approved by the Inbox's own policy, never by a scan verdict made up on
 *  the shared dialog's placeholder document; a stored document still needs its real verdict. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DocumentOpenDialogApprovalTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    // No scan verdict at all: exactly the Inbox placeholder (and an unscanned stored document).
    private val unverdicted = DocumentOut(id = "00000000-0000-0000-0000-000000000024", member_id = "",
        filename = "notes.txt", content_type = "text/plain", document_type = "other")

    // The PDF branch renders the shared DocumentPreview, whose stored-document scan gate read the
    // same verdict-less placeholder as removed and never asked for the bytes.
    private val unverdictedPdf = unverdicted.copy(filename = "letter.pdf", content_type = "application/pdf")

    @Before fun setup() { OfflineState.markOnline(); api = FakeApi().strict() }
    @After fun cleanup() { OfflineState.markOnline(); api.stop() }

    @Test fun anInboxAttachmentCanBeSavedWithoutAFabricatedVerdict() {
        val repo = api.repository()
        compose.renderScreen { DocumentOpenDialog(repo, FAMILY_ID, unverdicted, {}, load = { error("not opened") }, inboundApproved = true) }
        compose.awaitText("Save or share original")
        compose.onNodeWithText("Save or share original").assertIsEnabled()
    }

    @Test fun aStoredDocumentWithoutAVerdictStaysUnsaveable() {
        val repo = api.repository()
        compose.renderScreen { DocumentOpenDialog(repo, FAMILY_ID, unverdicted, {}) }
        compose.awaitText("Save or share original")
        compose.onNodeWithText("Save or share original").assertIsNotEnabled()
    }

    @Test fun anInboxPdfAttachmentRequestsItsPreviewInsteadOfTheRemovedNotice() {
        val repo = api.repository()
        val loads = AtomicInteger()
        compose.renderScreen {
            DocumentOpenDialog(repo, FAMILY_ID, unverdictedPdf, {}, load = {
                loads.incrementAndGet(); throw IOException("fixture: the preview bytes are not served")
            }, inboundApproved = true)
        }
        compose.waitUntil(timeoutMillis = 5_000) { loads.get() > 0 }
        compose.waitForIdle()
        assertEquals(0, compose.countOf(SCAN_BLOCKED_HINT))
    }

    @Test fun aStoredPdfWithoutAVerdictStillShowsTheRemovedNotice() {
        compose.renderScreen { DocumentOpenDialog(api.repository(), FAMILY_ID, unverdictedPdf, {}) }
        compose.awaitText(SCAN_BLOCKED_HINT)
    }
}
