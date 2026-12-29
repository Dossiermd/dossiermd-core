import Foundation

/// Dose schedules — the Tier-0 "when do I take this" model behind supplements & medications.
///
/// FIVE-WAY TWIN: `app/services/dose_schedule.py` ↔ `web/src/lib/doseSchedule.ts` (the offline
/// viewer imports that one) ↔ `android/app/src/main/java/com/dossiermd/ui/DoseSchedule.kt` ↔ this
/// file. The fixture table is pinned identically by `tests/test_dose_schedule.py`,
/// `doseSchedule.test.ts`, `TwinLogicTest.kt` and `DossierMDTests/TwinLogicTests.swift` — change
/// them together. The editor operations (setPattern … normalizeForSave) are ported 1:1 from the
/// web twin.
///
/// Works on the wire type `DoseScheduleDto` directly (no separate domain model). Pure: dates are
/// ISO days turned into epoch days with integer maths, so nothing here depends on the device
/// timezone or calendar, and every modulo is `floorMod` — Swift's `%` keeps the dividend's sign,
/// which would flip the phase of a day before the anchor.

/// A slot label: display text, editor group ("routine" | "meals") and the clock time an editor
/// applies when the label is picked.
struct SlotLabelOption: Hashable {
    let value: String
    let label: String
    let group: String
    let defaultTime: String
}

let SLOT_LABELS: [SlotLabelOption] = [
    SlotLabelOption(value: "wake", label: "On waking", group: "routine", defaultTime: "07:00"),
    SlotLabelOption(value: "morning", label: "In the morning", group: "routine", defaultTime: "08:00"),
    SlotLabelOption(value: "before_breakfast", label: "Before breakfast", group: "meals", defaultTime: "07:30"),
    SlotLabelOption(value: "with_breakfast", label: "With breakfast", group: "meals", defaultTime: "08:00"),
    SlotLabelOption(value: "after_breakfast", label: "After breakfast", group: "meals", defaultTime: "08:30"),
    SlotLabelOption(value: "noon", label: "At noon", group: "routine", defaultTime: "12:00"),
    SlotLabelOption(value: "before_lunch", label: "Before lunch", group: "meals", defaultTime: "12:00"),
    SlotLabelOption(value: "with_lunch", label: "With lunch", group: "meals", defaultTime: "12:30"),
    SlotLabelOption(value: "after_lunch", label: "After lunch", group: "meals", defaultTime: "13:00"),
    SlotLabelOption(value: "afternoon", label: "In the afternoon", group: "routine", defaultTime: "15:00"),
    SlotLabelOption(value: "evening", label: "In the evening", group: "routine", defaultTime: "18:00"),
    SlotLabelOption(value: "before_dinner", label: "Before dinner", group: "meals", defaultTime: "18:00"),
    SlotLabelOption(value: "with_dinner", label: "With dinner", group: "meals", defaultTime: "18:30"),
    SlotLabelOption(value: "after_dinner", label: "After dinner", group: "meals", defaultTime: "19:00"),
    SlotLabelOption(value: "night", label: "At night", group: "routine", defaultTime: "21:00"),
    SlotLabelOption(value: "bedtime", label: "At bedtime", group: "routine", defaultTime: "22:00"),
]

/// At most this many dose times a day.
let MAX_SLOTS = 12

/// A cycle stores one reminder event per on-day per timed slot; the server caps the product.
let CYCLE_REMINDER_CAP = 400

struct PatternOption: Hashable {
    let value: String
    let label: String
}

let PATTERN_OPTIONS: [PatternOption] = [
    PatternOption(value: "daily", label: "Every day"),
    PatternOption(value: "weekdays", label: "Specific days"),
    PatternOption(value: "interval", label: "Every few days"),
    PatternOption(value: "monthly", label: "Monthly"),
    PatternOption(value: "cycle", label: "On/off cycle"),
    PatternOption(value: "as_needed", label: "As needed"),
]

/// The editor's quick picks — the same six on every client.
struct SchedulePreset: Hashable {
    let key: String
    let label: String
    let slots: [DoseSlotDto]
}

let SCHEDULE_PRESETS: [SchedulePreset] = [
    SchedulePreset(key: "once", label: "Once a day", slots: [DoseSlotDto(time: "08:00")]),
    SchedulePreset(
        key: "twice", label: "Twice a day",
        slots: [DoseSlotDto(time: "08:00"), DoseSlotDto(time: "20:00")]
    ),
    SchedulePreset(
        key: "thrice", label: "3 times a day",
        slots: [DoseSlotDto(time: "08:00"), DoseSlotDto(time: "14:00"), DoseSlotDto(time: "20:00")]
    ),
    SchedulePreset(
        key: "four", label: "4 times a day",
        slots: [
            DoseSlotDto(time: "08:00"), DoseSlotDto(time: "12:00"),
            DoseSlotDto(time: "16:00"), DoseSlotDto(time: "20:00"),
        ]
    ),
    SchedulePreset(
        key: "meals", label: "With meals",
        slots: [
            DoseSlotDto(time: "08:00", label: "with_breakfast"),
            DoseSlotDto(time: "12:30", label: "with_lunch"),
            DoseSlotDto(time: "18:30", label: "with_dinner"),
        ]
    ),
    SchedulePreset(key: "bedtime", label: "At bedtime", slots: [DoseSlotDto(time: "22:00", label: "bedtime")]),
]

private let doseWeekdayShort = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
private let doseAllWeek = [0, 1, 2, 3, 4, 5, 6]
private let doseLegacySlots = ["daily": 1, "twice_daily": 2, "thrice_daily": 3]

