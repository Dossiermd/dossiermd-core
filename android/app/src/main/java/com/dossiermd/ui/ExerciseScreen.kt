package com.dossiermd.ui

import com.dossiermd.data.AppGson
import com.dossiermd.data.workoutSessionHistory
import androidx.compose.runtime.key
import com.dossiermd.ui.design.Switch
import kotlinx.coroutines.ensureActive

import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.Dialog
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ReadFact
import com.dossiermd.ui.design.ReadFactSection
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.allKnown
import com.dossiermd.ui.design.orThrow
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.design.sectionReadError

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.CalendarMonth
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.MoreHoriz
import androidx.compose.material.icons.outlined.Star
import androidx.compose.material.icons.outlined.StarBorder
import androidx.compose.material3.AssistChip
import androidx.compose.material3.Checkbox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.layout.positionInParent
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.sp
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.notify.GpsRecorderService
import com.dossiermd.notify.RouteRecorder
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ConnectionOut
import com.dossiermd.data.ExerciseCatalogItemOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.RoutineCreate
import com.dossiermd.data.RoutineExerciseDto
import com.dossiermd.data.RoutineOut
import com.dossiermd.data.RoutineSetDto
import com.dossiermd.data.WorkoutExerciseDto
import com.dossiermd.data.WorkoutGoalOut
import com.dossiermd.data.WorkoutGoalUpdate
import com.dossiermd.data.WorkoutPlanCreate
import com.dossiermd.data.WorkoutPlanDayDto
import com.dossiermd.data.WorkoutPlanOut
import com.dossiermd.data.RoutePoint
import com.dossiermd.data.WorkoutRouteOut
import com.dossiermd.data.WorkoutSessionCreate
import com.dossiermd.data.WorkoutSessionOut
import com.dossiermd.data.WorkoutSetDto
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import com.dossiermd.data.AssessmentCreate
import com.dossiermd.data.QuestionnaireDefOut
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaTypeOrNull
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import kotlinx.coroutines.launch

/**
 * Exercise / workout diary — the Android mirror of the web Exercise page. Member
 * selector + day navigation, a weekly goal summary (active minutes vs WHO 150),
 * the day's sessions (each editable + deletable), and a training-volume trend.
 * Strength and cardio are both logged through one dialog whose fields adapt to the
 * exercise's measurement type. Performance numbers are decrypted server-side.
 */
@Composable
fun ExerciseScreen(
    repo: DossierMDRepository,
    session: com.dossiermd.data.Session,
    preselectMemberId: String? = null,
    // The nav-hub sub-page: "overview" (all types) or one activity family. Drives which
    // sessions/routines/cards show + the logger's default activity type. Twin of the web
    // ExercisePage `view` prop.
    view: String = "overview",
    onOpenView: (String) -> Unit = {},
    todayDate: java.time.LocalDate = java.time.LocalDate.now(displayZone()),
) {
    if (!session.flag("exercise") || (view == "classes" && !session.flag("exercise_classes"))) {
        com.dossiermd.ui.design.DossierScreen { MutedText("This exercise view is hidden.") }
        return
    }
    val isOverview = view == "overview"
    val showStrengthCards = isOverview || view == "strength"
    val viewLabel = EXERCISE_VIEWS.firstOrNull { it.first == view }?.second ?: "Exercise"
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    val scope = rememberCoroutineScope()

    // The quick-add intent is consumed BEFORE the gates below, not after them: a target left set
    // because the screen returned early stayed in PendingAdd and re-opened the editor on the next
    // Exercise composition, from wherever the user had navigated to. It is held here as a
    // local request and handed to whichever editor this composition ends up showing.
    var quickAddRequest by remember { mutableStateOf(false) }
    var quickAddResolution by remember { mutableStateOf<QuickAddResolver?>(null) }
    ConsumeQuickAdd("workout") { resolve ->
        quickAddResolution = resolve
        quickAddRequest = true
    }

    val members by load(fid) { repo.api.members(fid) }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty()
    // A person from a LINKED unit carries no exercise data in this unit. The shell's person chip
    // offers them all the same, so falling back to this unit's own person keeps the hub usable
    // instead of dead-ending on a chrome-less sentence with no header, sub-tabs or back.
    val localMembers = memberList.filter { it.linked_unit_name == null }
    // The active person comes from the top-bar switcher (ActivePerson); a deep-link arg wins.
    val requestedId = preselectMemberId ?: ActivePerson.memberId ?: session.selfMemberId
    val memberId = requestedId?.takeIf { id -> localMembers.any { it.id == id } }
        ?: session.defaultPersonId?.takeIf { id -> localMembers.any { it.id == id } }
        ?: localMembers.firstOrNull()?.id
    // The roster [memberId] was chosen from: read live in the effect, a roster that landed in between would pair
    // with the old null [memberId] and decline a request that has a person.
    val roster = members
    LaunchedEffect(quickAddRequest, roster, memberId) {
        if (quickAddRequest && roster != null && memberId == null) {
            quickAddRequest = false
            quickAddResolution?.invoke(QuickAddResolution.Declined)
            quickAddResolution = null
        }
    }

    if (members == null || members?.isFailure == true || memberId == null) {
        // One read state for all three cases — loading, a failed member read, and a unit whose
        // only people belong to a linked unit (the filtered list is then empty).
        ScreenColumn("Exercise", eyebrow = "Track · Exercise") {
            ListState(members?.map { localMembers }, empty = "Add a person first.") { SectionLoading() }
        }
        return
    }

    val nameOf = { id: String -> localMembers.firstOrNull { it.id == id }?.display_name }
    // Twin: iOS ExerciseScreen.createOnly. Keep mounted reads/drafts across connectivity changes;
    // an offline-first screen promotes explicitly, after its capture has been closed.
    var createOnly by rememberSaveable(session.me.id, fid, memberId) { mutableStateOf(OfflineState.offline) }
    if (createOnly) {
        key(repo, session.me.id, fid, memberId) {
            Column(Modifier.fillMaxSize()) {
                if (!OfflineState.offline) Button(
                    onClick = { createOnly = false },
                    modifier = Modifier.fillMaxWidth().padding(Space.gutter),
                ) { Text("Show history") }
                if (editable && view == "cardio") {
                    ExpandSection("Record a run or ride", open = true) {
                        GpsRecorderCard(repo, fid, memberId, nameOf) {}
                    }
                }
                OfflineWorkoutEntry(
                    repo, session, memberId, view, quickAddRequest,
                    onQuickAddResolved = { resolution ->
                        quickAddRequest = false
                        quickAddResolution?.invoke(resolution)
                        quickAddResolution = null
                    },
                )
            }
        }
        return
    }
    val connected = !OfflineState.offline
    var detailsOpen by rememberSaveable { mutableStateOf(false) }
    var gpsOpen by remember(memberId) { mutableStateOf(false) }
    LaunchedEffect(RouteRecorder.recording) {
        if (RouteRecorder.recording) gpsOpen = true
    }
    if (editable && view == "cardio") {
        // A track kept on this phone (the app closed mid-run, or a save failed) is offered at once,
        // not behind a closed disclosure. One that can't be opened says so there too.
        val context = androidx.compose.ui.platform.LocalContext.current
        LaunchedEffect(memberId) {
            if (runCatching { PendingTrackStore.load(context) != null }.getOrDefault(true)) gpsOpen = true
        }
    }

    // Saveable so a rotation mid-session brings the logger back (its content restores from
    // the persisted draft; complex states like the trend range stay plain).
    var day by rememberSaveable { mutableStateOf(todayDate.toString()) }
    var refresh by remember { mutableStateOf(0) }
    // The shared range selector drives both the volume trend and how far back the
    // workout fetch reaches (presets → days; 1Y/All → 365; Custom → its span).
    var trendRange by remember { mutableStateOf(TimeRangeSel(preset = "90d")) }
    val trendDays = trendDaysFor(trendRange)
    var goalsOpen by remember(repo, fid, memberId) { mutableStateOf(false) }
    var editor by remember { mutableStateOf<WorkoutSessionOut?>(null) } // session being edited
    var addOpen by rememberSaveable { mutableStateOf(false) }
    var liveMode by rememberSaveable { mutableStateOf(false) } // addOpen as an interactive (timed) session
    var deleteSession by remember(repo, fid, memberId) { mutableStateOf<WorkoutSessionOut?>(null) }
    var deleteRoutine by remember(repo, fid, memberId) { mutableStateOf<RoutineOut?>(null) }
    var deletePlan by remember(repo, fid, memberId) { mutableStateOf<WorkoutPlanOut?>(null) }
    var createPlanOpen by remember(repo, fid, memberId) { mutableStateOf(false) }
    // Prefill for a new workout (from a routine "Start" or "Repeat last"); null = blank.
    var prefillEx by remember { mutableStateOf<List<WorkoutExerciseDto>?>(null) }
    var prefillTitle by remember { mutableStateOf("") }
    var prefillActivity by remember { mutableStateOf("strength_training") }
    // The routine the logger was started from ("Update routine <name>" offer) and
    // a routine being edited in place (routine-edit mode).
    var startedFromRoutine by remember { mutableStateOf<RoutineOut?>(null) }
    var routineEdit by remember { mutableStateOf<RoutineOut?>(null) }
    // Persisted in-progress draft: offered as a "Resume workout?" banner; the
    // editor rehydrates from it when resumed (or after rotation/process death).
    var draftTick by remember { mutableStateOf(0) }
    var resumeDraft by remember { mutableStateOf<WorkoutDraftData?>(null) }
    // True only for the composition that OPENED the logger by a tap; false after rotation /
    // process death, which is how a recreated editor knows to rehydrate from the disk draft
    // instead of mounting blank (and clobbering it).
    var editorFresh by rememberSaveable { mutableStateOf(false) }

    // Import a GPS route file (GPX/TCX/FIT) → a cardio workout (parsed server-side, no egress).
    val context = LocalContext.current
    // The import is one canonical keyed attempt, kept per person (a switch hides it).
    val routeImportWrite = rememberCreateFormWrite(repo, fid, "route-import/$memberId")
    // Creating a plan and copying a family member's routine are each one keyed attempt too.
    val planWrite = rememberCreateFormWrite(repo, fid, "create-plan/$memberId")
    val copyWrite = rememberCreateFormWrite(repo, fid, "copy-routine/$memberId")
    val routeImport = androidx.compose.runtime.key(repo, fid, memberId) {
        val importScope = rememberCoroutineScope()
        remember { RouteImportState(repo, context.applicationContext, fid, memberId, importScope, routeImportWrite) { refresh++ } }
    }
    val routeImporter = rememberLauncherForActivityResult(ActivityResultContracts.GetContent(), afterUnlock { uri ->
        uri?.let(routeImport::select)
    })

    val defaultActivity = defaultActivityForView(view)

    // EVERY explicit fresh open of the logger (Start / Log / quick-add / routine Start /
    // Repeat last / plan day) goes through here. A fresh start must NEVER be hijacked by a
    // stale on-disk draft — only the Resume banner resumes one — so the disk draft is
    // cleared up-front and the open is marked fresh (the mount latch below does the rest).
    fun openFreshEditor(
        liveSession: Boolean,
        exs: List<WorkoutExerciseDto>? = null,
        exTitle: String = "",
        exActivity: String = defaultActivity,
        fromRoutine: RoutineOut? = null,
    ) {
        prefillEx = exs; prefillTitle = exTitle; prefillActivity = exActivity
        startedFromRoutine = fromRoutine; resumeDraft = null; editorFresh = true
        liveMode = liveSession
        scope.launch { WorkoutDraftStore.clear(context); draftTick++ }
        addOpen = true
    }
    // The intent was taken out of PendingAdd above the gates; act on it here, once.
    LaunchedEffect(quickAddRequest) {
        if (quickAddRequest) {
            quickAddRequest = false
            if (editable) {
                openFreshEditor(liveSession = false)
                quickAddResolution?.invoke(QuickAddResolution.Opened)
            } else quickAddResolution?.invoke(QuickAddResolution.Declined)
            quickAddResolution = null
        }
    }

    val trendStart = addDaysW(day, -(trendDays - 1L))
    val sessions by load(listOf(memberId, day, trendDays, refresh)) {
        // The trend window's volume/day cards are sums: the whole window or a failed read.
        repo.api.workoutSessionHistory(fid, memberId, start = trendStart, end = day).completeOrThrow()
    }
    // Personal-record boards + training-consistency need the FULL history, not just the trend
    // window — one all-time fetch (far-past start, capped) feeds them, kept separate so the
    // volume/day cards stay windowed. workout-sessions has no default window, so this is explicit.
    //
    // Every person-scoped read below is keyed on the PERSON as well as listing it in its load key.
    // `load` keeps a successful result on screen while a re-keyed read is in flight, so the shell's
    // person chip — which switches without navigating — used to leave the previous person's
    // history, goal, heart-rate readings and classes under the new person's name until the new
    // read landed. The key starts the read over; the screen's own state
    // (disclosure, day, open editor) deliberately survives the switch, so only the reads are keyed.
    // `sessions` above needs no key: it is filtered to the person where it is read (`rawWindow`).
    val prSessions by key(fid, memberId) {
        load(listOf(fid, memberId, todayDate, refresh, "pr")) {
            loadExerciseHistory(repo, fid, memberId, todayDate)
        }
    }
    // Records and statistics are all-time: until every page is read they say so.
    val prHistory = rememberHistoryContinuation(prSessions?.getOrNull(), { it.id }) { cursor ->
        loadExerciseHistory(repo, fid, memberId, todayDate, cursor)
    }
    val prComplete = prHistory.complete
    val prAll = prHistory.items.orEmpty()
    val prWindow = if (isOverview) prAll else prAll.filter { activityView(it.activity_type) == view }
    val goal by key(fid, memberId) { load(memberId to refresh) { repo.api.workoutGoal(fid, memberId) } }
    val routines by load(refresh) { repo.api.workoutRoutines(fid) }
    val plans by load(refresh) { repo.api.workoutPlans(fid) }
    val connections by load(refresh) { repo.api.connections(fid) }
    // Catalog supplies each exercise's muscles for the per-muscle volume breakdown.
    var catalogRefresh by remember { mutableStateOf(0) }
    val catalog by load(fid to catalogRefresh) { repo.api.exerciseCatalog(fid, "").catalogueAnswer().items }
    // Booked classes live on the shared calendar (event_type="class") — only needed on Classes.
    val classEvents by key(fid, memberId) {
        load(listOf(memberId, refresh, view)) {
            if (view == "classes") repo.api.events(fid, memberId) else emptyList()
        }
    }
    var bookClassOpen by remember(repo, fid, memberId) { mutableStateOf(false) }

    // In-progress draft on disk → "Resume workout in progress?" banner. Reloaded
    // whenever the editor closes (successful save / discard clears it).
    val savedDraftState by load(listOf(fid, addOpen, draftTick)) { WorkoutDraftStore.load(context) }
    val savedDraft = savedDraftState?.getOrNull()?.takeIf { it.familyId == fid && it.memberId == memberId &&
        (it.ownerUserId == null || it.ownerUserId == session.me.id) }

    // Scope to this sub-page's activity family (overview = all). Everything below reads `window`.
    // Read-safe: every card that reads this waits for a landed session read.
    val rawWindow = sessions?.getOrNull().orEmpty().filter { it.member_id == memberId }
    val window = if (isOverview) rawWindow else rawWindow.filter { activityView(it.activity_type) == view }
    val daySessions = window.filter { it.performed_on == day }
    // Read-safe: the routines card waits for the read.
    val allRoutines = routines?.getOrNull().orEmpty()
    val viewRoutines = if (isOverview) allRoutines else allRoutines.filter { activityView(it.activity_type) == view }
    val g = goal?.getOrNull()

    val currentWindow = prWindow.filter { it.performed_on >= todayDate.minusDays(89).toString() }
    val hrRows by key(fid, memberId) {
        load(listOf(fid, memberId, todayDate, refresh, view, "exact-hr", displayZone().id)) {
            if(view == "cardio") loadExerciseHeartRates(repo, fid, memberId, todayDate) else emptyList()
        }
    }
    com.dossiermd.ui.design.DossierScreen(
        header = {
            com.dossiermd.ui.design.ScreenHeader(if(isOverview) "Exercise" else viewLabel,
                eyebrow = "Track · Exercise",
                intro = if(isOverview) "Week of ${fmtDate(startOfWeekW(todayDate.toString()))}" else null,
                // The shell places the person chip on every person-scoped route, Exercise
                // included. This used to fall back to a chip of its own, which made Exercise the
                // one tracker in the Reproductive/Track group that showed a switcher where its
                // siblings showed none — one switcher, placed once.
                trailing = com.dossiermd.ui.design.LocalScreenTrailing.current,
                below = com.dossiermd.ui.design.LocalScreenBelow.current ?: { com.dossiermd.ui.design.HubSubTabs(EXERCISE_VIEWS.filter { it.first != "classes" || session.flag("exercise_classes") }
                        .map { com.dossiermd.ui.design.SubTab(it.second, it.first) },
                    view, { onOpenView(it.route) }) })
        }, contentSpacing = Space.headerToFirstCard,
    ) {
        // Keyed on the person for the reason the reads above are: its queue read retains the last
        // person's rows while the next one is in flight, and under vault contention that left one
        // person's queued workouts — with their Discard — listed under another's name.
        key(fid, memberId) { PendingWorkouts(repo, fid, memberId, editable) }
        if (!connected) MutedText("Changing saved workouts, routes, routines, goals and class bookings needs a connection. You can still log new workouts.")

        // Start / Log (/ Import route) sit DIRECTLY under the hero on every view — they used to
        // live inside the "Workouts, goals & details" disclosure, so the only visible way to log
        // a workout was the bottom-bar "+" sheet and the live "Start" had no entry point at all.
        // One row, one definition, called from each view branch below.
        val heroActions: @Composable () -> Unit = {
            if (editable) {
                Button(
                    onClick = { openFreshEditor(liveSession = true) },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(if (view == "classes") "Start class" else "Start workout") }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                    OutlinedButton(
                        onClick = { openFreshEditor(liveSession = false) },
                        modifier = Modifier.weight(1f),
                    ) { Text(if (view == "classes") "Log class" else "Log") }
                    // GPS route import is cardio-only (a view-specific extra on the action row).
                    if (isOverview || view == "cardio") {
                        OutlinedButton(
                            onClick = { routeImporter.launch("*/*") },
                            enabled = connected && !routeImport.busy && routeImport.source == null && routeImportWrite.snapshot == null,
                            modifier = Modifier.weight(1f),
                        ) { Text(if (routeImport.busy) "Importing route…" else "Import route") }
                    }
                }
                routeImport.source?.let { Text("Selected route: ${routeImport.sourceName}") }
                routeImport.Recovery()
                if (routeImport.source != null && routeImport.canDiscard && (routeImport.readError != null || routeImportWrite.snapshot != null)) {
                    TextButton(onClick = routeImport::discard) { Text("Discard selected file") }
                }
            }
        }

        // Unfinished draft found on disk → offer to resume it. ABOVE the disclosure:
        // after a crash mid-live-workout the user came back to a page that said nothing about the
        // draft unless they opened "Workouts, goals & details" first.
        if (editable && !addOpen && savedDraft != null) {
            SectionCard("Workout in progress") {
                MutedText(
                    if (savedDraft.live) "You have an unfinished live workout — resume where you left off."
                    else "You have an unsaved workout log.",
                )
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                    Button(
                        onClick = {
                            resumeDraft = savedDraft; editorFresh = true
                            prefillEx = null; prefillTitle = ""; prefillActivity = savedDraft.activity
                            startedFromRoutine = null
                            liveMode = savedDraft.live; addOpen = true
                        },
                        modifier = Modifier.weight(1f),
                    ) { Text("Resume") }
                    OutlinedButton(
                        onClick = { scope.launch { WorkoutDraftStore.clear(context); draftTick++ } },
                        modifier = Modifier.weight(1f),
                    ) { Text("Discard") }
                }
            }
        }

        if(prSessions == null || goal == null) {
            repeat(3) { androidx.compose.material3.Card(Modifier.fillMaxWidth().height(110.dp)) {} }
            MutedText("Loading training history…")
        } else if(prSessions?.isFailure == true) {
            MutedText("Training history unavailable. Records and training statistics are not calculated from a partial history.")
            TextButton(onClick = { refresh++ }) { Text("Retry history") }
        } else if(!prComplete) {
            MutedText(HISTORY_TOTALS_INCOMPLETE)
            HistoryContinuation(prHistory)
        } else when(view) {
            "overview" -> {
                // The hero and the consistency card need only the session history; a failed goal
                // read used to blank BOTH and promise a retry that did not exist.
                val heroWeek = prAll.filter { it.performed_on >= startOfWeekW(todayDate.toString()) }
                val heroLoad = acwr(prAll, todayDate.toString())
                TrainingHeroCard(view, viewLabel, heroWeek, heroLoad, g)
                heroActions()
                if(goal?.isFailure == true) {
                    MutedText("Your weekly goal could not be read, so the targets below are the defaults.")
                    TextButton(onClick = { refresh++ }) { Text("Retry goal") }
                }
                TrainingCalendarCard(prAll, g, todayDate.toString())
            }
            "strength" -> {
                heroActions()
                // The richer variant (body map + bars) lives HERE, once; the disclosure copy
                // over a different window has gone.
                ReadFactSection(catalog.readFact(), "the muscles worked", onRetry = { catalogRefresh++ }) {
                    MuscleSetsCard(currentWindow, it, todayIso = todayDate.toString())
                }
                ExerciseRecordsCard(prWindow) { detailsOpen = true }
                ExerciseTrendStrip(currentWindow, todayDate, distance = false)
            }
            "cardio" -> {
                heroActions()
                // GPS recording is its own concept; logging past sessions is the action row
                // above, so this card no longer carries a second "Log past". The toggle
                // below is a disclosure, not a third action — it used to be a full-width primary
                // `Button` labelled "Start" stacked directly under the hero's own "Start workout",
                // reading as two identical Start pills where only one of them started anything.
                // `ExpandSection` is the app's one disclosure affordance.
                if (editable) {
                    ExpandSection(
                        "Record a run or ride",
                        open = gpsOpen || RouteRecorder.recording,
                        onOpenChange = { gpsOpen = it },
                    ) { GpsRecorderCard(repo, fid, memberId, nameOf) { refresh++ } }
                } else {
                    SectionCard("Record a run or ride") { MutedText("Recorded runs and rides are shown below.") }
                }
                ExerciseTrendStrip(currentWindow, todayDate, distance = true)
                // Read-safe: the failed case is handled before the empty one below.
                val hrReadings = hrRows?.getOrNull().orEmpty()
                when {
                    hrRows == null -> SectionCard("Heart-rate zones") { MutedText("Loading heart-rate readings…") }
                    hrRows?.isFailure == true -> SectionCard("Heart-rate zones") { MutedText("Heart-rate history unavailable. Zones need complete readings.") }
                    goal?.isFailure == true -> SectionCard("Heart-rate zones") { MutedText("Heart-rate settings unavailable.") }
                    hrReadings.isEmpty() -> SectionCard("Heart-rate zones") { MutedText("No heart-rate readings in the last 90 days.") }
                    else -> HrZonesCard(hrReadings, prWindow, g, memberList.find { it.id == memberId }?.birth_year, todayDate.year)
                }
                ExerciseWearableSummary(currentWindow)
            }
            "classes" -> {
                heroActions()
                // ONE "Upcoming classes" card, carrying both actions. There used to be two — a
                // read-only one here and a second inside the disclosure that alone had "Attended"
                // — showing the same bookings with different affordances. Cancel is new:
                // the web class list has had it since the event detail dialog landed.
                UpcomingClassesCard(
                    repo = repo, familyId = fid,
                    events = classEvents,
                    todayIso = todayDate.toString(),
                    editable = editable && connected,
                    writeIdentity = listOf(repo, fid, memberId),
                    onBook = { bookClassOpen = true },
                    onResolve = { frozen -> repo.api.resolveEvent(frozen.owner.familyId, frozen.owner.subjectId, frozen.requestBody(), frozen.key) },
                    onChanged = { refresh++ },
                )
                ExerciseRecentRows(currentWindow, classes = true) { day = it.performed_on; detailsOpen = true }
            }
            "sport" -> {
                heroActions()
                if(currentWindow.isEmpty()) SectionCard("By activity") { MutedText("No activities logged in the last 90 days.") }
                else SportBreakdownCard(currentWindow)
                ExerciseRecentRows(currentWindow) { day = it.performed_on; detailsOpen = true }
            }
        }
        // History + analytics behind the app's one disclosure component, with saveable state so
        // it survives a sub-tab switch, a person switch and a rotation.
        ExpandSection("Workouts, goals & details", open = detailsOpen, onOpenChange = { detailsOpen = it }) {
        Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(Space.cardPaddingV)) {
        // (3) Today's sessions behind a compact day navigator — the date field hides behind
        // the calendar icon; stepping stays one tap.
        var datePickerOpen by rememberSaveable { mutableStateOf(false) }
        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            TextButton(onClick = { day = addDaysW(day, -1) }) { Text("‹ Prev") }
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    if (day == todayDate.toString()) "Today" else fmtDate(day),
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
                IconButton(onClick = { datePickerOpen = !datePickerOpen }) {
                    Icon(Icons.Outlined.CalendarMonth, contentDescription = "Jump to a date")
                }
            }
            TextButton(enabled = day < todayDate.toString(), onClick = { day = addDaysW(day, 1) }) { Text("Next ›") }
        }
        if (datePickerOpen) {
            DateField("Jump to date", day) { picked ->
                if (picked.isNotBlank()) {
                    day = picked
                    datePickerOpen = false
                }
            }
        }
        if (day != todayDate.toString()) TextButton(onClick = { day = todayDate.toString() }) { Text("Jump to today") }

        // "Nothing logged" and every card drawn from `window` wait for the window to be read.
        val windowRead = sessions.readFact()
        val windowKnown = windowRead is ReadFact.Known
        if (!windowKnown) {
            ReadFactSection(windowRead, "this person's workouts", onRetry = { refresh++ }) {}
        } else if (daySessions.isEmpty()) {
            if (window.isEmpty() && prAll.isEmpty()) {
                // True first run — the page-level empty state.
                BlurredPreview(
                    title = "No workouts logged yet",
                    description = "Log a workout to start tracking your training — sessions, volume and progress appear like the preview behind this.",
                    sample = SampleKind.LIST,
                )
            } else {
                // Non-blocking: the feed + analytics below still render.
                MutedText(if (day == todayDate.toString()) "Nothing logged today yet." else "No workout logged this day.")
            }
        } else {
            daySessions.forEach { s ->
                SessionCard(
                    s,
                    repo,
                    fid,
                    onEdit = if (editable) ({ editor = s }) else null,
                    onDelete = if (editable && connected) ({ deleteSession = s }) else null,
                )
            }
        }

        // (4) Reverse-chron feed over the fetched window; tapping a row jumps the day
        // navigator to that date so the detail cards above render it. PR badges
        // compare against the VIEW-SCOPED all-time history (canonical, both clients).
        if (prComplete && windowKnown) RecentWorkoutsCard(window, prWindow) { picked -> day = picked }

        // (6) Analytics — rendered whenever ANY history exists in the window, never gated on
        // the navigated day (each card self-hides when it has nothing to show). The this-week
        // ring + training-load readouts live in the hero band above.
        // Each analytics card appears EXACTLY ONCE on a view. Weekly sets by muscle, Training
        // consistency, By activity and Upcoming classes used to render a second time here over a
        // different window, so opening the disclosure showed two cards whose numbers disagreed.
        // The view block above owns the strength, overview and sport copies.
        // Without the catalogue no exercise has a muscle, and both muscle cards would vanish as if
        // nothing had been trained.
        val muscles = catalog.readFact()
        if (windowKnown && showStrengthCards && muscles !is ReadFact.Known) {
            ReadFactSection(muscles, "the muscles worked", onRetry = { catalogRefresh++ }) {}
        }
        if (windowKnown && isOverview && muscles is ReadFact.Known) {
            MuscleSetsCard(window, muscles.value, todayIso = todayDate.toString())
        }

        if (isOverview || view == "cardio") {
            // PRs are all-time bests — feed the full history, not the trend window.
            if (prComplete) CardioPRCard(prWindow)
        }

        if (windowKnown && view == "classes") {
            ClassStatsCard(window)
        }

        if (view != "classes" && view != "sport") {
            // Progression + PRs are all-time — feed the full history, not the trend window.
            if (prComplete) ExerciseProgressCard(prWindow)
        }

        // Kept after a failed read: its range decides how much that read asks for.
        if (showStrengthCards || view == "cardio") {
            VolumeTrendCard(window.takeIf { windowKnown }, day, trendDays, trendRange, view) { trendRange = it }
        }

        if (windowKnown && showStrengthCards && muscles is ReadFact.Known) {
            MuscleVolumeCard(window, muscles.value, trendDays)
        }

        // (7) Manage — routines, plans, the weekly goal and copy-from-family, collapsed so the
        // feed stays first.
        if (editable && connected) {
            ExpandSection("Manage routines, plans & goal") {
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(Space.cardPaddingV)) {
                // Always enabled: when the goal read failed the dialog opens on the defaults and
                // the PUT creates the goal, rather than a button that does nothing.
                OutlinedButton(onClick = { goalsOpen = true }, modifier = Modifier.fillMaxWidth()) {
                    Text("Weekly goal")
                }
                // Both cards below hide themselves, or say "none yet", when their list is empty.
                val manageReads = if (showStrengthCards) allKnown(routines.readFact(), plans.readFact()) else allKnown(routines.readFact())
                if (manageReads !is ReadFact.Known) {
                    ReadFactSection(manageReads, "your routines and plans", onRetry = { refresh++ }) {}
                }
                if (routines?.isSuccess == true) RoutinesCard(
                    routines = viewRoutines,
                    lastSession = window.maxByOrNull { it.performed_on },
                    onStartRoutine = { r ->
                        openFreshEditor(
                            liveSession = true,
                            exs = routineToExercises(r),
                            exTitle = r.name,
                            exActivity = r.activity_type,
                            fromRoutine = r,
                        )
                    },
                    onRepeatLast = { s ->
                        openFreshEditor(
                            liveSession = true,
                            exs = sessionToExercisesW(s),
                            exTitle = s.title ?: "",
                            exActivity = s.activity_type,
                        )
                    },
                    onEditRoutine = { routineEdit = it },
                    onDeleteRoutine = { deleteRoutine = it },
                    writeIdentity = listOf(repo, fid, memberId),
                    onToggleShare = { r, v ->
                        repo.api.updateRoutine(fid, r.id, com.dossiermd.data.RoutineUpdate(shared = v))
                        refresh++
                    },
                )

                // Multi-day programs are a strength concept — Overview + Strength only.
                if (showStrengthCards && manageReads is ReadFact.Known) {
                    PlansCard(
                        plans = plans.readFact().orThrow(),
                        routines = allRoutines,
                        lastSession = window.maxByOrNull { it.performed_on },
                        onStartDay = { r ->
                            openFreshEditor(
                                liveSession = true,
                                exs = routineToExercises(r),
                                exTitle = r.name,
                                exActivity = r.activity_type,
                                fromRoutine = r,
                            )
                        },
                        onCreate = { createPlanOpen = true },
                        onDeletePlan = { deletePlan = it },
                    )
                }

                // Self-hides unless an accepted connection exists.
                CopyFromFamilyCard(
                    repo = repo,
                    fid = fid,
                    // Read-safe: an optional shortcut that hides itself.
                    connections = connections?.getOrNull().orEmpty(),
                    refreshKey = refresh,
                    locked = copyWrite.editsLocked,
                    busy = copyWrite.busy,
                    onCopy = { connId, routineId ->
                        // One keyed attempt per copy: a lost answer keeps every Copy locked with
                        // Retry of this copy's key; the server replays the destination routine.
                        copyWrite.runKeyed(repo, fid, memberId, "connections/copy-routine",
                            com.dossiermd.data.RoutineCopy(routineId),
                            write = { frozen -> repo.api.copyRoutine(connId, frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                            onSuccess = { refresh++ })
                    },
                )
                FormActionMessage(copyWrite.error, onRetry = copyWrite.retryAction,
                    failureRevision = copyWrite.failureRevision, onStartNewAfterReview = copyWrite.startNewAction)
            }
            }
        }
        } // retained workout details
        } // ExpandSection("Workouts, goals & details")
    }

    if (goalsOpen) {
        val write = rememberFormWrite(Triple(repo, fid, memberId))
        WorkoutGoalDialog(
            goal = g ?: WorkoutGoalOut(memberId),
            saving = write.busy,
            error = write.error?.let { if (it == VIEW_ONLY_MESSAGE) it else "Could not save your goal. Your changes are still here. Try again." },
            onDismiss = { if (!write.busy) goalsOpen = false },
            onSave = { update ->
                if (!OfflineState.offline) write.run("Could not save your goal. Try again.",
                    write = { repo.api.setWorkoutGoal(fid, memberId, update) },
                    onSuccess = { goalsOpen = false; refresh++ })
            },
        )
    }

    run {
        ClassBookingDialog(
            open = bookClassOpen,
            repo = repo, fid = fid, memberId = memberId,
            members = memberList.filter { it.linked_unit_name == null },
            onDismiss = { bookClassOpen = false },
            onSaved = { bookClassOpen = false; refresh++ },
            onPartialChange = { refresh++ },
        )
    }

    // Weekly-ring before→after in the finish summary. Computed over the
    // VIEW-SCOPED ALL-TIME set — the windowed fetch ends at the navigated `day`, so it can
    // exclude the current week entirely after stepping the day picker into the past.
    val weekMinutesBefore = prWindow.filter { it.performed_on >= startOfWeekW(todayDate.toString()) }.sumOf { sessionMinutes(it) }
    val weekMinutesTarget = g?.weekly_active_minutes_target ?: 150

    if (addOpen) {
        // What the editor mounts from is resolved ONCE per open and then LATCHED:
        //  • an explicit fresh start (`editorFresh`) mounts blank / from the tapped prefill
        //    — a stale on-disk draft must never hijack it (openFreshEditor also clears the
        //    disk; the Resume banner is the only path that resumes a draft, via resumeDraft);
        //  • a recreation (rotation / process death: addOpen restored while editorFresh was
        //    already consumed) waits for the disk read, then rehydrates from the draft.
        // Without the latch, `editorFresh` flipping false after the first frame used to swap
        // the mounted editor's member/day/live over to whatever draft the disk read returned.
        val mount = remember { mutableStateOf<WorkoutEditorMount?>(null) }
        if (mount.value == null && (editorFresh || savedDraftState != null)) {
            mount.value = WorkoutEditorMount(if (editorFresh) resumeDraft else savedDraft)
        }
        mount.value?.let { m ->
            val initial = m.draft
            WorkoutEditorDialog(
                repo = repo,
                familyId = fid,
                memberId = initial?.memberId ?: memberId,
                day = initial?.day ?: day,
                existing = null,
                priorSessions = window,
                prefill = prefillEx,
                prefillTitle = prefillTitle,
                prefillActivity = prefillActivity,
                live = initial?.live ?: liveMode,
                initialDraft = initial,
                startedFromRoutine = startedFromRoutine,
                weekMinutesBefore = weekMinutesBefore,
                weekMinutesTarget = weekMinutesTarget,
                onDismiss = { addOpen = false; resumeDraft = null; draftTick++ },
                onSaved = { addOpen = false; resumeDraft = null; draftTick++; if (!OfflineState.offline) refresh++ },
                onRoutineSaved = { refresh++ },
            )
            // Consumed: a recreation from here on restores from the persisted draft.
            LaunchedEffect(Unit) { editorFresh = false }
        }
    }

    editor?.let { s ->
        WorkoutEditorDialog(
            repo = repo,
            familyId = fid,
            memberId = memberId,
            day = s.performed_on,
            existing = s,
            priorSessions = window.filter { it.id != s.id },
            weekMinutesBefore = weekMinutesBefore,
            weekMinutesTarget = weekMinutesTarget,
            onDismiss = { editor = null },
            onSaved = { editor = null; refresh++ },
            onRoutineSaved = { refresh++ },
        )
    }

    // Routine-edit mode: the same editor, prefilled from the routine; its primary
    // action replaces the routine's contents instead of logging a session.
    routineEdit?.let { r ->
        WorkoutEditorDialog(
            repo = repo,
            familyId = fid,
            memberId = memberId,
            day = day,
            existing = null,
            priorSessions = window,
            prefill = routineToExercises(r),
            prefillTitle = r.name,
            prefillActivity = r.activity_type,
            routineEdit = r,
            onDismiss = { routineEdit = null },
            onSaved = { routineEdit = null; refresh++ },
            onRoutineSaved = { refresh++ },
        )
    }

    deleteSession?.let { sessionToDelete ->
        ExerciseDeleteDialog(
            identity = listOf(repo, fid, memberId, "workout", sessionToDelete.id),
            kind = "workout",
            description = "Delete \"${sessionToDelete.title ?: activityLabelW(sessionToDelete.activity_type)}\"?",
            delete = { repo.api.deleteWorkout(fid, sessionToDelete.id) },
            onDismiss = { deleteSession = null },
            onDeleted = { deleteSession = null; refresh++ },
        )
    }
    deleteRoutine?.let { routine ->
        ExerciseDeleteDialog(
            identity = listOf(repo, fid, memberId, "routine", routine.id),
            kind = "routine", description = "Delete the routine \"${routine.name}\"? Logged workouts stay.",
            delete = { repo.api.deleteRoutine(fid, routine.id) },
            onDismiss = { deleteRoutine = null },
            onDeleted = { deleteRoutine = null; refresh++ },
        )
    }
    deletePlan?.let { plan ->
        ExerciseDeleteDialog(
            identity = listOf(repo, fid, memberId, "plan", plan.id),
            kind = "plan", description = "Delete the plan \"${plan.name}\"? Routines and logged workouts stay.",
            delete = { repo.api.deleteWorkoutPlan(fid, plan.id) },
            onDismiss = { deletePlan = null },
            onDeleted = { deletePlan = null; refresh++ },
        )
    }

    if (createPlanOpen) {
        CreatePlanDialog(
            routines = allRoutines,
            write = planWrite,
            onDismiss = { if (!planWrite.busy) createPlanOpen = false },
            onCreate = { body ->
                planWrite.runKeyed(repo, fid, memberId, "workout-plans", body,
                    write = { frozen -> repo.api.createWorkoutPlan(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                    onSuccess = { createPlanOpen = false; refresh++ })
            },
        )
    }

}

/** The latched per-open decision of what the workout editor mounts from (null = blank). */
private class WorkoutEditorMount(val draft: WorkoutDraftData?)

@Composable
private fun RoutinesCard(
    routines: List<RoutineOut>,
    lastSession: WorkoutSessionOut?,
    onStartRoutine: (RoutineOut) -> Unit,
    onRepeatLast: (WorkoutSessionOut) -> Unit,
    onEditRoutine: (RoutineOut) -> Unit,
    onDeleteRoutine: (RoutineOut) -> Unit,
    writeIdentity: Any,
    onToggleShare: suspend (RoutineOut, Boolean) -> Unit,
) {
    if (routines.isEmpty() && lastSession == null) return
    SectionCard("Routines") {
        lastSession?.let { s ->
            OutlinedButton(onClick = { onRepeatLast(s) }, modifier = Modifier.fillMaxWidth()) {
                Text("Repeat last workout")
            }
        }
        if (routines.isEmpty()) {
            MutedText("No saved routines yet — log a workout and tap “Save as routine”.")
        } else {
            routines.forEach { r ->
                val sharing = rememberFormWrite(listOf(writeIdentity, r.id))
                Row(
                    Modifier.fillMaxWidth().padding(vertical = Space.titleToIntro),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap),
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(r.name, style = MaterialTheme.typography.bodyLarge)
                        MutedText("${activityLabelW(r.activity_type)} · ${r.exercises.size} exercise" + if (r.exercises.size == 1) "" else "s")
                    }
                    TextButton(onClick = { onStartRoutine(r) }) { Text("Start") }
                    TextButton(onClick = { onEditRoutine(r) }) { Text("Edit") }
                    TextButton(onClick = { onDeleteRoutine(r) }) { Text("Delete") }
                }
                // Opt-in: let connected family copy this routine.
                Row(
                    Modifier.fillMaxWidth().padding(bottom = Space.titleToIntro),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap),
                ) {
                    Switch(checked = r.shared, enabled = !sharing.busy, onCheckedChange = { selected ->
                        sharing.run("Could not change routine sharing. Try again.",
                            write = { onToggleShare(r, selected) }, onSuccess = {})
                    })
                    MutedText("Share with connected family")
                }
                if (sharing.busy) MutedText("Updating sharing…")
                sharing.error?.let { WriteError(if (it == VIEW_ONLY_MESSAGE) it else "Could not change routine sharing. Try again.") }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
    }
}

