package com.dossiermd.ui

import androidx.compose.foundation.verticalScroll
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.background
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.getValue
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import com.dossiermd.ui.onboarding.FollowUpScope
import com.dossiermd.ui.onboarding.followUpDef
import com.dossiermd.ui.onboarding.relativesFailureMessage
import com.dossiermd.data.ConditionConceptOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.FamilyMemberCreate
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.ProfileUpdate
import com.dossiermd.data.RecordCreate
import com.dossiermd.data.Session
import com.dossiermd.data.TokenStore
import com.dossiermd.data.isMetered
import com.dossiermd.data.shouldConfirmLargeTransfer
import kotlinx.coroutines.launch

/** One step of the getting-started checklist. */
private data class StartStep(
    val key: String,
    val title: String,
    val blurb: String,
    val done: Boolean,
    val cta: String,
)

/**
 * Warm, one-time stepped welcome wizard for a brand-new account — mirrors the web
 * GettingStartedWizard: a full page of its own, not a sheet over Home. It opens on the measurement
 * units ([WelcomeUnits]), which are required: until they are saved the only way out is signing out.
 * Auto-opens once, while the account has no measurement units yet and is empty; its dismissal
 * is the SYNCED `onboarding.welcome` field (finishing → "done", skipping → "skipped"), so it
 * never re-opens on any device once dismissed. [forceOpen] (Settings → "Replay setup") re-opens
 * it regardless of that state. Read-only viewers are excluded. Each step's CTA routes to the
 * relevant page (the per-page setup takes over there); the wizard needn't complete a step
 * in-place.
 */
