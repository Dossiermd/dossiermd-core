package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Bolt
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.Event
import androidx.compose.material.icons.outlined.Favorite
import androidx.compose.material.icons.outlined.MedicalServices
import androidx.compose.material.icons.outlined.Medication
import androidx.compose.material.icons.outlined.PersonalInjury
import androidx.compose.material.icons.outlined.Science
import androidx.compose.material.icons.outlined.Timeline
import androidx.compose.material.icons.outlined.Vaccines
import androidx.compose.material.icons.outlined.Warning
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.EpisodeOut
import com.dossiermd.data.HubSummaryOut
import com.dossiermd.data.RecordOut
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.announcedAs
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint

// How one medical record (or episode) reads on its own page, and the icon and filter name its kind
// has on the timeline. Twin: iOS `UI/RecordFacts.swift`.

internal data class HistoryCategory(val label: String, val tone: Tone, val icon: ImageVector)

/** The timeline's filters, in the order they are offered. */
internal val HISTORY_CATEGORIES = listOf(
    "Conditions", "Allergies", "Medications", "Procedures", "Visits", "Tests", "Vaccines", "Episodes", "Incidents", "Other",
)

/** A timeline entry's kind ("Procedure", "Lab panel", "Episode · 2 h") → its filter, tone and icon. */
internal fun historyCategory(kind: String): HistoryCategory {
    val k = kind.lowercase()
    return when {
        "condition" in k -> HistoryCategory("Conditions", Tone.CLAY, Icons.Outlined.Favorite)
        "medication" in k || "supplement" in k -> HistoryCategory("Medications", Tone.PLUM, Icons.Outlined.Medication)
        "allerg" in k || "intoleran" in k -> HistoryCategory("Allergies", Tone.OCHRE, Icons.Outlined.Warning)
        "lab" in k || "test" in k || "screening" in k -> HistoryCategory("Tests", Tone.STEEL, Icons.Outlined.Science)
        "immunis" in k || "immuniz" in k || "vaccin" in k -> HistoryCategory("Vaccines", Tone.TEAL, Icons.Outlined.Vaccines)
        "procedure" in k || "surg" in k -> HistoryCategory("Procedures", Tone.STEEL, Icons.Outlined.MedicalServices)
        "incident" in k -> HistoryCategory("Incidents", Tone.CLAY, Icons.Outlined.PersonalInjury)
        "episode" in k -> HistoryCategory("Episodes", Tone.SAGE, Icons.Outlined.Bolt)
        "appointment" in k || "visit" in k -> HistoryCategory("Visits", Tone.TEAL, Icons.Outlined.Event)
        "measurement" in k -> HistoryCategory("Other", Tone.SAGE, Icons.Outlined.Timeline)
        else -> HistoryCategory("Other", Tone.MUTED, Icons.Outlined.Event)
    }
}

/** The tinted tile a record's kind is drawn in. Decorative: the kind is always beside it in words. */
@Composable
internal fun KindTile(kind: String) {
    val category = historyCategory(kind)
    Box(
        Modifier.size(34.dp).clip(ControlShape).background(toneTint(category.tone)),
        contentAlignment = Alignment.Center,
    ) { Icon(category.icon, contentDescription = null, tint = toneColor(category.tone), modifier = Modifier.size(18.dp)) }
}

internal fun recordKindLabel(type: String): String = type.replace('_', ' ').replaceFirstChar { it.uppercase() }

private fun isAllergy(type: String) = type == "allergy" || type == "intolerance"

/** The words a record's notes go under: on an allergy they say what to do about it. */
internal fun recordNotesLabel(type: String): String = if (isAllergy(type)) "What to do" else "Notes"

/** Everything one record says, as label and value, in reading order. Notes are last, except on an
 *  allergy, where what to do comes before the date. A current allergy's severity is its tag instead. */
internal fun recordFacts(r: RecordOut): List<Pair<String, String>> {
    val allergy = isAllergy(r.record_type)
    val ended = r.ended_on?.takeIf { it.isNotBlank() }
    val since = r.record_type == "condition" && ended == null && recordDateGroup(r) != RecordDateGroup.Unknown
    val dates = listOfNotNull(
        (if (since) "Since" else recordVocabulary(r.record_type).dateLabel) to recordDateLabel(r),
        ended?.let { (if (allergy || r.record_type == "condition") "Resolved" else "Ended") to fmtDate(it) },
    )
    val details = withoutOnsetKeys(r.details).orEmpty()
        .filter { (key, value) -> value.isNotBlank() && !(allergy && key == "severity" && recordStatus(r) != "Resolved") }
        .map { (key, value) -> recordDetailFact(key, value) }
    val about = listOfNotNull(
        codedTermLabel(r.code_system, r.code, r.code_display?.takeIf { !it.equals(r.title, ignoreCase = true) })
            ?.let { "Code" to it.removePrefix("Coded as ") },
        r.onset_age_years?.let { OnsetCopy.FIELD to onsetAgeLabel(it, r.onset_age_precision) },
        if (r.is_hereditary) "Inheritance" to recordKindLabel(r.inheritance_pattern ?: "unknown") else null,
    )
    val notes = listOfNotNull(r.body?.takeIf { it.isNotBlank() }?.let { recordNotesLabel(r.record_type) to it })
    return if (allergy) details + about + notes + dates else dates + details + about + notes
}

