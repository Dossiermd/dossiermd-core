package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.clickable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.ExpandMore
import androidx.compose.material3.IconButton
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Surface
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.ui.design.Dialog
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.HouseholdRail
import com.dossiermd.ui.design.RailPerson
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.ListReadSkeletonSection
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.withTimeoutOrNull

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognitionSupport
import android.speech.RecognitionSupportCallback
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.annotation.RequiresApi
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Mic
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.data.VoiceApplyBatch
import com.dossiermd.data.VoiceApplyBatchOut
import com.dossiermd.data.VoiceIntentRequest
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.time.LocalDate
import java.time.ZoneId
import java.util.Locale
import java.util.UUID

/**
 * In-memory, this-process-only record of confirmed voice captures — the "Captured this session"
 * reassurance that speaking is actually landing entries. Deliberately NOT a server read:
 * the capture sheet is opened often enough that a whole extra feed fetch on every open is not
 * worth its cost, so this only ever reflects captures made on THIS device since the app started
 * (a fresh install or cold start begins empty, and nothing here is persisted or synced).
 *
 * Holds decrypted, human-readable titles describing health data, so it is swept by
 * [com.dossiermd.ui.LocalPhi.clearAll] (`WorkoutDraft.kt`) on every session-end path — sign-out,
 * a rejected refresh, and the duress branch — the same as the workout draft and GPS track.
 *
 * Keyed by family AND member: a family/unit switch (or a different person becoming active) must
 * never surface a capture that belongs to someone else's record.
 */
internal object VoiceCaptureLog {
    data class Entry(val familyId: String, val memberId: String, val title: String, val whenIso: String)
    private val entries = mutableListOf<Entry>()
    fun record(familyId: String, memberId: String, title: String, whenIso: String) {
        entries.add(0, Entry(familyId, memberId, title, whenIso))
    }
    fun today(familyId: String, memberId: String, today: java.time.LocalDate): List<Entry> =
        entries.filter { it.familyId == familyId && it.memberId == memberId && feedDay(it.whenIso) == today.toString() }
    /** Tests share one JVM fork — reset between them, the same way `ActivePerson` is. */
    fun clear() { entries.clear() }
}

/**
 * Speak-or-type a health log. Speech is recognised STRICTLY ON-DEVICE
 * (`SpeechRecognizer.createOnDeviceSpeechRecognizer`, API 31+) — the network-capable recogniser
 * is never used, so the audio never leaves the phone; older or unsupported phones type instead.
 * Only the resulting text (and the recogniser's other hypotheses) goes to the server's
 * parser, which needs a connection. NOTHING is saved until the user confirms the card:
 * one row per spoken action, each editable, saved together through apply-batch.
 *
 * Gated on [canEdit] + not-demo + the `voice` feature flag (the shell's voice actions only appear when
 * these hold; this is defence-in-depth). Pure logic lives in VoiceCard.kt / VoiceCapture.kt.
 * TWIN: iOS `Screens/VoiceAssistant.swift` ↔ web `components/VoiceAssistantDialog.tsx`.
 */
@Composable
fun VoiceAssistant(
    repo: DossierMDRepository,
    session: Session,
    onDismiss: () -> Unit,
    initialMemberId: String? = null,
    today: LocalDate = LocalDate.now(displayZone()),
    autoStart: Boolean = false,
    open: Boolean = true,
) {
    val login by repo.tokens.formEpoch.collectAsState()
    var started by remember(repo, session.me.id, session.activeFamilyId, login) { mutableStateOf(false) }
    if (open) androidx.compose.runtime.SideEffect { started = true }
    if (open || started) androidx.compose.runtime.key(repo, session.me.id, session.activeFamilyId, login) {
        VoiceAssistantContent(repo, session, onDismiss, initialMemberId, today, autoStart, open)
    }
}

