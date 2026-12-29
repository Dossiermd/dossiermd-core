import SwiftUI

// Port of android ui/GrowthScreen.kt.
//
// ===========================================================================
// Pediatric growth-chart reference data + percentile math.
//
// TWIN: this ports web/src/lib/growth.ts byte-for-byte — a curated subset of the WHO (0–5y)
// and CDC (2–20y BMI) standards (P3/P50/P97 bands by age) plus the interpolation/percentile
// math, plotted CLIENT-SIDE against the child's existing measurements. Change both files
// together. For tracking + visualisation, NOT a clinical growth assessment.
// ===========================================================================

private struct GrowthBand {
    let m: Double
    let p3: Double
    let p50: Double
    let p97: Double

    init(_ m: Double, _ p3: Double, _ p50: Double, _ p97: Double) {
        self.m = m
        self.p3 = p3
        self.p50 = p50
        self.p97 = p97
    }
}

private struct GrowthChartDef {
    let metric: String // "weight" | "height" | "head" | "bmi"
    let label: String
    let unit: String
    let source: String // "weight" | "height" | "head_circumference" | "bmi"
    let minMonths: Double
    let maxMonths: Double
    let bands: [String: [GrowthBand]] // "male" / "female"

    init(
        _ metric: String,
        _ label: String,
        _ unit: String,
        _ source: String,
        _ minMonths: Double,
        _ maxMonths: Double,
        _ bands: [String: [GrowthBand]]
    ) {
        self.metric = metric
        self.label = label
        self.unit = unit
        self.source = source
        self.minMonths = minMonths
        self.maxMonths = maxMonths
        self.bands = bands
    }
}

