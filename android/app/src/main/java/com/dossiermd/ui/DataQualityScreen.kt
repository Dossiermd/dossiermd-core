package com.dossiermd.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.key
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.material3.TextButton
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.plural
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDataQuality
import com.dossiermd.data.Session
import com.dossiermd.ui.theme.Tone

/** The 8 tracked domains, in display order. TWIN: web `DataQualityPage` DOMAIN_LABEL. */
private val DOMAIN_LABELS = listOf(
    "measurements" to "Measurements",
    "records" to "Records",
    "documents" to "Documents",
    "labs" to "Labs",
    "workouts" to "Workouts",
    "nutrition" to "Nutrition",
    "sleep" to "Sleep",
    "episodes" to "Episodes",
)

private data class Staleness(val label: String, val stale: Boolean)

/** "no date" / "today" / "N d ago" / "N mo ago" / a date — stale once >30 days.
 *  TWIN: web `DataQualityPage` `staleness` (+ `daysSince`, local calendar days). */
private fun staleness(last: String?, today: java.time.LocalDate): Staleness {
    if (last.isNullOrBlank()) return Staleness("no date", true)
    val days = runCatching {
        java.time.temporal.ChronoUnit.DAYS.between(
            java.time.LocalDate.parse(last.take(10)),
            today,
        ).coerceAtLeast(0)
    }.getOrNull() ?: return Staleness(fmtDate(last), true)
    return when {
        days == 0L -> Staleness("today", false)
        days < 30 -> Staleness("$days d ago", false)
        days < 365 -> Staleness("${Math.round(days / 30.0)} mo ago", true)
        else -> Staleness(fmtDate(last), true)
    }
}

/**
 * Data completeness & quality console (mirrors the web DataQualityPage). Built from
 * Tier-0 metadata ONLY — the endpoint never opens the crypto boundary, so this screen
 * is free to load often and costs no key-unwrap audit noise. It answers: where are
 * the holes?
 */
@Composable
fun DataQualityScreen(
    repo: DossierMDRepository,
    session: Session,
    onOpenPerson: (String) -> Unit,
    onOpenDocuments: () -> Unit,
    onOpenCalendar: () -> Unit,
    today: java.time.LocalDate = todayDate(),
) {
    key(session.activeFamilyId) { DataQualityContent(repo, session, onOpenPerson, onOpenDocuments, onOpenCalendar, today) }
}

