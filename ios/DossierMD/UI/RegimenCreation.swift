import SwiftUI

// What the medication and supplement forms check before they save: the dose pair and a course's
// length, with the one field group for each, and the review of an entry the person already has.
// TWIN: web lib/regimenCreation.ts and components/RegimenDoseFields.tsx ↔ Android ui/RegimenCreation.kt, on the same literal vectors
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

/// Whole days from one ISO date to another, both counted, as the length field shows them. Empty when
/// either is missing or the end is before the start.
func courseLength(_ started: String?, _ ended: String?) -> String {
    guard let started, let ended, suppCivilDate(started) != nil, suppCivilDate(ended) != nil else { return "" }
    let days = daysBetweenIso(started, ended) + 1
    return days > 0 ? String(days) : ""
}

/// The last day of a course of `days` started again on `today`, the day of its own schedule. One
/// whose planned start is still ahead begins then, as on the server.
func restartedCourseEnd(_ startedOn: String?, _ today: String, _ days: Int) -> String {
    suppAddDaysIso(max(startedOn ?? today, today), days - 1)
}

// MARK: - a possible duplicate

/// The fixed copy of the duplicate review. TWIN: web `DUPLICATE_REVIEW_COPY` ↔ Android `DuplicateReviewCopy`.
enum DuplicateReviewCopy {
    static func createTitle(_ what: String) -> String { "You already have \(what). Add another?" }
    static let restartTitle = "Start taking again?"
    static func person(_ name: String) -> String { "For \(name)" }
    static let personUnavailable = "Person unavailable. Try again."
    static let support = "Use another entry for a different strength or course."
    static let view = "View existing"
    static let add = "Add another"
    static let restart = "Start taking again"
    static let back = "Go back"
}
/// The server's 409 `regimen_intent_changed`: this attempt was already saved, with other details.
let REGIMEN_INTENT_CHANGED = "This entry was already saved with different details."

/// `detail` of DossierMD's own JSON 409; nil for anything else.
func conflictDetail(_ error: Error?) -> [String: Any]? {
    guard OfflinePolicy.isApiRejection(error, statusCodes: [409]) else { return nil }
    return (error as? ApiError)?.httpError.structuredDetail
}
/// `detail.code` of the same answer.
func conflictCode(_ error: Error?) -> String? { conflictDetail(error)?["code"] as? String }
private let duplicateChanged = "regimen_duplicate_review_changed"
private let duplicateCodes: Set<String> = ["regimen_duplicate_review_required", duplicateChanged]

/// The server compared the entry with the person's list before it stored anything: the write's key
/// is not spent, and the same key sends the confirmation.
func isDuplicateRefusal(_ error: Error?) -> Bool {
    conflictCode(error).map(duplicateCodes.contains) ?? false
}

/// The unit an item is counted in now, from the refusal of a stock amount typed in another one (409
/// `supply_unit_changed`). The server reads its receipt for the key before it compares the units, so
/// nothing is stored under this key and it sends the checked amount. TWIN: web / Android `supplyUnitNow`.
func supplyUnitNow(_ error: Error?) -> String? {
    guard let detail = conflictDetail(error), detail["code"] as? String == "supply_unit_changed" else { return nil }
    return detail["unit"] as? String
}

/// The review a duplicate refusal asks for. Nil when it is something else, carries no version to
/// confirm with (an automated caller), or answers for another person or kind than was sent.
func duplicateReview(_ error: Error?, memberId: String, kind: String) -> RegimenDuplicateReviewDetail? {
    guard let detail = conflictDetail(error), isDuplicateRefusal(error),
          let data = try? JSONSerialization.data(withJSONObject: detail),
          let review = try? JSONDecoder().decode(RegimenDuplicateReviewDetail.self, from: data),
          review.member_id == memberId, review.kind == kind, review.review_version != nil else { return nil }
    return review
}

/// The entry a 409 `regimen_intent_changed` names.
func savedRegimenEntry(_ error: Error?) -> RegimenIntentChangedDetail? {
    guard let detail = conflictDetail(error), detail["code"] as? String == "regimen_intent_changed",
          let id = detail["resource_id"] as? String, let member = detail["member_id"] as? String else { return nil }
    return RegimenIntentChangedDetail(code: "regimen_intent_changed", resource_id: id, member_id: member)
}

/// A body that can carry the person's confirmation of a review.
protocol DuplicateConfirmable {
    var confirm_duplicate: Bool? { get set }
    var review_version: String? { get set }
}
extension SupplementCreate: DuplicateConfirmable {}
extension SupplementUpdate: DuplicateConfirmable {}

/// `body` with the person's confirmation of `review`, or without any.
func confirmingDuplicate<B: DuplicateConfirmable>(_ body: B, _ review: RegimenDuplicateReviewDetail?) -> B {
    var out = body
    out.confirm_duplicate = review == nil ? nil : true
    out.review_version = review?.review_version
    return out
}

/// Sends a create or restart. When the entries it was confirmed against are gone there is nothing
/// left to review, so it goes once more as an ordinary one (`unconfirmed`).
func sendRegimen<B, R>(_ body: B, unconfirmed: () throws -> B, _ send: (B) async throws -> R) async throws -> R {
    do { return try await send(body) } catch {
        guard let detail = conflictDetail(error), detail["code"] as? String == duplicateChanged,
              (detail["candidates"] as? [Any])?.isEmpty == true else { throw error }
        return try await send(try unconfirmed())
    }
}

/// `sendRegimen` for a frozen create.
func sendRegimen<R>(_ snapshot: WriteSnapshot, _ send: (String) async throws -> R) async throws -> R {
    try await sendRegimen(snapshot.bodyJson, unconfirmed: {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        return String(decoding: try encoder.encode(confirmingDuplicate(snapshot.decoded(SupplementCreate.self), nil)), as: UTF8.self)
    }, send)
}

/// "5 mg", or "Dose not known" for a missing or half-filled one.
func candidateAmount(_ c: RegimenDuplicateCandidate) -> String {
    guard let dose = c.dose, dose > 0, let unit = c.dose_unit, !unit.isEmpty else { return DOSE_NOT_KNOWN }
    return "\(formatDecimalInput(dose)) \(unit)"
}

/// What the title says the person already has: the name, with the amount when it is known.
func candidateTitle(_ c: RegimenDuplicateCandidate) -> String {
    let amount = candidateAmount(c)
    return amount == DOSE_NOT_KNOWN ? c.name : "\(c.name) \(amount)"
}

/// A course's dates in the account's format; nil for an ongoing entry.
func candidateCourse(_ c: RegimenDuplicateCandidate, _ format: (String) -> String) -> String? {
    guard c.is_course else { return nil }
    guard let start = c.started_on, !start.isEmpty else { return "Course" }
    guard let end = c.ended_on, !end.isEmpty else { return "Course from \(format(start))" }
    return "Course, \(format(start)) to \(format(end))"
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

/// A lost edit that the server refuses to replay. TWIN: web AddSupplementDialog edit `reviewCopy` / Android ui/RegimenCreation.kt.
let REGIMEN_EDIT_SPENT = "This save can't be sent again. Close this form and check what was saved before you change it again."
