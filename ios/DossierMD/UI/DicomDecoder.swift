import Foundation
import UIKit
import CoreGraphics
import ImageIO

// Port of android ui/DicomDecoder.kt — a minimal, pure-Swift DICOM reader → a [UIImage],
// the iOS mirror of the web's `web/src/lib/dicom.ts` (Android used a `Bitmap`). No external
// dependency: it parses the 128-byte preamble + "DICM", then walks data elements in
// **Explicit or Implicit VR Little Endian**, reading the headers it needs (Rows/Columns,
// BitsAllocated/Stored, PixelRepresentation, PhotometricInterpretation, Window Center/Width,
// Rescale Slope/Intercept, TransferSyntaxUID, NumberOfFrames) and the Pixel Data (7FE0,0010).
//
// It renders the two cases the web app handles client-side:
//   - **Uncompressed grayscale** (MONOCHROME1/2, 8- or 16-bit): apply rescale +
//     window/level (auto min/max when absent) to map to 0..255, inverting for MONOCHROME1.
//     Uncompressed RGB (3 samples, 8-bit) is rendered directly.
//   - **Encapsulated baseline/extended JPEG** (1.2.840.10008.1.2.4.50/.51): join the
//     image's fragments and decode them with `UIImage(data:)` (browser-native path; Android used
//     BitmapFactory). A JPEG it would draw wrongly (12-bit, MONOCHROME1, RGB that doesn't say so)
//     is refused.
//
// Everything else (JPEG 2000/JPEG-LS/RLE, big-endian, unsupported sample layouts) returns nil
// so the caller falls back to download — exactly like `renderDicomToPng`. Filenames are
// filtered with [isViewableSlice] (mirrors `isViewableImageSlice`).
//
// iOS-safety note (no functional divergence): Kotlin wrapped `decode`/`parse` in `runCatching`
// because a ByteArray index-OOB throws and is caught → null. Swift array index-OOB is a hard
// trap (uncatchable), so the little-endian primitive readers here are **bounds-checked** and
// return 0/""/nil on OOB instead. All the structural bounds guards from the Kotlin are ported
// verbatim; the defensive readers are the belt-and-braces net Kotlin got from runCatching.
// TWIN: web `lib/dicom.ts` ↔ Android `ui/DicomDecoder.kt`; keep the 8192-pixel dimension
// cap, 4,000,000-pixel frame cap, pixel-byte checks, the encapsulated-JPEG frame-header
// size match (`jpegFrameSize`) and the refused JPEGs identical.
enum DicomDecoder {
    private static let maxDicomDimension = 8192
    private static let maxDicomPixels = 4_000_000

    // Uncompressed transfer syntaxes we rasterise ourselves (deflated is not handled — it needs
    // zlib inflate of the dataset; falls through to unsupported, like a codec).
    private static let UNCOMPRESSED: Set<String> = [
        "1.2.840.10008.1.2", // Implicit VR Little Endian
        "1.2.840.10008.1.2.1", // Explicit VR Little Endian
    ]

    // Encapsulated JPEG the platform decoder can handle (baseline 8-bit / extended).
    private static let NATIVE_JPEG: Set<String> = [
        "1.2.840.10008.1.2.4.50", // JPEG Baseline (8-bit lossy)
        "1.2.840.10008.1.2.4.51", // JPEG Extended (12-bit lossy)
    ]

    // Index/sidecar files bundled in scan folders/CDs that aren't viewable images.
    private static let NON_IMAGE_SIDECARS: Set<String> = ["dicomdir", "readme", "readme.txt", "version", "lockfile"]

    /// Whether a filename is a real image slice (not a DICOMDIR/readme/etc. sidecar).
    /// Mirrors `isViewableImageSlice` in `web/src/lib/dicom.ts`.
    static func isViewableSlice(_ filename: String) -> Bool {
        let base = filename.split(separator: "/").last.map(String.init) ?? filename
        let leaf = base.split(separator: "\\").last.map(String.init) ?? base
        return !NON_IMAGE_SIDECARS.contains(leaf.lowercased())
    }

    /// Parsed image headers + the offset/length of the Pixel Data element.
    private struct Header {
        let transferSyntax: String
        let rows: Int
        let cols: Int
        let samples: Int
        let bitsAllocated: Int
        let signed: Bool
        let photometric: String
        let slope: Double
        let intercept: Double
        let windowCenter: Double?
        let windowWidth: Double?
        let numberOfFrames: Int
        let pixelDataOffset: Int
        let pixelDataLength: Int
        let pixelDataUndefinedLength: Bool
        let explicitVr: Bool
    }

