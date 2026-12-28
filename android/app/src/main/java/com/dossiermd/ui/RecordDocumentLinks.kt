package com.dossiermd.ui

import androidx.compose.material3.TextButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.RecordOut
import com.dossiermd.data.Session
import com.dossiermd.ui.design.sectionReadError

// Twin: web components/RecordDocumentLinks.tsx ↔ iOS UI/RecordDocumentLinks.swift.
const val LINKED_DOCUMENTS_ERROR = "Could not load linked documents. Try again."
const val NO_LINKED_DOCUMENTS = "No linked documents."

/** The record-side half of the record ↔ document association: every document and whole
 *  collection linked to one record, metadata only — each opens its own detail; nothing here
 *  reads bytes, parses or extracts. A study's directly linked slices collapse into the study.
 *  A failed read says so with "Try again", never "No linked documents." Not vaulted: offline
 *  it is unavailable while the record itself stays readable. */
@Composable
fun RecordDocumentLinksPanel(
    repo: DossierMDRepository,
    session: Session,
    recordId: String,
    onOpenDocument: (String) -> Unit,
    onOpenCollection: (String) -> Unit,
) {
    if (!session.flag("documents")) return
    val fid = session.activeFamilyId
    var retry by remember(fid, recordId) { mutableStateOf(0) }
    val links by key(fid, recordId) {
        // Refresh bumps re-read in place; only another record or family shows "Loading…".
        featureLoad(session, listOf("documents"), listOf(fid, recordId, retry, DocumentsRefresh.version), identity = listOf(fid, recordId)) {
            repo.api.recordDocumentLinks(fid, recordId)
        }
    }
    SectionCard("Linked documents") {
        val answer = links
        when {
            answer == null -> MutedText("Loading…")
            answer.isFailure -> {
                MutedText(LINKED_DOCUMENTS_ERROR)
                TextButton(onClick = { OfflineState.retry(); retry++ }) { Text("Try again") }
            }
            else -> {
                val value = answer.getOrThrow()
                val collections = value.collections
                val documents = visibleRecordDocuments(value.documents, collections)
                val resource = listOf(linkedDocumentsOf(recordId))
                PrivateOmittedLine(resource, null)
                if (collections.isEmpty() && documents.isEmpty() && !PrivateOmitted.has(resource, null)) MutedText(NO_LINKED_DOCUMENTS)
                collections.forEach { c ->
                    RowItem(
                        title = c.name,
                        subtitle = if (c.document_count == 1) "1 file" else "${c.document_count} files",
                        onClick = { onOpenCollection(c.id) },
                    )
                }
                documents.forEach { d ->
                    RowItem(
                        title = d.displayName,
                        // One subtitle source on every client: web's scan/availability badge only
                        // (none → null → no subtitle line).
                        subtitle = scanStatusLabel(d.scan_status, d.file_available),
                        onClick = { onOpenDocument(d.id) },
                    )
                }
            }
        }
    }
}

/** The document/study side: the records one document or study is linked to, labelled by
 *  [linkedRecordOptions]. Negative copy only when the item lists no IDs; while the owner's
 *  records load it says so, and a failed read says so with "Try again" (ReadFact rule).
 *  Twin: iOS UI/RecordDocumentLinks.swift `LinkedRecordsCard`; web DocumentPage/CollectionPage
 *  `LinkedRecordChips`. [action] is the writer's "Link a record". */
@Composable
fun LinkedRecordsCard(
    linkedIds: List<String>,
    memberId: String,
    memberName: String?,
    records: Result<List<RecordOut>>?,
    onRetry: () -> Unit,
    onOpen: ((RecordOut) -> Unit)?,
    action: (@Composable () -> Unit)? = null,
) {
    // Loaded, linked, yet nothing resolves (another person's or a deleted record): no list,
    // like web's LinkedRecordChips returning null — only the writer's action keeps the card.
    val loaded = records?.getOrNull()
    val options = if (linkedIds.isNotEmpty() && loaded != null) {
        linkedRecordOptions(loaded, linkedIds, memberName, memberId)
    } else null
    if (options != null && options.isEmpty() && action == null) return
    SectionCard(LINKED_RECORDS_HEADING) {
        when {
            linkedIds.isEmpty() -> MutedText(NOT_LINKED_YET)
            records == null -> MutedText("Loading…")
            records.isFailure -> {
                MutedText(sectionReadError("linked records"))
                TextButton(onClick = { OfflineState.retry(); onRetry() }) { Text("Try again") }
            }
            else -> options.orEmpty().forEach { option ->
                RowItem(
                    title = option.label,
                    subtitle = option.record.record_type.replace('_', ' ').replaceFirstChar { it.uppercase() },
                    onClick = onOpen?.let { open -> { open(option.record) } },
                )
            }
        }
        action?.invoke()
    }
}
