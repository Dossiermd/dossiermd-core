package com.dossiermd.ui

import android.content.Context
import android.content.Intent
import android.widget.Toast
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.EnterTransition
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeOut
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.background
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.verticalScroll
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.StatusTagPlacement
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.SwipeAction
import com.dossiermd.ui.design.SwipeRow
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.Tone
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.Alignment
import androidx.compose.ui.text.style.TextAlign
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.ListReadSkeletonSection
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.isTwoPane
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withTimeout
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.height
import com.dossiermd.ui.design.SegmentedControl
import com.dossiermd.ui.design.LazyCardRow
import com.dossiermd.ui.theme.Space
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Assignment
import androidx.compose.material.icons.outlined.Bedtime
import androidx.compose.material.icons.outlined.Inbox
import androidx.compose.material.icons.outlined.Description
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Image
import androidx.compose.material.icons.outlined.AlternateEmail
import androidx.compose.material.icons.outlined.Mail
import androidx.compose.material.icons.outlined.Medication
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.material.icons.outlined.Science
import androidx.compose.material.icons.outlined.Shield
import androidx.compose.material.icons.outlined.Vaccines
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import com.dossiermd.data.CollectionDetailOut
import com.dossiermd.data.CollectionOut
import com.dossiermd.data.DocumentLinkCreate
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.RecordOut
import com.dossiermd.data.PendingUploads
import com.dossiermd.data.Session
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.ResponseBody.Companion.toResponseBody
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.Motion
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

// TWIN: iOS Screens/DocumentsScreen.swift. Only documents events and successful local filings.
object DocumentsRefresh {
    var version by mutableStateOf(0)
        private set
    fun bump() { version++ }
}

/**
 * Documents — Tier-0 metadata list with on-demand decrypted download. Tapping a row
 * fetches the bytes through the authenticated content endpoint (decrypted server-side
 * via the crypto boundary), caches them, and hands the file to the system viewer —
 * EXCEPT DICOM, which renders in-app (DicomViewer for a single slice, DicomSeriesViewer
 * for a collection; see DicomDecoder). Unsupported transfer syntaxes fall back to download.
 *
 * Mirrors the web DocumentsPage: filter by person/type/year + a newest/oldest sort,
 * upload a single document (with password retry) or a whole folder/scan as a
 * collection, and link a document to a condition/record.
 */
/** One row in the interleaved documents feed — a collection or a loose document. */
// A date-sortable document-feed row (collection or loose document). Shared with
// PersonScreen's per-person Documents feed (one model, not duplicated).
sealed interface DocFeedItem {
    data class Col(val c: CollectionOut) : DocFeedItem
    data class Doc(val d: DocumentOut) : DocFeedItem
}

data class DocumentKind(val label: String, val tone: Tone)

data class DocumentLibraryTotals(val files: Int, val people: Int, val sizeBytes: Long) {
    fun label(partial: Boolean = false): String {
        val fileWord = if (files == 1) "file" else "files"
        val personWord = if (people == 1) "person" else "people"
        val count = if (partial) "$files available $fileWord" else "$files $fileWord"
        return "$count across $people $personWord · ${formatDocumentBytes(sizeBytes)}"
    }
}

/** DTO-backed list facts only. The API does not yet expose scan provenance or PDF page counts. */
fun documentLibraryTotals(
    documents: List<DocumentOut>,
    collections: List<CollectionOut>,
): DocumentLibraryTotals = DocumentLibraryTotals(
    files = documents.size + collections.sumOf { it.document_count },
    people = (documents.map { it.member_id } + collections.map { it.member_id }).distinct().size,
    sizeBytes = documents.sumOf { it.size_bytes } + collections.sumOf { it.size_bytes },
)

fun formatDocumentBytes(bytes: Long): String = formatBytes(bytes).replace(".0 MB", " MB")

fun documentDisplayTitle(filename: String): String {
    val leaf = filename.substringAfterLast('/').trim()
    val withoutExtension = leaf.replace(
        Regex("\\.(pdf|jpe?g|png|dcm|dicom|xml|zip)$", RegexOption.IGNORE_CASE),
        "",
    )
    return withoutExtension.replace(Regex("[_-]+"), " ").replace(Regex("\\s+"), " ").trim()
        .ifBlank { leaf.ifBlank { "Document" } }
        .replaceFirstChar { if (it.isLowerCase()) it.titlecase() else it.toString() }
}

fun documentPersonLabel(displayName: String?): String? =
    displayName?.trim()?.substringBefore(' ')?.takeIf { it.isNotBlank() }

/** Mirrors the web document-type presentation; source/page metadata is deliberately not inferred. */
fun documentKind(document: DocumentOut): DocumentKind = when {
    document.document_type == "lab_report" -> DocumentKind("Lab", Tone.SAGE)
    document.document_type == "letter" -> DocumentKind("Letter", Tone.STEEL)
    document.document_type == "email" -> DocumentKind("Email", Tone.STEEL)
    document.document_type == "imaging" && document.isDicom() -> DocumentKind("Scan", Tone.PLUM)
    document.document_type == "imaging" -> DocumentKind("Imaging", Tone.PLUM)
    document.content_type.substringBefore(';').lowercase().startsWith("image/") -> DocumentKind("Photo", Tone.TEAL)
    document.document_type == "sleep_study" -> DocumentKind("Sleep", Tone.PLUM)
    document.document_type == "discharge_summary" -> DocumentKind("Summary", Tone.TEAL)
    document.document_type == "prescription" -> DocumentKind("Rx", Tone.STEEL)
    document.document_type == "vaccination_record" -> DocumentKind("Vaccine", Tone.SAGE)
    document.document_type == "insurance" -> DocumentKind("Insurance", Tone.STEEL)
    else -> DocumentKind("Other", Tone.MUTED)
}

fun collectionKind(collection: CollectionOut): DocumentKind =
    if (collection.document_type == "imaging") DocumentKind("Scan", Tone.PLUM)
    else DocumentKind("Series", Tone.MUTED)

fun fileKindLabel(contentType: String): String = when (contentType.substringBefore(';').trim().lowercase()) {
    "application/pdf" -> "PDF"
    "image/jpeg", "image/jpg" -> "JPG"
    "image/png" -> "PNG"
    "application/dicom", "application/dicom+json" -> "Scan"
    "application/xml", "text/xml", "application/hl7-v3+xml" -> "XML"
    "application/zip", "application/x-zip-compressed" -> "ZIP"
    else -> "File"
}

fun documentLoadStatus(vararg errors: Throwable?): String {
    val statuses = errors.mapNotNull { error ->
        when (error) {
            null -> null
            is retrofit2.HttpException -> "HTTP ${error.code()}"
            else -> "Server unavailable"
        }
    }.distinct()
    return statuses.joinToString(" · ").ifBlank { "Server unavailable" }
}

internal fun documentLibraryTitleVariant(
    loading: Boolean,
    hasEntries: Boolean,
    successfullyLoadedEmpty: Boolean,
    filtersActive: Boolean,
): ScreenTitleVariant =
    if (!loading && (hasEntries || (successfullyLoadedEmpty && filtersActive))) {
        ScreenTitleVariant.PROMINENT
    } else {
        ScreenTitleVariant.STANDARD
    }

private sealed interface DocumentLibrarySelection {
    val id: String
    val savedKey: String

    data class Document(override val id: String) : DocumentLibrarySelection {
        override val savedKey: String = "document:$id"
    }

    data class Collection(override val id: String) : DocumentLibrarySelection {
        override val savedKey: String = "collection:$id"
    }

    companion object {
        fun restore(savedKey: String?): DocumentLibrarySelection? = when {
            savedKey?.startsWith("document:") == true -> Document(savedKey.substringAfter("document:"))
            savedKey?.startsWith("collection:") == true -> Collection(savedKey.substringAfter("collection:"))
            else -> null
        }
    }
}

private class DocumentOwnerLease {
    var active: Boolean = true
}

private class DocumentSelectionLease {
    var active: Boolean = true
}

internal data class DocumentSliceState<T>(
    val settled: Result<T>? = null,
    val loading: Boolean = true,
)

/** A query identity resets synchronously; refreshes retain the last settled success or failure,
 *  which is what lets the failure stay on screen with its button reading "Trying again…" rather
 *  than the library blinking back to a skeleton on every retry.
 *
 *  Bounded by the shared [boundedRead], so Documents inherits `OfflinePolicy.READ_DEADLINE_MS`
 *  like every other read in the app. It used to re-implement `load()` WITHOUT the deadline, so a
 *  network that associates but never routes left the library on its skeleton indefinitely — no
 *  error, no retry, nothing to do but restart the app. */
@Composable
internal fun <T> documentSlice(
    identity: Any?,
    refresh: Any?,
    read: suspend () -> T,
): DocumentSliceState<T> {
    var state by remember(identity) { mutableStateOf(DocumentSliceState<T>()) }
    val latestRead by rememberUpdatedState(read)
    val list = remember { Any() }
    var lastRefresh by remember { mutableStateOf<List<Any?>?>(null) }
    ForgetClosedList(list)
    LaunchedEffect(identity, refresh, OfflineState.recoveryVersion) {
        val begun = PrivateOmitted.begin(list)
        val previous = state
        state = previous.copy(loading = true)
        val settled = boundedRead { latestRead() }
        val sweep = lastRefresh == listOf(identity, refresh)
        lastRefresh = listOf(identity, refresh)
        // A sweep nobody asked for never takes the library, or the document open beside it, away,
        // unless the server says it is no longer theirs to see.
        val refused = readFailure(settled.exceptionOrNull()).kind in setOf(ReadFailureKind.DENIED, ReadFailureKind.REMOVED)
        if (sweep && settled.isFailure && !refused && previous.settled?.isSuccess == true) {
            state = previous.copy(loading = false)
            return@LaunchedEffect
        }
        state = DocumentSliceState(settled = settled, loading = false)
        PrivateOmitted.answered(list, begun)
    }
    return state
}

/** One document's decrypted bytes, read so that a deadline around it can actually end it.
 *
 *  `documentContent` is `@Streaming`: the call returns at the response headers, and the body is
 *  then read by blocking reads on an IO thread that never look at their coroutine. The viewers
 *  used `.use { it.bytes() }`, so a deadline wrapped around them fired and then WAITED for the
 *  body — and a link still delivering a few bytes at a time resets OkHttp's per-read socket timer
 *  on every one, so that wait had no end and "Couldn't load" + Retry was unreachable. Reading
 *  chunk by chunk with a cancellation check between chunks (as [DocumentPreviewFile.write] and
 *  [copyDocumentDownload] do) stops a cancelled read at the next chunk; a chunk that never comes
 *  is still ended by the socket's own read timeout.
 *
 *  It sets no deadline of its own; its callers bound it with [boundedDocumentRead]. */
internal suspend fun documentBytes(repo: DossierMDRepository, familyId: String, doc: DocumentOut): ByteArray {
    if (doc.scan_status == "pending") PendingUploads.get(doc.id)?.let { return it.first }
    check(isFileServable(doc.scan_status, doc.file_available)) { "File unavailable" }
    return withContext(Dispatchers.IO) {
        repo.api.documentContent(familyId, doc.id).use { body ->
            val source = body.source()
            val bytes = okio.Buffer()
            while (source.read(bytes, DEFAULT_BUFFER_SIZE.toLong()) != -1L) ensureActive()
            bytes.readByteArray()
        }
    }
}

/** [boundedRead] for a WHOLE document: the same contract — settled into a [Result], the deadline
 *  surfaced as an [java.io.InterruptedIOException] so every consumer reads it as "could not reach
 *  DossierMD", and leaving the screen still a cancellation, never a failure to report — under
 *  `OfflinePolicy.LONG_REQUEST_DEADLINE_MS` instead of the 20 s screen-read cap.
 *
 *  A document's bytes — a single DICOM file, a series slice (a CR/DX slice is a whole radiograph),
 *  a CDA, a PDF — are bounded only by the upload cap. Tens of megabytes on one bar legitimately
 *  take minutes, and the screen-read cap would make exactly those documents unviewable on exactly
 *  the network where they are hardest to get at any other way: a transfer that needs longer
 *  restarts from zero on every Retry and fails the same way. Web's `downloadDocument` has had this
 *  budget all along (`LONG_REQUEST_TIMEOUT_MS`), slices included. */