/** "Copy from family": each accepted connection's shared routines, with a Copy button.
 *  Mirrors the web CopyFromFamilyCard. */
@Composable
private fun CopyFromFamilyCard(
    repo: DossierMDRepository,
    fid: String,
    connections: List<ConnectionOut>,
    refreshKey: Int,
    /** The host's copy attempt is in flight or unresolved: Retry (its presenter) is the action. */
    locked: Boolean,
    /** The frozen copy is on the wire: the button says so in text, so a screen reader announces it. */
    busy: Boolean,
    onCopy: (connectionId: String, routineId: String) -> Unit,
) {
    val accepted = connections.filter { it.status == "accepted" }
    if (accepted.isEmpty()) return
    SectionCard("Copy from family") {
        accepted.forEach { c ->
            val shared by load(Triple(fid, c.id, refreshKey)) { repo.api.sharedRoutines(c.id, fid) }
            // Read-safe: an optional shortcut that hides itself.
            val routines = shared?.getOrNull().orEmpty()
            if (routines.isNotEmpty()) {
                MutedText(c.other_family_name)
                routines.forEach { r ->
                    Row(
                        Modifier.fillMaxWidth().padding(vertical = Space.titleToIntro),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap),
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(r.name, style = MaterialTheme.typography.bodyMedium)
                            MutedText("${activityLabelW(r.activity_type)} · ${r.exercises.size} exercise" + if (r.exercises.size == 1) "" else "s")
                        }
                        TextButton(enabled = !locked, onClick = { onCopy(c.id, r.id) }) { Text(if (busy) "Copying…" else "Copy") }
                    }
                }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
    }
}

/** Multi-day training plans (Push/Pull/Legs…). Mirrors the web PlansCard: list plans with an
 *  "Up next" highlight, start a day (pre-fills the editor from its routine), create + delete. */
@Composable
private fun PlansCard(
    plans: List<WorkoutPlanOut>,
    routines: List<RoutineOut>,
    lastSession: WorkoutSessionOut?,
    onStartDay: (RoutineOut) -> Unit,
    onCreate: () -> Unit,
    onDeletePlan: (WorkoutPlanOut) -> Unit,
) {
    if (plans.isEmpty() && routines.isEmpty()) return
    fun routineById(id: String?): RoutineOut? = id?.let { rid -> routines.firstOrNull { it.id == rid } }
    // "Up next" = the day after the one whose routine matches the most recent session title.
    fun nextIndex(plan: WorkoutPlanOut): Int {
        val lastTitle = lastSession?.title
        if (lastTitle.isNullOrBlank() || plan.days.isEmpty()) return 0
        val i = plan.days.indexOfFirst { routineById(it.routine_id)?.name == lastTitle }
        return if (i >= 0) (i + 1) % plan.days.size else 0
    }

    SectionCard("Training plans") {
        OutlinedButton(
            onClick = onCreate,
            enabled = routines.isNotEmpty(),
            modifier = Modifier.fillMaxWidth(),
        ) { Text("New plan") }
        if (plans.isEmpty()) {
            MutedText("No plans yet — build a multi-day program (Push/Pull/Legs) from your routines.")
        } else {
            plans.forEach { plan ->
                val upNext = nextIndex(plan)
                Spacer(Modifier.height(Space.rowCardGap))
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween, verticalAlignment = Alignment.CenterVertically) {
                    Text(plan.name, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.SemiBold)
                    TextButton(onClick = { onDeletePlan(plan) }) { Text("Delete") }
                }
                plan.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
                plan.days.forEachIndexed { i, d ->
                    val r = routineById(d.routine_id)
                    Row(
                        Modifier.fillMaxWidth().padding(vertical = Space.titleToIntro),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap),
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(
                                d.label + if (i == upNext) "  · Up next" else "",
                                style = MaterialTheme.typography.bodyMedium,
                                fontWeight = if (i == upNext) FontWeight.SemiBold else FontWeight.Normal,
                            )
                            MutedText(r?.name ?: "Rest / no routine")
                        }
                        if (r != null) TextButton(onClick = { onStartDay(r) }) { Text("Start") }
                    }
                }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
    }
}

