package com.dossiermd.ui

import com.dossiermd.data.EventOut
import com.dossiermd.data.SupplementOut

// TWIN: web/src/lib/regimenDisplay.ts / iOS UI/RegimenDisplay.swift.
// View values only: stored events and outward notifications must remain neutral.
data class RegimenEventDisplay(val title: String, val keptPrivate: Boolean)

fun aggregateRegimenVisible(item: SupplementOut, selfMemberId: String?, unlocked: Boolean, countsOnly: Boolean): Boolean =
    !item.exclude_from_processing || (unlocked && !countsOnly && selfMemberId != null && item.member_id == selfMemberId)

fun regimenEventDisplay(event: EventOut, item: SupplementOut?, selfMemberId: String?,
    unlocked: Boolean, countsOnly: Boolean): RegimenEventDisplay {
    if (event.supplement_id.isNullOrEmpty() || item == null || event.supplement_id != item.id || event.member_id != item.member_id)
        return RegimenEventDisplay(event.title, false)
    val neutral = regimenVocabulary(item.kind).reminder
    if (!unlocked || countsOnly) return RegimenEventDisplay(neutral, false)
    if (!item.exclude_from_processing) return RegimenEventDisplay(event.title, false)
    if (!aggregateRegimenVisible(item, selfMemberId, unlocked, countsOnly)) return RegimenEventDisplay(neutral, false)
    return RegimenEventDisplay("Take ${item.name}", true)
}

// TWIN: shared/src/regimenPrivacy.ts / iOS UI/RegimenDisplay.swift.
const val REGIMEN_PRIVACY_COPY = "Kept private: you can see this in your own app. Reminders and widgets use a neutral title. It is excluded from the assistant, reports and sharing. People who already have access to this family record may still see it. Your own downloads and Emergency Medical Card can include it."