@Composable
internal fun GettingStartedCard(
    vm: MainViewModel,
    session: Session,
    forceOpen: Boolean,
    members: List<MemberDto>?,
    records: List<com.dossiermd.data.RecordOut>?,
    measurements: List<MeasurementOut>?,
    documents: List<com.dossiermd.data.DocumentOut>?,
    /** The space's medications: null while the read is open, empty while Medications is switched off. */
    medications: List<com.dossiermd.data.SupplementOut>? = emptyList(),
    /** Open an in-app route (the recap's Open buttons); the wizard closes first. */
    onOpen: (String) -> Unit = {},
    /** False while offline: setup does not open then, but one already on screen stays. */
    mayOpen: Boolean = true,
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    val memberWrite = rememberCreateFormWrite(repo, fid, "onboard-member")
    val recordWrite = rememberCreateFormWrite(repo, fid, "onboard-record")
    // The follow-up steps that save inline each hold their keyed write here, in the wizard (not in
    // the step), so an unconfirmed save is guarded and survives the page being left and reopened.
    val currentUsage by rememberUpdatedState(session.usage)
    val followUpWrites = mapOf(
        FollowUpKey.MEDICATION to rememberCreateFormWrite(repo, fid, "onboard-medication"),
        FollowUpKey.LAB to rememberCreateFormWrite(repo, fid, "onboard-lab"),
        FollowUpKey.RELATIVES to rememberCreateFormWrite(repo, fid, "onboard-relatives", failureMessage = { e, fallback ->
            relativesFailureMessage(e, fallback, showsBillingEntryPoints(currentUsage))
        }),
        FollowUpKey.INVITE to rememberCreateFormWrite(repo, fid, "onboard-invite"),
    )
    val memberDraft = remember(memberWrite) { OnboardMemberDraft(memberWrite) }
    val recordDraft = remember(recordWrite) { OnboardRecordDraft(recordWrite) }
    val documentDraft = remember { OnboardDocumentDraft() }
    val unresolved = memberWrite.snapshot != null || recordWrite.snapshot != null ||
        followUpWrites.values.any { it.snapshot != null }
    val busy = memberWrite.busy || recordWrite.busy || followUpWrites.values.any { it.busy }
    var leaving by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    // What this run saved (the recap), the current form's unsaved-input flag (forms without a
    // draft holder report it), and the leave action waiting on "Discard what you've typed?".
    val recapItems = rememberSaveable(saver = RecapItemsSaver) { mutableStateListOf() }
    var formDirty by remember { mutableStateOf(false) }
    var pendingDiscard by remember { mutableStateOf<(() -> Unit)?>(null) }
    // Once the page has been shown, saving data must not retire it from under the user (the
    // "already in use" gate below is for deciding whether to OPEN, not whether to stay open).
    // Saved with the step, so turning the phone does not close setup or start it over.
    var begun by rememberSaveable { mutableStateOf(false) }
    // A retained save can be confirmed after the wizard was left and reopened: it must move the
    // wizard on screen, not the one it was sent from.
    var currentAdvance by remember { mutableStateOf<() -> Unit>({}) }
    // Fixed once the first screen is left: the document step going away later would drop a chosen
    // file and move every screen after it. TWIN: iOS `documentsPage`.
    var documentsPage by remember(fid) { mutableStateOf<Boolean?>(null) }
    val documentsOn = documentsPage ?: session.flag("documents")
    // Fixed once the goal question is left: a page switched off later must not take away a step the
    // person is typing in, or one that holds an unconfirmed save. TWIN: iOS `stepCtx`.
    var stepCtx by remember(fid) { mutableStateOf<GoalContext?>(null) }
    val goalCtx = stepCtx ?: GoalContext(
        canManage = session.canManage,
        soloMembers = soloMembers(session.usage),
        soloUsers = soloUsers(session.usage),
        emailInEnabled = session.flag("email_in"),
        medicationsEnabled = session.flag("medications"),
        labsEnabled = session.flag("labs"),
        documentsEnabled = documentsOn,
    )
    // Replay setup pre-ticks the stored goals.
    var goals by rememberSaveable { mutableStateOf(gateSelection(session.me.goals.orEmpty(), goalCtx)) }
    var savingGoals by remember { mutableStateOf(false) }
    var goalsError by remember { mutableStateOf<String?>(null) }
    // Read-only viewers can't add data, so never nudge them (parity with the web canEdit gate).
    if (!canEdit(session)) return
    val welcomeStatus = session.onboarding["welcome"] // null = unstarted; "done" | "skipped"
    // Already finished/skipped and not explicitly replaying → nothing to show.
    if (!forceOpen && welcomeStatus != null) return
    if (!begun && !mayOpen) return
    // The units are the first thing setup saves, so an account that has them was set up before.
    // TWIN: iOS `GettingStartedCard`, web `OnboardingProvider`.
    if (!forceOpen && !begun && session.me.unit_system != null) return
    // Don't stack on top of the "not a medical device" disclaimer — wait until it's accepted, then
    // flow straight into onboarding (the session reload on accept recomposes us). Parity with the
    // web OnboardingProvider's disclaimer-acked gate.
    if (session.me.disclaimer_acknowledged_at == null) return

    // Wait for the underlying data before deciding anything (avoids a flash / wrong state).
    // Once open, a read that starts again (a page switched on, a reconnect) must not close it.
    if (!begun && (members == null || records == null || measurements == null || documents == null || medications == null)) return

    val self = members.orEmpty().firstOrNull { it.is_self }
    val profileDone = self != null && (self.has_photo || self.birth_year != null || self.sex != null)
    val membersDone = members.orEmpty().size > 1
    // The record step saves a medication as a real one, so a medication completes it too.
    val recordDone = records.orEmpty().isNotEmpty() || medications.orEmpty().isNotEmpty()
    val medicationsOn = session.flag("medications")
    val measurementDone = measurements.orEmpty().isNotEmpty()
    val documentDone = documents.orEmpty().isNotEmpty()

    // An account with any real health activity is clearly already in use — auto-open is for
    // *fresh* accounts only, so retire the wizard even if the checklist isn't 100%. "Replay
    // setup" (forceOpen) ignores this gate. Mirrors the web `hasRealActivity` gate.
    if (!forceOpen && !begun && (membersDone || recordDone || measurementDone || documentDone)) return

    // Order matters: each step's inline quick-add form is picked by the step's `key` (see the
    // `when (s.key)` below). Solo declutter: a 1-seat unit drops the add-a-family-member step
    // (twin of web buildStarterSteps `canAddOthers`).
    val baseSteps = buildList {
        add(
            StartStep(
                "profile",
                "Complete your profile",
                "Add a photo, birth year or sex so your record feels like yours.",
                profileDone, "Complete profile",
            ),
        )
        if (!soloMembers(session.usage)) {
            add(
                StartStep(
                    "member",
                    "Add a family member",
                    "Track a partner, child or parent alongside you.",
                    membersDone, "Add a person",
                ),
            )
        }
        add(
            StartStep(
                "record",
                if (medicationsOn) "Record a condition, medication or allergy" else "Record a condition or allergy",
                "Jot down something you'd want a doctor to know.",
                recordDone, "Add a record",
            ),
        )
        add(
            StartStep(
                "measurement",
                "Log a measurement",
                "Weight, blood pressure, glucose — start a trend.",
                measurementDone, "Log a reading",
            ),
        )
        if (documentsOn) {
            add(
                StartStep(
                    "document",
                    "Upload a document",
                    "A lab report, prescription or scan, kept encrypted.",
                    documentDone, "Upload",
                ),
            )
        }
    }
    val doneCount = baseSteps.count { it.done }
    // Nothing left to do — quietly retire it (unless replaying, where the recap still shows).
    if (!forceOpen && !begun && doneCount == baseSteps.size) return

    // The five base steps, the goal gate, a screen per follow-up step the ticked goals produce
    // (none for zero goals), then the recap. TWIN: web GettingStartedWizard.
    val effectiveGoals = goals.filter { it in availableGoals(goalCtx) }
    val steps = wizardKeys(baseSteps.map { it.key }, effectiveGoals, goalCtx).map { k ->
        baseSteps.firstOrNull { it.key == k } ?: when (k) {
            GOAL_GATE_KEY -> StartStep(k, GOAL_GATE_TITLE, GOAL_GATE_HINT, false, "Next")
            RECAP_KEY -> StartStep(k, "You're all set", "Here's what you saved just now.", false, "Finish")
            else -> followUpDef(k).let { StartStep(k, it.title, it.description, false, "Skip step") }
        }
    }

    // Local guard so the page drops immediately on finish/skip; the synced write + session
    // reload then keeps it closed on every device. Reset when a replay is requested.
    var closed by rememberSaveable { mutableStateOf(false) }
    // Saved in this run: the page moves on without waiting for the session to be read again.
    var unitsSaved by rememberSaveable(session.me.id) { mutableStateOf(false) }
    androidx.compose.runtime.LaunchedEffect(forceOpen) { if (forceOpen) closed = false }

    // A one-time, step-by-step wizard. Finishing records `onboarding.welcome = "done"`,
    // dismissing records "skipped" — both synced across devices.
    // Reopened over an unresolved attempt (the page was left with "Leave form"): the step state
    // went with the closed page, so start on that attempt's own step — its locked form and Retry.
    val heldStep = when {
        memberWrite.snapshot != null -> "member"
        recordWrite.snapshot != null -> "record"
        else -> followUpWrites.entries.firstOrNull { it.value.snapshot != null }?.key
    }
    var step by rememberSaveable { mutableStateOf(replayStartStep(steps.map { it.key }, heldStep)) }
    val started = step > 0 // read here, so leaving the first screen recomposes and runs the effect
    androidx.compose.runtime.SideEffect { if (started && documentsPage == null && session.flagResolution == com.dossiermd.data.FlagResolution.RESOLVED) documentsPage = documentsOn }
    // Replay setup starts over with no leftovers from the last run (TWIN: iOS `onChange(of: forceOpen)`):
    // the recap, the goals (back to the stored ones), any goals error, and the first screen.
    var replaying by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(forceOpen) {
        val restarted = forceOpen && !replaying
        replaying = forceOpen
        if (restarted) {
            recapItems.clear()
            if (followUpWrites.values.none { it.snapshot != null }) stepCtx = null
            if (heldStep == null) documentsPage = null
            goals = gateSelection(session.me.goals.orEmpty(), goalCtx)
            goalsError = null
            step = replayStartStep(steps.map { it.key }, heldStep)
        }
    }
    fun close(value: String) {
        closed = true
        WelcomeWizard.forceOpen = false
        vm.markOnboarding("welcome", value)
    }
    // Leaving early (Finish later/back) records "skipped" only if welcome is still unset, so replaying
    // from Settings then dismissing never downgrades a prior "done" (parity with the web wizard).
    fun dismiss() {
        closed = true
        WelcomeWizard.forceOpen = false
        if (welcomeStatus == null) vm.markOnboarding("welcome", "skipped")
    }
    // After a step's inline save (or an explicit skip), move on — or finish the whole flow.
    fun advance() {
        if (steps[step.coerceAtMost(steps.lastIndex)].key == GOAL_GATE_KEY) stepCtx = goalCtx
        if (step < steps.lastIndex) step++ else close("done")
    }
    // A lambda, not `::advance`: two references to a local function compare equal, so the state would not change.
    androidx.compose.runtime.SideEffect { currentAdvance = { advance() } }
    // Reaching the recap means the run is complete, so a bare dismiss there finishes it.
    fun dismissFrom(key: String) { if (key == RECAP_KEY) close("done") else dismiss() }
    FormLeaveConfirmation(leaving, onKeep = { leaving = false }, onLeave = { leaving = false; dismiss() })
    DiscardConfirmation(
        open = pendingDiscard != null,
        onKeep = { pendingDiscard = null },
        onDiscard = {
            val leave = pendingDiscard
            pendingDiscard = null
            memberDraft.reset(); recordDraft.reset(); formDirty = false
            leave?.invoke()
        },
    )
    if (closed) return
    // Defensive: the step list can shrink between recompositions (usage arriving with a
    // session reload while the page is open) — never index past the end.
    val stepIndex = step.coerceAtMost(steps.lastIndex)
    val s = steps[stepIndex]
    // Unsaved typed input on the CURRENT form. The member, record and document forms keep their
    // fields in a draft holder; every other form reports through [formDirty].
    val dirty = when (s.key) {
        "member" -> memberDraft.isDirty
        "record" -> recordDraft.isDirty
        "document" -> documentDraft.isDirty
        else -> formDirty
    }
    // ONE guard for every way out of a form: Skip/Next, and Finish later. The unconfirmed-save
    // prompt (`leaving`) wins over the discard prompt.
    fun guarded(leave: () -> Unit) {
        if (needsDiscardConfirm(dirty, unresolved)) pendingDiscard = leave else leave()
    }
    fun followUpScope(selfId: String, write: FormWriteState?, onDone: () -> Unit, markDirty: (Boolean) -> Unit) = FollowUpScope(
        fid, selfId, onDone, markDirty, { item -> recapItems.add(item) },
        vm = vm,
        session = session,
        repo = repo,
        write = write,
        emailConfigured = session.me.email_configured,
        grantableRoles = grantableRoles(session),
    )
    val requestDismiss = { if (!busy) { if (unresolved) leaving = true else guarded { dismissFrom(s.key) } } }
    // The gate's Next: store the ticked goals (only if they changed), then move on. Ticking nothing is fine.
    fun saveGoalsAndAdvance() {
        if (!goalsChanged(session.me.goals.orEmpty(), effectiveGoals)) { advance(); return }
        savingGoals = true; goalsError = null
        scope.launch {
            runCatching { repo.saveOnboardingGoals(effectiveGoals) }
                .onSuccess { vm.reloadSession(); advance() }
                .onFailure { goalsError = "Couldn't save your choices. Try again, or continue without saving." }
            savingGoals = false
        }
    }
    val unitsNeeded = session.me.unit_system == null && !unitsSaved
    WelcomePage(
        // The basics are not optional: Back does nothing until the units are saved.
        onBack = { if (!unitsNeeded) requestDismiss() },
        action = {
            when {
                unitsNeeded -> WelcomeSignOut(vm)
                s.key != RECAP_KEY -> TextButton(enabled = !busy, onClick = requestDismiss) { Text("Finish later") }
            }
        },
    ) {
        androidx.compose.runtime.SideEffect { begun = true }
        if (unitsNeeded) {
            WelcomeUnits(vm) { unitsSaved = true }
            return@WelcomePage
        }
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            WelcomeTitle()
            MutedText("A few quick steps to set up your private health space. Step ${stepIndex + 1} of ${steps.size}.")
            LinearProgressIndicator(progress = { (stepIndex + 1).toFloat() / steps.size }, modifier = Modifier.fillMaxWidth())
            Text(s.title, Modifier.semantics { heading() }, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            MutedText(s.blurb)
            // The step's quick-add form is rendered INLINE right here (no dialog, no navigation).
            // key(s.key) resets the field state as the user moves between steps.
            androidx.compose.runtime.key(s.key) {
                androidx.compose.runtime.DisposableEffect(Unit) { onDispose { formDirty = false } }
                when (s.key) {
                    "profile" -> self?.let { OnboardProfileForm(repo, fid, it, { d -> formDirty = d }, ::advance) }
                    "member" -> self?.let { OnboardMemberForm(repo, fid, it.id, memberDraft, { item -> recapItems.add(item) }, ::advance) }
                    "record" -> self?.let { OnboardRecordForm(repo, fid, it.id, session.usage?.preferred_taxonomy ?: "none", recordDraft, medicationsOn,
                        // The record draft reports its own unsaved input.
                        followUpScope(it.id, recordWrite, onDone = { recordDraft.reset(); currentAdvance() }, markDirty = {}),
                        { item -> recapItems.add(item) }, ::advance) }
                    "measurement" -> self?.let { OnboardMeasurementForm(repo, fid, it.id, session.me, { d -> formDirty = d }, { item -> recapItems.add(item) }, ::advance) }
                    "document" -> self?.let { OnboardDocumentForm(vm, session, it.id, documentDraft, { item -> recapItems.add(item) }, ::advance) }
                    GOAL_GATE_KEY -> {
                        OnboardGoalGate(availableGoals(goalCtx), effectiveGoals, enabled = !savingGoals) { id ->
                            goals = toggleGoal(effectiveGoals, id, goalCtx); goalsError = null
                        }
                        goalsError?.let {
                            Text(it, color = MaterialTheme.colorScheme.error, modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
                            TextButton(onClick = { goalsError = null; advance() }) { Text("Continue without saving") }
                        }
                    }
                    RECAP_KEY -> OnboardRecap(recapItems) { route -> close("done"); onOpen(route) }
                    else -> self?.let {
                        followUpDef(s.key).content(followUpScope(it.id, followUpWrites[s.key], { currentAdvance() }) { d -> formDirty = d })
                    }
                }
            }
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                // "Skip step" skips only THIS step (never the whole setup); once a step is done
                // it reads "Next". "Finish later" and Back leave the wizard.
                // Skipping over typed input asks first (`guarded`).
                when (s.key) {
                    RECAP_KEY -> TextButton(onClick = { close("done") }) { Text("Finish") }
                    GOAL_GATE_KEY -> TextButton(enabled = !savingGoals, onClick = ::saveGoalsAndAdvance) { Text("Next") }
                    else -> TextButton(enabled = !unresolved, onClick = { guarded { step = stepIndex + 1 } }) { Text(if (s.done) "Next" else "Skip step") }
                }
            }
        }
    }
}

