import SwiftUI

// Twins: web components/ui/input.tsx ↔ Android ui/Pickers.kt.
// Port of android ui/Pickers.kt — tap-to-pick date/time fields shared by the write dialogs:
// no free-text YYYY-MM-DD / HH:MM typing. The visible field is read-only and displays per the
// user's date/time format preference; the STORED value stays ISO ("YYYY-MM-DD" / "HH:MM"),
// exactly like Android/web. Pickers open in sheets (the DatePickerDialog substitution).

/// Parse "YYYY-MM-DD" into a Date at local start-of-day (nil when blank/invalid) — the picker
/// initial-selection twin of Kotlin `dateToMillis`.
private func dateFieldDate(_ value: String) -> Date? {
    let parts = value.split(separator: "-")
    guard parts.count == 3,
          let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2])
    else { return nil }
    var comps = DateComponents()
    comps.year = y
    comps.month = m
    comps.day = d
    // ISO dates are Gregorian, whatever calendar the phone uses.
    return Calendar(identifier: .gregorian).date(from: comps)
}

/// Tap-to-pick date field: displays per the family-wide date format; stores ISO
/// ("YYYY-MM-DD"). [max]/[min] (ISO) bound what the calendar offers — the twin of the web
/// `<Input type="date" max=… />` caps, so a day that can't be logged can't be picked.
struct DateField: View {
    let label: String
    let value: String
    var min: String? = nil
    var max: String? = nil
    /// False where the same words already stand above the field; VoiceOver still says them.
    var showLabel = true
    let onChange: (String) -> Void
    @State private var show = false

    init(
        _ label: String,
        value: String,
        min: String? = nil,
        max: String? = nil,
        showLabel: Bool = true,
        onChange: @escaping (String) -> Void
    ) {
        self.label = label
        self.value = value
        self.min = min
        self.max = max
        self.showLabel = showLabel
        self.onChange = onChange
    }

    var body: some View {
        Button {
            show = true
        } label: {
            ReadOnlyField(label: showLabel ? label : "", display: fmtDate(value), placeholder: "Pick a date")
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
        .accessibilityValue(fmtDate(value).isEmpty ? "No date" : fmtDate(value))
        .sheet(isPresented: $show) {
            DatePickerSheet(initial: value, min: min, max: max, onPick: onChange)
        }
    }
}

/// Opens the shared date picker from arbitrary [content] (no text field) — for inline pickers
/// like the nutrition day stepper's centre label, where the date trigger lives *between* the
/// prev/next chevrons rather than on its own line.
struct DatePickerButton<Content: View>: View {
    let value: String
    let onChange: (String) -> Void
    @ViewBuilder let content: () -> Content
    @State private var show = false

    init(value: String, onChange: @escaping (String) -> Void, @ViewBuilder content: @escaping () -> Content) {
        self.value = value
        self.onChange = onChange
        self.content = content
    }

    var body: some View {
        Button {
            show = true
        } label: {
            content()
        }
        .buttonStyle(.plain)
        .sheet(isPresented: $show) {
            DatePickerSheet(initial: value, onPick: onChange)
        }
    }
}

/// The day the calendar opens on: the value, else today, but never past [max]. The phone can already
/// be on the day after the account's today, and OK would then save a date past the limit.
func datePickerStart(_ value: String, max: String?, now: Date = Date()) -> Date {
    if let day = dateFieldDate(value) { return day }
    guard let last = max.flatMap({ dateFieldDate($0) }) else { return now }
    return min(now, last)
}

/// The shared graphical calendar sheet with Cancel/OK — commits the picked civil date as ISO.
/// [min]/[max] (ISO) clamp the selectable range; either may be omitted.
private struct DatePickerSheet: View {
    let initial: String
    var min: String? = nil
    var max: String? = nil
    let onPick: (String) -> Void
    @State private var date: Date
    @Environment(\.dismiss) private var dismiss

    init(initial: String, min: String? = nil, max: String? = nil, onPick: @escaping (String) -> Void) {
        self.initial = initial
        self.min = min
        self.max = max
        self.onPick = onPick
        self._date = State(initialValue: datePickerStart(initial, max: max))
    }

    /// End-of-day for the upper bound so the capped day itself stays selectable.
    private var upper: Date? {
        guard let max, let d = dateFieldDate(max) else { return nil }
        return Calendar.current.date(byAdding: DateComponents(day: 1, second: -1), to: d)
    }

