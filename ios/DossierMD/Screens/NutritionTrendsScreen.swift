import SwiftUI

// Port of android ui/NutritionTrendsScreen.kt — keep in lockstep (see ios/PORTING.md).

/// Exact custom dates; preset counts remain unchanged. Twins: web pages/nutritionTrendWindow.ts,
/// Android ui/NutritionTrendWindow.kt.
func nutritionTrendWindow(_ range: TimeRangeSel, _ currentDay: String) -> (start: String, end: String) {
    if range.preset == "custom", validMeasurementRange(range), let start = range.start, let end = range.end {
        return (min(start, end), max(start, end))
    }
    return (minusDays(currentDay, (rangeDays(range) ?? 365) - 1), currentDay)
}

/// nutrition/trends — every multi-day nutrition analysis over one period: a row per nutrient (its
/// target, a small bar per day and its average) that opens its chart, a two-figure consistency read,
/// and water per day. NutritionScreen itself stays single-day. Twins: web
/// `pages/NutritionTrendsPage.tsx`, Android `ui/NutritionTrendsScreen.kt`.
struct NutritionTrendsScreen: View {
    let vm: MainViewModel
    let session: Session
    var onLogFood: () -> Void = {}

    @ObservedObject private var activePerson = ActivePerson.shared
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var membersRetry = 0

    init(vm: MainViewModel, session: Session, onLogFood: @escaping () -> Void = {}) {
        self.vm = vm
        self.session = session
        self.onLogFood = onLogFood
    }

    var body: some View {
        let fid = session.activeFamilyId
        let memberId = activePerson.memberId ?? session.selfMemberId ?? members.value?.first?.id

        Group {
            if let memberId {
                NutritionTrendsBody(repo: vm.repo, session: session, fid: fid, memberId: memberId, onLogFood: onLogFood)
            } else {
                ScreenColumn("Trends", eyebrow: "Nutrition") {
                    ListState(state: members, empty: "Add a person first.", onRetry: { membersRetry += 1 }) { (_: [MemberDto]) in
                        CenteredLoader()
                    }
                }
            }
        }
        .loadTask(id: "\(fid)|\(membersRetry)", into: $members) { [api = vm.repo.api] in
            try await api.members(fid)
        }
    }
}

/// Water readings with the person and period they answer for, so a late one never shows under another name.
private struct ScopedWater: Sendable {
    let scope: String
    let rows: [MeasurementOut]
}

/// What the cards need once every read has landed.
private struct TrendsData {
    let days: [DayTotal]
    let logged: [DayTotal]
    /// Nil until the goal read settles: scored against the recommended defaults, a day would be
    /// judged by a guess that changes when the read lands.
    let targets: [String: Double]?
    let imperial: Bool
    let memberId: String

    /// Mean over LOGGED days only: a day with nothing logged is a gap in the diary, not a
    /// zero-calorie day, and averaging over it would invent under-eating.
    func average(_ key: String) -> Double {
        logged.reduce(0.0) { $0 + ($1.nutrients[key] ?? 0) } / Double(logged.count)
    }
    /// No logged food names it: an average of zero would claim none was eaten.
    func unlisted(_ key: String) -> Bool {
        TRACKED_NUTRIENT_KEYS.contains(key) && !logged.contains { ($0.nutrients[key] ?? 0) > 0 }
    }
    func target(_ key: String) -> Double? {
        guard let target = targets?[key], target > 0 else { return nil }
        return target
    }
}

private struct NutritionTrendsBody: View {
    let repo: DossierMDRepository
    let session: Session
    let fid: String
    let memberId: String
    let onLogFood: () -> Void

    @State private var range = TimeRangeSel(preset: "7d")
    // The nutrient whose chart is open, if any, and the one picked from "Other nutrients", which
    // then has a row of its own.
    @State private var open: String? = "calories"
    @State private var picked: String? = nil
    @State private var pickerOpen = false
    // Bumped by "Try again" and by a confirmed capture.
    @State private var refresh = 0

