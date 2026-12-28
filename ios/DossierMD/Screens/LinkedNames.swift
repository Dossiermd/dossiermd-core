import Foundation

// TWIN: web lib/linkedNames.ts ↔ Android ui/LinkedNames.kt. Change together.

/// Stands in for the name of another family's person when it can't be read here, so a person is
/// never a blank. `family` is nil when the server doesn't say which family it is.
func relativeName(_ name: String?, _ family: String?) -> String {
    if let name, !name.isEmpty { return name }
    guard let family, !family.isEmpty else { return "Relative from another family" }
    return "Relative from \(family)"
}

/// The same for one of this family's own people.
func ownRelativeName(_ name: String?) -> String {
    if let name, !name.isEmpty { return name }
    return "Your relative"
}

/// Said in place of Confirm when an offered person can't be named.
func unreadableOfferNote(_ family: String) -> String {
    "We can't show who this is, so you can't confirm it. Dismiss it and ask \(family) to send it again."
}

/// Before an offer is sent.
func offerNote(_ family: String) -> String {
    "\(family) will see this person's name and birth year, and choose who it is in their family."
}

extension MemberLinkOut {
    /// Both people of a link as `familyId` sees them, never blank.
    func names(_ familyId: String, _ otherFamily: String) -> (mine: String, theirs: String) {
        let proposer = a_family_id == familyId
        return (ownRelativeName(proposer ? a_member_name : b_member_name),
                relativeName(proposer ? b_member_name : a_member_name, otherFamily))
    }

    /// Their person in an offer we answer: the name, with the birth year to tell namesakes apart.
    func offeredPerson(_ otherFamily: String) -> String {
        relativeName(a_member_name, otherFamily) + (a_member_birth_year.map { " (born \($0))" } ?? "")
    }
}
