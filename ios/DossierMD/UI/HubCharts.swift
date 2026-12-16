import SwiftUI

// DIY hubs — the two new charts: OverlayChart (≤ 4 series on one time axis, left/right
// titled value axes, bucket min–max bands split at gaps, markers, legend) and ScatterChart (paired
// days, fitted line, r / CI / n, day basis, the fixed caption). Both draw exactly what the resolver
// returned — no statistic is derived here. Hand-drawn Canvas like UI/MeasurementChart.swift
// (PORTING.md). TWINS: android ui/HubCharts.kt, web components/hubs/{OverlayChart,ScatterChart}.tsx.
// The pure half is pinned by DossierMDTests/HubChartsTests.swift.

// MARK: - pure geometry + copy

struct AxisExtent: Equatable {
    let min: Double
    let max: Double
}

/// A value axis's extent; a flat series gets a symmetric pad so it plots mid-axis.
func axisExtent(_ values: [Double]) -> AxisExtent? {
    let finite = values.filter { $0.isFinite }
    guard var lo = finite.min(), var hi = finite.max() else { return nil }
    if lo == hi {
        let pad = Swift.max(1.0, abs(lo) * 0.05)
        lo -= pad
        hi += pad
    }
    return AxisExtent(min: lo, max: hi)
}

/// Every drawn value on one axis — points AND bucket bands, so a band is never clipped off.
func overlayExtent(_ series: [SeriesPayload]) -> AxisExtent? {
    axisExtent(series.flatMap { s in s.points.flatMap { p in [p.v, p.v2, p.lo, p.hi].compactMap { $0 } } })
}

func axisTitle(_ label: String, _ unit: String?) -> String {
    guard let unit, !unit.trimmingCharacters(in: .whitespaces).isEmpty else { return label }
    return "\(label) (\(unit))"
}

/// One side's value-axis title: the series itself when alone, a shared unit, else the labels.
func overlayAxisTitle(_ series: [SeriesPayload]) -> String {
    guard let first = series.first else { return "" }
    if series.count == 1 { return axisTitle(first.label, first.unit) }
    // A shared unit only when EVERY series on this axis carries that same unit.
    let units = series.map { s -> String? in
        guard let u = s.unit, !u.trimmingCharacters(in: .whitespaces).isEmpty else { return nil }
        return u
    }
    let distinct = Set(units)
    if distinct.count == 1, let shared = distinct.first ?? nil { return shared }
    return series.map(\.label).joined(separator: " · ")
}

func grainOf(_ grain: String) -> Grain {
    switch grain {
    case "hour": return .hour
    case "day": return .day
    default: return .raw
    }
}

/// "Glucose (right axis) — hourly mean, shaded hourly range": a bucketed line is never passed off
/// as readings.
func overlayLegendLabel(_ s: SeriesPayload) -> String {
    let axis = s.axis == "right" ? " (right axis)" : ""
    let g = grainLabel(grainOf(s.grain))
    let values: String
    if s.points.contains(where: { $0.v2 != nil }) {
        values = s.ref.domain == "measurement" && s.ref.key == "blood_pressure"
            ? " — systolic (solid), diastolic (dashed)"
            : " — first value (solid), second value (dashed)"
    } else { values = "" }
    return s.label + axis + (g.isEmpty ? "" : " — \(g)") + values
}

/// Break wider than this → a new run (no line or band across a period with no data).
func gapThresholdMs(_ grain: String) -> Int64 {
    switch grain {
    case "hour": return 90 * 60_000
    case "day": return 36 * 3_600_000
    default: return Int64.max
    }
}

/// Points with a value, in time order, split into runs at gaps wider than `gapMs`.
func pointRuns(_ points: [SeriesPoint], _ gapMs: Int64, secondary: Bool = false) -> [[SeriesPoint]] {
    var runs: [[SeriesPoint]] = []
    var last: Int64?
    for source in points.sorted(by: { hubInstantMs($0.t) < hubInstantMs($1.t) }) {
        var p = source
        if secondary { p.v = source.v2 }
        guard p.v != nil else { last = nil; continue }
        let t = hubInstantMs(p.t)
        if let prev = last, t - prev <= gapMs {
            runs[runs.count - 1].append(p)
        } else {
            runs.append([p])
        }
        last = t
    }
    return runs
}

