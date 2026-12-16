import CoreGraphics
import Foundation

// Port of android `app/…/widget/WidgetGeometry.kt` — the maths behind the widget charts.
//
// Unlike Glance, SwiftUI CAN draw: `Canvas` and `Path` are available inside a widget, so there is
// no bitmap rasterisation step here. The arithmetic is still pulled out into its own file for the
// same two reasons: it is the part that can be wrong in a way nobody notices (a band drawn
// off-screen, a ring that wraps past full), and it is the part that has to stay identical to the
// Kotlin twin. `DossierMDTests/WidgetGeometryTests.swift` pins it.

/// The value window a chart is drawn against, after padding and band inclusion.
public struct Span: Equatable {
    public let min: Double
    public let max: Double
    public init(min: Double, max: Double) {
        self.min = min
        self.max = max
    }
    /// Never zero — a flat series would otherwise divide by it.
    public var range: Double { max - min > 0 ? max - min : 1 }
}

/// Fraction of a full turn, clamped — a 130 %-of-goal day draws a full ring, never one and a bit.
public func ringFraction(_ value: Double?, _ target: Double?) -> Double {
    guard let v = value, let t = target, t > 0, v > 0 else { return 0 }
    return Swift.min(1, Swift.max(0, v / t))
}

/// Sweep in degrees for a ring drawn clockwise from 12 o'clock.
public func ringSweepDegrees(_ fraction: Double) -> Double {
    360 * Swift.min(1, Swift.max(0, fraction))
}


/// The value window a sparkline is drawn against.
///
/// The reference band is folded in so it is always visible: a fortnight of readings that sit
/// entirely above the normal range must still show the band below them, or the chart silently
/// looks like an ordinary week.
public func sparkSpan(_ values: [Double], bandLow: Double? = nil, bandHigh: Double? = nil) -> Span {
    let all = values + [bandLow, bandHigh].compactMap { $0 }
    guard var lo = all.min(), var hi = all.max() else { return Span(min: 0, max: 1) }
    if hi - lo < 1e-9 {
        lo -= 1
        hi += 1
    }
    // A little headroom so the stroke isn't clipped by the frame at the extremes.
    let pad = (hi - lo) * 0.08
    return Span(min: lo - pad, max: hi + pad)
}

/// Map a series onto a w×h box (inset by `pad`), oldest at the left.
public func sparkPoints(_ values: [Double], w: Double, h: Double, pad: Double, span: Span) -> [CGPoint] {
    guard !values.isEmpty else { return [] }
    let innerW = Swift.max(1, w - pad * 2)
    let innerH = Swift.max(1, h - pad * 2)
    if values.count == 1 {
        return [CGPoint(x: pad + innerW / 2, y: pad + innerH / 2)]
    }
    let step = innerW / Double(values.count - 1)
    return values.enumerated().map { i, v in
        let t = Swift.min(1, Swift.max(0, (v - span.min) / span.range))
        // Screen y grows downward, so the highest value sits nearest the top.
        return CGPoint(x: pad + step * Double(i), y: pad + innerH - innerH * t)
    }
}

/// Top and bottom y of the shaded reference band, or nil when the metric isn't banded.
public func sparkBandRect(
    bandLow: Double?, bandHigh: Double?, h: Double, pad: Double, span: Span
) -> (top: Double, bottom: Double)? {
    guard let bandLow, let bandHigh, bandHigh > bandLow else { return nil }
    let innerH = Swift.max(1, h - pad * 2)
    func y(_ v: Double) -> Double {
        let t = Swift.min(1, Swift.max(0, (v - span.min) / span.range))
        return pad + innerH - innerH * t
    }
    return (top: y(bandHigh), bottom: y(bandLow))
}

/// Even segment boundaries for the dashed goal ring, as (startDeg, sweepDeg) covering a full turn.
public func goalRingSegments(count: Int, gapDegrees: Double = 5) -> [(start: Double, sweep: Double)] {
    guard count > 0 else { return [] }
    let each = 360.0 / Double(count)
    let sweep = Swift.max(1, each - gapDegrees)
    return (0..<count).map { (start: -90 + each * Double($0), sweep: sweep) }
}

/// How many of `count` segments a fraction lights, rounding so 0 % lights none and 100 % all.
public func litSegments(_ fraction: Double, _ count: Int) -> Int {
    Swift.min(count, Swift.max(0, Int((Swift.min(1, Swift.max(0, fraction)) * Double(count)).rounded())))
}
