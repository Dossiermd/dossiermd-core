package com.dossiermd.ui

import android.content.Context
import android.content.Intent
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.clickable
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.Alignment
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import androidx.core.content.FileProvider
import com.dossiermd.data.AuditEntryOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.HISTORY_PAGE_LIMIT
import com.dossiermd.data.Session
import com.dossiermd.data.historyPage
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.LazyCardRow
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.Tone
import com.google.gson.GsonBuilder
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import java.io.File
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.time.ZoneId

internal data class AuditFilter(val actor: String?, val query: String?, val start: String?, val end: String)

private class AuditOwnerLease {
    @Volatile var active: Boolean = true
}

private class AuditRequestTarget(
    val repo: DossierMDRepository,
    val familyId: String,
    val filter: AuditFilter,
    private val owner: AuditOwnerLease,
) {
    @Volatile var active: Boolean = true

    fun isCurrent(): Boolean = active && owner.active
}

internal fun auditLocalDay(timestamp: String, zone: ZoneId): LocalDate? =
    runCatching { Instant.parse(timestamp).atZone(zone).toLocalDate() }.getOrNull()

@Composable
fun AuditScreen(repo: DossierMDRepository, session: Session, now: () -> Instant = { Instant.now() },
    onExportJson: ((String) -> Unit)? = null, onBack: (() -> Unit)? = null) {
    key(repo, session.me.id, session.activeFamilyId, session.role) {
        AuditAuthorizationOwner(repo, session, now, onExportJson, onBack)
    }
}

@Composable
private fun AuditAuthorizationOwner(
    repo: DossierMDRepository,
    session: Session,
    now: () -> Instant,
    onExportJson: ((String) -> Unit)?,
    onBack: (() -> Unit)?,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn(
            "Activity log",
            intro = "Activity details are hidden until access is restored.",
            onBack = onBack,
        ) {
            ListReadError(
                title = "Could not load activity",
                description = "Access to the activity log was rejected. Retry before showing audit details again.",
                error = rejection.first,
                attemptedAt = rejection.second,
                onRetry = { authorizationFailure = null },
            )
        }
        return
    }

    key(authorizationGeneration) {
        val claimedGeneration = authorizationGeneration
        val ownerLease = remember { AuditOwnerLease() }
        DisposableEffect(ownerLease) {
            onDispose { ownerLease.active = false }
        }
        val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
            val rejected = OfflinePolicy.isSessionRejected(error)
            if (
                rejected &&
                ownerLease.active &&
                claimedGeneration == authorizationGeneration
            ) {
                ownerLease.active = false
                authorizationFailure = error to now().toEpochMilli()
                authorizationGeneration++
            }
            rejected
        }
        AuditContent(
            repo = repo,
            session = session,
            now = now,
            onExportJson = onExportJson,
            onBack = onBack,
            authorizationGeneration = claimedGeneration,
            ownerLease = ownerLease,
            onAuthorizationError = rejectIfUnauthorized,
        )
    }
}

private suspend fun <T> auditOwnedRequest(
    onAuthorizationError: (Throwable) -> Boolean,
    request: suspend () -> T,
): T = try {
    request()
} catch (cancelled: CancellationException) {
    throw cancelled
} catch (error: Exception) {
    onAuthorizationError(error)
    throw error
}

