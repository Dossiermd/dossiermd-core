import CoreGraphics
import Foundation
import ImageIO
import UIKit

/// The longest side an image document or Inbox attachment is previewed at.
let DOCUMENT_PREVIEW_MAX_PIXEL_SIZE = 2048
/// The most pixels an image may declare before the preview refuses it. A small, highly
/// compressible PNG can declare 40,000 × 40,000 pixels; decoding it for display needs gigabytes and
/// the app is killed. The DICOM path refuses above its own 4,000,000-pixel frame cap; a photo is
/// allowed far more (a 48-megapixel camera photo is about 49,000,000), then downsampled.
let DOCUMENT_PREVIEW_PIXEL_BUDGET = 100_000_000
/// The most pixels a page or image is drawn at for a zoomed view: 64 MB at four bytes each. Twin:
/// Android `PREVIEW_DETAIL_PIXELS`.
let PREVIEW_DETAIL_PIXELS = 16_000_000

/// A bounded preview of an image file: the size is read from the header first
/// (`CGImageSourceCopyPropertiesAtIndex`), anything over [DOCUMENT_PREVIEW_PIXEL_BUDGET] or without
/// a readable size is refused (nil), and the rest is decoded as an ImageIO thumbnail no larger than
/// [DOCUMENT_PREVIEW_MAX_PIXEL_SIZE] on its longest side, or with `detail` than
/// [PREVIEW_DETAIL_PIXELS] in all, decoded now rather than at first draw.
/// Pure and synchronous: callers run it off the main actor. Twin: Android `ui/DocumentPreview.kt`
/// `renderDocumentImage` (same budget); web leaves decoding to the browser's sandboxed image element.
func boundedPreviewImage(_ bytes: Data, detail: Bool = false) -> UIImage? {
    let sourceOptions: [CFString: Any] = [kCGImageSourceShouldCache: false]
    guard let source = CGImageSourceCreateWithData(bytes as CFData, sourceOptions as CFDictionary),
          CGImageSourceGetCount(source) > 0,
          let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, sourceOptions as CFDictionary) as? [CFString: Any],
          let width = (properties[kCGImagePropertyPixelWidth] as? NSNumber)?.intValue,
          let height = (properties[kCGImagePropertyPixelHeight] as? NSNumber)?.intValue,
          width > 0, height > 0 else { return nil }
    let (pixels, overflow) = width.multipliedReportingOverflow(by: height)
    guard !overflow, pixels <= DOCUMENT_PREVIEW_PIXEL_BUDGET else { return nil }
    let shrink = min(1, (Double(PREVIEW_DETAIL_PIXELS) / Double(pixels)).squareRoot())
    let longestSide = detail ? max(1, Int(Double(max(width, height)) * shrink)) : DOCUMENT_PREVIEW_MAX_PIXEL_SIZE
    let thumbnailOptions: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceShouldCacheImmediately: true,
        kCGImageSourceThumbnailMaxPixelSize: longestSide,
    ]
    guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, thumbnailOptions as CFDictionary) else { return nil }
    if [.none, .noneSkipFirst, .noneSkipLast].contains(image.alphaInfo) { return UIImage(cgImage: image) }
    // Dark writing on a transparent background would vanish on the viewer's black canvas.
    let format = UIGraphicsImageRendererFormat(); format.scale = 1; format.opaque = true
    let size = CGSize(width: image.width, height: image.height)
    return UIGraphicsImageRenderer(size: size, format: format).image { renderer in
        UIColor.white.setFill(); renderer.fill(CGRect(origin: .zero, size: size))
        UIImage(cgImage: image).draw(at: .zero)
    }
}

/// One page of a document as a picture. An image is its own single page.
struct RenderedDocumentPage {
    let image: UIImage
    var number = 1
    var count = 1
}

/// One bounded PDF page on white paper; `detail` draws it large enough to stay
/// sharp when zoomed. CoreGraphics only paints: no PDF actions, links or attachments are executed.
/// Pure and synchronous, like [boundedPreviewImage]. Twin: Android `renderDocumentPage`.
func boundedPdfPage(_ bytes: Data, page: Int, detail: Bool = false) -> RenderedDocumentPage? {
    guard let provider = CGDataProvider(data: bytes as CFData),
          let document = CGPDFDocument(provider), let pdfPage = document.page(at: page) else { return nil }
    let box = pdfPage.getBoxRect(.mediaBox)
    guard box.width > 0, box.height > 0, box.width.isFinite, box.height.isFinite else { return nil }
    let scale = detail
        ? min((CGFloat(PREVIEW_DETAIL_PIXELS) / box.width / box.height).squareRoot(), 8)
        : min(1200 / box.width, 1600 / box.height, 2)
    let size = CGSize(width: max(1, box.width * scale), height: max(1, box.height * scale))
    let format = UIGraphicsImageRendererFormat(); format.scale = 1; format.opaque = true
    let image = UIGraphicsImageRenderer(size: size, format: format).image { renderer in
        UIColor.white.setFill(); renderer.fill(CGRect(origin: .zero, size: size))
        let ctx = renderer.cgContext
        ctx.translateBy(x: 0, y: size.height); ctx.scaleBy(x: scale, y: -scale)
        ctx.translateBy(x: -box.minX, y: -box.minY)
        ctx.drawPDFPage(pdfPage)
    }
    return RenderedDocumentPage(image: image, number: page, count: document.numberOfPages)
}
