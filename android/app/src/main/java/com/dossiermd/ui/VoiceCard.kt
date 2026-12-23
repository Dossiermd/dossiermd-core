package com.dossiermd.ui

import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.VoiceAction
import com.dossiermd.data.VoiceApplyOut
import com.dossiermd.data.VoiceApplyRequest
import com.dossiermd.data.VoiceFoodItem
import com.dossiermd.data.VoiceFoodItemIn
import com.dossiermd.data.VoiceIntentCandidate
import com.dossiermd.data.VoiceIntentOut
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import kotlin.math.floor
import kotlin.math.roundToLong

// The voice confirm card's PURE logic — labels, headlines, the editable row model, validation,
// the apply body and Undo. Kept out of the composable so the JVM tests (VoiceCardTest) pin it.
// TWIN: iOS `UI/VoiceCard.swift` ↔ web `web/src/lib/voice.ts` — the kind labels, headlines and
// the copy below are VERBATIM across all three; change them together. The draft's dose,
// selectSupplement, spokenCountNote and rescaleFoodItem twin web `web/src/lib/voiceDraft.ts`.

/** Voice-log labels + confirm-card copy. Twin of web `lib/voice.ts` and iOS `VoiceLabels`. */
object VoiceLabels {
    // ↔ web IntakeWizard.PrivateCreationNote ↔ iOS VoiceLabels.PRIVATE_CREATION
    const val PRIVATE_CREATION = "New items follow this family's privacy setting."
    /** Every kind, in picker order, with its label. `unknown` is never offered in the picker. */
    val KIND_LABELS: List<Pair<String, String>> = listOf(
        "supplement" to "Supplement / medication",
        "measurement" to "Measurement",
        "water" to "Water",
        "sleep" to "Sleep",
        "dose" to "Dose",
        "journal" to "Mood & journal",
        "symptom" to "Symptom",
        "food" to "Food",
        "exercise" to "Exercise",
        "unknown" to "Not recognised",
    )

    /** The kinds a row can be switched to with the Type picker. */
    val LOGGABLE_KINDS: List<String> = KIND_LABELS.map { it.first }.filter { it != "unknown" }

    fun kindLabel(kind: String): String =
        KIND_LABELS.firstOrNull { it.first == kind }?.second ?: "Not recognised"

    const val UNKNOWN_FALLBACK =
        "I didn't catch a loggable action — try rephrasing, e.g. “I took my vitamin D”, " +
            "“weight is 82 kilos”, or “slept 7 hours”."
    const val LOW_CONFIDENCE = "Low confidence — please double-check this."
    const val FOOD_NOT_FOUND = "Not found — remove it, or add it from the food diary"
    const val OFFLINE = "Voice logging needs a connection. You can still log from the quick-log buttons."
    const val NO_ON_DEVICE =
        "Speech recognition on this phone would send your voice to the internet, so it's switched off. " +
            "Type your log instead."
    const val JOURNAL_SAVED = "Added to your journal"
    const val FUTURE_TIME = "That time is in the future."
    const val TOO_FAR_BACK = "Voice can only log things from the last 30 days."
    const val CONFIRM = "Confirm & log"
    const val SAVE_ANYWAY = "Save anyway"

    /** A couple of spoken examples, shown under the type-instead field. */
    const val EXAMPLES = "e.g. \"I took my vitamin D\", \"weight is 82 kilos\", \"slept 7 hours\""

    /** The line an `unknown` row shows: the server's own explanation (a deliberate refusal
     *  explains itself), else the rephrase hint. */
    fun unknownText(summary: String): String = summary.trim().ifEmpty { UNKNOWN_FALLBACK }

    /** Whether a row carries the "double-check this" note. */
    fun lowConfidence(kind: String, confidence: Double): Boolean = kind != "unknown" && confidence < 0.6

    /** Minutes → "7h 30m" / "8h" / "45m". */
    fun durationText(min: Int): String {
        val h = min / 60
        val m = min % 60
        return when {
            h > 0 && m > 0 -> "${h}h ${m}m"
            h > 0 -> "${h}h"
            else -> "${m}m"
        }
    }

    /** Metres → "5 km" / "3.1 mi", one decimal at most. */
    fun distanceText(metres: Double, imperial: Boolean): String {
        val v = metres / (if (imperial) METRES_PER_MILE else 1000.0)
        return "${trim((v * 10).roundToLong() / 10.0)} ${if (imperial) "mi" else "km"}"
    }

