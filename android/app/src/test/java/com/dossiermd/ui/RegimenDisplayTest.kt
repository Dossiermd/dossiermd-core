package com.dossiermd.ui

import com.dossiermd.data.EventOut
import com.dossiermd.data.SupplementOut
import com.google.gson.Gson
import java.io.IOException
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

// TWIN: web/src/lib/regimenDisplay.test.ts + useRegimenEventDisplay.test.tsx / iOS RegimenDisplayTests.swift.
class RegimenDisplayTest {
    private val item = SupplementOut("m1", "self", kind = "medication", name = "Zinnia private name",
        active = false, dose = 7.5, dose_unit = "mg", exclude_from_processing = true)
    private val event = EventOut("e1", "self", supplement_id = "m1", event_type = "supplement",
        scheduled_for = "2026-09-07", status = "scheduled", title = "Medication reminder")

    @Test fun `private policy matrix and repeated calls leave DTOs unchanged`() {
        for (kind in listOf("medication", "supplement")) {
            val neutral = if (kind == "medication") "Medication reminder" else "Supplement reminder"
            val row = item.copy(kind = kind)
            val linked = event.copy(title = neutral)
            val before = Gson().toJson(listOf(row, linked))
            for ((self, unlocked, countsOnly) in listOf(
                Triple("self", true, false), Triple("other", true, false), Triple(null, true, false),
                Triple("self", false, false), Triple("self", true, true),
            )) {
                val visible = self == "self" && unlocked && !countsOnly
                assertEquals(visible, aggregateRegimenVisible(row, self, unlocked, countsOnly))
                assertEquals(RegimenEventDisplay(if (visible) "Take Zinnia private name" else neutral, visible),
                    regimenEventDisplay(linked, row, self, unlocked, countsOnly))
            }
            for (role in listOf("owner", "admin", "member", "viewer")) {
                val other = row.copy(member_id = "other")
                assertFalse(role, aggregateRegimenVisible(other, "self", true, false))
                assertEquals(RegimenEventDisplay(neutral, false),
                    regimenEventDisplay(linked.copy(member_id = "other"), other, "self", true, false))
            }
            for (candidate in listOf(null, row.copy(id = "wrong"), row.copy(member_id = "wrong"))) {
                assertEquals(RegimenEventDisplay(neutral, false),
                    regimenEventDisplay(linked, candidate, "self", true, false))
            }
            val publicRow = row.copy(exclude_from_processing = false)
            val publicEvent = linked.copy(title = "Take public item")
            assertTrue(aggregateRegimenVisible(publicRow, null, false, true))
            assertEquals(RegimenEventDisplay("Take public item", false),
                regimenEventDisplay(publicEvent, publicRow, null, true, false))
            for ((unlocked, countsOnly) in listOf(false to false, true to true)) {
                assertEquals(RegimenEventDisplay(neutral, false),
                    regimenEventDisplay(publicEvent, publicRow, "self", unlocked, countsOnly))
            }
            assertEquals(before, Gson().toJson(listOf(row, linked)))
        }
    }

    @Test fun `unlinked public appointments retain their title`() {
        assertEquals(RegimenEventDisplay("Public appointment", false), regimenEventDisplay(
            event.copy(supplement_id = null, title = "Public appointment"), item, "self", true, false))
    }

    @Test fun `privacy copy states the full scope`() {
        assertEquals("Kept private: you can see this in your own app. Reminders and widgets use a neutral title. It is excluded from the assistant, reports and sharing. People who already have access to this family record may still see it. Your own downloads and Emergency Medical Card can include it.", REGIMEN_PRIVACY_COPY)
    }

    @Test fun `read state withholds old owners during render and rejects late answers`() {
        val scope = RegimenDisplayScope(Any(), "user", "family", "self", 1L, true, false)
        val changes = listOf(scope.copy(repository = Any()), scope.copy(userId = "new-user"),
            scope.copy(familyId = "new-family"), scope.copy(selfMemberId = "new-self"),
            scope.copy(selfMemberId = null), scope.copy(generation = 2L),
            scope.copy(unlocked = false), scope.copy(countsOnly = true), scope.copy(refreshRevision = 1))
        for (next in changes) {
            val state = RegimenEventDisplayState()
            val first = state.begin(scope)
            state.settle(scope, first, Result.success(listOf(item))) { fail("Unexpected authorization rejection"); false }
            assertEquals(RegimenEventDisplay("Take Zinnia private name", true), state.display(event, scope))
            assertEquals(RegimenEventDisplay("Medication reminder", false), state.display(event, next))
            state.begin(next)
            state.settle(scope, first, Result.success(listOf(item))) { fail("Unexpected authorization rejection"); false }
            assertEquals(RegimenEventDisplay("Medication reminder", false), state.display(event, next))
            state.clear()
            state.settle(scope, first, Result.success(listOf(item))) { fail("Unexpected authorization rejection"); false }
            assertEquals(RegimenEventDisplay("Medication reminder", false), state.display(event, scope))
        }
    }

