import SwiftUI
import UIKit

/// The one "when do I take this" editor, used by the add AND edit dialogs for medications AND
/// supplements. One concept, one component — a second copy per dialog would drift.
///
/// Controlled and pure: no API calls. Every change goes through the editor operations in
/// UI/DoseSchedule.swift (ported 1:1 from the web), so the three editors can't disagree about
/// what a tap does. Transient invalid states (a cleared number, a duplicate time) pass through
/// `onChange`; the dialogs block Save while `scheduleProblem` is non-nil.
///
/// Twin editors: web `web/src/components/DoseScheduleEditor.tsx`, android
/// `ui/DoseScheduleEditor.kt` — same sections, labels and behaviours.
struct DoseScheduleEditor: View {
    let value: DoseScheduleDto
    let onChange: (DoseScheduleDto) -> Void
    /// The schedule as it opened (edit only): a conflict it already held is a legacy one, reviewed
    /// with "Use 21:00" / "Keep 08:00 without a label"; one just typed is asked about with
    /// "Use time only" / "Keep label time".
    var originalSchedule: DoseScheduleDto? = nil
    /// The server's typed timing refusal: its slot is focused and offered both choices.
    var refusal: ScheduleTimingRefusal? = nil
    /// Called once the person has chosen for the refused slot.
    var onRefusalResolved: () -> Void = {}

    var body: some View {
        let p = value.pattern
        let conflicts = timingConflicts(value)
        let rawProblem = scheduleProblem(value)
        // A timing conflict is shown on its own row, with its choices; the summary stays readable.
        let problem: String? = {
            guard let rawProblem, let first = conflicts.first,
                  rawProblem == timingWarning(first.label, first.time) else { return rawProblem }
            return nil
        }()
        let summary = describeSchedule(value, { fmtTime($0) })
        VStack(alignment: .leading, spacing: 8) {
            Text("How often")
                .font(.subheadline)
                .accessibilityAddTraits(.isHeader)
            ChipRow(options: PATTERN_OPTIONS.map { ($0.value, $0.label) }, selected: p) { picked in
                // setPattern re-seeds the pattern's inputs, so re-tapping the current one would
                // silently reset the days just picked.
                if picked != p { onChange(setPattern(value, picked, today())) }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("How often")
            DosePatternFields(value: value, onChange: onChange)

            if p != "as_needed" {
                DoseTimesSection(value: value, onChange: onChange, originalSchedule: originalSchedule,
                                 refusal: refusal, onRefusalResolved: onRefusalResolved)
                ToggleRow(
                    label: "Remind me at these times",
                    checked: value.remind,
                    onChange: { onChange(setRemind(value, $0)) }
                )
                // The zone the times are in: an edited schedule keeps its own.
                let own = resolvedTimeZone()
                MutedText(scheduleZoneLine(value, own: own))
                if scheduleZone(value, own: own) != own {
                    Button(adoptZoneLabel(own)) {
                        let moved = setZone(value, own)
                        onChange(moved)
                        announce(scheduleZoneLine(moved, own: own))
                    }
                    .buttonStyle(.bordered)
                    .frame(minHeight: 44)
                    MutedText(adoptZoneHint(own))
                }
            }

            // While the schedule has a problem, describeSchedule would read nonsense ("Every 0
            // days"), so only the problem shows — one or the other, never both.
            if let problem {
                Text(problem)
                    .font(.subheadline)
                    .foregroundStyle(Color.brandDestructive)
            } else {
                Text(summary)
                    .font(.subheadline)
                    .foregroundStyle(Color.brandMutedFg)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 12)
                    .padding(.vertical, 8)
                    .background(RoundedRectangle(cornerRadius: 8).fill(Color.brandMuted))
            }
        }
        // VoiceOver hears what the line now says — web's aria-live summary / role="alert"
        // problem, Android's polite live region — so a Save newly blocked by "Each time can
        // only be used once." isn't silent.
        .onChange(of: problem ?? summary) { _, shown in
            announce(shown)
        }
    }
}

/// The viewer's own IANA zone: the account timezone, else the device's. A new or zoneless schedule
/// is saved in it (`scheduleZone`). Twin: web `resolvedTimeZone()` in lib/doseSchedule.ts.
func resolvedTimeZone() -> String { displayZone().identifier }