internal suspend fun <T> boundedDocumentRead(block: suspend () -> T): Result<T> =
    boundedRead(OfflinePolicy.LONG_REQUEST_DEADLINE_MS, block)

internal suspend fun <T> documentsOwnedRequest(
    onReadFailure: (Throwable) -> Unit,
    request: suspend () -> T,
): T = try {
    val result = request()
    currentCoroutineContext().ensureActive()
    result
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    // A non-cancellable obsolete request must not cut the current owner's authorization.
    currentCoroutineContext().ensureActive()
    onReadFailure(error)
    throw error
}

/** Uploads deliberately propagate session rejection from the view model so this screen can hard-cut
 * protected state. Once the owner has handled that rejection, the dialog still needs a value rather
 * than an uncaught exception; cancellation and unexpected failures retain their normal propagation. */
internal suspend fun documentsOwnedUpload(
    onReadFailure: (Throwable) -> Unit,
    request: suspend () -> UploadOutcome,
): UploadOutcome = try {
    documentsOwnedRequest(onReadFailure, request)
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    currentCoroutineContext().ensureActive()
    if (OfflinePolicy.isApiRejection(error)) {
        UploadOutcome.Failed("Upload stopped.")
    } else if (OfflinePolicy.isSessionRejected(error)) {
        // The view model propagates ANY 401/403, but only DossierMD's own cut the library. An
        // appliance's HTML 403 (a captive portal) is a network the user has not got through yet;
        // thrown on, it would reach the sheet's coroutine uncaught and end the app.
        UploadOutcome.Failed(OFFLINE_WRITE_MESSAGE)
    } else {
        throw error
    }
}

@Composable
fun DocumentsScreen(
    vm: MainViewModel,
    session: Session,
    onOpenCollection: (String) -> Unit,
    // Route argument of `documents/{memberId}` — the member filter this screen opens on.
    preselectMemberId: String? = null,
    onOpenExtract: () -> Unit = {},
    onOpenDocument: (String) -> Unit = {},
    onOpenInbox: () -> Unit = {},
    onOpenDocumentReview: (String) -> Unit = {},
    onShareDocument: ((String) -> Unit)? = null,
    onOpenLinkedRecord: ((RecordOut) -> Unit)? = null,
    selectionState: MutableState<String?>? = null,
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    key(
        repo,
        session.me.id,
        fid,
        session.selfMemberId,
        session.role,
        editable,
        session.flag("lab_extraction"),
        session.flag("imaging_viewer"),
        session.flag("email_in"),
    ) {
        DocumentsAuthorizationOwner(
            vm = vm,
            session = session,
            preselectMemberId = preselectMemberId,
            onOpenCollection = onOpenCollection,
            onOpenExtract = onOpenExtract,
            onOpenDocument = onOpenDocument,
            onOpenInbox = onOpenInbox,
            onOpenDocumentReview = onOpenDocumentReview,
            onShareDocument = onShareDocument,
            onOpenLinkedRecord = onOpenLinkedRecord,
            selectionState = selectionState,
        )
    }
}

@Composable
private fun DocumentsAuthorizationOwner(
    vm: MainViewModel,
    session: Session,
    preselectMemberId: String?,
    onOpenCollection: (String) -> Unit,
    onOpenExtract: () -> Unit,
    onOpenDocument: (String) -> Unit,
    onOpenInbox: () -> Unit,
    onOpenDocumentReview: (String) -> Unit,
    onShareDocument: ((String) -> Unit)?,
    onOpenLinkedRecord: ((RecordOut) -> Unit)?,
    selectionState: MutableState<String?>?,
) {
    DocumentsAuthorizationBoundary(
        onAuthorizationRejected = { selectionState?.value = null },
    ) { authorizationGeneration, rejectIfUnauthorized ->
        DocumentsContent(
            vm = vm,
            session = session,
            authorizationGeneration = authorizationGeneration,
            onAuthorizationError = rejectIfUnauthorized,
            preselectMemberId = preselectMemberId,
            onOpenCollection = onOpenCollection,
            onOpenExtract = onOpenExtract,
            onOpenDocument = onOpenDocument,
            onOpenInbox = onOpenInbox,
            onOpenDocumentReview = onOpenDocumentReview,
            onShareDocument = onShareDocument,
            onOpenLinkedRecord = onOpenLinkedRecord,
            selectionState = selectionState,
        )
    }
}

@Composable
private fun DocumentsAuthorizationBoundary(
    onRouteRetry: (() -> Unit)? = null,
    onAuthorizationRejected: () -> Unit = {},
    content: @Composable (Int, (Throwable) -> Boolean) -> Unit,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn("Documents", intro = "Your library is hidden until access is restored.") {
            ListReadError(
                title = "Could not load documents",
                description = "Access to this library was rejected. Retry before showing protected documents again.",
                error = rejection.first,
                attemptedAt = rejection.second,
                onRetry = {
                    if (onRouteRetry != null) onRouteRetry() else authorizationFailure = null
                },
            )
        }
        return
    }

    key(authorizationGeneration) {
        val claimedGeneration = authorizationGeneration
        val ownerLease = remember { DocumentOwnerLease() }
        DisposableEffect(ownerLease) {
            onDispose { ownerLease.active = false }
        }
        val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
            // DossierMD's own rejection only: a captive portal's HTML 403 is a network to get
            // through, not access to this library being withdrawn. Every display guard beneath
            // this uses the same predicate — a guard that disagreed would suppress an error the
            // cut no longer shows.
            val rejected = OfflinePolicy.isApiRejection(error)
            if (rejected && ownerLease.active && claimedGeneration == authorizationGeneration) {
                ownerLease.active = false
                onAuthorizationRejected()
                authorizationFailure = error to System.currentTimeMillis()
                authorizationGeneration++
            }
            rejected
        }
        content(claimedGeneration, rejectIfUnauthorized)
    }
}

@Composable
internal fun DocumentsAuthorizedRoute(
    repo: DossierMDRepository,
    session: Session,
    ownerKey: String,
    onRetryToLibrary: () -> Unit,
    content: @Composable ((Throwable) -> Unit) -> Unit,
) {
    key(
        repo,
        session.me.id,
        session.activeFamilyId,
        session.selfMemberId,
        session.role,
        canEdit(session),
        session.flag("lab_extraction"),
        session.flag("imaging_viewer"),
        ownerKey,
    ) {
        DocumentsAuthorizationBoundary(onRouteRetry = onRetryToLibrary) { _, reject ->
            content { error ->
                reject(error)
                Unit
            }
        }
    }
}