    private var lower: Date? { min.flatMap { dateFieldDate($0) } }

    @ViewBuilder private var picker: some View {
        if let lower, let upper {
            DatePicker("Pick a date", selection: $date, in: lower...upper, displayedComponents: [.date])
        } else if let upper {
            DatePicker("Pick a date", selection: $date, in: ...upper, displayedComponents: [.date])
        } else if let lower {
            DatePicker("Pick a date", selection: $date, in: lower..., displayedComponents: [.date])
        } else {
            DatePicker("Pick a date", selection: $date, displayedComponents: [.date])
        }
    }

    var body: some View {
        VStack(spacing: 8) {
            picker
                .datePickerStyle(.graphical)
                .labelsHidden()
            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                Button("OK") {
                    onPick(isoDate(date, in: .current)) // the picker itself works in the device calendar
                    dismiss()
                }
                .fontWeight(.semibold)
            }
            .padding(.horizontal)
        }
        .padding(.vertical, 16)
        .presentationDetents([.medium, .large])
    }
}

/// Tap-to-pick time field: displays per the family-wide time format (12/24h); stores "HH:MM".
struct TimeField: View {
    let label: String
    let value: String
    let onChange: (String) -> Void
    @State private var show = false

    init(_ label: String, value: String, onChange: @escaping (String) -> Void) {
        self.label = label
        self.value = value
        self.onChange = onChange
    }

    var body: some View {
        Button {
            show = true
        } label: {
            ReadOnlyField(label: label, display: value.isEmpty ? "" : fmtTime(value), placeholder: "Pick a time")
        }
        .buttonStyle(.plain)
        .accessibilityLabel(label)
        .accessibilityValue(value.isEmpty ? "No time" : fmtTime(value))
        .sheet(isPresented: $show) {
            TimePickerSheet(initial: value, onPick: onChange)
        }
    }
}

struct TimePickerSheet: View {
    let initial: String
    let onPick: (String) -> Void
    @State private var time: Date
    @Environment(\.dismiss) private var dismiss

    init(initial: String, onPick: @escaping (String) -> Void) {
        self.initial = initial
        self.onPick = onPick
        let parts = initial.split(separator: ":")
        var comps = DateComponents()
        comps.hour = parts.count > 0 ? Int(parts[0]) ?? 9 : 9
        comps.minute = parts.count > 1 ? Int(parts[1]) ?? 0 : 0
        self._time = State(initialValue: Calendar.current.date(from: comps) ?? Date())
    }

    var body: some View {
        VStack(spacing: 8) {
            DatePicker("Pick a time", selection: $time, displayedComponents: [.hourAndMinute])
                .datePickerStyle(.wheel)
                // English clock locale is independent of date order; keep the selected Date state.
                .environment(\.locale, Locale(identifier: DateFormatPrefs.context.hourCycle == "h12" ? "en-US-u-hc-h12" : "en-GB-u-hc-h23"))
                .labelsHidden()
            HStack {
                Button("Clear") {
                    onPick("")
                    dismiss()
                }
                Spacer()
                Button("Cancel") { dismiss() }
                Button("OK") {
                    let c = Calendar.current.dateComponents([.hour, .minute], from: time)
                    onPick(String(format: "%02d:%02d", c.hour ?? 0, c.minute ?? 0))
                    dismiss()
                }
                .fontWeight(.semibold)
            }
            .padding(.horizontal)
        }
        .padding(.vertical, 16)
        .presentationDetents([.medium])
    }
}

/// Precision-aware date of birth: a chip toggle between **Exact date** (the calendar picker,
/// for children/growth) and **Year only** (a tap-a-year grid, for older relatives — no
/// calendar-spelunking). Owns both fields, deriving/clearing the other as the mode changes so
/// birth_date and birth_year never drift. Twin: web `BirthDateField` + Android Pickers.kt.
///
/// `allowUnknown` adds the web's **Unknown** choice (web parity): an explicit "nobody knows
/// when they were born" that clears both values (restored on leaving it), so nobody invents a year
/// for a relative. Only for people without a login.
struct BirthDateField: View {
    let birthDate: String
    let birthYear: String
    let onChange: (_ birthDate: String, _ birthYear: String) -> Void
    var required: Bool = false
    var allowUnknown: Bool = false
    var onUnknownChange: (Bool) -> Void = { _ in }
    @State private var precision: String
    @State private var beforeUnknown = ("", "")
    // The exact date left behind by Year only or Unknown: coming back restores it while its year still stands.
    @State private var lastExactDate = ""
    private func restored(_ year: String) -> String { !lastExactDate.isEmpty && lastExactDate.prefix(4) == year ? lastExactDate : "" }