/// An item's schedule as one line ("Mon, Wed, Fri · 08:00") in the account's clock format — the
/// line a regimen row shows wherever it appears. Twin: android DoseScheduleEditor.kt
/// `scheduleSummary`.
func scheduleSummary(_ s: SupplementOut) -> String {
    describeSchedule(scheduleOf(s, today()), { fmtTime($0) })
}

// Visible initial + the full name VoiceOver reads (0 = Monday … 6 = Sunday, the schedule's own
// numbering).
private let DOSE_WEEKDAY_CHIPS: [(String, String)] = [
    ("M", "Monday"), ("T", "Tuesday"), ("W", "Wednesday"), ("T", "Thursday"),
    ("F", "Friday"), ("S", "Saturday"), ("S", "Sunday"),
]

// The "When" menu's groups — the web select's optgroups.
private let DOSE_LABEL_GROUPS: [(String, String)] = [("routine", "Routine"), ("meals", "Meals")]

/// The inputs the chosen pattern needs (days, every-N, day of month, cycle length, start).
private struct DosePatternFields: View {
    let value: DoseScheduleDto
    let onChange: (DoseScheduleDto) -> Void

    var body: some View {
        switch value.pattern {
        case "weekdays":
            // Scrolls like ChipRow: seven chips (a picked one gains a check) can outgrow a
            // small phone's width.
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(0..<7, id: \.self) { i in
                        Chip(label: DOSE_WEEKDAY_CHIPS[i].0, selected: value.weekdays.contains(i)) {
                            onChange(toggleWeekday(value, i))
                        }
                        .accessibilityLabel(DOSE_WEEKDAY_CHIPS[i].1)
                    }
                }
            }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Days of the week")
            number("Repeat every", value.every, unit: "week(s)") { s, n in s.every = n }
        case "interval":
            number("Every", value.every, unit: "days") { s, n in s.every = n }
            anchor("Starting")
        case "monthly":
            HStack(alignment: .bottom, spacing: 12) {
                number("On day", value.month_day) { s, n in s.month_day = n }
                number("Every", value.every, unit: "month(s)") { s, n in s.every = n }
            }
            if value.every > 1 { anchor("Starting") }
        case "cycle":
            HStack(alignment: .bottom, spacing: 12) {
                number("Days on", value.cycle_on) { s, n in s.cycle_on = n }
                number("Days off", value.cycle_off) { s, n in s.cycle_off = n }
            }
            anchor("Cycle starts")
        case "as_needed":
            MutedText("No schedule — log a dose whenever you take one.")
        default:
            EmptyView()
        }
    }

    /// A whole-number field. A cleared field stores 0 and shows empty (0 would render back and
    /// could never be typed over); `scheduleProblem` reports it as out of range.
    private func number(
        _ label: String,
        _ current: Int?,
        unit: String? = nil,
        apply: @escaping (inout DoseScheduleDto, Int) -> Void
    ) -> some View {
        HStack(alignment: .bottom, spacing: 8) {
            Field(label, text: Binding(
                get: { current.map { $0 > 0 ? String($0) : "" } ?? "" },
                set: { raw in
                    var next = value
                    apply(&next, Int(raw.filter(\.isNumber)) ?? 0)
                    onChange(next)
                }
            ), keyboard: .numberPad)
            .frame(maxWidth: 140)
            if let unit {
                MutedText(unit)
                    .padding(.bottom, 10)
            }
        }
    }

    /// The phase reference (`anchor_date`) — the day the pattern counts from.
    private func anchor(_ label: String) -> some View {
        DateField(label, value: value.anchor_date ?? "") { picked in
            var next = value
            next.anchor_date = picked.isEmpty ? nil : picked
            onChange(next)
        }
    }
}

/// A slot's remove button names the exact dose: "Remove the 08:00 dose", or its number when it
/// has no time ("Remove dose 2"). TWIN: web `slotRemovalName`, Android `slotRemovalName`.
func slotRemovalName(_ slot: DoseSlotDto, _ index: Int) -> String {
    slot.time.map { "Remove the \($0) dose" } ?? "Remove dose \(index + 1)"
}

/// What one slot row says about its timing (TWIN: web/Android `RowTiming`).
enum RowTiming: Equatable {
    /// A conflict the schedule already had, or the server's refusal: "Use 21:00" / "Keep 08:00 without a label".
    case review(label: String, time: String, defaultTime: String, message: String, refused: Bool)
    /// A conflict the person just typed: "Use time only" / "Keep label time".
    case pending(label: String, time: String, message: String)