private func floorMod(_ a: Int, _ b: Int) -> Int { ((a % b) + b) % b }

/// (year, month, day) of an ISO "YYYY-MM-DD…" string, or nil when it is not one.
private func doseCivil(_ iso: String?) -> (y: Int, m: Int, d: Int)? {
    guard let iso else { return nil }
    let parts = iso.prefix(10).split(separator: "-", omittingEmptySubsequences: false)
    guard parts.count == 3, let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2]),
          (1...12).contains(m), (1...31).contains(d) else { return nil }
    return (y, m, d)
}

/// Days since 1970-01-01 in the proleptic Gregorian calendar (Hinnant's days_from_civil) —
/// integer maths only, so no Calendar or TimeZone can shift a day.
private func doseEpochDay(_ c: (y: Int, m: Int, d: Int)) -> Int {
    let y = c.m <= 2 ? c.y - 1 : c.y
    let era = (y >= 0 ? y : y - 399) / 400
    let yoe = y - era * 400
    let doy = (153 * ((c.m + 9) % 12) + 2) / 5 + c.d - 1
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy
    return era * 146_097 + doe - 719_468
}

/// 0 = Monday … 6 = Sunday (1970-01-01, epoch day 0, was a Thursday).
private func doseWeekday(_ epochDay: Int) -> Int { floorMod(epochDay + 3, 7) }

private func doseMinutes(_ hhmm: String) -> Int {
    let parts = hhmm.split(separator: ":", omittingEmptySubsequences: false)
    let h = parts.count > 0 ? Int(parts[0]) ?? 0 : 0
    let m = parts.count > 1 ? Int(parts[1]) ?? 0 : 0
    return h * 60 + m
}

private func doseClock(_ minutes: Int) -> String {
    let h = minutes / 60
    let m = minutes % 60
    return (h < 10 ? "0" : "") + String(h) + ":" + (m < 10 ? "0" : "") + String(m)
}

/// Timed slots ascending, then untimed ones in their given order — the server's normalisation.
private func doseSortedSlots(_ slots: [DoseSlotDto]) -> [DoseSlotDto] {
    slots.filter { $0.time != nil }.sorted { ($0.time ?? "") < ($1.time ?? "") }
        + slots.filter { $0.time == nil }
}

private func slotDefaultTime(_ label: String) -> String? {
    SLOT_LABELS.first { $0.value == label }?.defaultTime
}

/// Whether `dayIso` is a dose day under `s`.
func isDoseDay(_ s: DoseScheduleDto, _ dayIso: String) -> Bool {
    guard let date = doseCivil(dayIso) else { return false }
    let anchor = doseCivil(s.anchor_date) ?? date
    let day = doseEpochDay(date)
    let a = doseEpochDay(anchor)
    // `every` is >= 1 from the server and the editors; the floor only keeps a malformed cached
    // value from dividing by zero.
    let every = max(1, s.every)
    switch s.pattern {
    case "as_needed":
        return false
    case "daily":
        return true
    case "weekdays":
        let weeks = ((day - doseWeekday(day)) - (a - doseWeekday(a))) / 7
        return s.weekdays.contains(doseWeekday(day)) && floorMod(weeks, every) == 0
    case "interval":
        return floorMod(day - a, every) == 0
    case "monthly":
        let months = (date.y * 12 + date.m) - (anchor.y * 12 + anchor.m)
        return date.d == s.month_day && floorMod(months, every) == 0
    case "cycle":
        let on = s.cycle_on ?? 1
        return floorMod(day - a, on + (s.cycle_off ?? 0)) < on
    default:
        return false
    }
}

/// Doses expected on `dayIso`: nil for as-needed (nothing to be adherent to), else the slot
/// count on a dose day and 0 otherwise. Active spans / course bounds are the caller's concern.
func expectedDoses(_ s: DoseScheduleDto, _ dayIso: String) -> Int? {
    if s.pattern == "as_needed" { return nil }
    return isDoseDay(s, dayIso) ? s.slots.count : 0
}

/// Whether `t` can be a dose slot's clock time as the server accepts it: "HH:MM" 24h, ASCII
/// digits only (`^([01][0-9]|2[0-3]):[0-5][0-9]$`).
private func isClockTime(_ t: String) -> Bool {
    let b = Array(t.utf8)
    guard b.count == 5, b[2] == UInt8(ascii: ":") else { return false }
    let digits = [b[0], b[1], b[3], b[4]]
    guard digits.allSatisfy({ $0 >= UInt8(ascii: "0") && $0 <= UInt8(ascii: "9") }) else { return false }
    let n = digits.map { Int($0 - UInt8(ascii: "0")) }
    return n[0] * 10 + n[1] < 24 && n[2] * 10 + n[3] < 60
}