@Composable
private fun CreatePlanDialog(
    routines: List<RoutineOut>,
    onDismiss: () -> Unit,
    onCreate: (WorkoutPlanCreate) -> Unit,
    /** The host's canonical keyed attempt; a reopened dialog reseeds from it. */
    write: FormWriteState,
) {
    val retained = write.snapshot?.decoded<WorkoutPlanCreate>()
    val saving = write.editsLocked
    var name by remember { mutableStateOf(retained?.name ?: "") }
    var notes by remember { mutableStateOf(retained?.notes ?: "") }
    var days by remember { mutableStateOf(retained?.days ?: listOf(WorkoutPlanDayDto(label = "Day 1", routine_id = null))) }

    val close = leaveGuard(write, busy = write.busy, onDismiss = onDismiss)
    FormSheet(
        page = true, write = write,
        onDismissRequest = close,
        confirmButton = {
            Button(
                enabled = !saving && name.isNotBlank() && days.any { it.label.isNotBlank() },
                onClick = {
                    val cleaned = days.filter { it.label.isNotBlank() }
                    if (name.isNotBlank() && cleaned.isNotEmpty()) {
                        onCreate(WorkoutPlanCreate(name = name.trim(), notes = notes.ifBlank { null }, days = cleaned))
                    }
                },
            ) { Text(if (write.busy) "Creating…" else "Create") }
        },
        dismissButton = { TextButton(enabled = !write.busy, onClick = close) { Text("Cancel") } },
        title = { Text("New training plan") },
        text = {
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                FormActionMessage(write.error, onRetry = write.retryAction, failureRevision = write.failureRevision,
                    onStartNewAfterReview = write.startNewAction)
                OutlinedTextField(
                    enabled = !saving,
                    value = name,
                    onValueChange = { name = it },
                    label = { Text("Plan name (e.g. PPL)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedTextField(
                    enabled = !saving,
                    value = notes,
                    onValueChange = { notes = it },
                    label = { Text("Notes (optional)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                val changed = com.dossiermd.ui.design.LocalFormChanged.current
                days.forEachIndexed { i, d ->
                    Column {
                        OutlinedTextField(
                            enabled = !saving,
                            value = d.label,
                            onValueChange = { v -> days = days.mapIndexed { j, x -> if (j == i) x.copy(label = v) else x } },
                            label = { Text("Day ${i + 1} label") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        Spacer(Modifier.height(Space.titleToIntro))
                        ChipRow(
                            options = listOf("" to "Rest") + routines.map { it.id to it.name },
                            selected = d.routine_id ?: "",
                            onSelect = { rid -> if (!saving) days = days.mapIndexed { j, x -> if (j == i) x.copy(routine_id = rid.ifBlank { null }) else x } },
                        enabled = !saving,)
                    }
                }
                TextButton(enabled = !saving, onClick = { changed(); days = days + WorkoutPlanDayDto(label = "Day ${days.size + 1}", routine_id = null) }) {
                    Text("Add day")
                }
            }
        },
    )
}

private fun routineToExercises(r: RoutineOut): List<WorkoutExerciseDto> =
    r.exercises.map { ex ->
        WorkoutExerciseDto(
            catalog_item_id = ex.catalog_item_id,
            name = ex.name,
            measurement_type = ex.measurement_type,
            superset_group = ex.superset_group,
            rest_seconds = ex.rest_seconds,
            sets = ex.sets.map {
                WorkoutSetDto(
                    set_type = it.set_type,
                    completed = false,
                    weight = it.weight,
                    reps = it.reps,
                    distance_m = it.distance_m,
                    duration_seconds = it.duration_seconds,
                )
            },
        )
    }

private fun sessionToExercisesW(s: WorkoutSessionOut): List<WorkoutExerciseDto> =
    s.exercises.map { ex -> ex.copy(sets = ex.sets.map { it.copy(id = null, completed = false) }) }

/**
 * "From your wearables" — read-only context in the exercise hub, sourced from measurements a
 * watch / health app synced (source device|health_app), NOT manually logged. Twin of the web
 * ExercisePage WearablesCard. Renders nothing for a member with no wearable ever connected.
 * The parent fetches the measurement rows once and shares them with HrZonesCard.
 */
@Composable
internal fun WearablesCard(rows: List<MeasurementOut>) {
    val day = today()
    val weekWindow = measurementFetchBounds(TimeRangeSel("custom", startOfWeekW(day), day))
    // Only readings that genuinely came off a device / health app — that's what "wearable" means.
    val synced = rows.filter { it.source == "device" || it.source == "health_app" }
    if (synced.isEmpty()) return
    val week = synced.filter { measurementContains(it.measured_at, weekWindow) }
    val totals = wearableMeasurementTotals(week, java.time.ZoneId.of(weekWindow.tz))
    val steps = totals.steps
    val calories = totals.calories
    val avgHr = totals.averageHr?.let { Math.round(it).toInt() }

    val tiles = buildList {
        if (steps != null) add("Steps" to steps.toInt().toString())
        if (calories != null) add("Active kcal" to calories.toInt().toString())
        if (avgHr != null) add("Avg heart rate" to "$avgHr bpm")
    }
    val lastSync = synced.maxOf { it.measured_at }

    SectionCard("From your wearables") {
        if (tiles.isNotEmpty()) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                tiles.forEach { (label, value) ->
                    Column(
                        Modifier
                            .weight(1f)
                            .border(1.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(8.dp))
                            .padding(vertical = Space.cardGap),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(Space.titleToSubtitle),
                    ) {
                        Text(value, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                        MutedText(label)
                    }
                }
            }
        } else {
            MutedText("No synced activity yet this week.")
        }
        if (totals.excluded > 0) MutedText("${totals.excluded} excluded from calculations — Unit needs review.")
        if (steps == null && week.any { it.metric_type == "steps" }) MutedText("Steps unavailable")
        MutedText("Custom calories are subtotalled in kcal; other units remain separate.")
        MutedText("Synced from your connected devices · last sync ${fmtDate(lastSync)}")
    }
}

/** Live GPS run/ride recorder (framework LocationManager, no Play Services). Records a track
 *  on-device via a foreground service and saves it as a cardio workout with the route. Needs
 *  on-device QA (permissions/background/battery/accuracy). Web is import+viewer only. */
@Composable
private fun GpsRecorderCard(
    repo: DossierMDRepository,
    fid: String,
    memberId: String,
    nameOf: (String) -> String?,
    onSaved: () -> Unit,
) {
    val context = androidx.compose.ui.platform.LocalContext.current
    val scope = rememberCoroutineScope()
    var activity by rememberSaveable { mutableStateOf("running") }
    var saving by remember { mutableStateOf(false) }
    var saveError by remember { mutableStateOf<String?>(null) }
    // The finished track's save is one canonical keyed attempt (key derived from
    // the recording, so it survives process death); Retry resends the same bytes and key.
    val saveWrite = rememberCreateFormWrite(repo, fid, "gps-track/$memberId")
    val connected = !OfflineState.offline
    // An unsaved track lives ON DISK (PendingTrackStore): written while recording and on Finish
    // BEFORE the upload attempt and cleared only on a 2xx or an explicit discard — a failed
    // save NEVER discards a recording, and the Retry offer survives rotation AND
    // process death (a plain compose state used to lose the track on recreation).
    var stashTick by remember { mutableStateOf(0) }
    val stashState by load(stashTick) { PendingTrackStore.load(context) }
    // A re-read keeps showing the previous answer ("nothing kept"), so the track just finished is
    // held here: otherwise the card would offer a new recording until the read lands.
    var justFinished by remember { mutableStateOf<PendingTrackData?>(null) }
    val pending = justFinished ?: stashState?.getOrNull()
    fun saveTrack(t: PendingTrackData) {
        // Never under another person: the one on screen may have changed since recording began.
        if (t.memberId != memberId) return
        if (OfflineState.offline || saving || saveWrite.busy) return
        if (saveWrite.snapshot != null) { saveWrite.retry(); return }
        saveError = null
        val body = WorkoutSessionCreate(
            member_id = memberId,
            // The day it was recorded: a kept track may be saved days later.
            performed_on = todayAt(t.startMs, DateFormatPrefs.context),
            activity_type = t.activity,
            status = "completed",
            started_at = java.time.Instant.ofEpochMilli(t.startMs).toString(),
            ended_at = t.endedAt,
            route = t.points.takeIf { it.isNotEmpty() },
        )
        // Through the repository wrapper with a STABLE key derived from the recording itself, so
        // a Retry after a lost response cannot create a second workout out of the same track.
        // The key survives process death because the recording it is derived from does
        // (PendingTrackStore). The body is encoded once, here.
        val frozen = WriteSnapshot(WriteOwner(repo.tokens.formEpoch.value, repo.offlineScope()?.first.orEmpty(),
            fid, memberId, "workout-sessions"), AppGson.toJson(body), gpsIdempotencyKey(t),
            com.dossiermd.data.offline.RetryClock.SYSTEM.wallMs())
        saveWrite.runKeyed(frozen, write = { sending ->
            repo.logWorkout(sending.owner.familyId, sending.bodyJson, idempotencyKey = sending.key)
        }, onSuccess = {
            scope.launch {
                PendingTrackStore.clear(context)
                justFinished = null
                stashTick++
                RouteRecorder.discard()
                onSaved()
            }
        })
    }
    val recording = RouteRecorder.recording
    val paused = RouteRecorder.paused
    var nowMs by remember { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(recording, paused) {
        while (recording) {
            nowMs = System.currentTimeMillis()
            kotlinx.coroutines.delay(1000)
        }
    }
    val permLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted && !OfflineState.offline) {
            RouteRecorder.begin(memberId, activity)
            GpsRecorderService.start(context)
        }
    }
    fun startRecording() {
        if (OfflineState.offline) return
        val granted = androidx.core.content.ContextCompat.checkSelfPermission(
            context,
            android.Manifest.permission.ACCESS_FINE_LOCATION,
        ) == android.content.pm.PackageManager.PERMISSION_GRANTED
        if (granted) {
            RouteRecorder.begin(memberId, activity)
            GpsRecorderService.start(context)
        } else {
            permLauncher.launch(android.Manifest.permission.ACCESS_FINE_LOCATION)
        }
    }
    // Title lives on the caller's ExpandSection header now — this card is its content.
    SectionCard {
        if (!connected) MutedText("Connect to start a recording or save a finished track. Local recording controls stay available.")
        saveError?.let { FormActionMessage(it) }
        FormActionMessage(saveWrite.error, onRetry = saveWrite.replayAction,
            failureRevision = saveWrite.failureRevision, onStartNewAfterReview = saveWrite.startNewAction)
        val unsaved = pending
        if (pending == null && stashState?.isFailure == true && !recording) {
            MutedText("A route is kept on this phone, but it can't be opened right now.")
            Row(horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                Button(onClick = { stashTick++ }, modifier = Modifier.weight(1f)) { Text("Try again") }
                OutlinedButton(
                    enabled = !saveWrite.busy,
                    onClick = {
                        saveWrite.clear()
                        scope.launch {
                            runCatching { PendingTrackStore.clear(context) }
                                .onFailure { saveError = "Could not delete the route from this phone. Try again." }
                                .onSuccess { saveError = null }
                            justFinished = null
                            stashTick++
                        }
                    },
                    modifier = Modifier.weight(1f),
                ) { Text("Discard track") }
            }
        } else if (unsaved != null && !recording) {
            // Finish failed (or is in flight), or the app closed mid-recording: the track is safe
            // on-device — save or discard.
            if (unsaved.interrupted) {
                MutedText("The app closed while recording. Your route was kept up to ${fmtDateTime(unsaved.endedAt)}.")
            }
            Text(
                "${formatDistanceW(routeDistanceM(unsaved.points))} · ${unsaved.points.size} pts recorded",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            val ownTrack = unsaved.memberId == memberId
            if (!ownTrack) {
                val name = nameOf(unsaved.memberId) ?: "someone else"
                MutedText("This route was recorded for $name. Switch to that person to save it.")
            }
            Row(horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                Button(
                    enabled = ownTrack && !saving && !saveWrite.editsLocked && connected,
                    onClick = { saveTrack(unsaved) },
                    modifier = Modifier.weight(1f),
                ) { Text(if (saving || saveWrite.busy) "Saving…" else if (unsaved.interrupted) "Save track" else "Retry save") }
                OutlinedButton(
                    enabled = !saving && !saveWrite.busy,
                    onClick = {
                        saveWrite.clear()
                        scope.launch {
                            PendingTrackStore.clear(context)
                            justFinished = null
                            stashTick++
                            RouteRecorder.discard()
                        }
                    },
                    modifier = Modifier.weight(1f),
                ) { Text("Discard track") }
            }
        } else if (!recording) {
            ChipRow(
                listOf("running" to "Run", "cycling" to "Ride", "walking" to "Walk"),
                activity,
            ) { activity = it }
            // Not before the kept-track read lands: a new recording would replace that track.
            Button(enabled = connected && stashState != null, onClick = { startRecording() }, modifier = Modifier.fillMaxWidth()) {
                Text("Start recording")
            }
            MutedText(
                "Tracks your route on-device with a foreground notification; save it as a " +
                    "workout when you finish. Only the finished route is uploaded (encrypted).",
            )
        } else {
            val dist = routeDistanceM(RouteRecorder.points.toList())
            val elapsed = ((nowMs - RouteRecorder.startedAtMs) / 1000).coerceAtLeast(0L)
            Text(
                "${formatElapsed(elapsed)} · ${formatDistanceW(dist)} · " +
                    "${RouteRecorder.points.size} pts" + if (paused) " · paused" else "",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                OutlinedButton(
                    onClick = { RouteRecorder.pauseTo(!paused) },
                    modifier = Modifier.weight(1f),
                ) { Text(if (paused) "Resume" else "Pause") }
                Button(
                    enabled = !saving,
                    modifier = Modifier.weight(1f),
                    onClick = {
                        // Capture + PERSIST before stopping/uploading; the stash is only
                        // cleared on a 2xx (or an explicit discard).
                        val t = PendingTrackData(
                            points = RouteRecorder.points.toList(),
                            startMs = RouteRecorder.startedAtMs,
                            endedAt = java.time.Instant.now().toString(),
                            activity = RouteRecorder.activity,
                            memberId = RouteRecorder.memberId,
                        )
                        if (saving) return@Button
                        saving = true
                        RouteRecorder.closing = true
                        saveError = null
                        scope.launch {
                            try {
                                PendingTrackStore.save(context, t)
                                GpsRecorderService.stop(context)
                                RouteRecorder.finish()
                                justFinished = t
                                stashTick++
                                saving = false
                                if (!OfflineState.offline) saveTrack(t)
                            } catch (e: Exception) {
                                RouteRecorder.closing = false
                                if (e is kotlinx.coroutines.CancellationException) throw e
                                saving = false
                                saveError = "Could not keep your track on this device. Keep the recorder open and retry."
                            }
                        }
                    },
                ) { Text(if (saving) "Saving…" else if (connected) "Finish & save" else "Finish & keep on device") }
            }
            TextButton(enabled = !saving, onClick = {
                saving = true
                RouteRecorder.closing = true
                GpsRecorderService.stop(context)
                scope.launch {
                    // The copy on disk goes first, so it is never offered back.
                    withContext(kotlinx.coroutines.NonCancellable) {
                        runCatching { PendingTrackStore.clear(context) }
                        justFinished = null
                        stashTick++
                        RouteRecorder.discard()
                        saving = false
                    }
                }
            }) { Text("Discard recording") }
        }
    }
}

/** A recording's own identity: same track → same key, on this attempt and every retry. */
/** A routine replacement whose copy is stored but whose original DossierMD refused to delete.
 *  TWIN: iOS Screens/WorkoutEditor.swift `routineCleanupRefused` / web AddWorkoutDialog. */
internal const val ROUTINE_CLEANUP_REFUSED = "The new copy was saved, but the original routine could not be removed."

private fun gpsIdempotencyKey(t: PendingTrackData): String =
    java.util.UUID.nameUUIDFromBytes("gps:${t.startMs}:${t.endedAt}:${t.activity}:${t.points.size}".toByteArray()).toString()

private fun formatElapsed(sec: Long): String {
    val h = sec / 3600
    val m = (sec % 3600) / 60
    val s = sec % 60
    return if (h > 0) "%d:%02d:%02d".format(h, m, s) else "%d:%02d".format(m, s)
}

/** Heart-rate training zones — where the person's heart_rate readings sit across the five
 *  Karvonen zones. HR-zone honesty: only readings whose timestamp falls inside a
 *  logged session window (started_at..ended_at) count as TRAINING zones; with none, the card
 *  stays but retitles "All-day heart rate" with a hint. TWIN: web ExercisePage.tsx HrZonesCard. */
@Composable
private fun HrZonesCard(
    rows: List<MeasurementOut>,
    sessions: List<WorkoutSessionOut>,
    goal: WorkoutGoalOut?,
    birthYear: Int?,
    currentYear: Int = java.time.LocalDate.now(displayZone()).year,
) {
    val hrRows = checkedHeartRateRows(rows)
    if (hrRows.isEmpty()) return
    // Session windows (a route's moving window is bracketed by started/ended too).
    val windows = remember(sessions) {
        sessions.mapNotNull { s ->
            val a = s.started_at?.let { measuredMillis(it) } ?: return@mapNotNull null
            val b = s.ended_at?.let { measuredMillis(it) } ?: return@mapNotNull null
            if (a in 1 until b) a to b else null
        }
    }
    val inSession = remember(hrRows, windows) {
        hrRows.filter { m ->
            val t = measuredMillis(m.measured_at)
            windows.any { t in it.first..it.second }
        }
    }
    val training = inSession.isNotEmpty()
    val hr = (if (training) inSession else hrRows).map { it.value }
    val maxHr = resolveMaxHr(goal?.max_hr_override, birthYear, currentYear)
    SectionCard(if (training) "Heart-rate zones" else "All-day heart rate") {
        MutedText("Share of recorded readings · last 90 days")
        if (!training) {
            MutedText("Use live sessions (or a watch workout import) to see training zones.")
        }
        if (maxHr == null) {
            MutedText(
                "Set your max heart rate (or a birth year) to see training zones — open Workout details and Weekly goal to add it.",
            )
            return@SectionCard
        }
        val bounds = hrZoneBounds(maxHr, goal?.resting_hr)
        val dist = zoneDistribution(hr, bounds)
        val total = dist.sum().coerceAtLeast(1)
        val zoneTones = listOf(Tone.STEEL, Tone.SAGE, Tone.TEAL, Tone.OCHRE, Tone.CLAY)
        // Round-to-nearest (not integer truncation) to match the web twin's Math.round.
        fun zonePct(i: Int): Int = Math.round(dist[i] * 100f / total)
        val summary = bounds.mapIndexed { i, b ->
            "Zone ${b.zone} ${b.name} ${b.low}-${b.high} bpm ${zonePct(i)}%"
        }.joinToString("; ")
        Column(
            verticalArrangement = Arrangement.spacedBy(Space.barSides),
            modifier = Modifier.semantics { contentDescription = "Heart-rate zone distribution. $summary" },
        ) {
            bounds.forEachIndexed { i, b ->
                val pct = zonePct(i)
                val enlarged = androidx.compose.ui.platform.LocalDensity.current.fontScale >= 1.6f
                Column(verticalArrangement = Arrangement.spacedBy(Space.titleToIntro)) {
                    if(enlarged) {
                        Text("Z${b.zone} · ${b.name}", style = MaterialTheme.typography.bodyMedium)
                        MutedText("${b.low}–${b.high} bpm · $pct%")
                    }
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                        if(!enlarged) Text("Z${b.zone}", style = MaterialTheme.typography.bodyMedium, modifier = Modifier.width(28.dp))
                        Box(Modifier.weight(1f).height(14.dp).clip(RoundedCornerShape(7.dp))
                            .background(MaterialTheme.colorScheme.surfaceVariant)) {
                            Box(Modifier.fillMaxWidth(pct / 100f).fillMaxHeight().background(toneColor(zoneTones[i])))
                        }
                        if(!enlarged) Text("$pct%", style = MaterialTheme.typography.bodySmall, modifier = Modifier.width(40.dp), textAlign = TextAlign.End)
                    }
                }
            }
        }
        MutedText(
            "Across $total ${if (training) "in-workout " else ""}heart-rate readings · max HR $maxHr bpm" +
                if (goal?.resting_hr != null) " · resting ${goal.resting_hr} bpm (Karvonen)" else "",
        )
    }
}

/**
 * Fixed "ink band" palette for the training hero + load gauge — both stay dark by design on
 * either theme, like the web hero, so they can't simply read `MaterialTheme.colorScheme`.
 * `sage`/`ochre`/`clay` are exactly the theme's own dark-mode tones (`Brand.dSage`/`dOchre`/
 * `dClay`); `ink`/`cream`/`tealBright` have no existing token — a fixed-dark card's tone
 * doesn't track the light/dark switch — so they're declared ONCE here instead of being
 * retyped as raw `Color.hsl(...)` literals in both `TrainingHeroCard` and `LoadGauge`, which
 * used to risk silently diverging from each other and from `Theme.kt`.
 */
private object ExerciseHeroInk {
    val ink = Color.hsl(38f, 0.22f, 0.11f)
    val cream = Color.hsl(40f, 0.34f, 0.95f)
    val tealBright = Color.hsl(168f, 0.62f, 0.61f)
    val sage = com.dossiermd.ui.theme.Brand.dSage
    val ochre = com.dossiermd.ui.theme.Brand.dOchre
    val clay = com.dossiermd.ui.theme.Brand.dClay
}

/**
 * Ink "instrument" training hero — twin of web `components/exercise/TrainingHero.tsx`: a deep
 * warm-ink band leading every Exercise view with the weekly-minutes ring, a serif conclusion
 * headline (`exerciseHeroHeadline`), the acute:chronic [LoadGauge] and a hairline stat index.
 * Absorbs the old this-week ring + training-load cards (one concept, one component).
 */
@Composable
private fun TrainingHeroCard(
    view: String,
    viewLabel: String,
    week: List<WorkoutSessionOut>,
    load: AcwrK?,
    goal: WorkoutGoalOut?,
    weeksStreak: Int = 0,
) {
    // Fixed ink palette on BOTH themes — the band is dark by design, like the web hero.
    val ink = ExerciseHeroInk.ink
    val cream = ExerciseHeroInk.cream
    val creamSoft = Color.White.copy(alpha = 0.55f)
    val sage = ExerciseHeroInk.sage
    val tealBright = ExerciseHeroInk.tealBright

    val minutes = week.sumOf { sessionMinutes(it) }
    val volume = week.sumOf { sessionVolume(it) }
    val sets = week.sumOf { countedSets(it) }
    val distanceM = week.sumOf { sessionDistanceM(it) }
    val minTarget = goal?.weekly_active_minutes_target ?: 150
    val sessTarget = goal?.weekly_sessions_target ?: 3

    // Twin of web `heroStats` — Workouts/Classes count + the view's own figures (the design's
    // Overview hero carries Volume + Distance + weeks-on-target Streak).
    val stats = listOf("Sessions" to "${week.size} of $sessTarget",
        "Working sets" to "$sets", "Longest" to formatDurationW(week.maxOfOrNull { sessionDurationSeconds(it) } ?: 0.0))
    val eyebrow = (if (view == "overview") "This week" else "$viewLabel · this week").uppercase()

    Column(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(20.dp))
            .background(ink)
            .padding(Space.gutter)
            .semantics { contentDescription = "This week's training summary" },
        verticalArrangement = Arrangement.spacedBy(Space.cardPaddingVFigure),
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(22.dp)) {
            MinutesRing(
                minutes = minutes,
                target = minTarget,
                track = Color.White.copy(alpha = 0.10f),
                ring = tealBright,
                valueColor = Color.White,
                subColor = creamSoft,
            )
            Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(Space.barSides)) {
                Text(eyebrow, color = sage, fontSize = 11.sp, fontWeight = FontWeight.Bold, letterSpacing = 1.4.sp)
                Text(
                    exerciseHeroHeadline(view, week.size, distanceM, load),
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.SemiBold,
                    color = cream,
                    lineHeight = 28.sp,
                )
            }
        }
        if (load != null && (load.acuteLoad > 0 || load.chronicWeeklyLoad > 0)) {
            LoadGauge(load.ratio, load.building)
            Text(load.label, color = creamSoft, fontSize = 13.sp)
        }
        if (stats.isNotEmpty()) {
            HorizontalDivider(color = Color.White.copy(alpha = 0.15f))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.cardPaddingV)) {
                stats.forEach { (label, value) ->
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(Space.titleToSubtitle)) {
                        Text(value, color = Color.White, fontWeight = FontWeight.Bold, fontSize = 15.sp)
                        Text(label.uppercase(), color = creamSoft, fontSize = 9.sp, letterSpacing = 1.sp)
                    }
                }
            }
        }
    }
}

/**
 * Acute:chronic load gauge on the ink band — twin of web `LoadGauge.tsx` (`tone="dark"`).
 * The ratio maps onto a 0.5–1.8 domain with the 0.8–1.3 productive band shaded and a marker
 * at the current value; the status words + breakpoints match `acwrLabel`.
 */
@Composable
private fun LoadGauge(ratio: Double?, building: Boolean) {
    val r = if (building) null else ratio
    val pct = if (r == null) 0.308f else (((r - 0.5) / 1.3).toFloat()).coerceIn(0.02f, 0.98f)
    val status = when {
        r == null -> "Baseline"
        r < 0.8 -> "Easy"
        r <= 1.3 -> "Productive"
        r <= 1.5 -> "Ramping"
        else -> "Spike"
    }
    val sage = ExerciseHeroInk.sage
    val ochre = ExerciseHeroInk.ochre
    val clay = ExerciseHeroInk.clay
    val ink = ExerciseHeroInk.ink
    val tint = when {
        r == null || (r >= 0.8 && r <= 1.3) -> sage
        r > 1.5 -> clay
        else -> ochre
    }
    val desc = if (r != null) {
        "This week's training load is ${"%.2f".format(r)} times your 4-week average — $status. Optimal band 0.8 to 1.3."
    } else {
        "Training load: building your baseline"
    }
    Column(
        Modifier.fillMaxWidth().semantics { contentDescription = desc },
        verticalArrangement = Arrangement.spacedBy(Space.barSides),
    ) {
        val enlarged = androidx.compose.ui.platform.LocalDensity.current.fontScale >= 1.6f
        val verdict = if(r == null) "Building baseline" else "${"%.2f".format(r)} · $status"
        if(enlarged) {
            Text("LOAD VS 4-WEEK AVERAGE", color = Color.White.copy(alpha = 0.6f), fontSize = 10.sp,
                lineHeight = 14.sp, fontWeight = FontWeight.Bold, letterSpacing = 0.8.sp)
            Text(verdict, color = Color.White, fontSize = 13.sp, lineHeight = 18.sp, fontWeight = FontWeight.SemiBold)
        } else Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.cardGap), verticalAlignment = Alignment.Bottom) {
            Text("LOAD VS 4-WEEK AVERAGE", color = Color.White.copy(alpha = 0.6f), fontSize = 10.sp,
                lineHeight = 14.sp, fontWeight = FontWeight.Bold, letterSpacing = 0.8.sp, modifier = Modifier.weight(1f))
            Text(verdict, color = Color.White, fontSize = 13.sp, lineHeight = 18.sp, fontWeight = FontWeight.SemiBold)
        }
        BoxWithConstraints(Modifier.fillMaxWidth().height(10.dp)) {
            val w = maxWidth
            Box(Modifier.fillMaxSize().clip(RoundedCornerShape(50)).background(Color.White.copy(alpha = 0.10f)))
            // Productive band: 0.8 → 1.3 on the 0.5–1.8 domain (23% → 61.5%).
            Box(
                Modifier
                    .offset(x = w * 0.23f)
                    .width(w * (0.615f - 0.23f))
                    .fillMaxHeight()
                    .clip(RoundedCornerShape(50))
                    .background(sage.copy(alpha = 0.30f)),
            )
            Box(
                Modifier
                    .offset(x = w * pct - 7.dp, y = (-2).dp)
                    .size(14.dp)
                    .clip(RoundedCornerShape(50))
                    .background(ink)
                    .padding(Space.titleToSubtitle)
                    .clip(RoundedCornerShape(50))
                    .background(tint),
            )
        }
        BoxWithConstraints(Modifier.fillMaxWidth().height((16 * androidx.compose.ui.platform.LocalDensity.current.fontScale).dp)) {
            val w = maxWidth
            Text("0.8", color = Color.White.copy(alpha = 0.45f), fontSize = 10.sp, lineHeight = 12.sp, modifier = Modifier.offset(x = w * 0.23f - 8.dp))
            Text("1.3", color = Color.White.copy(alpha = 0.45f), fontSize = 10.sp, lineHeight = 12.sp, modifier = Modifier.offset(x = w * 0.615f - 8.dp))
        }
    }
}

@Composable
private fun StatRow(label: String, value: String) {
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        MutedText(label)
        Text(value, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
    }
}

/** Class-attendance stats over the loaded window (Classes view) — twin of web ClassStatsCard. */
@Composable
private fun ClassStatsCard(window: List<WorkoutSessionOut>) {
    if (window.isEmpty()) return
    val weekStart = startOfWeekW(today())
    val thisWeek = window.count { it.performed_on >= weekStart }
    val monthStart = today().substring(0, 8) + "01"
    val thisMonth = window.count { it.performed_on >= monthStart }
    fun topOf(pick: (WorkoutSessionOut) -> String?): Pair<String, Int>? =
        window.mapNotNull { pick(it)?.trim()?.takeIf { s -> s.isNotEmpty() } }
            .groupingBy { it }.eachCount().maxByOrNull { it.value }?.toPair()
    val topClass = topOf { it.class_name }
    val topStudio = topOf { it.studio }
    val topInstructor = topOf { it.instructor }
    SectionCard("Classes") {
        StatRow("Classes logged", "${window.size}")
        StatRow("This week", "$thisWeek")
        StatRow("This month", "$thisMonth")
        topClass?.let { StatRow("Favourite class", "${it.first} · ${it.second}×") }
        topStudio?.let { StatRow("Top studio", "${it.first} · ${it.second}×") }
        topInstructor?.let { StatRow("Top instructor", "${it.first} · ${it.second}×") }
    }
}

@Composable
private fun MinutesRing(
    minutes: Double,
    target: Int,
    track: Color = MaterialTheme.colorScheme.surfaceVariant,
    ring: Color = MaterialTheme.colorScheme.primary,
    valueColor: Color = MaterialTheme.colorScheme.onSurface,
    subColor: Color = MaterialTheme.colorScheme.onSurfaceVariant,
) {
    val pct = if (target > 0) (minutes.toFloat() / target).coerceIn(0f, 1f) else 0f
    val ringSize = (96 * (androidx.compose.ui.platform.LocalDensity.current.fontScale * 0.8f).coerceAtLeast(1f)).dp
    Box(contentAlignment = Alignment.Center) {
        Canvas(modifier = Modifier.size(ringSize).padding(Space.titleToIntro).semantics { contentDescription = "Weekly goal progress ring" }) {
            val stroke = androidx.compose.ui.graphics.drawscope.Stroke(
                width = 7.dp.toPx(),
                cap = androidx.compose.ui.graphics.StrokeCap.Round,
            )
            drawArc(track, 0f, 360f, false, style = stroke)
            drawArc(ring, -90f, 360f * pct, false, style = stroke)
        }
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            Text(
                "${Math.round(minutes)}",
                style = MaterialTheme.typography.headlineSmall,
                fontWeight = FontWeight.SemiBold,
                color = valueColor,
            )
            Text("OF $target MIN", fontSize = 8.sp, lineHeight = 11.sp, letterSpacing = 0.8.sp, color = subColor)
        }
    }
}

@Composable
private fun SessionCard(
    s: WorkoutSessionOut,
    repo: DossierMDRepository,
    familyId: String,
    onEdit: (() -> Unit)?,
    onDelete: (() -> Unit)?,
) {
    val vol = sessionVolume(s)
    // Prefer the route's Tier-0 summary (moving time / distance) for GPS sessions.
    val dist = if (s.has_route && s.total_distance_m != null) s.total_distance_m else sessionDistanceM(s)
    val secs = sessionDurationSeconds(s)
    val elapsedSeconds = sessionDurationSecondsK(s.started_at, s.ended_at, null, 0)
    val knownMoving = (s.moving_seconds != null && s.moving_seconds >= 0) || movingTimeLabel(s.source ?: "manual", s.duration_min) == "Moving"
    val timingLabel = if (knownMoving)
        movingTimeLabel(s.source ?: "manual", s.duration_min) else "Duration"
    SectionCard(s.title?.takeIf { it.isNotBlank() } ?: activityLabelW(s.activity_type)) {
        MutedText(
            buildString {
                append(activityLabelW(s.activity_type))
                if (secs > 0 || knownMoving) append(" · $timingLabel: ${if (secs == 0.0) "0s" else formatDurationW(secs)}")
                if (s.source == "strava" && elapsedSeconds > 0) append(" · Elapsed: ${formatDurationW(elapsedSeconds)}")
                if (dist > 0) append(" · ${formatDistanceW(dist)}")
                if (vol > 0) append(" · ${formatVolumeW(vol, UnitSystemPrefs.system)} volume")
            },
        )
        // Attended-class context (studio · with instructor).
        val classLine = listOfNotNull(
            s.studio?.takeIf { it.isNotBlank() },
            s.instructor?.takeIf { it.isNotBlank() }?.let { "with $it" },
        ).joinToString(" · ")
        if (classLine.isNotEmpty()) MutedText(classLine)
        s.exercises.forEach { ex ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text(ex.name, style = MaterialTheme.typography.bodyMedium)
                MutedText(summarizeExercise(ex, UnitSystemPrefs.system))
            }
        }
        if (s.has_route) RouteSection(repo, familyId, s)
        s.notes?.takeIf { it.isNotBlank() }?.let { MutedText("“$it”") }
        if (onEdit != null && onDelete != null) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                OutlinedButton(onClick = onEdit, modifier = Modifier.weight(1f)) { Text("Edit") }
                OutlinedButton(onClick = onDelete, modifier = Modifier.weight(1f)) { Text("Delete") }
            }
        }
    }
}

/** The GPS route panel for a cardio session — lazy-loads the track, then shows summary stats,
 *  the route on a real OpenStreetMap basemap, and an elevation profile. Twin of the web
 *  `RouteCard` in `components/RouteMap.tsx`. */
@Composable
private fun RouteSection(repo: DossierMDRepository, familyId: String, s: WorkoutSessionOut) {
    var routeRetry by remember(s.id) { mutableStateOf(0) }
    val route by load(s.id to routeRetry) { repo.api.workoutRoute(familyId, s.id) }
    // Read-safe: the failure is shown in place of the map.
    val points = route?.getOrNull()?.points.orEmpty()
    Spacer(Modifier.height(Space.titleToIntro))
    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.cardPaddingH)) {
        RouteStat("Distance", formatDistanceW(s.total_distance_m ?: 0.0))
        val knownMoving = (s.moving_seconds != null && s.moving_seconds >= 0) || movingTimeLabel(s.source ?: "manual", s.duration_min) == "Moving"
        val movingLabel = if (knownMoving) movingTimeLabel(s.source ?: "manual", s.duration_min) else "Duration"
        val moving = sessionDurationSeconds(s)
        RouteStat(movingLabel, if (moving == 0.0 && knownMoving) "0s" else formatDurationW(moving))
        RouteStat("Elev ↑", s.elevation_gain_m?.let { "${it.toInt()} m" } ?: "—")
        if ((s.break_count ?: 0) > 0) RouteStat("Breaks", "${s.break_count}")
    }
    when {
        points.size >= 2 -> {
            RouteMapView(points)
            ElevationCanvas(points)
        }
        route == null -> SectionLoading()
        route?.isFailure == true -> SectionReadError(sectionReadError("this route"), onRetry = { routeRetry++ })
    }
}

/**
 * GPS route on a REAL basemap (product decision 2026-07-23, twin of web `BasemapRouteMap`):
 * osmdroid + OpenStreetMap raster tiles — free, no key; the user-agent is set to the package
 * name per the OSM tile policy, and osmdroid caches tiles app-privately (offline → grey
 * tiles, the polyline still draws). The decrypted coordinates leave the device only as tile
 * x/y/z requests — the deliberate, accepted trade-off for a real map.
 */