/** "Discard what you've typed?" — the wizard's guard over unsaved input. TWIN: web DiscardConfirm. */
@Composable
internal fun DiscardConfirmation(open: Boolean, onKeep: () -> Unit, onDiscard: () -> Unit) {
    if (open) com.dossiermd.ui.design.AlertDialog(
        onDismissRequest = onKeep,
        title = { Text(DISCARD_TITLE) },
        confirmButton = { TextButton(onClick = onDiscard) { Text(DISCARD_CONFIRM) } },
        dismissButton = { TextButton(onClick = onKeep) { Text(DISCARD_KEEP) } },
    )
}

/** The setup's page: a full screen of its own, on the app's plain background. */
@Composable
private fun WelcomePage(onBack: () -> Unit, action: @Composable () -> Unit, content: @Composable () -> Unit) {
    com.dossiermd.ui.design.Dialog(onDismissRequest = onBack, properties = fullScreenDialog()) {
        Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
            Column(Modifier.fillMaxSize().imePadding()) {
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 12.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    BrandMark(height = 40.dp, boxed = true)
                    action()
                }
                Column(
                    Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).padding(20.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                ) {
                    Box(Modifier.widthIn(max = 560.dp).fillMaxWidth()) { content() }
                }
            }
        }
    }
}

@Composable
private fun WelcomeTitle() {
    Text("Welcome to DossierMD", Modifier.semantics { heading() }, style = MaterialTheme.typography.displaySmall)
}