/// The schedule a pre-schedule row means (`frequency` + its reminder clock-times). Used for
/// rows, archives and snapshots written before the schedule existed. The old API stored reminder
/// times unvalidated, so one that can't be a slot's ("9:00") is skipped — exactly like the
/// server's `legacy_schedule` (`is_clock_time`).
func legacySchedule(_ frequency: String, _ anchorDate: String, _ reminderTimes: [String]? = nil) -> DoseScheduleDto {
    let anchor = String(anchorDate.prefix(10))
    var uniq: [String] = []
    for t in reminderTimes ?? [] where isClockTime(t) && !uniq.contains(t) { uniq.append(t) }
    let base: Int
    if let known = doseLegacySlots[frequency] {
        base = known
    } else if frequency == "weekly" {
        base = 1
    } else {
        return DoseScheduleDto(pattern: "as_needed", anchor_date: anchor)
    }
    let n = max(base, uniq.count)
    let slots = doseSortedSlots((0..<n).map { DoseSlotDto(time: $0 < uniq.count ? uniq[$0] : nil) })
    let remind = !uniq.isEmpty
    if frequency == "weekly" {
        return DoseScheduleDto(
            pattern: "weekdays",
            every: 1,
            weekdays: [doseCivil(anchor).map { doseWeekday(doseEpochDay($0)) } ?? 0],
            anchor_date: anchor,
            slots: slots,
            remind: remind
        )
    }
    return DoseScheduleDto(pattern: "daily", anchor_date: anchor, slots: slots, remind: remind)
}

/// The coarse legacy `frequency` a schedule still reads as (for old clients and the public API).
func derivedFrequency(_ s: DoseScheduleDto) -> String {
    let n = s.slots.count
    if s.pattern == "as_needed" { return "as_needed" }
    let days = Array(Set(s.weekdays)).sorted()
    let everyDay = s.pattern == "daily" || (s.pattern == "weekdays" && s.every == 1 && days == doseAllWeek)
    if everyDay && (1...3).contains(n) { return ["daily", "twice_daily", "thrice_daily"][n - 1] }
    if s.pattern == "weekdays" && s.every == 1 && days.count == 1 && n == 1 { return "weekly" }
    return "custom"
}

private func joinAnd(_ items: [String]) -> String {
    if items.count <= 1 { return items.joined() }
    return items.dropLast().joined(separator: ", ") + " and " + items[items.count - 1]
}

private func cadence(_ s: DoseScheduleDto) -> String {
    switch s.pattern {
    case "weekdays":
        let days = Array(Set(s.weekdays)).sorted().filter { (0...6).contains($0) }
        let names = days.map { doseWeekdayShort[$0] }.joined(separator: ", ")
        if s.every != 1 { return "Every \(s.every) weeks on \(names)" }
        if days == doseAllWeek { return "Every day" }
        if days == [0, 1, 2, 3, 4] { return "Weekdays" }
        if days == [5, 6] { return "Weekends" }
        return names
    case "interval":
        return s.every == 2 ? "Every other day" : "Every \(s.every) days"
    case "monthly":
        let day = s.month_day.map { String($0) } ?? "null"
        return s.every == 1 ? "Monthly on day \(day)" : "Every \(s.every) months on day \(day)"
    case "cycle":
        let on = s.cycle_on.map { String($0) } ?? "null"
        let off = s.cycle_off.map { String($0) } ?? "null"
        return "\(on) days on, \(off) off"
    default:
        return "Every day"
    }
}

/// One plain-language line, e.g. "Mon, Wed, Fri · 08:00". Clock times go through
/// `fmtTime` — callers pass the account's clock formatter; the twin tests pass identity.
func describeSchedule(_ s: DoseScheduleDto, _ fmtTime: (String) -> String = { $0 }) -> String {
    if s.pattern == "as_needed" { return "As needed" }
    let items: [String] = s.slots.compactMap { slot -> String? in
        if let label = slot.label {
            let full = slotLabelText(label)
            let text = full.prefix(1).lowercased() + full.dropFirst()
            if let time = slot.time { return "\(text) (\(fmtTime(time)))" }
            return text
        }
        return slot.time.map { fmtTime($0) }
    }
    let n = s.slots.count
    let count = n == 1 ? "once a day" : n == 2 ? "twice a day" : "\(n) times a day"
    var out = cadence(s)
    if n > 1 || items.isEmpty { out += " · \(count)" }
    if !items.isEmpty { out += " · \(joinAnd(items))" }
    return out
}

/// Clock times from `start` stepping `everyHours` while <= `end` (same day, no wrap), at most
/// `MAX_SLOTS` — the editor's "Every N hours" helper.
func evenlySpacedTimes(_ start: String, _ everyHours: Int, _ end: String) -> [String] {
    let step = max(1, everyHours) * 60
    var out: [String] = []
    var t = doseMinutes(start)
    let stop = doseMinutes(end)
    while t <= stop && t < 24 * 60 && out.count < MAX_SLOTS {
        out.append(doseClock(t))
        t += step
    }
    return out
}

/// The item's schedule: the server's, else the legacy derivation (a response from an older
/// server, or a cached snapshot written before the field existed). A missing anchor falls back
/// to the start date, else `todayIso` (the server's with_anchor). Always read it through here.
func scheduleOf(_ supp: SupplementOut, _ todayIso: String) -> DoseScheduleDto {
    let anchor = supp.started_on ?? todayIso
    guard var stored = supp.schedule else {
        return legacySchedule(supp.frequency, anchor, supp.reminder_times)
    }
    if stored.anchor_date == nil { stored.anchor_date = anchor }
    return stored
}

/// `now`'s calendar date ("YYYY-MM-DD") in the IANA zone `tz`. A zone this device doesn't know
/// reads as UTC, like the server's `local_today` — a stored zone must never break a screen.
func todayIn(_ tz: String, now: Date = Date()) -> String {
    isoDate(now, in: TimeZone(identifier: tz) ?? TimeZone(identifier: "UTC")!)
}