@Composable
private fun RouteMapView(points: List<RoutePoint>) {
    val stroke = MaterialTheme.colorScheme.primary.toArgb()
    val startColor = toneColor(Tone.SAGE).toArgb()
    val endColor = toneColor(Tone.CLAY).toArgb()
    val mapRef = remember { mutableStateOf<org.osmdroid.views.MapView?>(null) }
    DisposableEffect(Unit) { onDispose { mapRef.value?.onDetach() } }
    Column(Modifier.fillMaxWidth()) {
        androidx.compose.ui.viewinterop.AndroidView(
            modifier = Modifier
                .fillMaxWidth()
                .height(220.dp)
                .padding(vertical = Space.rowCardGap)
                .clip(RoundedCornerShape(12.dp))
                .semantics { contentDescription = "Route map, ${points.size} GPS points" },
            factory = { ctx ->
                org.osmdroid.config.Configuration.getInstance().userAgentValue = ctx.packageName
                org.osmdroid.views.MapView(ctx).apply {
                    setTileSource(org.osmdroid.tileprovider.tilesource.TileSourceFactory.MAPNIK)
                    setMultiTouchControls(true)
                    zoomController.setVisibility(
                        org.osmdroid.views.CustomZoomButtonsController.Visibility.SHOW_AND_FADEOUT,
                    )
                    mapRef.value = this
                }
            },
            update = { map ->
                map.overlays.clear()
                val geo = points.map { org.osmdroid.util.GeoPoint(it.lat, it.lng) }
                val line = org.osmdroid.views.overlay.Polyline(map).apply {
                    setPoints(geo)
                    outlinePaint.color = stroke
                    outlinePaint.strokeWidth = 9f
                }
                map.overlays.add(line)
                fun dot(p: org.osmdroid.util.GeoPoint, color: Int) {
                    map.overlays.add(
                        org.osmdroid.views.overlay.Polygon(map).apply {
                            setPoints(org.osmdroid.views.overlay.Polygon.pointsAsCircle(p, 14.0))
                            fillPaint.color = color
                            outlinePaint.color = android.graphics.Color.WHITE
                            outlinePaint.strokeWidth = 3f
                        },
                    )
                }
                dot(geo.first(), startColor)
                dot(geo.last(), endColor)
                map.post {
                    if (map.width > 0) {
                        map.zoomToBoundingBox(line.bounds.increaseByScale(1.25f), false)
                    }
                }
            },
        )
        // The tile licence (ODbL) requires this credit; web Leaflet shows the same words.
        Text(
            OSM_ATTRIBUTION,
            modifier = Modifier.align(Alignment.End),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** Credit for the OpenStreetMap basemap, shown under every route map. */
internal const val OSM_ATTRIBUTION = "© OpenStreetMap contributors"

@Composable
private fun RouteStat(label: String, value: String) {
    Column {
        Text(value, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
        MutedText(label)
    }
}

@Composable
private fun ElevationCanvas(points: List<RoutePoint>) {
    val withEle = points.filter { it.ele != null }
    if (withEle.size < 2) return
    val fill = MaterialTheme.colorScheme.primary.copy(alpha = 0.18f)
    val line = MaterialTheme.colorScheme.primary
    val es = elevationStats(points)
    val dist = cumulativeDistances(points)
    val maxD = (dist.lastOrNull() ?: 1.0).let { if (it <= 0.0) 1.0 else it }
    val minE = es.min ?: 0.0
    val maxE = es.max ?: 1.0
    val spanE = (maxE - minE).let { if (it <= 0.0) 1.0 else it }
    MutedText("Elevation ${minE.toInt()}–${maxE.toInt()} m over ${"%.1f".format(maxD / 1000)} km")
    Canvas(
        Modifier.fillMaxWidth().height(90.dp)
            .semantics { contentDescription = "Elevation profile, ${es.min?.toInt() ?: 0} to ${es.max?.toInt() ?: 0} metres" },
    ) {
        val w = size.width.toDouble()
        val h = size.height.toDouble()
        fun px(i: Int): Offset {
            val e = points[i].ele ?: minE
            return Offset(
                ((dist[i] / maxD) * w).toFloat(),
                ((1 - (e - minE) / spanE) * h).toFloat(),
            )
        }
        val area = Path()
        val stroke = Path()
        var started = false
        points.indices.forEach { i ->
            if (points[i].ele == null) return@forEach
            val o = px(i)
            if (!started) {
                area.moveTo(0f, h.toFloat()); area.lineTo(o.x, o.y)
                stroke.moveTo(o.x, o.y); started = true
            } else {
                area.lineTo(o.x, o.y); stroke.lineTo(o.x, o.y)
            }
        }
        area.lineTo(w.toFloat(), h.toFloat())
        area.close()
        drawPath(area, color = fill)
        drawPath(stroke, color = line, style = Stroke(width = 3f))
    }
}

@Composable
private fun VolumeTrendCard(
    /** Null until the workouts have been read: only the range is drawn then. */
    window: List<WorkoutSessionOut>?,
    day: String,
    trendDays: Int,
    range: TimeRangeSel,
    view: String = "overview",
    onRangeChange: (TimeRangeSel) -> Unit,
) {
    val cardio = view == "cardio"
    val system = UnitSystemPrefs.system
    // Calendar-bucketed: every day in the range is a bucket (zero days included),
    // aggregated to Mon-based weeks past 60 days so the bars stay readable. Values are the
    // display unit (volume display-converts like every weight; distance is km).
    val weekly = trendDays > 60
    val buckets = remember(window, day, trendDays, cardio, system) {
        val byDay = HashMap<String, Double>()
        for (s in window.orEmpty()) {
            val v = if (cardio) sessionDistanceM(s) / 1000.0 else kgToDisplayWeight(sessionVolume(s), system)
            byDay[s.performed_on] = (byDay[s.performed_on] ?: 0.0) + v
        }
        val daily = (0 until trendDays).map { i ->
            val d = addDaysW(day, -(trendDays - 1 - i).toLong())
            d to (byDay[d] ?: 0.0)
        }
        if (!weekly) {
            daily
        } else {
            daily.groupBy { startOfWeekW(it.first) }
                .map { (wk, xs) -> wk to xs.sumOf { it.second } }
                .sortedBy { it.first }
        }
    }
    val unit = if (cardio) "km" else weightUnitW(system)
    // The window ("last N days") already names itself on the `RangeMenu` pill beside this — the
    // title doesn't repeat it.
    val trendTitle = if (cardio) "Distance" else "Training volume"
    SectionCard {
        // The time range is the `RangeMenu` pill in this card's own title row,
        // not a header control — `ChartTitleRow` owns the largeText-stacked pattern shared with
        // Measurements/Sleep/Nutrition Trends.
        ChartTitleRow(range, onRangeChange = onRangeChange) { SectionLabel(trendTitle) }
        if (window == null) return@SectionCard
        Spacer(Modifier.height(Space.rowCardGap))
        val values = buckets.map { it.second }
        if (values.none { it > 0.0 }) {
            MutedText(if (cardio) "Log cardio to see your distance trend." else "Log strength workouts to see your volume trend.")
            return@SectionCard
        }
        val max = values.max().takeIf { it > 0.0 } ?: 1.0
        fun fmtV(v: Double) = if (cardio) "%.1f".format(v) else Math.round(v).toString()
        val barColor = MaterialTheme.colorScheme.primary
        val bucketWord = if (weekly) "week" else "day"
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            // Y axis: max + zero tick labels, titled with the unit below the chart.
            Column(
                Modifier.fillMaxWidth(0.12f).height(120.dp),
                verticalArrangement = Arrangement.SpaceBetween,
                horizontalAlignment = Alignment.End,
            ) {
                MutedText(fmtV(max))
                MutedText("0")
            }
            Spacer(Modifier.width(Space.barSides))
            Canvas(
                Modifier.weight(1f).height(120.dp).semantics {
                    contentDescription =
                        (if (cardio) "Distance chart" else "Training volume chart") +
                            ": ${buckets.size} ${bucketWord}s, peak ${fmtV(max)} $unit per $bucketWord"
                },
            ) {
                val w = size.width
                val h = size.height
                val n = values.size
                val bw = if (n > 0) w / n else w
                values.forEachIndexed { i, v ->
                    val barH = (v / max).toFloat() * h
                    if (barH > 0f) {
                        drawRect(
                            color = barColor,
                            topLeft = androidx.compose.ui.geometry.Offset(i * bw + bw * 0.15f, h - barH),
                            size = androidx.compose.ui.geometry.Size(bw * 0.7f, barH),
                        )
                    }
                }
            }
        }
        // X axis: first/last bucket dates under the bars.
        buckets.firstOrNull()?.let { first ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Spacer(Modifier.fillMaxWidth(0.12f))
                MutedText(first.first)
                MutedText(buckets.last().first)
            }
        }
        MutedText(
            (if (cardio) "Distance ($unit)" else "Volume ($unit)") +
                " per $bucketWord · Date" + if (weekly) " (week starting)" else "",
        )
    }
}

/** nouta-style per-exercise progression + PRs: pick an exercise, see its estimated-1RM
 *  climb and your personal records. Mirrors the web ExerciseProgressCard. */
@Composable
internal fun ExerciseProgressCard(sessions: List<WorkoutSessionOut>) {
    val names = remember(sessions) { exerciseNamesIn(sessions) }
    if (names.isEmpty()) return
    var selected by remember(names) { mutableStateOf(names.first()) }
    val active = if (selected in names) selected else names.first()
    val prog = remember(sessions, active) { exerciseProgression(sessions, active) }
    val prs = remember(sessions, active) { exercisePRs(sessions, active) }

    SectionCard("Exercise progress") {
        ChipRow(options = names.map { it to it }, selected = active, onSelect = { selected = it })
        Spacer(Modifier.height(Space.rowCardGap))
        // PR stats display-convert into the viewer's unit system; stored kg.
        val system = UnitSystemPrefs.system
        fun w(kg: Double) = "${trimW(kgToDisplayWeight(kg, system))} ${weightUnitW(system)}"
        if (prs.hasWeight) {
            StatRow("Best weight", if (prs.bestWeight > 0) "${w(prs.bestWeight)} × ${prs.bestWeightReps}" else "—")
            StatRow("Best estimated 1RM", if (prs.bestE1RM > 0) w(prs.bestE1RM) else "—")
            StatRow("Best session volume", if (prs.bestVolume > 0) formatVolumeW(prs.bestVolume, system) else "—")
            StatRow("Best reps", if (prs.bestReps > 0) "${prs.bestReps}${if (prs.bestRepsWeight > 0) " @ ${w(prs.bestRepsWeight)}" else ""}" else "—")
        } else {
            StatRow("Best reps", if (prs.bestReps > 0) "${prs.bestReps}" else "—")
            StatRow("Best session volume", if (prs.bestVolume > 0) formatVolumeW(prs.bestVolume, system) else "—")
        }
        Spacer(Modifier.height(Space.rowCardGap))
        if (prog.size >= 2) {
            // Trend chip: latest vs the closest point ≥ 30 days older (fallback:
            // the earliest point), so a dense week can't fake a "trend".
            fun metricOf(p: ProgPoint) = if (prs.hasWeight) p.e1rm else p.topReps.toDouble()
            val latest = prog.last()
            val baseline = progressTrendBaseline(prog) ?: latest
            val up = metricOf(latest) >= metricOf(baseline)
            val latestLabel =
                if (prs.hasWeight) "${trimW(kgToDisplayWeight(metricOf(latest), system))} ${weightUnitW(system)}"
                else trimW(metricOf(latest))
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                MutedText(if (prs.hasWeight) "Estimated 1RM over time" else "Top set reps over time")
                Text(
                    (if (up) "↑ " else "↓ ") + latestLabel,
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.SemiBold,
                    color = toneColor(if (up) Tone.SAGE else Tone.CLAY),
                    modifier = Modifier.semantics {
                        contentDescription =
                            "Latest $latestLabel, ${if (up) "up" else "down"} vs ${fmtDate(baseline.date)}"
                    },
                )
            }
            val pts = prog.mapIndexed { i, p ->
                MeasurementOut(
                    id = "prog-$i",
                    member_id = "",
                    metric_type = "other",
                    custom_metric = active,
                    unit = null,
                    measured_at = civilNoonIso(p.date),
                    // Chart in the display unit so the axis label reads true.
                    value = if (prs.hasWeight) kgToDisplayWeight(p.e1rm, system) else p.topReps.toDouble(),
                    value2 = null,
                    notes = null,
                    source = "manual",
                )
            }
            MeasurementChart(
                points = pts,
                refLow = null,
                refHigh = null,
                trendCaption = true,
                yLabel = if (prs.hasWeight) "Est. 1RM (${weightUnitW(system)})" else "Top set reps",
            )
        } else {
            MutedText("Log this exercise on another day to see a progression trend.")
        }
    }
}

/** Compact per-person exercise summary for the person screen. */
@Composable
fun PersonExerciseCard(window: List<WorkoutSessionOut>, goal: WorkoutGoalOut?, onOpen: () -> Unit) {
    SectionCard("Exercise") {
        if (window.isEmpty()) {
            MutedText("No workouts logged yet.")
        } else {
            val weekStart = startOfWeekW(today())
            val week = window.filter { it.performed_on >= weekStart }
            val minutes = week.sumOf { sessionMinutes(it) }
            val minTarget = goal?.weekly_active_minutes_target ?: 150
            val sessTarget = goal?.weekly_sessions_target ?: 3
            Text(
                "${week.size} / $sessTarget workouts this week",
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            MutedText("${Math.round(minutes)} / $minTarget active minutes")
            // Every person has a goal row on the server, so no goal here means it was not read.
            if (goal == null) MutedText("The weekly goal has not loaded, so these targets are the defaults.")
            window.sortedByDescending { it.performed_on }.take(3).forEach { s ->
                val dist = sessionDistanceM(s)
                val vol = sessionVolume(s)
                RowItem(
                    title = s.title?.takeIf { it.isNotBlank() } ?: activityLabelW(s.activity_type),
                    subtitle = buildString {
                        append(fmtDate(s.performed_on))
                        if (dist > 0) append(" · ${formatDistanceW(dist)}")
                        if (vol > 0) append(" · ${formatVolumeW(vol, UnitSystemPrefs.system)}")
                        if (dist == 0.0 && vol == 0.0) append(" · ${formatDurationW(sessionDurationSeconds(s))}")
                    },
                )
            }
        }
        OutlinedButton(onClick = onOpen, modifier = Modifier.fillMaxWidth()) { Text("Open Exercise") }
    }
}

// --- goal dialog ----------------------------------------------------------

@Composable
private fun WorkoutGoalDialog(
    goal: WorkoutGoalOut,
    onDismiss: () -> Unit,
    onSave: (WorkoutGoalUpdate) -> Unit,
    saving: Boolean = false,
    error: String? = null,
) {
    var sessions by remember { mutableStateOf(goal.weekly_sessions_target.toString()) }
    var minutes by remember { mutableStateOf(goal.weekly_active_minutes_target.toString()) }
    var maxHr by remember { mutableStateOf(goal.max_hr_override?.toString() ?: "") }
    var restingHr by remember { mutableStateOf(goal.resting_hr?.toString() ?: "") }
    val offline = OfflineState.offline
    FormSheet(
        busy = saving,
        onDismissRequest = { if (!saving) onDismiss() },
        confirmButton = {
            Button(enabled = !saving && !offline, onClick = {
                if (OfflineState.offline || saving) return@Button
                onSave(
                    WorkoutGoalUpdate(
                        weekly_sessions_target = sessions.toIntOrNull() ?: goal.weekly_sessions_target,
                        weekly_active_minutes_target = minutes.toIntOrNull() ?: goal.weekly_active_minutes_target,
                        weekly_sets_target = goal.weekly_sets_target,
                        weekly_distance_m_target = goal.weekly_distance_m_target,
                        max_hr_override = maxHr.toIntOrNull(),
                        resting_hr = restingHr.toIntOrNull(),
                    ),
                )
            }) { Text(if (saving) "Saving…" else "Save") }
        },
        dismissButton = { TextButton(enabled = !saving, onClick = onDismiss) { Text("Cancel") } },
        title = { Text("Weekly training goal") },
        text = {
            Column {
                Column(Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                    MutedText("The WHO recommends at least 150 active minutes a week.")
                    NumWField("Workouts per week", sessions, enabled = !saving) { sessions = it }
                    NumWField("Active minutes per week", minutes, enabled = !saving) { minutes = it }
                    NumWField("Max heart rate (optional)", maxHr, enabled = !saving) { maxHr = it }
                    NumWField("Resting heart rate (optional)", restingHr, enabled = !saving) { restingHr = it }
                }
                // Outside the scrolling fields, so a refusal is seen wherever the form stands.
                FormActionMessage(if (offline) null else error, networkFormBlockReason(offline))
            }
        },
    )
}

// --- workout editor dialog ------------------------------------------------

// TWIN: web LiveWorkoutShell.tsx WorkoutDraftSet / iOS WorkoutEditor.swift EditSet.
// Raw inputs belong to the editor/draft, survive field unmounts and never enter API bodies.
private class EditSet(
    setType: String = "working",
    completed: Boolean = true,
    weight: String = "",
    reps: String = "",
    distanceKm: String = "",
    durationMin: String = "",
    rpe: String = "",
    rir: String = "",
) {
    var setType by mutableStateOf(setType)
    var completed by mutableStateOf(completed)
    var weight by mutableStateOf(weight)
    var reps by mutableStateOf(reps)
    var distanceKm by mutableStateOf(distanceKm)
    var durationMin by mutableStateOf(durationMin) // duration-type sets: "mm:ss" or minutes
    var rpe by mutableStateOf(rpe)
    var rir by mutableStateOf(rir)
    // Per-set "…" expander (RPE/RIR, plate maths, delete) — UI state, never serialised.
    var expanded by mutableStateOf(false)
}

private class EditExercise(
    val catalogItemId: String?,
    val name: String,
    val measurementType: String,
    restSeconds: String,
    val sets: androidx.compose.runtime.snapshots.SnapshotStateList<EditSet>,
    supersetGroup: Int? = null,
) {
    var restSeconds by mutableStateOf(restSeconds)
    var supersetGroup by mutableStateOf(supersetGroup)
    // The double-progression suggestion chip is dismissible per exercise.
    var hintDismissed by mutableStateOf(false)
}

// Draft round-trip — the editor state serialises exactly as typed.
private fun EditSet.toDraft() = WorkoutDraftSet(setType, completed, weight, reps, distanceKm, durationMin, rpe, rir)

private fun WorkoutDraftSet.toEdit() = EditSet(setType, completed, weight, reps, distanceKm, duration, rpe, rir)

@Composable
internal fun WorkoutEditorDialog(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    day: String,
    existing: WorkoutSessionOut?,
    priorSessions: List<WorkoutSessionOut>,
    prefill: List<WorkoutExerciseDto>? = null,
    prefillTitle: String = "",
    prefillActivity: String = "strength_training",
    live: Boolean = false,
    // A persisted draft to rehydrate from (resume / rotation).
    initialDraft: WorkoutDraftData? = null,
    // The routine this session was started from → offers "Update routine <name>".
    startedFromRoutine: RoutineOut? = null,
    // Routine-edit mode: the primary action replaces this routine, no session is logged.
    routineEdit: RoutineOut? = null,
    // Weekly-ring before→after in the finish summary.
    weekMinutesBefore: Double = 0.0,
    weekMinutesTarget: Int = 150,
    onDismiss: () -> Unit,
    onSaved: () -> Unit,
    // Bump the parent's reload when a routine is saved from the editor (without logging the
    // workout / dismissing), so the Routines + Plans cards pick it up immediately.
    onRoutineSaved: () -> Unit = {},
    historyAvailable: Boolean = true,
) {
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val haptics = LocalHapticFeedback.current
    val system = UnitSystemPrefs.system
    val isDraftable = existing == null && routineEdit == null
    val offline = OfflineState.offline
    // The capture identity (this login's queue + its form epoch) is pinned at mount and re-checked
    // before every draft write and save, both OFF the main thread: `offlineQueue()` takes the vault's
    // queue-membership lock (and may read the active-scope file), and `refreshOwner()`, which a save
    // also asks, is a `runBlocking` DataStore read inside TokenStore's session monitor. Read from
    // composition and from the 400 ms autosave, they put a blocking disk read on Main at every pause
    // in typing, and froze the editor for as long as a token refresh or a sign-out held either lock.
    // A save awaits the pin, never skips it.
    var captureUserId by remember { mutableStateOf<String?>(null) }
    val captureIdentity = remember { kotlinx.coroutines.CompletableDeferred<Triple<com.dossiermd.data.offline.OfflineQueue?, Long, String?>>() }
    LaunchedEffect(captureIdentity) {
        val capture = withContext(Dispatchers.IO) { Triple(repo.offlineQueue(), repo.tokens.formEpoch.value, repo.offlineScope()?.first) }
        captureUserId = capture.third
        captureIdentity.complete(capture)
    }
    suspend fun currentCaptureOwner(): Boolean {
        val (captureQueue, captureOwner) = captureIdentity.await()
        return withContext(Dispatchers.IO) {
            repo.offlineQueue() === captureQueue && repo.tokens.formEpoch.value == captureOwner
        }
    }
    val submissionKey = rememberSaveable { initialDraft?.submissionKey ?: java.util.UUID.randomUUID().toString() }
    var submissionBody by rememberSaveable { mutableStateOf(initialDraft?.submissionBody) }
    val sessionWrite = rememberFormWrite("workout-session")
    /** The frozen body, while it is still the attempt. After a failure that stored nothing the fields
     *  are the person's again, so the draft and the next save hold what the editor shows. */
    fun heldBody(): String? = submissionBody.takeIf { sessionWrite.snapshot == null || sessionWrite.editsLocked }
    var title by rememberSaveable { mutableStateOf(initialDraft?.title ?: existing?.title ?: prefillTitle) }
    var activity by rememberSaveable { mutableStateOf(initialDraft?.activity ?: existing?.activity_type ?: prefillActivity) }
    var notes by rememberSaveable { mutableStateOf(initialDraft?.notes ?: existing?.notes ?: "") }
    // Attended-class metadata — shown only when the activity is a class.
    var studio by rememberSaveable { mutableStateOf(initialDraft?.studio ?: existing?.studio ?: "") }
    var instructor by rememberSaveable { mutableStateOf(initialDraft?.instructor ?: existing?.instructor ?: "") }
    // Session duration — "27:35" (mm:ss) or plain minutes; live, the real length of a clock that
    // ran on. Editing an existing session prefills the length its card shows (web
    // AddWorkoutDialog parity) so it can be corrected on Android too.
    // Kept as opened: a refresh behind the editor is not something typed here.
    val existingDuration = rememberSaveable { existing?.let { sessionDurationInputW(it.started_at, it.ended_at, it.duration_min, it.source) } ?: "" }
    var durationInput by rememberSaveable {
        mutableStateOf(
            initialDraft?.durationInput
                ?: existingDuration,
        )
    }
    val isClass = activityView(activity) == "classes"
    var query by rememberSaveable { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var saveError by remember { mutableStateOf(if (initialDraft?.submissionBody != null) "This workout was already captured. Retry to confirm it is saved." else null) }
    var summaryOpen by rememberSaveable { mutableStateOf(false) }
    var confirmDiscard by remember { mutableStateOf(false) }
    // The custom-exercise flow — holds the free-text name being added.
    var customName by remember { mutableStateOf<String?>(null) }
    // Which effort column (RPE vs RIR) the set expander leads with — device-local.
    var effortMode by rememberSaveable {
        mutableStateOf(
            context.getSharedPreferences("dossiermd_ui", android.content.Context.MODE_PRIVATE)
                .getString("workout_effort", "rpe") ?: "rpe",
        )
    }
    // Live session: stamp the start and tick an elapsed clock shown in the header.
    val startedAtMs = rememberSaveable { initialDraft?.startedAtMs?.takeIf { it > 0 } ?: System.currentTimeMillis() }
    // When a live workout was first finished: a save that has to be repeated keeps that end.
    var finishedAtMs by rememberSaveable { mutableStateOf(initialDraft?.finishedAtMs) }
    var nowMs by remember { mutableStateOf(System.currentTimeMillis()) }
    fun clockSeconds(atMs: Long): Long = (((finishedAtMs ?: atMs) - startedAtMs) / 1000).coerceAtLeast(0)
    // Rest timer: WALL-CLOCK end (0 = idle), so backgrounding/rotation never loses time.
    // Remaining is derived from `now` on each tick.
    var restEndMs by rememberSaveable { mutableStateOf(0L) }
    LaunchedEffect(live, restEndMs) {
        while (live || restEndMs > 0L) {
            nowMs = System.currentTimeMillis()
            kotlinx.coroutines.delay(500)
        }
    }
    LaunchedEffect(restEndMs) {
        val end = restEndMs
        if (end > 0L) {
            val wait = end - System.currentTimeMillis()
            if (wait > 0) kotlinx.coroutines.delay(wait)
            vibrateW(context) // rest over — VibrationEffect nudge
            restEndMs = 0L
        }
    }
    // Keep the screen awake mid-session.
    if (live) {
        val dialogView = LocalView.current
        DisposableEffect(Unit) {
            dialogView.keepScreenOn = true
            onDispose { dialogView.keepScreenOn = false }
        }
    }

    // Last logged sets per exercise name, for auto-fill + ghosts + the progression hint.
    val lastByName = remember(priorSessions) {
        val m = HashMap<String, List<WorkoutSetDto>>()
        priorSessions.sortedByDescending { it.performed_on }.forEach { s ->
            s.exercises.forEach { ex -> if (!m.containsKey(ex.name)) m[ex.name] = ex.sets }
        }
        m
    }

    val exercises = remember {
        mutableStateListOf<EditExercise>().apply {
            val draftExs = initialDraft?.exercises.orEmpty()
            if (draftExs.isNotEmpty()) {
                // Resuming a persisted draft — restore exactly as typed.
                draftExs.forEach { ex ->
                    add(
                        EditExercise(
                            ex.catalogItemId, ex.name, ex.measurementType, ex.restSeconds,
                            mutableStateListOf<EditSet>().apply {
                                ex.sets.forEach { s -> add(s.toEdit()) }
                                if (isEmpty()) add(EditSet(completed = !live))
                            },
                            supersetGroup = ex.supersetGroup,
                        ),
                    )
                }
            } else {
                // Edit an existing session, else seed from a routine/repeat prefill, else blank.
                val source = existing?.exercises ?: prefill ?: emptyList()
                source.forEach { ex ->
                    add(
                        EditExercise(
                            ex.catalog_item_id, ex.name, ex.measurement_type,
                            ex.rest_seconds?.toString() ?: "",
                            mutableStateListOf<EditSet>().apply {
                                ex.sets.forEach { s ->
                                    val e = s.toEdit(system)
                                    // Prefilled sets: live sessions start unticked; a
                                    // retrospective log pre-ticks them. Editing
                                    // an existing session keeps what was stored.
                                    if (existing == null) e.completed = !live
                                    add(e)
                                }
                                if (isEmpty()) add(EditSet(completed = existing != null || !live))
                            },
                            supersetGroup = ex.superset_group,
                        ),
                    )
                }
            }
        }
    }

    // Persist the draft on every editor mutation (debounced) so a live session survives
    // rotation / process death and can be resumed. Not for edits/routine mode.
    fun draftData(): WorkoutDraftData = WorkoutDraftData(
        familyId = familyId,
        memberId = memberId,
        day = day,
        live = live,
        startedAtMs = if (live) startedAtMs else 0L,
        finishedAtMs = finishedAtMs,
        title = title,
        activity = activity,
        notes = notes,
        studio = studio,
        instructor = instructor,
        durationInput = durationInput,
        submissionKey = submissionKey,
        submissionBody = heldBody(),
        ownerUserId = captureUserId,
        exercises = exercises.map { ex ->
            WorkoutDraftExercise(
                ex.catalogItemId, ex.name, ex.measurementType, ex.restSeconds,
                ex.supersetGroup, ex.sets.map { it.toDraft() },
            )
        },
    )
    // Flipped once the draft is saved/discarded so a debounced write can't resurrect it.
    var draftSuppressed by remember { mutableStateOf(false) }
    // The unlocked fields are the attempt now: forget the first body, and keep corrections in the draft.
    LaunchedEffect(sessionWrite.failureRevision) {
        if (submissionBody != null && heldBody() == null) { submissionBody = null; draftSuppressed = false }
    }
    LaunchedEffect(Unit) {
        if (!isDraftable) return@LaunchedEffect
        snapshotFlow { WorkoutDraftStore.toJson(draftData()) }
            // A live/prefilled session is worth resuming from the first second; an
            // untouched blank retrospective form shouldn't leave a draft behind.
            .drop(if (live || initialDraft != null || prefill != null) 0 else 1)
            .collectLatest { json ->
                delay(400)
                // `draftSuppressed` is read again AFTER the owner check. That check suspends (an IO hop
                // that can wait on TokenStore's monitor), and a save's keyed handoff or a discard's
                // clear can land meanwhile: writing this json after them brought back a "Resume
                // workout" for a workout already saved or thrown away. Read on Main in the same step as
                // the write is enqueued, it is ordered against them as it was before the hop existed.
                if (!draftSuppressed && (live || exercises.isNotEmpty() || durationInput.isNotBlank()) && currentCaptureOwner() && !draftSuppressed) {
                    runCatching { WorkoutDraftStore.save(context, json) }
                        .onFailure {
                            if (it is kotlinx.coroutines.CancellationException) throw it
                            saveError = "Could not save your draft on this device. Keep this editor open and retry."
                        }
                }
            }
    }

    // Device-local favourites + recent exercises for the picker.
    var favs by remember { mutableStateOf<List<FavouriteExercise>>(emptyList()) }
    LaunchedEffect(Unit) { favs = ExerciseFavourites.load(context) }
    fun isFav(name: String) = favs.any { it.name.equals(name, ignoreCase = true) }
    val recents = remember(priorSessions) {
        // Distinct case-insensitively, most recent first (web recentExercises parity).
        val seen = LinkedHashMap<String, WorkoutExerciseDto>()
        priorSessions.sortedByDescending { it.performed_on }.forEach { s ->
            s.exercises.forEach { ex ->
                val k = ex.name.trim().lowercase()
                if (k.isNotEmpty() && k !in seen) seen[k] = ex
            }
        }
        seen.values.take(8).toList()
    }

    // Today's readiness check-in chip — only when the instrument is in the catalog.
    val qcat by load(familyId to "readiness") {
        if (offline) emptyList() else runCatching { repo.api.questionnaireCatalog(familyId).questionnaires }.getOrDefault(emptyList())
    }
    val readinessDef = qcat?.getOrNull()?.firstOrNull { it.key == "readiness_checkin" && canStartQuestionnaire(it) }
    var readinessRefresh by remember { mutableStateOf(0) }
    val readinessToday by load(listOf(memberId, readinessRefresh)) {
        if (offline) emptyList() else runCatching {
            repo.api.assessments(
                familyId, memberId, questionnaireKey = "readiness_checkin",
                start = today(), end = today(), limit = 5,
            )
        }.getOrDefault(emptyList())
    }
    var takeReadiness by remember { mutableStateOf(false) }

    // Known offline, the catalogue is not asked at all (an empty query leaves the search idle).
    val catalogueSearch = rememberCatalogueSearch<ExerciseCatalogItemOut>(if (offline) "" else query, familyId) { q ->
        repo.api.exerciseCatalog(familyId, q).catalogueAnswer()
    }
    val results = catalogueSearch.items

    fun addExercise(catalogId: String?, name: String, mt: String) {
        val prev = lastByName[name]
        // New/prefilled sets: unticked in a live session, pre-ticked when logging
        // retrospectively; adding to an existing session pre-ticks too.
        val completedDefault = existing != null || !live
        val sets = mutableStateListOf<EditSet>()
        if (prev != null && prev.isNotEmpty()) {
            prev.forEach { sets.add(it.toEdit(system).also { e -> e.completed = completedDefault }) }
        } else {
            sets.add(EditSet(completed = completedDefault))
        }
        // Default rest target for strength so the timer works out of the box; none for cardio.
        val rest = if (isStrengthW(mt)) "150" else ""
        exercises.add(EditExercise(if (offline) null else catalogId, name, mt, rest, sets))
        if (exercises.size == 1 && mt == "distance_duration" && activityView(activity) != "cardio") activity = "cardio"
        query = ""
    }

    // --- shared save / routine plumbing ---------------------------------------------

    fun invalidNumbers(): Boolean =
        (!live && routineEdit == null && durationInput.isNotBlank() && parseDurationToSecondsW(durationInput) == null) ||
        exercises.any { ex ->
            (ex.restSeconds.isNotBlank() && ex.restSeconds.toIntOrNull() == null) || ex.sets.any { set ->
                listOf(set.weight, set.distanceKm, set.rpe).any { it.isNotBlank() && parseNumber(it) == null } ||
                    listOf(set.reps, set.rir).any { it.isNotBlank() && it.toIntOrNull() == null } ||
                    (set.durationMin.isNotBlank() && parseDurationToSecondsW(set.durationMin) == null)
            }
        }

    fun buildBody(): WorkoutSessionCreate {
        val durSecs = parseDurationToSecondsW(durationInput)
        val durationTyped = durationInput != existingDuration
        val now = finishedAtMs ?: System.currentTimeMillis()
        val clockSeconds = clockSeconds(now)
        val performedOn = existing?.performed_on ?: day
        return WorkoutSessionCreate(
            member_id = memberId,
            performed_on = performedOn,
            activity_type = activity,
            started_at = when {
                live -> java.time.Instant.ofEpochMilli(startedAtMs).toString()
                existing != null -> existing.started_at
                else -> null
            },
            ended_at = when {
                live -> java.time.Instant.ofEpochMilli(
                    if (clockSeconds > LIVE_CLOCK_CHECK_SECONDS) {
                        startedAtMs + (liveWorkoutSeconds(clockSeconds, durationInput) ?: clockSeconds) * 1000
                    } else now,
                ).toString()
                existing != null -> correctedEndedAt(existing.started_at, existing.ended_at, existing.source,
                    durSecs.takeIf { durationTyped })
                else -> null
            },
            // Retrospective logs carry an explicit duration (Tier-1 payload key); the
            // duration twin prefers started/ended, so live sessions ignore this. An edit
            // that leaves the field alone keeps the stored value; clearing it clears that;
            // preserve seconds through the unrounded minutes conversion.
            duration_min = if (existing != null && !durationTyped) {
                existing.duration_min
            } else if (!live && durSecs != null && durSecs > 0) {
                durSecs / 60.0
            } else {
                null
            },
            title = title.trim().ifBlank { null },
            notes = notes.trim().ifBlank { null },
            // For a class, the name IS the class name; carry studio/instructor too.
            class_name = if (isClass) title.trim().ifBlank { null } else null,
            studio = if (isClass) studio.trim().ifBlank { null } else null,
            instructor = if (isClass) instructor.trim().ifBlank { null } else null,
            exercises = exercises.map { ex ->
                WorkoutExerciseDto(
                    catalog_item_id = ex.catalogItemId,
                    name = ex.name,
                    measurement_type = ex.measurementType,
                    superset_group = ex.supersetGroup,
                    rest_seconds = ex.restSeconds.toIntOrNull(),
                    sets = ex.sets.map { it.toDto(system) },
                )
            },
        )
    }

    // Every create here is one canonical keyed attempt — the workout (its draft-held
    // key and frozen body, so a crash/reopen replays rather than duplicates), "Save as routine", the
    // routine replacement and a custom exercise. A lost answer keeps the details locked with Retry
    // of the same key and bytes; only a verified answer moves on. TWIN: web AddWorkoutDialog /
    // iOS WorkoutEditor.
    val routineWrite = rememberFormWrite("routine-save-as")
    val replaceWrite = rememberFormWrite("routine-replace")
    val editorLocked = sessionWrite.editsLocked || routineWrite.editsLocked || replaceWrite.editsLocked

    /** A live clock that ran on is not the workout's length, so the summary asks for the real one. */
    fun askRealLength(atMs: Long): Boolean = live && clockSeconds(atMs) > LIVE_CLOCK_CHECK_SECONDS

    fun saveSession() {
        if (invalidNumbers()) return
        if (busy || sessionWrite.busy) return
        // Read the clock afresh: the summary may have stayed open while the phone slept.
        val atMs = System.currentTimeMillis()
        if (askRealLength(atMs) && liveWorkoutSeconds(clockSeconds(atMs), durationInput) == null) {
            nowMs = atMs
            summaryOpen = true
            return
        }
        if (existing != null) {
            busy = true
            val body = buildBody()
            scope.launch {
                saveError = null
                val r = runCatching { repo.api.updateWorkout(familyId, existing.id, body) }
                if (r.exceptionOrNull() is kotlinx.coroutines.CancellationException) throw r.exceptionOrNull()!!
                if (r.isSuccess) onSaved() else {
                    busy = false
                    // Save failed: keep the editor open + every typed value intact.
                    saveError = "Couldn't save your workout on this device. Your draft is still here — retry."
                }
            }
            return
        }
        // An unresolved attempt is resent as it was frozen (same key, same bytes).
        if (sessionWrite.snapshot != null && sessionWrite.canRetry) { sessionWrite.retry(); return }
        busy = true
        saveError = null
        if (live && finishedAtMs == null) finishedAtMs = atMs
        scope.launch {
            val owner = try {
                if (!currentCaptureOwner()) throw kotlinx.coroutines.CancellationException("Workout owner changed")
                draftSuppressed = true
                val frozenBody = heldBody() ?: AppGson.toJson(buildBody())
                submissionBody = frozenBody
                // Await the draft/key handoff before enqueueing: crash/reopen cannot mint a new key.
                WorkoutDraftStore.save(context, WorkoutDraftStore.toJson(draftData().copy(submissionBody = frozenBody)))
                val (_, generation, userId) = captureIdentity.await()
                WriteOwner(generation, userId.orEmpty(), familyId, memberId, "workout-sessions")
            } catch (cancelled: kotlinx.coroutines.CancellationException) {
                throw cancelled
            } catch (_: Exception) {
                busy = false
                draftSuppressed = false
                saveError = "Couldn't save your workout on this device. Your draft is still here — retry."
                return@launch
            }
            busy = false
            val frozen = WriteSnapshot(owner, requireNotNull(submissionBody), submissionKey,
                sessionWrite.snapshot?.capturedAtEpochMs ?: com.dossiermd.data.offline.RetryClock.SYSTEM.wallMs())
            sessionWrite.runKeyed(frozen, write = { sending ->
                try {
                    repo.logWorkout(sending.owner.familyId, sending.bodyJson, idempotencyKey = sending.key)
                } catch (rejected: com.dossiermd.data.offline.WorkoutRejected) {
                    // A definite refusal of this capture: editing reopens and the next Log freezes
                    // the corrected body under the same draft key.
                    submissionBody = null
                    draftSuppressed = false
                    runCatching { WorkoutDraftStore.save(context, WorkoutDraftStore.toJson(draftData())) }
                    throw LocalWriteRefusal(rejected.message ?: "This workout couldn't be saved. Check it and try again.")
                }
            }, onSuccess = {
                scope.launch {
                    if (!currentCaptureOwner()) return@launch
                    draftSuppressed = true
                    try { WorkoutDraftStore.clearCapture(context, submissionKey) }
                    catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
                    catch (_: Exception) { /* A retained keyed draft is safe to confirm again. */ }
                    onSaved()
                }
            })
        }
    }

    fun routineCreateBody(name: String) = RoutineCreate(
        name = name,
        activity_type = activity,
        member_id = memberId,
        exercises = exercises.map { ex ->
            RoutineExerciseDto(
                catalog_item_id = ex.catalogItemId,
                name = ex.name,
                measurement_type = ex.measurementType,
                sets = ex.sets.map { s ->
                    val dto = s.toDto(system)
                    RoutineSetDto(
                        set_type = dto.set_type,
                        weight = dto.weight,
                        reps = dto.reps,
                        distance_m = dto.distance_m,
                        duration_seconds = dto.duration_seconds,
                    )
                },
            )
        },
    )

    // PATCH cannot carry exercise contents, so a replacement is CREATE (keyed) then DELETE of the
    // routine it replaces. Retry replays the create (the server answers with the same copy) and
    // retries the delete, so a lost answer can never create a second replacement; an original
    // that is already gone (404) has been replaced. A confirmed copy whose original could not be
    // removed offers to keep both.
    var cleanupOpen by remember { mutableStateOf(false) }
    var replacementDone by remember { mutableStateOf<() -> Unit>({}) }
    var replacementName by remember { mutableStateOf("") }
    var replacementCreated by remember { mutableStateOf<Pair<String, String>?>(null) }
    val replacementTargets = remember { mutableMapOf<String, String>() }
    fun replaceRoutine(target: RoutineOut, onDone: () -> Unit) {
        if (invalidNumbers()) return
        if (busy || replaceWrite.busy) return
        if (replaceWrite.snapshot != null && replaceWrite.canRetry) { replaceWrite.retry(); return }
        val targetId = replacementTargets[target.id] ?: target.id
        val body = routineCreateBody(title.trim().ifBlank { target.name })
        replacementDone = onDone
        replacementName = body.name
        saveError = null
        replaceWrite.runKeyed(repo, familyId, memberId, "workout-routines/replace/${target.id}", body,
            write = { frozen ->
                val copy = repo.api.createRoutine(frozen.owner.familyId, frozen.requestBody(), frozen.key)
                replacementCreated = target.id to copy.id
                try {
                    repo.api.deleteRoutine(frozen.owner.familyId, targetId)
                } catch (gone: retrofit2.HttpException) {
                    if (gone.code() != 404) {
                        cleanupOpen = true
                        // The copy is stored; only the delete was refused. A JSON refusal (a 409
                        // included) must not park the attempt, or "Retry cleanup" could do
                        // nothing: it stays retryable under the same key, which replays the copy.
                        if (com.dossiermd.data.offline.OfflinePolicy.isApiRejection(gone, setOf(400, 403, 409, 422, 429))) {
                            throw PartialWriteRefusal(ROUTINE_CLEANUP_REFUSED)
                        }
                        throw gone
                    }
                } catch (failure: Exception) {
                    if (failure is kotlinx.coroutines.CancellationException) throw failure
                    cleanupOpen = true
                    throw failure
                }
                copy
            },
            onSuccess = { copy ->
                replacementTargets[target.id] = copy.id
                replacementCreated = null
                cleanupOpen = false
                onRoutineSaved()
                replacementDone()
            })
    }
    // --- completion chain: haptic tick → PR check → superset partner → rest ----

    val scrollState = rememberScrollState()
    val exercisePositions = remember { mutableStateMapOf<Int, Float>() }
    val priorPRsCache = remember(priorSessions) { HashMap<String, ExercisePRsK>() }
    fun priorPRsFor(name: String): ExercisePRsK = priorPRsCache.getOrPut(name) { exercisePRs(priorSessions, name) }
    fun onSetCompleted(ei: Int, s: EditSet) {
        haptics.performHapticFeedback(HapticFeedbackType.LongPress)
        val ex = exercises.getOrNull(ei) ?: return
        // A PR moment gets a second, stronger nudge.
        if (setPrBadges(s.toDto(system), priorPRsFor(ex.name)).isNotEmpty()) vibrateW(context, 120)
        val group = ex.supersetGroup
        if (group != null) {
            val members = exercises.withIndex().filter { it.value.supersetGroup == group }.map { it.index }
            if (members.isNotEmpty() && members.last() != ei) {
                // Not the group's last member: hop to the partner, rest waits.
                val next = members.firstOrNull { it > ei }
                if (next != null) {
                    scope.launch {
                        exercisePositions[next]?.let { scrollState.animateScrollTo(it.toInt().coerceAtLeast(0)) }
                    }
                }
                return
            }
        }
        // Set-type-aware rest: warmup 60 s; working/failure/amrap → the exercise's
        // rest target (default 150 s); drop sets chain with no rest.
        if (s.setType == "drop") return
        val secs = if (s.setType == "warmup") 60 else ex.restSeconds.toIntOrNull()?.takeIf { it > 0 } ?: 150
        restEndMs = System.currentTimeMillis() + secs * 1000L
    }

    fun closeNow(clearDraft: Boolean) {
        if (busy) return
        busy = true
        // Stop the debounce before the explicit flush; an older autosave cannot overwrite it.
        draftSuppressed = true
        saveError = null
        scope.launch {
            try {
                if (!clearDraft && isDraftable) check(currentCaptureOwner())
                if (clearDraft) WorkoutDraftStore.clear(context)
                else if (isDraftable) WorkoutDraftStore.save(context, WorkoutDraftStore.toJson(draftData()))
                // Dismissal disposes this scope, so await durability under the pinned owner/key first.
                onDismiss()
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                draftSuppressed = false
                busy = false
                saveError = "Could not save your draft on this device. Keep this editor open and retry."
            }
        }
    }

    val dirty = exercises.isNotEmpty() || title.isNotBlank() || notes.isNotBlank() || durationInput.isNotBlank()
    // A keyed write on the wire (save, save-as-new-routine, replace) keeps the editor open, as the local
    // `busy` flag did before those writes became keyed attempts: closing would dispose their state.
    val writing = busy || sessionWrite.busy || routineWrite.busy || replaceWrite.busy
    fun requestClose() {
        if (writing) return
        if (dirty) confirmDiscard = true else closeNow(clearDraft = isDraftable)
    }

    val editedSeconds = existing?.let { editedWorkoutSeconds(it.started_at, it.ended_at, it.moving_seconds, durationInput) }
    val saveRequirement = if (invalidNumbers()) "Correct the highlighted numbers before saving." else workoutSaveRequirement(
        activity,
        when {
            live -> clockSeconds(nowMs).toInt()
            // A route's length is its own moving time, even a zero one: nothing can be typed for it.
            existing?.moving_seconds != null -> 1
            existing != null -> editedSeconds
            else -> parseDurationToSecondsW(durationInput)
        },
        exercises.map { it.sets.size },
        routine = routineEdit != null,
    )
    val networkReason = networkFormBlockReason(offline, localOnly = existing == null && routineEdit == null)

    // --- the full-screen logger surface -------------------------------

    FocusPresentation { focusModifier ->
        Dialog(
            onDismissRequest = { requestClose() },
            properties = DialogProperties(usePlatformDefaultWidth = false, dismissOnClickOutside = false),
        ) {
            Surface(focusModifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
            Column(Modifier.fillMaxSize()) {
                // Pinned header: close, title + live clock, primary action.
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = Space.titleToIntro, vertical = Space.titleToIntro),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    IconButton(enabled = !writing, onClick = { requestClose() }) {
                        Icon(Icons.Outlined.Close, contentDescription = "Close the workout editor")
                    }
                    Column(Modifier.weight(1f)) {
                        Text(
                            when {
                                routineEdit != null -> "Edit routine"
                                existing != null -> "Edit workout"
                                live -> "Workout in progress"
                                else -> "Log a workout"
                            },
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.SemiBold,
                        )
                        if (live) MutedText(formatElapsed(clockSeconds(nowMs)))
                    }
                    TextButton(
                        enabled = saveRequirement == null && networkReason == null && !busy && !editorLocked,
                        onClick = {
                            if (busy || editorLocked || saveRequirement != null || networkReason != null) return@TextButton
                            if (routineEdit != null) replaceRoutine(routineEdit) { onSaved() }
                            else if (offline || !historyAvailable) saveSession() else summaryOpen = true
                        },
                    ) {
                        Text(
                            when {
                                routineEdit != null -> "Update routine"
                                existing != null -> "Save"
                                live -> "Finish"
                                else -> "Log"
                            },
                        )
                    }
                }
                val activeWrite = listOf(sessionWrite, routineWrite, replaceWrite).firstOrNull { it.error != null }
                // While the finish summary is open it is the workout's one presenter (its own Retry).
                if (!summaryOpen) FormActionMessage(
                    activeWrite?.error ?: saveError, networkReason ?: saveRequirement,
                    Modifier.padding(horizontal = Space.cardPaddingH, vertical = Space.titleToIntro),
                    onRetry = activeWrite.retryAction, failureRevision = activeWrite?.failureRevision ?: 0,
                    onStartNewAfterReview = activeWrite.startNewAction,
                )
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                // Rest timer — PINNED above the scroll content so it never scrolls away.
                // Remaining time derives from the wall clock.
                if (restEndMs > 0L) {
                    val remaining = (((restEndMs - nowMs) + 999) / 1000).coerceAtLeast(0)
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = Space.cardPaddingH),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(
                            // formatMmSsW renders "" for 0 (input-placeholder semantics) —
                            // the countdown wants an explicit 0:00 on its final tick.
                            "Rest ${if (remaining > 0) formatMmSsW(remaining.toInt()) else "0:00"}",
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.SemiBold,
                        )
                        Row(horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                            TextButton(onClick = { restEndMs += 30_000L }) { Text("+30s") }
                            TextButton(onClick = { restEndMs = 0L }) { Text("Skip") }
                        }
                    }
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                }
                androidx.compose.runtime.CompositionLocalProvider(LocalWorkoutEditorLocked provides editorLocked) {
                Column(
                    modifier = Modifier.weight(1f).verticalScroll(scrollState).padding(Space.cardPaddingH),
                    verticalArrangement = Arrangement.spacedBy(Space.rowCardGap),
                ) {
                    // Today's readiness — a chip when taken, an invitation when not.
                    if (isDraftable && readinessDef != null) {
                        // Read-safe: an optional check-in chip; no answer offers taking it.
                        val todays = readinessToday?.getOrNull().orEmpty().firstOrNull()
                        AssistChip(
                            onClick = { takeReadiness = true },
                            label = {
                                Text(
                                    if (todays != null) {
                                        "Readiness ${todays.score}/${todays.max_score}" +
                                            (todays.interpretation?.let { " · $it" } ?: "")
                                    } else {
                                        "How ready are you today?"
                                    },
                                )
                            },
                        )
                    }
                    OutlinedTextField(
                        value = title, onValueChange = { title = it }, enabled = !editorLocked,
                        label = { Text(if (isClass) "Class name" else "Workout name") }, singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    SearchablePickerField("Activity", activity, ACTIVITY_OPTIONS, enabled = !editorLocked, onPick = { activity = it })
                    if (isClass) {
                        OutlinedTextField(
                            value = studio, onValueChange = { studio = it }, enabled = !editorLocked,
                            label = { Text("Studio (optional)") }, singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        OutlinedTextField(
                            value = instructor, onValueChange = { instructor = it }, enabled = !editorLocked,
                            label = { Text("Instructor (optional)") }, singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    // Which effort column the set expander leads with (device-local).
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap),
                    ) {
                        MutedText("Effort as")
                        ChipRow(
                            options = listOf("rpe" to "RPE", "rir" to "RIR"),
                            selected = effortMode,
                            onSelect = {
                                effortMode = it
                                context.getSharedPreferences("dossiermd_ui", android.content.Context.MODE_PRIVATE)
                                    .edit().putString("workout_effort", it).apply()
                            },
                        )
                    }

                    exercises.forEachIndexed { ei, ex ->
                        Column(
                            Modifier.onGloballyPositioned { exercisePositions[ei] = it.positionInParent().y },
                        ) {
                            if (ei > 0) {
                                TextButton(enabled = !editorLocked, onClick = {
                                    if (ex.supersetGroup != null) {
                                        ex.supersetGroup = null
                                    } else {
                                        val prev = exercises[ei - 1]
                                        val group = prev.supersetGroup
                                            ?: ((exercises.mapNotNull { it.supersetGroup }.maxOrNull() ?: 0) + 1)
                                        if (prev.supersetGroup == null) prev.supersetGroup = group
                                        ex.supersetGroup = group
                                    }
                                }) {
                                    Text(if (ex.supersetGroup != null) "⛓ Supersetted with above" else "Superset with above")
                                }
                            }
                            ExerciseEditor(
                                ex,
                                system = system,
                                live = live,
                                effortMode = effortMode,
                                prevSets = lastByName[ex.name],
                                priorPRs = priorPRsFor(ex.name),
                                defaultCompleted = existing != null || !live,
                                onRemove = { exercises.removeAt(ei) },
                                onSetCompleted = { s -> onSetCompleted(ei, s) },
                            )
                        }
                    }

                    // Session duration for a retrospective log OR edit — counts
                    // toward the weekly ring even with no timed sets. Text keyboard: Decimal
                    // keypads have no ':' so mm:ss would be untypeable; the filter keeps the
                    // full raw draft intact until validation. A route's moving time is always the
                    // length shown, so no duration is offered beside it.
                    if (!live && routineEdit == null && existing?.moving_seconds == null) {
                        OutlinedTextField(
                            value = durationInput,
                            onValueChange = { durationInput = filterDurationInput(it) },
                            enabled = !editorLocked,
                            label = { Text("Duration (mm:ss or minutes, optional)") },
                            isError = durationInput.isNotBlank() && parseDurationToSecondsW(durationInput) == null,
                            supportingText = { if (durationInput.isNotBlank() && parseDurationToSecondsW(durationInput) == null) Text("Enter minutes or mm:ss.") },
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Text),
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }

                    // Add exercise: favourites + recents above search.
                    OutlinedTextField(
                        value = query, onValueChange = { query = it }, enabled = !editorLocked,
                        label = { Text("Search exercises to add") }, singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    fun toggleFav(name: String, mt: String, catalogId: String?) {
                        scope.launch { favs = ExerciseFavourites.toggle(context, FavouriteExercise(name, mt, catalogId)) }
                    }
                    if (query.isBlank()) {
                        if (favs.isNotEmpty()) {
                            MutedText("Favourites")
                            favs.forEach { f ->
                                ExercisePickRow(
                                    name = f.name,
                                    subtitle = measurementTypeLabelW(f.measurementType),
                                    starred = true,
                                    onPick = { addExercise(f.catalogItemId, f.name, f.measurementType) },
                                    onStar = { toggleFav(f.name, f.measurementType, f.catalogItemId) },
                                )
                            }
                        }
                        val recentRows = recents.filter { !isFav(it.name) }
                        if (recentRows.isNotEmpty()) {
                            MutedText("Recent")
                            recentRows.forEach { r ->
                                ExercisePickRow(
                                    name = r.name,
                                    subtitle = measurementTypeLabelW(r.measurement_type),
                                    starred = false,
                                    onPick = { addExercise(r.catalog_item_id, r.name, r.measurement_type) },
                                    onStar = { toggleFav(r.name, r.measurement_type, r.catalog_item_id) },
                                )
                            }
                        }
                    } else {
                        Column(Modifier.heightIn(max = 260.dp).verticalScroll(rememberScrollState())) {
                            CatalogueSearchNotice(catalogueSearch)
                            results.forEach { item ->
                                ExercisePickRow(
                                    name = item.name,
                                    subtitle = buildString {
                                        append(item.category)
                                        item.equipment?.let { append(" · $it") }
                                    },
                                    starred = isFav(item.name),
                                    onPick = { addExercise(item.id, item.name, item.measurement_type) },
                                    onStar = { toggleFav(item.name, item.measurement_type, item.id) },
                                )
                            }
                            // Free text once the catalogue has ANSWERED this query — never on a failed
                            // or unanswered read, where it would stand in for a catalogue exercise the
                            // read could not show. Known offline it is the only way to add one, and
                            // `addExercise` drops the catalogue id there anyway.
                            if (offline || catalogueSearch.answered(query)) {
                                TextButton(enabled = !editorLocked, onClick = { customName = query.trim() }) {
                                    Text("Add \"${query.trim()}\" as custom")
                                }
                            }
                            CatalogueScopeNote(catalogueSearch, query)
                        }
                    }

                    OutlinedTextField(
                        value = notes, onValueChange = { notes = it }, enabled = !editorLocked,
                        label = { Text("Notes (optional)") }, singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )

                    // Routine actions (new workouts only): save as new, or push the changes
                    // back into the routine this session was started from.
                    if (!offline && isDraftable && exercises.isNotEmpty()) {
                        if (startedFromRoutine != null) {
                            OutlinedButton(
                                enabled = !busy && !editorLocked && !invalidNumbers(),
                                onClick = { replaceRoutine(startedFromRoutine) {} },
                                modifier = Modifier.fillMaxWidth(),
                            ) { Text("Update routine “${startedFromRoutine.name}”") }
                        }
                        OutlinedButton(
                            enabled = !busy && !editorLocked && !invalidNumbers() && title.isNotBlank(),
                            onClick = {
                                if (!busy && !editorLocked && !invalidNumbers()) {
                                    saveError = null
                                    // Its own keyed attempt: a lost answer never re-logs the workout.
                                    routineWrite.runKeyed(repo, familyId, memberId, "workout-routines", routineCreateBody(title.trim()),
                                        write = { frozen -> repo.api.createRoutine(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                                        onSuccess = { onRoutineSaved() })
                                }
                            },
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Text(
                                if (title.isBlank()) "Name the workout to save as routine"
                                else if (startedFromRoutine != null) "Save as new routine"
                                else "Save as routine",
                            )
                        }
                    }
                }
                } // LocalWorkoutEditorLocked
            }
            }
        }
    }

    // A captured workout restored from its draft (crash / reopen): its first send goes through the
    // canonical attempt with the draft's key; an in-session failure uses the presenter's Retry.
    if (submissionBody != null && saveError != null && sessionWrite.snapshot == null) {
        ConfirmDialog(
            title = "Retry captured workout",
            body = "$saveError The captured values are kept unchanged so retrying cannot create a duplicate.",
            confirmLabel = "Retry save",
            busy = busy,
            onConfirm = { saveSession() },
            dismissLabel = "Close",
            onDismiss = onDismiss,
        )
    }

    // Back/✕ while dirty → keep training, park the draft for later, or discard.
    if (confirmDiscard) {
        if (isDraftable) {
            // Three real outcomes here — keep training (inert), discard (destructive), resume
            // later (a SECOND, non-destructive advancing action) — don't fit ConfirmDialog's
            // confirm+cancel shape: its cancel slot doubles as the implicit outside-tap/back
            // dismiss, so it can't also carry a distinct "leave, but keep the draft" action
            // without changing what an accidental dismiss does. Left hand-rolled (partial —
            // see notes/K5.md; would need a third slot on design/ConfirmDialog.kt, outside this
            // package's file ownership).
            AlertDialog(
                onDismissRequest = { confirmDiscard = false },
                title = { Text("Discard workout?") },
                text = { MutedText("Leaving keeps a draft you can resume from the Exercise screen.") },
                confirmButton = {
                    TextButton(onClick = { confirmDiscard = false }) { Text("Keep training") }
                },
                dismissButton = {
                    Row(horizontalArrangement = Arrangement.spacedBy(Space.titleToIntro)) {
                        TextButton(onClick = { confirmDiscard = false; closeNow(clearDraft = true) }) {
                            Text("Discard workout")
                        }
                        TextButton(onClick = { confirmDiscard = false; closeNow(clearDraft = false) }) {
                            Text("Resume later")
                        }
                    }
                },
            )
        } else {
            // Editing an existing workout/routine has no draft to park, so this is a clean
            // two-outcome confirm.
            val label = if (routineEdit != null) "Discard changes" else "Discard workout"
            ConfirmDialog(
                title = "$label?",
                body = "Your changes haven't been saved.",
                confirmLabel = label,
                destructive = true,
                dismissLabel = "Keep training",
                onConfirm = { confirmDiscard = false; closeNow(clearDraft = true) },
                onDismiss = { confirmDiscard = false },
            )
        }
    }

    if (cleanupOpen) replacementCreated?.let { (originalId, createdId) ->
        FormDialog(
            onDismissRequest = {},
            title = { Text("Replacement saved; original remains") },
            text = { Text("$replacementName was saved, but the original routine could not be removed. Retry removes only the original; it does not create another copy.") },
            confirmButton = {
                // The canonical Retry: the keyed create replays the same copy, then the delete runs.
                TextButton(enabled = !replaceWrite.busy, onClick = { replaceWrite.retry() }) {
                    Text(if (replaceWrite.busy) "Removing original…" else "Retry cleanup")
                }
            },
            dismissButton = {
                TextButton(enabled = !replaceWrite.busy, onClick = {
                    replacementTargets[originalId] = createdId
                    replaceWrite.clear()
                    replacementCreated = null
                    cleanupOpen = false
                    onRoutineSaved()
                    replacementDone()
                }) { Text("Keep both routines") }
            },
        )
    }

    // Finish → summary before anything is written; "Done" saves (retry stays here on
    // failure, with everything intact).
    if (summaryOpen) {
        // The weekly before→after line only applies when this session lands in the CURRENT
        // ISO week — a backdated log doesn't move this week's ring.
        val summaryOn = existing?.performed_on ?: day
        val summaryWeek = startOfWeekW(today())
        WorkoutFinishSummary(
            live = live,
            elapsedSec = if (live) clockSeconds(nowMs) else null,
            durationInput = editedSeconds?.let(::formatMmSsW) ?: durationInput,
            onRealLengthChange = if (askRealLength(nowMs)) { text -> durationInput = filterDurationInput(text) } else null,
            captured = heldBody() != null,
            exercises = exercises,
            system = system,
            priorPRsFor = ::priorPRsFor,
            weekMinutesBefore = weekMinutesBefore,
            weekMinutesTarget = weekMinutesTarget,
            // An edited workout is already in the week's total, and without history that total is unknown.
            weekCounts = existing == null && historyAvailable && summaryOn >= summaryWeek && summaryOn <= addDaysW(summaryWeek, 6),
            busy = busy,
            error = saveError,
            write = sessionWrite,
            onDone = { saveSession() },
            onBack = { summaryOpen = false },
        )
    }

    // Free-text exercise: ask the measurement type + muscle, optionally save to the
    // family catalog, then log with the created item.
    customName?.let { pendingName ->
        val customWrite = rememberFormWrite(listOf(repo, familyId, memberId, pendingName))
        CustomExerciseDialog(
            name = pendingName,
            write = customWrite,
            onDismiss = { if (!customWrite.busy) customName = null },
            onAdd = { mt, muscle, save ->
                if (!customWrite.busy) {
                    if (offline || !save) {
                        addExercise(null, pendingName, mt)
                        customName = null
                    } else {
                        val request = ExerciseCatalogItemOut(id = "", name = pendingName,
                            measurement_type = mt, category = "strength",
                            primary_muscles = listOfNotNull(muscle), is_custom = true)
                        // One keyed catalogue create: a lost answer keeps the choices locked with
                        // Retry of the same key; the server replays the saved exercise.
                        customWrite.runKeyed(repo, familyId, memberId, "exercise-catalog", request,
                            write = { frozen -> repo.api.createExercise(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                            onSuccess = { created ->
                                addExercise(created.id, pendingName, mt)
                                customName = null
                            })
                    }
                }
            },
        )
    }

    if (readinessDef != null) {
        PersistedAssessmentDialog(
            visible = takeReadiness,
            repo = repo, fid = familyId, memberId = memberId,
            catalog = listOf(readinessDef), defaultKey = "readiness_checkin",
            onDismiss = { takeReadiness = false },
            onSaved = { takeReadiness = false; readinessRefresh++ },
        )
    }

}

// Set-type tap-cycle order + compact chip letters (Android gains the control).
private val SET_TYPE_CYCLE = listOf("warmup", "working", "drop", "failure", "amrap")
private val SET_TYPE_LETTERS = mapOf(
    "warmup" to "WU", "working" to "W", "drop" to "D", "failure" to "F", "amrap" to "A",
)

private fun nextSetType(current: String): String {
    val i = SET_TYPE_CYCLE.indexOf(current)
    return SET_TYPE_CYCLE[(i + 1).mod(SET_TYPE_CYCLE.size)]
}

// Superset edge colours — rotate a small palette per group.
private val SUPERSET_TONES = listOf(Tone.TEAL, Tone.PLUM, Tone.OCHRE, Tone.STEEL)

fun measurementTypeLabelW(mt: String): String = when (mt) {
    "weight_reps" -> "Weight × reps"
    "bodyweight_reps" -> "Bodyweight reps"
    "weighted_bodyweight" -> "Weighted bodyweight"
    "assisted_bodyweight" -> "Assisted bodyweight"
    "reps_only" -> "Reps"
    "duration" -> "Duration"
    "distance_duration" -> "Distance + duration"
    else -> mt.replace('_', ' ')
}

/** The compact "80×8" ghost of the same set number last session (weights display-unit). */
private fun ghostText(prev: WorkoutSetDto, system: String): String {
    val parts = mutableListOf<String>()
    prev.weight?.takeIf { it > 0 }?.let { parts.add(formatDecimalInput(kgToDisplayWeight(it, system))) }
    prev.reps?.takeIf { it > 0 }?.let { parts.add(it.toString()) }
    if (parts.size == 2) return parts.joinToString("×")
    prev.distance_m?.takeIf { it > 0 }?.let { return formatDistanceW(it) }
    prev.duration_seconds?.takeIf { it > 0 }?.let { return formatMmSsW(it) }
    return parts.firstOrNull() ?: ""
}

@Composable
private fun ExerciseEditor(
    ex: EditExercise,
    system: String,
    live: Boolean,
    effortMode: String,
    prevSets: List<WorkoutSetDto>?,
    priorPRs: ExercisePRsK,
    defaultCompleted: Boolean,
    onRemove: () -> Unit,
    onSetCompleted: (EditSet) -> Unit,
) {
    val group = ex.supersetGroup
    val groupTone = group?.let { SUPERSET_TONES[(it - 1).mod(SUPERSET_TONES.size)] }
    Row(Modifier.fillMaxWidth()) {
        // Shared left-edge colour marks the members of a superset group.
        if (groupTone != null) {
            Box(
                Modifier
                    .width(4.dp)
                    .heightIn(min = 48.dp)
                    .clip(RoundedCornerShape(2.dp))
                    .background(toneColor(groupTone))
                    .semantics { contentDescription = "Superset ${supersetLetter(group)}" },
            )
            Spacer(Modifier.width(Space.barSides))
        }
        Column(Modifier.weight(1f)) {
            SectionCard(ex.name) {
                if (group != null) {
                    Text(
                        "Superset ${supersetLetter(group)}",
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.SemiBold,
                        color = groupTone?.let { toneColor(it) } ?: MaterialTheme.colorScheme.primary,
                    )
                }
                // Double-progression suggestion — dismissible, weight_reps only.
                val hint = remember(prevSets, system) {
                    if (ex.measurementType == "weight_reps") progressionHint(prevSets.orEmpty(), system) else null
                }
                if (hint != null && !ex.hintDismissed) {
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            progressionHintText(hint, system),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.weight(1f),
                        )
                        IconButton(onClick = { ex.hintDismissed = true }, enabled = !LocalWorkoutEditorLocked.current) {
                            Icon(Icons.Outlined.Close, contentDescription = "Dismiss the progression suggestion")
                        }
                    }
                }
                // Per-exercise rest target — completing a set auto-starts the countdown.
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                    Text("Rest (sec)", style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
                    OutlinedTextField(
                        value = ex.restSeconds,
                        onValueChange = { ex.restSeconds = it },
                        enabled = !LocalWorkoutEditorLocked.current,
                        singleLine = true,
                        isError = ex.restSeconds.isNotBlank() && ex.restSeconds.toIntOrNull() == null,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        modifier = Modifier.width(96.dp),
                    )
                }
                // One-tap warm-up ladder above the working sets.
                if (isStrengthW(ex.measurementType)) {
                    TextButton(enabled = !LocalWorkoutEditorLocked.current, onClick = {
                        val workingKg = ex.sets.filter { it.setType == "working" }
                            .mapNotNull { parseNumW(it.weight)?.let { v -> displayWeightToKg(v, system) } }
                            .maxOrNull()
                        if (workingKg != null && workingKg > 0) {
                            warmupLadder(workingKg, system).asReversed().forEach { step ->
                                ex.sets.add(
                                    0,
                                    EditSet(
                                        setType = "warmup",
                                        completed = false,
                                        weight = formatDecimalInput(kgToDisplayWeight(step.weightKg, system)),
                                        reps = step.reps.toString(),
                                    ),
                                )
                            }
                        }
                    }) { Text("Add warm-up sets") }
                }
                val fields = setFieldsW(ex.measurementType)
                ex.sets.forEachIndexed { si, s ->
                    SetRow(
                        s = s,
                        index = si,
                        fields = fields,
                        system = system,
                        effortMode = effortMode,
                        strength = isStrengthW(ex.measurementType),
                        ghost = prevSets?.getOrNull(si),
                        priorPRs = priorPRs,
                        onDelete = { ex.sets.removeAt(si) },
                        onCompleted = { onSetCompleted(s) },
                    )
                }
                TextButton(enabled = !LocalWorkoutEditorLocked.current, onClick = {
                    val seed = ex.sets.lastOrNull()
                    ex.sets.add(
                        EditSet(
                            completed = if (live) false else defaultCompleted,
                            weight = seed?.weight ?: "",
                            reps = seed?.reps ?: "",
                            distanceKm = seed?.distanceKm ?: "",
                            durationMin = seed?.durationMin ?: "",
                        ),
                        // (a freshly added set starts with no RPE)
                    )
                }) { Text("+ Add set") }
                OutlinedButton(onClick = onRemove, enabled = !LocalWorkoutEditorLocked.current, modifier = Modifier.fillMaxWidth()) { Text("Remove exercise") }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
        }
    }
}

private fun supersetLetter(group: Int): String = ('A' + (group - 1).mod(26)).toString()

/** True while one of the editor's keyed writes is in flight or unresolved — the
 *  set rows lock so what Retry resends is what the editor shows. */
private val LocalWorkoutEditorLocked = androidx.compose.runtime.staticCompositionLocalOf { false }

/** One set per row: [type cycle chip][prev ghost][fields][✓ 48dp][…]. */
@Composable
private fun SetRow(
    s: EditSet,
    index: Int,
    fields: Set<String>,
    system: String,
    effortMode: String,
    strength: Boolean,
    ghost: WorkoutSetDto?,
    priorPRs: ExercisePRsK,
    onDelete: () -> Unit,
    onCompleted: () -> Unit,
) {
    fun adoptGhost() {
        val prev = ghost ?: return
        if (s.weight.isBlank() && prev.weight != null) s.weight = formatDecimalInput(kgToDisplayWeight(prev.weight, system))
        if (s.reps.isBlank() && prev.reps != null) s.reps = prev.reps.toString()
        if (s.distanceKm.isBlank() && prev.distance_m != null) s.distanceKm = formatDecimalInput(prev.distance_m / 1000)
        if (s.durationMin.isBlank() && prev.duration_seconds != null) s.durationMin = formatMmSsW(prev.duration_seconds)
    }
    Row(
        Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.barSides),
    ) {
        // Type cycle chip — tap advances warmup → working → drop → failure → amrap.
        val locked = LocalWorkoutEditorLocked.current
        TextButton(
            onClick = { s.setType = nextSetType(s.setType) },
            enabled = !locked,
            modifier = Modifier
                .width(Space.hitTarget)
                .semantics { contentDescription = "Set ${index + 1} type: ${s.setType} — tap to change" },
        ) {
            Text(SET_TYPE_LETTERS[s.setType] ?: "W", fontWeight = FontWeight.SemiBold)
        }
        // Ghost of the same set last session — adopted on ✓ when the row is empty.
        ghost?.let { g ->
            val text = ghostText(g, system)
            if (text.isNotBlank()) {
                Text(
                    text,
                    style = MaterialTheme.typography.labelSmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.width(56.dp),
                )
            }
        }
        if (fields.contains("weight")) {
            SetNumField(weightUnitW(system), s.weight, Modifier.weight(1f)) { s.weight = it }
        }
        if (fields.contains("reps")) {
            // Reps closes the weight→reps IME chain (Done); weight advances with Next.
            SetNumField("reps", s.reps, Modifier.weight(1f), imeNext = false) { s.reps = it }
        }
        if (fields.contains("distance")) {
            SetNumField("km", s.distanceKm, Modifier.weight(1f)) { s.distanceKm = it }
        }
        if (fields.contains("duration")) {
            SetNumField("mm:ss", s.durationMin, Modifier.weight(1f), imeNext = false, duration = true) { s.durationMin = it }
        }
        // Quiet PR badge — this completed set beats a prior best (no confetti).
        val prBadges = if (s.completed) setPrBadges(s.toDto(system), priorPRs) else emptyList()
        if (prBadges.isNotEmpty()) {
            Text(
                "PR",
                style = MaterialTheme.typography.labelSmall,
                fontWeight = FontWeight.SemiBold,
                color = MaterialTheme.colorScheme.tertiary,
                modifier = Modifier.semantics { contentDescription = prBadges.joinToString(", ") },
            )
        }
        // Big 48dp completion target: ✓ on an empty row adopts the ghost first,
        // then runs the completion chain (haptic → PR → superset partner → rest).
        Box(Modifier.size(48.dp), contentAlignment = Alignment.Center) {
            Checkbox(
                checked = s.completed,
                enabled = !locked,
                onCheckedChange = { done ->
                    if (done) adoptGhost()
                    s.completed = done
                    if (done) onCompleted()
                },
                modifier = Modifier.semantics {
                    contentDescription =
                        if (s.completed) "Mark set ${index + 1} incomplete" else "Complete set ${index + 1}"
                },
            )
        }
        IconButton(onClick = { s.expanded = !s.expanded }, enabled = !locked) {
            Icon(Icons.Outlined.MoreHoriz, contentDescription = "More options for set ${index + 1}")
        }
    }
    if (fields.contains("weight") || fields.contains("distance") || (s.expanded && (strength || fields.contains("reps")))) {
        DecimalGroupHint()
    }
    // Live pace for distance+duration sets.
    if (fields.contains("distance") && fields.contains("duration")) {
        val m = parseNumW(s.distanceKm)?.times(1000)
        val secs = parseDurationToSecondsW(s.durationMin)
        if (m != null && m > 0 && secs != null && secs > 0) {
            MutedText("Pace ${formatPaceForSystem(m, secs, system)}")
        }
    }
    if (s.expanded) {
        Row(
            Modifier.fillMaxWidth().padding(start = Space.hitTarget),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.barSides),
        ) {
            if (strength || fields.contains("reps")) {
                if (effortMode == "rir") {
                    SetNumField("RIR", s.rir, Modifier.weight(1f)) { s.rir = it }
                    SetNumField("RPE", s.rpe, Modifier.weight(1f), imeNext = false) { s.rpe = it }
                } else {
                    SetNumField("RPE", s.rpe, Modifier.weight(1f)) { s.rpe = it }
                    SetNumField("RIR", s.rir, Modifier.weight(1f), imeNext = false) { s.rir = it }
                }
            }
            TextButton(onClick = onDelete, enabled = !LocalWorkoutEditorLocked.current) { Text("Delete set") }
        }
        // Plate maths for the entered weight.
        if (strength) {
            val kg = parseNumW(s.weight)?.let { displayWeightToKg(it, system) }
            if (kg != null && kg > 0) {
                val pb = plateBreakdown(kg, system)
                MutedText(
                    if (pb.perSide.isEmpty()) {
                        "At or below the empty bar (${trimW(pb.bar)} ${pb.unit})"
                    } else {
                        "Plates/side: " + pb.perSide.joinToString(" · ") { trimW(it) } + " ${pb.unit}" +
                            (if (pb.remainder > 0) " · +${trimW(pb.remainder)} ${pb.unit} not loadable" else "")
                    },
                )
            }
        }
    }
}

/** Decimal keyboard + Next-chaining + select-all-on-focus numeric set field.
 *  `duration = true` (the "mm:ss" fields) switches to a text keyboard — Decimal keypads have
 *  no ':' key, so mm:ss was untypeable. Raw drafts remain intact until validation. */
@Composable
private fun SetNumField(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
    imeNext: Boolean = true,
    duration: Boolean = false,
    onChange: (String) -> Unit,
) {
    if (!duration && label !in listOf("reps", "RIR")) {
        DecimalField(value, label, { raw, _ -> onChange(raw) }, modifier = modifier,
            enabled = !LocalWorkoutEditorLocked.current,
            compact = true, selectAllOnFocus = true, showHint = false,
            error = if (value.isNotBlank() && parseNumber(value) == null) "Enter a number." else null,
            imeAction = if (imeNext) ImeAction.Next else ImeAction.Done)
        return
    }
    val invalid = value.isNotBlank() && if (duration) parseDurationToSecondsW(value) == null else value.toIntOrNull() == null
    var tf by remember { mutableStateOf(TextFieldValue(value)) }
    // External updates (ghost adoption, warm-up inserts) flow back into the field.
    if (tf.text != value) tf = tf.copy(text = value)
    OutlinedTextField(
        value = tf,
        onValueChange = {
            val next = it
            tf = next
            onChange(next.text)
        },
        label = { Text(label) },
        enabled = !LocalWorkoutEditorLocked.current,
        isError = invalid,
        supportingText = if (invalid) ({ Text(if (duration) "Enter minutes or mm:ss." else "Enter a whole number.") }) else null,
        singleLine = true,
        keyboardOptions = KeyboardOptions(
            keyboardType = if (duration) KeyboardType.Text else KeyboardType.Number,
            imeAction = if (imeNext) ImeAction.Next else ImeAction.Done,
        ),
        modifier = modifier.onFocusChanged { state ->
            // Prefilled values select-all on focus so typing replaces them.
            if (state.isFocused && tf.text.isNotEmpty()) {
                tf = tf.copy(selection = TextRange(0, tf.text.length))
            }
        },
    )
}

/** A picker row for favourites/recents/search results, with a star toggle. */
@Composable
private fun ExercisePickRow(
    name: String,
    subtitle: String,
    starred: Boolean,
    onPick: () -> Unit,
    onStar: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().clickable(enabled = !LocalWorkoutEditorLocked.current, onClick = onPick).padding(vertical = Space.barSides),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap),
    ) {
        Column(Modifier.weight(1f)) {
            Text(name, style = MaterialTheme.typography.bodyLarge)
            if (subtitle.isNotBlank()) MutedText(subtitle)
        }
        IconButton(onClick = onStar) {
            Icon(
                if (starred) Icons.Outlined.Star else Icons.Outlined.StarBorder,
                contentDescription = if (starred) "Remove $name from favourites" else "Add $name to favourites",
                tint = if (starred) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

/** The measurement-type / muscle / save-to-catalog step for a free-text exercise. */
@Composable
private fun CustomExerciseDialog(
    name: String,
    onDismiss: () -> Unit,
    onAdd: (measurementType: String, primaryMuscle: String?, save: Boolean) -> Unit,
    /** The catalogue create's canonical keyed attempt. */
    write: FormWriteState,
) {
    val saving = write.editsLocked
    var mt by remember { mutableStateOf("weight_reps") }
    var muscle by remember { mutableStateOf("") }
    val offline = OfflineState.offline
    var save by remember { mutableStateOf(!offline) }
    val close = leaveGuard(write, busy = write.busy, onDismiss = onDismiss)
    FormSheet(
        write = write,
        onDismissRequest = close,
        confirmButton = {
            Button(enabled = !saving, onClick = { onAdd(mt, muscle.ifBlank { null }, save) }) { Text(if (write.busy) "Saving…" else "Add") }
        },
        dismissButton = { TextButton(enabled = !write.busy, onClick = close) { Text("Cancel") } },
        title = { Text("Add “$name”") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                FormActionMessage(write.error, onRetry = write.retryAction, failureRevision = write.failureRevision,
                    onStartNewAfterReview = write.startNewAction)
                MutedText("How is it measured?")
                ChipRow(
                    options = listOf(
                        "weight_reps" to "Weight × reps",
                        "reps_only" to "Reps",
                        "duration" to "Duration",
                        "distance_duration" to "Distance + duration",
                    ),
                    selected = mt,
                    onSelect = { if (!saving) mt = it },
                enabled = !saving,)
                SearchablePickerField(
                    "Primary muscle (optional)",
                    options = listOf("" to "None") + MUSCLE_LANDMARKS.keys.map {
                        it to it.replace('_', ' ').replaceFirstChar { c -> c.uppercase() }
                    },
                    value = muscle,
                    onPick = { if (!saving) muscle = it },
                enabled = !saving,)
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap),
                ) {
                    Switch(checked = save && !offline, enabled = !saving && !offline, onCheckedChange = { save = it })
                    MutedText("Save to my exercises")
                }
                if (offline) MutedText("Catalog changes need a connection. This exercise will be saved in your workout.")
            }
        },
    )
}

// TWIN: iOS WorkoutEditor.swift; web WorkoutFinishSummary keeps the same exact seconds.
internal fun workoutFinishSecondsW(elapsedSec: Long?, durationInput: String, setSeconds: Int): Double =
    elapsedSec?.toDouble() ?: parseDurationToSecondsW(durationInput)?.toDouble() ?: setSeconds.toDouble()

/** Pre-save finish summary: nothing writes until "Done"; a failed save keeps
 *  everything and swaps the button to Retry. */
@Composable
private fun WorkoutFinishSummary(
    live: Boolean,
    elapsedSec: Long?,
    durationInput: String,
    // Set when a live clock ran on: the real length must be entered before Done.
    onRealLengthChange: ((String) -> Unit)?,
    // Already captured: Retry resends exactly that, so the length can't change any more.
    captured: Boolean,
    exercises: List<EditExercise>,
    system: String,
    priorPRsFor: (String) -> ExercisePRsK,
    weekMinutesBefore: Double,
    weekMinutesTarget: Int,
    // False when the session's day falls outside the current ISO week — the weekly
    // before→after line would be a lie for a backdated log.
    weekCounts: Boolean = true,
    busy: Boolean,
    error: String?,
    /** The workout's canonical keyed attempt — its presenter carries Retry. */
    write: FormWriteState,
    onDone: () -> Unit,
    onBack: () -> Unit,
) {
    val dtos = exercises.map { ex -> ex.name to ex.sets.map { it.toDto(system) } }
    val completed = dtos.sumOf { (_, sets) -> sets.count { it.completed } }
    val volumeKg = dtos.sumOf { (_, sets) ->
        sets.sumOf { st ->
            if (st.completed && st.set_type != "warmup" && (st.weight ?: 0.0) > 0 && (st.reps ?: 0) > 0) {
                st.weight!! * st.reps!!
            } else {
                0.0
            }
        }
    }
    val distanceM = dtos.sumOf { (_, sets) -> sets.sumOf { if (it.completed) (it.distance_m ?: 0.0) else 0.0 } }
    val setSeconds = dtos.sumOf { (_, sets) -> sets.sumOf { if (it.completed) (it.duration_seconds ?: 0) else 0 } }
    val realLength = if (onRealLengthChange != null && elapsedSec != null) liveWorkoutSeconds(elapsedSec, durationInput) else null
    val lengthMissing = onRealLengthChange != null && realLength == null
    val durationSeconds = if (onRealLengthChange != null) (realLength ?: 0L).toDouble()
        else workoutFinishSecondsW(elapsedSec, durationInput, setSeconds)
    val durationMin = durationSeconds / 60.0
    val prLines = dtos.flatMap { (name, sets) ->
        val prior = priorPRsFor(name)
        sets.filter { it.completed }
            .flatMap { st -> setPrBadges(st, prior).map { "$name — $it" } }
            .distinct()
    }
    // FormDialog: a text field in a wrap-content AlertDialog remeasures without end.
    FormSheet(
        busy = busy, asksToDiscard = false,
        onDismissRequest = { if (!busy) onBack() },
        confirmButton = {
            Button(enabled = !busy && !write.editsLocked && !lengthMissing, onClick = onDone) {
                Text(if (busy || write.busy) "Saving…" else if (error != null) "Retry save" else "Done")
            }
        },
        dismissButton = { TextButton(enabled = !busy && !write.busy, onClick = onBack) { Text("Keep editing") } },
        title = { Text(if (live) "Workout complete" else "Ready to log") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(Space.barSides)) {
                error?.let {
                    WriteError(it)
                }
                FormActionMessage(write.error, onRetry = write.retryAction, failureRevision = write.failureRevision,
                    onStartNewAfterReview = write.startNewAction)
                if (onRealLengthChange != null && elapsedSec != null) {
                    val invalid = lengthMissing && durationInput.isNotBlank()
                    Text(realLengthPrompt(elapsedSec))
                    OutlinedTextField(
                        value = durationInput,
                        onValueChange = onRealLengthChange,
                        enabled = !busy && !write.editsLocked && !captured,
                        label = { Text("Workout length (h:mm or minutes)") },
                        isError = invalid,
                        supportingText = { if (invalid) Text(REAL_LENGTH_ERROR) },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Text),
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                if (durationMin > 0) StatRow("Duration", formatDurationW(durationSeconds))
                StatRow("Exercises", "${exercises.size}")
                StatRow("Completed sets", "$completed")
                if (volumeKg > 0) StatRow("Volume", formatVolumeW(volumeKg, system))
                if (distanceM > 0) StatRow("Distance", formatDistanceW(distanceM))
                if (prLines.isNotEmpty()) {
                    Text("PRs earned", style = MaterialTheme.typography.labelSmall, fontWeight = FontWeight.SemiBold)
                    prLines.forEach { MutedText(it) }
                }
                if (durationMin > 0 && weekCounts) {
                    StatRow(
                        "Week",
                        "${Math.round(weekMinutesBefore)} → ${Math.round(weekMinutesBefore + durationMin)} of $weekMinutesTarget min",
                    )
                }
            }
        },
    )
}

@Composable
private fun NumWField(label: String, value: String, enabled: Boolean = true, onChange: (String) -> Unit) {
    OutlinedTextField(
        value = value,
        enabled = enabled,
        onValueChange = onChange,
        label = { Text(label) },
        singleLine = true,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
        modifier = Modifier.fillMaxWidth(),
    )
}

// --- workout math + labels (Kotlin port of web/src/lib/workouts.ts) -------

// TWIN: web `web/src/lib/workouts.ts` `ACTIVITY_LABELS` — keep the keys identical.
private val ACTIVITY_OPTIONS = listOf(
    "strength_training" to "Strength / resistance",
    "bodyweight" to "Bodyweight / calisthenics",
    "crossfit" to "CrossFit / WOD",
    "functional" to "Functional",
    "hiit" to "HIIT",
    "cardio" to "Cardio / aerobic",
    "running" to "Running",
    "walking" to "Walking",
    "cycling" to "Cycling",
    "swimming" to "Swimming",
    "rowing" to "Rowing",
    "yoga" to "Yoga",
    "pilates" to "Pilates",
    "stretching" to "Stretching",
    "mobility" to "Mobility",
    "mixed" to "Mixed",
    "sport" to "Sport",
    "other" to "Other",
)

fun activityLabelW(t: String): String =
    ACTIVITY_OPTIONS.firstOrNull { it.first == t }?.second ?: t.replace('_', ' ')

/** The workout activity vocabulary (key → label) for pickers outside this file — the voice
 *  card's activity picker. Twin: iOS `ACTIVITY_OPTIONS` (ExerciseCards.swift). */
internal fun activityOptionsW(): List<Pair<String, String>> = ACTIVITY_OPTIONS

// --- exercise "views" (the nav hub sub-pages) ------------------------------
// TWIN: web `web/src/lib/workouts.ts` `activityView`/`EXERCISE_VIEWS`/`defaultActivityForView` —
// keep the mapping identical. Every activity_type maps to exactly one view; "overview" spans all.
val EXERCISE_VIEWS = listOf(
    "overview" to "Overview",
    "strength" to "Strength",
    "cardio" to "Cardio",
    "classes" to "Classes",
    "sport" to "Sport & other",
)
private val CARDIO_ACTIVITIES = setOf("cardio", "running", "walking", "cycling", "swimming", "rowing", "hiit")
private val CLASS_ACTIVITIES = setOf("yoga", "pilates", "stretching", "mobility")
private val SPORT_ACTIVITIES = setOf("sport", "mixed", "other")

/** Which type view a session/routine's activity_type belongs to (else "strength" catch-all). */
fun activityView(activityType: String?): String = when ((activityType ?: "").lowercase()) {
    in CARDIO_ACTIVITIES -> "cardio"
    in CLASS_ACTIVITIES -> "classes"
    in SPORT_ACTIVITIES -> "sport"
    else -> "strength"
}

/** Default activity_type to pre-fill the logger with for a given view. */
fun defaultActivityForView(view: String): String = when (view) {
    "cardio" -> "cardio"
    "classes" -> "yoga"
    "sport" -> "sport"
    else -> "strength_training"
}

private fun isStrengthW(mt: String): Boolean =
    mt == "weight_reps" || mt == "weighted_bodyweight" || mt == "assisted_bodyweight"

private fun setFieldsW(mt: String): Set<String> = when (mt) {
    "weight_reps", "weighted_bodyweight", "assisted_bodyweight" -> setOf("weight", "reps")
    "bodyweight_reps", "reps_only" -> setOf("reps")
    "duration" -> setOf("duration")
    "distance_duration" -> setOf("distance", "duration")
    else -> setOf("weight", "reps")
}

private fun isCounted(s: WorkoutSetDto): Boolean = s.completed && s.set_type != "warmup"

private fun setVolume(s: WorkoutSetDto): Double {
    if (!isCounted(s)) return 0.0
    val w = s.weight ?: 0.0
    val r = (s.reps ?: 0).toDouble()
    return if (w > 0 && r > 0) w * r else 0.0
}

fun sessionVolume(s: WorkoutSessionOut): Double =
    s.exercises.sumOf { ex -> ex.sets.sumOf { setVolume(it) } }

private fun countedSets(s: WorkoutSessionOut): Int =
    s.exercises.sumOf { ex -> ex.sets.count { isCounted(it) } }

/** Exact seconds: route (including zero) → Strava duration (including zero) → positive
 * span → positive explicit duration → completed sets. TWIN: web workouts.ts / iOS
 * ExerciseCards.swift sessionDurationSecondsK; report_share.py duration_seconds.
 * Naive timestamps are UTC; truncate each instant to milliseconds before subtraction.
 * The minutes-to-seconds conversion is normalised to whole milliseconds. */
fun sessionDurationSecondsK(
    startedAt: String?,
    endedAt: String?,
    durationMin: Double?,
    completedSetSeconds: Int,
    source: String = "manual",
    movingSeconds: Int? = null,
): Double {
    if (movingSeconds != null && movingSeconds >= 0) return movingSeconds.toDouble()
    val explicit = durationMin?.takeIf { it >= 0 && (it * 60000.0).isFinite() }
        ?.let { Math.round(it * 60000.0) / 1000.0 }
    if (source == "strava" && explicit != null && explicit >= 0) return explicit
    fun instant(value: String?) = value?.let {
        runCatching { java.time.OffsetDateTime.parse(it).toInstant() }
            .recoverCatching { _ -> java.time.LocalDateTime.parse(it).toInstant(java.time.ZoneOffset.UTC) }
            .getOrNull()?.truncatedTo(java.time.temporal.ChronoUnit.MILLIS)
    }
    val start = instant(startedAt)
    val end = instant(endedAt)
    if (start != null && end != null) {
        val span = java.time.Duration.between(start, end)
        val seconds = span.seconds + span.nano / 1_000_000_000.0
        if (seconds.isFinite() && seconds > 0) return seconds
    }
    if (explicit != null && explicit > 0) return explicit
    return completedSetSeconds.coerceAtLeast(0).toDouble()
}

fun sessionDurationMinutesK(
    startedAt: String?, endedAt: String?, durationMin: Double?, completedSetSeconds: Int,
    source: String = "manual", movingSeconds: Int? = null,
): Double = sessionDurationSecondsK(startedAt, endedAt, durationMin, completedSetSeconds, source, movingSeconds) / 60.0

// TWIN: web workouts.ts / iOS ExerciseCards.swift movingTimeLabel.
fun movingTimeLabel(source: String, durationMin: Double?): String =
    if (source == "strava" && durationMin != null && (durationMin * 60).isFinite() && durationMin >= 0) "Moving" else "Moving (estimated)"

fun sessionDurationSeconds(s: WorkoutSessionOut): Double {
    val secs = s.exercises.sumOf { ex -> ex.sets.sumOf { if (it.completed) (it.duration_seconds ?: 0).coerceAtLeast(0) else 0 } }
    return sessionDurationSecondsK(s.started_at, s.ended_at, s.duration_min, secs, s.source ?: "manual", s.moving_seconds)
}

fun sessionMinutes(s: WorkoutSessionOut): Double = sessionDurationSeconds(s) / 60.0

// Set-level distances win; GPS-imported/recorded sessions usually carry only the
// Tier-0 route summary — fall back to it (TWIN: web/iOS sessionDistanceM).
fun sessionDistanceM(s: WorkoutSessionOut): Double {
    val m = s.exercises.sumOf { ex -> ex.sets.sumOf { if (it.completed) (it.distance_m ?: 0.0) else 0.0 } }
    return if (m > 0) m else (s.total_distance_m ?: 0.0)
}

private fun estimate1RM(weight: Double, reps: Int): Double {
    if (weight <= 0 || reps <= 0) return 0.0
    if (reps == 1) return weight
    return weight * (1 + minOf(reps, 12) / 30.0)
}

// --- unit system: kg ↔ lb. Weights are STORED in kg; lb is display-only. --------
// TWIN: web `web/src/lib/workouts.ts` KG_PER_LB / plateBreakdown / warmupLadder.

const val KG_PER_LB = 0.45359237

fun weightUnitW(system: String): String = if (system == "imperial") "lb" else "kg"

/** Display value: imperial → lb rounded to 0.5; metric → kg rounded to 0.25. */
fun kgToDisplayWeight(kg: Double, system: String): Double =
    if (system == "imperial") Math.round(kg / KG_PER_LB * 2) / 2.0 else Math.round(kg * 4) / 4.0

/** TWIN: web `displayToKg` / iOS `displayWeightToKg`. Keep entered kg exact; only the
 *  lb conversion rounds to 3 dp so the same imperial input stores identical kg on each client. */
fun displayWeightToKg(v: Double, system: String): Double {
    return if (system == "imperial") Math.round(v * KG_PER_LB * 1000) / 1000.0 else v
}

/** Volume totals display-convert whole (no plate rounding) — "8400 kg" / "18519 lb". */
fun formatVolumeW(kg: Double, system: String): String =
    if (system == "imperial") "${Math.round(kg / KG_PER_LB)} lb" else "${Math.round(kg)} kg"

/** Plate maths: metric bar 20 kg, plates/side 25/20/15/10/5/2.5/1.25; imperial
 *  bar 45 lb, plates/side 45/35/25/10/5/2.5 (computed in lb). Greedy per-side breakdown +
 *  the non-loadable remainder. */
data class PlateBreakdownK(
    val unit: String,
    val bar: Double,
    val perSide: List<Double>,
    val remainder: Double,
)

fun plateBreakdown(targetKg: Double, unitSystem: String): PlateBreakdownK {
    val imperial = unitSystem == "imperial"
    val bar = if (imperial) 45.0 else 20.0
    val plates = if (imperial) listOf(45.0, 35.0, 25.0, 10.0, 5.0, 2.5) else listOf(25.0, 20.0, 15.0, 10.0, 5.0, 2.5, 1.25)
    // Canonical (web `plateBreakdown`/`platesPerSide` twin — keep identical): the kg target
    // is SNAPPED to the display grid (0.5 lb / 0.25 kg, the same grid kgToDisplayWeight
    // rounds to) BEFORE the greedy loop, so a stored kg that round-trips fractionally below
    // an entered lb weight (225 lb → 102.058 kg → 224.99938 lb) still loads exactly; the
    // greedy loop then re-rounds the running per-side remainder to 2 dp after each plate.
    val target = kgToDisplayWeight(targetKg, unitSystem)
    var side = ((target - bar) / 2).coerceAtLeast(0.0)
    val out = mutableListOf<Double>()
    for (p in plates) {
        val count = Math.floor(side / p).toInt()
        if (count > 0) {
            repeat(count) { out.add(p) }
            side = Math.round((side - count * p) * 100) / 100.0
        }
    }
    return PlateBreakdownK(if (imperial) "lb" else "kg", bar, out, side)
}

/** Warm-up ladder: bar×10, 40%×8, 60%×5, 80%×3 of the working weight (incl. bar),
 *  each rounded to the smallest plate step (2.5 kg / 5 lb); steps at/below the bar or at/above
 *  the working weight are dropped. Weights return in canonical kg. */
data class WarmupStepK(val weightKg: Double, val reps: Int)

fun warmupLadder(workingKg: Double, unitSystem: String): List<WarmupStepK> {
    if (workingKg <= 0) return emptyList()
    val imperial = unitSystem == "imperial"
    val bar = if (imperial) 45.0 else 20.0
    val step = if (imperial) 5.0 else 2.5
    val working = if (imperial) workingKg / KG_PER_LB else workingKg
    // Imperial warm-up weights round to 3 dp canonical kg (web `warmupLadder` toKg twin).
    fun toKg(v: Double) = if (imperial) Math.round(v * KG_PER_LB * 1000) / 1000.0 else v
    val out = mutableListOf<WarmupStepK>()
    if (bar < working) out.add(WarmupStepK(toKg(bar), 10))
    for ((pct, reps) in listOf(0.4 to 8, 0.6 to 5, 0.8 to 3)) {
        val w = Math.round(working * pct / step) * step
        if (w > bar && w < working) out.add(WarmupStepK(toKg(w), reps))
    }
    return out
}

// --- weekly-goal streak + training load / ACWR — twin math shared
// with the feed cards; kept here so TwinLogicTest can pin parity with the web.

/** Consecutive ISO weeks with ≥ target sessions, counting back from the current week if it
 *  already meets target, else from last week. A degenerate target falls back to the WHO-ish
 *  default of 3 (web parity). TWIN: web `weeklyGoalStreak`. */
fun weeklyGoalStreak(sessions: List<WorkoutSessionOut>, weeklyTarget: Int, todayIso: String): Int {
    val target = if (weeklyTarget > 0) weeklyTarget else 3
    val counts = sessions.groupingBy { startOfWeekW(it.performed_on) }.eachCount()
    var week = startOfWeekW(todayIso)
    if ((counts[week] ?: 0) < target) week = addDaysW(week, -7)
    var streak = 0
    while ((counts[week] ?: 0) >= target) {
        streak++
        week = addDaysW(week, -7)
    }
    return streak
}

/** Mean RPE of the completed working/failure/amrap sets; fallback 6 when none carry RPE. */
fun avgSessionRpe(s: WorkoutSessionOut): Double {
    val rpes = s.exercises.flatMap { it.sets }
        .filter { it.completed && it.set_type in setOf("working", "failure", "amrap") }
        .mapNotNull { st -> st.rpe?.takeIf { it > 0 } }
    return if (rpes.isEmpty()) 6.0 else rpes.sum() / rpes.size
}

/** Session load = duration (min, UNROUNDED — web `sessionLoad` twin uses the float minutes,
 *  so an int-rounded product would drift ACWR ratios across clients) × mean RPE. */
fun sessionLoad(s: WorkoutSessionOut): Double {
    val mins = sessionMinutes(s)
    return if (mins > 0) mins * avgSessionRpe(s) else 0.0
}

data class AcwrK(
    val acuteLoad: Double,
    val chronicWeeklyLoad: Double,
    val ratio: Double?,
    val building: Boolean,
    val label: String,
)

/** Hero conclusion headline — load-based on strength views, the view's own summary elsewhere.
 *  TWIN: web ExercisePage `heroHeadline` — keep the copy + band edges identical. */
fun exerciseHeroHeadline(view: String, weekSessions: Int, weekDistanceM: Double, load: AcwrK?): String {
    val r = load?.ratio
    return when {
        view == "cardio" ->
            if (weekDistanceM > 0) "${formatDistanceW(weekDistanceM)} this week — keep the rhythm."
            else "Log a run or ride to start the week."
        view == "classes" ->
            if (weekSessions > 0) "$weekSessions class${if (weekSessions == 1) "" else "es"} in this week."
            else "Book or log a class to get moving."
        view == "sport" ->
            if (weekSessions > 0) "$weekSessions session${if (weekSessions == 1) "" else "s"} this week — keep it varied."
            else "Log an activity to start the week."
        load == null || load.building -> "Keep logging — building your baseline."
        r != null && r >= 0.8 && r <= 1.3 -> "Load's balanced — a good week to push."
        r != null && r > 1.3 -> "Ramping up fast — protect your recovery."
        else -> "An easy week — room to add a little."
    }
}

/** Plain-language sentence for an ACWR ratio (null ratio / still-building → the baseline
 *  line). TWIN: web `acwrLabel(ratio, building)` — keep the band edges + copy identical. */
fun acwrLabel(ratio: Double?, building: Boolean): String = when {
    building || ratio == null -> "Building your baseline"
    ratio < 0.8 -> "Easy week — load well below your normal"
    ratio <= 1.3 -> "Productive zone — load matches what you're adapted to"
    ratio <= 1.5 -> "Ramping fast — watch recovery"
    else -> "Spike — big jump vs your baseline"
}

/** Acute (7-day) vs chronic (28-day ÷ 4) sRPE load, anchored on `todayIso`. The ratio is
 *  null only when chronic load < 1; `building` (< 21 days of history) separately drives the
 *  "Building your baseline" label — the UI hides the ratio pill while building. TWIN: web
 *  `acwr` (acute/chronic rounded whole, ratio to 2 dp). */
fun acwr(sessions: List<WorkoutSessionOut>, todayIso: String): AcwrK {
    val acuteStart = addDaysW(todayIso, -6)
    val chronicStart = addDaysW(todayIso, -27)
    var acute = 0.0
    var chronicSum = 0.0
    var earliest: String? = null
    for (s in sessions) {
        val d = s.performed_on
        if (earliest == null || d < earliest!!) earliest = d
        if (d > todayIso || d < chronicStart) continue
        val load = sessionLoad(s)
        chronicSum += load
        if (d >= acuteStart) acute += load
    }
    val chronic = chronicSum / 4.0
    val building = earliest == null || earliest!! > addDaysW(todayIso, -20)
    val ratio = if (chronic < 1.0) null else Math.round(acute / chronic * 100) / 100.0
    return AcwrK(
        acuteLoad = Math.round(acute).toDouble(),
        chronicWeeklyLoad = Math.round(chronic).toDouble(),
        ratio = ratio,
        building = building,
        label = acwrLabel(ratio, building),
    )
}

/** Double-progression suggestion over the LAST session's completed working sets:
 *  all sets at one weight and every reps ≥ 8 → +2.5 kg (or +5 lb); all at one weight →
 *  add a rep; else null. TWIN: web `progressionHint`. */
data class ProgressionHintK(
    val sets: Int,
    val reps: Int,
    val weightKg: Double,
    val suggestKg: Double?, // null → "add a rep to your last set"
)

fun progressionHint(lastSets: List<WorkoutSetDto>, unitSystem: String): ProgressionHintK? {
    val working = lastSets.filter {
        it.completed && it.set_type == "working" && (it.weight ?: 0.0) > 0 && (it.reps ?: 0) > 0
    }
    if (working.isEmpty()) return null
    val w = working[0].weight!!
    if (working.any { Math.abs(it.weight!! - w) > 1e-9 }) return null
    val minReps = working.minOf { it.reps!! }
    val increment = if (unitSystem == "imperial") 5 * KG_PER_LB else 2.5
    // Suggested weight rounds to 3 dp so canonical kg stays clean (web parity).
    val suggest = if (working.all { it.reps!! >= 8 }) Math.round((w + increment) * 1000) / 1000.0 else null
    return ProgressionHintK(working.size, minReps, w, suggest)
}

private fun progressionHintText(hint: ProgressionHintK, system: String): String {
    val last = "Last time ${hint.sets}×${hint.reps} @ " +
        "${trimW(kgToDisplayWeight(hint.weightKg, system))} ${weightUnitW(system)}"
    return if (hint.suggestKg != null) {
        "$last — try ${trimW(kgToDisplayWeight(hint.suggestKg, system))} ${weightUnitW(system)}"
    } else {
        "$last — try adding a rep to your last set"
    }
}

// --- duration entry "mm:ss" -----------------------------------------------------

/** "27:35" (mm:ss) / "1:02:10" (h:mm:ss) / plain minutes ("27" or "27.5") → seconds. */
// TWIN: web lib/workouts.ts parseMinSec ↔ iOS ExerciseCards.swift.
fun parseDurationToSecondsW(input: String): Int? {
    val t = input.trim()
    if (t.isEmpty()) return null
    if (":" in t) {
        val parts = t.split(":")
        if (parts.size !in 2..3) return null
        val factors = if (parts.size == 3) listOf(3600, 60, 1) else listOf(60, 1)
        var total = 0
        for ((i, part) in parts.withIndex()) {
            val n = part.trim().toIntOrNull() ?: return null
            if (n < 0 || n > (Int.MAX_VALUE - total) / factors[i]) return null
            total += n * factors[i]
        }
        return total
    }
    val mins = parseNumber(t) ?: return null
    val seconds = mins * 60
    if (mins < 0 || !seconds.isFinite()) return null
    val rounded = Math.round(seconds)
    return if (rounded in 0..Int.MAX_VALUE.toLong()) rounded.toInt() else null
}

/** Seconds → "m:ss" for the duration inputs — "" when zero/negative (an input placeholder;
 *  web `formatMinSec` twin — canonical, keep identical). */
fun formatMmSsW(seconds: Int): String {
    if (seconds <= 0) return ""
    return "${seconds / 60}:${(seconds % 60).toString().padStart(2, '0')}"
}

/** Duration edits retain raw text; validation belongs to the parser, never a key filter. */
internal fun filterDurationInput(raw: String): String = raw

/** Strict decimal entry twin: web parseNumber ↔ iOS parseNumW. */
internal fun parseNumW(text: String): Double? = parseNumber(text)

const val METERS_PER_MILE = 1609.344

/** Pace in the viewer's unit system: "5:32 /km" (metric) or "8:54 /mi" (imperial). */
fun formatPaceForSystem(meters: Double, seconds: Int, system: String): String =
    formatPaceForSystem(meters, seconds.toDouble(), system)

fun formatPaceForSystem(meters: Double, seconds: Double, system: String): String {
    if (meters <= 0 || seconds <= 0) return "—"
    val per = if (system == "imperial") seconds / (meters / METERS_PER_MILE) else seconds / (meters / 1000.0)
    // Round TOTAL seconds first so a 59.5 s remainder can't render ":60" (web twin).
    val total = Math.round(per)
    return "%d:%02d %s".format(total / 60, total % 60, if (system == "imperial") "/mi" else "/km")
}

/** Rest-over / PR-moment nudge — VibrationEffect with the pre-31 service fallback. */
private fun vibrateW(context: android.content.Context, ms: Long = 200) {
    val vibrator = if (android.os.Build.VERSION.SDK_INT >= 31) {
        (context.getSystemService(android.content.Context.VIBRATOR_MANAGER_SERVICE) as? android.os.VibratorManager)
            ?.defaultVibrator
    } else {
        @Suppress("DEPRECATION")
        context.getSystemService(android.content.Context.VIBRATOR_SERVICE) as? android.os.Vibrator
    }
    runCatching {
        vibrator?.vibrate(android.os.VibrationEffect.createOneShot(ms, android.os.VibrationEffect.DEFAULT_AMPLITUDE))
    }
}

// --- Per-exercise progression + PRs (twin of web lib/workouts.ts) -----------------

private fun round1(v: Double): Double = Math.round(v * 10) / 10.0

// --- Heart-rate zones + RPE/RIR (TWIN with web lib/workouts.ts — keep byte-for-byte) --------
fun rpeToRir(rpe: Double): Int = maxOf(0, Math.round(10 - rpe).toInt())

fun rirToRpe(rir: Int): Double = maxOf(0.0, 10.0 - rir)

data class HrZoneDefK(val zone: Int, val name: String, val lo: Double, val hi: Double)

val HR_ZONES = listOf(
    HrZoneDefK(1, "Recovery", 0.5, 0.6),
    HrZoneDefK(2, "Easy", 0.6, 0.7),
    HrZoneDefK(3, "Aerobic", 0.7, 0.8),
    HrZoneDefK(4, "Threshold", 0.8, 0.9),
    HrZoneDefK(5, "Maximal", 0.9, 1.0),
)

/** Explicit override wins, else 220−age (needs a birth year); null when neither is available. */
fun resolveMaxHr(override: Int?, birthYear: Int?, currentYear: Int): Int? {
    if (override != null && override > 0) return override
    if (birthYear != null && birthYear in 1901 until currentYear) return 220 - (currentYear - birthYear)
    return null
}

data class HrZoneBoundK(val zone: Int, val name: String, val low: Int, val high: Int)

fun hrZoneBounds(maxHr: Int, restingHr: Int?): List<HrZoneBoundK> {
    val rest = if (restingHr != null && restingHr > 0 && restingHr < maxHr) restingHr else 0
    val reserve = maxHr - rest
    return HR_ZONES.map {
        HrZoneBoundK(
            it.zone,
            it.name,
            Math.round(rest + it.lo * reserve).toInt(),
            Math.round(rest + it.hi * reserve).toInt(),
        )
    }
}

fun zoneForBpm(bpm: Double, bounds: List<HrZoneBoundK>): Int {
    for (i in bounds.indices.reversed()) if (bpm >= bounds[i].low) return bounds[i].zone
    return 0
}

fun zoneDistribution(values: List<Double>, bounds: List<HrZoneBoundK>): List<Int> {
    val out = IntArray(5)
    for (v in values) {
        val z = zoneForBpm(v, bounds)
        if (z in 1..5) out[z - 1] += 1
    }
    return out.toList()
}

fun exerciseNamesIn(sessions: List<WorkoutSessionOut>): List<String> =
    sessions.flatMap { it.exercises }
        .mapNotNull { it.name?.trim()?.ifBlank { null } }
        .distinct()
        .sorted()

data class ProgPoint(
    val date: String,
    val e1rm: Double,
    val topWeight: Double,
    val volume: Double,
    val topReps: Int,
)

fun exerciseProgression(sessions: List<WorkoutSessionOut>, name: String): List<ProgPoint> {
    val out = mutableListOf<ProgPoint>()
    for (s in sessions.sortedBy { it.performed_on }) {
        var e1rm = 0.0
        var topW = 0.0
        var vol = 0.0
        var topR = 0
        var found = false
        for (ex in s.exercises) {
            if (ex.name != name) continue
            for (st in ex.sets) {
                if (!isCounted(st)) continue
                found = true
                vol += setVolume(st)
                val w = st.weight ?: 0.0
                val r = st.reps ?: 0
                if (w > topW) topW = w
                if (r > topR) topR = r
                if (w > 0 && r > 0) e1rm = maxOf(e1rm, estimate1RM(w, r))
            }
        }
        if (found) out.add(ProgPoint(s.performed_on, round1(e1rm), topW, vol, topR))
    }
    return out
}

/** The progress-trend chip's comparison baseline: the closest point at least
 *  30 days older than the latest one, falling back to the earliest point. Null only when
 *  there's no history at all. */
fun progressTrendBaseline(points: List<ProgPoint>): ProgPoint? {
    val latest = points.lastOrNull() ?: return null
    val cutoff = addDaysW(latest.date, -30)
    return points.dropLast(1).lastOrNull { it.date <= cutoff } ?: points.firstOrNull()
}

data class ExercisePRsK(
    val bestWeight: Double,
    val bestWeightReps: Int,
    val bestE1RM: Double,
    val bestVolume: Double,
    val bestReps: Int,
    val bestRepsWeight: Double,
    val hasWeight: Boolean,
)

fun exercisePRs(sessions: List<WorkoutSessionOut>, name: String): ExercisePRsK {
    var bestWeight = 0.0
    var bestWeightReps = 0
    var bestE1RM = 0.0
    var bestVolume = 0.0
    var bestReps = 0
    var bestRepsWeight = 0.0
    var hasWeight = false
    for (s in sessions) {
        var sessionVol = 0.0
        for (ex in s.exercises) {
            if (ex.name != name) continue
            for (st in ex.sets) {
                if (!isCounted(st)) continue
                sessionVol += setVolume(st)
                val w = st.weight ?: 0.0
                val r = st.reps ?: 0
                if (w > 0) {
                    hasWeight = true
                    if (w > bestWeight) {
                        bestWeight = w
                        bestWeightReps = r
                    }
                    if (r > 0) bestE1RM = maxOf(bestE1RM, estimate1RM(w, r))
                }
                if (r > bestReps) {
                    bestReps = r
                    bestRepsWeight = w
                }
            }
        }
        if (sessionVol > bestVolume) bestVolume = sessionVol
    }
    return ExercisePRsK(bestWeight, bestWeightReps, round1(bestE1RM), bestVolume, bestReps, bestRepsWeight, hasWeight)
}

/** PR badges a completed set earns vs the exercise's PRIOR bests — a quiet, factual marker
 *  (never confetti). Pass `prior` = exercisePRs over sessions BEFORE this one; a dimension
 *  only badges when prior data exists. Twin: web workouts.ts setPRBadges. */
fun setPrBadges(s: WorkoutSetDto, prior: ExercisePRsK): List<String> {
    if (!isCounted(s)) return emptyList()
    val w = s.weight ?: 0.0
    val r = s.reps ?: 0
    val badges = mutableListOf<String>()
    if (prior.hasWeight && w > 0) {
        if (w > prior.bestWeight) badges.add("Weight PR")
        if (r > 0 && estimate1RM(w, r) > prior.bestE1RM) badges.add("e1RM PR")
    }
    if (prior.bestReps > 0 && r > prior.bestReps) badges.add("Rep PR")
    return badges
}

/** Total PR badges a saved session earned vs each exercise's bests BEFORE it (strictly
 *  earlier `performed_on` days, never itself) — the "Recent workouts" feed's PR-count badge.
 *  TWIN: web `sessionPrCount`. */
fun sessionPrCount(session: WorkoutSessionOut, history: List<WorkoutSessionOut>): Int {
    val prior = history.filter { it.id != session.id && it.performed_on < session.performed_on }
    var n = 0
    for (ex in session.exercises) {
        val bests = exercisePRs(prior, ex.name)
        for (st in ex.sets) n += setPrBadges(st, bests).size
    }
    return n
}

/** Only the dimensions [setPrBadges] reads, folded incrementally (bestE1RM snapshots round1
 *  to match [exercisePRs] exactly). */
private class RunningBestsK {
    var bestWeight = 0.0
    var bestE1RM = 0.0
    var bestReps = 0
    var hasWeight = false

    fun snapshot() = ExercisePRsK(bestWeight, 0, round1(bestE1RM), 0.0, bestReps, 0.0, hasWeight)

    fun fold(st: WorkoutSetDto) {
        if (!isCounted(st)) return
        val w = st.weight ?: 0.0
        val r = st.reps ?: 0
        if (w > 0) {
            hasWeight = true
            if (w > bestWeight) bestWeight = w
            if (r > 0) bestE1RM = maxOf(bestE1RM, estimate1RM(w, r))
        }
        if (r > bestReps) bestReps = r
    }
}

/**
 * Feed PR counts for EVERY session in ONE chronological pass: per-exercise running bests are
 * folded day by day, and each session is badged vs the bests over strictly earlier
 * `performed_on` days (same-day sessions never see each other). Identical results to calling
 * [sessionPrCount] per row, but O(history) total instead of O(rows × history) — the Recent
 * feed used to rescan the full 5000-session fetch per visible row on the main thread.
 */
fun sessionPrCounts(history: List<WorkoutSessionOut>): Map<String, Int> {
    val out = HashMap<String, Int>()
    val bests = HashMap<String, RunningBestsK>()
    for ((_, daySessions) in history.groupBy { it.performed_on }.toSortedMap()) {
        // Badge every session of the day against the bests BEFORE the day…
        val snapshots = HashMap<String, ExercisePRsK>()
        for (s in daySessions) {
            var n = 0
            for (ex in s.exercises) {
                val snap = snapshots.getOrPut(ex.name) { bests[ex.name]?.snapshot() ?: RunningBestsK().snapshot() }
                for (st in ex.sets) n += setPrBadges(st, snap).size
            }
            out[s.id] = n
        }
        // …then fold the day's sets in.
        for (s in daySessions) for (ex in s.exercises) {
            val rb = bests.getOrPut(ex.name) { RunningBestsK() }
            for (st in ex.sets) rb.fold(st)
        }
    }
    return out
}

private fun summarizeExercise(ex: WorkoutExerciseDto, system: String = "metric"): String {
    if (isStrengthW(ex.measurement_type)) {
        val counted = ex.sets.filter { isCounted(it) }
        val top = counted.filter { it.weight != null && it.reps != null }
            .maxByOrNull { estimate1RM(it.weight!!, it.reps!!) }
        val n = if (counted.isNotEmpty()) counted.size else ex.sets.size
        return if (top != null) {
            "$n set${if (n == 1) "" else "s"} · top " +
                "${trimW(kgToDisplayWeight(top.weight!!, system))}${weightUnitW(system)} × ${top.reps}"
        } else {
            "$n set${if (n == 1) "" else "s"}"
        }
    }
    val dist = ex.sets.sumOf { it.distance_m ?: 0.0 }
    val secs = ex.sets.sumOf { it.duration_seconds ?: 0 }
    val parts = mutableListOf<String>()
    if (dist > 0) parts.add(formatDistanceW(dist))
    if (secs > 0) parts.add(formatDurationW(secs))
    return parts.joinToString(" · ").ifBlank { "${ex.sets.size} set${if (ex.sets.size == 1) "" else "s"}" }
}

internal fun formatDurationW(seconds: Int): String = formatDurationW(seconds.toDouble())

internal fun formatDurationW(seconds: Double): String {
    if (!seconds.isFinite() || seconds <= 0) return "—"
    val total = Math.round(seconds)
    val h = total / 3600
    val m = (total % 3600) / 60
    val s = total % 60
    return when {
        h > 0 -> "${h}h ${m}m"
        m > 0 -> if (s > 0) "${m}m ${s}s" else "${m}m"
        else -> "${s}s"
    }
}

fun formatDistanceW(meters: Double): String =
    if (meters >= 1000) "${trimW(meters / 1000)} km" else "${meters.toInt()} m"

private fun trimW(d: Double): String =
    if (d == d.toLong().toDouble()) d.toLong().toString() else (Math.round(d * 100) / 100.0).toString()

private fun addDaysW(day: String, n: Long): String =
    java.time.LocalDate.parse(day).plusDays(n).toString()

internal fun startOfWeekW(day: String): String {
    val d = java.time.LocalDate.parse(day)
    return d.minusDays(((d.dayOfWeek.value + 6) % 7).toLong()).toString()
}

// Weights are stored in kg canonically; the editor holds display-unit strings.
private fun WorkoutSetDto.toEdit(system: String): EditSet = EditSet(
    setType = set_type,
    completed = completed,
    weight = weight?.let { formatDecimalInput(kgToDisplayWeight(it, system)) } ?: "",
    reps = reps?.toString() ?: "",
    distanceKm = distance_m?.let { formatDecimalInput(it / 1000) } ?: "",
    durationMin = duration_seconds?.takeIf { it > 0 }?.let { formatMmSsW(it) } ?: "",
    rpe = rpe?.let { formatDecimalInput(it) } ?: "",
    rir = rir?.toString() ?: "",
)

private fun EditSet.toDto(system: String): WorkoutSetDto = WorkoutSetDto(
    set_type = setType,
    completed = completed,
    // parseNumW: comma-decimal keypads (de/fr/…) emit ',' — never silently drop the value.
    weight = parseNumW(weight)?.let { displayWeightToKg(it, system) },
    reps = reps.toIntOrNull(),
    distance_m = parseNumW(distanceKm)?.let { it * 1000 },
    duration_seconds = parseDurationToSecondsW(durationMin),
    rpe = parseNumW(rpe),
    rir = rir.toIntOrNull(),
)

// --- GPS route (cardio) — client-side geo math. Twin: web lib/workouts.ts ---

private fun haversineM(a: RoutePoint, b: RoutePoint): Double {
    val r = 6371000.0
    val toRad = Math.PI / 180
    val dLat = (b.lat - a.lat) * toRad
    val dLng = (b.lng - a.lng) * toRad
    val la1 = a.lat * toRad
    val la2 = b.lat * toRad
    val sLat = Math.sin(dLat / 2)
    val sLng = Math.sin(dLng / 2)
    val h = sLat * sLat + Math.cos(la1) * Math.cos(la2) * sLng * sLng
    return 2 * r * Math.asin(minOf(1.0, Math.sqrt(h)))
}

fun routeDistanceM(pts: List<RoutePoint>): Double {
    var d = 0.0
    for (i in 1 until pts.size) d += haversineM(pts[i - 1], pts[i])
    return d
}

fun cumulativeDistances(pts: List<RoutePoint>): List<Double> {
    if (pts.isEmpty()) return emptyList()
    val out = mutableListOf(0.0)
    for (i in 1 until pts.size) out.add(out[i - 1] + haversineM(pts[i - 1], pts[i]))
    return out
}

data class ElevationStatsK(val gain: Int, val loss: Int, val min: Double?, val max: Double?)

fun elevationStats(pts: List<RoutePoint>): ElevationStatsK {
    val threshold = 2.0
    var gain = 0.0
    var loss = 0.0
    var min: Double? = null
    var max: Double? = null
    var prev: Double? = null
    for (p in pts) {
        val e = p.ele ?: continue
        min = if (min == null) e else minOf(min, e)
        max = if (max == null) e else maxOf(max, e)
        val pv = prev
        if (pv == null) prev = e
        else if (e - pv >= threshold) { gain += e - pv; prev = e }
        else if (pv - e >= threshold) { loss += pv - e; prev = e }
    }
    return ElevationStatsK(Math.round(gain).toInt(), Math.round(loss).toInt(), min, max)
}

// --- per-muscle volume (twin of web lib/workouts.ts volumeByMuscle) --------

private fun volumeByMuscle(
    sessions: List<WorkoutSessionOut>,
    catalog: List<ExerciseCatalogItemOut>,
): List<Pair<String, Double>> {
    val byId = catalog.associateBy { it.id }
    val byName = catalog.associateBy { it.name.lowercase() }
    val totals = HashMap<String, Double>()
    for (s in sessions) for (ex in s.exercises) {
        val vol = ex.sets.sumOf { setVolume(it) }
        if (vol <= 0) continue
        val item = ex.catalog_item_id?.let { byId[it] } ?: byName[ex.name.lowercase()]
        item?.primary_muscles?.forEach { m -> totals[m] = (totals[m] ?: 0.0) + vol }
    }
    return totals.entries.map { it.key to it.value }.sortedByDescending { it.second }
}

@Composable
private fun MuscleVolumeCard(
    sessions: List<WorkoutSessionOut>,
    catalog: List<ExerciseCatalogItemOut>,
    days: Int,
) {
    val rows = remember(sessions, catalog) { volumeByMuscle(sessions, catalog) }
    if (rows.isEmpty()) return
    val max = rows.first().second.coerceAtLeast(1.0)
    SectionCard("Volume by muscle · ${days}d") {
        rows.forEach { (m, v) ->
            Column(Modifier.fillMaxWidth().padding(vertical = Space.pillPaddingV)) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(
                        m.replace('_', ' ').replaceFirstChar { it.uppercase() },
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    MutedText(formatVolumeW(v, UnitSystemPrefs.system))
                }
                Box(
                    Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(3.dp))
                        .background(MaterialTheme.colorScheme.surfaceVariant),
                ) {
                    Box(
                        Modifier.fillMaxWidth((v / max).toFloat()).height(6.dp)
                            .clip(RoundedCornerShape(3.dp)).background(MaterialTheme.colorScheme.primary),
                    )
                }
            }
        }
    }
}

