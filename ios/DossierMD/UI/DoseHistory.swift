import SwiftUI

// The dose history. TWIN: web lib/doseHistory.ts + components/DoseHistory.tsx ↔ Android ui/DoseHistory.kt.

let DOSE_HISTORY_RANGES: [(String, String)] = [("5w", "5 weeks"), ("90d", "90 days"), ("1y", "1 year"), ("all", "All time")]

/// The first day a range shows: five whole Monday-first weeks ending with this one, or the shared
/// preset's start. Nil for "all".
func doseHistoryStart(_ range: String, _ today: String) -> String? {
    guard range == "5w" else { return rangeBounds(TimeRangeSel(preset: range), today: today).start }
    guard let day = LocalDate.parse(today) else { return today }
    return day.minusDays(day.dayOfWeek - 1 + 28).description
}

/// How one day reads. `.off` is never counted: nothing due, before the start, or today unfinished.
enum DoseDayLook: String, CaseIterable {
    case all = "All taken", some = "Some taken", missed = "Missed", off = "Not counted", unknown = "Not loaded"

    var counted: Bool { self == .all || self == .some || self == .missed }

    var fill: Color {
        switch self {
        case .all: return toneColor(.SAGE)
        case .some: return toneTint(.OCHRE)
        case .missed: return toneColor(.OCHRE)
        case .off: return .clear
        case .unknown: return .brandMuted
        }
    }

    var ink: Color {
        switch self {
        case .all, .missed: return .brandBackground
        case .some: return .brandForeground
        case .off, .unknown: return .brandMutedFg
        }
    }

    var line: Color {
        switch self {
        case .all: return toneColor(.SAGE)
        case .some, .missed: return toneColor(.OCHRE)
        case .off: return .brandBorder
        case .unknown: return .brandMuted
        }
    }

    var icon: String? {
        switch self {
        case .all: return "checkmark"
        case .some: return "circle.lefthalf.filled"
        case .missed: return "minus"
        case .off, .unknown: return nil
        }
    }

    var iconColor: Color { self == .some ? line : ink }
}

/// `level` is `intakeLevelOf`'s; a counted day short of its target with no dose at all is a miss.
func doseDayLook(_ level: Int, taken: Int) -> DoseDayLook {
    if level < 0 { return .unknown }
    if level == 2 { return .all }
    if level == 1 { return taken > 0 ? .some : .missed }
    return .off
}

/// The Monday-first weeks that hold `start` to `end`, oldest first.
func doseHistoryWeeks(_ start: String, _ end: String) -> [[String]] {
    guard let first = LocalDate.parse(start), let last = LocalDate.parse(end) else { return [] }
    var monday = first.minusDays(first.dayOfWeek - 1)
    var weeks: [[String]] = []
    while monday <= last {
        weeks.append((0..<7).map { monday.plusDays($0).description })
        monday = monday.plusDays(7)
    }
    return weeks
}

/// The month name over each week column that starts a month, by column: the week whose last visible
/// day is the first in that month. A name less than three columns before the next is dropped,
/// because the two would print over each other.
func gridMonthLabels(_ weeks: [[String]], _ start: String, _ end: String) -> [Int: String] {
    var starts: [(column: Int, month: Int)] = []
    for (column, week) in weeks.enumerated() {
        guard let day = week.last(where: { $0 >= start && $0 <= end }), let month = LocalDate.parse(day)?.month else { continue }
        if starts.last?.month != month { starts.append((column, month)) }
    }
    var labels: [Int: String] = [:]
    for (n, entry) in starts.enumerated() where n == starts.count - 1 || starts[n + 1].column - entry.column >= 3 {
        labels[entry.column] = fmtMonthName(entry.month)
    }
    return labels
}

