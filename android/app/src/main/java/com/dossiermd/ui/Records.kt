package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.AppGson
import com.dossiermd.data.RecordCreate
import com.dossiermd.data.RecordOut
import com.google.gson.JsonNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody

// Record date precision, vocabulary, status and coding twins.
// Twins: web `web/src/lib/records.ts` ↔ iOS `ios/DossierMD/UI/Records.swift` (same names, same copy).
// All three suites read ONE fixture, `tests/fixtures/record_dates_v1.json` (Android:
// RecordDatePrecisionTest.kt; iOS: RecordDatePrecisionTests.swift; web: records.test.ts).

object RecordCopy {
    const val PRECISION_DAY = "Date"
    const val PRECISION_YEAR = "Year only"
    const val PRECISION_UNKNOWN = "I don't know"
    const val APPROXIMATE = "Approximate"
    const val YEAR_FIELD = "Year"
    const val DATE_UNKNOWN = "Date unknown"
    const val AROUND = "Around"
    const val CHOOSE_CODE = "Choose a matching code"
    const val SAVE_FREE_TEXT = "Save as free text"
    const val CODING_ERROR = "Couldn't load coded suggestions. Try again, or save as free text."
    const val CODING_CHOICE_REQUIRED = "This name changed. Choose a matching code, or save as free text."
    const val INVALID_DATE = "Choose a valid date: a full date, a year between 1 and 9999, or I don't know. The end can't be before the start."
    const val YEAR_GROUP_UNKNOWN = "Date unknown"
}

/** day | year | unknown. A payload without a precision reads as day when it has a date. */
fun recordPrecision(precision: String?, day: String?): String =
    precision ?: if (!day.isNullOrEmpty()) "day" else "unknown"

private fun validYear(year: Int?): Int? = year?.takeIf { it in 1..9999 }

/** The record's start date label: "2015", "Around 2015", an account-formatted day ("~" when
 *  approximate) or "Date unknown". A year is never shown as a 1 January day. */
fun recordDateLabel(precision: String?, year: Int?, day: String?, approximate: Boolean = false): String =
    when (recordPrecision(precision, day)) {
        "year" -> validYear(year)?.let { y ->
            val text = y.toString().padStart(4, '0')
            if (approximate) "${RecordCopy.AROUND} $text" else text
        } ?: RecordCopy.DATE_UNKNOWN
        "day" -> if (day.isNullOrEmpty()) RecordCopy.DATE_UNKNOWN else (if (approximate) "~" else "") + fmtDate(day)
        else -> RecordCopy.DATE_UNKNOWN
    }

fun recordDateLabel(record: RecordOut): String =
    recordDateLabel(record.date_precision, record.occurred_year, record.occurred_on, record.occurred_on_approximate)

/** Start label plus " – " and the account-formatted end when one is set. */
fun recordDateRangeLabel(precision: String?, year: Int?, day: String?, approximate: Boolean, endedOn: String?): String {
    val start = recordDateLabel(precision, year, day, approximate)
    return if (endedOn.isNullOrEmpty()) start else "$start – ${fmtDate(endedOn)}"
}

fun recordDateRangeLabel(record: RecordOut): String = recordDateRangeLabel(
    record.date_precision, record.occurred_year, record.occurred_on, record.occurred_on_approximate, record.ended_on)

/** Where a record sits on a timeline: an exact day, a year group, or the "Date unknown" group. */
sealed class RecordDateGroup {
    data class Day(val date: String) : RecordDateGroup()
    data class Year(val year: Int) : RecordDateGroup()
    data object Unknown : RecordDateGroup()
}

fun recordDateGroup(precision: String?, year: Int?, day: String?): RecordDateGroup =
    when (recordPrecision(precision, day)) {
        "day" -> if (day.isNullOrEmpty()) RecordDateGroup.Unknown else RecordDateGroup.Day(day)
        "year" -> validYear(year)?.let { RecordDateGroup.Year(it) } ?: RecordDateGroup.Unknown
        else -> RecordDateGroup.Unknown
    }

fun recordDateGroup(record: RecordOut): RecordDateGroup = recordDateGroup(record.date_precision, record.occurred_year, record.occurred_on)

