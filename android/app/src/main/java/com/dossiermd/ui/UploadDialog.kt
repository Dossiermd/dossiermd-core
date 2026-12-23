package com.dossiermd.ui

import android.app.Activity
import android.content.Context
import android.net.Uri
import android.os.CancellationSignal
import android.provider.OpenableColumns
import okio.buffer
import okio.source
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.IntentSenderRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.layout.size
import androidx.compose.ui.Alignment
import androidx.compose.ui.semantics.Role
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.DocumentScanner
import androidx.compose.material.icons.outlined.PhotoCamera
import androidx.compose.material.icons.outlined.Folder
import androidx.compose.material.icons.outlined.InsertDriveFile
import androidx.compose.material3.Icon
import com.dossiermd.data.AppGson
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import com.dossiermd.ui.theme.SheetShape
import com.dossiermd.ui.theme.Space
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import com.dossiermd.data.MemberDto
import com.dossiermd.data.TokenStore
import com.dossiermd.data.isMetered
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.shouldConfirmLargeTransfer
import com.google.mlkit.vision.documentscanner.GmsDocumentScannerOptions
import com.google.mlkit.vision.documentscanner.GmsDocumentScanning
import com.google.mlkit.vision.documentscanner.GmsDocumentScanningResult
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.util.concurrent.atomic.AtomicReference

private val DOC_TYPES = listOf(
    "email", "other", "letter", "lab_report", "imaging", "prescription",
    "vaccination_record", "discharge_summary", "sleep_study", "insurance",
).map { it to it.replace('_', ' ').replaceFirstChar { c -> c.uppercase() } }

/** Total byte size of the picked file(s), or null if ANY provider doesn't report one —
 *  which `shouldConfirmLargeTransfer` treats as large, so an unknown size still prompts.
 *
 *  `OpenableColumns.SIZE` also signals "unknown" with a NEGATIVE value (-1) — cloud/document
 *  providers do this for a file that isn't materialised yet — so a negative reads as unknown
 *  too. Taking -1 at face value would make the check `-1 < 5 MiB` and skip the prompt (and
 *  quietly shrink a collection's sum), which is the opposite of the unknown-size rule.
 *
 *  Shared by every upload site (document, study/collection, onboarding), so this ONE guard
 *  covers them all. */
internal fun pickedSizeBytes(context: Context, uris: List<Uri>): Long? {
    var total = 0L
    for (uri in uris) {
        val size = runCatching {
            context.contentResolver
                .query(uri, arrayOf(OpenableColumns.SIZE), null, null, null)
                ?.use { c ->
                    if (c.moveToFirst() && !c.isNull(0)) c.getLong(0).takeIf { s -> s >= 0 } else null
                }
        }.getOrNull() ?: return null
        total += size
    }
    return total
}

/** Reads one picked file into an immutable upload part: copied bytes, the
 *  provider's display name and type. Off the main thread; a failed read throws BEFORE any HTTP,
 *  so it never starts a send, rotates a key or claims an upload.
 *
 *  A cloud provider can block the open or the read until its download arrives, and cancelling a
 *  coroutine does not end a blocking call. So the blocking work runs outside the caller's job:
 *  cancelling the caller returns at once, then signals the provider and closes the stream. A read
 *  that outlives the long-transfer deadline is a failed read. */
