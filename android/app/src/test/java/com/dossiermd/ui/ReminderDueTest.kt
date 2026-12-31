package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.AppGson
import com.dossiermd.data.EventOut
import com.google.gson.Gson
import com.google.gson.JsonObject
import java.io.File
import java.time.Instant
import java.time.LocalDate
import java.util.concurrent.atomic.AtomicLong
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** When a reminder is due and the order events are listed in, on the vectors shared with
 *  web/src/lib/reminderDue.test.ts and iOS ReminderDueTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ReminderDueTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val fixture: JsonObject by lazy {
        val file = listOf("../tests/fixtures/reminder_due_v1.json", "../../tests/fixtures/reminder_due_v1.json")
            .map(::File).first(File::exists)
        Gson().fromJson(file.readText(), JsonObject::class.java)
    }
    // The fixture leaves out what these rules never read; the model needs it.
    private val events: List<EventOut> by lazy {
        fixture.getAsJsonArray("events").map { row ->
            val json = row.asJsonObject.deepCopy().apply { addProperty("member_id", "mem-1"); addProperty("title", get("id").asString) }
            AppGson.fromJson(json, EventOut::class.java)
        }
    }
    private fun JsonObject.ids(key: String) = getAsJsonArray(key).map { it.asString }

    @Before fun setup() { api = FakeApi() }
    @After fun close() { api.stop() }

    @Test fun ordersEventsByDayClockTimeAndId() {
        val expected = fixture.ids("chronological")
        assertEquals(expected, events.sortedWith(eventChronologicalOrder).map { it.id })
        assertEquals(expected, events.reversed().sortedWith(eventChronologicalOrder).map { it.id })
    }

    @Test fun bucketsByTheDueInstant() {
        val open = events.filter { it.status == "scheduled" }.sortedWith(reminderDueOrder)
        fixture.getAsJsonArray("buckets").map { it.asJsonObject }.forEach { bucket ->
            val now = Instant.parse(bucket.get("now").asString).toEpochMilli()
            assertEquals(bucket.ids("due"), open.filter { isReminderDue(it, now) }.map { it.id })
            assertEquals(bucket.ids("upcoming"), open.filterNot { isReminderDue(it, now) }.map { it.id })
            assertEquals(0, events.count { it.status != "scheduled" && isReminderDue(it, now) })
        }
    }

    @Test fun notesAnUntimedReminderTodayAndAnUnknownZone() {
        val today = fixture.get("today").asString
        val notes = events.mapNotNull { e -> reminderTimeNote(e, today)?.let { e.id to it } }.toMap()
        assertEquals(fixture.getAsJsonObject("notes").entrySet().associate { it.key to it.value.asString }, notes)
        val adopt = fixture.getAsJsonObject("adopt_zone")
        assertEquals(adopt.get("label").asString, adoptZoneLabel(adopt.get("zone").asString))
        assertEquals(adopt.get("hint").asString, adoptZoneHint(adopt.get("zone").asString))
    }

    @Test fun tellsRemindersFromAppointments() {
        val base = events.first()
        fixture.getAsJsonArray("kinds").map { it.asJsonObject }.forEach { kind ->
            val event = base.copy(event_type = kind.get("event_type").asString,
                is_reminder = kind.get("is_reminder").asBoolean, status = kind.get("status").asString,
                scheduled_for = kind.get("scheduled_for").asString,
                recurrence_interval = kind.get("recurrence_interval").takeUnless { it.isJsonNull }?.asInt)
            assertEquals("$kind", kind.get("reminder").asBoolean, isReminderEvent(event))
            assertEquals("$kind", kind.get("listed").asBoolean, showsInReminders(event, fixture.get("today").asString))
            assertEquals("$kind", kind.get("lapses").asBoolean, reminderLapses(event))
        }
    }

    @Test fun aReminderThatIsOffIsNeverDue() {
        fixture.getAsJsonArray("off").map { it.asJsonObject }.forEach { row ->
            val event = events.first().copy(event_type = row.get("event_type").asString, is_reminder = row.get("is_reminder").asBoolean,
                status = row.get("status").asString, remind = row.get("remind").asBoolean)
            assertEquals("$row", row.get("off").asBoolean, isReminderOff(event))
            assertEquals("$row", event.remind && event.status == "scheduled", isReminderDue(event, Long.MAX_VALUE))
        }
    }

    @Test fun aReminderMovesToDueNowAtItsTimeWithoutNavigation() {
        val base = "families/$FAMILY_ID"
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/events", """[{"id":"e1","member_id":"mem-1","event_type":"measurement","title":"Evening weigh-in",
                "scheduled_for":"2026-06-22","scheduled_time":"20:00","timezone":"UTC","status":"scheduled",
                "reminder_due_at":"2026-06-22T20:00:00Z","reminder_due_on":"2026-06-22"}]""")
            .on("$base/notifications", "[]").on("$base/treatment-cycles", "[]").on("$base/usage", "{}")
            .on("$base/supplements", "[]")
        val clock = AtomicLong(Instant.parse("2026-06-22T19:59:30Z").toEpochMilli())
        compose.renderScreen(heightDp = 1600) {
            RemindersScreen(api.repository(), testSession(), todayDate = LocalDate.of(2026, 6, 22), clock = clock::get)
        }
        compose.awaitText("Upcoming and past reminders")
        compose.onNodeWithText("Upcoming and past reminders").performClick()
        compose.awaitText("Upcoming")
        assertEquals(0, compose.countOf("Due now"))
        clock.set(Instant.parse("2026-06-22T20:00:00Z").toEpochMilli())
        compose.mainClock.advanceTimeBy(31_000)
        compose.awaitText("Due now")
        assertEquals(0, compose.countOf("Upcoming"))
    }
}