/** Until the units are saved the page cannot be closed, so it offers the account's way out. */
@Composable
private fun WelcomeSignOut(vm: MainViewModel) {
    val queue = remember(vm) { runCatching { vm.repo.offlineQueue() }.getOrNull() }
    val queued = rememberQueuedWriteCount(queue)
    var confirm by remember { mutableStateOf(false) }
    if (confirm) SignOutConfirmDialog(vm, queued, onDismiss = { confirm = false }, onConfirm = { vm.logout() })
    TextButton(onClick = { if (queued.needsSignOutConfirm) confirm = true else vm.logout() }) { Text("Sign out") }
}

/** The setup's one required choice. TWIN: web GettingStartedWizard's first screen / iOS `WelcomeUnits`. */
@Composable
private fun WelcomeUnits(vm: MainViewModel, onSaved: () -> Unit) {
    val scope = rememberCoroutineScope()
    var picked by rememberSaveable { mutableStateOf("") }
    var saving by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf(false) }
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        WelcomeTitle()
        MutedText("Let's set up your private health space. Choose your units first. You can skip any step after that, and come back anytime.")
        Text("Measurement units", Modifier.semantics { heading() }, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
        MutedText("What weight, height and temperature are logged in. You can change this later in Settings.")
        ChipRow(listOf("metric" to "Metric (kg, cm, °C)", "imperial" to "Imperial (lb, in, °F)"), picked, enabled = !saving) { picked = it; failed = false }
        if (failed) {
            Text("Couldn't save your units. Try again.", Modifier.semantics { liveRegion = LiveRegionMode.Polite }, color = MaterialTheme.colorScheme.error)
        }
        if (picked.isEmpty()) MutedText("Choose your measurement units to continue.")
        OnboardSaveButton(picked.isNotEmpty() && !saving, if (saving) "Saving…" else "Get started") {
            saving = true; failed = false
            scope.launch {
                val patch = ProfileUpdate(unit_system = picked, temperature_unit = if (picked == "imperial") "f" else "c")
                runCatching { vm.saveSettingsProfile(patch, picked) { it.unit_system.orEmpty() } }
                    .onSuccess { onSaved() }
                    .onFailure { failed = true }
                saving = false
            }
        }
    }
}

