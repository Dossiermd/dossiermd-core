package com.dossiermd.ui

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Minimal, pure-Kotlin DICOM reader → an [android.graphics.Bitmap], the Android
 * mirror of the web's `web/src/lib/dicom.ts`. No external dependency: it parses the
 * 128-byte preamble + "DICM", then walks data elements in **Explicit or Implicit VR
 * Little Endian**, reading the headers it needs (Rows/Columns, BitsAllocated/Stored,
 * PixelRepresentation, PhotometricInterpretation, Window Center/Width, Rescale
 * Slope/Intercept, TransferSyntaxUID, NumberOfFrames) and the Pixel Data (7FE0,0010).
 *
 * It renders the two cases the web app handles client-side:
 *   - **Uncompressed grayscale** (MONOCHROME1/2, 8- or 16-bit): apply rescale +
 *     window/level (auto min/max when absent) to map to 0..255, inverting for
 *     MONOCHROME1. Uncompressed RGB (3 samples, 8-bit) is rendered directly.
 *   - **Encapsulated baseline/extended JPEG** (1.2.840.10008.1.2.4.50/.51): join the image's
 *     fragments and decode them with [BitmapFactory] (browser-native path). A JPEG it would draw
 *     wrongly (12-bit, MONOCHROME1, RGB that doesn't say so) is refused.
 *
 * Everything else (JPEG 2000/JPEG-LS/RLE, big-endian, unsupported sample layouts)
 * returns null so the caller falls back to download — exactly like `renderDicomToPng`.
 * Filenames are filtered with [isViewableSlice] (mirrors `isViewableImageSlice`).
 * TWIN: web `lib/dicom.ts` ↔ iOS `UI/DicomDecoder.swift`; keep the 8192-pixel
 * dimension cap, 4,000,000-pixel frame cap, pixel-byte checks, the encapsulated-JPEG
 * frame-header size match ([jpegFrameSize]) and the refused JPEGs identical.
 */
object DicomDecoder {
    private const val MAX_DICOM_DIMENSION = 8192
    private const val MAX_DICOM_PIXELS = 4_000_000L

    // Uncompressed transfer syntaxes we rasterise ourselves (deflated is not handled —
    // it needs zlib inflate of the dataset; falls through to unsupported, like a codec).
    private val UNCOMPRESSED = setOf(
        "1.2.840.10008.1.2", // Implicit VR Little Endian
        "1.2.840.10008.1.2.1", // Explicit VR Little Endian
    )

    // Encapsulated JPEG the platform decoder can handle (baseline 8-bit / extended).
    private val NATIVE_JPEG = setOf(
        "1.2.840.10008.1.2.4.50", // JPEG Baseline (8-bit lossy)
        "1.2.840.10008.1.2.4.51", // JPEG Extended (12-bit lossy)
    )

    // Index/sidecar files bundled in scan folders/CDs that aren't viewable images.
    private val NON_IMAGE_SIDECARS = setOf("dicomdir", "readme", "readme.txt", "version", "lockfile")

    /** Whether a filename is a real image slice (not a DICOMDIR/readme/etc. sidecar).
     *  Mirrors `isViewableImageSlice` in `web/src/lib/dicom.ts`. */
    fun isViewableSlice(filename: String): Boolean {
        val base = filename.substringAfterLast('/').substringAfterLast('\\').lowercase()
        return base !in NON_IMAGE_SIDECARS
    }

    /** Parsed image headers + the offset/length of the Pixel Data element. */
    private data class Header(
        val transferSyntax: String,
        val rows: Int,
        val cols: Int,
        val samples: Int,
        val bitsAllocated: Int,
        val signed: Boolean,
        val photometric: String,
        val slope: Double,
        val intercept: Double,
        val windowCenter: Double?,
        val windowWidth: Double?,
        val numberOfFrames: Int,
        val pixelDataOffset: Int,
        val pixelDataLength: Int,
        val pixelDataUndefinedLength: Boolean,
        val explicitVr: Boolean,
    )

    /**
     * Decode frame [frame] of a DICOM file to a Bitmap, or null if the transfer
     * syntax / pixel layout isn't one we render in-app (caller falls back to download).
     * Pure CPU work — call off the main thread (Dispatchers.Default/IO).
     */
    fun decode(bytes: ByteArray, frame: Int = 0): Bitmap? = runCatching {
        val h = parse(bytes) ?: return null
        val pixels = boundedPixelCount(h) ?: return null
        if (h.pixelDataOffset <= 0 || frame !in 0 until h.numberOfFrames) return null

        if (h.transferSyntax in NATIVE_JPEG) return decodeEncapsulatedJpeg(bytes, h, frame)
        if (h.transferSyntax !in UNCOMPRESSED) return null
        if (!hasUncompressedPixelFrame(bytes, h, frame, pixels)) return null

        renderUncompressed(bytes, h, frame, pixels)
    }.getOrNull()

    /** Whether a file looks like a DICOM we can preview (cheap header check). */
    fun isPreviewable(bytes: ByteArray): Boolean = runCatching {
        val h = parse(bytes) ?: return false
        val pixels = boundedPixelCount(h) ?: return false
        h.pixelDataOffset > 0 && when {
            h.transferSyntax in NATIVE_JPEG -> encapsulatedJpegFrame(bytes, h, 0) != null
            h.transferSyntax in UNCOMPRESSED -> hasUncompressedPixelFrame(bytes, h, 0, pixels)
            else -> false
        }
    }.getOrDefault(false)

    // --- raster path (uncompressed) ----------------------------------------

    private fun boundedPixelCount(h: Header): Int? {
        if (h.rows !in 1..MAX_DICOM_DIMENSION || h.cols !in 1..MAX_DICOM_DIMENSION) return null
        val pixels = h.rows.toLong() * h.cols.toLong()
        return pixels.takeIf { it <= MAX_DICOM_PIXELS }?.toInt()
    }

    private fun uncompressedBytesPerPixel(h: Header): Int? = when {
        h.samples == 1 && h.bitsAllocated == 8 -> 1
        h.samples == 1 && h.bitsAllocated == 16 -> 2
        h.samples == 3 && h.bitsAllocated == 8 -> 3
        else -> null
    }

    private fun hasUncompressedPixelFrame(bytes: ByteArray, h: Header, frame: Int, pixels: Int): Boolean {
        val bytesPerPixel = uncompressedBytesPerPixel(h) ?: return false
        if (frame < 0 || frame >= h.numberOfFrames || h.pixelDataUndefinedLength || h.pixelDataLength < 0) return false
        if (h.pixelDataOffset < 0) return false
        val frameBytes = pixels.toLong() * bytesPerPixel
        val dataStart = h.pixelDataOffset.toLong()
        val frameStart = dataStart + frame.toLong() * frameBytes
        val frameEnd = frameStart + frameBytes
        val dataEnd = dataStart + h.pixelDataLength.toLong()
        return frameStart >= dataStart && frameEnd <= dataEnd && dataEnd <= bytes.size.toLong()
    }

    private fun renderUncompressed(bytes: ByteArray, h: Header, frame: Int, n: Int): Bitmap? {
        val pixels = IntArray(n)

        if (h.samples == 3 && h.bitsAllocated == 8) {
            // RGB, one byte per sample, frame-stride = n*3.
            val base = h.pixelDataOffset + frame * n * 3
            if (base + n * 3 > bytes.size) return null
            for (i in 0 until n) {
                val r = bytes[base + i * 3].toInt() and 0xff
                val g = bytes[base + i * 3 + 1].toInt() and 0xff
                val b = bytes[base + i * 3 + 2].toInt() and 0xff
                pixels[i] = (0xff shl 24) or (r shl 16) or (g shl 8) or b
            }
        } else if (h.samples == 1) {
            val bytesPerSample = if (h.bitsAllocated <= 8) 1 else 2
            val frameStride = n * bytesPerSample
            val base = h.pixelDataOffset + frame * frameStride
            if (base + frameStride > bytes.size) return null

            // Read raw sample values (honouring signedness) into doubles after rescale.
            val raw = DoubleArray(n)
            if (bytesPerSample == 1) {
                for (i in 0 until n) {
                    val v = if (h.signed) bytes[base + i].toInt() else (bytes[base + i].toInt() and 0xff)
                    raw[i] = v * h.slope + h.intercept
                }
            } else {
                val buf = ByteBuffer.wrap(bytes, base, frameStride).order(ByteOrder.LITTLE_ENDIAN)
                for (i in 0 until n) {
                    val s = buf.short.toInt()
                    val v = if (h.signed) s else (s and 0xffff)
                    raw[i] = v * h.slope + h.intercept
                }
            }

            // Window/level: use stored values, else auto min/max over the frame.
            var wc = h.windowCenter
            var ww = h.windowWidth
            if (ww == null || ww == 0.0 || wc == null) {
                var lo = Double.POSITIVE_INFINITY
                var hi = Double.NEGATIVE_INFINITY
                for (v in raw) {
                    if (v < lo) lo = v
                    if (v > hi) hi = v
                }
                wc = (lo + hi) / 2.0
                ww = (hi - lo).let { if (it == 0.0) 1.0 else it }
            }
            val low = wc - ww / 2.0
            val invert = h.photometric == "MONOCHROME1"
            for (i in 0 until n) {
                val shade = ((raw[i] - low) / ww) * 255.0
                if (shade.isNaN()) return null
                var g = shade.toInt()
                if (g < 0) g = 0 else if (g > 255) g = 255
                if (invert) g = 255 - g
                pixels[i] = (0xff shl 24) or (g shl 16) or (g shl 8) or g
            }
        } else {
            return null
        }
        return Bitmap.createBitmap(pixels, h.cols, h.rows, Bitmap.Config.ARGB_8888)
    }

    // --- encapsulated baseline JPEG path -----------------------------------

    private fun decodeEncapsulatedJpeg(bytes: ByteArray, h: Header, frame: Int): Bitmap? {
        val jpeg = encapsulatedJpegFrame(bytes, h, frame) ?: return null
        // The platform decoder's own reading of the size must agree too, before it allocates.
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size, bounds)
        if (bounds.outHeight != h.rows || bounds.outWidth != h.cols) return null
        return BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size)
    }

    /**
     * The requested frame's JPEG, only when the JPEG's own frame header declares exactly
     * the DICOM's (already capped) Rows × Columns. The embedded JPEG states its own size, so
     * without this a small header could carry a decompression bomb past the pixel cap.
     */
    private fun encapsulatedJpegFrame(bytes: ByteArray, h: Header, frame: Int): ByteArray? {
        val fragments = frameFragments(bytes, h, frame) ?: return null
        val jpeg = ByteArrayOutputStream().apply { fragments.forEach { write(bytes, it.first, it.last + 1 - it.first) } }.toByteArray()
        val header = jpegFrameSize(jpeg) ?: return null
        if (header.rows != h.rows || header.cols != h.cols) return null
        // The platform decoder draws only 8-bit JPEG, would show MONOCHROME1 as a negative, and
        // guesses the colours when the JPEG doesn't state them, wrongly for RGB.
        if (header.bits != 8 || h.photometric == "MONOCHROME1" || (h.photometric == "RGB" && !header.statesColours)) return null
        return jpeg
    }

    /** The frame's fragments: all of them for a single image, one each when the counts match, else
     *  by the Basic Offset Table. Null when nothing says which fragments are the frame's. */
    private fun frameFragments(bytes: ByteArray, h: Header, frame: Int): List<IntRange>? {
        val items = pixelItems(bytes, h.pixelDataOffset) ?: return null
        val fragments = items.drop(1)
        if (h.numberOfFrames == 1) return fragments
        if (fragments.size == h.numberOfFrames) return listOf(fragments[frame])
        // Each offset counts from the first fragment's item to the first item of that frame.
        val table = items.firstOrNull()?.step(4)?.map { readUInt32(bytes, it) }
        if (table?.size != h.numberOfFrames || fragments.isEmpty()) return null
        val starts = fragments.map { it.first - fragments[0].first }
        val from = starts.indexOf(table[frame])
        val to = if (frame + 1 < table.size) starts.indexOf(table[frame + 1]) else fragments.size
        return if (from in 0 until to) fragments.subList(from, to) else null
    }

    /** Where each item lies: the Basic Offset Table, one item per fragment, then the delimiter.
     *  Null when the list is damaged or cut off, which would show part of an image. */
    private fun pixelItems(bytes: ByteArray, offset: Int): List<IntRange>? {
        val items = mutableListOf<IntRange>()
        var pos = offset
        while (pos + 8 <= bytes.size) {
            if (readUInt16(bytes, pos) == 0xFFFE && readUInt16(bytes, pos + 2) == 0xE0DD) return items
            val len = readUInt32(bytes, pos + 4)
            val start = pos + 8
            if (!readItemTag(bytes, pos) || len < 0 || len > bytes.size - start) return null
            items += start until start + len
            pos = start + len
        }
        return null
    }

    /** What a JPEG's frame header says; [statesColours] as on web. */
    internal data class JpegFrame(val rows: Int, val cols: Int, val bits: Int, val statesColours: Boolean)

    /**
     * Rows, columns and bits per sample from a JPEG's first frame header (SOFn), walking marker
     * segments by their lengths from SOI the way libjpeg does; null when no frame header precedes
     * the scan, or the stream is malformed or cut short. Also whether the header says how colours
     * are stored: YCbCr (a JFIF segment, or an Adobe one with a transform) or RGB (an Adobe one
     * without, or components named R, G and B), and never both, which decoders draw wrongly.
     * TWIN: web `jpegFrameSize` (`lib/dicom.ts`) ↔ iOS `DicomDecoder.jpegFrameSize`.
     */
    internal fun jpegFrameSize(jpeg: ByteArray): JpegFrame? {
        fun at(i: Int) = jpeg[i].toInt() and 0xff
        fun text(from: Int, count: Int) = String(jpeg, from, count, Charsets.ISO_8859_1)
        var ycc = false
        var rgb = false
        if (jpeg.size < 4 || at(0) != 0xFF || at(1) != 0xD8) return null
        var pos = 2
        while (pos < jpeg.size) {
            if (at(pos) != 0xFF) return null
            while (pos < jpeg.size && at(pos) == 0xFF) pos++ // fill bytes
            if (pos >= jpeg.size) return null
            val marker = at(pos++)
            if (marker == 0x01 || marker in 0xD0..0xD7) continue // standalone, no length
            if (marker == 0xD8 || marker == 0xD9 || marker == 0xDA) return null // SOI again / EOI / scan first
            if (pos + 2 > jpeg.size) return null
            val length = (at(pos) shl 8) or at(pos + 1)
            if (length < 2 || pos + length > jpeg.size) return null
            if (marker in 0xC0..0xCF && marker != 0xC4 && marker != 0xC8 && marker != 0xCC) {
                if (length < 8) return null
                if (length >= 17 && text(pos + 8, 1) + text(pos + 11, 1) + text(pos + 14, 1) == "RGB") rgb = true
                return JpegFrame(
                    rows = (at(pos + 3) shl 8) or at(pos + 4),
                    cols = (at(pos + 5) shl 8) or at(pos + 6),
                    bits = at(pos + 2),
                    statesColours = ycc != rgb,
                )
            }
            if (marker == 0xE0 && length >= 16 && text(pos + 2, 5) == "JFIF\u0000") ycc = true
            if (marker == 0xEE && length >= 14 && text(pos + 2, 5) == "Adobe") {
                if (at(pos + 13) != 0) ycc = true else rgb = true
            }
            pos += length
        }
        return null
    }

    private fun readItemTag(b: ByteArray, off: Int): Boolean {
        if (off + 4 > b.size) return false
        // Item delimiter tag (FFFE,E000).
        return (b[off].toInt() and 0xff) == 0xFE && (b[off + 1].toInt() and 0xff) == 0xFF &&
            (b[off + 2].toInt() and 0xff) == 0x00 && (b[off + 3].toInt() and 0xff) == 0xE0
    }

    // --- element parser -----------------------------------------------------

    private fun parse(b: ByteArray): Header? {
        // Preamble: 128 bytes then "DICM". Some files omit the preamble — accept that too.
        var pos: Int
        if (b.size > 132 && b[128] == 'D'.code.toByte() && b[129] == 'I'.code.toByte() &&
            b[130] == 'C'.code.toByte() && b[131] == 'M'.code.toByte()
        ) {
            pos = 132
        } else if (b.size > 4 && b[0] == 'D'.code.toByte() && b[1] == 'I'.code.toByte() &&
            b[2] == 'C'.code.toByte() && b[3] == 'M'.code.toByte()
        ) {
            pos = 4
        } else {
            return null
        }

        // File Meta (group 0002) is always Explicit VR Little Endian. Read it to find
        // the TransferSyntaxUID, then switch the dataset parser to its VR/endianness.
        var transferSyntax = "1.2.840.10008.1.2.1"
        var metaTransferSyntax: String? = null

        var rows = 0
        var cols = 0
        var samples = 1
        var bitsAllocated = 16
        var signed = false
        var photometric = "MONOCHROME2"
        var slope = 1.0
        var intercept = 0.0
        var windowCenter: Double? = null
        var windowWidth: Double? = null
        var numberOfFrames = 1
        var pixelDataOffset = -1
        var pixelDataLength = 0
        var pixelDataUndefined = false

        // Phase 1: file-meta group (explicit VR). Phase 2: dataset (per transfer syntax).
        var explicitVr = true
        var inMeta = true

        while (pos + 8 <= b.size) {
            val group = readUInt16(b, pos)
            val element = readUInt16(b, pos + 2)
            pos += 4

            // Leaving the file-meta group: switch parser to the dataset's transfer syntax.
            if (inMeta && group != 0x0002) {
                inMeta = false
                transferSyntax = metaTransferSyntax ?: "1.2.840.10008.1.2.1"
                explicitVr = transferSyntax != "1.2.840.10008.1.2"
            }

            val useExplicit = if (inMeta) true else explicitVr
            var vr = ""
            val length: Int
            if (useExplicit) {
                if (pos + 4 > b.size) break
                vr = "" + b[pos].toInt().toChar() + b[pos + 1].toInt().toChar()
                if (vr == "OB" || vr == "OW" || vr == "OF" || vr == "SQ" || vr == "UT" ||
                    vr == "UN" || vr == "OD" || vr == "OL" || vr == "UC" || vr == "UR"
                ) {
                    // 2-byte reserved, then 4-byte length.
                    length = readUInt32(b, pos + 4)
                    pos += 8
                } else {
                    length = readUInt16(b, pos + 2)
                    pos += 4
                }
            } else {
                length = readUInt32(b, pos)
                pos += 4
            }

            val tag = (group shl 16) or element

            // Pixel Data (7FE0,0010): capture its position; stop walking — it's last.
            if (tag == 0x7FE00010) {
                pixelDataOffset = pos
                pixelDataLength = length
                pixelDataUndefined = (length == -1) || (length.toLong() and 0xFFFFFFFFL) == 0xFFFFFFFFL
                break
            }

            // Sequence / undefined-length items: we don't need their contents — but we
            // must not treat an undefined length (0xFFFFFFFF) as a real byte count.
            val undefined = (length.toLong() and 0xFFFFFFFFL) == 0xFFFFFFFFL
            if (undefined) {
                // Skip the sequence by scanning to its delimiter (FFFE,E0DD). Cheap and
                // rare for the tags we care about; bail to avoid runaway if not found.
                pos = skipUndefinedSequence(b, pos)
                if (pos < 0) break
                continue
            }
            if (length < 0 || pos + length > b.size) break

            when (tag) {
                0x00020010 -> metaTransferSyntax = readString(b, pos, length)
                0x00280010 -> rows = readUInt16(b, pos)
                0x00280011 -> cols = readUInt16(b, pos)
                0x00280002 -> samples = readUInt16(b, pos)
                0x00280100 -> bitsAllocated = readUInt16(b, pos)
                0x00280103 -> signed = readUInt16(b, pos) == 1
                0x00280004 -> photometric = readString(b, pos, length).trim()
                0x00281052 -> intercept = readDecimal(b, pos, length) ?: 0.0
                0x00281053 -> slope = readDecimal(b, pos, length) ?: 1.0
                0x00281050 -> windowCenter = readDecimal(b, pos, length)
                0x00281051 -> windowWidth = readDecimal(b, pos, length)
                0x00280008 -> numberOfFrames = readString(b, pos, length).trim().toIntOrNull() ?: 1
            }
            pos += length
        }

        if (pixelDataOffset < 0) return null
        return Header(
            transferSyntax = transferSyntax.trim(),
            rows = rows,
            cols = cols,
            samples = if (samples <= 0) 1 else samples,
            bitsAllocated = if (bitsAllocated <= 0) 16 else bitsAllocated,
            signed = signed,
            photometric = photometric,
            slope = if (slope == 0.0) 1.0 else slope,
            intercept = intercept,
            windowCenter = windowCenter,
            windowWidth = windowWidth,
            numberOfFrames = if (numberOfFrames <= 0) 1 else numberOfFrames,
            pixelDataOffset = pixelDataOffset,
            pixelDataLength = pixelDataLength,
            pixelDataUndefinedLength = pixelDataUndefined,
            explicitVr = explicitVr,
        )
    }

    /** Skip a sequence with undefined length by scanning to its delimiter (FFFE,E0DD). */
    private fun skipUndefinedSequence(b: ByteArray, start: Int): Int {
        var p = start
        var depth = 1
        while (p + 8 <= b.size) {
            val g = readUInt16(b, p)
            val e = readUInt16(b, p + 2)
            val len = readUInt32(b, p + 4)
            p += 8
            if (g == 0xFFFE && e == 0xE000 && (len.toLong() and 0xFFFFFFFFL) == 0xFFFFFFFFL) {
                depth++ // nested item with undefined length
            } else if (g == 0xFFFE && e == 0xE0DD) {
                depth--
                if (depth == 0) return p
            } else if ((len.toLong() and 0xFFFFFFFFL) != 0xFFFFFFFFL && len >= 0 && p + len <= b.size) {
                p += len
            }
        }
        return -1
    }

    // --- little-endian primitive readers -----------------------------------

    private fun readUInt16(b: ByteArray, off: Int): Int =
        (b[off].toInt() and 0xff) or ((b[off + 1].toInt() and 0xff) shl 8)

    private fun readUInt32(b: ByteArray, off: Int): Int =
        (b[off].toInt() and 0xff) or
            ((b[off + 1].toInt() and 0xff) shl 8) or
            ((b[off + 2].toInt() and 0xff) shl 16) or
            ((b[off + 3].toInt() and 0xff) shl 24)

    private fun readString(b: ByteArray, off: Int, len: Int): String =
        String(b, off, len, Charsets.US_ASCII).trim('\u0000', ' ')

    /** A DICOM DecimalString (DS) — may be multi-valued ("a\b"); take the first. */
    private fun readDecimal(b: ByteArray, off: Int, len: Int): Double? =
        readString(b, off, len).split('\\').firstOrNull()?.trim()?.toDoubleOrNull()?.takeIf { it.isFinite() }
}
