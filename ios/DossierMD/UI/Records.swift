import Foundation
import SwiftUI

// Record date precision, vocabulary, status and coding twins.
// Twins: web `web/src/lib/records.ts` ↔ Android `ui/Records.kt` (same names, same copy).
// All three suites read ONE fixture, `tests/fixtures/record_dates_v1.json` (iOS:
// RecordDatePrecisionTests.swift; Android: RecordDatePrecisionTest.kt; web: records.test.ts).

enum RecordCopy {
    static let precisionDay = "Date"
    static let precisionYear = "Year only"
    static let precisionUnknown = "I don't know"
    static let approximate = "Approximate"
    static let yearField = "Year"
    static let dateUnknown = "Date unknown"
    static let around = "Around"
    static let chooseCode = "Choose a matching code"
    static let saveFreeText = "Save as free text"
    static let codingError = "Couldn't load coded suggestions. Try again, or save as free text."
    static let codingChoiceRequired = "This name changed. Choose a matching code, or save as free text."
    static let invalidDate = "Choose a valid date: a full date, a year between 1 and 9999, or I don't know. The end can't be before the start."
    static let yearGroupUnknown = "Date unknown"
}

/// day | year | unknown. A payload without a precision reads as day when it has a date.
func recordPrecision(_ precision: String?, day: String?) -> String {
    if let precision { return precision }
    return (day?.isEmpty == false) ? "day" : "unknown"
}

private func validYear(_ year: Int?) -> Int? {
    guard let year, (1...9999).contains(year) else { return nil }
    return year
}

private func paddedYear(_ year: Int) -> String {
    let text = String(year)
    return String(repeating: "0", count: max(0, 4 - text.count)) + text
}

/// The record's start label: "2015", "Around 2015", an account-formatted day ("~" when
/// approximate) or "Date unknown". A year is never shown as a 1 January day.
func recordDateLabel(precision: String?, year: Int?, day: String?, approximate: Bool = false) -> String {
    switch recordPrecision(precision, day: day) {
    case "year":
        guard let year = validYear(year) else { return RecordCopy.dateUnknown }
        return approximate ? "\(RecordCopy.around) \(paddedYear(year))" : paddedYear(year)
    case "day":
        guard let day, !day.isEmpty else { return RecordCopy.dateUnknown }
        return (approximate ? "~" : "") + fmtDate(day)
    default:
        return RecordCopy.dateUnknown
    }
}

func recordDateLabel(_ record: RecordOut) -> String {
    recordDateLabel(precision: record.date_precision, year: record.occurred_year, day: record.occurred_on,
                    approximate: record.occurred_on_approximate)
}

/// Start label plus " – " and the account-formatted end when one is set.
func recordDateRangeLabel(precision: String?, year: Int?, day: String?, approximate: Bool, endedOn: String?) -> String {
    let start = recordDateLabel(precision: precision, year: year, day: day, approximate: approximate)
    guard let endedOn, !endedOn.isEmpty else { return start }
    return "\(start) – \(fmtDate(endedOn))"
}

func recordDateRangeLabel(_ record: RecordOut) -> String {
    recordDateRangeLabel(precision: record.date_precision, year: record.occurred_year, day: record.occurred_on,
                         approximate: record.occurred_on_approximate, endedOn: record.ended_on)
}

/// Where a record sits on a timeline: an exact day, a year group, or the "Date unknown" group.
enum RecordDateGroup: Hashable {
    case day(String)
    case year(Int)
    case unknown
}

func recordDateGroup(precision: String?, year: Int?, day: String?) -> RecordDateGroup {
    switch recordPrecision(precision, day: day) {
    case "day":
        guard let day, !day.isEmpty else { return .unknown }
        return .day(day)
    case "year":
        return validYear(year).map { .year($0) } ?? .unknown
    default:
        return .unknown
    }
}

func recordDateGroup(_ record: RecordOut) -> RecordDateGroup {
    recordDateGroup(precision: record.date_precision, year: record.occurred_year, day: record.occurred_on)
}

/// Sort key for "newest first" lists holding all three precisions; unknown sorts last.
func recordSortKey(_ record: RecordOut) -> String {
    switch recordDateGroup(record) {
    case .day(let date): return date
    case .year(let year): return paddedYear(year)
    case .unknown: return ""
    }
}

struct RecordVocabulary: Equatable {
    let titleExample: String
    let dateLabel: String
    let statusFallback: String
}