/** The closing recap: what this run saved, grouped by kind, each with an Open button; or one plain
 *  sentence when nothing was saved. */
@Composable
internal fun OnboardRecap(items: List<RecapItem>, onOpen: (String) -> Unit) {
    val groups = recapGroups(items)
    if (groups.isEmpty()) {
        MutedText(RECAP_NOTHING_SAVED)
        return
    }
    groups.forEach { group ->
        Text(group.title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
        group.items.forEach { item ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                Text(item.label, Modifier.weight(1f))
                TextButton(onClick = { onOpen(item.route) }, modifier = Modifier.semantics { contentDescription = "Open ${item.label}" }) { Text("Open") }
            }
        }
    }
}

// A tiny curated type set for onboarding (full editor offers the rest + dates/coding). "medication"
// saves a real medication.
private val ONBOARD_RECORD_TYPES = listOf(
    "condition" to "Condition",
    "medication" to "Medication",
    "allergy" to "Allergy",
    "procedure" to "Procedure",
    "note" to "Note",
)

// Curated metrics for the onboarding quick-log; blood_pressure is paired.
private val ONBOARD_METRICS = listOf(
    "weight", "height", "blood_pressure", "heart_rate", "blood_glucose", "temperature",
)

/** Shared "Save" button for the inline onboarding forms. */
@Composable
internal fun OnboardSaveButton(enabled: Boolean, label: String = "Save", onClick: () -> Unit) {
    Button(onClick = onClick, enabled = enabled, modifier = Modifier.fillMaxWidth()) { Text(label) }
}

/** A field for the integer birth year, so it opens a
 *  numeric keyboard instead of the shared `field()`'s full QWERTY one. Local to this screen
 *  because `field()` lives in WriteDialogs.kt; both now render through the one shared
 *  `design/TextField.kt` style. */
@Composable
private fun numericField(value: String, label: String, onChange: (String) -> Unit) {
    // The one shared field style — see `design/TextField.kt`.
    com.dossiermd.ui.design.DossierTextField(
        value = value,
        label = label,
        onChange = onChange,
        keyboardType = KeyboardType.Number,
    )
}

@Composable
private fun OnboardProfileForm(repo: DossierMDRepository, fid: String, member: MemberDto, onDirty: (Boolean) -> Unit, onSaved: () -> Unit) {
    val scope = rememberCoroutineScope()
    var saving by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
    var birthYear by remember { mutableStateOf(member.birth_year?.toString() ?: "") }
    var sex by remember { mutableStateOf(member.sex ?: "") }
    androidx.compose.runtime.SideEffect {
        onDirty(birthYear != (member.birth_year?.toString() ?: "") || sex != (member.sex ?: ""))
    }
    numericField(birthYear, "Birth year") { birthYear = it.filter(Char::isDigit) }
    ChipRow(
        listOf("female" to "Female", "male" to "Male", "intersex" to "Intersex", "unknown" to "Unknown"),
        sex,
    ) { sex = it }
    OnboardSaveButton(!saving && (birthYear.isNotBlank() || sex.isNotBlank())) {
        if (saving) return@OnboardSaveButton
        saving = true; error = null
        scope.launch {
            runCatching {
                repo.api.updateMember(
                    fid,
                    member.id,
                    FamilyMemberCreate(
                        display_name = member.display_name,
                        birth_year = birthYear.toIntOrNull(),
                        sex = sex.ifBlank { null },
                    ),
                )
            }.onSuccess { MembersRefresh.bump(); onSaved() }
                .onFailure { error = friendlyWriteError(it, "Couldn't save. Your fields are unchanged.") }
            saving = false
        }
    }
}

/** [onSaved] is the SHOWN form's "advance the wizard": a Retry after the page was left and reopened
 *  completes under the reopened step state, not the closure of the form that sent the first attempt
 *  (that step state went with the closed page). Refreshed by every composition of the form. */
