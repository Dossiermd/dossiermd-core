package com.dossiermd.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.*
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.TextButton
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

@Composable
fun DocumentShareScreen(
    repo: DossierMDRepository,
    session: Session,
    documentId: String,
    onBack: () -> Unit,
    onReadFailure: (Throwable) -> Unit = {},
) = key(
    repo,
    session.me.id,
    session.activeFamilyId,
    session.selfMemberId,
    session.role,
    canEdit(session),
    documentId,
) {
    val fid = session.activeFamilyId
    val document by featureLoad(session, listOf("documents"), documentId) {
        documentsOwnedRequest(onReadFailure) { repo.api.document(fid, documentId) }
    }
    // Only for the intro's "Filename · Person"; a failed or slow read just falls back to
    // the filename alone rather than blocking the share form on a second read.
    val members by load(fid) {
        documentsOwnedRequest(onReadFailure) { repo.api.members(fid) }
    }
    if (!canEdit(session)) {
        ScreenColumn("Share document", onBack = onBack) { MutedText(VIEW_ONLY_MESSAGE) }
    } else {
        val doc = document?.getOrNull()
        if (doc == null) ScreenColumn("Share document", onBack = onBack) {
            ListState(document, empty = "Document unavailable.") { }
        } else {
            val memberName = members?.getOrNull()?.firstOrNull { it.id == doc.member_id }?.display_name
            val titleName = if (memberName != null) "${doc.displayName} · $memberName" else doc.displayName
            ShareLinkForm(repo, fid, documentId, titleName, "this one file",
                { repo.api.shareLinks(fid, documentId) }, { body, stepUp -> repo.api.createShareLink(fid, documentId, body, stepUp) },
                onBack, false, onReadFailure,
                sealed = sealedDocumentTarget(repo, fid, documentId))
        }
    }
}

@Composable
fun ShareLinkDialog(repo: DossierMDRepository, familyId: String, key: String, titleName: String, scope: String,
    loadLinks: suspend () -> List<ShareLinkOut>, createLink: suspend (ShareLinkCreate, String?) -> ShareLinkOut,
    onDismiss: () -> Unit,
    onReadFailure: (Throwable) -> Unit = {},
    sealed: SealedDocumentTarget? = null,
) = ShareLinkForm(
    repo, familyId, key, titleName, scope, loadLinks, createLink, onDismiss, true, onReadFailure, sealed,
)

