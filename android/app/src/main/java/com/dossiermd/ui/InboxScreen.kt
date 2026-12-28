package com.dossiermd.ui

import com.dossiermd.data.insurancePolicyHistory
import com.dossiermd.data.insuranceClaimHistory
import com.dossiermd.data.medicalExpenseHistory
import android.widget.Toast
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.Email
import androidx.compose.material.icons.outlined.ExpandMore
import androidx.compose.material.icons.outlined.Inbox
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EventCreate
import com.dossiermd.data.InboxAcceptRequest
import com.dossiermd.data.InboxFileNewAppointment
import com.dossiermd.data.InboxFileRequest
import com.dossiermd.data.InboxItemDetailOut
import com.dossiermd.data.InboxItemOut
import com.dossiermd.data.InboxPartOut
import com.dossiermd.data.InboxProposalOut
import com.dossiermd.data.InsuranceClaimOut
import com.dossiermd.data.MedicalExpenseOut
import com.dossiermd.data.RegimenDuplicateReviewDetail
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementOut
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.ReadFactSection
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.map
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.design.zipKnown
import com.dossiermd.ui.theme.Tone
import java.time.LocalTime
import kotlin.coroutines.coroutineContext
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import okhttp3.ResponseBody.Companion.toResponseBody

/** Bumped by the realtime `inbox` event and after every Inbox write, so the list, the item, the
 *  drawer badge and the Documents banner reload. Same pattern as [SupportRefresh]. */
object InboxRefresh {
    var version by mutableStateOf(0)
    fun bump() {
        version++
    }
}

private const val EMPTY_BODY =
    "Forward results, letters or appointment emails to your DossierMD address and they'll appear here."

/** The Inbox: forwarded emails waiting to be filed, grouped Ready / Unknown sender / Couldn't
 *  read / Reading. Twin of the web InboxPage list; copy is the shared Email-in copy table. */
@Composable
fun InboxScreen(
    repo: DossierMDRepository,
    session: Session,
    onOpenItem: (String) -> Unit,
    onOpenHelp: () -> Unit,
) = key(repo, session.me.id, session.activeFamilyId, session.flag("email_in"), session.role) {
    InboxListContent(repo, session, onOpenItem, onOpenHelp)
}

