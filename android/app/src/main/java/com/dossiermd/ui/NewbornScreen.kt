package com.dossiermd.ui

import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import com.dossiermd.ui.design.Button
import com.dossiermd.data.newbornLogHistory
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.ChildCare
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.key
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.Modifier
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.tabular
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.NewbornLogCreate
import com.dossiermd.data.NewbornLogOut
import com.dossiermd.data.NewbornLogUpdate
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.design.WriteError
import kotlin.math.roundToInt
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch

// --- Shared newborn care-log math. TWIN: web/src/lib/newborn.ts — NEWBORN_KINDS +
// newbornKindLabel + SIDE/DIAPER labels + day key + entry line + day summary + feed
// gap. Keep in lockstep. The details (side, volume, nappy type) are Tier-1 by design —
// day totals and the gap-since-last-feed are computed client-side over the decrypted list.

val NEWBORN_KINDS = listOf(
    "nursing" to "Nursing",
    "bottle" to "Bottle",
    "pump" to "Pumping",
    "diaper" to "Nappy",
)

/** TWIN: web `newbornKindLabel`. */
fun newbornKindLabel(kind: String): String =
    NEWBORN_KINDS.firstOrNull { it.first == kind }?.second
        ?: kind.replace('_', ' ').replaceFirstChar { it.uppercase() }

val SIDE_LABEL = mapOf("left" to "Left", "right" to "Right", "both" to "Both sides")

val DIAPER_LABEL = mapOf("wet" to "Wet", "dirty" to "Dirty", "both" to "Wet + dirty")

/** YYYY-MM-DD key for a timestamp: the day it falls on in the account's zone, the one the
 *  entry's own time is shown in. TWIN: web `newbornDayKey`. */
fun newbornDayKey(iso: String): String = accountDay(measuredMillis(iso)).toString()

/** One line per entry, e.g. "Nursing · Left · 25 m" / "Bottle · 90 ml" / "Nappy · Wet".
 *  TWIN: web `newbornEntryLine`. */
fun newbornEntryLine(e: NewbornLogOut): String {
    val parts = mutableListOf(newbornKindLabel(e.kind))
    e.side?.let { parts.add(SIDE_LABEL[it] ?: it) }
    e.volume_ml?.let { parts.add("${it.roundToInt()} ml") }
    e.diaper?.let { parts.add(DIAPER_LABEL[it] ?: it) }
    if (e.ended_at != null) {
        val mins = ((measuredMillis(e.ended_at) - measuredMillis(e.started_at)) / 60_000.0).roundToInt()
        if (mins > 0) parts.add("$mins m")
    } else if (e.kind == "nursing" || e.kind == "pump") {
        parts.add("running")
    }
    return parts.joinToString(" · ")
}

/** Totals for the entries of ONE day (caller pre-filters by [newbornDayKey]).
 *  TWIN: web `NewbornDaySummary` + `newbornDaySummary`. */
data class NewbornDaySummary(
    val feeds: Int, // nursing + bottle entries
    val bottleMl: Int, // total bottle volume
    val pumpedMl: Int, // total pumped volume
    val nursingMinutes: Int, // total completed nursing time
    val diapers: Int,
)

fun newbornDaySummary(entries: List<NewbornLogOut>): NewbornDaySummary {
    var feeds = 0
    var bottleMl = 0.0
    var pumpedMl = 0.0
    var nursingMinutes = 0.0
    var diapers = 0
    for (e in entries) {
        if (e.kind == "nursing" || e.kind == "bottle") feeds += 1
        if (e.kind == "bottle" && e.volume_ml != null) bottleMl += e.volume_ml
        if (e.kind == "pump" && e.volume_ml != null) pumpedMl += e.volume_ml
        if (e.kind == "nursing" && e.ended_at != null) {
            val mins = (measuredMillis(e.ended_at) - measuredMillis(e.started_at)) / 60_000.0
            if (mins > 0) nursingMinutes += mins
        }
        if (e.kind == "diaper") diapers += 1
    }
    return NewbornDaySummary(
        feeds = feeds,
        bottleMl = bottleMl.roundToInt(),
        pumpedMl = pumpedMl.roundToInt(),
        nursingMinutes = nursingMinutes.roundToInt(),
        diapers = diapers,
    )
}

/** Minutes since the last FEED (nursing/bottle) started, or null with no feeds yet.
 *  The anchor is the feed START — "fed every 3 hours" counts from the start of a feed;
 *  future-dated starts are ignored. TWIN: web `minutesSinceLastFeed`. */