internal suspend fun readUploadPart(
    context: Context,
    uri: Uri,
    field: String,
    fallbackName: String = "document",
    deadlineMs: Long = OfflinePolicy.LONG_REQUEST_DEADLINE_MS,
): WriteUploadPart {
    val resolver = context.contentResolver
    val signal = CancellationSignal()
    val opened = AtomicReference<InputStream?>()
    val io = CoroutineScope(Dispatchers.IO)
    val read = io.async {
        val name = runCatching {
            resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null, signal)?.use { c ->
                if (c.moveToFirst() && !c.isNull(0)) c.getString(0) else null
            }
        }.getOrNull() ?: uri.lastPathSegment ?: fallbackName
        val type = runCatching { resolver.getType(uri) }.getOrNull() ?: "application/octet-stream"
        // openInputStream takes no signal; this is the call it makes, with one.
        val file = requireNotNull(resolver.openAssetFileDescriptor(uri, "r", signal)) { "Couldn't read the selected file" }
        // One immutable copy of the bytes: read straight into the ByteString the attempt keeps.
        val bytes = file.createInputStream().use { stream ->
            opened.set(stream)
            // Cancelled between the open and the line above: nobody else will close this stream.
            ensureActive()
            stream.source().buffer().readByteString()
        }
        WriteUploadPart(field, name, type, bytes)
    }
    try {
        // Default, not IO: a stalled provider's thread must never delay the way out.
        return withContext(Dispatchers.Default) { withTimeoutOrNull(deadlineMs) { read.await() } }
            ?: throw IOException("Reading the selected file timed out")
    } finally {
        if (!read.isCompleted) {
            read.cancel()
            // Off the caller's thread: closing a stalled provider's file can block too.
            io.launch {
                signal.cancel()
                runCatching { opened.get()?.close() }
            }
        }
    }
}

/** One frozen upload attempt: a retained attempt keeps its key and capture time (a Retry or a
 *  password correction resends under the same key); a new one mints both. */
internal fun uploadSnapshot(prior: WriteSnapshot?, endpoint: String, fields: Any, parts: List<WriteUploadPart>): WriteSnapshot =
    WriteSnapshot(WriteOwner(null, "", "", "", endpoint), AppGson.toJson(fields),
        prior?.key ?: newCreateKey(), prior?.capturedAtEpochMs ?: com.dossiermd.data.offline.RetryClock.SYSTEM.wallMs(),
        WriteUpload(parts))

/** Pick a file or take a photo, choose member + type, and upload. The phone is the
 *  natural place to capture a letter/report — so camera capture is first-class.
 *
 *  Password-protected files (PDF/Office/encrypted zip) are handled like the web
 *  UploadDocumentDialog: the chosen file is held, and if the server replies that a
 *  password is required (or wrong), a password field appears and the upload retries
 *  — the password is used once and never stored.
 *
 *  One canonical keyed attempt (FormWriteState). Upload freezes the picked bytes and
 *  every field; a lost answer locks them with Retry of the same bytes and key; a definite password
 *  refusal unlocks the password (and file) for a correction under the same key; only a verified
 *  answer closes the sheet. TWIN: web UploadDocumentDialog / iOS UploadDocumentDialog. */
enum class DocumentUploadRoute { SCAN, PHOTO, FILE }

