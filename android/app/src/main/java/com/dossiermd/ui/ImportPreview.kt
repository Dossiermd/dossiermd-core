package com.dossiermd.ui

import com.dossiermd.data.ImportIssue
import com.dossiermd.data.ImportPreviewOut
import com.dossiermd.data.ImportSeriesSummary
import java.math.BigDecimal
import java.math.RoundingMode
import java.util.Locale

/** Twins: web lib/importPreview.ts ↔ iOS UI/ImportPreview.swift.
 * Presentation only: preserve server counts/units; never pair independent extrema. */
private fun importNumber(n: Double): String {
    if (n == 0.0) return "0"
    if (n % 1.0 == 0.0) return String.format(Locale.US, "%.0f", n)
    // Match JS toFixed(1): round the exact binary value, not its shortest decimal spelling.
    val rounded = BigDecimal(n).setScale(1, RoundingMode.HALF_UP)
    return (if (n < 0 && rounded.signum() == 0) "-" else "") + rounded.toPlainString()
}

private fun importRange(low: Double, high: Double): String =
    if (low == high) importNumber(low) else "${importNumber(low)}–${importNumber(high)}"

private fun hasSecondary(s: ImportSeriesSummary): Boolean =
    s.value2_count != null && s.value2_count > 0 && s.value2_count <= s.count &&
        s.min_value2 != null && s.max_value2 != null

private fun singlePair(s: ImportSeriesSummary): Boolean =
    s.metric_type == "blood_pressure" && s.count == 1 && s.value2_count == 1 &&
        hasSecondary(s) && s.min_value == s.max_value && s.min_value2 == s.max_value2

fun importSeriesText(s: ImportSeriesSummary): String {
    val unit = s.unit?.takeIf { it.isNotEmpty() }?.let { " $it" } ?: ""
    val primary = importRange(s.min_value, s.max_value) + unit
    if (s.metric_type != "blood_pressure") return primary
    if (singlePair(s)) return "${importNumber(s.min_value)}/${importNumber(s.min_value2!!)}$unit"
    var text = "Systolic $primary · Diastolic "
    if (!hasSecondary(s)) return text + "unavailable"
    text += importRange(s.min_value2!!, s.max_value2!!) + unit
    if (s.value2_count!! < s.count) text += " · ${s.value2_count} of ${s.count} readings have both values"
    return text
}

/** A single imported BP pair against a DELIVERED server policy, already in the preview's
 *  unit. Without one the comparison is unavailable — never a local general band.
 *  TWIN: web lib/importPreview.ts ↔ iOS UI/ImportPreview.swift `importSeriesStatus`. */
fun importSeriesStatus(s: ImportSeriesSummary, policy: com.dossiermd.data.ResolvedRangeOut? = null): String? {
    if (!singlePair(s) || policy == null || policy.unit != s.unit) return null
    // Paired only for blood pressure: forcing a pair on another series could never read "within".
    return classifyRange(s.min_value, s.min_value2, policy, paired = s.metric_type == "blood_pressure")
}

private val importActions = mapOf(
    "not_number" to "Replace this with a number and import the file again.",
    "missing_value" to "Fill in the missing value and import the file again.",
    "invalid_date" to "Use a date such as 2026-10-16 and import the file again.",
    "invalid_bp" to "Use two numbers separated by / and import the file again.",
    "unsupported_row" to "Check this row against the selected format and import the file again.",
    "unreadable_file" to "Choose the matching export format and try again.",
)

fun importIssueAction(code: String): String = importActions[code] ?: importActions.getValue("unreadable_file")

private const val genericImportMessage = "We couldn't read this file. Check its format and try again."
private fun genericImportIssue() = ImportIssue(code = "unreadable_file", message = genericImportMessage)
private val importToken = Regex("[A-Za-z0-9.+-]{1,80}")

private fun canonicalIssue(raw: ImportIssue?): ImportIssue? {
    val i = raw ?: return null
    // Gson may allocate without the constructor, including null required fields/list entries.
    val code: String? = i.code
    if (code == null || code !in importActions ||
        (i.row != null && i.row < 1) ||
        (i.column != null && i.column !in listOf("Value", "Blood pressure", "Date/time", "Metric")) ||
        (i.value != null && !importToken.matches(i.value)) ||
        (code in listOf("invalid_date", "invalid_bp", "unreadable_file") && i.value != null) ||
        (code == "unreadable_file" && i.row != null)
    ) return null
    val reason = when (code) {
        "not_number" -> i.value?.let { "'$it' isn't a number." } ?: "enter a number."
        "missing_value" -> "a required value is missing."
        "invalid_date" -> "the date could not be read."
        "invalid_bp" -> "enter blood pressure as two numbers, such as 128/82."
        "unsupported_row" -> "this row could not be read."
        else -> genericImportMessage
    }
    val message = (i.row?.let { "Row $it: " } ?: "") + reason
    if (i.message != message) return null
    return ImportIssue(i.row, i.column, code, i.value, message)
}

private val warningTemplates = listOf(
    "only the first {} new readings will be imported ({} more are ready for a second import)",
    "{} reading(s) are already in this person's history",
    "refused {} implausible reading(s)",
    "only the first {} readings were imported",
    "skipped {} reading(s) already imported",
    "left out {} reading(s) from a time when stored readings can't be read",
)
private val warningPatterns = warningTemplates.map { template ->
    Regex(template.split("{}").joinToString("([1-9][0-9]{0,4})") { Regex.escape(it) })
}

private fun safeWarning(raw: String?): String? {
    if (raw == null || raw.length > 240) return null
    for (fixed in listOf(
        "stopped after 20000 readings (very large export)",
        "Additional input was not counted; split the file to import the rest.",
    )) if (raw == fixed) return fixed
    for ((index, pattern) in warningPatterns.withIndex()) {
        val match = pattern.matchEntire(raw) ?: continue
        val quantities = match.groupValues.drop(1).map { it.toInt() }
        if (quantities.any { it > 20000 }) return null
        var text = warningTemplates[index]
        for (quantity in quantities) text = text.replaceFirst("{}", quantity.toString())
        return text
    }
    return null
}

private fun legacyMessages(p: ImportPreviewOut): List<String?> = p.warnings.orEmpty() + p.errors.orEmpty()

fun importPreviewWarnings(p: ImportPreviewOut): List<String> =
    legacyMessages(p).mapNotNull(::safeWarning).distinct()

fun importPreviewIssues(p: ImportPreviewOut): List<ImportIssue> {
    val raw = p.issues
    if (raw != null) {
        if (raw.size > 25) return listOf(genericImportIssue())
        val issues = raw.map(::canonicalIssue)
        return if (issues.any { it == null }) listOf(genericImportIssue()) else issues.filterNotNull()
    }
    return if (legacyMessages(p).any { !it.isNullOrEmpty() && safeWarning(it) == null }) {
        listOf(genericImportIssue())
    } else emptyList()
}