fun minutesSinceLastFeed(entries: List<NewbornLogOut>, nowMs: Long): Int? {
    var latest: Long? = null
    for (e in entries) {
        if (e.kind != "nursing" && e.kind != "bottle") continue
        val t = measuredMillis(e.started_at)
        if (t <= nowMs && (latest == null || t > latest)) latest = t
    }
    val anchor = latest ?: return null
    // Floor division (anchor <= nowMs, so / is already a floor) — matches web Math.floor.
    return ((nowMs - anchor) / 60_000L).toInt()
}

/** "2 h 15 m ago" formatting for the feed-gap headline. TWIN: web `feedGapLabel`. */
fun feedGapLabel(minutes: Int): String {
    if (minutes < 60) return "$minutes m ago"
    val h = minutes / 60
    val m = minutes % 60
    return if (m > 0) "$h h $m m ago" else "$h h ago"
}

/** A feed/nappy captured offline, read back as the row the synced list would have shown:
 * it counts towards today's totals and the feed gap exactly as a
 *  sent one does, and carries the queue's own id so the row can be tagged rather than deleted. */
internal fun queuedNewbornRow(queued: QueuedWrite<NewbornLogCreate>): NewbornLogOut = NewbornLogOut(
    id = queued.id,
    member_id = queued.body.member_id,
    kind = queued.body.kind,
    started_at = queued.body.started_at,
    ended_at = queued.body.ended_at,
    side = queued.body.side,
    volume_ml = queued.body.volume_ml,
    diaper = queued.body.diaper,
    notes = queued.body.notes,
)


/**
 * Newborn care log — feeds, pumping, nappies (mirrors the web NewbornPage). The
 * highest-frequency logging a family does, so the screen is built around one-tap
 * quick actions: a nursing tap starts a running timer, bottles and nappies log in
 * one tap.
 */
@Composable
fun NewbornScreen(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String? = null,
    onOpenSleep: (String) -> Unit = {},
    nowMillis: () -> Long = System::currentTimeMillis,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session)
    var membersRetry by remember { mutableStateOf(0) }
    val members by load(session.me.id to fid to membersRetry) { repo.api.members(fid) }
    // Read-safe: who is on screen; the screen shows its own error when people fail to load.
    val memberList = members?.getOrNull().orEmpty()
    val memberId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId
        ?: memberList.firstOrNull()?.id

    if (memberId == null) {
        ScreenColumn("Newborn log", eyebrow = "Track · Life stages") {
            ListState(members, empty = "Add a person first.", onRetry = { membersRetry++ }) { SectionLoading() }
        }
        return
    }
    key(session.me.id, fid, memberId) {
        NewbornContent(repo, session, memberId, editable, onOpenSleep, nowMillis)
    }
}

