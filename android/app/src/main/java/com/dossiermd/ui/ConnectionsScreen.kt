package com.dossiermd.ui

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.Image
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ReadFactSection
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.design.zipKnown
import com.dossiermd.ui.design.SectionReadError
import kotlinx.coroutines.CancellationException
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.HourglassTop
import androidx.compose.material.icons.outlined.Link
import androidx.compose.material.icons.outlined.NotificationsActive
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import com.dossiermd.data.RefreshDeferredIOException
import com.dossiermd.data.ClientUpgradeRequiredException
import com.dossiermd.data.ConnectionCodeStatus
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.delay
import java.time.Instant
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.data.ApiService
import com.dossiermd.data.ConnectionCreate
import com.dossiermd.data.ConnectionOut
import com.dossiermd.data.MemberLinkConfirm
import com.dossiermd.data.MemberLinkPropose
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import kotlinx.coroutines.launch

// TWIN: web ConnectionsPage.tsx ↔ iOS Screens/ConnectionsScreen.swift.
// Inspect a peek: friendlyWriteError still needs the original response body for its message.
private fun connectionRefusalCode(error: Throwable, status: Int): String? {
    if (!OfflinePolicy.isApiRejection(error, setOf(status))) return null
    val http = error as? retrofit2.HttpException ?: return null
    return runCatching {
        val raw = http.response()?.errorBody()?.source()?.peek()?.readUtf8() ?: return null
        val detail = org.json.JSONObject(raw).optJSONObject("detail") ?: return null
        detail.optString("code").takeIf { detail.opt("message") is String }
    }.getOrNull()
}

private fun connectionAdmissionRefused(error: Throwable): Boolean =
    connectionRefusalCode(error, 503) in setOf("security_store_unavailable", "resource_busy", "kdf_busy", "restore_replay_pending")

/** The connection left the status the person saw, and nothing was ended. The other 409s (a busy lock,
 *  the person limit) keep the dialog. TWIN: web DisconnectDialog `isConnectionChanged` ↔ iOS. */
internal fun connectionChanged(error: Throwable): Boolean =
    connectionRefusalCode(error, 409) == "connection_changed"

/** Whether a connection write may have been saved. A refusal DossierMD made before the write, and a request
 *  that never left the phone, are definite. TWIN: iOS `connectionOutcomeUnknown`. */
internal fun connectionOutcomeUnknown(error: Throwable): Boolean =
    passwordWriteOutcomeUnknown(error) && !connectionAdmissionRefused(error) &&
        error !is RefreshDeferredIOException && error !is ClientUpgradeRequiredException &&
        foregroundRetryMessage(error, System.currentTimeMillis() / 1000.0) == null

private fun connectionWriteFailure(error: Exception): String =
    if (connectionOutcomeUnknown(error)) UNCONFIRMED_WRITE_MESSAGE else friendlyWriteError(error, "Couldn't save this change. Try again.")

// ↔ web ConnectionLinks.tsx / iOS Screens/ConnectionsScreen.swift.
internal fun bridgeLinkStatus(status: String, bFamilyId: String, familyId: String): String =
    if (status == "confirmed") "Linked" else if (bFamilyId == familyId) "Needs your confirmation" else "Waiting to confirm"

/**
 * Cross-unit connections + member linking. Two separate families connect by sharing
 * an expiring connection code; neither shares keys. Once accepted, you link
 * people across the two units ("my Brother is your self") to build a shared tree.
 */
@Composable
fun ConnectionsScreen(repo: DossierMDRepository, session: Session, onBack: (() -> Unit)? = null) {
    val boundary by repo.tokens.sessionBoundary.collectAsState()
    androidx.compose.runtime.key(repo, boundary, session.me.id, session.activeFamilyId, session.role) { ConnectionsContent(repo, session, onBack) }
}

