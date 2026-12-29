package com.dossiermd.ui

import com.dossiermd.data.NotificationOut
import com.dossiermd.data.EventOut
import com.dossiermd.data.SearchHit
import java.net.URLEncoder
import java.nio.charset.StandardCharsets

private fun encodeRouteValue(value: String): String =
    URLEncoder.encode(value, StandardCharsets.UTF_8.name()).replace("+", "%20")

internal enum class MemberSection(val route: String) {
    MEDICATIONS("medications"),
    SUPPLEMENTS("supplements"),
    ALLERGIES("allergies"),
    MEDICAL_HISTORY("medical-history"),
    DOCUMENTS("documents"),
    IMMUNIZATIONS("immunizations"),
    CALENDAR("calendar"),
    SLEEP("sleep"),
    JOURNAL("journal"),
    CYCLE("cycle"),
    ASSESSMENTS("assessments"),
}

internal fun memberDestinationFor(
    section: MemberSection,
    memberId: String,
    actionQuery: String? = null,
): String = buildString {
    append(section.route)
    append('/')
    append(memberId)
    actionQuery?.let {
        append('?')
        append(it)
    }
}

/** A relative opened from a family history, carrying the history's subject so Back returns
 *  to it and the global person selection is untouched. In-app navigation only — not a return
 *  destination (`ReturnDestinations.kt` admits no person route). Twins: web
 *  `lib/familyHistoryNavigation.ts` (`/people/<relative>?historySubject=<subject>`), iOS
 *  `familyHistoryPersonRoute` in `App/PersonSelection.swift`. */
internal const val FAMILY_HISTORY_PERSON_ROUTE = "history/person/{memberId}?subject={subject}"

internal fun familyHistoryPersonRoute(relativeId: String, subjectId: String?): String =
    "history/person/${encodeRouteValue(relativeId)}" + (subjectId?.let { "?subject=${encodeRouteValue(it)}" } ?: "")

/** "Back to {name}'s family history" (the frozen contract copy), only for a subject in this family's
 *  roster; null while the roster is unknown or for a foreign/deleted subject. */
internal fun familyHistoryBackLabel(subjectId: String, members: List<com.dossiermd.data.MemberDto>?): String? {
    val subject = members?.find { it.id == subjectId } ?: return null
    return "Back to ${subject.display_name}'s family history"
}

internal fun effectiveEventMemberId(memberFilter: String, selfMemberId: String?): String? =
    memberFilter.takeIf { it.isNotBlank() } ?: selfMemberId

internal fun validatedScopedMember(
    routePattern: String?,
    memberId: String?,
    validMemberIds: Set<String>,
): String? = memberId?.takeIf {
    // A relative inspected from a family history is NOT a selection (FAMILY_HISTORY_PERSON_ROUTE).
    routePattern?.contains("{memberId}") == true && !routePattern.startsWith("history/person/") && it in validMemberIds
}

// Twin: iOS App/PersonSelection.swift. A choice belongs to one login and family.
internal data class PersonSelectionScope(val userId: String, val familyId: String)

// Twin: iOS App/PersonSelection.swift. null roster = loading or failed, never empty. While
// [selfUnknown] the first person never stands in for the login's own: null means nobody is chosen.
internal fun resolvedActivePerson(
    routePattern: String?,
    routeMemberId: String?,
    currentMemberId: String?,
    selfMemberId: String?,
    validMemberIds: Set<String>?,
    selectionScope: PersonSelectionScope?,
    sessionScope: PersonSelectionScope,
    selfUnknown: Boolean,
): String? {
    val selected = currentMemberId?.takeIf { selectionScope == sessionScope }
    if (validMemberIds == null) return selected ?: selfMemberId
    return validatedScopedMember(routePattern, routeMemberId, validMemberIds)
        ?: selected?.takeIf { it in validMemberIds }
        ?: selfMemberId?.takeIf { it in validMemberIds }
        ?: validMemberIds.firstOrNull().takeUnless { selfUnknown }
}