    @State private var usage: LoadState<UsageOut> = .loading
    @State private var entries: LoadState<FoodHistoryRead> = .loading
    @State private var goal: LoadState<NutritionGoalOut> = .loading
    @State private var water: LoadState<ScopedWater> = .loading
    @State private var foodRefreshError: String?
    @State private var goalRefreshError: String?
    @State private var waterRefreshError: String?
    @StateObject private var captures = PendingCaptures()
    @State private var waterProjection = PendingProjection<MeasurementOut>()

    var body: some View {
        let window = nutritionTrendWindow(range, today())
        let zone = displayZone()
        let waterWindow = measurementFetchBounds(TimeRangeSel(preset: "custom", start: window.start, end: window.end), zone: zone)
        // A retained read belongs to one person and one window; another's never shows under this name.
        let person = "\(session.me.id)|\(fid)|\(memberId)"
        let scope = "\(person)|\(window.start)|\(window.end)|\(waterWindow.tz)"

        ScreenColumn("Trends", eyebrow: "Nutrition") {
            // One period for the whole page, so it sits above the cards rather than in one of them.
            periodRow(window)
            content(window: window, waterWindow: waterWindow, scope: scope, zone: zone)
        }
        .loadTask(id: fid, into: $usage) { [api = repo.api] in
            try await api.usage(fid)
        }
        .observeCaptures(repo, captures, person)
        .onChange(of: captures.confirmations) { _, _ in refresh += 1 }
        .onChange(of: scope) { _, _ in waterProjection = PendingProjection<MeasurementOut>() }
        .retainedLoadTask(identity: scope, id: refresh, into: $entries, refreshError: $foodRefreshError) { [repo] in
            // Trends are day totals: the whole window or a failed read, never a prefix.
            var read = try await repo.foodHistory(fid, memberId: memberId, start: window.start, end: window.end)
                .requireFrom(window.start)
            read.scope = scope
            return read
        }
        .retainedLoadTask(identity: person, id: refresh, into: $goal, refreshError: $goalRefreshError) { [api = repo.api] in
            try await api.nutritionGoal(fid, memberId: memberId)
        }
        // No max_points: the totals need every reading, and a sample would undercount.
        .retainedLoadTask(identity: scope, id: refresh, into: $water, refreshError: $waterRefreshError) { [api = repo.api] in
            ScopedWater(scope: scope, rows: try await api.measurements(
                fid, memberId: memberId, metricType: "other",
                start: waterWindow.start, end: waterWindow.end, tz: waterWindow.tz
            ))
        }
    }

    @ViewBuilder
    private func periodRow(_ window: (start: String, end: String)) -> some View {
        let custom = range.preset == "custom"
        let label = trendPeriodLabel(window.start, window.end, dailyTotals([], window.start, window.end).count, custom)
        // The From and To fields need the whole width.
        // One `RangeMenu` in both layouts: it remembers the preset its close button returns to.
        HStack(spacing: 12) {
            if !custom {
                MutedText(label)
                Spacer(minLength: 0)
            }
            RangeMenu(value: range) { range = $0 }
        }
        if custom { MutedText(label) }
    }