@Composable
private fun DocumentsContent(
    vm: MainViewModel,
    session: Session,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
    preselectMemberId: String?,
    onOpenCollection: (String) -> Unit,
    onOpenExtract: () -> Unit,
    onOpenDocument: (String) -> Unit,
    onOpenInbox: () -> Unit,
    onOpenDocumentReview: (String) -> Unit,
    onShareDocument: ((String) -> Unit)?,
    onOpenLinkedRecord: ((RecordOut) -> Unit)?,
    selectionState: MutableState<String?>?,
) {
    val repo = vm.repo
    val understand = rememberRecordExplanation(repo, session)
    val fid = session.activeFamilyId
    val editable = canEdit(session)
    val uploadState = vm.uploadUiState(session)
    SideEffect { vm.reconcileUploadOwner(session) }
    var uploadOpen by remember(fid) { mutableStateOf(false) }
    var collectionUploadOpen by remember(fid) { mutableStateOf(false) }
    var filtersOpen by remember(fid) { mutableStateOf(false) }
    var emptyActionsOpen by remember(fid) { mutableStateOf(false) }
    var refresh by remember(fid) { mutableStateOf(0) }
    var collectionsRetry by remember(fid) { mutableStateOf(0) }
    var documentsRetry by remember(fid) { mutableStateOf(0) }
    var uploadRoute by remember(fid) { mutableStateOf(DocumentUploadRoute.SCAN) }
    val focusHandoff = LocalFocusHandoff.current
    ConsumeQuickAdd("document") { resolve ->
        if (editable) {
            uploadOpen = true
            resolve(QuickAddResolution.Opened)
        } else resolve(QuickAddResolution.Declined)
    }

    // Filters mirror the web page (member_id / document_type / year / sort).
    var memberId by remember(fid, preselectMemberId) { mutableStateOf(preselectMemberId.orEmpty()) }
    var type by remember(fid) { mutableStateOf("") }
    var year by remember(fid) { mutableStateOf("") }
    // Encodes both the dimension (document's own date vs upload date) and direction.
    var sortKey by remember(fid) { mutableStateOf("document_date:newest") }
    val sortBy = sortKey.substringBefore(":")
    val sortDir = sortKey.substringAfter(":")
    // Multi-select of condition record ids; empty = all. Filters by linked_record_ids. One person's
    // picks never filter another's documents.
    var conditionIds by remember(fid, memberId) { mutableStateOf<Set<String>>(emptySet()) }
    var tagFilter by remember(fid) { mutableStateOf("") } // "" = all folders/tags

    val twoPane = isTwoPane()
    val ownedSelectionState = rememberSaveable(fid, authorizationGeneration) {
        mutableStateOf<String?>(null)
    }
    var selectedSavedKey by selectionState ?: ownedSelectionState
    var selectionGeneration by remember { mutableStateOf(0) }
    fun select(selection: DocumentLibrarySelection) {
        if (selectedSavedKey != selection.savedKey) {
            selectedSavedKey = selection.savedKey
            selectionGeneration++
        }
    }
    fun clearSelection() {
        if (selectedSavedKey != null) {
            selectedSavedKey = null
            selectionGeneration++
        }
    }
    val selected = DocumentLibrarySelection.restore(selectedSavedKey)

    val members by key(fid) { featureLoad(session, emptyList(),fid) {
        documentsOwnedRequest({ onAuthorizationError(it) }) { repo.api.members(fid) }
    } }
    // Scoped to the addressed person, so chips never offer another person's conditions.
    var recordsRetry by remember(fid) { mutableStateOf(0) }
    val records by key(fid, memberId) { featureLoad(session, emptyList(), listOf(fid, memberId, uploadState.message, recordsRetry)) {
        documentsOwnedRequest({ onAuthorizationError(it) }) { readRecordsOrSaved(repo.api, fid, memberId.ifBlank { null }) }
    } }
    // A filter changes the query identity and clears old-person/query data synchronously.
    // Upload/delete/link receipts and explicit retries retain the last settled slice while reading.
    val collectionsState = featureDocumentSlice(session, listOf("documents"),
        identity = listOf(repo, fid, memberId),
        refresh = listOf(uploadState.message, refresh, collectionsRetry, DocumentsRefresh.version),
    ) {
        documentsOwnedRequest({ onAuthorizationError(it) }) {
            repo.api.collections(fid, memberId.ifBlank { null })
        }
    }
    val documentsState = featureDocumentSlice(session, listOf("documents"),
        identity = listOf(repo, fid, memberId, type, year, sortKey),
        refresh = listOf(uploadState.message, refresh, documentsRetry, DocumentsRefresh.version),
    ) {
        documentsOwnedRequest({ onAuthorizationError(it) }) {
            repo.api.documents(
                fid,
                memberId = memberId.ifBlank { null },
                documentType = type.ifBlank { null },
                year = year.ifBlank { null }?.toIntOrNull(),
                ungrouped = true,
                sort = sortDir,
                sortBy = sortBy,
            )
        }
    }
    val collections = collectionsState.settled
    val docs = documentsState.settled
    // Background malware scan: re-read while any listed file is still being checked, and drop the
    // uploader's local copy of whatever the server now reports as settled. A list that was not
    // read evicts nothing and starts no polling: it is unknown, never "no files".
    val listedDocs = docs?.getOrNull()
    LaunchedEffect(listedDocs) { listedDocs?.let(::evictScanned) }
    // A missing original is never scanned, so it never keeps the list polling.
    ScanPolling(listedDocs?.any { it.scan_status == "pending" && it.file_available } == true) { refresh++ }
    val names = members?.getOrNull()?.associate { it.id to it.display_name } ?: emptyMap()
    // Read-safe: options for the condition filter, which shows its own failure.
    val recordList = records?.getOrNull()?.rows.orEmpty()
    val inboxEnabled = editable && session.flag("email_in")
    var inboxRetry by remember { mutableStateOf(0) }
    val inboxCounts by featureLoad(session, listOf("email_in"), listOf(repo, session.me.id, fid, inboxEnabled, inboxRetry, InboxRefresh.version)) {
        if (inboxEnabled) repo.api.inboxCounts(fid) else null
    }

    // Years available across loaded docs (for the year filter), newest first.
    val years = remember(docs) {
        // Read-safe: the library shows a partial or failed read below.
        (docs?.getOrNull().orEmpty())
            .mapNotNull { it.document_date?.take(4)?.takeIf { y -> y.length == 4 } }
            .distinct().sortedDescending()
    }

    // Twin: web DocumentsPage — the stored selection only filters while still offered.
    val conditionOptions = documentConditionOptions(recordList, names, memberId.ifBlank { null })
    val effectiveConditions = keptConditionSelection(conditionIds, records, conditionOptions)
    fun matchesCondition(linked: List<String>): Boolean =
        effectiveConditions.isEmpty() || linked.any { it in effectiveConditions }

    val shownCollections = if (tagFilter.isNotBlank()) emptyList() else
        // Read-safe: the library shows a partial or failed read below.
        collections?.getOrNull().orEmpty().filter {
            matchesCondition(it.linked_record_ids) && (type.isBlank() || it.document_type == type) && (year.isBlank() || it.collection_date?.startsWith(year) == true)
        }
    // Read-safe: the library shows a partial or failed read below.
    val shownDocs = docs?.getOrNull().orEmpty().filter {
        matchesCondition(it.linked_record_ids) && (tagFilter.isBlank() || tagFilter in it.tags)
    }
    val ordered = documentFeed(shownCollections, shownDocs, sortBy, sortDir)
    val selectedItem = ordered.firstOrNull { entry ->
        when {
            selected is DocumentLibrarySelection.Document && entry is DocFeedItem.Doc ->
                selected.id == entry.d.id
            selected is DocumentLibrarySelection.Collection && entry is DocFeedItem.Col ->
                selected.id == entry.c.id
            else -> false
        }
    }
    val selectedListSettled = when (selected) {
        is DocumentLibrarySelection.Document -> docs?.isSuccess == true
        is DocumentLibrarySelection.Collection -> collections?.isSuccess == true
        null -> false
    }
    androidx.compose.runtime.LaunchedEffect(selectedSavedKey, selectedItem, selectedListSettled) {
        if (selected != null && selectedListSettled && selectedItem == null) {
            clearSelection()
        }
    }
    val filtersActive = memberId.isNotBlank() || type.isNotBlank() || year.isNotBlank() || effectiveConditions.isNotEmpty() || tagFilter.isNotBlank()
    val initialLoading = docs == null || collections == null
    val bothFailed = docs?.isFailure == true && collections?.isFailure == true
    val partial = !bothFailed && (docs?.isFailure == true || collections?.isFailure == true)
    val emptyLibrary = ordered.isEmpty() && docs?.isSuccess == true && collections?.isSuccess == true
    val firstEmpty = emptyLibrary && !filtersActive
    val totals = documentLibraryTotals(
        shownDocs,
        shownCollections,
    )
    val listPane: @Composable () -> Unit = {
        val contentAlpha by animateFloatAsState(
            targetValue = if (initialLoading) 0f else 1f,
            animationSpec = tween(Motion.SKELETON_MS),
            label = "documents content",
        )
        LazyScreenColumn(
        "Documents",
        titleVariant = documentLibraryTitleVariant(
            loading = initialLoading,
            hasEntries = ordered.isNotEmpty(),
            successfullyLoadedEmpty = emptyLibrary,
            filtersActive = filtersActive,
        ),
        intro = when {
            firstEmpty || bothFailed -> null
            initialLoading -> "Loading your library…"
            // A bare 2,000-row response may have hit the endpoint's default safety cap.
            // Qualify it as available data instead of claiming a complete library total.
            else -> totals.label(partial || docs?.getOrNull()?.size == 2_000)
        },
        itemSpacing = 0.dp,
        trailing = if (!initialLoading && !bothFailed) ({
            Row(verticalAlignment = Alignment.CenterVertically) {
                // Extraction review is a header action on web and belongs beside the library,
                // not three taps down a filter menu. The menu keeps it only where the header
                // cannot show it — above 1.3× font scale ScreenHeader drops its trailing slot,
                // and one affordance must always be reachable.
                if (session.flag("lab_extraction") && LocalDensity.current.fontScale <= 1.3f) {
                    TextButton(onClick = onOpenExtract, modifier = Modifier.semantics { contentDescription = "Review extracted readings" }) {
                        Text("Review")
                    }
                }
                IconButton(onClick = { filtersOpen = !filtersOpen }) {
                    Icon(Icons.Outlined.MoreVert, contentDescription = "Document filters and actions")
                }
            }
        }) else null,
        below = {
            if (!firstEmpty && !bothFailed) {
                // Scan provenance is not part of DocumentOut yet, so Imaging remains the truthful
                // fourth segment instead of labelling arbitrary uploaded PDFs as scans.
                SegmentedControl(
                    listOf("" to "All", "imaging" to "Imaging", "lab_report" to "Labs", "letter" to "Letters"),
                    type,
                    {
                        clearSelection()
                        type = it
                    },
                )
            }
        },
        footer = if (editable && !emptyLibrary) ({
            Button(
                onClick = { uploadRoute = DocumentUploadRoute.SCAN; uploadOpen = true },
                enabled = !OfflineState.offline && !uploadState.uploading,
                modifier = Modifier.weight(1f),
                shape = RoundedCornerShape(12.dp),
            ) {
                Text(if (uploadState.uploading) "Uploading…" else "Scan document")
            }
            OutlinedButton(
                onClick = { uploadRoute = DocumentUploadRoute.FILE; uploadOpen = true },
                enabled = !OfflineState.offline && !uploadState.uploading,
                shape = RoundedCornerShape(12.dp),
            ) {
                Text("Upload")
            }
        }) else null,
        bodyContentModifier = Modifier.alpha(contentAlpha),
        bodyOverlay = {
            AnimatedVisibility(
                visible = initialLoading,
                modifier = Modifier.fillMaxSize(),
                enter = EnterTransition.None,
                exit = fadeOut(tween(Motion.SKELETON_MS)),
                label = "documents loading overlay",
            ) {
                DocumentLibraryLoadingOverlay(semanticsCurrent = initialLoading)
            }
        },
    ) {
        if (inboxEnabled) {
            item {
                when {
                    inboxCounts == null -> MutedText("Loading Inbox…")
                    inboxCounts?.isFailure == true -> Column {
                        MutedText("Couldn't load — pull again later.")
                        TextButton(onClick = { OfflineState.retry(); inboxRetry++ }) { Text("Try again") }
                    }
                    else -> homeInboxLine(inboxAttentionCount(inboxCounts?.getOrNull()))?.let { line ->
                        SectionCard(onClick = onOpenInbox) {
                            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Icon(Icons.Outlined.Inbox, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                                Text(line, style = MaterialTheme.typography.bodyMedium)
                            }
                        }
                    }
                }
            }
        }
        uploadState.message?.let { msg -> item { MutedText(msg) } }

        if (filtersOpen) item {
            SectionCard("Filter") {
                MutedText("Person")
                ChipRow(
                    // Read-safe: people's names and the picker; a failed roster only drops names.
                    listOf("" to "All people") + (members?.getOrNull().orEmpty().map { it.id to it.display_name }),
                    memberId,
                ) {
                    clearSelection()
                    memberId = it
                }
                MutedText("Type")
                ChipRow(listOf("" to "All types") + DOCUMENT_TYPE_FILTERS, type) {
                    clearSelection()
                    type = it
                }
                if (years.isNotEmpty()) {
                    MutedText("Year")
                    ChipRow(listOf("" to "All years") + years.map { it to it }, year) {
                        clearSelection()
                        year = it
                    }
                }
                MutedText("Sort")
                ChipRow(
                    listOf(
                        "document_date:newest" to "Doc date · newest",
                        "document_date:oldest" to "Doc date · oldest",
                        "uploaded:newest" to "Uploaded · newest",
                        "uploaded:oldest" to "Uploaded · oldest",
                    ),
                    sortKey,
                ) {
                    clearSelection()
                    sortKey = it
                }
                // Folder tags across the loaded documents (mirrors the web Folders view). A
                // selected tag shows only its loose documents (collections carry no tags).
                // Read-safe: the library shows a partial or failed read below.
                val allTags = (docs?.getOrNull().orEmpty()).flatMap { it.tags }.distinct().sorted()
                if (allTags.isNotEmpty()) {
                    MutedText("Folder")
                    ChipRow(listOf("" to "All folders") + allTags.map { it to it }, tagFilter) {
                        clearSelection()
                        tagFilter = it
                    }
                }
                // Filter by one or more conditions (handy for isolating a condition's
                // paperwork before sharing). Mirrors the web Documents condition chips.
                if (records?.isFailure == true) {
                    MutedText("Could not load condition filters. Try again.")
                    TextButton(onClick = { OfflineState.retry(); recordsRetry++ }) { Text("Try again") }
                }
                if (conditionOptions.isNotEmpty() || effectiveConditions.isNotEmpty()) {
                    MutedText("Conditions")
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        FilterChip(
                            selected = effectiveConditions.isEmpty(),
                            onClick = {
                                clearSelection()
                                conditionIds = emptySet()
                            },
                            label = { Text("All") },
                        )
                        conditionOptions.forEach { c ->
                            FilterChip(
                                selected = c.id in effectiveConditions,
                                onClick = {
                                    clearSelection()
                                    conditionIds =
                                        if (c.id in effectiveConditions) effectiveConditions - c.id else effectiveConditions + c.id
                                },
                                label = { Text(c.label) },
                            )
                        }
                    }
                }
                // "Upload collection / study" now lives in the upload sheet as its fourth route.
                // Extraction review is a header action; it stays here only at enlarged text,
                // where the header drops its trailing slot.
                if (session.flag("lab_extraction") && LocalDensity.current.fontScale > 1.3f) {
                    MutedText("Other actions")
                    TextButton(onClick = onOpenExtract) { Text("Review extracted readings") }
                }
            }
            Spacer(Modifier.height(Space.cardGap))
        }

        if (bothFailed) item {
            Column(
                Modifier.fillMaxWidth().fillParentMaxHeight().padding(horizontal = 16.dp, vertical = 32.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center,
            ) {
                Box(
                    Modifier.size(52.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(16.dp)),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        Icons.Outlined.Description,
                        contentDescription = null,
                        modifier = Modifier.size(28.dp),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Spacer(Modifier.height(16.dp))
                Text("Could not load documents", style = MaterialTheme.typography.headlineSmall, textAlign = TextAlign.Center)
                Spacer(Modifier.height(8.dp))
                Text(
                    "The server did not answer. Nothing has been lost — this screen only reads your library.",
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    textAlign = TextAlign.Center,
                )
                Spacer(Modifier.height(18.dp))
                Button(
                    // Suspend the known-offline short-circuit first, or the reissued reads are
                    // failed inside the app and the retry cannot say anything new.
                    onClick = { OfflineState.retry(); documentsRetry++; collectionsRetry++ },
                    enabled = !documentsState.loading && !collectionsState.loading,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(if (documentsState.loading || collectionsState.loading) "Trying again…" else "Try again")
                }
                Spacer(Modifier.height(8.dp))
                MutedText(documentLoadStatus(docs?.exceptionOrNull(), collections?.exceptionOrNull()))
            }
        }
        if (!bothFailed && collections?.isFailure == true) item {
            MutedText(if (docs?.isSuccess == true && shownDocs.isNotEmpty())
                "Collections couldn't be loaded. The files below are still available."
                else "Collections couldn't be loaded.")
            TextButton(
                onClick = { OfflineState.retry(); collectionsRetry++ },
                enabled = !collectionsState.loading,
            ) { Text(if (collectionsState.loading) "Retrying collections…" else "Retry collections") }
        }
        if (!bothFailed && docs?.isFailure == true) item {
            MutedText(if (collections?.isSuccess == true && shownCollections.isNotEmpty())
                "Documents couldn't be loaded. Collections are still available."
                else "Documents couldn't be loaded.")
            TextButton(
                onClick = { OfflineState.retry(); documentsRetry++ },
                enabled = !documentsState.loading,
            ) { Text(if (documentsState.loading) "Retrying documents…" else "Retry documents") }
        }
        if (emptyLibrary) item {
            Column(
                Modifier.fillMaxWidth().then(if (firstEmpty) Modifier.fillParentMaxHeight() else Modifier.heightIn(min = 360.dp)).padding(horizontal = 16.dp, vertical = 32.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center,
            ) {
                Box(Modifier.size(52.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(16.dp)), contentAlignment = Alignment.Center) {
                    Icon(Icons.Outlined.Description, contentDescription = null, modifier = Modifier.size(28.dp), tint = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                Spacer(Modifier.height(16.dp))
                Text(if (filtersActive) "No documents match these filters" else "Nothing filed yet", style = MaterialTheme.typography.headlineSmall, textAlign = TextAlign.Center)
                Spacer(Modifier.height(8.dp))
                Text(
                    if (filtersActive) "Clear your filters to see the rest of your library."
                    else "Letters, discharge summaries, lab reports and imaging stay together in your encrypted family record.",
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    textAlign = TextAlign.Center,
                )
                Spacer(Modifier.height(18.dp))
                if (filtersActive) {
                    OutlinedButton(
                        onClick = {
                            clearSelection()
                            memberId = ""
                            type = ""
                            year = ""
                            conditionIds = emptySet()
                            tagFilter = ""
                        },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Clear filters") }
                } else if (editable) {
                    Button(onClick = { uploadRoute = DocumentUploadRoute.SCAN; uploadOpen = true }, enabled = !OfflineState.offline, modifier = Modifier.fillMaxWidth()) { Text("Scan a document") }
                    Spacer(Modifier.height(8.dp))
                    OutlinedButton(onClick = { uploadRoute = DocumentUploadRoute.FILE; uploadOpen = true }, enabled = !OfflineState.offline, modifier = Modifier.fillMaxWidth()) { Text("Choose a file") }
                    if (OfflineState.offline) MutedText("Connect to the internet to add documents.")
                }
                if (firstEmpty) {
                    TextButton(onClick = { emptyActionsOpen = !emptyActionsOpen }) { Text(if (emptyActionsOpen) "Fewer document actions" else "More document actions") }
                    if (emptyActionsOpen) {
                        MutedText("Files are decrypted on open and handed to your system viewer. Nothing is written to shared storage.")
                        if (editable) TextButton(onClick = { collectionUploadOpen = true }, enabled = !OfflineState.offline) { Text("Upload collection / study") }
                        if (session.flag("lab_extraction")) TextButton(onClick = onOpenExtract) { Text("Review extracted readings") }
                    }
                }
            }
        }
        if (!initialLoading && !bothFailed) {
            itemsIndexed(ordered, key = { _, entry -> when (entry) { is DocFeedItem.Col -> "col:${entry.c.id}"; is DocFeedItem.Doc -> "doc:${entry.d.id}" } }) { index, entry ->
                LazyCardRow(first = index == 0, last = index == ordered.lastIndex) {
                    when (entry) {
                        is DocFeedItem.Col -> CollectionRow(
                            repo,
                            fid,
                            entry.c,
                            who = names[entry.c.member_id],
                            editable = editable,
                            showDivider = false,
                            selected = if (twoPane) selected == DocumentLibrarySelection.Collection(entry.c.id) else null,
                            onOpen = {
                                if (twoPane) select(DocumentLibrarySelection.Collection(it))
                                else onOpenCollection(it)
                            },
                            onReadFailure = { onAuthorizationError(it) },
                        )
                        is DocFeedItem.Doc -> DocumentRow(
                            repo,
                            fid,
                            entry.d,
                            onUnderstand = understand?.let { { it(com.dossiermd.data.SourceRef(entry.d.id, com.dossiermd.data.SourceKind.document)) } },
                            who = names[entry.d.member_id],
                            records = recordList,
                            editable = editable,
                            showDivider = false,
                            labExtraction = session.flag("lab_extraction"),
                            imagingViewer = session.flag("imaging_viewer"),
                            displayTitle = entry.d.display_name ?: documentDisplayTitle(entry.d.filename),
                            selected = if (twoPane) selected == DocumentLibrarySelection.Document(entry.d.id) else null,
                            onOpenDetails = {
                                if (twoPane) select(DocumentLibrarySelection.Document(entry.d.id))
                                else onOpenDocument(entry.d.id)
                            },
                            onChanged = { refresh++ },
                            onDeleted = {
                                if (selected == DocumentLibrarySelection.Document(entry.d.id)) clearSelection()
                                refresh++
                            },
                            onReadFailure = { onAuthorizationError(it) },
                        )
                    }
                }
            }
        }
        if (!initialLoading && !bothFailed && ordered.isNotEmpty()) item {
            Spacer(Modifier.height(Space.cardGap))
            MutedText("Files are decrypted on open and handed to your system viewer. Nothing is written to shared storage.")
        }


        }
    }

    val detailPane: @Composable () -> Unit = {
        val item = selectedItem
        if (item == null) {
            CentredState {
                Text("Select a document or collection", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            key(selectionGeneration, selectedSavedKey) {
                val expectedSavedKey = selectedSavedKey
                val selectionLease = remember { DocumentSelectionLease() }
                DisposableEffect(selectionLease) {
                    onDispose { selectionLease.active = false }
                }
                val reportSelectionFailure: (Throwable) -> Unit = { error ->
                    if (selectionLease.active) onAuthorizationError(error)
                }
                val clearMissingSelection = {
                    if (selectionLease.active && selectedSavedKey == expectedSavedKey) {
                        clearSelection()
                    }
                }
                when (item) {
                    is DocFeedItem.Col -> CollectionDetailScreen(
                        repo = repo,
                        session = session,
                        collectionId = item.c.id,
                        onBack = null,
                        onReadFailure = reportSelectionFailure,
                        onMissing = clearMissingSelection,
                    )
                    is DocFeedItem.Doc -> DocumentDetailScreen(
                        repo = repo,
                        session = session,
                        documentId = item.d.id,
                        onBack = null,
                        onOpenReview = onOpenDocumentReview,
                        onShareDocument = onShareDocument,
                        onOpenLinkedRecord = onOpenLinkedRecord,
                        onReadFailure = reportSelectionFailure,
                        onDeleted = {
                            clearSelection()
                            refresh++
                        },
                        onMissing = clearMissingSelection,
                    )
                }
            }
        }
    }

    if (twoPane) {
        ListDetailLayout(list = listPane, detail = detailPane)
    } else {
        listPane()
    }

    if (uploadOpen) {
        // The sheet owns one canonical keyed attempt (its frozen bytes, fields and
        // key); Retry after a lost answer replays the first upload rather than storing (and
        // parsing) a second copy.
        UploadDocumentDialog(
            // Read-safe: people's names and the picker; a failed roster only drops names.
            members = members?.getOrNull().orEmpty(),
            defaultMemberId = session.selfMemberId,
            initialRoute = uploadRoute,
            // Frame 30 offers a DICOM study from this sheet; it used to live only behind the
            // library header's MoreVert menu.
            // A chained replacement: the scan-series sheet keeps this sheet's launcher.
            onCollectionRoute = if (editable) ({ focusHandoff?.handoff(); uploadOpen = false; collectionUploadOpen = true }) else null,
            onDismiss = { uploadOpen = false },
            onUpload = { sending ->
                documentsOwnedUpload({ onAuthorizationError(it) }) {
                    vm.uploadDocument(session, sending, idempotencyKey = sending.key)
                }
            },
        )
    }
    if (collectionUploadOpen) {
        UploadCollectionDialog(
            // Read-safe: people's names and the picker; a failed roster only drops names.
            members = members?.getOrNull().orEmpty(),
            defaultMemberId = session.selfMemberId,
            onDismiss = { collectionUploadOpen = false },
            onUpload = { sending ->
                documentsOwnedUpload({ onAuthorizationError(it) }) {
                    vm.uploadCollection(session, sending, idempotencyKey = sending.key)
                }
            },
        )
    }
}

// Document types for the filter chips (no "All types" entry — added by the caller).
// Shared with PersonScreen's per-person Documents filter (one label list, not duplicated).
val DOCUMENT_TYPE_FILTERS = listOf(
    "letter", "lab_report", "imaging", "sleep_study", "discharge_summary",
    "prescription", "vaccination_record", "insurance", "email", "other",
).map { it to it.replace('_', ' ').replaceFirstChar { c -> c.uppercase() } }

/** One scan study (e.g. a DICOM series) opens to its slices. A collection of DICOM
 *  images gets a scrollable in-app series viewer (mirrors the web DicomSeriesViewer);
 *  individual rows still open each file in the in-app viewer or the system viewer. */
@Composable
fun CollectionDetailScreen(
    repo: DossierMDRepository,
    session: Session,
    collectionId: String,
    onBack: (() -> Unit)?,
    onReadFailure: (Throwable) -> Unit = {},
    onMissing: () -> Unit = {},
    onOpenLinkedRecord: ((RecordOut) -> Unit)? = null,
) {
    key(
        repo,
        session.me.id,
        session.activeFamilyId,
        session.selfMemberId,
        session.role,
        canEdit(session),
        session.flag("lab_extraction"),
        session.flag("imaging_viewer"),
        collectionId,
    ) {
        ScopedCollectionDetailScreen(repo, session, collectionId, onBack, onReadFailure, onMissing, onOpenLinkedRecord)
    }
}

@Composable
private fun ScopedCollectionDetailScreen(
    repo: DossierMDRepository,
    session: Session,
    collectionId: String,
    onBack: (() -> Unit)?,
    onReadFailure: (Throwable) -> Unit,
    onMissing: () -> Unit,
    onOpenLinkedRecord: ((RecordOut) -> Unit)?,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val understand = rememberRecordExplanation(repo, session)
    val fid = session.activeFamilyId
    // A transfer, not a write: the form deadline cut a slice download off at 20 s on a slow link
    // and then said "we can't tell whether this went through" about a read.
    val downloadWrite = rememberFormWrite(listOf(fid, collectionId, "download"), transfer = true)
    var refresh by remember(fid, collectionId) { mutableStateOf(0) }
    val detail by key(fid, collectionId) { featureLoad(session, listOf("documents"), refresh, identity = collectionId) {
        documentsOwnedRequest(onReadFailure) { repo.api.collection(fid, collectionId) }
    } }
    var seriesOpen by remember(fid, collectionId) { mutableStateOf(false) }
    val seriesMembers by key(fid) { featureLoad(session, emptyList(),fid) {
        documentsOwnedRequest(onReadFailure) { repo.api.members(fid) }
    } }
    val c = detail?.getOrNull()
    // The study's own person's records — read list for every role, link for writers.
    var linkOpen by remember(fid, collectionId) { mutableStateOf(false) }
    // Re-read only after a link change or Try again — never on the 5 s scan poll — and keep the
    // rows on screen meanwhile (identity excludes the counter), so an open dialog keeps its list.
    var ownerRefresh by remember(fid, collectionId) { mutableStateOf(0) }
    val ownerRecords by key(fid, c?.member_id) {
        featureLoad(session, emptyList(), listOf(fid, c?.member_id, ownerRefresh), identity = listOf(fid, c?.member_id)) {
            c?.member_id?.let { owner -> documentsOwnedRequest(onReadFailure) { readRecordsOrSaved(repo.api, fid, owner) } } ?: RecordsRead(emptyList(), complete = true)
        }
    }
    val missing = (detail?.exceptionOrNull() as? retrofit2.HttpException)?.code() == 404
    LaunchedEffect(missing) {
        if (missing) onMissing()
    }
    // The in-app imaging viewer is gateable (plan-tiered on hosted); downloads always work.
    val canView = session.flag("imaging_viewer")
    // The DICOM image slices in this collection (drop DICOMDIR/readme/etc. sidecars).
    val dicomSlices = c?.documents.orEmpty()
        .filter { isFileServable(it.scan_status, it.file_available) && it.isDicom() && DicomDecoder.isViewableSlice(it.filename) }
    // The collection has no scan status of its own: it is "checking" while any slice is pending.
    val scanStatus = collectionScanStatus(c?.documents.orEmpty())
    val checking = !isFileServable(scanStatus)
    LaunchedEffect(c) { evictScanned(c?.documents.orEmpty()) }
    ScanPolling(scanStatus == "pending") { refresh++ }
    ScreenColumn(c?.name ?: "Collection", onBack = onBack) {
        if (dicomSlices.size >= 2) {
            if (canView) {
                Button(
                    onClick = { seriesOpen = true },
                    enabled = !checking,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("View image series (${dicomSlices.size} slices)")
                }
                if (checking) MutedText(SCAN_PENDING_HINT)
            } else {
                MutedText(
                    "The in-app imaging viewer isn't included in your plan — download the images to view them.",
                )
            }
        }
        if (c != null) {
            LinkedRecordsCard(
                linkedIds = c.linked_record_ids,
                memberId = c.member_id,
                memberName = seriesMembers?.getOrNull()?.firstOrNull { it.id == c.member_id }?.display_name,
                records = ownerRecords?.map { it.rows },
                onRetry = { ownerRefresh++ },
                onOpen = onOpenLinkedRecord,
                action = if (canEdit(session) && ownerRecords?.isSuccess == true) {
                    { TextButton(onClick = { linkOpen = true }) { Text("Link a record") } }
                } else null,
            )
        }
        SectionCard {
            if (detail?.isFailure == true) {
                MutedText(if (missing) "This collection could not be found." else "Could not load this collection. Try again.")
                if (!missing) TextButton(onClick = { OfflineState.retry(); refresh++ }) { Text("Try again") }
            } else ListState(detail, empty = "No files in this collection.", onRetry = { refresh++ }) { detailC ->
                if (detailC.documents.isEmpty()) {
                    MutedText("No files in this collection.")
                } else {
                    detailC.documents.forEach { d ->
                        key(d.id) {
                            DocumentRow(
                                repo, fid, d,
                                onUnderstand = understand?.let { { it(com.dossiermd.data.SourceRef(d.id, com.dossiermd.data.SourceKind.document)) } }, editable = canEdit(session),
                                labExtraction = session.flag("lab_extraction"),
                                imagingViewer = canView,
                                onChanged = { refresh++ },
                                onReadFailure = onReadFailure,
                            )
                        }
                    }
                }
            }
        }
    }
    if (linkOpen && c != null) {
        LinkRecordDialog(
            repo = repo,
            familyId = fid,
            document = null,
            collection = c,
            // Read-safe: choices for linking; saved links are untouched.
            records = ownerRecords?.getOrNull()?.rows.orEmpty(),
            recordsComplete = ownerRecords?.getOrNull()?.complete != false,
            onDismiss = { linkOpen = false },
            onChanged = { refresh++; ownerRefresh++; DocumentsRefresh.bump() },
            onReadFailure = onReadFailure,
        )
    }
    if (seriesOpen && !checking) {
        DicomSeriesViewer(
            repo = repo,
            familyId = fid,
            name = c?.name ?: "Series",
            personName = seriesMembers?.getOrNull()?.firstOrNull { it.id == c?.member_id }?.display_name,
            slices = c?.documents.orEmpty(),
            onDismiss = { seriesOpen = false },
            onReadFailure = onReadFailure,
            downloadError = downloadWrite.error,
            onDownload = { d ->
                downloadWrite.run("Couldn't open this document. Try again.",
                    write = {
                        documentsOwnedRequest(onReadFailure) { openDocument(context, repo, fid, d) }
                    }, onSuccess = {})
            },
        )
    }
}

/** Dedicated detail page for one loose document — metadata, linked records, and the
 *  full action row (open / share / link / delete). Reached from global search. Mirrors
 *  the web DocumentPage; collections use [CollectionDetailScreen]. */
@Composable
fun DocumentDetailScreen(
    repo: DossierMDRepository,
    session: Session,
    documentId: String,
    onBack: (() -> Unit)?,
    onOpenReview: (String) -> Unit = {},
    onShareDocument: ((String) -> Unit)? = null,
    onOpenLinkedRecord: ((RecordOut) -> Unit)? = null,
    onReadFailure: (Throwable) -> Unit = {},
    onDeleted: (() -> Unit)? = null,
    onMissing: () -> Unit = {},
) {
    // Scope the metadata and action state as well as the child preview to this identity.
    key(
        repo,
        session.me.id,
        session.activeFamilyId,
        session.selfMemberId,
        session.role,
        canEdit(session),
        session.flag("lab_extraction"),
        session.flag("imaging_viewer"),
        documentId,
    ) {
        ScopedDocumentDetailScreen(
            repo = repo,
            session = session,
            documentId = documentId,
            onBack = onBack,
            onOpenReview = onOpenReview,
            onShareDocument = onShareDocument,
            onOpenLinkedRecord = onOpenLinkedRecord,
            onReadFailure = onReadFailure,
            onDeleted = onDeleted,
            onMissing = onMissing,
        )
    }
}

@Composable
private fun ScopedDocumentDetailScreen(
    repo: DossierMDRepository,
    session: Session,
    documentId: String,
    onBack: (() -> Unit)?,
    onOpenReview: (String) -> Unit = {},
    onShareDocument: ((String) -> Unit)? = null,
    onOpenLinkedRecord: ((RecordOut) -> Unit)? = null,
    onReadFailure: (Throwable) -> Unit,
    onDeleted: (() -> Unit)?,
    onMissing: () -> Unit,
) {
    val understand = rememberRecordExplanation(repo, session)
    val fid = session.activeFamilyId
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    var manageOpen by remember(fid, documentId) { mutableStateOf(false) }
    var renameOpen by remember(fid, documentId) { mutableStateOf(false) }
    var shareOpen by remember(fid, documentId) { mutableStateOf(false) }
    var opening by remember(fid, documentId) { mutableStateOf(false) }
    var emailOpen by remember(fid, documentId) { mutableStateOf(false) }
    val emailFallback = rememberFormWrite(listOf(repo, session.me.id, fid, documentId, "email-open"), transfer = true)
    var actionError by remember(fid, documentId) { mutableStateOf<String?>(null) }

    var refresh by remember { mutableStateOf(0) }
    val doc by key(fid, documentId) { featureLoad(session, listOf("documents"), refresh, identity = documentId) {
        documentsOwnedRequest(onReadFailure) { repo.api.document(fid, documentId) }
    } }
    var recordsRetry by remember(fid, documentId) { mutableStateOf(0) }
    val records by key(fid) { featureLoad(session, emptyList(), listOf(fid, recordsRetry), identity = fid) {
        documentsOwnedRequest(onReadFailure) { readRecordsOrSaved(repo.api, fid, null) }
    } }
    val members by key(fid) { featureLoad(session, emptyList(),fid) {
        documentsOwnedRequest(onReadFailure) { repo.api.members(fid) }
    } }
    val d = doc?.getOrNull()
    val missing = (doc?.exceptionOrNull() as? retrofit2.HttpException)?.code() == 404
    LaunchedEffect(missing) {
        if (missing) onMissing()
    }
    val kind = d?.let(::documentKind)
    val download = d?.let { rememberDocumentDownload(session.me.id, fid, it, repo, onReadFailure) }
    // Background malware scan: share/download wait for the check (the stated reason shows beside
    // them); open works on the uploader's own copy; a removed file offers none of them.
    val gate = d?.let(::scanGateFor) ?: ScanGate.OPEN
    LaunchedEffect(d) { d?.let { evictScanned(listOf(it)) } }
    // A missing original stays final: nothing to wait for.
    ScanPolling(d?.scan_status == "pending" && d?.file_available == true) { refresh++ }
    var offlinePreviewUnavailable by remember { mutableStateOf(false) }
    var previewOpen by rememberSaveable(repo, fid, documentId) { mutableStateOf(false) }
    if (previewOpen && d != null) DocumentOpenDialog(repo, fid, d, { previewOpen = false }, onReadFailure = onReadFailure)
    DocumentDetailScaffold(
        title = d?.let { it.display_name ?: documentDisplayTitle(it.filename) } ?: "Document",
        titleVariant = if (offlinePreviewUnavailable) ScreenTitleVariant.OFFLINE_DOCUMENT else ScreenTitleVariant.STANDARD,
        onBack = onBack,
        intro = d?.let {
            listOfNotNull(
                documentPersonLabel(
                    members?.getOrNull()?.firstOrNull { it.id == d.member_id }?.display_name,
                ),
                d.document_date?.let(::fmtDate),
                formatBytes(d.size_bytes),
            ).joinToString(" · ")
        },
        trailing = if (kind == null) null else ({
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                scanStatusLabel(d?.scan_status, d?.file_available != false)?.let { label ->
                    StatusTag(label, scanTagTone(label), Modifier.semantics {
                        contentDescription = label
                    })
                }
                StatusTag(kind.label, kind.tone, Modifier.semantics {
                    contentDescription = kind.label
                })
            }
        }),
        footer = if (d != null && !offlinePreviewUnavailable && gate != ScanGate.REMOVED) ({
            if (canEdit(session)) OutlinedButton(onClick = { if (onShareDocument != null) onShareDocument(documentId) else shareOpen = true }, enabled = gate == ScanGate.OPEN, modifier = Modifier.weight(1f).scanGated(gate)) { Text("Share") }
            OutlinedButton(onClick = { download?.launch?.invoke() }, enabled = download?.busy == false && gate == ScanGate.OPEN, modifier = Modifier.weight(1f).scanGated(gate)) {
                Text(if (download?.busy == true) "Downloading…" else "Download")
            }
            Button(onClick = {
                if (d.isEmail()) {
                    emailOpen = true
                    return@Button
                }
                previewOpen = true
            }, enabled = !opening && gate != ScanGate.CHECKING, modifier = (if (canEdit(session)) Modifier else Modifier.weight(1f)).scanGated(gate, localEnabled = true)) { Text(if (opening) "Opening…" else "Open") }
        }) else null,
    ) { previewHeight ->
        if (emailOpen && d != null) {
            EmailViewer(
                repo, fid, d,
                onDismiss = { emailOpen = false },
                onUnsupported = {
                    emailFallback.run("Couldn't open this document. Try again.",
                        write = { documentsOwnedRequest(onReadFailure) { openDocument(context, repo, fid, d) } },
                        onSuccess = { emailOpen = false })
                },
                fallbackError = emailFallback.error,
                onReadFailure = onReadFailure,
                accountId = session.me.id,
            )
        }
        when {
            doc == null -> CircularProgressIndicator(Modifier.size(20.dp))
            d == null -> {
                MutedText(if (missing) "This document couldn't be found." else "Could not load this document. Try again.")
                if (!missing) TextButton(onClick = { OfflineState.retry(); refresh++ }) { Text("Try again") }
            }
            else -> {
                // Read-safe: titles for linked conditions.
                val recs = records?.getOrNull()?.rows.orEmpty()
                val names = members?.getOrNull()?.associate { it.id to it.display_name } ?: emptyMap()
                actionError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                scanGateHint(gate, d.file_available)?.let { MutedText(it) }
                download?.error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                download?.message?.let { MutedText(it) }
                DocumentPreview(
                    repo, session.me.id, fid, d,
                    offlineMinHeight = previewHeight,
                    onOfflineUnavailable = { offlinePreviewUnavailable = it },
                    onReadFailure = onReadFailure,
                )
                if (offlinePreviewUnavailable) return@DocumentDetailScaffold
                LinkedRecordsCard(
                    linkedIds = d.linked_record_ids,
                    memberId = d.member_id,
                    memberName = names[d.member_id],
                    records = records?.map { it.rows },
                    onRetry = { recordsRetry++ },
                    onOpen = onOpenLinkedRecord,
                )
                // The linked records moved to their own card above; this one only carries the
                // parser actions, so it shows only when at least one of them applies.
                val parserReady = gate == ScanGate.OPEN && !d.exclude_from_processing
                val showReview = parserReady && session.flag("lab_extraction")
                // What was read, when no review row carries it as its subtitle; a stated review
                // is the review card's below.
                val parsedNote = if (parserReady && !showReview && d.extraction_reviewed_at == null) extractionNote(d) else null
                if (showReview || parsedNote != null) SectionCard("In the record") {
                    if (showReview) {
                        RowItem(
                            title = "Review extracted readings",
                            // What the parser found, and whether someone already reviewed it — a
                            // reviewed document stops inviting a review (extraction_reviewed_at).
                            subtitle = extractionNote(d) ?: "Check what the parser found before it's saved",
                            onClick = { onOpenReview(d.id) },
                            showDivider = false,
                        )
                    }
                    parsedNote?.let { MutedText(it) }
                }
                // The linked panels and the one review section: independent of automatic
                // extraction, and neither sends an extraction request.
                key(fid, d.id) { DocumentLinkedPanels(repo, session, d, canEdit(session)) }
                if (isReviewable(d.parse_status)) key(fid, d.id) { MetadataDocumentReview(repo, session, fid, d, canEdit(session)) }
                // A RowItem, not a bare text link — matching the linked-record rows one card up;
                //"lightweight" because it only ever holds this one row.
                SectionCard("Manage") {
                    RowItem(
                        title = if (manageOpen) "Hide document settings" else "Manage document",
                        subtitle = "Type, date, size, and file actions",
                        onClick = { manageOpen = !manageOpen },
                        showDivider = false,
                    )
                }
                if (manageOpen) SectionCard("Details") {
                    MutedText(
                        listOfNotNull(
                            d.document_type.replace('_', ' ').replaceFirstChar { it.uppercase() },
                            fmtDate(d.document_date),
                            formatBytes(d.size_bytes),
                            names[d.member_id],
                        ).joinToString(" · "),
                    )
                    // Editable document date (the letter/collection date) — correct or set the
                    // auto-derived value; helpful when backfilling on onboarding.
                    if (canEdit(session)) {
                        OutlinedButton(onClick = { renameOpen = true }) { Text("Rename") }
                        DateField("Document date", d.document_date ?: "") { newDate ->
                            scope.launch {
                                try {
                                    documentsOwnedRequest(onReadFailure) {
                                        repo.api.updateDocument(
                                            fid,
                                            d.id,
                                            com.dossiermd.data.DocumentUpdate(document_date = newDate.ifBlank { null }),
                                        )
                                    }
                                    refresh++
                                    actionError = null
                                } catch (cancelled: CancellationException) {
                                    throw cancelled
                                } catch (error: Exception) {
                                    if (!OfflinePolicy.isApiRejection(error)) {
                                        actionError = "Couldn’t save the document date. Please try again."
                                    }
                                }
                            }
                        }
                    }
                }
                if (manageOpen) SectionCard("Open & actions") {
                    val editable = canEdit(session)
                    MutedText(
                        if (editable) "Tap to open; long-press for share / link / delete."
                        else "Tap to open.",
                    )
                    DocumentRow(
                        repo,
                        fid,
                        d,
                        onUnderstand = understand?.let { { it(com.dossiermd.data.SourceRef(d.id, com.dossiermd.data.SourceKind.document)) } },
                        who = names[d.member_id],
                        records = recs,
                        recordsComplete = records?.getOrNull()?.complete != false,
                        editable = editable,
                        labExtraction = session.flag("lab_extraction"),
                        imagingViewer = session.flag("imaging_viewer"),
                        onChanged = { refresh++ },
                        onDeleted = {
                            if (onDeleted != null) onDeleted() else onBack?.invoke()
                        },
                        onReadFailure = onReadFailure,
                    )
                }
            }
        }
    }
    if (renameOpen && d != null && canEdit(session)) RenameDocumentDialog(
        repo = repo, familyId = fid, doc = d,
        onDismiss = { renameOpen = false }, onChanged = { refresh++ },
    )
    if (shareOpen && d != null) ShareLinkDialog(
        repo = repo, familyId = fid, key = d.id, titleName = d.displayName, scope = "this one file",
        loadLinks = { repo.api.shareLinks(fid, d.id) }, createLink = { body, stepUp -> repo.api.createShareLink(fid, d.id, body, stepUp) },
        onDismiss = { shareOpen = false },
        onReadFailure = onReadFailure,
        sealed = sealedDocumentTarget(repo, fid, d.id),
    )
}

/** Twin: iOS Screens/DocumentRows.swift RenameDocumentDialog. */
@Composable
fun RenameDocumentDialog(
    repo: DossierMDRepository,
    familyId: String,
    doc: DocumentOut,
    onDismiss: () -> Unit,
    onChanged: () -> Unit,
) {
    var name by remember(familyId, doc.id) { mutableStateOf(doc.displayName) }
    val write = rememberFormWrite(listOf(familyId, doc.id, "rename"))
    FormDialog(
        onDismissRequest = { if (!write.busy) onDismiss() },
        title = { Text("Rename document") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText("Give it a name that helps you find it. The original file stays the same.")
                field(name, "Document name", enabled = !write.busy) { if (it.length <= 400) name = it }
                MutedText("Up to 400 characters, without slashes or quotes.")
                write.error?.let { WriteError(it) }
            }
        },
        dismissButton = { TextButton(onClick = onDismiss, enabled = !write.busy) { Text("Cancel") } },
        confirmButton = {
            TextButton(enabled = name.isNotBlank() && !write.busy, onClick = {
                write.run("Could not save the name. Try again.", write = {
                    repo.api.updateDocument(familyId, doc.id, com.dossiermd.data.DocumentUpdate(display_name = name))
                }, onSuccess = { onChanged(); onDismiss() })
            }) { Text(if (write.busy) "Saving…" else "Save name") }
        },
    )
}

private fun collectionSubtitle(c: CollectionOut, who: String?): String = listOfNotNull(
    documentPersonLabel(who),
    c.collection_date?.let(::fmtDate),
    if (c.document_type == "imaging") "imaging study" else "document collection",
).joinToString(" · ")

/** One document row, shared by [DocumentsScreen] and the person detail screen.
 *  Tap opens the file; long-press shows actions (share link, link to a record).
 *  Pass [records] (the person's records) to enable the "Link to record" action. */
@Composable
fun DocumentRow(
    repo: DossierMDRepository,
    familyId: String,
    doc: DocumentOut,
    who: String? = null,
    records: List<RecordOut> = emptyList(),
    recordsComplete: Boolean = true,
    editable: Boolean = true,
    showDivider: Boolean = true,
    // Feature flags (plan-tiered on hosted; default true = today's behaviour). lab_extraction
    // gates re-parse; imaging_viewer off falls DICOM back to the
    // system download path (downloads always work). Callers pass session.flag(...).
    labExtraction: Boolean = true,
    imagingViewer: Boolean = true,
    displayTitle: String = doc.displayName,
    selected: Boolean? = null,
    // Optional: open the full document page (preview + metadata + editable date). When set,
    // it's offered from the long-press actions sheet (parity with the web row → detail page).
    onOpenDetails: (() -> Unit)? = null,
    // Fired after a record link/unlink so a host that shows linked state (the detail screen's
    // "Conditions" line) can re-fetch.
    onChanged: () -> Unit = {},
    onDeleted: () -> Unit = onChanged,
    openExternally: (suspend (DocumentOut) -> Unit)? = null,
    onReadFailure: (Throwable) -> Unit = {},
    onUnderstand: (() -> Unit)? = null,
) {
    var deleted by remember(familyId, doc.id) { mutableStateOf(false) }
    var deleteOpen by remember(familyId, doc.id) { mutableStateOf(false) }
    var deleting by remember(familyId, doc.id) { mutableStateOf(false) }
    var deleteError by remember(familyId, doc.id) { mutableStateOf<String?>(null) }
    if (deleted) return
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var busy by remember { mutableStateOf(false) }
    var actionsOpen by remember { mutableStateOf(false) }
    val preparation = remember { DocumentPreparationAction() }
    var shareOpen by remember { mutableStateOf(false) }
    var linkOpen by remember { mutableStateOf(false) }
    var renameOpen by remember(familyId, doc.id) { mutableStateOf(false) }
    // DICOM images open in the in-app viewer; on an unsupported transfer syntax it
    // falls back to the system download/intent path (with a small note).
    var dicomOpen by remember { mutableStateOf(false) }
    var cdaOpen by remember { mutableStateOf(false) }
    var emailOpen by remember(repo, familyId, doc.id) { mutableStateOf(false) }
    // Kept when the phone turns, under the document's own key: a list restored in another order
    // must not open whichever document now sits in this place.
    var previewOpen by key(familyId, doc.id) { rememberSaveable(repo, familyId, doc.id) { mutableStateOf(false) } }
    if (previewOpen) DocumentOpenDialog(repo, familyId, doc, { previewOpen = false }, onReadFailure = onReadFailure)
    // A transfer, not a write — see `downloadWrite` in the collection screen. A file that needs this
    // fallback is often the big one, and the form deadline made it unopenable on a slow link.
    val fallbackWrite = rememberFormWrite(listOf(familyId, doc.id, "external-open"), transfer = true)
    suspend fun openFile() {
        if (openExternally != null) openExternally(doc) else openDocument(context, repo, familyId, doc)
    }
    val linkable = records.any { it.member_id == doc.member_id }
    val linkedCount = doc.linked_record_ids.size
    // The scan gate: pending = disabled with the stated reason (except the
    // uploader's own local copy), blocked = hidden. Read live so a poll flips it.
    val gate = scanGateFor(doc)
    val subtitle = if (busy) "Opening…" else listOfNotNull(
        documentPersonLabel(who),
        doc.document_date?.let(::fmtDate),
        if (gate == ScanGate.OPEN) extractionNote(doc) else null,
        when {
            doc.content_type.substringBefore(';').lowercase().startsWith("image/") -> "photo"
            doc.parse_status == "skipped" -> "not parsed"
            else -> null
        },
    ).joinToString(" · ")
    // A Column, because the library's LazyCardRow is a Box: the explanation entry point must sit
    // BELOW the row there, not on top of it.
    Column(Modifier.fillMaxWidth()) {
        SwipeRow(
            end = if (editable && !OfflineState.offline) SwipeAction(
                label = "Delete",
                icon = Icons.Outlined.Delete,
                tone = Tone.CLAY,
                onTrigger = { deleteError = null; deleteOpen = true },
            ) else null,
            modifier = Modifier.fillMaxWidth().testTag("document-row-${doc.id}"),
        ) {
            DocumentSummaryRow(
                doc = doc,
                title = displayTitle,
                subtitle = subtitle,
                scanLabel = scanStatusLabel(doc.scan_status, doc.file_available),
                selected = selected,
                showDivider = showDivider,
                onClick = {
                    if (onOpenDetails != null) {
                        onOpenDetails()
                    } else if (gate == ScanGate.CHECKING || gate == ScanGate.REMOVED) {
                        Toast.makeText(context, scanGateHint(gate, doc.file_available), Toast.LENGTH_LONG).showUnlessLocked()
                    } else if (!busy) {
                        // DICOM / CDA → in-app viewer; everything else → system viewer/download.
                        // With the imaging_viewer flag off, DICOM falls through to download too.
                        if (doc.isDicom() && imagingViewer) {
                            dicomOpen = true
                        } else if (doc.isCda()) {
                            cdaOpen = true
                        } else if (doc.isEmail()) {
                            emailOpen = true
                        } else { previewOpen = true }
                    }
                },
                // Long-press keeps the secondary share/link/manage actions reachable.
                onLongClick = if (editable) ({ actionsOpen = true }) else null,
            )
        }
        UnderstandRecordAction(onUnderstand)
    }
    // A scan parsed before OCR (or that failed) can be re-parsed to extract text now —
    // an extraction affordance, so it follows the lab_extraction flag.
    val canReparse = gate != ScanGate.REMOVED && labExtraction && !doc.exclude_from_processing && (doc.parse_status == "skipped" || doc.parse_status == "failed")
    if (actionsOpen) {
        FormDialog(
            onDismissRequest = { actionsOpen = false },
            confirmButton = {},
            dismissButton = { TextButton(onClick = { actionsOpen = false }) { Text("Close") } },
            title = { Text(doc.displayName) },
            text = {
                androidx.compose.foundation.layout.Column(
                    modifier = Modifier.verticalScroll(rememberScrollState()),
                    verticalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(8.dp),
                ) {
                    if (onOpenDetails != null) {
                        RowItem(
                            title = "View details",
                            subtitle = "Preview, linked records, and the document date",
                            onClick = { actionsOpen = false; onOpenDetails() },
                        )
                    }
                    RowItem(
                        title = "Rename",
                        subtitle = "Give this document a name you recognise",
                        onClick = { actionsOpen = false; renameOpen = true },
                    )
                    // Blocked: hidden. Pending (even with a local copy): a link would serve nothing yet.
                    if (gate != ScanGate.REMOVED) {
                        val shareReady = gate == ScanGate.OPEN
                        RowItem(
                            title = "Share with a temporary link",
                            subtitle = if (shareReady) "For a physician — expires automatically" else SCAN_PENDING_HINT,
                            onClick = if (shareReady) ({ actionsOpen = false; shareOpen = true }) else null,
                        )
                    }
                    if (linkable) {
                        RowItem(
                            title = "Link to a condition / record",
                            subtitle = if (linkedCount > 0) "Linked to $linkedCount" else "Connect to a record it supports",
                            onClick = { actionsOpen = false; linkOpen = true },
                        )
                    }
                    RowItem(
                        title = "Delete document",
                        subtitle = if (OfflineState.offline) "Connect to the internet to delete this file" else "Permanently remove this file from the family record",
                        onClick = if (OfflineState.offline) null else ({ actionsOpen = false; deleteError = null; deleteOpen = true }),
                    )
                    if (canReparse) {
                        RowItem(
                            title = "Re-parse (extract text / OCR)",
                            subtitle = if (gate == ScanGate.OPEN) "For a scan showing \"Not parsed\"" else SCAN_PENDING_HINT,
                            onClick = if (gate != ScanGate.OPEN) null else ({
                                actionsOpen = false
                                // The canonical preparation action — one direct call per
                                // tap, never queued/replayed, fenced to this session/family/document.
                                val key = preparationKey(LocalPhi.generation, familyId, doc.id)
                                scope.launch {
                                    var failure: Exception? = null
                                    val result = preparation.prepare(
                                        key,
                                        { preparationKey(LocalPhi.generation, familyId, doc.id) },
                                    ) {
                                        try {
                                            documentsOwnedRequest(onReadFailure) { repo.api.reparseDocument(familyId, doc.id) }
                                        } catch (cancelled: CancellationException) {
                                            throw cancelled
                                        } catch (error: Exception) {
                                            failure = error
                                            throw error
                                        }
                                    }
                                    val message = when (result) {
                                        PreparationState.QUEUED -> DOCUMENT_PREPARING
                                        PreparationState.FAILED -> failure
                                            ?.takeUnless { OfflinePolicy.isApiRejection(it) }
                                            ?.let { scanFailureMessage(it, PREPARE_FAILED) }
                                        else -> null
                                    }
                                    if (message != null) Toast.makeText(context, message, Toast.LENGTH_SHORT).showUnlessLocked()
                                }
                            }),
                        )
                    }
                }
            },
        )
    }
    if (renameOpen && editable) RenameDocumentDialog(
        repo = repo, familyId = familyId, doc = doc,
        onDismiss = { renameOpen = false }, onChanged = onChanged,
    )
    if (deleteOpen) {
        FormDialog(
            onDismissRequest = { if (!deleting) deleteOpen = false },
            title = { Text("Delete this document?") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Text(doc.displayName)
                    Text("This permanently removes the file from this family's record. Existing medical records are kept. This cannot be undone.")
                    if (OfflineState.offline) MutedText("Connect to the internet to delete this file.")
                    deleteError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                }
            },
            dismissButton = { TextButton(onClick = { deleteOpen = false }, enabled = !deleting) { Text("Cancel") } },
            confirmButton = {
                TextButton(enabled = editable && !deleting && !OfflineState.offline, onClick = {
                    if (deleting || !editable || OfflineState.offline) return@TextButton
                    deleting = true
                    deleteError = null
                    scope.launch {
                        try {
                            withTimeout(20_000) {
                                documentsOwnedRequest(onReadFailure) {
                                    repo.api.deleteDocument(familyId, doc.id)
                                }
                            }
                            deleteOpen = false
                            deleted = true
                            onDeleted()
                        } catch (error: kotlinx.coroutines.TimeoutCancellationException) {
                            deleteError = "Deletion could not be confirmed. Try again."
                        } catch (error: CancellationException) { throw error
                        } catch (error: Exception) {
                            deleteError = "Couldn't delete this document. Try again."
                        } finally { deleting = false }
                    }
                }) { Text(if (deleting) "Deleting…" else "Delete document", color = MaterialTheme.colorScheme.error) }
            },
        )
    }
    if (shareOpen) {
        ShareLinkDialog(
            repo = repo,
            familyId = familyId,
            key = doc.id,
            titleName = doc.displayName,
            scope = "this one file",
            loadLinks = { repo.api.shareLinks(familyId, doc.id) },
            createLink = { body, stepUp -> repo.api.createShareLink(familyId, doc.id, body, stepUp) },
            onDismiss = { shareOpen = false },
            onReadFailure = onReadFailure,
            sealed = sealedDocumentTarget(repo, familyId, doc.id),
        )
    }
    if (linkOpen) {
        LinkRecordDialog(
            repo = repo,
            familyId = familyId,
            document = doc,
            records = records,
            recordsComplete = recordsComplete,
            onDismiss = { linkOpen = false },
            onChanged = onChanged,
            onReadFailure = onReadFailure,
        )
    }
    if (emailOpen) {
        EmailViewer(
            repo, familyId, doc,
            onDismiss = { emailOpen = false },
            onUnsupported = {
                fallbackWrite.run("Couldn't open this document. Try again.",
                    write = { documentsOwnedRequest(onReadFailure) { openFile() } },
                    onSuccess = { emailOpen = false })
            },
            fallbackError = fallbackWrite.error,
            onReadFailure = onReadFailure,
        )
    }
    if (cdaOpen) {
        CdaViewer(
            repo = repo,
            familyId = familyId,
            doc = doc,
            onDismiss = { cdaOpen = false },
            fallbackError = fallbackWrite.error,
            // Close only after the system viewer/chooser accepts the file.
            onUnsupported = {
                fallbackWrite.run("Couldn't open this document. Try again.",
                    write = { documentsOwnedRequest(onReadFailure) { openFile() } },
                    onSuccess = { cdaOpen = false })
            },
            onReadFailure = onReadFailure,
        )
    }
    if (dicomOpen) {
        DicomViewer(
            repo = repo,
            familyId = familyId,
            doc = doc,
            personName = who,
            onDismiss = { dicomOpen = false },
            fallbackError = fallbackWrite.error,
            // Compressed/unsupported syntax: close the viewer and hand the file to the
            // system download/intent path, with a small note (matches the web fallback).
            onUnsupported = {
                fallbackWrite.run("Couldn't open this document. Try again.",
                    write = { documentsOwnedRequest(onReadFailure) { openFile() } },
                    onSuccess = { dicomOpen = false })
            },
            onReadFailure = onReadFailure,
        )
    }
}

/** Link a document to any of the person's records (conditions, medications, …) and
 *  unlink them. Mirrors the web LinkRecordDialog — only same-person records are shown. */
@Composable
fun LinkRecordDialog(
    repo: DossierMDRepository,
    familyId: String,
    // Exactly one target: a single [document] OR a whole [collection] (twin of the web
    // LinkRecordDialog's document/collection modes). One dialog, never a second copy.
    document: DocumentOut?,
    records: List<RecordOut>,
    onDismiss: () -> Unit,
    // Fired after a link/unlink so the host (e.g. the document detail screen's "Conditions"
    // line) can re-fetch — the modal body updates from local state, but the page behind it
    // reads its own copy of the document. Mirrors the web LinkRecordDialog cache patch.
    onChanged: () -> Unit = {},
    onReadFailure: (Throwable) -> Unit = {},
    collection: CollectionDetailOut? = null,
    // False for a saved copy that may lack some of the records: then nothing is said to be missing.
    recordsComplete: Boolean = true,
) {
    require((document == null) != (collection == null)) { "link exactly one document or collection" }
    val targetId = document?.id ?: collection!!.id
    val targetMember = document?.member_id ?: collection!!.member_id
    val linkWrite = rememberFormWrite(listOf(familyId, targetId))
    // Local view of the linked ids so the list updates instantly on link/unlink.
    var linkedIds by remember(familyId, targetId) {
        mutableStateOf((document?.linked_record_ids ?: collection!!.linked_record_ids).toSet())
    }
    val byId = remember(records) { records.associateBy { it.id } }
    // Only records about the same person as the target can be linked.
    val memberRecords = remember(records, targetMember) { records.filter { it.member_id == targetMember } }
    val available = memberRecords.filter { it.id !in linkedIds }
    suspend fun unlink(id: String) =
        if (document != null) repo.api.unlinkDocument(familyId, targetId, id)
        else repo.api.unlinkCollectionRecord(familyId, targetId, id)
    suspend fun link(id: String) {
        if (document != null) repo.api.linkDocument(familyId, targetId, DocumentLinkCreate(id))
        else repo.api.linkCollectionRecord(familyId, targetId, DocumentLinkCreate(id))
    }

    fun recordLabel(r: RecordOut) =
        "${r.title} · ${r.record_type.replace('_', ' ').replaceFirstChar { it.uppercase() }}"

    FormDialog(
        onDismissRequest = { if (!linkWrite.busy) onDismiss() },
        confirmButton = {},
        dismissButton = { TextButton(enabled = !linkWrite.busy, onClick = onDismiss) { Text("Close") } },
        title = { Text("Linked records") },
        text = {
            androidx.compose.foundation.layout.Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = androidx.compose.foundation.layout.Arrangement.spacedBy(8.dp),
            ) {
                linkWrite.error?.let { WriteError(it) }
                MutedText(
                    "Connect this ${if (collection != null) "study" else "document"} to the records it supports — a condition, medication, " +
                        "procedure, lab result — for a traceable history.",
                )
                if (linkedIds.isEmpty()) {
                    MutedText("Not linked to any record yet.")
                } else {
                    linkedIds.toList().forEach { id ->
                        val r = byId[id]
                        RowItem(
                            title = r?.let { recordLabel(it) } ?: "Record",
                            subtitle = "Tap to unlink",
                            onClick = {
                                linkWrite.run("Could not unlink this record. Try again.",
                                    write = {
                                        documentsOwnedRequest(onReadFailure) { unlink(id) }
                                    },
                                    onSuccess = { linkedIds = linkedIds - id; onChanged() })
                            },
                        )
                    }
                }
                androidx.compose.material3.HorizontalDivider(
                    color = androidx.compose.material3.MaterialTheme.colorScheme.outlineVariant,
                )
                when {
                    available.isNotEmpty() -> {
                        MutedText("Add a record")
                        available.forEach { r ->
                            RowItem(
                                title = recordLabel(r),
                                subtitle = "Tap to link",
                                onClick = {
                                    linkWrite.run("Could not link this record. Try again.",
                                        write = {
                                            documentsOwnedRequest(onReadFailure) { link(r.id) }
                                        },
                                        onSuccess = { linkedIds = linkedIds + r.id; onChanged() })
                                },
                            )
                        }
                    }
                    !recordsComplete -> MutedText(EMERGENCY_INCOMPLETE)
                    memberRecords.isEmpty() ->
                        MutedText("No records for this person yet — add one on their page first.")
                    else -> MutedText("All of this person's records are linked.")
                }
            }
        },
    )
}

/** Mint/copy/revoke time-boxed unauthenticated view links — the Android mirror of the
 *  web ShareLinkDialog (e.g. a link to give a physician). Canonical for BOTH a single
 *  document and a whole scan collection: the caller supplies the load/create lambdas;
 *  revoke is shared (`document-share-links/{id}`). One dialog, never duplicated. */
/** Long-pressable collection row that offers share-link management (used in the
 *  documents list and the person page). Tap opens the collection; long-press shares it. */
@Composable
fun CollectionRow(
    repo: DossierMDRepository,
    familyId: String,
    collection: CollectionOut,
    who: String? = null,
    editable: Boolean = true, // false (viewer) hides the share-link action
    showDivider: Boolean = true,
    selected: Boolean? = null,
    // The collection DTO carries no scan status; a caller that loaded the slices derives it with
    // collectionScanStatus. "pending" tags the row and holds share until the slices are checked.
    scanStatus: String? = null,
    onReadFailure: (Throwable) -> Unit = {},
    onOpen: (String) -> Unit,
) {
    var shareOpen by remember(familyId, collection.id) { mutableStateOf(false) }
    val context = LocalContext.current
    DocumentLibrarySummaryRow(
        title = collection.name,
        subtitle = collectionSubtitle(collection, who),
        kind = collectionKind(collection),
        figure = formatDocumentBytes(collection.size_bytes),
        note = "Series",
        scanLabel = scanStatusLabel(scanStatus),
        selected = selected,
        showDivider = showDivider,
        onClick = { onOpen(collection.id) },
        onLongClick = if (editable) ({
            if (isFileServable(scanStatus)) shareOpen = true
            else Toast.makeText(context, SCAN_PENDING_HINT, Toast.LENGTH_LONG).showUnlessLocked()
        }) else null,
    )
    if (shareOpen) {
        ShareLinkDialog(
            repo = repo,
            familyId = familyId,
            key = collection.id,
            titleName = collection.name,
            scope = "this whole scan",
            loadLinks = { repo.api.collectionShareLinks(familyId, collection.id) },
            createLink = { body, stepUp -> repo.api.createCollectionShareLink(familyId, collection.id, body, stepUp) },
            onDismiss = { shareOpen = false },
            onReadFailure = onReadFailure,
            sealed = sealedCollectionTarget(repo, familyId, collection.id),
        )
    }
}

/** Download the decrypted bytes to the cache and open them with the system viewer.
 *
 *  A whole document, so [boundedDocumentRead]; and copied chunk by chunk with a cancellation check,
 *  because `input.copyTo` blocks until the last byte — on a link trickling bytes, "Opening…" sat
 *  there for as long as the trickle lasted, and no deadline around it could end it. */
suspend fun openDocument(
    context: Context,
    repo: DossierMDRepository,
    familyId: String,
    doc: DocumentOut,
) {
    check(isFileServable(doc.scan_status, doc.file_available)) { "File unavailable" }
    openDownloaded(context, doc.id, doc.filename, doc.content_type) { repo.api.documentContent(familyId, doc.id) }
}

/** The bytes of [doc]: the uploader's local copy while it is pending and held, else the server's. */
internal suspend fun documentBody(repo: DossierMDRepository, familyId: String, doc: DocumentOut): okhttp3.ResponseBody {
    if (doc.scan_status == "pending") {
        PendingUploads.get(doc.id)?.let { (bytes, type) ->
            return bytes.toResponseBody(type.toMediaTypeOrNull())
        }
    }
    return repo.api.documentContent(familyId, doc.id)
}

/** Shared protected transfer for documents and Inbox parts; Save-as remains picker-owned.
 * A null [contentType] uses the validated response MIME type, falling back to binary. Inbox parts
 * use this so the email's MIME declaration cannot override the server's active-content downgrade. */
suspend fun openDownloaded(
    context: Context,
    cacheName: String,
    filename: String,
    contentType: String?,
    fetch: suspend () -> okhttp3.ResponseBody,
) {
    val generation = LocalPhi.generation
    val owner = DownloadOwner(generation)
    val (file, resolvedType) = boundedDocumentRead {
        withContext(Dispatchers.IO) {
            fetch().use { body ->
                val dir = LocalPhi.cacheDir(context, "docs")
                val fileId = runCatching { java.util.UUID.fromString(cacheName).toString() }.getOrElse { java.util.UUID.randomUUID().toString() }
                val out = File.createTempFile("share-", ".partial", dir)
                try {
                    body.byteStream().use { input ->
                        out.outputStream().use { copyDocumentDownload(input, it, owner) { ensureActive(); if (generation != LocalPhi.generation) throw CancellationException("File owner changed") } }
                    }
                    val responseType = body.contentType()?.let { "${it.type}/${it.subtype}" }
                    val safety = classifyStoredFile(filename, contentType ?: responseType, out.inputStream().use(::readFileSignature))
                    val named = File(dir, safeFileName(fileId, safety))
                    ensureActive()
                    if (!LocalPhi.withGeneration(generation) {
                        if (!out.renameTo(named)) error("Could not prepare original")
                    }) throw CancellationException("File owner changed")
                    named to safety.contentType
                } catch (error: Throwable) { out.delete(); throw error }
            }
        }
    }.getOrThrow()
    // The share sheet would open over the lock screen.
    try { HiddenShell.awaitShown(); currentCoroutineContext().ensureActive() } catch (cancelled: CancellationException) { file.delete(); throw cancelled }
    val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)
    val share = Intent(Intent.ACTION_SEND).apply {
        type = resolvedType
        putExtra(Intent.EXTRA_STREAM, uri)
        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
    if (!LocalPhi.withGeneration(generation) { context.startActivity(Intent.createChooser(share, "Save or share original")) }) {
        file.delete(); throw CancellationException("File owner changed")
    }
}

/** Reference hierarchy from truthful metadata; no page count or scanned-origin inference. */
@Composable
private fun DocumentSummaryRow(
    doc: DocumentOut,
    title: String,
    subtitle: String,
    scanLabel: String?,
    selected: Boolean?,
    showDivider: Boolean,
    onClick: () -> Unit,
    onLongClick: (() -> Unit)?,
) {
    val format = fileKindLabel(doc.content_type)
    val figure = if (format == "JPG" || format == "PNG") "1 page" else formatDocumentBytes(doc.size_bytes)
    DocumentLibrarySummaryRow(
        title = title,
        subtitle = subtitle,
        kind = documentKind(doc),
        figure = figure,
        note = format,
        scanLabel = scanLabel,
        selected = selected,
        showDivider = showDivider,
        onClick = onClick,
        onLongClick = onLongClick,
    )
}

@Composable
private fun DocumentLibrarySummaryRow(
    title: String,
    subtitle: String,
    kind: DocumentKind,
    figure: String,
    note: String,
    scanLabel: String? = null,
    selected: Boolean?,
    showDivider: Boolean,
    onClick: () -> Unit,
    onLongClick: (() -> Unit)?,
) {
    val large = StatusTagPlacement.forFontScale(LocalDensity.current.fontScale) == StatusTagPlacement.BelowValue
    val badge: @Composable () -> Unit = {
        StatusTag(kind.label, kind.tone, Modifier.semantics {
            contentDescription = kind.label
        })
    }
    // The canonical scan tag (FileScan.kt copy): Checking / Removed, never shown for a clean file.
    val scanTag: @Composable () -> Unit = {
        scanLabel?.let { label ->
            StatusTag(label, scanTagTone(label), Modifier.semantics {
                contentDescription = label
            })
        }
    }
    val metadata: @Composable () -> Unit = {
        Column(horizontalAlignment = Alignment.End) {
            Text(figure, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            Text(note, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
    Column(
        Modifier
            .fillMaxWidth()
            .let { base ->
                selected?.let { isSelected ->
                    base
                        .clip(CardShape)
                        .background(
                            if (isSelected) MaterialTheme.colorScheme.secondaryContainer
                            else MaterialTheme.colorScheme.surface,
                        )
                        .semantics { this.selected = isSelected }
                } ?: base
            }
            .combinedClickable(onClick = onClick, onLongClick = onLongClick)
            .padding(horizontal = if (selected == null) 0.dp else 10.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        if (large) {
            badge()
            scanTag()
            Text(
                title,
                style = MaterialTheme.typography.bodyLarge,
                fontWeight = FontWeight.SemiBold,
                maxLines = documentFilenameMaxLines(LocalDensity.current.fontScale),
                overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
            )
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.Top,
            ) {
                Text(
                    subtitle,
                    modifier = Modifier.weight(1f),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                    overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                )
                metadata()
            }
        } else {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                badge()
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(
                        title,
                        style = MaterialTheme.typography.bodyLarge,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 2,
                        overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                    )
                    if (subtitle.isNotBlank()) {
                        Text(
                            subtitle,
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            maxLines = 1,
                            overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                        )
                    }
                    if (scanLabel != null) Row { scanTag() }
                }
                metadata()
            }
        }
    }
    if (showDivider) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

@Composable
private fun DocumentLibraryLoadingOverlay(semanticsCurrent: Boolean) {
    // ListReadLoading owns the row shape (leading tile + two-line title + trailing two-line
    // chip) and its own contentDescription; when this isn't the semantics-current half of a
    // crossfade, clearAndSetSemantics {} on the wrapper overrides it with nothing so exactly one
    // side of the transition ever announces "Loading documents" (DocumentsReadStateTest).
    Box(
        Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
            .testTag("documents-loading-overlay")
            .let { if (semanticsCurrent) it else it.clearAndSetSemantics {} }
            .padding(
                start = Space.gutter,
                end = Space.gutter,
                top = Space.headerToFirstCard,
                bottom = Space.headerToFirstCard,
            ),
    ) {
        ListReadLoading(
            label = "Loading documents",
            sections = listOf(ListReadSkeletonSection(rows = 5, leading = true, trailing = true)),
        )
    }
}

/** What happened to a document: its review first, then whether its text was read. It never
 *  claims a lab result is missing (a suggestion count of zero does not prove a report holds
 *  none). The library row and the detail's "Review extracted readings" row use it. Twins: web
 *  components/DocumentExtractionNote.ts ↔ iOS `extractionNote` in `Screens/DocumentRows.swift`,
 *  all on tests/fixtures/document_extraction_note_v1.json. */
fun extractionNote(doc: DocumentOut): String? = when {
    doc.exclude_from_processing -> null
    doc.extraction_reviewed_at != null -> reviewStatusLabel(doc.extraction_reviewed_at, doc.reviewMethod)
    doc.parse_status == "failed" -> if (doc.document_type == "lab_report") LAB_REPORT_UNREADABLE else TEXT_UNREADABLE
    doc.parse_status == "parsed" -> TEXT_READ
    else -> null
}

const val TEXT_READ = "Text read"
const val TEXT_UNREADABLE = "We couldn't read the text"
const val LAB_REPORT_UNREADABLE = "We couldn't read this document. Try reading it again."

/** A distinct icon per document type for detail and legacy list contexts (twin of web `documentTypeIcon`). */
fun documentTypeIcon(type: String): androidx.compose.ui.graphics.vector.ImageVector = when (type) {
    "letter" -> Icons.Outlined.Mail
    "email" -> Icons.Outlined.AlternateEmail
    "lab_report" -> Icons.Outlined.Science
    "imaging" -> Icons.Outlined.Image
    "sleep_study" -> Icons.Outlined.Bedtime
    "discharge_summary" -> Icons.Outlined.Assignment
    "prescription" -> Icons.Outlined.Medication
    "vaccination_record" -> Icons.Outlined.Vaccines
    "insurance" -> Icons.Outlined.Shield
    else -> Icons.Outlined.Description
}

/** Merge before deciding empty state; stable IDs break equal dates, missing dates remain last. */
internal fun documentFeed(collections: List<CollectionOut>, docs: List<DocumentOut>, sortBy: String, sortDir: String): List<DocFeedItem> {
    val entries = collections.map { DocFeedItem.Col(it) } + docs.map { DocFeedItem.Doc(it) }
    fun date(item: DocFeedItem): String? = when (item) {
        is DocFeedItem.Col -> if (sortBy == "uploaded") item.c.created_at else item.c.collection_date
        is DocFeedItem.Doc -> if (sortBy == "uploaded") item.d.created_at else item.d.document_date
    }
    fun id(item: DocFeedItem): String = when (item) { is DocFeedItem.Col -> "col:${item.c.id}"; is DocFeedItem.Doc -> "doc:${item.d.id}" }
    return entries.sortedWith { a, b ->
        val da = date(a).orEmpty(); val db = date(b).orEmpty()
        when {
            da.isBlank() != db.isBlank() -> if (da.isBlank()) 1 else -1
            da != db -> if (sortDir == "oldest") da.compareTo(db) else db.compareTo(da)
            else -> id(a).compareTo(id(b))
        }
    }
}

/** Match canonical row titles while allowing full wrapping at accessibility font sizes. */
internal fun documentFilenameMaxLines(fontScale: Float): Int =
    if (com.dossiermd.ui.design.StatusTagPlacement.forFontScale(fontScale) == com.dossiermd.ui.design.StatusTagPlacement.BelowValue) Int.MAX_VALUE else 2