@Composable
internal fun UploadDocumentDialog(
    members: List<MemberDto>,
    defaultMemberId: String?,
    initialRoute: DocumentUploadRoute = DocumentUploadRoute.SCAN,
    /** Opens the collection / DICOM-study upload instead; null hides that route. */
    onCollectionRoute: (() -> Unit)? = null,
    onDismiss: () -> Unit,
    /** Sends one frozen attempt (its parts, fields and key); the host maps it to the view model. */
    onUpload: suspend (WriteSnapshot) -> UploadOutcome,
) {
    val context = LocalContext.current
    val activity = context as? Activity
    val scope = rememberCoroutineScope()
    // The sheet's own scope: its header exit stops the send it has in flight.
    val write = remember(scope) { FormWriteState(scope) }
    var route by remember { mutableStateOf(initialRoute) }
    var transferError by remember { mutableStateOf<String?>(null) }
    var memberId by remember { mutableStateOf(defaultMemberId ?: members.firstOrNull()?.id ?: "") }
    var type by remember { mutableStateOf("other") }
    var date by remember { mutableStateOf("") }
    var docName by remember { mutableStateOf("") }
    var dateOpen by remember { mutableStateOf(false) }
    // Selected file/photo/scan, held until the user taps Upload (so we can re-try
    // with a password without re-picking). Capture preserves the chosen document type.
    var pickedUri by remember { mutableStateOf<Uri?>(null) }
    var pickedLabel by remember { mutableStateOf<String?>(null) }
    var pickedSize by remember { mutableStateOf<Long?>(null) }
    var photoUri by remember { mutableStateOf<Uri?>(null) }
    // Password retry state — mirrors the web flow.
    var needsPassword by remember { mutableStateOf(false) }
    var password by remember { mutableStateOf("") }
    var pwError by remember { mutableStateOf<String?>(null) }
    var reading by remember { mutableStateOf(false) }
    // "Sync only on Wi-Fi" (Data & background settings) — a large upload on mobile data asks first.
    var wifiOnly by remember { mutableStateOf(false) }
    var mobileConfirm by remember { mutableStateOf<PendingTransfer?>(null) }
    LaunchedEffect(Unit) { wifiOnly = TokenStore(context).bgWifiOnly() }
    val locked = reading || write.editsLocked

    fun selectFile(uri: Uri, label: String) {
        if (locked) return
        transferError = null
        val replacingFile = pickedUri != null
        pickedUri = uri
        pickedLabel = label
        pickedSize = pickedSizeBytes(context, listOf(uri))
        // A freshly chosen file may not be protected — reset the password prompt.
        needsPassword = false
        if (replacingFile) password = ""
        pwError = null
    }

    fun doUpload() {
        val uri = pickedUri ?: return
        if (locked) return
        reading = true
        transferError = null
        scope.launch {
            // The bytes are read ONCE, here; Retry resends this snapshot, never the picker's URI.
            val frozen = try {
                uploadSnapshot(write.snapshot, "documents",
                    DocumentUploadFields(memberId, type, date.ifBlank { null }, password.ifBlank { null },
                        docName.trim().ifBlank { null }),
                    listOf(readUploadPart(context, uri, "file")))
            } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
            catch (_: Exception) { transferError = "We couldn't read that file. Choose it again."; null }
            finally { reading = false }
            frozen ?: return@launch
            pwError = null
            write.runKeyed(frozen, write = { sending ->
                when (val outcome = onUpload(sending)) {
                    is UploadOutcome.Success -> com.dossiermd.data.QuickLogOutcome.SYNCED
                    UploadOutcome.PasswordRequired -> {
                        needsPassword = true
                        throw LocalWriteRefusal("This file is password-protected. Enter its password.")
                    }
                    UploadOutcome.PasswordIncorrect -> {
                        needsPassword = true
                        pwError = "Incorrect password — please try again."
                        throw LocalWriteRefusal("Incorrect password — please try again.")
                    }
                    is UploadOutcome.Failed -> throw outcome.cause ?: LocalWriteRefusal(outcome.message)
                }
            }, onSuccess = { onDismiss() })
        }
    }

    /** Tap handler: ask before spending mobile data on a big upload, then upload unchanged. */
    fun requestUpload() {
        if (pickedUri == null) return
        if (shouldConfirmLargeTransfer(pickedSize, wifiOnly, isMetered(context))) {
            mobileConfirm = PendingTransfer(pickedSize, "upload") { doUpload() }
        } else {
            doUpload()
        }
    }

    val pickFile = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri != null) selectFile(uri, "Selected file")
    }
    val takePhoto = rememberLauncherForActivityResult(ActivityResultContracts.TakePicture()) { ok ->
        val u = photoUri
        if (ok && u != null) selectFile(u, "Photo")
    }
    val scan = rememberLauncherForActivityResult(ActivityResultContracts.StartIntentSenderForResult()) { res ->
        if (res.resultCode == Activity.RESULT_OK) {
            val pdf = GmsDocumentScanningResult.fromActivityResultIntent(res.data)?.pdf?.uri
            if (pdf != null) {
                selectFile(pdf, "Scanned document")
            }
        }
    }
    fun startScan() {
        val act = activity ?: run { transferError = "Scanner unavailable. Choose a photo or file instead."; return }
        val options = GmsDocumentScannerOptions.Builder()
            .setGalleryImportAllowed(true)
            .setPageLimit(20)
            .setResultFormats(GmsDocumentScannerOptions.RESULT_FORMAT_PDF)
            .setScannerMode(GmsDocumentScannerOptions.SCANNER_MODE_FULL)
            .build()
        GmsDocumentScanning.getClient(options).getStartScanIntent(act)
            .addOnSuccessListener { sender ->
                scan.launch(IntentSenderRequest.Builder(sender).build())
            }
            .addOnFailureListener { transferError = "Couldn’t start the scanner. Try again or choose a photo or file." }
    }

    fun launchRoute() {
        if (locked) return
        when (route) {
            DocumentUploadRoute.SCAN -> startScan()
            DocumentUploadRoute.PHOTO -> { val uri = newPhotoUri(context); photoUri = uri; takePhoto.launch(uri) }
            DocumentUploadRoute.FILE -> pickFile.launch("*/*")
        }
    }
    val busy = reading || write.busy
    DocumentUploadSheet(
        onDismissRequest = { if (!busy) onDismiss() },
        confirmButton = {
            Button(
                onClick = { if (pickedUri == null) launchRoute() else requestUpload() },
                enabled = !locked && memberId.isNotBlank() && (!needsPassword || password.isNotBlank()),
                modifier = Modifier.fillMaxWidth(),
            ) { Text(if (busy) "Uploading…" else if (needsPassword) "Unlock & upload" else if (pickedUri == null) when (route) { DocumentUploadRoute.SCAN -> "Continue to scan"; DocumentUploadRoute.PHOTO -> "Continue to camera"; DocumentUploadRoute.FILE -> "Choose file" } else "Upload") }
        },
        dismissButton = { UploadSheetExit("Cancel", scope, write, onDismiss) },
        title = { Text("Add a document") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText("A letter, result or report — kept with the right person.")
                DocumentUploadRoutes(route, enabled = !locked, onCollection = onCollectionRoute) { route = it }
                if (pickedUri != null) TextButton(onClick = { launchRoute() }, enabled = !locked) { Text("Choose another") }
                if (LocalDensity.current.fontScale > 1.3f) {
                    if (members.isNotEmpty()) SearchablePickerField("Belongs to", memberId, members.map { it.id to it.display_name }, { if (!locked) memberId = it }, enabled = !locked)
                    SearchablePickerField("Type", type, DOC_TYPES, { if (!locked) type = it }, enabled = !locked)
                } else Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.cardGap)) {
                    if (members.isNotEmpty()) Box(Modifier.weight(1f)) {
                        SearchablePickerField("Belongs to", memberId, members.map { it.id to it.display_name }, { if (!locked) memberId = it }, enabled = !locked)
                    }
                    Box(Modifier.weight(1f)) { SearchablePickerField("Type", type, DOC_TYPES, { if (!locked) type = it }, enabled = !locked) }
                }
                transferError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                FormActionMessage(write.error, onRetry = write.retryAction, failureRevision = write.failureRevision,
                    onStartNewAfterReview = write.startNewAction)
                pickedLabel?.let { MutedText("Ready to upload: $it") }
                androidx.compose.material3.OutlinedTextField(
                    value = docName, onValueChange = { docName = it.take(400) }, enabled = !locked,
                    label = { Text("Name (optional)") },
                    supportingText = { Text("For example, Sleep test results. Leave it blank to use the file name.") },
                    singleLine = true, modifier = Modifier.fillMaxWidth(),
                )
                if (needsPassword) MutedText("This file is password-protected. The password is used once and isn't saved.")
                androidx.compose.material3.OutlinedTextField(
                    value = password, onValueChange = { password = it }, enabled = !locked,
                    label = { Text("Password") }, placeholder = { Text("Not needed") },
                    supportingText = { Text(pwError ?: "Only if the file itself is protected.") },
                    singleLine = true, isError = pwError != null,
                    visualTransformation = PasswordVisualTransformation(), modifier = Modifier.fillMaxWidth(),
                )
                TextButton(onClick = { dateOpen = !dateOpen }, enabled = !locked) { Text(if (date.isBlank()) "Add document date (optional)" else "Document date: ${fmtDate(date)}") }
                if (dateOpen) DateField("Date on the document", date, enabled = !locked) { date = it }


            }
        },
    )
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
}