// WHO weight-for-age (kg)
private let WHO_WEIGHT_M = [
    GrowthBand(0.0, 2.5, 3.3, 4.4), GrowthBand(1.0, 3.4, 4.5, 5.8), GrowthBand(2.0, 4.4, 5.6, 7.1),
    GrowthBand(3.0, 5.1, 6.4, 8.0), GrowthBand(6.0, 6.4, 7.9, 9.8), GrowthBand(9.0, 7.1, 8.9, 11.0),
    GrowthBand(12.0, 7.7, 9.6, 11.8), GrowthBand(18.0, 8.8, 10.9, 13.5), GrowthBand(24.0, 9.7, 12.2, 15.3),
    GrowthBand(36.0, 11.3, 14.3, 18.3), GrowthBand(48.0, 12.7, 16.3, 21.2), GrowthBand(60.0, 14.1, 18.3, 24.2),
]
private let WHO_WEIGHT_F = [
    GrowthBand(0.0, 2.4, 3.2, 4.2), GrowthBand(1.0, 3.2, 4.2, 5.5), GrowthBand(2.0, 4.0, 5.1, 6.6),
    GrowthBand(3.0, 4.6, 5.8, 7.5), GrowthBand(6.0, 5.7, 7.3, 9.3), GrowthBand(9.0, 6.5, 8.2, 10.5),
    GrowthBand(12.0, 7.0, 8.9, 11.5), GrowthBand(18.0, 8.1, 10.2, 13.2), GrowthBand(24.0, 9.0, 11.5, 14.8),
    GrowthBand(36.0, 10.8, 13.9, 18.1), GrowthBand(48.0, 12.3, 15.9, 21.5), GrowthBand(60.0, 13.7, 18.0, 24.9),
]
// WHO length/height-for-age (cm)
private let WHO_HEIGHT_M = [
    GrowthBand(0.0, 46.3, 49.9, 53.4), GrowthBand(1.0, 51.1, 54.7, 58.4), GrowthBand(2.0, 54.7, 58.4, 62.2),
    GrowthBand(3.0, 57.6, 61.4, 65.3), GrowthBand(6.0, 63.3, 67.6, 71.9), GrowthBand(9.0, 67.5, 72.0, 76.5),
    GrowthBand(12.0, 71.0, 75.7, 80.5), GrowthBand(18.0, 76.9, 82.3, 87.7), GrowthBand(24.0, 81.7, 87.8, 93.9),
    GrowthBand(36.0, 88.7, 96.1, 103.5), GrowthBand(48.0, 94.9, 103.3, 111.7), GrowthBand(60.0, 100.7, 110.0, 119.2),
]
private let WHO_HEIGHT_F = [
    GrowthBand(0.0, 45.6, 49.1, 52.7), GrowthBand(1.0, 50.0, 53.7, 57.4), GrowthBand(2.0, 53.2, 57.1, 61.1),
    GrowthBand(3.0, 55.8, 59.8, 63.9), GrowthBand(6.0, 61.2, 65.7, 70.3), GrowthBand(9.0, 65.3, 70.1, 75.0),
    GrowthBand(12.0, 68.9, 74.0, 79.2), GrowthBand(18.0, 74.9, 80.7, 86.5), GrowthBand(24.0, 80.0, 86.4, 92.9),
    GrowthBand(36.0, 87.4, 95.1, 102.7), GrowthBand(48.0, 94.1, 102.7, 111.3), GrowthBand(60.0, 99.9, 109.4, 118.9),
]
// WHO head-circumference-for-age (cm)
private let WHO_HEAD_M = [
    GrowthBand(0.0, 32.1, 34.5, 36.9), GrowthBand(1.0, 35.1, 37.3, 39.5), GrowthBand(2.0, 36.9, 39.1, 41.3),
    GrowthBand(3.0, 38.3, 40.5, 42.7), GrowthBand(6.0, 41.5, 43.3, 45.2), GrowthBand(9.0, 43.5, 45.2, 46.9),
    GrowthBand(12.0, 44.8, 46.1, 47.5), GrowthBand(18.0, 45.8, 47.4, 48.6), GrowthBand(24.0, 46.6, 48.3, 49.5),
    GrowthBand(36.0, 47.6, 49.5, 50.8), GrowthBand(48.0, 48.3, 50.2, 51.6), GrowthBand(60.0, 48.8, 50.7, 52.2),
]
private let WHO_HEAD_F = [
    GrowthBand(0.0, 31.7, 33.9, 36.1), GrowthBand(1.0, 34.3, 36.5, 38.4), GrowthBand(2.0, 36.0, 38.3, 40.2),
    GrowthBand(3.0, 37.4, 39.5, 41.7), GrowthBand(6.0, 40.3, 42.2, 44.0), GrowthBand(9.0, 42.3, 44.0, 45.8),
    GrowthBand(12.0, 43.5, 44.9, 46.3), GrowthBand(18.0, 44.6, 46.2, 47.7), GrowthBand(24.0, 45.5, 47.2, 48.7),
    GrowthBand(36.0, 46.5, 48.3, 49.9), GrowthBand(48.0, 47.2, 49.1, 50.7), GrowthBand(60.0, 47.7, 49.6, 51.3),
]
// CDC BMI-for-age (kg/m²)
private let CDC_BMI_M = [
    GrowthBand(24.0, 14.7, 16.6, 18.4), GrowthBand(48.0, 13.9, 15.8, 17.6), GrowthBand(72.0, 13.7, 15.5, 18.0),
    GrowthBand(96.0, 13.8, 16.0, 20.0), GrowthBand(120.0, 14.2, 16.8, 22.6), GrowthBand(144.0, 14.9, 17.9, 25.0),
    GrowthBand(168.0, 15.7, 19.2, 27.6), GrowthBand(192.0, 16.8, 20.5, 29.5), GrowthBand(216.0, 17.7, 21.5, 30.9),
    GrowthBand(240.0, 18.4, 22.4, 31.9),
]
private let CDC_BMI_F = [
    GrowthBand(24.0, 14.4, 16.4, 18.3), GrowthBand(48.0, 13.6, 15.5, 18.0), GrowthBand(72.0, 13.5, 15.3, 18.8),
    GrowthBand(96.0, 13.7, 15.9, 21.0), GrowthBand(120.0, 14.2, 16.9, 23.3), GrowthBand(144.0, 15.0, 18.0, 25.2),
    GrowthBand(168.0, 15.9, 19.0, 27.0), GrowthBand(192.0, 16.8, 19.9, 28.9), GrowthBand(216.0, 17.5, 20.6, 30.3),
    GrowthBand(240.0, 18.0, 21.0, 31.5),
]

