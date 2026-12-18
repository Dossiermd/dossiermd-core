package com.dossiermd.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.LabCatalog
import com.dossiermd.data.LabPanelOut
import com.dossiermd.data.labPanelHistory

// Twin: web components/DocumentLabPanels.tsx ↔ iOS UI/DocumentLabPanels.swift.
const val ADD_ANOTHER_LAB_PANEL = "Add another lab panel"
const val SAVED_PANELS_READ_FAILED = "Couldn't check saved lab panels. Try again."
fun editSavedPanelLabel(panel: LabPanelOut) = "Edit saved panel: ${panel.panel_name}"
fun openSavedPanelLabel(panel: LabPanelOut) = "Open saved panel: ${panel.panel_name}"

/**
 * Every lab panel linked to one document. [panels] is the family's WHOLE panel history (a panel
 * can belong to another person in the family; null until a whole read lands, so an incomplete or
 * failed read offers no create), filtered here by `document_id`. A panel saved on this visit
 * stays listed while the list catches up.
 */
data class DocumentLabReview(
    val documentId: String,
    val panels: List<LabPanelOut>? = null,
    val confirmed: List<LabPanelOut> = emptyList(),
) {
    val linked: List<LabPanelOut>
        get() {
            // A panel saved on this visit replaces its listed copy (an edit shows at once).
            val listed = panels.orEmpty().filter { it.document_id == documentId }
                .map { listedPanel -> confirmed.firstOrNull { it.id == listedPanel.id } ?: listedPanel }
            return listed + confirmed.filter { saved -> listed.none { it.id == saved.id } }
        }
    /** A create is offered only from a whole read that found no linked panel. */
    val canCreate: Boolean get() = panels != null && linked.isEmpty()
    /** "Add another lab panel": a blank manual draft, only after a whole read found one. */
    val canAddAnother: Boolean get() = panels != null && linked.isNotEmpty()
    val savedThisVisit: Boolean get() = confirmed.isNotEmpty()
    fun saved(panel: LabPanelOut): DocumentLabReview = copy(confirmed = confirmed.filterNot { it.id == panel.id } + panel)
}

/** The family's whole panel history, never one person's; an incomplete read is a failure. */
internal suspend fun readDocumentLabPanels(repo: DossierMDRepository, owner: FeatureReadOwner, fid: String): List<LabPanelOut> =
    owner.read { repo.api.labPanelHistory(fid, null) }.completeOrThrow()

/** The linked-panel list: one "Edit saved panel" choice per panel, saved by its own id with its
 *  own person (the app's selected person never changes), a Retry when the read failed (never a
 *  create), and "Add another lab panel" only after a whole read found at least one. */
@Composable
internal fun DocumentLabPanels(
    repo: DossierMDRepository,
    session: com.dossiermd.data.Session,
    doc: DocumentOut,
    review: DocumentLabReview,
    readError: String?,
    editable: Boolean,
    catalog: LabCatalog?,
    onRetry: () -> Unit,
    onSaved: (LabPanelOut) -> Unit,
) {
    var editing by remember(doc.id) { mutableStateOf<LabPanelOut?>(null) }
    var opened by remember(doc.id) { mutableStateOf<String?>(null) }
    val linked = review.linked
    if (linked.isNotEmpty()) {
        MutedText(if (linked.size == 1) "Saved as a lab panel" else "Saved as ${linked.size} lab panels")
        linked.forEach { panel ->
            if (editable) {
                TextButton(onClick = { editing = panel }, modifier = Modifier.testTag("document.panel.${panel.id}")) {
                    Text(editSavedPanelLabel(panel))
                }
            } else {
                TextButton(onClick = { opened = if (opened == panel.id) null else panel.id }) { Text(openSavedPanelLabel(panel)) }
                if (opened == panel.id) LabPanelRow(panel, catalog = catalog)
            }
        }
    }
    readError?.let {
        Text(it, color = MaterialTheme.colorScheme.error)
        TextButton(onClick = onRetry) { Text("Try again") }
    }
    if (editable && review.canAddAnother) DocumentLabPanelButton(repo, session, doc, label = ADD_ANOTHER_LAB_PANEL, onSaved = onSaved)
    editing?.let { panel ->
        PersistedLabPanelDialog(repo, session.activeFamilyId, panel.member_id, catalog, panel = panel,
            onDismiss = { editing = null },
            onSaved = { editing = null; onSaved(it) },
            session = session,
        )
    }
}

/** The document detail's lab-panel card: the linked panels (any person in the family), the
 *  manual create only from a whole read that found none, and a panel-only retry. Needs `labs`,
 *  never `lab_extraction`, and sends no extraction request. TWIN: web DocumentPage
 *  `DocumentLabPanels` ↔ iOS DocumentDetail `DocumentLinkedPanels`. */
@Composable
internal fun DocumentLinkedPanels(repo: DossierMDRepository, session: com.dossiermd.data.Session, doc: DocumentOut, editable: Boolean) {
    if (doc.exclude_from_processing || scanGateFor(doc) != ScanGate.OPEN) return
    val fid = session.activeFamilyId
    val owner = rememberFeatureReadOwner(session, listOf("documents", "labs"), listOf(doc.id, doc.member_id), live = true)
    var review by remember(owner, doc.id) { mutableStateOf(DocumentLabReview(doc.id)) }
    var readError by remember(owner, doc.id) { mutableStateOf<String?>(null) }
    var reads by remember(owner, doc.id) { mutableIntStateOf(0) }
    LaunchedEffect(owner, doc.id, reads) {
        if (!owner.allowed) return@LaunchedEffect
        readError = null
        val panels = boundedRead { readDocumentLabPanels(repo, owner, fid) }
        owner.assertCurrent()
        panels.onSuccess { review = review.copy(panels = it) }.onFailure { readError = SAVED_PANELS_READ_FAILED }
    }
    if (!owner.allowed) return
    val hasLinked = review.linked.isNotEmpty()
    val catalog by featureLoad(session, listOf("labs"), listOf(owner, hasLinked)) { if (hasLinked) repo.api.labCatalog(fid) else null }
    val canCreate = editable && review.canCreate && doc.parse_status == "parsed"
    if (!hasLinked && readError == null && !canCreate) return
    SectionCard(title = "Lab results") {
        if (canCreate) DocumentLabPanelButton(repo, session, doc) { review = review.saved(it) }
        DocumentLabPanels(repo, session, doc, review, readError, editable, catalog?.getOrNull(),
            onRetry = { reads++ }, onSaved = { review = review.saved(it) })
    }
}