let HUB_MARKER_LABELS: [String: String] = [
    "episode": "Episode",
    "regimen_start": "Medication started",
    "regimen_stop": "Medication stopped",
    "annotation": "Chart note",
]

/// The fitted line's two ends across the x extent, or nil without a fit.
func fitLine(_ c: CorrelationData, _ xMin: Double, _ xMax: Double) -> ((Double, Double), (Double, Double))? {
    guard let m = c.slope, let b = c.intercept else { return nil }
    return ((xMin, m * xMin + b), (xMax, m * xMax + b))
}

/// "r = 0.42 (95% CI 0.12 to 0.66) · 38 days" — rounded half away from zero (`hubFixed`).
/// The lag is stated by its own sentence (`HubCopy.lagSentence`).
func correlationStatsLine(_ c: CorrelationData) -> String {
    var parts: [String] = []
    if let r = c.r {
        var ci = ""
        if let lo = c.ci_low, let hi = c.ci_high { ci = " (95% CI \(hubFixed(lo, 2)) to \(hubFixed(hi, 2)))" }
        parts.append("r = \(hubFixed(r, 2))\(ci)")
    }
    parts.append("\(c.n) day\(c.n == 1 ? "" : "s")")
    return parts.joined(separator: " · ")
}

func dayBasisLine(_ basis: String) -> String {
    basis == "local" ? HubCopy.DAY_BASIS_LOCAL : HubCopy.DAY_BASIS_UTC
}

/// Canonical server SeriesPayload drawing points, not fetched MeasurementOut DTOs.
/// Shared chart math must not re-project these synthetic shapes. Twin: Android HubCharts.kt.
func seriesPayloadPoints(_ s: SeriesPayload, _ memberId: String) -> [MeasurementOut] {
    let custom = s.ref.key.hasPrefix("other:")
    let metric = s.ref.domain == "measurement" && !custom ? s.ref.key : "other"
    let customName: String? = custom
        ? String(s.ref.key.dropFirst("other:".count))
        : (s.ref.domain != "measurement" ? s.label : nil)
    return s.points.enumerated().compactMap { i, p in
        guard let v = p.v else { return nil }
        return MeasurementOut(
            id: "\(s.ref.key)-\(i)",
            member_id: memberId,
            metric_type: metric,
            unit: s.unit,
            measured_at: p.t,
            value: v,
            value2: p.v2,
            custom_metric: customName
        )
    }
}

func seriesPayloadBands(_ s: SeriesPayload) -> [ChartBand] {
    s.points.compactMap { p in
        guard let lo = p.lo, let hi = p.hi else { return nil }
        return ChartBand(t: hubInstantMs(p.t), min: lo, max: hi)
    }
}

// MARK: - palette + drawing helpers

private let HUB_SERIES_COLORS: [Color] = [
    Color(hex: 0x0F766E), // teal
    Color(hex: 0xB45309), // amber
    Color(hex: 0x6D28D9), // violet
    Color(hex: 0x0369A1), // sky
]

private func markerColor(_ kind: String) -> Color {
    switch kind {
    case "episode": return Color(hex: 0x9F1239)
    case "regimen_start", "regimen_stop": return Color(hex: 0x15803D)
    default: return Color(hex: 0x6B7280)
    }
}

/// Three value ticks (max / mid / min) — iOS has no `niceTicks` twin (UI/MeasurementChart.swift
/// uses the same three).
private func threeTicks(_ e: AxisExtent) -> [Double] { [e.max, (e.min + e.max) / 2, e.min] }

private let LABEL_SIZE: CGFloat = 10
private let PAD_AXIS: CGFloat = 46
private let PAD_EDGE: CGFloat = 8
private let PAD_TOP: CGFloat = 8
private let PAD_BOTTOM: CGFloat = 30

private func drawRotatedTitle(_ ctx: inout GraphicsContext, _ text: String, x: CGFloat, centerY: CGFloat, angle: Double) {
    var r = ctx
    r.translateBy(x: x, y: centerY)
    r.rotate(by: .degrees(angle))
    r.draw(
        Text(text).font(.system(size: LABEL_SIZE, weight: .semibold)).foregroundStyle(Color.brandMutedFg),
        at: .zero, anchor: .center
    )
}

// MARK: - OverlayChart

struct OverlayChart: View {
    let data: SeriesData
    let window: ResolvedWindow
    let description: String
    var tz: String = "UTC"
    var height: CGFloat = 240

