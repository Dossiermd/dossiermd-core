import Foundation

// TWIN: web/src/components/onboarding/{MedicationStep,LabStep,RelativesStep,InviteStep}.tsx ↔ Android
// ui/onboarding/{MedicationStep,LabStep,RelativesStep,InviteStep}.kt.
//
// The pure decisions behind the four follow-up steps that write: the request bodies, who may save,
// the person-limit sentence and the recap items. No I/O and no SwiftUI, so XCTest reaches them
// without a view (DossierMDTests/OnboardingStepsATests.swift). The views are the *Step.swift files.

// MARK: Medication

/// The catalogue entry whose name is exactly what was typed (case-insensitive), like picking it.
func pickedCatalogueItem(_ items: [SupplementCatalogItemOut], typed: String) -> SupplementCatalogItemOut? {
    let wanted = typed.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    return items.first { $0.name.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == wanted }
}

/// The body of the quick-add of ONE real medication for the signed-in person: the same fields as
/// `AddSupplementDialog`'s `SupplementCreate`, with everything the quick-add does not ask for at the
/// dialog's default. A name that is exactly a listed medication is saved as that entry (dose, form,
/// class, code); any other name is saved as typed. `keepPrivate` nil (the session's usage had not
/// loaded) FAILS CLOSED to private: the server's own default is NOT private and this step has no
/// "Keep private" toggle, so an unknown default must never publish a medication. Twin: Android
/// `FollowUpScope.defaultPrivate` (true until the setting is known).
func medicationCreateBody(
    memberId: String, typed: String, picked: SupplementCatalogItemOut?, presetKey: String,
    tz: String, startedOn: String, keepPrivate: Bool?
) -> SupplementCreate {
    let schedule = normalizeForSave(applyPreset(defaultSchedule(tz), presetKey), tz)
    // The server takes a positive amount with a unit, or neither: a listed dose without both is left out.
    let unit = picked?.default_unit?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
    let dose = picked?.default_dose.flatMap { $0 > 0 && !unit.isEmpty ? $0 : nil }
    let unii = picked?.unii.flatMap { $0.isEmpty ? nil : $0 }
    return SupplementCreate(
        member_id: memberId,
        kind: "medication",
        name: typed.trimmingCharacters(in: .whitespacesAndNewlines),
        dose: dose,
        dose_unit: dose == nil ? nil : unit,
        form: picked?.form,
        supplement_class: picked?.category ?? "other",
        unii_code: unii,
        unii_display: unii == nil ? nil : picked?.name,
        frequency: derivedFrequency(schedule),
        started_on: startedOn,
        exclude_from_processing: keepPrivate ?? true,
        schedule: schedule
    )
}

// MARK: Lab result

func labSameUnit(_ a: String, _ b: String) -> Bool {
    a.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        == b.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
}

/// The catalogue analyte whose label is exactly what was typed (case-insensitive).
func labAnalyteMatch(_ analytes: [AnalyteCatalogEntry], typed: String) -> AnalyteCatalogEntry? {
    let wanted = typed.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    return analytes.first { $0.label.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == wanted }
}

/// Listed analytes that contain the typed text (not the one already matched exactly), best few first.
func labSuggestions(_ analytes: [AnalyteCatalogEntry], typed: String, limit: Int = 6) -> [AnalyteCatalogEntry] {
    let wanted = typed.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    guard !wanted.isEmpty else { return [] }
    return Array(analytes.filter {
        let label = $0.label.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return label != wanted && label.contains(wanted)
    }.prefix(limit))
}

/// The catalogue's reference range, only meaningful in the catalogue's own unit.
func labQuickRange(_ entry: AnalyteCatalogEntry?, unit: String) -> (low: Double?, high: Double?)? {
    guard let entry, labSameUnit(unit, entry.unit ?? "") else { return nil }
    return (entry.ref_low, entry.ref_high)
}

