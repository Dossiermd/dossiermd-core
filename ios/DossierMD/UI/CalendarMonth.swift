import SwiftUI

// Port of android ui/CalendarMonth.kt — keep in lockstep (see ios/PORTING.md).
//
// Foundation has no civil-date type, so this file also defines `LocalDate` / `YearMonth`
// — minimal java.time parity types (proleptic Gregorian, pure epoch-day math, no time
// zone) so the recurrence expansion below stays byte-for-byte with the Kotlin/web twins.
// Shared by Percentiles.swift / Screening.swift exactly as java.time is on Android.

/// Minimal `java.time.LocalDate` twin: an ISO civil date with the arithmetic the ported
/// logic needs (`parse`/`toString` "YYYY-MM-DD", plusDays/Weeks/Months/Years with java.time
/// end-of-month clamping, ISO `dayOfWeek` Mon=1..Sun=7, `toEpochDay`).
struct LocalDate: Hashable, Comparable, CustomStringConvertible {
    let year: Int
    let month: Int // 1..12
    let day: Int // 1..31

    init(year: Int, month: Int, day: Int) {
        self.year = year
        self.month = month
        self.day = day
    }

    /// Strict "YYYY-MM-DD"; nil on anything unparseable (the Kotlin call sites all
    /// wrap `LocalDate.parse` in `runCatching`).
    static func parse(_ s: String) -> LocalDate? {
        let parts = s.split(separator: "-", omittingEmptySubsequences: false)
        guard parts.count == 3,
              let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2]),
              (1...12).contains(m), d >= 1, d <= daysInMonth(y, m) else { return nil }
        return LocalDate(year: y, month: m, day: d)
    }

    /// Today in the ACCOUNT's zone (Android `todayDate()` parity).
    ///
    /// The zone is a defaulted parameter so every existing `LocalDate.now()` call site moves
    /// with it and none has to change. It used to read `Calendar.current`, i.e. the device.
    static func now(in zone: TimeZone = displayZone()) -> LocalDate {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = zone
        let c = cal.dateComponents([.year, .month, .day], from: Date())
        return LocalDate(year: c.year ?? 1970, month: c.month ?? 1, day: c.day ?? 1)
    }

    static func ofEpochDay(_ epochDay: Int) -> LocalDate {
        let (y, m, d) = civilFromDays(epochDay)
        return LocalDate(year: y, month: m, day: d)
    }

    var toEpochDay: Int { daysFromCivil(year, month, day) }

    /// ISO day-of-week: Mon=1 .. Sun=7 (java `dayOfWeek.value` parity).
    var dayOfWeek: Int { (((toEpochDay + 3) % 7) + 7) % 7 + 1 }

    var dayOfMonth: Int { day }

    func plusDays(_ n: Int) -> LocalDate { LocalDate.ofEpochDay(toEpochDay + n) }
    func minusDays(_ n: Int) -> LocalDate { plusDays(-n) }
    func plusWeeks(_ n: Int) -> LocalDate { plusDays(n * 7) }

    /// java.time semantics: day-of-month clamps to the target month's length.
    func plusMonths(_ n: Int) -> LocalDate {
        let total = year * 12 + (month - 1) + n
        let y = floorDiv(total, 12)
        let m = total - y * 12 + 1
        return LocalDate(year: y, month: m, day: min(day, daysInMonth(y, m)))
    }

    func plusYears(_ n: Int) -> LocalDate {
        let y = year + n
        return LocalDate(year: y, month: month, day: min(day, daysInMonth(y, month)))
    }

    func isBefore(_ other: LocalDate) -> Bool { self < other }
    func isAfter(_ other: LocalDate) -> Bool { other < self }

    var description: String { String(format: "%04d-%02d-%02d", year, month, day) }

    static func < (lhs: LocalDate, rhs: LocalDate) -> Bool {
        (lhs.year, lhs.month, lhs.day) < (rhs.year, rhs.month, rhs.day)
    }
}

