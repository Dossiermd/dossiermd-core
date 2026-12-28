package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Download
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.ExportJobOut
import com.dossiermd.data.ExportRequest
import com.dossiermd.data.addJournalWords
import com.dossiermd.data.isMetered
import com.dossiermd.data.journalWordsNote
import com.dossiermd.data.leftOutDaysNote
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.shouldConfirmLargeTransfer
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import kotlin.math.roundToInt
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/** Live-refreshing list of background export jobs. Twin of web BackgroundExports.tsx: for very
 *  large families the archive/backup is built on the worker (no request timeout / OOM), then
 *  downloaded here. Polls every 2.5s while a job is in flight (SSE-down fallback) + refreshes on
 *  the realtime `exports` event via [ExportsRefresh]. */
object ExportsRefresh {
    var version by mutableStateOf(0)

    fun bump() {
        version++
    }
}

/** Export-artifact size. TWIN: web `BackgroundExports.tsx` `formatBytes` (base-1024 with a
 *  GB tier — archives get big; Common.kt's shared formatBytes is base-1000 and caps at MB).
 *  Named distinctly: an identically-named top-level duplicate broke the build once. */
private fun formatExportBytes(n: Long): String {
    if (n < 1024) return "$n B"
    if (n < 1024L * 1024) return "${(n / 1024.0).roundToInt()} KB"
    if (n < 1024L * 1024 * 1024) {
        return String.format(java.util.Locale.US, "%.1f MB", n / (1024.0 * 1024))
    }
    return String.format(java.util.Locale.US, "%.2f GB", n / (1024.0 * 1024 * 1024))
}

/** Prepare is offered only over a list that is KNOWN: not before the first read answers, not while
 *  one is in flight, not after the last one failed, and not while a Prepare is being sent. The
 *  server does not dedupe a pending export, so every Prepare over an unknown list could start a
 *  second one. TWIN: iOS `BackgroundExports.swift` `canPrepareExport`; web `BackgroundExports.tsx`
 *  `request.isPending || !listKnown`. */
internal fun canPrepareExport(loading: Boolean, failed: Boolean, known: Boolean, preparing: Boolean) =
    !preparing && !loading && !failed && known

// Twins: web BackgroundExports.tsx isExpired ↔ iOS BackgroundExports.swift exportJobExpired.
// An import's TTL schedules source cleanup; its completed result stays available.
internal fun exportJobExpired(job: ExportJobOut, nowMs: Long = System.currentTimeMillis()): Boolean =
    job.status == "expired" || (job.kind != "import" && job.status == "ready" &&
        job.expires_at?.let { runCatching { java.time.Instant.parse(it).toEpochMilli() <= nowMs }.getOrDefault(false) } == true)

// Twins: web BackgroundExports.tsx download error ↔ iOS BackgroundExports.swift.
internal fun exportDownloadFailure(error: Throwable): String {
    if (error !is retrofit2.HttpException || error.code() !in listOf(409, 410)) return friendlyWriteError(error, "Could not download.")
    // Read-safe: an error body, not a read; blank falls back to the general message.
    val body = runCatching { error.response()?.errorBody()?.string() }.getOrNull().orEmpty()
    val typed = runCatching { com.google.gson.JsonParser.parseString(body).asJsonObject.getAsJsonObject("detail")?.get("code")?.asString }.getOrNull()
    val detail = typed ?: serverDetail(body)
    if (error.code() == 409 && detail == "private_source") return "Private files cannot be shared or exported."
    scanErrorMessage(error.code(), detail)?.let { return it }
    if (error.code() == 409 && detail == "export_authority_changed") return "Prepare a new archive."
    return if (error.code() == 409) "This export has expired — prepare a new one." else policyDeniedMessage(detail) ?: serverDetail(body) ?: "Could not download."
}