    @ViewBuilder
    private func content(window: (start: String, end: String), waterWindow: MeasurementWindow, scope: String, zone: TimeZone) -> some View {
        let captureRead = captures.current(repo)
        let food: FoodHistoryRead? = entries.value.flatMap { $0.scope == scope ? $0 : nil }
        let unconfirmed = captureRead.writes.filter { $0.confirmedId == nil }
        let unconfirmedWater = !projectHydration([], unconfirmed, fid, memberId, nil, window: waterWindow).isEmpty
        let waterBaseline = waterProjection.baseline(water.value.flatMap { $0.scope == scope ? $0.rows : nil }, !captureRead.ready || unconfirmedWater, failed: water.error != nil)
        let pendingWrites = waterProjection.update(captureRead.writes, Set((waterBaseline ?? []).map(\.id)))
        let waterRows = projectHydration(waterBaseline ?? [], pendingWrites, fid, memberId, nil, window: waterWindow)
            .filter { isHydrationRow($0) && measurementContains($0.measured_at, waterWindow) }
        let pendingWater = waterRows.filter { $0.id.hasPrefix("pending:") }

        if !pendingWater.isEmpty {
            SectionCard("Water saved on this device") {
                ForEach(pendingWater) { MutedText("\($0.display()) pending on this device") }
            }
        }
        // A read in flight or failed is not an empty diary: until BOTH window reads have landed, an
        // empty state or a count here would be a guess.
        if (food == nil && entries.error != nil) || (waterBaseline == nil && water.error != nil) {
            SectionReadError(message: "Couldn't load your nutrition history. Nothing you logged is lost.") { refresh += 1 }
        } else if let food, waterBaseline != nil {
            let days = dailyTotals(food.rows, window.start, window.end)
            let goalSettled = goal.value != nil || goal.error != nil
            let data = TrendsData(
                days: days, logged: days.filter(\.logged),
                targets: goalSettled ? effectiveTargets(goal.value, session.me.country) : nil,
                imperial: usage.value?.nutrition_units == "imperial", memberId: memberId
            )
            if foodRefreshError != nil || goalRefreshError != nil || waterRefreshError != nil {
                MutedText("Showing what was loaded earlier. Refresh unavailable.")
            }
            if data.logged.isEmpty {
                emptyCard(days.count)
            } else {
                nutrientRows(data, estimate: estimatedShareLine(estimatedShare(food.rows)))
                countsCard(data)
            }
            if foodWaiting(captureRead.writes, fid, memberId, window.start...window.end, food) { MutedText(FOOD_WAITING) }
            if goal.error != nil, !data.logged.isEmpty {
                MutedText("Couldn't load your targets — showing the recommended defaults.")
            }
            waterSection(waterRows.filter { !$0.id.hasPrefix("pending:") }, all: waterRows, data: data, zone: zone)
        } else {
            CenteredLoader()
        }
    }

    @ViewBuilder
    private func emptyCard(_ dayCount: Int) -> some View {
        let title = noFoodTitle(dayCount, range.preset == "custom")
        if canEdit(session) {
            FirstRunCard(title: title, description: NO_FOOD_TRENDS, icon: "fork.knife") {
                Button("Log food", action: onLogFood)
                    .buttonStyle(.brandProminent)
                    .accessibilityIdentifier("nutrition-trends-log-food")
            }
        } else {
            FirstRunCard(title: title, description: NO_FOOD_TRENDS, icon: "fork.knife")
        }
    }

