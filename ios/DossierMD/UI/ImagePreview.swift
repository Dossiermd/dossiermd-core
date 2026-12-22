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

/// A bounded preview of an image file: the size is read from the header first
/// (`CGImageSourceCopyPropertiesAtIndex`), anything over [DOCUMENT_PREVIEW_PIXEL_BUDGET] or without
/// a readable size is refused (nil), and the rest is decoded as an ImageIO thumbnail no larger than
/// [DOCUMENT_PREVIEW_MAX_PIXEL_SIZE] on its longest side, decoded now rather than at first draw.
/// Pure and synchronous: callers run it off the main actor. Twin: Android `ui/DocumentPreview.kt`
/// `renderDocumentImage` (same budget); web leaves decoding to the browser's sandboxed image element.
func boundedPreviewImage(_ bytes: Data) -> UIImage? {
    let sourceOptions: [CFString: Any] = [kCGImageSourceShouldCache: false]
    guard let source = CGImageSourceCreateWithData(bytes as CFData, sourceOptions as CFDictionary),
          CGImageSourceGetCount(source) > 0,
          let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, sourceOptions as CFDictionary) as? [CFString: Any],
          let width = (properties[kCGImagePropertyPixelWidth] as? NSNumber)?.intValue,
          let height = (properties[kCGImagePropertyPixelHeight] as? NSNumber)?.intValue,
          width > 0, height > 0 else { return nil }
    let (pixels, overflow) = width.multipliedReportingOverflow(by: height)
    guard !overflow, pixels <= DOCUMENT_PREVIEW_PIXEL_BUDGET else { return nil }
    let thumbnailOptions: [CFString: Any] = [
        kCGImageSourceCreateThumbnailFromImageAlways: true,
        kCGImageSourceCreateThumbnailWithTransform: true,
        kCGImageSourceShouldCacheImmediately: true,
        kCGImageSourceThumbnailMaxPixelSize: DOCUMENT_PREVIEW_MAX_PIXEL_SIZE,
    ]
    guard let image = CGImageSourceCreateThumbnailAtIndex(source, 0, thumbnailOptions as CFDictionary) else { return nil }
    return UIImage(cgImage: image)
}
