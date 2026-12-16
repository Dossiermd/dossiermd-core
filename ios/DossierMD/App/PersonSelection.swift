import Foundation

// Twin: Android ui/PersonNavigation.kt. A choice belongs to one login and family.
struct PersonSelectionScope: Equatable {
    let userId: String
    let familyId: String
}

// Twin: Android ui/PersonNavigation.kt resolvedActivePerson.
// A nil roster is loading or failed; only a successful read may discard a selection.
func resolvedActivePerson(
    routeMemberId: String?, currentMemberId: String?, selfMemberId: String?, validMemberIds: [String]?,
    selectionScope: PersonSelectionScope?, sessionScope: PersonSelectionScope
) -> String? {
    let selected = selectionScope == sessionScope ? currentMemberId : nil
    guard let ids = validMemberIds else { return selected ?? selfMemberId }
    if let routeMemberId, ids.contains(routeMemberId) { return routeMemberId }
    if let selected, ids.contains(selected) { return selected }
    if let selfMemberId, ids.contains(selfMemberId) { return selfMemberId }
    return ids.first
}
