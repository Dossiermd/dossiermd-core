import UIKit
import XCTest
@testable import DossierMD

/// Image documents and Inbox attachments were decoded with `UIImage(data:)` at full size. A
/// small PNG declaring 40,000 × 40,000 pixels needs ~6 GB to draw and got the app killed.
/// `boundedPreviewImage` reads the size from the header, refuses anything over the pixel budget,
/// and otherwise decodes a thumbnail no larger than 2048 px on its longest side.
final class ImagePreviewTests: XCTestCase {
    func testAHugeDeclaredSizeIsRefusedBeforeDecoding() {
        XCTAssertNil(boundedPreviewImage(png(width: 40_000, height: 40_000)))
        XCTAssertNil(boundedPreviewImage(png(width: 10_001, height: 10_000)), "just over the 100,000,000-pixel budget")
    }

    func testANormalImageIsDownsampledToTheLongestSideLimit() throws {
        let renderer = UIGraphicsImageRenderer(size: CGSize(width: 3000, height: 1500),
                                               format: { let f = UIGraphicsImageRendererFormat(); f.scale = 1; return f }())
        let bytes = try XCTUnwrap(renderer.image { ctx in
            UIColor.gray.setFill(); ctx.fill(CGRect(x: 0, y: 0, width: 3000, height: 1500))
        }.pngData())
        let image = try XCTUnwrap(boundedPreviewImage(bytes))
        let cg = try XCTUnwrap(image.cgImage)
        XCTAssertEqual(max(cg.width, cg.height), DOCUMENT_PREVIEW_MAX_PIXEL_SIZE)
    }

    func testAZoomedImageIsDecodedAtItsOwnSizeWithinThePixelLimit() throws {
        let format = UIGraphicsImageRendererFormat(); format.scale = 1
        func detail(_ width: CGFloat, _ height: CGFloat) throws -> CGImage {
            let size = CGSize(width: width, height: height)
            let bytes = try XCTUnwrap(UIGraphicsImageRenderer(size: size, format: format).image { ctx in
                UIColor.gray.setFill(); ctx.fill(CGRect(origin: .zero, size: size))
            }.pngData())
            return try XCTUnwrap(boundedPreviewImage(bytes, detail: true)?.cgImage)
        }
        XCTAssertEqual(try detail(3000, 1500).width, 3000)
        let large = try detail(6000, 4000)
        XCTAssertLessThanOrEqual(large.width * large.height, PREVIEW_DETAIL_PIXELS)
        XCTAssertGreaterThan(large.width, DOCUMENT_PREVIEW_MAX_PIXEL_SIZE)
    }

    func testATransparentImageIsDrawnOnWhite() throws {
        let format = UIGraphicsImageRendererFormat(); format.scale = 1; format.opaque = false
        let bytes = try XCTUnwrap(UIGraphicsImageRenderer(size: CGSize(width: 20, height: 20), format: format).image { _ in }.pngData())
        let image = try XCTUnwrap(boundedPreviewImage(bytes)?.cgImage)
        var pixel: [UInt8] = [0, 0, 0, 0]
        let context = try XCTUnwrap(CGContext(data: &pixel, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4,
                                              space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.draw(image, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        XCTAssertEqual(pixel, [255, 255, 255, 255])
    }

    func testBytesThatAreNotAnImageAreRefused() {
        XCTAssertNil(boundedPreviewImage(Data("not an image".utf8)))
    }

    /// A PNG whose header claims the given size, with one tiny (incomplete) data chunk: enough for
    /// ImageIO to read the dimensions, far too little to hold the pixels.
    private func png(width: UInt32, height: UInt32) -> Data {
        var out = Data([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
        var ihdr = Data()
        ihdr.append(contentsOf: be(width)); ihdr.append(contentsOf: be(height))
        ihdr.append(contentsOf: [8, 2, 0, 0, 0]) // 8-bit RGB, no interlace
        out.append(chunk("IHDR", ihdr))
        out.append(chunk("IDAT", Data([0x78, 0x9C, 0x63, 0x00, 0x00, 0x00, 0x01, 0x00, 0x01])))
        out.append(chunk("IEND", Data()))
        return out
    }

    private func chunk(_ type: String, _ body: Data) -> Data {
        var out = Data(be(UInt32(body.count)))
        let typed = Data(type.utf8) + body
        out.append(typed)
        out.append(contentsOf: be(crc32(typed)))
        return out
    }

    private func be(_ v: UInt32) -> [UInt8] { [UInt8(v >> 24), UInt8(v >> 16 & 0xFF), UInt8(v >> 8 & 0xFF), UInt8(v & 0xFF)] }

    private func crc32(_ data: Data) -> UInt32 {
        var crc: UInt32 = 0xFFFF_FFFF
        for byte in data {
            crc ^= UInt32(byte)
            for _ in 0..<8 { crc = (crc & 1) != 0 ? (crc >> 1) ^ 0xEDB8_8320 : crc >> 1 }
        }
        return ~crc
    }
}