/// The suggested range the step will save, said before it is saved; nil when none applies (unit
/// mismatch, an unlisted name, or a catalogue entry without a range). It names the unit the person
/// typed and will save (trimmed; none when blank), not the catalogue's spelling.
/// TWIN: Android ui/onboarding/LabStep.kt labRangeNote ↔ web onboarding LabStep.
func labQuickRangeNote(_ entry: AnalyteCatalogEntry?, unit: String, locale: String? = nil) -> String? {
    guard let entry, let range = labQuickRange(entry, unit: unit) else { return nil }
    let format: (Double) -> String = { formatLabValue(entry.key, $0, unit, locale: locale) }
    let band: String
    switch (range.low, range.high) {
    case let (low?, high?): band = "\(format(low))–\(format(high))"
    case let (low?, nil): band = "≥ \(format(low))"
    case let (nil, high?): band = "≤ \(format(high))"
    case (nil, nil): return nil
    }
    let shownUnit = unit.trimmingCharacters(in: .whitespacesAndNewlines)
    return onboardingRangeNote(band, shownUnit.isEmpty ? nil : shownUnit)
}

/// Can the result be saved? A name that makes an analyte key, and a number.
func labQuickValid(typed: String, value: Double?) -> Bool {
    !slugAnalyte(typed).isEmpty && value != nil
}

/// The quick-add of ONE lab result as a one-result panel (panel type "custom", the given day); the
/// full report is added later from Labs. The server resolves the stored flag itself. `keepPrivate`
/// nil fails closed to private, as for a medication.
func labQuickBody(
    memberId: String, typed: String, entry: AnalyteCatalogEntry?, value: Double, unit: String,
    collectedOn: String, keepPrivate: Bool?
) -> LabPanelCreate {
    let trimmedUnit = unit.trimmingCharacters(in: .whitespacesAndNewlines)
    let range = labQuickRange(entry, unit: unit)
    return LabPanelCreate(
        member_id: memberId,
        panel_type: "custom",
        panel_name: entry?.label ?? typed.trimmingCharacters(in: .whitespacesAndNewlines),
        collected_on: collectedOn,
        fasting: false,
        exclude_from_processing: keepPrivate ?? true,
        results: [LabResultIn(
            analyte: entry?.key ?? slugAnalyte(typed),
            value: value,
            unit: trimmedUnit.isEmpty ? nil : trimmedUnit,
            ref_low: range?.low,
            ref_high: range?.high,
            // The catalogue range saved unchanged is an accepted suggestion.
            ref_source: range?.low != nil || range?.high != nil ? "suggested" : nil
        )]
    )
}

/// The recap line: panel name, then the result as typed, then its unit ("HbA1c 6,2 %").
func labRecapLabel(panelName: String, rawValue: String, unit: String) -> String {
    [panelName, rawValue, unit]
        .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
        .filter { !$0.isEmpty }
        .joined(separator: " ")
}

let LAB_VALUE_ERROR = "Enter a number using a dot or comma."
let LAB_LATER_NOTE = "You can add the full report later from Labs."

// MARK: Relatives

let PEOPLE_LIMIT_COPY = "Your plan has reached its limit for people. You can remove someone or upgrade from Settings."
/// A server that sells no plans has nothing to upgrade to.
let PEOPLE_LIMIT_NO_BILLING_COPY = "This family has reached its limit for people. You can remove someone, or ask whoever runs this server to raise the limit."

/// A close relative the step offers: the new person's sex, and the stored edge relative to the user.
struct RelativeChoice: Equatable {
    let label: String
    let sex: String?
    let relation: String // parent | sibling
    /// 'parent' edges only: the NEW person is the parent (true) or the child (false).
    let newIsParent: Bool?
}

/// The four common choices first, then the rest of the canonical relation list. A partner is not a
/// close relative here (parents, siblings and children only). Same order as web `CHOICES`.
let RELATIVE_CHOICES: [RelativeChoice] = [
    RelativeChoice(label: "Mother", sex: "female", relation: "parent", newIsParent: true),
    RelativeChoice(label: "Father", sex: "male", relation: "parent", newIsParent: true),
    RelativeChoice(label: "Sister", sex: "female", relation: "sibling", newIsParent: nil),
    RelativeChoice(label: "Brother", sex: "male", relation: "sibling", newIsParent: nil),
    RelativeChoice(label: "Parent", sex: nil, relation: "parent", newIsParent: true),
    RelativeChoice(label: "Son", sex: "male", relation: "parent", newIsParent: false),
    RelativeChoice(label: "Daughter", sex: "female", relation: "parent", newIsParent: false),
    RelativeChoice(label: "Child", sex: nil, relation: "parent", newIsParent: false),
    RelativeChoice(label: "Sibling", sex: nil, relation: "sibling", newIsParent: nil),
]