@Composable
private fun VoiceAssistantContent(
    repo: DossierMDRepository,
    session: Session,
    onDismiss: () -> Unit,
    initialMemberId: String?,
    today: LocalDate,
    autoStart: Boolean,
    open: Boolean,
) {
    // Defence-in-depth: the shell's voice actions only appear when these hold, so this render is
    // normally unreachable when false — just show nothing rather than writing parent state.
    if (!canEdit(session) || session.me.is_demo || !session.flag("voice")) return
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val fid = session.activeFamilyId
    val sdk = Build.VERSION.SDK_INT

    var membersRetry by remember { mutableIntStateOf(0) }
    val membersState by load(fid to membersRetry) { repo.api.members(fid) }
    val rosterFailed = membersState?.isFailure == true
    val rosterLoaded = membersState != null && !rosterFailed
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val members = membersState?.getOrNull().orEmpty().filter { it.linked_unit_name == null }
    var captureMember by remember(fid) { mutableStateOf(initialMemberId ?: ActivePerson.memberId ?: session.selfMemberId) }
    val defaultMember = if (rosterLoaded) {
        captureMember?.takeIf { id -> members.any { it.id == id } }
    } else {
        initialMemberId ?: session.selfMemberId
    }
    val defaultMemberName = members.firstOrNull { it.id == defaultMember }?.display_name
        ?: defaultMember?.takeIf { it == session.selfMemberId }?.let { session.me.display_name }
    val parseMember by rememberUpdatedState(defaultMember)
    val capturedToday = defaultMember?.let { VoiceCaptureLog.today(fid, it, today) }.orEmpty()
    // Dates and "yesterday" mean the ACCOUNT zone (else the device's) — on parse AND apply.
    val zone: ZoneId = remember { displayZone() }
    val tz = zone.id
    val imperial = UnitSystemPrefs.system == "imperial"

    // The person's regimen names bias the recogniser toward words it would otherwise mishear.
    val regimenState by load(listOf(fid, defaultMember, "voice-bias")) {
        repo.api.supplements(fid, defaultMember).map { it.name }
    }
    // Bias words are a recognition HINT, never shown as a fact: an unanswered or failed read
    // means no hints, and recognition proceeds without them.
    val bias = regimenState?.fold(onSuccess = ::biasingStrings, onFailure = { emptyList() }).orEmpty()

    // ── Capture state ─────────────────────────────────────────────────────────
    var listening by remember { mutableStateOf(false) }
    var partial by remember { mutableStateOf("") }
    var level by remember { mutableFloatStateOf(0f) }
    var speechError by remember { mutableStateOf<SpeechErrorInfo?>(null) }
    var silenceJob by remember { mutableStateOf<Job?>(null) }
    var parsing by remember { mutableStateOf(false) }
    var typed by remember { mutableStateOf("") }
    var typing by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    // ── Card state ────────────────────────────────────────────────────────────
    var parsed by remember { mutableStateOf(false) }
    var heard by remember { mutableStateOf("") }
    var rows by remember { mutableStateOf<List<VoiceDraft>>(emptyList()) }
    // Edits reset the soft-confirm acknowledgement; the key lasts until a fresh parse,
    // so a lost-response retry cannot create a second entry.
    var acknowledged by remember(rows) { mutableStateOf(false) }
    val write = rememberCreateFormWrite(repo, fid, "voice-apply")
    // A dictated private note is sealed with the day's prose first (a read), before the write.
    var sealing by remember { mutableStateOf(false) }
    val applying = write.editsLocked || sealing
    var saved by remember { mutableStateOf<VoiceApplyBatchOut?>(null) }
    var undoing by remember { mutableStateOf(false) }
    // Each measurement row's series' own newest reading ("member|metric" → reading), for the
    // big-jump soft confirm. A failed fetch means no check — it never blocks saving.
    val previous = remember { mutableStateMapOf<String, MeasurementOut?>() }

    // ── The recogniser: on-device only ────────────────────────────────────────
    // NEVER SpeechRecognizer.createSpeechRecognizer: that one may stream audio to a server.
    val recognizer = remember {
        if (Build.VERSION.SDK_INT >= 31 && onDeviceRecognitionAvailable(context)) {
            createOnDeviceRecognizer(context)
        } else {
            null
        }
    }
    DisposableEffect(Unit) { onDispose { silenceJob?.cancel(); recognizer?.destroy() } }
    val languageTag = remember { Locale.getDefault().toLanguageTag() }
    var autoStarted by remember { mutableStateOf(false) }
    var packState by remember { mutableStateOf(PackState.UNKNOWN) }
    fun checkPack() {
        val rec = recognizer ?: return
        if (Build.VERSION.SDK_INT >= 33) {
            checkLanguagePack(rec, context, recognizerIntent(languageTag, emptyList())) { packState = it }
        }
    }
    LaunchedEffect(recognizer) { checkPack() }
    val plan = recognizerPlan(sdk, recognizer != null, packState)

    fun parse(text: String, alternatives: List<String>) {
        val t = text.trim()
        if (t.isEmpty() || parsing || applying) return
        val member = parseMember ?: return
        if (OfflineState.offline) { error = VoiceLabels.OFFLINE; return }
        parsing = true
        scope.launch {
            error = null
            runCatching {
                repo.api.voiceIntent(
                    fid,
                    VoiceIntentRequest(text = t, member_id = member, alternatives = alternatives, tz = tz),
                )
            }.onSuccess {
                heard = it.transcript
                rows = voiceDrafts(it, zone, LocalDate.now(zone), imperial)
                saved = null
                parsed = true
                write.clear()
            }.onFailure {
                error = if (isVoiceOffline(it)) VoiceLabels.OFFLINE else friendlyWriteError(it, "Couldn't understand that — try again.")
            }
            parsing = false
        }
    }

    fun startListening(attempt: Int = 0) {
        if (HiddenShell.hidden) return
        if (OfflineState.offline || parsing || applying || parseMember == null) return
        val rec = recognizer ?: return
        // A recogniser still busy with a previous session answers ERROR_RECOGNIZER_BUSY/CLIENT.
        rec.cancel()
        silenceJob?.cancel()
        speechError = null
        error = null
        partial = ""
        level = 0f
        rec.setRecognitionListener(object : RecognitionListener {
            override fun onReadyForSpeech(params: Bundle?) {}
            override fun onBeginningOfSpeech() {}
            override fun onRmsChanged(rmsdB: Float) {
                level = ((rmsdB + 2f) / 12f).coerceIn(0f, 1f)
            }
            override fun onBufferReceived(buffer: ByteArray?) {}
            override fun onEndOfSpeech() {}
            override fun onEvent(eventType: Int, params: Bundle?) {}
            override fun onPartialResults(partialResults: Bundle?) {
                val p = partialResults?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull().orEmpty()
                if (p.isBlank()) return
                partial = p
                // Our own end-of-utterance timer, on top of the recogniser's endpointing.
                silenceJob?.cancel()
                silenceJob = scope.launch {
                    delay(SILENCE_STOP_MS)
                    if (listening) rec.stopListening()
                }
            }
            override fun onResults(results: Bundle?) {
                listening = false
                silenceJob?.cancel()
                val all = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION).orEmpty()
                val hyp = splitHypotheses(all) ?: splitHypotheses(listOf(partial))
                if (hyp == null) {
                    speechError = speechErrorMessage(ERR_NO_MATCH, sdk)
                } else {
                    typed = hyp.first
                    parse(hyp.first, hyp.second)
                }
            }
            override fun onError(errorCode: Int) {
                listening = false
                silenceJob?.cancel()
                if (shouldAutoRetry(errorCode, attempt)) {
                    startListening(attempt + 1)
                    return
                }
                // Some recognisers end a stopped session with NO_MATCH even though words were
                // heard: those words ARE the utterance.
                val heardSoFar = partial.trim()
                if (heardSoFar.isNotEmpty() && errorCode in setOf(ERR_NO_MATCH, ERR_SPEECH_TIMEOUT, ERR_CLIENT)) {
                    typed = heardSoFar
                    parse(heardSoFar, emptyList())
                } else {
                    speechError = speechErrorMessage(errorCode, sdk)
                }
            }
        })
        listening = true
        runCatching { rec.startListening(recognizerIntent(languageTag, bias)) }
            .onFailure {
                listening = false
                speechError = speechErrorMessage(ERR_CLIENT, sdk)
            }
    }

    fun stopListening() {
        silenceJob?.cancel()
        recognizer?.stopListening() // results (or the partial) arrive via the listener
    }

    fun cancelListening() {
        silenceJob?.cancel()
        recognizer?.cancel()
        listening = false
        partial = ""
        level = 0f
    }

    // The microphone never runs behind the app lock.
    val locked = LocalAppLocked.current
    LaunchedEffect(locked) { if (locked) cancelListening() }

    val audioLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted && open) startListening() else if (!granted) speechError = speechErrorMessage(ERR_INSUFFICIENT_PERMISSIONS, sdk)
    }

    fun onMicTap() {
        if (!open || HiddenShell.hidden || OfflineState.offline || plan != RecognizerPlan.ON_DEVICE || parsing || applying || defaultMember == null) return
        val granted = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        if (granted) startListening() else audioLauncher.launch(Manifest.permission.RECORD_AUDIO)
    }

    LaunchedEffect(open, plan, defaultMember, locked) {
        if (open && !locked && autoStart && !autoStarted && !parsed && saved == null && defaultMember != null && plan == RecognizerPlan.ON_DEVICE && !OfflineState.offline) {
            autoStarted = true
            onMicTap()
        }
    }

    fun downloadPack() {
        val rec = recognizer ?: return
        if (Build.VERSION.SDK_INT >= 33) {
            runCatching { triggerPackDownload(rec, recognizerIntent(languageTag, emptyList())) }
            packState = PackState.PENDING
            speechError = null
        }
    }

    // Fetch each measurement row's previous reading (only for metrics the jump check covers).
    val prevKeys = rows.filter { it.kind == "measurement" && hasJumpRule(it.metricType) }
        .map { "${it.memberId}|${it.metricType}" }.distinct()
    LaunchedEffect(prevKeys) {
        for (k in prevKeys) {
            if (previous.containsKey(k)) continue
            val (member, metric) = k.split("|", limit = 2)
            previous[k] = runCatching { repo.api.measurements(fid, member, metric, limit = 1) }
                .getOrNull()?.let { previousReading(it, metric) }
        }
    }

    val nowMs = System.currentTimeMillis()
    val toSave = rows.filter { it.checked && it.kind != "unknown" }
    val prompts = toSave.associate { r -> r.key to r.softPrompt(previous["${r.memberId}|${r.metricType}"], zone, nowMs) }
    val anyPrompt = prompts.values.any { it != null }
    val canConfirm = toSave.isNotEmpty() && toSave.all { it.valid() && it.whenError(zone, nowMs) == null } &&
        !applying && !write.editsLocked && saved == null

    fun confirm() {
        if (!canConfirm) return
        if (anyPrompt && !acknowledged) {
            acknowledged = true // the first tap only acknowledges the prompt on screen
            return
        }
        // A dictated note for the author's private journal leaves sealed, or not at all.
        // TWIN: iOS Screens/VoiceAssistant.swift confirm ↔ web lib/api.ts sealVoiceJournalAction.
        val sendMs = System.currentTimeMillis()
        val capturedRows = toSave.toList()
        val requests = capturedRows.map { it.toApplyRequest(zone, tz, sendMs, imperial) }
        val sealAuthors = capturedRows.map { voiceJournalSealAuthor(it.memberId, members, session.me.id, session.selfMemberId) }
        fun send(actions: List<com.dossiermd.data.VoiceApplyRequest>) {
            write.runKeyed(repo, fid, "voice-batch", "voice-intent/apply-batch", VoiceApplyBatch(actions),
                write = { frozen ->
                    try {
                        repo.api.voiceIntentApplyBatch(frozen.owner.familyId, frozen.key, frozen.requestBody())
                    } catch (refused: retrofit2.HttpException) {
                        // The whole batch was refused and no receipt was spent.
                        if (httpDetailCode(refused) == JOURNAL_UNREADABLE_CODE) throw LocalWriteRefusal(JournalUnreadableCopy.REFUSED)
                        if (isJournalConflict(refused)) throw LocalWriteRefusal(VOICE_JOURNAL_DAY_CHANGED)
                        throw refused
                    }
                },
                onSuccess = { out ->
                    saved = out
                    if (!out.idempotent_replay) capturedRows.forEach { row ->
                        VoiceCaptureLog.record(fid, row.memberId, VoiceLabels.headline(row.toAction(imperial), imperial), java.time.Instant.now().toString())
                    }
                })
        }
        // Nothing to seal: the batch goes exactly as before, with no read in front of it.
        if (requests.indices.none { requests[it].needsJournalSeal(sealAuthors[it]) }) {
            send(requests)
            return
        }
        sealing = true
        error = null
        scope.launch {
            val sealed = try {
                sealDictatedNotes(
                    requests = requests,
                    sealAuthors = sealAuthors,
                    entryDays = capturedRows.map { it.journalDayIso(zone, sendMs) },
                    familyId = fid,
                    occurredAtIso = java.time.Instant.ofEpochMilli(sendMs).toString(),
                ) { memberId, day ->
                    // `rawApi`: a day served from the offline snapshot could be stale, and the
                    // sealed request replaces the day's prose.
                    repo.rawApi.journalEntries(fid, memberId, start = day, end = day).firstOrNull { it.entry_date == day }
                }
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (locked: JournalKeyLockedException) {
                error = locked.message
                null
            } catch (unreadable: LocalWriteRefusal) {
                error = unreadable.message
                null
            } catch (_: Exception) {
                // The day could not be read or opened: sending the note alone would replace it.
                error = VOICE_JOURNAL_DAY_UNREAD
                null
            } finally {
                sealing = false
            }
            if (sealed != null) send(sealed)
        }
    }

    fun undo(out: VoiceApplyBatchOut) {
        scope.launch {
            undoing = true
            error = null
            val failed = voiceUndoTargets(out.results).count { (resource, id) ->
                runCatching { deleteVoiceRow(repo, fid, resource, id) }.isFailure
            }
            undoing = false
            if (failed == 0) {
                Toast.makeText(context, "Undone", Toast.LENGTH_SHORT).showUnlessLocked()
                onDismiss()
            } else {
                error = "Couldn't undo everything — remove the rest where it was logged."
            }
        }
    }

    var leaving by remember { mutableStateOf(false) }
    fun close() {
        cancelListening()
        if (write.snapshot == null) {
            typed = ""; heard = ""; rows = emptyList(); parsed = false; saved = null
            acknowledged = false; error = null; previous.clear(); autoStarted = false
        }
        onDismiss()
    }
    val requestClose = {
        // TWIN: web VoiceAssistantDialog / iOS VoiceAssistant — an unresolved save locks
        // editing, but only an active request blocks leaving the retained draft.
        if (!write.busy && !undoing && !parsing) {
            if (write.snapshot != null) leaving = true else close()
        }
    }
    LaunchedEffect(open) { if (!open) cancelListening() }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = { leaving = false; close() })
    if (!open) return

    if (!parsed && saved == null) {
        Dialog(
            onDismissRequest = requestClose,
            properties = DialogProperties(usePlatformDefaultWidth = false),
        ) {
            CaptureListeningScreen(
                repo = repo, familyId = fid, members = members,
                rosterLoading = membersState == null, rosterFailed = rosterFailed,
                onRetryRoster = { membersRetry++ },
                selectedMemberId = defaultMember, selectedMemberName = defaultMemberName,
                onSelectMember = if (listening || parsing) null else { rp -> captureMember = rp.id },
                listening = listening, parsing = parsing, audioLevel = level, partial = partial,
                micEnabled = !OfflineState.offline && plan == RecognizerPlan.ON_DEVICE,
                typing = typing,
                onToggleTyping = { cancelListening(); typing = !typing },
                typed = typed, onTypedChange = { typed = it },
                capturedToday = capturedToday, error = error,
                onMicTap = { if (listening) stopListening() else onMicTap() },
                onCancel = requestClose,
                onCancelListening = { cancelListening() },
                onParseTyped = { parse(typed, emptyList()) },
                captureHelp = {
                    when {
                        OfflineState.offline -> MutedText(VoiceLabels.OFFLINE)
                        plan == RecognizerPlan.UNAVAILABLE -> MutedText(VoiceLabels.NO_ON_DEVICE)
                        plan == RecognizerPlan.NEEDS_LANGUAGE_PACK -> {
                            MutedText("Offline speech for your language isn't on this phone yet.")
                            OutlinedButton(onClick = { downloadPack() }) { Text("Download offline speech (one-time)") }
                        }
                        plan == RecognizerPlan.DOWNLOADING -> {
                            MutedText("Downloading offline speech… you can type your log while it finishes.")
                            TextButton(onClick = { checkPack() }) { Text("Check again") }
                        }
                    }
                    speechError?.let { e ->
                        Text(e.message, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                        if (e.canRetry && !e.offerPackDownload) OutlinedButton(onClick = { onMicTap() }) { Text("Try again") }
                        if (e.offerPackDownload) OutlinedButton(onClick = { downloadPack() }) { Text("Download offline speech (one-time)") }
                    }
                },
            )
        }
        return
    }
    val reviewFields = remember { BringIntoViewRequester() }
    CaptureReviewDialog(
        onDismissRequest = requestClose,
        confirmButton = {
            FormActionMessage(write.error, networkFormBlockReason(OfflineState.offline),
                // A journal day that changed is read and sealed again: the refused note replaces an old version.
                onRetry = if (write.canRetry) ({ if (write.lastFailure is LocalWriteRefusal) confirm() else write.retry() }) else null, failureRevision = write.failureRevision, onStartNewAfterReview = if (write.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
            val done = saved
            when {
                done != null -> Button(onClick = { close() }) { Text("Done") }
                !parsed -> Button(
                    enabled = typed.isNotBlank() && !parsing && !listening,
                    onClick = { parse(typed, emptyList()) },
                ) { Text("Parse") }
                rows.any { it.kind != "unknown" } -> Button(enabled = canConfirm, onClick = { confirm() }, modifier = Modifier.fillMaxWidth().testTag("voice-confirm-save")) {
                    Text(if (write.busy) "Saving…" else VoiceLabels.confirmLabel(anyPrompt, acknowledged))
                }
                else -> {}
            }
        },
        dismissButton = {
            if (saved == null) TextButton(enabled = !write.busy && !undoing && !parsing, onClick = requestClose) { Text("Cancel") }
        },
        title = {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                IconButton(enabled = !write.busy && !undoing && !parsing, onClick = requestClose) { Icon(Icons.Outlined.Close, "Cancel") }
                Text("Review what I heard", style = MaterialTheme.typography.titleMedium)
            }
        },
        reviewActions = {
            if (saved == null) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(enabled = !write.editsLocked && !parsing, onClick = { rows = emptyList(); parsed = false; error = null }) { Text("Start over") }
                TextButton(enabled = !write.editsLocked && rows.any { it.kind != "unknown" }, onClick = { scope.launch { reviewFields.bringIntoView() } }) { Text("Edit fields") }
            }
        },
        text = {
            Column(
                modifier = Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                val done = saved
                if (done != null) {
                    // ── Saved: say so, and offer Undo for everything that can be undone ──
                    Text(
                        VoiceLabels.savedMessage(done.results, done.idempotent_replay),
                        style = MaterialTheme.typography.titleSmall,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                    val targets = voiceUndoTargets(done.results)
                    if (targets.isNotEmpty()) {
                        if (done.results.any { it.kind == "journal" }) {
                            MutedText("Undo removes the rest; the journal note stays — edit it in your journal.")
                        }
                        OutlinedButton(enabled = !undoing, onClick = { undo(done) }) {
                            Text(if (undoing) "Undoing…" else "Undo")
                        }
                    }
                } else {
                    MutedText(VoiceLabels.PRIVATE_CREATION)
                    // ── Confirm card ────────────────────────────────────────────────
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(
                            value = heard,
                            onValueChange = { heard = it },
                            label = { Text("Heard") },
                            enabled = !write.editsLocked,
                            modifier = Modifier.weight(1f),
                        )
                        TextButton(enabled = heard.isNotBlank() && !parsing && !write.editsLocked, onClick = { parse(heard, emptyList()) }) {
                            Text(if (parsing) "Reading…" else "Re-read")
                        }
                    }
                    rows.forEach { row ->
                        HorizontalDivider()
                        VoiceRowEditor(
                            row = row,
                            members = members,
                            imperial = imperial,
                            country = session.me.country,
                            today = today,
                            whenError = row.whenError(zone, nowMs),
                            softPrompt = prompts[row.key],
                            enabled = !write.editsLocked,
                            editFieldsRequester = reviewFields.takeIf { rows.firstOrNull { it.kind != "unknown" }?.key == row.key },
                            onChange = { edited -> if (!applying) rows = rows.map { if (it.key == edited.key) edited else it } },
                        )
                        if (row.kind == "measurement" && row.metricType.isNotBlank()) Surface(
                            color = toneTint(Tone.SAGE), contentColor = MaterialTheme.colorScheme.onSurface,
                            shape = CardShape, modifier = Modifier.fillMaxWidth().testTag("voice-review-range"),
                        ) {
                            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                SectionLabel("Against the reference range")
                                // The spoken values against the delivered policy of this
                                // row's person, series and time. Informational; Confirm never waits.
                                CaptureRangeContext(repo, fid, voiceFinite(row.value)?.let { v ->
                                    CaptureDraft(row.memberId, row.metricType,
                                        row.customMetric.trim().takeIf { row.metricType == "other" && it.isNotEmpty() },
                                        row.unit.ifBlank { null },
                                        row.occurredAtIso(zone, nowMs) ?: java.time.Instant.ofEpochMilli(nowMs).toString(),
                                        v, if (row.isBp) voiceFinite(row.value2) else null)
                                })
                            }
                        }
                    }
                    MedicalDisclaimer("Informational only — not medical advice or a diagnosis. Talk to a healthcare professional about any medical decision.")
                }
                error?.let {
                    Spacer(Modifier.height(2.dp))
                    Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                }
            }
        },
    )
}