    /// Decode frame [frame] of a DICOM file to a UIImage, or nil if the transfer syntax / pixel
    /// layout isn't one we render in-app (caller falls back to download). Pure CPU work — call
    /// off the main thread (`Task.detached`).
    static func decode(_ bytes: Data, frame: Int = 0) -> UIImage? {
        let b = [UInt8](bytes)
        guard let h = parse(b) else { return nil }
        guard let pixels = boundedPixelCount(h), h.pixelDataOffset > 0,
              frame >= 0, frame < h.numberOfFrames else { return nil }

        if NATIVE_JPEG.contains(h.transferSyntax) { return decodeEncapsulatedJpeg(b, h, frame) }
        if !UNCOMPRESSED.contains(h.transferSyntax) { return nil }
        guard hasUncompressedPixelFrame(b, h, frame, pixels) else { return nil }

        return renderUncompressed(b, h, frame, pixels)
    }

    /// Whether a file looks like a DICOM we can preview (cheap header check).
    static func isPreviewable(_ bytes: Data) -> Bool {
        let b = [UInt8](bytes)
        guard let h = parse(b) else { return false }
        guard let pixels = boundedPixelCount(h), h.pixelDataOffset > 0 else { return false }
        if NATIVE_JPEG.contains(h.transferSyntax) { return encapsulatedJpegFrame(b, h, 0) != nil }
        return UNCOMPRESSED.contains(h.transferSyntax) && hasUncompressedPixelFrame(b, h, 0, pixels)
    }

    // --- raster path (uncompressed) ----------------------------------------

    private static func boundedPixelCount(_ h: Header) -> Int? {
        guard h.rows >= 1, h.cols >= 1, h.rows <= maxDicomDimension, h.cols <= maxDicomDimension else { return nil }
        let pixels = h.rows * h.cols
        return pixels <= maxDicomPixels ? pixels : nil
    }

    private static func uncompressedBytesPerPixel(_ h: Header) -> Int? {
        if h.samples == 1 && h.bitsAllocated == 8 { return 1 }
        if h.samples == 1 && h.bitsAllocated == 16 { return 2 }
        if h.samples == 3 && h.bitsAllocated == 8 { return 3 }
        return nil
    }

    private static func hasUncompressedPixelFrame(_ bytes: [UInt8], _ h: Header, _ frame: Int, _ pixels: Int) -> Bool {
        guard let bytesPerPixel = uncompressedBytesPerPixel(h), frame >= 0, frame < h.numberOfFrames,
              !h.pixelDataUndefinedLength, h.pixelDataLength >= 0, h.pixelDataOffset >= 0 else { return false }
        let frameBytes = pixels * bytesPerPixel
        let (frameOffset, frameOffsetOverflow) = frame.multipliedReportingOverflow(by: frameBytes)
        let (frameStart, frameStartOverflow) = h.pixelDataOffset.addingReportingOverflow(frameOffset)
        let (frameEnd, frameEndOverflow) = frameStart.addingReportingOverflow(frameBytes)
        let (dataEnd, dataEndOverflow) = h.pixelDataOffset.addingReportingOverflow(h.pixelDataLength)
        return !frameOffsetOverflow && !frameStartOverflow && !frameEndOverflow && !dataEndOverflow &&
            frameStart >= h.pixelDataOffset && frameEnd <= dataEnd && dataEnd <= bytes.count
    }