/// The sheet's leading figure and the line under it, over `days` (oldest first).
func doseHistorySummary(_ days: [(day: String, look: DoseDayLook)], asNeeded: Bool, skipped: Int, today: String) -> (figure: String, caption: String?) {
    let counted = days.filter { $0.look.counted }
    let all = counted.filter { $0.look == .all }.count
    let extra: String? = skipped > 0 ? "\(skipped) \(skipped == 1 ? "dose" : "doses") skipped" : nil
    guard let first = counted.first?.day else { return (asNeeded ? "No doses in this period" : "No days to count in this period", extra) }
    let recent = (LocalDate.parse(first)?.plusMonths(11).description ?? first) > today
    let since = recent ? fmtShortDate(first) : fmtDate(first)
    let figure = asNeeded ? "\(all) \(all == 1 ? "day" : "days")" : "\(all) of \(counted.count) \(counted.count == 1 ? "day" : "days")"
    let caption = "\(asNeeded ? "with a dose" : "all doses taken"), since \(since)"
    return (figure, [caption, extra].compactMap { $0 }.joined(separator: " · "))
}

/// Whether `date` is outside the regimen. `effStart` is `effectiveStart`, which reads every dose: work it out once, not per day.
func outsideRegimen(_ supplement: SupplementOut, _ effStart: String, _ date: String) -> Bool {
    date < effStart || (supplement.ended_on.map { date > $0 } ?? false)
}

/// The first day that counts; with no start date, the day of the first dose taken.
func effectiveStart(_ supplement: SupplementOut, _ intakes: [SupplementIntakeOut], fallback: String) -> String {
    supplement.started_on ?? intakes.filter(\.isTaken).map(\.taken_on).min() ?? fallback
}

/// "1 of 2 doses taken", or the count beside why nothing was expected. `today` anchors a schedule
/// with no start, as it does for the grid.
func doseDaySummary(_ supplement: SupplementOut, _ entries: [SupplementIntakeOut], _ date: String, outside: Bool, today: String) -> String {
    let schedule = scheduleOf(supplement, today)
    let due = doseTarget(supplement, schedule, date) ?? 0
    let taken = entries.filter(\.isTaken).count
    if outside || due == 0 || taken > due {
        return takenLabel(entries) + " · " + (outside ? "outside active period" : doseTargetLabel(supplement, schedule, date))
    }
    return "\(taken) of \(due) \(due == 1 ? "dose" : "doses") taken\(skippedSuffix(entries.count - taken))"
}