// --- weekly sets-per-muscle vs volume landmarks ------------------------------------
// Weekly hard-set landmarks per muscle: MEV (minimum effective) → MRV (max recoverable).
// Approximate coaching ranges; the evidence for the overall range is cited in the web twin.
// Twin: web `web/src/lib/workouts.ts` MUSCLE_LANDMARKS/setsByMuscle/muscleSetStatus.
// Internal (not file-private): `ui/MuscleBodyMap.kt` reads the landmarks + status for the
// body heat map's colour rules, and TwinLogicTest pins them.
internal val MUSCLE_LANDMARKS: Map<String, Pair<Int, Int>> = mapOf(
    "chest" to (8 to 22),
    "back" to (10 to 25),
    "lats" to (10 to 22),
    "shoulders" to (8 to 26),
    "quadriceps" to (8 to 20),
    "hamstrings" to (6 to 20),
    "glutes" to (4 to 16),
    "biceps" to (8 to 26),
    "triceps" to (6 to 18),
    "calves" to (8 to 20),
    "forearms" to (2 to 20),
    "traps" to (4 to 26),
    "abs" to (0 to 25),
    "core" to (0 to 25),
)

/** Hard sets (completed, non-warmup) credited to each muscle — primary 1.0, secondary 0.5. */
private fun setsByMuscle(
    sessions: List<WorkoutSessionOut>,
    catalog: List<ExerciseCatalogItemOut>,
): List<Pair<String, Double>> {
    val byId = catalog.associateBy { it.id }
    val byName = catalog.associateBy { it.name.lowercase() }
    val totals = HashMap<String, Double>()
    for (s in sessions) for (ex in s.exercises) {
        val hard = ex.sets.count { isCounted(it) }
        if (hard <= 0) continue
        val item = ex.catalog_item_id?.let { byId[it] } ?: byName[ex.name.lowercase()] ?: continue
        item.primary_muscles.forEach { m -> if (m != "cardio") totals[m] = (totals[m] ?: 0.0) + hard }
        item.secondary_muscles.forEach { m -> if (m != "cardio") totals[m] = (totals[m] ?: 0.0) + hard * 0.5 }
    }
    return totals.entries.map { it.key to round1(it.value) }.sortedByDescending { it.second }
}

