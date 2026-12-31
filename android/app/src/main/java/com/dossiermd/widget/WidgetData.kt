package com.dossiermd.widget

import android.appwidget.AppWidgetProviderInfo
import java.time.Instant
import java.time.LocalTime
import java.time.ZoneId
import org.json.JSONArray
import org.json.JSONObject

/**
 * The widget snapshot's schema, plus the two decisions that govern what a widget may show.
 *
 * Deliberately free of Android, Glance and coroutines so it is unit-testable — the rendering in
 * `DossierMDWidget.kt` is device-only, but everything that could leak data is decided here and is
 * covered by `app/src/test/.../WidgetDataTest.kt`.
 *
 * The snapshot is ALSO the contract the Wear complications consume, which is why it carries
 * numbers (`readiness.score`, `doses.taken`) and not only the pre-rendered display strings the
 * phone widgets happen to need.
 */

/**
 * One row a list-style widget shows.
 *
 * [time], [tone], [mark] and [done] carry the agenda styling the design asks for — a tabular time
 * column, a coloured category rail, and a trailing status. They default empty so a snapshot
 * written by an older build still parses into a usable row.
 *
 * [tone] is a KEY ("sage" / "ochre" / "clay" / "plum" / "steel" / "primary"), not a colour: the
 * snapshot is written once and read under whichever theme the widget happens to render in, so
 * baking in an ARGB would give a light-theme colour to a dark widget.
 */
data class WidgetItem(
    val title: String,
    val sub: String,
    val time: String = "",
    val tone: String = "",
    val mark: String = "",
    val done: Boolean = false,
)

/** Daily readiness, straight off `computeReadiness`. */
data class ReadinessSnap(val score: Int, val band: String, val headline: String)

/** Doses taken vs targeted today, summed across the active regimen. */
data class DosesSnap(val taken: Int, val target: Int)

/**
 * Today's hydration.
 *
 * Stored in ml like everywhere else; [display] and [unit] are pre-rendered on the phone because
 * the ml↔fl-oz choice is the family's `nutrition_units` setting and the widget process has no
 * session to look it up with. [targetMl] is 0 when the user has set no goal — the ring then falls
 * back to `WATER_VISUAL_REFERENCE_ML` purely as a gauge, and no percentage is shown, matching the
 * app's rule that the reference is never presented as a target.
 */
data class WaterSnap(
    val loggedMl: Int,
    val targetMl: Int,
    val display: String,
    val unit: String,
    val quickAddMl: Int,
    val quickAddLabel: String,
)

/**
 * One row of the tap-to-tick medication checklist. [id] is what the tap logs an intake against.
 *
 * [dosesToday] and [perDay] are the server's `doses_today` and `target_per_day` (null for a regimen
 * with no daily target — weekly, as needed). They are what lets a tap the rebuild could not confirm
 * be counted in locally ([withDoseLogged]) without guessing: one tap does not finish a twice-daily
 * dose, and one whose other dose was skipped ([skippedToday]) is finished by it. [dosesToday] is null in
 * a snapshot cached before it existed, and then nothing is guessed.
 */
data class MedSnap(
    val id: String,
    val time: String,
    val name: String,
    val taken: Boolean,
    val dosesToday: Int? = null,
    val perDay: Int? = null,
    val skippedToday: Int = 0,
)

/**
 * One metric on the vitals surfaces: the headline figure, its recent series, and the reference
 * band to draw behind it.
 *
 * [bandLow]/[bandHigh] are null for metrics we deliberately do not band (HRV, VO₂ max) — the
 * sparkline then draws without a band rather than inventing one, which is the same call
 * `metricNormalRange` makes in the app.
 */
data class VitalSnap(
    val key: String,
    val label: String,
    val value: String,
    val unit: String,
    val delta: String,
    val deltaTone: String,
    val status: String,
    val tone: String,
    val series: List<Double>,
    val bandLow: Double? = null,
    val bandHigh: Double? = null,
    val target: Double? = null,
    val latest: Double? = null,
)

