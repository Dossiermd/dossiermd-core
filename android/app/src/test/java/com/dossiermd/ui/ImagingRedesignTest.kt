package com.dossiermd.ui

import androidx.compose.runtime.*
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ImagingRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID/documents"
    private fun doc(id: String, name: String = "$id.dcm") = DocumentOut(id, "mem-1", filename = name, content_type = "application/dicom", document_type = "imaging", scan_status = "clean")
    @Before fun setup() { api = FakeApi().strict() }
    @After fun close() {
        try {
            api.assertNoUnmatchedRequests()
            Assert.assertTrue(
                "DICOM viewer fixture made a non-GET request: ${api.requests.joinToString()}",
                api.requests.all { it.startsWith("GET ") },
            )
        } finally {
            api.stop()
        }
    }
    private fun decoded(name: String) { compose.waitUntil { compose.onAllNodesWithContentDescription(name).fetchSemanticsNodes().isNotEmpty() } }
    private fun assertGetCount(id: String, count: Int = 1, familyId: String = FAMILY_ID) {
        val expected = "GET families/$familyId/documents/$id/content"
        compose.waitUntil { api.requests.count { it == expected } >= count }
        compose.runOnIdle { Assert.assertEquals(count, api.requests.count { it == expected }) }
    }
    @Test fun actualUncompressedSliceRendersOnBlackCanvas() {
        api.onBytes("$base/slice-1/content", dicom())
        val repo = api.repository()
        compose.renderScreen { DicomSeriesViewer(repo, FAMILY_ID, "Chest image series", listOf(doc("slice-1")), {}, {}, personName = "Robert Ellison") }
        decoded("slice-1.dcm")
        compose.captureDialog("imaging-series-redesign")
        compose.onNodeWithContentDescription("Next slice").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Previous slice").assertIsNotEnabled()
        assertGetCount("slice-1")
    }
    @Test fun unsupportedSliceKeepsNavigationAndDownloadsOnlyCurrent() {
        api.onBytes("$base/bad/content", "DICMunsupported".toByteArray()).onBytes("$base/good/content", dicom())
        val repo = api.repository(); var downloaded: String? = null
        compose.renderScreen { DicomSeriesViewer(repo, FAMILY_ID, "Chest image series", listOf(doc("bad"), doc("good"), doc("sidecar", "DICOMDIR")), {}, { downloaded = it.id }) }
        compose.awaitText(UNSUPPORTED_PREVIEW_COPY)
        compose.captureDialog("imaging-series-unsupported")
        compose.onNodeWithText("  Download slice").performClick()
        Assert.assertEquals("bad", downloaded)
        compose.onNodeWithContentDescription("Next slice").performClick()
        decoded("good.dcm")
        // The slice position is now the header subtitle ("n / m"), not a separate body line.
        compose.shows("2 / 2")
        compose.shows("1 file omitted")
        assertGetCount("bad")
        assertGetCount("good")
        Assert.assertTrue(api.requests.none { it.contains("sidecar/content") })
        compose.captureDialog("imaging-series-supported-next")
    }
    @Test fun failedFetchIsRetryableAndDoesNotTriggerUnsupportedFallback() {
        api.on("$base/slice-1/content", "{}", 503)
        val repo = api.repository(); var fallback = 0
        compose.renderScreen { DicomViewer(repo, FAMILY_ID, doc("slice-1"), {}, { fallback++ }) }
        compose.awaitText("Couldn't load this slice.")
        Assert.assertEquals(0, fallback)
        compose.captureDialog("imaging-fetch-error")
        api.onBytes("$base/slice-1/content", dicom())
        compose.onNodeWithText("Retry").performClick()
        decoded("slice-1.dcm")
        assertGetCount("slice-1", count = 2)
        Assert.assertEquals(0, fallback)
    }
    @Test fun largeControlsPreserveFullFilenameAndEmptySeries() {
        api.onBytes("$base/long/content", dicom())
        val repo = api.repository()
        val selected = mutableStateOf(listOf(doc("long", "Chest MRI — a long image series filename slice 001.dcm")))
        compose.renderScreen(fontScale = 2f) { DicomSeriesViewer(repo, FAMILY_ID, "Chest MRI series", selected.value, {}, {}, personName = "Robert Ellison") }
        decoded(selected.value[0].filename)
        compose.captureDialog("imaging-series-redesign-large-text")
        compose.runOnIdle { selected.value = listOf(doc("sidecar", "DICOMDIR")) }
        compose.awaitText("This collection has no viewable images.")
        assertGetCount("long")
        compose.onNodeWithContentDescription("Next slice").assertDoesNotExist()
    }
    @Test fun familySwitchRefetchesIdenticalDocumentIdWithoutOldBitmap() {
        api.onBytes("$base/slice-1/content", dicom()).on("families/other/documents/slice-1/content", "{}", 503)
        val repo = api.repository(); val family = mutableStateOf(FAMILY_ID)
        compose.renderScreen { DicomSeriesViewer(repo, family.value, "Series", listOf(doc("slice-1")), {}, {}) }
        decoded("slice-1.dcm")
        compose.runOnIdle { family.value = "other" }
        compose.awaitText("Couldn't load this slice.")
        compose.onNodeWithContentDescription("slice-1.dcm").assertDoesNotExist()
        assertGetCount("slice-1")
        assertGetCount("slice-1", familyId = "other")
    }

    @Test fun doubleTapFitsDecodedSliceToItsActualWidth() {
        api.onBytes("$base/tall/content", dicom(rows = 12, columns = 2))
        val repo = api.repository()
        compose.renderScreen {
            DicomViewer(repo, FAMILY_ID, doc("tall"), {}, {})
        }
        decoded("tall.dcm")

        val image = compose.onNodeWithContentDescription("tall.dcm")
        val viewport = image.fetchSemanticsNode().boundsInRoot
        val fitScale = (viewport.width * 12f / (viewport.height * 2f)).coerceIn(1f, 6f)
        val expectedPercent = kotlin.math.round(fitScale * 100f).toInt()
        image.assert(hasStateDescription("Zoom 100%"))

        image.performTouchInput { doubleClick() }

        image.assert(hasStateDescription("Fit to width, $expectedPercent%"))
        assertGetCount("tall")
    }

    @Test fun semanticFitToWidthActionUsesDecodedSliceDimensions() {
        api.onBytes("$base/tall/content", dicom(rows = 12, columns = 2))
        val repo = api.repository()
        compose.renderScreen {
            DicomViewer(repo, FAMILY_ID, doc("tall"), {}, {})
        }
        decoded("tall.dcm")

        val image = compose.onNodeWithContentDescription("tall.dcm")
        val viewport = image.fetchSemanticsNode().boundsInRoot
        val fitScale = (viewport.width * 12f / (viewport.height * 2f)).coerceIn(1f, 6f)
        val expectedPercent = kotlin.math.round(fitScale * 100f).toInt()
        val action = image.fetchSemanticsNode().config[SemanticsActions.OnClick]
        Assert.assertEquals("Fit to width", action.label)

        image.performSemanticsAction(SemanticsActions.OnClick)

        image.assert(hasStateDescription("Fit to width, $expectedPercent%"))
        assertGetCount("tall")
    }

    @Test fun dismissalGuardPinsDistanceDirectionScaleAndPointerCount() {
        val threshold = 96f
        Assert.assertTrue(
            shouldDismissDicomSwipe(1f, Offset(70f, threshold), threshold, pointerCount = 1),
        )
        val rejected = listOf(
            "below 96 px" to shouldDismissDicomSwipe(
                1f,
                Offset(0f, threshold - 0.01f),
                threshold,
                pointerCount = 1,
            ),
            "exactly on the 1.25 diagonal boundary" to shouldDismissDicomSwipe(
                1f,
                Offset(80f, 100f),
                threshold,
                pointerCount = 1,
            ),
            "started above base scale" to shouldDismissDicomSwipe(
                1.01f,
                Offset(0f, 120f),
                threshold,
                pointerCount = 1,
            ),
            "used two pointers" to shouldDismissDicomSwipe(
                1f,
                Offset(0f, 120f),
                threshold,
                pointerCount = 2,
            ),
        )
        rejected.forEach { (case, result) -> Assert.assertFalse(case, result) }
    }

    @Test fun downwardSwipeDismissesDecodedSliceExactlyOnce() {
        api.onBytes("$base/slice-1/content", dicom())
        val repo = api.repository(); var dismissals = 0
        compose.renderScreen {
            DicomViewer(repo, FAMILY_ID, doc("slice-1"), { dismissals++ }, {})
        }
        decoded("slice-1.dcm")

        val image = compose.onNodeWithContentDescription("slice-1.dcm")
        image.performTouchInput {
            down(percentOffset(0.5f, 0.1f))
            moveTo(percentOffset(0.5f, 0.85f))
        }
        compose.runOnIdle { Assert.assertEquals(0, dismissals) }
        image.performTouchInput { up() }

        compose.runOnIdle { Assert.assertEquals(1, dismissals) }
        assertGetCount("slice-1")
    }

    @Test fun downwardSwipeDismissesSeriesExactlyOnce() {
        api.onBytes("$base/slice-1/content", dicom())
        val repo = api.repository(); var dismissals = 0
        compose.renderScreen {
            DicomSeriesViewer(
                repo,
                FAMILY_ID,
                "Chest image series",
                listOf(doc("slice-1")),
                { dismissals++ },
                {},
            )
        }
        decoded("slice-1.dcm")
        val image = compose.onNodeWithContentDescription("slice-1.dcm")

        image.performTouchInput { swipeLeft() }
        compose.runOnIdle { Assert.assertEquals(0, dismissals) }
        image.performTouchInput { swipeDown() }

        compose.runOnIdle { Assert.assertEquals(1, dismissals) }
        assertGetCount("slice-1")
    }

    @Test fun twoFingerDownwardPanDoesNotDismiss() {
        api.onBytes("$base/slice-1/content", dicom())
        val repo = api.repository(); var dismissals = 0
        compose.renderScreen {
            DicomViewer(repo, FAMILY_ID, doc("slice-1"), { dismissals++ }, {})
        }
        decoded("slice-1.dcm")
        val image = compose.onNodeWithContentDescription("slice-1.dcm")

        image.performTouchInput {
            down(0, percentOffset(0.45f, 0.1f))
            down(1, percentOffset(0.55f, 0.1f))
            updatePointerTo(0, percentOffset(0.45f, 0.85f))
            updatePointerTo(1, percentOffset(0.55f, 0.85f))
            move()
            up(1)
            up(0)
        }

        compose.runOnIdle { Assert.assertEquals(0, dismissals) }
        assertGetCount("slice-1")
    }

    @Test fun downwardDragWhileFitWidthZoomedRemainsAPan() {
        api.onBytes("$base/tall/content", dicom(rows = 12, columns = 2))
        val repo = api.repository(); var dismissals = 0
        compose.renderScreen {
            DicomViewer(repo, FAMILY_ID, doc("tall"), { dismissals++ }, {})
        }
        decoded("tall.dcm")
        val image = compose.onNodeWithContentDescription("tall.dcm")
        image.performTouchInput { doubleClick() }

        image.performTouchInput { swipeDown() }

        compose.runOnIdle { Assert.assertEquals(0, dismissals) }
        assertGetCount("tall")
    }

    private fun dicom(rows: Int = 2, columns: Int = 2): ByteArray {
        val pixelCount = rows * columns
        return testDicomPart10(rows, columns, ByteArray(pixelCount) { (it * 255 / (pixelCount - 1).coerceAtLeast(1)).toByte() })
    }
}