internal fun switchedScopedMemberRoute(
    routePattern: String?,
    newMemberId: String,
    arguments: Map<String, String?> = emptyMap(),
): String? {
    if (routePattern?.contains("{memberId}") != true || newMemberId.isBlank()) return null
    val path = routePattern.substringBefore('?').replace("{memberId}", newMemberId)
    val queryTemplate = routePattern.substringAfter('?', missingDelimiterValue = "")
    if (queryTemplate.isBlank()) return path
    val query = queryTemplate.split('&').mapNotNull { field ->
        val name = field.substringBefore('=')
        val placeholder = field.substringAfter('=', missingDelimiterValue = "")
            .removePrefix("{").removeSuffix("}")
        arguments[placeholder]?.takeIf { it.isNotBlank() }?.let { value ->
            "$name=${encodeRouteValue(value)}"
        }
    }
    return if (query.isEmpty()) path else "$path?${query.joinToString("&")}"
}

// Twin: iOS App/NotificationRoutes.swift. An assessment reminder must name its person and instrument.
private val assessmentRoute = Regex("^assessments/[A-Za-z0-9-]+\\?take=[A-Za-z0-9_-]+$")

fun assessmentReminderRoute(memberId: String?, questionnaireKey: String?): String? {
    if (memberId == null || questionnaireKey == null) return null
    return "assessments/$memberId?take=$questionnaireKey".takeIf(assessmentRoute::matches)
}


/** Where tapping a notification should take the user (mirrors the web bell). */
internal fun notificationDestinationFor(n: NotificationOut): String? = when {
    n.kind == "family_history" -> "history"
    n.kind == "link_request" || n.kind == "connection_request" || n.kind == "connection_accepted" -> "connections"
    n.kind == "break_glass" || n.kind == "emergency_key_change" || n.kind == "emergency_changed" -> "connections"
    // A caregiver adherence-drop nudge opens the caregiver overview.
    n.kind == "adherence_drop" -> "caregiver"
    // A supply alert's OS-notification tap: only a route the return-destination
    // allowlist admits EXACTLY ("medications" is one; "supplements" is not, so a supplement's alert
    // opens the app normally). The allowlist is not widened for it. The bell opens the ITEM instead
    // ([bellDestinationFor]).
    n.kind == "supply_low" || n.kind == "supply_out" -> supplyAlertDestination(n.regimen_kind)
    // An operator replied — open that ticket's thread (or the list if the id is missing).
    n.kind == "support" ->
        if (!n.ticket_id.isNullOrBlank()) "support/${n.ticket_id}" else "support"
    // A new sign-in alert — review the signed-in devices on the Security screen.
    n.kind == "security" -> "security"
    // Account security notices (session reuse, two-factor changes) → Settings → Security.
    com.dossiermd.ui.securityNoticeCopy(n.kind) != null -> "security"
    n.kind == "security_api_token" -> "api-keys"
    // Where the person's links are listed, and revoked.
    n.kind == "share_used" -> "sharing"
    // Automatic family sharing lives on the Sharing screen.
    n.kind == "sharing_policy" -> "sharing"
    // A removed document opens its page; a removed member photo has none, so the row stays on the list.
    n.kind == "file_blocked" -> n.document_id?.takeIf { it.isNotBlank() }?.let { "document/$it" }
    n.kind == "inbox" || n.kind == "inbox_held" ->
        if (!n.inbound_message_id.isNullOrBlank()) "inbox/${n.inbound_message_id}" else "inbox"
    // A "log your sleep" reminder jumps to the member's Sleep logger.
    n.event_type == "sleep" -> n.member_id?.let {
        memberDestinationFor(MemberSection.SLEEP, it, actionQuery = "log=true")
    } ?: "sleep?log=true"
    // A "write your journal" reminder jumps to the member's Journal screen.
    n.event_type == "journal" -> n.member_id?.let {
        memberDestinationFor(MemberSection.JOURNAL, it)
    } ?: "journal"
    // A "log your cycle" reminder jumps to the member's Cycle screen.
    n.event_type == "cycle" -> n.member_id?.let {
        memberDestinationFor(MemberSection.CYCLE, it)
    } ?: "cycle"
    // A "log a reading" reminder jumps straight to the pre-filled logging form.
    n.event_type == "measurement" && n.event_id != null -> "log/${n.event_id}"
    // A "re-take this questionnaire" reminder opens the member's assessments take flow.
    n.event_type == "assessment" -> assessmentReminderRoute(n.member_id, n.questionnaire_key)
    // A "log your daily check-in" reminder opens that condition hub's check-in logger.
    n.event_type == "checkin" && !n.record_id.isNullOrBlank() ->
        "condition/${n.record_id}?do=checkin"
    n.member_id != null -> "person/${n.member_id}"
    else -> "calendar"
}

