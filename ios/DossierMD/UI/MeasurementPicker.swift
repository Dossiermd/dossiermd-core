import SwiftUI

// TWIN: web `src/lib/measurementPicker.ts` ↔ Android `ui/MeasurementPicker.kt`: the groups, the tile
// rule, the search words and the wording change together.

/// Every metric a person can log, by group.
let METRIC_GROUPS: [(String, [String])] = [
    ("Heart and circulation", ["blood_pressure", "heart_rate", "resting_heart_rate", "hrv", "hrv_sdnn"]),
    ("Body", ["weight", "height", "waist", "hip", "temperature"]),
    ("Breathing and fitness", ["oxygen_saturation", "respiratory_rate", "peak_flow", "vo2max"]),
    ("Blood tests", ["blood_glucose", "inr"]),
    ("Activity and habits", ["steps", "calories_burned", "active_calories", "screen_time", "alcohol_units", "cigarettes"]),
]

let OWN_MEASUREMENTS = "Your own"
let NEW_OWN_MEASUREMENT = "Add your own measurement"

/// Other words people search with.
let METRIC_KEYWORDS: [String: [String]] = [
    "blood_pressure": ["bp", "systolic", "diastolic"],
    "heart_rate": ["pulse", "hr"],
    "resting_heart_rate": ["pulse", "rhr"],
    "hrv": ["heart rate variability"],
    "hrv_sdnn": ["heart rate variability"],
    "blood_glucose": ["sugar", "blood sugar"],
    "temperature": ["fever"],
    "oxygen_saturation": ["spo2", "o2"],
    "respiratory_rate": ["breathing rate"],
    "inr": ["clotting", "warfarin"],
    "alcohol_units": ["drinks"],
    "cigarettes": ["smoking"],
    "other": ["other", "custom"],
]

private let DEFAULT_SHORTCUTS = ["blood_pressure", "weight", "blood_glucose"]
private let SHORTCUTS = 3

/// A picker choice is a series key: a metric, "other:<name>", or "other" for a series still being named.
func pickedSeriesKey(_ metric: String, _ customMetric: String) -> String {
    guard metric == "other", !customMetric.isEmpty else { return metric }
    return promotedMetricFor(customMetric) ?? "other:\(customMetric)"
}
func readingSeriesMetric(_ series: String) -> String { series.hasPrefix("other:") ? "other" : series }
func readingSeriesCustom(_ series: String) -> String { series.hasPrefix("other:") ? String(series.dropFirst("other:".count)) : "" }

private func distinct(_ series: [String]) -> [String] {
    var seen = Set<String>()
    return series.filter { seen.insert($0).inserted }
}

/// What the person measured lately, and the newest reading of every series over ten years, so an old
/// series of their own is still listed. A read that fails leaves out only its own part.
func pickerReadings(_ api: ApiService, _ familyId: String, _ memberId: String) async throws -> [MeasurementOut] {
    let index = try? await api.measurementIndex(familyId, memberId: memberId).readings
    try Task.checkCancellation()
    let newest = try? await api.latestMeasurements(familyId, memberId: memberId, activeDays: 3650)
    try Task.checkCancellation()
    let known = Set((index ?? []).map(\.id))
    return (index ?? []) + (newest ?? []).filter { !known.contains($0.id) }
}

/// The series the person enters themselves, newest first: a synced step count never takes a shortcut.
func recentTypedSeries(_ readings: [MeasurementOut]) -> [String] {
    let listed = Set(METRIC_GROUPS.flatMap(\.1))
    return distinct(readings
        .filter { DAY_TOTAL_TYPED_SOURCES.contains($0.source) }
        .filter { listed.contains($0.metric_type) || ($0.metric_type == "other" && !($0.custom_metric ?? "").trimmingCharacters(in: .whitespaces).isEmpty) }
        .sorted { measuredMillis($0.measured_at) > measuredMillis($1.measured_at) }
        .map(seriesKeyOf))
}

/// The three shortcut tiles. The series the page `opened` on comes first and no tile moves when one is
/// tapped; a series `picked` from the list that has no tile takes the last one.
func shortcutSeries(opened: String, picked: String, recent: [String]) -> [String] {
    let tiles = Array(distinct([opened] + recent + DEFAULT_SHORTCUTS).prefix(SHORTCUTS))
    return tiles.contains(picked) ? tiles : Array(tiles.dropLast()) + [picked]
}

/// The list: recent series first, then every metric by group, then the person's own series.
func measurementSections(recent: [String] = [], own: [String] = [], other: String = NEW_OWN_MEASUREMENT) -> [PickerSection] {
    func option(_ series: String) -> (String, String) { (series, seriesName(series)) }
    let first = recent.isEmpty ? [] : [PickerSection(title: "Recent", options: recent.prefix(4).map(option))]
    return first + METRIC_GROUPS.map { PickerSection(title: $0.0, options: $0.1.map(option)) } +
        [PickerSection(title: OWN_MEASUREMENTS, options: own.map { option("other:\($0)") } + [("other", other)])]
}

func seriesName(_ series: String) -> String { prettyMetric(readingSeriesMetric(series), readingSeriesCustom(series)) }

