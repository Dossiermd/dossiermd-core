import Foundation

/// Regimen overlay — turns a person's medication / supplement regimen into lanes drawn
/// beneath a measurement chart, so a reading can be read against what was being taken.
///
/// Twin of `web/src/lib/regimenOverlay.ts` and
/// `android/app/src/main/java/com/dossiermd/ui/RegimenOverlay.kt`. Golden vectors are pinned
/// identically in `DossierMDTests/TwinLogicTests.swift`, `regimenOverlay.test.ts` and
/// `TwinLogicTest.kt` — change one, change all three. Per-day targets come from the dose
/// schedule (`expectedDoses(scheduleOf(s))`, the UI/DoseSchedule.swift twin).
///
/// Days are anchored at noon in the display zone (`dayCell`), the same anchor the day-bucket
/// mapping uses, so a lane cell lines up with a day-grain chart point. Adherence levels
/// compare ISO date STRINGS and are therefore timezone-free.
///
/// This is DESCRIPTIVE, not inferential. A lane says "this was on the regimen", never "this
/// caused that" — the statistical claim lives in the MedChangeCard interrupted-time-series.

/// Render cap, not a fetch cap — the caller fetches once per member and clips here.
let DEFAULT_LANE_CAP = 5

/// Above this many visible days a per-day cell is sub-pixel, so cells switch to a weekly
/// density bar. Decided from the chart's VISIBLE window, never from the caller's preset.
let DOT_MAX_DAYS = 92.0

private let LANE_DAY_MS: Int64 = 86_400_000

enum LaneKind { case medication, supplement, doseLog, doseChange }

enum LaneLevel: String { case full, incomplete, off }

enum LaneMarkType { case start, stop, change, dose }

enum LaneDetail { case dots, density }

struct LaneSpan: Equatable {
    let start: Int64
    var end: Int64?
}

struct LaneMark: Equatable {
    let at: Int64
    let type: LaneMarkType
    let label: String
}

struct LaneDay: Equatable {
    let day: Int64
    let level: LaneLevel
}

struct RegimenLane: Equatable {
    /// Opaque and stable: "sup:<uuid>" | "dose:<kind>" | "changes". Never a label — this is
    /// what a device preference persists.
    let id: String
    let label: String
    let kind: LaneKind
    let spans: [LaneSpan]
    let marks: [LaneMark]
    /// nil when there is no schedule to be adherent to (as_needed).
    let days: [LaneDay]?
    let isPrivate: Bool
    /// True when the spans were inferred from the single mutable date pair rather than read
    /// from recorded history — the UI and the accessible text must say so.
    let approximate: Bool
}

struct RegimenInput {
    var supplements: [SupplementOut] = []
    var intakes: [SupplementIntakeOut] = []
    var doses: [DoseLogOut] = []
    var episodes: [EpisodeOut] = []
}

struct RegimenWindow {
    let startMs: Int64
    let endMs: Int64
}

struct BuildOptions {
    /// Fail closed. Only an `is_self` caller passes true; the archive viewer passes true
    /// deliberately, because a copy of record that omitted a medication would be lying.
    var includePrivate: Bool = false
    /// Epoch ms of "now".
    var nowMs: Int64
    var cap: Int = DEFAULT_LANE_CAP
}

private let laneUTC: TimeZone = TimeZone(identifier: "UTC")!

private func laneFormatter(_ format: String) -> DateFormatter {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.timeZone = laneUTC
    f.dateFormat = format
    return f
}

/// Noon of an ISO date in the display zone.
func dayCell(_ iso: String) -> Int64 {
    isoMillis(civilNoonIso(String(iso.prefix(10)))) ?? 0
}

/// The day an instant falls on in the display zone.
func isoDay(_ ms: Int64) -> String {
    isoDate(Date(timeIntervalSince1970: Double(ms) / 1000), in: displayZone())
}