/** "low" | "optimal" | "high" | "unknown" — twin of web muscleSetStatus. */
internal fun muscleSetStatus(muscle: String, sets: Double): String {
    val lm = MUSCLE_LANDMARKS[muscle.lowercase()] ?: return "unknown"
    return when {
        sets < lm.first -> "low"
        sets > lm.second -> "high"
        else -> "optimal"
    }
}

// --- training consistency (streaks) — twin of web trainingDays/workoutStreak.
private fun trainingDaysK(sessions: List<WorkoutSessionOut>): Set<String> =
    sessions.map { it.performed_on }.toSet()

data class StreakK(val current: Int, val longest: Int)

private fun workoutStreak(sessions: List<WorkoutSessionOut>, todayIso: String): StreakK {
    val days = trainingDaysK(sessions)
    if (days.isEmpty()) return StreakK(0, 0)
    var current = 0
    var cursor = if (days.contains(todayIso)) todayIso else addDaysW(todayIso, -1)
    while (days.contains(cursor)) {
        current++
        cursor = addDaysW(cursor, -1)
    }
    val sorted = days.sorted()
    var longest = 0
    var run = 0
    var prev: String? = null
    for (d in sorted) {
        run = if (prev != null && addDaysW(prev, 1) == d) run + 1 else 1
        if (run > longest) longest = run
        prev = d
    }
    return StreakK(current, longest)
}