/// What a day cell says to VoiceOver, for any day: the dose list is read once for the whole grid.
private func doseDayDescriber(_ supplement: SupplementOut, _ intakes: [SupplementIntakeOut],
                              today: String, personName: String) -> (String, DoseDayLook) -> String {
    let byDay = Dictionary(grouping: intakes, by: { $0.taken_on })
    let effStart = effectiveStart(supplement, intakes, fallback: today)
    let schedule = scheduleOf(supplement, today)
    return { date, look in
        let entries = byDay[date] ?? []
        var status = "Dose history unavailable"
        if look != .unknown {
            let expected = outsideRegimen(supplement, effStart, date) ? "outside active period" : doseTargetLabel(supplement, schedule, date)
            status = takenLabel(entries) + " · " + expected
        }
        let parts = ["\(fmtDate(date)) — \(status)", personName, supplement.name, entries.map(intakeHistoryLabel).joined(separator: ", ")]
        return parts.filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

/// The colour key: each swatch with its icon and its words.
struct DoseHistoryKey: View {
    let asNeeded: Bool
    let off: Bool
    let unknown: Bool

    private var looks: [DoseDayLook] {
        DoseDayLook.allCases.filter { look in
            switch look {
            case .all: return true
            case .some, .missed: return !asNeeded
            case .off: return off
            case .unknown: return unknown
            }
        }
    }

    var body: some View {
        FlowLayout(spacing: 12) {
            ForEach(looks, id: \.self) { look in
                HStack(spacing: 6) {
                    DoseSwatch(look: look)
                    Text(asNeeded && look == .all ? "Dose taken" : look.rawValue)
                        .font(.caption)
                        .foregroundStyle(Color.brandForeground)
                }
                .accessibilityElement(children: .combine)
            }
        }
    }
}

private struct DoseSwatch: View {
    let look: DoseDayLook

    var body: some View {
        RoundedRectangle(cornerRadius: 5).fill(look.fill)
            .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(look.line, lineWidth: 1))
            .overlay {
                if let icon = look.icon {
                    Image(systemName: icon).font(.system(size: 9, weight: .semibold)).foregroundStyle(look.iconColor)
                }
            }
            .frame(width: 18, height: 18)
            .accessibilityHidden(true)
    }
}

/// Five Monday-first weeks of days to tap, this week last.
struct DoseCalendar: View {
    let supplement: SupplementOut
    let intakes: [SupplementIntakeOut]
    let start: String
    let today: String
    let selected: String
    let lookOf: (String) -> DoseDayLook
    let personName: String
    let onSelect: (String) -> Void
    @Environment(\.dynamicTypeSize) private var typeSize
    @FocusState private var focusedDate: String?

    private var largeText: Bool { typeSize > .xxLarge }

    var body: some View {
        let describe = doseDayDescriber(supplement, intakes, today: today, personName: personName)
        VStack(spacing: 6) {
            HStack(spacing: 6) {
                ForEach(1..<8, id: \.self) { weekday in
                    Text(largeText ? String(fmtWeekdayName(weekday).prefix(1)) : fmtWeekdayName(weekday))
                        .font(.caption)
                        .foregroundStyle(Color.brandMutedFg)
                        .frame(maxWidth: .infinity)
                }
            }
            .accessibilityHidden(true)
            ForEach(Array(doseHistoryWeeks(start, suppAddDaysIso(start, 34)).enumerated()), id: \.offset) { _, week in
                HStack(spacing: 6) {
                    ForEach(week, id: \.self) { date in cell(date, describe) }
                }
            }
        }
        .lineLimit(1)
        .minimumScaleFactor(0.5)
    }

    /// The month is named where it changes. Large type has room for the number only; the card below names the day.
    private func label(_ date: String) -> String {
        let day = LocalDate.parse(date)?.dayOfMonth ?? 0
        return !largeText && (date == start || day == 1) ? fmtShortDate(date) : String(day)
    }

    @ViewBuilder private func cell(_ date: String, _ describe: (String, DoseDayLook) -> String) -> some View {
        if date > today {
            Text(label(date))
                .font(.caption)
                .foregroundStyle(Color.brandMutedFg)
                .frame(maxWidth: .infinity, minHeight: 46)
                .accessibilityHidden(true)
        } else {
            let look = lookOf(date)
            let ringed = date == selected || focusedDate == date
            Button { onSelect(date) } label: {
                VStack(spacing: 2) {
                    Text(label(date)).font(.caption.weight(.medium)).foregroundStyle(look.ink)
                    if let icon = look.icon {
                        Image(systemName: icon).font(.system(size: 11, weight: .semibold)).foregroundStyle(look.iconColor)
                    }
                }
                .frame(maxWidth: .infinity, minHeight: ringed ? 38 : 46)
                .background(RoundedRectangle(cornerRadius: ringed ? 9 : 12).fill(look.fill))
                .overlay(RoundedRectangle(cornerRadius: ringed ? 9 : 12).strokeBorder(look == .some ? look.line : Color.clear, lineWidth: 1))
                .padding(ringed ? 4 : 0)
                .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(ringed ? Color.brandForeground : Color.clear, lineWidth: 2))
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityLabel(describe(date, look))
            .accessibilityAddTraits(date == selected ? .isSelected : [])
            .accessibilityIdentifier("date-\(date)")
            .focusable(date == selected)
            .focused($focusedDate, equals: date)
            .modifier(DateGridKeys { key in
                let next = dateGridFallback(dateGridMove(date, key, "month", start, today, 1), start, today)
                onSelect(next)
                focusedDate = next
            })
        }
    }
}

/// One small square a day, a column a week, from `windowStart` to `today`; opens on the newest week.
/// `onDayTap` nil = read-only (the hub tile).
struct IntakeHeatmap: View {
    let supplement: SupplementOut
    let intakes: [SupplementIntakeOut]
    let windowStart: String
    let today: String
    var onDayTap: ((String) -> Void)? = nil
    var dayKnown: (String) -> Bool = { _ in true }
    var statusToday: String? = nil
    var personName: String = ""
    var selected: String? = nil
    @State private var activeDate: String? = nil
    @FocusState private var focusedDate: String?

    private var start: String { min(windowStart, today) }

    var body: some View {
        ViewThatFits(in: .horizontal) {
            grid
            // Older weeks scroll in from the left.
            ScrollView(.horizontal, showsIndicators: false) { grid }
                .defaultScrollAnchor(.trailing)
                .id("\(start)/\(today)")
        }
        .onChange(of: "\(start)/\(today)") { _, _ in
            activeDate = dateGridFallback(activeDate ?? today, start, today)
            if focusedDate != nil { focusedDate = activeDate }
            announce("Visible dates: \(fmtDate(start)) to \(fmtDate(today)). Active date: \(fmtDate(activeDate ?? today)).")
        }
        .onChange(of: selected) { _, date in if let date { activeDate = dateGridFallback(date, start, today) } }
    }

    private var grid: some View {
        let weeks = doseHistoryWeeks(start, today)
        let months = gridMonthLabels(weeks, start, today)
        let levelOf = intakeLevelOf(supplement, intakes, statusToday ?? today, dayKnown: dayKnown)
        let describe = doseDayDescriber(supplement, intakes, today: statusToday ?? today, personName: personName)
        let takenOn = Dictionary(grouping: intakes.filter(\.isTaken), by: { $0.taken_on }).mapValues { $0.count }
        return VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 3) {
                ForEach(weeks.indices, id: \.self) { column in
                    // The last two columns have no room to their right.
                    Text(months[column] ?? "")
                        .font(.caption2)
                        .foregroundStyle(Color.brandMutedFg)
                        .fixedSize()
                        .frame(width: 13, alignment: column >= weeks.count - 2 ? .trailing : .leading)
                }
            }
            .accessibilityHidden(true)
            ForEach(0..<7, id: \.self) { row in
                HStack(spacing: 3) {
                    ForEach(weeks.indices, id: \.self) { column in
                        let date = weeks[column][row]
                        cell(date, doseDayLook(levelOf(date), taken: takenOn[date] ?? 0), describe).id(date) // TWIN: Android IntakeHeatmap key(date).
                    }
                }
            }
        }
    }

    @ViewBuilder private func cell(_ date: String, _ look: DoseDayLook, _ describe: (String, DoseDayLook) -> String) -> some View {
        if date < start || date > today {
            Color.clear.frame(width: 13, height: 13)
        } else {
            let description = describe(date, look)
            let ringed = date == selected || focusedDate == date
            let square = RoundedRectangle(cornerRadius: 3).fill(look.fill)
                .overlay(RoundedRectangle(cornerRadius: 3).strokeBorder(ringed ? Color.brandForeground : look.line, lineWidth: ringed ? 2 : 1))
                .frame(width: 13, height: 13)
            if let onDayTap {
                Button {
                    activeDate = date
                    onDayTap(date)
                } label: { square.contentShape(Rectangle()) }
                .buttonStyle(.plain)
                .accessibilityLabel(description)
                .accessibilityAddTraits(date == selected ? .isSelected : [])
                .accessibilityIdentifier("date-\(date)")
                .focusable((activeDate ?? today) == date)
                .focused($focusedDate, equals: date)
                .modifier(DateGridKeys { key in
                    let next = dateGridMove(date, key, "heatmap", start, today, 1)
                    activeDate = next
                    focusedDate = next
                })
            } else {
                square.accessibilityElement().accessibilityLabel(description)
            }
        }
    }
}

