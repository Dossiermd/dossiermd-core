package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.*
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.PillShape
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import retrofit2.HttpException
import java.time.Duration
import java.time.Instant

private const val SHARING_OVERVIEW_FRAME_TAG = "sharing-overview-frame"
private const val SHARING_OVERVIEW_LOADING_BODY_TAG = "sharing-overview-loading-body"
private const val SHARING_OVERVIEW_LOADING_COUNT_TAG = "sharing-overview-loading-count"
private const val SHARING_OVERVIEW_LOADING_ACTIVE_TAG = "sharing-overview-loading-active-card"
private const val SHARING_OVERVIEW_LOADING_CLOSED_TAG = "sharing-overview-loading-closed-row"
private const val SHARING_POLICY_FRAME_TAG = "sharing-policy-frame"
private const val SHARING_POLICY_LOADING_BODY_TAG = "sharing-policy-loading-body"
private const val SHARING_POLICY_LOADING_CARD_TAG = "sharing-policy-loading-card"
private const val SHARING_POLICY_LOADING_INTRO_TAG = "sharing-policy-loading-intro"
private const val SHARING_POLICY_LOADING_TOGGLE_TAG = "sharing-policy-loading-toggle"

/**
 * "Not opened yet" / "Opened once" / "Opened N times" — one wording for a link's view
 * count everywhere it's shown, replacing the unpluralised "1 views" that appeared on closed
 * rows alongside "Opened N times" elsewhere on the same screen.
 */
internal fun shareViewsLabel(count: Int): String = when {
    count <= 0 -> "Not opened yet"
    count == 1 -> "Opened once"
    else -> "Opened $count times"
}

/**
 * "N days left" / "N hours left" inside 30 days of an ACTIVE link's expiry, else the absolute
 * date — a bare "Expires <date>" carries no urgency. Falls back to the absolute date
 * when [expiresAtIso] doesn't parse as an instant (e.g. a date-only string with no time
 * component) — never worse than before, only more urgent when the data supports it.
 */
internal fun activeExpiryLabel(expiresAtIso: String, now: Instant = Instant.now()): String {
    val instant = runCatching { Instant.parse(expiresAtIso) }.getOrNull()
        ?: return "Expires ${fmtDate(expiresAtIso)}"
    val remaining = Duration.between(now, instant)
    if (remaining.isNegative || remaining.toDays() >= 30) return "Expires ${fmtDate(expiresAtIso)}"
    val days = remaining.toDays()
    if (days >= 1) return "$days day${if (days == 1L) "" else "s"} left"
    val hours = remaining.toHours()
    return if (hours >= 1) "$hours hour${if (hours == 1L) "" else "s"} left" else "Less than an hour left"
}

private class SharingOwnerLease(var active: Boolean = true)

/** Reuse the existing rows locally; the API never sends a new share-item kind.
 *  Twin: ios/DossierMD/Screens/SharingScreen.swift sharingAccessItems. */
internal fun sharingAccessItems(overview: SharesOverview): List<ShareOverviewItem> =
    (overview.items + overview.report_schedules.map { schedule ->
        ShareOverviewItem(
            kind = "report_schedule",
            id = schedule.id,
            title = schedule.title,
            subtitle = "Scheduled report · ${schedule.cadence.replaceFirstChar { it.uppercase() }} · " +
                "To ${schedule.recipient_email} · Set up by ${schedule.created_by_name ?: "Deleted account"}" +
                // A paused row (e.g. for section review) says why; an older server omits
                // `active` and lists active rows only. Twin: web SharingAccessCard.
                // A policy pause stores the raw `policy_denied`; show the policy-denied copy instead.
                // What the row SAYS — an older server's row without `active` reads
                // "Status unknown", never active. Twin: web SharingAccessCard scheduleState.
                when (scheduleStateOf(schedule.active)) {
                    "paused" -> " · Paused"
                    "unknown" -> " · Status unknown"
                    else -> ""
                } +
                (schedule.last_status?.takeIf { schedule.active == false && it.isNotBlank() }
                    ?.let { " · ${policyDeniedMessage(it) ?: it}" } ?: ""),
            created_at = schedule.created_at,
            password_protected = schedule.password_protected,
            schedule_state = scheduleStateOf(schedule.active),
        )
    }).sortedByDescending { it.created_at }

/** active | paused | unknown from a schedule's optional `active`. Twin: web SharingAccessCard,
 *  iOS Screens/SharingScreen.swift scheduleStateOf. */
internal fun scheduleStateOf(active: Boolean?): String = when (active) {
    true -> "active"
    false -> "paused"
    null -> "unknown"
}

/** A paused schedule has nothing left to pause (resuming needs a fresh review), so it offers no
 *  Pause. Every other row keeps its existing action. Twin: web SharingAccessCard, iOS. */
internal fun offersAccessAction(item: ShareOverviewItem): Boolean =
    !(item.kind == "report_schedule" && item.schedule_state == "paused")

/** Whether this caller is offered Revoke (or Pause) on an ACTIVE row, mirroring the server: a
 *  document/report link follows its per-caller `can_revoke` (its creator, or an owner/admin —
 *  null from an older server, which let any member revoke), a schedule any editor, and a
 *  connection or record share an owner/admin. Twin: web SharingAccessCard `canRevoke`, iOS
 *  Screens/SharingScreen.swift canRevokeAccess. */
internal fun canRevokeAccess(item: ShareOverviewItem, canEdit: Boolean, canManage: Boolean): Boolean = when {
    !offersAccessAction(item) -> false
    item.kind == "document_link" || item.kind == "report_link" -> canEdit && item.can_revoke != false
    item.kind == "report_schedule" -> canEdit
    else -> canManage
}

/** The action a selected row offers (detail pane/dialog): Revoke/Pause while active ([canRevokeAccess]), else "Clear
 *  from history", which stays an owner/admin action. (iOS has no row detail; its past rows keep Clear.) */