/** One confirm-card row: include checkbox + headline, Type picker, person, kind fields, when. */
@Composable
private fun VoiceRowEditor(
    row: VoiceDraft,
    members: List<MemberDto>,
    imperial: Boolean,
    country: String?,
    today: LocalDate,
    whenError: String?,
    softPrompt: String?,
    enabled: Boolean,
    editFieldsRequester: BringIntoViewRequester?,
    onChange: (VoiceDraft) -> Unit,
) {
    val context = LocalContext.current
    val loggable = row.kind != "unknown"
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            modifier = Modifier.fillMaxWidth().testTag("voice-review-card").toggleable(
                value = row.checked,
                enabled = loggable && enabled,
                role = Role.Checkbox,
                onValueChange = { onChange(row.copy(checked = it)) },
            ),
        ) {
            Checkbox(checked = row.checked, onCheckedChange = null, enabled = loggable && enabled)
            Text(
                if (loggable) VoiceLabels.headline(row.toAction(imperial), imperial) else VoiceLabels.kindLabel(row.kind),
                style = MaterialTheme.typography.titleSmall,
                fontWeight = FontWeight.SemiBold,
            )
        }
        if (!loggable) {
            Text(VoiceLabels.unknownText(row.summary), style = MaterialTheme.typography.bodyMedium)
        }
        StatusTag("${(row.confidence.coerceIn(0.0, 1.0) * 100).toInt()}% sure", if (row.confidence < 0.6) Tone.OCHRE else Tone.SAGE)
        if (VoiceLabels.lowConfidence(row.kind, row.confidence)) {
            Text(VoiceLabels.LOW_CONFIDENCE, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.tertiary)
        }
        MutedText("Type")
        ChipRow(
            options = VoiceLabels.LOGGABLE_KINDS.map { it to VoiceLabels.kindLabel(it) },
            selected = row.kind,
            enabled = enabled,
        ) { k -> if (k != row.kind) onChange(row.withKind(k, today)) }
        if (!loggable) return@Column

        val editFieldsModifier = editFieldsRequester?.let { Modifier.bringIntoViewRequester(it) } ?: Modifier
        Column(editFieldsModifier, verticalArrangement = Arrangement.spacedBy(8.dp)) {
            MutedText("Person")
            if (row.personLocked) {
                Text(row.memberName, style = MaterialTheme.typography.bodyMedium)
            } else {
                var personMenuOpen by remember { mutableStateOf(false) }
                Box(Modifier.fillMaxWidth().testTag("voice-person-picker")) {
                    Surface(
                        shape = RoundedCornerShape(12.dp),
                        border = androidx.compose.foundation.BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                        color = MaterialTheme.colorScheme.surface,
                        modifier = Modifier.fillMaxWidth().clickable(enabled = enabled) { personMenuOpen = true },
                    ) {
                        Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text(row.memberName, style = MaterialTheme.typography.bodyLarge, modifier = Modifier.weight(1f))
                            Icon(Icons.Outlined.ExpandMore, contentDescription = null)
                        }
                    }
                    DropdownMenu(expanded = personMenuOpen, onDismissRequest = { personMenuOpen = false }) {
                        members.forEach { member ->
                            DropdownMenuItem(text = { Text(member.display_name) }, onClick = {
                                onChange(row.copy(memberId = member.id, memberName = member.display_name))
                                personMenuOpen = false
                            }, enabled = enabled)
                        }
                    }
                }
            }
        }

        when (row.kind) {
            "supplement" -> SupplementFields(row, enabled, onChange)
            "measurement" -> MeasurementFields(row, context, country, enabled, onChange)
            "water" -> VField("Amount (ml)", row.value, keyboard = KeyboardType.Decimal, enabled = enabled) { onChange(row.copy(value = it)) }
            "sleep" -> {
                DateField("Night of", row.nightOf, maxDate = today.toString(), enabled = enabled) { onChange(row.copy(nightOf = it)) }
                ReviewFields(LocalDensity.current.fontScale >= 1.6f) { fieldModifier ->
                    DecimalField(row.hours, "Hours", { raw, _ -> onChange(row.copy(hours = raw)) }, modifier = fieldModifier, enabled = enabled, error = if (row.hours.isNotBlank() && parseNumber(row.hours) == null) "Enter a number." else null)
                    DecimalField(row.minutes, "Minutes", { raw, _ -> onChange(row.copy(minutes = raw)) }, modifier = fieldModifier, enabled = enabled, error = if (row.minutes.isNotBlank() && parseNumber(row.minutes) == null) "Enter a number." else null)
                }
            }
            "dose" -> {
                VField("Name", row.doseName, enabled = enabled) { onChange(row.copy(doseName = it)) }
                ReviewFields(LocalDensity.current.fontScale >= 1.6f) { fieldModifier ->
                    DecimalField(row.doseAmount, "Amount", { raw, _ -> onChange(row.copy(doseAmount = raw)) }, modifier = fieldModifier, enabled = enabled, error = row.doseAmountProblem())
                    VField("Unit", row.doseUnit, keyboard = KeyboardType.Text, modifier = fieldModifier, enabled = enabled) { onChange(row.copy(doseUnit = it)) }
                }
            }
            "journal" -> JournalFields(row, enabled, onChange)
            "symptom" -> SymptomFields(row, enabled, onChange)
            "food" -> FoodFields(row, enabled, onChange)
            "exercise" -> {
                MutedText("Activity")
                ChipRow(options = activityOptionsW(), selected = row.activityType, enabled = enabled) { onChange(row.copy(activityType = it)) }
                ReviewFields(LocalDensity.current.fontScale >= 1.6f) { fieldModifier ->
                    VField("Minutes", row.exerciseMinutes, keyboard = KeyboardType.Number, modifier = fieldModifier, enabled = enabled) {
                        onChange(row.copy(exerciseMinutes = it))
                    }
                    VField(if (imperial) "Distance (mi)" else "Distance (km)", row.distance, keyboard = KeyboardType.Decimal, modifier = fieldModifier, enabled = enabled) {
                        onChange(row.copy(distance = it))
                    }
                }
            }
        }

        softPrompt?.let {
            Text(
                it,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.tertiary,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
            )
        }

        if (row.kind != "sleep") {
            ReviewFields(LocalDensity.current.fontScale >= 1.6f) { fieldModifier ->
                Column(fieldModifier) {
                    DateField("Date", row.date, maxDate = today.toString(), enabled = enabled) { onChange(row.copy(date = it)) }
                }
                Column(fieldModifier) {
                    TimeField("Time", row.time, enabled = enabled) { onChange(row.copy(time = it)) }
                }
            }
            if (row.date.isBlank() && row.time.isBlank()) MutedText("Leave the date and time blank for now.")
        }
        whenError?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
    }
}

