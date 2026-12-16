package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.SupportAgent
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.ListReadSkeletonSection
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.data.SupportMessageCreate
import com.dossiermd.data.SupportMessageOut
import com.dossiermd.data.SupportTicketCreate
import com.dossiermd.data.SupportTicketOut
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.launch

/** Bumped when the user-scoped `support` realtime event arrives (an operator replied or
 *  changed a ticket's status) — or after a local mutation — so any open support screens
 *  reload. Same pattern as [SupplementsRefresh]. */
object SupportRefresh {
    var version by mutableStateOf(0)
    fun bump() {
        version++
    }
}

// Twin: the web support page's STATUS_META — keep labels in sync (TwinLogicTest).
fun supportStatusLabel(status: String): String = when (status) {
    "open" -> "Waiting for support"
    "pending" -> "Awaiting your reply"
    "resolved" -> "Resolved"
    "closed" -> "Closed"
    else -> status // unknown: raw status string, matching the web fallback
}

// Twin: the web support page's STATUS_META — keep tones in sync (ochre marks the
// one state where the USER must act: an operator replied, waiting on them).
fun supportStatusTone(status: String): Tone = when (status) {
    "open" -> Tone.STEEL
    "pending" -> Tone.OCHRE
    "resolved" -> Tone.SAGE
    else -> Tone.MUTED // closed / unknown
}

// Twin: the web support page's CATEGORIES — keep labels in sync.
private val SUPPORT_CATEGORIES = listOf(
    "question" to "Question",
    "bug" to "Bug report",
    "account" to "Account & sign-in",
    "data" to "My data",
    "billing" to "Billing",
    "other" to "Other",
)

// Twin: the web support page's categoryLabel/CATEGORIES — keep labels in sync.
fun supportCategoryLabel(category: String): String =
    SUPPORT_CATEGORIES.firstOrNull { it.first == category }?.second ?: category

// Tickets go to the operator console (like FeedbackDialog) — NOT into the encrypted record.
private const val SUPPORT_PRIVACY_NOTE =
    "Support messages go to the app operators and are not part of your encrypted medical " +
        "record — please don't include detailed personal health information."

/** Reply/close errors: a 409 (ticket closed) carries a useful server detail — surface it;
 *  everything else goes through the shared [friendlyWriteError] mapper. */
private fun supportWriteError(e: Throwable, fallback: String): String {
    val http = e as? retrofit2.HttpException
    if (http != null && http.code() == 409) httpDetail(http)?.let { return it }
    return friendlyWriteError(e, fallback)
}

/**
 * Support tickets — the user's conversations with the app operators (account-level, so it is
 * NOT gated on the family role: viewers may file tickets too; only the read-only demo login
 * hides the write affordances). Mirrors the web SupportPage.
 */
@Composable
fun SupportScreen(repo: DossierMDRepository, session: Session, onOpenTicket: (String) -> Unit) {
    androidx.compose.runtime.key(session.me.id) { ScopedSupportScreen(repo, session, onOpenTicket) }
}

@Composable
private fun ScopedSupportScreen(repo: DossierMDRepository, session: Session, onOpenTicket: (String) -> Unit) {
    var refresh by remember { mutableStateOf(0) }
    var newOpen by remember { mutableStateOf(false) }
    val canWrite = !session.me.is_demo
    val tickets by load(listOf(refresh, SupportRefresh.version)) { repo.api.supportTickets() }

    LazyScreenColumn("Support", eyebrow = "More · System") {
        item {
            MutedText(
                "Questions, bug reports, and account help — a direct line to the people who " +
                    "run this service.",
            )
        }
        if (canWrite) {
            item {
                Button(onClick = { newOpen = true }, modifier = Modifier.fillMaxWidth()) {
                    Text("New ticket")
                }
            }
        }
        val state = tickets
        when {
            state == null -> item {
                ListReadLoading(
                    label = "Loading support tickets",
                    sections = listOf(ListReadSkeletonSection(rows = 3, leading = false, trailing = true)),
                )
            }
            state.isFailure -> item {
                MutedText("Could not load support tickets. Try again.")
                TextButton(onClick = { refresh++ }) { Text("Try again") }
            }
            else -> {
                val list = state.getOrThrow()
                if (list.isEmpty()) {
                    item {
                        EmptyState(
                            Icons.Outlined.SupportAgent,
                            "No tickets yet",
                            "Need a hand? Open a ticket and the operators will reply here.",
                        )
                    }
                } else {
                    items(list, key = { it.id }) { t ->
                        SupportTicketRow(t, onClick = { onOpenTicket(t.id) })
                    }
                }
            }
        }
    }

    if (newOpen) {
        NewTicketDialog(
            repo = repo,
            onDismiss = { newOpen = false },
            onCreated = { id ->
                newOpen = false
                refresh++
                onOpenTicket(id)
            },
        )
    }
}