/// Minimal `java.time.YearMonth` twin — just what `MonthGrid` needs.
struct YearMonth: Hashable {
    let year: Int
    let month: Int // 1..12

    static func from(_ date: LocalDate) -> YearMonth { YearMonth(year: date.year, month: date.month) }

    func atDay(_ day: Int) -> LocalDate { LocalDate(year: year, month: month, day: day) }

    func plusMonths(_ n: Int) -> YearMonth {
        let total = year * 12 + (month - 1) + n
        let y = floorDiv(total, 12)
        return YearMonth(year: y, month: total - y * 12 + 1)
    }

    func minusMonths(_ n: Int) -> YearMonth { plusMonths(-n) }
}

/// Whole years between two dates (java `Period.between(b, t).years` parity).
func yearsBetween(_ b: LocalDate, _ t: LocalDate) -> Int {
    var years = t.year - b.year
    if (t.month, t.day) < (b.month, b.day) { years -= 1 }
    return years
}

// Howard Hinnant's civil-from-days / days-from-civil (proleptic Gregorian) — the same
// math java.time uses, so epoch days match exactly.
private func daysFromCivil(_ y0: Int, _ m: Int, _ d: Int) -> Int {
    let y = y0 - (m <= 2 ? 1 : 0)
    let era = (y >= 0 ? y : y - 399) / 400
    let yoe = y - era * 400
    let doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy
    return era * 146097 + doe - 719468
}

private func civilFromDays(_ z0: Int) -> (Int, Int, Int) {
    let z = z0 + 719468
    let era = (z >= 0 ? z : z - 146096) / 146097
    let doe = z - era * 146097
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365
    let y = yoe + era * 400
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100)
    let mp = (5 * doy + 2) / 153
    let d = doy - (153 * mp + 2) / 5 + 1
    let m = mp + (mp < 10 ? 3 : -9)
    return (y + (m <= 2 ? 1 : 0), m, d)
}

private func daysInMonth(_ y: Int, _ m: Int) -> Int {
    switch m {
    case 1, 3, 5, 7, 8, 10, 12: return 31
    case 4, 6, 9, 11: return 30
    default: return isLeapYear(y) ? 29 : 28
    }
}

private func isLeapYear(_ y: Int) -> Bool { (y % 4 == 0 && y % 100 != 0) || y % 400 == 0 }

private func floorDiv(_ a: Int, _ b: Int) -> Int {
    let q = a / b
    return (a % b != 0 && (a < 0) != (b < 0)) ? q - 1 : q
}

// The recurring "do this" nudge types are `REMINDER_EVENT_TYPES` (RemindersScreen.swift — the
// canonical list shared with the Reminders page and the backend's SELF_LOG_REMINDER_TYPES).
// They're the ones that pile up on every day: hidden in the past when the unit's "hide past
// reminders" setting is on, collapsed into one summary chip in the future (see
// routineChipLabel), and dropped entirely by the Reminders toggle. Mirrors the web CalendarWidget.

// How many event lines a day cell shows before overflowing into "+N more".
private let CELL_ROWS = 3

/// The one-line summary a day's routine nudges collapse into. A 16-supplement stack repeating
/// daily would otherwise fill every future cell with "Take …" rows and bury the one appointment
/// behind "+15 more" — the calendar's job is to show what's *unusual* about a day, so the routine
/// part gets one chip and real events (appointments, tests, classes, vaccinations) always render
/// individually. Twin of the web `routineChipLabel` in CalendarWidget.tsx.
private func routineChipLabel(_ events: [EventOut]) -> String {
    let noun = events.allSatisfy { $0.event_type == "supplement" } ? "dose" : "reminder"
    return "\(events.count) \(noun)\(events.count == 1 ? "" : "s")"
}