    private static func renderUncompressed(_ bytes: [UInt8], _ h: Header, _ frame: Int, _ n: Int) -> UIImage? {
        var pixels = [UInt32](repeating: 0, count: n)

        if h.samples == 3 && h.bitsAllocated == 8 {
            // RGB, one byte per sample, frame-stride = n*3.
            let base = h.pixelDataOffset + frame * n * 3
            if base < 0 || base + n * 3 > bytes.count { return nil }
            for i in 0 ..< n {
                let r = UInt32(bytes[base + i * 3])
                let g = UInt32(bytes[base + i * 3 + 1])
                let bl = UInt32(bytes[base + i * 3 + 2])
                pixels[i] = (0xFF << 24) | (r << 16) | (g << 8) | bl
            }
        } else if h.samples == 1 {
            let bytesPerSample = h.bitsAllocated <= 8 ? 1 : 2
            let frameStride = n * bytesPerSample
            let base = h.pixelDataOffset + frame * frameStride
            if base < 0 || base + frameStride > bytes.count { return nil }

            // Read raw sample values (honouring signedness) into doubles after rescale.
            var raw = [Double](repeating: 0, count: n)
            if bytesPerSample == 1 {
                for i in 0 ..< n {
                    let v = h.signed ? Int(Int8(bitPattern: bytes[base + i])) : Int(bytes[base + i])
                    raw[i] = Double(v) * h.slope + h.intercept
                }
            } else {
                for i in 0 ..< n {
                    let lo = UInt16(bytes[base + i * 2])
                    let hi = UInt16(bytes[base + i * 2 + 1])
                    let u = lo | (hi << 8) // little endian
                    let v = h.signed ? Int(Int16(bitPattern: u)) : Int(u)
                    raw[i] = Double(v) * h.slope + h.intercept
                }
            }

            // Window/level: use stored values, else auto min/max over the frame.
            var wc = h.windowCenter
            var ww = h.windowWidth
            if ww == nil || ww == 0.0 || wc == nil {
                var lo = Double.infinity
                var hi = -Double.infinity
                for v in raw {
                    if v < lo { lo = v }
                    if v > hi { hi = v }
                }
                wc = (lo + hi) / 2.0
                let d = hi - lo
                ww = d == 0.0 ? 1.0 : d
            }
            let low = wc! - ww! / 2.0
            let invert = h.photometric == "MONOCHROME1"
            for i in 0 ..< n {
                // Clamped before the cast: Int() of a huge value, which a file can cause, crashes.
                let shade = ((raw[i] - low) / ww!) * 255.0
                if shade.isNaN { return nil }
                var g = Int(min(max(shade, 0), 255))
                if invert { g = 255 - g }
                let gv = UInt32(g)
                pixels[i] = (0xFF << 24) | (gv << 16) | (gv << 8) | gv
            }
        } else {
            return nil
        }
        return makeImage(pixels, width: h.cols, height: h.rows)
    }

    /// Build an sRGB UIImage from ARGB (0xAARRGGBB) pixels. Byte-order-little + premultipliedFirst
    /// interprets the little-endian 32-bit words as ARGB (alpha is always 0xFF, so premultiplied
    /// == straight).
    private static func makeImage(_ pixels: [UInt32], width: Int, height: Int) -> UIImage? {
        guard width > 0, height > 0, pixels.count == width * height else { return nil }
        let raw = pixels.withUnsafeBytes { Data($0) }
        guard let provider = CGDataProvider(data: raw as CFData) else { return nil }
        let bitmapInfo = CGBitmapInfo(
            rawValue: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue
        )
        guard let cg = CGImage(
            width: width,
            height: height,
            bitsPerComponent: 8,
            bitsPerPixel: 32,
            bytesPerRow: width * 4,
            space: CGColorSpaceCreateDeviceRGB(),
            bitmapInfo: bitmapInfo,
            provider: provider,
            decode: nil,
            shouldInterpolate: false,
            intent: .defaultIntent
        ) else { return nil }
        return UIImage(cgImage: cg)
    }

    // --- encapsulated baseline JPEG path -----------------------------------

    private static func decodeEncapsulatedJpeg(_ bytes: [UInt8], _ h: Header, _ frame: Int) -> UIImage? {
        guard let jpeg = encapsulatedJpegFrame(bytes, h, frame) else { return nil }
        // ImageIO's own reading of the size must agree too, before anything is decoded.
        guard let source = CGImageSourceCreateWithData(jpeg as CFData, nil),
              let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
              properties[kCGImagePropertyPixelWidth] as? Int == h.cols,
              properties[kCGImagePropertyPixelHeight] as? Int == h.rows else { return nil }
        return UIImage(data: jpeg)
    }

    /// The requested frame's JPEG, only when the JPEG's own frame header declares exactly
    /// the DICOM's (already capped) Rows × Columns. The embedded JPEG states its own size, so
    /// without this a small header could carry a decompression bomb past the pixel cap.
    private static func encapsulatedJpegFrame(_ bytes: [UInt8], _ h: Header, _ frame: Int) -> Data? {
        guard let fragments = frameFragments(bytes, h, frame) else { return nil }
        let jpeg = fragments.flatMap { bytes[$0] }
        guard let header = jpegFrameSize(jpeg), header.rows == h.rows, header.cols == h.cols else { return nil }
        // The platform decoder draws only 8-bit JPEG, would show MONOCHROME1 as a negative, and
        // guesses the colours when the JPEG doesn't state them, wrongly for RGB.
        if header.bits != 8 || h.photometric == "MONOCHROME1" || (h.photometric == "RGB" && !header.statesColours) { return nil }
        return Data(jpeg)
    }