/** What a failed Prepare says. One that got no answer (the form-write deadline, or OkHttp's own
 *  timeout — both [java.io.InterruptedIOException]) may still have started the job, so it must not
 *  read as "that failed, press it again"; the list is re-read right after, and that is where the
 *  job shows up if it did start. TWIN: iOS `BackgroundExports.swift` `prepareExportFailure`. */
internal fun prepareExportFailure(kind: String, e: Throwable): String {
    if (e is java.io.InterruptedIOException) {
        return "DossierMD didn't answer in time, so we can't tell whether the $kind started. " +
            "Check the list below before preparing another."
    }
    return "Couldn't start the $kind: " + friendlyWriteError(e, "try again.")
}

@Composable
fun BackgroundExports(
    repo: DossierMDRepository,
    familyId: String,
    userId: String,
    editable: Boolean,
    onClaimed: () -> Unit,
    recentAuth: RecentAuthState? = null,
) {
    val auth = recentAuth ?: rememberRecentAuth(repo, familyId)
    val archiveFocus = remember { FocusRequester() }
    val backupFocus = remember { FocusRequester() }
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var refresh by remember { mutableStateOf(0) }
    // A refresh changes before scopedRead's effect marks loading. Keep Prepare disabled through
    // that frame too, so returning focus cannot land on a button the reread immediately disables.
    var prepareReadSettled by remember(familyId, refresh, ExportsRefresh.version, OfflineState.recoveryVersion) { mutableStateOf(false) }
    // Retained across a failed refresh, and the failure is SAID below: collapsing it into an empty
    // list read as "no export jobs", ended the poll, and invited a second "Prepare" — the server
    // does not dedupe a pending export.
    val jobsState = scopedRead(
        identity = familyId,
        refresh = refresh to ExportsRefresh.version,
        retainOnRefreshFailure = true,
    ) { repo.api.listExports(familyId).also { prepareReadSettled = true } }
    val jobs = jobsState.data.orEmpty()
    // From the last SETTLED read: the retry below a failed poll must not blink out while the next
    // poll is in flight — the retained "running" row is not news that the export is still running.
    val jobsFailure = lastSettledError(jobsState, familyId)
    val inFlight = jobs.any { it.status == "pending" || it.status == "running" }
    // An import job's suggested "is this you?" person, once one is picked — opens ClaimSelfDialog.
    var claimMemberId by remember { mutableStateOf<String?>(null) }
    var confirmDeleteJob by remember { mutableStateOf<ExportJobOut?>(null) }
    var deletingJobId by remember { mutableStateOf<String?>(null) }
    // "Sync only on Wi-Fi" (Data & background settings) — a finished job knows its real size,
    // so the prompt can quote it.
    var wifiOnly by remember { mutableStateOf(false) }
    var mobileConfirm by remember { mutableStateOf<PendingTransfer?>(null) }
    LaunchedEffect(Unit) { wifiOnly = repo.tokens.bgWifiOnly() }
    // A Prepare in flight disables both buttons (a double tap made two jobs); a failed Prepare or
    // Delete is SAID here instead of being swallowed.
    var preparing by remember(familyId) { mutableStateOf(false) }
    var writeError by remember(familyId) { mutableStateOf<String?>(null) }
    val canPrepare = prepareReadSettled && canPrepareExport(jobsState.loading, jobsFailure != null, jobsState.data != null, preparing)

    /** Bounded by [OfflinePolicy.FORM_WRITE_DEADLINE_MS]; the list is re-read either way, because a
     *  request whose answer was lost may still have started the job. Twin of iOS `prepare(_:)`. */
    fun prepare(kind: String) {
        if (preparing) return
        preparing = true
        writeError = null
        scope.launch {
            try {
                auth.run(RecentAuthAction.Prepare(familyId, kind), if (kind == "archive") archiveFocus else backupFocus) { token, captured, _ ->
                    val action = captured as RecentAuthAction.Prepare
                    withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                        repo.api.requestExport(action.familyId, ExportRequest(action.kind), token)
                    } ?: throw java.io.InterruptedIOException("export request timed out")
                }
            } catch (c: RecentAuthCancelled) {
                // The surviving recent-auth host owns the cancellation announcement.
                writeError = null
            } catch (c: CancellationException) {
                throw c
            } catch (e: Exception) {
                writeError = prepareExportFailure(kind, e)
            } finally {
                preparing = false
                refresh++
            }
        }
    }

    fun deleteJob(job: ExportJobOut) {
        deletingJobId = job.id
        scope.launch {
            try {
                withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    repo.api.deleteExport(familyId, job.id)
                } ?: throw java.io.InterruptedIOException("export delete timed out")
                writeError = null
            } catch (c: CancellationException) {
                throw c
            } catch (e: Exception) {
                writeError = friendlyWriteError(e, "Could not delete the export.")
            } finally {
                deletingJobId = null
                confirmDeleteJob = null
                refresh++
            }
        }
    }

    fun downloadJob(job: ExportJobOut, trigger: FocusRequester, onReady: (ReadyExport) -> Unit) {
        writeError = null
        scope.launch {
            try {
                auth.run(RecentAuthAction.Job(familyId, job.id), trigger) { token, captured, valid ->
                    val action = captured as RecentAuthAction.Job
                    var note: String? = null
                    var leftOut: String? = null
                    val finish = { download: java.io.File ->
                        if (job.kind == "archive") note = journalWordsNote(addJournalWords(download, action.familyId, userId))
                    }
                    val file = downloadZip(context, job.id, GeneratedFileFormat.ZIP, repo.tokens, valid, finish) {
                        repo.api.downloadExportJob(action.familyId, action.jobId, token)
                            .also { leftOut = leftOutDaysNote(it.headers()[com.dossiermd.data.UNREADABLE_DAYS_HEADER]?.toIntOrNull()) }
                    }
                    onReady(ReadyExport(file, GeneratedFileFormat.ZIP, listOfNotNull("Your ${job.kind} is ready — choose where to save or share it.", leftOut, note).joinToString(" ")))
                }
            } catch (e: RecentAuthCancelled) { writeError = null }
            catch (e: CancellationException) { throw e }
            catch (e: Exception) { writeError = exportDownloadFailure(e) }
        }
    }

    // Re-read only after the last read settled, and only in the foreground ([SettledPoll]): the old
    // loop bumped `refresh` — the read's own key — every 2.5 s, so on a slower link the read was
    // cancelled before it could answer and the list never refreshed at all.
    SettledPoll(jobsState, wanted = inFlight, intervalMs = 2_500) { refresh++ }

    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        MutedText(
            "Prepare a full archive or backup in the background, then download it when it's ready " +
                "— for families too large to export in one request."
        )
        if (editable) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = { prepare("archive") }, enabled = canPrepare, modifier = Modifier.recentAuthTrigger(auth, archiveFocus, canPrepare)) {
                    Text("Prepare archive")
                }
                OutlinedButton(onClick = { prepare("backup") }, enabled = canPrepare, modifier = Modifier.recentAuthTrigger(auth, backupFocus, canPrepare)) {
                    Text("Prepare backup")
                }
            }
        }
        writeError?.let { WriteError(it) }
        if (jobsFailure != null) {
            SectionReadError(
                "Couldn't check your background exports. Anything already being prepared carries " +
                    "on — check again before starting another.",
                onRetry = { refresh++ },
                checking = jobsState.loading,
            )
        }
        jobs.forEach { job ->
            // Keyed, so a new job above this one doesn't end a save here.
            key(job.id) {
                var ready by rememberReadyExport(job.id)
                val download = { trigger: FocusRequester ->
                    // A save that started meanwhile is writing this same file: let it finish.
                    downloadJob(job, trigger) { if (ready?.saving != true) ready = it }
                }
                ExportJobRow(
                    job,
                    saving = ready?.saving == true || deletingJobId == job.id,
                    editable,
                    auth,
                    onDownload = { trigger ->
                        if (shouldConfirmLargeTransfer(job.byte_size, wifiOnly, isMetered(context))) {
                            mobileConfirm = PendingTransfer(job.byte_size, "download") { download(trigger) }
                        } else {
                            download(trigger)
                        }
                    },
                    onDelete = { confirmDeleteJob = job },
                    onClaim = { claimMemberId = job.suggested_self_member_id },
                )
                ready?.let { ReadyExportActions(it, "Export") }
            }
        }
    }
    mobileConfirm?.let { p ->
        MobileDataConfirmDialog(
            sizeBytes = p.sizeBytes,
            verb = p.verb,
            onConfirm = {
                mobileConfirm = null
                p.run()
            },
            onDismiss = { mobileConfirm = null },
        )
    }
    claimMemberId?.let { id ->
        ClaimSelfDialog(
            repo = repo,
            familyId = familyId,
            memberId = id,
            onDismiss = { claimMemberId = null },
            onClaimed = onClaimed,
        )
    }
    confirmDeleteJob?.let { job ->
        ConfirmDialog(
            title = "Delete this ${job.kind}?",
            // Copy TWIN: web BackgroundExports.tsx ↔ iOS Screens/BackgroundExports.swift.
            body = if (job.kind == "import") "This removes the import from the list and deletes its uploaded file. Anything already imported stays in your records."
                else "This deletes the prepared file. Your records in DossierMD aren't affected.",
            confirmLabel = "Delete",
            destructive = true,
            busy = deletingJobId == job.id,
            onDismiss = { if (deletingJobId == null) confirmDeleteJob = null },
            onConfirm = { deleteJob(job) },
        )
    }
}