/// Each series' newest reading and its day, shown beside its name. A metric that is a daily total has
/// none: one reading is not the day's figure.
func latestReadingHints(_ readings: [MeasurementOut], _ me: Me?, today: String) -> [String: String] {
    Dictionary(grouping: readings, by: seriesKeyOf).compactMapValues { rows in
        guard let newest = rows.max(by: { measuredMillis($0.measured_at) < measuredMillis($1.measured_at) }),
              !isCumulativeMetric(newest.metric_type, newest.custom_metric),
              let shown = measurementForAccount(newest, me) else { return nil }
        let day = todayAt(measuredMillis(newest.measured_at), context: DateFormatPrefs.context)
        let label = day == today ? "Today" : day == addDaysW(today, -1) ? "Yesterday" : fmtShortDay(day)
        return "\(shown.display()) · \(label)"
    }
}

private func seriesSymbol(_ series: String) -> String {
    switch METRIC_GROUPS.firstIndex(where: { $0.1.contains(series) }) {
    case 0: return "waveform.path.ecg"
    case 1: return "scalemass"
    case 2: return "wind"
    case 3: return "drop"
    case 4: return "figure.run"
    default: return "pencil"
    }
}

/// What the reading measures: three tiles and "All", which opens the searchable list.
///
/// `readings` is nil until the person's recent readings have arrived. Until then the two later tiles
/// are blank, so none changes under a finger. `onCreate` starts a new series with the typed name.
struct MeasurementPicker: View {
    let opened: String
    let picked: String
    let readings: [MeasurementOut]?
    let me: Me?
    let today: String
    let onPick: (String) -> Void
    let onCreate: (String) -> Void
    @State private var listOpen = false
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    var body: some View {
        let recent = recentTypedSeries(readings ?? [])
        let tiles: [String?] = readings == nil ? [picked, nil, nil] : shortcutSeries(opened: opened, picked: picked, recent: recent)
        // Two rows of two once enlarged text no longer fits a quarter of the width.
        let columns = dynamicTypeSize.isAccessibilitySize ? 2 : 4
        Grid(horizontalSpacing: 8, verticalSpacing: 8) {
            ForEach(Array(stride(from: 0, to: 4, by: columns)), id: \.self) { start in
                GridRow {
                    ForEach(start..<(start + columns), id: \.self) { slot in
                        if slot < tiles.count {
                            if let series = tiles[slot] {
                                tile(seriesName(series), seriesSymbol(series), selected: series == picked) { onPick(series) }
                                    .accessibilityAddTraits(series == picked ? .isSelected : [])
                            } else {
                                tileShape.fill(Color.brandMuted).frame(maxWidth: .infinity, minHeight: 80).accessibilityHidden(true)
                            }
                        } else {
                            tile("All", "magnifyingglass", selected: false) { listOpen = true }
                                .accessibilityLabel("All measurements")
                        }
                    }
                }
            }
        }
        .sheet(isPresented: $listOpen) {
            SearchPickerSheet(
                title: "What did you measure?",
                sections: measurementSections(recent: recent, own: customMetricNames(readings ?? [])),
                value: picked,
                keywords: METRIC_KEYWORDS,
                onPick: { onPick($0); listOpen = false },
                searchLabel: "Search measurements",
                hints: latestReadingHints(readings ?? [], me, today: today),
                createLabel: { "Add “\($0)” as your own measurement" },
                onCreate: { onCreate($0); listOpen = false })
                .environment(\.onCover, false)
        }
    }

    private var tileShape: RoundedRectangle { RoundedRectangle(cornerRadius: 12) }

    private func tile(_ text: String, _ symbol: String, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(spacing: 5) {
                Image(systemName: symbol).font(.title3)
                    .foregroundStyle(selected ? Color.brandPrimary : Color.brandMutedFg)
                    .accessibilityHidden(true)
                Text(text).font(.caption).fontWeight(selected ? .semibold : .regular)
                    .foregroundStyle(Color.brandForeground)
                    .multilineTextAlignment(.center)
            }
            .padding(.horizontal, 6)
            .padding(.vertical, 10)
            .frame(maxWidth: .infinity, minHeight: 80, maxHeight: .infinity)
            .background(tileShape.fill(selected ? Color.brandAccent : Color.brandMuted))
            .overlay(tileShape.stroke(selected ? Color.brandPrimary : Color.clear, lineWidth: 1.5))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

/// A reminder made on the web can be for a `metric` the phones don't list (BMI): it keeps its name.
func metricFieldSections(_ metric: String) -> [PickerSection] {
    let sections = measurementSections(other: "Other")
    if metric.isEmpty || sections.contains(where: { $0.options.contains { $0.0 == metric } }) { return sections }
    return [PickerSection(title: "Chosen now", options: [(metric, prettyMetric(metric, nil))])] + sections
}

/// The same list as a form field, for a reminder or a spoken entry.
struct MetricPickerField: View {
    let label: String
    let metric: String
    let onPick: (String) -> Void

    var body: some View {
        SearchablePickerField(label: label, value: metric, sections: metricFieldSections(metric), onPick: onPick,
                              keywords: METRIC_KEYWORDS)
    }
}