@Composable
private fun ConnectionsContent(repo: DossierMDRepository, session: Session, onBack: (() -> Unit)?) {
    val fid = session.activeFamilyId
    // Connections are family management (server: admin) — members/viewers browse only.
    val manageable = canManage(session)
    val scope = rememberCoroutineScope()
    val context = androidx.compose.ui.platform.LocalContext.current
    var refresh by remember { mutableStateOf(0) }
    val entryFocus = remember { FocusRequester() }
    var requestCode by remember { mutableStateOf("") }
    var showQr by remember { mutableStateOf(false) }
    var scanning by remember { mutableStateOf(false) }
    val owner = "${repo.tokens.refreshOwner()?.generation}|${session.me.id}|$fid|${session.role}"
    val tokenGeneration = repo.tokens.refreshOwner()?.generation
    val issue = remember { ConnectionCodeState() }
    val sharing = rememberSharingAuth(repo, fid)
    var metadata by remember { mutableStateOf<Result<ConnectionCodeStatus>?>(null) }
    var metadataRefresh by remember { mutableStateOf(0) }
    var codeBusy by remember { mutableStateOf(false) }
    var codeError by remember { mutableStateOf<String?>(null) }
    var unknownMint by remember { mutableStateOf(false) }
    var needsStatus by remember { mutableStateOf(false) }
    var codeConfirm by remember { mutableStateOf<String?>(null) }
    var visible by remember { mutableStateOf(true) }
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    DisposableEffect(owner, lifecycle) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_START && manageable) metadataRefresh++
            if (event == Lifecycle.Event.ON_STOP) {
                issue.clear(); showQr = false; scanning = false; requestCode = ""; codeConfirm = null
                unknownMint = codeBusy
            }
        }
        lifecycle.addObserver(observer)
        onDispose { visible = false; issue.clear(); lifecycle.removeObserver(observer) }
    }
    LaunchedEffect(owner, metadataRefresh) {
        if (manageable) {
            val result = boundedRead { repo.api.connectionCodeStatus(fid) }
            metadata = result
            if (result.isSuccess) needsStatus = false
        }
    }
    LaunchedEffect(issue.issued) {
        issue.issued?.let {
            delay((Instant.parse(it.expires_at).toEpochMilli() - System.currentTimeMillis()).coerceAtLeast(0))
            issue.expire(); showQr = false
        }
    }
    fun current(op: Int): Boolean = visible && issue.isCurrent(owner, op) && repo.tokens.refreshOwner()?.generation == tokenGeneration
    fun codeAction(stop: Boolean = false) {
        if (codeBusy || needsStatus || !manageable || !visible || repo.tokens.refreshOwner()?.generation != tokenGeneration) return
        if (OfflineState.shortCircuit) { codeError = OFFLINE_WRITE_MESSAGE; return }
        val op = issue.begin(owner)
        codeBusy = true; codeError = null
        scope.launch {
            try {
                if (stop) {
                    withTimeout(OfflinePolicy.FORM_WRITE_DEADLINE_MS) { repo.api.deleteConnectionCode(fid) }
                    if (current(op)) { issue.expire(); showQr = false; unknownMint = false; codeConfirm = null; metadataRefresh++ }
                } else {
                    val issued = sharing.runSharing { stepUp -> repo.api.createConnectionCode(fid, stepUp) }
                    if (current(op)) { issue.publish(owner, op, issued); showQr = false; unknownMint = false; codeConfirm = null; metadataRefresh++ }
                }
            } catch (e: Exception) {
                if (e is CancellationException && e !is TimeoutCancellationException) throw e
                if (current(op)) {
                    val status = (e as? retrofit2.HttpException)?.code()
                    if (connectionOutcomeUnknown(e)) {
                        issue.expire(); showQr = false; unknownMint = !stop; codeConfirm = null
                        codeError = UNCONFIRMED_WRITE_MESSAGE; needsStatus = true; metadataRefresh++
                    } else codeError = if (status == 410) CONNECTION_COPY.getValue("upgrade") else friendlyWriteError(e, "Couldn't save this change.")
                }
            } finally {
                if (visible && repo.tokens.refreshOwner()?.generation == tokenGeneration) codeBusy = false
            }
        }
    }
    val conns by load(fid to refresh) { repo.api.connections(fid) }

    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var notKept by remember { mutableStateOf<String?>(null) }
    // The write may have been saved, so closing its dialog reads the list again.
    var recheck by remember { mutableStateOf(false) }
    fun dismiss(hide: () -> Unit) {
        if (busy) return
        hide()
        if (recheck) { recheck = false; refresh++ }
    }
    // Kept as the person saw it, so a refresh can't change what their confirm ends.
    var ending by remember { mutableStateOf<ConnectionOut?>(null) }
    fun askToEnd(connection: ConnectionOut) { error = null; ending = connection }
    fun act(onSuccess: () -> Unit = {}, block: suspend () -> Unit) {
        if (busy) return
        busy = true
        error = null
        notKept = null
        scope.launch {
            try { block(); onSuccess(); refresh++ }
            catch (e: TimeoutCancellationException) { error = UNCONFIRMED_WRITE_MESSAGE; recheck = true }
            catch (e: CancellationException) { throw e }
            catch (e: Exception) { error = connectionWriteFailure(e); if (connectionOutcomeUnknown(e)) recheck = true }
            finally { busy = false }
        }
    }

    fun end(connection: ConnectionOut, mode: String, revokeShares: Boolean) {
        act(onSuccess = { ending = null }) {
            try { notKept = linksNotKeptMessage(endConnection(repo.api, fid, connection, mode, revokeShares)) }
            catch (e: Exception) {
                // It may have ended, or changed first. Close the question and read the list again:
                // nothing is sent twice, and the next confirm is for what the list says now.
                if (connectionOutcomeUnknown(e) || connectionChanged(e)) { ending = null; refresh++ }
                throw e
            }
        }
    }

    fun sendCode(raw: String) {
        if (!visible || !manageable || repo.tokens.refreshOwner()?.generation != tokenGeneration) return
        val target = parsePairingCode(raw)
        if (target == null) { error = CONNECTION_COPY.getValue("invalid"); return }
        if (OfflineState.shortCircuit) { error = OFFLINE_WRITE_MESSAGE; return }
        act(onSuccess = { requestCode = "" }) {
            try { sharing.runSharing { stepUp -> repo.api.requestConnection(fid, ConnectionCreate(target), stepUp) } }
            catch (e: Exception) {
                if (e is CancellationException) throw e
                val status = (e as? retrofit2.HttpException)?.code()
                if (status == 410) throw LocalWriteRefusal(CONNECTION_COPY.getValue("upgrade"))
                if (status == 404) throw LocalWriteRefusal(CONNECTION_COPY.getValue("invalid"))
                throw e
            }
        }
    }

    // Read-safe: the intro counts wait for the read and the list below shows the failure.
    val rows = conns?.getOrNull().orEmpty()
    val incomingCount = rows.count { it.status == "pending" && it.direction == "incoming" }
    val acceptedCount = rows.count { it.status == "accepted" }
    ScreenColumn("Connections", eyebrow = "More · Sharing", onBack = onBack, intro = conns?.getOrNull()?.let { "$incomingCount waiting on you · $acceptedCount in place" }) {
        error?.let { Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive }) }
        LinksNotKeptNotice(notKept)
        if (conns?.isFailure == true) TextButton(onClick = { refresh++ }) { Text("Retry connections") }
        ListState(conns, empty = "No connections yet.") { list ->
            val incoming = list.filter { it.status == "pending" && it.direction == "incoming" }
            val accepted = list.filter { it.status == "accepted" }
            val sent = list.filter { it.status == "pending" && it.direction == "outgoing" }

            if (incoming.isNotEmpty()) {
                SectionLabel("Waiting on you")
                incoming.forEach { c ->
                    SectionCard(tone = Tone.TEAL) {
                        ConnHeader(c)
                        if (manageable) {
                            var confirmAccept by remember(c.id) { mutableStateOf(false) }
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Button(enabled = !busy, modifier = Modifier.weight(1f), onClick = { error = null; confirmAccept = true }) { Text("Accept") }
                                OutlinedButton(enabled = !busy, modifier = Modifier.weight(1f), onClick = { askToEnd(c) }) {
                                    Text("Decline", color = MaterialTheme.colorScheme.error)
                                }
                            }
                            if (confirmAccept) {
                                ConfirmDialog(
                                    title = "Connect with ${c.other_family_name}?",
                                    body = connectionScopeText(ConnectionScopeStage.CONNECT),
                                    confirmLabel = "Accept & connect",
                                    busy = busy,
                                    error = error,
                                    onConfirm = { act(onSuccess = { confirmAccept = false }) { sharing.runSharing { stepUp -> repo.api.acceptConnection(c.id, stepUp) } } },
                                    onDismiss = { dismiss { confirmAccept = false } },
                                )
                            }
                        } else {
                            MutedText("A family admin can accept or decline this request.")
                        }
                    }
                }
            }
            if (accepted.isNotEmpty()) {
                SectionLabel("In place")
                accepted.forEach { c ->
                    SectionCard {
                        ConnHeader(c)
                        var details by remember(c.id) { mutableStateOf(false) }
                        TextButton(
                            onClick = { details = !details },
                            contentPadding = PaddingValues(0.dp),
                        ) { Text(if (details) "Hide people and access" else "People and access") }
                        if (details) {
                            ConnectionLinksPanel(repo, session, c.id, c.other_family_name, manageable = manageable)
                            if (session.flag("break_glass")) BreakGlassPanel(repo, session, c)
                        }
                        if (manageable) {
                            // Accepted: full disconnect dialog (preserve-vs-remove + revoke shares).
                            OutlinedButton(
                                enabled = !busy,
                                onClick = { askToEnd(c) },
                                shape = RoundedCornerShape(12.dp),
                            ) {
                                Text("Disconnect", color = MaterialTheme.colorScheme.error)
                            }
                        }
                    }
                }
            }
            if (sent.isNotEmpty()) {
                SectionCard("Sent requests") {
                    sent.forEach { c ->
                        ConnHeader(c)
                        if (manageable) {
                            OutlinedButton(enabled = !busy, onClick = { askToEnd(c) }) {
                                Text("Cancel", color = MaterialTheme.colorScheme.error)
                            }
                        }
                    }
                }
            }
        }

        ending?.let { c ->
            DisconnectDialog(
                connection = c,
                onDismiss = { if (!busy) ending = null },
                busy = busy, error = error,
                onConfirm = { mode, revokeShares -> end(c, mode, revokeShares) },
            )
        }

        var setupOpen by remember { mutableStateOf(false) }
        TextButton(onClick = {
            setupOpen = !setupOpen
            if (setupOpen) metadataRefresh++
            else {
                issue.clear(); showQr = false; scanning = false; requestCode = ""; codeConfirm = null
                // A hidden response may still commit. Reopening never reuses that raw authority.
                unknownMint = codeBusy; codeError = null
            }
        }) { Text(if (setupOpen) "Hide connection tools" else "Connect with a relative") }
        if (setupOpen) {
        if (manageable) SectionCard("Your connection code") {
            MutedText(CONNECTION_COPY.getValue("share"))
            codeError?.let { Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Assertive }) }
            if (metadata?.isFailure == true) SectionReadError("Couldn't check your connection code.", onRetry = { metadataRefresh++ })
            val issued = issue.issued
            if (issued != null) {
                Text(issued.code, fontFamily = FontFamily.Monospace)
                MutedText(CONNECTION_COPY.getValue("expires").replace("{date/time}", fmtDateTime(issued.expires_at)))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { copyShareText(context, "Connection code", issued.code, sensitive = true) }) { Text("Copy code") }
                    OutlinedButton(onClick = { showQr = !showQr }) { Text(if (showQr) "Hide QR" else "Show QR") }
                }
                if (showQr) qrBitmap(pairingQrValue(issued.code))?.let { bmp ->
                    Image(bmp.asImageBitmap(), contentDescription = "Your family's pairing QR code", modifier = Modifier.size(200.dp))
                }
            } else if (unknownMint || metadata?.getOrNull()?.exists == true) {
                androidx.compose.foundation.layout.Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
                    MutedText(CONNECTION_COPY.getValue(if (unknownMint) "unknownMint" else "revisit"))
                }
            }
            val replace = issued != null || metadata?.getOrNull()?.exists == true || unknownMint
            Button(enabled = !codeBusy && !needsStatus && !OfflineState.shortCircuit && (metadata?.isSuccess == true || unknownMint || issued != null), onClick = { if (replace) codeConfirm = "replace" else codeAction() }) {
                Text(CONNECTION_COPY.getValue(if (replace) "replace" else "create"))
            }
            if (replace) OutlinedButton(enabled = !codeBusy && !needsStatus && !OfflineState.shortCircuit, onClick = { codeConfirm = "stop" }) { Text(CONNECTION_COPY.getValue("stop")) }
            codeConfirm?.let { action ->
                ConfirmDialog(title = CONNECTION_COPY.getValue(action), body = CONNECTION_COPY.getValue(action + "Effect"),
                    confirmLabel = CONNECTION_COPY.getValue(action), busy = codeBusy, error = codeError,
                    onConfirm = { codeAction(stop = action == "stop") }, onDismiss = { if (!codeBusy) codeConfirm = null })
            }
        }

        if (manageable) {
            SectionCard("Connect with a relative") {
                // Above both ways to send: a scanned code sends its request straight away.
                ConnectionScopeNotice(ConnectionScopeStage.CONNECT)
                MutedText(CONNECTION_COPY.getValue("scanAlternative"))
                OutlinedTextField(
                    value = requestCode,
                    onValueChange = { requestCode = it },
                    label = { Text("Their connection code") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth().focusRequester(entryFocus),
                )
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        enabled = requestCode.isNotBlank() && !busy && !OfflineState.shortCircuit,
                        onClick = {
                            sendCode(requestCode)
                        },
                        modifier = Modifier.weight(1f),
                    ) { Text("Send request") }
                    OutlinedButton(enabled = !OfflineState.shortCircuit && !busy, onClick = { scanning = true }) { Text("Scan QR") }
                }
            }
        }

        if (scanning) {
            BarcodeScannerDialog(
                connectionCode = true,
                onDetected = detected@ { raw ->
                    if (!scanning || !visible || repo.tokens.refreshOwner()?.generation != tokenGeneration) return@detected
                    scanning = false
                    sendCode(raw)
                },
                onDismiss = { scanning = false; entryFocus.requestFocus() },
            )
        }

        }
        // Pending break-glass requests (page-level). Admins see all; anyone else sees the requests
        // about their own person (the server filters). Every role sees the list, as on
        // web; only a writer gets Decline (a viewer's veto is refused).
        if (session.flag("break_glass")) {
            IncomingBreakGlassCard(repo, session)
        }
    }
}

