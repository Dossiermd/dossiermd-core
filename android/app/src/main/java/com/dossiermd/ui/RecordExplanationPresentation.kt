package com.dossiermd.ui

import com.dossiermd.data.*
import com.dossiermd.data.AppGson
import com.google.gson.JsonElement

/** Twins: web/src/lib/recordExplanationPresentation.ts; iOS UI/RecordExplanationPresentation.swift. */
private val explanationTechnicalFields = setOf("id", "member_id", "family_id", "document_id", "collection_id", "created_at", "updated_at", "content_version", "parse_status", "exclude_from_processing", "excluded_from_processing", "occurred_on_approximate", "flag_source", "report_flag", "code_system", "code", "date_precision", "occurred_year")
private val explanationLabels = mapOf("analyte" to "Test", "body" to "Recorded text", "dose" to "Dose", "dose_unit" to "Dose unit", "ended_on" to "End date", "fasting" to "Fasting", "flag" to "Recorded flag", "form" to "Form", "frequency" to "Frequency", "intake_timing" to "How it was taken", "lab_name" to "Laboratory", "notes" to "Notes", "prescriber" to "Prescriber", "ref_high" to "Recorded upper reference", "ref_low" to "Recorded lower reference", "ref_source" to "Reference range source", "ref_text" to "Recorded reference", "route" to "Route", "source_url" to "Recorded source", "started_on" to "Start date", "status" to "Recorded status", "storage" to "Storage", "timing" to "Timing", "title" to "Title", "value_text" to "Recorded value text")
fun explanationFieldLabel(key: String) = explanationLabels[key] ?: key.replace('_', ' ').replaceFirstChar { it.uppercase() }
fun showExplanationField(key: String) = key !in explanationTechnicalFields
fun explanationValue(value: Any?): String = when (value) {
    null, "" -> "Not recorded"
    is Boolean -> if (value) "Yes" else "No"
    is JsonElement -> when {
        value.isJsonNull -> "Not recorded"
        value.isJsonPrimitive && value.asJsonPrimitive.isBoolean -> if (value.asBoolean) "Yes" else "No"
        value.isJsonPrimitive && value.asJsonPrimitive.isString -> explanationValue(value.asString)
        else -> value.toString()
    }
    is Number -> if (value.toDouble().isFinite() && value.toDouble() == value.toLong().toDouble()) value.toLong().toString() else value.toString()
    is String -> value
    else -> AppGson.toJson(value)
}
data class ExplanationTitle(val title: String, val exactFilename: String? = null)
fun explanationTitle(source: SourceSnapshot): ExplanationTitle {
    if (source.source.kind != SourceKind.document) return ExplanationTitle(source.title)
    // Selected copies omit file metadata; their saved title is the display label.
    if (source.coverage.scope == SourceCoverageScope.selected_passages && source.canonical["filename"] !is String) return ExplanationTitle(source.title)
    val filename = source.canonical["filename"] as? String ?: source.title
    (source.canonical["display_name"] as? String)?.let { return ExplanationTitle(it, filename) }
    val title = filename.replace(Regex("\\.[^./\\\\]+$"), "").replace(Regex("[_-]+"), " ").replace(Regex("\\s+"), " ").trim()
    return ExplanationTitle(title.takeUnless { it.isEmpty() || it.all { c -> c == '.' } } ?: "Document", filename)
}
fun explanationDate(date: String?, approximate: Boolean = false): String = if (date.isNullOrBlank()) "Date not recorded" else (if (approximate) "Approximate date: " else "") + fmtDate(date)
fun explanationDate(source: SourceSnapshot): String {
    val precision = source.canonical["date_precision"] as? String
    if (source.source.kind == SourceKind.record && precision in setOf("year", "unknown")) {
        val number = (source.canonical["occurred_year"] as? Number)?.toDouble()
        val year = number?.takeIf { it.isFinite() && it in 1.0..9999.0 && it % 1.0 == 0.0 }?.toInt()
        return recordDateLabel(precision, year, source.occurred_on,
            source.canonical["occurred_on_approximate"] == true)
    }
    val date = explanationDate(source.occurred_on, source.canonical["occurred_on_approximate"] == true)
    return if (!source.occurred_on.isNullOrBlank() && source.coverage.scope == SourceCoverageScope.selected_passages && source.canonical["occurred_on_approximate"] != true) "$date (date certainty unavailable)" else date
}
fun explanationSourceValue(value: String): String = mapOf("lab_import" to "Lab import", "manual" to "Manually recorded", "document" to "Document", "health_connect" to "Health Connect", "healthkit" to "Apple Health")[value] ?: value
fun explanationSections(result: ExplanationResult): List<Pair<String, String>> = listOf(
    "summary" to "What this record says", "terms" to "Terms explained",
    "next_steps" to if (result.sources.first().source.kind == SourceKind.document) "Plan recorded in the document" else "Plan recorded in this record",
    "uncertainty" to "What remains unclear", "questions" to "Questions to take to an appointment", "connections" to "Related-source connections",
).filter { (key, _) -> if (key == "terms") result.terms.isNotEmpty() else result.statements.any { it.section.name == key } }
fun explanationEvidenceNumbers(result: ExplanationResult) = result.sources.flatMap { it.blocks }.map { it.id }.distinct().mapIndexed { index, id -> id to index + 1 }.toMap()
fun comparisonReasonText(reason: ComparisonReason): String = when (reason) {
    ComparisonReason.chronology_unknown -> "The dates do not establish which record came earlier."
    ComparisonReason.chronology_equal -> "The records have the same date, so they do not establish an earlier and later result."
    ComparisonReason.chronology_reversed -> "The selected earlier record is dated after the current record."
    ComparisonReason.incompatible_sources -> "These selected record types cannot be compared directly."
    ComparisonReason.identity_not_established -> "The selected entries cannot be confirmed as the same clinical item."
    ComparisonReason.ambiguous_match -> "More than one selected item could be a match."
    ComparisonReason.incompatible_units -> "The recorded units are different and were not converted."
    ComparisonReason.partial_coverage -> "Only part of one or both records was selected or available."
    ComparisonReason.unsupported_numeric_precision -> "A selected number is too large for every reader to compare safely."
    ComparisonReason.not_recorded_in_selection -> "Not recorded in this selection"
    ComparisonReason.text_only -> "This compares literal selected text only."
}
/** Canonical values establish scalar types only when reconciled with the selected exact block. */
fun explanationFacts(source: SourceSnapshot, block: EvidenceBlock): List<Pair<String, String>> {
    val key = block.field_path.orEmpty().trim('/').substringBefore('/')
    if (!showExplanationField(key)) return emptyList()
    val value = source.canonical[key]
    if (source.source.kind != SourceKind.document && (value == null || value is Boolean) && source.canonical.containsKey(key) && block.text == "$key: ${AppGson.toJson(value)}") return listOf(explanationFieldLabel(key) to explanationValue(value))
    return selectedExplanationFacts(source.source.kind, block)
}
fun explanationVisibleCoverage(source: SourceSnapshot): String = explanationCoverage(source.coverage.copy(method = null), source.source.kind)