/**
 * Item lists are capped (the widgets only draw a handful), so `*Total` carries the TRUE count.
 * Redacted rendering shows a count, and `list.size` would silently under-report once someone has
 * more than the cap — "6 reminders due" when there are nine.
 */
const val SAFE_REGIMEN_LABEL_VERSION = 1

data class WidgetSnapshot(
    val safeLabelVersion: Int = SAFE_REGIMEN_LABEL_VERSION,
    val events: List<WidgetItem> = emptyList(),
    val reminders: List<WidgetItem> = emptyList(),
    val measurements: List<WidgetItem> = emptyList(),
    val eventsTotal: Int = 0,
    val remindersTotal: Int = 0,
    val measurementsTotal: Int = 0,
    val readiness: ReadinessSnap? = null,
    val doses: DosesSnap? = null,
    /** The day's agenda — appointments and reminders interleaved, in time order. */
    val agenda: List<WidgetItem> = emptyList(),
    val water: WaterSnap? = null,
    val meds: List<MedSnap> = emptyList(),
    val vitals: List<VitalSnap> = emptyList(),
    /** Seven daily completeness fractions, oldest first, for the adherence pips. */
    val adherence: List<Double> = emptyList(),
    val adherencePct: Int? = null,
    /** The family the quick actions write to, and the person they write for. */
    val familyId: String = "",
    val memberId: String = "",
    /**
     * The next thing due today — clock time and title.
     *
     * Stored in the snapshot rather than recomputed at push time so that ANY push can reproduce
     * the watch's next-item complication. Without this, a light refresh (which doesn't refetch the
     * event list) would blank that complication every time it ran — which, at the CGM cadence,
     * means blanking it every 15 minutes.
     */
    val nextTime: String = "",
    val nextTitle: String = "",
    /**
     * When the day's figures — readiness, doses, meds, agenda, the next item — were fetched, as
     * epoch ms; 0 when unknown. Written by the full rebuild only.
     *
     * The snapshot outlives the network: a phone that cannot reach DossierMD stops rebuilding, and
     * the cached blob goes on being rendered and re-pushed as it stands. These stamps are how
     * [wearDeadlines] tells a figure fetched a minute ago from yesterday's.
     */
    val syncedAt: Long = 0L,
    /** When the reading-derived slices (measurements, vitals, water) were fetched — the fast path
     *  refreshes these without touching [syncedAt]. 0 when unknown, or when that read failed. */
    val readingsSyncedAt: Long = 0L,
    /** When the reading at the head of [measurements] was TAKEN — not synced — and its metric
     *  type: a glucose goes stale in minutes, a weight does not. 0 / "" when unknown. */
    val latestReadingAt: Long = 0L,
    val latestReadingMetric: String = "",
    /**
     * The zone `today()` built the day's figures in, as an IANA id — so every reader ends "today" at
     * the midnight the figures were computed against, including a push from a process whose account
     * zone was never primed (a widget tap captured offline, a cold CGM broadcast). Blank in a
     * snapshot cached before it existed; the reader's own `displayZone()` then stands in.
     */
    val zone: String = "",
    /**
     * Doses a widget tap counted in locally ([withDoseLogged]) — supplement id to the instant its
     * write was answered, epoch ms; null when there are none. A rebuild that began before that
     * instant may have read the doses before the write committed, so it keeps the local count rather
     * than publish its older tally over it; one that began from it on read the dose in, and drops the
     * marker (`refreshWidget`). Phone-only: never part of the Wear payload.
     */
    val localDoses: Map<String, Long>? = null,
    /** This phone lacks the private key and the medications it read were short of the private ones
     *  ([com.dossiermd.ui.PrivateOmitted]): there is then no tally ([doses], [adherencePct]), which
     *  would call a day done that isn't. Phone-only, like [eventsLeftOut]: the watch just gets no tally. */
    val medsLeftOut: Boolean = false,
    /** The same for the events: an empty list then says so, not that nothing is due. */
    val eventsLeftOut: Boolean = false,
) {
    /** Old cached rows have no privacy bit: omit regimen labels until the neutral builder rebuilds. */
    fun withSafeLabels(): WidgetSnapshot = if (safeLabelVersion >= SAFE_REGIMEN_LABEL_VERSION) this else copy(
        meds = emptyList(), events = events.filter { it.tone.isNotBlank() && it.tone != "plum" },
        reminders = reminders.filter { it.tone.isNotBlank() && it.tone != "plum" }, agenda = agenda.filter { it.tone.isNotBlank() && it.tone != "plum" },
        nextTitle = "", nextTime = "",
    )

    /**
     * The snapshot without anything a measurement POLICY decided. Each vital keeps
     * its facts (value, unit, sparkline, latest) and loses its status, band, target and summary
     * delta — used when the saved summaries those came from are retired (a reading, target, record
     * or roster change), until the next refresh asks the server again. A unit-review
     * "unavailable" status is a fact about the reading, not a policy, and stays.
     * TWIN: iOS WidgetSnapshot.withoutPolicyStatus().
     */
    fun withoutPolicyStatus(): WidgetSnapshot = copy(vitals = vitals.map {
        it.copy(status = if (it.status == "unavailable") it.status else "", delta = "", deltaTone = "muted",
            bandLow = null, bandHigh = null, target = null)
    })

    fun toJson(): String {
        fun arr(items: List<WidgetItem>) = JSONArray().apply {
            items.forEach {
                put(
                    JSONObject()
                        .put("title", it.title)
                        .put("sub", it.sub)
                        .put("time", it.time)
                        .put("tone", it.tone)
                        .put("mark", it.mark)
                        .put("done", it.done),
                )
            }
        }
        val counts = JSONObject()
            .put("events", eventsTotal)
            .put("reminders", remindersTotal)
            .put("measurements", measurementsTotal)
        val o = JSONObject()
            .put("safeLabelVersion", safeLabelVersion)
            .put("events", arr(events))
            .put("reminders", arr(reminders))
            .put("measurements", arr(measurements))
            .put("agenda", arr(agenda))
            .put("counts", counts)
        if (familyId.isNotBlank()) o.put("familyId", familyId)
        if (memberId.isNotBlank()) o.put("memberId", memberId)
        if (nextTime.isNotBlank()) o.put("nextTime", nextTime)
        if (nextTitle.isNotBlank()) o.put("nextTitle", nextTitle)
        if (syncedAt > 0) o.put("syncedAt", syncedAt)
        if (readingsSyncedAt > 0) o.put("readingsSyncedAt", readingsSyncedAt)
        if (latestReadingAt > 0) o.put("latestReadingAt", latestReadingAt)
        if (latestReadingMetric.isNotBlank()) o.put("latestReadingMetric", latestReadingMetric)
        if (zone.isNotBlank()) o.put("zone", zone)
        localDoses?.takeIf { it.isNotEmpty() }?.let { doses ->
            o.put("localDoses", JSONObject().apply { doses.forEach { (id, at) -> put(id, at) } })
        }
        if (medsLeftOut) o.put("medsLeftOut", true)
        if (eventsLeftOut) o.put("eventsLeftOut", true)
        readiness?.let {
            o.put(
                "readiness",
                JSONObject()
                    .put("score", it.score)
                    .put("band", it.band)
                    .put("headline", it.headline),
            )
        }
        doses?.let {
            o.put("doses", JSONObject().put("taken", it.taken).put("target", it.target))
        }
        water?.let {
            o.put(
                "water",
                JSONObject()
                    .put("loggedMl", it.loggedMl)
                    .put("targetMl", it.targetMl)
                    .put("display", it.display)
                    .put("unit", it.unit)
                    .put("quickAddMl", it.quickAddMl)
                    .put("quickAddLabel", it.quickAddLabel),
            )
        }
        if (meds.isNotEmpty()) {
            o.put(
                "meds",
                JSONArray().apply {
                    meds.forEach { m ->
                        put(
                            JSONObject()
                                .put("id", m.id)
                                .put("time", m.time)
                                .put("name", m.name)
                                .put("taken", m.taken)
                                .apply {
                                    m.dosesToday?.let { put("dosesToday", it) }
                                    m.perDay?.let { put("perDay", it) }
                                    if (m.skippedToday > 0) put("skippedToday", m.skippedToday)
                                },
                        )
                    }
                },
            )
        }
        if (vitals.isNotEmpty()) {
            o.put(
                "vitals",
                JSONArray().apply {
                    vitals.forEach { v ->
                        put(
                            JSONObject()
                                .put("key", v.key)
                                .put("label", v.label)
                                .put("value", v.value)
                                .put("unit", v.unit)
                                .put("delta", v.delta)
                                .put("deltaTone", v.deltaTone)
                                .put("status", v.status)
                                .put("tone", v.tone)
                                .put("series", JSONArray().apply { v.series.forEach { put(it) } })
                                .apply {
                                    v.bandLow?.let { put("bandLow", it) }
                                    v.bandHigh?.let { put("bandHigh", it) }
                                    v.target?.let { put("target", it) }
                                    v.latest?.let { put("latest", it) }
                                },
                        )
                    }
                },
            )
        }
        if (adherence.isNotEmpty()) {
            o.put("adherence", JSONArray().apply { adherence.forEach { put(it) } })
        }
        adherencePct?.let { o.put("adherencePct", it) }
        return o.toString()
    }

    companion object {
        /** Never throws: a malformed or absent snapshot reads as "nothing to show", because a
         *  widget that crashes leaves a permanent error tile on the user's home screen. */
        fun parse(json: String?): WidgetSnapshot {
            if (json.isNullOrBlank()) return WidgetSnapshot()
            return runCatching {
                val o = JSONObject(json)
                fun slice(key: String): List<WidgetItem> {
                    val a = o.optJSONArray(key) ?: JSONArray()
                    return (0 until a.length()).map { i ->
                        val e = a.getJSONObject(i)
                        WidgetItem(
                            title = e.optString("title"),
                            sub = e.optString("sub"),
                            time = e.optString("time"),
                            tone = e.optString("tone"),
                            mark = e.optString("mark"),
                            done = e.optBoolean("done"),
                        )
                    }
                }
                fun doubles(key: String, from: JSONObject = o): List<Double> {
                    val a = from.optJSONArray(key) ?: return emptyList()
                    return (0 until a.length()).map { a.optDouble(it) }.filter { !it.isNaN() }
                }
                val events = slice("events")
                val reminders = slice("reminders")
                val measurements = slice("measurements")
                // Counts predate nothing — but an older snapshot written before they existed has
                // no `counts`, so fall back to the list length rather than showing zero.
                val counts = o.optJSONObject("counts")
                WidgetSnapshot(
                    safeLabelVersion = o.optInt("safeLabelVersion", 0),
                    events = events,
                    reminders = reminders,
                    measurements = measurements,
                    eventsTotal = counts?.optInt("events", events.size) ?: events.size,
                    remindersTotal = counts?.optInt("reminders", reminders.size) ?: reminders.size,
                    measurementsTotal =
                        counts?.optInt("measurements", measurements.size) ?: measurements.size,
                    readiness = o.optJSONObject("readiness")?.let {
                        ReadinessSnap(
                            score = it.optInt("score"),
                            band = it.optString("band"),
                            headline = it.optString("headline"),
                        )
                    },
                    doses = o.optJSONObject("doses")?.let {
                        DosesSnap(taken = it.optInt("taken"), target = it.optInt("target"))
                    },
                    agenda = slice("agenda"),
                    familyId = o.optString("familyId"),
                    memberId = o.optString("memberId"),
                    nextTime = o.optString("nextTime"),
                    nextTitle = o.optString("nextTitle"),
                    syncedAt = o.optLong("syncedAt"),
                    readingsSyncedAt = o.optLong("readingsSyncedAt"),
                    latestReadingAt = o.optLong("latestReadingAt"),
                    latestReadingMetric = o.optString("latestReadingMetric"),
                    zone = o.optString("zone"),
                    localDoses = o.optJSONObject("localDoses")?.let { d ->
                        d.keys().asSequence().associateWith { d.optLong(it) }
                    },
                    water =o.optJSONObject("water")?.let {
                        WaterSnap(
                            loggedMl = it.optInt("loggedMl"),
                            targetMl = it.optInt("targetMl"),
                            display = it.optString("display"),
                            unit = it.optString("unit"),
                            quickAddMl = it.optInt("quickAddMl"),
                            quickAddLabel = it.optString("quickAddLabel"),
                        )
                    },
                    meds = (o.optJSONArray("meds") ?: JSONArray()).let { a ->
                        (0 until a.length()).map { i ->
                            val e = a.getJSONObject(i)
                            MedSnap(
                                id = e.optString("id"),
                                time = e.optString("time"),
                                name = e.optString("name"),
                                taken = e.optBoolean("taken"),
                                dosesToday = if (e.has("dosesToday")) e.optInt("dosesToday") else null,
                                perDay = if (e.has("perDay")) e.optInt("perDay") else null,
                                skippedToday = e.optInt("skippedToday"),
                            )
                        }
                    },
                    vitals = (o.optJSONArray("vitals") ?: JSONArray()).let { a ->
                        (0 until a.length()).map { i ->
                            val e = a.getJSONObject(i)
                            VitalSnap(
                                key = e.optString("key"),
                                label = e.optString("label"),
                                value = e.optString("value"),
                                unit = e.optString("unit"),
                                delta = e.optString("delta"),
                                deltaTone = e.optString("deltaTone"),
                                status = e.optString("status"),
                                tone = e.optString("tone"),
                                series = doubles("series", e),
                                bandLow = if (e.has("bandLow")) e.optDouble("bandLow") else null,
                                bandHigh = if (e.has("bandHigh")) e.optDouble("bandHigh") else null,
                                target = if (e.has("target")) e.optDouble("target") else null,
                                latest = if (e.has("latest")) e.optDouble("latest") else null,
                            )
                        }
                    },
                    adherence = doubles("adherence"),
                    adherencePct = if (o.has("adherencePct")) o.optInt("adherencePct") else null,
                    medsLeftOut = o.optBoolean("medsLeftOut"),
                    eventsLeftOut = o.optBoolean("eventsLeftOut"),
                )
            }.getOrDefault(WidgetSnapshot()).withSafeLabels()
        }
    }
}