/** Per-connection people-linking: confirm what the other side proposed, propose your
 *  own, and remove links. Mirrors the web ConnectionLinks. */
@Composable
private fun ConnectionLinksPanel(
    repo: DossierMDRepository,
    session: Session,
    connectionId: String,
    otherFamilyName: String,
    // Propose/confirm/remove are family management (server: admin); false = summary only.
    manageable: Boolean,
) {
    val fid = session.activeFamilyId
    val scope = rememberCoroutineScope()
    var refresh by remember { mutableStateOf(0) }
    val links by load(connectionId to refresh) { repo.api.connectionLinks(connectionId) }
    // Only an owner or admin may read the other family's people, and only they can link one.
    val candidates = if (manageable) load(connectionId to refresh) { repo.api.candidateMembers(connectionId) }.value else null
    val members by load(fid to refresh) { repo.api.members(fid) }
    var mine by remember { mutableStateOf<String?>(null) }
    var theirs by remember { mutableStateOf<String?>(null) }
    var confirmPropose by remember { mutableStateOf(false) }

    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    // The write may have been saved, so closing its dialog reads the list again.
    var recheck by remember { mutableStateOf(false) }
    fun dismiss(hide: () -> Unit) {
        if (busy) return
        hide()
        if (recheck) { recheck = false; refresh++ }
    }
    fun act(onSuccess: () -> Unit = {}, block: suspend () -> Unit) {
        if (busy) return
        busy = true
        error = null
        scope.launch {
            try { block(); onSuccess(); refresh++ }
            catch (e: CancellationException) { throw e }
            catch (e: Exception) { error = connectionWriteFailure(e); if (connectionOutcomeUnknown(e)) recheck = true }
            finally { busy = false }
        }
    }

    val active = links?.getOrNull()?.filter { it.status != "removed" }.orEmpty()

    // Compact, always-visible summary (matches the redesign): each linked person reads as
    // "Mine ↔ Theirs · Linked", "Name · Waiting to confirm", or "Name · Needs your
    // confirmation". The full propose/confirm/remove controls live behind "Manage links".
    error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
    SectionLabel("Linked people")
    if (active.isEmpty()) {
        // A link that exists but could not be read must not read as a link that was never made
        // — the next thing this panel offers is proposing one over the top of it.
        if (links?.isFailure == true) {
            SectionReadError("The people linked on this connection could not be loaded.", onRetry = { refresh++ })
        } else {
            MutedText("No people linked yet.")
        }
    } else {
        active.forEach { link ->
            val iAmProposer = link.a_family_id == fid
            when {
                link.status == "confirmed" -> {
                    val mineName = if (iAmProposer) link.a_member_name else link.b_member_name
                    val theirsName = if (iAmProposer) link.b_member_name else link.a_member_name
                    LinkSummaryRow(
                        Icons.Outlined.Link,
                        toneColor(Tone.SAGE),
                        "${mineName} ↔ ${theirsName ?: "?"}",
                        bridgeLinkStatus(link.status, link.b_family_id, fid),
                    )
                }
                // They proposed; my side needs to confirm.
                link.b_family_id == fid ->
                    LinkSummaryRow(
                        Icons.Outlined.NotificationsActive,
                        MaterialTheme.colorScheme.primary,
                        link.a_member_name,
                        bridgeLinkStatus(link.status, link.b_family_id, fid),
                    )
                // I proposed; waiting for them.
                else ->
                    LinkSummaryRow(
                        Icons.Outlined.HourglassTop,
                        toneColor(Tone.OCHRE),
                        link.a_member_name,
                        bridgeLinkStatus(link.status, link.b_family_id, fid),
                    )
            }
        }
    }

    // "Manage links" — the propose/confirm/remove controls, collapsed by default so the card
    // leads with the summary (the web app puts these on a focused review page instead).
    // Admin-only: members/viewers keep the read-only summary above.
    var managing by remember { mutableStateOf(false) }
    if (manageable) {
        TextButton(onClick = { managing = !managing }) {
            Text(if (managing) "Hide management" else "Manage links")
        }
    }
    if (manageable && managing) {
        active.forEachIndexed { index, link ->
            val isLast = index == active.lastIndex
            when {
                link.status == "confirmed" -> {
                    var confirmRemove by remember(link.id) { mutableStateOf(false) }
                    RowItem(
                        title = "${link.a_member_name} ↔ ${link.b_member_name ?: "?"}",
                        subtitle = "Linked",
                        trailing = {
                            OutlinedButton(enabled = !busy, onClick = { confirmRemove = true }) {
                                Text("Remove", color = MaterialTheme.colorScheme.error)
                            }
                        },
                        showDivider = !isLast,
                    )
                    if (confirmRemove) {
                        ConfirmDialog(
                            title = "Remove this link?",
                            body = "“${link.a_member_name} ↔ ${link.b_member_name ?: "?"}” will no longer be linked across the two families.",
                            confirmLabel = "Remove link",
                            destructive = true,
                            busy = busy,
                            error = error,
                            onConfirm = { act(onSuccess = { confirmRemove = false }) { repo.api.removeLink(link.id) } },
                            onDismiss = { dismiss { confirmRemove = false } },
                        )
                    }
                }
                // They proposed; my side confirms by picking one of my people.
                link.b_family_id == fid -> {
                    var confirmDismiss by remember(link.id) { mutableStateOf(false) }
                    Column(Modifier.fillMaxWidth()) {
                        MutedText("They want to link “${link.a_member_name}” to one of your people:")
                        ReadFactSection(members.readFact(), "your people", onRetry = { refresh++ }) { myList ->
                            var chosen by remember(link.id) { mutableStateOf(link.suggested_member_id) }
                            var confirmLink by remember(link.id) { mutableStateOf(false) }
                            val person = myList.find { it.id == chosen }
                            ChipRow(myList.map { it.id to it.display_name }, chosen ?: "", enabled = !busy) { chosen = it }
                            Button(enabled = person != null && !busy, onClick = { error = null; confirmLink = true }) { Text("Confirm") }
                            if (confirmLink && person != null) {
                                ConfirmDialog(
                                    title = "Link “${link.a_member_name}” to “${person.display_name}”?",
                                    body = connectionScopeText(ConnectionScopeStage.LINK, otherFamilyName),
                                    confirmLabel = "Confirm link",
                                    busy = busy,
                                    error = error,
                                    onConfirm = { act(onSuccess = { confirmLink = false }) { repo.api.confirmLink(link.id, MemberLinkConfirm(person.id)) } },
                                    onDismiss = { dismiss { confirmLink = false } },
                                )
                            }
                        }
                        OutlinedButton(enabled = !busy, onClick = { confirmDismiss = true }) {
                            Text("Dismiss", color = MaterialTheme.colorScheme.error)
                        }
                    }
                    if (confirmDismiss) {
                        ConfirmDialog(
                            title = "Dismiss this link request?",
                            body = "“${link.a_member_name}” will no longer be waiting for your confirmation.",
                            confirmLabel = "Dismiss request",
                            destructive = true,
                            busy = busy,
                            error = error,
                            onConfirm = { act(onSuccess = { confirmDismiss = false }) { repo.api.removeLink(link.id) } },
                            onDismiss = { dismiss { confirmDismiss = false } },
                        )
                    }
                }
                // I proposed; waiting for them.
                else -> {
                    var confirmCancelLink by remember(link.id) { mutableStateOf(false) }
                    RowItem(
                        title = link.a_member_name,
                        subtitle = "Waiting for them to confirm",
                        trailing = {
                            OutlinedButton(enabled = !busy, onClick = { confirmCancelLink = true }) {
                                Text("Cancel", color = MaterialTheme.colorScheme.error)
                            }
                        },
                        showDivider = !isLast,
                    )
                    if (confirmCancelLink) {
                        ConfirmDialog(
                            title = "Cancel this link?",
                            body = "“${link.a_member_name}” will no longer be waiting for the other family to confirm.",
                            confirmLabel = "Cancel link",
                            destructive = true,
                            busy = busy,
                            error = error,
                            onConfirm = { act(onSuccess = { confirmCancelLink = false }) { repo.api.removeLink(link.id) } },
                            onDismiss = { dismiss { confirmCancelLink = false } },
                        )
                    }
                }
            }
        }

        // Propose a new link: my person ↔ their person.
        val linkable = zipKnown(members.readFact(), candidates.readFact()) { ours, others -> ours to others }
        ReadFactSection(linkable, "who can be linked", onRetry = { refresh++ }) { (myList, theirList) ->
            if (myList.isNotEmpty() && theirList.isNotEmpty()) {
                MutedText("Link a person")
                MutedText("Your person")
                ChipRow(myList.map { it.id to it.display_name }, mine ?: "") { mine = it }
                MutedText("Their person")
                ChipRow(theirList.map { it.id to it.display_name }, theirs ?: "") { theirs = it }
                val mineRow = myList.find { it.id == mine }
                val theirsRow = theirList.find { it.id == theirs }
                Button(
                    enabled = mineRow != null && theirsRow != null && !busy,
                    onClick = { error = null; confirmPropose = true },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Propose link") }
                if (confirmPropose && mineRow != null && theirsRow != null) {
                    ConfirmDialog(
                        title = "Link “${mineRow.display_name}” to “${theirsRow.display_name}”?",
                        body = connectionScopeText(ConnectionScopeStage.LINK, otherFamilyName),
                        confirmLabel = "Propose link",
                        busy = busy,
                        error = error,
                        onConfirm = {
                            val request = MemberLinkPropose(mineRow.id, theirsRow.id)
                            act(onSuccess = { confirmPropose = false; mine = null; theirs = null }) { repo.api.proposeLink(connectionId, request) }
                        },
                        onDismiss = { dismiss { confirmPropose = false } },
                    )
                }
            }
        }
    }
}

/** Compact read-only "linked person" summary row: tone icon + name + status. */
@Composable
private fun LinkSummaryRow(icon: ImageVector, tint: Color, title: String, status: String) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Icon(icon, contentDescription = null, tint = tint, modifier = Modifier.size(18.dp))
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
            MutedText(status)
        }
    }
}