    @Test fun `read state filters associations and retry removes the previous value and error`() {
        val scope = RegimenDisplayScope(Any(), "user", "family", "self", 1L, true, false)
        val state = RegimenEventDisplayState()
        val first = state.begin(scope)
        state.settle(scope, first, Result.success(listOf(item, item.copy(id = "other", member_id = "other")))) { fail("Unexpected authorization rejection"); false }
        assertEquals(RegimenEventDisplay("Medication reminder", false),
            state.display(event.copy(supplement_id = "other", member_id = "other"), scope))
        val retry = state.begin(scope)
        assertEquals(RegimenEventDisplay("Medication reminder", false), state.display(event, scope))
        state.settle(scope, first, Result.success(listOf(item))) { fail("Unexpected authorization rejection"); false }
        assertEquals(RegimenEventDisplay("Medication reminder", false), state.display(event, scope))
        state.settle(scope, retry, Result.failure(IllegalStateException("unavailable"))) { fail("Unexpected authorization rejection"); false }
        assertTrue(state.failed(scope))
        val recovered = state.begin(scope)
        assertFalse(state.failed(scope))
        state.settle(scope, recovered, Result.success(listOf(item))) { fail("Unexpected authorization rejection"); false }
        assertTrue(state.display(event, scope).keptPrivate)
        for (hidden in listOf(scope.copy(selfMemberId = null), scope.copy(unlocked = false), scope.copy(countsOnly = true))) {
            assertFalse(hidden.canRead)
        }
    }

    @Test fun `current denials clear private rows and invoke the owning authorization boundary once`() {
        val scope = RegimenDisplayScope(Any(), "user", "family", "self", 1L, true, false)
        for (status in listOf(401, 403)) {
            val state = RegimenEventDisplayState()
            val request = state.begin(scope)
            state.settle(scope, request, Result.success(listOf(item))) { fail("Unexpected rejection"); false }
            val denial = httpError(status)
            val rejected = mutableListOf<Throwable>()
            val boundary: (Throwable) -> Boolean = {
                assertFalse(state.display(event, scope).keptPrivate)
                rejected.add(it)
            }
            state.settle(scope, request, Result.failure(denial), boundary)
            assertEquals(listOf(denial), rejected)
            assertFalse(state.failed(scope)) // The owning boundary handles denial, not local Retry.
            state.settle(scope, request, Result.failure(denial), boundary)
            state.settle(scope, request, Result.success(listOf(item)), boundary)
            assertEquals(1, rejected.size)
            assertFalse(state.display(event, scope).keptPrivate)
        }
    }

    @Test fun `retired denials cannot reject a new owner retry or scope round trip`() {
        val scope = RegimenDisplayScope(Any(), "user", "family", "self", 1L, true, false)
        for (status in listOf(401, 403)) {
            for (next in listOf(scope.copy(repository = Any()), scope.copy(userId = "new-user"),
                scope.copy(familyId = "new-family"), scope.copy(selfMemberId = "new-self"),
                scope.copy(selfMemberId = null), scope.copy(generation = 2L),
                scope.copy(unlocked = false), scope.copy(countsOnly = true), scope.copy(refreshRevision = 1), scope)) {
                val state = RegimenEventDisplayState()
                val old = state.begin(scope)
                val request = state.begin(next)
                state.settle(next, request, Result.success(listOf(item))) { fail("Unexpected rejection"); false }
                val before = state.display(event, next)
                state.settle(scope, old, Result.failure(httpError(status))) { fail("Stale denial"); false }
                assertEquals(before, state.display(event, next))
                assertFalse(state.failed(next))
                val fresh = state.begin(scope)
                state.settle(scope, fresh, Result.success(listOf(item))) { fail("Unexpected rejection"); false }
                state.settle(scope, old, Result.failure(httpError(status))) { fail("Round-trip denial"); false }
                assertTrue(state.display(event, scope).keptPrivate)
                state.clear()
                state.settle(scope, fresh, Result.failure(httpError(status))) { fail("Unmounted denial"); false }
                assertFalse(state.display(event, scope).keptPrivate)
            }
        }
    }

    @Test fun `transport and server failures preserve retry without rejecting authorization`() {
        val scope = RegimenDisplayScope(Any(), "user", "family", "self", 1L, true, false)
        for (failure in listOf(IOException("offline"), httpError(503))) {
            val state = RegimenEventDisplayState()
            val request = state.begin(scope)
            state.settle(scope, request, Result.failure(failure)) { fail("Transient failure rejected access"); false }
            assertTrue(state.failed(scope))
            assertFalse(state.display(event, scope).keptPrivate)
            val retry = state.begin(scope)
            state.settle(scope, retry, Result.success(listOf(item))) { fail("Unexpected rejection"); false }
            assertFalse(state.failed(scope))
            assertTrue(state.display(event, scope).keptPrivate)
        }
    }

    private fun httpError(status: Int) = HttpException(Response.error<Any>(status,
        """{"detail":"unavailable"}""".toResponseBody("application/json".toMediaType())))
}