@Composable
private fun SupplementFields(row: VoiceDraft, enabled: Boolean, onChange: (VoiceDraft) -> Unit) {
    when {
        row.candidates.isNotEmpty() -> {
            MutedText("Which one?")
            ChipRow(
                options = row.candidates.map { it.supplement_id to it.name },
                selected = row.supplementId.orEmpty(),
                enabled = enabled,
            ) { onChange(row.selectSupplement(it)) }
        }
        row.supplementId == null -> {
            // Not in the regimen yet → an editable name; the server adds it on confirm.
            MutedText("New — will be added to your supplements.")
            VField("Name", row.supplementName, enabled = enabled) { onChange(row.copy(supplementName = it)) }
        }
        else -> MutedText(row.supplementName.ifBlank { "Supplement" })
    }
    VField("Dose", row.dose, placeholder = "Usual dose", enabled = enabled) { onChange(row.copy(dose = clampDose(it))) }
    spokenCountNote(row.spokenCount)?.let { MutedText(it) }
}

@Composable
private fun MeasurementFields(row: VoiceDraft, context: Context, country: String?, enabled: Boolean, onChange: (VoiceDraft) -> Unit) {
    MutedText("Measurement")
    ChipRow(
        options = METRIC_OPTIONS.map { it.first to metricLabel(it.first) } + ("other" to "Custom…"),
        selected = row.metricType,
        enabled = enabled,
    ) { m ->
        if (m != row.metricType) {
            onChange(
                row.copy(
                    metricType = m,
                    unit = if (m == "other") "" else rememberedUnit(context, m, country),
                    value2 = if (m == "blood_pressure") row.value2 else "",
                ),
            )
        }
    }
    if (row.metricType == "other") {
        VField("Measurement name", row.customMetric, enabled = enabled) { onChange(row.copy(customMetric = it)) }
    }
    // Keep the review layout; VoiceDraft validates these raw drafts with parseNumber/measurementDraftError.
    ReviewFields(LocalDensity.current.fontScale >= 1.6f) { fieldModifier ->
        VField(if (row.isBp) "Systolic" else "Value", row.value, keyboard = KeyboardType.Decimal, modifier = fieldModifier, enabled = enabled) {
            onChange(row.copy(value = it))
        }
        if (row.isBp) {
            VField("Diastolic", row.value2, keyboard = KeyboardType.Decimal, modifier = fieldModifier, enabled = enabled) { onChange(row.copy(value2 = it)) }
        }
    }
    if (row.metricType.isNotEmpty()) {
        MeasurementUnitField(row.metricType, row.unit, { onChange(row.copy(unit = it)) }, enabled)
    }
    row.measurementProblem()?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
}