    /// The frame's fragments: all of them for a single image, one each when the counts match, else
    /// by the Basic Offset Table. Nil when nothing says which fragments are the frame's.
    private static func frameFragments(_ bytes: [UInt8], _ h: Header, _ frame: Int) -> [Range<Int>]? {
        guard let items = pixelItems(bytes, h.pixelDataOffset) else { return nil }
        let fragments = Array(items.dropFirst())
        if h.numberOfFrames == 1 { return fragments }
        if fragments.count == h.numberOfFrames { return [fragments[frame]] }
        // Each offset counts from the first fragment's item to the first item of that frame.
        guard let first = fragments.first else { return nil }
        let table = stride(from: items[0].lowerBound, to: items[0].upperBound, by: 4).map { readUInt32(bytes, $0) }
        guard table.count == h.numberOfFrames else { return nil }
        let starts = fragments.map { $0.lowerBound - first.lowerBound }
        guard let from = starts.firstIndex(of: table[frame]),
              let to = frame + 1 < table.count ? starts.firstIndex(of: table[frame + 1]) : fragments.count,
              from < to else { return nil }
        return Array(fragments[from ..< to])
    }

    /// Where each item lies: the Basic Offset Table, one item per fragment, then the delimiter.
    /// Nil when the list is damaged or cut off, which would show part of an image.
    private static func pixelItems(_ bytes: [UInt8], _ offset: Int) -> [Range<Int>]? {
        var items: [Range<Int>] = []
        var pos = offset
        while pos + 8 <= bytes.count {
            if readUInt16(bytes, pos) == 0xFFFE && readUInt16(bytes, pos + 2) == 0xE0DD { return items }
            let len = readUInt32(bytes, pos + 4)
            let start = pos + 8
            guard readItemTag(bytes, pos), len >= 0, len <= bytes.count - start else { return nil }
            items.append(start ..< start + len)
            pos = start + len
        }
        return nil
    }

    /// Rows, columns and bits per sample from a JPEG's first frame header (SOFn), walking marker
    /// segments by their lengths from SOI the way libjpeg does; nil when no frame header precedes
    /// the scan, or the stream is malformed or cut short. Also whether the header says how colours
    /// are stored: YCbCr (a JFIF segment, or an Adobe one with a transform) or RGB (an Adobe one
    /// without, or components named R, G and B), and never both, which decoders draw wrongly.
    /// Bounds-checked throughout (an OOB index traps in Swift).
    /// TWIN: web `jpegFrameSize` (`lib/dicom.ts`) ↔ Android `DicomDecoder.jpegFrameSize`.
    static func jpegFrameSize(_ jpeg: [UInt8]) -> (rows: Int, cols: Int, bits: Int, statesColours: Bool)? {
        guard jpeg.count >= 4, jpeg[0] == 0xFF, jpeg[1] == 0xD8 else { return nil }
        var pos = 2
        var ycc = false
        var rgb = false
        while pos < jpeg.count {
            guard jpeg[pos] == 0xFF else { return nil }
            while pos < jpeg.count && jpeg[pos] == 0xFF { pos += 1 } // fill bytes
            guard pos < jpeg.count else { return nil }
            let marker = jpeg[pos]
            pos += 1
            if marker == 0x01 || (0xD0...0xD7).contains(marker) { continue } // standalone, no length
            if marker == 0xD8 || marker == 0xD9 || marker == 0xDA { return nil } // SOI again / EOI / scan first
            guard pos + 2 <= jpeg.count else { return nil }
            let length = Int(jpeg[pos]) << 8 | Int(jpeg[pos + 1])
            guard length >= 2, pos + length <= jpeg.count else { return nil }
            if (0xC0...0xCF).contains(marker) && marker != 0xC4 && marker != 0xC8 && marker != 0xCC {
                guard length >= 8 else { return nil }
                if length >= 17 && [jpeg[pos + 8], jpeg[pos + 11], jpeg[pos + 14]] == Array("RGB".utf8) { rgb = true }
                return (Int(jpeg[pos + 3]) << 8 | Int(jpeg[pos + 4]), Int(jpeg[pos + 5]) << 8 | Int(jpeg[pos + 6]),
                        Int(jpeg[pos + 2]), ycc != rgb)
            }
            if marker == 0xE0 && length >= 16 && Array(jpeg[pos + 2 ..< pos + 7]) == Array("JFIF\0".utf8) { ycc = true }
            if marker == 0xEE && length >= 14 && Array(jpeg[pos + 2 ..< pos + 7]) == Array("Adobe".utf8) {
                if jpeg[pos + 13] != 0 { ycc = true } else { rgb = true }
            }
            pos += length
        }
        return nil
    }