/// Lanes for a chart showing `startMs`...`endMs`: what stands at noon of the first or last shown day is
/// moved onto the edge when that noon lies past it, so a chart that ends on a morning reading still
/// draws that day. A logged dose or a change keeps its real time.
func lanesInView(_ lanes: [RegimenLane], _ startMs: Int64, _ endMs: Int64) -> [RegimenLane] {
    let first = isoDay(startMs)
    let last = isoDay(endMs)
    func at(_ ms: Int64) -> Int64 {
        if ms > endMs && isoDay(ms) == last { return endMs }
        if ms < startMs && isoDay(ms) == first { return startMs }
        return ms
    }
    return lanes.map { lane in
        RegimenLane(
            id: lane.id, label: lane.label, kind: lane.kind,
            spans: lane.spans.map { LaneSpan(start: at($0.start), end: $0.end.map(at)) },
            marks: lane.marks.map { $0.type == .start || $0.type == .stop ? LaneMark(at: at($0.at), type: $0.type, label: $0.label) : $0 },
            days: lane.days?.map { LaneDay(day: at($0.day), level: $0.level) },
            isPrivate: lane.isPrivate, approximate: lane.approximate
        )
    }
}

func laneDetailFor(_ spanDays: Double) -> LaneDetail {
    spanDays <= DOT_MAX_DAYS ? .dots : .density
}

/// How one day reads. Same semantics as web `adherenceDayLevel` and Android's `levelOf`:
/// `off` covers outside the window, a non-dose day (target 0) with no dose, and TODAY still
/// in progress (a shortfall isn't a miss until the day is over). A non-dose day is never a
/// miss.
private func dayLevel(
    day: String,
    count: Int,
    target: Int,
    effStart: String,
    endedOn: String?,
    today: String
) -> LaneLevel {
    if day < effStart || (endedOn != nil && day > endedOn!) || day > today { return .off }
    if target == 0 { return count > 0 ? .full : .off }
    if count >= target { return .full }
    if day == today { return .off }
    return .incomplete
}

/// Inclusive ISO day range. Walks UTC midnights, so it is DST-proof by construction.
private func eachDay(_ fromIso: String, _ toIso: String) -> [String] {
    let f = laneFormatter("yyyy-MM-dd'T'HH:mm:ss'Z'")
    guard let startDate = f.date(from: "\(fromIso)T00:00:00Z"),
          let endDate = f.date(from: "\(toIso)T00:00:00Z") else { return [] }
    var out: [String] = []
    var t = Int64(startDate.timeIntervalSince1970 * 1000)
    let end = Int64(endDate.timeIntervalSince1970 * 1000)
    while t <= end && out.count < 4000 {
        out.append(isoDate(Date(timeIntervalSince1970: Double(t) / 1000), in: laneUTC))
        t += LANE_DAY_MS
    }
    return out
}

private func laneLabel(_ s: SupplementOut) -> String {
    guard let dose = s.dose else { return s.name }
    let amount = dose.truncatingRemainder(dividingBy: 1) == 0
        ? String(Int(dose))
        : String(dose)
    if let unit = s.dose_unit { return "\(s.name) \(amount) \(unit)" }
    return "\(s.name) \(amount)"
}

private func spansOf(
    _ s: SupplementOut,
    firstIntake: String?,
    lastIntake: String?
) -> (spans: [LaneSpan], approximate: Bool) {
    var spans: [LaneSpan]
    var approximate: Bool

    let recorded = s.spans ?? []
    if !recorded.isEmpty {
        spans = recorded.map { LaneSpan(start: dayCell($0.started_on), end: $0.ended_on.map(dayCell)) }
        approximate = false
    } else {
        // Rows from before the span history, and archives exported before it existed.
        guard let start = s.started_on ?? firstIntake else { return ([], true) }
        spans = [LaneSpan(start: dayCell(start), end: s.ended_on.map(dayCell))]
        approximate = true
    }

    // An item that is no longer active must never draw an open-ended bar running to today —
    // that would claim an exposure which stopped. With no recorded end, the last logged dose
    // is the best evidence of when it actually stopped; failing that, close at its own start.
    if !s.active, var last = spans.last, last.end == nil {
        last.end = lastIntake.map(dayCell) ?? last.start
        spans[spans.count - 1] = last
        approximate = true
    }
    return (spans, approximate)
}

