package com.dossiermd.ui

import com.dossiermd.data.NewMemberRelationship
import com.dossiermd.data.RelationshipOut

// Relationship choice/copy contract.
// Twins: web `web/src/lib/relationships.ts` ↔ iOS `ios/DossierMD/UI/Relationships.swift` (same names,
// same values, same copy). All three suites read ONE fixture, `tests/fixtures/family_relationships_v1.json`
// (Android: RelationshipsTest.kt; iOS: RelationshipsTests.swift; web: relationships.test.ts).

/** A direct relationship you can record while adding a person, relative to a chosen member. Only
 *  parent / sibling / partner are edges; [newIsParent] says, for a parent edge, whether the NEW person
 *  is the parent (true) or the child (false), and is null otherwise. Gendered terms pre-fill sex. */
data class RelationOption(val label: String, val relation: String, val newIsParent: Boolean?, val sex: String?)

val RELATION_OPTIONS = listOf(
    RelationOption("Father", "parent", true, "male"),
    RelationOption("Mother", "parent", true, "female"),
    RelationOption("Parent", "parent", true, null),
    RelationOption("Son", "parent", false, "male"),
    RelationOption("Daughter", "parent", false, "female"),
    RelationOption("Child", "parent", false, null),
    RelationOption("Brother", "sibling", null, "male"),
    RelationOption("Sister", "sibling", null, "female"),
    RelationOption("Sibling", "sibling", null, null),
    RelationOption("Husband", "partner", null, "male"),
    RelationOption("Wife", "partner", null, "female"),
    RelationOption("Partner", "partner", null, null),
)

/** Nothing chosen yet: the form never falls back to the first option. */
const val UNSELECTED_RELATIONSHIP = ""
/** A deliberate "No relationship recorded": the person is saved with no edge. */
const val NO_RELATIONSHIP = "none"

const val RELATIONSHIP_PLACEHOLDER = "Choose"
/** Shown while no anchor ("of whom") is chosen; a direct relationship is not savable until one is. */
const val RELATIONSHIP_ANCHOR_PLACEHOLDER = "Choose"
/** What the "Of" list asks. Twin: iOS `RELATIONSHIP_ANCHOR_QUESTION`. */
const val RELATIONSHIP_ANCHOR_QUESTION = "Who are they related to?"
const val NO_RELATIONSHIP_LABEL = "No relationship recorded"
const val RELATIONSHIP_EMPTY_NAME = "This person"

fun relationOption(choice: String): RelationOption? = RELATION_OPTIONS.firstOrNull { it.label == choice }

/** The `relationship` of a POST /members body, or null for no edge (none, unselected or unknown). */
fun memberRelationship(choice: String, targetId: String, shareParents: Boolean, biological: Boolean): NewMemberRelationship? {
    val opt = relationOption(choice) ?: return null
    return NewMemberRelationship(
        other_member_id = targetId,
        relation_type = opt.relation,
        new_is_parent = opt.newIsParent ?: true,
        link_shared_parents = shareParents,
        // A sibling added without sharing parents is a half-sibling, so parents added later skip them.
        half = opt.relation == "sibling" && !shareParents,
        // A partner link is non-genetic already; parent/sibling links can be adoptive or step.
        biological = if (opt.relation == "partner") true else biological,
    )
}

/** "Tom will be added as your father" / "… as Alex's father" / "… with no relationship recorded".
 *  Shown only after a direct choice or the explicit no-edge choice. */
fun relationshipPreview(name: String, term: String, anchorName: String, anchorIsYou: Boolean): String {
    val person = name.trim().ifEmpty { RELATIONSHIP_EMPTY_NAME }
    if (term == NO_RELATIONSHIP) return "$person will be added with no relationship recorded"
    val possessive = if (anchorIsYou) "your" else "$anchorName's"
    return "$person will be added as $possessive ${term.lowercase()}"
}

/** True for the explicit no-edge choice, or a known direct choice anchored on someone in this roster. */
fun relationshipChoiceReady(choice: String, anchorId: String, memberIds: List<String>): Boolean = when {
    choice == NO_RELATIONSHIP -> true
    relationOption(choice) == null -> false
    else -> anchorId.isNotEmpty() && anchorId in memberIds
}

/** The stored parent links that keep [a] and [b] related after their sibling link is removed: every
 *  parent link (adoptive ones too) from someone who is a parent of both, into [b] first, then [a].
 *  Twins: web lib/relationships.ts, iOS UI/Relationships.swift. */
fun sharedParentLinks(rels: List<RelationshipOut>, a: String, b: String): List<RelationshipOut> {
    val links = rels.filter { it.relation_type == "parent" }
    fun parents(id: String) = links.filter { it.to_member_id == id }.map { it.from_member_id }.toSet()
    val shared = parents(a) intersect parents(b)
    return listOf(b, a).flatMap { child -> links.filter { it.to_member_id == child && it.from_member_id in shared } }
}

/** Said above the parent links a sibling's removal offers. Twins: web RelationshipsCard.tsx, iOS `sharedParentsNote`. */
fun sharedParentsNote(parents: List<String>): String =
    "They'll still be shown as siblings, and as blood relatives for family history, because both are recorded " +
        "as children of ${parents.joinToString(" and ")}. If one of these parent links is also wrong, " +
        "tick it to remove it too:"

/** Twins: web RelationshipsCard.tsx, iOS `PARENT_LINKS_LEFT`. */
const val PARENT_LINKS_LEFT = "Removed the sibling link, but couldn't remove every parent link — the list shows what's still recorded."

/** The add-person form's starting anchor: the caller's (e.g. the family-history subject) only when it
 *  is in this roster, else the only person there is, otherwise EMPTY — with several people nobody is
 *  chosen for you. Twins: web AddMemberDialog, iOS `initialRelationshipAnchor`. */
fun initialRelationshipAnchor(defaultAnchorId: String?, memberIds: List<String>): String =
    defaultAnchorId?.takeIf { it in memberIds } ?: memberIds.singleOrNull() ?: UNSELECTED_RELATIONSHIP
