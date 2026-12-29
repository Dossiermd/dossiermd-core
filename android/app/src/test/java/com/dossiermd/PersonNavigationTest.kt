package com.dossiermd

import com.dossiermd.data.NotificationOut
import com.dossiermd.data.EventOut
import com.dossiermd.data.SearchHit
import com.dossiermd.ui.MemberSection
import com.dossiermd.ui.authoritativeEventDestination
import com.dossiermd.ui.checkinRequested
import com.dossiermd.ui.effectiveEventMemberId
import com.dossiermd.ui.isAllowedPendingRoute
import com.dossiermd.ui.memberDestinationFor
import com.dossiermd.ui.notificationDestinationFor
import com.dossiermd.ui.safeAppPath
import com.dossiermd.ui.pendingNavDestination
import com.dossiermd.ui.resolvedActivePerson
import com.dossiermd.ui.resolveInitialEvent
import com.dossiermd.ui.searchHitOpensDirectly
import com.dossiermd.ui.searchResultDestination
import com.dossiermd.ui.switchedScopedMemberRoute
import com.dossiermd.ui.validatedScopedMember
import org.junit.Assert.assertEquals
import org.junit.Test

class PersonNavigationTest {

    @Test fun returnDestinationVectors() {
        val resource = requireNotNull(javaClass.getResourceAsStream("/return_destinations_v1.json"))
        val data = resource.reader().use { com.google.gson.JsonParser.parseReader(it).asJsonObject }
        assertEquals(1, data["version"].asInt)
        assertEquals("/", safeAppPath(null, data["origin"].asString))
        val cases = data["cases"].asJsonArray
        org.junit.Assert.assertTrue(cases.size() > 200)
        for (value in cases) {
            val row = value.asJsonObject
            val safe = safeAppPath(row["input"].asString, data["origin"].asString)
            assertEquals(row["input"].asString, row["android"].asString, safe)
            org.junit.Assert.assertTrue(safe.toByteArray(Charsets.UTF_8).size <= 2048)
            assertEquals(safe, safeAppPath(safe, data["origin"].asString))
        }
    }

    @Test fun pendingNavigationUsesCanonicalFieldsOnly() {
        val cases = listOf(
            "inbox/item-1?x=1" to "inbox/item-1",
            "inbox/item-1?next=settings" to "inbox/item-1",
            "inbox/item-1?" to "inbox/item-1",
            "document/doc-9?share=true" to "document/doc-9",
            "person/member-a?admin=true" to "person/member-a",
            "sleep/member-2?log=true&next=settings" to "sleep/member-2?log=true",
            "assessments/mem-2?take=phq9&save=true" to "assessments/mem-2?take=phq9",
            "api-keys?create=true" to "api-keys",
            "condition/record-1?do=delete" to "condition/record-1",
            "condition/condition-42?do=admin" to "condition/condition-42",
            "condition/record-1?do=checkin&next=settings" to "condition/record-1?do=checkin",
            "condition/a?do=evil" to "condition/a",
            "condition/a?" to "condition/a",
            "condition/a#fragment" to "condition/a",
            "condition/a?do=checkin&x=1" to "condition/a?do=checkin",
        )
        for ((input, expected) in cases) {
            assertEquals(expected, pendingNavDestination(input))
            assertEquals(true, isAllowedPendingRoute(input))
        }
        assertEquals(null, pendingNavDestination("sleep/member-2?log=false"))
        assertEquals(null, pendingNavDestination("assessments/member-2?take=gad7&take=phq9"))
        assertEquals(null, pendingNavDestination("inbox/..%2Fsettings"))
        assertEquals(null, pendingNavDestination("/measurements"))
        assertEquals(null, pendingNavDestination("//evil.test"))
        assertEquals(null, pendingNavDestination("https://example.test"))
        assertEquals("measurements/member-a?metric=glucose", pendingNavDestination("measurements/member-a?metric=glucose"))
    }


    @Test
    fun `inbox OS delivery titles always use the fixed non PHI copy`() {
        assertEquals("A forwarded email is ready to file", com.dossiermd.notify.notificationDeliveryText(NotificationOut(id = "n", kind = "inbox", title = "Fixture subject")).first)
        assertEquals("An email from an unknown sender is waiting", com.dossiermd.notify.notificationDeliveryText(NotificationOut(id = "n", kind = "inbox_held", title = "Fixture subject")).first)
    }

    @Test
    fun `inbox notifications open item or list through strict pending navigation`() {
        val id = "0b5c2a4e-1111-4a2b-9c3d-2e1f0a9b8c7d"
        listOf("inbox", "inbox_held").forEach { kind ->
            assertEquals("inbox/$id", notificationDestinationFor(NotificationOut(id = "n", kind = kind, member_id = "m", inbound_message_id = id)))
            assertEquals("inbox", notificationDestinationFor(NotificationOut(id = "n", kind = kind, member_id = "m")))
        }
        listOf("inbox/$id", "inbox").forEach { route ->
            assertEquals(route, pendingNavDestination(route))
            assertEquals(true, isAllowedPendingRoute(route))
        }
        assertEquals(null, pendingNavDestination("inbox/../settings"))
        assertEquals("inbox/$id", pendingNavDestination("inbox/$id?x=1"))
    }

