package com.dossiermd.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.*
import com.dossiermd.data.AppGson
import com.dossiermd.ui.theme.*
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.temporal.ChronoUnit

/** Display actual logged intakes and remaining daily targets; intakes have no reminder-slot ID.
 *  [countUnknown] marks a row built while today's intake read had failed:
 *  the row still says "due" and stays actionable so logging works offline, but it must not be
 *  presented as a CONFIRMED due dose — a regimen already taken and synced from another device,
 *  on a session where this read failed, would otherwise render identically to a genuinely due
 *  one and invite a duplicate log.
 *  [offDay] marks the placeholder row of a regimen whose schedule skips today ("Not due today"):
 *  it stays loggable — an off-day dose is still a dose — but it is never presented as due, and
 *  Today's "Due now" leaves it out. */
internal data class RegimenDoseRow(
    val id: String, val regimen: SupplementOut, val title: String, val subtitle: String,
    val time: String, val status: String, val taken: Boolean, val actionable: Boolean,
    val countUnknown: Boolean = false,
    val offDay: Boolean = false,
    val skipped: Boolean = false,
)

/**
 * The doses [regimen] owes on [day], decided from its SCHEDULE on the schedule's own day
 * ([isDueToday]) — never the server's `due_today`, which is the server's date, and a
 * cached copy's is the day it was cached. Null for as-needed (nothing is owed: a dose is logged
 * whenever one is taken), 0 on a day the schedule skips ("Not due today", never "0/1"), else the
 * day's target. An older server's weekly item carries no `target_per_day`; its schedule's slot
 * count stands in. Twin rule: `medsSlices` (widget), web/iOS `isDueToday`.
 */
internal fun dueTargetOn(regimen: SupplementOut, day: LocalDate, now: Instant = Instant.now()): Int? {
    val iso = day.toString()
    val schedule = scheduleOf(regimen, iso)
    if (schedule.pattern == "as_needed") return null
    if (!isDueToday(regimen, iso, now)) return 0
    return regimen.target_per_day ?: schedule.slots.size.coerceAtLeast(1)
}

/**
 * The calendar day a dose of [regimen] at [at] belongs to — THE one definition, used both to FILE a
 * dose (the quick-dose sheet's `taken_on`, [quickDoseDay]) and to COUNT one (every checklist, the
 * queued projection): its schedule's OWN day — a zoned schedule's local date at that
 * instant, the day its reminders fire and the server files a one-tap dose on — else [localDay], the
 * account-zone day. [isDueToday] reads "today" on the same basis. A dose filed on one day and counted
 * on another read as still due whenever the schedule's zone and the account's disagree about the
 * date (a relative in another zone; a traveller with no account zone), inviting a second one.
 */
internal fun scheduleDayOf(regimen: SupplementOut, localDay: String, at: Instant = Instant.now()): String =
    regimen.schedule?.tz?.takeIf { it.isNotEmpty() }?.let { todayIn(it, at) } ?: localDay

/** A logged dose that was not skipped. A skipped one answers its reminder and counts as not taken.
 *  TWIN: web lib/supplements.ts and iOS UI/RegimenDaySheet.swift `isTaken`. */
internal val SupplementIntakeOut.isTaken: Boolean get() = status != "skipped"

/** Today's doses that are answered, taken or skipped. TWIN: web lib/supplements.ts `answeredToday`,
 *  iOS UI/RegimenDaySheet.swift. */
internal val SupplementOut.answeredToday: Int get() = doses_today + skipped_today

/** What follows today's count: " · 1 skipped", or nothing. TWIN: web lib/supplements.ts and iOS
 *  UI/RegimenDaySheet.swift `skippedSuffix`. */
internal fun skippedSuffix(n: Int): String = if (n > 0) " · $n skipped" else ""

/** [regimen]'s doses in [intakes], taken or skipped, that are filed on [day] — the ones filed on its schedule's own
 *  day ([scheduleDayOf]), whatever the account-zone date of the read. */
