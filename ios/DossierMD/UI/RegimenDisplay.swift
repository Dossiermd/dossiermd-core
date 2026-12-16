import Foundation

// TWIN: web/src/lib/regimenDisplay.ts / Android ui/RegimenDisplay.kt.
// View values only: stored events and outward notifications must remain neutral.
struct RegimenEventDisplay: Equatable {
    let title: String
    let keptPrivate: Bool
}

func aggregateRegimenVisible(_ item: SupplementOut, _ selfMemberId: String?, _ unlocked: Bool, _ countsOnly: Bool) -> Bool {
    !item.exclude_from_processing || (unlocked && !countsOnly && selfMemberId != nil && item.member_id == selfMemberId)
}

func regimenEventDisplay(_ event: EventOut, _ item: SupplementOut?, _ selfMemberId: String?,
                         _ unlocked: Bool, _ countsOnly: Bool) -> RegimenEventDisplay {
    guard let id = event.supplement_id, !id.isEmpty, let item,
          id == item.id, event.member_id == item.member_id else {
        return RegimenEventDisplay(title: event.title, keptPrivate: false)
    }
    let neutral = regimenVocabulary(item.kind).reminder
    if !unlocked || countsOnly { return RegimenEventDisplay(title: neutral, keptPrivate: false) }
    if !item.exclude_from_processing { return RegimenEventDisplay(title: event.title, keptPrivate: false) }
    if !aggregateRegimenVisible(item, selfMemberId, unlocked, countsOnly) {
        return RegimenEventDisplay(title: neutral, keptPrivate: false)
    }
    return RegimenEventDisplay(title: "Take \(item.name)", keptPrivate: true)
}

// TWIN: shared/src/regimenPrivacy.ts / Android ui/RegimenDisplay.kt.
let REGIMEN_PRIVACY_COPY = "Kept private: you can see this in your own app. Reminders and widgets use a neutral title. It is excluded from the assistant, reports and sharing. People who already have access to this family record may still see it. Your own downloads and Emergency Medical Card can include it."
