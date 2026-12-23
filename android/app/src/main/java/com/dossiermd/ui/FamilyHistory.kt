package com.dossiermd.ui

import com.dossiermd.data.FamilyHistoryEntry
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.data.TreeResponse

/*
 * Family-history row logic. TWIN: web lib/familyHistory.ts <-> iOS UI/FamilyHistory.swift, pinned
 * on tests/fixtures/family_history_v1.json (FamilyHistoryTwinTest.kt).
 *
 * A share date (shared_at) is when another family sent the record, never when the condition began:
 * it is never a row's date and never clinical chronology. Shared entries carry no condition code.
 *
 * The web reads the relatives' records and kinship from one endpoint; the phones build the same
 * rows from the records and the tree (hereditaryRows), which also work from the offline copy.
 */

/** Keep identity separate from display name: two relatives can have exactly the same name. */
internal data class HereditaryRow(
    // [date] is the already-formatted canonical record date (ui/Records.kt), null when unknown.
    val title: String, val who: String, val degree: Int?, val date: String?,
    val inheritancePattern: String?, val body: String?,
    val memberIdentity: String? = null, val recordIdentity: String? = null,
    // Typed age at onset, independent of the date (never derived from it or from a DOB).
    val onsetYears: Int? = null, val onsetPrecision: String? = null,
    val source: String? = null,
    /** The family that recorded it. Names repeat, so [source] cannot stand in for it. */
    val family: String? = null,
    /** Every condition merged into this row, its own first (ui/ConditionIdentity.kt). */
    val conditions: List<ConditionKey> = emptyList(),
    /** Other titles the same condition was recorded under for this person. */
    val alsoRecordedAs: List<String> = emptyList(),
    /** A timeline row's own relation and undated wording; null on a hereditary exposure. */
    val relationLabel: String? = null, val undatedLabel: String? = null,
)

private const val RECORDED_HERE = "Recorded here"

/** One subject's hereditary exposures from what this family recorded and what others shared. */
internal fun hereditaryRows(
    history: List<FamilyHistoryEntry>, records: List<RecordOut>,
    members: List<MemberDto>, tree: TreeResponse?,
): List<HereditaryRow> {
    val nodes = tree?.nodes.orEmpty().associateBy { it.id }
    val names = members.associate { it.id to it.display_name }
    val local = records.mapNotNull { r ->
        val node = nodes[r.member_id]
        val degree = node?.degree ?: 0
        if (!r.is_hereditary || degree < 1) return@mapNotNull null
        val name = names[r.member_id] ?: node?.display_name ?: "A relative"
        // Whose SIDE a condition runs on matters here, so the kinship to the subject comes first.
        // Never the stored relationship_label: that is to whoever recorded it, not to this subject.
        recordHereditaryRow(r, node?.relation?.let { "$it · $name" } ?: name, degree)
    }
    // The order the server lists them in, so the same record gives a merged row its title everywhere.
    return mergeHereditaryExposures(local.sortedWith(compareBy({ it.degree }, { it.title })), history)
}

/** A local hereditary record as a row. Twin: iOS `recordHereditaryRow`. */
internal fun recordHereditaryRow(r: RecordOut, who: String, degree: Int?) = HereditaryRow(
    r.title, who, degree,
    recordDateLabel(r).takeIf { recordDateGroup(r) != RecordDateGroup.Unknown },
    r.inheritance_pattern, r.body, "m:${r.member_id}", r.id,
    r.onset_age_years, r.onset_age_precision,
    source = RECORDED_HERE,
    family = "here",
    conditions = listOf(conditionKey(r.title, r.code_system, r.code)),
)

private fun FamilyHistoryEntry.dateGroup() = recordDateGroup(date_precision, occurred_year, occurred_on)

/** A connected family-history entry as an exposure row, undated when the condition has no date of
 *  its own. Twin: iOS `FamilyHistoryEntry.toHereditaryRow`. */
internal fun FamilyHistoryEntry.toHereditaryRow() = HereditaryRow(
    title, source_member_name ?: "A relative", degree,
    recordDateLabel(date_precision, occurred_year, occurred_on, occurred_on_approximate)
        .takeIf { dateGroup() != RecordDateGroup.Unknown },
    inheritance_pattern, body,
    // A share linked to someone here IS that person; an unlinked one is keyed by its family.
    linked_member_id?.let { "m:$it" }
        ?: if (owner_family_id != null && source_member_id != null) "s:$owner_family_id:$source_member_id" else null,
    shared_id,
    onset_age_years, onset_age_precision,
    source = "Shared by ${owner_family_name ?: "a connected family"}",
    family = owner_family_id ?: shared_id,
    conditions = listOf(conditionKey(title, null, null)),
)

/** The same entry on the shared timeline. [subjectLabel] names a condition shared about the subject. */
internal fun FamilyHistoryEntry.toTimelineRow(subjectLabel: String) = toHereditaryRow().let { row ->
    row.copy(
        who = if (degree == 0) subjectLabel else row.who,
        relationLabel = if (degree == 0) null else sharedRelationLabel(this),
        undatedLabel = sharedEntryDateLabel(this),
        source = "shared by ${owner_family_name ?: "another unit"}",
        degree = if (degree == 0) null else degree,
    )
}