@Composable
private fun NewbornContent(
    repo: DossierMDRepository,
    session: Session,
    memberId: String,
    editable: Boolean,
    onOpenSleep: (String) -> Unit,
    nowMillis: () -> Long,
) {
    val fid = session.activeFamilyId
    val scope = rememberCoroutineScope()
    // Finishing a running session is an absolute update; it keeps its per-action receipt state.
    val writes = remember(scope) { NewbornWriteStates(scope) }
    // Each quick-log action is its own retained keyed create: a lost answer locks THAT action
    // and offers Retry of its frozen entry, while the other quick logs stay one tap away.
    val newbornMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, "newborn-quick"))
    fun newbornWrite(action: String) = newbornMemory.write("newborn-$action")
    val deleteWrite = rememberFormWrite(listOf(fid, memberId, "newborn-delete"))
    var refresh by remember { mutableStateOf(0) }
    var receipt by remember(fid, memberId) { mutableStateOf<CaptureReceipt?>(null) }
    var bottleOpen by remember { mutableStateOf(false) }
    var bottleKind by remember { mutableStateOf("bottle") }
    var quickChoice by remember { mutableStateOf<String?>(null) }
    var confirmDelete by remember { mutableStateOf<NewbornLogOut?>(null) }
    // Newest first: the collected window always holds the seven newest day groups shown.
    val logs by load(memberId to refresh) { repo.api.newbornLogHistory(fid, memberId).items }
    // Entries captured offline are merged into this screen's own lists, never shown in a separate
    // tray: a 3 a.m. feed has to be visible where the parent just tapped.
    val captureRead = rememberPendingCaptures(repo, fid, session.me.id)
    val captures = captureRead.writes
    OnCaptureConfirmed(captures, fid, setOf("newborn_log")) { refresh++ }
    val projection = remember(fid, session.me.id, memberId) { com.dossiermd.data.offline.PendingProjection<NewbornLogOut>() }
    val saved = projection.baseline(logs?.getOrNull(), !captureRead.ready ||
        queuedNewbornLogs(captures.filter { it.willReplay }, fid, memberId).isNotEmpty(), logs?.isFailure == true)
    val pending = projection.update(captures, saved.orEmpty().map { it.id }.toSet())
    val queued = queuedNewbornLogs(pending, fid, memberId)
    val queuedById = queued.associateBy { it.id }

    // One send path for every quick-log action (a lambda, so its keyed write is this screen's own).
    val logAction: (String, NewbornLogCreate, Boolean) -> Unit = { action, body, fromBottle ->
        var captured: CaptureReceipt? = null
        val write = newbornWrite(action)
        write.runKeyed(write.snapshotFor(repo, fid, memberId, "newborn-logs", body),
            write = { frozen ->
                captured = captureWithReceipt {
                    repo.logNewborn(frozen.owner.familyId, frozen.decoded<NewbornLogCreate>(), idempotencyKey = frozen.key)
                }
                captured!!.outcome
            },
            onSuccess = {
                if (fromBottle) bottleOpen = false
                receipt = captured
                refresh++
            })
    }

    ScreenColumn("Newborn log", eyebrow = "Track · Life stages") {
        captures.filter { write -> write.familyId == fid && write.kind == "newborn_log" && write.failureStatus != null &&
            runCatching { com.google.gson.JsonParser.parseString(write.bodyJson).asJsonObject["member_id"].asString == memberId }.getOrDefault(false)
        }.forEach { RefusedCaptureReceipt(repo, it, "Care log refused", "care log") }
        val all = (saved.orEmpty() + queued.map(::queuedNewbornRow))
            .sortedByDescending { measuredMillis(it.started_at) }
        val running = all.filter { it.ended_at == null && (it.kind == "nursing" || it.kind == "pump") }

        if (editable) {
            SectionCard("Quick log") {
                receipt?.text(captures)?.let { MutedText(it) }
                // One failure belongs to ONE action: the other quick logs stay tappable.
                writes.failures().forEach { failure ->
                    if (bottleOpen && failure.key == BOTTLE_ACTION) return@forEach
                    WriteError("${failure.label} — ${failure.error}")
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        TextButton(onClick = { writes.retry(failure.key) }, enabled = !failure.busy) {
                            Text(if (failure.busy) "Saving…" else "Retry")
                        }
                        TextButton(onClick = { writes.discard(failure.key) }, enabled = !failure.busy) { Text("Cancel") }
                    }
                }
                NEWBORN_QUICK_ACTIONS.forEach { (action, label) ->
                    val write = newbornWrite(action)
                    if (write.error == null || (bottleOpen && action == BOTTLE_ACTION)) return@forEach
                    Text(label, style = MaterialTheme.typography.labelMedium)
                    // A quick log is the moment it was tapped: Retry sends that, not a later one.
                    FormActionMessage(write.error, onRetry = if (action == BOTTLE_ACTION) write.retryAction else write.replayAction,
                        failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { quickChoice = if (quickChoice == "feed") null else "feed" }, modifier = Modifier.weight(1f), shape = RoundedCornerShape(12.dp)) { Text("Feed") }
                    OutlinedButton(onClick = { quickChoice = if (quickChoice == "nappy") null else "nappy" }, modifier = Modifier.weight(1f), shape = RoundedCornerShape(12.dp)) { Text("Nappy") }
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = { onOpenSleep(memberId) }, modifier = Modifier.weight(1f), shape = RoundedCornerShape(12.dp)) { Text("Sleep") }
                    OutlinedButton(onClick = { bottleKind = "pump"; bottleOpen = true }, modifier = Modifier.weight(1f), shape = RoundedCornerShape(12.dp)) { Text("Pumping") }
                }
                if (quickChoice == "feed") {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(
                        enabled = !newbornWrite("nurse-left").editsLocked,
                        onClick = {
                            logAction(
                                "nurse-left",
                                NewbornLogCreate(
                                    member_id = memberId,
                                    kind = "nursing",
                                    started_at = java.time.Instant.ofEpochMilli(nowMillis()).toString(),
                                    side = "left",
                                ),
                                false,
                            )
                        },
                        modifier = Modifier.weight(1f),
                    ) { Text("Nurse · left") }
                    OutlinedButton(
                        enabled = !newbornWrite("nurse-right").editsLocked,
                        onClick = {
                            logAction(
                                "nurse-right",
                                NewbornLogCreate(
                                    member_id = memberId,
                                    kind = "nursing",
                                    started_at = java.time.Instant.ofEpochMilli(nowMillis()).toString(),
                                    side = "right",
                                ),
                                false,
                            )
                        },
                        modifier = Modifier.weight(1f),
                    ) { Text("Nurse · right") }
                }
                OutlinedButton(onClick = { bottleKind = "bottle"; bottleOpen = true }, modifier = Modifier.fillMaxWidth()) {
                    Text("Bottle")
                }
                }
                if (quickChoice == "nappy") Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf("wet", "dirty", "both").forEach { d ->
                        OutlinedButton(
                            enabled = !newbornWrite("nappy-$d").editsLocked,
                            onClick = {
                                // Nappies are point events — a single captured instant.
                                val capturedAt = java.time.Instant.ofEpochMilli(nowMillis()).toString()
                                logAction(
                                    "nappy-$d",
                                    NewbornLogCreate(
                                        member_id = memberId,
                                        kind = "diaper",
                                        started_at = capturedAt,
                                        ended_at = capturedAt,
                                        diaper = d,
                                    ),
                                    false,
                                )
                            },
                            modifier = Modifier.weight(1f),
                        ) { Text(DIAPER_LABEL[d] ?: d) }
                    }
                }
                running.forEach { e ->
                    val queuedRow = queuedById[e.id]
                    Row(
                        Modifier.fillMaxWidth().padding(vertical = 4.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(
                                newbornEntryLine(e),
                                style = MaterialTheme.typography.bodyMedium,
                                fontWeight = FontWeight.Medium,
                            )
                            MutedText("started ${fmtInstant(measuredMillis(e.started_at))}")
                        }
                        // A session still on this device has no server row to finish yet; it says so
                        // instead of offering an action that cannot reach anything.
                        if (queuedRow != null) {
                            StatusTag(queuedRow.statusLabel, queuedRow.tone)
                        } else {
                            TextButton(enabled = !writes.pending("finish-${e.id}"), onClick = {
                                val body = NewbornLogUpdate(ended_at = java.time.Instant.ofEpochMilli(nowMillis()).toString())
                                writes.submit("finish-${e.id}", "Finish", "Couldn't finish this session. Retry keeps the recorded finish time.",
                                    // Bounded here: NewbornWriteStates has no deadline, and OkHttp's socket
                                    // timers end neither DNS nor a trickling link. Retry resends this body.
                                    request = {
                                        kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                                            repo.api.updateNewbornLog(fid, e.id, body)
                                        } ?: throw java.io.InterruptedIOException("finish timed out")
                                    },
                                    onSuccess = { refresh++ })
                            }) { Text("Finish") }
                        }
                    }
                }
            }
        }

        val readFailed = logs?.isFailure == true
        if (logs == null) {
            SectionLoading()
        } else if (readFailed && all.isEmpty()) {
            MutedText("Couldn't load — pull again later.")
        } else {
            // A failed history read must not hide what is already saved on this device.
            if (readFailed) MutedText("Couldn't load earlier entries — showing what is saved on this device.")
            val nowMs = nowMillis()
            val todayKey = newbornDayKey(java.time.Instant.ofEpochMilli(nowMs).toString())
            val today = all.filter { newbornDayKey(it.started_at) == todayKey }
            val summary = newbornDaySummary(today)
            val gap = minutesSinceLastFeed(all, nowMs)

            SectionCard("Today") {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                NewbornStatTile("Since last feed", gap?.let { feedGapLabel(it) } ?: "—", Modifier.weight(1f))
                NewbornStatTile("Feeds today", "${summary.feeds}", Modifier.weight(1f))
            }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                NewbornStatTile(
                    "Bottle today",
                    if (summary.bottleMl > 0) "${summary.bottleMl} ml" else "—",
                    Modifier.weight(1f),
                )
                NewbornStatTile(
                    "Nursing today",
                    if (summary.nursingMinutes > 0) "${summary.nursingMinutes} m" else "—",
                    Modifier.weight(1f),
                )
                NewbornStatTile("Nappies today", "${summary.diapers}", Modifier.weight(1f))
            }

            }
            if (all.isEmpty()) {
                BlurredPreview(
                    icon = Icons.Outlined.ChildCare,
                    title = "Nothing logged yet",
                    description = "Use the quick-log buttons — a nursing tap starts a timer you " +
                        "finish when done; bottles and nappies log in one tap.",
                    sample = SampleKind.LIST,
                )
            } else {
                // Last 7 day groups, newest first (the list endpoint is already newest-first).
                val byDay = LinkedHashMap<String, MutableList<NewbornLogOut>>()
                for (e in all) byDay.getOrPut(newbornDayKey(e.started_at)) { mutableListOf() }.add(e)
                byDay.entries.take(7).forEach { (day, entries) ->
                    val daySummary = newbornDaySummary(entries)
                    SectionCard(
                        if (day == todayKey) "Recent" else fmtDate(day),
                        action = {
                            Text(
                                "${daySummary.feeds} feeds · ${daySummary.diapers} ${if (daySummary.diapers == 1) "nappy" else "nappies"}",
                                style = MaterialTheme.typography.labelSmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        },
                    ) {
                        val enlarged = LocalDensity.current.fontScale > 1.3f
                        entries.forEachIndexed { i, e ->
                            val entryTime = fmtTime(java.time.Instant.ofEpochMilli(measuredMillis(e.started_at)).atZone(displayZone()).toLocalTime())
                            Row(
                                Modifier.fillMaxWidth().padding(vertical = 4.dp),
                                horizontalArrangement = Arrangement.SpaceBetween,
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                val queuedRow = queuedById[e.id]
                                Column(Modifier.weight(1f)) {
                                    Text(newbornEntryLine(e), style = MaterialTheme.typography.bodyMedium)
                                    if (enlarged) MutedText(entryTime)
                                    e.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
                                }
                                if (!enlarged) MutedText(entryTime)
                                // A queued row has no server id to remove yet — it is tagged instead.
                                if (queuedRow != null) {
                                    StatusTag(queuedRow.statusLabel, queuedRow.tone)
                                } else if (editable) {
                                    IconButton(enabled = !deleteWrite.busy, onClick = {
                                        deleteWrite.clear(); confirmDelete = e
                                    }) {
                                        Icon(Icons.Outlined.Close, contentDescription = "Remove entry")
                                    }
                                }
                            }
                            if (i != entries.lastIndex) {
                                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                            }
                        }
                    }
                }
            }
        }
    }

    if (bottleOpen) {
        BottleDialog(
            initialKind = bottleKind,
            write = newbornWrite(BOTTLE_ACTION),
            // Closing keeps an unresolved attempt; it reopens on exactly what was sent.
            onDismiss = { if (!newbornWrite(BOTTLE_ACTION).busy) bottleOpen = false },
            onLog = { volume, kind ->
                // Capture once: a retry must never retime the completed session.
                val capturedAt = java.time.Instant.ofEpochMilli(nowMillis()).toString()
                logAction(
                    BOTTLE_ACTION,
                    NewbornLogCreate(
                        member_id = memberId,
                        kind = kind,
                        started_at = capturedAt,
                        ended_at = capturedAt,
                        volume_ml = volume,
                    ),
                    true,
                )
            },
        )
    }

    confirmDelete?.let { entry ->
        ConfirmDialog(
            title = "Remove this entry?",
            body = "${newbornKindLabel(entry.kind)} at ${fmtInstant(measuredMillis(entry.started_at))} will be removed. This can't be undone.",
            confirmLabel = "Remove",
            destructive = true,
            busy = deleteWrite.busy,
            error = deleteWrite.error,
            onConfirm = {
                deleteWrite.run("Couldn't remove this entry. Retry to try again.",
                    write = { repo.api.deleteNewbornLog(fid, entry.id) },
                    onSuccess = { confirmDelete = null; refresh++ })
            },
            onDismiss = { if (!deleteWrite.busy) { confirmDelete = null; deleteWrite.clear() } },
        )
    }
}

