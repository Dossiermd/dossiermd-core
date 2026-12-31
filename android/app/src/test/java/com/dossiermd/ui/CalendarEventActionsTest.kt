package com.dossiermd.ui

import com.dossiermd.data.EventCreate
import com.dossiermd.data.EventOut
import com.google.gson.Gson
import org.junit.Assert.*
import org.junit.Test

class CalendarEventActionsTest {
    @Test fun privateMarkedEventCannotBeRescheduledAfterItsDocumentLinkIsCleared() {
        for (private in listOf(true, false)) {
            val decoded = Gson().fromJson("""{"id":"event-1","member_id":"person-1","event_type":"appointment","scheduled_for":"2026-10-12","status":"scheduled","title":"Visit","document_id":null,"exclude_from_processing":$private}""", EventOut::class.java)
            assertEquals(!private, canRescheduleEvent(decoded))
        }
    }

    private val event = EventOut(
        id = "event-1", member_id = "person-1", event_type = "assessment",
        scheduled_for = "2026-10-12", scheduled_time = "09:30", status = "scheduled",
        title = "Retake assessment", notes = "Bring notes", location = "Clinic",
        reminder_days_before = 3, record_id = "record-1", metric_type = "other",
        custom_metric = "Energy", questionnaire_key = "phq9", screening_key = "eye_test", recurrence_interval = 2,
        recurrence_unit = "week", recurrence_weekdays = "0,2", recurrence_until = "2027-01-01",
        recurrence_count = 5, document_id = "document-1", external_uid_hash = "opaque-uid",
        supplement_id = "regimen-1",
    )

    @Test fun rescheduleKeepsAllWritableDetailsAndLinksWithoutStartingAnotherSeries() {
        assertEquals(EventCreate(
            member_id = "person-1", event_type = "assessment", scheduled_for = "2026-12-01",
            scheduled_time = "09:30", title = "Retake assessment", notes = "Bring notes",
            location = "Clinic", reminder_days_before = 3, record_id = "record-1",
            metric_type = "other", custom_metric = "Energy", questionnaire_key = "phq9", screening_key = "eye_test",
        ), rescheduledEventCreate(event, "2026-12-01"))
        assertEquals("2026-10-12", event.scheduled_for)
        assertEquals(5, event.recurrence_count)
    }

    @Test fun anOrdinaryEventKeepsAbsentLinksAbsent() {
        val ordinary = event.copy(
            event_type = "appointment", scheduled_time = null, notes = null, location = null,
            record_id = null, metric_type = null, custom_metric = null, questionnaire_key = null, screening_key = null,
            reminder_days_before = 0,
        )
        assertEquals(EventCreate(
            member_id = "person-1", event_type = "appointment", scheduled_for = "2026-12-01",
            title = "Retake assessment", reminder_days_before = 0,
        ), rescheduledEventCreate(ordinary, "2026-12-01"))
    }

    @Test fun aRescheduledCustomReminderStaysAReminder() {
        val custom = event.copy(event_type = "other", is_reminder = true)
        assertEquals(true, rescheduledEventCreate(custom, "2026-12-01").is_reminder)
    }

    @Test fun aRescheduledOffEventStaysOff() {
        assertEquals(false, rescheduledEventCreate(event.copy(remind = false), "2026-12-01").remind)
    }

    @Test fun supplementDatesBelongToTheScheduleWhileOtherEventsCanBeRescheduled() {
        assertFalse(canRescheduleEvent(event.copy(event_type = "supplement")))
        assertFalse(canRescheduleEvent(event.copy(event_type = "medication")))
        assertTrue(canRescheduleEvent(event.copy(supplement_id = null, document_id = null)))
        assertTrue(canRescheduleEvent(event.copy(event_type = "measurement", supplement_id = null, document_id = null)))
    }

