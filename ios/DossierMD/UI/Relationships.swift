import Foundation

// Relationship choice/copy contract.
// Twins: web `web/src/lib/relationships.ts` ↔ Android `ui/Relationships.kt` (same names, same values,
// same copy). All three suites read ONE fixture, `tests/fixtures/family_relationships_v1.json`
// (iOS: RelationshipsTests.swift; Android: RelationshipsTest.kt; web: relationships.test.ts).

/// A direct relationship you can record while adding a person, relative to a chosen member. Only
/// parent / sibling / partner are edges; `newIsParent` says, for a parent edge, whether the NEW person
/// is the parent (true) or the child (false), and is nil otherwise. Gendered terms pre-fill sex.
struct RelationOption: Hashable {
    let label: String
    let relation: String
    let newIsParent: Bool?
    let sex: String?
}

let RELATION_OPTIONS: [RelationOption] = [
    RelationOption(label: "Father", relation: "parent", newIsParent: true, sex: "male"),
    RelationOption(label: "Mother", relation: "parent", newIsParent: true, sex: "female"),
    RelationOption(label: "Parent", relation: "parent", newIsParent: true, sex: nil),
    RelationOption(label: "Son", relation: "parent", newIsParent: false, sex: "male"),
    RelationOption(label: "Daughter", relation: "parent", newIsParent: false, sex: "female"),
    RelationOption(label: "Child", relation: "parent", newIsParent: false, sex: nil),
    RelationOption(label: "Brother", relation: "sibling", newIsParent: nil, sex: "male"),
    RelationOption(label: "Sister", relation: "sibling", newIsParent: nil, sex: "female"),
    RelationOption(label: "Sibling", relation: "sibling", newIsParent: nil, sex: nil),
    RelationOption(label: "Husband", relation: "partner", newIsParent: nil, sex: "male"),
    RelationOption(label: "Wife", relation: "partner", newIsParent: nil, sex: "female"),
    RelationOption(label: "Partner", relation: "partner", newIsParent: nil, sex: nil),
]

/// Nothing chosen yet: the form never falls back to the first option.
let UNSELECTED_RELATIONSHIP = ""
/// A deliberate "No relationship recorded": the person is saved with no edge.
let NO_RELATIONSHIP = "none"

let RELATIONSHIP_PLACEHOLDER = "Choose"
/// Shown while no anchor ("of whom") is chosen; a direct relationship is not savable until one is.
let RELATIONSHIP_ANCHOR_PLACEHOLDER = "Choose"
/// What the "Of" list asks. Twin: Android `RELATIONSHIP_ANCHOR_QUESTION`.
let RELATIONSHIP_ANCHOR_QUESTION = "Who are they related to?"
let NO_RELATIONSHIP_LABEL = "No relationship recorded"
let RELATIONSHIP_EMPTY_NAME = "This person"

func relationOption(_ choice: String) -> RelationOption? { RELATION_OPTIONS.first { $0.label == choice } }

/// The `relationship` of a POST /members body, or nil for no edge (none, unselected or unknown).
func memberRelationship(_ choice: String, _ targetId: String, shareParents: Bool, biological: Bool) -> NewMemberRelationship? {
    guard let opt = relationOption(choice) else { return nil }
    return NewMemberRelationship(
        other_member_id: targetId,
        relation_type: opt.relation,
        new_is_parent: opt.newIsParent ?? true,
        link_shared_parents: shareParents,
        // A sibling added without sharing parents is a half-sibling, so parents added later skip them.
        half: opt.relation == "sibling" && !shareParents,
        // A partner link is non-genetic already; parent/sibling links can be adoptive or step.
        biological: opt.relation == "partner" ? true : biological
    )
}

/// "Tom will be added as your father" / "… as Alex's father" / "… with no relationship recorded".
/// Shown only after a direct choice or the explicit no-edge choice.
func relationshipPreview(_ name: String, _ term: String, _ anchorName: String, _ anchorIsYou: Bool) -> String {
    let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
    let person = trimmed.isEmpty ? RELATIONSHIP_EMPTY_NAME : trimmed
    if term == NO_RELATIONSHIP { return "\(person) will be added with no relationship recorded" }
    let possessive = anchorIsYou ? "your" : "\(anchorName)'s"
    return "\(person) will be added as \(possessive) \(term.lowercased())"
}

/// True for the explicit no-edge choice, or a known direct choice anchored on someone in this roster.
func relationshipChoiceReady(_ choice: String, _ anchorId: String, _ memberIds: [String]) -> Bool {
    if choice == NO_RELATIONSHIP { return true }
    guard relationOption(choice) != nil else { return false }
    return !anchorId.isEmpty && memberIds.contains(anchorId)
}

/// The stored parent links that keep `a` and `b` related after their sibling link is removed: every
/// parent link (adoptive ones too) from someone who is a parent of both, into `b` first, then `a`.
/// Twins: web lib/relationships.ts, Android ui/Relationships.kt.
func sharedParentLinks(_ rels: [RelationshipOut], _ a: String, _ b: String) -> [RelationshipOut] {
    let links = rels.filter { $0.relation_type == "parent" }
    func parents(_ id: String) -> Set<String> { Set(links.filter { $0.to_member_id == id }.map(\.from_member_id)) }
    let shared = parents(a).intersection(parents(b))
    return [b, a].flatMap { child in links.filter { $0.to_member_id == child && shared.contains($0.from_member_id) } }
}

/// Said above the parent links a sibling's removal offers. Twins: web RelationshipsCard.tsx, Android `sharedParentsNote`.
func sharedParentsNote(_ parents: [String]) -> String {
    "They'll still be shown as siblings, and as blood relatives for family history, because both are recorded " +
        "as children of \(parents.joined(separator: " and ")). If one of these parent links is also wrong, " +
        "tick it to remove it too:"
}

/// Twins: web RelationshipsCard.tsx, Android `PARENT_LINKS_LEFT`.
let PARENT_LINKS_LEFT = "Removed the sibling link, but couldn't remove every parent link — the list shows what's still recorded."

/// The add-person form's starting anchor: the caller's (e.g. the family-history subject) only when it
/// is in this roster, else the only person there is, otherwise EMPTY — with several people nobody is
/// chosen for you. Twins: web AddMemberDialog, Android `initialRelationshipAnchor`.
func initialRelationshipAnchor(_ defaultAnchorId: String?, _ memberIds: [String]) -> String {
    if let defaultAnchorId, memberIds.contains(defaultAnchorId) { return defaultAnchorId }
    return memberIds.count == 1 ? memberIds[0] : UNSELECTED_RELATIONSHIP
}