@Composable
private fun JournalFields(row: VoiceDraft, enabled: Boolean, onChange: (VoiceDraft) -> Unit) {
    MutedText("Mood")
    ChipRow(
        options = MOODS.map { it.value.toString() to "${it.emoji} ${it.label}" },
        selected = row.mood?.toString().orEmpty(),
        enabled = enabled,
    ) { onChange(row.copy(mood = it.toIntOrNull())) }
    MutedText("Tags")
    MultiChipRow(
        options = (FACTOR_SUGGESTIONS + row.tags).distinct().map { it to it },
        selected = row.tags.toSet(),
        enabled = enabled,
    ) { t -> onChange(row.copy(tags = if (t in row.tags) row.tags - t else row.tags + t)) }
    OutlinedTextField(
        value = row.journalText,
        onValueChange = { onChange(row.copy(journalText = it)) },
        label = { Text("Note") },
        minLines = 2,
        modifier = Modifier.fillMaxWidth(),
        enabled = enabled,
    )
}

@Composable
private fun SymptomFields(row: VoiceDraft, enabled: Boolean, onChange: (VoiceDraft) -> Unit) {
    MutedText("Symptom")
    val kinds = EPISODE_KINDS.let { list ->
        if (row.symptomKind.isNotBlank() && list.none { it.first == row.symptomKind }) {
            listOf(row.symptomKind to episodeKindLabel(row.symptomKind)) + list
        } else {
            list
        }
    }
    ChipRow(options = kinds, selected = row.symptomKind, enabled = enabled) { onChange(row.copy(symptomKind = it)) }
    MutedText("Severity (0–10)")
    ChipRow(
        options = listOf("" to "Not set") + (0..10).map { it.toString() to it.toString() },
        selected = row.severity?.toString().orEmpty(),
        enabled = enabled,
    ) { onChange(row.copy(severity = it.toIntOrNull())) }
    Row(
        verticalAlignment = Alignment.CenterVertically,
        modifier = Modifier.fillMaxWidth().toggleable(
            value = row.ongoing,
            role = Role.Switch,
            onValueChange = { onChange(row.copy(ongoing = it)) },
            enabled = enabled,
        ),
    ) {
        Text("Still going", modifier = Modifier.weight(1f))
        Switch(checked = row.ongoing, onCheckedChange = null, enabled = enabled)
    }
}