/** The metric type a CGM reports — the one reading [GLUCOSE_FRESH_MS] applies to. */
internal const val GLUCOSE_METRIC = "blood_glucose"

/**
 * How long a glucose reading may stand on a wrist as the wearer's glucose: 30 minutes.
 *
 * A CGM samples every 1-5 minutes and glucose can move several mmol/L in half an hour, so an older
 * reading no longer describes the wearer — and glucose is the one figure here people act on (a
 * correction dose, a snack). Not shorter, because the slowest feed we support is WorkManager's
 * 15-minute poll (`CgmSyncWorker`), whose runs can land up to two periods apart: a healthy feed on
 * that path must not flicker to empty between polls. 30 minutes is also Nightscout's default
 * "urgent stale" threshold. A fingerstick glucose is held to the same rule on purpose: the slot
 * shows no time, so a reading from breakfast would read as current at teatime.
 */
const val GLUCOSE_FRESH_MS = 30 * 60_000L

/**
 * The instant each figure on the wrist stops being true — epoch ms, the FIRST stale instant — or
 * null when its age is unknown, which is treated as already stale.
 */
data class WearDeadlines(
    val readiness: Long?,
    val doses: Long?,
    val nextItem: Long?,
    val water: Long?,
    val latestReading: Long?,
)