internal fun dosesOnScheduleDay(
    regimen: SupplementOut, intakes: List<SupplementIntakeOut>, day: LocalDate, now: Instant = Instant.now(),
): List<SupplementIntakeOut> {
    val onDay = scheduleDayOf(regimen, day.toString(), now)
    return intakes.filter { it.supplement_id == regimen.id && it.taken_on == onDay }
}

/**
 * The `taken_on` window an intake read must cover so every regimen's own day ([scheduleDayOf]) is
 * in it: [day] alone for account-zone and zoneless schedules (the common case — the read is
 * unchanged), widened to a zoned schedule's today otherwise (at most two days away: zones differ by
 * up to 26 h). Key the read on it, so a list that reveals such a schedule re-reads the wider window.
 * [length] is how many days ending on each regimen's own day the read is for.
 */
internal fun doseReadWindow(
    regimens: List<SupplementOut>, day: LocalDate, now: Instant = Instant.now(), length: Int = 1,
): Pair<LocalDate, LocalDate> {
    val days = regimens.mapNotNull { runCatching { LocalDate.parse(scheduleDayOf(it, day.toString(), now)) }.getOrNull() } + day
    return days.min().minusDays(length - 1L) to days.max()
}

/** Whether [day] is inside a recorded period (a pause between two periods expects nothing; a row
 *  without periods has only its dates) and under the current schedule (`schedule_from`). Any other
 *  day has no dose target. TWIN: `app/services/supplement.py` `_in_force`, web
 *  `lib/supplements.ts`, iOS `Screens/SupplementDialogs.swift`. */
internal fun inForce(regimen: SupplementOut, day: String): Boolean {
    if (underEarlierSchedule(regimen, day)) return false
    val spans = regimen.spans.orEmpty()
    return spans.isEmpty() || spans.any { it.started_on <= day && (it.ended_on == null || day <= it.ended_on) }
}

/** The doses [regimen] has as its target on [day]: null for as-needed, 0 on a day not [inForce].
 *  TWIN: web `lib/supplements.ts`, iOS `Screens/SupplementDialogs.swift` `doseTarget`. */
internal fun doseTarget(regimen: SupplementOut, schedule: DoseScheduleDto, day: String): Int? =
    expectedDoses(schedule, day)?.let { if (inForce(regimen, day)) it else 0 }

/** Whether an older schedule set [day]'s doses. Its target is not kept, so such a day is neither
 *  full nor missed. TWIN: web `lib/supplements.ts`, iOS `Screens/SupplementDialogs.swift`. */
internal fun underEarlierSchedule(regimen: SupplementOut, day: String): Boolean =
    regimen.schedule_from != null && day < regimen.schedule_from

/** What a day of the intake history expected, in words. TWIN: web `lib/supplements.ts`, iOS
 *  `Screens/SupplementDialogs.swift` `doseTargetLabel`. */
internal fun doseTargetLabel(regimen: SupplementOut, schedule: DoseScheduleDto, day: String): String {
    val due = doseTarget(regimen, schedule, day) ?: return "as needed"
    if (underEarlierSchedule(regimen, day)) return "earlier schedule"
    return if (due == 0) "not scheduled" else "$due expected"
}

/** The days from [start] to [end] that adherence is measured on: active days [inForce].
 *  TWIN: `app/services/supplement.py` `scored_days`, web `lib/supplements.ts` `scoredDays`. */
internal fun scoredDays(regimen: SupplementOut, start: LocalDate, end: LocalDate): List<String> {
    val first = maxOf(start.toString(), regimen.started_on?.take(10) ?: start.toString())
    val last = minOf(regimen.ended_on?.take(10) ?: end.toString(), end.toString())
    return generateSequence(LocalDate.parse(first)) { it.plusDays(1) }.map { it.toString() }.takeWhile { it <= last }
        .filter { inForce(regimen, it) }.toList()
}

/** Doses a schedule expected and doses logged, over the same [days] scored days. */
internal data class ScoredDoses(val expected: Int, val logged: Int, val days: Int)

/**
 * `compute_adherence`'s two sums over [scoredDays]: a Mon/Wed/Fri regimen expects nothing on the
 * other days and a weekly one is judged on its own weekday, never as 1/7 a day. A dose still due
 * [today] is not missed yet, so today expects no more than was taken. [taken] is doses per day.
 * Null for as-needed: nothing to be adherent to.
 */
