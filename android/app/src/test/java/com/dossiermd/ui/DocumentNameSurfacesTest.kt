package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DocumentOut
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentNameSurfacesTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val doc = DocumentOut("doc-1", "mem-1", filename = "original.dcm",
        content_type = "application/dicom", document_type = "imaging", scan_status = "clean", display_name = "Left knee scan")

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("families/$FAMILY_ID/documents/doc-1/content", "{}", 503)
    }
    @After fun close() { api.stop(); OfflineState.markOnline() }

    @Test fun singleScanHeaderUsesTheCustomName() {
        val repo = api.repository()
        compose.renderScreen { DicomViewer(repo, FAMILY_ID, doc, {}, {}) }
        compose.onNodeWithText("Left knee scan").assertExists()
        compose.onNodeWithText("original.dcm").assertDoesNotExist()
    }

    @Test fun seriesCaptionUsesTheCustomNameAndKeepsTheOriginalSliceExtension() {
        val repo = api.repository()
        compose.renderScreen { DicomSeriesViewer(repo, FAMILY_ID, "Study", listOf(doc), {}, {}) }
        compose.onNodeWithText("Left knee scan").assertExists()
        compose.onNodeWithText("original.dcm").assertDoesNotExist()
    }

    @Test fun emailHeaderUsesTheCustomName() {
        val repo = api.repository()
        compose.renderScreen { EmailViewer(repo, FAMILY_ID, doc, {}, {}) }
        compose.onNodeWithText("Left knee scan").assertExists()
        compose.onNodeWithText("original.dcm").assertDoesNotExist()
    }

    @Test fun clinicalDocumentHeaderUsesTheCustomName() {
        val repo = api.repository()
        compose.renderScreen { CdaViewer(repo, FAMILY_ID, doc, {}, {}) }
        compose.onNodeWithText("Left knee scan").assertExists()
        compose.onNodeWithText("original.dcm").assertDoesNotExist()
    }
}
