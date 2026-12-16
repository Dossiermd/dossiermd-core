package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.key
import androidx.compose.runtime.rememberUpdatedState
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.LabCatalog
import com.dossiermd.data.LabPanelOut
import com.dossiermd.data.LabPanelUpdate
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.CancellationException
import retrofit2.HttpException

// Twins: web AddLabPanelDialog and iOS AddLabPanelDialog show actionable JSON 4xx details.
internal fun labPanelWriteError(error: Throwable, fallback: String): String {
    if (OfflinePolicy.isTransportFailure(error)) return OFFLINE_WRITE_MESSAGE
    if (error is HttpException && OfflinePolicy.isApiRejection(error, (400..499).toSet())) {
        return friendlyWriteError(error, fallback)
    }
    return fallback
}

// Twin: iOS runFormWrite.onFailure; notify the owner before FormWriteState maps display copy.
private suspend fun labPanelWrite(onFailure: ((Throwable) -> Unit)?, create: Boolean = false, write: suspend () -> LabPanelOut): LabPanelOut {
    try {
        return write()
    } catch (cancelled: CancellationException) {
        throw cancelled
    } catch (failure: Exception) {
        // A role downgrade still allows reads. Peek so the mapper can consume the same body.
        val readOnly = failure is HttpException && failure.code() == 403 &&
            OfflinePolicy.isApiRejection(failure) && runCatching {
                val body = failure.response()?.errorBody()?.source()?.peek()?.use { it.readUtf8() }.orEmpty()
                serverDetail(body)?.contains("read-only access") == true
            }.getOrDefault(false)
        // TWIN: iOS lab resource refusals retain the form. Only a revoked session or
        // membership denial may retire a create; a resource-level 403 is recoverable here.
        val membershipDenied = failure is HttpException && failure.code() == 403 &&
            OfflinePolicy.isApiRejection(failure) && runCatching {
                val body = failure.response()?.errorBody()?.source()?.peek()?.use { it.readUtf8() }.orEmpty()
                serverDetail(body) == "not a member of this family"
            }.getOrDefault(false)
        if (!readOnly && (!create || membershipDenied ||
                OfflinePolicy.isApiRejection(failure, setOf(401)))) onFailure?.invoke(failure)
        throw failure
    }
}

/** One bounded write boundary for lab create/edit on Labs, Person and document review. */
@Composable
internal fun PersistedLabPanelDialog(
    repo: DossierMDRepository,
    fid: String,
    memberId: String,
    catalog: LabCatalog?,
    onDismiss: () -> Unit,
    onSaved: (LabPanelOut) -> Unit,
    panel: LabPanelOut? = null,
    seed: LabPanelSeed? = null,
    onFailure: ((Throwable) -> Unit)? = null,
    session: com.dossiermd.data.Session,
    visible: Boolean = true,
) = key(repo, fid, memberId, panel?.id, panel?.document_id, seed) {
    val currentSession = rememberUpdatedState(session)
    val owner = rememberFeatureReadOwner(session, listOf("labs"), listOf(fid, memberId, panel?.id, panel?.document_id, seed?.documentId, seed), live = true)
    val memory = rememberCreateFormMemory(repo, fid, listOf(memberId, panel?.id, seed))
    val write = rememberCreateFormWrite(repo, fid, listOf(memberId, panel?.id, seed), failureMessage = ::labPanelWriteError, memory = memory)
    LaunchedEffect(owner) { if (!owner.allowed) memory.clearForm() }
    AddLabPanelDialog(
        memberId = memberId, catalog = catalog, panel = panel, seed = seed,
        saving = write.busy, error = write.error, availabilitySession = session,
        createWrite = if (panel == null) write else null, visible = visible && owner.allowed, memory = memory,
        onDismiss = { if (!write.busy) onDismiss() },
        onSave = { create ->
            if (owner.allowed && currentSession.value.canEdit && currentSession.value.activeFamilyId == fid && !currentSession.value.featureFlagsError) {
                write.runKeyed(repo, fid, memberId, "lab-panels", create,
                    write = { frozen ->
                        owner.assertCurrent()
                        if (!session.canEdit || session.activeFamilyId != fid) throw CancellationException("Lab editor retired")
                        val saved = labPanelWrite(onFailure, create = true) { repo.api.createLabPanel(frozen.owner.familyId, frozen.requestBody(), frozen.key) }
                        owner.assertCurrent()
                        saved
                    },
                    // TWIN: iOS AddLabPanelDialog.resetCreateFields / web AddLabPanelDialog.reset after ACK.
                    onSuccess = { saved -> owner.assertCurrent(); memory.clearForm(); onSaved(saved) })
            }
        },
        onUpdate = panel?.let { recorded -> { update: LabPanelUpdate, clear: Set<String> ->
            var saved: LabPanelOut? = null
            write.run("Could not save results. Try again.",
                write = {
                    owner.assertCurrent()
                    if (!session.canEdit || session.activeFamilyId != fid) throw CancellationException("Lab editor retired")
                    saved = owner.read { labPanelWrite(onFailure) { repo.api.updateLabPanel(fid, recorded.id, update.toBody(clear)) } }
                },
                onSuccess = { owner.assertCurrent(); saved?.let(onSaved) })
        } },
    )
}