private let GROWTH_CHARTS = [
    GrowthChartDef("weight", "Weight-for-age", "kg", "weight", 0.0, 60.0, ["male": WHO_WEIGHT_M, "female": WHO_WEIGHT_F]),
    GrowthChartDef("height", "Length/height-for-age", "cm", "height", 0.0, 60.0, ["male": WHO_HEIGHT_M, "female": WHO_HEIGHT_F]),
    GrowthChartDef("head", "Head circumference-for-age", "cm", "head_circumference", 0.0, 60.0, ["male": WHO_HEAD_M, "female": WHO_HEAD_F]),
    GrowthChartDef("bmi", "BMI-for-age", "kg/m²", "bmi", 24.0, 240.0, ["male": CDC_BMI_M, "female": CDC_BMI_F]),
]

/// Months between a DOB and a later date (both ISO), as a month difference plus a SIGNED day
/// fraction — e.g. 2024-03-20 → 2024-05-10 is 2 + (10-20)/30 = 1.667 months (true age 51 days).
///
/// Do NOT reintroduce a `if t.dayOfMonth < b.dayOfMonth { m -= 1 }` line above the fraction: that
/// removes the partial month TWICE, and the resulting ~1-month age error moves an infant's
/// percentile by tens of points where the WHO curves are steepest. A p50 5.24 kg boy at 1.68
/// months was reported as ~94th. Twin of Android/web `monthsBetween`.
func monthsBetween(_ birthIso: String, _ atIso: String) -> Double {
    guard let b = LocalDate.parse(birthIso), let t = LocalDate.parse(atIso) else { return 0.0 }
    let m = (t.year - b.year) * 12 + (t.month - b.month)
    return max(0.0, Double(m) + Double(t.dayOfMonth - b.dayOfMonth) / 30.0)
}

private func lerp(_ a: Double, _ b: Double, _ t: Double) -> Double { a + (b - a) * t }

/// Java `Math.round` parity (half-up, incl. negatives) — matches the Kotlin/web twins.
private func mathRound(_ v: Double) -> Double { (v + 0.5).rounded(.down) }

/// Interpolate a band {p3,p50,p97} at an arbitrary age (months), clamped to the table range.
private func bandAt(_ bands: [GrowthBand], _ months: Double) -> GrowthBand {
    if months <= bands.first!.m { return bands.first! }
    if months >= bands.last!.m { return bands.last! }
    for i in 1..<bands.count {
        if months <= bands[i].m {
            let lo = bands[i - 1]
            let hi = bands[i]
            let t = (months - lo.m) / (hi.m - lo.m)
            return GrowthBand(months, lerp(lo.p3, hi.p3, t), lerp(lo.p50, hi.p50, t), lerp(lo.p97, hi.p97, t))
        }
    }
    return bands.last!
}

/// A rough percentile (0–100) for `value` at `months`; nil if age is outside the chart range.
private func estimatePercentile(_ chart: GrowthChartDef, _ sex: String, _ months: Double, _ value: Double) -> Int? {
    if months < chart.minMonths || months > chart.maxMonths { return nil }
    guard let bands = chart.bands[sex] else { return nil }
    let b = bandAt(bands, months)
    if value <= b.p3 { return max(1, Int(mathRound((value / b.p3) * 3))) }
    if value >= b.p97 { return min(99, 97 + Int(mathRound(((value - b.p97) / b.p97) * 3))) }
    if value < b.p50 { return Int(mathRound(lerp(3.0, 50.0, (value - b.p3) / (b.p50 - b.p3)))) }
    return Int(mathRound(lerp(50.0, 97.0, (value - b.p50) / (b.p97 - b.p50))))
}

func percentileLabel(_ p: Int?) -> String {
    guard let p else { return "—" }
    let suffix: String
    if p % 10 == 1 && p % 100 != 11 {
        suffix = "st"
    } else if p % 10 == 2 && p % 100 != 12 {
        suffix = "nd"
    } else if p % 10 == 3 && p % 100 != 13 {
        suffix = "rd"
    } else {
        suffix = "th"
    }
    return "\(p)\(suffix) percentile"
}

private struct GrowthPt {
    let months: Double
    let value: Double
}

