import Foundation

// Family-history row logic. TWIN: web lib/familyHistory.ts <-> Android ui/FamilyHistory.kt, pinned
// on tests/fixtures/family_history_v1.json (FamilyHistoryTwinTests.swift).
//
// A share date (shared_at) is when another family sent the record, never when the condition began:
// it is never a row's date and never clinical chronology. Shared entries carry no condition code.
//
// The web reads the relatives' records and kinship from one endpoint; the phones build the same
// rows from the records and the tree (hereditaryRows), which also work from the offline copy.

/// A hereditary-condition row. Identity stays separate from the display name: two relatives can
/// have exactly the same name.
struct HereditaryRow: Hashable, Identifiable {
    let title: String
    var who: String
    var degree: Int?
    var dateLabel: String? // the formatted canonical record date (UI/Records.swift), nil when unknown
    var inheritancePattern: String?
    var body: String?
    var memberIdentity: String? = nil
    var recordIdentity: String? = nil
    // Typed age at onset, independent of the date (never derived from it or from a DOB).
    var onsetYears: Int? = nil
    var onsetPrecision: String? = nil
    var source: String? = nil
    /// The family that recorded it. Names repeat, so `source` cannot stand in for it.
    var family: String? = nil
    /// The first record's condition, which with the person is the row's identity.
    var condition: ConditionKey
    /// Other titles the same condition was recorded under for this person.
    var alsoRecordedAs: [String] = []
    /// A timeline row's own relation and undated wording; nil on a hereditary exposure.
    var relationLabel: String? = nil
    var undatedLabel: String? = nil

    var person: String { memberIdentity ?? "share:\(recordIdentity ?? who)" }
    var id: String { "\(person)|\(condition.codeSystem ?? "")|\(condition.code ?? "")|\(condition.name)" }
}

/// One subject's hereditary exposures from what this family recorded and what others shared.
func hereditaryRows(history: [FamilyHistoryEntry], records: [RecordOut], members: [MemberDto], tree: TreeResponse?) -> [HereditaryRow] {
    let nodes = Dictionary((tree?.nodes ?? []).map { ($0.id, $0) }, uniquingKeysWith: { _, b in b })
    let names = Dictionary(members.map { ($0.id, $0.display_name) }, uniquingKeysWith: { _, b in b })
    let local = records.compactMap { r -> HereditaryRow? in
        guard r.is_hereditary, let node = nodes[r.member_id], let degree = node.degree, degree >= 1 else { return nil }
        let name = names[r.member_id] ?? node.display_name
        // Whose SIDE a condition runs on matters here, so the kinship to the subject comes first.
        // Never the stored relationship_label: that is to whoever recorded it, not to this subject.
        let who = node.relation.map { "\($0) · \(name)" } ?? name
        return recordHereditaryRow(r, who: who, degree: degree)
    }
    // The order the server lists them in, so the same record gives a merged row its title everywhere.
    return mergeHereditaryExposures(local: stableSorted(local) { a, b in
        (a.degree ?? 99) != (b.degree ?? 99) ? (a.degree ?? 99) < (b.degree ?? 99) : a.title < b.title
    }, shared: history)
}

/// A local hereditary record as a row. Twin: Android `recordHereditaryRow`.
func recordHereditaryRow(_ record: RecordOut, who: String, degree: Int?) -> HereditaryRow {
    HereditaryRow(
        title: record.title, who: who, degree: degree,
        dateLabel: recordDateGroup(record) == .unknown ? nil : recordDateLabel(record),
        inheritancePattern: record.inheritance_pattern, body: record.body,
        memberIdentity: "m:\(record.member_id)", recordIdentity: record.id,
        onsetYears: record.onset_age_years, onsetPrecision: record.onset_age_precision,
        source: "Recorded here",
        family: "here",
        condition: conditionKey(record.title, codeSystem: record.code_system, code: record.code)
    )
}