private val VOICE_MEALS = listOf("breakfast" to "Breakfast", "lunch" to "Lunch", "dinner" to "Dinner", "snack" to "Snack")

@Composable
private fun FoodFields(row: VoiceDraft, enabled: Boolean, onChange: (VoiceDraft) -> Unit) {
    MutedText("Meal")
    ChipRow(options = VOICE_MEALS, selected = row.meal, enabled = enabled) { onChange(row.copy(meal = it)) }
    row.foodItems.forEachIndexed { i, item ->
        fun edit(next: VoiceFoodDraft) =
            onChange(row.copy(foodItems = row.foodItems.mapIndexed { j, x -> if (j == i) next else x }))
        Column(Modifier.padding(start = 8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            if (item.nutrients == null) {
                Text(item.name, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
                Text(VoiceLabels.FOOD_NOT_FOUND, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.error)
            } else {
                VField("Food", item.name, enabled = enabled) { edit(item.copy(name = it)) }
                ReviewFields(LocalDensity.current.fontScale >= 1.6f) { fieldModifier ->
                    VField("Qty", item.quantity, keyboard = KeyboardType.Decimal, modifier = fieldModifier, enabled = enabled) { edit(rescaleFoodItem(item, it)) }
                    VField("Unit", item.unit, keyboard = KeyboardType.Text, modifier = fieldModifier, enabled = enabled) { edit(item.copy(unit = it)) }
                    VField("kcal", item.kcal, keyboard = KeyboardType.Decimal, modifier = fieldModifier, enabled = enabled) { edit(item.copy(kcal = it)) }
                }
            }
            TextButton(onClick = { onChange(row.copy(foodItems = row.foodItems.filterIndexed { j, _ -> j != i })) }, enabled = enabled) {
                Text("Remove ${item.name}")
            }
        }
    }
    if (row.foodItems.isEmpty()) MutedText("No food left on this row — untick it, or start over.")
}

/** A labelled single-line field for the card. */
@Composable
private fun VField(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
    keyboard: KeyboardType = KeyboardType.Text,
    enabled: Boolean = true,
    placeholder: String = "",
    onChange: (String) -> Unit,
) {
    if (keyboard == KeyboardType.Decimal) {
        DecimalField(value, label, { raw, _ -> onChange(raw) }, modifier = modifier, enabled = enabled,
            placeholder = placeholder, error = if (value.isNotBlank() && parseNumber(value) == null) DECIMAL_HINT else null)
        return
    }
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        label = { Text(label) },
        placeholder = { Text(placeholder) },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = keyboard),
        modifier = modifier.fillMaxWidth(),
        enabled = enabled,
    )
}