internal fun offersRowAction(item: ShareOverviewItem, canEdit: Boolean, canManage: Boolean): Boolean =
    if (item.status == "active") canRevokeAccess(item, canEdit, canManage) else canManage

/** The revoke confirm's error line: a refused link (`link_revoke_forbidden`) says the
 *  server's own sentence and is not offered again; any other failure is retried on its own. */
internal fun revokeFailureMessage(failed: Int, refusal: String?): String? = listOfNotNull(
    refusal,
    if (failed > 0) "$failed revocation${if (failed == 1) "" else "s"} failed. Retry only these remaining items." else null,
).joinToString(" ").ifEmpty { null }

/** Sharing & access: the primary "Share with a doctor" entry → external grants and schedules →
 *  "Logins and invitations" (the canonical [FamilyAccessInventory]) → automatic family sharing.
 *  TWIN: iOS Screens/SharingScreen.swift ↔ web pages/SharingPage.tsx. */
@Composable
fun SharingScreen(
    repo: DossierMDRepository,
    session: Session,
    onBack: (() -> Unit)? = null,
    onOpenPerson: (String) -> Unit = {},
    onOpenHelp: () -> Unit = {},
    onOpenSecurity: () -> Unit = {},
    // The app always passes it: "Private by default" is a family setting, saved like Settings' own.
    vm: MainViewModel? = null,
) {
    val familyId = session.activeFamilyId
    val manageable = canManage(session)
    val callbacks = SharingCallbacks(onOpenPerson, onOpenHelp, onOpenSecurity, vm)
    key(repo, repo.tokens.refreshOwner()?.generation, session.me.id, familyId, session.role, manageable) {
        SharingAuthorizationOwner(repo, session, manageable, onBack, callbacks)
    }
}

private class SharingCallbacks(
    val onOpenPerson: (String) -> Unit,
    val onOpenHelp: () -> Unit,
    val onOpenSecurity: () -> Unit,
    val vm: MainViewModel?,
)

private suspend fun <T> sharingOwnedRequest(
    onAuthorizationError: (Throwable) -> Boolean,
    request: suspend () -> T,
): T = try {
    request().also { currentCoroutineContext().ensureActive() }
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    currentCoroutineContext().ensureActive()
    onAuthorizationError(error)
    throw error
}

@Composable
private fun SharingAuthorizationOwner(
    repo: DossierMDRepository,
    session: Session,
    manageable: Boolean,
    onBack: (() -> Unit)?,
    callbacks: SharingCallbacks,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableIntStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn("Shared links", intro = "Review access outside this family", onBack = onBack, titleVariant = ScreenTitleVariant.PROMINENT) {
            ListReadError(
                title = "Shared access could not be loaded",
                description = "Access to shared links was rejected. Try again before showing protected sharing details.",
                error = rejection.first,
                attemptedAt = rejection.second,
                onRetry = {
                    authorizationFailure = null
                    authorizationGeneration++
                },
            )
        }
        return
    }

    key(authorizationGeneration) {
        val claimedGeneration = authorizationGeneration
        val lease = remember { SharingOwnerLease() }
        DisposableEffect(lease) { onDispose { lease.active = false } }
        val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
            val rejected = OfflinePolicy.isSessionRejected(error)
            if (rejected && lease.active && claimedGeneration == authorizationGeneration) {
                lease.active = false
                authorizationFailure = error to System.currentTimeMillis()
            }
            rejected
        }
        SharingProtectedContent(
            repo,
            session,
            manageable,
            claimedGeneration,
            rejectIfUnauthorized,
            onBack,
            callbacks,
        )
    }
}