private func toPoints(
    _ measurements: [MeasurementOut],
    _ metric: String,
    _ birthDate: String,
    _ toUnit: String?
) -> [GrowthPt] {
    measurements
        .filter { $0.metric_type == metric && !$0.measured_at.isEmpty }
        .compactMap { row -> GrowthPt? in
            guard let value = measurementForDisplay(row,toUnit ?? metricDefinition(metric)?.canonical_unit)?.value else { return nil }
            return GrowthPt(
                months: monthsBetween(birthDate,dateOf(row.measured_at)),
                value: value
            )
        }
        .sorted { $0.months < $1.months }
}

private func bmiPoints(_ measurements: [MeasurementOut], _ birthDate: String) -> [GrowthPt] {
    let direct = toPoints(measurements, "bmi", birthDate, nil)
    if !direct.isEmpty { return direct }
    // Derive from same-day weight (kg) + height (cm).
    var order: [String] = []
    var byDay: [String: (Double?, Double?)] = [:]
    for m in measurements.sorted(by: { measuredMillis($0.measured_at) < measuredMillis($1.measured_at) }) {
        if m.measured_at.isEmpty { continue }
        let day = dateOf(m.measured_at)
        let e = byDay[day] ?? (nil, nil)
        if byDay[day] == nil { order.append(day) }
        switch m.metric_type {
        case "weight": byDay[day] = (measurementForDisplay(m,"kg")?.value, e.1)
        case "height": byDay[day] = (e.0, measurementForDisplay(m,"cm")?.value)
        default: byDay[day] = e
        }
    }
    return order
        .compactMap { day -> GrowthPt? in
            guard let wh = byDay[day], let w = wh.0, let h = wh.1, h > 0 else { return nil }
            return GrowthPt(months: monthsBetween(birthDate, day), value: w / pow(h / 100.0, 2.0))
        }
        .sorted { $0.months < $1.months }
}

// ===========================================================================
// Screen
// ===========================================================================

struct GrowthScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var preselectMemberId: String? = nil

    @ObservedObject private var activePerson = ActivePerson.shared

    @State private var membersState: LoadState<[MemberDto]> = .loading
    @State private var measState: LoadState<ObservedRead<[MeasurementOut]>> = .loading
    @State private var membersRetry = 0
    @State private var measRetry = 0
    // Growth standards are sex-specific; default to the member's sex, overridable —
    // reset per member (Kotlin `remember(memberId)`).
    @State private var sexOverride: String? = nil

    var body: some View {
        let fid = session.activeFamilyId
        let members = membersState.value ?? []

        // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
        let memberId = preselectMemberId ?? activePerson.memberId ?? session.selfMemberId
            ?? members.first?.id
        let member = members.first { $0.id == memberId }

        let memberSex = member?.sex == "male" ? "male" : "female"
        let activeSex = sexOverride ?? memberSex

        ScreenColumn("Growth charts") {
            MutedText("Plot weight, length/height, head circumference and BMI against WHO/CDC percentiles.")

            // Without the person, their birth date and sex are unknown, not missing.
            if memberId == nil || membersState.value == nil {
                ListState(state: membersState, empty: "Add a person to start tracking.",
                          onRetry: { membersRetry += 1 }) { _ in CenteredLoader() }
            } else {
                let dob = member?.birth_date
                let readings = measState.value.map { growthReadings(dob, $0.value) }
                let onlyRecent = measState.value?.observation.failure != nil
                let adultOnly = pastGrowthCurves(dob, member?.is_deceased == true ? member?.deceased_on : nil, readings)
                if !adultOnly {
                    MutedText("Reference")
                    ChipRow(
                        options: [("female", "Girls"), ("male", "Boys")],
                        selected: activeSex,
                        onSelect: { sexOverride = $0 }
                    )
                }

                if dob == nil || dob!.isEmpty {
                    AmberNote(
                        "Add this person's date of birth (on their profile) to plot growth — the " +
                            "charts are by age, so an exact birth date is needed."
                    )
                } else if measState.error != nil {
                    SectionCard {
                        SectionReadError(message: "This person's growth readings could not be loaded, so the chart is not drawn.") {
                            measRetry += 1
                        }
                    }
                } else if adultOnly {
                    MutedText(
                        onlyRecent ? "Growth curves stop at age 20. \(ONLY_RECENT_READINGS)" :
                        "Growth curves stop at age 20, and there are no readings from before then to plot. " +
                            "Later readings are in Measurements."
                    )
                } else if let readings {
                    if onlyRecent { MutedText(ONLY_RECENT_READINGS) }
                    ForEach(GROWTH_CHARTS, id: \.metric) { chart in
                        GrowthChartCard(
                            chart: chart,
                            sex: activeSex,
                            birthDate: dob!,
                            measurements: readings,
                            onlyRecent: onlyRecent
                        )
                    }

                    MutedText(
                        "Percentiles are an approximate visualisation from a curated subset of the " +
                            "WHO (0–5y) and CDC (BMI 2–20y) growth standards — for tracking, not a " +
                            "clinical growth assessment. Discuss any concern about growth with your " +
                            "paediatrician."
                    )
                } else {
                    CenteredLoader()
                }
            }
        }
        .loadTask(id: "\(fid)|\(membersRetry)", into: $membersState) {
            try await repo.api.members(fid)
        }
        // Growth charts plot the WHOLE history (birth → now) against percentiles, so this needs
        // an explicit far-past start — the server otherwise defaults to just the last 90 days.
        .loadTask(id: ("\(fid)|\(memberId ?? "")|growth|\(measRetry)") + "|\(displayZone().identifier)", into: $measState) {
            guard let memberId else { return ObservedRead(value: [], observation: ReadObservation()) }
            let api = repo.api
            // Every reading: thinning can drop the weight that a height of the same day needs for BMI.
            // One read per metric, because a sensor's history can pass the size a single read may have.
            let start = measurementFetchBounds(TimeRangeSel(preset: "all")).start
            return try await withReadObservation {
                async let weight = api.measurements(fid, memberId: memberId, metricType: "weight", start: start)
                async let height = api.measurements(fid, memberId: memberId, metricType: "height", start: start)
                async let head = api.measurements(fid, memberId: memberId, metricType: "head_circumference", start: start)
                async let bmi = api.measurements(fid, memberId: memberId, metricType: "bmi", start: start)
                return try await weight + height + head + bmi
            }
        }
        .onChange(of: memberId) { _, _ in sexOverride = nil }
    }
}

