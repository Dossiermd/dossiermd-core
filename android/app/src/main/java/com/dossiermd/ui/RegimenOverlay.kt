package com.dossiermd.ui

import com.dossiermd.data.DoseLogOut
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.SupplementOut
import java.time.Instant
import java.time.ZoneOffset

/**
 * Regimen overlay — turns a person's medication / supplement regimen into lanes drawn
 * beneath a measurement chart, so a reading can be read against what was being taken.
 *
 * TWIN of `web/src/lib/regimenOverlay.ts` and `ios/DossierMD/UI/RegimenOverlay.swift`.
 * Golden vectors are pinned identically in `TwinLogicTest.kt`, `regimenOverlay.test.ts` and
 * `DossierMDTests/TwinLogicTests.swift` — change one, change all three. Per-day targets come
 * from the dose schedule (`expectedDoses(scheduleOf(s))`, the ui/DoseSchedule.kt twin).
 *
 * Days are anchored at noon in the display zone ([dayCell]), the same anchor
 * `dateStartMillis` uses for day buckets, so a lane cell lines up with a day-grain chart
 * point. Adherence levels compare ISO date STRINGS and are therefore timezone-free.
 *
 * This is DESCRIPTIVE, not inferential. A lane says "this was on the regimen", never "this
 * caused that" — the statistical claim lives in the MedChangeCard interrupted-time-series.
 */

/** Render cap, not a fetch cap — the caller fetches once per member and clips here. */
const val DEFAULT_LANE_CAP = 5

/**
 * Above this many visible days a per-day cell is sub-pixel, so cells switch to a weekly
 * density bar. Decided from the chart's VISIBLE window (drag-to-zoom changes it after the
 * caller rendered), never from the caller's preset.
 */
const val DOT_MAX_DAYS = 92.0

private const val DAY_MS = 86_400_000L

enum class LaneKind { MEDICATION, SUPPLEMENT, DOSE_LOG, DOSE_CHANGE }

enum class LaneLevel { FULL, INCOMPLETE, OFF }

enum class LaneMarkType { START, STOP, CHANGE, DOSE }

enum class LaneDetail { DOTS, DENSITY }

data class LaneSpan(val start: Long, val end: Long?)

data class LaneMark(val at: Long, val type: LaneMarkType, val label: String)

data class LaneDay(val day: Long, val level: LaneLevel)

data class RegimenLane(
    /** Opaque and stable: "sup:<uuid>" | "dose:<kind>" | "changes". Never a label — this is
     *  what a device preference persists. */
    val id: String,
    val label: String,
    val kind: LaneKind,
    val spans: List<LaneSpan>,
    val marks: List<LaneMark>,
    /** null when there is no schedule to be adherent to (as_needed). */
    val days: List<LaneDay>?,
    val isPrivate: Boolean,
    /** True when the spans were inferred from the single mutable date pair rather than read
     *  from recorded history — the UI and the accessible text must say so. */
    val approximate: Boolean,
)

data class RegimenInput(
    val supplements: List<SupplementOut> = emptyList(),
    val intakes: List<SupplementIntakeOut> = emptyList(),
    val doses: List<DoseLogOut> = emptyList(),
    val episodes: List<EpisodeOut> = emptyList(),
)

data class RegimenWindow(val startMs: Long, val endMs: Long)

data class BuildOptions(
    /** Fail closed. Only an `is_self` caller passes true; the archive viewer passes true
     *  deliberately, because a copy of record that omitted a medication would be lying. */
    val includePrivate: Boolean = false,
    /** Epoch ms of "now". */
    val nowMs: Long,
    val cap: Int = DEFAULT_LANE_CAP,
)

/** Noon of an ISO date in the display zone. */
fun dayCell(iso: String): Long = Instant.parse(civilNoonIso(iso.take(10))).toEpochMilli()

/** The day an instant falls on in the display zone. */
fun isoDay(ms: Long): String = accountDay(ms).toString()

/** Lanes for a chart showing [startMs]..[endMs]: what stands at noon of the first or last shown day is
 *  moved onto the edge when that noon lies past it, so a chart that ends on a morning reading still
 *  draws that day. A logged dose or a change keeps its real time. */
fun lanesInView(lanes: List<RegimenLane>, startMs: Long, endMs: Long): List<RegimenLane> {
    val first = isoDay(startMs)
    val last = isoDay(endMs)
    fun at(ms: Long) = when {
        ms > endMs && isoDay(ms) == last -> endMs
        ms < startMs && isoDay(ms) == first -> startMs
        else -> ms
    }
    return lanes.map { lane ->
        lane.copy(
            spans = lane.spans.map { it.copy(start = at(it.start), end = it.end?.let(::at)) },
            marks = lane.marks.map { if (it.type == LaneMarkType.START || it.type == LaneMarkType.STOP) it.copy(at = at(it.at)) else it },
            days = lane.days?.map { it.copy(day = at(it.day)) },
        )
    }
}