/// Whether today is a dose day, on the schedule's OWN day: a zoned schedule is read
/// on `todayIn` its zone — the day its reminders fire on — and only a zoneless (legacy) one on
/// `todayIso`, the device's day. Never the server's `due_today`: that was the server process's
/// date, and an offline snapshot's is the day it was cached. Twins: web `isDueToday`, android
/// `isDueToday`.
func isDueToday(_ supp: SupplementOut, _ todayIso: String, now: Date = Date()) -> Bool {
    let day = supp.schedule?.tz.flatMap { $0.isEmpty ? nil : todayIn($0, now: now) } ?? todayIso
    return isDoseDay(scheduleOf(supp, day), day)
}

/// The zone a schedule's clock times are in: its own stored `tz` — an edit keeps it,
/// because the item may be someone else's, in their zone — else `own`, the editor's (a new
/// schedule, or a legacy one saved before zones). What the dialogs pass to `normalizeForSave`.
/// Twins: web AddSupplementDialog `regimenBody`, android `scheduleZone`.
func scheduleZone(_ s: DoseScheduleDto, own: String) -> String { s.tz ?? own }

/// The editor's line under "Remind me at these times", naming the zone the times will use: the
/// viewer's `own` ("Uses your time zone: X") or another one ("Times are in X"). Twins: web
/// DoseScheduleEditor, android `scheduleZoneLine`.
func scheduleZoneLine(_ s: DoseScheduleDto, own: String) -> String {
    let zone = scheduleZone(s, own: own)
    return zone == own ? "Uses your time zone: \(zone)" : "Times are in \(zone)"
}

/// A fresh editor value: every day, one 08:00 dose, no reminders.
func defaultSchedule(_ tz: String?) -> DoseScheduleDto {
    DoseScheduleDto(pattern: "daily", slots: [DoseSlotDto(time: "08:00")], remind: false, tz: tz)
}

/// A slot label's display text ("With breakfast"); an unknown value is shown as given.
func slotLabelText(_ label: String) -> String {
    SLOT_LABELS.first { $0.value == label }?.label ?? label
}

// --- editor operations (pure; the web twin's rules, 1:1) --------------------------------------

/// Switch the "How often" pattern, seeding the new pattern's inputs from `todayIso` and
/// resetting the fields that no longer apply.
func setPattern(_ s: DoseScheduleDto, _ pattern: String, _ todayIso: String) -> DoseScheduleDto {
    let today = String(todayIso.prefix(10))
    var next = s
    next.pattern = pattern
    next.every = 1
    next.weekdays = []
    next.month_day = nil
    next.cycle_on = nil
    next.cycle_off = nil
    switch pattern {
    case "weekdays":
        next.weekdays = [doseCivil(today).map { doseWeekday(doseEpochDay($0)) } ?? 0]
    case "interval":
        next.every = 2
        next.anchor_date = today
    case "monthly":
        next.month_day = min(doseCivil(today)?.d ?? 1, 28)
        next.anchor_date = today
    case "cycle":
        next.cycle_on = 21
        next.cycle_off = 7
        next.anchor_date = today
    case "as_needed":
        next.slots = []
        next.remind = false
    default:
        break
    }
    if pattern != "as_needed" && next.slots.isEmpty { next.slots = [DoseSlotDto(time: "08:00")] }
    return next
}

/// Replace the times with a quick pick's; `remind` is left as it was.
func applyPreset(_ s: DoseScheduleDto, _ key: String) -> DoseScheduleDto {
    guard let preset = SCHEDULE_PRESETS.first(where: { $0.key == key }) else { return s }
    var next = s
    next.slots = preset.slots
    return next
}

/// Add a dose time: 08:00 when nothing is timed yet, else the first free whole hour after the
/// latest time (wrapping past 23:00 to 00:00). No-op at `MAX_SLOTS`.
func addSlot(_ s: DoseScheduleDto) -> DoseScheduleDto {
    if s.slots.count >= MAX_SLOTS { return s }
    let used = Set(s.slots.compactMap { $0.time })
    var time = "08:00"
    if let latest = used.map(doseMinutes).max() {
        let latestHour = latest / 60
        time = (1...24).map { doseClock(((latestHour + $0) % 24) * 60) }.first { !used.contains($0) } ?? "08:00"
    }
    var next = s
    next.slots.append(DoseSlotDto(time: time, label: nil))
    return next
}

/// Remove a dose time — never the last one of a scheduled pattern.
func removeSlot(_ s: DoseScheduleDto, _ index: Int) -> DoseScheduleDto {
    guard s.slots.indices.contains(index) else { return s }
    if s.pattern != "as_needed" && s.slots.count <= 1 { return s }
    var next = s
    next.slots.remove(at: index)
    return next
}

/// Set one slot's clock time; nil or an emptied time field ("") means "any time". The label
/// stays: a labelled slot typed to another time is a transient `timingConflicts` entry the editor
/// asks about ("Use time only" / "Keep label time") — never silently cleared.
func setSlotTime(_ s: DoseScheduleDto, _ index: Int, _ time: String?) -> DoseScheduleDto {
    guard s.slots.indices.contains(index) else { return s }
    var next = s
    next.slots[index].time = (time?.isEmpty ?? true) ? nil : time
    return next
}

/// Set one slot's label. Choosing a label always gives the slot that label's default time;
/// clearing it (nil) keeps the time.
func setSlotLabel(_ s: DoseScheduleDto, _ index: Int, _ label: String?) -> DoseScheduleDto {
    guard s.slots.indices.contains(index) else { return s }
    var next = s
    var slot = s.slots[index]
    if let label {
        slot.time = slotDefaultTime(label) ?? slot.time
        slot.label = label
    } else {
        slot.label = nil
    }
    next.slots[index] = slot
    return next
}