/// What was recorded on the selected day. Looking writes nothing; removing an entry asks first.
struct DoseDayCard: View {
    let date: String
    let today: String
    let personName: String
    let supplement: SupplementOut
    let history: LoadState<[SupplementIntakeOut]>
    let editable: Bool
    let busy: Bool
    let error: String?
    let onRemove: (String) -> Void
    /// Day before and day after, for the small grid; nil at either end.
    var steps = false
    var onPrevious: (() -> Void)? = nil
    var onNext: (() -> Void)? = nil
    @State private var removalId: String?

    private var rows: [SupplementIntakeOut] {
        (history.value ?? []).filter { $0.taken_on == date }.sorted { ($0.taken_at ?? "") < ($1.taken_at ?? "") }
    }
    private var removing: SupplementIntakeOut? { rows.first { $0.id == removalId } }

    private func description(_ row: SupplementIntakeOut) -> String {
        let time = regimenInspectionTime(row.taken_at)
        return regimenRemovalDescription(time: time, person: personName, item: supplement.name, date: date, amount: row.dose,
            position: (rows.firstIndex { $0.id == row.id } ?? 0) + 1, count: rows.count,
            duplicate: rows.filter { regimenInspectionTime($0.taken_at) == time }.count > 1,
            skipped: !row.isTaken)
    }

