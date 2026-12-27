import SwiftUI

// Port of android ui/GlucoseAnalytics.kt — keep in lockstep (see ios/PORTING.md).

private let cVeryLow = composeColor(0xFFD32F2F)
private let cLow = composeColor(0xFFF57C00)
private let cTarget = composeColor(0xFF2E7D32)
private let cHigh = composeColor(0xFFFFB300)
private let cVeryHigh = composeColor(0xFFE65100)

private struct GlucoseBand {
    let label: String
    let color: Color
    let weight: Double
    let pct: Double
}

/// The canonical glucose unit: what a card reads in when the account names no other. Twin of
/// Android/web `GLUCOSE_DISPLAY_UNIT`.
let GLUCOSE_DISPLAY_UNIT = "mmol/L"

/// Convert glucose rows into `unit`, the account's, so its own cut-points (`glucoseEdges`) apply.
///
/// `blood_glucose` is selectable in mmol/L or mg/dL and mg/dL is the DEFAULT for an imperial
/// account, while the server canonicalises only the unit's SPELLING and stores the value exactly
/// as entered. Classifying a raw mg/dL value against mmol/L cut-points put every reading in the
/// top band — "Very high: 100%", a ~57% GMI and an AGP target band far below the plot.
///
/// Per-row conversion is exact because each row carries its own unit, so a window mixing units
/// is summarised correctly rather than refused. A nil unit means the backend canonical, which is
/// already mmol/L. Unsupported rows are excluded rather than relabelled.
///
/// A reading entered exactly on a cut-point can come back beside it (70 mg/dL as 69.99999999999999),
/// so an exact canonical match is given the cut-point itself. TWIN: Python `_points_in_unit`.
/// Twin of Android `normaliseGlucoseRows`.
func normaliseGlucoseRows(_ rows: [MeasurementOut], _ unit: String = GLUCOSE_DISPLAY_UNIT) -> [MeasurementOut] {
    var edges: [Double: Double] = [:]
    for edge in glucoseEdges(unit) {
        if let canonical = metricValueOrNull("blood_glucose", edge, unit, GLUCOSE_DISPLAY_UNIT) { edges[canonical] = edge }
    }
    return rows.compactMap { row in
        guard var m = measurementForDisplay(row, unit) else { return nil }
        if let canonical = row.canonical_value, let edge = edges[canonical] { m.value = edge }
        return m
    }
}

// Literal consensus conventions; never convert these edges with the value-conversion factor.
// TWIN: Python measurement_policy.py, web glucoseSummary.ts, Android glucoseConsensusBands.
struct GlucoseConsensusBand: Equatable {
    let key: String; let unit: String; let lo: Double?; let hi: Double?
    let lo_inclusive: Bool; let hi_inclusive: Bool
}

private let mmolEdges: [Double] = [3, 3.9, 10, 13.9]
private let mgdlEdges: [Double] = [54, 70, 180, 250]

/// The cut-points of an account's glucose unit, which is one of these two.
func glucoseEdges(_ unit: String) -> [Double] { unit == "mg/dL" ? mgdlEdges : mmolEdges }

func glucoseConsensusBands(_ unit: String) -> [GlucoseConsensusBand]? {
    guard let canonicalUnit = normaliseMeasurementUnit("blood_glucose", unit) else { return nil }
    let edges = glucoseEdges(canonicalUnit)
    return ["very_low", "low", "target", "high", "very_high"].enumerated().map { i, key in
        GlucoseConsensusBand(key: key, unit: canonicalUnit, lo: i == 0 ? nil : edges[i - 1],
            hi: i == 4 ? nil : edges[i], lo_inclusive: i == 1 || i == 2, hi_inclusive: i == 2 || i == 3)
    }
}

/// The five bands' names with their ranges in `unit`, lowest first. TWIN: Android `glucoseBandLabels`.
func glucoseBandLabels(_ unit: String) -> [String] {
    unit == "mg/dL"
        ? ["Very low (<54)", "Low (54–69)", "Target (70–180)", "High (181–250)", "Very high (>250)"]
        : ["Very low (<3.0)", "Low (3.0–3.8)", "Target (3.9–10.0)", "High (10.1–13.9)", "Very high (>13.9)"]
}

// TWIN: Android glucoseBandIndex; measurement_summary_policy_v1.json consensus flags.
func glucoseBandIndex(_ v: Double, _ unit: String = GLUCOSE_DISPLAY_UNIT) -> Int {
    let edges = glucoseEdges(unit)
    if v < edges[0] { return 0 }
    if v < edges[1] { return 1 }
    if v <= edges[2] { return 2 }
    if v <= edges[3] { return 3 }
    return 4
}

func glucoseBandCounts(_ values: [Double], _ unit: String = GLUCOSE_DISPLAY_UNIT) -> [Int] {
    var counts = [Int](repeating: 0, count: 5)
    for value in values { counts[glucoseBandIndex(value, unit)] += 1 }
    return counts
}

