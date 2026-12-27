import Foundation

// The emergency (ICE) card's facts: the ONE model behind the person page's card and its shared text.
//
// TWINS: web `web/src/lib/emergencyCard.ts` (which states the rules) ↔ Android `ui/EmergencyCard.kt`,
// pinned with this file by `tests/fixtures/emergency_card_vectors.json`.

let EMERGENCY_CAVEAT = "Composed from this family's own records — verify anything critical."
/// A payload is read outside the app, by someone who may not have it, so it names the app. The
/// on-screen wording is `emergencySectionError` and is deliberately different.
let EMERGENCY_UNREADABLE = "could not be read — check the DossierMD app or ask the patient/carer"
let EMERGENCY_RESOLVED = "Recorded as resolved — verify status"
let EMERGENCY_MORE_CONTACTS = "More contacts may exist — check the DossierMD app"
let EMERGENCY_PRIVATE_NOTE = "Includes entries marked Keep private."
let EMERGENCY_INCOMPLETE = "Saved records may be incomplete — reconnect and try again"
let EMERGENCY_CONTACT_NEEDS = "An emergency contact needs a person, a name and a phone number."
private let NONE_RECORDED = "None recorded in DossierMD"
private let EMERGENCY_CONTACT = "emergency_contact"

/// How the account writes a date and a clock time.
struct EmergencyFormat {
    let date: (String) -> String
    let time: (String) -> String
    let today: String
}

struct EmergencyPerson {
    let id: String
    let name: String
    var birthDate: String?
    var birthYear: Int?
    var sex: String?
    var bloodType: String?
}

/// Whose card it is, and whether that row is a saved copy. The person's own read has none on iPhone,
/// so without it the row comes from the roster, which does.
struct EmergencyProfile {
    let person: EmergencyPerson
    let observation: ReadObservation?

    init?(memberId: String, member: MemberDto?, roster: ObservedRead<[MemberDto]>?) {
        // Switching person leaves the last one's row in place until the new read starts.
        let own = member.flatMap { $0.id == memberId ? $0 : nil }
        // A linked person's health data is in their own account: no card from the roster either.
        guard let row = own ?? roster?.value.first(where: { $0.id == memberId && $0.linked_unit_name == nil }) else { return nil }
        person = EmergencyPerson(id: row.id, name: row.display_name, birthDate: row.birth_date, birthYear: row.birth_year,
                                 sex: row.sex, bloodType: row.blood_type)
        observation = own == nil ? roster?.observation : nil
    }
}

struct EmergencyItem: Identifiable {
    let id: String
    let line: String
    var contact: EmergencyContact? = nil
}

/// A contact's parts, for a phone link beside the name.
struct EmergencyContact {
    let label: String
    let phone: String
    let name: String
    let href: URL?
}

struct EmergencyFacts {
    let items: [EmergencyItem]
    var resolved: [EmergencyItem] = []
    var note: String? = nil
}

struct EmergencySection: Identifiable {
    enum Key { case allergies, contacts, conditions, medications }
    let key: Key
    let title: String
    /// Names the list in "Checking …" and in the on-screen failure sentence.
    let subject: String
    let empty: String
    let read: LoadState<EmergencyFacts>
    var id: Key { key }
}

/// The time of the oldest saved copy on the card, formatted; nil when it isn't known.
struct EmergencySavedCopy { let at: String? }

struct EmergencyCard {
    let name: String
    let identity: String
    let provenance: [String]
    let sections: [EmergencySection]
    let includesPrivate: Bool
    /// As soon as ANY section landed: the shared text names the rest.
    var shareable: Bool { sections.contains { $0.read.value != nil } }
}

/// One line of free text: control characters, line breaks and runs of spaces become one space, and the
/// marks that reorder text on screen are dropped, so a title can't forge a line of the card.
func oneLine(_ value: String?) -> String {
    var out = String.UnicodeScalarView()
    for scalar in (value ?? "").unicodeScalars {
        let code = scalar.value
        if code == 0x61C || code == 0x200E || code == 0x200F
            || (0x202A...0x202E).contains(code) || (0x2066...0x2069).contains(code) { continue }
        let space = code <= 0x20 || (0x7F...0xA0).contains(code) || code == 0x2028 || code == 0x2029
        if !space { out.append(scalar) } else if let last = out.last, last != " " { out.append(" ") }
    }
    if out.last == " " { out.removeLast() }
    return String(out)
}