/** Sort key for "newest first" lists that hold all three precisions: days and years by their
 *  first characters (a year sorts as its own "YYYY", which a day of that year outranks), unknown last. */
fun recordSortKey(record: RecordOut): String = when (val group = recordDateGroup(record)) {
    is RecordDateGroup.Day -> group.date
    is RecordDateGroup.Year -> group.year.toString().padStart(4, '0')
    RecordDateGroup.Unknown -> ""
}

data class RecordVocabulary(val titleExample: String, val dateLabel: String, val statusFallback: String)

private val RECORD_VOCABULARY = mapOf(
    "condition" to RecordVocabulary("e.g. Type 2 diabetes", "Diagnosed", "Ongoing"),
    "allergy" to RecordVocabulary("e.g. Penicillin allergy", "First noticed", "Recorded allergy"),
    "intolerance" to RecordVocabulary("e.g. Lactose intolerance", "First noticed", "Recorded intolerance"),
    "procedure" to RecordVocabulary("e.g. Knee replacement", "Procedure date", "Procedure"),
    "note" to RecordVocabulary("e.g. Questions for my next appointment", "Note date", "Note"),
    "visit" to RecordVocabulary("e.g. Cardiology appointment", "Visit date", "Visit"),
    "incident" to RecordVocabulary("e.g. Fall at home", "Incident date", "Incident"),
    "family_history" to RecordVocabulary("e.g. Family history of asthma", "Recorded date", "Family history"),
    "medication" to RecordVocabulary("e.g. Amoxicillin", "Started", "Current"),
    "lab_result" to RecordVocabulary("e.g. Blood count", "Test date", "Test result"),
    "immunization" to RecordVocabulary("e.g. Flu vaccination", "Given", "Immunization"),
)

fun recordVocabulary(type: String): RecordVocabulary =
    RECORD_VOCABULARY[type] ?: RecordVocabulary("", "Date", type.replace('_', ' ').replaceFirstChar { it.uppercase() })

/** [today] is the account-zone ISO date ([today]). Notes and procedures never read "Active". */
fun recordStatus(type: String, endedOn: String?, details: Map<String, String>?, today: String): String {
    val ended = !endedOn.isNullOrEmpty() && endedOn <= today
    return when (type) {
        "condition", "allergy", "intolerance" -> if (ended) "Resolved" else recordVocabulary(type).statusFallback
        "medication" -> if (ended) "Ended" else "Current"
        "procedure" -> details?.get("outcome")?.trim()?.takeIf { it.isNotEmpty() } ?: "Procedure"
        else -> recordVocabulary(type).statusFallback
    }
}

fun recordStatus(record: RecordOut, today: String = com.dossiermd.ui.today()): String =
    recordStatus(record.record_type, record.ended_on, record.details, today)

/** The record types the catalogue picker can code (catalogue-backed). Twins: web
 *  `isCodeableRecordType`, iOS `isCodeableRecordType`. */
fun isCodeableRecordType(type: String): Boolean = type in setOf("condition", "allergy", "intolerance")

/** The editor's explicit coding decision. It never changes because a catalogue read failed. */
enum class RecordCoding(val wire: String) {
    PRESERVE("preserve"), REPLACE("replace"), CLEAR("clear"), CHOICE_REQUIRED("choice_required");
    companion object { fun of(wire: String): RecordCoding = entries.first { it.wire == wire } }
}

private fun normalTitle(value: String) = value.trim().replace(Regex("\\s+"), " ").lowercase(java.util.Locale.ROOT)

/** Renaming a coded record needs a deliberate choice; returning to the saved name keeps the code. */
fun codingAfterTitleEdit(state: RecordCoding, hasCode: Boolean, original: String, edited: String): RecordCoding {
    val same = normalTitle(original) == normalTitle(edited)
    return when (state) {
        RecordCoding.PRESERVE -> if (hasCode && !same) RecordCoding.CHOICE_REQUIRED else RecordCoding.PRESERVE
        RecordCoding.CHOICE_REQUIRED -> if (same) RecordCoding.PRESERVE else RecordCoding.CHOICE_REQUIRED
        else -> state
    }
}