@Composable
private fun ShareLinkForm(repo: DossierMDRepository, familyId: String, targetId: String, titleName: String, scope: String,
    loadLinks: suspend () -> List<ShareLinkOut>, createLink: suspend (ShareLinkCreate, String?) -> ShareLinkOut,
    onDismiss: () -> Unit, dialog: Boolean, onReadFailure: (Throwable) -> Unit,
    // ADR-0061: the prepare of this target's device-sealed link, used when this device holds the
    // family's keys. The files are sealed here; the link key lives only in the created URL.
    sealed: SealedDocumentTarget? = null,
) = key(repo, familyId, targetId) {
    val sealsHere = remember(familyId) { OutwardShares.sealsOnDevice(familyId) }
    val sealedTarget = sealed?.takeIf { sealsHere }
    val sealed = sealedTarget != null
    // A collection's files as shown to the person; the link carries exactly these (ADR-0061).
    var shownFiles by remember { mutableStateOf<List<DocumentOut>?>(null) }
    var filesChanged by remember { mutableStateOf(false) }
    var filesFailed by remember { mutableStateOf(false) }
    val readFiles = sealedTarget?.readFiles
    LaunchedEffect(readFiles) {
        if (readFiles != null) {
            shownFiles = runCatching { documentsOwnedRequest(onReadFailure) { readFiles() } }.getOrNull()
            filesFailed = shownFiles == null
        }
    }
    var sealing by remember { mutableStateOf(false) }
    // Set when a sealed link's activate went unanswered: it may be live, so Create stays off until
    // a deliberate refresh of the active links lands (TWIN: the doctor flow's mint latch).
    var unconfirmed by remember { mutableStateOf(false) }
    val context = LocalContext.current
    val coroutineScope = rememberCoroutineScope()
    val sharing = rememberSharingAuth(repo, familyId)
    var refresh by remember { mutableStateOf(0) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var message by remember { mutableStateOf<String?>(null) }
    var recipient by remember { mutableStateOf("") }
    var passwordProtect by remember { mutableStateOf(true) }
    var expiry by remember { mutableStateOf(7) }
    var created by remember { mutableStateOf<ShareLinkOut?>(null) }
    var pending by remember { mutableStateOf<ShareLinkOut?>(null) }
    var showLinks by remember { mutableStateOf(false) }
    // (TWIN: web ShareLinkDialog's useAuthRetry): a busy security-check lane (JSON 503)
    // disables Create until its receipt-anchored deadline; expiry only re-enables it.
    val retries = rememberAuthRetryState(targetId)
    val now = authRetryNow()
    if (!dialog) BackHandler(enabled = !busy, onBack = onDismiss)
    val links by load(refresh to SharingRefresh.version) {
        documentsOwnedRequest(onReadFailure) { loadLinks() }
    }
    fun act(action: String, block: suspend () -> Unit) {
        if (busy || !retries.canRetry(action)) return
        busy = true; error = null
        coroutineScope.launch {
            try {
                documentsOwnedRequest(onReadFailure) { block() }
                retries.clear(action)
                refresh++
            }
            catch (cancelled: CancellationException) { throw cancelled }
            catch (failure: Exception) {
                if (!OfflinePolicy.isSessionRejected(failure)) {
                    // "save", not "update": this one handler also covers Create link and Revoke,
                    // and the fallback is now shown verbatim when the server sends no detail.
                    error = if (retries.record(action, failure)) null
                    else friendlyWriteError(failure, "Couldn't save this link. Try again.")
                    refresh++
                }
            }
            finally { busy = false }
        }
    }
    fun copy(label: String, value: String, sensitive: Boolean = false) {
        copyShareText(context, label, value, sensitive = sensitive)
        message = "$label copied"
    }
    val createLegacy: () -> Unit = { act(CREATE_LINK_ACTION) { created = null; message = null; created = sharing.runSharing { stepUp -> createLink(ShareLinkCreate(expiry, passwordProtect, recipient.trim().ifBlank { null }), stepUp) } } }
    val createSealed: () -> Unit = create@{
        val target = sealedTarget ?: return@create
        val shown = shownFiles
        if (busy || unconfirmed || !retries.canRetry(CREATE_LINK_ACTION)) return@create
        if (target.collectionId != null && shown.isNullOrEmpty()) return@create
        busy = true; sealing = true; error = null; created = null; message = null; filesChanged = false
        var activating = false
        coroutineScope.launch {
            try {
                val link = documentsOwnedRequest(onReadFailure) {
                    // A sealed send runs past the form deadline (every file read, Argon2, upload).
                    sharing.runSharing(com.dossiermd.data.offline.OfflinePolicy.LONG_REQUEST_DEADLINE_MS) { stepUp ->
                        val prepare = suspend { target.prepare(SealedDocumentLinkPrepare(expiry, passwordProtect), stepUp) }
                        val read: suspend (String) -> OutwardShares.SealedFile = { id -> OutwardShares.readDocument(repo.api, familyId, id) }
                        if (target.collectionId != null) OutwardShares.shareCollection(
                            repo.api, familyId, target.collectionId, requireNotNull(shown).map { it.id },
                            prepare, passwordProtect, read, onActivating = { activating = true },
                            shownMemberId = requireNotNull(shown).map { it.member_id }.distinct().singleOrNull(),
                        ) else OutwardShares.shareDocuments(
                            repo.api, familyId, OutwardShares.PreparedExpectation.Document(requireNotNull(target.documentId)),
                            prepare, passwordProtect, read, onActivating = { activating = true },
                        )
                    }
                }
                retries.clear(CREATE_LINK_ACTION)
                created = ShareLinkOut(link.linkId, url = link.url, password = link.password,
                    password_protected = link.password != null, expires_at = link.expiresAt, created_at = link.asOf)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (changed: OutwardShares.CollectionChangedException) {
                // Nothing was prepared: show the new list; a fresh tap confirms it.
                shownFiles = changed.current
                filesChanged = true
            } catch (failure: Exception) {
                if (!OfflinePolicy.isSessionRejected(failure)) {
                    when {
                        retries.record(CREATE_LINK_ACTION, OutwardShares.userFacing(failure)) -> error = null
                        activating && mintOutcomeUnconfirmed(failure) -> unconfirmed = true
                        else -> error = friendlyWriteError(OutwardShares.userFacing(failure), "Couldn't save this link. Try again.")
                    }
                }
            } finally {
                refresh++
                busy = false
                sealing = false
            }
        }
    }
    val create: () -> Unit = if (sealed) createSealed else createLegacy
    val canCreate = !busy && !unconfirmed && retries.canRetry(CREATE_LINK_ACTION, now) &&
        (sealedTarget?.collectionId == null || !shownFiles.isNullOrEmpty())
    val createLabel = retries.label(CREATE_LINK_ACTION, "Create link", now)
    val content: @Composable ColumnScope.() -> Unit = {
        error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
        AuthRetryNotice(retries, CREATE_LINK_ACTION, "", now)
        if (sealing) MutedText(OutwardSharingCopy.PREPARING)
        if (unconfirmed) {
            Text(DoctorSharingCopy.MINT_UNCONFIRMED, color = MaterialTheme.colorScheme.error)
            TextButton(enabled = !busy, onClick = { act("refresh-links") { loadLinks(); unconfirmed = false; showLinks = true } }) {
                Text(DoctorSharingCopy.REFRESH_LINKS)
            }
        }
        message?.let { MutedText(it) }
        if (dialog) SectionCard("What you're sharing") {
            Text(titleName); MutedText("Access to $scope")
            if (sealedTarget?.collectionId != null) SealedCollectionFiles(shownFiles, filesChanged, filesFailed)
        }
        // A device-sealed link is never emailed (ADR-0061): the person copies or shares it.
        if (sealed) Unit
        else if (dialog) {
            SectionCard("Recipient") {
                RecipientEmailField(repo, familyId, recipient, onReadFailure = onReadFailure) { if (!busy) recipient = it }
            }
        } else {
            Text("Send to", style = MaterialTheme.typography.titleMedium)
            RecipientEmailField(repo, familyId, recipient, onReadFailure = onReadFailure) { if (!busy) recipient = it }
            MutedText("They get a view-only link — no account needed.")
        }
        if (dialog) {
            SectionCard("Access") {
                MutedText("Expires after")
                ChipRow(listOf("1" to "1 day", "7" to "7 days", "30" to "30 days"), expiry.toString(), enabled = !busy) { if (!busy) expiry = it.toInt() }
                ToggleRow("Password protection", passwordProtect, enabled = !busy) { passwordProtect = it }
                MutedText("Anyone with the link${if (passwordProtect) " and password" else ""} can open this content until expiry or revocation. Revoking cannot remove copies already downloaded.")
            }
        } else {
            SectionLabel("Link expires")
            SegmentedControl(listOf("1" to "24h", "7" to "7d", "30" to "30d"), expiry.toString(), { if (!busy) expiry = it.toInt() }, enabled = !busy)
            SectionCard("Access") {
                ToggleRow("Password protection", passwordProtect, enabled = !busy) { passwordProtect = it }
                MutedText("Anyone with the link${if (passwordProtect) " and password" else ""} can view this document until expiry or revocation.")
            }
            MutedText("Revoke the link at any time. Revoking cannot remove copies already downloaded.")
        }
        created?.let { link ->
            SectionCard("Link created") {
                MutedText("Copy these details now. They are only returned once; if lost, revoke the link and create another.")
                // Plain text: a long-press copy from selectable text would not be marked sensitive.
                link.url?.let { url -> Text(url); TextButton(onClick = { copyShareLink(context, "Link", url); message = "Link copied" }) { Text("Copy link") } }
                link.password?.let { password -> Text(password); TextButton(onClick = { copy("Password", password, sensitive = true) }) { Text("Copy password") } }
                if (sealed && link.password != null) MutedText(OutwardSharingCopy.PASSWORD_ONCE)
                if (link.emailed && link.password_protected) MutedText(SHARE_PASSWORD_EMAIL_NOTE)
                MutedText(if (link.emailed) "The server emailed the link to your recipient." else "No email delivery is confirmed.")
            }
        }
        TextButton(onClick = { showLinks = !showLinks }) { Text(if (showLinks) "Hide active links" else "Manage active links") }
        if (showLinks) ListState(links, empty = "No active links.") { list ->
            // These are always active links (matching SharingScreen's own fixes):
            // a countdown carries urgency a bare date can't, and the view count is worded the
            // one way used everywhere else.
            // Only the link's creator or an owner/admin may revoke it, so a row the server
            // says this login can't revoke opens nothing (null = an older server: allowed).
            RecordListBody(listOf(RecordSection("Active links", list.map { link ->
                val revocable = link.can_revoke != false
                RecordRow("Created ${fmtDate(link.created_at)}",
                    "${activeExpiryLabel(link.expires_at)} · ${shareViewsLabel(link.access_count)}${if (link.password_protected) " · password protected" else ""}",
                    if (revocable) RowTrail.Chevron else null,
                    if (revocable) ({ if (!busy) pending = link }) else null)
            })))
        }
    }
    if (dialog) FormDialog(onDismissRequest = { if (!busy) onDismiss() }, title = { Text("Share document") },
        text = { Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp), content = content) },
        confirmButton = { TextButton(onClick = create, enabled = canCreate) { Text(createLabel) } },
        dismissButton = { TextButton(onClick = onDismiss, enabled = !busy) { Text("Close") } })
    else ScreenColumn("Share this document", intro = titleName, onBack = { if (!busy) onDismiss() },
        footer = { Button(onClick = create, enabled = canCreate, modifier = Modifier.fillMaxWidth()) { Text(createLabel) } }, content = content)
    pending?.let { link -> FormDialog(onDismissRequest = { if (!busy) pending = null }, title = { Text("Revoke this link?") },
        text = { Column { Text("Future access through this link will stop. Copies already downloaded remain outside this control."); error?.let { Text(it, color = MaterialTheme.colorScheme.error) } } },
        confirmButton = { TextButton(enabled = !busy, onClick = { act("revoke") { revokeLinkRequest { repo.api.revokeShareLink(familyId, link.id) }; if (created?.id == link.id) created = null; pending = null } }) { Text("Revoke") } },
        dismissButton = { TextButton(enabled = !busy, onClick = { pending = null }) { Text("Keep link") } }) }
}