    /** The confirm-card row headline — what WILL be saved, recomputed from the (edited) row. */
    fun headline(a: VoiceAction, imperial: Boolean = false): String {
        val who = a.member_name
        return when (a.kind) {
            "supplement" -> {
                val dose = a.intake_dose.nonBlank()?.let { " · $it" }.orEmpty()
                "Log ${a.supplement_name.nonBlank() ?: "a supplement"}$dose for $who"
            }
            "measurement" -> {
                val label = a.custom_metric.nonBlank() ?: a.metric_type.nonBlank()?.let(::metricLabel) ?: "reading"
                val v = a.value?.let(::trim).orEmpty()
                val value = if (a.value2 != null) "$v/${trim(a.value2)}" else v
                val unit = a.unit.nonBlank()?.let { " $it" }.orEmpty()
                collapse("Log $label $value$unit for $who")
            }
            "water" -> collapse("Log ${a.value?.let(::trim).orEmpty()} ml of water for $who")
            "sleep" -> "Log ${durationText(a.duration_min ?: 0)} of sleep for $who"
            "dose" -> {
                val amount = a.dose_amount?.let { trim(it) + (a.dose_unit.nonBlank()?.let { u -> " $u" }.orEmpty()) + " " }
                "Log ${amount.orEmpty()}${a.dose_name.nonBlank() ?: "a dose"} for $who"
            }
            "journal" -> if (a.mood != null) "Log mood ${a.mood}/5 for $who" else "Add a journal note for $who"
            "symptom" -> {
                val label = a.symptom_kind.nonBlank()?.let(::episodeKindLabel) ?: "a symptom"
                "Log $label${a.severity?.let { " · $it/10" }.orEmpty()} for $who"
            }
            "food" -> {
                val meal = (a.meal.nonBlank() ?: "snack").replaceFirstChar { it.uppercase() }
                val n = a.food_items.size
                "Log $meal: $n ${if (n == 1) "item" else "items"} for $who"
            }
            "exercise" -> {
                val activity = activityLabelW(a.activity_type.nonBlank() ?: "other")
                val dist = a.distance_m?.let { " · ${distanceText(it, imperial)}" }.orEmpty()
                val mins = a.duration_min?.let { " · $it min" }.orEmpty()
                "Log $activity$dist$mins for $who"
            }
            else -> unknownText(a.summary)
        }
    }

    /** The primary button: "Save anyway" once a shown soft prompt was acknowledged (the
     *  [softSaveLabel] rule — the first tap only acknowledges), else "Confirm & log". */
    fun confirmLabel(anyPrompt: Boolean, acknowledged: Boolean): String =
        if (anyPrompt && acknowledged) SAVE_ANYWAY else CONFIRM

    /** The success line after a batch saves. */
    fun savedMessage(results: List<VoiceApplyOut>, replay: Boolean): String = when {
        replay -> "Already logged"
        results.isNotEmpty() && results.all { it.kind == "journal" } -> JOURNAL_SAVED
        results.size == 1 -> results.first().summary
        else -> "Logged ${results.size} items"
    }
}

internal const val METRES_PER_MILE = 1609.344

/** The resources whose created rows Undo can delete through their own DELETE (a journal merge
 *  is not undoable, so `journal` is deliberately absent). */
val VOICE_UNDO_RESOURCES = setOf("measurements", "supplements", "sleep", "doses", "episodes", "nutrition", "workouts")

/** (resource, id) of every row a batch created that Undo removes. */
fun voiceUndoTargets(results: List<VoiceApplyOut>): List<Pair<String, String>> =
    results.filter { it.resource in VOICE_UNDO_RESOURCES }.flatMap { r -> r.created_ids.map { r.resource to it } }

/** A voice request that failed because the server couldn't be reached (a transport failure, not
 *  an HTTP answer). Voice needs the server to parse, so this reads as "offline". */
fun isVoiceOffline(e: Throwable): Boolean = e is java.io.IOException

private fun String?.nonBlank(): String? = this?.trim()?.takeIf { it.isNotEmpty() }

private fun collapse(s: String): String = s.replace(Regex("\\s+"), " ").trim()

// ── The editable row ────────────────────────────────────────────────────────

/** One food line on the card. `nutrients` null = NOT FOUND (blocks Confirm while the row is
 *  checked); `kcal` edits the stored calories. */