// --- cardio personal records — twin of web cardioPRs.
data class CardioPRsK(
    val longestDistanceM: Double,
    val fastestPaceSecPerKm: Double?,
    val mostElevationM: Double,
    val longestDurationSec: Double,
    val biggestWeekM: Double,
)

internal fun cardioPRs(sessions: List<WorkoutSessionOut>): CardioPRsK {
    var longestDistanceM = 0.0
    var mostElevationM = 0.0
    var longestDurationSec = 0.0
    var fastest: Double? = null
    val weekM = HashMap<String, Double>()
    for (s in sessions) {
        val dist = s.total_distance_m ?: sessionDistanceM(s)
        val secs = sessionDurationSeconds(s)
        val elev = s.elevation_gain_m ?: 0.0
        if (dist > longestDistanceM) longestDistanceM = dist
        if (elev > mostElevationM) mostElevationM = elev
        if (secs > longestDurationSec) longestDurationSec = secs
        if (dist >= 400 && secs > 0) {
            val pace = secs / (dist / 1000.0)
            if (fastest == null || pace < fastest!!) fastest = pace
        }
        if (dist > 0) {
            val wk = startOfWeekW(s.performed_on)
            weekM[wk] = (weekM[wk] ?: 0.0) + dist
        }
    }
    return CardioPRsK(longestDistanceM, fastest, mostElevationM, longestDurationSec, weekM.values.maxOrNull() ?: 0.0)
}