/// Time-weighted time-in-range, ported from the web `timeWeightedTir`.
/// Returns per-band fraction of total weighted time, or nil when there
/// isn't enough data to compute (caller falls back to count-based).
func timeWeightedTir(_ filtered: [MeasurementOut], _ unit: String = GLUCOSE_DISPLAY_UNIT) -> [Double]? {
    let pts: [(Int64, Double)] = filtered
        .compactMap { m in parseOffsetMillis(m.measured_at).map { ($0, m.value) } }
        .enumerated()
        .sorted { ($0.element.0, $0.offset) < ($1.element.0, $1.offset) }
        .map { $0.element }

    if pts.count < 2 { return nil }

    // Internal band boundaries (band 0 lower = -inf, band 4 upper = +inf).
    let boundaries = glucoseEdges(unit)
    let maxGapMs: Int64 = 30 * 60 * 1000
    var weightedMs = [Double](repeating: 0, count: 5)

    for i in 0..<(pts.count - 1) {
        let (tA, vA) = pts[i]
        let (tB, vB) = pts[i + 1]
        let dt = min(tB - tA, maxGapMs)
        if dt <= 0 { continue }

        if vA == vB {
            weightedMs[glucoseBandIndex(vA, unit)] += Double(dt)
        } else {
            let lo = min(vA, vB)
            let hi = max(vA, vB)
            let span = hi - lo
            for k in 0..<5 {
                let bandLo = k == 0 ? -Double.infinity : boundaries[k - 1]
                let bandHi = k == 4 ? Double.infinity : boundaries[k]
                let overlap = max(0.0, min(hi, bandHi) - max(lo, bandLo))
                if overlap > 0.0 {
                    weightedMs[k] += Double(dt) * overlap / span
                }
            }
        }
    }

    let totalMs = weightedMs.reduce(0, +)
    if totalMs <= 0.0 { return nil }
    return (0..<5).map { weightedMs[$0] / totalMs }
}

private func fmt(_ value: Double, _ decimals: Int = 1) -> String {
    String(format: "%.\(decimals)f", value)
}

/// Time-in-range, GMI and CV over glucose readings. **Pinned to RAW readings over a bounded
/// window**: time-weighted TIR integrates BETWEEN consecutive readings, so it cannot be derived
/// from any aggregate — never pass this rollup buckets (their means would read as a fake, far
/// tighter distribution). Callers bound the fetch (see MeasurementsScreen) and pass
/// `windowNote` so the card says which window it covers. Every figure, band and the daily pattern
/// read in `unit`.
struct GlucoseAnalyticsCard: View {
    let points: [MeasurementOut]
    /// The account's glucose unit (`accountGlucoseUnit`).
    let unit: String
    var controlledWindow: TimeRangeSel? = nil
    var windowNote: String? = nil
    /// The caller reads each window itself, so the choice stays on screen without readings.
    var onWindow: ((TimeRangeSel) -> Void)? = nil

    @State private var range = TimeRangeSel(preset: "14d")

    // The hub caller already bounds every raw reading in the response zone. Re-filtering its
    // instants by a UTC date prefix would drop the end of a local day (the controlled-window rule).
    var windowPoints: [MeasurementOut] {
        if controlledWindow != nil { return points }
        guard let window = editableMeasurementWindow(range) else { return [] }
        return points.filter { measurementContains($0.measured_at, window) }
    }

    var body: some View {
        if !points.isEmpty || onWindow != nil {
            // Every threshold, tile label and AGP band below is a literal in the account's unit, so
            // the rows are normalised into it once here — see normaliseGlucoseRows for why this is
            // essential rather than tidiness.
            let filtered = normaliseGlucoseRows(windowPoints, unit)

            SectionCard("Glucose analytics") {
                if let controlledWindow {
                    if let onWindow { TimeRangeChips(value: controlledWindow, onChange: onWindow) }
                } else {
                    TimeRangeChips(value: range, onChange: { range = $0 })
                }
                if let windowNote {
                    MutedText(windowNote)
                }

                MutedText("\(filtered.count) included · \(windowPoints.count-filtered.count) excluded from calculations")
                if filtered.isEmpty {
                    MutedText(controlledWindow == nil && !validMeasurementRange(range) ? "Choose valid measurement dates." :
                        windowPoints.isEmpty ? "No readings in this range." : "Glucose analytics unavailable — Unit needs review — excluded from calculations")
                        .padding(.top, 12)
                } else {
                    analytics(filtered)
                        .padding(.top, 12)
                }
            }
        }
    }

