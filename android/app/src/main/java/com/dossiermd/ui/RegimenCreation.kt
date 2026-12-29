package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AppGson
import com.dossiermd.data.RegimenDuplicateCandidate
import com.dossiermd.data.RegimenDuplicateReviewDetail
import com.dossiermd.data.RegimenIntentChangedDetail
import com.dossiermd.data.SupplementSpanOut
import com.dossiermd.data.offline.OfflinePolicy
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import com.dossiermd.ui.design.OutlinedTextField

// What the medication and supplement forms check before they save: the dose pair and a course's
// length, with the one field group for each, and the review of an entry the person already has. TWIN: web lib/regimenCreation.ts and
// components/RegimenDoseFields.tsx ↔ iOS UI/RegimenCreation.swift, on the same literal vectors
// (RegimenCreationTest). The dose rule is the server's `validate_regimen_dose`
// (app/services/supplement.py).

internal const val DOSE_NOT_KNOWN = "Dose not known"
/** The server's own sentence for a half-filled pair (422 `regimen_dose_invalid`). */
internal const val REGIMEN_DOSE_PROMPT = "Enter an amount and unit, or choose Dose not known."
internal const val COURSE_DAYS_REQUIRED = "Enter how many days the course lasts."

internal data class RegimenDose(val dose: Double?, val dose_unit: String?)

/** The pair to save: a positive amount with a unit, or two nulls when the dose isn't known. Null
 *  when it is neither, which holds Save. */
internal fun regimenDose(amount: String, unit: String, unknown: Boolean): RegimenDose? {
    if (unknown) return RegimenDose(null, null)
    val dose = parseAmount(amount)?.takeIf { it.isFinite() && it > 0 } ?: return null
    return unit.jsTrim().ifEmpty { null }?.let { RegimenDose(dose, it) }
}

/** A course's length in whole days, 1 to 9999: ASCII digits only. Null for anything else. */
internal fun parseCourseDays(raw: String): Int? =
    raw.jsTrim().takeIf { Regex("^[0-9]{1,4}$").matches(it) }?.toInt()?.takeIf { it > 0 }

/** The day a course's length counts from: the start of its latest period, so a course started again
 *  counts from that day and not from its first start. ISO dates; null when none is known. */
internal fun courseStart(startedOn: String?, spans: List<SupplementSpanOut>?): String? =
    spans.orEmpty().maxOfOrNull { it.started_on } ?: startedOn

/** Whole days from one ISO date to another, both counted, as the length field shows them. Empty when
 *  either is missing or the end is before the start. */
internal fun courseLength(started: String?, ended: String?): String {
    if (started == null || ended == null) return ""
    return runCatching {
        val days = java.time.temporal.ChronoUnit.DAYS.between(java.time.LocalDate.parse(started), java.time.LocalDate.parse(ended)) + 1
        if (days > 0) days.toString() else ""
    }.getOrDefault("")
}

/** The last day of a course of [days] started again on [today], the day of its own schedule. One
 *  whose planned start is still ahead begins then, as on the server. */
internal fun restartedCourseEnd(startedOn: String?, today: String, days: Int): String =
    java.time.LocalDate.parse(maxOf(startedOn ?: today, today)).plusDays((days - 1).toLong()).toString()

// ---- a possible duplicate -------------------------------------------------------------------

/** The fixed copy of the duplicate review. TWIN: web `DUPLICATE_REVIEW_COPY` ↔ iOS `DuplicateReviewCopy`. */
internal object DuplicateReviewCopy {
    fun createTitle(what: String) = "You already have $what. Add another?"
    const val RESTART_TITLE = "Start taking again?"
    fun person(name: String) = "For $name"
    const val PERSON_UNAVAILABLE = "Person unavailable. Try again."
    const val SUPPORT = "Use another entry for a different strength or course."
    const val VIEW = "View existing"
    const val ADD = "Add another"
    const val RESTART = "Start taking again"
    const val BACK = "Go back"
}
/** The server's 409 `regimen_intent_changed`: this attempt was already saved, with other details. */
internal const val REGIMEN_INTENT_CHANGED = "This entry was already saved with different details."