    private func line(_ row: SupplementIntakeOut) -> String {
        let dose = (row.dose ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return [row.isTaken ? "" : "Skipped", regimenInspectionTime(row.taken_at), dose].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    private var heading: String {
        (date == today ? "Today, " : "") + fmtDayHeading(date, includeYear: date.prefix(4) != today.prefix(4))
    }

    private var summary: String {
        switch history {
        case .loading: return "Loading dose history…"
        case .failed: return "Dose history is unavailable for this day."
        case .loaded(let all): return doseDaySummary(supplement, rows, date, outside: outsideRegimen(supplement, effectiveStart(supplement, all, fallback: today), date), today: today)
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(heading).font(.headline)
                    MutedText(summary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityElement(children: .combine)
                .accessibilityAddTraits(.updatesFrequently)
                if steps {
                    step("chevron.left", "Day before", onPrevious)
                    step("chevron.right", "Day after", onNext)
                }
            }
            ForEach(rows) { row in
                Divider().padding(.top, row.id == rows.first?.id ? 12 : 0)
                HStack {
                    Text(line(row)).frame(maxWidth: .infinity, alignment: .leading)
                    if editable {
                        Button("Remove") { removalId = row.id }
                            .frame(minHeight: 44)
                            .disabled(busy)
                            .accessibilityLabel(description(row))
                    }
                }
                .frame(minHeight: 48)
            }
            if let error { Text(error).foregroundStyle(toneColor(.CLAY)).accessibilityAddTraits(.updatesFrequently) }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .overlay(RoundedRectangle(cornerRadius: 18).strokeBorder(Color.brandBorder, lineWidth: 1))
        .onChange(of: date) { _, _ in removalId = nil }
        .alert("Remove this entry?", isPresented: Binding(get: { removing != nil }, set: { if !$0 { removalId = nil } }), presenting: removing) { row in
            Button("Remove this entry", role: .destructive) {
                if editable && !busy && rows.contains(where: { $0.id == row.id }) { onRemove(row.id) }
            }.disabled(busy || !editable)
            Button("Go back", role: .cancel) {}
        } message: { row in Text(description(row)) }
    }

    private func step(_ icon: String, _ label: String, _ action: (() -> Void)?) -> some View {
        Button { action?() } label: {
            Image(systemName: icon)
                .frame(width: 44, height: 44)
                .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Color.brandBorder, lineWidth: 1))
        }
        .disabled(action == nil)
        .accessibilityLabel(label)
    }
}

/// One item's recorded doses: the last five weeks as a calendar, or a longer range as small
/// squares, and what was recorded on the selected day.
struct DoseHistorySheet: View {
    let repo: DossierMDRepository
    let familyId: String
    let editable: Bool
    let supplement: SupplementOut
    let personName: String
    let onDismiss: () -> Void
    let onChanged: () -> Void