@Composable
private fun ConnHeader(c: ConnectionOut) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        GeneratedCircle(c.other_family_name, 32.dp)
        Text(c.other_family_name, fontWeight = FontWeight.Medium, modifier = Modifier.weight(1f))
    }
    MutedText(
        listOfNotNull(
            c.relationship_label,
            c.status.replaceFirstChar { it.uppercase() },
            // Provenance the DTO already carries — when was this connection accepted.
            c.created_at?.takeIf { c.status == "accepted" }?.let { "Since ${fmtDate(it)}" },
        ).joinToString(" · "),
    )
}

// What keeping a disconnected family's people could not keep.
// TWIN: web lib/disconnect.ts ↔ iOS Screens/ConnectionsScreen.swift. Change together.
internal fun keptNamesNote(family: String): String =
    "A name we can't read becomes \"Relative from $family\" until you change it."

/** Null when every family link came along. */
internal fun linksNotKeptMessage(count: Int): String? =
    if (count > 0) {
        "$count family ${if (count == 1) "link" else "links"} couldn't be kept. Check how the people in your tree are related."
    } else null

/** That message on the page a disconnect was made from. */
@Composable
internal fun LinksNotKeptNotice(message: String?) {
    message?.let { Text(it, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite }) }
}

/** End [connection] as the person saw it, for the family whose screen they used, and answer how many
 *  family links could not be kept. A request the other family sent is declined, never revoked.
 *  TWIN: web DisconnectDialog ↔ iOS `endConnection`. */