private let recordVocabularyTable: [String: RecordVocabulary] = [
    "condition": RecordVocabulary(titleExample: "e.g. Type 2 diabetes", dateLabel: "Diagnosed", statusFallback: "Ongoing"),
    "allergy": RecordVocabulary(titleExample: "e.g. Penicillin allergy", dateLabel: "First noticed", statusFallback: "Recorded allergy"),
    "intolerance": RecordVocabulary(titleExample: "e.g. Lactose intolerance", dateLabel: "First noticed", statusFallback: "Recorded intolerance"),
    "procedure": RecordVocabulary(titleExample: "e.g. Knee replacement", dateLabel: "Procedure date", statusFallback: "Procedure"),
    "note": RecordVocabulary(titleExample: "e.g. Questions for my next appointment", dateLabel: "Note date", statusFallback: "Note"),
    "visit": RecordVocabulary(titleExample: "e.g. Cardiology appointment", dateLabel: "Visit date", statusFallback: "Visit"),
    "incident": RecordVocabulary(titleExample: "e.g. Fall at home", dateLabel: "Incident date", statusFallback: "Incident"),
    "family_history": RecordVocabulary(titleExample: "e.g. Family history of asthma", dateLabel: "Recorded date", statusFallback: "Family history"),
    "medication": RecordVocabulary(titleExample: "e.g. Amoxicillin", dateLabel: "Started", statusFallback: "Current"),
    "lab_result": RecordVocabulary(titleExample: "e.g. Blood count", dateLabel: "Test date", statusFallback: "Test result"),
    "immunization": RecordVocabulary(titleExample: "e.g. Flu vaccination", dateLabel: "Given", statusFallback: "Immunization"),
]

func recordVocabulary(_ type: String) -> RecordVocabulary {
    if let known = recordVocabularyTable[type] { return known }
    let words = type.replacingOccurrences(of: "_", with: " ")
    return RecordVocabulary(titleExample: "", dateLabel: "Date", statusFallback: words.prefix(1).uppercased() + words.dropFirst())
}

/// `today` is the account-zone ISO date (`today()`). Notes and procedures never read "Active".
func recordStatus(type: String, endedOn: String?, details: [String: String]?, today: String) -> String {
    let ended = (endedOn.map { !$0.isEmpty && $0 <= today }) ?? false
    switch type {
    case "condition", "allergy", "intolerance":
        return ended ? "Resolved" : recordVocabulary(type).statusFallback
    case "medication":
        return ended ? "Ended" : "Current"
    case "procedure":
        let outcome = details?["outcome"]?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return outcome.isEmpty ? "Procedure" : outcome
    default:
        return recordVocabulary(type).statusFallback
    }
}

func recordStatus(_ record: RecordOut, today: String = today()) -> String {
    recordStatus(type: record.record_type, endedOn: record.ended_on, details: record.details, today: today)
}

/// The record types the catalogue picker can code (catalogue-backed). Twins: web and Android
/// `isCodeableRecordType`.
func isCodeableRecordType(_ type: String) -> Bool { ["condition", "allergy", "intolerance"].contains(type) }

/// The editor's explicit coding decision. It never changes because a catalogue read failed.
enum RecordCoding: String, Codable, Hashable {
    case preserve, replace, clear
    case choiceRequired = "choice_required"
}

private func normalTitle(_ value: String) -> String {
    value.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ").lowercased()
}

/// Renaming a coded record needs a deliberate choice; returning to the saved name keeps the code.
func codingAfterTitleEdit(_ state: RecordCoding, hasCode: Bool, original: String, edited: String) -> RecordCoding {
    let same = normalTitle(original) == normalTitle(edited)
    switch state {
    case .preserve: return hasCode && !same ? .choiceRequired : .preserve
    case .choiceRequired: return same ? .preserve : .choiceRequired
    default: return state
    }
}

/// The edit's coding as it will be sent: a replace whose picked concept was dropped is re-decided
/// from the saved name; anything else is the person's decision. A coded record whose type the
/// picker can't code is never cleared silently — only a rename asks. Twin: Android `effectiveRecordCoding`.
func effectiveRecordCoding(_ state: RecordCoding, conceptSelected: Bool, hasCode: Bool, original: String, edited: String) -> RecordCoding {
    state == .replace && !conceptSelected ? codingAfterTitleEdit(.preserve, hasCode: hasCode, original: original, edited: edited) : state
}

/// The editor's date model. `occurredYear` is the text the person typed; switching precision keeps
/// every typed value, but only the selected precision's fields go on the wire.
struct RecordFormState: Equatable {
    var precision = "unknown"
    var occurredOn = ""
    var occurredYear = ""
    var approximate = false
    var endedOn = ""
}

/// A new record starts at "I don't know" (never today); an edit loads the record's resolved fields.
func recordFormState(_ record: RecordOut?) -> RecordFormState {
    guard let record else { return RecordFormState() }
    return RecordFormState(precision: recordPrecision(record.date_precision, day: record.occurred_on),
                           occurredOn: record.occurred_on ?? "",
                           occurredYear: record.occurred_year.map(String.init) ?? "",
                           approximate: record.occurred_on_approximate,
                           endedOn: record.ended_on ?? "")
}

