package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.outlined.Delete
import androidx.compose.material.icons.outlined.Shield
import androidx.compose.material3.Button
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.BreakGlassGrantCreate
import com.dossiermd.data.BreakGlassGrantOut
import com.dossiermd.data.BreakGlassGrantUpdate
import com.dossiermd.data.BreakGlassRequestCreate
import com.dossiermd.data.BreakGlassRequestOut
import com.dossiermd.data.ConnectionOut
import com.dossiermd.data.EmergencyContactKeyOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.OutwardShares
import com.dossiermd.data.Session
import com.dossiermd.data.errorDetailCode
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.security.OutwardSeal
import com.dossiermd.security.TnoCrypto
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import java.io.InterruptedIOException

/**
 * Break-glass emergency access, per accepted connection — the Android twin of the web
 * `components/BreakGlassPanel.tsx`. Two sides, mounted inside the accepted-connection card:
 * - Owner: grant a connected family the standing right to request an emergency copy of a
 *   person's chosen report sections, after a veto window, optionally including private
 *   (Tier-2) items — the explicit opt-in that is never silent.
 * - Grantee: see what you've been pre-authorised for, request it, and (after the window,
 *   if not vetoed) open the released report link.
 * Mounted only when `session.flag("break_glass")` is on.
 */
@Composable
fun BreakGlassPanel(repo: DossierMDRepository, session: Session, connection: ConnectionOut) {
    if (connection.status != "accepted") return
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    Row(
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Icon(
            Icons.Outlined.Shield,
            contentDescription = null,
            tint = toneColor(Tone.OCHRE),
            modifier = Modifier.size(16.dp),
        )
        SectionLabel("Emergency access")
    }
    OwnerGrants(repo, session, connection)
    // Keyed by family too: one person can open the same connection from either side, and a released
    // link held for one family must never show in the other. TWIN: web and iOS BreakGlassPanel.
    key(session.activeFamilyId, connection.id) { GranteeRequests(repo, session, connection) }
}

/** Owner side: admins list this connection's standing grants, add + remove them. Anyone else sees
 *  only the grants about their own person (the server filters) and may remove them. */
@Composable
private fun OwnerGrants(repo: DossierMDRepository, session: Session, connection: ConnectionOut) {
    val manage = canManage(session)
    val fid = session.activeFamilyId
    val sealedOwner = remember(fid) { OutwardShares.sealsOnDevice(fid) }
    val scope = rememberCoroutineScope()
    var refresh by remember { mutableStateOf(0) }
    var showGrant by remember { mutableStateOf(false) }
    // The grant whose edit form is open: Review on a grant that needs a person's approval.
    // Saving there is the new approval.
    var editing by remember { mutableStateOf<BreakGlassGrantOut?>(null) }
    var confirmDelete by remember { mutableStateOf<BreakGlassGrantOut?>(null) }
    // Retained across a failed refresh, as in GranteeRequests. `getOrNull().orEmpty()` rendered a
    // failed read as "nothing granted": offline, a Remove failed, its re-read failed, and the list
    // came back empty — the owner believed emergency access was revoked.
    val grantsState = scopedRead(identity = fid, refresh = refresh, retainOnRefreshFailure = true) {
        repo.api.breakGlassGrants(fid)
    }
    val grantsFailure = lastSettledError(grantsState, fid)
    val mine = grantsState.data.orEmpty().filter { it.connection_id == connection.id }
    // A failed Remove's line, beside the rows: the grant still stands.
    var removeError by remember(fid) { mutableStateOf<String?>(null) }
    // A save that stored the grant but could not prepare its copy (`EMERGENCY_COPY_NOT_PREPARED`).
    var grantNotice by remember(fid) { mutableStateOf<String?>(null) }
    if (!manage && mine.isEmpty() && grantsFailure == null && removeError == null) return
    // This family's own safety code (from the vault key this device holds) and the
    // contact family's (from the key the server names for the connection, shown on every row so
    // the two families can compare them out of band).
    val ownCode = remember(fid, sealedOwner) { if (sealedOwner) OutwardShares.ownSafetyCode(fid) else null }
    val contactKey = rememberContactKey(repo, fid, connection, wanted = sealedOwner && manage && mine.isNotEmpty())
    val contactCode = contactKey.code
    val context = LocalContext.current

    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(
            if (manage) "What ${connection.other_family_name} may request in an emergency" else BREAK_GLASS_ABOUT_YOU,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.weight(1f),
        )
        // Not until a read has answered: over a list nobody has seen, Grant invites a second grant
        // for someone who already has one. Twin of iOS OwnerGrants `grants.value != nil`.
        if (manage && grantsState.data != null) {
            OutlinedButton(onClick = { grantNotice = null; showGrant = true }) {
                Icon(Icons.Outlined.Shield, contentDescription = null, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(6.dp))
                Text("Grant")
            }
        }
    }

    if (grantsFailure != null) {
        SectionReadError(
            "Couldn't check the emergency access you've granted. Anything already granted still " +
                "stands — try again to see it.",
            onRetry = { refresh++ },
            checking = grantsState.loading,
        )
    }
    removeError?.let { WriteError(it) }
    grantNotice?.let { WriteError(it) }
    if (manage && ownCode != null) SafetyCodeBlock(ownCode, OutwardSharingCopy.SAFETY_CODE_OWN_HINT)

    mine.forEach { g ->
        Row(
            Modifier.fillMaxWidth().padding(vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Column(Modifier.weight(1f)) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text(
                        g.member_name ?: "Someone",
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.Medium,
                    )
                    if (g.include_private) PrivateChip()
                }
                MutedText(
                    "${if (g.sections.isNotEmpty()) "${g.sections.size} sections" else "all sections"}, " +
                        "after ${g.delay_hours}h",
                )
                // ADR-0061: a device-held family's grant releases the copy last prepared on a
                // device, so say how old it is (none / stale / as of).
                if (sealedOwner && g.active) MutedText(OutwardSharingCopy.ownerEmergencyLine(
                    g.snapshot_as_of?.let { runCatching { java.time.OffsetDateTime.parse(it).toInstant().toEpochMilli() }.getOrNull() },
                    System.currentTimeMillis(), { fmtDay(it) }, { fmtDateTime(java.time.Instant.ofEpochMilli(it).toString()) },
                ))
                if (sealedOwner && contactCode != null) {
                    MutedText("${OutwardSharingCopy.SAFETY_CODE_LABEL}: $contactCode")
                }
            }
            if (session.canEdit) IconButton(onClick = { confirmDelete = g }) {
                Icon(
                    Icons.Outlined.Delete,
                    contentDescription = "Remove emergency grant for ${g.member_name ?: "this person"}",
                )
            }
        }
        // Keys are made automatically only against settings a person approved; a
        // grant still waiting for keys needs its owner to look at it and save it again.
        val review = sealedOwner && g.active && remember(g, contactKey.answer) {
            OutwardShares.needsReview(
                g, fid, contactKey.answer, connection.other_family_id,
                com.dossiermd.data.EmergencyApprovalSeqs.remembered(context, session.me.id, g.id),
            )
        }
        if (review) {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                WriteError(OutwardSharingCopy.emergencyReviewRequired(g.member_name ?: "this person"), Modifier.weight(1f))
                // Only the grant's creator's device may set its keys.
                if (manage && g.can_set_keys) TextButton(onClick = { editing = g }) { Text(OutwardSharingCopy.EMERGENCY_REVIEW_ACTION) }
            }
        }
    }

    if (showGrant) {
        GrantDialog(
            repo = repo,
            session = session,
            connection = connection,
            // Every close re-reads: a Grant that got no answer may have committed (the server's
            // create is an upsert), and this list is not polled.
            onDismiss = { showGrant = false; refresh++ },
            onGranted = { notice -> grantNotice = notice; showGrant = false; refresh++ },
        )
    }
    editing?.let { g ->
        GrantDialog(
            repo = repo,
            session = session,
            connection = connection,
            existing = g,
            onDismiss = { editing = null; refresh++ },
            onGranted = { notice -> grantNotice = notice; editing = null; refresh++ },
        )
    }

    confirmDelete?.let { g ->
        AlertDialog(
            onDismissRequest = { confirmDelete = null },
            title = { Text("Remove this emergency grant?") },
            text = {
                Text(
                    "The family will no longer be able to request emergency access to this person. " +
                        "Any pending request is cancelled.",
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    // Said beside the rows, and re-read either way: `runCatching` said nothing, so
                    // the owner could not tell a Remove that failed from one that worked. The last
                    // failure goes on the tap, as iOS `remove()` does, not when the retry answers.
                    removeError = null
                    scope.launch {
                        try {
                            withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                                repo.api.deleteBreakGlassGrant(fid, g.id)
                            } ?: throw InterruptedIOException("remove grant timed out")
                            removeError = null
                        } catch (c: CancellationException) {
                            throw c
                        } catch (e: Exception) {
                            // No answer may still have removed it: say so, as iOS
                            // `formWriteFailureMessage` does — the re-read below settles which.
                            removeError = if (e is InterruptedIOException) {
                                UNCONFIRMED_WRITE_MESSAGE
                            } else if (breakGlassOff(e)) {
                                BREAK_GLASS_OFF_MESSAGE
                            } else {
                                friendlyWriteError(e, "Couldn't remove this grant — it still stands.")
                            }
                        }
                        refresh++
                    }
                    confirmDelete = null
                }) { Text("Remove", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = {
                TextButton(onClick = { confirmDelete = null }) { Text("Cancel") }
            },
        )
    }
}