/**
 * The single place that decides how long each figure the watch shows stays true.
 * plan). A complication has no room for "as of yesterday", so a figure past its deadline is
 * not shown at all — a wrong number on a wrist is worse than an empty slot.
 *
 *  - **A daily figure is true for the day it was built on**, and not after that day's midnight:
 *    "2 of 5 doses taken today", today's hydration, today's readiness and the next thing due today
 *    all describe ONE day, and its midnight is taken in the zone `today()` built them in — the one
 *    the snapshot records ([WidgetSnapshot.zone]). [zone], the reader's `displayZone()`, stands in
 *    only for a snapshot cached before it recorded one: a push can come from a process whose
 *    account zone was never primed, and would otherwise end the day at the DEVICE zone's midnight.
 *  - **The latest reading is aged by when it was TAKEN**, not when it was synced — a sync a minute
 *    ago can carry a reading from this morning. A glucose stands for [GLUCOSE_FRESH_MS]; any other
 *    reading for the rest of the day it was taken on, since the slot shows no date.
 *  - **A figure with no stamp has no deadline.** A snapshot cached by a build that predates the
 *    stamps, or a read that failed, vouches for nothing.
 */
fun wearDeadlines(snapshot: WidgetSnapshot, zone: ZoneId): WearDeadlines {
    val built = builtZone(snapshot, zone)
    val endOfBuildDay = endOfDay(snapshot.syncedAt, built)
    return WearDeadlines(
        readiness = endOfBuildDay,
        doses = endOfBuildDay,
        nextItem = endOfBuildDay,
        water = endOfDay(snapshot.readingsSyncedAt, built),
        latestReading = when {
            snapshot.latestReadingAt <= 0 -> null
            snapshot.latestReadingMetric == GLUCOSE_METRIC -> snapshot.latestReadingAt + GLUCOSE_FRESH_MS
            else -> endOfDay(snapshot.latestReadingAt, built)
        },
    )
}