    private func nutrientRows(_ data: TrendsData, estimate: String) -> some View {
        SectionCard {
            ForEach(TREND_MACRO_KEYS + (picked.map { [$0] } ?? []), id: \.self) { key in
                NutrientTrendRow(data: data, nutrient: key, estimate: key == "calories" ? estimate : "", open: open == key) {
                    open = open == key ? nil : key
                }
                Divider().overlay(Color.brandBorder)
            }
            Button { pickerOpen = true } label: {
                HStack(spacing: 8) {
                    Text("Other nutrients").fontWeight(.medium).foregroundStyle(Color.brandForeground)
                    Spacer(minLength: 0)
                    MutedText("Fiber, iron…")
                    Image(systemName: "chevron.right").font(.footnote).foregroundStyle(Color.brandMutedFg).accessibilityHidden(true)
                }
                .frame(minHeight: ACCESSIBLE_TARGET_PT)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("nutrition-trends-other")
            .sheet(isPresented: $pickerOpen) {
                SearchPickerSheet(
                    title: "Other nutrients",
                    sections: [PickerSection(title: nil, options: TRACKED_NUTRIENT_KEYS.map { ($0, NUTRIENT_LABELS[$0] ?? $0) })],
                    value: picked ?? "",
                    keywords: [:],
                    onPick: { picked = $0; open = $0; pickerOpen = false },
                    hints: Dictionary(uniqueKeysWithValues: TRACKED_NUTRIENT_KEYS.map { key in
                        (key, data.unlisted(key) ? "Not listed" : "\(nutrientAmount(key, data.average(key), data.imperial)) average")
                    })
                )
                .environment(\.onCover, false)
            }
        }
    }

    /// TWO figures, never collapsed into one ratio: a day you forgot to log is not a day you blew
    /// your target, and hiding it would let one logged day read as a perfect streak.
    private func countsCard(_ data: TrendsData) -> some View {
        let cons = consistency(data.days, data.targets ?? [:], "calories")
        return SectionCard {
            HStack(alignment: .top, spacing: 12) {
                CountStat(count: cons.loggedDays, of: cons.totalDays, label: "days logged")
                if data.targets != nil {
                    CountStat(count: cons.withinTarget, of: cons.loggedDays, label: "within calorie target")
                }
            }
        }
    }

    @ViewBuilder
    private func waterSection(_ saved: [MeasurementOut], all: [MeasurementOut], data: TrendsData, zone: TimeZone) -> some View {
        let outsideScale = saved.filter { hydrationMl($0) == nil }.count
        let byDay = Dictionary(grouping: all) { measuredDay($0, in: zone) }
        let dailyMl: [(String, Double?)] = data.days.map { ($0.day, hydrationDailyMl(byDay[$0.day] ?? [])) }
        let logged = dailyMl.compactMap { $0.1 }.filter { $0 > 0 }
        if !saved.isEmpty && outsideScale == saved.count {
            SectionCard("Water") { MutedText("Water subtotal unavailable for ml — retained custom scales remain separate.") }
        }
        if outsideScale > 0 {
            MutedText("\(outsideScale) readings outside the saved ml subtotal — custom scales or metadata differ.")
        }
        if let note = measurementExclusionNote(saved) { MutedText(note) }
        if !logged.isEmpty {
            SectionCard("Water per day", action: {
                MutedText("\(formatWaterSummary(logged.reduce(0, +) / Double(logged.count), data.imperial)) on average")
            }) {
                WaterDayBars(
                    dailyMl: dailyMl,
                    targetMl: data.targets == nil ? nil : Double(goal.value?.water_target_ml ?? 2000),
                    imperial: data.imperial
                )
            }
        }
    }
}

private func isHydrationRow(_ m: MeasurementOut) -> Bool {
    m.metric_type == "other" && (m.custom_metric ?? "").trimmingCharacters(in: .whitespaces).lowercased() == "hydration"
}

/// "27 Dec – 2 Jan", with years once the window is long enough for a day and month to repeat. A
/// custom range is already named in its fields, so it gives its length. TWIN: web, Android.
func trendPeriodLabel(_ start: String, _ end: String, _ days: Int, _ custom: Bool) -> String {
    if custom { return days == 1 ? "1 day" : "\(days) days" }
    return days > 300 ? "\(fmtDate(start)) – \(fmtDate(end))" : "\(fmtShortDate(start)) – \(fmtShortDate(end))"
}

/// TWIN: web, Android.
func noFoodTitle(_ days: Int, _ custom: Bool) -> String {
    custom ? "No food logged in this period" : "No food logged in these \(days) days"
}

/// TWIN: web, Android.
let NO_FOOD_TRENDS =
    "Daily calories, protein, carbs and fat appear here once food is logged. For older entries, choose a longer period above."

/// TWIN: web, Android.
let UNLISTED_NUTRIENT = "None of the food logged in this period lists this nutrient."

/// The nutrients that always have a row. TWIN: web `TREND_MACROS`, Android.
let TREND_MACRO_KEYS = ["calories", "protein_g", "carbs_g", "fat_g"]

/// "Target 100 g", or "Limit 2,300 mg" for a nutrient to stay under. TWIN: web, Android.
func trendTargetLabel(_ key: String, _ target: Double, _ imperial: Bool) -> String {
    "\(LIMIT_KEYS.contains(key) ? "Limit" : "Target") \(nutrientAmount(key, target, imperial))"
}

/// One day's amount against its target, in whatever unit both are in. No target: nothing to miss.
private func trendOnTarget(_ key: String, _ value: Double, _ target: Double?) -> Bool {
    guard let target else { return true }
    return dayWithinTarget([key: value], [key: target], key)
}

/// One nutrient: its target, a small bar per day, its average, and its chart when open.
private struct NutrientTrendRow: View {
    let data: TrendsData
    let nutrient: String
    /// A line under the chart, e.g. how much of the calories is estimated.
    let estimate: String
    let open: Bool
    let onToggle: () -> Void
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        let target = data.target(nutrient)
        let unlisted = data.unlisted(nutrient)
        let targetText = target.map { trendTargetLabel(nutrient, $0, data.imperial) }