/**
 * The emergency copy of a grant already saved ([prepare]: its keys and/or snapshot): null when it
 * was prepared, else `EMERGENCY_COPY_NOT_PREPARED` — the grant is saved but its copy is not, never
 * shown as a plain success. Cancellation and a settings mismatch propagate (the form says
 * `EMERGENCY_SETTINGS_MISMATCH` for the latter). TWIN: web `BreakGlassPanel` "not_prepared",
 * iOS `GrantDialog.saveSealed`.
 */
internal suspend fun emergencyCopyNotice(prepare: suspend () -> Unit): String? = try {
    prepare()
    null
} catch (c: CancellationException) {
    throw c
} catch (m: OutwardShares.EmergencySettingsMismatchException) {
    throw m
} catch (_: Exception) {
    OutwardSharingCopy.EMERGENCY_COPY_NOT_PREPARED
}

/**
 * The grantee's requests with each released one's link or sealed block as first seen: the server
 * sends them only in the answer that released them, so they are kept in [kept] (memory only, by
 * request id) and filled back in on later reads. The kept copy wins: after "Get a new link" the
 * list on screen may still carry the link that was replaced. A request no longer listed as released drops its
 * kept copy. TWIN: web `keptUrls`/`reconcileUrls`, iOS `keepReleases`.
 */
internal fun keepReleases(
    kept: MutableMap<String, BreakGlassRequestOut>,
    reqs: List<BreakGlassRequestOut>,
): List<BreakGlassRequestOut> {
    val released = reqs.filter { it.status == "released" }.map { it.id }.toSet()
    kept.keys.retainAll(released)
    return reqs.map { r ->
        if (r.status != "released") return@map r
        val prev = kept[r.id]
        val merged = r.copy(
            url = prev?.url ?: r.url?.takeIf { it.isNotBlank() }, emergency = prev?.emergency ?: r.emergency,
        )
        if (merged.url != null || merged.emergency != null) kept[r.id] = merged
        merged
    }
}

/** What the grantee's row for one person says or offers. TWIN: iOS `BreakGlassRow`, web `GranteeRequests`. */
internal enum class BreakGlassRow { UNKNOWN, OPEN, NO_COPY, LINK_LOST, PENDING, READY_FOR_ADMIN, REQUEST, ASK_ADMIN }

/**
 * The row for a person whose live (pending or released) request is [req]. [requestsKnown] is false
 * until the requests have been read once: a Request there could start a new veto window over a
 * report that is already released. A released request without a link this screen can open is
 * [BreakGlassRow.LINK_LOST]; only an owner or admin may request, or replace a link. A viewer's
 * read never releases, so a window that has passed waits for an admin. TWIN: iOS `breakGlassRow`.
 */
internal fun breakGlassRow(
    req: BreakGlassRequestOut?,
    requestsKnown: Boolean,
    canManage: Boolean,
    nowMs: Long = System.currentTimeMillis(),
): BreakGlassRow = when {
    !requestsKnown -> BreakGlassRow.UNKNOWN
    req?.status == "released" -> when {
        req.emergency != null ->
            if (req.emergency.snapshot == null) BreakGlassRow.NO_COPY else BreakGlassRow.OPEN
        // A server-supplied link opens only as https (the same guard as OAuth links).
        req.url?.let(::safeAuthorizeUrl) != null -> BreakGlassRow.OPEN
        else -> BreakGlassRow.LINK_LOST
    }
    req?.status == "pending" ->
        if (!canManage && instantMillis(req.veto_deadline)?.let { it <= nowMs } == true) BreakGlassRow.READY_FOR_ADMIN
        else BreakGlassRow.PENDING
    canManage -> BreakGlassRow.REQUEST
    else -> BreakGlassRow.ASK_ADMIN
}