/** Upload a folder/zip of files as one collection ("study") — e.g. DICOM slices.
 *  Mirrors the web UploadCollectionDialog: pick many files OR a single .zip.
 *  One canonical keyed attempt, as [UploadDocumentDialog] — the files' bytes and
 *  the person/name/type/date freeze on Upload; a lost answer locks them with Retry of the same
 *  study and key. TWIN: web UploadCollectionDialog / iOS UploadCollectionDialog. */
@Composable
internal fun UploadCollectionDialog(
    members: List<MemberDto>,
    defaultMemberId: String?,
    onDismiss: () -> Unit,
    /** Sends one frozen attempt (its parts, fields and key); the host maps it to the view model. */
    onUpload: suspend (WriteSnapshot) -> UploadOutcome,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val write = remember(scope) { FormWriteState(scope) }
    var memberId by remember { mutableStateOf(defaultMemberId ?: members.firstOrNull()?.id ?: "") }
    var name by remember { mutableStateOf("") }
    var type by remember { mutableStateOf("imaging") }
    var date by remember { mutableStateOf("") }
    var uris by remember { mutableStateOf<List<Uri>>(emptyList()) }
    var preparing by remember { mutableStateOf(false) }
    var transferError by remember { mutableStateOf<String?>(null) }
    // "Sync only on Wi-Fi" (Data & background settings) — a study is the biggest upload the
    // app has, so a large one on mobile data asks first.
    var wifiOnly by remember { mutableStateOf(false) }
    var mobileConfirm by remember { mutableStateOf<PendingTransfer?>(null) }
    LaunchedEffect(Unit) { wifiOnly = TokenStore(context).bgWifiOnly() }
    val locked = preparing || write.editsLocked
    val busy = preparing || write.busy

    // GetMultipleContents lets the user select many files (e.g. a scan folder's
    // slices) or a single .zip; the server unpacks a zip into the same collection.
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.GetMultipleContents()) { list ->
        if (list.isNotEmpty() && !locked) {
            uris = list
            transferError = null
        }
    }

    fun startUpload() {
        val requestUris = uris.toList()
        val fields = CollectionUploadFields(memberId, name, type, date.ifBlank { null })
        preparing = true
        transferError = null
        scope.launch {
            // Every file is read ONCE, here; Retry resends this snapshot, never the picker's URIs.
            val frozen = try {
                uploadSnapshot(write.snapshot, "collections", fields,
                    requestUris.map { readUploadPart(context, it, "files", "file") })
            } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
            catch (_: Exception) { transferError = "We couldn't read those files. Choose them again."; null }
            finally { preparing = false }
            frozen ?: return@launch
            write.runKeyed(frozen, write = { sending ->
                when (val outcome = onUpload(sending)) {
                    is UploadOutcome.Success -> com.dossiermd.data.QuickLogOutcome.SYNCED
                    UploadOutcome.PasswordRequired,
                    UploadOutcome.PasswordIncorrect -> throw LocalWriteRefusal(
                        "This collection could not be unlocked. Upload its files individually to enter a password.")
                    is UploadOutcome.Failed -> throw outcome.cause ?: LocalWriteRefusal(outcome.message)
                }
            }, onSuccess = { onDismiss() })
        }
    }

    DocumentUploadSheet(
        onDismissRequest = { if (!busy) onDismiss() },
        confirmButton = {
            Button(
                enabled = uris.isNotEmpty() && name.isNotBlank() && memberId.isNotBlank() && !locked,
                onClick = {
                    preparing = true
                    scope.launch {
                        // A study can be hundreds of slices — size them off the main thread.
                        val size = withContext(Dispatchers.IO) { pickedSizeBytes(context, uris) }
                        preparing = false
                        if (shouldConfirmLargeTransfer(size, wifiOnly, isMetered(context))) {
                            mobileConfirm = PendingTransfer(size, "upload") { startUpload() }
                        } else {
                            startUpload()
                        }
                    }
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text(
                    if (busy) "Uploading…"
                    else "Upload ${uris.size.takeIf { it > 0 }?.let { "$it file(s)" } ?: "study"}",
                )
            }
        },
        dismissButton = { UploadSheetExit("Close", scope, write, onDismiss) },
        title = { Text("Upload a scan or folder") },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                MutedText(
                    "Pick the files of a scan (e.g. DICOM slices) or a .zip — they're stored " +
                        "together as one study and encrypted before upload.",
                )
                OutlinedButton(
                    onClick = { pick.launch("*/*") },
                    enabled = !locked,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Choose files or a .zip") }
                if (uris.isNotEmpty()) MutedText("${uris.size} file(s) selected")
                field(name, "Study name (e.g. Brain MRI 2024)", enabled = !locked) { name = it }
                if (members.isNotEmpty()) {
                    MutedText("For")
                    ChipRow(members.map { it.id to it.display_name }, memberId, enabled = !locked) { memberId = it }
                }
                MutedText("Type")
                ChipRow(DOC_TYPES, type, enabled = !locked) { type = it }
                DateField("Scan date (optional)", date, enabled = !locked) { date = it }
                transferError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                FormActionMessage(write.error, onRetry = write.retryAction, failureRevision = write.failureRevision,
                    onStartNewAfterReview = write.startNewAction)
            }
        },
    )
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
}