/** Undo one created row through its resource's own DELETE. */
private suspend fun deleteVoiceRow(repo: DossierMDRepository, fid: String, resource: String, id: String) {
    when (resource) {
        "measurements" -> repo.api.deleteMeasurement(fid, id)
        "supplements" -> repo.api.deleteSupplementIntake(fid, id)
        "sleep" -> repo.api.deleteSleep(fid, id)
        "doses" -> repo.api.deleteDose(fid, id)
        "episodes" -> repo.api.deleteEpisode(fid, id)
        "nutrition" -> repo.api.deleteFood(fid, id)
        "workouts" -> repo.api.deleteWorkout(fid, id)
    }
}

// ── The recogniser — version-gated platform calls (minSdk 26; lint NewApi runs in CI) ─────────

/** The recogniser request: free-form, the device language, partial results, the n-best list,
 *  a ~2 s end-of-speech window and (API 33+) the biasing words. NO EXTRA_PREFER_OFFLINE — the
 *  recogniser itself is on-device, which is the guarantee; a preference is not. */
private fun recognizerIntent(languageTag: String, bias: List<String>): Intent =
    Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
        putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
        putExtra(RecognizerIntent.EXTRA_LANGUAGE, languageTag)
        putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
        putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, MAX_HYPOTHESES)
        putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, RECOGNIZER_SILENCE_MS)
        putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_POSSIBLY_COMPLETE_SILENCE_LENGTH_MILLIS, RECOGNIZER_SILENCE_MS)
        if (Build.VERSION.SDK_INT >= 33 && bias.isNotEmpty()) addBiasing(this, bias)
    }

@RequiresApi(33)
private fun addBiasing(intent: Intent, bias: List<String>) {
    intent.putStringArrayListExtra(RecognizerIntent.EXTRA_BIASING_STRINGS, ArrayList(bias))
}

@RequiresApi(31)
private fun onDeviceRecognitionAvailable(context: Context): Boolean =
    runCatching { SpeechRecognizer.isOnDeviceRecognitionAvailable(context) }.getOrDefault(false)

@RequiresApi(31)
private fun createOnDeviceRecognizer(context: Context): SpeechRecognizer? =
    runCatching { SpeechRecognizer.createOnDeviceSpeechRecognizer(context) }.getOrNull()

@RequiresApi(33)
private fun checkLanguagePack(rec: SpeechRecognizer, context: Context, intent: Intent, onResult: (PackState) -> Unit) {
    val tag = intent.getStringExtra(RecognizerIntent.EXTRA_LANGUAGE).orEmpty()
    runCatching {
        rec.checkRecognitionSupport(
            intent,
            ContextCompat.getMainExecutor(context),
            object : RecognitionSupportCallback {
                override fun onSupportResult(support: RecognitionSupport) {
                    onResult(
                        packStateFor(
                            tag,
                            support.installedOnDeviceLanguages,
                            support.pendingOnDeviceLanguages,
                            support.supportedOnDeviceLanguages,
                        ),
                    )
                }

                override fun onError(error: Int) = onResult(PackState.UNKNOWN)
            },
        )
    }.onFailure { onResult(PackState.UNKNOWN) }
}

@RequiresApi(33)
private fun triggerPackDownload(rec: SpeechRecognizer, intent: Intent) {
    rec.triggerModelDownload(intent)
}

/** The rail slot distinguishes loading / failed / resolved rather than collapsing a
 *  failed read into an empty list — a roster that fails to load must say so, with a retry,
 *  never silently render nothing. */
@Composable
private fun MemberRailSlot(
    repo: DossierMDRepository,
    familyId: String,
    members: List<MemberDto>,
    loading: Boolean,
    failed: Boolean,
    onRetry: () -> Unit,
    selectedMemberId: String?,
    onSelect: ((RailPerson) -> Unit)?,
) {
    when {
        loading -> ListReadLoading("Loading people…", sections = listOf(ListReadSkeletonSection(rows = 1, trailing = false)))
        failed -> SectionReadError("Couldn't load who to record for.", onRetry = onRetry)
        else -> HouseholdRail(
            members.map { RailPerson(it.id, it.display_name, it.display_name.substringBefore(" ")) },
            selectedMemberId.orEmpty(),
            onSelect = onSelect,
            avatar = { person -> MemberAvatar(repo, familyId, person.id, person.name, members.firstOrNull { it.id == person.id }?.has_photo == true, size = 34.dp, photoScanStatus = members.firstOrNull { it.id == person.id }?.photo_scan_status) },
        )
    }
}

/**
 * The one capture surface: idle ("tap to start") and listening (waveform) are the same
 * screen and the same theme as the rest of the app — no forced-dark swap. A typed log stays one
 * tap away behind "Type instead" rather than a permanently visible field. "Captured this session"
 * is a quiet reassurance that speaking is landing entries — labelled for what it actually
 * is (this process's in-memory log, not the whole day), hidden entirely when there is nothing in
 * it.
 */