// --- activity-type breakdown (Sport view) — twin of web activityBreakdown.
internal fun activityBreakdown(sessions: List<WorkoutSessionOut>): List<Triple<String, Double, Int>> {
    val m = HashMap<String, Pair<Double, Int>>() // activity -> (minutes, sessions)
    for (s in sessions) {
        val cur = m[s.activity_type] ?: (0.0 to 0)
        m[s.activity_type] = (cur.first + sessionMinutes(s)) to (cur.second + 1)
    }
    return m.entries.map { Triple(it.key, it.value.first, it.value.second) }.sortedByDescending { it.second }
}

internal fun formatPaceW(meters: Double, seconds: Int): String = formatPaceW(meters, seconds.toDouble())

internal fun formatPaceW(meters: Double, seconds: Double): String {
    if (meters <= 0 || seconds <= 0) return "—"
    // Round the TOTAL first — splitting minutes before rounding could render ":60".
    val total = Math.round(seconds / (meters / 1000.0))
    return "%d:%02d /km".format(total / 60, total % 60)
}

/**
 * Weekly hard sets per muscle vs volume landmarks (MEV → MRV): a bar per muscle coloured by
 * whether the week's sets are below maintenance, productive, or past recoverable volume.
 * Twin: web ExercisePage MuscleSetsCard.
 */
@Composable
private fun MuscleSetsCard(
    sessions: List<WorkoutSessionOut>,
    catalog: List<ExerciseCatalogItemOut>,
    compact: Boolean = false,
    todayIso: String = today(),
) {
    val weekStart = startOfWeekW(todayIso)
    val rows = remember(sessions, catalog, weekStart) {
        setsByMuscle(sessions.filter { it.performed_on >= weekStart }, catalog)
    }
    if (rows.isEmpty()) return
    val scaleMax = (rows.maxOf { maxOf(it.second, (MUSCLE_LANDMARKS[it.first.lowercase()]?.second ?: 0).toDouble()) })
        .coerceAtLeast(12.0)
    SectionCard("Weekly sets by muscle") {
        // Body heat map above the bars — the bars keep the exact numbers visible.
        if(!compact) MuscleBodyMap(rows)
        rows.forEach { (m, sets) ->
            val status = muscleSetStatus(m, sets)
            // Shared with the body map directly above — the two must never disagree
            // on what "below MEV"/"over MRV" mean for the same status.
            val barColor = muscleStatusColor(status, MaterialTheme.colorScheme.primary, toneColor(Tone.OCHRE))
            val word = when (status) {
                "low" -> "below MEV"
                "optimal" -> "optimal"
                "high" -> "over MRV"
                else -> ""
            }
            Column(Modifier.fillMaxWidth().padding(vertical = Space.pillPaddingV)) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(
                        m.replace('_', ' ').replaceFirstChar { it.uppercase() },
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    MutedText(trimW(sets) + " sets" + if (word.isNotEmpty()) " · $word" else "")
                }
                Box(
                    Modifier.fillMaxWidth().height(8.dp).clip(RoundedCornerShape(4.dp))
                        .background(MaterialTheme.colorScheme.surfaceVariant),
                ) {
                    Box(
                        Modifier.fillMaxWidth((sets / scaleMax).toFloat().coerceIn(0f, 1f)).height(8.dp)
                            .clip(RoundedCornerShape(4.dp)).background(barColor),
                    )
                }
            }
        }
        MutedText("MEV = minimum sets to grow, MRV = most you can recover from. Aim to sit between them.")
    }
}

/**
 * Training-consistency card (Overview) — the headline is "Weeks on target" (consecutive ISO
 * weeks meeting the weekly-sessions goal); the day streak stays as a secondary stat.
 * Twin: web ExercisePage TrainingCalendarCard (mobile omits the heatmap grid; the streak
 * stats carry the signal).
 */
@Composable
private fun TrainingCalendarCard(sessions: List<WorkoutSessionOut>, goal: WorkoutGoalOut?, todayIso: String = today()) {
    val trained = remember(sessions) { trainingDaysK(sessions).size }
    if (trained == 0) return
    val streak = remember(sessions, todayIso) { workoutStreak(sessions, todayIso) }
    val target = goal?.weekly_sessions_target ?: 3
    val weeksOnTarget = remember(sessions, target, todayIso) { weeklyGoalStreak(sessions, target, todayIso) }
    SectionCard("Training consistency") {
        val tiles = listOf("$weeksOnTarget" to "weeks on target", "${streak.current}" to "day streak",
            "${streak.longest}" to "longest", "$trained" to "days trained")
        val columns = if(androidx.compose.ui.platform.LocalDensity.current.fontScale >= 1.6f) 2 else 4
        tiles.chunked(columns).forEach { group ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap)) {
                group.forEach { (value, label) ->
                    Surface(Modifier.weight(1f), shape = com.dossiermd.ui.theme.CardShape, color = MaterialTheme.colorScheme.surfaceVariant) {
                        Column(Modifier.padding(Space.cardGap), horizontalAlignment = Alignment.CenterHorizontally) {
                            Text(value, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.SemiBold)
                            Text(label, style = MaterialTheme.typography.bodySmall, textAlign = TextAlign.Center)
                        }
                    }
                }
            }
        }
        MutedText("A week counts when it hits your $target-workout goal.")
    }
}

/**
 * "Recent workouts" feed: reverse-chron sessions over the fetched window, capped
 * at 10 with "Show more" (+10). Each row: activity icon, title, date · duration · volume or
 * distance, and a PR-count badge (sessionPrCount vs the full history). Tapping a row jumps
 * the day navigator to that date.
 */
@Composable
private fun RecentWorkoutsCard(
    window: List<WorkoutSessionOut>,
    history: List<WorkoutSessionOut>,
    onPick: (String) -> Unit,
) {
    val feed = remember(window) { window.sortedByDescending { it.performed_on } }
    if (feed.isEmpty()) return
    var shown by rememberSaveable { mutableStateOf(10) }
    // ONE pass over the history for every row's badge (see sessionPrCounts) — the per-row
    // rescan was O(rows × history × sets) in composition.
    val prCounts = remember(history) { sessionPrCounts(history) }
    SectionCard("Recent workouts") {
        feed.take(shown).forEach { s ->
            val prCount = prCounts[s.id] ?: 0
            val mins = sessionMinutes(s)
            val dist = if (s.has_route && s.total_distance_m != null) s.total_distance_m else sessionDistanceM(s)
            val vol = sessionVolume(s)
            val sets = countedSets(s)
            // Design row (twin of web RecentWorkoutsFeed): coloured activity tick + weekday
            // eyebrow (short date once older than a week) + "title · Activity (· today)" +
            // tabular figures.
            val tick = when (activityView(s.activity_type)) {
                "cardio" -> toneColor(Tone.STEEL)
                "classes" -> toneColor(Tone.PLUM)
                "sport" -> toneColor(Tone.OCHRE)
                else -> MaterialTheme.colorScheme.primary
            }
            val day = runCatching { java.time.LocalDate.parse(s.performed_on) }.getOrNull()
            val eyebrow = when {
                day == null -> fmtDate(s.performed_on)
                day >= todayDate().minusDays(6) ->
                    fmtWeekdayName(day.dayOfWeek.value).uppercase(java.util.Locale.ROOT)
                else -> fmtShortDate(s.performed_on)
            }
            val shortActivity = activityLabelW(s.activity_type).substringBefore(" /")
            val titleLine = listOfNotNull(
                s.title?.takeIf { it.isNotBlank() } ?: shortActivity,
                shortActivity.takeIf { s.title?.isNotBlank() == true },
                "today".takeIf { s.performed_on == today() },
            ).joinToString(" · ")
            val figures = listOfNotNull(
                formatDurationW(sessionDurationSeconds(s)).takeIf { mins > 0 },
                if (vol > 0) formatVolumeW(vol, UnitSystemPrefs.system)
                else formatDistanceW(dist).takeIf { dist > 0 },
                "$sets sets".takeIf { sets > 0 },
            ).joinToString(" · ")
            Row(
                Modifier
                    .fillMaxWidth()
                    .clickable(onClick = { onPick(s.performed_on) })
                    .padding(vertical = Space.rowCardGap),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.cardGap),
            ) {
                Box(
                    Modifier
                        .width(3.dp)
                        .height(28.dp)
                        .clip(RoundedCornerShape(2.dp))
                        .background(tick),
                )
                Text(
                    eyebrow,
                    style = MaterialTheme.typography.labelSmall,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 0.8.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.width(42.dp),
                )
                Column(Modifier.weight(1f)) {
                    Text(
                        titleLine,
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                        maxLines = 1,
                        overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                    )
                    if (figures.isNotEmpty()) MutedText(figures)
                }
                if (prCount > 0) {
                    Text(
                        "$prCount PR" + if (prCount == 1) "" else "s",
                        style = MaterialTheme.typography.labelSmall,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.tertiary,
                        modifier = Modifier.semantics {
                            contentDescription = "$prCount personal record${if (prCount == 1) "" else "s"} in this workout"
                        },
                    )
                }
            }
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        }
        if (feed.size > shown) {
            TextButton(onClick = { shown += 10 }, modifier = Modifier.fillMaxWidth()) {
                Text("Show more (${feed.size - shown} older)")
            }
        }
    }
}

/**
 * The ONE "Upcoming classes" card: booked calendar events with the date tile the design
 * draws, and both resolutions on the row — Attended and Cancel. There used to be two cards, a
 * read-only one above the fold and a second inside the disclosure that alone could mark a class
 * attended; Cancel existed on neither, though the web class list has had it all along.
 */
@Composable
private fun UpcomingClassesCard(
    repo: DossierMDRepository,
    familyId: String,
    events: Result<List<com.dossiermd.data.EventOut>>?,
    todayIso: String,
    editable: Boolean,
    writeIdentity: List<Any?>,
    onBook: () -> Unit,
    /** Resolves (eventId, status) under the class's Idempotency-Key. */
    onResolve: suspend (WriteSnapshot) -> com.dossiermd.data.EventOut,
    onChanged: () -> Unit,
) {
    val pendingEvents = remember(writeIdentity) { mutableStateMapOf<String, com.dossiermd.data.EventOut>() }
    // Read-safe: the card shows a failed read before "No classes booked".
    val upcoming = events?.getOrNull().orEmpty().filter {
        it.event_type == "class" && it.status == "scheduled" && it.scheduled_for >= todayIso
    }.sortedBy { it.scheduled_for }.take(6)
    val shown = (upcoming.filter { it.id !in pendingEvents } + pendingEvents.values).sortedBy { it.scheduled_for }
    val writes = shown.associate { event -> event.id to key(event.id) {
        rememberCreateFormWrite(repo, familyId, writeIdentity + event.id)
    } }
    SectionCard("Upcoming classes") {
        when {
            events == null && pendingEvents.isEmpty() -> MutedText("Loading classes…")
            events?.isFailure == true && pendingEvents.isEmpty() -> MutedText("Class bookings unavailable.")
            else -> {
                if (shown.isEmpty()) {
                    MutedText("No classes booked. Book one — you'll get a reminder, and it can repeat weekly.")
                }
                // Keyed by id: a class resolving above must not hand this row its positional state.
                shown.forEach { event -> key(event.id) {
                    val resolution = writes.getValue(event.id)
                    var cancelling by remember(event.id) { mutableStateOf(false) }
                    // The tile already carries the date, so the subtitle leads with the time.
                    RowItem(
                        event.title,
                        listOfNotNull(
                            fmtClassTime(event.scheduled_for),
                            event.location?.takeIf { it.isNotBlank() },
                            "booked",
                        ).joinToString(" · "),
                        leading = { ExerciseDateTile(event.scheduled_for) },
                        trailing = {
                            if (editable) Row(horizontalArrangement = Arrangement.spacedBy(Space.titleToIntro)) {
                                TextButton(enabled = !resolution.editsLocked, onClick = {
                                    pendingEvents[event.id] = event
                                    resolution.runKeyed(repo, familyId, event.id, "events/${event.id}/resolve",
                                        com.dossiermd.data.EventResolve("completed", event.scheduled_for), write = onResolve,
                                        onSuccess = { pendingEvents.remove(event.id); onChanged() })
                                }) { Text(if (resolution.busy) "Saving…" else "Attended") }
                                TextButton(enabled = !resolution.editsLocked, onClick = { cancelling = true }) { Text("Cancel") }
                            }
                        },
                    )
                    // While the confirmation is up it carries the error itself; showing it twice
                    // would read as two separate failures.
                    FormActionMessage(resolution.error,
                        onRetry = if (resolution.canRetry) ({ resolution.retry() }) else null,
                        failureRevision = resolution.failureRevision,
                        onStartNewAfterReview = if (resolution.phase == WritePhase.PARKED) ({
                            // The booking may have moved: drop the captured copy and read it again.
                            resolution.startNewAfterReview(); pendingEvents.remove(event.id); onChanged()
                        }) else null)
                    if (cancelling) {
                        com.dossiermd.ui.design.ConfirmDialog(
                            title = "Cancel this class?",
                            body = "\"${event.title}\" stays in your history as cancelled, and its reminder stops.",
                            confirmLabel = "Cancel class",
                            dismissLabel = "Keep booking",
                            destructive = true,
                            busy = resolution.busy,
                            error = null,
                            onConfirm = {
                                cancelling = false
                                pendingEvents[event.id] = event
                                resolution.runKeyed(repo, familyId, event.id, "events/${event.id}/resolve",
                                    com.dossiermd.data.EventResolve("cancelled", event.scheduled_for), write = onResolve,
                                    onSuccess = { pendingEvents.remove(event.id); cancelling = false; onChanged() })
                            },
                            onDismiss = { if (!resolution.editsLocked) cancelling = false },
                        )
                    }
                } }
            }
        }
        if (editable) TextButton(onClick = onBook) { Text("Book a class") }
    }
}

/** "18:30" from a booked class's `scheduled_for`, in the account's zone — the same conversion
 *  [ExerciseDateTile] does for the day, so the tile and the time can never disagree. Null when
 *  the booking carries no time of day. */
private fun fmtClassTime(scheduledFor: String): String? =
    if ('T' !in scheduledFor) null
    else runCatching { fmtTime(feedInstant(scheduledFor).atZone(displayZone()).toLocalTime()) }.getOrNull()

/**
 * Session duration the way the design writes it: `45 min`, `1 h 20`, `2 h 05`.
 *
 * Deliberately NOT the sleep twin `fmtDuration`, which renders an hours-first `0h 50m` — a
 * fifty-minute class is not zero hours. Local to Exercise, so the sleep/web twins stay untouched.
 */
internal fun formatSessionDurationW(minutes: Double): String? = when {
    minutes <= 0 -> null
    minutes % 1.0 == 0.0 -> formatSessionDurationW(minutes.toInt())
    else -> formatDurationW(minutes * 60)
}

internal fun formatSessionDurationW(minutes: Int): String? {
    if (minutes <= 0) return null
    if (minutes < 60) return "$minutes min"
    val h = minutes / 60
    val m = minutes % 60
    return if (m == 0) "$h h" else "$h h %02d".format(m)
}

@Composable
private fun StatTileK(big: String, small: String) {
    Column {
        Text(big, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold)
        MutedText(small)
    }
}

/** Cardio personal-record board — twin of web CardioPRCard. */
@Composable
private fun CardioPRCard(sessions: List<WorkoutSessionOut>) {
    val pr = remember(sessions) { cardioPRs(sessions) }
    if (sessions.isEmpty() || pr.longestDistanceM <= 0) return
    SectionCard("Personal records") {
        StatRow("Longest distance", formatDistanceW(pr.longestDistanceM))
        StatRow("Fastest pace", pr.fastestPaceSecPerKm?.let { formatPaceW(1000.0, it) } ?: "—")
        StatRow("Most climb", "${Math.round(pr.mostElevationM)} m")
        StatRow("Longest time", formatDurationW(pr.longestDurationSec))
        StatRow("Biggest week", formatDistanceW(pr.biggestWeekM))
    }
}

/** Activity-type breakdown (Sport & other view) — twin of web SportBreakdownCard. */
@Composable
private fun SportBreakdownCard(sessions: List<WorkoutSessionOut>) {
    val rows = remember(sessions) { activityBreakdown(sessions) }
    if (rows.isEmpty()) return
    val max = rows.first().second.coerceAtLeast(1.0)
    SectionCard("By activity") {
        rows.forEach { (activity, minutes, count) ->
            Column(Modifier.fillMaxWidth().padding(vertical = Space.pillPaddingV)) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text(activityLabelW(activity), style = MaterialTheme.typography.bodyMedium)
                    MutedText(
                        listOfNotNull(
                            "$count session" + if (count == 1) "" else "s",
                            formatSessionDurationW(minutes),
                        ).joinToString(" · "),
                    )
                }
                Box(
                    Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(3.dp))
                        .background(MaterialTheme.colorScheme.surfaceVariant),
                ) {
                    Box(
                        Modifier.fillMaxWidth((minutes / max).toFloat()).height(6.dp)
                            .clip(RoundedCornerShape(3.dp)).background(MaterialTheme.colorScheme.primary),
                    )
                }
            }
        }
    }
}

/** TWIN: iOS ExerciseScreen.swift / web ExercisePage checked wearable inputs. */
internal data class WearableMeasurementTotals(val steps: Double?, val calories: Double?, val averageHr: Double?, val hrSamples: List<Double>, val excluded: Int)
internal fun checkedHeartRateRows(rows: List<MeasurementOut>): List<MeasurementOut> =
    rows.filter { it.metric_type == "heart_rate" }.mapNotNull { measurementForComputation(it) }
internal fun wearableMeasurementTotals(rows: List<MeasurementOut>, zone: java.time.ZoneId = displayZone()): WearableMeasurementTotals {
    val checked=rows.mapNotNull { measurementForComputation(it) }
    // One source per day: the phone and a cloud wearable both report the same steps.
    val dayOf = { m: MeasurementOut -> localDayOf(m.measured_at, zone) }
    val steps=countedInDayTotal(checked.filter { it.metric_type == "steps" }, dayOf).map { it.value }
    // Total calories already include activity; keep active_calories separate, as on web.
    val calories=countedInDayTotal(checked.filter { it.metric_type == "calories_burned" || (it.metric_type == "other" && it.custom_metric == "calories_burned" && it.unit == "kcal") }, dayOf).map { it.value }
    val hr=checked.filter { it.metric_type == "heart_rate" }.map { it.value }
    return WearableMeasurementTotals(steps.takeIf { it.isNotEmpty() }?.sum(),calories.takeIf { it.isNotEmpty() }?.sum(),hr.takeIf { it.isNotEmpty() }?.average(),hr,rows.size-checked.size)
}
