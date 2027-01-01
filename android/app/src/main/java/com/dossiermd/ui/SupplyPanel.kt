package com.dossiermd.ui

import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.data.StockEventIn
import com.dossiermd.data.StockEventOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.SupplyOut
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.sectionReadError
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout

/*
 * The regimen card's supply block. The server
 * computes every quantity, status and date; this words them through ui/Supply.kt and offers the two
 * stock writes. TWIN: web components/SupplyPanel.tsx ↔ iOS UI/SupplyPanel.swift:
 *  - the status line ([supplyLine], with a tone glyph for low (ochre) and out (clay) — the words
 *    carry the meaning; a tone is never text colour on Android) and the history caption, dates
 *    through the account's short day ([fmtShortDay]);
 *  - for writers, Refilled and Count… open one dialog (`POST …/stock`, keyed through the canonical
 *    [FormWriteState.runKeyed] online adapter, answers the item). An unresolved attempt (a lost
 *    answer) keeps its kind and amount frozen: reopening either button shows that attempt with
 *    Retry, which replays the same Idempotency-Key. Online only: offline the adapter refuses
 *    before sending ("you're offline…"), and nothing is ever queued;
 *  - "Supply history" reads the ledger only once opened, for every role; ✕ only on a `removable`
 *    row and only for writers, each row and its ✕ label in the row's OWN unit. DELETE has no
 *    key: DossierMD's own 404 (the entry already gone, e.g. our own lost answer) is done, and the
 *    item and history are read again either way.
 */

/** The owner [MainViewModel.supplyMemoryFor] binds its one supply-attempt memory to. */
internal const val SUPPLY_STOCK_MEMORY = "supply-stock"

/**
 * The regimen screen's handle on [MainViewModel.supplyMemoryFor]: every item's stock attempt, held
 * above the screen's scope keys and beyond the screen, so a lost refill reopens frozen under its
 * key after a switch of person, after Back, and from the bell's or Today's link to the item.
 */
@Composable
internal fun rememberSupplyMemory(vm: MainViewModel, session: Session): CreateFormMemory {
    val generation by vm.repo.tokens.formEpoch.collectAsState()
    return remember(vm, session.me.id, session.activeFamilyId, generation) { vm.supplyMemoryFor(session) }
}

/** The server's own sentence for a supply refusal — DossierMD's JSON 409 `supply_not_tracked`
 *  (tracking was switched off elsewhere) or `supply_event_locked` — or null for any other failure.
 *  It leads the form's recovery copy. TWIN: web components/SupplyPanel.tsx ↔ iOS UI/SupplyPanel.swift
 *  `supplyRefusalMessage`. */
internal fun supplyRefusalMessage(failure: Throwable?): String? {
    val http = failure as? retrofit2.HttpException ?: return null
    if (!OfflinePolicy.isApiRejection(http, setOf(409))) return null
    val detail = com.dossiermd.data.peekErrorDetail(http)?.takeIf { it.isJsonObject }?.asJsonObject ?: return null
    val code = detail.get("code")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
    if (code != "supply_not_tracked" && code != "supply_event_locked") return null
    return detail.get("message")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
        ?.trim()?.takeIf { it.isNotEmpty() }
}

/** The stock dialog's error: the server's sentence for a supply refusal ahead of the form's own. */
internal fun stockWriteError(write: FormWriteState): String? =
    write.error?.let { error -> supplyRefusalMessage(write.lastFailure)?.let { "$it $error" } ?: error }

/** Whether Refilled / Count… and the history's ✕ are offered: to writers, and only online;
 *  offline mobile states show the line with no actions. TWIN: iOS UI/SupplyPanel.swift. */
internal fun supplyWritesOffered(editable: Boolean, offline: Boolean): Boolean = editable && !offline

/** The status line's tone: low ochre, out clay; every other status is plain muted text (web `supplyToneClass`). */
internal fun supplyTone(status: String): Tone? = when (status) {
    "low" -> Tone.OCHRE
    "out" -> Tone.CLAY
    else -> null
}