@Composable
private fun SharingProtectedContent(
    repo: DossierMDRepository,
    session: Session,
    manageable: Boolean,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
    onBack: (() -> Unit)?,
    callbacks: SharingCallbacks,
) {
    val familyId = session.activeFamilyId
    val scope = rememberCoroutineScope()
    // The doctor flow is opened only by its button and mints nothing by itself.
    var doctorOpen by remember { mutableStateOf(false) }
    var overviewRefresh by remember { mutableIntStateOf(0) }
    var policyRefresh by remember { mutableIntStateOf(0) }
    var overviewUserRefreshRevision by remember { mutableStateOf<Int?>(null) }
    var policyUserRefreshRevision by remember { mutableStateOf<Int?>(null) }
    var policyOpen by remember { mutableStateOf(false) }
    val owner = listOf(
        repo,
        session.me.id,
        familyId,
        session.role,
        manageable,
        authorizationGeneration,
    )
    val overviewState = scopedRead(
        identity = listOf(owner, "sharing-overview"),
        refresh = overviewRefresh + SharingRefresh.version,
        retainOnRefreshFailure = true,
    ) {
        sharingOwnedRequest(onAuthorizationError) { repo.api.sharesOverview(familyId) }
    }
    val policyState = if (policyOpen) {
        scopedRead(
            identity = listOf(owner, "sharing-policy"),
            refresh = policyRefresh,
            retainOnRefreshFailure = true,
        ) {
            sharingOwnedRequest(onAuthorizationError) { repo.api.sharingPolicy(familyId) }
        }
    } else null
    LaunchedEffect(overviewState.loading, overviewState.attemptedAt) {
        if (!overviewState.loading && overviewUserRefreshRevision == overviewRefresh) {
            overviewUserRefreshRevision = null
        }
    }
    LaunchedEffect(policyState?.loading, policyState?.attemptedAt) {
        if (policyState?.loading == false && policyUserRefreshRevision == policyRefresh) {
            policyUserRefreshRevision = null
        }
    }

    var selectedId by rememberSaveable(
        repo,
        session.me.id,
        familyId,
        session.role,
        manageable,
        authorizationGeneration,
    ) { mutableStateOf<String?>(null) }
    var pending by remember { mutableStateOf<List<ShareOverviewItem>>(emptyList()) }
    var clearPending by remember { mutableStateOf<ShareOverviewItem?>(null) }
    var clearAll by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var actionError by remember { mutableStateOf<String?>(null) }
    var notKept by remember { mutableStateOf<String?>(null) }
    var disconnectFor by remember { mutableStateOf<ConnectionOut?>(null) }
    var cancelRequestFor by remember { mutableStateOf<ConnectionOut?>(null) }
    val tokenGeneration = remember { repo.tokens.refreshOwner()?.generation }
    val lease = remember { SharingOwnerLease() }
    DisposableEffect(lease) { onDispose { lease.active = false } }
    fun currentConnectionOwner() = lease.active && manageable &&
        repo.tokens.refreshOwner()?.generation == tokenGeneration
    fun canDispatchConnectionAction() = currentConnectionOwner() && !OfflineState.offline

    // Twins: iOS SharingAccessContent ↔ web SharingAccessCard / DisconnectDialog.
    // Connectivity gates dispatch, not owned result cleanup. Retire confirmations offline;
    // scopedRead re-reads access when OfflineState announces recovery, without replaying writes.
    // Resolve overview IDs against the current connection;
    // accepted connections always use the canonical preserve/remove choices.
    fun connectionAction(id: String, cancelPending: Boolean = false) {
        if (busy || !canDispatchConnectionAction()) return
        busy = true
        actionError = null
        scope.launch {
            var writeStarted = false
            try {
                kotlinx.coroutines.withTimeout(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    val connection = sharingOwnedRequest(onAuthorizationError) {
                        repo.api.connections(familyId)
                    }.firstOrNull { it.id == id }
                    if (canDispatchConnectionAction()) {
                        when (connection?.status) {
                            "accepted" -> { cancelRequestFor = null; disconnectFor = connection }
                            "pending" -> if (cancelPending) {
                                writeStarted = true
                                sharingOwnedRequest(onAuthorizationError) { repo.api.revokeConnection(connection.id) }
                                if (currentConnectionOwner()) { cancelRequestFor = null; overviewRefresh++ }
                            } else cancelRequestFor = connection
                            else -> {
                                cancelRequestFor = null
                                actionError = "This connection is no longer active."
                                overviewRefresh++
                            }
                        }
                    }
                }
            } catch (failure: kotlinx.coroutines.TimeoutCancellationException) {
                if (currentConnectionOwner()) {
                    actionError = if (writeStarted) UNCONFIRMED_WRITE_MESSAGE else "Couldn't load this connection. Try again."
                    if (writeStarted) { cancelRequestFor = null; overviewRefresh++ }
                }
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                if (currentConnectionOwner()) {
                    if (writeStarted && passwordWriteOutcomeUnknown(failure)) {
                        actionError = UNCONFIRMED_WRITE_MESSAGE
                        cancelRequestFor = null; overviewRefresh++
                    } else actionError = friendlyWriteError(failure, "Couldn't load this connection. Try again.")
                }
            } finally { if (lease.active) busy = false }
        }
    }
    fun requestRevoke(items: List<ShareOverviewItem>) {
        if (busy || OfflineState.offline) return
        actionError = null
        val connection = items.singleOrNull()?.takeIf { it.kind == "connection" }
        if (connection != null) connectionAction(connection.id)
        else pending = items.filter { it.kind != "connection" }
    }
    val allItems = overviewState.data?.let(::sharingAccessItems).orEmpty()
    val selectedItem = allItems.firstOrNull { it.id == selectedId }
    LaunchedEffect(overviewState.data, selectedId) {
        if (overviewState.data != null && selectedId != null && selectedItem == null) {
            selectedId = null
        }
    }

    suspend fun revoke(item: ShareOverviewItem) {
        sharingOwnedRequest(onAuthorizationError) {
            when (item.kind) {
                // A refused link revoke refuses that one action; [revokeLinkRequest] keeps
                // its 403 from reading as access withdrawn for the whole screen.
                "document_link" -> revokeLinkRequest { repo.api.revokeShareLink(familyId, item.id) }
                "report_link" -> revokeLinkRequest { repo.api.deleteReportLink(familyId, item.id) }
                "report_schedule" -> repo.api.updateReportSchedule(
                    familyId, item.id, ReportScheduleUpdate(active = false),
                )
                "record_share" -> {
                    val response = repo.api.revokeRecordShare(familyId, item.id)
                    if (!response.isSuccessful) throw HttpException(response)
                }
                else -> kotlin.error("Unsupported share kind")
            }
        }
    }

    val staleOverview = overviewState.data != null && overviewState.error != null
    val stalePolicy = policyState?.let { it.data != null && it.error != null } == true
    val staleAt = listOfNotNull(
        overviewState.succeededAt.takeIf { staleOverview },
        policyState?.succeededAt.takeIf { stalePolicy },
    ).minOrNull()
    val refreshing =
        (overviewUserRefreshRevision == overviewRefresh && overviewState.data != null && overviewState.loading) ||
            (policyUserRefreshRevision == policyRefresh &&
                policyState?.let { it.data != null && it.loading } == true)
    val twoPane = isTwoPane()
    val activePublicLinks = overviewState.data?.items.orEmpty().filter {
        it.kind in setOf("document_link", "report_link") && it.status == "active"
    }
    val closedPublicLinks = overviewState.data?.items.orEmpty().filter {
        it.kind in setOf("document_link", "report_link") && it.status != "active"
    }
    val activeSchedules = overviewState.data?.report_schedules.orEmpty().size
    val overviewIntro = if (overviewState.data == null) "Review access outside this family"
    else "${activePublicLinks.size + activeSchedules} active · ${closedPublicLinks.size} expired or revoked"
    val listPane: @Composable () -> Unit = {
        ScreenColumn(
            "Shared links",
            intro = overviewIntro,
            onBack = onBack,
            titleVariant = ScreenTitleVariant.PROMINENT,
            trailing = if (manageable && activePublicLinks.isNotEmpty()) {
                {
                    TextButton(
                        enabled = !busy && !OfflineState.offline,
                        onClick = {
                            if (!busy && !OfflineState.offline) {
                                actionError = null
                                pending = activePublicLinks
                            }
                        },
                        modifier = Modifier.semantics {
                            contentDescription = "Revoke all active links"
                        },
                    ) { Text("Revoke all") }
                }
            } else null,
            onRefresh = {
                if (!overviewState.loading) {
                    val revision = overviewRefresh + 1
                    overviewUserRefreshRevision = revision
                    overviewRefresh = revision
                }
                if (policyOpen && policyState?.loading == false) {
                    val revision = policyRefresh + 1
                    policyUserRefreshRevision = revision
                    policyRefresh = revision
                }
            },
            refreshing = refreshing,
            banner = staleAt?.let { succeededAt ->
                {
                    RetainedDataBanner(
                        titlePrefix = "Showing shared access from",
                        description = "The refresh failed. The access below is the last result we loaded; this check did not create or revoke access.",
                        succeededAt = succeededAt,
                        onRetry = {
                            if (staleOverview && !overviewState.loading) {
                                val revision = overviewRefresh + 1
                                overviewUserRefreshRevision = revision
                                overviewRefresh = revision
                            }
                            if (stalePolicy && policyState?.loading == false) {
                                val revision = policyRefresh + 1
                                policyUserRefreshRevision = revision
                                policyRefresh = revision
                            }
                        },
                    )
                }
            },
        ) {
            if (manageable && OfflineState.offline) MutedText("Connect to revoke access or change sharing settings.")
            // 1. The primary doctor action (editors; a viewer cannot prepare a report).
            AccessKindNote("reports")
            if (session.canEdit) {
                Button(
                    onClick = { doctorOpen = true },
                    modifier = Modifier.fillMaxWidth().testTag("doctor.entry"),
                ) { Text(DoctorSharingCopy.ENTRY) }
            }
            // 2. External grants and scheduled reports.
            AccessKindNote("schedules")
            AccessKindNote("connections")
            SharingAccessCard(
                overviewState = overviewState,
                manageable = manageable,
                editable = session.canEdit,
                busy = busy,
                twoPane = twoPane,
                selectedId = selectedId,
                onSelected = { selectedId = it.id },
                onRevoke = ::requestRevoke,
                onClearAll = {
                    if (!busy && !OfflineState.offline) {
                        actionError = null
                        clearAll = true
                    }
                },
                onReload = { overviewRefresh++ },
            )
            if (disconnectFor == null && cancelRequestFor == null && pending.isEmpty()) {
                actionError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            }
            LinksNotKeptNotice(notKept)
            // 3. Logins and invitations — the same canonical rows and mutations as Users.
            FamilyAccessInventory(
                repo,
                session,
                onOpenPerson = callbacks.onOpenPerson,
                onOpenHelp = callbacks.onOpenHelp,
                onOpenSecurity = callbacks.onOpenSecurity,
            )
            // 4. Privacy defaults (read lazily, only once opened).
            TextButton(onClick = { policyOpen = !policyOpen }) {
                Text(if (policyOpen) "Hide automatic sharing" else "Automatic family sharing")
            }
            if (policyOpen && policyState != null) {
                SharingPolicyCard(
                    repo,
                    familyId,
                    manageable,
                    policyState,
                    onAuthorizationError,
                    privateByDefault = { callbacks.vm?.let { PrivateByDefaultSetting(it, session, manageable, policyRefresh) } },
                ) { policyRefresh++ }
            }
        }
    }
    val detailPane: @Composable () -> Unit = {
        if (selectedItem == null) {
            CentredState {
                Text("Select shared access", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            SharingMetadataDetail(
                selectedItem,
                offersRowAction(selectedItem, session.canEdit, manageable),
                busy,
            ) {
                actionError = null
                if (selectedItem.status == "active") requestRevoke(listOf(selectedItem))
                else clearPending = selectedItem
            }
        }
    }
    if (twoPane) ListDetailLayout(list = listPane, detail = detailPane) else listPane()
    if (doctorOpen) DoctorSharingFlow(repo, session, preset = null, onDismiss = { doctorOpen = false })

    if (!twoPane && selectedItem != null) {
        SharingMetadataDialog(
            selectedItem,
            offersRowAction(selectedItem, session.canEdit, manageable),
            onDismiss = { selectedId = null },
        ) {
            selectedId = null
            actionError = null
            if (selectedItem.status == "active") requestRevoke(listOf(selectedItem))
            else clearPending = selectedItem
        }
    }
    disconnectFor?.let { connection ->
        DisconnectDialog(
            connection = connection, busy = busy, error = actionError,
            onDismiss = { if (!busy) disconnectFor = null },
            onConfirm = { mode, revokeShares ->
                if (!busy && canDispatchConnectionAction()) {
                    busy = true
                    actionError = null
                    notKept = null
                    scope.launch {
                        try {
                            val ended = kotlinx.coroutines.withTimeout(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                                sharingOwnedRequest(onAuthorizationError) {
                                    repo.api.revokeConnection(connection.id, mode, revokeShares)
                                }
                            }
                            if (currentConnectionOwner()) {
                                notKept = linksNotKeptMessage(ended.relationships_not_kept)
                                disconnectFor = null; overviewRefresh++
                            }
                        } catch (failure: kotlinx.coroutines.TimeoutCancellationException) {
                            if (currentConnectionOwner()) {
                                actionError = UNCONFIRMED_WRITE_MESSAGE
                                disconnectFor = null
                                overviewRefresh++
                            }
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (failure: Exception) {
                            if (currentConnectionOwner()) {
                                // Twins: iOS connectionFailure ↔ web DisconnectDialog.onError.
                                // A lost response may follow commit; re-read, never replay.
                                if (passwordWriteOutcomeUnknown(failure)) {
                                    actionError = UNCONFIRMED_WRITE_MESSAGE
                                    disconnectFor = null; overviewRefresh++
                                } else actionError = friendlyWriteError(failure, "Couldn't disconnect. Try again.")
                            }
                        } finally { if (lease.active) busy = false }
                    }
                }
            },
        )
    }
    cancelRequestFor?.let { connection ->
        ConfirmDialog(
            title = "Cancel this connection request?",
            body = "The request to ${connection.other_family_name} will be cancelled.",
            confirmLabel = "Cancel request", destructive = true,
            busy = busy, error = actionError,
            onConfirm = { connectionAction(connection.id, cancelPending = true) },
            onDismiss = { if (!busy) cancelRequestFor = null },
        )
    }
    if (pending.isNotEmpty()) {
        FormDialog(
            onDismissRequest = { if (!busy) pending = emptyList() },
            title = {
                Text(
                    if (pending.all { it.kind == "report_schedule" }) "Pause scheduled reports?"
                    else if (pending.size == 1) "Revoke access?"
                    else "Revoke ${pending.size} active links?",
                )
            },
            text = {
                Column {
                    pending.forEach { Text(it.title, style = MaterialTheme.typography.titleSmall) }
                    if (OfflineState.offline) MutedText("Connect to revoke access.")
                    Text(
                        if (pending.all { it.kind == "report_schedule" }) {
                            "Future report emails will stop. Previously sent links remain active until they expire or are revoked."
                        } else {
                            "Future access through these links or shares will stop. Existing downloaded copies remain outside this control. Connected families are unchanged."
                        },
                    )
                    actionError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                }
            },
            confirmButton = {
                TextButton(enabled = !busy && !OfflineState.offline, onClick = {
                    if (busy || OfflineState.offline) return@TextButton
                    val targets = pending.toList()
                    busy = true
                    actionError = null
                    scope.launch {
                        val failed = mutableListOf<ShareOverviewItem>()
                        var refusal: String? = null
                        try {
                            targets.forEach { item ->
                                try {
                                    revoke(item)
                                } catch (cancelled: CancellationException) {
                                    throw cancelled
                                } catch (refused: LinkRevokeRefused) {
                                    refusal = refused.message
                                } catch (failure: Exception) {
                                    if (OfflinePolicy.isSessionRejected(failure)) return@launch
                                    failed += item
                                }
                            }
                            pending = failed
                            actionError = revokeFailureMessage(failed.size, refusal)
                            overviewRefresh++
                        } finally {
                            busy = false
                        }
                    }
                }) { Text(if (pending.all { it.kind == "report_schedule" }) "Pause" else "Revoke") }
            },
            dismissButton = {
                TextButton(enabled = !busy, onClick = { pending = emptyList() }) {
                    Text("Keep access")
                }
            },
        )
    }
    if (clearAll || clearPending != null) {
        FormDialog(
            onDismissRequest = {
                if (!busy) {
                    clearAll = false
                    clearPending = null
                }
            },
            title = { Text("Clear closed history?") },
            text = {
                Column {
                    Text("This removes the selected closed sharing history from this view.")
                    if (OfflineState.offline) MutedText("Connect to clear sharing history.")
                    actionError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                }
            },
            confirmButton = {
                TextButton(enabled = !busy && !OfflineState.offline, onClick = {
                    if (busy || OfflineState.offline) return@TextButton
                    val clearEverything = clearAll
                    val itemId = clearPending?.id
                    busy = true
                    actionError = null
                    scope.launch {
                        try {
                            sharingOwnedRequest(onAuthorizationError) {
                                if (clearEverything) repo.api.clearShareHistory(familyId)
                                else repo.api.clearShareHistoryItem(
                                    familyId,
                                    checkNotNull(itemId),
                                )
                            }
                            clearAll = false
                            clearPending = null
                            overviewRefresh++
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (failure: Exception) {
                            if (!OfflinePolicy.isSessionRejected(failure)) {
                                actionError = friendlyWriteError(
                                    failure,
                                    "Couldn't clear history.",
                                )
                            }
                        } finally {
                            busy = false
                        }
                    }
                }) { Text("Clear history") }
            },
            dismissButton = {
                TextButton(enabled = !busy, onClick = {
                    clearAll = false
                    clearPending = null
                }) { Text("Keep history") }
            },
        )
    }
}

@Composable
private fun SharingAccessCard(
    overviewState: ScopedReadState<SharesOverview>,
    manageable: Boolean,
    editable: Boolean,
    busy: Boolean,
    twoPane: Boolean,
    selectedId: String?,
    onSelected: (ShareOverviewItem) -> Unit,
    onRevoke: (List<ShareOverviewItem>) -> Unit,
    onClearAll: () -> Unit,
    onReload: () -> Unit,
) {
    var connectionsOpen by remember { mutableStateOf(false) }
    val result: Result<SharesOverview>? = when {
        overviewState.data != null -> Result.success(overviewState.data)
        overviewState.error != null -> Result.failure(overviewState.error)
        else -> null
    }
    Box(Modifier.fillMaxWidth().testTag(SHARING_OVERVIEW_FRAME_TAG)) {
        ListState(
            state = result,
            empty = "No shared access.",
            loadingContent = { SharingOverviewLoading(result == null) },
            errorContent = { error ->
                ListReadError(
                    "Shared access could not be loaded",
                    "We could not check links and shared access. This check did not create or revoke access.",
                    error,
                    overviewState.attemptedAt,
                    onRetry = onReload,
                )
            },
            animateLoadingTransition = true,
        ) { overview ->
            val all = sharingAccessItems(overview)
            val links = all.filter { it.kind in setOf("document_link", "report_link", "report_schedule") }
            val active = links.filter { it.status == "active" }
            val closed = links.filter { it.status != "active" }
            fun rows(items: List<ShareOverviewItem>) = items.map { item ->
                RecordRow(
                    item.title,
                    listOfNotNull(
                        shareSubtitle(item),
                        legacyLinkReviewNote(item.kind == "report_link" && item.review_required),
                        item.expires_at?.let { "Expires ${fmtDate(it)}" },
                        item.access_count?.let { shareViewsLabel(it) },
                    ).joinToString(" · "),
                    RowTrail.Tag(
                        item.status.replaceFirstChar { it.uppercase() },
                        // Revoked (an owner's deliberate choice) reads distinctly from expired
                        // (simply lapsed) rather than sharing one muted tone.
                        when (item.status) {
                            "active" -> Tone.TEAL
                            "revoked" -> Tone.CLAY
                            else -> Tone.MUTED
                        },
                    ),
                    onClick = { onSelected(item) },
                    selected = if (twoPane) selectedId == item.id else null,
                )
            }
            Column(verticalArrangement = Arrangement.spacedBy(Space.cardGap)) {
                if (active.isNotEmpty()) {
                    Text(
                        "ACTIVE",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Card(
                        shape = CardShape,
                        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
                        border = androidx.compose.foundation.BorderStroke(
                            1.dp,
                            MaterialTheme.colorScheme.outlineVariant,
                        ),
                        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
                        modifier = Modifier.fillMaxWidth().testTag("active-shared-links-card"),
                    ) {
                        Column {
                            active.forEachIndexed { index, item ->
                                ActiveShareLinkCard(
                                    item,
                                    canRevokeAccess(item, editable, manageable) && !busy && !OfflineState.offline,
                                    if (twoPane) selectedId == item.id else null,
                                    onDetails = { if (!busy) onSelected(item) },
                                    onRevoke = { if (!busy) onRevoke(listOf(item)) },
                                )
                                if (index < active.lastIndex) {
                                    HorizontalDivider(
                                        modifier = Modifier.padding(horizontal = 16.dp),
                                        color = MaterialTheme.colorScheme.outlineVariant,
                                    )
                                }
                            }
                        }
                    }
                }
                RecordListBody(listOf(RecordSection("Closed", rows(closed))))
                if (active.isEmpty()) MutedText("No active public links.")
                val other = all.filter { it.kind !in setOf("document_link", "report_link", "report_schedule") }
                if (other.isNotEmpty()) {
                    TextButton(onClick = { connectionsOpen = !connectionsOpen }) {
                        Text(
                            if (connectionsOpen) "Hide other shared access"
                            else "Connected families and record shares",
                        )
                    }
                    if (connectionsOpen) {
                        RecordListBody(
                            listOf(RecordSection("Other shared access", rows(other))),
                        )
                    }
                }
                if (manageable && all.any { it.status != "active" }) {
                    TextButton(enabled = !busy && !OfflineState.offline, onClick = onClearAll) {
                        Text("Clear closed sharing history")
                    }
                }
            }
        }
    }
}

@Composable
private fun SharingMetadataDialog(
    item: ShareOverviewItem,
    manageable: Boolean,
    onDismiss: () -> Unit,
    onAction: () -> Unit,
) {
    FormDialog(
        onDismissRequest = onDismiss,
        title = { Text(item.title) },
        text = {
            Box(Modifier.verticalScroll(rememberScrollState())) {
                Column {
                    SharingMetadataBody(item)
                    if (manageable && OfflineState.offline) MutedText("Connect to revoke access or clear sharing history.")
                }
            }
        },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Done") } },
        dismissButton = if (manageable) {
            {
                TextButton(enabled = !OfflineState.offline, onClick = onAction) {
                    Text(if (item.kind == "report_schedule") "Pause" else if (item.status == "active") "Revoke" else "Clear from history")
                }
            }
        } else null,
    )
}

@Composable
private fun SharingMetadataDetail(
    item: ShareOverviewItem,
    manageable: Boolean,
    busy: Boolean,
    onAction: () -> Unit,
) {
    ScreenColumn(item.title, eyebrow = "Shared links", intro = "Access details") {
        SectionCard("Access details") { SharingMetadataBody(item) }
        if (manageable) {
            if (OfflineState.offline) MutedText("Connect to revoke access or clear sharing history.")
            OutlinedButton(
                enabled = !busy && !OfflineState.offline,
                onClick = onAction,
                modifier = Modifier.fillMaxWidth().heightIn(min = Space.hitTarget),
            ) {
                Text(if (item.kind == "report_schedule") "Pause" else if (item.status == "active") "Revoke" else "Clear from history")
            }
        }
    }
}

/** The compact dialog and wide detail pane deliberately render this one metadata body. */
@Composable
private fun SharingMetadataBody(item: ShareOverviewItem) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        item.subtitle?.let { subtitle ->
            if (item.kind == "report_link") {
                Text("Sections included", style = MaterialTheme.typography.titleSmall)
                shareScopeLabels(subtitle).forEach { Text(it) }
            } else Text(subtitle)
        }
        legacyLinkReviewNote(item.kind == "report_link" && item.review_required)?.let { Text(it) }
        Text("Status: ${item.status.replaceFirstChar { it.uppercase() }}")
        Text("Created ${fmtDate(item.created_at)}")
        item.expires_at?.let {
            Text(if (item.status == "active") activeExpiryLabel(it) else "Expired ${fmtDate(it)}")
        }
        item.last_accessed_at?.let { Text("Last opened ${fmtDate(it)}") }
        item.access_count?.let { Text(shareViewsLabel(it)) }
        if (item.kind in setOf("document_link", "report_link")) {
            Text(if (item.password_protected) "Password protected" else "No password required")
        }
    }
}

/** Public-link actions remain separate from the row's read-only metadata destination. */
@Composable
private fun ActiveShareLinkCard(
    item: ShareOverviewItem,
    canRevoke: Boolean,
    selected: Boolean?,
    onDetails: () -> Unit,
    onRevoke: () -> Unit,
) {
    val large = LocalDensity.current.fontScale >= 1.6f
    Card(
        shape = CardShape,
        colors = CardDefaults.cardColors(
            containerColor = if (selected == true) {
                MaterialTheme.colorScheme.secondaryContainer
            } else MaterialTheme.colorScheme.surface,
        ),
        border = null,
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .heightIn(min = 48.dp)
                    .clickable(onClick = onDetails)
                    .let { base ->
                        selected?.let { isSelected ->
                            base.semantics { this.selected = isSelected }
                        } ?: base
                    }
                    .padding(vertical = 4.dp),
                verticalArrangement = Arrangement.Center,
            ) {
                Text(item.title, style = MaterialTheme.typography.titleSmall)
                shareSubtitle(item)?.let {
                    Text(
                        it,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                legacyLinkReviewNote(item.kind == "report_link" && item.review_required)?.let {
                    Text(it, style = MaterialTheme.typography.bodySmall)
                }
                item.expires_at?.let {
                    // Every item here is active (this card only renders for the "Active" list),
                    // so this is the frame's own "N days/hours left" urgency.
                    Text(
                        activeExpiryLabel(it),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            val metadata: @Composable () -> Unit = {
                Column {
                    item.access_count?.let {
                        Text(
                            shareViewsLabel(it),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    item.last_accessed_at?.let {
                        Text(
                            "Last opened ${fmtDate(it)}",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            val revokeButton: @Composable () -> Unit = {
                if (canRevoke) {
                    OutlinedButton(
                        onClick = onRevoke,
                        shape = androidx.compose.foundation.shape.RoundedCornerShape(12.dp),
                        modifier = Modifier.semantics {
                            contentDescription = "${if (item.kind == "report_schedule") "Pause" else "Revoke"} ${item.title}"
                        },
                    ) { Text(if (item.kind == "report_schedule") "Pause" else "Revoke") }
                }
            }
            if (large) {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    metadata()
                    revokeButton()
                }
            } else {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    Box(Modifier.weight(1f)) { metadata() }
                    revokeButton()
                }
            }
        }
    }
}

// TWIN: web components/AutoSharingCard.tsx ↔ iOS Screens/SharingScreen.swift.
private val SHARE_UP_TO_OPTIONS = listOf(
    "1" to "1st-degree relatives",
    "2" to "Up to 2nd-degree",
    "3" to "Up to 3rd-degree",
)

/** Whether new entries start private. Read fresh with the card, since another admin may have changed
 *  it. A later read that fails keeps the control, so a save under way is not dropped, but locks it. */
@Composable
private fun PrivateByDefaultSetting(vm: MainViewModel, session: Session, manageable: Boolean, refresh: Int) {
    var retry by remember { mutableIntStateOf(0) }
    val planRead = rememberPlanRead(vm.repo, session, refresh + retry)
    val read = planRead.usage ?: return MutedText("Loading “Private by default”…")
    val usage = read.getOrNull()
    if (usage == null || planRead.usageRefreshFailed) {
        SectionReadError(sectionReadError("“Private by default”"), onRetry = { retry++ })
    }
    if (usage == null) return
    val control = rememberSettingsSave(vm, usage.default_private, family = true) { value ->
        // Also stops the receipt's "Try again" from writing over a value that could not be read.
        if (planRead.usageRefreshFailed) throw LocalWriteRefusal(sectionReadError("“Private by default”"))
        vm.saveFamilySetting(session.activeFamilyId, UnitUpdate(default_private = value), value) { it.default_private }.also {
            (vm.auth as? AuthState.LoggedIn)?.session?.takeIf { it.activeFamilyId == session.activeFamilyId }?.usage?.let(planRead::publishConfirmedUsage)
        }
    }
    ToggleRow(
        "Private by default",
        control.value,
        enabled = manageable && !planRead.usageRefreshFailed && control.phase != SavePhase.saving && !OfflineState.offline,
        subtitle = "New records & documents start as “Keep private” — never processed by tools or auto-shared.",
    ) { control.select(it) }
    SaveReceipt(control, "Private by default") { if (it) "On" else "Off" }
}

@Composable
private fun SharingPolicyCard(
    repo: DossierMDRepository,
    familyId: String,
    manageable: Boolean,
    policyState: ScopedReadState<SharingPolicyOut>,
    onAuthorizationError: (Throwable) -> Boolean,
    privateByDefault: @Composable () -> Unit,
    onReload: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val sharing = rememberSharingAuth(repo, familyId)
    var busy by remember { mutableStateOf(false) }
    var failure by remember { mutableStateOf<String?>(null) }
    val result: Result<SharingPolicyOut>? = when {
        policyState.data != null -> Result.success(policyState.data)
        policyState.error != null -> Result.failure(policyState.error)
        else -> null
    }
    Box(Modifier.fillMaxWidth().testTag(SHARING_POLICY_FRAME_TAG)) {
        ListState(
            state = result,
            empty = "Sharing settings are unavailable.",
            loadingContent = { SharingPolicyLoading(result == null) },
            errorContent = { error ->
                ListReadError(
                    "Sharing settings could not be loaded",
                    "We could not check automatic family sharing. Your settings were not changed.",
                    error,
                    policyState.attemptedAt,
                    onRetry = onReload,
                )
            },
            animateLoadingTransition = true,
        ) { policy ->
            SectionCard("Automatic family sharing") {
                failure?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                MutedText(
                    "When you log a hereditary condition, optionally share it (and send a gentle " +
                        "heads-up) to close relatives in connected families.",
                )
                if (manageable && OfflineState.offline) MutedText("Connect to change sharing settings.")
                fun save(updated: SharingPolicyUpdate) {
                    if (busy || OfflineState.offline) return
                    busy = true
                    failure = null
                    scope.launch {
                        try {
                            // A widening change asks for the sharing proof first.
                            sharingOwnedRequest(onAuthorizationError) {
                                sharing.runSharing { stepUp -> repo.api.updateSharingPolicy(familyId, updated, stepUp) }
                            }
                            onReload()
                        } catch (cancelled: CancellationException) {
                            throw cancelled
                        } catch (error: Exception) {
                            if (!OfflinePolicy.isSessionRejected(error)) {
                                failure = friendlyWriteError(
                                    error,
                                    "Couldn't save sharing settings.",
                                )
                            }
                        } finally {
                            busy = false
                        }
                    }
                }
                privateByDefault()
                ToggleRow(
                    "Auto-share hereditary records",
                    policy.enabled,
                    enabled = manageable && !busy && !OfflineState.offline,
                ) {
                    save(SharingPolicyUpdate(enabled = it))
                }
                ToggleRow(
                    "Only hereditary conditions",
                    policy.only_hereditary,
                    enabled = manageable && !busy && !OfflineState.offline,
                ) {
                    save(SharingPolicyUpdate(only_hereditary = it))
                }
                Text("Share up to", style = MaterialTheme.typography.bodyMedium)
                MutedText("How distant a relative can be.")
                ChipRow(
                    SHARE_UP_TO_OPTIONS,
                    policy.max_degree.toString(),
                    enabled = manageable && !busy && !OfflineState.offline,
                ) { save(SharingPolicyUpdate(max_degree = it.toInt())) }
                ToggleRow(
                    "Receive family-history alerts",
                    policy.receive_history_alerts,
                    enabled = manageable && !busy && !OfflineState.offline,
                ) {
                    save(SharingPolicyUpdate(receive_history_alerts = it))
                }
            }
        }
    }
}

@Composable
private fun SharingOverviewLoading(semanticsCurrent: Boolean) {
    val fill = MaterialTheme.colorScheme.surfaceVariant
    Column(
        Modifier
            .fillMaxWidth()
            .testTag(SHARING_OVERVIEW_LOADING_BODY_TAG)
            .semantics {
                if (semanticsCurrent) contentDescription = "Loading shared access"
            },
        verticalArrangement = Arrangement.spacedBy(Space.cardGap),
    ) {
        Box(
            Modifier
                .width(150.dp)
                .height(12.dp)
                .background(fill, PillShape)
                .testTag(SHARING_OVERVIEW_LOADING_COUNT_TAG),
        )
        Card(
            modifier = Modifier
                .fillMaxWidth()
                .height(118.dp)
                .testTag(SHARING_OVERVIEW_LOADING_ACTIVE_TAG),
            shape = CardShape,
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            border = androidx.compose.foundation.BorderStroke(
                1.dp,
                MaterialTheme.colorScheme.outlineVariant,
            ),
        ) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(9.dp)) {
                Box(Modifier.fillMaxWidth(.72f).height(14.dp).background(fill, PillShape))
                Box(Modifier.fillMaxWidth(.48f).height(10.dp).background(fill, PillShape))
                Spacer(Modifier.weight(1f))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Box(Modifier.width(82.dp).height(10.dp).background(fill, PillShape))
                    Box(Modifier.width(68.dp).height(32.dp).background(fill, PillShape))
                }
            }
        }
        Card(
            modifier = Modifier
                .fillMaxWidth()
                .height(64.dp)
                .testTag(SHARING_OVERVIEW_LOADING_CLOSED_TAG),
            shape = CardShape,
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            border = androidx.compose.foundation.BorderStroke(
                1.dp,
                MaterialTheme.colorScheme.outlineVariant,
            ),
        ) {
            Row(
                Modifier.fillMaxSize().padding(horizontal = 16.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                    Box(Modifier.fillMaxWidth(.72f).height(12.dp).background(fill, PillShape))
                    Box(Modifier.fillMaxWidth(.5f).height(9.dp).background(fill, PillShape))
                }
                Box(Modifier.width(54.dp).height(20.dp).background(fill, PillShape))
            }
        }
    }
}

@Composable
private fun SharingPolicyLoading(semanticsCurrent: Boolean) {
    val fill = MaterialTheme.colorScheme.surfaceVariant
    Column(
        Modifier
            .fillMaxWidth()
            .testTag(SHARING_POLICY_LOADING_BODY_TAG)
            .semantics {
                if (semanticsCurrent) contentDescription = "Loading sharing settings"
            },
    ) {
        Card(
            modifier = Modifier
                .fillMaxWidth()
                .testTag(SHARING_POLICY_LOADING_CARD_TAG),
            shape = CardShape,
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
            border = androidx.compose.foundation.BorderStroke(
                1.dp,
                MaterialTheme.colorScheme.outlineVariant,
            ),
        ) {
            Column(
                Modifier.padding(
                    horizontal = Space.cardPaddingH,
                    vertical = Space.cardPaddingV,
                ),
                verticalArrangement = Arrangement.spacedBy(Space.rowGap),
            ) {
                Box(
                    Modifier
                        .fillMaxWidth(.88f)
                        .height(30.dp)
                        .background(fill, PillShape)
                        .testTag(SHARING_POLICY_LOADING_INTRO_TAG),
                )
                repeat(3) { index ->
                    Row(
                        Modifier
                            .fillMaxWidth()
                            .heightIn(min = Space.hitTarget)
                            .testTag(SHARING_POLICY_LOADING_TOGGLE_TAG),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Box(
                            Modifier
                                .fillMaxWidth(if (index == 2) .58f else .68f)
                                .height(12.dp)
                                .background(fill, PillShape),
                        )
                        Box(Modifier.width(44.dp).height(24.dp).background(fill, PillShape))
                    }
                }
            }
        }
    }
}

/** Change the signed-in user's password (verifies the current one server-side). */
