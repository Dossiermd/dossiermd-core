package com.dossiermd.ui

import android.content.Context
import android.content.Intent
import androidx.activity.result.contract.ActivityResultContract
import java.io.File
import android.net.Uri
import android.provider.DocumentsContract
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.*
import androidx.compose.ui.platform.LocalContext
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream

internal data class DocumentDownloadAction(
    val busy: Boolean,
    val message: String?,
    val error: String?,
    val launch: () -> Unit,
)

internal data class PreparedDocumentDownload(val file: File, val safety: FileSafety, val filename: String)

internal class DownloadOwner(private val generation: Long = LocalPhi.generation) {
    private val lock = Any()
    private var disposed = false
    private var staged: PreparedDocumentDownload? = null
    val active: Boolean get() = synchronized(lock) { !disposed && generation == LocalPhi.generation }

    fun invalidate() = synchronized(lock) { disposed = true }

    fun ensureActive() {
        if (!active) throw CancellationException("Document owner changed")
    }

    /** Hold both owner and PHI-generation fences while publishing in-memory staged state. Never
     *  wrap external IO in this: invalidation runs on the main thread and LocalPhi's lock is
     *  app-wide, so a slow destination would stall both (see [copyDocumentDownload]). */
    fun withCurrent(action: () -> Unit) {
        synchronized(lock) {
            if (disposed) throw CancellationException("Document owner changed")
            val current = LocalPhi.withGeneration(generation) {
                if (disposed) throw CancellationException("Document owner changed")
                action()
            }
            if (!current) throw CancellationException("Document owner changed")
        }
    }

    fun prepared(): PreparedDocumentDownload? = synchronized(lock) {
        staged.takeIf { !disposed && generation == LocalPhi.generation }
    }

    fun setPrepared(value: PreparedDocumentDownload) = withCurrent { staged = value }

    fun clear() = synchronized(lock) { staged?.file?.delete(); staged = null }
}

internal class PreparedDocumentContract : ActivityResultContract<PreparedDocumentDownload, Uri?>() {
    override fun createIntent(context: Context, input: PreparedDocumentDownload): Intent =
        ActivityResultContracts.CreateDocument(input.safety.contentType).createIntent(context, input.filename)
    override fun parseResult(resultCode: Int, intent: Intent?): Uri? =
        ActivityResultContracts.CreateDocument("application/octet-stream").parseResult(resultCode, intent)
}

/** One staged file and picker belong to the account, unit and document that opened them. */
@Composable
internal fun rememberDocumentDownload(
    accountId: String,
    familyId: String,
    document: DocumentOut,
    repo: DossierMDRepository,
    onReadFailure: (Throwable) -> Unit,
): DocumentDownloadAction {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val owner = remember(repo, accountId, familyId, document.id, document.scan_status) { DownloadOwner() }
    DisposableEffect(owner) { onDispose { owner.invalidate(); owner.clear() } }
    var busy by remember(owner) { mutableStateOf(false) }
    var message by remember(owner) { mutableStateOf<String?>(null) }
    var error by remember(owner) { mutableStateOf<String?>(null) }
    val launcher = rememberLauncherForActivityResult(PreparedDocumentContract()) { destination ->
        val prepared = owner.prepared()
        if (destination == null || !owner.active || prepared == null) {
            owner.clear()
            busy = false
        } else {
            scope.launch {
                try {
                    boundedDocumentRead {
                    downloadDocument(context, prepared, destination, owner)
                    }.getOrThrow()
                    if (owner.active) message = "Downloaded ${document.displayName}"
                } catch (cancelled: CancellationException) { throw cancelled
                } catch (failure: Exception) {
                    if (owner.active) error = readFailureMessage(failure, "Couldn't download this document. Try again.")
                } finally { owner.clear(); busy = false }
            }
        }
    }
    return DocumentDownloadAction(busy, message, error) {
        if (!busy && owner.active && isFileServable(document.scan_status, document.file_available)) {
            busy = true
            message = null
            error = null
            scope.launch {
                var prepared: PreparedDocumentDownload? = null
                try {
                    prepared = boundedDocumentRead {
                        documentsOwnedRequest(onReadFailure) {
                            prepareDocumentDownload(context, repo, familyId, document, owner)
                        }
                    }.getOrThrow()
                    HiddenShell.awaitShown() // the picker would open over the lock screen
                    if (!owner.active) throw CancellationException("Document owner changed")
                    owner.setPrepared(prepared)
                    launcher.launch(prepared)
                } catch (cancelled: CancellationException) { prepared?.file?.delete(); busy = false; throw cancelled
                } catch (failure: Exception) {
                    prepared?.file?.delete()
                    busy = false
                    if (owner.active && !OfflinePolicy.isApiRejection(failure))
                        error = readFailureMessage(failure, "Couldn't download this document. Try again.")
                }
            }
        }
    }
}