internal fun isAllowedPendingRoute(route: String): Boolean = pendingNavDestination(route) != null

/** Where a supply alert's OS-notification tap opens: "medications" for a medication (a
 *  missing kind is one, as web's `regimen_kind ?? "medication"`), "supplements" only while the
 *  allowlist admits it exactly, else null — the app opens normally. Never "notifications": pushed
 *  from the bell it stacked a second copy of the list. TWIN: iOS App/NotificationRoutes.swift. */
internal fun supplyAlertDestination(regimenKind: String?): String? {
    val page = if ((regimenKind ?: "medication") == "medication") "medications" else "supplements"
    return page.takeIf { pendingNavDestination(it) == it }
}

/** Where a supply alert opens IN THE APP: its item, through the route Today's "Running
 *  low" rows use, on the alert's OWN person (`member_id`, never the person shown), so a caregiver lands
 *  on the right one. Null when the alert names no person or item — the row then stays on the list.
 *  TWIN: iOS App/NotificationRoutes.swift `supplyAlertItemRoute`. */
internal fun supplyAlertItemRoute(n: NotificationOut): String? {
    val member = n.member_id?.takeIf { it.isNotBlank() } ?: return null
    val item = n.supplement_id?.takeIf { it.isNotBlank() } ?: return null
    return regimenSearchRoute(n.regimen_kind ?: "medication", member, item)
}

/** Where a bell row opens: a supply alert its item ([supplyAlertItemRoute]); everything else as an
 *  OS tap would ([notificationDestinationFor]). */
internal fun bellDestinationFor(n: NotificationOut): String? =
    if (isSupplyAlert(n.kind)) supplyAlertItemRoute(n) else notificationDestinationFor(n)

internal fun checkinRequested(action: String?): Boolean = action == "checkin"

internal fun searchHitOpensDirectly(kind: String): Boolean =
    kind in setOf("document", "collection", "event", "lab_panel", "care_provider", "supplement")

private fun exactEventDestination(memberId: String?, eventId: String): String? =
    memberId?.takeIf { it.isNotBlank() }?.let {
        "calendar/$it?event=${encodeRouteValue(eventId)}"
    }

internal fun searchResultDestination(hit: SearchHit): String? = when (hit.kind) {
    "supplement" -> hit.member_id?.let { regimenSearchRoute(hit.regimen_kind.orEmpty(), it, hit.id) }
    "document" -> "document/${hit.id}"
    "collection" -> "collection/${hit.id}"
    "event" -> exactEventDestination(hit.member_id, hit.id)
    else -> null
}

internal fun authoritativeEventDestination(routeMemberId: String?, event: EventOut): String? =
    if (routeMemberId != event.member_id) exactEventDestination(event.member_id, event.id) else null

internal data class InitialEventResolution(
    val pendingEventId: String?,
    val event: EventOut?,
)

internal fun resolveInitialEvent(
    pendingEventId: String?,
    events: List<EventOut>?,
): InitialEventResolution = when {
    pendingEventId == null -> InitialEventResolution(null, null)
    events == null -> InitialEventResolution(pendingEventId, null)
    else -> InitialEventResolution(null, events.firstOrNull { it.id == pendingEventId })
}

// Twins: iOS RouteBuilder.swift / web linkedItem.ts (known kinds only).
internal fun regimenSearchRoute(kind: String, memberId: String, itemId: String): String? {
    val page = when (kind) { "medication" -> "medications"; "supplement" -> "supplements"; else -> return null }
    return "$page/${android.net.Uri.encode(memberId)}?item=${android.net.Uri.encode(itemId)}"
}