/** The zone [snapshot]'s day was built in, or [zone] when it names none. */
private fun builtZone(snapshot: WidgetSnapshot, zone: ZoneId): ZoneId =
    snapshot.zone.takeIf { it.isNotBlank() }?.let { runCatching { ZoneId.of(it) }.getOrNull() } ?: zone

/** The midnight that ends the day [stampMs] fell on in [zone], or null for an unknown stamp. */
private fun endOfDay(stampMs: Long, zone: ZoneId): Long? =
    if (stampMs <= 0) {
        null
    } else {
        Instant.ofEpochMilli(stampMs).atZone(zone).toLocalDate()
            .plusDays(1).atStartOfDay(zone).toInstant().toEpochMilli()
    }

/**
 * Which of the snapshot's time-bound figures a PHONE widget may still present as current — decided
 * by the deadlines the wrist uses ([wearDeadlines]), so the two surfaces never disagree about which
 * figures are today's.
 *
 * [day] governs readiness, the dose tally and checklist, and the day plan; [water] the hydration
 * total; [latestReading] the head reading ([staleReadingNote]). Glance renders only when asked, and a
 * phone that cannot reach DossierMD stops rebuilding, so without this the Meds widget went on showing
 * yesterday's "✓" rows and "1/1" the next morning — which reads as today's dose already taken, on the
 * surface people tick their doses off on.
 */