internal fun scoredDoses(
    regimen: SupplementOut, taken: Map<String, Int>, start: LocalDate, end: LocalDate, today: LocalDate,
): ScoredDoses? {
    val schedule = scheduleOf(regimen, end.toString())
    if (schedule.pattern == "as_needed") return null
    val days = scoredDays(regimen, start, end)
    return ScoredDoses(
        expected = days.sumOf { day ->
            val due = expectedDoses(schedule, day) ?: 0
            if (day == today.toString()) minOf(due, taken[day] ?: 0) else due
        },
        logged = days.sumOf { taken[it] ?: 0 },
        days = days.size,
    )
}

internal fun regimenDoseRows(
    regimens: List<SupplementOut>, intakes: List<SupplementIntakeOut>, day: LocalDate,
    zone: ZoneId = displayZone(), queued: Map<String, Int> = emptyMap(),
    /** False when [intakes] came from a failed read rather than a genuinely empty history —
     *  see [RegimenDoseRow.countUnknown]. */
    intakesKnown: Boolean = true,
    now: Instant = Instant.now(),
): List<RegimenDoseRow> = regimens.filter { it.active && !it.course_complete }.flatMap { regimen ->
    // Counted on the regimen's OWN day — the day the server (and the quick-dose sheet) files it on.
    val doses = dosesOnScheduleDay(regimen, intakes, day, now).sortedBy { it.taken_at.orEmpty() }
    val title = listOfNotNull(regimen.name, regimen.dose?.let { trim(it) }, regimen.dose_unit).joinToString(" ")
    val nextDueText = regimenNextDueLabel(regimen, if (intakesKnown) doses.size + (queued[regimen.id] ?: 0) else null, now)
    val context = listOfNotNull(nextDueText, regimen.timing,
        regimen.intake_timing?.takeIf { it != "no_preference" }?.let(::intakeTimingLabel)
            ?.replaceFirstChar { it.lowercase() },
        courseLabel(regimen)).joinToString(" · ")
    val rows = doses.map { dose ->
        val clock = dose.taken_at?.let { runCatching { fmtTime(feedInstant(it, zone).atZone(zone).toLocalTime()) }.getOrNull() } ?: "Logged"
        RegimenDoseRow(dose.id, regimen, dose.dose?.let { "${regimen.name} · $it" } ?: title,
            context, clock, if (dose.id.startsWith("pending:")) "Pending" else if (dose.isTaken) "Taken" else "Skipped",
            taken = dose.isTaken, actionable = false, skipped = !dose.isTaken)
    }.toMutableList()
    val queuedCount = queued[regimen.id] ?: 0
    if(queuedCount > 0) rows += RegimenDoseRow("queued:${regimen.id}", regimen, title,
        "$queuedCount doses pending", "", "Pending", true, false)
    // What the schedule owes today — 0 on a day it skips, null for as-needed (dueTargetOn).
    val target = dueTargetOn(regimen, day, now)
    if (target == 0) {
        // Nothing is due, so nothing may say "Due" (or "Might already be taken"): one quiet,
        // still-loggable row, and only while nothing was logged or queued today.
        if (doses.isEmpty() && queuedCount == 0) {
            rows += RegimenDoseRow("due:${regimen.id}", regimen, title, context, "", "Not due today",
                false, true, offDay = true)
        }
        return@flatMap rows
    }
    val remaining = ((target ?: 0) - doses.size - queuedCount).coerceAtLeast(0)
    if (remaining > 0 || (target == null && doses.isEmpty() && queuedCount == 0)) {
        val schedule = regimen.reminder_times.orEmpty().mapNotNull { runCatching { fmtTime(java.time.LocalTime.parse(it)) }.getOrNull() }
        // Reminder times describe the regimen; never assign an intake to a fabricated slot.
        val scheduleContext = if (schedule.size <= 1) context else listOf(context.takeIf { it.isNotBlank() },
            "Reminders ${schedule.joinToString(", ")}").filterNotNull().joinToString(" · ")
        val status = if (!intakesKnown) "Might already be taken" else when {
            remaining > 1 -> "$remaining doses due"
            // Beside a dose already answered, a bare "Due" does not say which one is left.
            remaining == 1 && (target ?: 0) > 1 -> "1 of $target doses due"
            remaining == 1 -> "Due"
            else -> "As needed"
        }
        rows += RegimenDoseRow("due:${regimen.id}", regimen, title, scheduleContext,
            if (schedule.size == 1) schedule.single() else "",
            status, false, true, countUnknown = !intakesKnown)
    }
    rows
}