data class VoiceFoodDraft(
    val name: String,
    val quantity: String,
    val unit: String,
    val kcal: String,
    val nutrients: Map<String, Double?>?,
    val confidence: Double?,
    /** Last valid quantity the nutrients are scaled to. ↔ web FoodItemDraft ↔ iOS VoiceFoodDraft. */
    val nutrientQuantity: Double? = null,
)

/** Scale nutrients/kcal while retaining their basis through invalid or incomplete raw text.
 *  ↔ web lib/voiceDraft.ts rescaleFoodItem ↔ iOS UI/VoiceCard.swift rescaleFoodItem. */
fun rescaleFoodItem(item: VoiceFoodDraft, quantity: String): VoiceFoodDraft {
    val prev = item.nutrientQuantity ?: parseNumber(item.quantity)
    val next = parseNumber(quantity)
    val known = item.nutrients
    if (known == null || prev == null || next == null || prev <= 0 || next <= 0) {
        return item.copy(quantity = quantity, nutrientQuantity = prev)
    }
    val factor = next / prev
    val nutrients = known.mapValues { (_, value) -> value?.times(factor) }
    return item.copy(quantity = quantity, nutrientQuantity = next, nutrients = nutrients,
        kcal = nutrients["calories"]?.let { formatDecimalInput(floor(it + 0.5)) }.orEmpty())
}

/** One confirm-card row: a proposed action as the user is editing it. Numbers stay text until
 *  save so a half-typed "82," never snaps back. `date`/`time` blank = now. */
data class VoiceDraft(
    val key: Int,
    val kind: String,
    val checked: Boolean,
    val confidence: Double,
    val summary: String,
    val memberId: String,
    val memberName: String,
    val date: String = "",
    val time: String = "",
    val supplementId: String? = null,
    val candidates: List<VoiceIntentCandidate> = emptyList(),
    val supplementName: String = "",
    val dose: String = "",
    val spokenCount: Int? = null,
    val metricType: String = "",
    val customMetric: String = "",
    val value: String = "",
    val value2: String = "",
    val unit: String = "",
    val hours: String = "",
    val minutes: String = "",
    val nightOf: String = "",
    val doseKind: String? = null,
    val doseName: String = "",
    val doseAmount: String = "",
    val doseUnit: String = "",
    val mood: Int? = null,
    val tags: List<String> = emptyList(),
    val journalText: String = "",
    val symptomKind: String = "",
    val severity: Int? = null,
    val ongoing: Boolean = true,
    val meal: String = "snack",
    val foodItems: List<VoiceFoodDraft> = emptyList(),
    val activityType: String = "other",
    val exerciseMinutes: String = "",
    val distance: String = "",
) {
    val isBp: Boolean get() = kind == "measurement" && metricType == "blood_pressure"

    /** A supplement row bound to a regimen item stays with its person — that item's id would
     *  404 for anyone else. */
    val personLocked: Boolean get() = kind == "supplement" && supplementId != null

    val sleepMinutes: Int get() = voiceSleepMinutes(hours, minutes) ?: 0
}

/** The rows for a parse — `actions` (older servers: the top-level single action). */
fun voiceDrafts(out: VoiceIntentOut, zone: ZoneId, today: LocalDate, imperial: Boolean): List<VoiceDraft> {
    val actions = out.actions.orEmpty().ifEmpty { listOf(topLevelAction(out)) }
    return actions.mapIndexed { i, a -> voiceDraft(a, i, zone, today, imperial) }
}

private fun topLevelAction(o: VoiceIntentOut) = VoiceAction(
    kind = o.kind, confidence = o.confidence, summary = o.summary, member_id = o.member_id,
    member_name = o.member_name, reason = o.reason, occurred_at = o.occurred_at,
    supplement_id = o.supplement_id, supplement_name = o.supplement_name, candidates = o.candidates,
    intake_dose = o.intake_dose, spoken_count = o.spoken_count,
    metric_type = o.metric_type, custom_metric = o.custom_metric, value = o.value, value2 = o.value2,
    unit = o.unit, duration_min = o.duration_min, night_of = o.night_of, dose_kind = o.dose_kind,
    dose_name = o.dose_name, dose_amount = o.dose_amount, dose_unit = o.dose_unit, mood = o.mood,
    journal_tags = o.journal_tags.orEmpty(), journal_text = o.journal_text, symptom_kind = o.symptom_kind,
    severity = o.severity, ongoing = o.ongoing, meal = o.meal, food_items = o.food_items.orEmpty(),
    activity_type = o.activity_type, distance_m = o.distance_m,
)