// MARK: - timing reconciliation
// TWIN: app/services/dose_schedule.py `timing_conflicts`/`timing_warning`,
// web/src/lib/doseSchedule.ts, Android ui/DoseSchedule.kt. TIMING_VECTORS are byte-identical in
// TwinLogicTests.swift ↔ doseSchedule.test.ts ↔ tests/test_dose_schedule.py ↔ TwinLogicTest.kt.

/// A labelled slot whose time is not its label's default ("At night" at 08:00).
struct TimingConflict: Equatable {
    let slot_index: Int
    let label: String
    let time: String
    let default_time: String
}

/// The server's typed 422 `schedule_label_time_conflict` detail — only these six fields.
struct ScheduleTimingRefusal: Codable, Equatable {
    let code: String
    let message: String
    let slot_index: Int
    let label: String
    let time: String
    let default_time: String
}

let TIMING_USE_TIME_ONLY = "Use time only"
let TIMING_KEEP_LABEL_TIME = "Keep label time"
/// "Use 21:00" — keep the label, move to its own time.
func timingUseDefaultChoice(_ defaultTime: String) -> String { "Use \(defaultTime)" }
/// "Keep 08:00 without a label" — keep the time, drop the label.
func timingKeepTimeChoice(_ time: String) -> String { "Keep \(time) without a label" }

/// Derived, never stored. An untimed labelled slot is not a conflict.
func timingConflicts(_ s: DoseScheduleDto) -> [TimingConflict] {
    s.slots.enumerated().compactMap { (i, slot) -> TimingConflict? in
        guard let label = slot.label, let time = slot.time, let def = slotDefaultTime(label), time != def else { return nil }
        return TimingConflict(slot_index: i, label: label, time: time, default_time: def)
    }
}

/// "Check timing: ‘At night’ is saved with 08:00."
func timingWarning(_ label: String, _ time: String) -> String {
    "Check timing: ‘\(slotLabelText(label))’ is saved with \(time)."
}

/// The polite announcement after a label is chosen: "Time set to 21:00 for ‘At night’."
func labelTimeAnnouncement(_ label: String) -> String {
    "Time set to \(slotDefaultTime(label) ?? "") for ‘\(slotLabelText(label))’."
}

/// Keep `time` and drop the slot's label ("Use time only" / "Keep 08:00 without a label").
func timingUseTimeOnly(_ s: DoseScheduleDto, _ index: Int, _ time: String) -> DoseScheduleDto {
    guard s.slots.indices.contains(index) else { return s }
    var next = s
    next.slots[index] = DoseSlotDto(time: time, label: nil)
    return next
}

/// Keep `label` at its own default time ("Keep label time" / "Use 21:00").
func timingUseLabelTime(_ s: DoseScheduleDto, _ index: Int, _ label: String) -> DoseScheduleDto {
    guard s.slots.indices.contains(index), let time = slotDefaultTime(label) else { return s }
    var next = s
    next.slots[index] = DoseSlotDto(time: time, label: label)
    return next
}

/// The draft row a refusal names. The server's `slot_index` counts its normalised order (timed
/// ascending, untimed after), so map it back to this draft — and only when that slot's time is the
/// refused one; otherwise nil (never an arbitrary slot).
func refusalSlotIndex(_ slots: [DoseSlotDto], _ slotIndex: Int, _ time: String) -> Int? {
    let indexed = slots.enumerated().map { (index: $0.offset, slot: $0.element) }
    let timed = indexed.filter { $0.slot.time != nil }
        .sorted { ($0.slot.time ?? "", $0.index) < ($1.slot.time ?? "", $1.index) }
    let order = timed + indexed.filter { $0.slot.time == nil }
    guard order.indices.contains(slotIndex), order[slotIndex].slot.time == time else { return nil }
    return order[slotIndex].index
}

/// A refusal still pending against this draft: only while it maps to one of its slots. Once the
/// person edits that slot's time, re-sorts, removes slots or picks As needed, the local
/// `scheduleProblem` governs Save again — a stale refusal must never lock the form.
/// TWIN: web `pendingRefusal` (AddSupplementDialog.tsx), Android `pendingRefusal`.
func pendingRefusal(_ refusal: ScheduleTimingRefusal?, _ s: DoseScheduleDto) -> ScheduleTimingRefusal? {
    guard let refusal, refusalSlotIndex(s.slots, refusal.slot_index, refusal.time) != nil else { return nil }
    return refusal
}

/// The typed refusal in a 422 response body, or nil for anything else — an unknown code or a
/// malformed detail stays a generic, untargeted failure.
func scheduleTimingRefusalFromBody(_ body: Data) -> ScheduleTimingRefusal? {
    struct Envelope: Decodable { let detail: ScheduleTimingRefusal }
    guard let refusal = try? JSONDecoder().decode(Envelope.self, from: body).detail,
          refusal.code == "schedule_label_time_conflict",
          SLOT_LABELS.contains(where: { $0.value == refusal.label }),
          isClockTime(refusal.time) else { return nil }
    return refusal
}

/// Add or remove one weekday (0 = Mon … 6 = Sun), keeping the list sorted and unique. An empty
/// list is allowed while editing — `scheduleProblem` reports it.
func toggleWeekday(_ s: DoseScheduleDto, _ day: Int) -> DoseScheduleDto {
    guard (0...6).contains(day) else { return s }
    var days = Set(s.weekdays)
    if days.contains(day) { days.remove(day) } else { days.insert(day) }
    var next = s
    next.weekdays = days.sorted()
    return next
}