fun laneDetailFor(spanDays: Double): LaneDetail =
    if (spanDays <= DOT_MAX_DAYS) LaneDetail.DOTS else LaneDetail.DENSITY

/**
 * How one day reads. Same semantics as web `adherenceDayLevel` and the intake heatmap's
 * local `levelOf` in SupplementsScreen.kt: OFF covers outside the window, a non-dose day
 * (target 0) with no dose, and TODAY still in progress (a shortfall isn't a miss until the
 * day is over). A non-dose day is never a miss.
 */
private fun dayLevel(
    day: String,
    count: Int,
    target: Int,
    effStart: String,
    endedOn: String?,
    today: String,
): LaneLevel {
    if (day < effStart || (endedOn != null && day > endedOn) || day > today) return LaneLevel.OFF
    if (target == 0) return if (count > 0) LaneLevel.FULL else LaneLevel.OFF
    if (count >= target) return LaneLevel.FULL
    if (day == today) return LaneLevel.OFF
    return LaneLevel.INCOMPLETE
}

/** Inclusive ISO day range. Walks UTC midnights, so it is DST-proof by construction. */
private fun eachDay(fromIso: String, toIso: String): List<String> {
    val out = mutableListOf<String>()
    var t = Instant.parse("${fromIso}T00:00:00Z").toEpochMilli()
    val end = Instant.parse("${toIso}T00:00:00Z").toEpochMilli()
    while (t <= end && out.size < 4000) {
        out.add(Instant.ofEpochMilli(t).atZone(ZoneOffset.UTC).toLocalDate().toString())
        t += DAY_MS
    }
    return out
}

private fun laneLabel(s: SupplementOut): String {
    val dose = s.dose ?: return s.name
    val amount = if (dose % 1.0 == 0.0) dose.toLong().toString() else dose.toString()
    return if (s.dose_unit != null) "${s.name} $amount ${s.dose_unit}" else "${s.name} $amount"
}

private data class SpanResult(val spans: List<LaneSpan>, val approximate: Boolean)

private fun spansOf(s: SupplementOut, firstIntake: String?, lastIntake: String?): SpanResult {
    val recorded = s.spans ?: emptyList()
    val spans: MutableList<LaneSpan>
    var approximate: Boolean

    if (recorded.isNotEmpty()) {
        spans = recorded.map { LaneSpan(dayCell(it.started_on), it.ended_on?.let(::dayCell)) }
            .toMutableList()
        approximate = false
    } else {
        // Rows from before the span history, and archives exported before it existed.
        val start = s.started_on ?: firstIntake ?: return SpanResult(emptyList(), true)
        spans = mutableListOf(LaneSpan(dayCell(start), s.ended_on?.let(::dayCell)))
        approximate = true
    }

    // An item that is no longer active must never draw an open-ended bar running to today —
    // that would claim an exposure which stopped. With no recorded end, the last logged dose
    // is the best evidence of when it actually stopped; failing that, close at its own start.
    val last = spans.lastOrNull()
    if (!s.active && last != null && last.end == null) {
        spans[spans.size - 1] =
            last.copy(end = if (lastIntake != null) dayCell(lastIntake) else last.start)
        approximate = true
    }
    return SpanResult(spans, approximate)
}

private fun overlaps(spans: List<LaneSpan>, win: RegimenWindow, nowMs: Long): Boolean {
    // By whole days: a span stands at noon, which a window ending now has not reached every morning.
    val first = isoDay(win.startMs)
    val last = isoDay(win.endMs)
    return spans.any { sp ->
        val end = sp.end ?: maxOf(nowMs, win.startMs)
        isoDay(end) >= first && isoDay(sp.start) <= last
    }
}

