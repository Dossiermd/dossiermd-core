package com.dossiermd.ui

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

// TWIN: web src/pages/CyclePage.test.tsx ↔ ios/DossierMDTests/CycleDayConflictTests.swift;
// the copy is pinned against the server's message by tests/test_cycle_day_conflict.py.
class CycleDayConflictTest {
    private fun http(status: Int, body: String, contentType: String = "application/json"): HttpException {
        val raw = okhttp3.Response.Builder().code(status).message("x").protocol(Protocol.HTTP_1_1)
            .request(Request.Builder().url("http://localhost/").build())
            .header("Content-Type", contentType)
            .build()
        return HttpException(Response.error<Any>(body.toResponseBody(contentType.toMediaType()), raw))
    }

    private val conflict = """{"detail":{"code":"cycle_day_conflict","message":"x"}}"""

    @Test fun only_dossiermds_own_cycle_day_conflict_is_one() {
        assertTrue(isCycleDayConflict(http(409, conflict)))
        assertFalse(isCycleDayConflict(http(409, conflict, "text/html")))
        assertFalse(isCycleDayConflict(http(422, conflict)))
        assertFalse(isCycleDayConflict(http(409, """{"detail":"idempotency key reused"}""")))
        assertFalse(isCycleDayConflict(IllegalStateException("offline")))
    }

    @Test fun a_day_with_an_unreadable_private_entry_is_not_a_change_elsewhere() {
        val locked = http(409, """{"detail":{"code":"cycle_day_private","message":"x"}}""")
        assertTrue(isCycleDayPrivate(locked))
        assertFalse(isCycleDayConflict(locked))
        assertFalse(isCycleDayPrivate(http(409, conflict)))
    }

    @Test fun a_damaged_day_is_its_own_refusal_and_never_looks_like_an_empty_save() {
        val damaged = http(409, """{"detail":{"code":"cycle_day_unreadable","message":"x"}}""")
        assertTrue(isCycleDayUnreadable(damaged))
        assertFalse(isCycleDayConflict(damaged))
        assertFalse(isCycleDayPrivate(damaged))
        val day = com.dossiermd.data.CycleLogOut("c1", "m1", "2026-09-07", updated_at = "r1", unreadable = "damaged")
        assertFalse(isSentCycleDay(day, com.dossiermd.data.CycleLogCreate("m1", "2026-09-07")))
        assertFalse(showsSameCycleDay(day, null, emptySet(), null, "", "", null, null, null, false))
        assertEquals("The entry saved for this day is damaged and can't be opened.", unreadableNote(day))
        assertEquals(JournalUnreadableCopy.LOCKED, unreadableNote(day.copy(unreadable = "a later server's word")))
    }

    @Test fun the_copy_is_byte_identical() {
        assertEquals("What it says can't be shown. Deleting it removes it for good.", CYCLE_DAMAGED_DELETE)
        assertEquals("This day changed on another device. Review it before saving.", CYCLE_DAY_CONFLICT)
        assertEquals("This day changed on another device. Review it before deleting.", CYCLE_DAY_DELETE_CONFLICT)
        assertEquals("An unfinished cycle day is open above. Finish it first, or open another day.", CYCLE_DAY_ENTRY_OPEN)
        assertEquals("Your last save of this day hasn't sent yet.", CYCLE_DAY_SENDING)
        assertEquals("Your last save of this day is being sent. Try again in a moment.", CYCLE_DAY_BEING_SENT)
        assertEquals("Edit unsent save", CYCLE_DAY_EDIT_UNSENT)
        assertEquals("This day is already saved. If you update it, this is replaced:", CYCLE_DAY_REPLACES)
    }

    /** TWIN: iOS testASavedDayListsEveryFieldASaveReplaces. */
    @Test fun a_saved_day_lists_every_field_a_save_replaces() {
        val day = com.dossiermd.data.CycleLogOut("c1", "m1", "2026-09-07", "heavy", listOf("cramps", "bloating"), "tired",
            "Saved note", 36.5, "negative", "eggwhite", "none", false, "r1")
        assertEquals(
            listOf("Flow: Heavy", "Symptoms: cramps, bloating", "Mood: tired", "Basal temp: 36.5°C",
                "Ovulation (LH) test: Negative", "Cervical mucus: Egg-white", "Sex: None", "Notes: Saved note"),
            savedDayLines(day),
        )
        assertEquals(listOf("No details"), savedDayLines(com.dossiermd.data.CycleLogOut("c1", "m1", "2026-09-07", notes = " ")))
    }

