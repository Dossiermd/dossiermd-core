package com.dossiermd.ui

import androidx.compose.runtime.*
import com.dossiermd.data.*
import java.time.LocalDate

/** One write boundary for Track and Person: retain the filled form until acknowledged. */
@Composable
internal fun PersistedAssessmentDialog(
    repo: DossierMDRepository,
    fid: String,
    memberId: String,
    catalog: List<QuestionnaireDefOut>,
    defaultKey: String?,
    crisis: CrisisResourcesOut? = null,
    todayDate: LocalDate = com.dossiermd.ui.todayDate(),
    onDismiss: () -> Unit,
    onSaved: (AssessmentCreate) -> Unit,
    visible: Boolean = true,
) = key(repo, fid, memberId) {
    val memory = rememberCreateFormMemory(repo, fid, memberId)
    val write = rememberCreateFormWrite(repo, fid, memberId, memory = memory)
    TakeAssessmentDialog(catalog, defaultKey, crisis,
        onDismiss = onDismiss,
        onSave = { draft ->
            write.runKeyed(repo, fid, memberId, "assessments", draft.copy(member_id = memberId),
                write = { frozen -> repo.api.createAssessment(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                onSuccess = { saved -> memory.clearForm(); onSaved(AssessmentCreate(member_id = saved.member_id,
                    questionnaire_key = saved.questionnaire_key, taken_on = saved.taken_on, answers = saved.answers, notes = saved.notes)) })
        }, todayDate = todayDate, saving = write.busy, saveError = write.error,
        createWrite = write, visible = visible, memory = memory)
}
