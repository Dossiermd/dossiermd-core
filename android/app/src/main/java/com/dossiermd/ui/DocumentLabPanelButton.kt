package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.LabPanelOut

/** Manual results reuse the panel form and retain the source report, on every plan. */
@Composable
fun DocumentLabPanelButton(
    repo: DossierMDRepository,
    session: com.dossiermd.data.Session,
    doc: DocumentOut,
    label: String = "Add lab results by hand",
    onSaved: (LabPanelOut) -> Unit = {},
) {
    if (!session.canEdit || doc.exclude_from_processing || scanGateFor(doc) != ScanGate.OPEN) return
    val fid = session.activeFamilyId
    val sourceKeys = listOf("documents", "labs")
    val owner = rememberFeatureReadOwner(session, sourceKeys, listOf(doc.id, doc.member_id, doc.exclude_from_processing, doc.scan_status))
    var open by remember(owner, doc.id) { mutableStateOf(false) }
    val catalog by featureLoad(session, sourceKeys, listOf(owner, open)) { if (open) repo.api.labCatalog(fid) else null }
    if (!owner.allowed) return
    TextButton(onClick = { if (owner.allowed) open = true }) { Text(label) }
    run {
        val seed = remember(doc.id) { LabPanelSeed("custom", "Test results", doc.document_date, doc.id, emptyList()) }
        PersistedLabPanelDialog(repo, fid, doc.member_id, catalog?.getOrNull(), seed = seed,
            visible = open,
            onDismiss = { open = false },
            onSaved = { owner.assertCurrent(); open = false; onSaved(it) },
            session = session,
        )
    }
}