    var body: some View {
        let left = data.series.filter { $0.axis != "right" }
        let right = data.series.filter { $0.axis == "right" }
        let markerKinds = data.markers.map(\.kind).reduce(into: [String]()) { if !$0.contains($1) { $0.append($1) } }
        VStack(alignment: .leading, spacing: 6) {
            Canvas { ctx, size in draw(&ctx, size, left, right) }
                .frame(height: height)
                .frame(maxWidth: .infinity)
                .accessibilityLabel(([description] + data.series.map(overlayLegendLabel)).joined(separator: ". "))
            // Legend: series (colour, axis, grain) + marker kinds present.
            FlowLayout(spacing: 12) {
                ForEach(Array(data.series.enumerated()), id: \.offset) { i, s in
                    HStack(spacing: 4) {
                        RoundedRectangle(cornerRadius: 2).fill(HUB_SERIES_COLORS[i % HUB_SERIES_COLORS.count])
                            .frame(width: 10, height: 10).accessibilityHidden(true)
                        Text(overlayLegendLabel(s)).font(.caption)
                    }
                }
                ForEach(markerKinds, id: \.self) { k in
                    HStack(spacing: 4) {
                        Rectangle().fill(markerColor(k)).frame(width: 2, height: 10).accessibilityHidden(true)
                        Text(HUB_MARKER_LABELS[k] ?? k).font(.caption)
                    }
                }
            }
            ForEach(Array(data.series.enumerated()), id: \.offset) { _, s in
                if let note = unitNote(0, s.excluded, s.unit) { MutedText("\(s.label): \(note)") }
                if s.fallback_reason == rawRefusedReason {
                    // Too dense to read raw: the server answered from buckets (UI/Rollup.swift twin).
                    MutedText("\(s.label): \(rawRefusedNote(s.grain == "day" ? .day : .hour))")
                } else if s.fallback_reason != nil {
                    MutedText("\(s.label): showing individual readings from a shorter window while long-range data is prepared.")
                }
            }
            // every series left out in-app is named — never a silent gap.
            ForEach(Array(data.omitted.enumerated()), id: \.offset) { _, o in MutedText(omittedLine(o)) }
        }
    }