private fun newPhotoUri(context: android.content.Context): Uri {
    val dir = LocalPhi.cacheDir(context, "docs")
    val file = File.createTempFile("scan_", ".jpg", dir)
    return FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)
}

/** One route card. Shared by the three single-file routes and the collection route so the
 *  fourth choice is not a differently-shaped control. */
@Composable
private fun UploadRouteCard(
    icon: androidx.compose.ui.graphics.vector.ImageVector,
    label: String,
    subtitle: String,
    selected: Boolean,
    enabled: Boolean,
    role: Role,
    onClick: () -> Unit,
    trailing: (@Composable () -> Unit)? = null,
) {
    androidx.compose.material3.Surface(
        color = if (selected) toneTint(Tone.TEAL) else MaterialTheme.colorScheme.surface,
        shape = MaterialTheme.shapes.medium,
        border = if (selected) null else BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Row(Modifier.fillMaxWidth().selectable(selected, enabled = enabled, role = role,
            onClick = onClick).padding(horizontal = Space.cardPaddingH, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.rowGap)) {
            Icon(icon, contentDescription = null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(22.dp))
            Column(Modifier.weight(1f)) {
                Text(label, style = MaterialTheme.typography.bodyLarge)
                MutedText(subtitle)
            }
            trailing?.invoke()
        }
    }
}