/// The dates a (possibly recurring) event falls on within [start, end] inclusive — so
/// a daily reminder shows on every day of a month view, a weekly one on each chosen
/// weekday, etc. A one-off yields just its own date if in range. Occurrences run
/// forward from `scheduled_for`, honouring specific weekdays (`recurrence_weekdays`,
/// Mon=0..Sun=6 CSV, weekly only), `recurrence_until`, and `recurrence_count`. Capped
/// to avoid runaway loops. Twin: web/src/lib/schedule.ts ↔ Android ui/CalendarMonth.kt.
/// Mirrors app/services/schedule.py add_interval/next_occurrence_date: clamp from
/// the PREVIOUS occurrence, include the current date, and count it as remaining.
func occurrencesInRange(_ event: EventOut, _ start: LocalDate, _ end: LocalDate) -> [LocalDate] {
    guard let anchor = LocalDate.parse(event.scheduled_for) else { return [] }
    var out: [LocalDate] = []
    let interval = event.recurrence_interval ?? 0
    let unit = event.recurrence_unit

    if interval <= 0 || unit == nil {
        if !anchor.isBefore(start) && !anchor.isAfter(end) { out.append(anchor) }
        return out
    }

    let until = event.recurrence_until.flatMap { LocalDate.parse($0) }
    let maxCount = event.recurrence_count ?? Int.max
    let hardCap = 750 // safety bound on iterations

    let weekdays = unit == "week" ? Set((event.recurrence_weekdays ?? "").split(separator: ",")
        .compactMap { Int($0.trimmingCharacters(in: .whitespacesAndNewlines)) }
        .filter { (0...6).contains($0) }).sorted() : []
    let iterationCap = weekdays.isEmpty ? hardCap : hardCap * 7
    let weekdayEnd = anchor.plusDays(hardCap * 7) // preserve the weekday scan's horizon

    var cursor = anchor
    var k = 0
    while k < iterationCap && !cursor.isAfter(end) && k < maxCount {
        if !weekdays.isEmpty && !cursor.isBefore(weekdayEnd) { break }
        if k > 0, let until, cursor.isAfter(until) { break }
        if !cursor.isBefore(start) && !cursor.isAfter(end) { out.append(cursor) }
        switch unit {
        case "day": cursor = cursor.plusDays(interval)
        case "week":
            let dow = cursor.dayOfWeek - 1 // Mon=0
            if let later = weekdays.first(where: { $0 > dow }) {
                cursor = cursor.plusDays(later - dow)
            } else if let first = weekdays.first {
                cursor = cursor.minusDays(dow).plusWeeks(interval).plusDays(first)
            } else {
                cursor = cursor.plusWeeks(interval)
            }
        case "month": cursor = cursor.plusMonths(interval)
        case "year": cursor = cursor.plusYears(interval)
        default: return out
        }
        k += 1
    }
    return out
}

private struct DayListSelection: Identifiable {
    let date: LocalDate
    var id: String { date.description }
}

/// Dates (inclusive) whose events are read for a month grid.
struct CalendarGridWindow: Equatable {
    let start: LocalDate
    let end: LocalDate
}

/// The Monday on which `month`'s 42-cell grid starts.
private func calendarGridStart(_ month: YearMonth) -> LocalDate {
    let first = month.atDay(1)
    return first.minusDays(first.dayOfWeek - 1)
}

/// The window to read for `month`'s grid, or nil when the default event read already holds it:
/// the server answers that one from 366 days before its UTC today, with every coming event. Two
/// days are given up because the account's day and the UTC day can differ by one. Web always reads
/// its visible window (`gridWindow` in components/CalendarWidget.tsx), which shows the same months.
/// Twin: Android ui/CalendarMonth.kt.
func calendarGridWindow(_ month: YearMonth, _ today: LocalDate) -> CalendarGridWindow? {
    let first = calendarGridStart(month)
    guard first.isBefore(today.minusDays(364)) else { return nil }
    return CalendarGridWindow(start: first, end: first.plusDays(41))
}

