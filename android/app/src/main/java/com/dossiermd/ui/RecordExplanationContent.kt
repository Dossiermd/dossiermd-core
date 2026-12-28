package com.dossiermd.ui

import androidx.compose.foundation.focusable
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.text
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.unit.dp
import com.dossiermd.data.*
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.Tone

/** One citation control for source fields, prose, comparisons and saved questions. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun ExplanationCitations(out: ExplanationOut, ids: List<String>, context: String, focus: MutableMap<String, FocusRequester>, onEvidence: (ExplanationOut, EvidenceBlock, String) -> Unit) {
    val result = out.result ?: return
    val numbers = explanationEvidenceNumbers(result)
    FlowRow(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        ids.forEach { id -> result.sources.flatMap { it.blocks }.firstOrNull { it.id == id }?.let { block ->
            val key = "${out.id}:$context:$id"
            // Remembered per (map, key): the map is the reader's shared registry that returns focus to this citation.
            val requester = remember(focus, key) { focus.getOrPut(key) { FocusRequester() } }
            TextButton(onClick = { onEvidence(out, block, key) }, modifier = Modifier.focusRequester(requester).focusable().semantics { contentDescription = "View source ${numbers[id]} for ${block.label}" }) { Text("[${numbers[id]}]") }
        } }
    }
}

/** A section's heading inside a [SectionCard] — the same small tracked micro-label [SectionCard]'s
 *  own `title` slot renders (same style, same spacing, since this is just the first item in the same
 *  column), marked as an accessibility heading so TalkBack can jump the reader's sections directly.
 *  [SectionCard]'s `title` param has no heading semantics of its own, and this file doesn't own
 *  `Common.kt` to add them there.
 *
 *  [SectionLabel] renders (and so exposes to semantics) the UPPERCASED string, same as [StatusTag] —
 *  so, like [StatusTag], this clears and re-sets semantics to the original-case [text] rather than
 *  reusing [SectionLabel] directly, or a screen reader announces the shouted glyphs, not the words. */
@Composable
internal fun SectionHeading(text: String) {
    Text(
        text.uppercase(),
        style = MaterialTheme.typography.labelSmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.clearAndSetSemantics { heading(); this.text = AnnotatedString(text) },
    )
}

/** Tone for a comparison item's status tag — mirrors the grouping heading it sits beside. */
private fun comparisonStatusTone(status: ComparisonItemStatus): Tone = when (status) {
    ComparisonItemStatus.changed -> Tone.OCHRE
    ComparisonItemStatus.same -> Tone.SAGE
    ComparisonItemStatus.cannot_compare -> Tone.MUTED
}