    private static func readItemTag(_ b: [UInt8], _ off: Int) -> Bool {
        if off < 0 || off + 4 > b.count { return false }
        // Item delimiter tag (FFFE,E000).
        return Int(b[off]) == 0xFE && Int(b[off + 1]) == 0xFF &&
            Int(b[off + 2]) == 0x00 && Int(b[off + 3]) == 0xE0
    }

    // --- element parser -----------------------------------------------------

    private static func parse(_ b: [UInt8]) -> Header? {
        // Preamble: 128 bytes then "DICM". Some files omit the preamble — accept that too.
        var pos: Int
        if b.count > 132 && b[128] == 0x44 && b[129] == 0x49 && b[130] == 0x43 && b[131] == 0x4D {
            pos = 132
        } else if b.count > 4 && b[0] == 0x44 && b[1] == 0x49 && b[2] == 0x43 && b[3] == 0x4D {
            pos = 4
        } else {
            return nil
        }

        // File Meta (group 0002) is always Explicit VR Little Endian. Read it to find the
        // TransferSyntaxUID, then switch the dataset parser to its VR/endianness.
        var transferSyntax = "1.2.840.10008.1.2.1"
        var metaTransferSyntax: String? = nil

        var rows = 0
        var cols = 0
        var samples = 1
        var bitsAllocated = 16
        var signed = false
        var photometric = "MONOCHROME2"
        var slope = 1.0
        var intercept = 0.0
        var windowCenter: Double? = nil
        var windowWidth: Double? = nil
        var numberOfFrames = 1
        var pixelDataOffset = -1
        var pixelDataLength = 0
        var pixelDataUndefined = false

        // Phase 1: file-meta group (explicit VR). Phase 2: dataset (per transfer syntax).
        var explicitVr = true
        var inMeta = true

        while pos + 8 <= b.count {
            let group = readUInt16(b, pos)
            let element = readUInt16(b, pos + 2)
            pos += 4

            // Leaving the file-meta group: switch parser to the dataset's transfer syntax.
            if inMeta && group != 0x0002 {
                inMeta = false
                transferSyntax = metaTransferSyntax ?? "1.2.840.10008.1.2.1"
                explicitVr = transferSyntax != "1.2.840.10008.1.2"
            }

            let useExplicit = inMeta ? true : explicitVr
            var vr = ""
            let length: Int
            if useExplicit {
                if pos + 4 > b.count { break }
                vr = String(UnicodeScalar(b[pos])) + String(UnicodeScalar(b[pos + 1]))
                if vr == "OB" || vr == "OW" || vr == "OF" || vr == "SQ" || vr == "UT" ||
                    vr == "UN" || vr == "OD" || vr == "OL" || vr == "UC" || vr == "UR" {
                    // 2-byte reserved, then 4-byte length.
                    if pos + 8 > b.count { break }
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

            let tag = (group << 16) | element

            // Pixel Data (7FE0,0010): capture its position; stop walking — it's last.
            if tag == 0x7FE00010 {
                pixelDataOffset = pos
                pixelDataLength = length
                pixelDataUndefined = (length == -1) || (Int64(length) & 0xFFFFFFFF) == 0xFFFFFFFF
                break
            }

            // Sequence / undefined-length items: we don't need their contents — but we must not
            // treat an undefined length (0xFFFFFFFF) as a real byte count.
            let undefined = (Int64(length) & 0xFFFFFFFF) == 0xFFFFFFFF
            if undefined {
                // Skip the sequence by scanning to its delimiter (FFFE,E0DD). Cheap and rare for
                // the tags we care about; bail to avoid runaway if not found.
                pos = skipUndefinedSequence(b, pos)
                if pos < 0 { break }
                continue
            }
            if length < 0 || pos + length > b.count { break }

            switch tag {
            case 0x00020010: metaTransferSyntax = readString(b, pos, length)
            case 0x00280010: rows = readUInt16(b, pos)
            case 0x00280011: cols = readUInt16(b, pos)
            case 0x00280002: samples = readUInt16(b, pos)
            case 0x00280100: bitsAllocated = readUInt16(b, pos)
            case 0x00280103: signed = readUInt16(b, pos) == 1
            case 0x00280004: photometric = readString(b, pos, length).trimmingCharacters(in: .whitespaces)
            case 0x00281052: intercept = readDecimal(b, pos, length) ?? 0.0
            case 0x00281053: slope = readDecimal(b, pos, length) ?? 1.0
            case 0x00281050: windowCenter = readDecimal(b, pos, length)
            case 0x00281051: windowWidth = readDecimal(b, pos, length)
            case 0x00280008: numberOfFrames = Int(readString(b, pos, length).trimmingCharacters(in: .whitespaces)) ?? 1
            default: break
            }
            pos += length
        }

        if pixelDataOffset < 0 { return nil }
        return Header(
            transferSyntax: transferSyntax.trimmingCharacters(in: .whitespaces),
            rows: rows,
            cols: cols,
            samples: samples <= 0 ? 1 : samples,
            bitsAllocated: bitsAllocated <= 0 ? 16 : bitsAllocated,
            signed: signed,
            photometric: photometric,
            slope: slope == 0.0 ? 1.0 : slope,
            intercept: intercept,
            windowCenter: windowCenter,
            windowWidth: windowWidth,
            numberOfFrames: numberOfFrames <= 0 ? 1 : numberOfFrames,
            pixelDataOffset: pixelDataOffset,
            pixelDataLength: pixelDataLength,
            pixelDataUndefinedLength: pixelDataUndefined,
            explicitVr: explicitVr
        )
    }

    /// Skip a sequence with undefined length by scanning to its delimiter (FFFE,E0DD).
    private static func skipUndefinedSequence(_ b: [UInt8], _ start: Int) -> Int {
        var p = start
        var depth = 1
        while p + 8 <= b.count {
            let g = readUInt16(b, p)
            let e = readUInt16(b, p + 2)
            let len = readUInt32(b, p + 4)
            p += 8
            if g == 0xFFFE && e == 0xE000 && (Int64(len) & 0xFFFFFFFF) == 0xFFFFFFFF {
                depth += 1 // nested item with undefined length
            } else if g == 0xFFFE && e == 0xE0DD {
                depth -= 1
                if depth == 0 { return p }
            } else if (Int64(len) & 0xFFFFFFFF) != 0xFFFFFFFF && len >= 0 && p + len <= b.count {
                p += len
            }
        }
        return -1
    }

    // --- little-endian primitive readers (bounds-checked; see the top-of-file safety note) ---

    private static func readUInt16(_ b: [UInt8], _ off: Int) -> Int {
        if off < 0 || off + 2 > b.count { return 0 }
        return Int(b[off]) | (Int(b[off + 1]) << 8)
    }

    /// Truncated to 32 bits (Int32 bit-pattern) so 0xFFFFFFFF reads back as -1 exactly like the
    /// Kotlin `readUInt32` (32-bit Int), keeping the undefined-length arithmetic identical.
    private static func readUInt32(_ b: [UInt8], _ off: Int) -> Int {
        if off < 0 || off + 4 > b.count { return 0 }
        let v = UInt32(b[off]) | (UInt32(b[off + 1]) << 8) |
            (UInt32(b[off + 2]) << 16) | (UInt32(b[off + 3]) << 24)
        return Int(Int32(bitPattern: v))
    }

    private static func readString(_ b: [UInt8], _ off: Int, _ len: Int) -> String {
        if off < 0 || len < 0 || off + len > b.count { return "" }
        let s = String(decoding: b[off ..< off + len], as: UTF8.self)
        return s.trimmingCharacters(in: CharacterSet(charactersIn: "\u{0} "))
    }

    /// A DICOM DecimalString (DS) — may be multi-valued ("a\\b"); take the first.
    private static func readDecimal(_ b: [UInt8], _ off: Int, _ len: Int) -> Double? {
        let raw = readString(b, off, len)
        let first = raw.split(separator: "\\").first.map(String.init) ?? raw
        return Double(first.trimmingCharacters(in: .whitespaces)).flatMap { $0.isFinite ? $0 : nil }
    }
}