/**
 * The newest link this screen still holds for a person whose latest request has nothing to open
 * here (waiting, no copy, or a link issued elsewhere): it may be the only way in. TWIN: iOS `earlierRelease`, web `earlier`.
 */
internal fun earlierRelease(reqs: List<BreakGlassRequestOut>, memberId: String): BreakGlassRequestOut? =
    reqs.firstOrNull {
        it.member_id == memberId && it.status == "released" &&
            breakGlassRow(it, requestsKnown = true, canManage = true) == BreakGlassRow.OPEN
    }

// TWIN: iOS Screens/BreakGlassPanel.swift (same names, copy), web BreakGlassPanel.tsx.
internal const val BREAK_GLASS_READY_FOR_ADMIN = "Ready — an owner or admin can open it."
internal const val BREAK_GLASS_ASK_ADMIN = "An owner or admin can request this."
/** The one 404 for a caller who may no longer act on this connection: it says nothing about the link. */
internal const val BREAK_GLASS_NO_ACCESS =
    "This connection has ended or your role has changed. Ask an owner or admin of your family."
internal const val BREAK_GLASS_NEW_LINK = "Get a new link"
internal const val BREAK_GLASS_REQUEST_AGAIN = "Request again"
internal const val BREAK_GLASS_REQUEST_FAILED = "Couldn't send the request — try again."
internal const val BREAK_GLASS_NEW_LINK_FAILED = "Could not get a new link."
internal const val BREAK_GLASS_NEW_LINK_UNCONFIRMED =
    "We couldn't confirm the new link. Press Get a new link again."
internal const val BREAK_GLASS_REPLACE_TITLE = "Get a new link?"
internal const val BREAK_GLASS_REPLACE_BODY =
    "The current link stops working for everyone who has it. The new one opens the same report and expires at the same time."
internal const val BREAK_GLASS_REPLACE_CANCEL = "Keep this link"
internal const val BREAK_GLASS_NOT_REPLACED =
    "A new link isn't available. The current one may still open. If it doesn't, request access again."
internal fun breakGlassEarlierLink(releasedOn: String?): String =
    releasedOn?.let { "Earlier link, released $it." } ?: "Earlier link."
internal fun breakGlassLinkIssued(releasedAt: String?): String =
    "Released${releasedAt?.let { " ${fmtDateTime(it)}" } ?: ""} — the one-time link was already issued."

/**
 * What a failed "Get a new link" says. Only a lost answer or a server failure is "unconfirmed":
 * the old link may already have stopped working, and asking again replaces it once more.
 * TWIN: iOS `breakGlassNewLinkFailure`.
 */
internal fun breakGlassNewLinkFailure(e: Throwable): String =
    breakGlassFailure(e, BREAK_GLASS_NEW_LINK_FAILED, BREAK_GLASS_NEW_LINK_UNCONFIRMED)

/**
 * What a failed emergency request says: the server's own reason when it refused, because a retry
 * cannot get past a refusal. TWIN: iOS `breakGlassRequestFailure`.
 */
internal fun breakGlassRequestFailure(e: Throwable): String =
    breakGlassFailure(e, BREAK_GLASS_REQUEST_FAILED, BREAK_GLASS_REQUEST_FAILED)

private fun breakGlassFailure(e: Throwable, failed: String, unconfirmed: String): String = when {
    breakGlassOff(e) -> BREAK_GLASS_OFF_MESSAGE
    e is retrofit2.HttpException && e.code() == 404 && errorDetailCode(e) == "connection not found" -> BREAK_GLASS_NO_ACCESS
    else -> reportRefusal(e)?.message
        ?: authRetryMessage(e)
        ?: if (passwordWriteOutcomeUnknown(e)) unconfirmed
        else friendlyWriteError(e, failed)
}

/** A safety code with its label and hint. */
@Composable
private fun SafetyCodeBlock(code: String, hint: String) {
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(
            OutwardSharingCopy.SAFETY_CODE_LABEL,
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text(
            code,
            style = MaterialTheme.typography.bodyLarge,
            fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace,
        )
        MutedText(hint)
    }
}

/** The contact key the server names for a connection, read ONCE for display: [answer] only
 *  when it belongs to the connection's other family as this device knows it, its safety [code]
 *  and the hex SHA-256 of that key ([sha256]) a human save must use. */
private class ContactKey(val answer: EmergencyContactKeyOut?, val code: String?, val sha256: String?, val failed: Boolean)

@Composable
private fun rememberContactKey(
    repo: DossierMDRepository,
    fid: String,
    connection: ConnectionOut,
    wanted: Boolean,
    retry: Int = 0,
): ContactKey {
    val state = scopedRead(identity = Triple(fid, connection.id, wanted), refresh = retry) {
        if (wanted) repo.api.emergencyContactKey(fid, connection.id) else null
    }
    val answer = state.data
    val code = answer?.let { OutwardShares.contactSafetyCode(it, connection.other_family_id) }
    return if (answer == null || code == null) {
        // A failed read, or an answer naming another family: nothing to show, nothing to save against.
        ContactKey(null, null, null, (wanted && state.error != null) || answer != null)
    } else {
        ContactKey(answer, code, OutwardSeal.contactKeySha256(TnoCrypto.b64uDecode(answer.pub_vault)), false)
    }
}

/** Grant dialog: whose profile, which sections (none = all), veto window, link validity,
 *  and the explicit "include private" opt-in (off by default). With [existing] it edits that
 *  grant (its person and connection fixed); for a device-held family saving makes the grant's
 *  next emergency keys against exactly what the person entered. */
