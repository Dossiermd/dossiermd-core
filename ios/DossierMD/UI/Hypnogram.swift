import SwiftUI

// Port of android ui/Hypnogram.kt — keep in lockstep (see ios/PORTING.md).

// Top→bottom order in the per-stage totals row, Deep first and Awake last,
// rather than the physiological Awake→REM→Light→Deep guess.
private let LANES = ["Deep", "Light", "REM", "Awake"]

private let LANE_TONE: [String: Tone] = [
    "Deep": .PLUM,
    "Light": .TEAL,
    "REM": .STEEL,
    "Awake": .MUTED,
]

/// Relative bar height per stage, as a fraction of the plot height — decorative "shape of the
/// night" depth, NOT a time-based encoding (the per-stage totals row is what carries the real
/// minutes/percentages). Deep draws tallest, Awake barely a nub
private let LANE_HEIGHT_FRACTION: [String: CGFloat] = [
    "Deep": 1.00,
    "Light": 0.62,
    "REM": 0.30,
    "Awake": 0.14,
]

/// Awake is the light surface TINT (near the card background), never the darker foreground
/// tone a big filled block would otherwise read as heavy as Deep.
private func laneFill(_ lane: String) -> Color {
    let tone = LANE_TONE[lane] ?? .MUTED
    return lane == "Awake" ? toneTint(tone) : toneColor(tone)
}

private func laneOf(_ stage: String) -> String? {
    let s = stage.lowercased()
    if s.contains("deep") { return "Deep" }
    if s.contains("rem") { return "REM" }
    if s.contains("light") { return "Light" }
    if s.contains("awake") || s.contains("out_of_bed") || s == "wake" { return "Awake" }
    return nil
}

/// One coloured stage segment (start/end epoch ms, its lane) — the pure parse the chart draws
/// from, extracted so the per-stage totals can be pinned in a unit test without SwiftUI.
struct HypnogramSeg {
    let lane: String
    let t0: Int64
    let t1: Int64
}

func hypnogramSegments(_ stages: [SleepStage]) -> [HypnogramSeg] {
    stages
        .compactMap { st -> HypnogramSeg? in
            guard let lane = laneOf(st.stage),
                  let t0 = parseInstantMillis(st.start),
                  let t1 = parseInstantMillis(st.end),
                  t1 > t0 else { return nil }
            return HypnogramSeg(lane: lane, t0: t0, t1: t1)
        }
        .sorted { $0.t0 < $1.t0 }
}

/// One row of the per-stage totals table: the lane, its formatted duration ("4h 42m", never raw
/// minutes) and its rounded share of the night, in table order Deep/Light/REM/Awake.
/// Pure so the worked night in `TwinLogicTests.swift` `testHypnogramLaneTotalsMatchWebTwin`
/// (same input as web `Hypnogram.test.tsx` / Android `TwinLogicTest.kt`) can pin it without
/// SwiftUI. TWIN: web `Hypnogram.tsx` (rendered totals) / Android `Hypnogram.kt`.
struct HypnogramLaneTotal {
    let lane: String
    let durationLabel: String
    let percentLabel: String
}

func hypnogramLaneTotals(_ stages: [SleepStage]) -> [HypnogramLaneTotal] {
    let segs = hypnogramSegments(stages)
    guard segs.count >= 2 else { return [] }
    var totals: [String: Int64] = [:]
    for s in segs { totals[s.lane, default: 0] += s.t1 - s.t0 }
    let totalMin = max(Double(totals.values.reduce(0, +)) / 60000.0, 1.0)
    return LANES.filter { totals[$0] != nil }.map { l in
        let m = Double(totals[l] ?? 0) / 60000.0
        return HypnogramLaneTotal(
            lane: l,
            durationLabel: fmtDuration(m),
            percentLabel: "\(Int((m / totalMin * 100).rounded()))%"
        )
    }
}

/// Hypnogram — sleep stages across the night as coloured stage BLOCKS (a bar per segment,
/// height tiered by stage depth) with per-stage totals below. Renders nothing without stage
/// data. Twin of web `components/Hypnogram.tsx` / Android `ui/Hypnogram.kt`.
struct Hypnogram: View {
    let stages: [SleepStage]

    var body: some View {
        let segs = hypnogramSegments(stages)

        if segs.count >= 2 {
            let t0 = segs.first!.t0
            let t1 = segs.last!.t1
            let span = max(t1 - t0, 1)

            VStack(alignment: .leading, spacing: 4) {
                Canvas { ctx, size in
                    let topPad: CGFloat = 4
                    let botPad: CGFloat = 4
                    let plotH = size.height - topPad - botPad
                    let baseline = size.height - botPad
                    let gapPx: CGFloat = 3
                    func px(_ t: Int64) -> CGFloat { CGFloat(t - t0) / CGFloat(span) * size.width }
                    for s in segs {
                        let x0 = px(s.t0)
                        let x1 = px(s.t1)
                        let gap = x1 - x0 > gapPx * 2 ? gapPx / 2 : 0
                        let h = (LANE_HEIGHT_FRACTION[s.lane] ?? 0) * plotH
                        let rect = CGRect(x: x0 + gap, y: baseline - h, width: max(x1 - x0 - gap * 2, 1), height: h)
                        let path = Path(roundedRect: rect, cornerRadius: 3)
                        ctx.fill(path, with: .color(laneFill(s.lane)))
                    }
                }
                .frame(height: 96)
                .accessibilityLabel(
                    "Sleep stages hypnogram, \(hypnogramClock(t0)) to \(hypnogramClock(t1)); " +
                        "per-stage totals below"
                )

                // The stage table, which is what is actually read off the chart above it — same
                // pure `hypnogramLaneTotals` the twin test pins.
                VStack(alignment: .leading, spacing: 7) {
                    ForEach(hypnogramLaneTotals(stages), id: \.lane) { row in
                        HStack(spacing: 9) {
                            Circle().fill(laneFill(row.lane)).frame(width: 10, height: 10)
                            Text(row.lane).font(.subheadline.weight(.medium))
                            Spacer()
                            Text(row.durationLabel)
                                .font(.caption)
                                .foregroundStyle(Color.brandMutedFg)
                                .monospacedDigit()
                            Text(row.percentLabel)
                                .font(.caption)
                                .foregroundStyle(Color.brandMutedFg)
                                .monospacedDigit()
                                .frame(width: 38, alignment: .trailing)
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.top, 4)
        }
    }
}

/// Clock time of an instant for the chart's accessible start/end description, in the account's
/// timezone and 12/24h preference (`displayZone`/`fmtTime` — the app-wide date/time convention).
private func hypnogramClock(_ millis: Int64) -> String {
    var c = Calendar(identifier: .gregorian)
    c.timeZone = displayZone()
    let comps = c.dateComponents([.hour, .minute], from: Date(timeIntervalSince1970: Double(millis) / 1000.0))
    return fmtTime(String(format: "%02d:%02d", comps.hour ?? 0, comps.minute ?? 0))
}

/// Kotlin `Instant.parse(...).toEpochMilli()` parity — ISO instant (with or without
/// fractional seconds) → epoch ms, nil on failure.
private func parseInstantMillis(_ iso: String) -> Int64? {
    let withFrac = ISO8601DateFormatter()
    withFrac.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let d = withFrac.date(from: iso) { return Int64((d.timeIntervalSince1970 * 1000).rounded()) }
    let plain = ISO8601DateFormatter()
    plain.formatOptions = [.withInternetDateTime]
    if let d = plain.date(from: iso) { return Int64((d.timeIntervalSince1970 * 1000).rounded()) }
    return nil
}