// [dateLabel] is the record's canonical date; display only, never a sort key.
data class ExplanationCandidate(val source: SourceRef, val title: String, val member: String, val date: String?, val type: String?, val approximate: Boolean = false, val linked: Boolean = false, val dateLabel: String? = null)
fun recordCandidate(record: RecordOut, linked: Boolean) = ExplanationCandidate(SourceRef(record.id, SourceKind.record), record.title, record.member_id,
    record.occurred_on, record.record_type, record.occurred_on_approximate, linked,
    recordDateLabel(record.date_precision, record.occurred_year, record.occurred_on, record.occurred_on_approximate))
fun explanationCandidates(candidates: List<ExplanationCandidate>, primary: SourceSnapshot): List<ExplanationCandidate> = candidates.filter { it.member == primary.member_id && it.source != primary.source }.distinctBy { it.source }.sortedWith(compareBy<ExplanationCandidate> { !it.linked }.thenBy { it.source.kind != primary.source.kind || it.type != explanationSourceType(primary) }.thenByDescending { it.date.orEmpty() })
fun explanationSourceType(source: SourceSnapshot): String? = source.record_type?.name ?: source.canonical[when(source.source.kind) { SourceKind.document -> "document_type"; SourceKind.lab_panel -> "panel_type"; else -> "kind" }] as? String
fun explanationCandidateReason(candidate: ExplanationCandidate, primary: SourceSnapshot) = when {
    candidate.linked -> "Linked to this record"
    candidate.source.kind == primary.source.kind && candidate.type == explanationSourceType(primary) -> "Same record type"
    else -> "Other record for this person"
}
fun explanationQuestionSelection(result: ExplanationResult, index: Int, save: Boolean): List<Int> {
    require(result.mode == ExplanationResultMode.explanation && result.statements.getOrNull(index)?.section == ExplanationStatementSection.questions)
    val next = if (save) (result.saved_question_indices + index).distinct() else result.saved_question_indices - index
    require(next.size <= 3) { "You can save up to three questions with this explanation." }
    return next
}