    private func draw(_ ctx: inout GraphicsContext, _ size: CGSize, _ left: [SeriesPayload], _ right: [SeriesPayload]) {
        let leftExt = overlayExtent(left)
        let rightExt = overlayExtent(right)
        let startMs = hubInstantMs(window.start)
        let endMs = Swift.max(hubInstantMs(window.end), startMs + 1)
        let padL = PAD_AXIS
        let padR = right.isEmpty ? PAD_EDGE : PAD_AXIS
        let plotW = Swift.max(size.width - padL - padR, 1)
        let plotH = Swift.max(size.height - PAD_TOP - PAD_BOTTOM, 1)
        func px(_ t: Int64) -> CGFloat { padL + CGFloat(Double(t - startMs) / Double(endMs - startMs)) * plotW }
        func py(_ v: Double, _ e: AxisExtent) -> CGFloat { PAD_TOP + plotH - CGFloat((v - e.min) / (e.max - e.min)) * plotH }
        let axis = Color.brandMutedFg
        let grid = Color.brandBorder.opacity(0.5)
        let font = Font.system(size: LABEL_SIZE)
        // Left ticks + grid; right tick labels.
        if let e = leftExt {
            for v in threeTicks(e) {
                var g = Path()
                g.move(to: CGPoint(x: padL, y: py(v, e)))
                g.addLine(to: CGPoint(x: padL + plotW, y: py(v, e)))
                ctx.stroke(g, with: .color(grid), lineWidth: 1)
                ctx.draw(Text(hubNumber(v)).font(font).foregroundStyle(axis), at: CGPoint(x: padL - 4, y: py(v, e)), anchor: .trailing)
            }
        }
        if let e = rightExt {
            for v in threeTicks(e) {
                ctx.draw(Text(hubNumber(v)).font(font).foregroundStyle(axis), at: CGPoint(x: padL + plotW + 4, y: py(v, e)), anchor: .leading)
            }
        }
        // X date ticks (start / middle / end) + titles on both axes.
        for (i, t) in [startMs, (startMs + endMs) / 2, endMs].enumerated() {
            let anchor: UnitPoint = i == 0 ? .topLeading : (i == 2 ? .topTrailing : .top)
            ctx.draw(Text(fmtDate(isoDate(Date(timeIntervalSince1970: Double(t) / 1000), in: TimeZone(identifier: tz) ?? TimeZone(identifier: "UTC")!))).font(font).foregroundStyle(axis), at: CGPoint(x: px(t), y: PAD_TOP + plotH + 2), anchor: anchor)
        }
        ctx.draw(
            Text("Date").font(.system(size: LABEL_SIZE, weight: .semibold)).foregroundStyle(axis),
            at: CGPoint(x: padL + plotW / 2, y: size.height), anchor: .bottom
        )
        let leftTitle = overlayAxisTitle(left)
        let rightTitle = overlayAxisTitle(right)
        if !leftTitle.isEmpty { drawRotatedTitle(&ctx, leftTitle, x: LABEL_SIZE, centerY: PAD_TOP + plotH / 2, angle: -90) }
        if !rightTitle.isEmpty { drawRotatedTitle(&ctx, rightTitle, x: size.width - LABEL_SIZE, centerY: PAD_TOP + plotH / 2, angle: 90) }
        var plot = ctx
        plot.clip(to: Path(CGRect(x: padL, y: PAD_TOP, width: plotW, height: plotH)))
        // Markers: dashed verticals behind the lines.
        for m in data.markers {
            let x = px(hubInstantMs(m.at))
            var line = Path()
            line.move(to: CGPoint(x: x, y: PAD_TOP))
            line.addLine(to: CGPoint(x: x, y: PAD_TOP + plotH))
            plot.stroke(line, with: .color(markerColor(m.kind)), style: StrokeStyle(lineWidth: 1.5, dash: [6, 6]))
        }
        for (idx, s) in data.series.enumerated() {
            guard let e = s.axis == "right" ? rightExt : leftExt else { continue }
            let color = HUB_SERIES_COLORS[idx % HUB_SERIES_COLORS.count]
            for run in pointRuns(s.points, gapThresholdMs(s.grain)) {
                // The bucket's exact min–max band, one ribbon per run.
                let bandRuns = pointRuns(run.map { source in
                    var p = source
                    if p.lo == nil || p.hi == nil { p.v = nil }
                    return p
                }, gapThresholdMs(s.grain))
                for banded in bandRuns {
                    if banded.count == 1, let p = banded.first, let lo = p.lo, let hi = p.hi {
                        var band = Path()
                        band.move(to: CGPoint(x: px(hubInstantMs(p.t)), y: py(lo, e)))
                        band.addLine(to: CGPoint(x: px(hubInstantMs(p.t)), y: py(hi, e)))
                        plot.stroke(band, with: .color(color.opacity(0.35)), lineWidth: 3)
                    } else if banded.count >= 2 {
                        var band = Path()
                        for (j, p) in banded.enumerated() {
                            let pt = CGPoint(x: px(hubInstantMs(p.t)), y: py(p.hi ?? 0, e))
                            if j == 0 { band.move(to: pt) } else { band.addLine(to: pt) }
                        }
                        for p in banded.reversed() { band.addLine(to: CGPoint(x: px(hubInstantMs(p.t)), y: py(p.lo ?? 0, e))) }
                        band.closeSubpath()
                        plot.fill(band, with: .color(color.opacity(0.15)))
                    }
                }
                if run.count == 1, let p = run.first, let v = p.v {
                    let c = CGPoint(x: px(hubInstantMs(p.t)), y: py(v, e))
                    plot.fill(Path(ellipseIn: CGRect(x: c.x - 3, y: c.y - 3, width: 6, height: 6)), with: .color(color))
                } else {
                    var line = Path()
                    for (j, p) in run.enumerated() {
                        let pt = CGPoint(x: px(hubInstantMs(p.t)), y: py(p.v ?? 0, e))
                        if j == 0 { line.move(to: pt) } else { line.addLine(to: pt) }
                    }
                    plot.stroke(line, with: .color(color), lineWidth: 2)
                }
            }
            for run in pointRuns(s.points, gapThresholdMs(s.grain), secondary: true) {
                if run.count == 1, let p = run.first, let v = p.v {
                    let c = CGPoint(x: px(hubInstantMs(p.t)), y: py(v, e))
                    plot.stroke(Path(ellipseIn: CGRect(x: c.x - 3, y: c.y - 3, width: 6, height: 6)), with: .color(color), lineWidth: 1)
                } else {
                    var line = Path()
                    for (j, p) in run.enumerated() {
                        let pt = CGPoint(x: px(hubInstantMs(p.t)), y: py(p.v ?? 0, e))
                        if j == 0 { line.move(to: pt) } else { line.addLine(to: pt) }
                    }
                    plot.stroke(line, with: .color(color), style: StrokeStyle(lineWidth: 2, dash: [6, 6]))
                }
            }
        }
    }
}