    @Test
    fun `current centralized route and help gates use the fail closed operator rule`() {
        val source = java.io.File("src/main/java/com/dossiermd/ui/AppRoot.kt").readText()
        val guard = source.substringAfter("fun NavGraphBuilder.appComposable(").substringBefore("// Live updates over SSE")
        org.junit.Assert.assertTrue(guard.contains("state.session.operatorFlag(flag)"))
        org.junit.Assert.assertFalse(guard.contains("featureFlags[flag] ?: true"))
        org.junit.Assert.assertFalse(source.substringAfter("isRouteEnabled =").contains("featureFlags[flag] ?: true"))
    }

    @Test fun receivingFlagDoesNotGateTheOwnedHistoryDestination() {
        val source = java.io.File("src/main/java/com/dossiermd/ui/AppRoot.kt").readText()
        val guard = source.substringAfter("fun NavGraphBuilder.appComposable(").substringBefore("// Live updates over SSE")
        org.junit.Assert.assertTrue(guard.contains("if (route == \"inbox\" || route == \"inbox/{itemId}\") null"))
        org.junit.Assert.assertTrue(source.substringAfter("SettingsScreen(").contains("onOpenInbox = { nav.navigate(Dest.Inbox.route) }"))
    }

    @Test
    fun `calendar add defaults to the effective filtered member`() {
        assertEquals("member-filter", effectiveEventMemberId("member-filter", "member-self"))
        assertEquals("member-self", effectiveEventMemberId("", "member-self"))
        assertEquals(null, effectiveEventMemberId("", null))
    }

    @Test
    fun `explicit member route adopts only a member in the active roster`() {
        val roster = setOf("member-a", "member-b")

        assertEquals(
            "member-b",
            validatedScopedMember("journal/{memberId}", "member-b", roster),
        )
        assertEquals(null, validatedScopedMember("journal/{memberId}", "outsider", roster))
        assertEquals(null, validatedScopedMember("journal", "member-b", roster))
    }

    @Test
    fun `scoped route member wins active-person state while an invalid id cannot replace it`() {
        val roster = linkedSetOf("member-self", "member-current", "member-route")

        assertEquals(
            "member-route",
            resolvedActivePerson(
                routePattern = "calendar/{memberId}",
                routeMemberId = "member-route",
                currentMemberId = "member-current",
                selfMemberId = "member-self",
                validMemberIds = roster,
                selectionScope = com.dossiermd.ui.PersonSelectionScope("user", "family"),
                sessionScope = com.dossiermd.ui.PersonSelectionScope("user", "family"),
                selfUnknown = false,
            ),
        )
        assertEquals(
            "member-current",
            resolvedActivePerson(
                routePattern = "calendar/{memberId}",
                routeMemberId = "outsider",
                currentMemberId = "member-current",
                selfMemberId = "member-self",
                validMemberIds = roster,
                selectionScope = com.dossiermd.ui.PersonSelectionScope("user", "family"),
                sessionScope = com.dossiermd.ui.PersonSelectionScope("user", "family"),
                selfUnknown = false,
            ),
        )
    }

    @Test
    fun `switching person replaces a scoped route and preserves its action query`() {
        assertEquals(
            "journal/member-b",
            switchedScopedMemberRoute("journal/{memberId}", "member-b"),
        )
        assertEquals(
            "sleep/member-b?log=true",
            switchedScopedMemberRoute(
                "sleep/{memberId}?log={log}",
                "member-b",
                mapOf("log" to "true"),
            ),
        )
        assertEquals(
            "measurements/member-b?metric=blood%20pressure",
            switchedScopedMemberRoute(
                "measurements/{memberId}?metric={metric}",
                "member-b",
                mapOf("metric" to "blood pressure"),
            ),
        )
        assertEquals(null, switchedScopedMemberRoute("journal", "member-b"))
    }

    @Test
    fun `switching person from an exact event drops the old event and opens their calendar`() {
        assertEquals(
            "calendar/member-b",
            switchedScopedMemberRoute(
                "calendar/{memberId}?event={eventId}",
                "member-b",
            ),
        )
    }