private func overlaps(_ spans: [LaneSpan], _ win: RegimenWindow, _ nowMs: Int64) -> Bool {
    // By whole days: a span stands at noon, which a window ending now has not reached every morning.
    let first = isoDay(win.startMs)
    let last = isoDay(win.endMs)
    return spans.contains { sp in
        let end = sp.end ?? max(nowMs, win.startMs)
        return isoDay(end) >= first && isoDay(sp.start) <= last
    }
}

func buildRegimenLanes(
    _ input: RegimenInput,
    _ win: RegimenWindow,
    _ opts: BuildOptions
) -> [RegimenLane] {
    let todayIso = isoDay(opts.nowMs)

    // Per-supplement, per-day dose counts.
    var counts: [String: [String: Int]] = [:]
    for it in input.intakes where it.isTaken {
        let day = String(it.taken_on.prefix(10))
        counts[it.supplement_id, default: [:]][day, default: 0] += 1
    }

    var lanes: [RegimenLane] = []

    for s in input.supplements {
        let isPrivate = s.exclude_from_processing
        if isPrivate && !opts.includePrivate { continue }

        let dayCounts = counts[s.id] ?? [:]
        let intakeDays = dayCounts.keys.sorted()
        let (spans, approximate) = spansOf(s, firstIntake: intakeDays.first, lastIntake: intakeDays.last)
        if spans.isEmpty { continue }
        if !overlaps(spans, win, opts.nowMs) { continue }

        let label = laneLabel(s)
        var marks: [LaneMark] = []
        for sp in spans {
            marks.append(LaneMark(at: sp.start, type: .start, label: "Started \(label)"))
            if let end = sp.end {
                marks.append(LaneMark(at: end, type: .stop, label: "Stopped \(label)"))
            }
        }

        // Per-day cells wherever the schedule sets an expectation: its dose count on a dose
        // day, 0 (neutral, never a miss) on any other — so a weekly item is judged on its own
        // weekday, never as 1/7 a day. as_needed has nothing to be adherent to: no cells.
        let sched = scheduleOf(s, todayIso)
        var days: [LaneDay]?
        if sched.pattern != "as_needed" {
            let effStart = isoDay(spans[0].start)
            let lastEnd = spans[spans.count - 1].end
            let from = isoDay(max(win.startMs, spans[0].start))
            let to = isoDay(min(win.endMs, opts.nowMs))
            days = from <= to
                ? eachDay(from, to).map { day in
                    let inASpan = spans.contains { sp in
                        day >= isoDay(sp.start) && (sp.end == nil || day <= isoDay(sp.end!))
                    }
                    return LaneDay(
                        day: dayCell(day),
                        level: inASpan && !underEarlierSchedule(s, day)
                            ? dayLevel(
                                day: day,
                                count: dayCounts[day] ?? 0,
                                target: doseTarget(s, sched, day) ?? 0,
                                effStart: effStart,
                                endedOn: lastEnd.map(isoDay),
                                today: todayIso
                            )
                            : .off
                    )
                }
                : []
        }

        lanes.append(
            RegimenLane(
                id: "sup:\(s.id)",
                label: label,
                kind: s.kind == "medication" ? .medication : .supplement,
                spans: spans,
                marks: marks,
                days: days,
                isPrivate: isPrivate,
                approximate: approximate
            )
        )
    }

    // Ad-hoc doses: one lane per kind. `inhaler` ships in all three client pickers even
    // though the schema comment only lists insulin/medication/other — never hard-code a map.
    var byKind: [(kind: String, rows: [DoseLogOut])] = []
    for d in input.doses {
        guard let t = laneMillis(d.taken_at), t >= win.startMs, t <= win.endMs else { continue }
        if let i = byKind.firstIndex(where: { $0.kind == d.kind }) {
            byKind[i].rows.append(d)
        } else {
            byKind.append((kind: d.kind, rows: [d]))
        }
    }
    for entry in byKind {
        lanes.append(
            RegimenLane(
                id: "dose:\(entry.kind)",
                label: entry.kind.prefix(1).uppercased() + entry.kind.dropFirst(),
                kind: .doseLog,
                spans: [],
                marks: entry.rows.compactMap { row in
                    laneMillis(row.taken_at).map { LaneMark(at: $0, type: .dose, label: entry.kind) }
                },
                days: nil,
                isPrivate: false,
                approximate: false
            )
        )
    }

    // Dose changes get their OWN lane: the episode carries no supplement id, and the drug
    // name exists only inside free-text notes. Attributing a mark to a drug would mean
    // parsing that string, so show it verbatim instead.
    let changeMarks: [LaneMark] = input.episodes
        .filter { $0.kind == "dose_change" }
        .compactMap { e in
            guard let at = laneMillis(e.started_at), at >= win.startMs, at <= win.endMs else {
                return nil
            }
            return LaneMark(at: at, type: .change, label: e.notes ?? "Dose change")
        }
    if !changeMarks.isEmpty {
        lanes.append(
            RegimenLane(
                id: "changes",
                label: "Dose changes",
                kind: .doseChange,
                spans: [],
                marks: changeMarks,
                days: nil,
                isPrivate: false,
                approximate: false
            )
        )
    }

    // Most-recently-active first (an open lane counts as active now; ties break on the most
    // recent start), then cap. The cap is a RENDER cap.
    func rank(_ lane: RegimenLane) -> (Int64, Int64) {
        let ends: [Int64] = lane.spans.map { span -> Int64 in span.end ?? opts.nowMs } + lane.marks.map { $0.at } + [0]
        let starts: [Int64] = lane.spans.map { $0.start } + lane.marks.map { $0.at } + [0]
        return (ends.max()!, starts.max()!)
    }
    return Array(
        lanes.sorted { a, b in
            let (ae, asx) = rank(a)
            let (be, bsx) = rank(b)
            return ae != be ? ae > be : asx > bsx
        }.prefix(opts.cap)
    )
}