@Composable
private fun AuditContent(
    repo: DossierMDRepository,
    session: Session,
    now: () -> Instant,
    onExportJson: ((String) -> Unit)?,
    onBack: (() -> Unit)?,
    authorizationGeneration: Int,
    ownerLease: AuditOwnerLease,
    onAuthorizationError: (Throwable) -> Boolean,
) {
    // Defaults away from "Everyone": every read request also logs a key_unwrap/*_read row, so
    // the unfiltered log is dominated by that system noise and crowds out the events a person
    // actually did. "People" is one tap away from "Everyone" via the same chips.
    var actor by remember { mutableStateOf("people") }
    var search by remember { mutableStateOf("") }
    var query by remember { mutableStateOf("") }
    var range by remember { mutableStateOf(TimeRangeSel("all")) }
    var through by remember { mutableStateOf(now()) }
    var filtersOpen by remember { mutableStateOf(false) }
    var revision by remember { mutableStateOf(0) }
    var selectedEntryId by rememberSaveable(
        repo,
        session.me.id,
        session.activeFamilyId,
        session.role,
        authorizationGeneration,
    ) { mutableStateOf<String?>(null) }
    LaunchedEffect(search) {
        kotlinx.coroutines.delay(300)
        val nextQuery = search.trim()
        if (query != nextQuery) {
            selectedEntryId = null
            query = nextQuery
        }
    }
    val zone = displayZone()
    val (first, last) = rangeBounds(range, through.atZone(zone).toLocalDate())
    val start = first?.atStartOfDay(zone)?.toInstant()?.toString()
    val requestedEnd = if (range.preset == "all") through else minOf(through, last.atTime(LocalTime.MAX).atZone(zone).toInstant())
    val filter = AuditFilter(actor.takeUnless { it == "all" }, query.ifBlank { null }, start, requestedEnd.toString())
    // Reset the entire paged result as soon as its filters change; don't display old rows as new results.
    AuditResults(
        repo = repo,
        familyId = session.activeFamilyId,
        filter = filter,
        today = through.atZone(zone).toLocalDate(),
        zone = zone,
        revision = revision,
        selectedEntryId = selectedEntryId,
        onSelectEntry = { selectedEntryId = it },
        onRefresh = {
            selectedEntryId = null
            through = now()
            revision++
        },
        onExportJson = onExportJson,
        onBack = onBack,
        ownerLease = ownerLease,
        onAuthorizationError = onAuthorizationError,
        now = now,
        filterControls = {
            TextButton(onClick = { filtersOpen = !filtersOpen }) {
                Text(if (filtersOpen) "Hide filters" else "Filter activity")
            }
            if (filtersOpen) SectionCard("Filters") {
                OutlinedTextField(
                    search,
                    { search = it },
                    label = { Text("Search actions, resources or reasons") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                ChipRow(
                    listOf("all" to "Everyone", "people" to "People", "system" to "System"),
                    actor,
                ) {
                    if (actor != it) selectedEntryId = null
                    actor = it
                }
                TimeRangeChips(range) {
                    if (range != it) selectedEntryId = null
                    range = it
                }
            }
        },
    )
}

@Composable
private fun AuditResults(
    repo: DossierMDRepository,
    familyId: String,
    filter: AuditFilter,
    today: LocalDate,
    zone: ZoneId,
    revision: Int,
    selectedEntryId: String?,
    onSelectEntry: (String?) -> Unit,
    onRefresh: () -> Unit,
    onExportJson: ((String) -> Unit)?,
    onBack: (() -> Unit)?,
    ownerLease: AuditOwnerLease,
    onAuthorizationError: (Throwable) -> Boolean,
    // The screen's clock, for the failure's "at HH:MM" too: stamped from the wall clock, a golden of
    // the error state drew whatever time the suite happened to run.
    now: () -> Instant,
    filterControls: @Composable () -> Unit,
) {
    val requestTarget = remember(repo, familyId, filter, revision, ownerLease) {
        AuditRequestTarget(repo, familyId, filter, ownerLease)
    }
    DisposableEffect(requestTarget) {
        onDispose { requestTarget.active = false }
    }
    val scope = key(requestTarget) { rememberCoroutineScope() }
    val context = LocalContext.current
    var rows by remember(requestTarget) { mutableStateOf<List<AuditEntryOut>>(emptyList()) }
    var cursor by remember(requestTarget) { mutableStateOf<String?>(null) }
    var busy by remember(requestTarget) { mutableStateOf(false) }
    // Throwable + when it happened, not just a message: a failed FIRST load (no rows retained)
    // needs the honest failed-state treatment (ListReadError), never the "your current entries
    // are still here" reassurance, which is false when there is nothing to reassure about.
    var readFailure by remember(requestTarget) { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var more by remember(requestTarget) { mutableStateOf(true) }
    var hasSuccessfulPage by remember(requestTarget) { mutableStateOf(false) }
    var exportOpen by remember(requestTarget) { mutableStateOf(false) }
    var exporting by remember(requestTarget) { mutableStateOf(false) }
    var exportJob by remember(requestTarget) { mutableStateOf<Job?>(null) }
    var exportError by remember(requestTarget) { mutableStateOf<String?>(null) }
    val selectedEntry = rows.firstOrNull { it.id == selectedEntryId }
    LaunchedEffect(hasSuccessfulPage, rows, selectedEntryId) {
        if (hasSuccessfulPage && selectedEntryId != null && selectedEntry == null) {
            onSelectEntry(null)
        }
    }
    val rejectForTarget: (Throwable) -> Boolean = { failure ->
        val rejected = OfflinePolicy.isSessionRejected(failure)
        if (rejected && requestTarget.isCurrent()) onAuthorizationError(failure)
        rejected
    }
    suspend fun readPage() {
        if (busy || !requestTarget.isCurrent()) return
        busy = true
        readFailure = null
        try {
            val page = withTimeout(OfflinePolicy.READ_DEADLINE_MS) {
                auditOwnedRequest(rejectForTarget) {
                    requestTarget.repo.api.auditLog(
                        requestTarget.familyId,
                        limit = 100,
                        cursor = cursor,
                        actor = requestTarget.filter.actor,
                        q = requestTarget.filter.query,
                        start = requestTarget.filter.start,
                        end = requestTarget.filter.end,
                    ).historyPage()
                }
            }
            if (!requestTarget.isCurrent()) return
            rows = rows + page.items
            cursor = page.nextCursor
            more = cursor != null
            hasSuccessfulPage = true
        } catch (failure: Exception) {
            if (failure is CancellationException && failure !is TimeoutCancellationException) throw failure
            if (requestTarget.isCurrent() && !OfflinePolicy.isSessionRejected(failure)) {
                readFailure = failure to now().toEpochMilli()
            }
        } finally {
            if (requestTarget.isCurrent()) busy = false
        }
    }
    LaunchedEffect(requestTarget) { readPage() }
    val twoPane = isTwoPane()
    val listPane: @Composable () -> Unit = {
        LazyScreenColumn(
            "Activity log",
            onBack = onBack,
            intro = "${rows.size} loaded · newest first",
            itemSpacing = 0.dp,
            trailing = {
                TextButton(
                    enabled = !exporting,
                    onClick = {
                        exportError = null
                        exportOpen = true
                    },
                ) { Text("Export") }
            },
            // A failed FIRST load (nothing retained) gets its own ListReadError with a Try again
            // button below, in the body — a second one here would be redundant.
            footer = if (rows.isNotEmpty() && (readFailure != null || more)) ({
                OutlinedButton(
                    enabled = !busy,
                    onClick = { scope.launch { readPage() } },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text(if (readFailure != null) "Try again" else "Load older entries")
                }
            }) else null,
        ) {
            item { filterControls() }
            item { TextButton(onClick = onRefresh) { Text("Refresh activity") } }
            val groups = rows.groupBy { auditLocalDay(it.created_at, zone) }
            groups.forEach { (day, entries) ->
                item(key = "day-$day") {
                    Box(Modifier.padding(vertical = 12.dp)) {
                        SectionLabel(
                            when (day) {
                                today -> "Today"
                                today.minusDays(1) -> "Yesterday"
                                null -> "Date unavailable"
                                else -> fmtDate(day.toString())
                            },
                        )
                    }
                }
                itemsIndexed(entries, key = { _, item -> item.id }) { index, entry ->
                    LazyCardRow(first = index == 0, last = index == entries.lastIndex) {
                        AuditRow(
                            entry = entry,
                            zone = zone,
                            selected = if (twoPane) entry.id == selectedEntryId else null,
                            onClick = { onSelectEntry(entry.id) },
                        )
                    }
                }
            }
            item {
                if (busy) MutedText("Loading activity…")
                else if (rows.isEmpty() && readFailure == null) MutedText("No activity matches these filters.")
                readFailure?.let { (failure, attemptedAt) ->
                    if (rows.isEmpty()) {
                        ListReadError(
                            title = "Activity couldn't be loaded.",
                            description = "We could not load your activity. Nothing is shown until this is retried.",
                            error = failure,
                            attemptedAt = attemptedAt,
                            onRetry = { scope.launch { readPage() } },
                        )
                    } else {
                        MutedText("Activity couldn't be loaded. Your current entries are still here.")
                    }
                }
            }
        }
    }
    val detailPane: @Composable () -> Unit = {
        val entry = selectedEntry
        if (entry == null) {
            CentredState {
                Text("Select an activity entry", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            key(entry.id) {
                ScreenColumn(
                    auditActionLabel(entry.action),
                    eyebrow = "Activity log",
                ) {
                    AuditEntryDetailBody(entry)
                }
            }
        }
    }
    BackHandler(enabled = !twoPane && selectedEntryId != null && !exportOpen) {
        onSelectEntry(null)
    }
    if (twoPane) ListDetailLayout(list = listPane, detail = detailPane) else listPane()

    if (!twoPane) selectedEntry?.let { entry ->
        FormDialog(
            onDismissRequest = { onSelectEntry(null) },
            title = { Text(auditActionLabel(entry.action)) },
            text = {
                AuditEntryDetailBody(
                    entry,
                    Modifier.verticalScroll(rememberScrollState()),
                )
            },
            confirmButton = {
                TextButton(onClick = { onSelectEntry(null) }) { Text("Close") }
            },
        )
    }
    // Closing the dialog stops an export that is still reading: no file follows it.
    val closeExport = {
        exportJob?.cancel()
        exportOpen = false
    }
    if (exportOpen) FormDialog(
        onDismissRequest = closeExport,
        title = { Text("Export activity") },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
            MutedText("Exports all entries matching these filters through ${fmtDateTime(requestTarget.filter.end)} as JSON, including older pages.")
            MutedText("The file includes actor names, resource references and recorded reasons.")
            if (exporting) MutedText("Preparing export…")
            exportError?.let { WriteError(it) }
            }
        },
        dismissButton = {
            TextButton(onClick = closeExport) { Text("Cancel") }
        },
        confirmButton = {
            TextButton(
                enabled = !exporting,
                onClick = {
                    val actionTarget = requestTarget
                    val exportCallback = onExportJson
                    val exportContext = context
                    exporting = true
                    exportJob = scope.launch {
                        try {
                            val entries = auditOwnedRequest(rejectForTarget) {
                                readAuditExport(
                                    actionTarget.repo,
                                    actionTarget.familyId,
                                    actionTarget.filter,
                                    actionTarget::isCurrent,
                                )
                            }
                            if (!actionTarget.isCurrent()) return@launch
                            val json = GsonBuilder().setPrettyPrinting().create().toJson(
                                mapOf(
                                    "family_id" to actionTarget.familyId,
                                    "filters" to actionTarget.filter,
                                    "entries" to entries,
                                ),
                            )
                            if (!actionTarget.isCurrent()) return@launch
                            if (exportCallback != null) {
                                exportCallback(json)
                            } else {
                                shareAuditJson(exportContext, json)
                            }
                            if (actionTarget.isCurrent()) exportOpen = false
                        } catch (failure: Exception) {
                            if (
                                failure is CancellationException &&
                                failure !is TimeoutCancellationException
                            ) {
                                throw failure
                            }
                            if (
                                actionTarget.isCurrent() &&
                                !OfflinePolicy.isSessionRejected(failure)
                            ) {
                                exportError = if (failure is AuditExportTooLarge) AUDIT_EXPORT_TOO_LARGE else AUDIT_EXPORT_FAILED
                            }
                        } finally {
                            if (actionTarget.isCurrent()) exporting = false
                        }
                    }
                },
            ) { Text("Export JSON") }
        },
    )
}

@Composable
private fun AuditEntryDetailBody(entry: AuditEntryOut, modifier: Modifier = Modifier) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(entry.actor_label)
        MutedText(fmtDateTime(entry.created_at))
        auditResourceLabel(entry.resource)?.let { MutedText(it) }
        entry.reason?.let { MutedText(it) }
    }
}

/** Categories describe recorded actions only; unknown actions retain a neutral label. */
internal fun auditCategory(action: String): Pair<String, Tone> = when {
    action in setOf("login", "logout", "password_change", "email_change", "key_rewrap_recovery", "admin_login") -> "AUTH" to Tone.MUTED
    action.startsWith("admin_") || action.startsWith("connection_") || action.startsWith("link_") || action in setOf("share_create", "share_revoke", "device_revoke", "account_close", "instance_setting_set") -> "ADMIN" to Tone.OCHRE
    action.endsWith("_sync") -> "SYNC" to Tone.MUTED
    action.endsWith("_read") || action in setOf("key_unwrap", "rag_query", "report_view", "data_export") -> "READ" to Tone.STEEL
    action.endsWith("_create") || action.endsWith("_update") || action.endsWith("_delete") || action.endsWith("_set") || action in setOf("data_import", "document_parse", "backup_restore") -> "WRITE" to Tone.TEAL
    else -> "ACTION" to Tone.MUTED
}

/**
 * Human-readable label for an audit action code — e.g. "record_update" -> "Record
 * updated" — replacing the raw, mechanically title-cased code the log used to show verbatim
 * ("Key unwrap", "Record update"). The backend's `AuditAction` enum (`app/models/audit.py`) is
 * almost entirely `<resource>_<verb>`, so that shape is decoded generically here rather than
 * mirroring an exhaustive action catalog client-side; a handful of actions that don't fit it
 * (or read oddly once decoded) are named explicitly. Anything still unrecognised falls back to
 * [humanizeAction] (`Screens.kt`) — never worse than before, only better for the common cases.
 */
internal fun auditActionLabel(action: String): String {
    AUDIT_ACTION_LABELS[action]?.let { return it }
    for ((suffix, verb) in AUDIT_ACTION_VERB_SUFFIXES) {
        if (action.length > suffix.length && action.endsWith(suffix)) {
            val noun = action.removeSuffix(suffix).replace('_', ' ').trim()
            if (noun.isNotEmpty()) return "${noun.replaceFirstChar { it.uppercase() }} $verb"
        }
    }
    return humanizeAction(action)
}

private val AUDIT_ACTION_LABELS: Map<String, String> = mapOf(
    "key_unwrap" to "Records opened",
    "login" to "Signed in",
    "logout" to "Signed out",
    "admin_login" to "Admin signed in",
    "rag_query" to "Assistant question asked",
    "report_view" to "Report viewed",
    "data_export" to "Data exported",
    "data_import" to "Data imported",
    "backup_restore" to "Backup restored",
    "document_parse" to "Document parsed",
    "trigger_analysis" to "Trigger analysis run",
)

/** Longest/most specific suffixes first, so e.g. "break_glass_grant_revoke" doesn't stop at
 *  "_grant". */
private val AUDIT_ACTION_VERB_SUFFIXES: List<Pair<String, String>> = listOf(
    "_grant_revoke" to "revoked",
    "_role_change" to "changed",
    "_claim_self" to "claimed",
    "_create" to "added",
    "_update" to "updated",
    "_delete" to "deleted",
    "_revoke" to "revoked",
    "_respond" to "actioned",
    "_request" to "requested",
    "_access" to "accessed",
    "_cancel" to "cancelled",
    "_resend" to "resent",
    "_grant" to "granted",
    "_veto" to "vetoed",
    "_release" to "released",
    "_send" to "sent",
    "_log" to "logged",
    "_set" to "changed",
    "_read" to "viewed",
    "_sync" to "synced",
    "_compact" to "compacted",
)

/**
 * A resource reference worth showing the user, or null. Almost every `AuditLog.resource` the
 * backend writes (`app/audit/log.py` call sites) is a bare id string — `str(record.id)`, a couple
 * with a "kind:" prefix like "device:<uuid>" — and a raw id says nothing a person can act on; the
 * action's own label ([auditActionLabel]) already names what kind of thing it was. A
 * handful of literal, human-meaningful values ("doses", "measurements", "all", …) are still shown.
 */
private val AUDIT_RESOURCE_ID_PATTERN = Regex("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

internal fun auditResourceLabel(resource: String?): String? {
    if (resource.isNullOrBlank()) return null
    val value = resource.substringAfter(':')
    return if (AUDIT_RESOURCE_ID_PATTERN.matches(value)) null else resource
}

/** actor + what the action actually touched, so the list row is never just an actor's name
 * — `reason` (`AuditLog.reason`) already carries that detail server-side for most
 *  actions ("record check-in", "3 fields changed", "biological age: computed", …). */
internal fun auditSubtitle(entry: AuditEntryOut): String =
    entry.reason?.takeIf { it.isNotBlank() }?.let { "${entry.actor_label} · $it" } ?: entry.actor_label

@Composable
private fun AuditRow(
    entry: AuditEntryOut,
    zone: ZoneId,
    selected: Boolean?,
    onClick: () -> Unit,
) {
    val (category, tone) = auditCategory(entry.action)
    val time = runCatching { fmtTime(Instant.parse(entry.created_at).atZone(zone).toLocalTime()) }.getOrDefault("—")
    val rowModifier = Modifier.fillMaxWidth().let { base ->
        selected?.let { isSelected ->
            base
                .clip(CardShape)
                .background(
                    if (isSelected) {
                        MaterialTheme.colorScheme.secondaryContainer
                    } else {
                        MaterialTheme.colorScheme.surface
                    },
                )
                .semantics(mergeDescendants = true) { this.selected = isSelected }
        } ?: base
    }.clickable(onClick = onClick)
    Box(rowModifier) {
        if (LocalDensity.current.fontScale > 1.3f) {
            Column(
                Modifier.fillMaxWidth().padding(vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(auditActionLabel(entry.action), style = MaterialTheme.typography.bodyLarge)
                MutedText(auditSubtitle(entry))
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    StatusTag(category, tone)
                    MutedText(time)
                }
            }
        } else {
            RowItem(
                auditActionLabel(entry.action),
                auditSubtitle(entry),
                onClick = null,
                leading = { StatusTag(category, tone) },
                trailing = { MutedText(time) },
                showDivider = false,
            )
        }
    }
}

// The whole filtered log, or a failure and no file. TWIN: web `lib/auditExport.ts` ↔ iOS
// `Screens/AuditExport.swift` (the limit, the copy and the file's shape are identical).
internal const val AUDIT_EXPORT_MAX_ROWS = 50_000
internal const val AUDIT_EXPORT_TOO_LARGE = "Narrow the date range for this export."
internal const val AUDIT_EXPORT_FAILED = "Export couldn't finish. Narrow the date range or try again."

internal class AuditExportTooLarge : IllegalStateException()

internal suspend fun readAuditExport(
    repo: DossierMDRepository,
    familyId: String,
    filter: AuditFilter,
    isCurrent: () -> Boolean = { true },
): List<AuditEntryOut> =
    // `offline`, NOT `shortCircuit`, deliberately: this is reached from the export confirm dialog,
    // not from a "Try again", so it has no retry to honour — and it would start a 500-at-a-time
    // paged walk over a network we have just been told is dead. Its refusal is already honest.
    if (OfflineState.offline) throw java.io.IOException("Activity export is unavailable offline") else
    withTimeout(OfflinePolicy.LONG_REQUEST_DEADLINE_MS) {
        val rows = ArrayList<AuditEntryOut>()
        var cursor: String? = null
        do {
            val page = repo.rawApi.auditLog(familyId, limit = HISTORY_PAGE_LIMIT, cursor = cursor, actor = filter.actor,
                q = filter.query, start = filter.start, end = filter.end).historyPage()
            rows += page.items
            if (rows.size > AUDIT_EXPORT_MAX_ROWS) throw AuditExportTooLarge()
            cursor = page.nextCursor
            currentCoroutineContext().ensureActive()
            if (!isCurrent()) throw CancellationException("Audit export owner changed")
        } while (cursor != null)
        rows
    }

/**
 * Hand the audit JSON to the system share sheet.
 *
 * The file MUST live under a directory `res/xml/file_paths.xml` declares, or
 * `FileProvider.getUriForFile` throws `IllegalArgumentException` before anything is shared —
 * which is what "Export JSON" did in every shipped build: it wrote to the cache ROOT, the
 * provider declares only `docs/` and `exports/`, and the outer handler turned the throw into
 * "Export couldn't finish. Narrow the date range or try again." Narrowing never helped; the
 * export could not succeed on any range, at any role.
 *
 * `exports/` is the right one — it already holds the portable archive for the same purpose.
 * The file is deleted on any failure: an audit JSON is actor names, resource references and
 * recorded reasons, and the cache keeps a file for an hour or more.
 */
internal fun shareAuditJson(context: Context, json: String) {
    val dir = LocalPhi.cacheDir(context, "exports")
    val file = File(dir, safeFileName(java.util.UUID.randomUUID().toString(), generatedFileSafety(GeneratedFileFormat.JSON)))
    file.writeText(json)
    val uri = FileProvider.getUriForFile(context, "${context.packageName}.fileprovider", file)
    val intent = Intent(Intent.ACTION_SEND).setType("application/json").putExtra(Intent.EXTRA_STREAM, uri)
        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    try { context.startActivity(Intent.createChooser(intent, "Export activity")) }
    catch (failure: Exception) { file.delete(); throw failure }
}