    @Test fun documentAndTreatmentLinksPreventRescheduleEvenAfterTypeEdit() {
        for (link in listOf("document_id", "treatment_cycle_id")) {
            for (type in listOf("appointment", "medication")) {
                val linked = Gson().fromJson("""{"id":"event-1","member_id":"person-1","event_type":"$type","$link":"linked-1","scheduled_for":"2026-10-12","status":"scheduled","title":"Visit"}""", EventOut::class.java)
                assertEquals("linked-1", if (link == "document_id") linked.document_id else linked.treatment_cycle_id)
                assertFalse("$link still owns the event after type $type", canRescheduleEvent(linked))
                val body = Gson().toJsonTree(rescheduledEventCreate(linked, "2026-12-01")).asJsonObject
                assertFalse(body.has("document_id"))
                assertFalse(body.has("treatment_cycle_id"))
                assertFalse(body.has("supplement_id"))
            }
        }
    }

    // Same vectors as web eventActions.test.ts ↔ iOS CalendarChronologyTests.
    @Test fun aClockTimeNamesItsZoneOnlyWhenItIsNotTheAccounts() {
        val previous = DateFormatPrefs.context
        val account = DateFormatPrefs.timeZone
        try {
            DateFormatPrefs.apply(AccountFormatPreferences("GB", null, "h24", "Europe/London"), DisplayRuntime("en-GB", "UTC"))
            fun label(time: String?, zone: String?) = eventTimeLabel(event.copy(scheduled_time = time, timezone = zone))
            assertEquals("09:00 · Tokyo time", label("09:00", "Asia/Tokyo"))
            assertEquals("09:00 · New York time", label("09:00", "America/New_York"))
            assertEquals("09:00", label("09:00", "Europe/London"))
            assertEquals("09:00", label("09:00", null))
            assertNull(label(null, "Asia/Tokyo"))
            assertNull(eventZoneNote(event.copy(scheduled_time = null, timezone = "Asia/Tokyo")))

            assertEquals("Europe/London", eventTimezone("09:00"))
            assertEquals("Asia/Tokyo", eventTimezone("09:00", event.copy(timezone = "Asia/Tokyo")))
            assertEquals("Asia/Tokyo", eventTimezone("", event.copy(timezone = "Asia/Tokyo")))
            assertNull(eventTimezone("09:30", event))
            assertEquals("Europe/London", eventTimezone("10:00", event))
            assertEquals("Europe/London", eventTimezone("09:30", event, adopt = true))
            assertEquals("Asia/Tokyo", eventTimezone("09:30", event.copy(timezone = "Asia/Tokyo"), adopt = true))
            assertNull(eventTimezone("", event, adopt = true))
            assertNull(eventTimezone(""))
            assertNull(eventTimezone(null))
        } finally {
            DateFormatPrefs.apply(AccountFormatPreferences(previous.country, previous.dateStyle, previous.timeStyle, account))
        }
    }

    @Test fun anEditSendsWhatTheFormClearedAsNull() {
        val edit = EventCreate(member_id = "person-1", event_type = "measurement", scheduled_for = "2026-10-12", title = "Weight")
        fun json(clear: Set<String>) = okio.Buffer().also { edit.toUpdateBody(clear).writeTo(it) }.readUtf8()
            .let { com.google.gson.JsonParser.parseString(it).asJsonObject }
        for (key in EVENT_FORM_CLEARS) {
            assertTrue(key, json(EVENT_FORM_CLEARS).get(key).isJsonNull)
            assertFalse(key, json(emptySet()).has(key))
        }
        // A link or zone the form does not own is left alone.
        for (key in listOf("record_id", "questionnaire_key", "timezone")) assertFalse(key, json(EVENT_FORM_CLEARS).has(key))
    }

    @Test fun rescheduleStaysInTheEventsOwnZone() {
        val clone = rescheduledEventCreate(event.copy(timezone = "Asia/Tokyo"), "2026-12-01")
        assertEquals("09:30" to "Asia/Tokyo", clone.scheduled_time to clone.timezone)
    }

    @Test fun absentAndNullTreatmentLinksStillAllowReschedule() {
        for (link in listOf("", """, "treatment_cycle_id":null""")) {
            val decoded = Gson().fromJson("""{"id":"event-1","member_id":"person-1","event_type":"appointment","scheduled_for":"2026-10-12","status":"scheduled","title":"Visit"$link}""", EventOut::class.java)
            assertNull(decoded.treatment_cycle_id)
            assertTrue(canRescheduleEvent(decoded))
        }
    }
}