@Composable
private fun InboxListContent(repo: DossierMDRepository, session: Session, onOpenItem: (String) -> Unit, onOpenHelp: () -> Unit) {
    val fid = session.activeFamilyId
    var retry by remember { mutableStateOf(0) }
    val items by featureLoad(session, emptyList(), listOf(fid, retry, InboxRefresh.version)) { repo.api.inbox(fid) }
    val now = System.currentTimeMillis()

    LazyScreenColumn("Inbox") {
        val state = items
        when {
            state == null -> item { ListReadLoading("Loading inbox") }
            state.isFailure -> item { InboxReadError { retry++ } }
            else -> {
                val list = state.getOrThrow()
                if (list.isEmpty()) {
                    item { EmptyState(Icons.Outlined.Inbox, "Nothing to file", EMPTY_BODY) }
                    // Turn email in on (or read the address to forward to) right here, not via
                    // Settings. ↔ web InboxPage / iOS InboxScreen.
                    item { EmailInSettings(repo, session, onOpenHelp) }
                } else {
                    val bySection = list.groupBy { inboxSection(it.status) }
                    SECTION_ORDER.forEach { section ->
                        val rows = bySection[section].orEmpty().sortedByDescending { it.received_at }
                        if (rows.isNotEmpty()) {
                            item(key = "section-$section") {
                                Text(
                                    sectionLabel(section),
                                    style = MaterialTheme.typography.titleSmall,
                                    fontWeight = FontWeight.SemiBold,
                                    modifier = Modifier.semantics { heading() },
                                )
                            }
                            items(rows, key = { it.id }) { row -> InboxRow(row, now) { onOpenItem(row.id) } }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun InboxRow(row: InboxItemOut, nowMs: Long, onClick: () -> Unit) {
    val days = isoToEpochMs(row.expires_at)?.let { deletesInDays(it, nowMs) }
    RowItem(
        title = inboxItemTitle(row.subject, row.from_address),
        subtitle = listOfNotNull(
            row.from_address,
            fmtDateTime(row.received_at).takeIf { it.isNotBlank() },
            if (row.lab_hint_count > 0) labHintLabel(row.lab_hint_count) else null,
            days?.let(::deletesInLabel),
        ).joinToString(" · "),
        leading = {
            Icon(Icons.Outlined.Email, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
        },
        onClick = onClick,
    )
}

/** "14 Oct 2026 10:40" in the account's date/time format. */
private fun proposalWhen(date: String, time: String?): String =
    listOfNotNull(
        fmtDate(date),
        time?.let { t -> runCatching { fmtTime(LocalTime.parse(t)) }.getOrDefault(t) },
    ).joinToString(" ")

/** TWIN: web components/inbox/InboxItemView.tsx ↔ iOS UI/Inbox.swift.
 * Only these API scan refusals establish that filing stopped before any mutation. */
private fun inboxScanRefusalMessage(failure: Throwable): String? {
    val http = failure as? retrofit2.HttpException ?: return null
    if (http.code() != 503 && http.code() != 422) return null
    val body = http.response()?.errorBody() ?: return null
    val type = body.contentType()
    if (type?.type != "application" || !(type.subtype == "json" || type.subtype.endsWith("+json"))) return null
    // Read at most 8 KiB plus one byte without consuming the original body.
    val detail = runCatching {
        body.source().peek().use { peek ->
            val prefix = okio.Buffer()
            while (prefix.size < 8193L) {
                if (peek.read(prefix, 8193L - prefix.size) == -1L) break
            }
            if (prefix.size == 0L || prefix.size > 8192L) null
            else org.json.JSONObject(prefix.readUtf8()).opt("detail") as? String
        }
    }.getOrNull() ?: return null
    if (!((http.code() == 503 && detail == "malware_scanner_unavailable") ||
            (http.code() == 422 && detail.startsWith("malware_detected")))) return null
    // Map only the validated detail; other JSON fields cannot choose the malware copy.
    return friendlyWriteError(retrofit2.HttpException(
        retrofit2.Response.error<Any>(http.code(), detail.toResponseBody()),
    ), detail)
}

private data class AskedMedication(
    val refused: ReviewedMedication, val req: InboxFileRequest, val reviews: Map<Int, RegimenDuplicateReviewDetail>,
)

/** One forwarded email: read it, pick the person, choose attachments and appointments, File.
 *  Held items can be accepted; failed ones retried; anything discarded.
 *  TWIN: web/src/components/inbox/InboxItemView.tsx ↔ ios/DossierMD/Screens/InboxScreen.swift. */
@Composable
fun InboxItemScreen(
    repo: DossierMDRepository,
    session: Session,
    itemId: String,
    onDone: () -> Unit,
) = key(repo, session.me.id, session.activeFamilyId, session.flag("email_in"), session.role, itemId) {
    InboxItemContent(repo, session, itemId, onDone)
}

@Composable
private fun InboxItemContent(repo: DossierMDRepository, session: Session, itemId: String, onDone: () -> Unit) {
    val fid = session.activeFamilyId
    var refresh by remember { mutableStateOf(0) }
    val detailState by featureLoad(session, emptyList(), listOf(fid, itemId, refresh, InboxRefresh.version)) { repo.api.inboxItem(fid, itemId) }
    val failure = detailState?.exceptionOrNull() as? retrofit2.HttpException
    val responseType = failure?.response()?.errorBody()?.contentType()
    val missing = failure?.code() == 404 && responseType?.type == "application" &&
        (responseType.subtype == "json" || responseType.subtype.endsWith("+json"))
    if (missing) {
        // Twin: web InboxItemView retires the form on a trusted API 404. Disposal clears drafts,
        // unmounts dialogs and cancels preview/write scopes; transient failures retain them.
        ScreenColumn(inboxItemTitle(null, null), eyebrow = "Inbox") {
            MutedText("This email is no longer in your Inbox.")
        }
    } else {
        InboxItemForm(repo, session, itemId, detailState, refresh, { refresh++ }, onDone)
    }
}

@Composable
private fun InboxItemForm(
    repo: DossierMDRepository,
    session: Session,
    itemId: String,
    detailState: Result<InboxItemDetailOut>?,
    refresh: Int,
    onRefresh: () -> Unit,
    onDone: () -> Unit,
) {
    val fid = session.activeFamilyId
    val context = LocalContext.current
    val write = rememberFormWrite(itemId)
    val filing = rememberFormWrite(itemId, transfer = true, transferFailureMessage = UNCONFIRMED_WRITE_MESSAGE)
    val owner = rememberFeatureReadOwner(session, emptyList(), itemId)
    var previewPart by remember(itemId) { mutableStateOf<com.dossiermd.data.InboxPartOut?>(null) }
    // Only the part's id is saved when the phone turns; the part comes back with the item.
    var previewPartId by rememberSaveable(itemId) { mutableStateOf<String?>(null) }
    val previewFileId = rememberSaveable(itemId, previewPartId) { java.util.UUID.randomUUID().toString() }
    // Held once found, so a later failed read of the item does not close the attachment.
    LaunchedEffect(previewPartId, detailState) {
        if (previewPart == null) previewPart = detailState?.getOrNull()?.parts?.find { it.part_id == previewPartId }
    }
    previewPart?.let { part ->
        // A placeholder for the shared dialog: no stored document, so no scan verdict either.
        val document = com.dossiermd.data.DocumentOut(id = previewFileId, member_id = "", filename = part.filename, content_type = part.content_type, document_type = "other")
        DocumentOpenDialog(repo, fid, document, { previewPart = null; previewPartId = null }, load = { owner.read { repo.api.inboxPart(fid, itemId, part.part_id) } }, inboundApproved = true)
    }
    val membersState by load(listOf(fid, refresh)) { repo.api.members(fid) }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val members = membersState?.getOrNull().orEmpty()
    val editable = canEdit(session)
    val busy = write.busy || filing.busy
    val error = write.error ?: filing.error
    var settingRead by remember(itemId) { mutableStateOf(0) }
    val usageState by load(listOf(fid, refresh, settingRead)) { repo.api.usage(fid) }
    var confirmDiscard by remember { mutableStateOf(false) }

    // Filing choices, keyed on the item so another item never inherits them.
    var memberId by remember(itemId) { mutableStateOf<String?>(null) }
    var keepEmail by remember(itemId) { mutableStateOf(true) }
    var privateChoice by remember(itemId) { mutableStateOf<Boolean?>(null) }
    var passwords by rememberUntilLock(itemId) { emptyMap<String, String>() }
    var excluded by remember(itemId) { mutableStateOf(emptySet<String>()) }
    var types by remember(itemId) { mutableStateOf(emptyMap<String, String>()) }
    var choices by remember(itemId) { mutableStateOf(emptyMap<String, ProposalChoice>()) }
    var editing by remember { mutableStateOf<InboxProposalOut?>(null) }
    // "Add to your records": the drafts, and the picker or editor open for one.
    // Form state like the choices above, so a trusted 404 or a filed item drops them with the form.
    var records by remember(itemId) { mutableStateOf(emptyList<RecordDraft>()) }
    var recordSheet by remember(itemId) { mutableStateOf<RecordSheet?>(null) }

    val d = detailState?.getOrNull()
    val keepPrivate = d?.is_private == true || (privateChoice ?: (usageState?.getOrNull()?.default_private == true))
    // A private filing adds no appointments and no records, so their editors close the
    // moment it becomes private, whatever made it so: the toggle, the family's default arriving, the
    // item itself. The drafts stay for when private goes off.
    // TWIN: iOS Screens/InboxScreen.swift InboxItemState.closeEditorsIfPrivate.
    LaunchedEffect(keepPrivate) {
        if (keepPrivate) {
            editing = null
            recordSheet = null
        }
    }
    // What the server will take for this item AND what this user has on.
    val recordMenu = recordMenuItems(d?.can_add.orEmpty()) { kind ->
        session.flag(if (kind == RecordKind.MEDICATION) "medications" else "insurance")
    }
    // Default the person to the server's suggestion, else the caller's own person.
    LaunchedEffect(d?.id, d?.status, d?.suggested_member_id, members) {
        if (d != null && d.status == "ready" && memberId == null) {
            memberId = members.firstOrNull { it.id == d.suggested_member_id }?.id
                ?: members.firstOrNull { it.user_id == session.me.id }?.id
        }
    }
    // Still being read: re-check gently until the realtime `inbox` event (or this) reloads it.
    LaunchedEffect(d?.status, refresh) {
        if (d != null && inboxSection(d.status) == "processing") {
            delay(5_000)
            onRefresh()
        }
    }

    fun act(block: suspend () -> Unit, onSuccess: () -> Unit = {}, state: FormWriteState = write) {
        if (write.busy || filing.busy) return
        write.clear()
        filing.clear()
        state.run("Couldn't save — please try again.", write = {
            try {
                block()
                coroutineContext.ensureActive()
            } catch (failure: Exception) {
                if (failure is CancellationException) throw failure
                // The setting may have been turned on meanwhile: show it, so the next try can go through.
                if ((failure as? retrofit2.HttpException)?.code() in setOf(409, 422)) settingRead++
                val message = inboxScanRefusalMessage(failure)
                    ?: if (outcomeUnknown(failure)) UNCONFIRMED_WRITE_MESSAGE
                    else friendlyWriteError(failure, "Couldn't save — please try again.")
                throw IllegalStateException(if (message == "password_incorrect") "Incorrect password — please try again." else message)
            }
        }, onSuccess = onSuccess)
    }

    // The medication a refused filing asks about, with the filing as it was sent and the reviews
    // answered so far. TWIN: web InboxItemView ↔ iOS InboxItemState.
    var asked by remember(itemId) { mutableStateOf<AskedMedication?>(null) }
    fun file(req: InboxFileRequest, reviews: Map<Int, RegimenDuplicateReviewDetail>) {
        var refused: ReviewedMedication? = null
        act(block = {
            try {
                sendFiling(req, reviews) { repo.api.fileInboxItem(fid, itemId, it) }
            } catch (failure: retrofit2.HttpException) {
                refused = reviewedMedication(failure, req.member_id) ?: throw failure
            }
        }, state = filing, onSuccess = {
            val review = refused
            if (review != null) asked = AskedMedication(review, req, reviews)
            else {
                val name = members.firstOrNull { it.id == req.member_id }?.display_name.orEmpty()
                Toast.makeText(context, "Filed to $name", Toast.LENGTH_SHORT).showUnlessLocked()
                InboxRefresh.bump()
                DocumentsRefresh.bump()
                // An open Medications screen reloads (web invalidates ["supplements"]). Insurance
                // has no refresh signal on Android yet; it reads on open.
                if (req.medications.isNotEmpty()) SupplementsRefresh.bump()
                onDone()
            }
        })
    }
    asked?.let { (refused, req, reviews) ->
        // No link to the existing entry: following it would lose what was typed here.
        RegimenDuplicateReview(
            review = refused.review,
            person = members.firstOrNull { it.id == refused.review.member_id }?.display_name,
            restart = req.medications.getOrNull(refused.position)?.supplement_id != null,
            onConfirm = { asked = null; file(req, reviews + (refused.position to refused.review)) },
            onBack = { asked = null },
        )
    }

    ScreenColumn(inboxItemTitle(d?.subject, d?.from_address), eyebrow = "Inbox") {
        when {
            detailState == null -> CircularProgressIndicator(Modifier.size(20.dp))
            d == null -> InboxReadError(onRefresh)
            else -> {
                val expires = isoToEpochMs(d.expires_at)?.let { deletesInLabel(deletesInDays(it, System.currentTimeMillis())) }
                MutedText(
                    listOfNotNull(
                        d.original_from ?: d.from_address,
                        fmtDateTime(d.sent_at ?: d.received_at).takeIf { it.isNotBlank() },
                        expires,
                    ).joinToString(" · "),
                )
                (if (d.status == "held") trustNote(d.sender_trust, d.from_address) else null)?.let { note ->
                    Text(
                        note,
                        style = MaterialTheme.typography.bodyMedium,
                        color = if (d.sender_trust == "unverified") {
                            MaterialTheme.colorScheme.error
                        } else {
                            MaterialTheme.colorScheme.onSurfaceVariant
                        },
                    )
                }
                when (inboxSection(d.status)) {
                    "paused" -> MutedText(EMAIL_IN_PROCESSING_PAUSED_NOTE)
                    "processing" -> {
                        MutedText("Reading this email…")
                        CircularProgressIndicator(Modifier.size(20.dp))
                    }
                    "failed" -> {
                        MutedText("We couldn't read this email.")
                        if (editable) {
                            Button(
                                enabled = !busy,
                                onClick = {
                                    act(block = {
                                        repo.api.retryInboxItem(fid, itemId)
                                    }, onSuccess = {
                                        onRefresh()
                                        InboxRefresh.bump()
                                    })
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text("Try again") }
                        }
                    }
                    "held" -> {
                        if (d.parts.isNotEmpty()) {
                            SectionCard("Attachments") {
                                d.parts.forEach { MutedText("${it.filename} · ${formatBytes(it.size)}") }
                            }
                        }
                        if (editable) {
                            Button(
                                enabled = !busy,
                                onClick = {
                                    act(block = {
                                        repo.api.acceptInboxItem(fid, itemId, InboxAcceptRequest(always_trust = false))
                                    }, onSuccess = {
                                        onRefresh()
                                        InboxRefresh.bump()
                                    })
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text("Accept") }
                            OutlinedButton(
                                enabled = !busy,
                                onClick = {
                                    act(block = {
                                        repo.api.acceptInboxItem(fid, itemId, InboxAcceptRequest(always_trust = true))
                                    }, onSuccess = {
                                        onRefresh()
                                        InboxRefresh.bump()
                                    })
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text("Always accept from this sender") }
                        }
                    }
                    else -> when {
                        membersState == null || usageState == null -> CircularProgressIndicator(Modifier.size(20.dp))
                        membersState?.isFailure == true || usageState?.isFailure == true -> InboxReadError { onRefresh() }
                        else -> ReadyItem(
                            d = d,
                            editable = editable,
                            members = members.map { it.id to it.display_name },
                            memberId = memberId,
                            onMember = { memberId = it },
                            keepEmail = keepEmail,
                            onKeepEmail = { keepEmail = it },
                            keepPrivate = keepPrivate,
                            onKeepPrivate = { privateChoice = it },
                            passwords = passwords,
                            onPassword = { id, value -> passwords = passwords + (id to value) },
                            accountTz = displayZone().id,
                            excluded = excluded,
                            onInclude = { partId, include ->
                                excluded = if (include) excluded - partId else excluded + partId
                            },
                            types = types,
                            onType = { partId, type -> types = types + (partId to type) },
                            choices = choices,
                            onChoose = { p, action ->
                                choices = choices + (p.proposal_id to withAction(p, choices[p.proposal_id], action))
                            },
                            onEdit = { editing = it },
                            recordMenu = recordMenu,
                            records = records,
                            // The item is on screen, so its detail is known: a new expense's day is
                            // taken from it now, never when its editor first opens.
                            onAddRecord = { recordSheet = openRecordSheet(it, inboxEmailDate(d.sent_at, d.received_at)) },
                            onEditRecord = { recordSheet = reopenRecordSheet(it) },
                            onRemoveRecord = { draft -> records = records.filterNot { it.key == draft.key } },
                            onLinkFile = { draft, choice ->
                                records = records.map { if (it.key == draft.key) it.withFile(choice) else it }
                            },
                            onOpenPart = { part -> previewPart = part; previewPartId = part.part_id },
                            busy = busy,
                            onFile = {
                                val req = buildFileRequest(
                                    memberId = memberId.orEmpty(),
                                    keepEmail = keepEmail,
                                    keepPrivate = keepPrivate,
                                    parts = filingParts(d),
                                    excluded = excluded,
                                    types = types,
                                    proposals = d.proposals,
                                    choices = choices,
                                    passwords = passwords,
                                    records = records,
                                    // An "off" nobody chose is left out: the server applies the
                                    // setting as it is when the email is filed.
                                ).copy(`private` = if (keepPrivate) true else privateChoice)
                                file(req, emptyMap())
                            },
                        )
                    }
                }
                if (canDiscardInboxItem(d.status, editable)) {
                    OutlinedButton(
                        enabled = !busy,
                        onClick = { confirmDiscard = true },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("Discard") }
                }
                error?.let {
                    Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                }
            }
        }
    }

    editing?.let { p ->
        val current = choices[p.proposal_id] ?: defaultProposalChoice(p)
        AddEventDialog(
            // Empty list hides the person chips: the event goes to the "File to" person.
            members = emptyList(),
            defaultMemberId = memberId,
            onDismiss = { editing = null },
            onSave = { body ->
                choices = choices + (p.proposal_id to applyEventEdit(current, body))
                editing = null
            },
            draft = draftFor(p, memberId.orEmpty(), current),
            draftTimeZoneNote = proposalZoneNote(p.tz, displayZone().id),
        )
    }

    // Like the proposal editor: closed once the filing is private (above), kept open through a
    // transient refresh failure.
    recordSheet?.let { sheet ->
        RecordSheetHost(
            repo = repo,
            fid = fid,
            sheet = sheet,
            memberId = memberId.orEmpty(),
            personName = members.firstOrNull { it.id == memberId }?.display_name.orEmpty(),
            onSheet = { recordSheet = it },
            onSave = { draft ->
                records = if (records.any { it.key == draft.key }) {
                    records.map { if (it.key == draft.key) draft else it }
                } else {
                    records + draft
                }
                recordSheet = null
            },
        )
    }

    if (confirmDiscard) {
        ConfirmDialog(
            title = "Discard this email?",
            body = "It will be deleted from DossierMD. The original stays in your mailbox.",
            confirmLabel = "Discard",
            destructive = true,
            busy = busy,
            error = error,
            onDismiss = { confirmDiscard = false },
            onConfirm = {
                if (!canDiscardInboxItem(detailState?.getOrNull()?.status, editable)) return@ConfirmDialog
                act(block = { repo.api.discardInboxItem(fid, itemId) }, onSuccess = {
                    confirmDiscard = false
                    InboxRefresh.bump()
                    onDone()
                })
            },
        )
    }
}

/** Private calendars are opaque fileable documents. Keep their original kind for rendering;
 * adapt only the input to the attachment-only request builder. */
private fun filingParts(d: InboxItemDetailOut): List<InboxPartOut> = d.parts.map {
    if (d.is_private && it.kind == "ics") it.copy(kind = "attachment") else it
}

@Composable
private fun InboxReadError(onRetry: () -> Unit) {
    Column {
        MutedText("Couldn't load — pull again later.")
        TextButton(onClick = onRetry) { Text("Try again") }
    }
}

@Composable
private fun ReadyItem(
    d: InboxItemDetailOut,
    editable: Boolean,
    members: List<Pair<String, String>>,
    memberId: String?,
    onMember: (String) -> Unit,
    keepEmail: Boolean,
    onKeepEmail: (Boolean) -> Unit,
    keepPrivate: Boolean,
    onKeepPrivate: (Boolean) -> Unit,
    passwords: Map<String, String>,
    onPassword: (String, String) -> Unit,
    accountTz: String?,
    excluded: Set<String>,
    onInclude: (String, Boolean) -> Unit,
    types: Map<String, String>,
    onType: (String, String) -> Unit,
    choices: Map<String, ProposalChoice>,
    onChoose: (InboxProposalOut, String) -> Unit,
    onEdit: (InboxProposalOut) -> Unit,
    recordMenu: List<RecordMenuItem>,
    records: List<RecordDraft>,
    onAddRecord: (RecordMenuItem) -> Unit,
    onEditRecord: (RecordDraft) -> Unit,
    onRemoveRecord: (RecordDraft) -> Unit,
    onLinkFile: (RecordDraft, String) -> Unit,
    onOpenPart: (InboxPartOut) -> Unit,
    busy: Boolean,
    onFile: () -> Unit,
) {
    if (d.body_text.isNotBlank()) {
        SectionCard { Text(d.body_text, style = MaterialTheme.typography.bodyMedium) }
    }
    if (editable) {
        SectionCard {
            MutedText("File to")
            ChipRow(members, memberId.orEmpty(), enabled = !busy, onSelect = onMember)
            // The reason shows only while the suggested person is the one selected (canonical rule).
            d.suggestion_reason?.takeIf { memberId == d.suggested_member_id }?.let { MutedText(it) }
            ToggleRow("Keep the email itself", keepEmail, enabled = !busy, onChange = onKeepEmail)
            ToggleRow("Keep private", keepPrivate, enabled = !busy && !d.is_private, onChange = onKeepPrivate)
        }
    }
    val fileable = d.parts.filter { !it.infected && (it.kind == "attachment" || (d.is_private && it.kind == "ics")) }
    if (fileable.isNotEmpty()) {
        SectionCard("Attachments") {
            fileable.forEach { part ->
                AttachmentRow(
                    part = part,
                    included = part.part_id !in excluded,
                    type = types[part.part_id] ?: part.suggested_type ?: "letter",
                    editable = editable,
                    busy = busy,
                    password = passwords[part.part_id].orEmpty(),
                    onPassword = { onPassword(part.part_id, it) },
                    onInclude = { onInclude(part.part_id, it) },
                    onType = { onType(part.part_id, it) },
                    onOpen = if (part.kind == "attachment") ({ onOpenPart(part) }) else null,
                )
            }
        }
    }
    val leftOut = d.parts.filter { it.kind == "dropped" || (it.kind == "attachment" && it.infected) }
    if (leftOut.isNotEmpty()) {
        SectionCard("Left out") {
            leftOut.forEach { part ->
                val reason = part.drop_reason ?: if (part.infected) "infected" else null
                MutedText(listOfNotNull(part.filename, reason?.let(::dropReasonLabel)).joinToString(" · "))
            }
        }
    }
    if (d.proposals.isNotEmpty()) {
        SectionCard("Appointments") {
            if (keepPrivate) MutedText(PRIVATE_PROPOSALS_NOTE)
            d.proposals.forEach { p ->
                val savedChoice = choices[p.proposal_id] ?: defaultProposalChoice(p)
                val choice = if (keepPrivate) savedChoice.copy(action = "skip", eventId = null) else savedChoice
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text(proposalKindLabel(p.kind), style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                    MutedText(
                        listOfNotNull(
                            (choice.title ?: p.title)?.takeIf { it.isNotBlank() },
                            proposalWhen(choice.date ?: p.date, if (choice.date != null) choice.time else p.time),
                            proposalZoneNote(p.tz, accountTz).takeIf { (if (choice.date != null) choice.time else p.time) != null },
                            p.clinician,
                            if (choice.date != null) choice.location else p.location,
                        ).joinToString(" · "),
                    )
                    if (editable) {
                        val matched = p.match_event_id != null
                        ChipRow(
                            proposalActions(p.kind, matched).map { it to proposalActionLabel(it, p.kind, matched) },
                            choice.action,
                            enabled = !busy && !keepPrivate,
                        ) { onChoose(p, it) }
                        if (choice.action == "add" || choice.action == "update") {
                            TextButton(enabled = !busy, onClick = { onEdit(p) }) { Text("Edit") }
                        }
                    }
                }
            }
        }
    }
    // Shown while it has something to offer or drafts to show — a draft never goes unseen.
    if (editable && (recordMenu.isNotEmpty() || records.isNotEmpty())) {
        RecordsSection(
            menu = recordMenu,
            records = records,
            attachments = fileableParts(filingParts(d)).filter { it.part_id !in excluded },
            keepEmail = keepEmail,
            keepPrivate = keepPrivate,
            enabled = !busy,
            memberId = memberId.orEmpty(),
            onAdd = onAddRecord,
            onEdit = onEditRecord,
            onRemove = onRemoveRecord,
            onLinkFile = onLinkFile,
        )
    }
    if (editable) {
        val req = buildFileRequest(
            memberId = memberId.orEmpty(),
            keepEmail = keepEmail,
            keepPrivate = keepPrivate,
            parts = filingParts(d),
            excluded = excluded,
            types = types,
            proposals = d.proposals,
            choices = choices,
            passwords = passwords,
            records = records,
        )
        // An update whose record is no longer the "File to" person's, or that would
        // change nothing, refuses the whole filing, so File waits until every draft can be filed. A
        // private filing sends no records.
        val included = req.parts.filter { it.include }.map { it.part_id }
        val recordsFit = keepPrivate ||
            records.all { draftCanBeFiled(it, memberId.orEmpty(), linkedFileFor(it, keepEmail, included)) }
        Button(
            enabled = !busy && !memberId.isNullOrBlank() && canFile(req) && recordsFit,
            onClick = onFile,
            modifier = Modifier.fillMaxWidth(),
        ) { Text("File") }
    }
}

@Composable
private fun AttachmentRow(
    part: InboxPartOut,
    included: Boolean,
    type: String,
    editable: Boolean,
    onInclude: (Boolean) -> Unit,
    onType: (String) -> Unit,
    password: String,
    onPassword: (String) -> Unit,
    busy: Boolean,
    onOpen: (() -> Unit)?,
) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            if (editable) {
                Checkbox(
                    checked = included,
                    enabled = !busy,
                    onCheckedChange = onInclude,
                    modifier = Modifier.semantics { contentDescription = "Include ${part.filename}" },
                )
            }
            Box(Modifier.weight(1f)) {
                RowItem(
                    title = part.filename,
                    subtitle = listOfNotNull(
                        formatBytes(part.size),
                        if (part.lab_hint > 0) labHintLabel(part.lab_hint) else null,
                    ).joinToString(" · "),
                    onClick = if (busy) null else onOpen,
                    trailing = if (part.password_needed) {
                        { Pill("Password needed", Tone.OCHRE) }
                    } else {
                        null
                    },
                )
            }
        }
        if (editable && included) {
            ChipRow(DOCUMENT_TYPE_FILTERS, type, enabled = !busy, onSelect = onType)
            if (part.password_needed) {
                MutedText("This file is password-protected. The password is used once and isn't saved.")
                OutlinedTextField(
                    value = password,
                    enabled = !busy,
                    onValueChange = onPassword,
                    label = { Text("Password") },
                    placeholder = { Text("Not needed") },
                    supportingText = { Text("Only if the file itself is protected.") },
                    singleLine = true,
                    visualTransformation = PasswordVisualTransformation(),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}

// --- "Add to your records". TWIN: web components/inbox/RecordDrafts.tsx ↔ iOS
// Screens/InboxScreen.swift; the copy and the menu/linking rules are the ui/Inbox.kt twins. -----------

/** What "Add to your records" has open: an update's "Which …?" picker, or a record's canonical
 *  editor in draft mode — new, or reopening the card [draft] it then saves over. */
private sealed interface RecordSheet {
    data class Pick(val kind: RecordKind) : RecordSheet
    data class Appointment(val draft: RecordDraft.NewAppointment? = null) : RecordSheet
    data class NewClaim(val draft: RecordDraft.NewClaim? = null) : RecordSheet
    data class ClaimUpdate(val target: InsuranceClaimOut, val draft: RecordDraft.ClaimUpdate? = null) : RecordSheet
    /** [defaultDate]: the day a new expense opens on, taken when it is chosen. */
    data class NewExpense(val defaultDate: String, val draft: RecordDraft.NewExpense? = null) : RecordSheet
    data class ExpenseUpdate(val target: MedicalExpenseOut, val draft: RecordDraft.ExpenseUpdate? = null) : RecordSheet
    data class NewMedication(val draft: RecordDraft.NewMedication? = null) : RecordSheet
    data class MedicationChange(val target: SupplementOut, val draft: RecordDraft.MedicationChange? = null) : RecordSheet
}

/** A menu item's first step: an update picks its record first; anything new opens its editor. A
 *  new expense is dated here, on the email's day ([emailDate]) else today — when it is chosen,
 *  while the item is on screen — never when its editor first opens, by which time a failed re-read
 *  can have taken the detail away. TWIN: iOS Screens/InboxScreen.swift
 *  `RecordSheet.opening`. */
private fun openRecordSheet(item: RecordMenuItem, emailDate: String?): RecordSheet =
    if (item.op == RecordOp.UPDATE) {
        RecordSheet.Pick(item.kind)
    } else {
        when (item.kind) {
            RecordKind.APPOINTMENT -> RecordSheet.Appointment()
            RecordKind.CLAIM -> RecordSheet.NewClaim()
            RecordKind.EXPENSE -> RecordSheet.NewExpense(emailDate ?: today())
            RecordKind.MEDICATION -> RecordSheet.NewMedication()
        }
    }

/** A card's Edit: its editor again, on what was saved. */
private fun reopenRecordSheet(d: RecordDraft): RecordSheet = when (d) {
    is RecordDraft.NewAppointment -> RecordSheet.Appointment(d)
    is RecordDraft.NewClaim -> RecordSheet.NewClaim(d)
    is RecordDraft.ClaimUpdate -> RecordSheet.ClaimUpdate(d.target, d)
    is RecordDraft.NewExpense -> RecordSheet.NewExpense(d.body.expense_date, d)
    is RecordDraft.ExpenseUpdate -> RecordSheet.ExpenseUpdate(d.target, d)
    is RecordDraft.NewMedication -> RecordSheet.NewMedication(d)
    is RecordDraft.MedicationChange -> RecordSheet.MedicationChange(d.target, d)
}

/** The card a save replaces, else a new one. */
private fun draftKey(saved: RecordDraft?): String = saved?.key ?: java.util.UUID.randomUUID().toString()

/** The section: the drafts as cards, then the Add menu. While the filing is private it says that
 *  nothing here is filed and holds still; the drafts wait for private to go off. */
@Composable
private fun RecordsSection(
    menu: List<RecordMenuItem>,
    records: List<RecordDraft>,
    attachments: List<InboxPartOut>,
    keepEmail: Boolean,
    keepPrivate: Boolean,
    enabled: Boolean,
    memberId: String,
    onAdd: (RecordMenuItem) -> Unit,
    onEdit: (RecordDraft) -> Unit,
    onRemove: (RecordDraft) -> Unit,
    onLinkFile: (RecordDraft, String) -> Unit,
) {
    val active = enabled && !keepPrivate
    SectionCard(RECORDS_HEADING) {
        MutedText(RECORDS_HINT)
        if (keepPrivate) MutedText(PRIVATE_RECORDS_NOTE)
        val attachmentIds = attachments.map { it.part_id }
        records.forEach { draft ->
            key(draft.key) {
                RecordDraftCard(
                    draft = draft,
                    fits = draftFits(draft, memberId),
                    changesNothing = draftChangesNothing(draft, linkedFileFor(draft, keepEmail, attachmentIds)),
                    attachments = attachments,
                    keepEmail = keepEmail,
                    enabled = active,
                    onEdit = onEdit,
                    onRemove = onRemove,
                    onLinkFile = onLinkFile,
                )
            }
        }
        if (menu.isNotEmpty()) {
            // Every record is the filing person's, so the menu waits for one to be chosen.
            val canOpen = active && memberId.isNotBlank()
            var open by remember { mutableStateOf(false) }
            Box {
                OutlinedButton(
                    onClick = { open = true },
                    enabled = canOpen,
                    modifier = Modifier.semantics { contentDescription = RECORDS_HEADING },
                ) {
                    Icon(Icons.Outlined.Add, contentDescription = null, modifier = Modifier.size(ButtonDefaults.IconSize))
                    Spacer(Modifier.width(ButtonDefaults.IconSpacing))
                    Text(RECORDS_ADD)
                }
                DropdownMenu(expanded = open && canOpen, onDismissRequest = { open = false }) {
                    menu.forEach { item ->
                        DropdownMenuItem(text = { Text(item.label) }, onClick = { open = false; onAdd(item) })
                    }
                }
            }
        }
    }
}

/** One draft, in the proposal card's idiom: what it is, what it says, Edit and Remove, and for a
 *  claim or an expense the file it links. An update whose record no longer [fits] the "File
 *  to" person says so, and so does one that [changesNothing] — the server would refuse the
 *  whole filing for either; nothing is dropped: the user edits or removes the card, or switches back. */
@Composable
private fun RecordDraftCard(
    draft: RecordDraft,
    fits: Boolean,
    changesNothing: Boolean,
    attachments: List<InboxPartOut>,
    keepEmail: Boolean,
    enabled: Boolean,
    onEdit: (RecordDraft) -> Unit,
    onRemove: (RecordDraft) -> Unit,
    onLinkFile: (RecordDraft, String) -> Unit,
) {
    val title = recordDraftTitle(draft.kind, draft.op)
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
                recordDraftSummary(draft).takeIf { it.isNotBlank() }?.let { MutedText(it) }
                if (!fits) WriteError(RECORD_OTHER_PERSON)
                if (changesNothing) WriteError(NOTHING_TO_CHANGE)
            }
            IconButton(enabled = enabled, onClick = { onEdit(draft) }) {
                Icon(Icons.Outlined.Edit, contentDescription = draftEditLabel(title))
            }
            IconButton(enabled = enabled, onClick = { onRemove(draft) }) {
                Icon(Icons.Outlined.Close, contentDescription = draftRemoveLabel(title))
            }
        }
        if (draft.kind == RecordKind.CLAIM || draft.kind == RecordKind.EXPENSE) {
            // On an update, no new file keeps the record's current link — and says so.
            val none = noFileLabel(draft.op == RecordOp.UPDATE, draft.hasCurrentFile)
            LinkedFilePicker(draft.file, attachments, keepEmail, none, enabled) { onLinkFile(draft, it) }
        }
    }
}

/** A claim's or expense's linked file: "This email" while it is kept, each attachment being filed,
 *  or [noneLabel] (`noFileLabel`). It shows the file that will actually be linked, so a choice no
 *  longer being filed reads as the default it falls back to ([effectiveLinkedFile]). */
@Composable
private fun LinkedFilePicker(
    choice: String?,
    attachments: List<InboxPartOut>,
    keepEmail: Boolean,
    noneLabel: String,
    enabled: Boolean,
    onPick: (String) -> Unit,
) {
    val options = buildList {
        if (keepEmail) add("email" to EMAIL_FILE_LABEL)
        attachments.forEach { add(it.part_id to it.filename) }
        add(NO_FILE to noneLabel)
    }
    val linked = effectiveLinkedFile(choice, keepEmail, attachments.map { it.part_id }) ?: NO_FILE
    val shown = options.firstOrNull { it.first == linked }?.second ?: noneLabel
    var open by remember { mutableStateOf(false) }
    Box {
        OutlinedButton(onClick = { open = true }, enabled = enabled) {
            Text(
                "$LINKED_FILE_LABEL: $shown",
                modifier = Modifier.weight(1f, fill = false),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            Icon(Icons.Outlined.ExpandMore, contentDescription = null, modifier = Modifier.size(ButtonDefaults.IconSize))
        }
        DropdownMenu(expanded = open && enabled, onDismissRequest = { open = false }) {
            options.forEach { (value, label) ->
                DropdownMenuItem(
                    text = { Text(label) },
                    onClick = { open = false; onPick(value) },
                    trailingIcon = if (value == linked) {
                        { Icon(Icons.Outlined.Check, contentDescription = "Selected") }
                    } else {
                        null
                    },
                )
            }
        }
    }
}

/**
 * What [sheet] opens. The lists a picker shows or an editor offers — the policies a claim or an
 * expense can name, the claims an expense can belong to — are read here, only while something that
 * needs them is open (ruling 4: never with the filing form, which they can therefore never block),
 * and they carry over when a picker hands its record to the editor.
 */
@Composable
private fun RecordSheetHost(
    repo: DossierMDRepository,
    fid: String,
    sheet: RecordSheet,
    memberId: String,
    personName: String,
    onSheet: (RecordSheet?) -> Unit,
    onSave: (RecordDraft) -> Unit,
) {
    val close = { onSheet(null) }
    var retry by remember { mutableIntStateOf(0) }
    val again: () -> Unit = { retry++ }
    val picking = (sheet as? RecordSheet.Pick)?.kind
    val insurancePick = picking == RecordKind.CLAIM || picking == RecordKind.EXPENSE
    val claimEditor = sheet is RecordSheet.NewClaim || sheet is RecordSheet.ClaimUpdate
    val expenseEditor = sheet is RecordSheet.NewExpense || sheet is RecordSheet.ExpenseUpdate
    // A list nothing open needs is never read; it stays Pending, and nothing below shows it.
    // Pickers list the newest-first collected window (up to 20 pages / 10,000 rows).
    val policies = if (insurancePick || claimEditor || expenseEditor) {
        load(listOf(fid, retry)) { repo.api.insurancePolicyHistory(fid).items }.value.readFact()
    } else {
        ReadFact.Pending
    }
    val claims = if (insurancePick || expenseEditor) {
        load(listOf(fid, retry)) { repo.api.insuranceClaimHistory(fid).items }.value.readFact()
    } else {
        ReadFact.Pending
    }
    val expenses = if (picking == RecordKind.EXPENSE) {
        load(listOf(fid, retry)) { repo.api.medicalExpenseHistory(fid).items }.value.readFact()
    } else {
        ReadFact.Pending
    }
    // The person's active medications (the endpoint's default leaves stopped ones out).
    val medications = if (picking == RecordKind.MEDICATION) {
        load(listOf(fid, memberId, retry)) { repo.api.supplements(fid, memberId = memberId, kind = "medication") }.value.readFact()
    } else {
        ReadFact.Pending
    }
    // What may change from this email: a claim or an expense of this person's or the whole
    // family's, a medication of this person's — the rule an update card is checked against later.
    val fits = { kind: RecordKind, owner: String? -> updateTargetFits(kind, owner, memberId) }

    when (sheet) {
        is RecordSheet.Pick -> when (sheet.kind) {
            RecordKind.CLAIM -> RecordPicker(
                sheet.kind, personName, claims, { fits(sheet.kind, it.member_id) }, ::claimPickRow, again, close,
            ) { onSheet(RecordSheet.ClaimUpdate(it)) }
            RecordKind.EXPENSE -> RecordPicker(
                sheet.kind, personName, expenses, { fits(sheet.kind, it.member_id) }, ::expensePickRow, again, close,
            ) { onSheet(RecordSheet.ExpenseUpdate(it)) }
            // Only the person's medications that aren't private: a filing's Keep private decides for
            // everything in it, so a private one is changed from Medications, and the picker says so.
            RecordKind.MEDICATION -> RecordPicker(
                sheet.kind, personName, medications.map { pickableMedications(it, memberId) }, { true },
                ::medicationPickRow, again, close,
                note = PRIVATE_MEDICATIONS_NOTE.takeIf {
                    medications is ReadFact.Known && privateMedicationsLeftOut(medications.value, memberId)
                },
            ) { onSheet(RecordSheet.MedicationChange(it)) }
            RecordKind.APPOINTMENT -> Unit // only ever new: there is nothing to pick
        }
        is RecordSheet.Appointment -> {
            val saved = sheet.draft?.body
            AddEventDialog(
                // No person chips: the event is the "File to" person's.
                members = emptyList(),
                defaultMemberId = memberId,
                onDismiss = close,
                onSave = { body ->
                    onSave(RecordDraft.NewAppointment(
                        draftKey(sheet.draft),
                        InboxFileNewAppointment(
                            date = body.scheduled_for,
                            time = body.scheduled_time,
                            title = body.title,
                            location = body.location,
                        ),
                    ))
                },
                // The form's own default date: nothing is read from the email.
                draft = EventCreate(
                    member_id = memberId,
                    scheduled_for = saved?.date ?: today(),
                    scheduled_time = saved?.time,
                    title = saved?.title.orEmpty(),
                    location = saved?.location,
                ),
            )
        }
        is RecordSheet.NewClaim -> RecordListsGate(
            recordDraftTitle(RecordKind.CLAIM, RecordOp.CREATE), "your insurance policies", policies, again, close,
        ) { known ->
            ClaimDialog(
                existing = null, policies = known, members = emptyList(), onDismiss = close, onSave = {},
                draft = sheet.draft?.body,
                onDraft = { body -> onSave(RecordDraft.NewClaim(draftKey(sheet.draft), body, sheet.draft?.file)) },
            )
        }
        is RecordSheet.ClaimUpdate -> RecordListsGate(
            recordDraftTitle(RecordKind.CLAIM, RecordOp.UPDATE), "your insurance policies", policies, again, close,
        ) { known ->
            ClaimDialog(
                // Reopened: the claim with the saved change laid over it, and no draft.
                existing = sheet.draft?.let { overlaid(sheet.target, it.changes) } ?: sheet.target,
                policies = known, members = emptyList(), onDismiss = close, onSave = {},
                // Every save, the first and each re-save, keeps only what differs from the claim as
                // it was picked.
                onDraft = { body ->
                    onSave(RecordDraft.ClaimUpdate(draftKey(sheet.draft), sheet.target, claimChanges(sheet.target, body), sheet.draft?.file))
                },
            )
        }
        is RecordSheet.NewExpense -> RecordListsGate(
            recordDraftTitle(RecordKind.EXPENSE, RecordOp.CREATE), "your insurance policies and claims",
            zipKnown(policies, claims) { p, c -> p to c }, again, close,
        ) { (knownPolicies, knownClaims) ->
            ExpenseDialog(
                existing = null, policies = knownPolicies, claims = knownClaims, members = emptyList(),
                onDismiss = close, onSave = {},
                // The one thing a new record takes from the email: the day it is dated,
                // taken when New expense was chosen (openRecordSheet).
                defaultDate = sheet.defaultDate,
                draft = sheet.draft?.body,
                onDraft = { body -> onSave(RecordDraft.NewExpense(draftKey(sheet.draft), body, sheet.draft?.file)) },
            )
        }
        is RecordSheet.ExpenseUpdate -> RecordListsGate(
            recordDraftTitle(RecordKind.EXPENSE, RecordOp.UPDATE), "your insurance policies and claims",
            zipKnown(policies, claims) { p, c -> p to c }, again, close,
        ) { (knownPolicies, knownClaims) ->
            ExpenseDialog(
                existing = sheet.draft?.let { overlaid(sheet.target, it.changes) } ?: sheet.target,
                policies = knownPolicies, claims = knownClaims, members = emptyList(), onDismiss = close, onSave = {},
                onDraft = { body ->
                    onSave(RecordDraft.ExpenseUpdate(draftKey(sheet.draft), sheet.target, expenseChanges(sheet.target, body), sheet.draft?.file))
                },
            )
        }
        is RecordSheet.NewMedication -> AddSupplementDialog(
            repo = repo, familyId = fid, memberId = memberId, members = emptyList(), onMemberChange = {},
            // Draft mode reads no privacy default: the filing's own Keep private decides.
            kind = "medication", defaultPrivate = null, onAuthorizationError = { false },
            onDismiss = close, onSaved = {},
            draft = sheet.draft?.body,
            onDraft = { body -> onSave(RecordDraft.NewMedication(draftKey(sheet.draft), body)) },
        )
        is RecordSheet.MedicationChange -> EditSupplementDialog(
            supplement = sheet.draft?.let { overlaid(sheet.target, it.changes) } ?: sheet.target,
            owner = null, busy = false, onDismiss = close, onSave = {},
            onDraft = { patch ->
                onSave(RecordDraft.MedicationChange(draftKey(sheet.draft), sheet.target, medicationChanges(sheet.target, patch)))
            },
        )
    }
}

/** "Which claim?" and friends: the person's records, as their rows on their own pages read. */
@Composable
private fun <T> RecordPicker(
    kind: RecordKind,
    personName: String,
    records: ReadFact<List<T>>,
    shows: (T) -> Boolean,
    rowOf: (T) -> Pair<String, String>,
    onRetry: () -> Unit,
    onDismiss: () -> Unit,
    /** Why some of the person's records aren't listed ([PRIVATE_MEDICATIONS_NOTE]); under the
     *  rows, or under the empty state when that leaves none. */
    note: String? = null,
    onPick: (T) -> Unit,
) {
    RecordReadDialog(pickerTitle(kind), records, "${pickerNoun(kind)} for $personName", onRetry, onDismiss) { all ->
        val list = all.filter(shows)
        if (list.isEmpty()) MutedText(pickerEmpty(kind, personName))
        list.forEachIndexed { i, record ->
            val (title, subtitle) = rowOf(record)
            RowItem(title = title, subtitle = subtitle, onClick = { onPick(record) }, showDivider = i != list.lastIndex)
        }
        note?.let { MutedText(it) }
    }
}

/** An editor that needs its option lists opens once they are known; until then, or when the first
 *  read fails, a dialog under its own title says so. Once known they stay known: a failed re-read
 *  behind the open editor (a recovery sweep, say) keeps the last known lists rather than swap the
 *  editor — and what was typed into it — out for the read error (the ReadFact rule).
 *  TWIN: iOS Screens/InboxScreen.swift `RecordListsGate`; web RecordDrafts' editor gate. */
@Composable
private fun <T> RecordListsGate(
    title: String,
    subject: String,
    lists: ReadFact<T>,
    onRetry: () -> Unit,
    onDismiss: () -> Unit,
    editor: @Composable (T) -> Unit,
) {
    var lastKnown by remember { mutableStateOf<ReadFact.Known<T>?>(null) }
    LaunchedEffect(lists) { if (lists is ReadFact.Known) lastKnown = lists }
    val shown = if (lists is ReadFact.Known) lists else lastKnown
    if (shown != null) editor(shown.value) else RecordReadDialog(title, lists, subject, onRetry, onDismiss) {}
}

/** A read's three answers in a dialog — "Checking …", the canonical failure with Try again, or
 *  [known] — with Cancel. TWIN: iOS Screens/InboxScreen.swift `RecordReadDialog`. */
@Composable
private fun <T> RecordReadDialog(
    title: String,
    fact: ReadFact<T>,
    subject: String,
    onRetry: () -> Unit,
    onDismiss: () -> Unit,
    known: @Composable (T) -> Unit,
) {
    FormDialog(
        onDismissRequest = onDismiss,
        confirmButton = {},
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text(title) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                ReadFactSection(fact, subject, onRetry, known = known)
            }
        },
    )
}

/** TWIN: iOS Screens/InboxScreen.swift `claimPickRow`. */
private fun claimPickRow(c: InsuranceClaimOut): Pair<String, String> = claimLabel(c) to listOfNotNull(
    claimStatusLabel(c.status),
    c.service_date?.takeIf { it.isNotBlank() }?.let(::fmtDate),
    c.claim_number?.takeIf { it.isNotBlank() }?.let { "#$it" },
    c.billed_amount?.let { "Billed ${formatMoney(it, c.currency)}" },
).joinToString(" · ")

/** TWIN: iOS Screens/InboxScreen.swift `expensePickRow`. */
private fun expensePickRow(e: MedicalExpenseOut): Pair<String, String> = expenseLabel(e) to listOfNotNull(
    expenseCategoryLabel(e.category),
    fmtDate(e.expense_date).takeIf { it.isNotBlank() },
    e.paid_to?.takeIf { it.isNotBlank() },
).joinToString(" · ")

private fun medicationPickRow(s: SupplementOut): Pair<String, String> = s.name to supplementSummary(s)