data class WidgetFreshness(val day: Boolean, val water: Boolean, val latestReading: Boolean = false)

fun widgetFreshness(snapshot: WidgetSnapshot, nowMs: Long, zone: ZoneId): WidgetFreshness {
    val deadlines = wearDeadlines(snapshot, zone)
    return WidgetFreshness(
        day = standsAt(deadlines.doses, nowMs),
        water = standsAt(deadlines.water, nowMs),
        latestReading = standsAt(deadlines.latestReading, nowMs),
    )
}

/** What the Latest-readings widget says of a head reading whose day has passed. */
internal const val NO_RECENT_READING = "No recent reading"

/**
 * What the Latest-readings widget says under its head figure when that figure may no longer stand as
 * the current reading, or null when it may.
 *
 * The widget shows no time, so an hours-old glucose drawn as the headline read as the glucose now —
 * during an outage with no local CGM feed it stayed there all day. When [vitalKey] is the snapshot's
 * latest reading and that reading is past its deadline ([WidgetFreshness.latestReading] — a glucose's
 * 30 minutes, any other reading's day), the figure is shown muted with when it was taken: "at 09:12"
 * ([clock], the user's own time format) when that was today in [zone], else [NO_RECENT_READING]. The
 * wrist hides the slot instead, having no room for the time.
 */