/// Base-10 ASCII digits only, 1..9999 — "20.5", "+2015" and "2015 " are not years.
func parseRecordYear(_ text: String) -> Int? {
    guard !text.isEmpty, text.count <= 4, text.unicodeScalars.allSatisfy({ ("0"..."9").contains($0) }),
          let year = Int(text), (1...9999).contains(year) else { return nil }
    return year
}

/// `RecordCopy.invalidDate` or nil. Save stays disabled while this is non-nil.
func recordDateError(_ state: RecordFormState) -> String? {
    let end = state.endedOn.trimmingCharacters(in: .whitespaces)
    let bad: Bool
    switch state.precision {
    case "day":
        let start = state.occurredOn.trimmingCharacters(in: .whitespaces)
        bad = start.isEmpty || (!end.isEmpty && end < start)
    case "year":
        if let year = parseRecordYear(state.occurredYear) { bad = !end.isEmpty && String(end.prefix(4)) < paddedYear(year) } else { bad = true }
    default:
        bad = false
    }
    return bad ? RecordCopy.invalidDate : nil
}

/// The five date keys exactly as the server takes them; unknown forces approximate false.
struct RecordDates: Equatable {
    var date_precision: String
    var occurred_on: String?
    var occurred_year: Int?
    var occurred_on_approximate: Bool
    var ended_on: String?
}

func recordDates(_ state: RecordFormState) -> RecordDates {
    let start = state.occurredOn.trimmingCharacters(in: .whitespaces)
    let end = state.endedOn.trimmingCharacters(in: .whitespaces)
    return RecordDates(date_precision: state.precision,
                       occurred_on: state.precision == "day" && !start.isEmpty ? start : nil,
                       occurred_year: state.precision == "year" ? parseRecordYear(state.occurredYear) : nil,
                       occurred_on_approximate: state.precision != "unknown" && state.approximate,
                       ended_on: end.isEmpty ? nil : end)
}

extension RecordCreate {
    /// A create body's dates: always names its precision (a year needs it).
    func withDates(_ dates: RecordDates) -> RecordCreate {
        var copy = self
        copy.date_precision = dates.date_precision
        copy.occurred_on = dates.occurred_on
        copy.occurred_year = dates.occurred_year
        copy.occurred_on_approximate = dates.occurred_on_approximate
        copy.ended_on = dates.ended_on
        return copy
    }
}

private let recordPrecisionChoices: [(String, String)] = [
    ("day", RecordCopy.precisionDay), ("year", RecordCopy.precisionYear), ("unknown", RecordCopy.precisionUnknown),
]

/// The canonical record date fields (precision radio group, account-format date / numeric year,
/// approximate, error). Shared by AddRecordDialog and the onboarding record step. Twins: Android
/// `RecordDateFields` (ui/Records.kt), web `components/RecordForm.tsx` date block.
struct RecordDateFields: View {
    let state: RecordFormState
    let dateLabel: String
    var enabled = true
    let onChange: (RecordFormState) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            // The visible group label; the segmented control carries the same accessible name.
            MutedText(dateLabel)
                .accessibilityHidden(true)
            Picker(dateLabel, selection: Binding(get: { state.precision }, set: { var next = state; next.precision = $0; onChange(next) })) {
                ForEach(recordPrecisionChoices, id: \.0) { key, label in Text(label).tag(key) }
            }
            .pickerStyle(.segmented)
            .accessibilityLabel(dateLabel)
            .disabled(!enabled)
            switch state.precision {
            case "day":
                DateField(RecordCopy.precisionDay, value: state.occurredOn) { var next = state; next.occurredOn = $0; onChange(next) }
                    .disabled(!enabled)
            case "year":
                Field(RecordCopy.yearField, text: Binding(get: { state.occurredYear }, set: {
                    var next = state; next.occurredYear = $0; onChange(next)
                }), keyboard: .numberPad)
                .disabled(!enabled)
            default:
                EmptyView()
            }
            if state.precision != "unknown" {
                ToggleRow(label: RecordCopy.approximate, checked: state.approximate, enabled: enabled) { var next = state; next.approximate = $0; onChange(next) }
            }
            if let message = recordDateError(state) {
                WriteErrorText(message: message)
                    .accessibilityAddTraits(.updatesFrequently)
                    .onAppear { AccessibilityNotification.Announcement(message).post() }
            }
        }
    }
}

/// A renamed coded record: Save stays off until the person chooses a code or free text.
struct RecordCodingChoice: View {
    var enabled = true
    let onChooseCode: (() -> Void)?
    let onSaveFreeText: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(RecordCopy.codingChoiceRequired)
                .onAppear { AccessibilityNotification.Announcement(RecordCopy.codingChoiceRequired).post() }
            if let onChooseCode { Button(RecordCopy.chooseCode, action: onChooseCode).disabled(!enabled) }
            Button(RecordCopy.saveFreeText, action: onSaveFreeText).disabled(!enabled)
        }
    }
}