@Composable
internal fun DocumentUploadRoutes(
    selected: DocumentUploadRoute,
    enabled: Boolean = true,
    /** Frame 30 offers "a DICOM study" from this sheet; without it the only way to a folder or
     *  scan series was a MoreVert menu on the library header. Null keeps the three-route sheet. */
    onCollection: (() -> Unit)? = null,
    onSelect: (DocumentUploadRoute) -> Unit,
) {
    DocumentUploadRoute.entries.forEach { route ->
        val label = when (route) { DocumentUploadRoute.SCAN -> "Scan a document"; DocumentUploadRoute.PHOTO -> "Take a photo"; DocumentUploadRoute.FILE -> "Choose a file" }
        val subtitle = when (route) { DocumentUploadRoute.SCAN -> "Multiple pages, saved as a PDF"; DocumentUploadRoute.PHOTO -> "Capture a single page"; DocumentUploadRoute.FILE -> "PDF, image or another document" }
        UploadRouteCard(
            icon = when (route) { DocumentUploadRoute.SCAN -> Icons.Outlined.DocumentScanner; DocumentUploadRoute.PHOTO -> Icons.Outlined.PhotoCamera; DocumentUploadRoute.FILE -> Icons.Outlined.InsertDriveFile },
            label = label,
            subtitle = subtitle,
            selected = selected == route,
            enabled = enabled,
            role = Role.RadioButton,
            onClick = { onSelect(route) },
            trailing = { androidx.compose.material3.RadioButton(selected = selected == route, onClick = null, enabled = enabled) },
        )
    }
    onCollection?.let { open ->
        UploadRouteCard(
            icon = Icons.Outlined.Folder,
            label = "Folder or scan series",
            subtitle = "Several files as one collection, or a DICOM study",
            selected = false,
            enabled = enabled,
            role = Role.Button,
            onClick = open,
        )
    }
}