/** One supply line: a decorative tone dot for low/out (never the only signal — the words say it). */
@Composable
private fun SupplyStatusLine(text: String, status: String, modifier: Modifier = Modifier) {
    val tone = supplyTone(status)
    Row(modifier, verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        if (tone != null) Box(Modifier.size(8.dp).background(toneColor(tone), CircleShape))
        Text(
            text,
            style = MaterialTheme.typography.bodySmall,
            fontWeight = FontWeight.SemiBold,
            color = if (tone != null) MaterialTheme.colorScheme.onSurface else MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** The supply status line alone — an "All regimens" list row's (web shows it on every stack card). */
@Composable
internal fun SupplyRowLine(supply: SupplyOut) {
    val now = System.currentTimeMillis()
    SupplyStatusLine(supplyLine(supply, supply.enough_until?.takeIf { it.isNotEmpty() }?.let { fmtShortDay(it, now) }), supply.status)
}

/**
 * Renders nothing for an item that does not track supply. [onChanged] asks the host to read the
 * regimen again (a write landed, or a removal settled either way).
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun SupplyPanel(
    repo: DossierMDRepository,
    familyId: String,
    supplement: SupplementOut,
    editable: Boolean,
    onAuthorizationError: (Throwable) -> Boolean = { false },
    /** The host's form memory ([rememberSupplyMemory], the ViewModel's): it holds each item's
     *  attempt while the person leaves the item — another item in two-pane, Back on a phone, a
     *  switch of person, the screen itself — and comes back. Null keeps the attempt with this panel
     *  only. */
    memory: CreateFormMemory? = null,
    onChanged: () -> Unit = {},
) {
    val key = "supply-stock-${supplement.id}"
    // A send outlives the panel that made it (the attempt is held above it): its answer must reach
    // the panel shown NOW, never a closure of a disposed composition. Each shown panel hands its
    // [onChanged] to this slot and takes it back when it leaves; with none shown, the screen's
    // next read (and the realtime `supplements` refresh) shows the change.
    val host = remember(memory, key) {
        memory?.state<(() -> Unit)?>("$key-host") { null } ?: mutableStateOf<(() -> Unit)?>(null)
    }
    DisposableEffect(host, onChanged) {
        host.value = onChanged
        onDispose { if (host.value === onChanged) host.value = null }
    }
    // With [memory], the dialog's own state is held there too (the GeneticsScreen pattern): a send's
    // late answer runs the callbacks of the panel that sent it, and those must write to state the
    // panel on screen now reads (a Retry re-binds them to the dialog shown, StockDialog's `retry`).
    // The item as the last write answered it — tagged with the item it answered, so the host's
    // re-read (a newer [supplement]) replaces it.
    var answeredFor by remember(memory, key) {
        memory?.state<Pair<SupplementOut, SupplementOut>?>("$key-answered") { null }
            ?: mutableStateOf<Pair<SupplementOut, SupplementOut>?>(null)
    }
    val item = answeredFor?.takeIf { it.first == supplement }?.second ?: supplement
    val supply = item.supply ?: return
    // One retained keyed attempt per item, held above the dialog (in [memory] when given) so a closed
    // dialog, or a panel the person left, keeps an unresolved one.
    val write = rememberCreateFormWrite(repo, familyId, key, memory = memory)
    var dialog by remember(memory, key) { memory?.state<String?>("$key-dialog") { null } ?: mutableStateOf<String?>(null) }
    var raw by remember(memory, key) { memory?.state("$key-raw") { "" } ?: mutableStateOf("") }
    // The unit [raw] is typed in.
    var unit by remember(memory, key) { memory?.state("$key-unit") { "" } ?: mutableStateOf("") }
    val now = System.currentTimeMillis()
    val day = { iso: String? -> iso?.takeIf { it.isNotEmpty() }?.let { fmtShortDay(it, now) } }
    Column(Modifier.fillMaxWidth().testTag("supply-panel"), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        SupplyStatusLine(supplyLine(supply, day(supply.enough_until)), supply.status)
        supplyHistoryCaption(day(supply.last_refill_at), day(supply.counted_at))?.let { MutedText(it) }
        // Offline the line stays and the actions go: nothing could be sent, and the
        // online-only refusal below remains the backstop for a dialog already open.
        if (supplyWritesOffered(editable, OfflineState.offline)) {
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                for (kind in listOf("refill", "count")) {
                    OutlinedButton(onClick = {
                        // Each opening starts afresh — a refill on the pack size, a count empty —
                        // unless an attempt is still unresolved, which shows its own frozen amount
                        // (read back from the attempt: this panel may be new since it was sent).
                        if (!write.unconfirmed) write.clear()
                        unit = supply.unit
                        raw = write.snapshot?.decoded<StockEventIn>()?.let { formatDecimalInput(it.quantity) }
                            ?: if (kind == "refill") supply.pack_size?.let { formatDecimalInput(it) }.orEmpty() else ""
                        dialog = kind
                    }) { Text(if (kind == "refill") SUPPLY_COPY.action_refill else SUPPLY_COPY.action_count) }
                }
            }
        }
        SupplyHistory(repo, familyId, item, editable, onAuthorizationError,
            onSaved = { answeredFor = supplement to it }, onChanged = onChanged)
    }
    dialog?.let { opened ->
        StockDialog(
            repo = repo, familyId = familyId, supplement = item, openedUnit = unit, kind = opened, write = write,
            raw = raw, onRaw = { raw = it }, onAuthorizationError = onAuthorizationError,
            onClose = { dialog = null },
            onSaved = { saved -> answeredFor = supplement to saved; dialog = null; host.value?.invoke() },
        )
    }
}

/** Refilled / Count…: one dialog, one keyed write. */
@Composable
private fun StockDialog(
    repo: DossierMDRepository,
    familyId: String,
    supplement: SupplementOut,
    /** The unit the item was counted in when the dialog opened. */
    openedUnit: String,
    /** Which button opened the dialog. */
    kind: String,
    write: FormWriteState,
    raw: String,
    onRaw: (String) -> Unit,
    onAuthorizationError: (Throwable) -> Boolean,
    onClose: () -> Unit,
    onSaved: (SupplementOut) -> Unit,
) {
    // A retained attempt decides what is shown: its kind and its frozen amount.
    val sent = write.snapshot?.decoded<StockEventIn>()
    val shown = sent?.kind ?: kind
    // The amount is typed in the unit shown, so a unit changed elsewhere never replaces it unasked: the
    // server refuses it and names the new one, which is shown from then on.
    val unit = supplyUnitNow(write.lastFailure) ?: sent?.expected_unit ?: openedUnit
    val refill = shown == "refill"
    val title = if (refill) SUPPLY_COPY.refill_title else SUPPLY_COPY.count_title
    val label = if (refill) SUPPLY_COPY.refill_field else SUPPLY_COPY.count_field
    val button = if (refill) SUPPLY_COPY.refill_button else SUPPLY_COPY.count_button
    val problem = stockQuantityError(shown, raw)
    val locked = write.editsLocked
    // The online keyed adapter: one Idempotency-Key per attempt, frozen bytes on Retry (a retained
    // attempt keeps its own key and body whatever [body] says), and a known-offline refusal before
    // anything is sent (never queued).
    fun send(body: StockEventIn) =
        write.runKeyed(repo, familyId, supplement.member_id, "supplements/${supplement.id}/stock", body,
            write = { frozen ->
                regimenOwnedRequest(onAuthorizationError) {
                    repo.api.recordSupplyStock(frozen.owner.familyId, supplement.id, frozen.requestBody(), frozen.key)
                }
            },
            onSuccess = onSaved)
    // Retry re-sends the frozen attempt through THIS dialog's callbacks: the panel that first sent
    // it may be gone (the attempt outlives it), and its closures with it.
    val retry: (() -> Unit)? = if (write.canRetry) {
        { write.snapshot?.decoded<StockEventIn>()?.let { send(it) } }
    } else null
    val close = leaveGuard(write, busy = write.busy, onDismiss = onClose)
    FormSheet(
        write = write,
        onDismissRequest = close,
        title = { Text(title) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(stockDialogDescription(supplement.name, unit), style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                DecimalField(
                    value = raw, label = label, onChange = { next, _ -> onRaw(next) }, enabled = !locked,
                    error = if (raw.jsTrim().isNotEmpty()) problem else null, modifier = Modifier.fillMaxWidth(),
                )
                FormActionMessage(stockWriteError(write), blockedReason = networkFormBlockReason(OfflineState.offline),
                    onRetry = retry,
                    retryEnabled = !write.busy, failureRevision = write.failureRevision,
                    onStartNewAfterReview = write.startNewAction)
            }
        },
        confirmButton = {
            Button(enabled = problem == null && !locked && !write.busy, onClick = submit@{
                val quantity = parseNumber(raw)
                if (problem != null || quantity == null || locked || write.busy) return@submit
                send(StockEventIn(shown, quantity, unit))
            }) {
                Text(if (write.busy) "Saving…" else button)
            }
        },
        dismissButton = { TextButton(enabled = !write.busy, onClick = close) { Text("Cancel") } },
    )
}

/** The ledger, newest first, read only once opened. */
@Composable
private fun SupplyHistory(
    repo: DossierMDRepository,
    familyId: String,
    supplement: SupplementOut,
    editable: Boolean,
    onAuthorizationError: (Throwable) -> Boolean,
    onSaved: (SupplementOut) -> Unit,
    onChanged: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    var open by remember(supplement.id) { mutableStateOf(false) }
    var retry by remember(supplement.id) { mutableIntStateOf(0) }
    var removing by remember(supplement.id) { mutableStateOf(false) }
    var removeError by remember(supplement.id) { mutableStateOf<String?>(null) }
    // A disclosure: TalkBack hears whether it is open (web: Disclosure's aria-expanded).
    TextButton(
        onClick = { open = !open },
        modifier = Modifier.semantics { stateDescription = if (open) "Expanded" else "Collapsed" },
    ) { Text(SUPPLY_COPY.action_history) }
    if (!open) return
    // Keyed on the item's supply too: any write (here or a realtime re-read) reads it again.
    val history by load(listOf(familyId, supplement.id, supplement.supply, retry)) {
        regimenOwnedRequest(onAuthorizationError) { repo.api.listSupplyStock(familyId, supplement.id) }
    }
    fun remove(entry: StockEventOut) {
        if (removing) return
        // Online only, like every stock write: never sent (nor queued) while known offline.
        if (OfflineState.offline) { removeError = OFFLINE_WRITE_MESSAGE; return }
        removing = true
        removeError = null
        scope.launch {
            try {
                val saved = withTimeout(OfflinePolicy.FORM_WRITE_DEADLINE_MS) {
                    regimenOwnedRequest(onAuthorizationError) { repo.api.deleteSupplyStock(familyId, supplement.id, entry.id) }
                }
                onSaved(saved)
            } catch (timeout: TimeoutCancellationException) {
                removeError = UNCONFIRMED_WRITE_MESSAGE
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                // No key on DELETE: DossierMD's own 404 means the entry is already gone (our own
                // retry after a lost answer) — done, not an error.
                if (!OfflinePolicy.isApiRejection(error, setOf(404)) && !OfflinePolicy.isSessionRejected(error)) {
                    removeError = friendlyWriteError(error, "Could not update.")
                }
            } finally {
                removing = false
                retry++
                onChanged()
            }
        }
    }
    val now = System.currentTimeMillis()
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        val read = history
        when {
            read == null -> MutedText("Loading…")
            read.isFailure -> SectionReadError(sectionReadError(SUPPLY_COPY.history_title.lowercase()), onRetry = { retry++ })
            read.getOrThrow().isEmpty() -> MutedText(SUPPLY_COPY.history_empty)
            else -> {
                Text(SUPPLY_COPY.history_title, style = MaterialTheme.typography.labelMedium,
                    modifier = Modifier.semantics { heading() })
                read.getOrThrow().forEach { entry ->
                    // Each row in the unit it was recorded in, never the item's.
                    val date = fmtShortDay(entry.recorded_at, now)
                    val removeLabel = if (entry.kind == "refill" || entry.kind == "count") {
                        removeStockEventLabel(entry.kind, entry.quantity, entry.unit, date)
                    } else null
                    Row(Modifier.fillMaxWidth().heightIn(min = 40.dp), verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(stockEventLine(entry.kind, entry.quantity, entry.unit), style = MaterialTheme.typography.bodySmall,
                            modifier = Modifier.weight(1f))
                        Text(date, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        if (entry.removable && supplyWritesOffered(editable, OfflineState.offline) && removeLabel != null) {
                            IconButton(enabled = !removing, onClick = { remove(entry) }) {
                                Icon(Icons.Outlined.Close, contentDescription = removeLabel, modifier = Modifier.size(18.dp))
                            }
                        }
                    }
                }
                MutedText(SUPPLY_COPY.history_note)
            }
        }
        removeError?.let { com.dossiermd.ui.design.WriteError(it) }
    }
}

/**
 * The Today "Due now" card's "Running low" block (web `TodayDoses`'s): each row is ONE tap that
 * opens the item, its text the [runningLowRowLabel]. Renders nothing when no item is low or out.
 */
@Composable
internal fun RunningLowList(rows: List<Pair<SupplementOut, String>>, onOpen: (SupplementOut) -> Unit) {
    if (rows.isEmpty()) return
    Column(Modifier.fillMaxWidth().padding(top = 4.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
        SectionLabel(SUPPLY_COPY.running_low_heading, modifier = Modifier.semantics { heading() })
        rows.forEach { (item, label) ->
            SupplyStatusLine(
                label,
                item.supply?.status.orEmpty(),
                Modifier.fillMaxWidth().heightIn(min = 44.dp)
                    .clickable(role = Role.Button) { onOpen(item) }
                    .padding(vertical = 6.dp),
            )
        }
    }
}
