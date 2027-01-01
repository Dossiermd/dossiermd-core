import SwiftUI

// How one medical record reads on its own page, and the icon and filter name its kind has on the
// timeline. Twin: Android `ui/RecordFacts.kt`.

private extension String {
    var blankToNil: String? { isBlank ? nil : self }
}

/// The timeline's filters, in the order they are offered.
let HISTORY_CATEGORIES = [
    "Conditions", "Allergies", "Medications", "Procedures", "Visits", "Tests", "Vaccines", "Episodes", "Incidents", "Other",
]

/// A timeline entry's kind ("Procedure", "Lab panel", "Episode, 2 h") to its filter, tone and icon.
func historyCategory(_ kind: String) -> (label: String, tone: Tone, icon: String) {
    let k = kind.lowercased()
    if k.contains("condition") { return ("Conditions", .CLAY, "heart") }
    if k.contains("medication") || k.contains("supplement") { return ("Medications", .PLUM, "pills") }
    if k.contains("allerg") || k.contains("intoleran") { return ("Allergies", .OCHRE, "exclamationmark.triangle") }
    if k.contains("lab") || k.contains("test") || k.contains("screening") { return ("Tests", .STEEL, "testtube.2") }
    if k.contains("immunis") || k.contains("immuniz") || k.contains("vaccin") { return ("Vaccines", .TEAL, "syringe") }
    if k.contains("procedure") || k.contains("surg") { return ("Procedures", .STEEL, "cross.case") }
    if k.contains("incident") { return ("Incidents", .CLAY, "bandage") }
    if k.contains("episode") { return ("Episodes", .SAGE, "bolt") }
    if k.contains("appointment") || k.contains("visit") { return ("Visits", .TEAL, "calendar") }
    if k.contains("measurement") { return ("Other", .SAGE, "chart.xyaxis.line") }
    return ("Other", .MUTED, "calendar")
}

/// The tinted tile a record's kind is drawn in. Decorative: the kind is always beside it in words.
struct KindTile: View {
    let kind: String

    var body: some View {
        let category = historyCategory(kind)
        RoundedRectangle(cornerRadius: 9)
            .fill(toneTint(category.tone))
            .frame(width: 34, height: 34)
            .overlay { Image(systemName: category.icon).font(.system(size: 16)).foregroundStyle(toneColor(category.tone)) }
            .accessibilityHidden(true)
    }
}

func recordKindLabel(_ type: String) -> String {
    let words = type.replacingOccurrences(of: "_", with: " ")
    return words.prefix(1).uppercased() + words.dropFirst()
}

private func isAllergyType(_ type: String) -> Bool { type == "allergy" || type == "intolerance" }

/// The words a record's notes go under: on an allergy they say what to do about it.
func recordNotesLabel(_ type: String) -> String { isAllergyType(type) ? "What to do" : "Notes" }

/// Everything one record says, as label and value, in reading order. Notes are last, except on an
/// allergy, where what to do comes before the date. A current allergy's severity is its tag instead.
func recordFacts(_ r: RecordOut) -> [(label: String, value: String)] {
    let allergy = isAllergyType(r.record_type)
    let ended = r.ended_on?.blankToNil
    let since = r.record_type == "condition" && ended == nil && recordDateGroup(r) != .unknown
    var dates = [(label: since ? "Since" : recordVocabulary(r.record_type).dateLabel, value: recordDateLabel(r))]
    if let ended { dates.append((allergy || r.record_type == "condition" ? "Resolved" : "Ended", fmtDate(ended))) }
    // Dictionary order isn't preserved in Swift: sorted, so the page reads the same each time.
    let details = (withoutOnsetKeys(r.details) ?? [:]).sorted { $0.key < $1.key }
        .filter { !$0.value.isBlank && !(allergy && $0.key == "severity" && recordStatus(r) != "Resolved") }
        .map { recordDetailFact($0.key, $0.value) }
    var about: [(label: String, value: String)] = []
    let display = r.code_display?.lowercased() == r.title.lowercased() ? nil : r.code_display
    if let coded = codedTermLabel(r.code_system, r.code, display) {
        about.append(("Code", String(coded.dropFirst("Coded as ".count))))
    }
    if let age = r.onset_age_years { about.append((OnsetCopy.field, onsetAgeLabel(age, r.onset_age_precision))) }
    if r.is_hereditary { about.append(("Inheritance", recordKindLabel(r.inheritance_pattern ?? "unknown"))) }
    var notes: [(label: String, value: String)] = []
    if let body = r.body, !body.isBlank { notes.append((recordNotesLabel(r.record_type), body)) }
    return allergy ? details + about + notes + dates : dates + details + about + notes
}