internal class OnboardMemberDraft(val memberWrite: FormWriteState) {
    var onSaved: () -> Unit = {}
    var onRecap: (RecapItem) -> Unit = {}
    var name by mutableStateOf("")
    // Nothing is preselected; the shared relationship choices (ui/Relationships.kt).
    var term by mutableStateOf(UNSELECTED_RELATIONSHIP)
    /** Typed input not yet saved. The relation chip alone is a choice, not input. */
    val isDirty: Boolean get() = name.isNotBlank()
    /** "Discard": drop the typed name and the choice. */
    fun reset() { name = ""; term = UNSELECTED_RELATIONSHIP }
}
internal class OnboardRecordDraft(val write: FormWriteState) {
    var onSaved: () -> Unit = {}
    var onRecap: (RecapItem) -> Unit = {}
    var type by mutableStateOf(ONBOARD_RECORD_TYPES.first().first)
    // Shared with the medication form, so a typed name survives a change of type.
    val titleState = mutableStateOf("")
    var title by titleState
    // The condition/allergy term picked from the catalogue (the same selection the Add-record
    // dialog keeps); only a deliberate pick supplies a code.
    val selection = ConditionCatalogSelection()
    // The canonical record date model (ui/Records.kt): starts at "I don't know", never today.
    var dates by mutableStateOf(RecordFormState())
    val isDirty: Boolean get() = title.isNotBlank() || dates != RecordFormState()
    fun reset() { if (write.snapshot == null) { title = ""; type = ONBOARD_RECORD_TYPES.first().first; selection.clear(); dates = RecordFormState() } }
}

/** The document step's hand-off to the wizard's discard guard: a chosen file is typed input that
 *  is lost on Skip until it is uploaded. TWIN: web GettingStartedWizard `StarterDocumentContext`
 *  / iOS `OnboardDocumentDraft`. */
internal class OnboardDocumentDraft {
    /** A file is chosen (whatever the upload is doing). */
    var chosen by mutableStateOf(false)
    val isDirty: Boolean get() = chosen
}

