import SwiftUI

// The DossierMD mark — the one logo view on iOS.
// Twins: web shared/src/brand/BrandMark.tsx ↔ Android ui/BrandMark.kt (same variants; all three draw
// the paths scripts/build_brand.py generates from brand/source/mark.svg, here `BrandMarkPaths`).
//
// - `boxed` draws the D in its rounded box, the logo in every header; without it the bare D.
// - `.auto` (default) is `.primary` on a light colour scheme and `.reversed` on a dark one.
// - `.primary` / `.reversed` / `.ink` are the kit's three colourways: boxed, a teal box with a paper
//   D / a cream box with a teal D / one colour with the D cut out of the box.
//
// Colours are fixed brand colours, never `Color.brandPrimary`: the kit forbids recolouring the logo,
// so the accent picker must not reach it. `.ink` alone follows the foreground style. A bare mark
// crops to the mark, so `height` is its height and the width follows its aspect; a boxed mark is a
// `height` square. Without `accessibilityName` the mark is hidden from VoiceOver (the wordmark or
// control beside it names it); with one it is an image named by it.
struct BrandMark: View {
    enum Variant { case auto, primary, reversed, ink }

    let height: CGFloat
    let variant: Variant
    let boxed: Bool
    let accessibilityName: String?

    @Environment(\.colorScheme) private var colorScheme

    init(height: CGFloat = 28, variant: Variant = .auto, boxed: Bool = false, accessibilityName: String? = nil) {
        self.height = height
        self.variant = variant
        self.boxed = boxed
        self.accessibilityName = accessibilityName
    }

    /// `.auto` → `.reversed` on a dark background, else `.primary`; other variants pass through.
    static func resolve(_ v: Variant, dark: Bool) -> Variant {
        guard v == .auto else { return v }
        return dark ? .reversed : .primary
    }

    /// Whether a D drawn `markHeight` tall uses the purpose-made small mark (under 24 pt).
    static func usesSmallMark(_ markHeight: CGFloat) -> Bool {
        markHeight < BrandMarkPaths.smallMarkBelow
    }

    var body: some View {
        let resolved = BrandMark.resolve(variant, dark: colorScheme == .dark)
        if let name = accessibilityName {
            mark(resolved)
                .accessibilityElement()
                .accessibilityLabel(name)
                .accessibilityAddTraits(.isImage)
        } else {
            mark(resolved)
                .accessibilityHidden(true)
        }
    }

    @ViewBuilder private func mark(_ resolved: Variant) -> some View {
        if boxed {
            let small = BrandMark.usesSmallMark(height * BrandMarkPaths.boxMarkHeight / 100)
            switch resolved {
            case .ink:
                BoxedMarkShape(part: .cut, small: small)
                    .fill(.foreground, style: FillStyle(eoFill: true))
                    .foregroundStyle(.primary)
                    .frame(width: height, height: height)
            case .reversed:
                boxedMark(box: BrandMarkPaths.cream, body: BrandMarkPaths.teal, small: small)
            case .primary, .auto:
                boxedMark(box: BrandMarkPaths.teal, body: BrandMarkPaths.paper, small: small)
            }
        } else {
            let small = BrandMark.usesSmallMark(height)
            switch resolved {
            case .ink:
                ZStack {
                    BrandMarkShape(part: .body, small: small)
                        .fill(.foreground, style: FillStyle(eoFill: true))
                    BrandMarkShape(part: .highlight, small: small)
                        .fill(.foreground)
                }
                .foregroundStyle(.primary)
                .frame(width: bareWidth, height: height)
            case .reversed:
                bare(bodyColor: BrandMarkPaths.paper, small: small)
            case .primary, .auto:
                bare(bodyColor: BrandMarkPaths.teal, small: small)
            }
        }
    }

    private var bareWidth: CGFloat {
        height * BrandMarkPaths.bounds.width / BrandMarkPaths.bounds.height
    }

    private func bare(bodyColor: Color, small: Bool) -> some View {
        ZStack {
            BrandMarkShape(part: .body, small: small)
                .fill(bodyColor, style: FillStyle(eoFill: true))
            BrandMarkShape(part: .highlight, small: small)
                .fill(BrandMarkPaths.mint)
        }
        .frame(width: bareWidth, height: height)
    }

    private func boxedMark(box: Color, body: Color, small: Bool) -> some View {
        ZStack {
            BoxedMarkShape(part: .box, small: small).fill(box)
            BoxedMarkShape(part: .body, small: small)
                .fill(body, style: FillStyle(eoFill: true))
            BoxedMarkShape(part: .highlight, small: small).fill(BrandMarkPaths.mint)
        }
        .frame(width: height, height: height)
    }
}

/// One of the bare mark's two paths, mapping `BrandMarkPaths.bounds` onto the shape's rect.
private struct BrandMarkShape: Shape {
    enum Part { case body, highlight }

    let part: Part
    let small: Bool

    func path(in rect: CGRect) -> Path {
        let source = part == .highlight
            ? BrandMarkPaths.highlight()
            : (small ? BrandMarkPaths.bodySmall() : BrandMarkPaths.body())
        let box = BrandMarkPaths.bounds
        let scale = rect.height / box.height
        let transform = CGAffineTransform(translationX: rect.minX, y: rect.minY)
            .scaledBy(x: scale, y: scale)
            .translatedBy(x: -box.minX, y: -box.minY)
        return source.applying(transform)
    }
}

/// One layer of the boxed D, drawn in the mark's own frame (centred on 50,50) and mapped onto the
/// shape's square: the box is the 0…100 square mapped back through the D's scale, so `.cut` (ink)
/// can take the D out of it in one even-odd path.
private struct BoxedMarkShape: Shape {
    enum Part { case box, body, highlight, cut }

    let part: Part
    let small: Bool

    func path(in rect: CGRect) -> Path {
        let scale = BrandMarkPaths.boxMarkHeight / BrandMarkPaths.bounds.height
        let side = 100 / scale
        let square = Path(
            roundedRect: CGRect(x: 50 - side / 2, y: 50 - side / 2, width: side, height: side),
            cornerRadius: BrandMarkPaths.boxRadius / scale,
            style: .circular
        )
        let body = small ? BrandMarkPaths.bodySmall() : BrandMarkPaths.body()
        var source: Path
        switch part {
        case .box: source = square
        case .body: source = body
        case .highlight: source = BrandMarkPaths.highlight()
        case .cut:
            source = square
            source.addPath(body)
        }
        let transform = CGAffineTransform(translationX: rect.minX, y: rect.minY)
            .scaledBy(x: rect.height / 100, y: rect.height / 100)
            .translatedBy(x: 50, y: 50)
            .scaledBy(x: scale, y: scale)
            .translatedBy(x: -50, y: -50)
        return source.applying(transform)
    }
}
