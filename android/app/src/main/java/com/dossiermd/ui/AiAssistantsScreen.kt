package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.SecureFlagPolicy
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.McpGrantOut
import com.dossiermd.data.McpOverviewOut
import com.dossiermd.data.McpTokenCreate
import com.dossiermd.data.Session
import com.dossiermd.data.errorDetailCode
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import java.util.Collections
import java.util.WeakHashMap

// Settings → Advanced → AI assistants. TWIN: web pages/AiAssistantsPage.tsx
// ↔ iOS Screens/AiAssistantsScreen.swift; copy in ui/AiAssistants.kt. Consent is web-only.

/**
 * The minted connector token, held for ONE screen instance only. TWIN: iOS McpTokenState
 * (Screens/AiAssistantsScreen.swift); pattern of [ConnectionCodeState]. Never vaulted, queued, saved,
 * logged or put in a repository payload. Cleared on Done, on dispose (leaving the screen), by the
 * content key (session boundary — lock and sign-out — family and role) and, as a backstop for a
 * holder that outlives its screen, by [LocalPhi.clearAll] through [clearAll].
 */
class McpTokenState {
    private var owner: String? = null
    private var generation = 0
    var minted by mutableStateOf<String?>(null)
        private set

    init { live.add(this) }

    fun begin(owner: String): Int {
        if (this.owner != owner) clear()
        this.owner = owner
        return ++generation
    }
    fun isCurrent(owner: String, generation: Int): Boolean = this.owner == owner && this.generation == generation
    fun publish(owner: String, generation: Int, token: String): Boolean {
        if (!isCurrent(owner, generation)) return false
        minted = token
        return true
    }
    fun clear() { generation++; owner = null; minted = null }

    companion object {
        private val live: MutableSet<McpTokenState> = Collections.synchronizedSet(Collections.newSetFromMap(WeakHashMap()))
        /** Every live holder drops its token (session end, duress). */
        fun clearAll() { synchronized(live) { live.toList() }.forEach { it.clear() } }
    }
}

/** A refusal the server explained, shown as it said it; anything else gets fixed copy. TWIN: web failureMessage. */
private fun mcpFailureMessage(error: Throwable, fallback: String): String {
    if ((error as? retrofit2.HttpException)?.let(::errorDetailCode) == "role_read_only") return VIEWER_READ_ONLY_NOTE
    if (passwordWriteOutcomeUnknown(error)) return UNCONFIRMED_WRITE_MESSAGE
    return friendlyWriteError(error, fallback)
}

@Composable
fun AiAssistantsScreen(
    repo: DossierMDRepository,
    session: Session,
    onBack: (() -> Unit)? = null,
    onOpenHelp: () -> Unit = {},
) {
    if (!session.flag("mcp_connector")) return
    val boundary by repo.tokens.sessionBoundary.collectAsState()
    // A session, lock, family or role boundary remounts the content, dropping any minted token.
    key(repo, boundary, session.me.id, session.activeFamilyId, session.role) {
        AiAssistantsContent(repo, session, onBack, onOpenHelp)
    }
}