/** The edit's coding as it will be sent: a replace whose picked concept was dropped (the title
 *  moved off it) is re-decided from the saved name; anything else is the person's decision. A coded
 *  record whose type the picker can't code is never cleared silently — only a rename asks.
 *  Twin: iOS `effectiveRecordCoding`. */
fun effectiveRecordCoding(state: RecordCoding, conceptSelected: Boolean, hasCode: Boolean, original: String, edited: String): RecordCoding =
    if (state == RecordCoding.REPLACE && !conceptSelected) codingAfterTitleEdit(RecordCoding.PRESERVE, hasCode, original, edited) else state

/** The editor's date model. [occurredYear] is the text the person typed; switching precision keeps
 *  every typed value, but only the selected precision's fields go on the wire. */
data class RecordFormState(
    val precision: String = "unknown",
    val occurredOn: String = "",
    val occurredYear: String = "",
    val approximate: Boolean = false,
    val endedOn: String = "",
)

/** A new record starts at "I don't know" (never today); an edit loads the record's resolved fields. */
fun recordFormState(record: RecordOut?): RecordFormState = if (record == null) RecordFormState() else RecordFormState(
    precision = recordPrecision(record.date_precision, record.occurred_on),
    occurredOn = record.occurred_on.orEmpty(),
    occurredYear = record.occurred_year?.toString().orEmpty(),
    approximate = record.occurred_on_approximate,
    endedOn = record.ended_on.orEmpty(),
)

/** Base-10 ASCII digits only, 1..9999 — "20.5", "+2015" and "2015 " are not years. */
fun parseRecordYear(text: String): Int? =
    if (text.isEmpty() || text.length > 4 || !text.all { it in '0'..'9' }) null else text.toInt().takeIf { it in 1..9999 }

/** [RecordCopy.INVALID_DATE] or null. Save stays disabled while this is non-null. */
fun recordDateError(state: RecordFormState): String? {
    val end = state.endedOn.trim()
    val bad = when (state.precision) {
        "day" -> state.occurredOn.isBlank() || (end.isNotEmpty() && end < state.occurredOn.trim())
        "year" -> parseRecordYear(state.occurredYear)?.let { year -> end.isNotEmpty() && end.take(4) < year.toString().padStart(4, '0') } ?: true
        else -> false
    }
    return if (bad) RecordCopy.INVALID_DATE else null
}

/** The five date keys exactly as the server takes them; unknown forces approximate false. */
data class RecordDates(
    val date_precision: String,
    val occurred_on: String?,
    val occurred_year: Int?,
    val occurred_on_approximate: Boolean,
    val ended_on: String?,
)

fun recordDates(state: RecordFormState): RecordDates = RecordDates(
    date_precision = state.precision,
    occurred_on = if (state.precision == "day") state.occurredOn.trim().ifEmpty { null } else null,
    occurred_year = if (state.precision == "year") parseRecordYear(state.occurredYear) else null,
    occurred_on_approximate = state.precision != "unknown" && state.approximate,
    ended_on = state.endedOn.trim().ifEmpty { null },
)

/** A create body's dates: always names its precision (a year needs it; a day/unknown matches the
 *  server's own derivation). */
fun RecordCreate.withDates(dates: RecordDates): RecordCreate = copy(
    date_precision = dates.date_precision, occurred_on = dates.occurred_on, occurred_year = dates.occurred_year,
    occurred_on_approximate = dates.occurred_on_approximate, ended_on = dates.ended_on,
)

private val DATE_KEYS = listOf("date_precision", "occurred_on", "occurred_year", "occurred_on_approximate", "ended_on")
private val CODING_KEYS = listOf("code_system", "code", "code_display")

/** The full editor's PATCH: every date key explicitly (nulls included), and the coding triad per
 *  [coding]: preserve omits it, clear sends three nulls, replace sends the chosen system/code/display
 *  (a replace without a code is a clear). Built by hand — Retrofit's Gson drops JsonNull members and
 *  serializeNulls must never be enabled globally. CHOICE_REQUIRED is not submittable. */