    @State private var refresh = 0
    @State private var busy = false
    @State private var selectedDate: String?
    @State private var removalError: String?
    @State private var removalTask: Task<Void, Never>?
    @State private var active = true
    @State private var intakes: LoadState<IntakeHistoryRead> = .loading
    @State private var refreshError: String?
    @State private var range = "5w"

    private var list: [SupplementIntakeOut] { intakes.value?.rows ?? [] }
    private var coverage: IntakeCoverage? { intakes.value?.coverage }
    private var known: Bool { intakes.value != nil && refreshError == nil }

    /// The item's own day, which can be ahead of the account's: a dose filed on it shows here.
    private var todayStr: String { scheduleDayOf(supplement, today()) }
    /// A day outside the range shown gives way to today.
    private var selected: String {
        guard let selectedDate, selectedDate >= windowStart, selectedDate <= todayStr else { return todayStr }
        return selectedDate
    }

    private var windowStart: String {
        let first = effectiveStart(supplement, list, fallback: todayStr)
        return min(doseHistoryStart(range, todayStr) ?? first, todayStr)
    }
    private var requestStart: String {
        // With no start date the first dose ever taken is the start, so every range reads back to it.
        guard let started = supplement.started_on else { return "1900-01-01" }
        return min(doseHistoryStart(range, todayStr) ?? started, todayStr)
    }

    private func dayKnown(_ day: String) -> Bool { known && coverage?.contains(day) != false }

    private func lookOf() -> (String) -> DoseDayLook {
        let levelOf = intakeLevelOf(supplement, list, todayStr, dayKnown: { dayKnown($0) })
        let takenOn = Dictionary(grouping: list.filter(\.isTaken), by: { $0.taken_on }).mapValues { $0.count }
        return { doseDayLook(levelOf($0), taken: takenOn[$0] ?? 0) }
    }

    /// Only confirmation supplies an id. Offline removal is never queued.
    private func removeEntry(_ id: String) {
        guard editable, !busy, !OfflineState.shared.offline, known else { return }
        let generation = repo.tokens.formEpoch()
        busy = true; removalError = nil
        removalTask = Task { @MainActor in
            let result = await runFormWrite(key: id, failure: "Could not remove this entry. Try again.") { _ in
                try await repo.api.deleteSupplementIntake(familyId, id)
            }
            guard !Task.isCancelled, active, repo.tokens.formEpoch() == generation else { return }
            busy = false; removalError = result
            if result == nil { refresh += 1; onChanged() }
        }
    }