/** `detail` of DossierMD's own JSON 409, read from a PEEK of the body; null for anything else. */
internal fun conflictDetail(error: Throwable?): JsonObject? {
    if (!OfflinePolicy.isApiRejection(error, setOf(409))) return null
    return runCatching {
        JsonParser.parseString((error as retrofit2.HttpException).response()!!.errorBody()!!.source().peek().readUtf8())
            .asJsonObject.getAsJsonObject("detail")
    }.getOrNull()
}
private fun JsonObject.text(key: String): String? =
    get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString

/** `detail.code` of the same answer. */
internal fun conflictCode(error: Throwable?): String? = conflictDetail(error)?.text("code")

private const val DUPLICATE_CHANGED = "regimen_duplicate_review_changed"
private val DUPLICATE_CODES = setOf("regimen_duplicate_review_required", DUPLICATE_CHANGED)

/** The server compared the entry with the person's list before it stored anything: the write's key
 *  is not spent, and the same key sends the confirmation. */
internal fun isDuplicateRefusal(error: Throwable?): Boolean = conflictCode(error) in DUPLICATE_CODES

/** The unit an item is counted in now, from the refusal of a stock amount typed in another one (409
 *  `supply_unit_changed`). The server reads its receipt for the key before it compares the units, so
 *  nothing is stored under this key and it sends the checked amount. TWIN: web / iOS `supplyUnitNow`. */
internal fun supplyUnitNow(error: Throwable?): String? =
    conflictDetail(error)?.takeIf { it.text("code") == "supply_unit_changed" }?.text("unit")

/** The review a duplicate refusal asks for. Null when it is something else, carries no version to
 *  confirm with (an automated caller), or answers for another person or kind than was sent. */
internal fun duplicateReview(error: Throwable?, memberId: String?, kind: String?): RegimenDuplicateReviewDetail? {
    val detail = conflictDetail(error)?.takeIf { it.text("code") in DUPLICATE_CODES } ?: return null
    if (detail.text("member_id") != memberId || detail.text("kind") != kind || detail.text("review_version") == null ||
        detail.get("candidates")?.isJsonArray != true) return null
    return runCatching { AppGson.fromJson(detail, RegimenDuplicateReviewDetail::class.java) }.getOrNull()
}

/** The entry a 409 `regimen_intent_changed` names. */
internal fun savedRegimenEntry(error: Throwable?): RegimenIntentChangedDetail? {
    val detail = conflictDetail(error)?.takeIf { it.text("code") == "regimen_intent_changed" } ?: return null
    return RegimenIntentChangedDetail("regimen_intent_changed", detail.text("resource_id") ?: return null,
        detail.text("member_id") ?: return null)
}

/** [bodyJson] with the person's confirmation of [review], or without any. */
internal fun confirmingDuplicate(bodyJson: String, review: RegimenDuplicateReviewDetail?): String {
    val body = JsonParser.parseString(bodyJson).asJsonObject
    body.remove("confirm_duplicate"); body.remove("review_version")
    if (review != null) {
        body.addProperty("confirm_duplicate", true)
        body.addProperty("review_version", review.review_version)
    }
    return body.toString()
}

/** Sends a create or restart. When the entries it was confirmed against are gone there is nothing
 *  left to review, so it goes once more as an ordinary one. */
internal suspend fun <R> sendRegimen(bodyJson: String, send: suspend (String) -> R): R = try {
    send(bodyJson)
} catch (error: retrofit2.HttpException) {
    val detail = conflictDetail(error)
    val none = detail?.text("code") == DUPLICATE_CHANGED && detail.get("candidates")?.let { it.isJsonArray && it.asJsonArray.isEmpty } == true
    if (!none) throw error
    send(confirmingDuplicate(bodyJson, null))
}

/** "5 mg", or "Dose not known" for a missing or half-filled one. */
internal fun candidateAmount(c: RegimenDuplicateCandidate): String =
    if (c.dose != null && c.dose > 0 && !c.dose_unit.isNullOrEmpty()) "${formatDecimalInput(c.dose)} ${c.dose_unit}" else DOSE_NOT_KNOWN

/** What the title says the person already has: the name, with the amount when it is known. */
internal fun candidateTitle(c: RegimenDuplicateCandidate): String =
    candidateAmount(c).let { if (it == DOSE_NOT_KNOWN) c.name else "${c.name} $it" }

