import XCTest
@testable import DossierMD

final class DicomDecoderTests: XCTestCase {
    // Shared with web/src/lib/dicom.test.ts and Android DicomDecoderTest.kt: 1×8193/8194 bytes,
    // 2001×2000/4,002,000 bytes, and 2×2/2 bytes.
    func testRejectsTheSharedOversizedDimensionVector() {
        let bytes = dicom(rows: 1, columns: 8193, pixels: Data(repeating: 0, count: 8194))
        XCTAssertFalse(DicomDecoder.isPreviewable(bytes))
        XCTAssertNil(DicomDecoder.decode(bytes))
    }

    func testRejectsTheSharedOversizedPixelCountVector() {
        let bytes = dicom(rows: 2001, columns: 2000, pixels: Data(repeating: 0, count: 4_002_000))
        XCTAssertFalse(DicomDecoder.isPreviewable(bytes))
        XCTAssertNil(DicomDecoder.decode(bytes))
    }

    func testRejectsUncompressedPixelDataShorterThanTheDeclaredFrame() {
        let bytes = dicom(rows: 2, columns: 2, pixels: Data(repeating: 0, count: 2))
        XCTAssertFalse(DicomDecoder.isPreviewable(bytes))
        XCTAssertNil(DicomDecoder.decode(bytes))
    }

    func testKeepsSmallCompleteUncompressedImagesPreviewable() {
        let bytes = dicom(rows: 2, columns: 2, pixels: Data(repeating: 0, count: 4))
        XCTAssertNotNil(DicomDecoder.decode(bytes))
    }

    // Same vectors on Android: a width no integer result can hold, and one that isn't a number (automatic).
    func testDrawsWithAnImpossibleBrightnessWindow() throws {
        for (width, darkest) in [("1e-30", 127), ("NaN", 0)] {
            let image = try XCTUnwrap(DicomDecoder.decode(dicom(rows: 2, columns: 2, pixels: Data([0, 1, 2, 255]), window: width)), width)
            XCTAssertEqual(try rgb(image, 0, 0), [darkest, darkest, darkest], width)
            XCTAssertEqual(try rgb(image, 1, 1), [255, 255, 255], width)
        }
    }

    // Shared with web/src/lib/dicom.test.ts and Android DicomDecoderTest.kt: an encapsulated JPEG
    // states its own size, which must equal the (capped) DICOM Rows × Columns.
    func testRejectsAnEncapsulatedJpegLargerThanItsHeader() {
        let bytes = jpegDicom(rows: 1, columns: 1, jpeg: sofJpeg(rows: 8193, columns: 8193))
        XCTAssertFalse(DicomDecoder.isPreviewable(bytes))
        XCTAssertNil(DicomDecoder.decode(bytes))
    }

    func testRejectsAnEncapsulatedJpegWhoseSizeDisagreesWithItsHeader() {
        let bytes = jpegDicom(rows: 2, columns: 2, jpeg: sofJpeg(rows: 2000, columns: 2000))
        XCTAssertFalse(DicomDecoder.isPreviewable(bytes))
        XCTAssertNil(DicomDecoder.decode(bytes))
    }

    func testKeepsAMatchingEncapsulatedJpegPreviewable() {
        XCTAssertTrue(DicomDecoder.isPreviewable(jpegDicom(rows: 2, columns: 2, jpeg: sofJpeg(rows: 2, columns: 2))))
    }