/** [fraction] is null when no regimen has enough history; [noFigure] then says why, unless
 *  nothing was scheduled at all. */
internal data class RegimenAdherence(val fraction: Double?, val points: List<Double>, val noFigure: String? = null)

/** Exact twin of backend compute_adherence's sums ([scoredDoses]), combined by expected dose weight.
 * No mean of regimen percentages; cap each regimen at 100% before combining.
 *
 * [includePrivate] is false for the Everyone scope, which mirrors the caregiver overview's
 * exclusion of private regimens, and true when one person is selected: the backend figure and
 * the per-row ring both count a private regimen for its owner, so the aggregate must too. */
internal fun regimenAdherence(
    regimens: List<SupplementOut>, intakes: List<SupplementIntakeOut>, day: LocalDate, window: Int = 30,
    includePrivate: Boolean = false, now: Instant = Instant.now(),
): RegimenAdherence {
    val takenBy = intakes.filter { it.isTaken }.groupBy { it.supplement_id }
        .mapValues { (_, rows) -> rows.groupingBy { it.taken_on }.eachCount() }
    fun scored(regimen: SupplementOut, end: LocalDate, days: Int): ScoredDoses? {
        val start = end.minusDays(days.toLong() - 1)
        // Each regimen's window ends on its OWN day, as the server's figure does.
        val own = LocalDate.parse(scheduleDayOf(regimen, day.toString(), now))
        val shift = ChronoUnit.DAYS.between(day, own)
        return scoredDoses(regimen, takenBy[regimen.id].orEmpty(), start.plusDays(shift), end.plusDays(shift), own)
    }
    val scheduled = regimens
        .filter { it.active && !it.course_complete && (includePrivate || !it.exclude_from_processing) }
        .mapNotNull { regimen -> scored(regimen, day, window)?.let { regimen to it } }
    // The server's floors (compute_adherence): one dose is no "7 weeks" of adherence.
    val counted = scheduled
        .filter { (_, doses) -> doses.days >= AVAILABILITY_MIN_ACTIVE_DAYS && doses.expected >= AVAILABILITY_MIN_EXPECTED_DOSES }
        .map { it.first }
    fun fraction(end: LocalDate, days: Int): Double? {
        var expected = 0.0
        var taken = 0.0
        counted.forEach { regimen ->
            val doses = scored(regimen, end, days) ?: return@forEach
            expected += doses.expected
            taken += minOf(doses.logged, doses.expected)
        }
        return if (expected > 0) taken / expected else null
    }
    // Seven-day bins have actual denominators; the first bin may be shorter for 30 days.
    val start = day.minusDays(window.toLong() - 1)
    val points = mutableListOf<Double>()
    var cursor = start
    while (cursor <= day) {
        val end = minOf(cursor.plusDays(6), day)
        fraction(end, ChronoUnit.DAYS.between(cursor, end).toInt() + 1)?.let { points += it * 100 }
        cursor = end.plusDays(1)
    }
    // A monthly item never reaches three doses in this window, so it is not "building".
    val noFigure = when {
        scheduled.isEmpty() || counted.isNotEmpty() -> null
        scheduled.all { (regimen, _) -> tooSparse(regimen, day.toString(), now) } -> ADHERENCE_TOO_SPARSE
        else -> ADHERENCE_BUILDING
    }
    return RegimenAdherence(fraction(day, window), points, noFigure)
}