/// The one word that matters first: whether it is over, or how bad it is.
func recordTag(_ r: RecordOut) -> (label: String, tone: Tone)? {
    guard r.record_type == "condition" || isAllergyType(r.record_type) else { return nil }
    let status = recordStatus(r)
    if status == "Resolved" { return (status, .MUTED) }
    if r.record_type == "condition" { return (status, .OCHRE) }
    guard let severity = r.details?["severity"]?.blankToNil else { return nil }
    let tone: Tone = allergySeverityRank(severity) >= 2 ? .CLAY : (severity == "moderate" ? .OCHRE : .MUTED)
    return (severityLabel(severity) ?? recordKindLabel(severity), tone)
}

/// One record's facts. `onAddNote` (writers only) is offered while the record has no notes.
struct RecordFactsCard: View {
    let record: RecordOut
    let person: String
    var onAddNote: (() -> Void)?

    var body: some View {
        SectionCard {
            HStack(spacing: 12) {
                KindTile(kind: record.record_type)
                Text(recordKindLabel(record.record_type)).font(.subheadline).fontWeight(.semibold)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if let tag = recordTag(record) { Pill(text: tag.label, tone: tag.tone, foreground: .brandForeground) }
            }
            // By position: a detail's own key can read like a fixed label.
            ForEach(Array(([(label: "Person", value: person)] + recordFacts(record)).enumerated()), id: \.offset) { _, fact in
                Divider().overlay(Color.brandBorder)
                VStack(alignment: .leading, spacing: 2) {
                    MutedText(fact.label)
                    Text(fact.value).font(.body)
                }
                .accessibilityElement(children: .combine)
            }
            if let onAddNote, record.body?.blankToNil == nil {
                Divider().overlay(Color.brandBorder)
                MutedText(recordNotesLabel(record.record_type))
                Button(action: onAddNote) { Text("+ Add a note").frame(minHeight: 44) }
                    .accessibilityLabel("Add a note")
            }
        }
    }
}

/// "+ Add" beside a section's label; `name` says what it adds to VoiceOver.
struct AddAction: View {
    let name: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text("+ Add").font(.subheadline).fontWeight(.semibold).frame(minHeight: 44).contentShape(Rectangle())
        }
        .accessibilityLabel(name)
    }
}

/// A link to another page, as a row of a card.
struct CardLink: View {
    let text: String
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack {
                Text(text).font(.subheadline).fontWeight(.semibold).frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: "chevron.right").font(.caption)
                    .foregroundStyle(Color.brandMutedFg.opacity(0.6))
                    .accessibilityHidden(true)
            }
            .frame(minHeight: 44)
            .contentShape(Rectangle())
        }
    }
}

/// "Diabetes — Type 1 diabetes" beside that very record reads "Diabetes page". Twins: web and Android `hubPageName`.
func hubPageName(_ hub: HubSummaryOut, _ recordTitle: String) -> String {
    let suffix = " — \(recordTitle)"
    return "\(hub.title.hasSuffix(suffix) ? String(hub.title.dropLast(suffix.count)) : hub.title) page"
}