/** Stage once before SAF; no pending local-copy bytes are eligible for external writes. */
internal suspend fun prepareDocumentDownload(
    context: Context, repo: DossierMDRepository, familyId: String, document: DocumentOut,
    owner: DownloadOwner,
): PreparedDocumentDownload {
    check(isFileServable(document.scan_status, document.file_available)) { "File unavailable" }
    val generation = LocalPhi.generation
    val jobContext = currentCoroutineContext()
    fun checkOwner() {
        jobContext.ensureActive()
        owner.ensureActive()
        if (generation != LocalPhi.generation) throw CancellationException("Document owner changed")
    }
    checkOwner()
    return repo.api.documentContent(familyId, document.id).use { response ->
        runInterruptible(Dispatchers.IO) {
            checkOwner()
            val file = File.createTempFile("save-", ".partial", LocalPhi.cacheDir(context, LocalPhi.PREVIEWS_DIR))
            try {
                response.byteStream().use { input -> file.outputStream().use { copyDocumentDownload(input, it, owner, ::checkOwner) } }
                val head = file.inputStream().use(::readFileSignature)
                val safety = classifyStoredFile(document.filename, document.content_type, head)
                checkOwner()
                PreparedDocumentDownload(file, safety, safeFileName(document.id, safety))
            } catch (failure: Throwable) { file.delete(); throw failure }
        }
    }
}

/** Copy the exact approved staged version; never perform a second network request. A copy that
 *  stops part-way (cancelled, signed out, timed out or a failed write) deletes the document the
 *  picker created for it, so no truncated file is left in the user's storage — but never a
 *  document the user chose to overwrite. */
internal suspend fun downloadDocument(
    context: Context, prepared: PreparedDocumentDownload, destination: Uri, owner: DownloadOwner,
) {
    val jobContext = currentCoroutineContext()
    fun checkOwner() {
        jobContext.ensureActive()
        owner.ensureActive()
    }
    runInterruptible(Dispatchers.IO) {
        checkOwner()
        prepared.file.inputStream().use { input ->
            checkOwner()
            // Read before opening, which truncates. On an overwrite confirm (Android 10+
            // DocumentsUI) CREATE_DOCUMENT returns the user's EXISTING document, so only an empty
            // one is the picker's new file; a size the provider can't report keeps the document.
            val created = destinationSize(context, destination) == 0L
            // "wt", not "w": some providers don't truncate on "w", and a save over a larger file
            // would keep its old trailing bytes after the new ones.
            val output = context.contentResolver.openOutputStream(destination, "wt")
                ?: throw IOException("The selected destination cannot be opened")
            try {
                output.use { copyDocumentDownload(input, it, owner, ::checkOwner) }
            } catch (stopped: Throwable) {
                // Best effort: a provider without delete support keeps its (truncated) document.
                if (created) runCatching { DocumentsContract.deleteDocument(context.contentResolver, destination) }
                throw stopped
            }
        }
    }
}

/** The destination's [DocumentsContract.Document.COLUMN_SIZE], or null when the provider can't say. */
private fun destinationSize(context: Context, destination: Uri): Long? = runCatching {
    context.contentResolver.query(destination, arrayOf(DocumentsContract.Document.COLUMN_SIZE), null, null, null)?.use {
        if (it.moveToFirst() && !it.isNull(0)) it.getLong(0) else null
    }
}.getOrNull()

/** A read can block; recheck ownership after it returns and before any external bytes escape.
 *  The check is taken, not held: the write to a user-picked destination runs outside the owner
 *  lock and LocalPhi's app-wide lock, so a slow provider can't block invalidation (main thread)
 *  or sign-out. At most the one in-flight [DEFAULT_BUFFER_SIZE] chunk lands after an invalidation;
 *  a chunk read after it never does. */
internal fun copyDocumentDownload(input: InputStream, output: OutputStream, owner: DownloadOwner, checkOwner: () -> Unit) {
    val buffer = ByteArray(DEFAULT_BUFFER_SIZE)
    while (true) {
        checkOwner()
        val count = input.read(buffer)
        if (count < 0) break
        checkOwner()
        owner.ensureActive()
        output.write(buffer, 0, count)
    }
}