@Composable
private fun ExportJobRow(
    job: ExportJobOut,
    saving: Boolean,
    editable: Boolean,
    recentAuth: RecentAuthState,
    onDownload: (FocusRequester) -> Unit,
    onDelete: () -> Unit,
    onClaim: () -> Unit,
) {
    val downloadFocus = remember(job.id) { FocusRequester() }
    val expired = exportJobExpired(job)
    val dot =
        when (if (expired) "expired" else job.status) {
            "ready" -> MaterialTheme.colorScheme.primary
            "failed" -> MaterialTheme.colorScheme.error
            "expired" -> MaterialTheme.colorScheme.onSurfaceVariant
            else -> MaterialTheme.colorScheme.tertiary
        }
    val sub =
        when {
            expired -> "This export has expired — prepare a new one."
            job.status == "failed" -> exportJobErrorMessage(job.error)
            job.kind == "import" && job.result != null -> importSummary(job.result)
            else -> fmtDateTime(job.created_at)
        }
    Row(
        modifier = Modifier.fillMaxWidth().padding(vertical = 2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Spacer(Modifier.size(8.dp).clip(CircleShape).background(dot))
        Spacer(Modifier.width(10.dp))
        Column(Modifier.weight(1f)) {
            val size = job.byte_size?.let { " · ${formatExportBytes(it)}" } ?: ""
            Text(job.kind.replaceFirstChar { it.uppercase() } + size)
            MutedText(sub)
        }
        if (job.status == "ready" && job.kind != "import" && !expired) {
            IconButton(onClick = { onDownload(downloadFocus) }, enabled = !saving, modifier = Modifier.recentAuthTrigger(recentAuth, downloadFocus, !saving)) {
                Icon(Icons.Outlined.Download, contentDescription = "Download export")
            }
        }
        if (job.kind == "import" && job.status == "ready" &&
            job.suggested_self_member_id != null && editable
        ) {
            TextButton(onClick = onClaim) { Text("Is this you?") }
        }
        if (editable) {
            IconButton(onClick = onDelete, enabled = !saving) {
                Icon(Icons.Outlined.Delete, contentDescription = "Delete export")
            }
        }
    }
}