@Composable
private fun OnboardMemberForm(repo: DossierMDRepository, fid: String, anchorId: String, draft: OnboardMemberDraft, onRecap: (RecapItem) -> Unit, onSaved: () -> Unit) {
    val memberWrite = draft.memberWrite
    androidx.compose.runtime.SideEffect { draft.onSaved = onSaved; draft.onRecap = onRecap }
    val locked = memberWrite.editsLocked
    FormActionMessage(memberWrite.error, networkFormBlockReason(OfflineState.offline),
        onRetry = if (memberWrite.canRetry) ({ memberWrite.retry() }) else null,
        failureRevision = memberWrite.failureRevision, onStartNewAfterReview = if (memberWrite.phase == WritePhase.PARKED) ({ memberWrite.startNewAfterReview() }) else null)
    field(draft.name, "Their name", enabled = !locked) { draft.name = it }
    // The same twelve shared choices as the person form, plus the deliberate no-edge choice, in ONE
    // POST /members: a failure saves neither the person nor the link.
    ChipRow(RELATION_OPTIONS.map { it.label to it.label } + (NO_RELATIONSHIP to NO_RELATIONSHIP_LABEL), draft.term, enabled = !locked) { draft.term = it }
    if (draft.term != UNSELECTED_RELATIONSHIP) MutedText(relationshipPreview(draft.name, draft.term, "", anchorIsYou = true))
    OnboardSaveButton(!locked && !OfflineState.offline && draft.name.isNotBlank() && relationshipChoiceReady(draft.term, anchorId, listOf(anchorId))) {
        memberWrite.runKeyed(repo, fid, anchorId, "members",
            FamilyMemberCreate(display_name = draft.name.trim(), sex = relationOption(draft.term)?.sex,
                relationship = memberRelationship(draft.term, anchorId, shareParents = true, biological = true)),
            write = { frozen -> repo.api.createMember(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
            onSuccess = { created ->
                draft.onRecap(RecapItem("member", created.id, draft.name.trim(), "person/${created.id}"))
                draft.name = ""; draft.term = UNSELECTED_RELATIONSHIP; MembersRefresh.bump(); draft.onSaved()
            })
    }
}

@Composable
private fun OnboardRecordForm(repo: DossierMDRepository, fid: String, memberId: String, taxonomy: String, draft: OnboardRecordDraft, medicationsOn: Boolean, medicationScope: FollowUpScope, onRecap: (RecapItem) -> Unit, onSaved: () -> Unit) {
    val write = draft.write
    // Medications have one home: that type saves a real medication, through the medication step's own form.
    // Both forms share the wizard's one retained write; a refused attempt ends when the type changes.
    val typeChips = @Composable {
        ChipRow(ONBOARD_RECORD_TYPES.filter { medicationsOn || it.first != "medication" || draft.type == "medication" }, draft.type, enabled = !write.editsLocked) {
            if (it != draft.type) { write.clear(); draft.type = it }
        }
    }
    if (draft.type == "medication") {
        typeChips()
        com.dossiermd.ui.onboarding.MedicationStep(medicationScope, draft.titleState)
        return
    }
    val canCode = draft.type == "condition" || draft.type == "allergy"
    val category = if (draft.type == "allergy") "Allergy" else "Condition"
    val selectionScope = "$fid|$memberId|${draft.type}|$taxonomy"
    androidx.compose.runtime.LaunchedEffect(draft.title, selectionScope) { draft.selection.retain(draft.title, selectionScope) }
    // The shared catalogue typeahead (250 ms pause, 2-character floor, failed kept apart from empty).
    val conditionSearch = rememberCatalogueSearch<ConditionConceptOut>(if (canCode) draft.title else "", fid, selectionScope, category) { q ->
        CatalogueAnswer(repo.api.conditionCatalog(fid, q = q, category = category).concepts)
    }
    androidx.compose.runtime.SideEffect { draft.onSaved = onSaved; draft.onRecap = onRecap }
    FormActionMessage(write.error, networkFormBlockReason(OfflineState.offline),
        onRetry = if (write.canRetry) ({ write.retry() }) else null, failureRevision = write.failureRevision, onStartNewAfterReview = if (write.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
    typeChips()
    field(draft.title, "What is it? (e.g. Asthma)", enabled = !write.editsLocked) { if (!write.editsLocked) { draft.selection.retain(it, selectionScope); draft.title = it } }
    val matchedCode = if (canCode) draft.selection.codeFor(taxonomy) else null
    if (canCode) {
        if (draft.title.isNotBlank()) {
            Text(if (matchedCode != null) "Coded as ${taxonomy.uppercase()} $matchedCode" else "Saved as free text",
                style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite })
        }
        CatalogueSearchNotice(conditionSearch)
        val suggestions = if (draft.title.trim().length >= CATALOGUE_MIN_QUERY) draft.selection.alternatives(conditionSearch.items, taxonomy) else emptyList()
        if (suggestions.isNotEmpty()) {
            com.dossiermd.ui.design.RecordListBody(listOf(com.dossiermd.ui.design.RecordSection("Suggestions", suggestions.map { concept ->
                val codes = listOfNotNull(concept.icd10?.takeIf { it.isNotBlank() }?.let { "ICD-10 $it" }, concept.snomed?.takeIf { it.isNotBlank() }?.let { "SNOMED $it" }, concept.loinc?.takeIf { it.isNotBlank() }?.let { "LOINC $it" }).joinToString(" · ")
                com.dossiermd.ui.design.RecordRow(concept.label, codes.ifBlank { "Free text" }, com.dossiermd.ui.design.RowTrail.Chevron,
                    { if (!write.editsLocked) { draft.selection.choose(concept, selectionScope); draft.title = concept.label } },
                    role = androidx.compose.ui.semantics.Role.Button)
            })))
        }
        if (draft.selection.concept != null) TextButton(enabled = !write.editsLocked, onClick = { draft.selection.clear() }) { Text("Save as free text") }
    }
    // The same canonical date fields as the Add-record dialog (ui/Records.kt RecordDateFields).
    RecordDateFields(draft.dates, recordVocabulary(draft.type).dateLabel, enabled = !write.editsLocked) { if (!write.editsLocked) draft.dates = it }
    OnboardSaveButton(!write.editsLocked && !OfflineState.offline && draft.title.isNotBlank() && recordDateError(draft.dates) == null) {
        write.runKeyed(repo, fid, memberId, "records",
            RecordCreate(member_id = memberId, record_type = draft.type, title = draft.title.trim(),
                // A listed condition/allergy is stored coded, as the Add-record dialog does.
                code_system = if (matchedCode != null) taxonomy else null, code = matchedCode,
                code_display = if (matchedCode != null) draft.selection.concept?.label else null).withDates(recordDates(draft.dates)),
            write = { frozen -> repo.api.createRecord(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
            onSuccess = { created ->
                draft.onRecap(RecapItem("record", created.id, created.title, RECORDS_ROUTE))
                draft.onSaved()
            })
    }
}

@Composable
private fun OnboardMeasurementForm(repo: DossierMDRepository, fid: String, memberId: String, me: com.dossiermd.data.Me, onDirty: (Boolean) -> Unit, onRecap: (RecapItem) -> Unit, onSaved: () -> Unit) {
    // One retained keyed attempt: the reading (and its moment) freeze once Save is pressed, every
    // control locks while it is in flight or unresolved, and Retry resends that exact reading.
    // TWIN: web GettingStartedWizard MeasurementForm.
    val write = rememberCreateFormWrite(repo, fid, "onboard-measurement/$memberId")
    val locked = write.editsLocked
    FormActionMessage(write.error, onRetry = write.retryAction,
        failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
    var metric by remember { mutableStateOf(ONBOARD_METRICS.first()) }
    var value by remember { mutableStateOf("") }
    var value2 by remember { mutableStateOf("") }
    val unit = accountDisplayUnit(metric, me).orEmpty() // the units chosen on the first screen
    val paired = metric == "blood_pressure"
    androidx.compose.runtime.SideEffect { onDirty(value.isNotBlank() || value2.isNotBlank()) }
    ChipRow(ONBOARD_METRICS.map { it to prettyMetric(it, null) }, metric, enabled = !locked) {
        if (!locked) { metric = it; value = ""; value2 = "" }
    }
    val parsed = parseNumber(value)
    val parsed2 = parseNumber(value2)
    val draftError = if (value.isNotBlank()) measurementDraftError(metric, value, if (paired) value2 else null, unit) else null
    DecimalField(value, if (paired) "Systolic ($unit)" else "Value${if (unit.isNotBlank()) " ($unit)" else ""}",
        onChange = { raw, _ -> value = raw }, error = draftError?.takeIf { it.field == "value" }?.message, enabled = !locked)
    if (paired) DecimalField(value2, "Diastolic ($unit)", onChange = { raw, _ -> value2 = raw },
        error = draftError?.takeIf { it.field == "value2" }?.message, enabled = !locked)

    OnboardSaveButton(!locked && parsed != null && (!paired || parsed2 != null) && draftError == null) {
        if (locked || parsed == null || (paired && parsed2 == null) || draftError != null) return@OnboardSaveButton
        val reading = MeasurementCreate(
            member_id = memberId,
            metric_type = metric,
            value = parsed,
            value2 = if (paired) parsed2 else null,
            unit = unit,
            // Captured once, here: a Retry never restamps the reading.
            measured_at = java.time.Instant.now().toString(),
        )
        // Offline-capable quick-log (queued + replayed on a transport failure).
        write.runKeyed(write.snapshotFor(repo, fid, memberId, "measurements", reading),
            write = { frozen ->
                repo.logMeasurement(frozen.owner.familyId, frozen.decoded<MeasurementCreate>(),
                    frozenBodyJson = frozen.bodyJson, idempotencyKey = frozen.key)
            },
            onSuccess = {
                onRecap(RecapItem("measurement", "", "${prettyMetric(metric, null)} reading", "measurements/$memberId"))
                onSaved()
            })
    }
}

@Composable
internal fun OnboardDocumentForm(vm: MainViewModel, session: Session, memberId: String, draft: OnboardDocumentDraft, onRecap: (RecapItem) -> Unit, onSaved: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    // One canonical keyed attempt — the picked file's bytes and the type freeze on
    // Save; a lost answer keeps them locked with Retry of the same upload and key.
    // TWIN: web GettingStartedWizard DocumentForm / iOS OnboardDocumentForm.
    val write = rememberCreateFormWrite(vm.repo, session.activeFamilyId, "onboard-document/$memberId")
    var reading by remember { mutableStateOf(false) }
    var readError by remember { mutableStateOf<String?>(null) }
    val locked = reading || write.editsLocked
    FormActionMessage(write.error ?: readError, onRetry = write.retryAction,
        failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)
    var type by remember { mutableStateOf(DOCUMENT_TYPE_FILTERS.first().first) }
    var docName by remember { mutableStateOf("") }
    var picked by remember { mutableStateOf<Uri?>(null) }
    var pickedSize by remember { mutableStateOf<Long?>(null) }
    // "Sync only on Wi-Fi" (Data & background settings) — the wizard's first upload is a
    // transfer like any other, so a large one on mobile data asks first.
    var wifiOnly by remember { mutableStateOf(false) }
    var mobileConfirm by remember { mutableStateOf<PendingTransfer?>(null) }
    LaunchedEffect(Unit) { wifiOnly = TokenStore(context).bgWifiOnly() }
    val pickFile = rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.GetContent(),
    ) { uri ->
        if (!locked) {
            picked = uri
            pickedSize = uri?.let { pickedSizeBytes(context, listOf(it)) }
        }
    }

    fun doUpload() {
        val uri = picked ?: return
        if (locked) return
        reading = true; readError = null
        scope.launch {
            val frozen = try {
                // This form's write checks its owner (rememberCreateFormWrite), so the frozen attempt must
                // carry the real one: uploadSnapshot's blank owner is never current and Save sent nothing.
                uploadSnapshot(write.snapshot, "documents", DocumentUploadFields(memberId, type, display_name = docName.trim().ifBlank { null }),
                    listOf(readUploadPart(context, uri, "file"))).let {
                    it.copy(owner = WriteOwner(vm.repo.tokens.formEpoch.value,
                        vm.repo.offlineScope()?.first.orEmpty(), session.activeFamilyId, memberId, "documents"))
                }
            } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
            catch (_: Exception) { readError = "We couldn't read that file. Choose it again."; null }
            finally { reading = false }
            frozen ?: return@launch
            write.runKeyed(frozen, write = { sending ->
                when (val outcome = vm.uploadDocument(session, sending, idempotencyKey = sending.key)) {
                    is UploadOutcome.Success -> com.dossiermd.data.QuickLogOutcome.SYNCED
                    UploadOutcome.PasswordRequired, UploadOutcome.PasswordIncorrect -> throw LocalWriteRefusal(
                        "This file is password-protected. Use Documents to upload it with its password.")
                    is UploadOutcome.Failed -> throw outcome.cause ?: LocalWriteRefusal(outcome.message)
                }
            }, onSuccess = {
                onRecap(RecapItem("document", "", docName.trim().ifBlank { "Document" }, "documents/$memberId"))
                onSaved()
            })
        }
    }

    fun requestUpload() {
        if (picked == null || locked) return
        if (shouldConfirmLargeTransfer(pickedSize, wifiOnly, isMetered(context))) {
            mobileConfirm = PendingTransfer(pickedSize, "upload") { doUpload() }
        } else {
            doUpload()
        }
    }
    androidx.compose.runtime.SideEffect { draft.chosen = picked != null }
    androidx.compose.runtime.DisposableEffect(Unit) { onDispose { draft.chosen = false } }

    ChipRow(DOCUMENT_TYPE_FILTERS, type, enabled = !locked) { type = it }
    OutlinedButton(onClick = { pickFile.launch("*/*") }, enabled = !locked, modifier = Modifier.fillMaxWidth()) {
        Text(picked?.let { "File selected" } ?: "Choose a file")
    }
    // TWIN: the main upload dialog's optional name (UploadDocumentDialog).
    androidx.compose.material3.OutlinedTextField(
        value = docName, onValueChange = { docName = it.take(400) }, enabled = !locked,
        label = { Text("Name (optional)") },
        supportingText = { Text("For example, Sleep test results. Leave it blank to use the file name.") },
        singleLine = true, modifier = Modifier.fillMaxWidth(),
    )
    OnboardSaveButton(!locked && picked != null) { requestUpload() }
    // The upload sheet's own Cancel. A stopped read leaves the form as it was; a stopped send may
    // have been stored, so the form stays and offers Retry of the same upload.
    if (reading || write.busy) UploadSheetExit("Cancel", scope, write, onDismiss = {})
    mobileConfirm?.let { p ->
        MobileDataConfirmDialog(
            sizeBytes = p.sizeBytes,
            verb = p.verb,
            onConfirm = {
                mobileConfirm = null
                p.run()
            },
            onDismiss = { mobileConfirm = null },
        )
    }
}
