import SwiftUI

// Port of android ui/GlucoseAnalytics.kt — keep in lockstep (see ios/PORTING.md).

private let cVeryLow = composeColor(0xFFD32F2F)
private let cLow = composeColor(0xFFF57C00)
private let cTarget = composeColor(0xFF2E7D32)
private let cHigh = composeColor(0xFFFFB300)
private let cVeryHigh = composeColor(0xFFE65100)

/// The canonical glucose unit: what a card reads in when the account names no other. Twin of
/// Android/web `GLUCOSE_DISPLAY_UNIT`.
let GLUCOSE_DISPLAY_UNIT = "mmol/L"

/// Half-hour slots: fine enough to show a meal excursion, coarse enough that each still holds several
/// readings a day. The scope every glucose card reads. TWIN: Android `glucoseScope`.
func glucoseScope(_ memberId: String, _ window: MeasurementWindow) -> SummaryScope {
    summaryScope(memberId, "blood_glucose", nil, nil, window, agpSlots: SUMMARY_AGP_SLOTS)
}

private let glucoseBandNames = [
    "very_low": "Very low", "low": "Low", "in_range": "In range", "target": "In range", "high": "High", "very_high": "Very high",
]

struct GlucoseBandRow: Equatable {
    let label: String
    let percent: Double
}

/// The literal consensus table in `unit`, lowest first; empty when the summary sent no shares. It is
/// picked by its own unit, never converted from the other one. TWIN: web `ConsensusBands`, Android `glucoseBandRows`.
func glucoseBandRows(_ s: SeriesSummaryOut, _ unit: String) -> [GlucoseBandRow] {
    guard let table = s.consensus_distributions[unit], let shares = table.percentages, shares.count == table.bands.count else { return [] }
    var rows: [GlucoseBandRow] = []
    for (band, share) in zip(table.bands, shares) {
        let range: String
        switch (band.lo, band.hi) {
        case (nil, let hi?): range = "<\(fmtReadingValue(hi))"
        case (let lo?, nil): range = ">\(fmtReadingValue(lo))"
        case (let lo?, let hi?): range = fmtBand(lo, hi)
        case (nil, nil): return []
        }
        let key = band.key ?? ""
        rows.append(GlucoseBandRow(label: "\(glucoseBandNames[key] ?? key) (\(range))", percent: share))
    }
    return rows
}

/// "Personal target 4–8 mmol/L: 72% in target", or nil below five readings or without both edges.
/// TWIN: web GlucoseAnalyticsBody, Android `glucoseTargetLine`.
func glucoseTargetLine(_ s: SeriesSummaryOut, _ unit: String) -> String? {
    let band = drawableBand(s.resolved_range)
    guard s.analytics_tier == "full", let within = s.percentages?.within, let low = band.low, let high = band.high else { return nil }
    let name = s.resolved_range?.label ?? ""
    return "\(name.isEmpty ? "Target" : name) \(fmtBand(low, high)) \(unit): \(fmt(within, 0))% in target"
}

private func fmt(_ value: Double?, _ decimals: Int = 1) -> String {
    value.map { String(format: "%.\(decimals)f", $0) } ?? "—"
}

/// Time in range, GMI, CV and the daily pattern, all from the server's complete summary: it reads every
/// reading of the window, so a dense sensor trace is never thinned into a different answer. Without a
/// summary the card says so. `window` with `onWindow` puts the card's own range chips above the figures;
/// a page that has its own leaves them out. TWIN: web GlucoseAnalyticsBody / Android GlucoseAnalyticsCard.
struct GlucoseAnalyticsCard: View {
    /// Nil while the window is being read.
    let summaryState: SummaryState?
    /// The account's glucose unit (`accountGlucoseUnit`).
    let unit: String
    var window: TimeRangeSel? = nil
    var onWindow: ((TimeRangeSel) -> Void)? = nil
    var onRetry: (() -> Void)? = nil

    var body: some View {
        SectionCard("Glucose analytics") {
            if let window, let onWindow {
                TimeRangeChips(value: window, onChange: onWindow)
                if validMeasurementRange(window) { answer } else { MutedText("Choose valid measurement dates.") }
            } else {
                answer
            }
        }
    }