/**
 * What a device-sealed document link shares (ADR-0061): one document, or a collection whose
 * files ([readFiles]) are shown to the person before they share — the server's reservation must
 * match exactly what was shown — and the prepare that reserves them.
 */
class SealedDocumentTarget(
    val documentId: String?,
    val collectionId: String?,
    val readFiles: (suspend () -> List<DocumentOut>)?,
    val prepare: suspend (SealedDocumentLinkPrepare, String?) -> OutwardPrepared,
)

/** One document: exactly that document. */
fun sealedDocumentTarget(repo: DossierMDRepository, familyId: String, documentId: String) = SealedDocumentTarget(
    documentId, null, null,
    { body, stepUp -> repo.api.prepareDocumentLink(familyId, documentId, body, stepUp) },
)

/** A whole scan: the files the dialog shows, read when it opens. */
fun sealedCollectionTarget(repo: DossierMDRepository, familyId: String, collectionId: String) = SealedDocumentTarget(
    null, collectionId,
    { OutwardShares.collectionShareableFiles(repo.api, familyId, collectionId) },
    { body, stepUp -> repo.api.prepareCollectionLink(familyId, collectionId, body, stepUp) },
)

/** Copy for the sealed collection's file list (fixture-pinned in [OutwardSharingCopy]). */
internal const val SEALED_FILES_CHANGED = OutwardSharingCopy.COLLECTION_CHANGED
internal fun sealedFilesHeading(count: Int) = OutwardSharingCopy.filesHeading(count)