// MARK: - ScatterChart

struct ScatterChart: View {
    let data: CorrelationData
    let description: String
    var height: CGFloat = 220

    var body: some View {
        let xExt = axisExtent(data.points.map(\.x))
        let yExt = axisExtent(data.points.map(\.y))
        VStack(alignment: .leading, spacing: 4) {
            if let xExt, let yExt {
                Canvas { ctx, size in draw(&ctx, size, xExt, yExt) }
                    .frame(height: height)
                    .frame(maxWidth: .infinity)
                    .accessibilityLabel(description)
            }
            Text(correlationStrengthLabel(data.strength, data.direction, data.likely_chance))
                .font(.subheadline)
                .fontWeight(.semibold)
            MutedText(correlationStatsLine(data))
            if data.lag_days == 1 { MutedText(HubCopy.lagSentence(data.y_label)) }
            MutedText(dayBasisLine(data.day_basis))
            MutedText(CORRELATION_CAPTION)
        }
    }

    private func draw(_ ctx: inout GraphicsContext, _ size: CGSize, _ xExt: AxisExtent, _ yExt: AxisExtent) {
        let padL = PAD_AXIS
        let plotW = Swift.max(size.width - padL - PAD_EDGE, 1)
        let plotH = Swift.max(size.height - PAD_TOP - PAD_BOTTOM, 1)
        func px(_ x: Double) -> CGFloat { padL + CGFloat((x - xExt.min) / (xExt.max - xExt.min)) * plotW }
        func py(_ y: Double) -> CGFloat { PAD_TOP + plotH - CGFloat((y - yExt.min) / (yExt.max - yExt.min)) * plotH }
        let axis = Color.brandMutedFg
        let font = Font.system(size: LABEL_SIZE)
        for v in threeTicks(yExt) {
            var g = Path()
            g.move(to: CGPoint(x: padL, y: py(v)))
            g.addLine(to: CGPoint(x: padL + plotW, y: py(v)))
            ctx.stroke(g, with: .color(Color.brandBorder.opacity(0.5)), lineWidth: 1)
            ctx.draw(Text(hubNumber(v)).font(font).foregroundStyle(axis), at: CGPoint(x: padL - 4, y: py(v)), anchor: .trailing)
        }
        for (i, v) in [xExt.min, (xExt.min + xExt.max) / 2, xExt.max].enumerated() {
            let anchor: UnitPoint = i == 0 ? .topLeading : (i == 2 ? .topTrailing : .top)
            ctx.draw(Text(hubNumber(v)).font(font).foregroundStyle(axis), at: CGPoint(x: px(v), y: PAD_TOP + plotH + 2), anchor: anchor)
        }
        ctx.draw(
            Text(axisTitle(data.x_label, data.x_unit)).font(.system(size: LABEL_SIZE, weight: .semibold)).foregroundStyle(axis),
            at: CGPoint(x: padL + plotW / 2, y: size.height), anchor: .bottom
        )
        drawRotatedTitle(&ctx, axisTitle(data.y_label, data.y_unit), x: LABEL_SIZE, centerY: PAD_TOP + plotH / 2, angle: -90)
        var plot = ctx
        plot.clip(to: Path(CGRect(x: padL, y: PAD_TOP, width: plotW, height: plotH)))
        if let fit = fitLine(data, xExt.min, xExt.max) {
            var line = Path()
            line.move(to: CGPoint(x: px(fit.0.0), y: py(fit.0.1)))
            line.addLine(to: CGPoint(x: px(fit.1.0), y: py(fit.1.1)))
            plot.stroke(line, with: .color(Color(hex: 0xB45309)), lineWidth: 2)
        }
        for p in data.points {
            plot.fill(
                Path(ellipseIn: CGRect(x: px(p.x) - 3, y: py(p.y) - 3, width: 6, height: 6)),
                with: .color(Color.brandPrimary.opacity(0.7))
            )
        }
    }
}