/// Month calendar grid mirroring the web `CalendarWidget`: 7-col Monday-start weeks,
/// prev/next/today nav, per-day event dots coloured per member (seeded on the avatar
/// hue), a "+N more" overflow that opens that day's full list, and tapping any event
/// fires `onEventClick` — the caller routes that into the shared `EventDetailDialog`,
/// so the grid never duplicates the event-mutation wiring. Recurring events expand
/// across the visible month via `occurrencesInRange`; past occurrences of recurring
/// reminders are hidden when `hidePast` is on, and a day's remaining routine nudges
/// collapse into ONE summary chip ("8 doses") that opens the same day list.
struct MonthGrid: View {
    @Environment(\.regimenDisplay) private var regimenDisplay
    let events: [EventOut]
    let members: [MemberDto]
    let hidePast: Bool
    let today: LocalDate
    let onEventClick: (EventOut) -> Void

    @State private var ownMonth: YearMonth
    // Hoisted by a caller that reads the visible month's events.
    private let month: Binding<YearMonth>?
    // Why this month's events are not known yet; said in place of a day's count.
    private let readMessage: String?
    private var cursor: YearMonth {
        get { month?.wrappedValue ?? ownMonth }
        nonmutating set {
            if let month { month.wrappedValue = newValue } else { ownMonth = newValue }
        }
    }
    @State private var dayList: DayListSelection?
    @State private var activeDate: String
    @FocusState private var focusedDate: String?
    @AccessibilityFocusState private var accessibleDate: String?
    // The Reminders toggle hides every recurring "do this" nudge (measurement/supplement/sleep).
    @State private var showReminders = true

    init(
        events: [EventOut],
        members: [MemberDto],
        hidePast: Bool,
        today: LocalDate,
        month: Binding<YearMonth>? = nil,
        readMessage: String? = nil,
        onEventClick: @escaping (EventOut) -> Void
    ) {
        self.events = events
        self.members = members
        self.hidePast = hidePast
        self.today = today
        self.onEventClick = onEventClick
        self.month = month
        self.readMessage = readMessage
        _ownMonth = State(initialValue: YearMonth.from(today))
        // The month can outlive this grid, so the date keys start from may not be today.
        let start = calendarGridStart(month?.wrappedValue ?? YearMonth.from(today))
        _activeDate = State(initialValue: dateGridFallback(
            today.description, start.description, start.plusDays(41).description))
    }

    private func dayCount(_ rows: [EventOut]) -> String {
        readMessage ?? "\(rows.count) event\(rows.count == 1 ? "" : "s")"
    }

    private func nameOf(_ id: String) -> String {
        members.first(where: { $0.id == id })?.display_name ?? "Someone"
    }

    // Expand every (possibly recurring) event into the days it falls on within the grid.
    private func buildByDay(_ rangeStart: LocalDate, _ rangeEnd: LocalDate) -> [LocalDate: [EventOut]] {
        var map: [LocalDate: [EventOut]] = [:]
        for e in events {
            if !showReminders && REMINDER_EVENT_TYPES.contains(e.event_type) { continue }
            // Only the *active* (scheduled) occurrence expands across future days. Resolved
            // occurrences are history — show each once on its own date, or they'd duplicate.
            var occ: [LocalDate]
            if e.status == "scheduled" {
                occ = occurrencesInRange(e, rangeStart, rangeEnd)
            } else if let d = LocalDate.parse(e.scheduled_for),
                      !d.isBefore(rangeStart), !d.isAfter(rangeEnd) {
                occ = [d]
            } else {
                occ = []
            }
            // Hide past reminder occurrences when the setting is on — keeps the calendar
            // forward-looking and stops daily nudges painting every elapsed day.
            if hidePast && REMINDER_EVENT_TYPES.contains(e.event_type) {
                occ = occ.filter { !$0.isBefore(today) }
            }
            for d in occ { map[d, default: []].append(e) }
        }
        return map
    }