/** Compact label-over-value tile (matches the web StatTile on the newborn page). */
@Composable
private fun NewbornStatTile(label: String, value: String, modifier: Modifier = Modifier) {
    Column(modifier.padding(vertical = 4.dp)) {
        Text(value, style = MaterialTheme.typography.titleMedium.tabular(), fontWeight = FontWeight.SemiBold)
        Text(label, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
private fun BottleDialog(
    initialKind: String = "bottle",
    write: FormWriteState,
    onDismiss: () -> Unit,
    onLog: (volumeMl: Double, kind: String) -> Unit,
) {
    // An unresolved attempt reopens on its frozen entry; every control stays locked until then.
    val frozen = write.snapshot?.decoded<NewbornLogCreate>()
    var kind by remember { mutableStateOf(frozen?.kind ?: initialKind) }
    var volume by remember { mutableStateOf(frozen?.volume_ml?.let { formatDecimalInput(it) } ?: "") }
    val locked = write.editsLocked
    val parsed = parseNumber(volume)
    val valid = parsed != null && parsed > 0
    val close = leaveGuard(write, busy = write.busy, onDismiss = onDismiss)
    FormSheet(
        write = write,
        onDismissRequest = close,
        confirmButton = {
            Button(enabled = !locked && valid, onClick = { onLog(parsed!!, kind) }) {
                Text(if (write.busy) "Saving…" else "Log")
            }
        },
        dismissButton = { TextButton(enabled = !write.busy, onClick = close) { Text("Cancel") } },
        title = { Text("Log a bottle or pumping session") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                FormActionMessage(write.error, onRetry = write.retryAction,
                    failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
                MutedText("Volume in millilitres.")
                ChipRow(
                    listOf("bottle" to "Bottle feed", "pump" to "Pumping"),
                    kind,
                    enabled = !locked,
                ) { kind = it }
                DecimalField(value = volume, label = "Volume (ml)", onChange = { raw, _ -> volume = raw },
                    error = if (volume.isNotBlank() && parseNumber(volume) == null) "Enter a number." else null,
                    modifier = Modifier.fillMaxWidth(), enabled = !locked)
            }
        },
    )
}

/** The bottle/pumping dialog is one action whether it was opened from Feed or from Pumping. */
private const val BOTTLE_ACTION = "bottle"

/** Every quick-log create action and the label its failure line names. */
private val NEWBORN_QUICK_ACTIONS = listOf(
    "nurse-left" to "Nurse · left", "nurse-right" to "Nurse · right",
    "nappy-wet" to "Nappy · ${DIAPER_LABEL["wet"] ?: "wet"}", "nappy-dirty" to "Nappy · ${DIAPER_LABEL["dirty"] ?: "dirty"}",
    "nappy-both" to "Nappy · ${DIAPER_LABEL["both"] ?: "both"}", BOTTLE_ACTION to "Bottle or pumping",
)

/**
 * UI-local receipt state, tracked PER ACTION: one immutable request each until receipt, explicit
 * retry, or cancellation — a retry never re-times the capture.
 *
 * Per action, not per screen, because one refused nappy used to disable every quick-log button
 * until it was retried or cancelled (the regimen's per-row `inflightIds` lesson): at 3 a.m. the
 * next feed must still be one tap. A transport failure is no longer a failure here at all — the
 * repository's `logNewborn` captures it into the offline queue — so what reaches this state is a
 * server rejection, which belongs to the action the parent tapped and to nothing else.
 */
private class NewbornWriteStates(private val scope: CoroutineScope) {
    /** [key] identifies the action; [label] names it in the error line. */
    data class Entry(
        val key: String,
        val label: String,
        val message: String,
        val request: suspend () -> Unit,
        val onSuccess: () -> Unit,
        val busy: Boolean = false,
        val error: String? = null,
    )

    // One snapshot state, written only from event handlers and coroutines: composition reads it
    // and never writes it, so there is no write-during-composition to recompose around.
    private var entries by mutableStateOf<Map<String, Entry>>(emptyMap())

    fun pending(key: String): Boolean = key in entries
    fun busy(key: String): Boolean = entries[key]?.busy == true
    fun error(key: String): String? = entries[key]?.error
    fun failures(): List<Entry> = entries.values.filter { it.error != null }

    fun submit(key: String, label: String, message: String, request: suspend () -> Unit, onSuccess: () -> Unit) {
        if (key in entries) return
        entries = entries + (key to Entry(key, label, message, request, onSuccess))
        retry(key)
    }

    fun retry(key: String) {
        val captured = entries[key] ?: return
        if (captured.busy) return
        // The failure line stays up while the retry is on the wire — it carries the "Saving…"
        // button, so clearing it here would take the control away mid-retry.
        entries = entries + (key to captured.copy(busy = true))
        scope.launch {
            try {
                captured.request()
                entries = entries - key
                captured.onSuccess()
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                entries[key]?.let { entries = entries + (key to it.copy(error = captured.message)) }
            } finally {
                entries[key]?.takeIf { it.busy }?.let { entries = entries + (key to it.copy(busy = false)) }
            }
        }
    }

    fun discard(key: String) { if (entries[key]?.busy != true) entries = entries - key }
}