/// The link that dials `phone`, or nil when it isn't a plain number (then it is only shown).
func dialLink(_ phone: String) -> URL? {
    var local = phone.trimmingCharacters(in: .whitespacesAndNewlines)
    if local.hasPrefix("+"), let zero = local.range(of: "(0)") { local.removeSubrange(zero) }
    let digits = local.filter { !" -.()".contains($0) }
    guard digits.range(of: #"^\+?[0-9]{3,}$"#, options: .regularExpression) != nil else { return nil }
    return URL(string: "tel:\(digits)")
}

/// Never an age.
func birthIdentityLine(_ birthDate: String?, _ birthYear: Int?, _ formatDate: (String) -> String) -> String {
    if let birthDate, !birthDate.isEmpty { return "Date of birth: \(formatDate(birthDate))" }
    if let birthYear, birthYear != 0 { return "Born in \(birthYear)" }
    return "Date of birth not recorded"
}

private func joined(_ parts: String?...) -> String {
    parts.map(oneLine).filter { !$0.isEmpty }.joined(separator: " · ")
}

/// `contacts` is nil when the care team is turned off: the card then says nothing about contacts.
func buildEmergencyCard(
    person: EmergencyPerson,
    records: LoadState<[RecordOut]>,
    medications: LoadState<[SupplementOut]>,
    contacts: LoadState<CollectedHistory<CareProviderOut>>?,
    format: EmergencyFormat,
    savedCopy: EmergencySavedCopy? = nil,
    recordsIncomplete: Bool = false,
    privateLeftOut: Bool = false
) -> EmergencyCard {
    var includesPrivate = false
    func items(_ rows: [RecordOut], _ line: (RecordOut) -> String) -> [EmergencyItem] {
        rows.map {
            if $0.exclude_from_processing { includesPrivate = true }
            return EmergencyItem(id: $0.id, line: line($0))
        }
    }
    func allergyLine(_ r: RecordOut) -> String {
        let severity = r.details?["severity"]
        return joined(r.title, severityLabel(severity) ?? severity, r.details?["reaction"], r.body)
    }
    let allergies = records.map { rows -> EmergencyFacts in
        // Rows of one severity keep the order they were read in; Swift's sort does not promise that.
        let all = rows
            .filter { $0.member_id == person.id && ["allergy", "intolerance"].contains($0.record_type) }
            .enumerated()
            .sorted { a, b in
                let (rankA, rankB) = (allergySeverityRank(a.element.details?["severity"]), allergySeverityRank(b.element.details?["severity"]))
                return rankA == rankB ? a.offset < b.offset : rankA > rankB
            }
            .map(\.element)
        return EmergencyFacts(
            items: items(all.filter { $0.ended_on == nil }, allergyLine),
            resolved: items(all.filter { $0.ended_on != nil }, allergyLine)
        )
    }
    let conditions = records.map { rows in
        EmergencyFacts(items: items(rows.filter {
            $0.member_id == person.id && $0.record_type == "condition" && $0.ended_on == nil
        }) { oneLine($0.title) })
    }
    // "Current" = the product-wide stack definition: active AND not a finished course.
    let currentMedications = medications.map { rows in
        EmergencyFacts(items: rows
            .filter { $0.member_id == person.id && $0.kind == "medication" && $0.active && !$0.course_complete }
            .map { s in
                if s.exclude_from_processing { includesPrivate = true }
                let dose = [s.dose.map(trim), s.dose_unit].compactMap { $0 }.joined(separator: " ")
                return EmergencyItem(id: s.id, line: joined(s.name, dose, describeSchedule(scheduleOf(s, format.today), format.time)))
            })
    }

    // With private entries missing, an empty list proves nothing.
    let none = privateLeftOut ? PRIVATE_NONE_SHOWN : NONE_RECORDED
    var sections = [EmergencySection(
        key: .allergies, title: "Allergies", subject: "this person's allergies",
        empty: !privateLeftOut && allergies.value?.resolved.isEmpty == false ? "No current allergies recorded" : none,
        read: allergies
    )]
    if let contacts {
        sections.append(EmergencySection(
            key: .contacts, title: "Emergency contacts", subject: "this person's emergency contacts",
            empty: "No emergency contact recorded", read: contactFacts(person.id, contacts)
        ))
    }
    sections.append(EmergencySection(
        key: .conditions, title: "Conditions", subject: "this person's conditions", empty: none, read: conditions
    ))
    sections.append(EmergencySection(
        key: .medications, title: "Current medications", subject: "this person's medications", empty: none,
        read: currentMedications
    ))

    var provenance: [String] = []
    if let savedCopy {
        provenance.append(savedCopy.at.map { "Saved copy — \($0)" } ?? "Saved copy — check for updates in DossierMD")
    }
    if recordsIncomplete { provenance.append(EMERGENCY_INCOMPLETE) }
    if privateLeftOut { provenance.append(PRIVATE_OMITTED_MESSAGE) }
    let bloodType = oneLine(person.bloodType)
    return EmergencyCard(
        name: oneLine(person.name),
        identity: joined(
            birthIdentityLine(person.birthDate, person.birthYear, format.date),
            person.sex.map { $0.prefix(1).uppercased() + $0.dropFirst() },
            "Blood type: \(bloodType.isEmpty ? "not recorded" : bloodType)"
        ),
        provenance: provenance,
        sections: sections,
        includesPrivate: includesPrivate
    )
}

private func contactFacts(_ personId: String, _ read: LoadState<CollectedHistory<CareProviderOut>>) -> LoadState<EmergencyFacts> {
    guard let history = read.value else { return read.map { _ in EmergencyFacts(items: []) } }
    let items = history.items.filter { $0.member_id == personId && $0.isEmergencyContact }.map { p in
        let name = oneLine(p.name)
        let relationship = oneLine(p.contact_relationship)
        let phone = oneLine(p.phone)
        let label = relationship.isEmpty ? name : "\(name) (\(relationship))"
        return EmergencyItem(id: p.id, line: joined(label, phone),
                             contact: EmergencyContact(label: label, phone: phone, name: name, href: dialLink(phone)))
    }
    // An unfinished list with no contact in it does not prove there is none.
    if !history.complete && items.isEmpty { return .failed(EMERGENCY_MORE_CONTACTS) }
    return .loaded(EmergencyFacts(items: items, note: history.complete ? nil : EMERGENCY_MORE_CONTACTS))
}

/// The "Share as text" payload. A section that has not landed, pending or failed, says so in place.
func emergencyText(_ card: EmergencyCard) -> String {
    var out = ["IN CASE OF EMERGENCY — \(card.name)", card.identity] + card.provenance + [""]
    for section in card.sections {
        guard let facts = section.read.value else {
            out.append("\(section.title) \(EMERGENCY_UNREADABLE)")
            continue
        }
        out.append("\(section.title):")
        out += facts.items.isEmpty ? [section.empty] : facts.items.map { "- \($0.line)" }
        if let note = facts.note { out.append(note) }
        if !facts.resolved.isEmpty { out += ["\(EMERGENCY_RESOLVED):"] + facts.resolved.map { "- \($0.line)" } }
    }
    return (out + ["", EMERGENCY_CAVEAT]).joined(separator: "\n")
}

extension CareProviderOut {
    var isEmergencyContact: Bool { providerRoles.contains(EMERGENCY_CONTACT) }
}

/// What the care-team dialog sends for its "Emergency contact" switch and "Relationship" field; a nil
/// member is left out of the body. Roles go only when the switch moved, with every other role kept; the
/// relationship is left alone on an entry that never was an emergency contact.
struct EmergencyContactChange: Equatable {
    let roles: [String]?
    let relationship: String?
}

func emergencyContactChange(existingRoles: [String]?, marked: Bool, relationship: String) -> EmergencyContactChange {
    let was = existingRoles?.contains(EMERGENCY_CONTACT) == true
    let others = (existingRoles ?? ["care_provider"]).filter { $0 != EMERGENCY_CONTACT }
    var roles: [String]?
    if marked != was {
        roles = marked ? others + [EMERGENCY_CONTACT] : others.isEmpty ? ["care_provider"] : others
    }
    let trimmed = relationship.trimmingCharacters(in: .whitespacesAndNewlines)
    // An edit clears with ""; a new entry leaves the field out.
    let cleared: String? = existingRoles == nil ? nil : ""
    return EmergencyContactChange(
        roles: roles,
        relationship: marked ? (trimmed.isEmpty ? cleared : trimmed) : was ? "" : nil
    )
}
