import SwiftUI

// What the medication and supplement forms check before they save: the dose pair and a course's
// length, with the one field group for each. TWIN: web lib/regimenCreation.ts and
// components/RegimenDoseFields.tsx ↔ Android ui/RegimenCreation.kt, on the same literal vectors
// (RegimenCreationTests). The dose rule is the server's `validate_regimen_dose`
// (app/services/supplement.py).

let DOSE_NOT_KNOWN = "Dose not known"
/// The server's own sentence for a half-filled pair (422 `regimen_dose_invalid`).
let REGIMEN_DOSE_PROMPT = "Enter an amount and unit, or choose Dose not known."
let COURSE_DAYS_REQUIRED = "Enter how many days the course lasts."

struct RegimenDose: Equatable {
    let dose: Double?
    let dose_unit: String?
}

/// The pair to save: a positive amount with a unit, or two nils when the dose isn't known. Nil when
/// it is neither, which holds Save.
func regimenDose(_ amount: String, _ unit: String, unknown: Bool) -> RegimenDose? {
    if unknown { return RegimenDose(dose: nil, dose_unit: nil) }
    let trimmed = unit.jsTrim()
    guard let dose = parseNumber(amount), dose.isFinite, dose > 0, !trimmed.isEmpty else { return nil }
    return RegimenDose(dose: dose, dose_unit: trimmed)
}

/// A course's length in whole days, 1 to 9999: ASCII digits only. Nil for anything else.
func parseCourseDays(_ raw: String) -> Int? {
    let digits = raw.jsTrim().utf8
    guard (1...4).contains(digits.count), digits.allSatisfy({ (48...57).contains($0) }),
          let days = Int(raw.jsTrim()), days > 0 else { return nil }
    return days
}

/// The day a course's length counts from: the start of its latest period, so a course started again
/// counts from that day and not from its first start. ISO dates; nil when none is known.
func courseStart(_ startedOn: String?, _ spans: [SupplementSpanOut]?) -> String? {
    (spans ?? []).map(\.started_on).max() ?? startedOn
}

/// The dose as the form holds it.
struct DoseDraft: Hashable {
    var amount = ""
    var unit = ""
    var unknown = false

    var parsed: RegimenDose? { regimenDose(amount, unit, unknown: unknown) }

    /// `parsed`, or an old half-filled pair as it stands — for a body only compared or held as a draft.
    var asTyped: RegimenDose {
        parsed ?? RegimenDose(dose: parseNumber(amount), dose_unit: unit.jsTrim().isEmpty ? nil : unit.jsTrim())
    }
}

/// A stored, suggested or drafted dose in the form's shape, a half-filled pair included. `unknown`
/// is for an item already saved without a dose; a new one is never answered for the person.
func doseDraft(_ dose: Double?, _ unit: String?, unknown: Bool = false) -> DoseDraft {
    DoseDraft(amount: dose.map { formatDecimalInput($0) } ?? "", unit: unit ?? "",
              unknown: unknown && dose == nil && (unit ?? "").isEmpty)
}

private func doseAmountError(_ raw: String) -> String? {
    if raw.jsTrim().isEmpty { return nil }
    guard let value = parseNumber(raw) else { return "Enter a number using a dot or comma." }
    return value <= 0 ? "Enter an amount above zero." : nil
}

/// The one dose group: amount, unit and "Dose not known". Callers hold Save while
/// `DoseDraft.parsed` is nil.
struct RegimenDoseFields: View {
    @Binding var value: DoseDraft

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            DecimalField("Dose", text: $value.amount, enabled: !value.unknown,
                         error: doseAmountError(value.amount)) { _, _ in }
            // A new identity when the answer changes, so a cleared custom unit leaves "Other…".
            DoseUnitPicker(value.unit) { value.unit = $0 }
                .id(value.unknown)
                .disabled(value.unknown)
            ToggleRow(label: DOSE_NOT_KNOWN, checked: value.unknown, onChange: { value = DoseDraft(unknown: $0) })
            if value.parsed == nil { MutedText(REGIMEN_DOSE_PROMPT) }
        }
    }
}

/// A course's length. Callers hold Save while `parseCourseDays` is nil.
struct CourseDaysField: View {
    @Binding var text: String

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Field("Course length (days)", text: $text, keyboard: .numberPad)
                .accessibilityHint(parseCourseDays(text) == nil ? COURSE_DAYS_REQUIRED : "")
            if parseCourseDays(text) == nil {
                Text(COURSE_DAYS_REQUIRED)
                    .font(.caption)
                    .foregroundStyle(Color.brandDestructive)
                    .accessibilityHidden(true)
            }
            MutedText("Reminders stop at the end of the course.")
        }
    }
}

/// Dose-unit picker: chips of common units (not a free-text field) + an "Other…" chip that
/// reveals a field for a rare unlisted unit.
struct DoseUnitPicker: View {
    let value: String
    let onChange: (String) -> Void
    @State private var custom: Bool

    init(_ value: String, onChange: @escaping (String) -> Void) {
        self.value = value
        self.onChange = onChange
        self._custom = State(initialValue: !value.isEmpty && !DOSE_UNITS.contains(value))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Unit")
                .font(.caption)
                .foregroundStyle(Color.brandMutedFg)
            ChipRow(
                options: DOSE_UNITS.map { ($0, $0) } + [("__custom", "Other…")],
                selected: custom ? "__custom" : value
            ) { picked in
                if picked == "__custom" {
                    custom = true
                    onChange("")
                } else {
                    custom = false
                    onChange(picked)
                }
            }
            if custom {
                Field("Custom unit", text: Binding(get: { value }, set: onChange))
            }
        }
    }
}
