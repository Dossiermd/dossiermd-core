package com.dossiermd.ui

import com.dossiermd.data.MemberLinkOut

// TWIN: web lib/linkedNames.ts ↔ iOS Screens/LinkedNames.swift. Change together.

/** Stands in for the name of another family's person when it can't be read here, so a person is
 *  never a blank. [family] is null when the server doesn't say which family it is. */
internal fun relativeName(name: String?, family: String?): String =
    if (!name.isNullOrEmpty()) name else "Relative from ${if (family.isNullOrEmpty()) "another family" else family}"

/** The same for one of this family's own people. */
internal fun ownRelativeName(name: String?): String = if (!name.isNullOrEmpty()) name else "Your relative"

/** Said in place of Confirm when an offered person can't be named. */
internal fun unreadableOfferNote(family: String): String =
    "We can't show who this is, so you can't confirm it. Dismiss it and ask $family to send it again."

/** Before an offer is sent. */
internal fun offerNote(family: String): String =
    "$family will see this person's name and birth year, and choose who it is in their family."

/** Both people of a link as [familyId] sees them (ours, theirs), never blank. */
internal fun MemberLinkOut.names(familyId: String, otherFamily: String): Pair<String, String> {
    val proposer = a_family_id == familyId
    return ownRelativeName(if (proposer) a_member_name else b_member_name) to
        relativeName(if (proposer) b_member_name else a_member_name, otherFamily)
}

/** Their person in an offer we answer: the name, with the birth year to tell namesakes apart. */
internal fun MemberLinkOut.offeredPerson(otherFamily: String): String =
    relativeName(a_member_name, otherFamily) + (a_member_birth_year?.let { " (born $it)" } ?: "")
