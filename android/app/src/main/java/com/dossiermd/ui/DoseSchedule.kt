package com.dossiermd.ui

import com.dossiermd.data.AdherenceAvailabilityOut
import com.dossiermd.data.DoseScheduleDto
import com.dossiermd.data.DoseSlotDto
import com.dossiermd.data.SupplementOut
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.ZoneOffset

/**
 * Dose schedules — the Tier-0 "when do I take this" model behind supplements & medications.
 *
 * FIVE-WAY TWIN: `app/services/dose_schedule.py` ↔ `web/src/lib/doseSchedule.ts` (the offline
 * viewer imports that one) ↔ this file ↔ `ios/DossierMD/UI/DoseSchedule.swift`. The fixture
 * table is pinned identically by `tests/test_dose_schedule.py`, `doseSchedule.test.ts`,
 * `TwinLogicTest.kt` and `DossierMDTests/TwinLogicTests.swift` — change them together. The
 * editor operations (setPattern … normalizeForSave) are ported 1:1 from the web twin.
 *
 * Works on the wire type [DoseScheduleDto] directly (no separate domain model). Pure: dates are
 * ISO days turned into epoch days, so nothing here depends on the device timezone, and every
 * modulo is `Math.floorMod` — Kotlin's `%` keeps the dividend's sign, which would flip the phase
 * of a day before the anchor.
 */

/** A slot label: display text, editor group ("routine" | "meals") and the clock time an editor
 *  applies when the label is picked. */
data class SlotLabelOption(val value: String, val label: String, val group: String, val defaultTime: String)

val SLOT_LABELS: List<SlotLabelOption> = listOf(
    SlotLabelOption("wake", "On waking", "routine", "07:00"),
    SlotLabelOption("morning", "In the morning", "routine", "08:00"),
    SlotLabelOption("before_breakfast", "Before breakfast", "meals", "07:30"),
    SlotLabelOption("with_breakfast", "With breakfast", "meals", "08:00"),
    SlotLabelOption("after_breakfast", "After breakfast", "meals", "08:30"),
    SlotLabelOption("noon", "At noon", "routine", "12:00"),
    SlotLabelOption("before_lunch", "Before lunch", "meals", "12:00"),
    SlotLabelOption("with_lunch", "With lunch", "meals", "12:30"),
    SlotLabelOption("after_lunch", "After lunch", "meals", "13:00"),
    SlotLabelOption("afternoon", "In the afternoon", "routine", "15:00"),
    SlotLabelOption("evening", "In the evening", "routine", "18:00"),
    SlotLabelOption("before_dinner", "Before dinner", "meals", "18:00"),
    SlotLabelOption("with_dinner", "With dinner", "meals", "18:30"),
    SlotLabelOption("after_dinner", "After dinner", "meals", "19:00"),
    SlotLabelOption("night", "At night", "routine", "21:00"),
    SlotLabelOption("bedtime", "At bedtime", "routine", "22:00"),
)

/** At most this many dose times a day. */
const val MAX_SLOTS = 12

/** A cycle stores one reminder event per on-day per timed slot; the server caps the product. */
const val CYCLE_REMINDER_CAP = 400

data class PatternOption(val value: String, val label: String)

val PATTERN_OPTIONS: List<PatternOption> = listOf(
    PatternOption("daily", "Every day"),
    PatternOption("weekdays", "Specific days"),
    PatternOption("interval", "Every few days"),
    PatternOption("monthly", "Monthly"),
    PatternOption("cycle", "On/off cycle"),
    PatternOption("as_needed", "As needed"),
)

/** The editor's quick picks — the same six on every client. */
data class SchedulePreset(val key: String, val label: String, val slots: List<DoseSlotDto>)

val SCHEDULE_PRESETS: List<SchedulePreset> = listOf(
    SchedulePreset("once", "Once a day", listOf(DoseSlotDto("08:00"))),
    SchedulePreset("twice", "Twice a day", listOf(DoseSlotDto("08:00"), DoseSlotDto("20:00"))),
    SchedulePreset(
        "thrice",
        "3 times a day",
        listOf(DoseSlotDto("08:00"), DoseSlotDto("14:00"), DoseSlotDto("20:00")),
    ),
    SchedulePreset(
        "four",
        "4 times a day",
        listOf(DoseSlotDto("08:00"), DoseSlotDto("12:00"), DoseSlotDto("16:00"), DoseSlotDto("20:00")),
    ),
    SchedulePreset(
        "meals",
        "With meals",
        listOf(
            DoseSlotDto("08:00", "with_breakfast"),
            DoseSlotDto("12:30", "with_lunch"),
            DoseSlotDto("18:30", "with_dinner"),
        ),
    ),
    SchedulePreset("bedtime", "At bedtime", listOf(DoseSlotDto("22:00", "bedtime"))),
)

