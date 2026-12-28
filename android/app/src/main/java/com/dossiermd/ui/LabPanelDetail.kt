package com.dossiermd.ui

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.*
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.tabular

/** A comparison is always the same person's earlier panel of the same type. No unit conversion
 * or inferred clinical change is performed: each recorded result retains its own unit. */
internal fun previousLabPanel(panel: LabPanelOut, history: List<LabPanelOut>): LabPanelOut? = history
    .filter { it.member_id == panel.member_id && it.panel_type == panel.panel_type && it.collected_on < panel.collected_on }
    .maxWithOrNull(compareBy<LabPanelOut> { it.collected_on }.thenBy { it.created_at.orEmpty() })

// TWIN: web labs.ts resultValue/referenceText ↔ iOS Screens/LabsScreen.swift labValue.
internal fun labResultNumber(result: LabResultOut, locale: String = java.util.Locale.getDefault().toLanguageTag()): String =
    result.value?.let { formatLabValue(result.analyte, it, result.unit, locale) } ?: result.value_text ?: "—"
/** A numeric range as the result shows it ("3.5–5.1", "≥ 3.5", "≤ 5.1"), or null with no bound. */
internal fun labRangeText(
    analyte: String, low: Double?, high: Double?, unit: String?,
    locale: String = java.util.Locale.getDefault().toLanguageTag(),
): String? {
    fun format(v: Double) = formatLabValue(analyte, v, unit, locale)
    return when {
        low != null && high != null -> "${format(low)}–${format(high)}"
        low != null -> "≥ ${format(low)}"
        high != null -> "≤ ${format(high)}"
        else -> null
    }
}
/** A suggested range carries " (suggested)"; "Not provided" never does. TWIN: web referenceText +
 *  refSourceSuffix ↔ iOS ReportsScreen.swift reportLabRange. */
internal fun labResultRange(result: LabResultOut, locale: String = java.util.Locale.getDefault().toLanguageTag()): String {
    val range = result.ref_text?.takeIf { it.isNotBlank() }
        ?: labRangeText(result.analyte, result.ref_low, result.ref_high, result.unit, locale)
        ?: return "Not provided"
    return range + refSourceSuffix(result.ref_source)
}
internal fun labResultFlag(result: LabResultOut): String = when (result.flag) {
    "normal" -> "In range"
    "critical_low" -> "Critical low"
    "critical_high" -> "Critical high"
    else -> result.flag.replace('_', ' ').replaceFirstChar { it.uppercase() }
}

@Composable
internal fun LabPanelDetail(
    repo: DossierMDRepository, familyId: String, panel: LabPanelOut, history: List<LabPanelOut>,
    catalog: LabCatalog?, memberName: String?, onBack: () -> Unit, onDelete: (() -> Unit)?,
    onEdit: (() -> Unit)? = null,
    embedded: Boolean = false,
    session: Session,
) {
    var mode by rememberSaveable(panel.id) { mutableStateOf("results") }
    var optionsOpen by remember(panel.id) { mutableStateOf(false) }
    val previous = previousLabPanel(panel, history)
    val back = { if (mode == "results") onBack() else mode = "results" }
    if (!embedded) BackHandler(onBack = back)
    ScreenColumn(panel.panel_name, eyebrow = "Records · Lab results",
        intro = listOfNotNull(memberName, fmtDate(panel.collected_on), panel.lab_name).joinToString(" · "),
        onBack = if (embedded) null else back, trailing = {
            if (onDelete != null || onEdit != null) Box {
                IconButton(onClick = { optionsOpen = true }) { Icon(Icons.Outlined.MoreVert, "Panel options") }
                DropdownMenu(expanded = optionsOpen, onDismissRequest = { optionsOpen = false }) {
                    if (onEdit != null) {
                        DropdownMenuItem(text = { Text("Edit panel") }, onClick = { optionsOpen = false; onEdit() })
                    }
                    if (onDelete != null) {
                        DropdownMenuItem(text = { Text("Delete panel") }, onClick = { optionsOpen = false; onDelete() })
                    }
                }
            }
        }, footer = {
            OutlinedButton(onClick = { mode = if (mode == "compare") "results" else "compare" },
                enabled = previous != null, modifier = Modifier.weight(1f), shape = RoundedCornerShape(12.dp)) {
                Text(if (mode == "compare") "Current results" else previous?.let { "Compare with ${fmtDate(it.collected_on)}" } ?: "Compare")
            }
            Button(onClick = { mode = if (mode == "trends") "results" else "trends" }, shape = RoundedCornerShape(12.dp)) {
                Text(if (mode == "trends") "Results" else "Trends")
            }
        }) {
        if (mode == "trends") {
            SectionCard("Trends") {
                LabTrendSection(repo, familyId, panel.member_id,
                    history.filter { it.member_id == panel.member_id }, catalog,
                    session = session,
                )
            }
        } else {
            if (mode == "compare" && previous != null) {
                SectionLabel("Current · ${fmtDate(panel.collected_on)}")
                LabResultTable(panel, catalog)
                SectionLabel("Previous · ${fmtDate(previous.collected_on)}")
                LabResultTable(previous, catalog)
            } else LabResultTable(panel, catalog)
            if (panel.fasting) MutedText("Fasting sample")
            panel.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
        }
        MedicalDisclaimer(LAB_DISCLAIMER)
    }
}

/** Canonical reported-result table, reused for the current and comparison panels. */
@Composable
internal fun LabResultTable(panel: LabPanelOut, catalog: LabCatalog?) {
    val large = LocalDensity.current.fontScale > 1.3f
    val labels = catalog?.analytes.orEmpty().associate { it.key to it.label }
    Card(shape = CardShape, border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface,
            contentColor = MaterialTheme.colorScheme.onSurface), modifier = Modifier.fillMaxWidth()) {
        if (!large) Surface(color = MaterialTheme.colorScheme.surfaceVariant) {
            Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Analyte", Modifier.weight(1.4f), style = MaterialTheme.typography.bodySmall)
                Text("Result", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall, textAlign = TextAlign.End)
                Text("Range", Modifier.weight(1f), style = MaterialTheme.typography.bodySmall, textAlign = TextAlign.End)
            }
        }
        if (panel.results.isEmpty()) Text("No results recorded.", Modifier.padding(14.dp))
        panel.results.forEach { result ->
            val label = labels[result.analyte] ?: result.analyte.replace('_', ' ').replaceFirstChar { it.uppercase() }
            if (large) Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                Text(label, style = MaterialTheme.typography.titleSmall)
                Text(listOfNotNull(labResultNumber(result), result.unit).joinToString(" "),
                    style = MaterialTheme.typography.titleMedium.tabular(), fontWeight = FontWeight.SemiBold)
                Text(labResultFlag(result), style = MaterialTheme.typography.bodySmall)
                Text("Range · ${labResultRange(result)}", style = MaterialTheme.typography.bodySmall.tabular(),
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                result.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
            } else Row(Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 12.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Column(Modifier.weight(1.4f)) {
                    Text(label, style = MaterialTheme.typography.titleSmall)
                    result.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
                }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp), horizontalAlignment = Alignment.End) {
                    Text(labResultNumber(result), style = MaterialTheme.typography.titleSmall.tabular())
                    Text(labResultFlag(result), style = MaterialTheme.typography.bodySmall)
                }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp), horizontalAlignment = Alignment.End) {
                    Text(labResultRange(result), style = MaterialTheme.typography.bodySmall.tabular(),
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                    result.unit?.let { Text(it, style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant) }
                }
            }
        }
    }
}
