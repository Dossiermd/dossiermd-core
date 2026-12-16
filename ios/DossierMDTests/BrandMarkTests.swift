import SwiftUI
import XCTest
@testable import DossierMD

/// Pins the mark's variant resolution and its generated path.
///
/// Twin of `android/app/src/test/java/com/dossiermd/ui/BrandMarkTest.kt` — same vectors; the web
/// half is `web/src/components/BrandMark.test.tsx`.
final class BrandMarkTests: XCTestCase {

    func testAutoIsReversedOnADarkBackgroundAndPrimaryOnALightOne() {
        XCTAssertEqual(BrandMark.resolve(.auto, dark: true), .reversed)
        XCTAssertEqual(BrandMark.resolve(.auto, dark: false), .primary)
    }

    func testExplicitVariantsPassThrough() {
        let explicit: [BrandMark.Variant] = [.primary, .reversed, .ink]
        for variant in explicit {
            XCTAssertEqual(BrandMark.resolve(variant, dark: true), variant)
            XCTAssertEqual(BrandMark.resolve(variant, dark: false), variant)
        }
    }

    /// The site header's 34 px box draws an 18 px D (the small mark); the sign-in's 64 pt box, 33.9 pt.
    func testADDrawnUnder24ptUsesTheSmallMark() {
        XCTAssertTrue(BrandMark.usesSmallMark(34 * BrandMarkPaths.boxMarkHeight / 100))
        XCTAssertTrue(BrandMark.usesSmallMark(44 * BrandMarkPaths.boxMarkHeight / 100))
        XCTAssertFalse(BrandMark.usesSmallMark(46 * BrandMarkPaths.boxMarkHeight / 100))
        XCTAssertFalse(BrandMark.usesSmallMark(64 * BrandMarkPaths.boxMarkHeight / 100))
        XCTAssertTrue(BrandMark.usesSmallMark(23.9))
        XCTAssertFalse(BrandMark.usesSmallMark(24))
    }

    func testTheSmallBodyKeepsTheSilhouette() {
        let rect = BrandMarkPaths.bodySmall().boundingRect
        let bounds = BrandMarkPaths.bounds
        XCTAssertEqual(rect.minX, bounds.minX, accuracy: 0.01)
        XCTAssertEqual(rect.minY, bounds.minY, accuracy: 0.01)
        XCTAssertEqual(rect.maxX, bounds.maxX, accuracy: 0.01)
        XCTAssertEqual(rect.maxY, bounds.maxY, accuracy: 0.01)
    }

    func testTheBodyParsesToTheGeneratedBounds() {
        let body = BrandMarkPaths.body()
        XCTAssertFalse(body.isEmpty)
        let rect = body.boundingRect
        let bounds = BrandMarkPaths.bounds
        XCTAssertEqual(rect.minX, bounds.minX, accuracy: 0.01)
        XCTAssertEqual(rect.minY, bounds.minY, accuracy: 0.01)
        XCTAssertEqual(rect.maxX, bounds.maxX, accuracy: 0.01)
        XCTAssertEqual(rect.maxY, bounds.maxY, accuracy: 0.01)
    }
}