    private var monthHeading: some View {
        Text(fmtCalendarHeading(cursor.atDay(1).description)).font(.headline)
    }

    private var monthControls: some View {
        HStack {
            Button { showReminders.toggle() } label: {
                Image(systemName: showReminders ? "bell.fill" : "bell")
                    .foregroundStyle(showReminders ? Color.brandPrimary : Color.brandMutedFg)
            }
            .accessibilityLabel(showReminders ? "Hide reminders" : "Show reminders")
            Button("Today") { cursor = YearMonth.from(today) }
            Button { cursor = cursor.minusMonths(1) } label: { Image(systemName: "chevron.left") }
                .accessibilityLabel("Previous month")
            Button { cursor = cursor.plusMonths(1) } label: { Image(systemName: "chevron.right") }
                .accessibilityLabel("Next month")
        }
    }

    var body: some View {
        // 42-cell (6-week) Monday-start grid covering the visible month.
        let gridStart = calendarGridStart(cursor)
        let cells = (0..<42).map { gridStart.plusDays($0) }
        let byDay = buildByDay(cells.first!, cells.last!)

        VStack(alignment: .leading, spacing: 0) {
            RegimenDisplayFeedback(hasLinkedRegimen: byDay.values.contains { rows in rows.contains { $0.supplement_id != nil } })
            // TWIN: Android/web MonthGrid — move controls below the title before words squeeze.
            ViewThatFits(in: .horizontal) {
                HStack {
                    monthHeading.fixedSize()
                    Spacer(minLength: 8)
                    monthControls.fixedSize()
                }
                VStack(alignment: .leading, spacing: 8) {
                    monthHeading.fixedSize(horizontal: false, vertical: true)
                    monthControls.frame(maxWidth: .infinity, alignment: .trailing)
                }
            }
            .padding(.bottom, 8)

            // Each weekday chooses a fitting form; VoiceOver always receives the full name.
            HStack(spacing: 0) {
                ForEach(1...7, id: \.self) { weekday in
                    let day = fmtWeekdayName(weekday, short: false)
                    ViewThatFits(in: .horizontal) {
                        Text(String(day.prefix(3))).fixedSize()
                        Text(String(day.prefix(1))).fixedSize()
                    }
                    .font(.caption2.weight(.medium))
                    .foregroundStyle(Color.brandMutedFg)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel(day)
                    .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)
                }
            }

            // Six weeks of seven day cells. Every date remains accessible to VoiceOver.
            ForEach(0..<6, id: \.self) { week in
                HStack(spacing: 0) {
                    ForEach(0..<7, id: \.self) { dow in
                        let d = cells[week * 7 + dow]
                        DayCell(
                            date: d,
                            inMonth: d.month == cursor.month,
                            isToday: d == today,
                            dayEvents: byDay[d] ?? [],
                            today: today,
                            accentFor: { e in memberAccentColor(nameOf(e.member_id)) },
                            onMore: { activeDate = d.description; dayList = DayListSelection(date: d) }
                        )
                        .accessibilityLabel("\(fmtDate(d.description)) — \(dayCount(byDay[d] ?? []))" +
                            (byDay[d] ?? []).map { " · \(nameOf($0.member_id)): \(regimenDisplay($0).title)" }.joined())
                        .accessibilityIdentifier("date-\(d.description)")
                        .focusable(activeDate == d.description)
                        .focused($focusedDate, equals: d.description)
                        .accessibilityFocused($accessibleDate, equals: d.description)
                        .overlay(Rectangle().stroke(focusedDate == d.description ? Color.primary : Color.clear, lineWidth: 2))
                        .modifier(DateGridKeys { key in
                            let next = dateGridMove(d.description, key, "month", cells.first!.description, cells.last!.description, 1)
                            activeDate = next
                            if key.hasPrefix("Page"), let day = LocalDate.parse(next) { cursor = YearMonth.from(day) }
                            focusedDate = next
                        })
                        // TWIN: Android MonthGrid key(d); dates own their focus nodes across pages.
                        .id(d.description)
                    }
                }
            }
        }
        .onChange(of: cursor) { _, _ in
            let start = calendarGridStart(cursor)
            activeDate = dateGridFallback(activeDate, start.description, start.plusDays(41).description)
            if focusedDate != nil { focusedDate = activeDate }
            if accessibleDate != nil { accessibleDate = activeDate }
            // TWIN: Android DateGridAnnouncement / web MonthGrid sr-only status — no visible text.
            let rangeAnnouncement = "Visible dates: \(fmtDate(start.description)) to \(fmtDate(start.plusDays(41).description)). Active date: \(fmtDate(activeDate))."
            UIAccessibility.post(notification: .announcement, argument: rangeAnnouncement)
        }
        // All dates inspect without acting on an event; actions are in this agenda only.
        .sheet(item: $dayList, onDismiss: { focusedDate = activeDate; accessibleDate = activeDate }) { dl in
            // Read from the current events: a day opened while its month loads fills in.
            let dayEvents = dayListOrder(byDay[dl.date] ?? [])
            VStack(alignment: .leading, spacing: 8) {
                Text(fmtDayHeading(dl.date.description, includeYear: true)).font(.headline)
                MutedText(dayCount(dayEvents))
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 4) {
                        ForEach(dayEvents, id: \.id) { e in
                            Button {
                                dayList = nil
                                onEventClick(e)
                            } label: {
                                HStack(spacing: 8) {
                                    Dot(memberAccentColor(nameOf(e.member_id)))
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text(regimenDisplay(e).title).foregroundStyle(Color.primary)
                                        if regimenDisplay(e).keptPrivate { Text("Kept private").font(.caption) }
                                        MutedText(
                                            [
                                                nameOf(e.member_id),
                                                e.event_type.replaceFirstCharUppercase(),
                                                e.scheduled_time.flatMap { $0.isEmpty ? nil : fmtTime($0) },
                                            ]
                                            .compactMap { $0 }
                                            .joined(separator: " · ")
                                        )
                                    }
                                    Spacer()
                                }
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                Button("Go back") { dayList = nil }
                    .frame(maxWidth: .infinity, alignment: .trailing)
            }
            .padding()
            .presentationDetents([.medium, .large])
        }
    }
}