/// TWIN: Android GrowthScreen.kt / web GrowthPage source-specific newest-original gate.
func growthLatestUsable(_ metric: String, _ source: String, _ measurements: [MeasurementOut]) -> Bool {
    let sources = metric == "bmi"
        ? (measurements.contains(where: { $0.metric_type == "bmi" }) ? ["bmi"] : ["weight", "height"])
        : [source]
    return sources.allSatisfy { type in latestMeasurementForComputation(measurements.filter { $0.metric_type == type }) != nil }
}

/// The readings `chart` can plot: those from the ages its curves cover.
private func growthPoints(_ chart: GrowthChartDef, _ birthDate: String, _ measurements: [MeasurementOut]) -> [GrowthPt] {
    let raw = chart.metric == "bmi"
        ? bmiPoints(measurements, birthDate)
        : toPoints(measurements, chart.source, birthDate, chart.unit == "kg" ? "kg" : "cm")
    return raw.filter { $0.months >= chart.minMonths && $0.months <= chart.maxMonths }
}

/// The readings the curves can use: from before age 20, and for BMI from age 2, so that a BMI logged
/// outside those ages does not stand in for the ones that weights and heights give.
/// TWIN: Android / web GrowthPage `growthReadings`.
func growthReadings(_ birthDate: String?, _ measurements: [MeasurementOut]) -> [MeasurementOut] {
    guard let birthDate, let year = Int(birthDate.prefix(4)) else { return [] }
    let two = "\(year + 2)\(birthDate.dropFirst(4))"
    let twenty = "\(year + 20)\(birthDate.dropFirst(4))"
    return measurements.filter {
        let day = String($0.measured_at.prefix(10))
        return day <= twenty && ($0.metric_type != "bmi" || day >= two)
    }
}

/// Every curve ends at 20, so an adult with nothing from before then to plot would get empty
/// charts. A reading from before then whose unit needs review keeps them: its chart says so.
/// Someone who died on an unknown day counts as an adult 20 years after their birth. False until
/// the readings (`measurements`, those of `growthReadings`) have loaded.
/// TWIN: Android / web GrowthPage `pastGrowthCurves`.
func pastGrowthCurves(_ birthDate: String?, _ deceasedOn: String?, _ measurements: [MeasurementOut]?) -> Bool {
    guard let birthDate, let measurements,
          monthsBetween(birthDate, String((deceasedOn ?? LocalDate.now().description).prefix(10))) >= 240 else { return false }
    return GROWTH_CHARTS.allSatisfy { growthPoints($0, birthDate, measurements).isEmpty } &&
        measurements.allSatisfy { measurementForComputation($0) != nil }
}