    /** TWIN: iOS testAChangeToAnUnsentSaveNamesTheRevisionItWasMadeAgainst. */
    @Test fun a_change_to_an_unsent_save_names_the_revision_it_was_made_against() {
        val body = com.dossiermd.data.CycleLogCreate("m1", "2026-09-07", "light", listOf("cramps", "bloating"),
            notes = "tired ", bbt = 36.5, expected_updated_at = "r1")
        val unsent = UnsentCycleDay("k1", body)
        val entry = com.dossiermd.data.offline.OfflineQueue.PendingWrite("k1", "cycle_log", "f1", "cycle-logs", "{}", 1)
        val before = com.dossiermd.data.CycleLogOut("c1", "m1", "2026-09-07", "heavy", updated_at = "r1", exclude_from_processing = false)
        val landed = com.dossiermd.data.CycleLogOut("c1", "m1", "2026-09-07", "light", listOf("bloating", "cramps"),
            null, "tired", 36.5, null, null, null, true, "r2")
        // Waiting: it takes its place, and a day saved elsewhere since is refused for review.
        assertEquals(UnsentDayChange("k1", "r1"), unsentDayChange(unsent, listOf(entry), before))
        assertEquals(UnsentDayChange("k1", "r1"), unsentDayChange(unsent, listOf(entry), landed.copy(notes = "other")))
        assertEquals(UnsentDayChange("k1", "r1"), unsentDayChange(unsent, listOf(entry), null))
        // It arrived and only its answer was lost: the change replaces the day it created.
        assertEquals(UnsentDayChange("k1", "r2"), unsentDayChange(unsent, listOf(entry), landed))
        // Refused: saved for review against the revision it named.
        assertEquals(UnsentDayChange(null, "r1"), unsentDayChange(unsent, listOf(entry.copy(failureStatus = 409)), before))
        // Sent, and the day not read since.
        assertEquals(null, unsentDayChange(unsent, listOf(entry.copy(confirmedId = "c1")), before))
        val sent = listOf(entry.copy(confirmedId = "c1"))
        assertEquals(null, unsentDayChange(UnsentCycleDay("k1", body.copy(expected_updated_at = null)), sent, null, read = false))
        assertEquals(UnsentDayChange(null, null), unsentDayChange(UnsentCycleDay("k1", body.copy(expected_updated_at = null)), sent, null))
        // Sent, and read back as sent.
        assertEquals(UnsentDayChange(null, "r2", landed = true), unsentDayChange(unsent, emptyList(), landed))
        // Changed elsewhere: never the newer revision, so DossierMD refuses it for review.
        assertEquals(UnsentDayChange(null, "r1"), unsentDayChange(unsent, emptyList(), landed.copy(notes = "other")))
        // Not read, or answered from an offline copy without that day: nothing is known yet.
        assertEquals(null, unsentDayChange(unsent, sent, null, read = false))
        // Sent, then the day was cleared elsewhere: never waits for a read that can't come.
        assertEquals(UnsentDayChange(null, "r1"), unsentDayChange(unsent, sent, null))
        // Discarded: it was never saved, so the change is made against the same day.
        assertEquals(UnsentDayChange(null, "r1"), unsentDayChange(unsent, emptyList(), before))
        // A privacy the person chose is part of the day.
        assertEquals(UnsentDayChange(null, "r1"),
            unsentDayChange(UnsentCycleDay("k1", body.copy(exclude_from_processing = false)), emptyList(), landed))
    }

    /** An edited editor takes a landed revision only when it shows that day, allowing for what a
     *  save normalises (trimmed notes, how a temperature was typed). TWIN: iOS `showsSameDay`. */
    @Test fun an_edited_editor_shows_the_saved_day_only_when_its_fields_match() {
        val day = com.dossiermd.data.CycleLogOut(
            "c1", "m1", "2026-09-07", "light", listOf("cramps"), null, "tired", 36.5,
            null, null, null, false, "r2",
        )
        fun shows(notes: String = "tired ", bbt: String = "36,50", private: Boolean = false, symptoms: Set<String> = setOf("cramps")) =
            showsSameCycleDay(day, "light", symptoms, null, notes, bbt, null, null, null, private)
        assertTrue(shows())
        assertFalse(shows(notes = "tired, later"))
        assertFalse(shows(bbt = "36.7"))
        assertFalse(shows(bbt = "36.48"))
        assertFalse(shows(bbt = ""))
        assertFalse(shows(private = true))
        assertFalse(shows(symptoms = emptySet()))
    }
}
