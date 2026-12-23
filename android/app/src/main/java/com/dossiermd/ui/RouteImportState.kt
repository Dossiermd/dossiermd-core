package com.dossiermd.ui

import android.content.Context
import android.net.Uri
import androidx.compose.runtime.*
import com.dossiermd.data.AppGson
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.QuickLogOutcome
import kotlinx.coroutines.*
import okhttp3.MultipartBody
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.RequestBody.Companion.toRequestBody

/** Keep one selected route and its read bytes until acknowledged or explicitly discarded.
 *
 *  One canonical keyed attempt ([write]). The file is read ONCE into the frozen
 *  snapshot; a lost answer keeps it with Retry of the same bytes and key (the server replays the
 *  imported workout); only a definite refusal lets the file be discarded and another chosen.
 *  TWIN: web ExercisePage ImportRouteButton / iOS ExerciseScreen route import. */
internal class RouteImportState(
    private val repo: DossierMDRepository,
    private val context: Context,
    private val familyId: String,
    private val memberId: String,
    private val scope: CoroutineScope,
    private val write: FormWriteState,
    private val onSaved: () -> Unit,
) {
    var source: Uri? by mutableStateOf(null); private set
    var sourceName by mutableStateOf("Selected route file"); private set
    private var reading by mutableStateOf(false)
    var readError by mutableStateOf<String?>(null); private set
    val busy get() = reading || write.busy
    /** A definite refusal (or a failed read) sent nothing that could commit: the file may go. */
    val canDiscard get() = !busy && (write.snapshot == null || write.phase == WritePhase.FAILED || write.phase == WritePhase.PARKED)

    fun select(uri: Uri) {
        if (busy || source != null) return
        source = uri
        retry()
    }
    fun discard() {
        if (!canDiscard) return
        write.clear()
        source = null; readError = null; sourceName = "Selected route file"
    }
    /** Send the selected route: the first call freezes its bytes, later calls resend that attempt. */
    fun retry() {
        val uri = source ?: return
        if (busy) return
        if (write.snapshot != null) { write.retry(); return }
        reading = true; readError = null
        scope.launch {
            val frozen = try {
                val part = readUploadPart(context, uri, "file", "route.gpx")
                sourceName = part.filename
                WriteSnapshot(WriteOwner(repo.tokens.refreshOwner()?.generation, repo.offlineScope()?.first.orEmpty(),
                    familyId, memberId, "workout-sessions/import"), AppGson.toJson(mapOf("member_id" to memberId)),
                    newCreateKey(), com.dossiermd.data.offline.RetryClock.SYSTEM.wallMs(), WriteUpload(listOf(part)))
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                readError = "Could not read this route file. Choose it again."; null
            } finally { reading = false }
            frozen ?: return@launch
            write.runKeyed(frozen, write = { sending ->
                if (OfflineState.offline) throw com.dossiermd.data.offline.KnownOfflineException()
                val part = requireNotNull(sending.upload).parts.single()
                val file = MultipartBody.Part.createFormData("file", part.filename,
                    part.bytes.toRequestBody(part.contentType.toMediaTypeOrNull()))
                val imported = repo.api.importWorkoutRoute(sending.owner.familyId,
                    sending.owner.subjectId.toRequestBody("text/plain".toMediaTypeOrNull()), file, idempotencyKey = sending.key)
                validateFormReceipt(imported)
                QuickLogOutcome.SYNCED
            }, onSuccess = {
                source = null
                onSaved()
            })
        }
    }

    /** The canonical recovery line for this attempt (its Retry resends the frozen file). */
    @Composable
    fun Recovery() {
        readError?.let { androidx.compose.material3.Text(it, color = androidx.compose.material3.MaterialTheme.colorScheme.error) }
        FormActionMessage(write.error?.let { if (write.phase == WritePhase.FAILED) "Could not import this route. $it" else it },
            onRetry = write.retryAction, failureRevision = write.failureRevision,
            onStartNewAfterReview = write.startNewAction)
    }
}