private struct GrowthChartCard: View {
    let chart: GrowthChartDef
    let sex: String
    let birthDate: String
    let measurements: [MeasurementOut]
    let onlyRecent: Bool

    var body: some View {
        let points = growthPoints(chart, birthDate, measurements)
        let relevant=measurements.filter { chart.metric == "bmi" ? ["bmi","weight","height"].contains($0.metric_type) : $0.metric_type == chart.source }
        let latestUsable=growthLatestUsable(chart.metric,chart.source,measurements)
        let latest = latestUsable ? points.last : nil
        let pct = latest.flatMap { estimatePercentile(chart, sex, $0.months, $0.value) }

        SectionCard {
            if let note=measurementExclusionNote(relevant) { MutedText(note) }
            if !relevant.isEmpty && !latestUsable { MutedText("Latest growth reading unavailable — Unit needs review") }
            HStack(alignment: .firstTextBaseline) {
                Text(chart.label)
                    .font(.headline)
                    .fontWeight(.semibold)
                Spacer(minLength: 0)
                if let latest {
                    MutedText(
                        String(format: "%.1f %@ · %@", latest.value, chart.unit, percentileLabel(pct))
                    )
                }
            }
            if points.isEmpty && !relevant.isEmpty {
                MutedText("Growth chart unavailable — retained readings need review.")
            } else if points.isEmpty {
                MutedText("No \(chart.metric == "bmi" ? chart.label : chart.label.lowercased()) readings \(onlyRecent ? "saved on this device." : "in range yet.")")
            } else {
                GrowthCanvas(chart: chart, sex: sex, points: points)
            }
        }
    }
}

private struct GrowthCanvas: View {
    let chart: GrowthChartDef
    let sex: String
    let points: [GrowthPt]

    var body: some View {
        if let bands = chart.bands[sex], let latest = points.last {
            let pct = estimatePercentile(chart, sex, latest.months, latest.value)
            let desc = "\(chart.label) for \(sex). Latest " +
                "\(String(format: "%.1f", latest.value)) \(chart.unit), " +
                "around the \(percentileLabel(pct))."

            Canvas { context, size in
                draw(&context, size: size, bands: bands)
            }
            .frame(height: 180)
            .frame(maxWidth: .infinity)
            .padding(.top, 6)
            .accessibilityLabel(desc)
        }
    }