    @ViewBuilder
    private func analytics(_ filtered: [MeasurementOut]) -> some View {
        let values = filtered.map { $0.value }
        let total = values.count

        // Per-band weights (stacked-bar) and percentages: time-weighted when we
        // have enough data, otherwise fall back to count-based.
        let (weights, pcts): ([Double], [Double]) = {
            if let timeWeighted = timeWeightedTir(filtered, unit) {
                return (timeWeighted, timeWeighted.map { $0 * 100.0 })
            }
            let counts = glucoseBandCounts(values, unit)
            return (
                counts.map { Double($0) },
                counts.map { total > 0 ? Double($0) * 100.0 / Double(total) : 0.0 }
            )
        }()

        let labels = glucoseBandLabels(unit)
        let colors = [cVeryLow, cLow, cTarget, cHigh, cVeryHigh]
        let bands = labels.indices.map { i in
            GlucoseBand(label: labels[i], color: colors[i], weight: weights[i], pct: pcts[i])
        }
        let weightSum = bands.map { $0.weight }.reduce(0, +)

        VStack(alignment: .leading, spacing: 0) {
            // Stacked bar
            GeometryReader { geo in
                HStack(spacing: 0) {
                    ForEach(bands.indices, id: \.self) { i in
                        if bands[i].weight > 0 {
                            Rectangle()
                                .fill(bands[i].color)
                                .frame(width: geo.size.width * bands[i].weight / max(weightSum, 1e-9))
                        }
                    }
                }
            }
            .frame(height: 24)
            .clipShape(RoundedRectangle(cornerRadius: 6))
            .accessibilityHidden(true) // per-band percentages read out in the legend below

            MutedText("% of time in range")
                .padding(.top, 6)

            // Legend
            VStack(spacing: 0) {
                ForEach(bands.indices, id: \.self) { i in
                    let band = bands[i]
                    HStack {
                        RoundedRectangle(cornerRadius: 3)
                            .fill(band.color)
                            .frame(width: 12, height: 12)
                        Text(band.label)
                            .font(.subheadline)
                            .padding(.leading, 8)
                        Spacer()
                        Text("\(fmt(band.pct, 1))%")
                            .font(.subheadline.weight(.semibold))
                    }
                    .padding(.vertical, 2)
                }
            }
            .padding(.top, 10)

            // Stats
            statsSection(values: values, total: total)
                .padding(.top, 14)

            // The day overlay, from the same complete raw readings as the time in range above.
            // TWIN: Android GlucoseAnalytics.kt.
            AgpChart(profile: agpProfile(filtered, zone: displayZone()), unit: unit,
                     low: glucoseEdges(unit)[1], high: glucoseEdges(unit)[2])
                .padding(.top, 14)

            MedicalDisclaimer(
                "Time-in-range and GMI/eA1c are computed from your readings — informational only, " +
                    "not medical advice or a diagnosis."
            )
        }
    }

    @ViewBuilder
    private func statsSection(values: [Double], total: Int) -> some View {
        let mean = values.reduce(0, +) / Double(values.count)
        let minV = values.min()!
        let maxV = values.max()!
        let variance = values.count > 1
            ? values.map { ($0 - mean) * ($0 - mean) }.reduce(0, +) / Double(values.count)
            : 0.0
        let sd = variance.squareRoot()
        let cv = mean != 0.0 ? sd / mean * 100.0 : 0.0
        let meanMgdl = unit == "mg/dL" ? mean : mean * 18.0182
        let gmi = 3.31 + 0.02392 * meanMgdl

        VStack(spacing: 8) {
            HStack(spacing: 8) {
                GlucoseStatTile(label: "Average", value: "\(fmt(mean)) \(unit)")
                GlucoseStatTile(label: "Min", value: fmt(minV))
                GlucoseStatTile(label: "Max", value: fmt(maxV))
            }
            HStack(spacing: 8) {
                GlucoseStatTile(label: "GMI", value: "\(fmt(gmi))%")
                GlucoseStatTile(label: "CV", value: "\(fmt(cv))%")
                GlucoseStatTile(label: "Readings", value: String(total))
            }
        }
    }
}

private struct GlucoseStatTile: View {
    let label: String
    let value: String

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(label)
                .font(.caption)
                .foregroundStyle(Color.brandMutedFg)
            Text(value)
                .font(.callout.weight(.semibold))
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(Color.brandMuted, in: RoundedRectangle(cornerRadius: 8))
    }
}

/// Kotlin `OffsetDateTime.parse(...).toInstant().toEpochMilli()` parity — ISO offset
/// datetime (with or without fractional seconds) → epoch ms, nil on failure. The formatters are
/// kept: a sensor window holds tens of thousands of readings, each parsed for two figures.
func parseOffsetMillis(_ iso: String) -> Int64? {
    if let d = offsetFractional.date(from: iso) { return Int64((d.timeIntervalSince1970 * 1000).rounded()) }
    if let d = offsetPlain.date(from: iso) { return Int64((d.timeIntervalSince1970 * 1000).rounded()) }
    return nil
}

private let offsetPlain = ISO8601DateFormatter()
private let offsetFractional: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return f
}()

/// Compose `Color(0xAARRGGBB)` literal parity.
private func composeColor(_ argb: UInt32) -> Color {
    Color(
        .sRGB,
        red: Double((argb >> 16) & 0xFF) / 255.0,
        green: Double((argb >> 8) & 0xFF) / 255.0,
        blue: Double(argb & 0xFF) / 255.0,
        opacity: Double((argb >> 24) & 0xFF) / 255.0
    )
}