    var message: String {
        switch self {
        case let .review(_, _, _, message, _), let .pending(_, _, message): return message
        }
    }

    /// The row's timing for slot `i` of `value` (pure, so tests and the view agree).
    static func of(_ i: Int, value: DoseScheduleDto, original: DoseScheduleDto?,
                   refusal: ScheduleTimingRefusal?) -> RowTiming? {
        if let refusal, refusalSlotIndex(value.slots, refusal.slot_index, refusal.time) == i {
            return .review(label: refusal.label, time: refusal.time, defaultTime: refusal.default_time,
                           message: refusal.message, refused: true)
        }
        guard let c = timingConflicts(value).first(where: { $0.slot_index == i }) else { return nil }
        let message = timingWarning(c.label, c.time)
        let legacy = original.map(timingConflicts) ?? []
        if legacy.contains(where: { $0.label == c.label && $0.time == c.time }) {
            return .review(label: c.label, time: c.time, defaultTime: c.default_time, message: message, refused: false)
        }
        return .pending(label: c.label, time: c.time, message: message)
    }
}

/// Quick picks, the every-N-hours helper, then one row per dose time.
private struct DoseTimesSection: View {
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    let value: DoseScheduleDto
    let onChange: (DoseScheduleDto) -> Void
    let originalSchedule: DoseScheduleDto?
    let refusal: ScheduleTimingRefusal?
    let onRefusalResolved: () -> Void

    @AccessibilityFocusState private var focusedSlot: Int?
    @State private var announcement = ""
    @State private var spacingOpen = false
    @State private var hours = "4"
    @State private var from = "08:00"
    @State private var to = "20:00"

    var body: some View {
        let step = Int(hours) ?? 0
        let spaced = step >= 1 && !from.isEmpty && !to.isEmpty ? evenlySpacedTimes(from, step, to) : []
        let atCap = value.slots.count >= MAX_SLOTS
        VStack(alignment: .leading, spacing: 8) {
            Text("Times")
                .font(.subheadline)
                .accessibilityAddTraits(.isHeader)
            ChipRow(
                options: SCHEDULE_PRESETS.map { ($0.key, $0.label) },
                selected: SCHEDULE_PRESETS.first { $0.slots == value.slots }?.key ?? ""
            ) { onChange(applyPreset(value, $0)) }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("Quick picks")

            Button("Every few hours…") { spacingOpen.toggle() }
                .font(.subheadline)
                .accessibilityValue(spacingOpen ? "Expanded" : "Collapsed")
            if spacingOpen {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(alignment: .bottom, spacing: 8) {
                        Field("Every", text: $hours, keyboard: .numberPad)
                            .frame(maxWidth: 100)
                        MutedText("hours")
                            .padding(.bottom, 10)
                    }
                    HStack(spacing: 8) {
                        TimeField("From", value: from) { from = $0 }
                        TimeField("To", value: to) { to = $0 }
                    }
                    // Replaces every row with unlabelled times (reminders stay as they were):
                    // the helper describes the whole day, not extra doses.
                    Button("Apply") {
                        var next = value
                        next.slots = spaced.map { DoseSlotDto(time: $0, label: nil) }
                        onChange(next)
                    }
                    .buttonStyle(.bordered)
                    .disabled(spaced.isEmpty)
                }
                .padding(12)
                .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.brandBorder, lineWidth: 1))
            }

            ForEach(Array(value.slots.enumerated()), id: \.offset) { i, slot in
                let layout = dynamicTypeSize.isAccessibilitySize ? AnyLayout(VStackLayout(alignment: .leading, spacing: 8)) : AnyLayout(HStackLayout(alignment: .bottom, spacing: 8))
                let timing = RowTiming.of(i, value: value, original: originalSchedule, refusal: refusal)
                layout {
                    TimeField("Time \(i + 1)", value: slot.time ?? "") {
                        announcement = ""
                        onChange(setSlotTime(value, i, $0))
                    }
                        .frame(maxWidth: 150)
                        .accessibilityFocused($focusedSlot, equals: i)
                        .accessibilityHint(timing?.message ?? "")
                    SlotLabelMenu(index: i, selected: slot.label) { label in
                        announcement = label.map(labelTimeAnnouncement) ?? ""
                        if let label { announce(labelTimeAnnouncement(label)) }
                        onChange(setSlotLabel(value, i, label))
                    }
                    Button {
                        onChange(removeSlot(value, i))
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(
                                value.slots.count <= 1 ? Color.brandMutedFg.opacity(0.4) : Color.brandMutedFg
                            )
                            .frame(width: 36, height: 40)
                    }
                    .buttonStyle(.plain)
                    .disabled(value.slots.count <= 1)
                    .accessibilityLabel(slotRemovalName(slot, i))
                }
                if let timing {
                    TimingChoices(timing: timing) { next in
                        onChange(next(value, i))
                        if case .review(_, _, _, _, true) = timing { onRefusalResolved() }
                    }
                }
            }
            if !announcement.isEmpty {
                MutedText(announcement)
            }

            HStack(spacing: 12) {
                Button {
                    onChange(addSlot(value))
                } label: {
                    Label("Add a time", systemImage: "plus")
                }
                .buttonStyle(.bordered)
                .disabled(atCap)
                MutedText("Up to \(MAX_SLOTS) times a day")
            }
        }
        // The refused slot is focused once, when a refusal arrives — never re-stolen while editing.
        .onAppear { focusRefused(refusal) }
        .onChange(of: refusal) { _, next in focusRefused(next) }
    }

    private func focusRefused(_ refusal: ScheduleTimingRefusal?) {
        guard let refusal, let target = refusalSlotIndex(value.slots, refusal.slot_index, refusal.time) else { return }
        focusedSlot = target
    }
}