/** A course's dates in the account's format; null for an ongoing entry. */
internal fun candidateCourse(c: RegimenDuplicateCandidate, format: (String) -> String): String? = when {
    !c.is_course -> null
    !c.started_on.isNullOrEmpty() && !c.ended_on.isNullOrEmpty() -> "Course, ${format(c.started_on)} to ${format(c.ended_on)}"
    !c.started_on.isNullOrEmpty() -> "Course from ${format(c.started_on)}"
    else -> "Course"
}

/** The dose as the form holds it. */
internal data class DoseDraft(val amount: String = "", val unit: String = "", val unknown: Boolean = false) {
    fun parsed(): RegimenDose? = regimenDose(amount, unit, unknown)

    /** [parsed], or an old half-filled pair as it stands — for a body only compared or held as a draft. */
    fun asTyped(): RegimenDose = parsed() ?: RegimenDose(parseAmount(amount), unit.jsTrim().ifEmpty { null })
}

/** A stored, suggested or drafted dose in the form's shape, a half-filled pair included. [unknown]
 *  is for an item already saved without a dose; a new one is never answered for the person. */
internal fun doseDraft(dose: Double?, unit: String?, unknown: Boolean = false) =
    DoseDraft(dose?.let { formatDecimalInput(it) }.orEmpty(), unit.orEmpty(), unknown && dose == null && unit.isNullOrEmpty())

private fun doseAmountError(raw: String): String? {
    if (raw.isBlank()) return null
    val value = parseAmount(raw) ?: return "Enter a number using a dot or comma."
    return if (value <= 0) "Enter an amount above zero." else null
}

/** The one dose group: amount, unit and "Dose not known". Callers hold Save while
 *  [DoseDraft.parsed] is null. */
@Composable
internal fun RegimenDoseFields(value: DoseDraft, enabled: Boolean = true, onChange: (DoseDraft) -> Unit) {
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        DecimalField(
            value = value.amount, label = "Dose", onChange = { raw, _ -> onChange(value.copy(amount = raw)) },
            enabled = enabled && !value.unknown, error = doseAmountError(value.amount),
            modifier = Modifier.fillMaxWidth(),
        )
        // A new identity when the answer changes, so a cleared custom unit leaves "Other…".
        key(value.unknown) {
            DoseUnitPicker(value.unit, enabled = enabled && !value.unknown) { onChange(value.copy(unit = it)) }
        }
        ToggleRow(DOSE_NOT_KNOWN, value.unknown, enabled = enabled) { onChange(DoseDraft(unknown = it)) }
        // Always composed, so it is announced when half a dose is all there is.
        Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
            if (value.parsed() == null) MutedText(REGIMEN_DOSE_PROMPT)
        }
    }
}

/** A course's length. Callers hold Save while [parseCourseDays] is null. */
@Composable
internal fun CourseDaysField(value: String, enabled: Boolean = true, onChange: (String) -> Unit) {
    val invalid = parseCourseDays(value) == null
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        enabled = enabled,
        label = { Text("Course length (days)") },
        isError = invalid,
        supportingText = if (invalid) ({ Text(COURSE_DAYS_REQUIRED) }) else null,
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
        modifier = Modifier.fillMaxWidth().semantics { if (invalid) error(COURSE_DAYS_REQUIRED) },
    )
    MutedText("Reminders stop at the end of the course.")
}

/** Dose-unit picker: chips of common units (not a free-text field) + an "Other…" chip that
 *  reveals a field for a rare unlisted unit. */
@Composable
private fun DoseUnitPicker(
    value: String,
    enabled: Boolean = true,
    onChange: (String) -> Unit,
) {
    var custom by remember { mutableStateOf(value.isNotBlank() && value !in DOSE_UNITS) }
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text("Unit", style = MaterialTheme.typography.labelMedium)
        ChipRow(
            options = DOSE_UNITS.map { it to it } + ("__custom" to "Other…"),
            selected = if (custom) "__custom" else value,
            enabled = enabled,
        ) { picked ->
            if (picked == "__custom") {
                custom = true
                onChange("")
            } else {
                custom = false
                onChange(picked)
            }
        }
        if (custom) {
            OutlinedTextField(
                value = value,
                onValueChange = onChange,
                enabled = enabled,
                label = { Text("Custom unit") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}

/** A lost edit that the server refuses to replay. TWIN: web AddSupplementDialog edit `reviewCopy` / iOS UI/RegimenCreation.swift. */
internal const val REGIMEN_EDIT_SPENT = "This save can't be sent again. Close this form and check what was saved before you change it again."