@Composable
private fun GrantDialog(
    repo: DossierMDRepository,
    session: Session,
    connection: ConnectionOut,
    onDismiss: () -> Unit,
    /** Closes the dialog; the notice is `EMERGENCY_COPY_NOT_PREPARED` when the grant was saved
     *  but its copy was not prepared, else null. */
    onGranted: (notice: String?) -> Unit,
    existing: BreakGlassGrantOut? = null,
) {
    val fid = session.activeFamilyId
    val scope = rememberCoroutineScope()
    val sharing = rememberSharingAuth(repo, fid)
    val sealed = remember(fid) { OutwardShares.sealsOnDevice(fid) }
    var confirmEnd by remember { mutableStateOf(false) }
    // Saving over a grant whose released link goes beyond the new terms ends that link, so
    // the decision needs the grants as they are NOW: read on open, Save off until it lands. The
    // panel's list is not polled and may predate a release. Twin of iOS GrantDialog.
    var grantsRetry by remember { mutableStateOf(0) }
    val freshGrants by load(fid to grantsRetry) { repo.api.breakGlassGrants(fid) }
    var membersRetry by remember { mutableStateOf(0) }
    val membersState by load(fid to membersRetry) { repo.api.members(fid) }
    // Read-safe: the dialog shows a failed people read and keeps Save off.
    val members = membersState?.getOrNull().orEmpty()
    var memberId by remember(members) {
        mutableStateOf(existing?.member_id ?: members.firstOrNull { it.is_self }?.id ?: members.firstOrNull()?.id ?: "")
    }
    val sections = remember { mutableStateListOf<String>().apply { existing?.sections?.let(::addAll) } }
    var delayHours by remember { mutableStateOf((existing?.delay_hours ?: 24).toString()) }
    var expiresDays by remember { mutableStateOf((existing?.link_expires_days ?: 7).toString()) }
    var includePrivate by remember { mutableStateOf(existing?.include_private ?: false) }
    var busy by remember { mutableStateOf(false) }
    var grantError by remember { mutableStateOf<String?>(null) }
    var contactRetry by remember { mutableStateOf(0) }
    // Read once for display; the save makes keys only for this key.
    val contactKey = rememberContactKey(repo, fid, connection, wanted = sealed, retry = contactRetry)
    val owner = OutwardShares.GrantOwner(session.me.id, session.me.email)
    val context = LocalContext.current

    val nextSections = sections.filter { it in availableReportSections(session::operatorFlag) }
    val nextPrivate = includePrivate && members.firstOrNull { it.id == memberId }?.let(::privateNeedsSubject) != true
    val submit: () -> Unit = {
        busy = true
        grantError = null
        scope.launch {
            val picked = members.firstOrNull { it.id == memberId }
            val chosenSections = nextSections
            val delay = delayHours.toIntOrNull()?.coerceAtLeast(0) ?: 0
            val private = nextPrivate
            val expires = expiresDays.toIntOrNull()?.coerceAtLeast(1) ?: 7
            // What the person submitted: the keys are made only for exactly this.
            val submitted = OutwardShares.EmergencyApprovalSource.Submitted(
                existing?.member_id ?: memberId, existing?.connection_id ?: connection.id, delay, private,
                contactKey.sha256.orEmpty(),
            )
            var notice: String? = null
            try {
                if (existing == null) {
                    val grant = sharing.runSharing { stepUp ->
                        repo.api.createBreakGlassGrant(
                            fid,
                            BreakGlassGrantCreate(
                                member_id = memberId,
                                connection_id = connection.id,
                                sections = chosenSections,
                                delay_hours = delay,
                                include_private = private,
                                link_expires_days = expires,
                            ),
                            stepUp,
                        )
                    }
                    // ADR-0061: a device-held family's grant is created with no
                    // keys; this device makes its first epoch and copy now, only if
                    // the grant returned is the one submitted. Any other failure is
                    // said (`EMERGENCY_COPY_NOT_PREPARED`), never shown as success; the
                    // grant waits for keys (its row offers Review).
                    if (sealed) {
                        notice = emergencyCopyNotice {
                            OutwardShares.rekeyEmergencyGrant(repo.rawApi, fid, grant, owner,
                                repo.activeBaseUrl ?: throw IllegalStateException("no server"),
                                connection.other_family_id, submitted, context)
                            OutwardShares.refreshEmergencySnapshot(repo.rawApi, fid, grant.id, session.me.id, context)
                        }
                    }
                } else {
                    val update = BreakGlassGrantUpdate(
                        sections = chosenSections,
                        delay_hours = delay,
                        include_private = private,
                        link_expires_days = expires,
                    )
                    if (sealed) {
                        // One update carrying the settings and their new keys: the
                        // server refuses a changed delay or scope without them.
                        sharing.runSharing { stepUp ->
                            OutwardShares.rekeyEmergencyGrant(repo.rawApi, fid, existing, owner,
                                repo.activeBaseUrl ?: throw IllegalStateException("no server"),
                                connection.other_family_id, submitted, context, settings = update, stepUp = stepUp)
                        }
                        notice = emergencyCopyNotice {
                            OutwardShares.refreshEmergencySnapshot(repo.rawApi, fid, existing.id, session.me.id, context)
                        }
                    } else {
                        sharing.runSharing { stepUp -> repo.api.updateBreakGlassGrant(fid, existing.id, update, stepUp) }
                    }
                }
                // Inside the success branch. `onGranted()` used to run outside
                // any check, so a failed grant closed the dialog exactly like a
                // successful one and the owner believed access was granted.
                onGranted(notice)
            } catch (c: CancellationException) {
                throw c
            } catch (e: Exception) {
                grantError = if (e is OutwardShares.EmergencySettingsMismatchException) {
                    OutwardSharingCopy.EMERGENCY_SETTINGS_MISMATCH
                } else if (e is retrofit2.HttpException && errorDetailCode(e) == "include_private_subject_only") {
                    includePrivateSubjectOnly(picked?.display_name ?: "this person")
                } else grantFailureMessage(e)
            } finally {
                busy = false
            }
        }
    }

    if (confirmEnd) {
        AlertDialog(
            onDismissRequest = { confirmEnd = false },
            title = { Text(BREAK_GLASS_END_LINK_TITLE) },
            text = { Text(breakGlassEndLinkBody(connection.other_family_name)) },
            confirmButton = {
                TextButton(onClick = { confirmEnd = false; submit() }) {
                    Text(BREAK_GLASS_END_LINK_CONFIRM, color = MaterialTheme.colorScheme.error)
                }
            },
            dismissButton = { TextButton(onClick = { confirmEnd = false }) { Text(BREAK_GLASS_END_LINK_CANCEL) } },
        )
    }

    // FormDialog, not a bare AlertDialog: in the platform's wrap-content dialog width the two
    // floating-label fields below renegotiate that width forever, so the dialog never settled.
    FormDialog(
        onDismissRequest = onDismiss,
        confirmButton = {
            Button(
                // A device-held family's save needs the contact's key on screen first.
                enabled = memberId.isNotBlank() && !busy && freshGrants?.isSuccess == true &&
                    (!sealed || contactKey.sha256 != null),
                onClick = {
                    // Ask first when this save ends a released link. Twin of web/iOS GrantDialog.
                    when (
                        grantEndsReleasedLink(
                            freshGrants?.getOrNull(),
                            connection.id,
                            memberId,
                            BreakGlassTerms(nextSections, nextPrivate),
                        )
                    ) {
                        true -> confirmEnd = true
                        false -> submit()
                        null -> Unit
                    }
                },
            ) { Text(if (existing == null) "Grant access" else "Save") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text(if (existing == null) "Grant emergency access" else "Emergency access settings") },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                grantError?.let { WriteError(it) }
                // Same copy as the panel's read error (web/iOS twins).
                if (freshGrants?.isFailure == true) {
                    SectionReadError(
                        "Couldn't check the emergency access you've granted. Anything already granted still " +
                            "stands — try again to see it.",
                        onRetry = { grantsRetry++ },
                    )
                }
                MutedText(
                    "Let ${connection.other_family_name} request an emergency copy of a person's " +
                        "profile. You get a veto window before anything is released, and every " +
                        "request is recorded in your activity log.",
                )
                if (sealed) {
                    val code = contactKey.code
                    if (code != null) {
                        SafetyCodeBlock(code, OutwardSharingCopy.safetyCodeContactHint(connection.other_family_name))
                    } else if (contactKey.failed) {
                        SectionReadError(
                            "Couldn't load ${connection.other_family_name}'s safety code.",
                            onRetry = { contactRetry++ },
                        )
                    }
                }
                MutedText("Whose profile")
                // A failed read is not "nobody to grant access to". Twin of iOS GrantDialog.
                if (existing != null) {
                    Text(existing.member_name ?: "Someone", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
                } else if (membersState?.isFailure == true) {
                    SectionReadError(
                        "Couldn't load who you can grant access to.",
                        onRetry = { membersRetry++ },
                    )
                } else {
                    ChipRow(
                        members.map { it.id to (it.display_name + if (it.is_self) " (you)" else "") },
                        memberId,
                    ) { memberId = it }
                }
                MutedText("Sections")
                SectionChips(sections, availableReportSections(session::operatorFlag))
                MutedText("None selected = all sections.")
                field(delayHours, "Veto window (hours)") { delayHours = it.filter(Char::isDigit) }
                field(expiresDays, "Link valid (days)") { expiresDays = it.filter(Char::isDigit) }
                // Only the person a grant covers can include their own private records.
                val subjectOnly = members.firstOrNull { it.id == memberId }?.takeIf(::privateNeedsSubject)
                if (subjectOnly != null) MutedText(includePrivateSubjectOnly(subjectOnly.display_name))
                else ToggleRow("Include private items", includePrivate) { includePrivate = it }
                if (subjectOnly == null) MutedText(
                    "Off by default. When on, records and documents you marked private (Tier-2) " +
                        "are included in the emergency report. Genetic data is never included.",
                )
            }
        },
    )
}