// TWIN: Android ui/DateGrid.kt. Fit within the cell, shrinking only as far as needed
// with an unscaled 11-point floor; let the badge grow vertically with Dynamic Type.
struct DateGridDayNumber: View {
    let dayOfMonth: Int
    let isToday: Bool
    let color: Color
    @ScaledMetric(relativeTo: .caption2) private var numeralSize = 11.0

    var body: some View {
        Text(String(dayOfMonth))
        .font(.system(size: numeralSize, weight: isToday ? .semibold : .regular))
        .lineLimit(1)
        .minimumScaleFactor(min(1, 11 / numeralSize))
        .allowsTightening(true)
        .fixedSize(horizontal: false, vertical: true)
        .foregroundStyle(color)
        .frame(minWidth: 20, minHeight: 20)
        .background(isToday ? Color.brandPrimary : Color.clear, in: Circle())
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// A day's list in its cell's order: real events, then the collapsed routine nudges.
private func dayListOrder(_ events: [EventOut]) -> [EventOut] {
    events.filter { !REMINDER_EVENT_TYPES.contains($0.event_type) }
        + events.filter { REMINDER_EVENT_TYPES.contains($0.event_type) }
}

private struct DayCell: View {
    @Environment(\.regimenDisplay) private var regimenDisplay
    let date: LocalDate
    let inMonth: Bool
    let isToday: Bool
    let dayEvents: [EventOut]
    let today: LocalDate
    let accentFor: (EventOut) -> Color
    let onMore: () -> Void
    @ScaledMetric(relativeTo: .caption2) private var summaryMinimumWidth = 32.0

    var body: some View {
        // Real events (appointments, tests, classes, vaccinations) render individually; the day's
        // routine dose/log nudges collapse into one chip below them, which takes one of the cell's
        // lines so the cell never grows.
        let routine = dayEvents.filter { REMINDER_EVENT_TYPES.contains($0.event_type) }
        let real = dayEvents.filter { !REMINDER_EVENT_TYPES.contains($0.event_type) }
        let shown = Array(real.prefix(routine.isEmpty ? CELL_ROWS : CELL_ROWS - 1))
        let extra = real.count - shown.count
        Button { onMore() } label: {
        VStack(alignment: .leading, spacing: 0) {
            DateGridDayNumber(dayOfMonth: date.dayOfMonth, isToday: isToday,
                color: isToday ? calendarTodayNumberColor : (inMonth ? Color.primary : Color.brandMutedFg))
            ForEach(shown, id: \.id) { e in
                // Overdue is per-occurrence (this cell's date), so future repeats of an
                // overdue series don't all render red.
                let over = e.status == "scheduled" && date.isBefore(today)
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 3) {
                        Dot(accentFor(e), size: 6)
                        Text(regimenDisplay(e).title + (regimenDisplay(e).keptPrivate ? " · Kept private" : ""))
                            .font(.system(size: 10))
                            .lineLimit(1)
                            .truncationMode(.tail)
                            .foregroundStyle(
                                e.status == "completed" ? Color.brandMutedFg
                                    : (over ? Color.brandDestructive : Color.primary)
                            )
                    }
                    .padding(.horizontal, 2)
                    .padding(.vertical, 1)
                    .frame(minWidth: summaryMinimumWidth, idealWidth: summaryMinimumWidth, alignment: .leading)
                    .contentShape(Rectangle())
                    Dot(accentFor(e), size: 6).padding(.horizontal, 2).padding(.vertical, 1)
                }
            }
            if extra > 0 {
                    ViewThatFits(in: .horizontal) {
                        Text("+\(extra) more").fixedSize()
                        Text("+\(extra)").fixedSize()
                        Dot(.brandPrimary, size: 6)
                    }
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(Color.brandPrimary)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel("+\(extra) more")
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 2)
            }
            if !routine.isEmpty {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 3) {
                        Image(systemName: "bell")
                            .font(.system(size: 8))
                        Text(routineChipLabel(routine))
                            .font(.system(size: 10, weight: .medium))
                            .lineLimit(1)
                            .truncationMode(.tail)
                    }
                    .foregroundStyle(Color.brandMutedFg)
                    .padding(.horizontal, 2)
                    .padding(.vertical, 1)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.brandMuted, in: RoundedRectangle(cornerRadius: 3))
                    .frame(minWidth: summaryMinimumWidth, idealWidth: summaryMinimumWidth, alignment: .leading)
                    .contentShape(Rectangle())
                    Image(systemName: "bell").font(.system(size: 8))
                        .foregroundStyle(Color.brandMutedFg).padding(.horizontal, 2).padding(.vertical, 1)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(2)
        .frame(maxWidth: .infinity, minHeight: 84, alignment: .topLeading)
        .background(inMonth ? Color.clear : calendarOutsideColor)
        .border(Color.brandBorder, width: 0.5)
        }
        .buttonStyle(.plain)
    }
}

private struct Dot: View {
    let color: Color
    let size: CGFloat

    init(_ color: Color, size: CGFloat = 8) {
        self.color = color
        self.size = size
    }

    var body: some View {
        Circle().fill(color).frame(width: size, height: size)
    }
}

private extension String {
    /// Kotlin `replaceFirstChar { it.uppercase() }`.
    func replaceFirstCharUppercase() -> String {
        isEmpty ? self : prefix(1).uppercased() + dropFirst()
    }
}