@Composable
private fun AiAssistantsContent(
    repo: DossierMDRepository,
    session: Session,
    onBack: (() -> Unit)?,
    onOpenHelp: () -> Unit,
) {
    var refresh by remember { mutableStateOf(0) }
    val overview by load(refresh) { repo.api.mcpOverview() }
    var data by remember { mutableStateOf<McpOverviewOut?>(null) }
    LaunchedEffect(overview) { overview?.getOrNull()?.let { data = it } }
    var status by remember { mutableStateOf<String?>(null) }
    val current = data

    ScreenColumn(AI_ASSISTANTS_TITLE, eyebrow = "Settings · Advanced", onBack = onBack) {
        SectionCard(HOW_TO_CONNECT_HEADING) {
            MutedText(AI_ASSISTANTS_INTRO)
            Text(AI_ASSISTANTS_LIMITS)
            if (current != null) CopyValueRow(ENDPOINT_LABEL, current.endpoint_url, sensitive = false)
            Text(CONNECT_HOSTED_HEADING, fontWeight = FontWeight.SemiBold)
            MutedText(CONNECT_HOSTED_STEPS)
            Text(CONNECT_LOCAL_HEADING, fontWeight = FontWeight.SemiBold)
            MutedText(CONNECT_LOCAL_STEPS)
            TextButton(onClick = onOpenHelp) { Text(HELP_LINK_LABEL) }
        }
        SectionCard(CONNECTIONS_HEADING) {
            status?.let { Text(it, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
            val failed = overview?.isFailure == true
            when {
                current == null && overview == null -> CircularProgressIndicator(Modifier.size(16.dp))
                current == null && failed -> SectionReadError(AI_ASSISTANTS_LOAD_ERROR, onRetry = { refresh++ })
                current != null -> {
                    if (failed) SectionReadError(AI_ASSISTANTS_LOAD_ERROR, onRetry = { refresh++ })
                    if (current.grants.isEmpty()) MutedText(NO_CONNECTIONS)
                    current.grants.forEachIndexed { index, grant ->
                        if (index > 0) HorizontalDivider()
                        GrantRow(repo, grant, onTapped = { status = null }, onRevoked = { status = DISCONNECTED; refresh++ }, onSettled = { refresh++ })
                    }
                    if (current.available && session.activeFamilyId.isNotEmpty()) {
                        CreateTokenControl(repo, session, current.endpoint_url, onSettled = { refresh++ })
                    } else MutedText(AI_ASSISTANTS_UNAVAILABLE)
                }
            }
        }
    }
}

@Composable
private fun GrantRow(repo: DossierMDRepository, grant: McpGrantOut, onTapped: () -> Unit, onRevoked: () -> Unit, onSettled: () -> Unit) {
    val scope = rememberCoroutineScope()
    var confirm by remember(grant.id) { mutableStateOf(false) }
    var busy by remember(grant.id) { mutableStateOf(false) }
    var error by remember(grant.id) { mutableStateOf<String?>(null) }
    var visible by remember { mutableStateOf(true) }
    DisposableEffect(Unit) { onDispose { visible = false } }
    val label = grantLabel(grant)
    val host = grantHostLine(grant)
    val signedIn = if (grant.kind == "oauth") fmtDateTime(grant.created_at) else null
    val details = listOfNotNull(
        signedIn?.let { signedInLabel(it) } ?: TOKEN_KIND_LABEL,
        scopeLabel(grant.scope),
        grant.family_name,
        lastUsedLabel(grant.last_used_at?.let { fmtDateTime(it) }),
        grant.expires_at?.let { expiresLabel(fmtDate(it)) },
    ).joinToString(" · ")
    Row(Modifier.fillMaxWidth().padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(label, fontWeight = FontWeight.Medium)
            host?.let { Text(it, style = MaterialTheme.typography.bodySmall, fontWeight = FontWeight.Medium) }
            Text(details, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        OutlinedButton(
            enabled = !busy,
            onClick = { error = null; onTapped(); confirm = true },
            modifier = Modifier.semantics { contentDescription = disconnectLabel(label, signedIn) },
        ) { Text(DISCONNECT, color = MaterialTheme.colorScheme.error) }
    }
    if (confirm) {
        ConfirmDialog(
            title = disconnectTitle(label),
            body = disconnectDescription(signedIn),
            confirmLabel = DISCONNECT,
            destructive = true,
            busy = busy,
            error = error,
            onConfirm = {
                if (busy) return@ConfirmDialog
                if (OfflineState.shortCircuit) { error = OFFLINE_WRITE_MESSAGE; return@ConfirmDialog }
                busy = true; error = null
                scope.launch {
                    try {
                        withTimeout(OfflinePolicy.FORM_WRITE_DEADLINE_MS) { repo.api.revokeMcpGrant(grant.id) }
                        if (visible) { confirm = false; onRevoked() }
                    } catch (e: Exception) {
                        if (e is CancellationException && e !is TimeoutCancellationException) throw e
                        if (visible) { error = mcpFailureMessage(e, DISCONNECT_FAILED); onSettled() }
                    } finally {
                        if (visible) busy = false
                    }
                }
            },
            onDismiss = { if (!busy) confirm = false },
        )
    }
}

/** The mint: a button, then a dialog with the form, then the token-once panel. */
@Composable
private fun CreateTokenControl(repo: DossierMDRepository, session: Session, endpointUrl: String, onSettled: () -> Unit) {
    val fid = session.activeFamilyId
    val canWrite = canEdit(session)
    val scope = rememberCoroutineScope()
    val sharing = rememberSharingAuth(repo, fid)
    val token = remember { McpTokenState() }
    val owner = "${repo.tokens.refreshOwner()?.generation}|${session.me.id}|$fid|${session.role}"
    var open by remember { mutableStateOf(false) }
    var name by remember { mutableStateOf("") }
    var access by remember { mutableStateOf("read") }
    var expiresIn by remember { mutableStateOf("90d") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    // One key per open form: a retry after a lost answer replaces the token nobody saw.
    var createKey by remember { mutableStateOf(newCreateKey()) }
    var visible by remember { mutableStateOf(true) }
    DisposableEffect(token) { onDispose { visible = false; token.clear() } }
    fun reset() { token.clear(); name = ""; access = "read"; expiresIn = "90d"; error = null; busy = false; createKey = newCreateKey() }
    fun create() {
        val trimmed = name.trim()
        if (busy || trimmed.isEmpty()) return
        if (OfflineState.shortCircuit) { error = OFFLINE_WRITE_MESSAGE; return }
        val op = token.begin(owner)
        busy = true; error = null
        val key = createKey
        val body = McpTokenCreate(family_id = fid, name = trimmed, scope = if (canWrite) access else "read", expires_in = expiresIn)
        scope.launch {
            try {
                val result = sharing.runSharing { stepUp -> repo.api.createMcpToken(body, key, stepUp) }
                if (visible) token.publish(owner, op, result.token)
            } catch (e: Exception) {
                if (e is CancellationException && e !is TimeoutCancellationException) throw e
                if (visible && token.isCurrent(owner, op)) {
                    // a 404 means the active family can't connect, even though another may.
                    error = if (OfflinePolicy.isApiRejection(e, setOf(404))) CREATE_TOKEN_FAMILY_UNAVAILABLE
                        else mcpFailureMessage(e, CREATE_TOKEN_FAILED)
                }
            } finally {
                if (visible && token.isCurrent(owner, op)) busy = false
                if (visible) onSettled()
            }
        }
    }

    Button(onClick = { open = true }) { Text(CREATE_TOKEN) }
    if (!open) return
    val minted = token.minted
    FormSheet(
        page = true, busy = busy, asksToDiscard = minted == null,
        title = { Text(if (minted == null) CREATE_TOKEN else TOKEN_ONCE_TITLE) },
        onDismissRequest = { if (!busy && minted == null) { open = false; reset() } },
        properties = DialogProperties(
            dismissOnBackPress = !busy && minted == null,
            dismissOnClickOutside = !busy && minted == null,
            securePolicy = SecureFlagPolicy.SecureOn,
        ),
        confirmButton = {
            if (minted != null) Button(onClick = { open = false; reset() }) { Text(TOKEN_DONE) }
            else Button(enabled = !busy && name.isNotBlank(), onClick = { create() }) {
                if (busy) CircularProgressIndicator(Modifier.size(16.dp))
                Text(CREATE_TOKEN_SUBMIT)
            }
        },
        dismissButton = {
            if (minted == null) TextButton(enabled = !busy, onClick = { open = false; reset() }) { Text("Cancel") }
        },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                if (minted != null) {
                    MutedText(TOKEN_ONCE_NOTE)
                    CopyValueRow(TOKEN_LABEL, minted, sensitive = true)
                    claudeCodeCommand(endpointUrl, minted)?.let { CopyValueRow(CLAUDE_CODE_LABEL, it, sensitive = true) }
                    CopyValueRow(CLAUDE_DESKTOP_LABEL, claudeDesktopConfig(endpointUrl, minted), sensitive = true)
                    MutedText(BRIDGE_PATH_NOTE)
                } else {
                    MutedText(CREATE_TOKEN_DESCRIPTION)
                    DossierTextField(name, TOKEN_NAME_LABEL, { name = it.take(120) }, enabled = !busy)
                    MutedText(TOKEN_NAME_HINT)
                    McpAccessChoice(ACCESS_LABEL, access, { access = it }, writeOffered = canWrite, viewerNote = !canWrite, enabled = !busy)
                    Column {
                        Text(EXPIRY_LABEL, modifier = Modifier.semantics { heading() })
                        ChipRow(EXPIRY_OPTIONS, expiresIn, enabled = !busy) { expiresIn = it }
                    }
                    error?.let { WriteError(it) }
                }
            }
        },
    )
}

/**
 * The one "Access" choice for an AI assistant (Read only / Read and add entries). Read is always
 * offered; write only when [writeOffered]. TWIN: web components/McpAccessChoice.tsx ↔ iOS McpAccessChoice.
 */
@Composable
internal fun McpAccessChoice(
    legend: String,
    scope: String,
    onChange: (String) -> Unit,
    writeOffered: Boolean,
    viewerNote: Boolean,
    enabled: Boolean = true,
) {
    val choices = if (writeOffered) listOf("read", "write") else listOf("read")
    val chosen = if (writeOffered) scope else "read"
    val changed = com.dossiermd.ui.design.LocalFormChanged.current
    Column(Modifier.selectableGroup(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(legend, fontWeight = FontWeight.Medium, modifier = Modifier.semantics { heading() })
        choices.forEach { value ->
            Row(
                Modifier.fillMaxWidth().selectable(selected = chosen == value, enabled = enabled, role = Role.RadioButton) { changed(); onChange(value) },
                verticalAlignment = Alignment.CenterVertically,
            ) {
                RadioButton(selected = chosen == value, onClick = null, enabled = enabled)
                Column(Modifier.padding(start = 8.dp)) {
                    Text(scopeLabel(value), fontWeight = FontWeight.Medium)
                    MutedText(if (value == "write") ACCESS_WRITE_HINT else ACCESS_READ_HINT)
                }
            }
        }
        if (viewerNote) MutedText(VIEWER_READ_ONLY_NOTE)
    }
}

/** A labelled value that wraps (never scrolls sideways) with a Copy button named after it. A sensitive
 *  value is not selectable: a long-press copy would not carry the sensitive mark. */
@Composable
private fun CopyValueRow(label: String, value: String, sensitive: Boolean) {
    val context = LocalContext.current
    var copied by remember(value) { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(label, style = MaterialTheme.typography.labelMedium)
        val text = @Composable { Text(value, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodySmall) }
        if (sensitive) text() else SelectionContainer { text() }
        Row(verticalAlignment = Alignment.CenterVertically) {
            TextButton(
                onClick = { copyShareText(context, label, value, sensitive = sensitive); copied = true },
                modifier = Modifier.semantics { contentDescription = "Copy $label" },
            ) { Text("Copy") }
            if (copied) Text("Copied", style = MaterialTheme.typography.bodySmall, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        }
    }
}