/** Multi-select report-section chips (reuses the shared [REPORT_SECTIONS] twin —
 *  the share/break-glass variant that includes the documents-metadata section). */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SectionChips(selected: MutableList<String>, available: List<String>) {
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        // Only sections this unit's flags allow are offered.
        REPORT_SECTIONS.filter { (key, _) -> key in available }.forEach { (key, label) ->
            val on = selected.contains(key)
            FilterChip(
                selected = on,
                onClick = { if (on) selected.remove(key) else selected.add(key) },
                label = { Text(label) },
                leadingIcon = if (on) {
                    { Icon(Icons.Outlined.Check, contentDescription = null, modifier = Modifier.size(16.dp)) }
                } else {
                    null
                },
            )
        }
    }
}

/** The small red "incl. private" badge on a grant that carries Tier-2 items. */
@Composable
private fun PrivateChip() {
    Surface(
        color = MaterialTheme.colorScheme.errorContainer,
        contentColor = MaterialTheme.colorScheme.onErrorContainer,
        shape = RoundedCornerShape(6.dp),
    ) {
        Text(
            "incl. private",
            style = MaterialTheme.typography.labelSmall,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
        )
    }
}

/** Grantee side (any member): what the other family granted you + request/open-report. */
@Composable
private fun GranteeRequests(repo: DossierMDRepository, session: Session, connection: ConnectionOut) {
    val connectionId = connection.id
    val fid = session.activeFamilyId
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    var refresh by remember { mutableStateOf(0) }
    var poll by remember { mutableStateOf(0) }
    val manage = canManage(session)
    // One request or new link at a time on this connection.
    var sending by remember { mutableStateOf(false) }
    val sharing = rememberSharingAuth(repo, session.activeFamilyId)
    // A Request or a new link that failed, said under its row while that row stands for the same
    // request: by request id, or by person while there is none. Twin of iOS GranteeRequests.
    val requestErrors = remember(connectionId) { mutableStateMapOf<String, String>() }
    // A held link the person asked to replace, waiting for their confirmation: it may still work for
    // someone else. And the held links the server would not replace: only these offer a new request.
    var replacing by remember(connectionId) { mutableStateOf<BreakGlassRequestOut?>(null) }
    var notReplaced by remember(connectionId) { mutableStateOf(emptySet<String>()) }
    // A released device-held copy this device could not open (no family keys unlocked here).
    var emergencyOpenError by remember(connectionId) { mutableStateOf<String?>(null) }
    // Both retained across a failed refresh. `getOrNull().orEmpty()` used to turn one failed poll
    // into "nothing granted, nothing requested": the loop below exited on it and the whole section
    // — the countdown, the released link — vanished and did not come back.
    val availableState = scopedRead(
        identity = connectionId,
        refresh = refresh,
        retainOnRefreshFailure = true,
    ) { repo.api.availableBreakGlass(connectionId, fid) }
    val outgoingState = scopedRead(
        identity = connectionId,
        refresh = refresh to poll,
        retainOnRefreshFailure = true,
    ) { repo.api.breakGlassOutgoing(connectionId, fid) }
    val grants = availableState.data.orEmpty()
    // Released links and sealed blocks are sent once; kept in memory for this screen's life so a
    // later poll cannot drop a copy nobody has opened yet (TWIN: web `keptUrls`, iOS `keptReleases`).
    val keptReleases = remember(connectionId) { mutableMapOf<String, BreakGlassRequestOut>() }
    // Counts new links put straight into [keptReleases], so the rows show them.
    var newLinks by remember { mutableStateOf(0) }
    val reqs = remember(outgoingState.data, newLinks) { keepReleases(keptReleases, outgoingState.data.orEmpty()) }
    // From the last SETTLED reads, so the error line does not vanish while a poll is in flight.
    val availableFailure = lastSettledError(availableState, connectionId)
    val outgoingFailure = lastSettledError(outgoingState, connectionId)
    val failed = availableFailure != null || outgoingFailure != null

    // Poll the requests while one is pending so the released link appears when the window elapses
    // (mirrors the web's 30s refetchInterval, which refetches only this list), each poll armed only
    // after the last one settled ([SettledPoll]).
    val anyPending = reqs.any { it.status == "pending" }
    SettledPoll(outgoingState, wanted = anyPending, intervalMs = 30_000) { poll++ }

    if (grants.isEmpty() && reqs.isEmpty() && !failed) return

    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    MutedText("Emergency access ${connection.other_family_name} has granted you")
    if (failed) {
        SectionReadError(
            "Couldn't check emergency access just now. A request already made still stands — " +
                "try again to see where it is.",
            // Re-read unless every list that FAILED is already being re-read. The poll re-reads only
            // the requests, so a poll in flight must not swallow a retry of the grants.
            onRetry = {
                if ((availableFailure != null && !availableState.loading) ||
                    (outgoingFailure != null && !outgoingState.loading)
                ) refresh++
            },
            checking = (availableFailure == null || availableState.loading) &&
                (outgoingFailure == null || outgoingState.loading),
        )
    }

    fun request(memberId: String, errorKey: String) {
        sending = true
        requestErrors.remove(errorKey)
        // A failure is said under the row — `runCatching` left the button looking
        // as if nothing had been tapped — and the list is re-read either way: an
        // answer that was lost may still have created the request.
        scope.launch {
            try {
                withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    repo.api.requestBreakGlass(connectionId, fid, BreakGlassRequestCreate(memberId))
                } ?: throw InterruptedIOException("break-glass request timed out")
            } catch (c: CancellationException) {
                throw c
            } catch (e: Exception) {
                requestErrors[errorKey] = breakGlassRequestFailure(e)
            } finally {
                sending = false
            }
            refresh++
        }
    }

    // Replace a lost or dead one-time link: same scope and expiry, and the old link stops working. The
    // answer goes straight into the kept releases. Never through [keepReleases], which reads its
    // list as every release that still stands and would drop the other people's links.
    fun newLink(req: BreakGlassRequestOut, held: Boolean) {
        sending = true
        requestErrors.remove(req.id)
        scope.launch {
            try {
                val fresh = sharing.runSharing { stepUp -> repo.api.reissueBreakGlass(connectionId, req.id, fid, stepUp) }
                keptReleases[req.id] = fresh
                newLinks++
                notReplaced = notReplaced - req.id
                if (emergencyOpenError == req.id) emergencyOpenError = null
                if (breakGlassRow(fresh, requestsKnown = true, canManage = true) == BreakGlassRow.LINK_LOST) {
                    requestErrors[req.id] = BREAK_GLASS_NEW_LINK_FAILED
                }
            } catch (c: CancellationException) {
                throw c
            } catch (e: Exception) {
                // The one refusal does not say the held link is dead (a sealed copy still opens
                // after its owner made new keys): the row keeps it and offers a new request.
                val failure = breakGlassNewLinkFailure(e)
                if (held && failure == REPORT_UNAVAILABLE_MESSAGE) notReplaced = notReplaced + req.id
                else requestErrors[req.id] = failure
            } finally {
                sending = false
            }
        }
    }

    /** The one tap that opens a released copy. */
    fun openReport(req: BreakGlassRequestOut) {
        emergencyOpenError = null
        // ADR-0061: a device-held family's copy opens with a key made HERE from the
        // released shares, at the tap, straight into the browser's URL fragment. With the
        // sealed block present, only that device-built URL is used, never the server's.
        val url = if (req.emergency != null) runCatching {
            OutwardShares.contactReleaseUrl(session.activeFamilyId, connection.other_family_id, req.grant_id, req.emergency)
        }.getOrNull() else req.url?.let(::safeAuthorizeUrl)
        if (url != null) openInBrowser(context, url)
        else emergencyOpenError = req.id
    }

    grants.forEach { g ->
        val req = reqs.firstOrNull {
            it.member_id == g.member_id && (it.status == "pending" || it.status == "released")
        }
        val row = breakGlassRow(req, requestsKnown = outgoingState.data != null, canManage = manage)
        val errorKey = req?.id ?: g.member_id
        // What Open report opens: this request's link, or an earlier one while this one has none.
        val opens = if (row == BreakGlassRow.OPEN) req
            else if (req != null) earlierRelease(reqs, g.member_id) else null
        // Not while something is being sent, nor while the list is re-read: the retained rows do
        // not have a new request in them yet, and nothing said the first tap was still going.
        val canRequest = !sending && !outgoingState.loading
        Row(
            Modifier.fillMaxWidth().padding(vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Column(Modifier.weight(1f)) {
                Text(
                    g.member_name ?: "Someone",
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.Medium,
                )
                MutedText(
                    "${if (g.sections.isNotEmpty()) "${g.sections.size} sections" else "all"}, " +
                        "${g.delay_hours}h delay",
                )
            }
            if (opens != null) {
                TextButton(onClick = { openReport(opens) }) { Text("Open report") }
            } else if (row == BreakGlassRow.REQUEST) {
                OutlinedButton(enabled = canRequest, onClick = { request(g.member_id, errorKey) }) { Text("Request") }
            }
        }
        // An older release than the row's own, so it says how old: it may not be the latest record.
        if (opens != null && opens.id != req?.id) MutedText(breakGlassEarlierLink(opens.released_at?.let { fmtDate(it) }))
        BreakGlassRowNote(row, req, connection)
        val held = row == BreakGlassRow.OPEN
        if ((held || row == BreakGlassRow.LINK_LOST) && manage && req != null) {
            val refused = held && req.id in notReplaced
            if (refused) WriteError(BREAK_GLASS_NOT_REPLACED)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(enabled = !sending, onClick = { if (held) replacing = req else newLink(req, held = false) }) {
                    Text(BREAK_GLASS_NEW_LINK)
                }
                if (!held || refused) {
                    OutlinedButton(enabled = canRequest, onClick = { request(g.member_id, errorKey) }) { Text(BREAK_GLASS_REQUEST_AGAIN) }
                }
            }
        }
        if (held || row == BreakGlassRow.LINK_LOST || row == BreakGlassRow.REQUEST) requestErrors[errorKey]?.let { WriteError(it) }
        if (opens != null && emergencyOpenError == opens.id) WriteError(EMERGENCY_OPEN_FAILED)
    }

    replacing?.let { req ->
        AlertDialog(
            onDismissRequest = { replacing = null },
            title = { Text(BREAK_GLASS_REPLACE_TITLE) },
            text = { Text(BREAK_GLASS_REPLACE_BODY) },
            confirmButton = {
                TextButton(onClick = { replacing = null; newLink(req, held = true) }) { Text(BREAK_GLASS_NEW_LINK) }
            },
            dismissButton = { TextButton(onClick = { replacing = null }) { Text(BREAK_GLASS_REPLACE_CANCEL) } },
        )
    }

    // The rows above hang off the grants, so while those have never been read a released report
    // has no row to sit in: show the live requests by name until they are.
    if (availableState.data == null) reqs.forEach { r ->
        val row = breakGlassRow(r, requestsKnown = true, canManage = manage)
        if ((r.status != "released" && r.status != "pending") || row == BreakGlassRow.LINK_LOST) return@forEach
        Row(
            Modifier.fillMaxWidth().padding(vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Text(
                r.member_name ?: "Someone",
                Modifier.weight(1f),
                style = MaterialTheme.typography.bodyMedium,
                fontWeight = FontWeight.Medium,
            )
            if (row == BreakGlassRow.OPEN) TextButton(onClick = { openReport(r) }) { Text("Open report") }
        }
        BreakGlassRowNote(row, r, connection)
        if (emergencyOpenError == r.id) WriteError(EMERGENCY_OPEN_FAILED)
    }

    reqs.filter { it.status == "vetoed" || it.status == "cancelled" }.forEach { r ->
        MutedText(
            "Request for ${r.member_name ?: "this person"} was " +
                "${if (r.status == "vetoed") "declined" else "withdrawn"}.",
        )
    }
}