        VStack(alignment: .leading, spacing: 8) {
            Button(action: onToggle) {
                HStack(spacing: 12) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(NUTRIENT_LABELS[nutrient] ?? nutrient).fontWeight(.medium).foregroundStyle(Color.brandForeground)
                        if let targetText { MutedText(targetText) }
                    }
                    Spacer(minLength: 0)
                    if !open && !unlisted && !typeSize.isAccessibilitySize {
                        MiniDayBars(values: data.days.map { $0.logged ? $0.nutrients[nutrient] ?? 0 : nil }) {
                            trendOnTarget(nutrient, $0, target)
                        }
                    }
                    VStack(alignment: .trailing, spacing: 2) {
                        Text(unlisted ? "Not listed" : nutrientAmount(nutrient, data.average(nutrient), data.imperial))
                            .font(.headline)
                            .monospacedDigit()
                            .foregroundStyle(Color.brandForeground)
                        if !unlisted { MutedText("average") }
                    }
                    Image(systemName: "chevron.down")
                        .font(.footnote)
                        .foregroundStyle(Color.brandMutedFg)
                        .rotationEffect(.degrees(open ? 180 : 0))
                        .accessibilityHidden(true)
                }
                .frame(minHeight: ACCESSIBLE_TARGET_PT)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(open ? "Expanded" : "Collapsed")
            .accessibilityHint(open ? "Hides the chart" : "Shows the chart")
            .accessibilityIdentifier("nutrition-trend-\(nutrient)")
            if open {
                if unlisted {
                    MutedText(UNLISTED_NUTRIENT)
                } else {
                    chart(target, targetText)
                    if !estimate.isEmpty { MutedText(estimate) }
                }
            }
        }
    }

    private func chart(_ target: Double?, _ targetText: String?) -> some View {
        let shownTarget = target.map { nutrientToDisplay(nutrient, $0, data.imperial) }
        return DayBarsChart(
            points: nutritionChartData(data.days, nutrient, data.memberId, data.imperial),
            target: shownTarget,
            yLabel: "\(NUTRIENT_LABELS[nutrient] ?? nutrient) (\(nutrientDisplayUnit(nutrient, data.imperial)))",
            bars: DayBars(color: .brandPrimary) { trendOnTarget(nutrient, $0, shownTarget) },
            start: data.days.first?.day ?? "", end: data.days.last?.day ?? "",
            met: "Within target", missed: "Outside",
            targetText: targetText
        )
        // Another nutrient's chart starts unzoomed.
        .id(nutrient)
    }
}

/// A row's own small bars. Decorative: the average beside them and the chart behind the row say it.
private struct MiniDayBars: View {
    let values: [Double?]
    let onTarget: (Double) -> Bool

    var body: some View {
        let top = values.compactMap { $0 }.max() ?? 0
        if top > 0 {
            Canvas { context, size in
                let slot = size.width / CGFloat(values.count)
                let w = min(slot * 0.7, 8)
                for (i, value) in values.enumerated() {
                    guard let value else { continue }
                    let h = CGFloat(value / top) * size.height
                    let bar = CGRect(x: slot * CGFloat(i) + (slot - w) / 2, y: size.height - h, width: w, height: h)
                    context.fill(Path(roundedRect: bar, cornerRadius: w / 4),
                                 with: .color(Color.brandPrimary.opacity(onTarget(value) ? 1 : MISSED_DAY_ALPHA)))
                }
            }
            .frame(width: 76, height: 26)
            .accessibilityHidden(true)
        }
    }
}