fun buildRegimenLanes(
    input: RegimenInput,
    win: RegimenWindow,
    opts: BuildOptions,
): List<RegimenLane> {
    val todayIso = isoDay(opts.nowMs)

    // Per-supplement, per-day dose counts.
    val counts = mutableMapOf<String, MutableMap<String, Int>>()
    for (it in input.intakes.filter { it.isTaken }) {
        val day = it.taken_on.take(10)
        val m = counts.getOrPut(it.supplement_id) { mutableMapOf() }
        m[day] = (m[day] ?: 0) + 1
    }

    val lanes = mutableListOf<RegimenLane>()

    for (s in input.supplements) {
        val isPrivate = s.exclude_from_processing
        if (isPrivate && !opts.includePrivate) continue

        val dayCounts = counts[s.id] ?: emptyMap<String, Int>()
        val intakeDays = dayCounts.keys.sorted()
        val (spans, approximate) = spansOf(s, intakeDays.firstOrNull(), intakeDays.lastOrNull())
        if (spans.isEmpty()) continue
        if (!overlaps(spans, win, opts.nowMs)) continue

        val label = laneLabel(s)
        val marks = mutableListOf<LaneMark>()
        for (sp in spans) {
            marks.add(LaneMark(sp.start, LaneMarkType.START, "Started $label"))
            sp.end?.let { marks.add(LaneMark(it, LaneMarkType.STOP, "Stopped $label")) }
        }

        // Per-day cells wherever the schedule sets an expectation: its dose count on a dose
        // day, 0 (neutral, never a miss) on any other — so a weekly item is judged on its own
        // weekday, never as 1/7 a day. as_needed has nothing to be adherent to: no cells.
        val sched = scheduleOf(s, todayIso)
        var days: List<LaneDay>? = null
        if (sched.pattern != "as_needed") {
            val effStart = isoDay(spans.first().start)
            val lastEnd = spans.last().end
            val from = isoDay(maxOf(win.startMs, spans.first().start))
            val to = isoDay(minOf(win.endMs, opts.nowMs))
            days = if (from <= to) {
                eachDay(from, to).map { day ->
                    val inASpan = spans.any { sp ->
                        day >= isoDay(sp.start) && (sp.end == null || day <= isoDay(sp.end))
                    }
                    LaneDay(
                        dayCell(day),
                        if (inASpan && !underEarlierSchedule(s, day)) {
                            dayLevel(
                                day,
                                dayCounts[day] ?: 0,
                                doseTarget(s, sched, day) ?: 0,
                                effStart,
                                lastEnd?.let(::isoDay),
                                todayIso,
                            )
                        } else {
                            LaneLevel.OFF
                        },
                    )
                }
            } else {
                emptyList()
            }
        }

        lanes.add(
            RegimenLane(
                id = "sup:${s.id}",
                label = label,
                kind = if (s.kind == "medication") LaneKind.MEDICATION else LaneKind.SUPPLEMENT,
                spans = spans,
                marks = marks,
                days = days,
                isPrivate = isPrivate,
                approximate = approximate,
            ),
        )
    }

    // Ad-hoc doses: one lane per kind. `inhaler` ships in all three client pickers even
    // though the schema comment only lists insulin/medication/other — never hard-code a map.
    val byKind = LinkedHashMap<String, MutableList<DoseLogOut>>()
    for (d in input.doses) {
        val t = runCatching { Instant.parse(d.taken_at).toEpochMilli() }.getOrNull() ?: continue
        if (t < win.startMs || t > win.endMs) continue
        byKind.getOrPut(d.kind) { mutableListOf() }.add(d)
    }
    for ((kind, rows) in byKind) {
        lanes.add(
            RegimenLane(
                id = "dose:$kind",
                label = kind.replaceFirstChar { it.uppercase() },
                kind = LaneKind.DOSE_LOG,
                spans = emptyList(),
                marks = rows.map {
                    LaneMark(Instant.parse(it.taken_at).toEpochMilli(), LaneMarkType.DOSE, kind)
                },
                days = null,
                isPrivate = false,
                approximate = false,
            ),
        )
    }

    // Dose changes get their OWN lane: the episode carries no supplement id, and the drug
    // name exists only inside free-text notes. Attributing a mark to a drug would mean
    // parsing that string, so show it verbatim instead.
    val changeMarks = input.episodes
        .filter { it.kind == "dose_change" }
        .mapNotNull { e ->
            val at = runCatching { Instant.parse(e.started_at).toEpochMilli() }.getOrNull()
            if (at == null || at < win.startMs || at > win.endMs) {
                null
            } else {
                LaneMark(at, LaneMarkType.CHANGE, e.notes ?: "Dose change")
            }
        }
    if (changeMarks.isNotEmpty()) {
        lanes.add(
            RegimenLane(
                id = "changes",
                label = "Dose changes",
                kind = LaneKind.DOSE_CHANGE,
                spans = emptyList(),
                marks = changeMarks,
                days = null,
                isPrivate = false,
                approximate = false,
            ),
        )
    }

    // Most-recently-active first (an open lane counts as active now; ties break on the most
    // recent start), then cap. The cap is a RENDER cap.
    return lanes
        .sortedWith(
            compareByDescending<RegimenLane> { lane ->
                (lane.spans.map { it.end ?: opts.nowMs } + lane.marks.map { it.at } + 0L).max()
            }.thenByDescending { lane ->
                (lane.spans.map { it.start } + lane.marks.map { it.at } + 0L).max()
            },
        )
        .take(opts.cap)
}

/** The strip's accessible name. A Compose Canvas is invisible to TalkBack without it, and it
 *  must name the lanes AND any omission — a silently capped or privacy-filtered strip would
 *  otherwise misrepresent the regimen. */
fun laneAriaLabel(lanes: List<RegimenLane>, hidden: Int = 0): String {
    if (lanes.isEmpty()) return "No regimen overlay"
    val parts = lanes.joinToString("; ") { l ->
        val approx = if (l.approximate) ", period approximate" else ""
        val days = l.days
        if (days == null) {
            "${l.label}$approx"
        } else {
            val missed = days.count { it.level == LaneLevel.INCOMPLETE }
            "${l.label}$approx, $missed day${if (missed == 1) "" else "s"} missed"
        }
    }
    val tail = if (hidden > 0) "; $hidden more not shown" else ""
    return "Regimen overlay: $parts$tail"
}