/** The line under a grantee's row: where its request stands, in web's words. */
@Composable
private fun BreakGlassRowNote(row: BreakGlassRow, req: BreakGlassRequestOut?, connection: ConnectionOut) {
    val note = when (row) {
        BreakGlassRow.OPEN -> req?.released_at?.takeIf { req.emergency != null }
            ?.let { OutwardSharingCopy.emergencyReleasedNote(fmtDate(it)) }
        BreakGlassRow.NO_COPY -> OutwardSharingCopy.emergencyNoneContact(connection.other_family_name)
        BreakGlassRow.LINK_LOST -> breakGlassLinkIssued(req?.released_at)
        BreakGlassRow.PENDING -> "Pending until ${fmtDateTime(req?.veto_deadline)}"
        BreakGlassRow.READY_FOR_ADMIN -> BREAK_GLASS_READY_FOR_ADMIN
        BreakGlassRow.ASK_ADMIN -> BREAK_GLASS_ASK_ADMIN
        BreakGlassRow.UNKNOWN, BreakGlassRow.REQUEST -> null
    }
    note?.let { MutedText(it) }
}

/**
 * Owner-side page-level card: pending emergency-access requests you can still veto during
 * the window. Mounted once on the Connections screen (admins: all; members: those about their own person). Twin of the web
 * `IncomingBreakGlassCard`.
 */