    var body: some View {
        let look = lookOf()
        let start = windowStart
        let length = max(daysBetweenIso(start, todayStr), 0)
        let days: [(day: String, look: DoseDayLook)] = (0...length).map { offset in
            let day = suppAddDaysIso(start, offset)
            return (day, look(day))
        }
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 14) {
                        HStack {
                            MutedText("Dose history · \(personName)").frame(maxWidth: .infinity, alignment: .leading)
                            MenuPicker(label: "Time range", showLabel: false, options: DOSE_HISTORY_RANGES, selected: range, onSelect: { range = $0 })
                        }
                        leading(days, start)
                        history(days, start, look)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(supplement.name)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close", action: onDismiss)
                        .fontWeight(.semibold)
                }
            }
        }
        .presentationDetents([.large])
        .onAppear { active = true }
        .onDisappear { active = false; removalTask?.cancel() }
        .onChange(of: selected) { _, _ in removalError = nil }
        .retainedLoadTask(identity: "\(familyId)|\(supplement.id)|\(requestStart)|\(todayStr)", id: refresh, into: $intakes, refreshError: $refreshError) { [repo] in
            try await repo.supplementIntakesCovered(familyId, supplement.id, start: requestStart, end: todayStr)
        }
    }

    private var asNeeded: Bool { scheduleOf(supplement, todayStr).pattern == "as_needed" }

    @ViewBuilder private func leading(_ days: [(day: String, look: DoseDayLook)], _ start: String) -> some View {
        if intakes.isLoading {
            MutedText("Loading dose history…")
        } else if !known {
            SectionReadError(message: "Dose history is unavailable. Try again.", onRetry: { refresh += 1 })
        } else {
            let skipped = list.filter { !$0.isTaken && $0.taken_on >= start }.count
            let summary = doseHistorySummary(days, asNeeded: asNeeded, skipped: skipped, today: todayStr)
            VStack(alignment: .leading, spacing: 2) {
                Text(summary.figure).font(.largeTitle.weight(.medium)).foregroundStyle(Color.brandForeground)
                if let caption = summary.caption { MutedText(caption) }
            }
            .accessibilityElement(children: .combine)
        }
    }

    @ViewBuilder private func history(_ days: [(day: String, look: DoseDayLook)], _ start: String, _ look: @escaping (String) -> DoseDayLook) -> some View {
        let calendar = range == "5w"
        let unknown = known && days.contains { $0.look == .unknown }
        if calendar {
            DoseCalendar(supplement: supplement, intakes: list, start: start, today: todayStr, selected: selected,
                         lookOf: look, personName: personName, onSelect: { selectedDate = $0 })
        } else {
            IntakeHeatmap(supplement: supplement, intakes: list, windowStart: start, today: todayStr,
                          onDayTap: { selectedDate = $0 }, dayKnown: { dayKnown($0) }, personName: personName, selected: selected)
        }
        DoseHistoryKey(asNeeded: asNeeded, off: !calendar, unknown: unknown)
        if unknown, let coverage {
            MutedText("This phone holds doses from \(fmtDate(coverage.start)) to \(fmtDate(coverage.end)). Other days are not counted.")
        }
        DoseDayCard(date: selected, today: todayStr, personName: personName, supplement: supplement, history: dayHistory,
                    editable: editable && !OfflineState.shared.offline, busy: busy, error: removalError, onRemove: removeEntry,
                    steps: !calendar,
                    onPrevious: selected > start ? { selectedDate = suppAddDaysIso(selected, -1) } : nil,
                    onNext: selected < todayStr ? { selectedDate = suppAddDaysIso(selected, 1) } : nil)
        if !calendar && known { EarlierDoseDays(days: days, intakes: list, today: todayStr) }
    }

    private var dayHistory: LoadState<[SupplementIntakeOut]> {
        if intakes.isLoading { return .loading }
        return dayKnown(selected) ? .loaded(list) : .failed("Dose history unavailable")
    }
}

/// The fortnight before today, newest first, with each day's times and recorded amounts.
private struct EarlierDoseDays: View {
    let days: [(day: String, look: DoseDayLook)]
    let intakes: [SupplementIntakeOut]
    let today: String

    var body: some View {
        let byDay = Dictionary(grouping: intakes, by: { $0.taken_on })
        let earlier = days.reversed().filter { $0.day != today && (byDay[$0.day] != nil || $0.look == .missed) }.prefix(14).map(\.day)
        if !earlier.isEmpty {
            VStack(alignment: .leading, spacing: 0) {
                SectionLabel("Earlier days").padding(.bottom, 6)
                ForEach(earlier, id: \.self) { day in
                    Divider()
                    HStack(alignment: .firstTextBaseline, spacing: 12) {
                        Text("\(fmtWeekdayName(LocalDate.parse(day)?.dayOfWeek ?? 1)) \(day.prefix(4) == today.prefix(4) ? fmtShortDate(day) : fmtDate(day))").font(.subheadline)
                        MutedText(byDay[day].map(intakeHistoryDetail) ?? "Missed")
                            .multilineTextAlignment(.trailing)
                            .frame(maxWidth: .infinity, alignment: .trailing)
                    }
                    .padding(.vertical, 10)
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }
}
