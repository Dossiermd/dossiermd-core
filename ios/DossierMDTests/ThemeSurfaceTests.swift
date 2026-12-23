import SwiftUI
import UIKit
import XCTest
@testable import DossierMD

// Twin: Android ThemeSurfaceTest.kt and web src/index.test.ts.
final class ThemeSurfaceTests: XCTestCase {
    override func tearDown() {
        ThemeSettings.currentAccent = .TEAL
        ThemeSettings.currentHighContrast = false
        super.tearDown()
    }

    func testHighContrastTextAndNavigationRemainReadableInBothModesAndEveryAccent() {
        ThemeSettings.currentHighContrast = true
        for dark in [false, true] {
            for accent in Accent.allCases {
                ThemeSettings.currentAccent = accent
                let traits = UITraitCollection(userInterfaceStyle: dark ? .dark : .light)
                for surface in [Color.brandBackground, .brandCard, .brandMuted] {
                    for ink in [Color.brandForeground, .brandMutedFg] {
                        assertContrast(ink, surface, 7, traits)
                    }
                    assertContrast(.brandBorder, surface, 3, traits)
                    if dark { XCTAssertLessThan(luminance(surface, traits), 0.5) }
                    else { XCTAssertGreaterThan(luminance(surface, traits), 0.5) }
                }
                assertContrast(.brandPrimary, .brandCard, 4.5, traits)
                assertContrast(.brandPrimary, .brandAccent, 4.5, traits)
                assertContrast(.brandPrimaryFg, .brandPrimary, 4.5, traits)
                assertContrast(.brandAccentFg, .brandAccent, 4.5, traits)
            }
        }
    }

    func testSystemIncreaseContrastKeepsDarkSurfaces() {
        ThemeSettings.currentHighContrast = false
        let traits = UITraitCollection(traitsFrom: [
            UITraitCollection(userInterfaceStyle: .dark),
            UITraitCollection(accessibilityContrast: .high)
        ])
        XCTAssertLessThan(luminance(.brandCard, traits), 0.5)
        assertContrast(.brandForeground, .brandCard, 7, traits)
        assertContrast(.brandMutedFg, .brandMuted, 7, traits)
    }

    // The system's own dark appearance + Increase Contrast, with the app's high contrast
    // off, keeps dark readable surfaces for every accent — the same palette, no alternative one.
    func testSystemDarkAndIncreaseContrastHoldForEveryAccentWithoutTheAppOverride() {
        ThemeSettings.currentHighContrast = false
        let traits = UITraitCollection(traitsFrom: [
            UITraitCollection(userInterfaceStyle: .dark),
            UITraitCollection(accessibilityContrast: .high)
        ])
        for accent in Accent.allCases {
            ThemeSettings.currentAccent = accent
            for surface in [Color.brandBackground, .brandCard] {
                XCTAssertLessThan(luminance(surface, traits), 0.5)
                assertContrast(.brandForeground, surface, 7, traits)
            }
        }
    }

    // The web's check-contrast.mjs gates the shared values. These are the pairs the iPhone's own
    // colour roles make, among them today's calendar number and the unread badges.
    func testColoursReadInTheNormalThemesAndEveryAccent() {
        ThemeSettings.currentHighContrast = false
        for dark in [false, true] {
            for contrast in [UIAccessibilityContrast.normal, .high] {
                let traits = UITraitCollection(traitsFrom: [
                    UITraitCollection(userInterfaceStyle: dark ? .dark : .light),
                    UITraitCollection(accessibilityContrast: contrast)
                ])
                for accent in Accent.allCases {
                    ThemeSettings.currentAccent = accent
                    for surface in [Color.brandBackground, .brandCard, .brandMuted] {
                        for ink in [Color.brandForeground, .brandMutedFg, .brandPrimary, .brandDestructive, .brandSuccess] {
                            assertContrast(ink, surface, 4.5, traits)
                        }
                    }
                    assertContrast(.brandPrimary, .brandAccent, 4.5, traits)
                    assertContrast(.brandPrimaryFg, .brandPrimary, 4.5, traits)
                    assertContrast(.brandDestructiveFg, .brandDestructive, 4.5, traits)
                }
            }
        }
    }

    private func luminance(_ color: Color, _ traits: UITraitCollection) -> Double {
        let resolved = UIColor(color).resolvedColor(with: traits)
        var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
        XCTAssertTrue(resolved.getRed(&r, green: &g, blue: &b, alpha: &a))
        let linear = [r, g, b].map { v in
            v <= 0.04045 ? Double(v) / 12.92 : pow((Double(v) + 0.055) / 1.055, 2.4)
        }
        return linear[0] * 0.2126 + linear[1] * 0.7152 + linear[2] * 0.0722
    }

    private func assertContrast(_ foreground: Color, _ background: Color, _ minimum: Double, _ traits: UITraitCollection) {
        let a = luminance(foreground, traits) + 0.05
        let b = luminance(background, traits) + 0.05
        XCTAssertGreaterThanOrEqual(max(a, b) / min(a, b), minimum)
    }
}
