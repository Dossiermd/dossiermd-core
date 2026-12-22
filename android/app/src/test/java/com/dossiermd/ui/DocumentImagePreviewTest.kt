package com.dossiermd.ui

import android.graphics.Bitmap
import android.graphics.Color
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.test.SemanticsNodeInteraction
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.doubleClick
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasStateDescription
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTouchInput
import androidx.compose.ui.test.pinch
import androidx.compose.ui.test.swipeDown
import androidx.compose.ui.unit.IntSize
import androidx.exifinterface.media.ExifInterface
import com.dossiermd.data.DocumentOut
import com.dossiermd.ui.theme.DossierMDTheme
import java.io.ByteArrayOutputStream
import java.io.DataOutputStream
import java.io.File
import java.io.IOException
import java.nio.ByteBuffer
import java.util.zip.CRC32
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Photo and image documents preview in the app, bounded, and pages and photos zoom full screen. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentImagePreviewTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val folder = TemporaryFolder()
    private lateinit var api: FakeApi
    private val path = "families/$FAMILY_ID/documents/doc-1/content"
    private val photo = DocumentOut("doc-1", "mem-1", filename = "Clinic letter.png",
        content_type = "image/png", document_type = "other", scan_status = "clean")

    @Before fun setup() { OfflineState.markOnline(); api = FakeApi().strict() }
    @After fun cleanup() { OfflineState.markOnline(); api.stop() }

    private fun encoded(width: Int, height: Int, format: Bitmap.CompressFormat = Bitmap.CompressFormat.PNG): ByteArray {
        val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        bitmap.eraseColor(Color.WHITE)
        for (x in 0 until width / 2) for (y in 0 until minOf(height, 40)) bitmap.setPixel(x, y, Color.RED)
        return ByteArrayOutputStream().also { bitmap.compress(format, 95, it) }.toByteArray()
    }

    /** A valid PNG that declares [side] × [side] and holds no pixels: its data chunk is empty. */
    private fun pngHeader(side: Int): ByteArray = ByteArrayOutputStream().also { out ->
        fun chunk(type: String, data: ByteArray) = DataOutputStream(out).run {
            val body = type.toByteArray() + data
            writeInt(data.size); write(body); writeInt(CRC32().apply { update(body) }.value.toInt())
        }
        out.write(byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A))
        chunk("IHDR", ByteBuffer.allocate(13).putInt(side).putInt(side).put(byteArrayOf(8, 6, 0, 0, 0)).array())
        chunk("IDAT", ByteArray(0))
        chunk("IEND", ByteArray(0))
    }.toByteArray()

    private fun file(bytes: ByteArray): File = folder.newFile().apply { writeBytes(bytes) }

    private fun show(doc: DocumentOut = photo) {
        val repo = api.repository()
        compose.renderScreen { ScreenColumn(doc.filename) { DocumentPreview(repo, "account-1", FAMILY_ID, doc) } }
    }

    private fun loadPhoto() {
        api.onBytes(path, encoded(400, 300))
        show()
        compose.onNodeWithText("Load image preview").performClick()
        compose.awaitText("View full screen")
        compose.onNodeWithContentDescription("Clinic letter.png").assertExists()
    }

    /** The zoomable image, which alone states its zoom. */
    private fun surface(): SemanticsNodeInteraction =
        compose.onNode(hasContentDescription("Clinic letter.png").and(zoomState))
    private val zoomState = androidx.compose.ui.test.SemanticsMatcher("states its zoom") {
        it.config.getOrNull(SemanticsProperties.StateDescription)?.contains("%") == true
    }
    private fun openFullScreen() {
        compose.onNodeWithText("View full screen").performScrollTo().performClick()
        compose.awaitUiWithFrames { compose.onAllNodes(zoomState).fetchSemanticsNodes().isNotEmpty() }
    }

    @Test fun aPhotoShowsAnInlinePreviewWithItsName() {
        loadPhoto()
        compose.onNodeWithText("Next page").assertDoesNotExist()
        compose.capture("document-preview-image")
    }

    @Test fun thePhotoPinchesPansAndClosesWithASwipeOnlyAtBaseScale() {
        loadPhoto()
        openFullScreen()
        surface().assert(hasStateDescription("Zoom 100%"))
        compose.captureDialog("document-preview-image-full-screen")

        surface().performTouchInput {
            pinch(start0 = center - Offset(40f, 0f), end0 = center - Offset(120f, 0f),
                start1 = center + Offset(40f, 0f), end1 = center + Offset(120f, 0f))
        }
        compose.waitForIdle()
        surface().assert(hasStateDescription("Zoom 100%").not())
        surface().performTouchInput { swipeDown() }
        compose.waitForIdle()
        surface().assertExists()

        surface().performTouchInput { doubleClick() }
        compose.waitForIdle()
        surface().assert(hasStateDescription("Zoom 100%"))
        surface().performTouchInput { swipeDown() }
        compose.awaitUiWithFrames { compose.onAllNodes(zoomState).fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("View full screen").assertExists()
    }

    @Test fun theZoomButtonsDoWhatTheGesturesDo() {
        loadPhoto()
        openFullScreen()
        compose.onNodeWithContentDescription("Zoom out").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Zoom in").assertIsEnabled().performClick()
        surface().assert(hasStateDescription("Zoom 150%"))
        compose.onNodeWithContentDescription("Zoom out").assertIsEnabled().performClick()
        surface().assert(hasStateDescription("Zoom 100%"))
        compose.onNodeWithContentDescription("Zoom in").performClick()
        compose.onNodeWithContentDescription("Fit width").performClick()
        surface().assert(hasStateDescription("Zoom 100%"))
    }

    @Test fun zoomingAPdfPageRendersItAgainInDetailAndKeepsTheZoom() {
        val pdf = photo.copy(filename = "Letter.pdf", content_type = "application/pdf")
        api.on(path, "%PDF-1.4 fixture")
        val renders = java.util.Collections.synchronizedList(mutableListOf<Pair<Int, Boolean>>())
        val renderer = { _: File, page: Int, detail: Boolean ->
            renders += page to detail
            val size = if (detail) 600 else 200
            RenderedDocumentPage(Bitmap.createBitmap(size, size * 3 / 2, Bitmap.Config.ARGB_8888), 2)
        }
        val repo = api.repository()
        compose.renderScreen {
            CompositionLocalProvider(LocalDocumentPageRenderer provides renderer) {
                ScreenColumn("Letter") { DocumentPreview(repo, "account-1", FAMILY_ID, pdf) }
            }
        }
        compose.onNodeWithText("Load PDF preview").performClick()
        compose.awaitText("View full screen")
        openFullScreen()
        assertEquals(listOf(0 to false), renders.toList())

        compose.onNodeWithContentDescription("Zoom in").performClick()
        compose.awaitUiWithFrames { renders.size == 2 }
        compose.waitForIdle()
        assertEquals(0 to true, renders[1])
        compose.onNode(zoomState).assert(hasStateDescription("Zoom 150%"))
        // Back to 1× and in again keeps the same sharper render.
        compose.onNodeWithContentDescription("Zoom out").performClick()
        compose.onNodeWithContentDescription("Zoom in").performClick()
        compose.waitForIdle()
        assertEquals(2, renders.size)

        // The next page starts whole again, from its own render.
        compose.onNodeWithContentDescription("Next page").performClick()
        compose.awaitUiWithFrames {
            compose.onAllNodes(hasContentDescription("Document page 2").and(zoomState)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.waitForIdle()
        compose.onNode(zoomState).assert(hasStateDescription("Zoom 100%"))
        assertEquals(listOf(0 to false, 0 to true, 1 to false), renders.toList())
        compose.onNodeWithContentDescription("Next page").assertIsNotEnabled()
    }

    @Test fun anImageOverThePixelBudgetIsRefusedWithoutARetry() {
        api.onBytes(path, pngHeader(40_000))
        show()
        compose.onNodeWithText("Load image preview").performClick()
        compose.awaitText(UNSUPPORTED_PREVIEW_COPY)
        compose.onNodeWithText("Retry preview").assertDoesNotExist()
    }

    @Test fun aFileThatIsNotTheImageItClaimsIsNeverDrawnAndCanBeReadAgain() {
        api.on(path, "<html>a sign-in page</html>")
        show()
        compose.onNodeWithText("Load image preview").performClick()
        compose.awaitText("Retry preview")
        compose.onNodeWithText("View full screen").assertDoesNotExist()
        api.onBytes(path, encoded(400, 300))
        compose.onNodeWithText("Retry preview").performClick()
        compose.awaitText("View full screen")
    }

    @Test fun aFileTheServerFoundNoTypeForIsRefusedWithoutARetry() {
        api.on(path, "a HEIC photo named .png")
        show(photo.copy(content_type = "application/octet-stream"))
        compose.onNodeWithText("Load image preview").performClick()
        compose.awaitText(UNSUPPORTED_PREVIEW_COPY)
        compose.onNodeWithText("Retry preview").assertDoesNotExist()
    }

    @Test fun goingOfflineNeverTurnsARefusedPhotoIntoOneWaitingForAConnection() {
        api.onBytes(path, pngHeader(40_000))
        show()
        compose.onNodeWithText("Load image preview").performClick()
        compose.awaitText(UNSUPPORTED_PREVIEW_COPY)
        compose.runOnIdle { OfflineState.markOffline(null) }
        compose.waitForIdle()
        compose.onNodeWithText(UNSUPPORTED_PREVIEW_COPY).assertExists()
        compose.onNodeWithText("Try now").assertDoesNotExist()
        compose.runOnIdle { OfflineState.markOnline() }
        compose.waitForIdle()
        compose.onNodeWithText(UNSUPPORTED_PREVIEW_COPY).assertExists()
        assertEquals("the file is not read again", 1, api.requests.count { it == "GET $path" })
    }

    @Test fun offlineAnUnreadPhotoLeavesTheRestOfTheDocumentPage() {
        val base = "families/$FAMILY_ID"
        api.on("$base/documents/doc-1", """{"id":"doc-1","member_id":"mem-1","filename":"Clinic letter.png","content_type":"image/png","document_type":"other","size_bytes":1024,"linked_record_ids":[],"exclude_from_processing":false,"scan_status":"clean"}""")
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison"}]""")
            .on("$base/records", "[]").on("$base/lab-panels", "[]")
        OfflineState.markOffline(null)
        val repo = api.repository()
        compose.renderScreen { DocumentDetailScreen(repo, testSession(), "doc-1", {}) }
        compose.awaitText("Preview not available offline")
        compose.awaitText("Linked records")
        compose.onNodeWithText("Not available on this device").assertDoesNotExist()
    }

    @Test fun turningThePhoneKeepsThePageAndTheFullScreenView() {
        api.on(path, "%PDF-1.4 fixture")
        val pdf = photo.copy(filename = "Letter.pdf", content_type = "application/pdf")
        val renderer = { _: File, _: Int, _: Boolean ->
            RenderedDocumentPage(Bitmap.createBitmap(200, 300, Bitmap.Config.ARGB_8888), 3)
        }
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                CompositionLocalProvider(LocalDocumentPageRenderer provides renderer) {
                    ScreenColumn("Letter") { DocumentPreview(repo, "account-1", FAMILY_ID, pdf) }
                }
            }
        }
        compose.onNodeWithText("Load PDF preview").performClick()
        compose.awaitText("View full screen")
        compose.onNodeWithText("Next page").performScrollTo().performClick()
        compose.awaitText("Page 2 of 3")
        openFullScreen()

        restoration.emulateSavedInstanceStateRestore()
        compose.awaitUiWithFrames {
            compose.onAllNodes(hasContentDescription("Document page 2").and(zoomState)).fetchSemanticsNodes().isNotEmpty()
        }
    }

    /** Opens the first of two rows, then recreates the list as [after] gives it. */
    private fun reopenFromAList(after: (List<DocumentOut>) -> List<DocumentOut>) {
        api.onBytes(path, encoded(400, 300))
        val repo = api.repository()
        var rows = listOf(photo, photo.copy(id = "doc-2", filename = "Other letter.png"))
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { ScreenColumn("Documents") { rows.forEach { DocumentRow(repo, FAMILY_ID, it) } } }
        }
        compose.onNodeWithText("Clinic letter.png").performClick()
        compose.awaitUiWithFrames { compose.countOf("View full screen") > 0 }
        rows = after(rows)
        restoration.emulateSavedInstanceStateRestore()
    }

    @Test fun turningThePhoneKeepsADocumentOpenedFromAList() {
        reopenFromAList { it }
        compose.awaitUiWithFrames { compose.countOf("View full screen") > 0 }
        assertEquals(2, api.requests.count { it == "GET $path" })
    }

    @Test fun aListRestoredInAnotherOrderNeverOpensADifferentDocument() {
        reopenFromAList { it.reversed() }
        compose.waitForIdle()
        assertEquals(0, compose.countOf("Save or share original"))
        assertTrue(api.requests.none { it.contains("doc-2") })
    }

    @Test fun aPendingOrBlockedPhotoIsNeverRequested() {
        val repo = api.repository()
        compose.renderScreen {
            ScreenColumn("Photos") {
                DocumentPreview(repo, "account-1", FAMILY_ID, photo.copy(scan_status = "pending"))
                DocumentPreview(repo, "account-1", FAMILY_ID, photo.copy(id = "doc-2", scan_status = "blocked"))
            }
        }
        compose.waitForIdle()
        compose.onNodeWithText("Load image preview").assertDoesNotExist()
        compose.onNodeWithText(SCAN_BLOCKED_HINT).assertExists()
        assertTrue(api.requests.isEmpty())
    }

    @Test fun theSizeIsReadFromTheHeaderBeforeAnyPixel() {
        // Neither file has pixel data, so only the declared size can be what refuses the first.
        assertThrows(UnsupportedPreviewException::class.java) { renderDocumentImage(file(pngHeader(10_001))) }
        assertThrows(IOException::class.java) { renderDocumentImage(file("not an image".toByteArray())) }
    }

    @Test fun aLargePhotoIsDecodedToThePixelCapAndInDetailWhenZoomed() {
        val large = file(encoded(4000, 2000, Bitmap.CompressFormat.JPEG))
        val card = renderDocumentImage(large).bitmap
        assertEquals(2000 to 1000, card.width to card.height)
        val detail = renderDocumentImage(large, detail = true).bitmap
        assertEquals(4000 to 2000, detail.width to detail.height)
    }

    @Test fun aThirteenMegapixelPhotoGetsSharperWhenZoomed() {
        // 13 megapixels: halved for the card, whole when zoomed.
        val letter = file(encoded(4160, 3120, Bitmap.CompressFormat.JPEG))
        assertEquals(2080, renderDocumentImage(letter).bitmap.width)
        assertEquals(4160, renderDocumentImage(letter, detail = true).bitmap.width)
    }

    @Test fun aSidewaysPhotoIsTurnedUpright() {
        val photo = file(encoded(400, 200, Bitmap.CompressFormat.JPEG))
        ExifInterface(photo).apply {
            setAttribute(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_ROTATE_90.toString())
            saveAttributes()
        }
        val upright = renderDocumentImage(photo).bitmap
        assertEquals(200 to 400, upright.width to upright.height)
        // The stored red strip along the top left becomes the top of the right edge.
        val pixel = upright.getPixel(190, 20)
        assertTrue("expected red, was ${Integer.toHexString(pixel)}", Color.red(pixel) > 200 && Color.green(pixel) < 80)
    }

    @Test fun aTransparentImageIsDrawnOnWhite() {
        val clear = Bitmap.createBitmap(20, 20, Bitmap.Config.ARGB_8888).apply { setPixel(3, 4, Color.BLACK) }
        val png = ByteArrayOutputStream().also { clear.compress(Bitmap.CompressFormat.PNG, 100, it) }.toByteArray()
        val page = renderDocumentImage(file(png)).bitmap
        assertEquals(Color.WHITE, page.getPixel(10, 10))
        assertEquals(Color.BLACK, page.getPixel(3, 4))
    }

    @Test fun aSixteenBitImageIsDrawnAtFourBytesAPixel() {
        val deep = Bitmap.createBitmap(20, 20, Bitmap.Config.RGBA_F16).apply { eraseColor(Color.RED) }
        val png = ByteArrayOutputStream().also { deep.compress(Bitmap.CompressFormat.PNG, 100, it) }.toByteArray()
        assertEquals("the fixture is 16-bit", 16, png[24].toInt())
        assertEquals(Bitmap.Config.ARGB_8888, renderDocumentImage(file(png)).bitmap.config)
    }

    @Test fun scaleStaysInRangeAndThePanStopsAtTheContentEdge() {
        // A 100×100 image in a 200×400 viewport is drawn 200×200 at 1×.
        val state = ZoomState().apply { measure(viewport = IntSize(200, 400), content = IntSize(100, 100)) }
        state.transform(0.1f, Offset(50f, 50f))
        assertEquals(1f, state.scale, 0f)
        assertEquals(Offset.Zero, state.offset)

        state.transform(1.5f, Offset(1_000f, 1_000f))
        // 300 wide: 50 to spare each side. 300 tall still fits the height, so it stays centred.
        assertEquals(Offset(50f, 0f), state.offset)

        state.transform(100f)
        assertEquals(ZOOM_MAX_SCALE, state.scale, 0f)
        state.transform(0.001f)
        assertEquals(1f, state.scale, 0f)
        assertEquals("zooming out brings the content back", Offset.Zero, state.offset)
    }

    @Test fun fitWidthFillsAWideViewportWithATallPage() {
        val state = ZoomState().apply { measure(viewport = IntSize(400, 200), content = IntSize(100, 100)) }
        assertEquals(2f, state.fitWidthScale, 0f)
        state.transform(5f, Offset(30f, 30f))
        state.fitWidth()
        assertEquals(2f, state.scale, 0f)
        assertEquals(Offset.Zero, state.offset)
    }

    @Test fun aLongScreenshotStillReachesTheFullWidth() {
        val state = ZoomState().apply { measure(viewport = IntSize(1000, 2000), content = IntSize(1000, 20_000)) }
        state.fitWidth()
        assertEquals(10f, state.scale, 0f)
        state.transform(2f)
        assertEquals(10f, state.scale, 0f)
    }
}