/** Whether a shared entry belongs in the subject's exposures: 0 = the subject's own condition, and
 *  no degree with known relatedness means not a close blood relative. Unknown relatedness stays in. */
private fun includeShared(e: FamilyHistoryEntry): Boolean =
    e.degree?.let { it >= 1 } ?: (e.relatedness_known != true)

/** One row per person and condition, local rows first so their wording, date and onset win. */
internal fun mergeHereditaryExposures(local: List<HereditaryRow>, shared: List<FamilyHistoryEntry>): List<HereditaryRow> =
    (local + shared.filter(::includeShared).map { it.toHereditaryRow() })
        .groupBy { it.memberIdentity ?: "share:${it.recordIdentity}" }.values
        .flatMap { own ->
            val first = conditionGroups(own.map { it.conditions })
            own.indices.filter { first[it] == it }.map { lead -> mergeRows(own.filterIndexed { i, _ -> first[i] == lead }) }
        }
        // Only a shared row with unknown relatedness ends up without a degree.
        .map { if (it.degree == null) it.copy(source = "${it.source} · relationship unknown") else it }
        .sortedWith(compareBy<HereditaryRow> { it.degree ?: 99 }
            .thenBy(String.CASE_INSENSITIVE_ORDER) { it.title }.thenBy(String.CASE_INSENSITIVE_ORDER) { it.who })

private fun mergeRows(rows: List<HereditaryRow>): HereditaryRow {
    val lead = rows.first()
    // The earliest onset the first row's own family recorded, with that record's date: the earliest
    // age is the one that matters for heredity. Another family's age is never spliced into a local
    // unknown, and a date never comes from a record that gives another age.
    val onset = rows.filter { it.family == lead.family && it.onsetYears != null }.minByOrNull { it.onsetYears!! } ?: lead
    return lead.copy(
        degree = rows.mapNotNull { it.degree }.minOrNull(),
        date = onset.date ?: rows.firstOrNull {
            it.date != null && (onset.onsetYears == null || it.onsetYears == null || it.onsetYears == onset.onsetYears)
        }?.date,
        inheritancePattern = rows.firstNotNullOfOrNull { it.inheritancePattern },
        body = rows.mapNotNull { r -> r.body?.takeIf(String::isNotBlank) }.distinct().joinToString("\n\n").ifEmpty { null },
        onsetYears = onset.onsetYears, onsetPrecision = onset.onsetPrecision,
        source = rows.mapNotNull { it.source }.distinct().joinToString(" · "),
        conditions = rows.flatMap { it.conditions }.distinct(),
        alsoRecordedAs = rows.map { it.title }.distinctBy(::normaliseConditionName).drop(1),
    )
}

/** The other titles a merged row was recorded under, so the merge is explicable; null when none. */
internal fun alsoRecordedAsLabel(titles: List<String>): String? =
    if (titles.isEmpty()) null else "Also recorded as ${titles.joinToString(", ")}"

/** Dated entries first (newest first, a bare year after that year's days), then undated ones by when
 *  they were shared, an entry with no share date last. */
internal fun sortSharedTimeline(entries: List<FamilyHistoryEntry>): List<FamilyHistoryEntry> {
    fun key(e: FamilyHistoryEntry) = when (val group = e.dateGroup()) {
        is RecordDateGroup.Day -> group.date
        is RecordDateGroup.Year -> group.year.toString().padStart(4, '0')
        RecordDateGroup.Unknown -> null
    }
    val (dated, undated) = entries.partition { key(it) != null }
    return dated.sortedByDescending { key(it) } + undated.sortedByDescending { it.shared_at.orEmpty() }
}

/** For an entry with no date of its own: says so, and names the share date AS a share date. */
internal fun sharedEntryDateLabel(entry: FamilyHistoryEntry): String? {
    if (entry.dateGroup() != RecordDateGroup.Unknown) return null
    val shared = entry.shared_at?.takeIf { instantMillis(it) != null } ?: return "Date unknown"
    return "Date unknown · shared ${fmtDate(shared)}"
}

internal fun sharedRelationLabel(entry: FamilyHistoryEntry): String =
    entry.degree?.let(::relatedDegreeLabel)
        ?: if (entry.relatedness_known == true) "Not a close blood relative" else "Relationship unknown"

/** Twin of web `degreeLabel`. */
internal fun relatedDegreeLabel(degree: Int): String = when (degree) {
    0 -> "You"
    1 -> "1st degree"
    2 -> "2nd degree"
    3 -> "3rd degree"
    else -> "${degree}th degree"
}

internal fun HereditaryRow.rowSubtitle(): String = listOfNotNull(
    who, relationLabel ?: degree?.let(::relatedDegreeLabel), source, date ?: undatedLabel, onsetAgeLabel(onsetYears, onsetPrecision),
).joinToString(" · ")
