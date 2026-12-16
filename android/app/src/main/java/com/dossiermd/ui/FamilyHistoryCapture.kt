package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session

// Family-history capture: a thin two-stage coordinator over the ONE person form
// (AddMemberDialog) and the ONE record form (AddRecordDialog) — no second editor.
// Twins: web `components/FamilyHistoryCapture.tsx` ↔ iOS `Screens/FamilyHistoryCapture.swift`.

object FamilyHistoryCopy {
    const val ADD_RELATIVE = "Add a relative"
    const val SAVE_RELATIVE = "Save relative"
    const val CONDITION_FAILED = "Relative saved. The condition wasn't saved. Try again."
}

/** Whose family history a screen shows. Pending while a non-self candidate waits for the roster. */
sealed class FamilyHistorySubject {
    data object Pending : FamilyHistorySubject()
    data class Resolved(val memberId: String?) : FamilyHistorySubject()
}

/** The candidate when it is in this family's roster, else the caller; [rosterIds] null = not loaded.
 *  A foreign or deleted id (or an unreadable roster) never roots a read. */
fun familyHistorySubject(candidate: String?, selfMemberId: String?, rosterIds: List<String>?): FamilyHistorySubject = when {
    candidate == null || candidate == selfMemberId -> FamilyHistorySubject.Resolved(selfMemberId)
    rosterIds == null -> FamilyHistorySubject.Pending
    candidate in rosterIds -> FamilyHistorySubject.Resolved(candidate)
    else -> FamilyHistorySubject.Resolved(selfMemberId)
}

/**
 * Stage 1 saves the relative (ONE POST /members, its relationship to [subjectId] inside); stage 2
 * adds their condition with the record form, relevant to blood relatives by default. Each stage owns
 * its own keyed create, so a condition failure retries only the condition (same key, same saved
 * person) and closing never deletes the saved relative. The caller keys this to account + family +
 * subject, so a boundary drops it and a late completion has nothing to apply to.
 */
@Composable
internal fun FamilyHistoryCapture(
    repo: DossierMDRepository,
    session: Session,
    familyId: String,
    subjectId: String?,
    members: List<MemberDto>,
    onChanged: () -> Unit,
    onClose: () -> Unit,
) {
    val memberWrite = rememberCreateFormWrite(repo, familyId, "history-relative")
    val conditionWrite = rememberCreateFormWrite(repo, familyId, "history-condition")
    var savedId by rememberSaveable(familyId, subjectId) { mutableStateOf<String?>(null) }
    var savedName by rememberSaveable(familyId, subjectId) { mutableStateOf("") }
    val relativeId = savedId
    if (relativeId == null) {
        AddMemberDialog(
            members = members,
            defaultAnchorId = subjectId,
            onDismiss = { if (!memberWrite.busy) onClose() },
            title = FamilyHistoryCopy.ADD_RELATIVE,
            submitLabel = FamilyHistoryCopy.SAVE_RELATIVE,
            saving = memberWrite.busy,
            write = memberWrite,
            onRetry = { memberWrite.retry() },
            onStartNewAfterReview = { memberWrite.startNewAfterReview() },
            onSave = { body ->
                if (canEdit(session) && session.activeFamilyId == familyId && !OfflineState.offline) {
                    memberWrite.runKeyed(repo, familyId, subjectId.orEmpty(), "members", body,
                        write = { frozen -> repo.api.createMember(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                        onSuccess = { created ->
                            savedId = created.id; savedName = created.display_name
                            MembersRefresh.bump(); onChanged()
                        })
                }
            },
        )
    } else {
        AddRecordDialog(
            memberId = relativeId,
            repo = repo,
            familyId = familyId,
            memberName = savedName,
            // Closing keeps the saved relative: nothing is deleted.
            onDismiss = { if (!conditionWrite.busy) onClose() },
            defaultType = "condition",
            allowedTypes = listOf("condition"),
            defaultHereditary = true,
            busy = conditionWrite.busy,
            write = conditionWrite,
            onRetry = { conditionWrite.retry() },
            session = session,
            // The relative stays saved; only the condition is retried (same key, same person).
            notice = if (conditionWrite.error != null) FamilyHistoryCopy.CONDITION_FAILED else null,
            onSave = { record ->
                if (canEdit(session) && session.activeFamilyId == familyId && !OfflineState.offline) {
                    conditionWrite.runKeyed(repo, familyId, relativeId, "records", record,
                        write = { frozen -> repo.api.createRecord(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                        onSuccess = { onChanged(); onClose() })
                }
            },
        )
    }
}
