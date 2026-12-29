package com.dossiermd.ui

import com.dossiermd.data.CollectionOut
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.RecordOut

// Person-scoped condition filters and record ↔ document link presentation.
// Twins: web lib/documentLinks.ts ↔ iOS UI/DocumentLinks.swift — same names, same vectors
// (documentLinks.test.ts ↔ DocumentLinksTest.kt ↔ DocumentLinksTests.swift). Change together.
// Members are passed as an id → display-name map (web: a member list).

/** One condition chip. Identity is ALWAYS the record ID; the label only disambiguates. */
data class ConditionOption(val id: String, val label: String)

const val UNKNOWN_PERSON = "Unknown person"
const val DATE_UNKNOWN = "Date unknown"

/** The linked-records card heading on every surface (web MetaRow, the dialogs, both natives). */
const val LINKED_RECORDS_HEADING = "Linked records"
/** Negative copy — ONLY when the document/study itself lists no linked record IDs. */
const val NOT_LINKED_YET = "Not linked to a record yet."
const val RECORD_NOT_FOUND = "This record could not be found."
const val RECORD_READ_ERROR = "Could not load this record. Try again."

/** The record detail's failure copy: a 404 is final (no Try again); anything else can retry. */
fun recordReadFailureMessage(notFound: Boolean): String = if (notFound) RECORD_NOT_FOUND else RECORD_READ_ERROR

/** The date part of a disambiguated label for a bare day: delegates to the canonical
 *  [recordDateLabel] (ui/Records.kt), which also renders year-only records. */
fun conditionDateLabel(occurredOn: String?, approximate: Boolean): String =
    recordDateLabel(null, null, occurredOn, approximate)

// JavaScript String.prototype.trim()'s set (WhiteSpace + LineTerminator, U+FEFF included).
// Kotlin's trim() keeps U+FEFF, so the web twin's labels would differ without this.
private const val JS_TRIM_SPACE =
    "\u0009\u000A\u000B\u000C\u000D\u0020\u00A0\u1680\u2000\u2001\u2002\u2003\u2004\u2005" +
        "\u2006\u2007\u2008\u2009\u200A\u2028\u2029\u202F\u205F\u3000\uFEFF"

/** The web twin's `title.trim()`, exactly. */
internal fun trimLikeJs(value: String): String = value.trim { it in JS_TRIM_SPACE }

private fun normaliseTitle(title: String): String = trimLikeJs(title).lowercase()

/** Within each group of equal labels, append the shortest ID prefix (8, 12, 16 … characters)
 *  that tells the group apart. Depends only on the IDs, never on response order. */
private fun withIdSuffixes(labels: LinkedHashMap<String, String>): Map<String, String> {
    val groups = LinkedHashMap<String, MutableList<String>>()
    labels.forEach { (id, label) -> groups.getOrPut(label) { mutableListOf() }.add(id) }
    val out = LinkedHashMap(labels)
    for ((label, ids) in groups) {
        if (ids.size < 2) continue
        var length = 8
        val longest = ids.maxOf { it.length }
        while (length < longest && ids.map { it.take(length) }.toSet().size < ids.size) length += 4
        ids.forEach { out[it] = "$label · ${it.take(length)}" }
    }
    return out
}

/** The condition chips, in input order: only `condition` records of the addressed person
 *  ([memberId]; null = everyone), even when a server returns more. Everyone labels read
 *  "title · person"; a person's own read "title". Same-person repeats gain their date label,
 *  and any label still shared gains a stable record-ID suffix. */
fun documentConditionOptions(
    records: List<RecordOut>,
    memberNames: Map<String, String>,
    memberId: String?,
): List<ConditionOption> {
    val conditions = records.filter {
        it.record_type == "condition" && (memberId == null || it.member_id == memberId)
    }
    val repeats = conditions.groupingBy { it.member_id + "\u0000" + normaliseTitle(it.title) }.eachCount()
    val labels = LinkedHashMap<String, String>()
    for (r in conditions) {
        val repeated = (repeats[r.member_id + "\u0000" + normaliseTitle(r.title)] ?: 0) > 1
        val core = if (repeated) "${trimLikeJs(r.title)} · ${recordDateLabel(r)}"
        else trimLikeJs(r.title)
        labels[r.id] = if (memberId == null) "$core · ${memberNames[r.member_id] ?: UNKNOWN_PERSON}" else core
    }
    val unique = withIdSuffixes(labels)
    return conditions.map { ConditionOption(it.id, unique.getValue(it.id)) }
}

/** One linked-record row: the record and its disambiguated label. */
data class LinkedRecordOption(val record: RecordOut, val label: String)

/** A document's or study's linked records: only the target person's records (a server that
 *  returns more is ignored), labelled "title · person" with the same repeat dating and ID
 *  suffixes as the condition chips. Any record type, in input order. Twin: web
 *  `linkedRecordOptions` (the member is passed as its display name here). */
fun linkedRecordOptions(
    records: List<RecordOut>,
    linkedIds: List<String>,
    memberName: String?,
    memberId: String,
): List<LinkedRecordOption> {
    val linked = records.filter { it.member_id == memberId && it.id in linkedIds }
    val names = if (memberName != null) mapOf(memberId to memberName) else emptyMap()
    // Reuse the condition labelling by presenting every linked record as one kind.
    val labels = documentConditionOptions(linked.map { it.copy(record_type = "condition") }, names, null)
        .associate { it.id to it.label }
    return linked.map { LinkedRecordOption(it, labels.getValue(it.id)) }
}

/** The selection that may filter: only IDs still offered for the current scope. */
fun validConditionSelection(selected: Set<String>, options: List<ConditionOption>): Set<String> {
    val offered = options.mapTo(HashSet()) { it.id }
    return selected.filterTo(LinkedHashSet()) { it in offered }
}

/** The picked conditions that filter the documents. Only a live records read may drop a pick: the
 *  same set limits what is shared with a doctor, so a failed read, a saved copy that may lack the
 *  condition or be older than it, or a read without its private entries, must never widen it. TWIN: iOS `keptConditionSelection`. */
internal fun keptConditionSelection(picked: Set<String>, records: Result<RecordsRead>?, options: List<ConditionOption>): Set<String> =
    if (records?.getOrNull()?.live == true) validConditionSelection(picked, options) else picked

/** A record's direct documents minus the slices of a collection already listed as linked —
 *  one study entry, not the study plus its slices. A slice of an UNLINKED study stays. */
fun visibleRecordDocuments(documents: List<DocumentOut>, collections: List<CollectionOut>): List<DocumentOut> {
    val linked = collections.mapTo(HashSet()) { it.id }
    return documents.filter { it.collection_id == null || it.collection_id !in linked }
}