/**
 * The upload sheets' header button — and, while an upload is running, their one way out. The
 * onboarding document form shows the same button while it reads or uploads.
 *
 * It used to be disabled while busy along with back and the scrim, so on a one-bar link a study
 * held the sheet, inert, for as long as the upload took. Now it stays live: it cancels whatever the
 * sheet has in flight ([scope] is the sheet's own, so that is only its read or upload — Retrofit turns the
 * cancellation into `Call.cancel()`, and the view model releases its upload claim on the way out)
 * and closes the sheet. Back and the scrim stay inert while busy, so a stray swipe cannot throw a
 * long upload away.
 */
@Composable
internal fun UploadSheetExit(label: String, scope: CoroutineScope, write: FormWriteState, onDismiss: () -> Unit) {
    // A send stopped mid-flight may still have been stored: the attempt becomes UNKNOWN (its late
    // answer ignored) before the cancel, so a host that keeps the sheet offers Retry of the same
    // key, never a fresh upload (canonical in-flight rule).
    TextButton(onClick = { write.cancelSend(); scope.coroutineContext.cancelChildren(); onDismiss() }) { Text(label) }
}

/** The scan-first interruption uses the same sheet surface as canonical Quick add. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun DocumentUploadSheet(
    onDismissRequest: () -> Unit,
    confirmButton: @Composable () -> Unit,
    dismissButton: @Composable () -> Unit,
    title: @Composable () -> Unit,
    text: @Composable () -> Unit,
) {
    // A presentation like the add sheet: it claims a routed quick-add (Add → Document) and its
    // final close restores the launcher that opened it.
    FocusPresentation { focusModifier ->
        ModalBottomSheet(onDismissRequest = onDismissRequest,
            sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
            modifier = focusModifier,
            shape = SheetShape, containerColor = MaterialTheme.colorScheme.surface,
        ) {
            Column(Modifier.fillMaxWidth().heightIn(max = LocalConfiguration.current.screenHeightDp.dp * 0.82f)
                .padding(start = Space.gutter, end = Space.gutter, bottom = Space.gutter),
                verticalArrangement = Arrangement.spacedBy(Space.cardGap)) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    // The one sheet heading (design/SheetHeader.kt), shared with the add sheet and the
                    // record editor.
                    com.dossiermd.ui.design.SheetHeader(Modifier.weight(1f)) { title() }
                    dismissButton()
                }
                Box(Modifier.weight(1f, fill = false)) { text() }
                confirmButton()
            }
        }
    }
}