private val WEEKDAY_SHORT = listOf("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
private val ALL_WEEK = listOf(0, 1, 2, 3, 4, 5, 6)
private val LEGACY_SLOTS = mapOf("daily" to 1, "twice_daily" to 2, "thrice_daily" to 3)

private fun parseDay(iso: String?): LocalDate? =
    iso?.let { runCatching { LocalDate.parse(it.take(10)) }.getOrNull() }

/** 0 = Monday … 6 = Sunday. */
private fun weekdayOf(d: LocalDate): Int = d.dayOfWeek.value - 1

private fun mondayOf(d: LocalDate): Long = d.toEpochDay() - weekdayOf(d)

private fun monthIndex(d: LocalDate): Long = d.year * 12L + d.monthValue

private fun minutesOf(hhmm: String): Int {
    val parts = hhmm.split(":")
    return (parts.getOrNull(0)?.toIntOrNull() ?: 0) * 60 + (parts.getOrNull(1)?.toIntOrNull() ?: 0)
}

private fun hhmm(minutes: Int): String =
    "${(minutes / 60).toString().padStart(2, '0')}:${(minutes % 60).toString().padStart(2, '0')}"

/** Timed slots ascending, then untimed ones in their given order — the server's normalisation. */
private fun sortedSlots(slots: List<DoseSlotDto>): List<DoseSlotDto> =
    slots.filter { it.time != null }.sortedBy { it.time } + slots.filter { it.time == null }

private fun slotDefaultTime(label: String): String? = SLOT_LABELS.firstOrNull { it.value == label }?.defaultTime

/** Whether [dayIso] is a dose day under [s]. */
fun isDoseDay(s: DoseScheduleDto, dayIso: String): Boolean {
    val date = parseDay(dayIso) ?: return false
    val anchor = parseDay(s.anchor_date) ?: date
    val day = date.toEpochDay()
    val a = anchor.toEpochDay()
    // `every` is >= 1 from the server and the editors; the floor only keeps a malformed cached
    // value from dividing by zero.
    val every = maxOf(1, s.every).toLong()
    return when (s.pattern) {
        "as_needed" -> false
        "daily" -> true
        "weekdays" -> weekdayOf(date) in s.weekdays &&
            Math.floorMod((mondayOf(date) - mondayOf(anchor)) / 7, every) == 0L
        "interval" -> Math.floorMod(day - a, every) == 0L
        "monthly" -> date.dayOfMonth == s.month_day &&
            Math.floorMod(monthIndex(date) - monthIndex(anchor), every) == 0L
        "cycle" -> {
            val on = (s.cycle_on ?: 1).toLong()
            Math.floorMod(day - a, on + (s.cycle_off ?: 0)) < on
        }
        else -> false
    }
}

/** Doses expected on [dayIso]: null for as-needed (nothing to be adherent to), else the slot
 *  count on a dose day and 0 otherwise. Active spans / course bounds are the caller's concern. */
fun expectedDoses(s: DoseScheduleDto, dayIso: String): Int? {
    if (s.pattern == "as_needed") return null
    return if (isDoseDay(s, dayIso)) s.slots.size else 0
}

/** A dose slot's clock time as the server accepts it: "HH:MM" 24h, ASCII digits only. */
private val CLOCK_TIME = Regex("^([01][0-9]|2[0-3]):[0-5][0-9]$")

/** The schedule a pre-schedule row means (`frequency` + its reminder clock-times). Used for
 *  rows, archives and snapshots written before the schedule existed. The old API stored reminder
 *  times unvalidated, so one that can't be a slot's ("9:00") is skipped — exactly like the
 *  server's `legacy_schedule` (`is_clock_time`). */
fun legacySchedule(frequency: String, anchorDate: String, reminderTimes: List<String>? = null): DoseScheduleDto {
    val anchor = anchorDate.take(10)
    val uniq = (reminderTimes ?: emptyList()).filter { CLOCK_TIME.matches(it) }.distinct()
    val base = LEGACY_SLOTS[frequency] ?: (if (frequency == "weekly") 1 else null)
        ?: return DoseScheduleDto(pattern = "as_needed", anchor_date = anchor)
    val n = maxOf(base, uniq.size)
    val slots = sortedSlots((0 until n).map { DoseSlotDto(time = uniq.getOrNull(it)) })
    val remind = uniq.isNotEmpty()
    if (frequency == "weekly") {
        return DoseScheduleDto(
            pattern = "weekdays",
            weekdays = listOf(parseDay(anchor)?.let(::weekdayOf) ?: 0),
            every = 1,
            anchor_date = anchor,
            slots = slots,
            remind = remind,
        )
    }
    return DoseScheduleDto(pattern = "daily", anchor_date = anchor, slots = slots, remind = remind)
}

/** The coarse legacy `frequency` a schedule still reads as (for old clients and the public API). */
fun derivedFrequency(s: DoseScheduleDto): String {
    val n = s.slots.size
    if (s.pattern == "as_needed") return "as_needed"
    val days = s.weekdays.distinct().sorted()
    val everyDay = s.pattern == "daily" || (s.pattern == "weekdays" && s.every == 1 && days == ALL_WEEK)
    if (everyDay && n in 1..3) return listOf("daily", "twice_daily", "thrice_daily")[n - 1]
    if (s.pattern == "weekdays" && s.every == 1 && days.size == 1 && n == 1) return "weekly"
    return "custom"
}

private fun joinAnd(items: List<String>): String =
    if (items.size <= 1) items.joinToString("") else items.dropLast(1).joinToString(", ") + " and " + items.last()

private fun cadence(s: DoseScheduleDto): String = when (s.pattern) {
    "weekdays" -> {
        val days = s.weekdays.distinct().sorted().filter { it in 0..6 }
        val names = days.joinToString(", ") { WEEKDAY_SHORT[it] }
        when {
            s.every != 1 -> "Every ${s.every} weeks on $names"
            days == ALL_WEEK -> "Every day"
            days == listOf(0, 1, 2, 3, 4) -> "Weekdays"
            days == listOf(5, 6) -> "Weekends"
            else -> names
        }
    }
    "interval" -> if (s.every == 2) "Every other day" else "Every ${s.every} days"
    "monthly" -> if (s.every == 1) "Monthly on day ${s.month_day}" else "Every ${s.every} months on day ${s.month_day}"
    "cycle" -> "${s.cycle_on} days on, ${s.cycle_off} off"
    else -> "Every day"
}

/** One plain-language line, e.g. "Mon, Wed, Fri · 08:00". Clock times go through
 *  [fmtTime] — callers pass the account's clock formatter; the twin tests pass identity. */
fun describeSchedule(s: DoseScheduleDto, fmtTime: (String) -> String = { it }): String {
    if (s.pattern == "as_needed") return "As needed"
    val items = s.slots.mapNotNull { slot ->
        val time = slot.time
        val label = slot.label
        if (label != null) {
            val text = slotLabelText(label).replaceFirstChar { it.lowercaseChar() }
            if (time != null) "$text (${fmtTime(time)})" else text
        } else {
            time?.let(fmtTime)
        }
    }
    val n = s.slots.size
    val count = when (n) {
        1 -> "once a day"
        2 -> "twice a day"
        else -> "$n times a day"
    }
    var out = cadence(s)
    if (n > 1 || items.isEmpty()) out += " · $count"
    if (items.isNotEmpty()) out += " · ${joinAnd(items)}"
    return out
}

/** Clock times from [start] stepping [everyHours] while <= [end] (same day, no wrap), at most
 *  [MAX_SLOTS] — the editor's "Every N hours" helper. */
fun evenlySpacedTimes(start: String, everyHours: Int, end: String): List<String> {
    val step = maxOf(1, everyHours) * 60
    val out = mutableListOf<String>()
    var t = minutesOf(start)
    val stop = minutesOf(end)
    while (t <= stop && t < 24 * 60 && out.size < MAX_SLOTS) {
        out.add(hhmm(t))
        t += step
    }
    return out
}

/** The item's schedule: the server's, else the legacy derivation (a response from an older
 *  server, or a cached snapshot written before the field existed). A missing anchor falls back
 *  to the start date, else [todayIso] (the server's with_anchor). Always read it through here. */
fun scheduleOf(supp: SupplementOut, todayIso: String): DoseScheduleDto {
    val anchor = supp.started_on ?: todayIso
    val stored = supp.schedule
        ?: return legacySchedule(supp.frequency, anchor, supp.reminder_times.orEmpty())
    return if (stored.anchor_date != null) stored else stored.copy(anchor_date = anchor)
}

/** [now]'s calendar date ("YYYY-MM-DD") in the IANA zone [tz]. A zone this device doesn't know
 *  reads as UTC, like the server's `local_today` — a stored zone must never break a screen. */
fun todayIn(tz: String, now: Instant = Instant.now()): String {
    val zone = runCatching { ZoneId.of(tz) }.getOrNull() ?: ZoneOffset.UTC
    return now.atZone(zone).toLocalDate().toString()
}

/** Whether today is a dose day, on the schedule's OWN day: a zoned schedule is read
 *  on [todayIn] its zone — the day its reminders fire on — and only a zoneless (legacy) one on
 *  [todayIso], the device's day. Never the server's `due_today`: that was the server process's
 *  date, and an offline snapshot's is the day it was cached. Twins: web `isDueToday`, iOS
 *  `isDueToday`. */
fun isDueToday(supp: SupplementOut, todayIso: String, now: Instant = Instant.now()): Boolean {
    val day = supp.schedule?.tz?.takeIf { it.isNotEmpty() }?.let { todayIn(it, now) } ?: todayIso
    return isDoseDay(scheduleOf(supp, day), day)
}

/** The zone a schedule's clock times are in: its own stored `tz` — an edit keeps it,
 *  because the item may be someone else's, in their zone — else [own], the editor's (a new
 *  schedule, or a legacy one saved before zones). What the dialogs pass to [normalizeForSave].
 *  Twins: web AddSupplementDialog `regimenBody`, iOS `scheduleZone`. */
fun scheduleZone(s: DoseScheduleDto, own: String): String = s.tz ?: own

/** The editor's line under "Remind me at these times", naming the zone the times will use: the
 *  viewer's [own] ("Uses your time zone: X") or another one ("Times are in X"). Twins: web
 *  DoseScheduleEditor, iOS `scheduleZoneLine`. */
fun scheduleZoneLine(s: DoseScheduleDto, own: String): String {
    val zone = scheduleZone(s, own)
    return if (zone == own) "Uses your time zone: $zone" else "Times are in $zone"
}

/** A fresh editor value: every day, one 08:00 dose, no reminders. */
fun defaultSchedule(tz: String?): DoseScheduleDto =
    DoseScheduleDto(pattern = "daily", slots = listOf(DoseSlotDto("08:00")), remind = false, tz = tz)

/** A slot label's display text ("With breakfast"); an unknown value is shown as given. */
fun slotLabelText(label: String): String = SLOT_LABELS.firstOrNull { it.value == label }?.label ?: label

// --- editor operations (pure; the web twin's rules, 1:1) ------------------------------------

/** Switch the "How often" pattern, seeding the new pattern's inputs from [todayIso] and
 *  resetting the fields that no longer apply. */
fun setPattern(s: DoseScheduleDto, pattern: String, todayIso: String): DoseScheduleDto {
    val today = todayIso.take(10)
    val reset = s.copy(
        pattern = pattern,
        every = 1,
        weekdays = emptyList(),
        month_day = null,
        cycle_on = null,
        cycle_off = null,
    )
    val next = when (pattern) {
        "weekdays" -> reset.copy(weekdays = listOf(parseDay(today)?.let(::weekdayOf) ?: 0))
        "interval" -> reset.copy(every = 2, anchor_date = today)
        "monthly" -> reset.copy(month_day = minOf(parseDay(today)?.dayOfMonth ?: 1, 28), anchor_date = today)
        "cycle" -> reset.copy(cycle_on = 21, cycle_off = 7, anchor_date = today)
        "as_needed" -> reset.copy(slots = emptyList(), remind = false)
        else -> reset
    }
    if (pattern != "as_needed" && next.slots.isEmpty()) return next.copy(slots = listOf(DoseSlotDto("08:00")))
    return next
}

/** Replace the times with a quick pick's; `remind` is left as it was. */
fun applyPreset(s: DoseScheduleDto, key: String): DoseScheduleDto {
    val preset = SCHEDULE_PRESETS.firstOrNull { it.key == key } ?: return s
    return s.copy(slots = preset.slots.toList())
}

/** Add a dose time: 08:00 when nothing is timed yet, else the first free whole hour after the
 *  latest time (wrapping past 23:00 to 00:00). No-op at [MAX_SLOTS]. */
fun addSlot(s: DoseScheduleDto): DoseScheduleDto {
    if (s.slots.size >= MAX_SLOTS) return s
    val used = s.slots.mapNotNull { it.time }.toSet()
    val time = if (used.isEmpty()) {
        "08:00"
    } else {
        val latestHour = used.maxOf { minutesOf(it) } / 60
        (1..24).map { hhmm(((latestHour + it) % 24) * 60) }.firstOrNull { it !in used } ?: "08:00"
    }
    return s.copy(slots = s.slots + DoseSlotDto(time, null))
}

/** Remove a dose time — never the last one of a scheduled pattern. */
fun removeSlot(s: DoseScheduleDto, index: Int): DoseScheduleDto {
    if (index !in s.slots.indices) return s
    if (s.pattern != "as_needed" && s.slots.size <= 1) return s
    return s.copy(slots = s.slots.filterIndexed { i, _ -> i != index })
}

/** Set one slot's clock time; null or an emptied time field ("") means "any time". The label
 *  stays: a labelled slot typed to another time is a transient [timingConflicts] entry the
 *  editor asks about ("Use time only" / "Keep label time") — never silently cleared. */
fun setSlotTime(s: DoseScheduleDto, index: Int, time: String?): DoseScheduleDto {
    if (index !in s.slots.indices) return s
    val t = time?.takeIf { it.isNotEmpty() }
    return s.copy(slots = s.slots.mapIndexed { i, slot -> if (i == index) slot.copy(time = t) else slot })
}

/** Set one slot's label. Choosing a label always gives the slot that label's default time;
 * clearing it (null) keeps the time. */
fun setSlotLabel(s: DoseScheduleDto, index: Int, label: String?): DoseScheduleDto {
    if (index !in s.slots.indices) return s
    val slot = s.slots[index]
    val next = if (label == null) slot.copy(label = null)
    else slot.copy(label = label, time = slotDefaultTime(label) ?: slot.time)
    return s.copy(slots = s.slots.mapIndexed { i, old -> if (i == index) next else old })
}

// --- timing reconciliation ----------------------------------
// TWIN: app/services/dose_schedule.py `timing_conflicts`/`timing_warning`,
// web/src/lib/doseSchedule.ts, iOS UI/DoseSchedule.swift. TIMING_VECTORS are byte-identical in
// TwinLogicTest.kt ↔ doseSchedule.test.ts ↔ tests/test_dose_schedule.py ↔ TwinLogicTests.swift.

/** A labelled slot whose time is not its label's default ("At night" at 08:00). */
data class TimingConflict(val slot_index: Int, val label: String, val time: String, val default_time: String)

/** The server's typed 422 `schedule_label_time_conflict` detail — only these six fields. */
data class ScheduleTimingRefusal(
    val code: String,
    val message: String,
    val slot_index: Int,
    val label: String,
    val time: String,
    val default_time: String,
)

const val TIMING_USE_TIME_ONLY = "Use time only"
const val TIMING_KEEP_LABEL_TIME = "Keep label time"
/** "Use 21:00" — keep the label, move to its own time. */
fun timingUseDefaultChoice(defaultTime: String): String = "Use $defaultTime"
/** "Keep 08:00 without a label" — keep the time, drop the label. */
fun timingKeepTimeChoice(time: String): String = "Keep $time without a label"

/** Derived, never stored. An untimed labelled slot is not a conflict. */
fun timingConflicts(s: DoseScheduleDto): List<TimingConflict> =
    s.slots.mapIndexedNotNull { i, slot ->
        val label = slot.label ?: return@mapIndexedNotNull null
        val time = slot.time ?: return@mapIndexedNotNull null
        val default = slotDefaultTime(label) ?: return@mapIndexedNotNull null
        if (time == default) null else TimingConflict(i, label, time, default)
    }

/** "Check timing: ‘At night’ is saved with 08:00." */
fun timingWarning(label: String, time: String): String =
    "Check timing: ‘${slotLabelText(label)}’ is saved with $time."

/** The polite announcement after a label is chosen: "Time set to 21:00 for ‘At night’." */
fun labelTimeAnnouncement(label: String): String =
    "Time set to ${slotDefaultTime(label) ?: ""} for ‘${slotLabelText(label)}’."

/** Keep [time] and drop the slot's label ("Use time only" / "Keep 08:00 without a label"). */
fun timingUseTimeOnly(s: DoseScheduleDto, index: Int, time: String): DoseScheduleDto {
    if (index !in s.slots.indices) return s
    return s.copy(slots = s.slots.mapIndexed { i, old -> if (i == index) DoseSlotDto(time = time, label = null) else old })
}

/** Keep [label] at its own default time ("Keep label time" / "Use 21:00"). */
fun timingUseLabelTime(s: DoseScheduleDto, index: Int, label: String): DoseScheduleDto {
    if (index !in s.slots.indices) return s
    val time = slotDefaultTime(label) ?: return s
    return s.copy(slots = s.slots.mapIndexed { i, old -> if (i == index) DoseSlotDto(time = time, label = label) else old })
}

/** A refusal still pending against this draft: only while it maps to one of its slots. Once the
 *  person edits that slot's time, re-sorts, removes slots or picks As needed, the local
 *  [scheduleProblem] governs Save again — a stale refusal must never lock the form.
 *  TWIN: web `pendingRefusal` (AddSupplementDialog.tsx), iOS `pendingRefusal`. */
fun pendingRefusal(refusal: ScheduleTimingRefusal?, s: DoseScheduleDto): ScheduleTimingRefusal? =
    refusal?.takeIf { refusalSlotIndex(s.slots, it.slot_index, it.time) != null }

/** The draft row a refusal names. The server's `slot_index` counts its normalised order (timed
 *  ascending, untimed after), so map it back to this draft — and only when that slot's time is
 *  the refused one; otherwise null (never an arbitrary slot). */
fun refusalSlotIndex(slots: List<DoseSlotDto>, slotIndex: Int, time: String): Int? {
    val timed = slots.withIndex().filter { it.value.time != null }.sortedBy { it.value.time }
    val order = timed + slots.withIndex().filter { it.value.time == null }
    val hit = order.getOrNull(slotIndex) ?: return null
    return if (hit.value.time == time) hit.index else null
}

/** Add or remove one weekday (0 = Mon … 6 = Sun), keeping the list sorted and unique. An empty
 *  list is allowed while editing — [scheduleProblem] reports it. */
fun toggleWeekday(s: DoseScheduleDto, day: Int): DoseScheduleDto {
    if (day !in 0..6) return s
    val days = if (day in s.weekdays) s.weekdays.filter { it != day } else s.weekdays + day
    return s.copy(weekdays = days.distinct().sorted())
}

/** The first whole hour from [fromHour] (wrapping past 23:00 to 00:00) that no slot uses. */
private fun nextFreeHour(fromHour: Int, used: Set<String>): String? =
    (0 until 24).map { hhmm(Math.floorMod(fromHour + it, 24) * 60) }.firstOrNull { it !in used }

/** Move the clock times to zone [tz], the times themselves unchanged (18:00 stays 18:00): what
 *  "Use Zurich time" does after a move. Only ever on the person's own tap. */
fun setZone(s: DoseScheduleDto, tz: String): DoseScheduleDto = s.copy(tz = tz)

/** Turn reminders on or off. On fills every untimed slot — with its label's default time, else
 *  the next free whole hour from 08:00 — so there is something to remind at. A label default
 *  is never shifted: two doses at one label's time stay visible as the duplicate error,
 *  never a silent substitute time that would contradict the label. */
fun setRemind(s: DoseScheduleDto, on: Boolean): DoseScheduleDto {
    if (!on) return s.copy(remind = false)
    val used = s.slots.mapNotNull { it.time }.toMutableSet()
    val slots = s.slots.map { slot ->
        if (slot.time != null) {
            slot
        } else {
            val time = slot.label?.let(::slotDefaultTime) ?: nextFreeHour(8, used) ?: "08:00"
            used.add(time)
            slot.copy(time = time)
        }
    }
    return s.copy(slots = slots, remind = true)
}

/** The first thing wrong with an editor value, in words the editor shows; null when it saves. */
fun scheduleProblem(s: DoseScheduleDto): String? {
    if (s.pattern == "as_needed") return null
    val times = s.slots.mapNotNull { it.time }
    val on = s.cycle_on ?: 0
    val off = s.cycle_off ?: 0
    return when {
        s.pattern == "weekdays" && s.weekdays.isEmpty() -> "Pick at least one day."
        times.size != times.toSet().size -> "Each time can only be used once."
        s.remind && s.slots.any { it.time == null } -> "Add a time to every dose to get reminders."
        s.pattern == "interval" && s.every !in 2..366 -> "Repeat every 2 to 366 days."
        s.pattern == "weekdays" && s.every !in 1..52 -> "Repeat every 1 to 52 weeks."
        s.pattern == "monthly" && (s.month_day ?: 0) !in 1..28 -> "Pick a day from 1 to 28."
        s.pattern == "monthly" && s.every !in 1..12 -> "Repeat every 1 to 12 months."
        s.pattern == "cycle" && (on !in 1..90 || off !in 1..90) -> "Use 1 to 90 days on and off."
        s.pattern == "cycle" && s.remind && on * times.size > CYCLE_REMINDER_CAP ->
            "Too many reminders for this cycle — use fewer times or turn reminders off."
        s.slots.isEmpty() -> "Add at least one time."
        // Last, so a duplicate time (and every structural problem) is reported first.
        else -> timingConflicts(s).firstOrNull()?.let { timingWarning(it.label, it.time) }
    }
}

/** The editor value as it is sent: timed slots ascending then untimed, weekdays sorted and
 *  unique, fields irrelevant to the pattern reset, no reminders for as-needed, and [tz] set. */
fun normalizeForSave(s: DoseScheduleDto, tz: String?): DoseScheduleDto {
    val p = s.pattern
    return s.copy(
        every = if (p == "weekdays" || p == "interval" || p == "monthly") s.every else 1,
        weekdays = if (p == "weekdays") s.weekdays.distinct().sorted() else emptyList(),
        month_day = if (p == "monthly") s.month_day else null,
        cycle_on = if (p == "cycle") s.cycle_on else null,
        cycle_off = if (p == "cycle") s.cycle_off else null,
        slots = if (p == "as_needed") emptyList() else sortedSlots(s.slots),
        remind = if (p == "as_needed") false else s.remind,
        tz = tz,
    )
}


// --- schedule-aware history availability -----------------
// TWIN: app/services/dose_schedule.py `adherence_availability`/`history_window`,
// web/src/lib/doseSchedule.ts, iOS UI/DoseSchedule.swift. AVAILABILITY_VECTORS are byte-identical
// in TwinLogicTest.kt ↔ doseSchedule.test.ts ↔ tests/test_dose_schedule.py ↔ TwinLogicTests.swift.

/** The adherence floors (= the server's `_MIN_ACTIVE_DAYS`/`_MIN_EXPECTED_DOSES`), the live
 *  30-day window and the projection bound. */
const val AVAILABILITY_MIN_ACTIVE_DAYS = 3
const val AVAILABILITY_MIN_EXPECTED_DOSES = 3
const val AVAILABILITY_WINDOW_DAYS = 30
const val AVAILABILITY_HORIZON_DAYS = 400

/** Active calendar days and expected doses in a history window. */
data class HistoryWindow(val days: Int, val expected: Int)

/** Active days and expected doses inside `[windowStart, windowEnd]`, bounded inclusively by the
 *  regimen's own start and end; zero when they don't meet or the start is unknown. */
fun historyWindow(s: DoseScheduleDto, startedOn: String?, endedOn: String?, windowStart: String?, windowEnd: String): HistoryWindow {
    val start = parseDay(startedOn) ?: return HistoryWindow(0, 0)
    val ws = parseDay(windowStart)
    val lo = if (ws != null && ws > start) ws else start
    val end = parseDay(endedOn)
    val we = parseDay(windowEnd) ?: return HistoryWindow(0, 0)
    val hi = if (end != null && end < we) end else we
    if (hi < lo) return HistoryWindow(0, 0)
    val days = (hi.toEpochDay() - lo.toEpochDay()).toInt() + 1
    var expected = 0
    for (i in 0 until days) expected += expectedDoses(s, lo.plusDays(i.toLong()).toString()) ?: 0
    return HistoryWindow(days, expected)
}

/** Whether an adherence figure can exist for this regimen, and if not, when. Null for as needed;
 *  `start_unknown` without a start (never inferred from intakes); `available` when the supplied
 *  window already clears 3 active days and 3 expected doses (checked first); else rolling 30-day
 *  windows projected through at most 400 days, capped by the course end — the first day whose
 *  window clears without that day's own doses (they may still be due) gives `waiting` (N = the
 *  days of history it takes), none gives `too_sparse`. */
fun adherenceAvailability(
    s: DoseScheduleDto,
    startedOn: String?,
    endedOn: String?,
    asOf: String,
    windowStart: String?,
): AdherenceAvailabilityOut? {
    if (s.pattern == "as_needed") return null
    val start = parseDay(startedOn) ?: return AdherenceAvailabilityOut("start_unknown")
    val now = historyWindow(s, startedOn, endedOn, windowStart, asOf)
    if (now.days >= AVAILABILITY_MIN_ACTIVE_DAYS && now.expected >= AVAILABILITY_MIN_EXPECTED_DOSES) {
        return AdherenceAvailabilityOut("available")
    }
    val asOfDay = parseDay(asOf) ?: return AdherenceAvailabilityOut("too_sparse")
    val first = asOfDay.toEpochDay() + 1
    var last = asOfDay.toEpochDay() + AVAILABILITY_HORIZON_DAYS
    parseDay(endedOn)?.let { last = minOf(last, it.toEpochDay()) }
    if (last < first) return AdherenceAvailabilityOut("too_sparse")
    val startDay = start.toEpochDay()
    val base = maxOf(startDay, first - (AVAILABILITY_WINDOW_DAYS - 1))
    // A start after the last projectable day (a course ending before it starts, or a start beyond
    // the horizon) has no window to project: too sparse, as Python/web return (vectors H8/H9).
    if (base > last) return AdherenceAvailabilityOut("too_sparse")
    val prefix = IntArray((last - base + 2).toInt())
    for (dn in base..last) {
        val i = (dn - base).toInt()
        prefix[i + 1] = prefix[i] + (expectedDoses(s, LocalDate.ofEpochDay(dn).toString()) ?: 0)
    }
    // One day past the last, so the day after a course's final dose can be promised too.
    for (day in first..last + 1) {
        val lo = maxOf(startDay, day - (AVAILABILITY_WINDOW_DAYS - 1))
        if (lo > day) continue
        // The day itself is active, but its own doses may still be due.
        val days = (minOf(day, last) - lo + 1).toInt()
        val expected = prefix[(day - base).toInt()] - prefix[(lo - base).toInt()]
        if (days >= AVAILABILITY_MIN_ACTIVE_DAYS && expected >= AVAILABILITY_MIN_EXPECTED_DOSES) {
            val needsDay = day - lo < AVAILABILITY_MIN_ACTIVE_DAYS
            return AdherenceAvailabilityOut(
                "waiting", (day - base).toInt() + if (needsDay) 1 else 0, LocalDate.ofEpochDay(day).toString(),
            )
        }
    }
    return AdherenceAvailabilityOut("too_sparse")
}

/** TWIN: app/services/dose_schedule.py, web/src/lib/doseSchedule.ts, iOS UI/DoseSchedule.swift. */
data class NextDue(val state: String, val on: String? = null, val time: String? = null)

/** Explicit fold=0: first valid offset; a gap uses the transition's offset BEFORE. */
fun doseDueAt(on: String, time: String, zone: String): Instant {
    val tz = runCatching { ZoneId.of(zone) }.getOrDefault(ZoneOffset.UTC)
    val wall = LocalDate.parse(on).atTime(java.time.LocalTime.parse(time))
    val offsets = tz.rules.getValidOffsets(wall)
    val offset = offsets.firstOrNull() ?: tz.rules.getTransition(wall).offsetBefore
    return wall.toInstant(offset)
}

// TWIN: Python next_due, web nextDue, iOS nextDue: unknown/mismatched count days withhold predictions.
fun nextDue(s: DoseScheduleDto, startedOn: String?, endedOn: String?, at: Instant,
    handledToday: Int, legacyZone: String, handledOn: String?): NextDue {
    if (s.pattern == "as_needed") return NextDue("as_needed")
    val zone = s.tz ?: legacyZone
    val today = LocalDate.parse(todayIn(zone, at))
    if (handledOn != today.toString()) return NextDue("none")
    val first = maxOf(today, startedOn?.let(LocalDate::parse) ?: today)
    val slots = sortedSlots(s.slots)
    repeat(400) { i ->
        val on = first.plusDays(i.toLong()).toString()
        if (endedOn != null && on > endedOn) return NextDue("finished")
        if ((startedOn == null || on >= startedOn) && (expectedDoses(s, on) ?: 0) > 0) {
            // Consume normalized capacity first, then compare resolved instants (DST can reorder them).
            val remaining = slots.drop(if (on == today.toString()) handledToday.coerceAtLeast(0) else 0)
                .sortedBy { slot -> slot.time?.let { doseDueAt(on, it, zone) } ?: Instant.MAX }
            for (slot in remaining) {
                if (slot.time == null || !doseDueAt(on, slot.time, zone).isBefore(at)) {
                    return NextDue("scheduled", on, slot.time)
                }
            }
        }
    }
    return NextDue("none")
}

fun nextDueLabel(result: NextDue, zone: String): String? = when (result.state) {
    "as_needed" -> "As needed"
    "finished" -> "Course finished"
    "scheduled" -> if (result.time == null) "Next due: ${fmtDate(result.on)}" else {
        val local = doseDueAt(result.on!!, result.time, zone).atZone(displayZone())
        "Next due: ${fmtDate(local.toLocalDate().toString())} · ${fmtTime(local.toLocalTime())}"
    }
    else -> null
}


/** TWIN: web regimenNextDueLabel, iOS UI/DoseSchedule.swift; Python next_due count-day guard.
 * Live zoneless counts have no server-day stamp, so withhold until that exact day is known. */
fun regimenNextDueLabel(s: SupplementOut, handledToday: Int?, at: Instant): String? {
    val own = displayZone().id
    val schedule = scheduleOf(s, todayIn(own, at))
    if (!s.active || schedule.pattern in listOf("daily", "as_needed") || handledToday == null || schedule.tz == null) return null
    return nextDueLabel(nextDue(schedule, s.started_on, s.ended_on, at, handledToday, own,
        todayIn(schedule.tz, at)), schedule.tz)
}

// --- bounded account-day planned count ---------------------------------------
// TWIN: web/src/lib/doseSchedule.ts `plannedDoses`, app/services/dose_schedule.py `planned_doses`,
// iOS UI/DoseSchedule.swift. planned_cases in tests/fixtures/nutrient_interpretation.json are run
// by NutrientInterpretationTest.kt ↔ doseSchedule.test.ts ↔ test_dose_schedule.py ↔
// NutrientInterpretationTests.swift.
// Recurrence stays in expectedDoses; this only selects the known bounds and the account day.

/** Doses the schedule plans on its own civil [dayIso]: 0 outside the recorded spans or the legacy
 *  start/end, null when the bounds are unknown (an inactive row with an open end). */
private fun plannedOnScheduleDay(row: SupplementOut, dayIso: String): Int? {
    val spans = row.spans.orEmpty()
    if (row.ended_on != null && dayIso > row.ended_on) return 0
    if (spans.isNotEmpty()) {
        val span = spans.firstOrNull { it.started_on <= dayIso && (it.ended_on == null || dayIso <= it.ended_on) }
            ?: return 0
        if (!row.active && span.ended_on == null) return null
    } else {
        val started = row.started_on ?: return null
        if (dayIso < started) return 0
        if (!row.active && row.ended_on == null) return null
    }
    return expectedDoses(scheduleOf(row, dayIso), dayIso)
}

/** Doses planned on [accountDay] in [accountZone]. Timed slots resolve with [doseDueAt] in the
 *  schedule's zone (else the account zone) and land on their account-zone day; untimed and legacy
 *  slots keep their calendar date. Null for as needed or unknown bounds. */
fun plannedDoses(row: SupplementOut, accountDay: String, accountZone: String): Int? {
    val schedule = scheduleOf(row, accountDay)
    if (schedule.pattern == "as_needed") return null
    var count = 0
    for (offset in -2L..2L) {
        val on = LocalDate.parse(accountDay).plusDays(offset).toString()
        val expected = plannedOnScheduleDay(row, on)
        if (expected == 0) continue
        for (slot in schedule.slots) {
            val day = slot.time?.let { todayIn(accountZone, doseDueAt(on, it, schedule.tz ?: accountZone)) } ?: on
            if (day != accountDay) continue
            if (expected == null) return null
            count += 1
        }
    }
    return count
}