private val HHMM: DateTimeFormatter = DateTimeFormatter.ofPattern("HH:mm")

/** A proposed action → its editable row, dates shown in [zone] (the account zone). */
fun voiceDraft(a: VoiceAction, key: Int, zone: ZoneId, today: LocalDate, imperial: Boolean): VoiceDraft {
    val at = a.occurred_at?.let { runCatching { OffsetDateTime.parse(it).atZoneSameInstant(zone) }.getOrNull() }
    val water = a.kind == "water"
    val duration = a.duration_min
    return VoiceDraft(
        key = key,
        kind = a.kind,
        checked = a.kind != "unknown",
        confidence = a.confidence,
        summary = a.summary,
        memberId = a.member_id,
        memberName = a.member_name,
        date = at?.toLocalDate()?.toString().orEmpty(),
        time = at?.toLocalTime()?.format(HHMM).orEmpty(),
        supplementId = a.supplement_id ?: a.candidates.firstOrNull()?.supplement_id,
        candidates = a.candidates,
        supplementName = a.supplement_name.orEmpty(),
        dose = a.intake_dose.orEmpty(),
        spokenCount = a.spoken_count,
        metricType = a.metric_type ?: if (water) "other" else "",
        customMetric = a.custom_metric ?: if (water) "hydration" else "",
        value = a.value?.let { formatDecimalInput(it) }.orEmpty(),
        value2 = a.value2?.let { formatDecimalInput(it) }.orEmpty(),
        unit = a.unit ?: if (water) "ml" else "",
        hours = if (a.kind == "sleep" && duration != null) (duration / 60).toString() else "",
        minutes = if (a.kind == "sleep" && duration != null) (duration % 60).toString() else "",
        nightOf = if (a.kind == "sleep") a.night_of ?: today.minusDays(1).toString() else "",
        doseKind = a.dose_kind,
        doseName = a.dose_name.orEmpty(),
        doseAmount = a.dose_amount?.let { formatDecimalInput(it) }.orEmpty(),
        doseUnit = a.dose_unit.orEmpty(),
        mood = a.mood,
        tags = a.journal_tags,
        journalText = a.journal_text.orEmpty(),
        symptomKind = a.symptom_kind.orEmpty(),
        severity = a.severity,
        ongoing = a.ongoing ?: true,
        meal = a.meal ?: "snack",
        foodItems = a.food_items.map(::foodDraft),
        activityType = a.activity_type ?: "other",
        exerciseMinutes = if (a.kind == "exercise" && duration != null) duration.toString() else "",
        distance = a.distance_m?.let { formatDecimalInput(roundTo2(it / (if (imperial) METRES_PER_MILE else 1000.0))) }.orEmpty(),
    )
}

private fun roundTo2(v: Double): Double = (v * 100).roundToLong() / 100.0

private fun foodDraft(i: VoiceFoodItem) = VoiceFoodDraft(
    name = i.name,
    quantity = formatDecimalInput(i.quantity),
    unit = i.serving_unit.orEmpty(),
    kcal = i.nutrients?.get("calories")?.let { formatDecimalInput(roundTo2(it)) }.orEmpty(),
    nutrients = i.nutrients,
    confidence = i.confidence,
)

/** ↔ web lib/voiceDraft.ts selectSupplement ↔ iOS UI/VoiceCard.swift selectSupplement */
fun VoiceDraft.selectSupplement(id: String): VoiceDraft = copy(
    supplementId = id,
    dose = candidates.firstOrNull { it.supplement_id == id }?.intake_dose.orEmpty(),
)

/** Dose-field limit. ↔ iOS UI/VoiceCard.swift clampDose; web VoiceReviewCard maxLength. */
internal fun clampDose(s: String): String = s.take(120)

/** ↔ web lib/voiceDraft.ts spokenCountNote ↔ iOS UI/VoiceCard.swift spokenCountNote */
fun spokenCountNote(n: Int?): String? {
    if (n == null || n < 2) return null
    val count = when (n) { 2 -> "two"; 3 -> "three"; else -> n.toString() }
    val repeat = if (n == 2) "if you took both" else "for each one you took"
    return "You said $count — this logs one dose. Log it again $repeat."
}