@Composable
internal fun CaptureListeningScreen(
    repo: DossierMDRepository,
    familyId: String,
    members: List<MemberDto>,
    rosterLoading: Boolean = false,
    rosterFailed: Boolean = false,
    onRetryRoster: () -> Unit = {},
    selectedMemberId: String?,
    selectedMemberName: String? = members.firstOrNull { it.id == selectedMemberId }?.display_name,
    onSelectMember: ((RailPerson) -> Unit)? = null,
    listening: Boolean,
    parsing: Boolean = false,
    audioLevel: Float,
    partial: String = "",
    micEnabled: Boolean = true,
    captureHelp: @Composable () -> Unit = {},
    typing: Boolean = false,
    onToggleTyping: () -> Unit = {},
    typed: String = "",
    onTypedChange: (String) -> Unit = {},
    capturedToday: List<VoiceCaptureLog.Entry> = emptyList(),
    error: String? = null,
    onMicTap: () -> Unit,
    onCancel: () -> Unit,
    onCancelListening: () -> Unit = onCancel,
    onParseTyped: () -> Unit = {},
) {
    val firstName = selectedMemberName?.substringBefore(" ") ?: "this person"
    Surface(
        color = MaterialTheme.colorScheme.background,
        contentColor = MaterialTheme.colorScheme.onBackground,
        modifier = Modifier.fillMaxSize(),
    ) {
        Column(
            Modifier.fillMaxSize().safeDrawingPadding().imePadding().padding(18.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text(
                    "Recording for",
                    style = MaterialTheme.typography.labelMedium,
                    modifier = Modifier.weight(1f),
                )
                TextButton(onClick = onCancel) { Text("Cancel") }
            }
            MemberRailSlot(repo, familyId, members, rosterLoading, rosterFailed, onRetryRoster, selectedMemberId, onSelectMember)
            Column(
                Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(
                    if (listening) "Listening for $firstName" else "Recording for $firstName",
                    style = MaterialTheme.typography.headlineMedium,
                    modifier = Modifier.padding(top = 6.dp),
                )
                if (typing) {
                    OutlinedTextField(
                        value = typed,
                        onValueChange = onTypedChange,
                        label = { Text("Type what to log") },
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedButton(enabled = !parsing, onClick = onToggleTyping, modifier = Modifier.weight(1f)) { Text("Use voice instead") }
                        Button(
                            onClick = onParseTyped,
                            enabled = typed.isNotBlank() && !parsing && selectedMemberId != null,
                            modifier = Modifier.weight(1f),
                        ) { Text(if (parsing) "Understanding…" else "Parse") }
                    }
                } else {
                    Box(contentAlignment = Alignment.Center) {
                        Surface(
                            color = toneTint(Tone.TEAL),
                            shape = CircleShape,
                            modifier = Modifier.size(126.dp),
                        ) {}
                        Button(
                            onClick = onMicTap,
                            enabled = !parsing && selectedMemberId != null && micEnabled,
                            shape = CircleShape,
                            modifier = Modifier.size(100.dp),
                        ) {
                            Icon(
                                Icons.Outlined.Mic,
                                contentDescription = if (listening) "Finish speaking" else "Start speaking",
                                modifier = Modifier.size(38.dp),
                            )
                        }
                    }
                    if (listening) {
                        CaptureAudioLevel(audioLevel)
                        Text(if (partial.isBlank()) "Listening…" else "“$partial”", modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Button(onClick = onMicTap) { Text("Stop") }
                            TextButton(onClick = onCancelListening) { Text("Cancel recording") }
                        }
                    }
                    Text(
                        when {
                            parsing -> "Understanding…"
                            listening -> "Tap to finish · audio stays on your device"
                            else -> "Tap the microphone to start · audio stays on your device"
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                captureHelp()
                if (error != null) Text(error, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
                Spacer(Modifier.height(4.dp))
                SectionLabel("Try saying")
                listOf(
                    "Blood pressure 128 over 82",
                    "I took my vitamin D",
                    "Slept 7 hours",
                ).forEach { example ->
                    Surface(
                        color = MaterialTheme.colorScheme.surfaceContainer,
                        shape = MaterialTheme.shapes.medium,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text(
                            "“$example”",
                            modifier = Modifier.padding(14.dp),
                            style = MaterialTheme.typography.bodyLarge,
                        )
                    }
                }
                if (capturedToday.isNotEmpty()) {
                    SectionLabel("Captured this session")
                    Surface(
                        color = MaterialTheme.colorScheme.surfaceContainer,
                        shape = CardShape,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Column(Modifier.padding(vertical = 4.dp)) {
                            capturedToday.take(2).forEach { captured ->
                                Row(
                                    Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
                                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                                    verticalAlignment = Alignment.CenterVertically,
                                ) {
                                    StatusTag("Voice", Tone.TEAL)
                                    Column(Modifier.weight(1f)) {
                                        Text(captured.title, style = MaterialTheme.typography.bodyMedium)
                                        Text(
                                            fmtTime(java.time.Instant.parse(captured.whenIso).atZone(displayZone()).toLocalTime()),
                                            style = MaterialTheme.typography.bodySmall,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
            }
            if (!typing) OutlinedButton(
                onClick = onToggleTyping,
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("Type instead")
            }
        }
    }
}

@Composable
private fun CaptureAudioLevel(audioLevel: Float) {
    val level = audioLevel.coerceIn(0f, 1f)
    val pattern = listOf(.18f, .35f, .55f, .8f, .45f, .7f, 1f, .62f, .38f, .75f, .5f, .86f, .58f, .32f, .66f, .42f, .24f)
    Row(
        modifier = Modifier.height(38.dp),
        horizontalArrangement = Arrangement.spacedBy(3.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        pattern.forEach { factor ->
            Surface(
                color = MaterialTheme.colorScheme.primary,
                shape = CircleShape,
                modifier = Modifier.width(3.dp).height((4f + 32f * factor * level).dp),
            ) {}
        }
    }
}


internal fun voiceFinite(value: String): Double? = parseNumber(value)?.takeIf { it.isFinite() }
internal fun voiceSleepMinutes(hours: String, minutes: String): Int? {
    val h = if (hours.isBlank()) 0.0 else parseNumber(hours) ?: return null
    val m = if (minutes.isBlank()) 0.0 else parseNumber(minutes) ?: return null
    if (h < 0 || m < 0 || m > 59) return null
    val total = h * 60 + m
    if (!total.isFinite()) return null
    return Math.round(total).takeIf { it in 1..Int.MAX_VALUE.toLong() }?.toInt()
}

@Composable
private fun CaptureReviewDialog(onDismissRequest: () -> Unit, confirmButton: @Composable () -> Unit,
    dismissButton: @Composable () -> Unit, title: @Composable () -> Unit, text: @Composable () -> Unit,
    reviewActions: (@Composable () -> Unit)? = null) {
    Dialog(onDismissRequest, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(color = MaterialTheme.colorScheme.background, contentColor = MaterialTheme.colorScheme.onBackground, modifier = Modifier.fillMaxSize()) {
            Column(Modifier.fillMaxSize().safeDrawingPadding().imePadding().padding(18.dp), verticalArrangement = Arrangement.spacedBy(16.dp)) {
                title()
                androidx.compose.foundation.layout.Box(Modifier.weight(1f).fillMaxWidth()) { text() }
                if (reviewActions == null) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) { dismissButton(); confirmButton() }
                else Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(8.dp)) { confirmButton(); reviewActions() }
            }
        }
    }
}

/** The same editable fields stack at enlarged text instead of squeezing paired readings/units. */
@Composable
private fun ReviewFields(large: Boolean, content: @Composable (Modifier) -> Unit) {
    if (large) Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(10.dp)) { content(Modifier.fillMaxWidth()) }
    else Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) { content(Modifier.weight(1f)) }
}