private struct CountStat: View {
    let count: Int
    let of: Int
    let label: String

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text("\(count) of \(of)").font(.title3).fontWeight(.semibold).monospacedDigit()
            MutedText(label)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

/// The page's one chart: a bar per day against a dashed target, with its key.
private struct DayBarsChart: View {
    let points: [MeasurementOut]
    let target: Double?
    let yLabel: String
    let bars: DayBars
    let start: String
    let end: String
    let met: String
    let missed: String
    let targetText: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            MeasurementChart(
                points: points, showControls: false, showSummary: false,
                range: TimeRangeSel(preset: "custom", start: start, end: end),
                target: target, cumulative: true, yLabel: yLabel, grain: .day, dayBars: bars
            )
            if let targetText {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 14) { key(targetText) }
                    VStack(alignment: .leading, spacing: 4) { key(targetText) }
                }
            }
        }
    }

    /// Decorative swatches: the words carry the key.
    @ViewBuilder
    private func key(_ targetText: String) -> some View {
        swatch(met) { RoundedRectangle(cornerRadius: 3).fill(bars.color).frame(width: 12, height: 12) }
        swatch(missed) { RoundedRectangle(cornerRadius: 3).fill(bars.color.opacity(MISSED_DAY_ALPHA)).frame(width: 12, height: 12) }
        swatch(targetText) {
            HStack(spacing: 3) {
                Rectangle().fill(toneColor(.OCHRE)).frame(width: 7, height: 2)
                Rectangle().fill(toneColor(.OCHRE)).frame(width: 7, height: 2)
            }
        }
    }

    private func swatch<Mark: View>(_ label: String, @ViewBuilder _ mark: () -> Mark) -> some View {
        HStack(spacing: 6) {
            mark().accessibilityHidden(true)
            Text(label).font(.caption).foregroundStyle(Color.brandMutedFg)
        }
    }
}

/// Water logged per day. A day with none, or none in the ml scale, is a gap. Twin: web, Android `WaterDayBars`.
private struct WaterDayBars: View {
    let dailyMl: [(String, Double?)]
    let targetMl: Double?
    let imperial: Bool

    private func shown(_ ml: Double) -> Double { imperial ? ml / ML_PER_FLOZ : ml }

    var body: some View {
        let goalMl = targetMl.flatMap { $0 > 0 ? $0 : nil }
        let target = goalMl.map(shown)
        DayBarsChart(
            points: dailyMl.compactMap { day, ml in
                guard let ml, ml > 0 else { return nil }
                return MeasurementOut(
                    id: "water_\(day)", member_id: "", metric_type: "other", unit: waterUnit(imperial),
                    measured_at: civilNoonIso(day), value: shown(ml), custom_metric: "hydration"
                )
            },
            target: target,
            yLabel: "Water (\(waterUnit(imperial)))",
            bars: DayBars(color: toneColor(.STEEL)) { value in target.map { value >= $0 } ?? true },
            start: dailyMl.first?.0 ?? "", end: dailyMl.last?.0 ?? "",
            met: "Target reached", missed: "Below target",
            targetText: goalMl.map { "Target \(formatWaterSummary($0, imperial))" }
        )
    }
}

/// Day totals as the synthetic rows `MeasurementChart` draws, at noon of their day. Unlogged days are
/// OMITTED, not zero-filled: a missing day is a gap between bars, not a 0 kcal day. Protein, carbs and
/// fat are in the family's food units. Twins: web `nutritionChartData`, Android.
func nutritionChartData(_ days: [DayTotal], _ metric: String, _ memberId: String, _ imperial: Bool) -> [MeasurementOut] {
    days.filter(\.logged).map { d in
        MeasurementOut(
            id: "nutrition_\(metric)_\(d.day)", member_id: memberId, metric_type: "other",
            unit: nutrientDisplayUnit(metric, imperial), measured_at: civilNoonIso(d.day),
            value: nutrientToDisplay(metric, d.nutrients[metric] ?? 0, imperial),
            custom_metric: "nutrition_\(metric)"
        )
    }
}