fun staleReadingNote(
    snapshot: WidgetSnapshot,
    vitalKey: String,
    nowMs: Long,
    zone: ZoneId,
    clock: (LocalTime) -> String,
): String? {
    if (vitalKey != snapshot.latestReadingMetric || widgetFreshness(snapshot, nowMs, zone).latestReading) return null
    val taken = Instant.ofEpochMilli(snapshot.latestReadingAt).atZone(zone)
    val today = Instant.ofEpochMilli(nowMs).atZone(zone).toLocalDate()
    return if (snapshot.latestReadingAt > 0 && taken.toLocalDate() == today) {
        "at ${clock(taken.toLocalTime())}"
    } else {
        NO_RECENT_READING
    }
}

/**
 * The next instant after [nowMs] at which [widgetFreshness] changes, or null when nothing the widgets
 * show will go stale by time alone. The widgets have no clock of their own, so this is when they
 * must be asked to render again.
 */
fun nextWidgetDeadline(snapshot: WidgetSnapshot, nowMs: Long, zone: ZoneId, lockDueAtMs: Long? = null): Long? {
    val deadlines = wearDeadlines(snapshot, zone)
    // [staleReadingNote] names a glucose's time only until the day it was taken ends.
    val latestDayEnd = endOfDay(snapshot.latestReadingAt, builtZone(snapshot, zone))
    return listOfNotNull(deadlines.doses, deadlines.water, deadlines.latestReading, latestDayEnd, lockDueAtMs)
        .filter { it > nowMs }.minOrNull()
}

/** A figure may be shown at [nowMs]: it is dated, and its [deadline] has not arrived. */
private fun standsAt(deadline: Long?, nowMs: Long): Boolean = deadline != null && nowMs < deadline

/**
 * This snapshot with one more dose of [supplementId] counted in — what a widget tap leaves on the
 * tile when the rebuild that would have confirmed it did not land.
 *
 * Counted as the rebuild counts it, from the row's own [MedSnap.dosesToday] / [MedSnap.perDay]: the
 * row is ticked off only when this was its last dose due today (the others taken or skipped), and the tally moves only for a
 * regimen with a daily target. A row whose progress is unknown is left as it is — ticking it off on
 * a guess would show a twice-daily dose as done after the first. The next rebuild that read the doses
 * after [countedAt] — when the write was answered — replaces all of it (the `applyGlucoseReading`
 * precedent), so the server's figure has the last word; an older one keeps the count
 * ([WidgetSnapshot.localDoses]).
 */
fun WidgetSnapshot.withDoseLogged(supplementId: String, countedAt: Long = System.currentTimeMillis()): WidgetSnapshot {
    val row = meds.firstOrNull { it.id == supplementId } ?: return this
    val before = row.dosesToday ?: return this
    val logged = row.copy(dosesToday = before + 1, taken = before + 1 + row.skippedToday >= (row.perDay ?: 1))
    return copy(
        meds = meds.map { if (it.id == supplementId) logged else it },
        doses = doses?.let { if (before < (row.perDay ?: 0)) it.copy(taken = it.taken + 1) else it },
        localDoses = localDoses.orEmpty() + (supplementId to countedAt),
    )
}

/** What a widget may show right now. */
enum class WidgetMode {
    /** Normal home-screen rendering. */
    FULL,

    /** On the lock screen without opt-in: counts and scores only, never a name or a value. */
    REDACTED,

    /** On the lock screen while the app lock is shut: show nothing at all. */
    LOCKED,
}