    // The draw math is a verbatim port of the Compose Canvas block.
    private func draw(_ context: inout GraphicsContext, size: CGSize, bands: [GrowthBand]) {
        let axisColor = Color.brandMutedFg
        let bandColor = Color.brandMutedFg.opacity(0.45)
        let medianColor = Color.brandMutedFg.opacity(0.75)
        let lineColor = Color.brandPrimary
        let gridColor = Color.brandBorder

        let w = size.width
        let h = size.height
        let leftPad: CGFloat = 40
        let bottomPad: CGFloat = 26
        let topPad: CGFloat = 6
        let rightPad: CGFloat = 6
        let plotW = max(w - leftPad - rightPad, 1)
        let plotH = max(h - topPad - bottomPad, 1)

        let xMin = chart.minMonths
        let maxAgePts = points.map { $0.months }.max()!
        let xMax = min(
            chart.maxMonths,
            max(bands.count > 2 ? bands[2].m : 12.0, (maxAgePts + 2).rounded(.up))
        )
        let inRange = bands.filter { $0.m >= xMin && $0.m <= xMax }
        let ys = inRange.flatMap { [$0.p3, $0.p97] } + points.map { $0.value }
        let yMin = ys.min()! * 0.96
        let yMax = ys.max()! * 1.04

        func xOf(_ m: Double) -> CGFloat {
            let span = (xMax - xMin) != 0.0 ? (xMax - xMin) : 1.0
            return leftPad + CGFloat((m - xMin) / span) * plotW
        }
        func yOf(_ v: Double) -> CGFloat {
            let span = (yMax - yMin) != 0.0 ? (yMax - yMin) : 1.0
            return topPad + (1 - CGFloat((v - yMin) / span)) * plotH
        }

        func bandPath(_ key: (GrowthBand) -> Double) -> Path {
            var p = Path()
            for (i, b) in inRange.enumerated() {
                let point = CGPoint(x: xOf(b.m), y: yOf(key(b)))
                if i == 0 { p.move(to: point) } else { p.addLine(to: point) }
            }
            return p
        }
        context.stroke(bandPath { $0.p97 }, with: .color(bandColor), lineWidth: 2)
        context.stroke(bandPath { $0.p50 }, with: .color(medianColor), lineWidth: 2)
        context.stroke(bandPath { $0.p3 }, with: .color(bandColor), lineWidth: 2)

        var childPath = Path()
        for (i, p) in points.enumerated() {
            let point = CGPoint(x: xOf(p.months), y: yOf(p.value))
            if i == 0 { childPath.move(to: point) } else { childPath.addLine(to: point) }
        }
        context.stroke(childPath, with: .color(lineColor), lineWidth: 3)
        for p in points {
            let c = CGPoint(x: xOf(p.months), y: yOf(p.value))
            context.fill(
                Path(ellipseIn: CGRect(x: c.x - 3.5, y: c.y - 3.5, width: 7, height: 7)),
                with: .color(lineColor)
            )
        }

        // Axes.
        let plotBottom = topPad + plotH
        var xAxis = Path()
        xAxis.move(to: CGPoint(x: leftPad, y: plotBottom))
        xAxis.addLine(to: CGPoint(x: w - rightPad, y: plotBottom))
        context.stroke(xAxis, with: .color(gridColor), lineWidth: 1)
        var yAxis = Path()
        yAxis.move(to: CGPoint(x: leftPad, y: topPad))
        yAxis.addLine(to: CGPoint(x: leftPad, y: plotBottom))
        context.stroke(yAxis, with: .color(gridColor), lineWidth: 1)

        let labelFont = Font.system(size: 10)
        let titleFont = Font.system(size: 10, weight: .semibold)

        // Y value ticks.
        for v in [yMax, (yMin + yMax) / 2, yMin] {
            let y = yOf(v)
            let s = (chart.metric == "bmi" || chart.unit == "kg")
                ? String(format: "%.1f", v)
                : String(format: "%.0f", v)
            context.draw(
                Text(s).font(labelFont).foregroundStyle(axisColor),
                at: CGPoint(x: leftPad - 4, y: y),
                anchor: .trailing
            )
        }
        // X age ticks.
        func ageLabel(_ m: Double) -> String {
            m >= 24 ? "\(Int(mathRound(m / 12)))y" : "\(Int(mathRound(m)))m"
        }
        for (i, m) in [xMin, (xMin + xMax) / 2, xMax].enumerated() {
            let anchor: UnitPoint = i == 0 ? .topLeading : (i == 2 ? .topTrailing : .top)
            context.draw(
                Text(ageLabel(m)).font(labelFont).foregroundStyle(axisColor),
                at: CGPoint(x: xOf(m), y: plotBottom + 2),
                anchor: anchor
            )
        }
        // Axis titles: X centred ("Age"), Y rotated (unit).
        context.draw(
            Text("Age").font(titleFont).foregroundStyle(axisColor),
            at: CGPoint(x: leftPad + plotW / 2, y: h),
            anchor: .bottom
        )
        var yctx = context
        yctx.translateBy(x: 10, y: topPad + plotH / 2)
        yctx.rotate(by: .degrees(-90))
        yctx.draw(
            Text(chart.unit).font(titleFont).foregroundStyle(axisColor),
            at: .zero,
            anchor: .center
        )
    }
}

private struct AmberNote: View {
    let text: String

    init(_ text: String) {
        self.text = text
    }

    var body: some View {
        Text(text)
            .font(.footnote)
            .foregroundStyle(composeColor(0xFFB45309))
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(RoundedRectangle(cornerRadius: 8).fill(composeColor(0xFFFFFBEB)))
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .stroke(composeColor(0xFFFCD34D).opacity(0.6), lineWidth: 1)
            )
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