/** The Type picker: switch a misheard kind. Keeps the person and the time; every kind field
 *  starts blank (with the kind's own defaults). A manual choice needs no low-confidence note. */
fun VoiceDraft.withKind(kind: String, today: LocalDate): VoiceDraft {
    val water = kind == "water"
    return VoiceDraft(
        key = key,
        kind = kind,
        checked = kind != "unknown",
        confidence = 1.0,
        summary = "",
        memberId = memberId,
        memberName = memberName,
        date = date,
        time = time,
        metricType = if (water) "other" else "",
        customMetric = if (water) "hydration" else "",
        unit = if (water) "ml" else "",
        nightOf = if (kind == "sleep") today.minusDays(1).toString() else "",
    )
}

/** The row as the action it will save — what the headline describes. */
fun VoiceDraft.toAction(imperial: Boolean): VoiceAction {
    val custom = metricType == "other"
    return VoiceAction(
        kind = kind,
        confidence = confidence,
        summary = summary,
        member_id = memberId,
        member_name = memberName,
        supplement_name = candidates.firstOrNull { it.supplement_id == supplementId }?.name
            ?: supplementName.trim().ifEmpty { null },
        intake_dose = if (kind == "supplement") dose.trim().ifEmpty { null } else null,
        metric_type = metricType.ifEmpty { null },
        custom_metric = if (custom) customMetric.trim().ifEmpty { null } else null,
        value = parseNumber(value),
        value2 = if (isBp) parseNumber(value2) else null,
        unit = unit.trim().ifEmpty { null },
        duration_min = when (kind) {
            "sleep" -> sleepMinutes
            "exercise" -> exerciseMinutes.trim().toIntOrNull()
            else -> null
        },
        dose_name = doseName.trim().ifEmpty { null },
        dose_amount = parseNumber(doseAmount),
        dose_unit = doseUnit.trim().ifEmpty { null },
        mood = mood,
        symptom_kind = symptomKind.trim().ifEmpty { null },
        severity = severity,
        meal = meal,
        food_items = foodItems.map { VoiceFoodItem(name = it.name) },
        activity_type = activityType,
        distance_m = distanceMetres(imperial),
    )
}

/** The typed distance (km or mi, per the unit system) in metres; null when blank. */
fun VoiceDraft.distanceMetres(imperial: Boolean): Double? =
    parseNumber(distance)?.let { it * (if (imperial) METRES_PER_MILE else 1000.0) }

/** TWIN: web voiceDraft.draftProblems ↔ iOS VoiceCard.measurementProblem. */
fun VoiceDraft.measurementProblem(): String? =
    if (kind != "measurement" || metricType.isEmpty()) null
    else measurementDraftError(metricType, value, if (isBp) value2 else null, unit)?.message

/** Blank means the usual dose. TWIN: web voiceDraft.doseAmountProblem ↔ iOS VoiceCard.doseAmountProblem. */
fun VoiceDraft.doseAmountProblem(): String? {
    if (doseAmount.isBlank()) return null
    val amount = parseNumber(doseAmount) ?: return DECIMAL_HINT
    return if (amount <= 0) "Enter a positive amount." else null
}

/** Whether the row has everything its kind needs. An unknown row is never loggable. */
fun VoiceDraft.valid(): Boolean = when (kind) {
    "supplement" -> supplementId != null || supplementName.isNotBlank()
    "measurement" -> {
        val v = parseNumber(value)
        metricType.isNotEmpty() && v != null &&
            (metricType != "other" || customMetric.isNotBlank()) &&
            (!isBp || parseNumber(value2) != null) &&
            measurementProblem() == null
    }
    "water" -> (parseNumber(value) ?: 0.0) > 0
    "sleep" -> voiceSleepMinutes(hours, minutes) != null && nightOf.isNotBlank()
    "dose" -> doseName.isNotBlank() && doseAmountProblem() == null
    "journal" -> mood != null || journalText.isNotBlank() || tags.isNotEmpty()
    "symptom" -> symptomKind.isNotBlank()
    "food" -> foodItems.isNotEmpty() && foodItems.all { it.nutrients != null && it.name.isNotBlank() && (parseNumber(it.quantity) ?: 0.0) > 0 && (it.kcal.isBlank() || parseNumber(it.kcal) != null) }
    "exercise" -> (distance.isBlank() || (parseNumber(distance)?.let { it > 0 } == true)) &&
        ((exerciseMinutes.trim().toIntOrNull() ?: 0) > 0 || (parseNumber(distance) ?: 0.0) > 0)
    else -> false
}