internal suspend fun endConnection(
    api: ApiService, familyId: String, connection: ConnectionOut, mode: String, revokeShares: Boolean,
): Int = withTimeout(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
    if (connection.status == "pending" && connection.direction == "incoming") {
        api.rejectConnection(connection.id)
        0
    } else api.revokeConnection(connection.id, familyId, connection.status, mode, revokeShares).relationships_not_kept
}

/**
 * Disconnect from another family — the ONE disconnect dialog (Connections and the Sharing overview).
 * Two independent choices: PRESERVE (copy their people into your tree as managed members so the
 * family history survives) or REMOVE (sever cleanly), and whether to also revoke the records you
 * shared with them. A request that was never accepted has nothing to keep or take back, so it gets a
 * plain confirm: decline one you received, cancel one you sent.
 * TWIN: web DisconnectDialog.tsx ↔ iOS Screens/ConnectionsScreen.swift. Change the copy together.
 */
@Composable
internal fun DisconnectDialog(
    connection: ConnectionOut,
    onDismiss: () -> Unit,
    onConfirm: (mode: String, revokeShares: Boolean) -> Unit,
    busy: Boolean = false,
    error: String? = null,
) {
    val family = connection.other_family_name
    if (connection.status == "pending") {
        val declining = connection.direction == "incoming"
        ConfirmDialog(
            title = if (declining) "Decline this connection request?" else "Cancel this connection request?",
            body = if (declining) {
                "$family will see that you declined. Declining doesn't change your tree or your records."
            } else {
                "You and $family haven't connected yet, so there's nothing to keep or remove. " +
                    "Cancelling the request doesn't change your tree or your records."
            },
            confirmLabel = if (declining) "Decline" else "Cancel request",
            dismissLabel = "Keep request",
            destructive = true,
            busy = busy,
            error = error,
            onConfirm = { onConfirm("remove", false) },
            onDismiss = onDismiss,
        )
        return
    }
    var mode by remember { mutableStateOf("preserve") }
    var revokeShares by remember { mutableStateOf(false) }
    val errorInView = remember { BringIntoViewRequester() }
    FormDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text("Disconnect from $family?") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                MutedText(
                    "You'll stop sharing a live family tree with $family. Choose what happens to " +
                        "their people in your tree and to the records you've shared with them.",
                )
                DisconnectHeading("Their people in your tree")
                DisconnectOption(
                    selected = mode == "preserve",
                    title = "Keep their people in my tree",
                    body = "Copy $family's relatives into your tree as managed people (names, " +
                        "demographics, and how they're related), so your family history survives. " +
                        keptNamesNote(family),
                    enabled = !busy,
                    onClick = { mode = "preserve" },
                )
                DisconnectOption(
                    selected = mode == "remove",
                    title = "Remove from my tree",
                    body = "Disconnect cleanly. Their people disappear from your tree; nothing is copied.",
                    enabled = !busy,
                    onClick = { mode = "remove" },
                )
                DisconnectHeading("Records you shared with $family")
                ToggleRow(
                    "Also revoke records you shared with $family",
                    revokeShares,
                    enabled = !busy,
                    onChange = { revokeShares = it },
                )
                MutedText("Records $family shared with you aren't affected — they stay until $family revokes them.")
                if (revokeShares) {
                    Text(
                        "This is permanent: $family loses access to every record you shared with them, " +
                            "and it can't be restored even if you reconnect. Leave this off to let them " +
                            "keep what you already shared.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.error,
                    )
                }
                DisconnectHeading("Emergency access")
                MutedText(
                    "If you've set up emergency access with $family, it ends in both directions: grants " +
                        "are switched off, pending requests are cancelled, and emergency report links " +
                        "already released stop working.",
                )
                // Reconnecting is a fresh start — surface it so "we reconnected but the tree is
                // empty" doesn't happen silently.
                MutedText(
                    "Reconnecting later starts a new connection: you'll re-link people, and " +
                        "records logged while disconnected aren't shared retroactively.",
                )
                error?.let {
                    // Below the long form the refusal would go unseen, so it scrolls itself into view and is spoken.
                    LaunchedEffect(it) { errorInView.bringIntoView() }
                    Text(
                        it,
                        color = MaterialTheme.colorScheme.error,
                        modifier = Modifier.bringIntoViewRequester(errorInView).semantics { liveRegion = LiveRegionMode.Polite },
                    )
                }
            }
        },
        confirmButton = {
            TextButton(enabled = !busy, onClick = { onConfirm(mode, revokeShares) }) {
                Text(
                    if (mode == "preserve") "Keep & disconnect" else "Disconnect",
                    color = if (mode == "remove" || revokeShares) MaterialTheme.colorScheme.error
                    else MaterialTheme.colorScheme.primary,
                )
            }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun DisconnectHeading(text: String) {
    Text(
        text,
        style = MaterialTheme.typography.titleSmall,
        color = MaterialTheme.colorScheme.onSurface,
        modifier = Modifier.padding(top = 4.dp).semantics { heading() },
    )
}

/** A selectable disconnect-mode card (preserve / remove). */
@Composable
private fun DisconnectOption(
    selected: Boolean,
    title: String,
    body: String,
    enabled: Boolean = true,
    onClick: () -> Unit,
) {
    androidx.compose.material3.OutlinedCard(
        enabled = enabled,
        onClick = onClick,
        modifier = Modifier.fillMaxWidth().semantics { this.selected = selected },
        border = androidx.compose.foundation.BorderStroke(
            1.dp,
            if (selected) MaterialTheme.colorScheme.primary
            else MaterialTheme.colorScheme.outlineVariant,
        ),
    ) {
        Column(Modifier.padding(12.dp)) {
            Text(title, fontWeight = FontWeight.Medium)
            MutedText(body)
        }
    }
}