/**
 * The single place that decides how much a widget may reveal.
 *
 * The home screen sits behind the phone's own lock, so a widget there keeps its last values while
 * the app lock is shut ([appLockShut]); it only stops writing ([canWriteFromWidget]). On the lock
 * screen a shut app lock hides everything, whatever the lock-screen detail switch says.
 *
 * @param lockArmed either app lock is enabled (read from DataStore — NOT the `TokenStore.lockMode`
 *   volatile, which is primed only by `MainViewModel.restore()` and is therefore always false in a
 *   headless widget process).
 * @param hasSession a usable token exists; a background timeout can expire while it is still live.
 * @param lockDueAtMs persisted background deadline, shared with headless writes. Twin: iOS WidgetSnapshot.
 * @param onKeyguard the host is the lock screen (`WIDGET_CATEGORY_KEYGUARD`).
 * @param lockScreenDetail full detail is allowed on the lock screen (on by default; the user can
 *   turn it off in Settings to fall back to counts only).
 */
// Android reads the live in-process token: no record with a live session means foreground unlock.
// iOS extensions have no live-token proof and additionally require a deadline/foreground lease in
// ios/DossierMDWidgetsShared/WidgetSnapshot.swift `mode(at:)`; its app-side gate matches this one.
fun widgetMode(
    lockArmed: Boolean,
    hasSession: Boolean,
    onKeyguard: Boolean,
    lockScreenDetail: Boolean,
    lockDueAtMs: Long? = null,
    nowMs: Long = System.currentTimeMillis(),
    lockDeadline: AppLockDeadline? = null,
    clock: LockClock? = null,
): WidgetMode = when {
    onKeyguard && appLockShut(lockArmed, hasSession, lockDueAtMs, nowMs, lockDeadline, clock) -> WidgetMode.LOCKED
    onKeyguard && !lockScreenDetail -> WidgetMode.REDACTED
    else -> WidgetMode.FULL
}

/**
 * Whether a widget's host category (flags; 0 when unknown) may be the lock screen. The system stamps
 * the home screen's on every widget it binds, so a widget without one gets the stricter rendering.
 */
internal fun hostIsKeyguard(category: Int): Boolean =
    category and AppWidgetProviderInfo.WIDGET_CATEGORY_HOME_SCREEN == 0 ||
        category and AppWidgetProviderInfo.WIDGET_CATEGORY_KEYGUARD != 0

/** An app lock is armed and nobody has unlocked since it fell due. */
fun appLockShut(
    lockArmed: Boolean,
    hasSession: Boolean,
    lockDueAtMs: Long? = null,
    nowMs: Long = System.currentTimeMillis(),
    lockDeadline: AppLockDeadline? = null,
    clock: LockClock? = null,
): Boolean = lockArmed && (!hasSession || (lockDueAtMs != null && nowMs >= lockDueAtMs) ||
    (lockDeadline != null && (clock == null || lockDeadline.isDue(clock))))

/**
 * The single place that decides whether a widget tap may WRITE: never while the app lock is shut,
 * though the home screen still shows the last values then ([widgetMode]).
 *
 * A live session AND an unexpired app-lock deadline are required. Tokens can outlive the
 * background timeout until foreground clears them. Twin: iOS WidgetSnapshot.swift.
 */
fun canWriteFromWidget(
    lockArmed: Boolean,
    hasSession: Boolean,
    lockDueAtMs: Long? = null,
    nowMs: Long = System.currentTimeMillis(),
    lockDeadline: AppLockDeadline? = null,
    clock: LockClock? = null,
): Boolean = hasSession && !appLockShut(lockArmed, hasSession, lockDueAtMs, nowMs, lockDeadline, clock)

/** Twin: ios/DossierMDWidgetsShared/WidgetSnapshot.swift `appLockDueAt`. */
fun appLockDueAt(backgroundedAtMs: Long, timeoutMinutes: Int): Long =
    backgroundedAtMs + timeoutMinutes.coerceAtLeast(0) * 60_000L

/** "3 reminders due" / "1 reminder due" — the redacted stand-in for a list of titles. */
fun redactedCount(n: Int, singular: String, plural: String, verb: String): String =
    "$n ${if (n == 1) singular else plural} $verb"