    init(
        birthDate: String,
        birthYear: String,
        onChange: @escaping (_ birthDate: String, _ birthYear: String) -> Void,
        required: Bool = false,
        allowUnknown: Bool = false,
        unknown: Bool = false,
        onUnknownChange: @escaping (Bool) -> Void = { _ in }
    ) {
        self.birthDate = birthDate
        self.birthYear = birthYear
        self.onChange = onChange
        self.required = required
        self.allowUnknown = allowUnknown
        self.onUnknownChange = onUnknownChange
        self._precision = State(
            initialValue: allowUnknown && unknown ? "unknown" : (!birthDate.isEmpty ? "date" : (!birthYear.isEmpty ? "year" : "date"))
        )
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            MutedText("Date of birth" + (required ? "" : " (optional)"))
            ChipRow(
                options: [("date", "Exact date"), ("year", "Year only")] + (allowUnknown ? [("unknown", "Unknown")] : []),
                selected: precision
            ) { p in
                let wasUnknown = precision == "unknown"
                if precision == "date" && p != "date" { lastExactDate = birthDate }
                precision = p
                if p == "unknown" {
                    beforeUnknown = (birthDate, birthYear); onChange("", ""); onUnknownChange(true)
                } else if wasUnknown {
                    onUnknownChange(false)
                    let (d, y) = beforeUnknown
                    if p == "year" { onChange("", y.isEmpty ? String(d.prefix(4)) : y) }
                    else { onChange(d.isEmpty ? restored(y) : d, d.isEmpty ? y : String(d.prefix(4))) }
                } else if p == "year" {
                    onChange("", birthYear.isEmpty ? String(birthDate.prefix(4)) : birthYear)
                } else if birthDate.isEmpty, !restored(birthYear).isEmpty {
                    onChange(restored(birthYear), birthYear)
                }
            }
            if precision == "date" {
                DateField("Date of birth", value: birthDate, showLabel: false) { d in
                    onChange(d, String(d.prefix(4)))
                }
            } else if precision == "year" {
                YearField(value: birthYear) { y in
                    onChange("", y)
                }
            } else {
                MutedText(birthUnknownNote)
            }
        }
    }
}

/// Twin: web BirthDateField's Unknown note (byte-identical) ↔ Android `BIRTH_UNKNOWN_NOTE`.
let birthUnknownNote = "Fine for a relative whose birth date isn't known. Age-based features (growth charts, vaccine timing, screening) stay off until you add it."

/// Read-only field that opens a tap-a-year grid (fast to reach 1948, unlike a calendar).
struct YearField: View {
    let value: String
    let onChange: (String) -> Void
    @State private var show = false

    var body: some View {
        Button {
            show = true
        } label: {
            ReadOnlyField(label: "Year of birth", display: value, placeholder: "Pick a year")
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Year of birth")
        .accessibilityValue(value.isEmpty ? "No year" : value)
        .sheet(isPresented: $show) {
            YearPickerSheet(selected: Int(value)) { y in
                onChange(String(y))
                show = false
            }
        }
    }
}

private struct YearPickerSheet: View {
    let selected: Int?
    let onPick: (Int) -> Void
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let currentYear = LocalDate.now().year
        let years = Array(stride(from: currentYear, through: 1900, by: -1))
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Year of birth").font(.headline)
                Spacer()
                Button("Cancel") { dismiss() }
            }
            .padding(.horizontal)
            ScrollView {
                LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: 4), spacing: 4) {
                    ForEach(years, id: \.self) { y in
                        Button {
                            onPick(y)
                        } label: {
                            Text(String(y))
                                .font(.body)
                                .fontWeight(y == selected ? .bold : .regular)
                                .foregroundStyle(y == selected ? Color.brandPrimary : Color.brandForeground)
                                .frame(maxWidth: .infinity)
                                .padding(.vertical, 10)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal)
            }
        }
        .padding(.vertical, 16)
        .presentationDetents([.medium, .large])
    }
}