@Composable
private fun SealedCollectionFiles(files: List<DocumentOut>?, changed: Boolean, failed: Boolean) {
    if (changed) Text(SEALED_FILES_CHANGED, color = MaterialTheme.colorScheme.error)
    when {
        files == null && failed -> MutedText(OutwardSharingCopy.FILES_LIST_FAILED)
        files == null -> MutedText(OutwardSharingCopy.FILES_CHECKING)
        files.isEmpty() -> MutedText(OutwardSharingCopy.FILES_NONE)
        else -> {
            MutedText(sealedFilesHeading(files.size))
            files.forEach { MutedText(it.displayName) }
        }
    }
}

/** The share-link form's Create action key for its per-action wait. */
internal const val CREATE_LINK_ACTION = "create-link"

/** Shown when the server refuses a revoke but sends no message of its own. */
internal const val LINK_REVOKE_FORBIDDEN_MESSAGE =
    "Only the person who created this link, or a family owner or admin, can revoke it."

/** The server's 403 `link_revoke_forbidden` — this login may not revoke a link someone
 *  else made (for example its list was loaded before a role change). It refuses ONE action: the
 *  session is valid and the library stays readable. Carries no HTTP cause on purpose, so neither
 *  [OfflinePolicy.isApiRejection] (the Documents authorization cut) nor
 *  [OfflinePolicy.isSessionRejected] reads it as access withdrawn; its message is the server's. */
internal class LinkRevokeRefused(message: String) : Exception(message)

/** The refusal in [error] when it is DossierMD's own 403 `link_revoke_forbidden`, else null. */
internal fun linkRevokeRefusal(error: Throwable?): LinkRevokeRefused? {
    if (error !is retrofit2.HttpException || error.code() != 403 || !OfflinePolicy.isApiRejection(error)) return null
    val detail = peekErrorDetail(error)?.takeIf { it.isJsonObject }?.asJsonObject ?: return null
    if (detail.get("code")?.takeIf { it.isJsonPrimitive }?.asString != "link_revoke_forbidden") return null
    val message = detail.get("message")?.takeIf { it.isJsonPrimitive }?.asString?.takeIf { it.isNotBlank() }
    return LinkRevokeRefused(message ?: LINK_REVOKE_FORBIDDEN_MESSAGE)
}

/** Runs a link revoke, turning the server's `link_revoke_forbidden` into [LinkRevokeRefused]. */
internal suspend fun <T> revokeLinkRequest(request: suspend () -> T): T = try {
    request()
} catch (error: retrofit2.HttpException) {
    throw linkRevokeRefusal(error) ?: error
}