extension FamilyHistoryEntry {
    var dateGroup: RecordDateGroup { recordDateGroup(precision: date_precision, year: occurred_year, day: occurred_on) }

    /// An exposure row, undated when the condition has no date of its own. Twin: Android `toHereditaryRow`.
    func toHereditaryRow() -> HereditaryRow {
        // A share linked to someone here IS that person; an unlinked one is keyed by its family.
        let unlinked = owner_family_id.flatMap { owner in source_member_id.map { "s:\(owner):\($0)" } }
        return HereditaryRow(
            title: title, who: source_member_name ?? "A relative", degree: degree,
            dateLabel: dateGroup == .unknown ? nil
                : recordDateLabel(precision: date_precision, year: occurred_year, day: occurred_on, approximate: occurred_on_approximate),
            inheritancePattern: inheritance_pattern, body: body,
            memberIdentity: linked_member_id.map { "m:\($0)" } ?? unlinked, recordIdentity: shared_id,
            onsetYears: onset_age_years, onsetPrecision: onset_age_precision,
            source: "Shared by \(owner_family_name ?? "a connected family")",
            family: owner_family_id ?? shared_id,
            condition: conditionKey(title, codeSystem: nil, code: nil)
        )
    }

    /// The same entry on the shared timeline. `subjectLabel` names a condition shared about the subject.
    func toTimelineRow(subjectLabel: String) -> HereditaryRow {
        var row = toHereditaryRow()
        row.source = "shared by \(owner_family_name ?? "another unit")"
        row.undatedLabel = sharedEntryDateLabel(self)
        if degree == 0 {
            row.who = subjectLabel
            row.degree = nil
        } else {
            row.relationLabel = sharedRelationLabel(self)
        }
        return row
    }
}

/// Whether a shared entry belongs in the subject's exposures: 0 = the subject's own condition, and
/// no degree with known relatedness means not a close blood relative. Unknown relatedness stays in.
private func includeShared(_ e: FamilyHistoryEntry) -> Bool {
    e.degree.map { $0 >= 1 } ?? (e.relatedness_known != true)
}

/// One row per person and condition, local rows first so their wording, date and onset win.
func mergeHereditaryExposures(local: [HereditaryRow], shared: [FamilyHistoryEntry]) -> [HereditaryRow] {
    var people: [String] = []
    var byPerson: [String: [HereditaryRow]] = [:]
    for row in local + shared.filter(includeShared).map({ $0.toHereditaryRow() }) {
        if byPerson[row.person] == nil { people.append(row.person) }
        byPerson[row.person, default: []].append(row)
    }
    let merged = people.flatMap { person -> [HereditaryRow] in
        let own = byPerson[person] ?? []
        let first = conditionGroups(own.map(\.condition))
        return own.indices.filter { first[$0] == $0 }.map { lead in
            mergeRows(own.indices.filter { first[$0] == lead }.map { own[$0] })
        }
    }
    return stableSorted(merged) { a, b in
        let da = a.degree ?? 99, db = b.degree ?? 99
        if da != db { return da < db }
        let ta = a.title.lowercased(), tb = b.title.lowercased()
        return ta != tb ? ta < tb : a.who.lowercased() < b.who.lowercased()
    }
}

private func mergeRows(_ rows: [HereditaryRow]) -> HereditaryRow {
    var row = rows[0]
    let lead = rows[0]
    // The earliest onset the first row's own family recorded, with that record's date: the earliest
    // age is the one that matters for heredity. Another family's age is never spliced into a local
    // unknown, and a date never comes from a record that gives another age.
    let onset = rows.filter { $0.family == lead.family && $0.onsetYears != nil }
        .min { ($0.onsetYears ?? 0) < ($1.onsetYears ?? 0) } ?? lead
    row.onsetYears = onset.onsetYears
    row.onsetPrecision = onset.onsetPrecision
    row.degree = rows.compactMap(\.degree).min()
    row.dateLabel = onset.dateLabel ?? rows.first {
        $0.dateLabel != nil && (onset.onsetYears == nil || $0.onsetYears == nil || $0.onsetYears == onset.onsetYears)
    }?.dateLabel
    row.inheritancePattern = rows.lazy.compactMap(\.inheritancePattern).first
    let bodies = distinct(rows.compactMap(\.body).filter { !$0.trimmed.isEmpty }) { $0 }
    row.body = bodies.isEmpty ? nil : bodies.joined(separator: "\n\n")
    // Only a shared row with unknown relatedness ends up without a degree.
    row.source = (distinct(rows.compactMap(\.source)) { $0 } + (row.degree == nil ? ["relationship unknown"] : []))
        .joined(separator: " · ")
    row.alsoRecordedAs = Array(distinct(rows.map(\.title), by: normaliseConditionName).dropFirst())
    return row
}