/// The review sentence for one slot and its two explicit choices — never a silent repair.
private struct TimingChoices: View {
    let timing: RowTiming
    let choose: ((DoseScheduleDto, Int) -> DoseScheduleDto) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(timing.message)
                .font(.subheadline.weight(.medium))
                .fixedSize(horizontal: false, vertical: true)
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { buttons }
                VStack(alignment: .leading, spacing: 8) { buttons }
            }
        }
        .padding(12)
        .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.brandBorder, lineWidth: 1))
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder private var buttons: some View {
        switch timing {
        case let .pending(label, time, _):
            choice(TIMING_USE_TIME_ONLY) { s, i in timingUseTimeOnly(s, i, time) }
            choice(TIMING_KEEP_LABEL_TIME) { s, i in timingUseLabelTime(s, i, label) }
        case let .review(label, time, defaultTime, _, _):
            choice(timingUseDefaultChoice(defaultTime)) { s, i in timingUseLabelTime(s, i, label) }
            choice(timingKeepTimeChoice(time)) { s, i in timingUseTimeOnly(s, i, time) }
        }
    }

    private func choice(_ title: String, _ next: @escaping (DoseScheduleDto, Int) -> DoseScheduleDto) -> some View {
        Button(title) { choose(next) }
            .buttonStyle(.bordered)
            .frame(minHeight: 44)
    }
}

/// "When" for one dose time: No label, then SLOT_LABELS grouped Routine / Meals. Picking a label
/// moves an untimed (or still-default) time to the label's default — `setSlotLabel`.
private struct SlotLabelMenu: View {
    let index: Int
    let selected: String?
    let onSelect: (String?) -> Void

    var body: some View {
        let current = selected.map(slotLabelText) ?? "No label"
        VStack(alignment: .leading, spacing: 4) {
            Text("When \(index + 1)")
                .font(.caption)
                .foregroundStyle(Color.brandMutedFg)
            Menu {
                Button {
                    onSelect(nil)
                } label: {
                    item("No label", selected == nil)
                }
                ForEach(DOSE_LABEL_GROUPS, id: \.0) { group, title in
                    Section(title) {
                        ForEach(SLOT_LABELS.filter { $0.group == group }, id: \.value) { l in
                            Button {
                                onSelect(l.value)
                            } label: {
                                item(l.label, selected == l.value)
                            }
                        }
                    }
                }
            } label: {
                HStack(spacing: 4) {
                    Text(current)
                        .font(.subheadline)
                        .foregroundStyle(Color.brandForeground)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                    Image(systemName: "chevron.up.chevron.down")
                        .font(.caption2)
                        .foregroundStyle(Color.brandMutedFg)
                        .accessibilityHidden(true)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 10)
                .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.brandBorder, lineWidth: 1))
            }
            .accessibilityLabel("When \(index + 1)")
            .accessibilityValue(current)
        }
    }

    @ViewBuilder
    private func item(_ text: String, _ on: Bool) -> some View {
        if on {
            Label(text, systemImage: "checkmark")
        } else {
            Text(text)
        }
    }
}
