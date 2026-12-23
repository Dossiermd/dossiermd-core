package com.dossiermd.ui

import android.graphics.Bitmap
import android.graphics.Color
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.ByteArrayOutputStream
import java.io.File
import java.util.Base64
import kotlin.math.abs

// Robolectric with native graphics: the valid control must produce a real Bitmap, which the plain
// JVM's stubbed android.graphics (returnDefaultValues) never does.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DicomDecoderTest {
    // Shared with web/src/lib/dicom.test.ts and iOS DicomDecoderTests.swift: 1×8193/8194 bytes,
    // 2001×2000/4,002,000 bytes, and 2×2/2 bytes.
    @Test fun rejectsTheSharedOversizedDimensionVector() {
        val bytes = dicom(rows = 1, columns = 8193, pixels = ByteArray(8194))
        assertFalse(DicomDecoder.isPreviewable(bytes))
        assertNull(DicomDecoder.decode(bytes))
    }

    @Test fun rejectsTheSharedOversizedPixelCountVector() {
        val bytes = dicom(rows = 2001, columns = 2000, pixels = ByteArray(4_002_000))
        assertFalse(DicomDecoder.isPreviewable(bytes))
        assertNull(DicomDecoder.decode(bytes))
    }

    @Test fun rejectsUncompressedPixelDataShorterThanTheDeclaredFrame() {
        val bytes = dicom(rows = 2, columns = 2, pixels = ByteArray(2))
        assertFalse(DicomDecoder.isPreviewable(bytes))
        assertNull(DicomDecoder.decode(bytes))
    }

    @Test fun keepsSmallCompleteUncompressedImagesPreviewable() {
        val bytes = dicom(rows = 2, columns = 2, pixels = ByteArray(4))
        assertNotNull(DicomDecoder.decode(bytes))
    }

    // Same vectors on iOS: a width no integer result can hold, and one that isn't a number (automatic).
    @Test fun drawsWithAnImpossibleBrightnessWindow() {
        for ((width, darkest) in listOf("1e-30" to 127, "NaN" to 0)) {
            val image = DicomDecoder.decode(dicom(rows = 2, columns = 2, pixels = byteArrayOf(0, 1, 2, -1), window = width))!!
            assertEquals(width, listOf(darkest, darkest, darkest), rgb(image, 0, 0))
            assertEquals(width, listOf(255, 255, 255), rgb(image, 1, 1))
        }
    }

    // Shared with web/src/lib/dicom.test.ts and iOS DicomDecoderTests.swift: an encapsulated JPEG
    // states its own size, which must equal the (capped) DICOM Rows × Columns.
    @Test fun rejectsAnEncapsulatedJpegLargerThanItsHeader() {
        val bytes = jpegDicom(rows = 1, columns = 1, jpeg = sofJpeg(rows = 8193, columns = 8193))
        assertFalse(DicomDecoder.isPreviewable(bytes))
        assertNull(DicomDecoder.decode(bytes))
    }

    @Test fun rejectsAnEncapsulatedJpegWhoseSizeDisagreesWithItsHeader() {
        val bytes = jpegDicom(rows = 2, columns = 2, jpeg = sofJpeg(rows = 2000, columns = 2000))
        assertFalse(DicomDecoder.isPreviewable(bytes))
        assertNull(DicomDecoder.decode(bytes))
    }

    @Test fun keepsAMatchingEncapsulatedJpegPreviewable() {
        assertTrue(DicomDecoder.isPreviewable(jpegDicom(rows = 2, columns = 2, jpeg = sofJpeg(rows = 2, columns = 2))))
    }

    // Real JPEGs, shared with iOS DicomDecoderTests.swift: whole and in the right colours, or refused.
    @Test fun drawsAnEncapsulatedJpegCorrectlyOrRefusesIt() {
        val file = listOf("../tests/fixtures", "../../tests/fixtures").map { File(it, "dicom_jpeg_v1.json") }.first { it.exists() }
        val wrong = JsonParser.parseString(file.readText()).asJsonObject["cases"].asJsonArray.map { it.asJsonObject }.flatMap { case ->
            val name = case["name"].asString
            val bytes = Base64.getDecoder().decode(case["dicom"].asString)
            val image = DicomDecoder.decode(bytes)
            if (DicomDecoder.isPreviewable(bytes) != (image != null)) return@flatMap listOf("$name: isPreviewable disagrees")
            if (case["pixels"].isJsonNull) return@flatMap if (image == null) emptyList() else listOf("$name: drawn ${rgb(image, 8, 28)}")
            if (image == null) return@flatMap listOf("$name: refused")
            case["pixels"].asJsonArray.map { p -> p.asJsonArray.map { it.asInt } }.mapNotNull { p ->
                val shown = rgb(image, p[0], p[1])
                if (shown.zip(p.drop(2)).all { (a, b) -> abs(a - b) <= 6 }) null else "$name: $shown at ${p.take(2)}"
            }
        }
        assertEquals(emptyList<String>(), wrong)
    }

    private fun rgb(image: Bitmap, x: Int, y: Int) = image.getPixel(x, y).let { listOf(Color.red(it), Color.green(it), Color.blue(it)) }

    @Test fun readsTheJpegFrameHeaderByWalkingSegments() {
        assertEquals(DicomDecoder.JpegFrame(rows = 2, cols = 3, bits = 8, statesColours = false), DicomDecoder.jpegFrameSize(sofJpeg(rows = 2, columns = 3)))
        assertNull(DicomDecoder.jpegFrameSize(byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte(), 0xD9.toByte())))
        assertNull(DicomDecoder.jpegFrameSize(sofJpeg(rows = 2, columns = 2).copyOf(8)))
        // A fake frame header inside an APP0 payload is skipped by its segment length.
        val app0 = byteArrayOf(0xFF.toByte(), 0xE0.toByte(), 0, 10, 0xFF.toByte(), 0xC0.toByte(), 0, 8, 8, 0x7F, 0x7F, 0x7F)
        val jpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte()) + app0 + sofJpeg(rows = 2, columns = 2).copyOfRange(2, 17)
        assertEquals(DicomDecoder.JpegFrame(rows = 2, cols = 2, bits = 8, statesColours = false), DicomDecoder.jpegFrameSize(jpeg))
    }

    /** SOI, a baseline frame header (one component) and EOI: just enough to state a size. */
    private fun sofJpeg(rows: Int, columns: Int) = byteArrayOf(
        0xFF.toByte(), 0xD8.toByte(), 0xFF.toByte(), 0xC0.toByte(), 0, 11, 8,
        (rows ushr 8).toByte(), rows.toByte(), (columns ushr 8).toByte(), columns.toByte(),
        1, 1, 0x11, 0, 0xFF.toByte(), 0xD9.toByte(),
    )

    private fun jpegDicom(rows: Int, columns: Int, jpeg: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(ByteArray(132).also { "DICM".toByteArray().copyInto(it, 128) })
        out.write(element(0x0002, 0x0010, "UI", "1.2.840.10008.1.2.4.50".toByteArray().padded(0)))
        out.write(element(0x0028, 0x0002, "US", u16(1)))
        out.write(element(0x0028, 0x0010, "US", u16(rows)))
        out.write(element(0x0028, 0x0011, "US", u16(columns)))
        out.write(element(0x0028, 0x0100, "US", u16(8)))
        // Pixel Data, undefined length: an empty Basic Offset Table, one fragment, the delimiter.
        out.write(u16(0x7fe0)); out.write(u16(0x0010)); out.write("OB".toByteArray()); out.write(byteArrayOf(0, 0))
        out.write(u32(-1))
        out.write(u16(0xfffe)); out.write(u16(0xe000)); out.write(u32(0))
        val fragment = jpeg.padded(0)
        out.write(u16(0xfffe)); out.write(u16(0xe000)); out.write(u32(fragment.size)); out.write(fragment)
        out.write(u16(0xfffe)); out.write(u16(0xe0dd)); out.write(u32(0))
        return out.toByteArray()
    }

    private fun dicom(rows: Int, columns: Int, pixels: ByteArray, window: String? = null): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(ByteArray(132).also { "DICM".toByteArray().copyInto(it, 128) })
        out.write(element(0x0002, 0x0010, "UI", "1.2.840.10008.1.2.1".toByteArray().padded(0)))
        out.write(element(0x0028, 0x0002, "US", u16(1)))
        out.write(element(0x0028, 0x0004, "CS", "MONOCHROME2".toByteArray().padded(0x20)))
        out.write(element(0x0028, 0x0010, "US", u16(rows)))
        out.write(element(0x0028, 0x0011, "US", u16(columns)))
        out.write(element(0x0028, 0x0100, "US", u16(8)))
        if (window != null) {
            out.write(element(0x0028, 0x1050, "DS", "0 ".toByteArray()))
            out.write(element(0x0028, 0x1051, "DS", window.toByteArray().padded(0x20)))
        }
        out.write(element(0x7fe0, 0x0010, "OB", pixels))
        return out.toByteArray()
    }

    private fun element(group: Int, number: Int, vr: String, value: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(u16(group)); out.write(u16(number)); out.write(vr.toByteArray())
        if (vr in setOf("OB", "OW", "OF", "SQ", "UT", "UN", "OD", "OL", "UC", "UR")) {
            out.write(byteArrayOf(0, 0)); out.write(u32(value.size))
        } else out.write(u16(value.size))
        out.write(value)
        return out.toByteArray()
    }

    private fun u16(value: Int) = byteArrayOf(value.toByte(), (value ushr 8).toByte())
    private fun u32(value: Int) = byteArrayOf(value.toByte(), (value ushr 8).toByte(), (value ushr 16).toByte(), (value ushr 24).toByte())
    private fun ByteArray.padded(pad: Int) = if (size % 2 == 0) this else copyOf(size + 1).also { it[size] = pad.toByte() }
}