private func distinct(_ values: [String], by key: (String) -> String) -> [String] {
    var seen = Set<String>()
    return values.filter { seen.insert(key($0)).inserted }
}

private func stableSorted<T>(_ values: [T], by precedes: (T, T) -> Bool) -> [T] {
    values.enumerated().sorted { a, b in
        if precedes(a.element, b.element) { return true }
        if precedes(b.element, a.element) { return false }
        return a.offset < b.offset
    }.map(\.element)
}

/// The other titles a merged row was recorded under, so the merge is explicable; nil when none.
func alsoRecordedAsLabel(_ titles: [String]) -> String? {
    titles.isEmpty ? nil : "Also recorded as \(titles.joined(separator: ", "))"
}

/// Dated entries first (newest first, a bare year after that year's days), then undated ones by when
/// they were shared, an entry with no share date last.
func sortSharedTimeline(_ entries: [FamilyHistoryEntry]) -> [FamilyHistoryEntry] {
    func key(_ e: FamilyHistoryEntry) -> String? {
        switch e.dateGroup {
        case .day(let day): return day
        case .year(let year): return String(format: "%04d", year)
        case .unknown: return nil
        }
    }
    let dated = stableSorted(entries.filter { key($0) != nil }) { (key($0) ?? "") > (key($1) ?? "") }
    let undated = stableSorted(entries.filter { key($0) == nil }) { ($0.shared_at ?? "") > ($1.shared_at ?? "") }
    return dated + undated
}

/// For an entry with no date of its own: says so, and names the share date AS a share date.
func sharedEntryDateLabel(_ entry: FamilyHistoryEntry) -> String? {
    guard entry.dateGroup == .unknown else { return nil }
    guard let shared = entry.shared_at, isoMillis(shared) != nil else { return "Date unknown" }
    return "Date unknown · shared \(fmtDate(shared))"
}

func sharedRelationLabel(_ entry: FamilyHistoryEntry) -> String {
    if let degree = entry.degree { return relatedDegreeLabel(degree) }
    return entry.relatedness_known == true ? "Not a close blood relative" : "Relationship unknown"
}

/// Twin of web `degreeLabel`.
func relatedDegreeLabel(_ degree: Int) -> String {
    switch degree {
    case 0: return "You"
    case 1: return "1st degree"
    case 2: return "2nd degree"
    case 3: return "3rd degree"
    default: return "\(degree)th degree"
    }
}

/// The timeline gutter: the condition's own year ("~2019" when approximate), nil when it has no date.
func timelineYear(_ entry: FamilyHistoryEntry) -> String? {
    let year: String
    switch entry.dateGroup {
    case .day(let day): year = String(day.prefix(4))
    case .year(let value): year = String(format: "%04d", value)
    case .unknown: return nil
    }
    return (entry.occurred_on_approximate ? "~" : "") + year
}

extension HereditaryRow {
    func rowSubtitle() -> String {
        [
            who, relationLabel ?? degree.map(relatedDegreeLabel), source, dateLabel ?? undatedLabel,
            onsetAgeLabel(onsetYears, onsetPrecision),
        ].compactMap { $0 }.joined(separator: " · ")
    }
}
