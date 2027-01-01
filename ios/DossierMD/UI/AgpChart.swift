import SwiftUI

// The ambulatory-glucose-profile (AGP) day overlay — the base iOS renderer.
//
// Every day in the window collapses onto ONE 24-hour clock as a p5/p25/p50/p75/p95 envelope.
// The slots are the server's own, computed over every reading in the window in the person's time zone.
// A slot with too few readings or days is a gap — runs are drawn separately and never bridged.
// Readings that cover too little of the day draw no pattern at all (`agpPattern`).
//
// TWIN: web components/AgpChart.tsx ↔ Android ui/AgpChart.kt ↔ server
// app/services/measurement_summary.py `_agp_profile`; vectors in
// tests/fixtures/measurement_summary_policy_v1.json "agp".

/// Shown in place of the daily glucose pattern. TWIN: web lib/agp.ts ↔ Android ui/AgpChart.kt.
let AGP_NOT_ENOUGH = "Not enough readings across the day to show a daily pattern. This view works best with frequent readings " +
    "over several days. Your recorded readings are shown in the chart above."

/// The slots the daily glucose pattern may draw, in slot order, or nil when the readings cover too
/// little of the day to show one. A slot is usable with at least 3 readings on at least 3 different
/// days; usable slots must fill half the day, with 3 in a row somewhere. A missing percentile makes its
/// slot unusable. These say how much of the day was recorded; they are not a clinical standard.
/// TWIN: web lib/agp.ts ↔ Android ui/AgpChart.kt `agpPattern`; vectors in
/// tests/fixtures/measurement_summary_policy_v1.json "agp.coverage".
func agpPattern(_ profile: [AgpSlot], slots: Int = 48) -> [AgpSlot]? {
    let usable = profile.filter {
        $0.n >= 3 && $0.days_observed >= 3 &&
            $0.p5 != nil && $0.p25 != nil && $0.p50 != nil && $0.p75 != nil && $0.p95 != nil
    }.sorted { $0.slot < $1.slot }
    let threeInARow = zip(usable, usable.dropFirst(2)).contains { $1.slot == $0.slot + 2 }
    return usable.count * 2 >= slots && threeInARow ? usable : nil
}

/// Split a profile into runs of consecutive slots, so a gap renders as a gap.
func agpRuns(_ profile: [AgpSlot]) -> [[AgpSlot]] {
    var runs: [[AgpSlot]] = []
    var run: [AgpSlot] = []
    var prev: Int?
    for p in profile.sorted(by: { $0.slot < $1.slot }) {
        if let prev, p.slot != prev + 1 {
            if !run.isEmpty { runs.append(run) }
            run = []
        }
        run.append(p)
        prev = p.slot
    }
    if !run.isEmpty { runs.append(run) }
    return runs
}

/// Where a run's outline is drawn, in minutes: each slot at its MIDPOINT, because the value describes
/// the whole slot, not its edge. A slot with no neighbour spans its own width instead: one point
/// draws nothing, and someone testing at fixed times of day would see an empty chart.
/// TWIN: web components/AgpChart.tsx ↔ Android ui/AgpChart.kt `agpRunPoints`.
func agpRunPoints(_ run: [AgpSlot]) -> [(slot: AgpSlot, minute: Double)] {
    if run.count == 1 {
        return [(slot: run[0], minute: Double(run[0].from_minute)), (slot: run[0], minute: Double(run[0].to_minute))]
    }
    return run.map { (slot: $0, minute: Double($0.from_minute + $0.to_minute) / 2) }
}

