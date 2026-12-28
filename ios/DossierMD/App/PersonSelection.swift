import Foundation

// Twin: Android ui/PersonNavigation.kt. A choice belongs to one login and family.
struct PersonSelectionScope: Equatable {
    let userId: String
    let familyId: String
}

// Twin: Android ui/PersonNavigation.kt resolvedActivePerson.
// A nil roster is loading or failed; only a successful read may discard a selection. While
// `selfUnknown` the first person never stands in for the login's own: nil means nobody is chosen.
func resolvedActivePerson(
    routeMemberId: String?, currentMemberId: String?, selfMemberId: String?, validMemberIds: [String]?,
    selectionScope: PersonSelectionScope?, sessionScope: PersonSelectionScope,
    selfUnknown: Bool
) -> String? {
    let selected = selectionScope == sessionScope ? currentMemberId : nil
    guard let ids = validMemberIds else { return selected ?? selfMemberId }
    if let routeMemberId, ids.contains(routeMemberId) { return routeMemberId }
    if let selected, ids.contains(selected) { return selected }
    if let selfMemberId, ids.contains(selfMemberId) { return selfMemberId }
    return selfUnknown ? nil : ids.first
}

// Twin: Android ui/QuickAddTargets.kt quickAddPerson. Nothing can be added for someone shared from
// another family, so an entry never starts on them.
func quickAddPerson(_ members: [MemberDto], activeId: String?, selfId: String?) -> MemberDto? {
    let local = members.filter { $0.linked_unit_name == nil }
    return local.first { $0.id == activeId } ?? local.first { $0.id == selfId } ?? local.first
}

/// What the shell resolves the selection from; a change of either resolves it again.
struct PersonRoster: Equatable {
    let ids: [String]?
    let selfUnknown: Bool
}