@Composable
private fun DataQualityContent(
    repo: DossierMDRepository,
    session: Session,
    onOpenPerson: (String) -> Unit,
    onOpenDocuments: () -> Unit,
    onOpenCalendar: () -> Unit,
    today: java.time.LocalDate,
) {
    val fid = session.activeFamilyId
    var refresh by remember(fid) { mutableStateOf(0) }
    val members by load(listOf(fid, refresh)) { repo.api.members(fid) }
    val quality by load(listOf(fid, refresh)) { repo.api.dataQuality(fid) }
    // Read-safe: names beside each finding; the findings have their own read state.
    val memberById = members?.getOrNull().orEmpty().associateBy { it.id }

    ScreenColumn("Data quality", eyebrow = "More · Data",
        intro = "Find gaps in the record and see what to review.") {
        if (quality == null) MutedText("Checking your records…")
        if (quality?.isFailure == true) {
            MutedText("Could not check your records.")
            TextButton(onClick = { refresh++ }) { Text("Try again") }
        }
        quality?.getOrNull()?.let { data ->
            val issues = buildList {
                fun documents(count: Int, singular: String, pluralTitle: String, detail: String) {
                    if (count > 0) add(RecordRow(plural(count, singular, pluralTitle), detail,
                        RowTrail.Tag("Open", Tone.OCHRE), onOpenDocuments))
                }
                documents(data.documents_failed, "document could not be processed",
                    "documents could not be processed",
                    "Open Documents to review processing errors and retry.")
                documents(data.documents_pending, "document awaiting processing",
                    "documents awaiting processing",
                    "Open Documents to check their progress.")
                documents(data.documents_skipped, "document without readable text",
                    "documents without readable text",
                    "Review the original file before trying another upload.")
                if (data.overdue_events > 0) add(RecordRow(
                    plural(data.overdue_events, "overdue calendar event"),
                    "Review the appointment and record its outcome.",
                    RowTrail.Tag("Resolve", Tone.OCHRE), onOpenCalendar))
                data.members.forEach { m ->
                    val name = memberById[m.member_id]?.display_name ?: return@forEach
                    if ("impossible_dates" in m.problems.orEmpty()) add(RecordRow("$name · impossible dates",
                        "Check the dates of birth and passing on their profile.",
                        RowTrail.Tag("Review", Tone.OCHRE), { onOpenPerson(m.member_id) }))
                    if ("ancestry_loop" in m.problems.orEmpty()) add(RecordRow("$name · recorded as their own ancestor",
                        "Remove the parent link that is wrong.",
                        RowTrail.Tag("Review", Tone.OCHRE), { onOpenPerson(m.member_id) }))
                }
                data.members.filter { !it.is_deceased && it.missing_demographics.isNotEmpty() }.forEach { m ->
                    val name = memberById[m.member_id]?.display_name ?: return@forEach
                    val fields = m.missing_demographics.joinToString(" and ") {
                        when (it) { "sex" -> "sex at birth"; "birth_year" -> "birth year"; else -> it.replace('_', ' ') }
                    }
                    add(RecordRow("$name · missing details", "Add $fields to their profile.",
                        RowTrail.Tag("Add details", Tone.OCHRE), { onOpenPerson(m.member_id) }))
                }
            }
            val clear = buildList {
                if (data.documents_failed + data.documents_pending + data.documents_skipped == 0) {
                    val count = data.members.sumOf { it.domains["documents"]?.count ?: 0 }
                    if (count > 0) add(RecordRow("Document processing", "$count documents · no processing issues reported",
                        RowTrail.Tag("Clear", Tone.SAGE), onOpenDocuments))
                }
                if (data.overdue_events == 0) add(RecordRow("Calendar", "No scheduled events past due without an outcome",
                    RowTrail.Tag("Clear", Tone.SAGE), onOpenCalendar))
                if (members?.isSuccess == true && data.members.any { !it.is_deceased } &&
                    data.members.all { it.problems.isNullOrEmpty() } &&
                    data.members.filter { !it.is_deceased }.all { it.missing_demographics.isEmpty() }) {
                    add(RecordRow("Profile details", "Sex at birth and birth year recorded for living people",
                        RowTrail.Tag("Clear", Tone.SAGE)))
                }
            }
            RecordListBody(buildList {
                add(RecordSection("Needs attention", issues.ifEmpty { listOf(RecordRow(
                    if (members?.isSuccess == true) "No issues reported by these checks" else "Profile checks unavailable",
                    if (members?.isSuccess == true) "Processing, overdue events and missing profile details checked."
                    else "People must load before their missing details can be shown.")) }))
                if (clear.isNotEmpty()) add(RecordSection("Looks fine", clear))
            })
            if (members?.isFailure == true) {
                MutedText("Could not load people. Profile details may need attention.")
                TextButton(onClick = { refresh++ }) { Text("Retry people") }
            }
            // A standing section, not a disclosure: web's DataQualityPage renders freshness as a
            // SectionCard, and a closed toggle made the per-person answer look absent.
            run {
                SectionLabel("Freshness by person")
                MutedText("Most recent entry per domain. “—” means not tracked yet.")
                data.members.forEach { m ->
                    val person = memberById[m.member_id] ?: return@forEach
                    SectionCard {
                        Row(
                            Modifier.fillMaxWidth().clickable { onOpenPerson(m.member_id) },
                            horizontalArrangement = Arrangement.spacedBy(10.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            MemberAvatar(repo, fid, person.id, person.display_name, person.has_photo, size = 28.dp, photoScanStatus = person.photo_scan_status)
                            Text(
                                person.display_name + (if (m.is_deceased) " (deceased)" else ""),
                                style = MaterialTheme.typography.bodyLarge,
                                fontWeight = FontWeight.Medium,
                            )
                        }
                        MemberDomainRows(m, today)
                    }
                }

            }
            MutedText("These checks cover processing, overdue events and profile details. They do not check duplicate readings or clinical accuracy.")
        }
    }
}

/** One label/value row per domain: "count · staleness" (on an ochre tag once stale, unless
 *  the person is deceased) or an em-dash when not tracked yet. */
@Composable
private fun MemberDomainRows(m: MemberDataQuality, today: java.time.LocalDate) {
    DOMAIN_LABELS.forEach { (key, label) ->
        val domain = m.domains[key]
        Row(
            Modifier.fillMaxWidth().padding(vertical = 2.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(label, Modifier.weight(1f), style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            if (domain == null || domain.count == 0) {
                MutedText("—")
            } else {
                val s = staleness(domain.last, today)
                val text = "${domain.count} · ${s.label}"
                if (s.stale && !m.is_deceased) {
                    StatusTag(text, Tone.OCHRE, preserveCase = true)
                } else {
                    Text(text, style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }
}