/** When the row happened, as an ISO instant; null = now. A date without a time is midday that
 *  day (today: now); a time without a date is today. Sleep is dated by [VoiceDraft.nightOf]. */
fun VoiceDraft.occurredAtIso(zone: ZoneId, nowMs: Long): String? {
    if (kind == "sleep") return null
    return occurredInstant(zone, nowMs)?.toString()
}

private fun VoiceDraft.occurredInstant(zone: ZoneId, nowMs: Long): Instant? {
    val d = date.trim()
    val t = time.trim()
    if (d.isEmpty() && t.isEmpty()) return null
    val today = Instant.ofEpochMilli(nowMs).atZone(zone).toLocalDate()
    val day = if (d.isEmpty()) today else runCatching { LocalDate.parse(d) }.getOrNull() ?: return null
    val clock = when {
        t.isNotEmpty() -> runCatching { LocalTime.parse(t) }.getOrNull() ?: return null
        day == today -> return null
        else -> LocalTime.NOON
    }
    return ZonedDateTime.of(day, clock, zone).toInstant()
}

/** Why the row's date/time can't be saved, or null. Checked BEFORE calling the server, which
 *  rejects a future time and anything more than 30 days back. */
fun VoiceDraft.whenError(zone: ZoneId, nowMs: Long): String? {
    val now = Instant.ofEpochMilli(nowMs)
    if (kind == "sleep") {
        val night = runCatching { LocalDate.parse(nightOf.trim()) }.getOrNull() ?: return null
        val today = now.atZone(zone).toLocalDate()
        return when {
            night.isAfter(today) -> VoiceLabels.FUTURE_TIME
            night.isBefore(today.minusDays(30)) -> VoiceLabels.TOO_FAR_BACK
            else -> null
        }
    }
    val at = occurredInstant(zone, nowMs) ?: return null
    return when {
        at.isAfter(now) -> VoiceLabels.FUTURE_TIME
        at.isBefore(now.minusSeconds(30L * 86_400)) -> VoiceLabels.TOO_FAR_BACK
        else -> null
    }
}

/** A measurement row's soft confirm (swapped BP, big jump / unit slip), or null — the SAME
 *  twins the log dialogs run ([measurementSoftPrompt]). [prev] is the series' own newest reading. */
fun VoiceDraft.softPrompt(prev: MeasurementOut?, zone: ZoneId, nowMs: Long): String? {
    if (kind != "measurement" || metricType.isEmpty() || measurementProblem() != null) return null
    val atMs = occurredInstant(zone, nowMs)?.toEpochMilli() ?: nowMs
    return measurementSoftPrompt(
        metricType, parseNumber(value), if (isBp) parseNumber(value2) else null, unit, prev, atMs, value,
    )
}

/** The confirmed row → the apply body. [tz] is the zone name sent on the parse too. */
fun VoiceDraft.toApplyRequest(zone: ZoneId, tz: String, nowMs: Long, imperial: Boolean): VoiceApplyRequest {
    val base = VoiceApplyRequest(
        kind = kind,
        member_id = memberId,
        occurred_at = occurredAtIso(zone, nowMs),
        tz = tz,
    )
    return when (kind) {
        "supplement" -> base.copy(
            supplement_id = supplementId,
            intake_dose = dose.trim().ifEmpty { null },
            supplement_name = if (supplementId == null) supplementName.trim().ifEmpty { null } else null,
        )
        "measurement", "water" -> base.copy(
            metric_type = metricType,
            custom_metric = if (metricType == "other") customMetric.trim().ifEmpty { null } else null,
            value = parseNumber(value),
            value2 = if (isBp) parseNumber(value2) else null,
            unit = unit.trim().ifEmpty { null },
        )
        "sleep" -> base.copy(duration_min = sleepMinutes, night_of = nightOf.trim())
        "dose" -> base.copy(
            dose_kind = doseKind,
            dose_name = doseName.trim(),
            dose_amount = parseNumber(doseAmount),
            dose_unit = doseUnit.trim().ifEmpty { null },
        )
        "journal" -> base.copy(
            mood = mood,
            journal_tags = tags,
            journal_text = journalText.trim().ifEmpty { null },
        )
        "symptom" -> base.copy(symptom_kind = symptomKind.trim(), severity = severity, ongoing = ongoing)
        "food" -> base.copy(
            meal = meal,
            food_items = foodItems.mapNotNull { it.toItemIn() },
        )
        "exercise" -> base.copy(
            activity_type = activityType,
            duration_min = exerciseMinutes.trim().toIntOrNull(),
            distance_m = distanceMetres(imperial),
        )
        else -> base
    }
}