/// The first whole hour from `fromHour` (wrapping past 23:00 to 00:00) that no slot uses.
private func nextFreeHour(_ fromHour: Int, _ used: Set<String>) -> String? {
    (0..<24).map { doseClock(floorMod(fromHour + $0, 24) * 60) }.first { !used.contains($0) }
}

/// Move the clock times to zone `tz`, the times themselves unchanged (18:00 stays 18:00): what
/// "Use Zurich time" does after a move. Only ever on the person's own tap.
func setZone(_ s: DoseScheduleDto, _ tz: String) -> DoseScheduleDto {
    var next = s
    next.tz = tz
    return next
}

/// Turn reminders on or off. On fills every untimed slot — with its label's default time, else the
/// next free whole hour from 08:00 — so there is something to remind at. A label default is never
/// shifted: two doses at one label's time stay visible as the duplicate error, never a
/// silent substitute time that would contradict the label.
func setRemind(_ s: DoseScheduleDto, _ on: Bool) -> DoseScheduleDto {
    var next = s
    guard on else {
        next.remind = false
        return next
    }
    var used = Set(s.slots.compactMap { $0.time })
    next.slots = s.slots.map { slot -> DoseSlotDto in
        if slot.time != nil { return slot }
        let preferred = slot.label.flatMap(slotDefaultTime)
        let time = preferred ?? nextFreeHour(8, used) ?? "08:00"
        used.insert(time)
        var filled = slot
        filled.time = time
        return filled
    }
    next.remind = true
    return next
}

/// The first thing wrong with an editor value, in words the editor shows; nil when it saves.
func scheduleProblem(_ s: DoseScheduleDto) -> String? {
    if s.pattern == "as_needed" { return nil }
    let times = s.slots.compactMap { $0.time }
    let on = s.cycle_on ?? 0
    let off = s.cycle_off ?? 0
    if s.pattern == "weekdays" && s.weekdays.isEmpty { return "Pick at least one day." }
    if times.count != Set(times).count { return "Each time can only be used once." }
    if s.remind && s.slots.contains(where: { $0.time == nil }) {
        return "Add a time to every dose to get reminders."
    }
    if s.pattern == "interval" && !(2...366).contains(s.every) { return "Repeat every 2 to 366 days." }
    if s.pattern == "weekdays" && !(1...52).contains(s.every) { return "Repeat every 1 to 52 weeks." }
    if s.pattern == "monthly" && !(1...28).contains(s.month_day ?? 0) { return "Pick a day from 1 to 28." }
    if s.pattern == "monthly" && !(1...12).contains(s.every) { return "Repeat every 1 to 12 months." }
    if s.pattern == "cycle" && (!(1...90).contains(on) || !(1...90).contains(off)) {
        return "Use 1 to 90 days on and off."
    }
    if s.pattern == "cycle" && s.remind && on * times.count > CYCLE_REMINDER_CAP {
        return "Too many reminders for this cycle — use fewer times or turn reminders off."
    }
    if s.slots.isEmpty { return "Add at least one time." }
    // Last, so a duplicate time (and every structural problem) is reported first.
    if let first = timingConflicts(s).first { return timingWarning(first.label, first.time) }
    return nil
}

/// The editor value as it is sent: timed slots ascending then untimed, weekdays sorted and
/// unique, fields irrelevant to the pattern reset, no reminders for as-needed, and `tz` set.
func normalizeForSave(_ s: DoseScheduleDto, _ tz: String?) -> DoseScheduleDto {
    let p = s.pattern
    var next = s
    next.every = (p == "weekdays" || p == "interval" || p == "monthly") ? s.every : 1
    next.weekdays = p == "weekdays" ? Array(Set(s.weekdays)).sorted() : []
    next.month_day = p == "monthly" ? s.month_day : nil
    next.cycle_on = p == "cycle" ? s.cycle_on : nil
    next.cycle_off = p == "cycle" ? s.cycle_off : nil
    next.slots = p == "as_needed" ? [] : doseSortedSlots(s.slots)
    next.remind = p == "as_needed" ? false : s.remind
    next.tz = tz
    return next
}


/// TWIN: app/services/dose_schedule.py, web/src/lib/doseSchedule.ts, Android ui/DoseSchedule.kt.
struct NextDue: Codable, Equatable {
    let state: String
    var on: String? = nil
    var time: String? = nil
}

/// Explicit first repeated time / gap-preserving match, mirroring Python due_at fold=0.
func doseDueAt(_ on: String, _ time: String, _ zone: String) -> Date {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: zone) ?? TimeZone(secondsFromGMT: 0)!
    let civil = doseCivil(on)!
    let minutes = doseMinutes(time)
    let match = DateComponents(year: civil.y, month: civil.m, day: civil.d,
                               hour: minutes / 60, minute: minutes % 60, second: 0)
    let start = Date(timeIntervalSince1970: Double(doseEpochDay(civil)) * 86400 - 36 * 3600)
    return calendar.nextDate(after: start, matching: match,
        matchingPolicy: .nextTimePreservingSmallerComponents, repeatedTimePolicy: .first, direction: .forward)!
}