@Composable
fun IncomingBreakGlassCard(repo: DossierMDRepository, session: Session) {
    val fid = session.activeFamilyId
    var refresh by remember { mutableStateOf(0) }
    val reqState = scopedRead(identity = fid, refresh = refresh, retainOnRefreshFailure = true) {
        repo.api.breakGlassRequests(fid)
    }
    // Requests whose Decline the server answered with `released`: kept on the card, saying so.
    var tooLate by remember(fid) { mutableStateOf(emptySet<String>()) }
    // Requests a Decline was sent for and the server has not confirmed: added when it is sent,
    // removed only on `vetoed`/`cancelled`. So a Decline that failed in ANY way — a `released`
    // answer, its deadline, the transport, a 5xx — keeps a row the release then overtakes.
    // Twin of iOS `declineErrors` in `incomingBreakGlassRows`.
    var declineUnconfirmed by remember(fid) { mutableStateOf(emptySet<String>()) }
    val pending = incomingBreakGlassRows(reqState.data.orEmpty(), declineUnconfirmed)
    // From the last SETTLED read: with no rows retained, the error card IS the card, and it used to
    // vanish for the up-to-20 s every re-check took.
    val readFailure = lastSettledError(reqState, fid)

    // Always wanted, not a derived `anyPending`. A derived key is
    // not a latch: one failed poll emptied `pending`, the `while` exited, and nothing restarted
    // it — so the only Decline control in the app vanished mid-session and did not come back.
    // Always polling also covers the case this card never handled: a request that ARRIVES while
    // the screen is already open. Each poll is armed only after the last one settled.
    SettledPoll(reqState, wanted = true, intervalMs = 30_000) { refresh++ }

    // A failed read is not "no requests". The row below says "Releases <deadline>
    // unless you decline" — doing nothing releases — so rendering the ordinary connections list
    // with no card, no error and no hint a check was attempted is a dead end on a privacy
    // control. (The notification and the persistent Emergency-access row remain independent
    // signals; this is not "records are silently released".)
    val readError: @Composable () -> Unit = {
        SectionReadError(
            "Couldn't check for emergency-access requests. If one is open, its veto window " +
                "is still running.",
            onRetry = { refresh++ },
            checking = reqState.loading,
        )
    }
    if (readFailure != null && pending.isEmpty()) {
        SectionCard("Emergency access requests") { readError() }
        return
    }

    if (pending.isEmpty()) return

    SectionCard("Emergency access requests") {
        // A failed POLL keeps the rows it last saw — and their Decline — under the error: the card
        // used to swap them for the error alone until a poll succeeded again.
        if (readFailure != null) readError()
        pending.forEach { r ->
            val veto = rememberFormWrite(r.id)
            // The re-read says released, or — while that re-read failed and the row is still the
            // pending one — the veto's own answer did. Twin of iOS `tooLate` on the row.
            val late = r.status == "released" || r.id in tooLate
            val decline = {
                veto.run(
                    DECLINE_FAILED_MESSAGE,
                    write = {
                        declineUnconfirmed = declineUnconfirmed + r.id
                        try {
                            // A 200 is not a decline: on a request that is no longer pending the
                            // veto is a no-op answering the status it holds ([declineOutcome]).
                            declineOutcome(repo.api.vetoBreakGlassRequest(fid, r.id).status)?.let { failure ->
                                if (failure == DECLINE_TOO_LATE_MESSAGE) tooLate = tooLate + r.id
                                throw IllegalStateException(failure)
                            }
                            declineUnconfirmed = declineUnconfirmed - r.id
                        } finally {
                            // Re-read after every Decline, answered or not, as iOS `decline` does:
                            // only the server's list says whether it is still pending.
                            refresh++
                        }
                    },
                ) {}
            }
            Row(
                Modifier.fillMaxWidth().padding(vertical = 2.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Column(Modifier.weight(1f)) {
                    Text(
                        "${r.requester_family_name ?: "A connected family"} requested emergency " +
                            "access to ${r.member_name ?: "someone"}",
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.Medium,
                    )
                    val timing = if (late) {
                        "Released${r.released_at?.let { " " + fmtDateTime(it) } ?: ""}."
                    } else {
                        "Releases ${fmtDateTime(r.veto_deadline)} unless you decline."
                    }
                    MutedText(
                        (if (r.include_private) "Includes private items. " else "") + timing +
                            (r.reason?.let { " — \"$it\"" } ?: ""),
                    )
                }
                // Nothing is left to decline once it released, and nothing to retry. A viewer may
                // see a request about themself, but the server refuses their veto.
                if (!late && session.canEdit) {
                    OutlinedButton(enabled = !veto.busy, onClick = decline) {
                        Text(if (veto.busy) "Declining…" else "Decline")
                    }
                }
            }
            if (late) WriteError(DECLINE_TOO_LATE_MESSAGE)
            // PERSISTENT, with its own retry — not a transient snackbar. The old code was
            // `runCatching { … }; refresh++`, so a failed Decline on a flaky connection showed
            // nothing at all and the 30-second poll repainted the row looking exactly as before.
            // The owner believed they had declined; at the deadline the server released a medical
            // report, optionally including Tier-2 private items. A toast that has already gone is
            // not enough when the cost of a missed retry is an unintended disclosure.
            // One line for every failure, as iOS `declineBreakGlass`: FormWriteState's generic
            // copy said "…your details are still here" offline, which means nothing on a veto,
            // and the veto is idempotent on the server, so Try again is safe even after a timeout.
            if (!late && session.canEdit && veto.error != null) {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    WriteError(DECLINE_FAILED_MESSAGE, Modifier.weight(1f))
                    TextButton(enabled = !veto.busy, onClick = decline) { Text("Try again") }
                }
            }
        }
    }
}