    @ViewBuilder
    private var answer: some View {
        switch summaryState {
        case nil: MutedText("Loading…")
        case .unavailable(let message)?:
            MutedText(message)
            if let onRetry { SummaryRetryButton(onRetry: onRetry) }
        case .unsupported(let message)?: MutedText(message)
        case .ready(let delivered)?:
            if let s = summaryForDisplay(delivered, unit) { content(s) } else { MutedText(SUMMARY_UNAVAILABLE) }
        }
    }

    @ViewBuilder
    private func content(_ s: SeriesSummaryOut) -> some View {
        let excluded = summaryExclusionNote(s)
        if s.n == 0 {
            MutedText(excluded == nil ? "No glucose readings in this range." : SUMMARY_UNAVAILABLE)
        }
        if let excluded { MutedText(excluded) }
        if s.n > 0 { figures(s).padding(.top, 12) }
    }

    private func figures(_ s: SeriesSummaryOut) -> some View {
        let sparse = s.analytics_tier != "full"
        let estimates = sparse ? nil : s.glucose_estimates
        let rows = sparse ? [] : glucoseBandRows(s, unit)
        let target = drawableBand(s.resolved_range)
        return VStack(alignment: .leading, spacing: 0) {
            if !rows.isEmpty { bands(s, rows).padding(.bottom, 14) }
            if let line = glucoseTargetLine(s, unit) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(line).font(.subheadline)
                    if let method = summaryMethodLabel(s.range_method) { MutedText(method) }
                }
                .padding(.bottom, 14)
            }

            VStack(spacing: 8) {
                HStack(spacing: 8) {
                    GlucoseStatTile(label: "Average", value: "\(fmt(s.mean)) \(unit)")
                    GlucoseStatTile(label: "Min", value: fmt(s.min))
                    GlucoseStatTile(label: "Max", value: fmt(s.max))
                }
                HStack(spacing: 8) {
                    if let gmi = estimates?.gmi_percent { GlucoseStatTile(label: "GMI (est. A1c)", value: "\(fmt(gmi))%") }
                    if let cv = estimates?.cv_population_percent { GlucoseStatTile(label: "CV (aim <36%)", value: "\(fmt(cv))%") }
                    GlucoseStatTile(label: "Readings", value: groupThousands(String(s.n)))
                }
            }
            if sparse { MutedText(SUMMARY_SPARSE).padding(.top, 6) }

            // The day overlay: the readable view of a dense sensor trace, and the one that shows the
            // daily pattern a chronological line hides.
            AgpChart(profile: s.profile, unit: unit, low: target.low, high: target.high)
                .padding(.top, 14)

            MedicalDisclaimer(
                (estimates == nil ? "" : "\(SUMMARY_ESTIMATE). ") + "Informational only, not medical advice or a diagnosis."
            )
        }
    }

    private func bands(_ s: SeriesSummaryOut, _ rows: [GlucoseBandRow]) -> some View {
        let colors = [cVeryLow, cLow, cTarget, cHigh, cVeryHigh]
        let total = max(rows.reduce(0) { $0 + $1.percent }, 1e-9)
        return VStack(alignment: .leading, spacing: 0) {
            // Stacked bar
            GeometryReader { geo in
                HStack(spacing: 0) {
                    ForEach(rows.indices, id: \.self) { i in
                        if rows[i].percent > 0 {
                            Rectangle()
                                .fill(colors[min(i, colors.count - 1)])
                                .frame(width: geo.size.width * rows[i].percent / total)
                        }
                    }
                }
            }
            .frame(height: 24)
            .clipShape(RoundedRectangle(cornerRadius: 6))
            .accessibilityHidden(true) // per-band percentages read out in the legend below

            MutedText([SUMMARY_CONSENSUS_BANDS, summaryMethodLabel(s.consensus_distributions[unit]?.range_method)]
                .compactMap { $0 }.joined(separator: " · "))
                .padding(.top, 6)

            // Legend
            VStack(spacing: 0) {
                ForEach(rows.indices, id: \.self) { i in
                    HStack {
                        RoundedRectangle(cornerRadius: 3)
                            .fill(colors[min(i, colors.count - 1)])
                            .frame(width: 12, height: 12)
                        Text(rows[i].label)
                            .font(.subheadline)
                            .padding(.leading, 8)
                        Spacer()
                        Text("\(fmt(rows[i].percent))%")
                            .font(.subheadline.weight(.semibold))
                    }
                    .padding(.vertical, 2)
                }
            }
            .padding(.top, 10)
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