// TWIN: Python next_due, web nextDue, Android nextDue: unknown/mismatched count days withhold predictions.
func nextDue(_ s: DoseScheduleDto, _ startedOn: String?, _ endedOn: String?, _ at: Date,
             _ handledToday: Int, _ legacyZone: String, _ handledOn: String?) -> NextDue {
    if s.pattern == "as_needed" { return NextDue(state: "as_needed") }
    let zone = s.tz ?? legacyZone
    let todayOn = todayIn(zone, now: at)
    guard handledOn == todayOn else { return NextDue(state: "none") }
    let today = doseEpochDay(doseCivil(todayOn)!)
    let first = max(today, startedOn.flatMap(doseCivil).map(doseEpochDay) ?? today)
    let slots = doseSortedSlots(s.slots)
    for i in 0..<400 {
        let on = isoDate(Date(timeIntervalSince1970: Double(first + i) * 86400), in: TimeZone(secondsFromGMT: 0)!)
        if let endedOn, on > endedOn { return NextDue(state: "finished") }
        if let startedOn, on < startedOn { continue }
        if (expectedDoses(s, on) ?? 0) == 0 { continue }
        // Consume normalized capacity first, then compare resolved instants (DST can reorder them).
        let remaining = slots.dropFirst(first + i == today ? max(0, handledToday) : 0).sorted { a, b in
            guard let aTime = a.time else { return false }
            guard let bTime = b.time else { return true }
            return doseDueAt(on, aTime, zone) < doseDueAt(on, bTime, zone)
        }
        for slot in remaining {
            if slot.time == nil || doseDueAt(on, slot.time!, zone) >= at {
                return NextDue(state: "scheduled", on: on, time: slot.time)
            }
        }
    }
    return NextDue(state: "none")
}

// MARK: - schedule-aware history availability
// TWIN: app/services/dose_schedule.py `adherence_availability`/`history_window`,
// web/src/lib/doseSchedule.ts, Android ui/DoseSchedule.kt. AVAILABILITY_VECTORS are byte-identical
// in TwinLogicTests.swift ↔ doseSchedule.test.ts ↔ tests/test_dose_schedule.py ↔ TwinLogicTest.kt.

/// The adherence floors (= the server's `_MIN_ACTIVE_DAYS`/`_MIN_EXPECTED_DOSES`), the live
/// 30-day window and the projection bound.
let AVAILABILITY_MIN_ACTIVE_DAYS = 3
let AVAILABILITY_MIN_EXPECTED_DOSES = 3
let AVAILABILITY_WINDOW_DAYS = 30
let AVAILABILITY_HORIZON_DAYS = 400

/// Active calendar days and expected doses in a history window.
struct HistoryWindow: Equatable {
    let days: Int
    let expected: Int
}

/// ISO "YYYY-MM-DD" of an epoch day (Hinnant's civil_from_days) — integer maths only.
private func doseIsoOfDay(_ z0: Int) -> String {
    let z = z0 + 719_468
    let era = (z >= 0 ? z : z - 146_096) / 146_097
    let doe = z - era * 146_097
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146_096) / 365
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100)
    let mp = (5 * doy + 2) / 153
    let d = doy - (153 * mp + 2) / 5 + 1
    let m = mp < 10 ? mp + 3 : mp - 9
    let y = yoe + era * 400 + (m <= 2 ? 1 : 0)
    return String(format: "%04d-%02d-%02d", y, m, d)
}

/// Active days and expected doses inside `[windowStart, windowEnd]`, bounded inclusively by the
/// regimen's own start and end; zero when they don't meet or the start is unknown.
func historyWindow(_ s: DoseScheduleDto, _ startedOn: String?, _ endedOn: String?,
                   _ windowStart: String?, _ windowEnd: String) -> HistoryWindow {
    guard let start = doseCivil(startedOn).map(doseEpochDay),
          let we = doseCivil(windowEnd).map(doseEpochDay) else { return HistoryWindow(days: 0, expected: 0) }
    let lo = max(start, doseCivil(windowStart).map(doseEpochDay) ?? start)
    let hi = min(we, doseCivil(endedOn).map(doseEpochDay) ?? we)
    guard hi >= lo else { return HistoryWindow(days: 0, expected: 0) }
    var expected = 0
    for dn in lo...hi { expected += expectedDoses(s, doseIsoOfDay(dn)) ?? 0 }
    return HistoryWindow(days: hi - lo + 1, expected: expected)
}