/** A released device-held emergency copy this device could not open: its family keys are not
 *  unlocked here (ADR-0061). */
internal const val EMERGENCY_OPEN_FAILED = OutwardSharingCopy.EMERGENCY_OPEN_FAILED

/** Open a released report link in the browser. */
private fun openInBrowser(context: android.content.Context, url: String) {
    runCatching {
        context.startActivity(
            android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse(url)),
        )
    }
}

/** What a failed Decline leaves on its row: a veto that did not land means the request is still
 *  running toward its release. Twin of iOS `DECLINE_FAILED_MESSAGE` (BreakGlassPanel.swift). */
internal const val DECLINE_FAILED_MESSAGE = "Couldn't decline — the request is still pending."

/** What a Decline that came too late leaves on its row: the grantee had already retrieved the
 *  report, so the veto changed nothing. Twin of iOS `DECLINE_TOO_LATE_MESSAGE` (BreakGlassPanel.swift). */
internal const val DECLINE_TOO_LATE_MESSAGE = "This request was already released — it could not be declined."

/**
 * What a Decline's row must say, from the status the server answered with — null when it declined.
 * A 200 is not a decline: the server's veto on a request that is no longer pending is a no-op that
 * answers with the stored status, `released` when the grantee already retrieved the report. So null
 * only for `vetoed` or `cancelled` (its grant was withdrawn first: nothing will be released either),
 * [DECLINE_TOO_LATE_MESSAGE] for `released`, and "still pending" otherwise — a missing status
 * included. Twin of iOS `declineBreakGlass` (BreakGlassPanel.swift); web ConnectionsPage.tsx.
 */
internal fun declineOutcome(status: String?): String? = when (status) {
    "vetoed", "cancelled" -> null
    "released" -> DECLINE_TOO_LATE_MESSAGE
    else -> DECLINE_FAILED_MESSAGE
}

/** The owner card's rows: every request still pending, plus a released one whose Decline the
 *  server never confirmed ([declineUnconfirmed] — any failure, not only a `released` answer).
 *  Listing pending only, that one vanished on the next read exactly as a Decline that worked
 *  does. Twin of iOS `incomingBreakGlassRows` (BreakGlassPanel.swift); web ConnectionsPage.tsx. */
internal fun incomingBreakGlassRows(
    requests: List<BreakGlassRequestOut>,
    declineUnconfirmed: Set<String>,
): List<BreakGlassRequestOut> = requests.filter {
    it.status == "pending" || (it.status == "released" && it.id in declineUnconfirmed)
}

/**
 * The line a failed Grant shows. With no answer — its deadline, no network, or a proxy's 5xx
 * ([OfflinePolicy.isUnreachable]) — it may have committed (the server's create is an upsert), so it
 * must not read as "that failed, press it again"; closing the dialog re-reads the list, which says
 * whether it landed. Otherwise DossierMD's own reason. Twin of iOS `grantFailureMessage`
 * (BreakGlassPanel.swift), same copy.
 */
internal fun grantFailureMessage(e: Throwable): String =
    if (breakGlassOff(e)) BREAK_GLASS_OFF_MESSAGE
    else if (e is InterruptedIOException || OfflinePolicy.isUnreachable(e) || passwordWriteOutcomeUnknown(e)) {
        "We couldn't confirm whether access was granted. Close this and check the list before granting again."
    } else {
        friendlyWriteError(e, "Couldn't grant access")
    }

// The server enforces the break_glass flag with 404 "feature not available"; never retried.
// Only the covered person may include their private records; they can see, decline and
// remove emergency access about themselves. TWIN: iOS Screens/BreakGlassPanel.swift (same names, copy).
const val BREAK_GLASS_OFF_MESSAGE = "Emergency access is turned off."
const val BREAK_GLASS_ABOUT_YOU = "Emergency access about you"
internal fun breakGlassOff(e: Throwable): Boolean =
    e is retrofit2.HttpException && e.code() == 404 && errorDetailCode(e) == "feature not available"
internal fun includePrivateSubjectOnly(name: String) = "Only $name can include their private records."
/** A person with their own login that is not the caller's: only they can include their private records. */
internal fun privateNeedsSubject(member: com.dossiermd.data.MemberDto): Boolean = member.user_id != null && !member.is_self