/** A dictated note that could not be sealed; its message is [JOURNAL_KEY_LOCKED]. Nothing was sent.
 *  TWIN: iOS UI/VoiceCard.swift `JournalKeyLocked`. */
internal class JournalKeyLockedException : IllegalStateException(JOURNAL_KEY_LOCKED)

/**
 * Whose key seals this row's dictated note, or null when it is not sealed: [journalSealAuthor] for
 * the row's person. A person the roster has not resolved is treated as sealed when the row is for
 * the user's own record, so the note cannot go in plain.
 * TWIN: iOS UI/VoiceCard.swift `voiceJournalSealAuthor`.
 */
internal fun voiceJournalSealAuthor(
    memberId: String,
    members: List<com.dossiermd.data.MemberDto>,
    userId: String,
    selfMemberId: String?,
): String? {
    val member = members.firstOrNull { it.id == memberId }
    if (member != null) return journalSealAuthor(member, userId)
    return if (memberId == selfMemberId) userId else null
}

/** The calendar day a journal row lands on: its own date and time, else now, in the parse's zone.
 *  TWIN: iOS UI/VoiceCard.swift `journalDayIso`. */
internal fun VoiceDraft.journalDayIso(zone: ZoneId, nowMs: Long): String =
    (occurredInstant(zone, nowMs) ?: Instant.ofEpochMilli(nowMs)).atZone(zone).toLocalDate().toString()

/** The day's prose with a dictated note added, joined the way the server joins unsealed prose. */
internal fun joinedJournalText(dayText: String, note: String): String =
    if (dayText.isBlank()) note.trim() else "${dayText.trim()}\n\n${note.trim()}"

/** Whether this row's note must leave sealed under [sealAuthorUserId]'s journal key. */
internal fun VoiceApplyRequest.needsJournalSeal(sealAuthorUserId: String?): Boolean =
    kind == "journal" && sealAuthorUserId != null && !journal_text.isNullOrBlank() && encrypted_text.isNullOrBlank()

/**
 * A dictated journal note is sealed exactly as a typed one is (`JournalScreen`): for
 * [sealAuthorUserId]'s own unshared journal ([journalSealAuthor]) the text leaves as
 * `encrypted_text`, under the same key and authenticated data, and `journal_text` is left out. With
 * the journal key unavailable it throws [JournalKeyLockedException] and the text is never sent in
 * plain. [occurredAtIso] pins the day the server files it under to the day it was sealed for.
 *
 * The server cannot append to sealed prose: a sealed request REPLACES the day's prose. So the
 * request carries the day's WHOLE text, [dayText] (what the day already holds) with the note
 * added, bound to [entryId] once the day has an entry. [sealDictatedNotes] supplies both.
 * Mood and tags carry no prose and are untouched. [seal] is `VaultCustody.encryptJournalText`.
 * TWIN: iOS UI/VoiceCard.swift `sealedJournal` ↔ web lib/api.ts `sealVoiceJournalAction`.
 */
internal fun VoiceApplyRequest.sealedJournal(
    familyId: String,
    sealAuthorUserId: String?,
    entryDayIso: String,
    occurredAtIso: String,
    dayText: String = "",
    entryId: String? = null,
    seal: (authorUserId: String, entryDayIso: String, text: String, familyId: String, entryId: String?) -> String? =
        { author, day, text, family, entry ->
            com.dossiermd.security.VaultCustody.encryptJournalText(author, day, text, familyId = family, entryId = entry)
        },
): VoiceApplyRequest {
    if (sealAuthorUserId == null || !needsJournalSeal(sealAuthorUserId)) return this
    val whole = joinedJournalText(dayText, journal_text.orEmpty())
    val sealed = seal(sealAuthorUserId, entryDayIso, whole, familyId, entryId) ?: throw JournalKeyLockedException()
    return copy(journal_text = null, encrypted_text = sealed, occurred_at = occurred_at ?: occurredAtIso)
}

