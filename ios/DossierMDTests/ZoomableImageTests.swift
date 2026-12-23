import SwiftUI
import XCTest
@testable import DossierMD

/// Full-screen document pages and scans share one zoomable surface. The zoom and swipe vectors are
/// Android's (`DocumentImagePreviewTest.kt`, `ImagingRedesignTest.kt`).
@MainActor
final class ZoomableImageTests: XCTestCase {
    private func state(viewport: CGSize, content: CGSize) -> ZoomState {
        let state = ZoomState()
        state.measure(viewport: viewport, content: content)
        return state
    }

    func testThePictureNeverShrinksBelowTheScreenOrLeavesIt() {
        let zoom = state(viewport: CGSize(width: 200, height: 400), content: CGSize(width: 100, height: 100))
        zoom.transform(zoom: 0.1, pan: CGSize(width: 50, height: 50))
        XCTAssertEqual(zoom.scale, 1)
        XCTAssertEqual(zoom.offset, .zero)

        zoom.transform(zoom: 1.5, pan: CGSize(width: 1000, height: 1000))
        XCTAssertEqual(zoom.offset, CGSize(width: 50, height: 0), "a pan stops at the picture's edge")

        zoom.transform(zoom: 100)
        XCTAssertEqual(zoom.scale, 6)
        zoom.transform(zoom: 0.001)
        XCTAssertEqual(zoom.scale, 1)
        XCTAssertEqual(zoom.offset, .zero)
    }

    func testFitWidthFillsTheWidthEvenForAVeryTallPicture() {
        let wide = state(viewport: CGSize(width: 400, height: 200), content: CGSize(width: 100, height: 100))
        wide.fitWidth()
        XCTAssertEqual(wide.scale, 2, accuracy: 0.001)
        XCTAssertEqual(wide.spoken, "Fit to width, 200%")

        let tall = state(viewport: CGSize(width: 1000, height: 2000), content: CGSize(width: 1000, height: 20_000))
        tall.fitWidth()
        XCTAssertEqual(tall.scale, 10, accuracy: 0.001)
        tall.transform(zoom: 1.5)
        XCTAssertEqual(tall.scale, 10, accuracy: 0.001)
    }

    func testOnlyAOneFingerDownwardSwipeAtBaseScaleCloses() {
        func swipe(_ x: CGFloat, _ y: CGFloat, scale: CGFloat = 1, pinched: Bool = false) -> Bool {
            shouldDismissZoomSwipe(startScale: scale, pan: CGSize(width: x, height: y), pinched: pinched)
        }
        XCTAssertTrue(swipe(70, 96))
        XCTAssertFalse(swipe(0, 95.99), "too short")
        XCTAssertFalse(swipe(80, 100), "on the diagonal boundary")
        XCTAssertFalse(swipe(0, 120, scale: 1.01), "started zoomed in")
        XCTAssertFalse(swipe(0, 120, pinched: true), "used two fingers")
    }

    func testAPageIsDrawnSharperWithinThePixelLimit() throws {
        let bytes = pdf(pages: 2)
        let page = try XCTUnwrap(boundedPdfPage(bytes, page: 2))
        XCTAssertEqual(page.number, 2)
        XCTAssertEqual(page.count, 2)
        let sharper = try XCTUnwrap(boundedPdfPage(bytes, page: 2, detail: true))
        XCTAssertGreaterThan(sharper.image.size.width, page.image.size.width)
        // The page's edges are rounded up to whole pixels.
        XCTAssertLessThan(sharper.image.size.width * sharper.image.size.height, CGFloat(PREVIEW_DETAIL_PIXELS) * 1.01)
        XCTAssertNil(boundedPdfPage(bytes, page: 3))
        XCTAssertNil(boundedPdfPage(Data("not a pdf".utf8), page: 1))
    }

    func testTheFullScreenPageZoomsAndTurnsPagesByButton() throws {
        let host = UIHostingController(rootView: FullScreenHost(pages: PreviewPages(source: .pdf(pdf(pages: 2)))))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        defer { window.isHidden = true }
        window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()

        func value(_ label: String) -> String? {
            AccessibilityTree.nodes(window).first { $0.accessibilityLabel == label }?.accessibilityValue
        }
        XCTAssertTrue(AccessibilityTree.settle { value("Document page 1") == "Zoom 100%" })
        XCTAssertTrue(try XCTUnwrap(AccessibilityTree.button(window, "Zoom in")).accessibilityActivate())
        XCTAssertTrue(AccessibilityTree.settle { value("Document page 1") == "Zoom 150%" })
        XCTAssertTrue(try XCTUnwrap(AccessibilityTree.button(window, "Next page")).accessibilityActivate())
        XCTAssertTrue(AccessibilityTree.settle { value("Document page 2") == "Zoom 100%" }, "a new page starts whole")
    }

    private struct FullScreenHost: View {
        let pages: PreviewPages
        @State private var page = 1
        var body: some View {
            DocumentFullScreen(title: "Letter.pdf", pages: pages, failed: false, page: $page, onDismiss: {})
        }
    }

    private func pdf(pages: Int) -> Data {
        UIGraphicsPDFRenderer(bounds: CGRect(x: 0, y: 0, width: 595, height: 842)).pdfData { context in
            for number in 1...pages {
                context.beginPage()
                ("Page \(number)" as NSString).draw(at: CGPoint(x: 50, y: 50))
            }
        }
    }
}