/// Epoch ms for an ISO-8601 instant, tolerant of a fractional-seconds suffix.
private func laneMillis(_ iso: String) -> Int64? {
    let withFraction = ISO8601DateFormatter()
    withFraction.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let d = withFraction.date(from: iso) { return Int64(d.timeIntervalSince1970 * 1000) }
    let plain = ISO8601DateFormatter()
    plain.formatOptions = [.withInternetDateTime]
    if let d = plain.date(from: iso) { return Int64(d.timeIntervalSince1970 * 1000) }
    return nil
}

/// The strip's accessible name. A drawn Canvas is invisible to VoiceOver without it, and it
/// must name the lanes AND any omission — a silently capped or privacy-filtered strip would
/// otherwise misrepresent the regimen.
func laneAriaLabel(_ lanes: [RegimenLane], hidden: Int = 0) -> String {
    if lanes.isEmpty { return "No regimen overlay" }
    let parts = lanes.map { l -> String in
        let approx = l.approximate ? ", period approximate" : ""
        guard let days = l.days else { return "\(l.label)\(approx)" }
        let missed = days.filter { $0.level == .incomplete }.count
        return "\(l.label)\(approx), \(missed) day\(missed == 1 ? "" : "s") missed"
    }
    let tail = hidden > 0 ? "; \(hidden) more not shown" : ""
    return "Regimen overlay: " + parts.joined(separator: "; ") + tail
}
