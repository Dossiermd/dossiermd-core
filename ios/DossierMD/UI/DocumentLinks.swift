import Foundation

// Person-scoped condition filters and record ↔ document link presentation.
// Twins: web lib/documentLinks.ts ↔ Android ui/DocumentLinks.kt — same names, same vectors
// (documentLinks.test.ts ↔ DocumentLinksTest.kt ↔ DocumentLinksTests.swift). Change together.
// Members are passed as an id → display-name map (web: a member list).

/// One condition chip. Identity is ALWAYS the record ID; the label only disambiguates.
struct ConditionOption: Equatable, Hashable {
    let id: String
    let label: String
}

let UNKNOWN_PERSON = "Unknown person"
let DATE_UNKNOWN = "Date unknown"

/// The linked-records card heading on every surface (web MetaRow, the dialogs, both natives).
let LINKED_RECORDS_HEADING = "Linked records"
/// Negative copy — ONLY when the document/study itself lists no linked record IDs.
let NOT_LINKED_YET = "Not linked to a record yet."
let RECORD_NOT_FOUND = "This record could not be found."
let RECORD_READ_ERROR = "Could not load this record. Try again."

/// The record detail's failure copy: a 404 is final (no Try again); anything else can retry.
func recordReadFailureMessage(notFound: Bool) -> String {
    notFound ? RECORD_NOT_FOUND : RECORD_READ_ERROR
}

/// The date part of a disambiguated label: the account-formatted date ("~" when approximate),
/// or "Date unknown". Stand-in until the shared recordDateLabel is used here.
/// Delegates to the canonical `recordDateLabel` (UI/Records.swift), which also renders year-only records.
func conditionDateLabel(_ occurredOn: String?, approximate: Bool) -> String {
    recordDateLabel(precision: nil, year: nil, day: occurredOn, approximate: approximate)
}

// JavaScript String.prototype.trim()'s set (WhiteSpace + LineTerminator, U+FEFF included) — not
// Foundation's .whitespacesAndNewlines, which differs from the web twin.
private let jsTrimSpace = CharacterSet(charactersIn: "\u{0009}\u{000a}\u{000b}\u{000c}\u{000d} \u{00a0}\u{1680}\u{2000}\u{2001}\u{2002}\u{2003}\u{2004}\u{2005}\u{2006}\u{2007}\u{2008}\u{2009}\u{200a}\u{2028}\u{2029}\u{202f}\u{205f}\u{3000}\u{feff}")

/// The web twin's `title.trim()`, exactly.
func trimLikeJs(_ value: String) -> String {
    value.trimmingCharacters(in: jsTrimSpace)
}

private func normaliseTitle(_ title: String) -> String {
    trimLikeJs(title).lowercased()
}

/// Within each group of equal labels, append the shortest ID prefix (8, 12, 16 … characters)
/// that tells the group apart. Depends only on the IDs, never on response order.
private func withIdSuffixes(_ ordered: [(id: String, label: String)]) -> [String: String] {
    var groups: [String: [String]] = [:]
    var order: [String] = []
    for entry in ordered {
        if groups[entry.label] == nil { order.append(entry.label) }
        groups[entry.label, default: []].append(entry.id)
    }
    var out = Dictionary(ordered.map { ($0.id, $0.label) }, uniquingKeysWith: { _, last in last })
    for label in order {
        let ids = groups[label] ?? []
        guard ids.count > 1 else { continue }
        var length = 8
        let longest = ids.map(\.count).max() ?? 0
        while length < longest && Set(ids.map { String($0.prefix(length)) }).count < ids.count {
            length += 4
        }
        for id in ids { out[id] = "\(label) · \(id.prefix(length))" }
    }
    return out
}

/// The condition chips, in input order: only `condition` records of the addressed person
/// (`memberId`; nil = everyone), even when a server returns more. Everyone labels read
/// "title · person"; a person's own read "title". Same-person repeats gain their date label,
/// and any label still shared gains a stable record-ID suffix.
func documentConditionOptions(
    _ records: [RecordOut],
    memberNames: [String: String],
    memberId: String?
) -> [ConditionOption] {
    let conditions = records.filter {
        $0.record_type == "condition" && (memberId == nil || $0.member_id == memberId)
    }
    var repeats: [String: Int] = [:]
    for r in conditions { repeats[r.member_id + "\u{0}" + normaliseTitle(r.title), default: 0] += 1 }
    let labels: [(id: String, label: String)] = conditions.map { r in
        let title = trimLikeJs(r.title)
        let repeated = (repeats[r.member_id + "\u{0}" + normaliseTitle(r.title)] ?? 0) > 1
        let core = repeated
            ? "\(title) · \(recordDateLabel(r))"
            : title
        return (r.id, memberId == nil ? "\(core) · \(memberNames[r.member_id] ?? UNKNOWN_PERSON)" : core)
    }
    let unique = withIdSuffixes(labels)
    return conditions.map { ConditionOption(id: $0.id, label: unique[$0.id] ?? $0.title) }
}

/// One linked-record row: the record and its disambiguated label.
struct LinkedRecordOption: Equatable {
    let record: RecordOut
    let label: String
}

/// A document's or study's linked records: only the target person's records (a server that
/// returns more is ignored), labelled "title · person" with the same repeat dating and ID
/// suffixes as the condition chips. Any record type, in input order. Twin: web
/// `linkedRecordOptions` (the member is passed as its display name here).
func linkedRecordOptions(
    _ records: [RecordOut],
    linkedIds: [String],
    memberName: String?,
    memberId: String
) -> [LinkedRecordOption] {
    let linked = records.filter { $0.member_id == memberId && linkedIds.contains($0.id) }
    let names = memberName.map { [memberId: $0] } ?? [:]
    // Reuse the condition labelling by presenting every linked record as one kind.
    let asConditions = linked.map { r -> RecordOut in
        var copy = r
        copy.record_type = "condition"
        return copy
    }
    let options = documentConditionOptions(asConditions, memberNames: names, memberId: nil)
    let labels = Dictionary(options.map { ($0.id, $0.label) }, uniquingKeysWith: { first, _ in first })
    return linked.map { LinkedRecordOption(record: $0, label: labels[$0.id] ?? $0.title) }
}

/// The selection that may filter: only IDs still offered for the current scope.
func validConditionSelection(_ selected: Set<String>, _ options: [ConditionOption]) -> Set<String> {
    let offered = Set(options.map(\.id))
    return selected.filter { offered.contains($0) }
}

/// The picked conditions that filter the documents. Only a live records read may drop a pick: the
/// same set limits what is shared with a doctor, so a failed read, a saved copy that may lack the
/// condition or be older than it, or a read without its private entries, must never widen it. TWIN: Android `keptConditionSelection`.
func keptConditionSelection(
    _ picked: Set<String>, records: LoadState<RecordsRead>, _ options: [ConditionOption]
) -> Set<String> {
    records.value?.live == true ? validConditionSelection(picked, options) : picked
}

/// A record's direct documents minus the slices of a collection already listed as linked —
/// one study entry, not the study plus its slices. A slice of an UNLINKED study stays.
func visibleRecordDocuments(_ documents: [DocumentOut], _ collections: [CollectionOut]) -> [DocumentOut] {
    let linked = Set(collections.map(\.id))
    return documents.filter { $0.collection_id == nil || !linked.contains($0.collection_id!) }
}