/// The Y-axis title. TWIN: web `agpYAxisTitle` ↔ Android `agpYAxisTitle`.
func agpYAxisTitle(_ unit: String?) -> String {
    let u = (unit ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    return u.isEmpty ? "Glucose" : "Glucose (\(u))"
}

private func agpNumber(_ v: Double) -> String {
    v == v.rounded() ? String(Int(v)) : String(format: "%.1f", v)
}

private func agpClock(_ minute: Int) -> String {
    fmtTime(String(format: "%02d:%02d", (minute / 60) % 24, minute % 60))
}

struct AgpChart: View {
    let profile: [AgpSlot]
    let unit: String?
    let low: Double?
    let high: Double?
    var label: String = "Daily pattern"

    private func extent(_ usable: [AgpSlot]) -> (min: Double, max: Double) {
        let vals = usable.flatMap { [$0.p5!, $0.p95!] }
        var lo = min(vals.min() ?? 0, low ?? .infinity)
        var hi = max(vals.max() ?? 1, high ?? -.infinity)
        if lo == hi { lo -= 1; hi += 1 }
        let pad = (hi - lo) * 0.08
        return (lo - pad, hi + pad)
    }

    private func textAlternative(_ usable: [AgpSlot]) -> String {
        let medians = usable.map { $0.p50! }
        let u = (unit ?? "").isEmpty ? "" : " \(unit!)"
        let peak = usable[medians.firstIndex(of: medians.max()!)!]
        return "\(label): every day in this window overlaid on one 24-hour clock. " +
            "Median \(agpNumber(medians.min()!))\(u) to \(agpNumber(medians.max()!))\(u), " +
            "highest around \(agpClock(peak.from_minute))."
    }

    // Rotation does not change layout: at accessibility text sizes a rotated title is longer
    // than the plot is tall and overflows it, so the title moves above the plot instead.
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    private var yAxisTitle: some View {
        Text(agpYAxisTitle(unit))
            .font(.caption2.weight(.medium))
            .foregroundStyle(Color.brandMutedFg)
    }

    var body: some View {
        if let usable = agpPattern(profile) {
            let range = extent(usable)
            VStack(alignment: .leading, spacing: 4) {
                Text(label).font(.caption.weight(.medium)).foregroundStyle(Color.brandMutedFg)
                if dynamicTypeSize.isAccessibilitySize {
                    yAxisTitle.fixedSize(horizontal: false, vertical: true)
                }
                HStack(alignment: .top, spacing: 4) {
                    // Visible Y-axis title beside the plot, so grouping the Canvas cannot hide it.
                    if !dynamicTypeSize.isAccessibilitySize {
                        yAxisTitle
                            .fixedSize()
                            .rotationEffect(.degrees(-90))
                            .frame(width: 18, height: 150)
                    }
                    VStack(alignment: .trailing, spacing: 0) {
                        Text(agpNumber(range.max)).font(.caption2).monospacedDigit()
                        Spacer()
                        Text(agpNumber(range.min)).font(.caption2).monospacedDigit()
                    }
                    .frame(height: 150)
                    .foregroundStyle(Color.brandMutedFg)
                    VStack(spacing: 4) {
                        Canvas { ctx, size in
                            func x(_ minute: Double) -> CGFloat { CGFloat(minute) / 1440 * size.width }
                            func y(_ v: Double) -> CGFloat { (1 - CGFloat((v - range.min) / (range.max - range.min))) * size.height }
                            if let low, let high {
                                let top = y(high)
                                ctx.fill(Path(CGRect(x: 0, y: top, width: size.width, height: max(0, y(low) - top))),
                                         with: .color(Color.brandSuccess.opacity(0.12)))
                            }
                            for run in agpRuns(usable) {
                                let points = agpRunPoints(run)
                                func band(_ lo: KeyPath<AgpSlot, Double?>, _ hi: KeyPath<AgpSlot, Double?>) -> Path {
                                    var path = Path()
                                    for (i, p) in points.enumerated() {
                                        let point = CGPoint(x: x(p.minute), y: y(p.slot[keyPath: hi]!))
                                        if i == 0 { path.move(to: point) } else { path.addLine(to: point) }
                                    }
                                    for p in points.reversed() { path.addLine(to: CGPoint(x: x(p.minute), y: y(p.slot[keyPath: lo]!))) }
                                    path.closeSubpath()
                                    return path
                                }
                                ctx.fill(band(\.p5, \.p95), with: .color(Color.brandPrimary.opacity(0.12)))
                                ctx.fill(band(\.p25, \.p75), with: .color(Color.brandPrimary.opacity(0.28)))
                                var median = Path()
                                for (i, p) in points.enumerated() {
                                    let point = CGPoint(x: x(p.minute), y: y(p.slot.p50!))
                                    if i == 0 { median.move(to: point) } else { median.addLine(to: point) }
                                }
                                ctx.stroke(median, with: .color(Color.brandPrimary), lineWidth: 2)
                            }
                        }
                        .frame(height: 150)
                        .accessibilityLabel(textAlternative(usable))
                        // Where five times have no room, the quarter hours of the day give way.
                        ViewThatFits(in: .horizontal) {
                            clock([0, 360, 720, 1080, 1440])
                            clock([0, 720, 1440])
                        }
                        .foregroundStyle(Color.brandMutedFg)
                    }
                }
                Text("Time of day")
                    .font(.caption2.weight(.medium))
                    .foregroundStyle(Color.brandMutedFg)
                    .frame(maxWidth: .infinity)
                FlowLayout(spacing: 12) {
                    key("Median", Color.brandPrimary)
                    // As drawn: the middle half lies over the 5–95% band.
                    key("Middle 50%", Color.brandPrimary.opacity(0.37))
                    key("5–95% of readings", Color.brandPrimary.opacity(0.12))
                    if low != nil, high != nil { key("Target range", Color.brandSuccess.opacity(0.12)) }
                }
                Text("Every day in this window on one clock. Gaps are times with too few readings.")
                    .font(.caption2)
                    .foregroundStyle(Color.brandMutedFg)
                    .fixedSize(horizontal: false, vertical: true)
            }
        } else {
            Text(AGP_NOT_ENOUGH)
                .font(.footnote)
                .foregroundStyle(Color.brandMutedFg)
        }
    }

    private func clock(_ minutes: [Int]) -> some View {
        AgpClockAxis {
            ForEach(minutes, id: \.self) { minute in
                Text(agpClock(minute)).font(.caption2).monospacedDigit().fixedSize()
            }
        }
    }

    private func key(_ words: String, _ colour: Color) -> some View {
        HStack(spacing: 4) {
            RoundedRectangle(cornerRadius: 3).fill(colour).frame(width: 12, height: 12).accessibilityHidden(true)
            Text(words).font(.caption2).foregroundStyle(Color.brandMutedFg)
        }
    }
}

/// The clock under the plot: its labels share the width evenly, each centred on its own hour and
/// kept inside the edges. TWIN: Android `AgpClockAxis`.
private struct AgpClockAxis: Layout {
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let sizes = subviews.map { $0.sizeThatFits(.unspecified) }
        return CGSize(width: proposal.width ?? needed(sizes.map(\.width)), height: sizes.map(\.height).max() ?? 0)
    }

    /// The width at which no label touches the next: the first and last sit inside the edges.
    private func needed(_ widths: [CGFloat]) -> CGFloat {
        var step: CGFloat = 0
        for i in widths.indices.dropFirst() {
            let left = i == 1 ? widths[0] : widths[i - 1] / 2
            let right = i == widths.count - 1 ? widths[i] : widths[i] / 2
            step = max(step, left + right + 4)
        }
        return step * CGFloat(max(widths.count - 1, 1))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for (i, label) in subviews.enumerated() {
            let size = label.sizeThatFits(.unspecified)
            let centre = bounds.width * CGFloat(i) / CGFloat(max(subviews.count - 1, 1))
            let x = min(max(centre - size.width / 2, 0), max(bounds.width - size.width, 0))
            label.place(at: CGPoint(x: bounds.minX + x, y: bounds.minY), proposal: .unspecified)
        }
    }
}