@Composable
internal fun ExplanationContent(out: ExplanationOut, canSave: Boolean, saving: Boolean, focus: MutableMap<String, FocusRequester>, onEvidence: (ExplanationOut, EvidenceBlock, String) -> Unit, onSave: (ExplanationOut, Int, Boolean) -> Unit, isDemo: Boolean = false) {
    val result = out.result ?: return
    var details by remember(out.id) { mutableStateOf(false) }
    var about by remember(out.id) { mutableStateOf(false) }
    if (result.historical || out.state == ExplanationOutState.historical) SectionCard { MutedText("Saved historical explanation — current record not verified") }
    if (result.comparison != null) {
        SectionCard {
            SectionHeading("Comparison with an earlier record")
            for ((index, label) in listOf(1 to "Earlier record", 0 to "Current record")) {
                Text("$label: ${explanationTitle(result.sources[index]).title}", style = MaterialTheme.typography.titleMedium)
                MutedText(explanationDate(result.sources[index]))
                MutedText(explanationVisibleCoverage(result.sources[index]))
            }
            MutedText("These are literal recorded differences, not a judgement of improvement or worsening.")
        }
        listOf(ComparisonItemStatus.changed to "What changed", ComparisonItemStatus.same to "What stayed the same", ComparisonItemStatus.cannot_compare to "What cannot be compared").forEach { (status, heading) ->
            val items = result.comparison.items.filter { it.status == status }
            if (items.isNotEmpty()) SectionCard {
                SectionHeading(heading)
                items.forEachIndexed { index, item ->
                    RowItem(
                        title = item.label,
                        subtitle = item.reason?.let(::comparisonReasonText).orEmpty(),
                        trailing = { StatusTag(heading, comparisonStatusTone(status)) },
                        showDivider = false,
                    )
                    listOf(1 to item.left_evidence_ids, 0 to item.right_evidence_ids).forEach { (side, ids) ->
                        MutedText(if (side == 1) "Earlier" else "Current")
                        if (ids.isEmpty()) MutedText("Not recorded in this selection")
                        else ids.forEach { id -> result.sources[side].blocks.firstOrNull { it.id == id }?.let { block ->
                            val facts = explanationFacts(result.sources[side], block)
                            if (facts.isEmpty()) Text(block.text) else facts.forEach { (label2, value) -> Text("$label2: ${if (value == "Not recorded") "Not recorded in this selection" else value}") }
                        } }
                        ExplanationCitations(out, ids, "comparison:$status:$index:$side", focus, onEvidence)
                    }
                }
            }
        }
    } else {
        val selectedDetails: @Composable () -> Unit = {
            SectionCard {
                if (result.mode == ExplanationResultMode.basic) SectionHeading("Original text and details")
                if (result.mode == ExplanationResultMode.basic) MutedText(if (isDemo) "No AI explanation has been saved for this demo record. You can still explore the original record, its details and comparisons." else "A plain-language explanation isn’t available for this record yet.")
                if (result.mode == ExplanationResultMode.explanation) TextButton(onClick = { details = !details }) { Text("Selected source details") }
                result.sources.forEachIndexed { index, snapshot ->
                    if (index > 0) Text("Related context: ${explanationTitle(snapshot).title}", style = MaterialTheme.typography.titleMedium)
                    MutedText(explanationVisibleCoverage(snapshot))
                    if (result.mode == ExplanationResultMode.basic || details) snapshot.blocks.forEach { block ->
                        val facts = explanationFacts(snapshot, block)
                        if (facts.isNotEmpty()) {
                            facts.forEach { (label, value) ->
                                if (snapshot.source.kind != SourceKind.document) Text(label, style = MaterialTheme.typography.labelLarge)
                                Text(value)
                            }
                            ExplanationCitations(out, listOf(block.id), "field", focus, onEvidence)
                        }
                    }
                }
            }
        }
        if (result.mode == ExplanationResultMode.basic) selectedDetails()
        explanationSections(result).forEach { (key, heading) ->
            SectionCard {
                SectionHeading(heading)
                if (key == "next_steps") MutedText("This is the plan documented at that time, not a new instruction.")
                if (key == "questions") MutedText("Suggestions for a conversation, not statements from the source.")
                if (key == "terms") result.terms.forEachIndexed { index, term ->
                    Text(term.term, style = MaterialTheme.typography.labelLarge)
                    result.references.firstOrNull { it.id == term.reference_id }?.let { MutedText(it.definition); MutedText("${it.source_title} · Reviewed ${fmtDate(it.reviewed_on)} · ${it.version}") }
                    ExplanationCitations(out, term.evidence_ids, "term:$index", focus, onEvidence)
                } else result.statements.forEachIndexed { index, statement -> if (statement.section.name == key) {
                    Text(statement.text)
                    ExplanationCitations(out, statement.evidence_ids, "statement:$index", focus, onEvidence)
                    if (statement.section == ExplanationStatementSection.questions) {
                        val saved = index in result.saved_question_indices
                        if (saved) StatusTag("Saved with this explanation", Tone.MUTED)
                        if (canSave) TextButton(enabled = !saving, onClick = { onSave(out, index, !saved) }) { Text(if (saved) "Remove saved question" else "Save question") }
                    }
                } }
            }
        }
        if (result.mode == ExplanationResultMode.explanation) selectedDetails()
    }
    SectionCard {
        TextButton(onClick = { about = !about }) { Text("About this explanation") }
        if (about) {
            MutedText("The original record remains authoritative.")
            result.sources.forEach { snapshot ->
                explanationTitle(snapshot).exactFilename?.let { MutedText("Filename: $it") }
                snapshot.coverage.method?.let { MutedText("Extraction method: $it") }
            }
            MutedText("Created: ${fmtDateTime(result.generated_at)}")
            result.provenance?.let { MutedText("Model: ${it.model} · ${it.profile_version}") }
        }
    }
}