    // Real JPEGs, shared with Android DicomDecoderTest.kt: whole and in the right colours, or refused.
    func testDrawsAnEncapsulatedJpegCorrectlyOrRefusesIt() throws {
        struct Fixture: Decodable {
            struct Case: Decodable { let name: String; let pixels: [[Int]]?; let dicom: Data }
            let cases: [Case]
        }
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "dicom_jpeg_v1", withExtension: "json"),
                                "dicom_jpeg_v1.json is missing from the test bundle")
        let cases = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url)).cases
        XCTAssertFalse(cases.isEmpty)
        for item in cases {
            let image = DicomDecoder.decode(item.dicom)
            XCTAssertEqual(DicomDecoder.isPreviewable(item.dicom), image != nil, item.name)
            guard let pixels = item.pixels else {
                if let image { XCTFail("\(item.name): drawn \(try rgb(image, 8, 28))") }
                continue
            }
            guard let image else { XCTFail("\(item.name): refused"); continue }
            for pixel in pixels {
                let shown = try rgb(image, pixel[0], pixel[1])
                XCTAssertTrue(zip(shown, pixel.dropFirst(2)).allSatisfy { abs($0 - $1) <= 6 }, "\(item.name): \(shown) at \(pixel.prefix(2))")
            }
        }
    }

    /// The pixel as drawn into an sRGB bitmap.
    private func rgb(_ image: UIImage, _ x: Int, _ y: Int) throws -> [Int] {
        let cg = try XCTUnwrap(image.cgImage)
        var bytes = [UInt8](repeating: 0, count: cg.width * cg.height * 4)
        try bytes.withUnsafeMutableBytes { buffer in
            let context = try XCTUnwrap(CGContext(
                data: buffer.baseAddress, width: cg.width, height: cg.height, bitsPerComponent: 8, bytesPerRow: cg.width * 4,
                space: try XCTUnwrap(CGColorSpace(name: CGColorSpace.sRGB)), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue
            ))
            context.draw(cg, in: CGRect(x: 0, y: 0, width: cg.width, height: cg.height))
        }
        let at = (y * cg.width + x) * 4
        return bytes[at ..< at + 3].map(Int.init)
    }

    func testReadsTheJpegFrameHeaderByWalkingSegments() {
        let size = DicomDecoder.jpegFrameSize(sofJpeg(rows: 2, columns: 3))
        XCTAssertEqual(size?.rows, 2)
        XCTAssertEqual(size?.cols, 3)
        XCTAssertNil(DicomDecoder.jpegFrameSize([0xFF, 0xD8, 0xFF, 0xD9]))
        XCTAssertNil(DicomDecoder.jpegFrameSize(Array(sofJpeg(rows: 2, columns: 2).prefix(8))))
        // A fake frame header inside an APP0 payload is skipped by its segment length.
        let app0: [UInt8] = [0xFF, 0xE0, 0, 10, 0xFF, 0xC0, 0, 8, 8, 0x7F, 0x7F, 0x7F]
        let jpeg: [UInt8] = [0xFF, 0xD8] + app0 + Array(sofJpeg(rows: 2, columns: 2)[2...])
        let skipped = DicomDecoder.jpegFrameSize(jpeg)
        XCTAssertEqual(skipped?.rows, 2)
        XCTAssertEqual(skipped?.cols, 2)
    }

    /// SOI, a baseline frame header (one component) and EOI: just enough to state a size.
    private func sofJpeg(rows: Int, columns: Int) -> [UInt8] {
        [0xFF, 0xD8, 0xFF, 0xC0, 0, 11, 8,
         UInt8((rows >> 8) & 0xff), UInt8(rows & 0xff), UInt8((columns >> 8) & 0xff), UInt8(columns & 0xff),
         1, 1, 0x11, 0, 0xFF, 0xD9]
    }

    private func jpegDicom(rows: Int, columns: Int, jpeg: [UInt8]) -> Data {
        var bytes = [UInt8](repeating: 0, count: 132)
        bytes.replaceSubrange(128..<132, with: Array("DICM".utf8))
        bytes.append(contentsOf: element(group: 0x0002, number: 0x0010, vr: "UI", value: padded(Array("1.2.840.10008.1.2.4.50".utf8), pad: 0)))
        bytes.append(contentsOf: element(group: 0x0028, number: 0x0002, vr: "US", value: u16(1)))
        bytes.append(contentsOf: element(group: 0x0028, number: 0x0010, vr: "US", value: u16(rows)))
        bytes.append(contentsOf: element(group: 0x0028, number: 0x0011, vr: "US", value: u16(columns)))
        bytes.append(contentsOf: element(group: 0x0028, number: 0x0100, vr: "US", value: u16(8)))
        // Pixel Data, undefined length: an empty Basic Offset Table, one fragment, the delimiter.
        bytes += u16(0x7fe0) + u16(0x0010)
        bytes += Array("OB".utf8)
        bytes += [0, 0, 0xFF, 0xFF, 0xFF, 0xFF]
        bytes += u16(0xfffe) + u16(0xe000) + u32(0)
        let fragment = padded(jpeg, pad: 0)
        bytes += u16(0xfffe) + u16(0xe000) + u32(fragment.count)
        bytes += fragment
        bytes += u16(0xfffe) + u16(0xe0dd) + u32(0)
        return Data(bytes)
    }

    private func dicom(rows: Int, columns: Int, pixels: Data, window: String? = nil) -> Data {
        var bytes = [UInt8](repeating: 0, count: 132)
        bytes.replaceSubrange(128..<132, with: Array("DICM".utf8))
        bytes.append(contentsOf: element(group: 0x0002, number: 0x0010, vr: "UI", value: padded(Array("1.2.840.10008.1.2.1".utf8), pad: 0)))
        bytes.append(contentsOf: element(group: 0x0028, number: 0x0002, vr: "US", value: u16(1)))
        bytes.append(contentsOf: element(group: 0x0028, number: 0x0004, vr: "CS", value: padded(Array("MONOCHROME2".utf8), pad: 0x20)))
        bytes.append(contentsOf: element(group: 0x0028, number: 0x0010, vr: "US", value: u16(rows)))
        bytes.append(contentsOf: element(group: 0x0028, number: 0x0011, vr: "US", value: u16(columns)))
        bytes.append(contentsOf: element(group: 0x0028, number: 0x0100, vr: "US", value: u16(8)))
        if let window {
            bytes.append(contentsOf: element(group: 0x0028, number: 0x1050, vr: "DS", value: Array("0 ".utf8)))
            bytes.append(contentsOf: element(group: 0x0028, number: 0x1051, vr: "DS", value: padded(Array(window.utf8), pad: 0x20)))
        }
        bytes.append(contentsOf: element(group: 0x7fe0, number: 0x0010, vr: "OB", value: Array(pixels)))
        return Data(bytes)
    }

    private func element(group: Int, number: Int, vr: String, value: [UInt8]) -> [UInt8] {
        var bytes = u16(group) + u16(number) + Array(vr.utf8)
        if ["OB", "OW", "OF", "SQ", "UT", "UN", "OD", "OL", "UC", "UR"].contains(vr) {
            bytes += [0, 0] + u32(value.count)
        } else {
            bytes += u16(value.count)
        }
        return bytes + value
    }

    private func u16(_ value: Int) -> [UInt8] { [UInt8(value & 0xff), UInt8((value >> 8) & 0xff)] }
    private func u32(_ value: Int) -> [UInt8] {
        [UInt8(value & 0xff), UInt8((value >> 8) & 0xff), UInt8((value >> 16) & 0xff), UInt8((value >> 24) & 0xff)]
    }
    private func padded(_ value: [UInt8], pad: UInt8) -> [UInt8] { value.count.isMultiple(of: 2) ? value : value + [pad] }
}