@Composable
internal fun RegimenAdherenceCard(value: RegimenAdherence?, loading: Boolean, window: Int) {
    SectionCard {
        SectionLabel("Adherence · ${if (window == 49) "7 weeks" else "$window days"}")
        when {
            loading -> MutedText("Loading dose history…")
            value == null -> MutedText("Dose history unavailable. Adherence is not calculated from a partial history.")
            value.noFigure != null -> MutedText(value.noFigure)
            value.fraction == null -> MutedText("No scheduled doses in this period.")
            else -> {
                Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("${kotlin.math.round(value.fraction * 100).toInt()}%", style = MaterialTheme.typography.headlineMedium)
                    Text("of scheduled doses taken", modifier = Modifier.weight(1f), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                HomeSparkline(value.points, Tone.SAGE)
            }
        }
    }
}

internal fun regimenLargeStatusLine(row: RegimenDoseRow): String =
    listOf(row.status, row.time).filter { it.isNotBlank() }.joinToString(" ")

@Composable
internal fun RegimenChecklistRow(
    row: RegimenDoseRow,
    enabled: Boolean,
    compact: Boolean = false,
    selected: Boolean? = null,
    onLog: () -> Unit,
    onOpen: () -> Unit,
) {
    // A row whose "due" status is unconfirmed (today's intake read failed)
    // must not wear the same ochre "confirmed due" treatment as a real one — the card, its
    // border and the ring tone all fall back to the neutral/no-target look.
    val scheduledDue = row.actionable && row.regimen.target_per_day != null && !row.offDay && !row.countUnknown
    val ringTone = if(scheduledDue) Tone.OCHRE else Tone.MUTED
    val largeText = LocalDensity.current.fontScale >= 1.6f
    val markSize = when {
        largeText -> 34.dp
        compact -> 20.dp
        else -> 24.dp
    }
    val accessibilityLabel = listOfNotNull(row.title, row.subtitle, row.time, row.status, if (row.regimen.exclude_from_processing) "Kept private" else null)
        .filter { it.isNotBlank() }
        .joinToString(" · ")
    Card(modifier = Modifier.fillMaxWidth(), shape = CardShape,
        border = if (scheduledDue) null else BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        colors = CardDefaults.cardColors(containerColor = if (!scheduledDue) MaterialTheme.colorScheme.surface else toneTint(Tone.OCHRE),
            contentColor = MaterialTheme.colorScheme.onSurface)) {
        Row(
            Modifier
                .fillMaxWidth()
                .let { base ->
                    selected?.let { isSelected ->
                        base.selectable(selected = isSelected, onClick = onOpen)
                    } ?: base.clickable(onClick = onOpen)
                }
                // One merged announcement per row on every width; the ring button below stays
                // its own node because it merges its own descendants.
                .semantics(mergeDescendants = true) { contentDescription = accessibilityLabel }
                .padding(horizontal = if (compact) 8.dp else 12.dp, vertical = if (compact) 5.dp else 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(if (compact) 7.dp else 9.dp),
        ) {
            IconButton(onClick = if(row.actionable) onLog else onOpen, enabled = if(row.actionable) enabled else true,
                modifier = Modifier.size(44.dp).semantics { contentDescription = if(row.actionable) "Log dose · ${row.regimen.name}" else "Open ${row.regimen.name}" }) {
                Surface(shape = CircleShape, color = if(row.taken) toneColor(Tone.SAGE) else androidx.compose.ui.graphics.Color.Transparent,
                    border = if(row.taken) null else BorderStroke(2.dp, toneColor(ringTone))) {
                    Box(Modifier.size(markSize), contentAlignment = Alignment.Center) {
                        // The button already carries the row's accessible name; a second label on
                        // the glyph made a taken row announce twice.
                        if(row.taken) Icon(Icons.Outlined.Check, contentDescription = null, modifier = Modifier.size(if (largeText) 22.dp else 17.dp), tint = if(MaterialTheme.colorScheme.onSurface.luminance() > 0.5f) MaterialTheme.colorScheme.background else MaterialTheme.colorScheme.onSurface)
                        // A distinct glyph from a genuine due row's plain empty ring, so the
                        // unconfirmed state reads differently at a glance, not just in text.
                        else if(row.countUnknown) Text("?", color = MaterialTheme.colorScheme.onSurface, style = MaterialTheme.typography.titleMedium)
                        else if(row.skipped) Text("–", color = MaterialTheme.colorScheme.onSurface, style = MaterialTheme.typography.titleMedium)
                        else if(!row.actionable) Text("…", color = MaterialTheme.colorScheme.onSurface, style = MaterialTheme.typography.titleMedium)
                    }
                }
            }
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                Text(row.title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
                if (row.regimen.exclude_from_processing) MutedText("Kept private")
                if(row.subtitle.isNotBlank()) MutedText(row.subtitle)
                if(largeText) {
                    Text(regimenLargeStatusLine(row), style = MaterialTheme.typography.bodySmall)
                }
            }
            if(!largeText) Column(horizontalAlignment = Alignment.End) {
                if(row.time.isNotBlank()) Text(row.time, style = MaterialTheme.typography.titleSmall)
                Text(row.status, style = MaterialTheme.typography.bodySmall)
            }
            // On a phone the row opens its own detail page; the chevron says so. Two-pane rows
            // carry the selected state instead, and the compact landscape grid has no room.
            if (selected == null && !compact) {
                Icon(
                    Icons.AutoMirrored.Outlined.KeyboardArrowRight,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(16.dp),
                )
            }
        }
    }
}

/** Read-only projection; replay remains the durable queue's responsibility. A queued dose counts
 *  toward [day] when it is filed on its regimen's own day ([scheduleDayOf]) — the one the server
 *  will file it on (an explicit `taken_on`, else the schedule's day at the capture instant) —
 *  so pass the [regimens] being counted; one not among them is read on the account's day. */
internal fun regimenQueuedCounts(
    writes: List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>, familyId: String, day: LocalDate,
    regimens: List<SupplementOut> = emptyList(),
    now: Instant = Instant.now(),
): Map<String, Int> {
    val byId = regimens.associateBy { it.id }
    return writes.mapNotNull { write ->
        if(write.familyId != familyId || write.kind != "supplement_intake" || write.failureStatus != null) return@mapNotNull null
        runCatching {
            val id = Regex("^supplements/([^/]+)/log$").matchEntire(write.pathSuffix)?.groupValues?.get(1) ?: return@mapNotNull null
            val regimen = byId[id]
            val body = AppGson.fromJson(write.bodyJson, SupplementIntakeCreate::class.java)
            val at = body.taken_at ?: Instant.ofEpochMilli(write.capturedAtEpochMs).toString()
            val date = body.taken_on
                ?: regimen?.let { scheduleDayOf(it, feedDay(at), feedInstant(at)) }
                ?: feedDay(at)
            val counted = regimen?.let { scheduleDayOf(it, day.toString(), now) } ?: day.toString()
            if(date == counted) id else null
        }.getOrNull()
    }.groupingBy { it }.eachCount()
}

/** The same intake rows feed checklists, detail chips, rings and headers. TWIN: iOS PendingProjection.swift. */
internal fun projectIntakes(
    saved: List<SupplementIntakeOut>, writes: List<com.dossiermd.data.offline.OfflineQueue.PendingWrite>,
    regimens: List<SupplementOut>, familyId: String, day: LocalDate,
): List<SupplementIntakeOut> {
    val ids = saved.map { it.id }.toSet()
    val byId = regimens.associateBy { it.id }
    return saved + writes.distinctBy { it.idempotencyKey }.mapNotNull { write ->
        if (write.familyId != familyId || write.kind != "supplement_intake" || write.failureStatus != null || write.confirmedId in ids) return@mapNotNull null
        runCatching {
            val id = Regex("^supplements/([^/]+)/log$").matchEntire(write.pathSuffix)?.groupValues?.get(1) ?: return@mapNotNull null
            val regimen = byId[id] ?: return@mapNotNull null
            val body = AppGson.fromJson(write.bodyJson, SupplementIntakeCreate::class.java)
            val at = body.taken_at ?: Instant.ofEpochMilli(write.capturedAtEpochMs).toString()
            val date = body.taken_on ?: scheduleDayOf(regimen, feedDay(at), feedInstant(at))
            SupplementIntakeOut("pending:${write.idempotencyKey}", id, regimen.member_id, date, at, body.dose, status = body.status ?: "taken")
        }.getOrNull()
    }
}