/// Whether an adherence figure can exist for this regimen, and if not, when. Nil for as needed;
/// `start_unknown` without a start (never inferred from intakes); `available` when the supplied
/// window already clears 3 active days and 3 expected doses (checked first); else rolling 30-day
/// windows projected through at most 400 days, capped by the course end — the first day whose
/// window clears without that day's own doses (they may still be due) gives `waiting` (N = the days
/// of history it takes), none gives `too_sparse`.
func adherenceAvailability(_ s: DoseScheduleDto, _ startedOn: String?, _ endedOn: String?,
                           _ asOf: String, _ windowStart: String?) -> AdherenceAvailabilityOut? {
    if s.pattern == "as_needed" { return nil }
    guard let start = doseCivil(startedOn).map(doseEpochDay) else {
        return AdherenceAvailabilityOut(status: "start_unknown")
    }
    let now = historyWindow(s, startedOn, endedOn, windowStart, asOf)
    if now.days >= AVAILABILITY_MIN_ACTIVE_DAYS && now.expected >= AVAILABILITY_MIN_EXPECTED_DOSES {
        return AdherenceAvailabilityOut(status: "available")
    }
    guard let asOfDay = doseCivil(asOf).map(doseEpochDay) else { return AdherenceAvailabilityOut(status: "too_sparse") }
    let first = asOfDay + 1
    var last = asOfDay + AVAILABILITY_HORIZON_DAYS
    if let end = doseCivil(endedOn).map(doseEpochDay) { last = min(last, end) }
    guard last >= first else { return AdherenceAvailabilityOut(status: "too_sparse") }
    let base = max(start, first - (AVAILABILITY_WINDOW_DAYS - 1))
    // A start after the last projectable day (a course ending before it starts, or a start beyond
    // the horizon) has no window to project — and `base...last` would trap. Vectors H8/H9.
    guard base <= last else { return AdherenceAvailabilityOut(status: "too_sparse") }
    var prefix = [0]
    for dn in base...last { prefix.append(prefix[prefix.count - 1] + (expectedDoses(s, doseIsoOfDay(dn)) ?? 0)) }
    // One day past the last, so the day after a course's final dose can be promised too.
    for day in first...(last + 1) {
        let lo = max(start, day - (AVAILABILITY_WINDOW_DAYS - 1))
        if lo > day { continue }
        // The day itself is active, but its own doses may still be due.
        let days = min(day, last) - lo + 1
        let expected = prefix[day - base] - prefix[lo - base]
        if days >= AVAILABILITY_MIN_ACTIVE_DAYS && expected >= AVAILABILITY_MIN_EXPECTED_DOSES {
            let needsDay = day - lo < AVAILABILITY_MIN_ACTIVE_DAYS
            return AdherenceAvailabilityOut(status: "waiting", minimum_days: day - base + (needsDay ? 1 : 0),
                                            available_on: doseIsoOfDay(day))
        }
    }
    return AdherenceAvailabilityOut(status: "too_sparse")
}

func nextDueLabel(_ result: NextDue, _ zone: String) -> String? {
    if result.state == "as_needed" { return "As needed" }
    if result.state == "finished" { return "Course finished" }
    guard result.state == "scheduled", let on = result.on else { return nil }
    guard let time = result.time else { return "Next due: \(fmtDate(on))" }
    let instant = doseDueAt(on, time, zone)
    var cal = Calendar(identifier: .gregorian); cal.timeZone = displayZone()
    let parts = cal.dateComponents([.hour, .minute], from: instant)
    let clock = String(format: "%02d:%02d", parts.hour ?? 0, parts.minute ?? 0)
    return "Next due: \(fmtDay(Int64((instant.timeIntervalSince1970 * 1000).rounded()))) · \(fmtTime(clock))"
}


/// TWIN: web regimenNextDueLabel, Android ui/DoseSchedule.kt; Python next_due count-day guard.
/// Live zoneless counts have no server-day stamp, so withhold until that exact day is known.
func regimenNextDueLabel(_ s: SupplementOut, _ handledToday: Int?, _ at: Date) -> String? {
    let own = displayZone().identifier
    let schedule = scheduleOf(s, todayIn(own, now: at))
    guard s.active, schedule.pattern != "daily", schedule.pattern != "as_needed", let handledToday,
          let scheduleZone = schedule.tz else { return nil }
    return nextDueLabel(nextDue(schedule, s.started_on, s.ended_on, at, handledToday, own,
        todayIn(scheduleZone, now: at)), scheduleZone)
}

// MARK: - bounded account-day planned count
// TWIN: web/src/lib/doseSchedule.ts `plannedDoses`, app/services/dose_schedule.py `planned_doses`,
// Android ui/DoseSchedule.kt. planned_cases in tests/fixtures/nutrient_interpretation.json are run by
// NutrientInterpretationTests.swift ↔ doseSchedule.test.ts ↔ test_dose_schedule.py ↔
// NutrientInterpretationTest.kt.
// Recurrence stays in expectedDoses; this only selects the known bounds and the account day.

/// Doses the schedule plans on its own civil `dayIso`: 0 outside the recorded spans or the legacy
/// start/end, nil when the bounds are unknown (an inactive row with an open end).
private func plannedOnScheduleDay(_ row: SupplementOut, _ dayIso: String) -> Int? {
    let spans = row.spans ?? []
    if let ended = row.ended_on, dayIso > ended { return 0 }
    if !spans.isEmpty {
        guard let span = spans.first(where: { s in
            s.started_on <= dayIso && (s.ended_on.map { dayIso <= $0 } ?? true)
        }) else { return 0 }
        if !row.active && span.ended_on == nil { return nil }
    } else {
        guard let started = row.started_on else { return nil }
        if dayIso < started { return 0 }
        if !row.active && row.ended_on == nil { return nil }
    }
    return expectedDoses(scheduleOf(row, dayIso), dayIso)
}

/// Doses planned on `accountDay` in `accountZone`. Timed slots resolve with `doseDueAt` in the
/// schedule's zone (else the account zone) and land on their account-zone day; untimed and legacy
/// slots keep their calendar date. Nil for as needed or unknown bounds.
func plannedDoses(_ row: SupplementOut, _ accountDay: String, _ accountZone: String) -> Int? {
    let schedule = scheduleOf(row, accountDay)
    if schedule.pattern == "as_needed" { return nil }
    guard let civil = doseCivil(accountDay) else { return nil }
    let base = doseEpochDay(civil)
    var count = 0
    for offset in -2...2 {
        let on = doseIsoOfDay(base + offset)
        let expected = plannedOnScheduleDay(row, on)
        if expected == 0 { continue }
        for slot in schedule.slots {
            let day = slot.time.map { todayIn(accountZone, now: doseDueAt(on, $0, schedule.tz ?? accountZone)) } ?? on
            if day != accountDay { continue }
            guard expected != nil else { return nil }
            count += 1
        }
    }
    return count
}
