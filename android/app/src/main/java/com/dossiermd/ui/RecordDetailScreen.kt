package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.ui.design.TextButton

/** One record's canonical READ view, reachable from a document or study for every role
 *  (route `record/{recordId}`; no hub or extra flag). Content comes from the single-record read
 *  (offline: the vaulted records snapshot); the linked-documents panel loads separately, so a
 *  failed association read never hides the record. Twin: web RecordDetailDialog read view ↔
 *  iOS Screens/RecordDetailScreen.swift. */
@Composable
fun RecordDetailScreen(
    repo: DossierMDRepository,
    session: Session,
    recordId: String,
    onBack: (() -> Unit)?,
    onOpenDocument: (String) -> Unit,
    onOpenCollection: (String) -> Unit,
) {
    key(repo, session.me.id, session.activeFamilyId, session.role, recordId) {
        val fid = session.activeFamilyId
        var retry by remember { mutableStateOf(0) }
        val record by featureLoad(session, emptyList(), listOf(fid, recordId, retry)) {
            repo.api.record(fid, recordId)
        }
        val members by featureLoad(session, emptyList(), fid) { repo.api.members(fid) }
        val r = record?.getOrNull()
        ScreenColumn(r?.title ?: "Record", onBack = onBack) {
            val answer = record
            when {
                answer == null -> SectionCard { MutedText("Loading…") }
                answer.isFailure -> SectionCard {
                    val notFound = (answer.exceptionOrNull() as? retrofit2.HttpException)?.code() == 404
                    MutedText(recordReadFailureMessage(notFound))
                    if (!notFound) TextButton(onClick = { OfflineState.retry(); retry++ }) { Text("Try again") }
                }
                r != null -> RecordFactsCard(
                    r,
                    person = members?.getOrNull()?.firstOrNull { it.id == r.member_id }?.display_name ?: UNKNOWN_PERSON,
                )
            }
            RecordDocumentLinksPanel(repo, session, recordId, onOpenDocument, onOpenCollection)
        }
    }
}