fun recordUpdateBody(record: RecordCreate, coding: RecordCoding): RequestBody {
    require(coding != RecordCoding.CHOICE_REQUIRED) { "A renamed coded record needs a coding choice" }
    val json = AppGson.toJsonTree(record.copy(details = withoutOnsetKeys(record.details))).asJsonObject
    for (key in CODING_KEYS) json.remove(key)
    // A set precision sends both onset keys (a deliberate clear is null + "unknown"); without
    // one the PATCH omits both, so an unrelated edit never touches the stored onset.
    if (record.onset_age_precision != null && !json.has("onset_age_years")) json.add("onset_age_years", JsonNull.INSTANCE)
    val precision = recordPrecision(record.date_precision, record.occurred_on)
    json.addProperty("date_precision", precision)
    for (key in DATE_KEYS.drop(1)) if (!json.has(key)) json.add(key, JsonNull.INSTANCE)
    if (precision == "unknown") json.addProperty("occurred_on_approximate", false)
    val replace = coding == RecordCoding.REPLACE && !record.code.isNullOrBlank() && !record.code_system.isNullOrBlank()
    when {
        replace -> {
            json.addProperty("code_system", record.code_system)
            json.addProperty("code", record.code)
            json.addProperty("code_display", record.code_display?.takeIf { it.isNotBlank() } ?: record.title)
        }
        coding == RecordCoding.PRESERVE -> Unit
        else -> for (key in CODING_KEYS) json.add(key, JsonNull.INSTANCE)
    }
    return json.toString().toRequestBody("application/json".toMediaType())
}

private val PRECISIONS = listOf(
    "day" to RecordCopy.PRECISION_DAY,
    "year" to RecordCopy.PRECISION_YEAR,
    "unknown" to RecordCopy.PRECISION_UNKNOWN,
)

/** The canonical record date fields (precision radio group, account-format date / numeric year,
 *  approximate, error). Shared by AddRecordDialog and the onboarding record step. Twins: web
 *  `components/RecordForm.tsx` date block, iOS `RecordDateFields` in `Screens/WriteDialogs.swift`. */
@Composable
fun RecordDateFields(
    state: RecordFormState,
    dateLabel: String,
    enabled: Boolean,
    onChange: (RecordFormState) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(dateLabel, style = MaterialTheme.typography.labelLarge, modifier = Modifier.semantics { heading() })
        // The heading names the group; the field below is labelled "Date" so the label never repeats.
        Column(Modifier.selectableGroup()) {
            PRECISIONS.forEach { (key, label) ->
                Row(
                    Modifier.fillMaxWidth().heightIn(min = 48.dp)
                        .selectable(selected = state.precision == key, enabled = enabled, role = Role.RadioButton) { onChange(state.copy(precision = key)) },
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    RadioButton(selected = state.precision == key, onClick = null, enabled = enabled)
                    Text(label, modifier = Modifier.padding(start = 8.dp))
                }
            }
        }
        when (state.precision) {
            "day" -> DateField(RecordCopy.PRECISION_DAY, state.occurredOn, enabled = enabled) { onChange(state.copy(occurredOn = it)) }
            "year" -> OutlinedTextField(
                value = state.occurredYear,
                onValueChange = { onChange(state.copy(occurredYear = it)) },
                label = { Text(RecordCopy.YEAR_FIELD) },
                singleLine = true,
                enabled = enabled,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        if (state.precision != "unknown") {
            ToggleRow(RecordCopy.APPROXIMATE, state.approximate, enabled = enabled) { onChange(state.copy(approximate = it)) }
        }
        recordDateError(state)?.let { message ->
            Text(message, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive })
        }
    }
}

/** A renamed coded record: Save stays off until the person chooses a code or free text. */
@Composable
fun RecordCodingChoice(enabled: Boolean, onChooseCode: (() -> Unit)?, onSaveFreeText: () -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(RecordCopy.CODING_CHOICE_REQUIRED, style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        onChooseCode?.let { androidx.compose.material3.TextButton(enabled = enabled, onClick = it) { Text(RecordCopy.CHOOSE_CODE) } }
        androidx.compose.material3.TextButton(enabled = enabled, onClick = onSaveFreeText) { Text(RecordCopy.SAVE_FREE_TEXT) }
    }
}