@Composable
private fun SupportTicketRow(t: SupportTicketOut, onClick: () -> Unit) {
    val count = t.message_count
    RowItem(
        title = supportPlainText(t.subject),
        // Mirrors the web row's "«category» · «date»" composition.
        subtitle = supportCategoryLabel(t.category) + " · " + fmtDate(t.last_message_at) + " · " +
            (if (count == 1) "1 message" else "$count messages"),
        onClick = onClick,
        trailing = {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                if (t.unread) {
                    Box(
                        Modifier
                            .size(8.dp)
                            .clip(CircleShape)
                            // Clay marks the unread signal — twin of the web Dot/nav badge.
                            .background(toneColor(Tone.CLAY))
                            .semantics { contentDescription = "Unread reply" },
                    )
                }
                Pill(supportStatusLabel(t.status), supportStatusTone(t.status))
            }
        },
    )
}

@Composable
private fun NewTicketDialog(
    repo: DossierMDRepository,
    onDismiss: () -> Unit,
    onCreated: (ticketId: String) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var subject by remember { mutableStateOf("") }
    var category by remember { mutableStateOf("question") }
    var message by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    FormDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        confirmButton = {
            TextButton(
                enabled = subject.isNotBlank() && message.isNotBlank() && !busy,
                onClick = {
                    if (!busy && subject.isNotBlank() && message.isNotBlank()) {
                        val request = SupportTicketCreate(subject.trim(), category, message.trim())
                        busy = true
                        error = null
                        scope.launch {
                            try {
                                val created = repo.api.createSupportTicket(request)
                                onCreated(created.id)
                            } catch (failure: Exception) {
                                if (failure is kotlinx.coroutines.CancellationException) throw failure
                                error = supportWriteError(failure, "Couldn't send — please try again.")
                            } finally {
                                busy = false
                            }
                        }
                    }
                },
            ) { Text(if (busy) "Sending…" else "Send") }
        },
        dismissButton = { TextButton(onClick = { if (!busy) onDismiss() }, enabled = !busy) { Text("Cancel") } },
        title = { Text("New support ticket") },
        text = {
            Column(
                Modifier.heightIn(max = 460.dp).clipToBounds().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                OutlinedTextField(
                    value = subject,
                    onValueChange = { if (!busy) subject = it },
                    enabled = !busy,
                    label = { Text("Subject") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                MutedText("Category")
                ChipRow(
                    SUPPORT_CATEGORIES,
                    category,
                    enabled = !busy,
                ) { if (!busy) category = it }
                OutlinedTextField(
                    value = message,
                    onValueChange = { if (!busy) message = it },
                    enabled = !busy,
                    label = { Text("How can we help?") },
                    minLines = 3,
                    modifier = Modifier.fillMaxWidth(),
                )
                MutedText(SUPPORT_PRIVACY_NOTE)
                error?.let {
                    Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                }
            }
        },
    )
}

/** One ticket's thread + composer. Opening it clears the unread flag server-side. */
@Composable
fun SupportTicketScreen(
    repo: DossierMDRepository,
    session: Session,
    ticketId: String,
    onBack: (() -> Unit)? = null,
) {
    androidx.compose.runtime.key(session.me.id, ticketId) {
        ScopedSupportTicketScreen(repo, session, ticketId, onBack)
    }
}

@Composable
private fun ScopedSupportTicketScreen(
    repo: DossierMDRepository,
    session: Session,
    ticketId: String,
    onBack: (() -> Unit)?,
) {
    val scope = rememberCoroutineScope()
    var refresh by remember { mutableStateOf(0) }
    val detailState by load(listOf(ticketId, refresh, SupportRefresh.version)) {
        repo.api.supportTicket(ticketId)
    }
    val canWrite = !session.me.is_demo
    var reply by remember { mutableStateOf("") }
    var sending by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var confirmClose by remember { mutableStateOf(false) }
    val closeWrite = rememberFormWrite(ticketId)

    // Opening the ticket cleared its unread flag server-side — nudge the list to refetch so
    // the dot is gone on return. Guarded: the bump re-keys our own load, so fire only once.
    var bumped by remember(ticketId) { mutableStateOf(false) }
    LaunchedEffect(detailState?.isSuccess) {
        if (detailState?.isSuccess == true && !bumped) {
            bumped = true
            SupportRefresh.bump()
        }
    }

    val d = detailState?.getOrNull()
    // No Back while a reply or a close is in flight — including the shell's, which a null onBack
    // would otherwise fall back to.
    CompositionLocalProvider(LocalScreenBack provides if (sending || closeWrite.busy) null else LocalScreenBack.current) {
        ScreenColumn(d?.subject?.let(::supportPlainText) ?: "Support ticket", eyebrow = "Support", onBack = if (sending || closeWrite.busy) null else onBack) {
            when {
                detailState == null -> ListReadLoading(
                    label = "Loading support ticket",
                    sections = listOf(ListReadSkeletonSection(rows = 2, leading = false)),
                )
                d == null -> {
                    val missing = (detailState?.exceptionOrNull() as? retrofit2.HttpException)?.code() == 404
                    MutedText(if (missing) "This support ticket could not be found." else "Could not load this conversation. Try again.")
                    if (!missing) TextButton(onClick = { refresh++ }) { Text("Try again") }
                }
                else -> {
                    // Twin: iOS SupportTicketScreen. Measure metadata at the full width
                    // on its own row so large text gets all the height it needs.
                    Column(
                        modifier = Modifier.fillMaxWidth(),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Pill(supportStatusLabel(d.status), supportStatusTone(d.status))
                        MutedText("${supportCategoryLabel(d.category)} · Opened ${fmtDate(d.created_at)}")
                    }
                    SectionCard("Conversation") {
                        // Oldest-first; internal operator notes never render (defence-in-depth —
                        // the patient endpoint already filters them).
                        val thread = d.messages.filter { !it.internal }.sortedBy { it.created_at }
                        if (thread.isEmpty()) {
                            MutedText("No messages yet.")
                        } else {
                            thread.forEach { m -> SupportMessageBubble(m) }
                        }
                    }
                    if (d.status == "closed") {
                        // A failed reply's error stays visible even after the refetch swapped the
                        // composer for this notice (e.g. the ticket was closed under us — 409).
                        error?.let {
                            Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                        }
                        MutedText("This ticket is closed — open a new one if you need more help.")
                    } else if (canWrite) {
                        SectionCard("Reply") {
                            if (d.status == "pending") {
                                MutedText("Replying reopens this ticket.")
                            }
                            OutlinedTextField(
                                value = reply,
                                enabled = !sending && !closeWrite.busy,
                                onValueChange = { if (!sending && !closeWrite.busy) reply = it },
                                label = { Text("Your reply") },
                                minLines = 3,
                                modifier = Modifier.fillMaxWidth(),
                            )
                            MutedText(SUPPORT_PRIVACY_NOTE)
                            error?.let {
                                Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                            }
                            Button(
                                enabled = reply.isNotBlank() && !sending && !closeWrite.busy,
                                onClick = {
                                    val submittedReply = reply.trim()
                                    sending = true
                                    error = null
                                    scope.launch {
                                        val r = runCatching {
                                            repo.api.replySupportTicket(
                                                ticketId,
                                                SupportMessageCreate(submittedReply),
                                            )
                                        }
                                        sending = false
                                        r.onSuccess {
                                            reply = ""
                                            refresh++
                                            SupportRefresh.bump() // list status/last-activity changed
                                        }.onFailure {
                                            error = supportWriteError(it, "Couldn't send — please try again.")
                                            // The ticket may have been closed under us (409) —
                                            // refetch so the composer swaps for the closed notice.
                                            // The typed text stays in `reply`.
                                            refresh++
                                        }
                                    }
                                },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text(if (sending) "Sending…" else "Send") }
                        }
                        OutlinedButton(
                            enabled = !sending && !closeWrite.busy,
                            onClick = { confirmClose = true },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("Close ticket") }
                    }
                }
            }
        }
    }

    if (confirmClose) {
        com.dossiermd.ui.design.FormDialog(
            onDismissRequest = { if (!closeWrite.busy) confirmClose = false },
            confirmButton = {
                TextButton(enabled = !closeWrite.busy, onClick = {
                    closeWrite.run("Couldn't close — please try again.",
                        write = { repo.api.closeSupportTicket(ticketId) },
                        onSuccess = { confirmClose = false; refresh++; SupportRefresh.bump() })
                }) { Text(if (closeWrite.busy) "Closing…" else "Close ticket") }
            },
            dismissButton = { TextButton(enabled = !closeWrite.busy, onClick = { confirmClose = false }) { Text("Cancel") } },
            title = { Text("Close this ticket?") },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text("You can still read it, but replying will be disabled. Open a new ticket if you need more help.")
                    closeWrite.error?.let { WriteError(it) }
                }
            },
        )
    }
}

@Composable
private fun SupportMessageBubble(m: SupportMessageOut) {
    val fromSupport = m.author_type == "admin"
    Column(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(
                if (fromSupport) toneTint(Tone.TEAL)
                else MaterialTheme.colorScheme.surfaceVariant.copy(alpha = 0.5f),
            )
            .padding(10.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            // The individual operator is DELIBERATELY never named/emailed to the requester —
            // always the generic "Support team" (the backend never sends operator identity).
            Text(
                if (fromSupport) "Support team" else "You",
                style = MaterialTheme.typography.labelMedium,
                fontWeight = FontWeight.SemiBold,
            )
            Spacer(Modifier.weight(1f))
            Text(
                fmtDateTime(m.created_at),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Text(supportPlainText(m.body), style = MaterialTheme.typography.bodyMedium)
    }
}