internal fun recordTag(r: RecordOut): Pair<String, Tone>? {
    if (r.record_type != "condition" && !isAllergy(r.record_type)) return null
    val status = recordStatus(r)
    if (status == "Resolved") return status to Tone.MUTED
    if (r.record_type == "condition") return status to Tone.OCHRE
    return r.details?.get("severity")?.takeIf { it.isNotBlank() }?.let { (severityLabel(it) ?: recordKindLabel(it)) to severityTone(it) }
}

/** The first card of a record's page: its kind and status, then its [facts]. */
@Composable
internal fun FactsCard(
    kind: String,
    tag: Pair<String, Tone>?,
    facts: List<Pair<String, String>>,
    below: @Composable ColumnScope.() -> Unit = {},
) {
    SectionCard {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            KindTile(kind)
            Text(kind, style = MaterialTheme.typography.titleSmall, modifier = Modifier.weight(1f))
            tag?.let { StatusTag(it.first, it.second) }
        }
        facts.forEach { (label, value) ->
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            Column(Modifier.fillMaxWidth().semantics(mergeDescendants = true) {}) {
                MutedText(label)
                Text(value, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.padding(top = 2.dp))
            }
        }
        below()
    }
}

/** One record's facts, the same on Medical history, Allergies and the page a document opens.
 *  [onAddNote] (writers only) is offered while the record has no notes. */
@Composable
internal fun RecordFactsCard(record: RecordOut, person: String? = null, onAddNote: (() -> Unit)? = null) {
    FactsCard(
        recordKindLabel(record.record_type),
        recordTag(record),
        listOfNotNull(person?.let { "Person" to it }) + recordFacts(record),
    ) {
        if (onAddNote != null && record.body.isNullOrBlank()) {
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            Column {
                MutedText(recordNotesLabel(record.record_type))
                TextButton(onClick = onAddNote, contentPadding = PaddingValues(0.dp)) { Text("+ Add a note", Modifier.announcedAs("Add a note")) }
            }
        }
    }
}

/** One episode's facts in the same card. */
@Composable
internal fun EpisodeFactsCard(episode: EpisodeOut) = FactsCard(
    "Episode",
    if (episode.ended_at == null) "Ongoing" to Tone.OCHRE else "Resolved" to Tone.MUTED,
    episodeFacts(episode) + listOfNotNull(episode.notes?.takeIf { it.isNotBlank() }?.let { "Notes" to it }),
)

/** The pencil in a record page's header. */
@Composable
internal fun EditAction(onClick: () -> Unit) {
    IconButton(onClick = onClick) { Icon(Icons.Outlined.Edit, contentDescription = "Edit") }
}

/** "+ Add" beside a section's label; [name] says what it adds to a screen reader. */
@Composable
internal fun AddAction(name: String, onClick: () -> Unit) {
    // A minimum of its own replaces Material's 58dp, which would leave a gap at the card's edge.
    TextButton(onClick = onClick, modifier = Modifier.defaultMinSize(minWidth = 1.dp), contentPadding = PaddingValues(0.dp)) {
        Text("+ Add", Modifier.announcedAs(name))
    }
}

/** A link to another page, as the last row of a card. */
@Composable
internal fun CardLink(text: String, onClick: () -> Unit) = Column {
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    Row(
        Modifier.fillMaxWidth().clickable(role = Role.Button, onClick = onClick).heightIn(min = 48.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(text, style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.primary, modifier = Modifier.weight(1f))
        Icon(Icons.AutoMirrored.Filled.KeyboardArrowRight, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

/** "Diabetes — Type 1 diabetes" beside that very record reads "Diabetes page". Twin: web `hubPageName`. */
internal fun hubPageName(hub: HubSummaryOut, recordTitle: String): String = "${hub.title.removeSuffix(" — $recordTitle")} page"

/** The row on a condition's record page that opens the page tracking it. */
@Composable
internal fun HubPageCard(hub: HubSummaryOut, recordTitle: String, onOpen: () -> Unit) = RecordListBody(
    listOf(RecordSection("Condition page", listOf(
        RecordRow(hubPageName(hub, recordTitle), "Everything tracked for this condition", RowTrail.Chevron, onClick = onOpen,
            leading = { KindTile("measurement") }),
    ))),
)