    @Test
    fun `Me section routes carry the signed-in member id`() {
        val memberId = "me-123"

        assertEquals("medications/me-123", memberDestinationFor(MemberSection.MEDICATIONS, memberId))
        assertEquals("supplements/me-123", memberDestinationFor(MemberSection.SUPPLEMENTS, memberId))
        assertEquals("allergies/me-123", memberDestinationFor(MemberSection.ALLERGIES, memberId))
        assertEquals("medical-history/me-123", memberDestinationFor(MemberSection.MEDICAL_HISTORY, memberId))
        assertEquals("documents/me-123", memberDestinationFor(MemberSection.DOCUMENTS, memberId))
        assertEquals("immunizations/me-123", memberDestinationFor(MemberSection.IMMUNIZATIONS, memberId))
        assertEquals("calendar/me-123", memberDestinationFor(MemberSection.CALENDAR, memberId))
    }

    @Test
    fun `sleep reminder carries its member and keeps the log action`() {
        val notification = reminder(eventType = "sleep", memberId = "member-sleep")

        assertEquals("sleep/member-sleep?log=true", notificationDestinationFor(notification))
    }

    @Test
    fun `journal and cycle reminders carry their member`() {
        assertEquals(
            "journal/member-journal",
            notificationDestinationFor(reminder(eventType = "journal", memberId = "member-journal")),
        )
        assertEquals(
            "cycle/member-cycle",
            notificationDestinationFor(reminder(eventType = "cycle", memberId = "member-cycle")),
        )
    }

    @Test
    fun `assessment reminder carries its member and keeps the questionnaire action`() {
        val notification = reminder(
            eventType = "assessment",
            memberId = "member-assessment",
            questionnaireKey = "phq9",
        )

        assertEquals(
            "assessments/member-assessment?take=phq9",
            notificationDestinationFor(notification),
        )
    }

    @Test
    fun `check-in route resolution is pure data and preserves the open action`() {
        val notification = reminder(
            eventType = "checkin",
            memberId = "member-checkin",
            recordId = "condition-42",
        )

        val first = notificationDestinationFor(notification)
        val second = notificationDestinationFor(notification)

        assertEquals("condition/condition-42?do=checkin", first)
        assertEquals(first, second)
        assertEquals(first, pendingNavDestination(first))
        assertEquals(true, checkinRequested("checkin"))
        assertEquals(false, checkinRequested(null))
    }

    @Test
    fun `all member-aware notification destinations pass the strict pending-nav allowlist`() {
        val routes = listOf(
            notificationDestinationFor(reminder("sleep", "member-sleep")),
            notificationDestinationFor(reminder("journal", "member-journal")),
            notificationDestinationFor(reminder("cycle", "member-cycle")),
            notificationDestinationFor(reminder("assessment", "member-assessment", "gad7")),
        )

        routes.forEach { route ->
            assertEquals(route, pendingNavDestination(route))
            assertEquals(true, route != null && isAllowedPendingRoute(route))
        }
    }

    @Test
    fun `pending-nav allowlist rejects traversal and altered reminder actions`() {
        listOf(
            "sleep/../../security?log=true",
            "sleep/member-a?log=false",
            "assessments/member-a?take=phq9%2F..%2Fsecurity",
        ).forEach { route ->
            assertEquals(null, pendingNavDestination(route))
        }
    }

    @Test
    fun `global search event results carry their member into the exact calendar destination`() {
        val hit = SearchHit(
            kind = "event",
            id = "event-42",
            title = "Cardiology review",
            member_id = "member-a",
        )

        assertEquals(true, searchHitOpensDirectly(hit.kind))
        assertEquals("calendar/member-a?event=event-42", searchResultDestination(hit))
        assertEquals(null, searchResultDestination(hit.copy(member_id = null)))
    }

    @Test
    fun `fetched event owner replaces stale route context`() {
        val event = event(id = "event-42", memberId = "member-authoritative")

        assertEquals(
            "calendar/member-authoritative?event=event-42",
            authoritativeEventDestination("member-stale", event),
        )
    }

    @Test
    fun `initial event resolution is consumed once and is not reopened after refresh`() {
        val event = event(id = "event-42", memberId = "member-a")

        val loading = resolveInitialEvent("event-42", null)
        assertEquals("event-42", loading.pendingEventId)
        assertEquals(null, loading.event)

        val resolved = resolveInitialEvent(loading.pendingEventId, listOf(event))
        assertEquals(null, resolved.pendingEventId)
        assertEquals(event, resolved.event)

        val refreshed = resolveInitialEvent(resolved.pendingEventId, listOf(event.copy(status = "completed")))
        assertEquals(null, refreshed.pendingEventId)
        assertEquals(null, refreshed.event)
    }

    private fun event(id: String, memberId: String) = EventOut(
        id = id,
        member_id = memberId,
        event_type = "appointment",
        scheduled_for = "2026-09-10",
        status = "scheduled",
        title = "Cardiology review",
    )

    private fun reminder(
        eventType: String,
        memberId: String,
        questionnaireKey: String? = null,
        recordId: String? = null,
    ) = NotificationOut(
        id = "notification-$eventType",
        member_id = memberId,
        event_type = eventType,
        questionnaire_key = questionnaireKey,
        record_id = recordId,
    )
}
