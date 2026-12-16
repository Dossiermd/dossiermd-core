import SwiftUI

// Typed age at onset: the label formatter, the record form's onset model and its copy.
// Twins: web `web/src/lib/recordOnset.ts` ↔ Android `ui/RecordOnset.kt` (same names, same copy).
// Pinned by RecordOnsetTests.swift ↔ RecordOnsetTest.kt ↔ recordOnset.test.ts.

enum OnsetCopy {
    static let field = "Age at onset"
    static let age = "Age"
    static let invalid = "Enter an age from 0 to 130, or choose unknown."
    static let hereditary = "Relevant to blood relatives"
    static let hereditaryExplanation =
        "This can help blood relatives understand their family history. Keep private still controls whether it can be shared."
}

/// The age-at-onset choices: wire precision to label.
let ONSET_PRECISIONS: [(String, String)] = [
    ("years", "Exact age"),
    ("approximate", "Approximate age"),
    ("unknown", "I don't know"),
]

/// "Onset at age 42" / "Onset around age 42" / "Onset age unknown". Anything but a whole age 0–130
/// with an exact or approximate precision reads as unknown; an age is never inferred from a date.
func onsetAgeLabel(_ years: Int?, _ precision: String?) -> String {
    guard let years, (0...130).contains(years) else { return "Onset age unknown" }
    switch precision {
    case "years": return "Onset at age \(years)"
    case "approximate": return "Onset around age \(years)"
    default: return "Onset age unknown"
    }
}

/// The editor's onset model. `age` is the text typed; "unknown" ignores it.
struct OnsetFormState: Equatable {
    var precision: String = "unknown"
    var age: String = ""
}

/// An edit seeds from the typed output (an old record without it reads unknown).
func onsetFormState(_ record: RecordOut?) -> OnsetFormState {
    guard let years = record?.onset_age_years, (0...130).contains(years),
          let precision = record?.onset_age_precision, precision == "years" || precision == "approximate"
    else { return OnsetFormState() }
    return OnsetFormState(precision: precision, age: String(years))
}

private func parseOnsetAge(_ text: String) -> Int? {
    guard !text.isEmpty, text.count <= 3, text.unicodeScalars.allSatisfy({ ("0"..."9").contains($0) }),
          let value = Int(text), (0...130).contains(value) else { return nil }
    return value
}

/// `OnsetCopy.invalid` or nil. Save stays disabled while this is non-nil.
func onsetError(_ state: OnsetFormState) -> String? {
    state.precision != "unknown" && parseOnsetAge(state.age) == nil ? OnsetCopy.invalid : nil
}

/// The typed pair sent to the server: unknown always sends a nil age.
func onsetFields(_ state: OnsetFormState) -> (years: Int?, precision: String) {
    state.precision == "unknown" ? (nil, "unknown") : (parseOnsetAge(state.age), state.precision)
}

/// The form shows the onset fields for a condition or family-history record, or any record that
/// already holds a known onset (so it can still be read and cleared). Twin: web `showsOnsetField`.
func showsOnsetField(_ type: String, _ existing: RecordOut?) -> Bool {
    type == "condition" || type == "family_history" || onsetFormState(existing).precision != "unknown"
}

/// The onset pair a save sends, or nil to omit it: a create sends it only when known; an edit only
/// when it changed from `initial` (a clear is nil + "unknown"). Twin: Android `onsetWirePair`.
func onsetWirePair(_ state: OnsetFormState, initial: OnsetFormState?, shown: Bool) -> (years: Int?, precision: String)? {
    guard shown else { return nil }
    let pair = onsetFields(state)
    guard let initial else { return pair.precision == "unknown" ? nil : pair }
    let before = onsetFields(initial)
    return before.years == pair.years && before.precision == pair.precision ? nil : pair
}

private let reservedOnsetKeys: Set<String> = ["onset_age_years", "onset_age_precision"]

/// `RecordOut.details` echoes the reserved onset keys; a write sends the typed fields instead (an
/// echoed stale pair beside a changed typed pair is the server's deliberate 422 conflict).
func withoutOnsetKeys(_ details: [String: String]?) -> [String: String]? {
    guard let details else { return nil }
    let kept = details.filter { !reservedOnsetKeys.contains($0.key) }
    return kept.isEmpty ? nil : kept
}

/// The canonical age-at-onset fields of the record form. Twins: web `RecordForm` onset block,
/// Android `RecordOnsetFields` in `ui/RecordOnset.kt`.
struct RecordOnsetFields: View {
    let state: OnsetFormState
    var enabled = true
    let onChange: (OnsetFormState) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            MutedText(OnsetCopy.field)
                .accessibilityHidden(true)
            Picker(OnsetCopy.field, selection: Binding(get: { state.precision }, set: { var next = state; next.precision = $0; onChange(next) })) {
                ForEach(ONSET_PRECISIONS, id: \.0) { key, label in Text(label).tag(key) }
            }
            .pickerStyle(.segmented)
            .accessibilityLabel(OnsetCopy.field)
            .disabled(!enabled)
            if state.precision != "unknown" {
                Field(OnsetCopy.age, text: Binding(get: { state.age }, set: {
                    var next = state; next.age = $0; onChange(next)
                }), keyboard: .numberPad)
                .disabled(!enabled)
            }
            if let message = onsetError(state) {
                WriteErrorText(message: message)
                    .accessibilityAddTraits(.updatesFrequently)
                    .onAppear { AccessibilityNotification.Announcement(message).post() }
            }
        }
    }
}