/** What the voice card says when the day's journal could not be read or opened: sending the
 *  note alone would replace what the day already holds. Nothing was sent. */
internal const val VOICE_JOURNAL_DAY_UNREAD = "Couldn't open that day's journal, so your note wasn't added. Try again."

/** The day changed between reading it and saving the note onto it. TWIN: web VoiceAssistantDialog.tsx ↔ iOS UI/VoiceCard.swift. */
internal const val VOICE_JOURNAL_DAY_CHANGED = "The journal entry changed on another device. Nothing was saved."

/** The day a dictated note belongs to could not be read or opened; see [VOICE_JOURNAL_DAY_UNREAD]. */
internal class JournalDayUnreadException : IllegalStateException(VOICE_JOURNAL_DAY_UNREAD)

/**
 * Seal every dictated note bound for a private journal: [sealAuthors] names whose key per row
 * ([voiceJournalSealAuthor]) and [entryDays] the day each row lands on. For each such row the
 * day's entry is read LIVE ([dayEntry]) and opened, so the sealed request carries the day's whole
 * prose ([sealedJournal]); two notes for one day build on each other. A missing key throws
 * [JournalKeyLockedException]; a day that cannot be read or opened throws
 * [JournalDayUnreadException], or [LocalWriteRefusal] when trying again can't help. Either way nothing is sent, and rows with nothing to seal pass
 * through untouched. TWIN: iOS UI/VoiceCard.swift ↔ web lib/api.ts `sealVoiceJournalAction`.
 */
internal suspend fun sealDictatedNotes(
    requests: List<VoiceApplyRequest>,
    sealAuthors: List<String?>,
    entryDays: List<String>,
    familyId: String,
    occurredAtIso: String,
    hasKey: (String) -> Boolean = { com.dossiermd.security.VaultCustody.hasJournalKey(it) },
    dayEntry: suspend (memberId: String, dayIso: String) -> com.dossiermd.data.JournalEntryOut?,
): List<VoiceApplyRequest> {
    // (person, day) -> the prose that day holds so far, its entry id and that entry's revision.
    val held = HashMap<Pair<String, String>, Triple<String, String?, String?>>()
    return requests.mapIndexed { index, request ->
        val author = sealAuthors[index]?.takeIf { request.needsJournalSeal(it) } ?: return@mapIndexed request
        if (!hasKey(author)) throw JournalKeyLockedException()
        val day = entryDays[index]
        val slot = request.member_id to day
        val (dayText, entryId, revision) = held[slot] ?: run {
            val read = try {
                dayEntry(request.member_id, day)
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                throw JournalDayUnreadException()
            }
            val entry = read?.let { com.dossiermd.security.VaultCustody.decryptJournalEntry(it, familyId = familyId) }
            // It can't be opened, so it reads as empty: the note would replace it unseen.
            if (entry?.unreadable != null) throw LocalWriteRefusal(JournalUnreadableCopy.REFUSED)
            // Still sealed after opening: this device cannot read it, so it must not replace it.
            if (entry != null && entry.text.isEmpty() && !entry.encrypted_text.isNullOrBlank()) throw JournalDayUnreadException()
            Triple(entry?.text.orEmpty(), entry?.id, entry?.updated_at)
        }
        held[slot] = Triple(joinedJournalText(dayText, request.journal_text.orEmpty()), entryId, revision)
        request.sealedJournal(familyId, author, day, occurredAtIso, dayText = dayText, entryId = entryId)
            .copy(journal_expected_updated_at = revision)
    }
}

/** A found food line → its confirmed body: only KNOWN nutrient values ride (the server's
 *  `Nutrients` rejects null), and an edited kcal replaces the stored calories. */
private fun VoiceFoodDraft.toItemIn(): VoiceFoodItemIn? {
    val known = nutrients ?: return null
    val values = known.filterValues { it != null }.mapValues { it.value!! }.toMutableMap()
    parseNumber(kcal)?.let { values["calories"] = it }
    return VoiceFoodItemIn(
        name = name.trim(),
        quantity = parseNumber(quantity)?.takeIf { it > 0 } ?: 1.0,
        serving_unit = unit.trim().ifEmpty { null },
        nutrients = values,
        confidence = confidence,
    )
}