/// Nothing is preselected (twin web RelativesStep / Android `DEFAULT_RELATIVE`); the deliberate
/// no-edge choice is the relationship contract's `NO_RELATIONSHIP` (UI/Relationships.swift).
let DEFAULT_RELATIVE = UNSELECTED_RELATIONSHIP
let RELATIVE_NO_EDGE = (NO_RELATIONSHIP, NO_RELATIONSHIP_LABEL)

/// The choice for a label; nil for the unselected or the deliberate no-edge choice.
func relativeChoice(_ label: String) -> RelativeChoice? {
    RELATIVE_CHOICES.first { $0.label == label }
}

/// A relative can be saved once a choice was made: a listed relationship or "No relationship recorded".
func relativeTermReady(_ term: String) -> Bool { term == NO_RELATIONSHIP || relativeChoice(term) != nil }

/// The birth year as typed: blank is fine (no year); otherwise a whole year from 1850 to this year.
func relativeBirthYear(_ raw: String, currentYear: Int) -> (year: Int?, ok: Bool) {
    let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    if text.isEmpty { return (nil, true) }
    guard text.allSatisfy({ $0.isASCII && $0.isNumber }), let year = Int(text) else { return (nil, false) }
    return year >= 1850 && year <= currentYear ? (year, true) : (nil, false)
}

/// The person AND the link to the user, in ONE request, so a failure saves nothing: never a person
/// without the relationship they were added for. Twin: web `newMemberRelationship` with
/// `{ shareParents: true, biological: true }`.
func relativeCreateBody(name: String, choice: RelativeChoice?, birthYear: Int?, selfId: String) -> FamilyMemberCreate {
    // A nil choice is the deliberate no-edge choice: the person alone, no relationship.
    FamilyMemberCreate(
        display_name: name.trimmingCharacters(in: .whitespacesAndNewlines),
        sex: choice?.sex,
        birth_year: birthYear,
        relationship: choice.map { choice in NewMemberRelationship(
            other_member_id: selfId,
            relation_type: choice.relation,
            new_is_parent: choice.newIsParent ?? true,
            link_shared_parents: true,
            half: false,
            biological: true
        ) }
    )
}

/// The family's person limit (the exact JSON 409 `member_limit_reached`) as a refusal
/// carrying the plain sentence, so the form shows it and keeps the typed values under the same key.
/// Only DossierMD's own JSON answer counts: a gateway's page says nothing about the write.
/// The upgrade line shows only when `billing` (`showsBillingEntryPoints`).
/// TWIN: web RelativesStep `isLimit`/`peopleLimitCopy` ↔ Android onboarding/RelativesStep.kt `isPeopleLimit`.
func peopleLimitRefusal(_ error: Error, billing: Bool) -> LocalWriteRefusal? {
    guard quotaRefusalOf(error) == MEMBER_LIMIT_MESSAGE else { return nil }
    return LocalWriteRefusal(message: billing ? PEOPLE_LIMIT_COPY : PEOPLE_LIMIT_NO_BILLING_COPY)
}

func relativeRecapItem(id: String, name: String) -> RecapItem {
    RecapItem(kind: "relative", id: id, label: name, route: id.isEmpty ? "people" : "person/\(id)")
}

func relativeSavedLine(name: String, count: Int) -> String {
    "Added \(name)." + (count > 1 ? " \(count) relatives so far." : "")
}

// MARK: Invite

/// The roles the step offers, in order. Only an owner may invite another owner.
func inviteRoleOptions(isOwner: Bool) -> [String] {
    ["viewer", "member", "admin"] + (isOwner ? ["owner"] : [])
}

let INVITE_ROLE_HINT = "Admins can manage users and settings."

func inviteStepIntro(emailConfigured: Bool) -> String {
    emailConfigured
        ? "We'll email them an invite to set up their own login and join your family."
        : "Email isn't set up here, so you'll get an invite link to share with them. They set up their own login and join your family."
}

func inviteCreateBody(email: String, role: String) -> InvitationCreate {
    InvitationCreate(email: email.trimmingCharacters(in: .whitespacesAndNewlines), role: role)
}

func inviteRecapItem(id: String, email: String) -> RecapItem {
    RecapItem(kind: "invite", id: id, label: email, route: "users")
}

func medicationRecapItem(id: String, name: String) -> RecapItem {
    RecapItem(kind: "medication", id: id, label: name, route: "medications")
}

func labRecapItem(id: String, label: String) -> RecapItem {
    RecapItem(kind: "lab", id: id, label: label, route: "labs")
}
