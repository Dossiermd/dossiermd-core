package com.dossiermd.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material.icons.outlined.Medication
import androidx.compose.material.icons.outlined.MoreVert
import androidx.compose.material.icons.outlined.Check
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.semantics.CollectionInfo
import androidx.compose.ui.semantics.CollectionItemInfo
import androidx.compose.ui.semantics.collectionInfo
import androidx.compose.ui.semantics.collectionItemInfo
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.data.AdherenceAvailabilityOut
import com.dossiermd.data.DoseScheduleDto
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.EpisodeCreate
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementCatalogItemOut
import com.dossiermd.data.SupplementCreate
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.FullPageForm
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.readFact
import com.dossiermd.ui.design.PersonSwitcherChip
import com.dossiermd.ui.design.ScreenFooter
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.SwitchablePerson
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.SwipeAction
import com.dossiermd.ui.design.SwipeRow
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.design.UndoHost
import com.dossiermd.ui.design.isTwoPane
import androidx.lifecycle.viewModelScope
import com.dossiermd.ui.theme.Tone
import com.dossiermd.data.SupplementIntakeOut
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.SupplementUpdate
import com.dossiermd.ui.theme.toneColor
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import com.google.gson.Gson
import com.google.gson.GsonBuilder
import com.google.gson.JsonNull
import com.google.gson.JsonObject
import com.google.gson.JsonPrimitive
import kotlinx.coroutines.launch
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody

private data class RegimenUiOwner(
    val repository: DossierMDRepository,
    val accountId: String,
    val familyId: String,
    val personId: String,
    val kind: String,
    val role: String,
    val editable: Boolean,
    val day: java.time.LocalDate,
)

private class RegimenOwnerLease {
    @Volatile var active = true
}

internal suspend fun <T> regimenOwnedRequest(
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

/**
 * Supplements — the Android mirror of the web Supplements page. Member selector,
 * an "Add supplement" dialog (catalog search or custom + a dose schedule with optional
 * timed reminders — [DoseScheduleEditor]), and "My stack" of active supplements with a today checkbox
 * (logs/deletes today's intake), per-row 30-day adherence, edit/deactivate/delete,
 * and a per-supplement intake history. Names/doses are decrypted server-side.
 */
@Composable
fun SupplementsScreen(
    vm: MainViewModel,
    session: Session,
    kind: String = "supplement",
    preselectMemberId: String? = null,
    day: java.time.LocalDate = java.time.LocalDate.now(displayZone()),
    captureInstant: () -> String = ::nowInstantIso,
    /** Rendering clock, separate from the dose writer capture; fixed by layout/golden tests. */
    presentationAt: java.time.Instant = java.time.Instant.now(),
    // Regimen places its own chip, so the shell's two menu actions are threaded
    // through it the same way MainShell builds them for its own chip — one menu everywhere.
    onManagePeople: () -> Unit = {},
    onAddPerson: (() -> Unit)? = null,
    /** Opens [kind]'s ("medication" | "supplement") screen for a person with its add form up —
     *  the tracked-dose sheet's "Add a new …" link for the OTHER regimen screen. */
    onOpenRegimen: (kind: String, memberId: String) -> Unit = { _, _ -> },
    onOpenTreatments: (() -> Unit)? = null,
    /** Opens a regimen of the OTHER kind, whose doses this screen lists but cannot open itself. */
    onOpenItem: OpenRegimen = { _, _, _ -> },
    preselectItemId: String? = null,
) {
    val repository = vm.repo
    val sessionBoundary by repository.tokens.sessionBoundary.collectAsState()
    val familyId = session.activeFamilyId
    val editable = canEdit(session)
    val isMedication = kind == "medication"
    val onboardKey = if (isMedication) "medications" else "supplements"
    if (!session.flag(onboardKey)) {
        com.dossiermd.ui.design.DossierScreen { MutedText("This feature is hidden.") }
        return
    }

    // ONE dose transaction per account and family, above the scope keys below — and the same one
    // Today uses (MainViewModel.doseLogFor). Kept per owner, a dose ticked for one person and still in
    // flight when the scope switched away and back committed on a disposed state: the remounted list
    // never re-read its intakes nor saw the in-flight guard, so the row stayed due and enabled and a
    // second tap logged the dose twice. Kept per screen, the same happened between Today's Due-now row
    // and the regimen it opens. Regimen ids are unique and the write captures only the repository and
    // family, so one state serves every scope and both screens.
    val doseLog = rememberDoseLog(vm, session)
    // Each item's Refilled / Count… attempt, likewise above the scope keys and the screen: an
    // unresolved one (a lost answer) must reopen with its own key and amount after a switch of
    // person, after Back, and from the bell's or Today's link to the item.
    val supplyMemory = rememberSupplyMemory(vm, session)

    val ambientPersonId = ActivePerson.memberId
    val ambientOwner = ambientPersonId.takeIf { preselectMemberId == null && !isMedication }
    key(
        repository,
        session.me.id,
        familyId,
        session.selfMemberId,
        session.role,
        editable,
        kind,
        preselectMemberId,
        preselectItemId,
        sessionBoundary,
        ambientOwner,
        day,
    ) {
        var selectedScope by rememberSaveable(
            repository,
            session.me.id,
            familyId,
            session.selfMemberId,
            session.role,
            editable,
            kind,
            preselectMemberId,
            ambientOwner,
            day,
        ) {
            mutableStateOf(
                preselectMemberId
                    ?: if (isMedication) "" else ambientPersonId ?: session.selfMemberId.orEmpty(),
            )
        }
        val owner = RegimenUiOwner(
            repository = repository,
            accountId = session.me.id,
            familyId = familyId,
            personId = selectedScope,
            kind = kind,
            role = session.role,
            editable = editable,
            day = day,
        )
        key(owner) {
            Column(Modifier.fillMaxSize()) {
                Box(Modifier.weight(1f)) {
                    RegimenAuthorizationOwner(
                        vm = vm,
                        session = session,
                        owner = owner,
                        captureInstant = captureInstant,
                        presentationAt = presentationAt,
                        onSelectedScope = { next ->
                            selectedScope = next
                            if (next.isNotBlank()) ActivePerson.memberId = next
                        },
                        doseLog = doseLog,
                        supplyMemory = supplyMemory,
                        onManagePeople = onManagePeople,
                        onAddPerson = onAddPerson,
                        onOpenRegimen = onOpenRegimen,
                        onOpenTreatments = onOpenTreatments,
                        onOpenItem = onOpenItem,
                        preselectItemId = preselectItemId.takeIf { selectedScope == preselectMemberId },
                    )
                }
                // The undo bar is the owner's, above its reads: a window opened on Today is on screen
                // from the regimen's first frame, while its people are still loading, so it can still
                // be undone here. It sits outside every pane switch below, so opening a detail does not
                // dispose (and thereby commit) a window that is still open; a new scope owner does.
                if (doseLog.undo.pending != null) {
                    ScreenFooter { UndoHost(doseLog.undo, vm.viewModelScope, Modifier.weight(1f)) }
                }
                // A committed dose whose answer was lost stays held, with Retry, on this owner too.
                doseLog.RetainedDoses(selectedScope.ifBlank { null }, Modifier.padding(horizontal = 16.dp))
            }
        }
    }
}

@Composable
private fun RegimenAuthorizationOwner(
    vm: MainViewModel,
    session: Session,
    owner: RegimenUiOwner,
    captureInstant: () -> String,
    presentationAt: java.time.Instant,
    onSelectedScope: (String) -> Unit,
    doseLog: DoseLogState,
    supplyMemory: CreateFormMemory,
    onManagePeople: () -> Unit = {},
    onAddPerson: (() -> Unit)? = null,
    onOpenRegimen: (kind: String, memberId: String) -> Unit = { _, _ -> },
    onOpenTreatments: (() -> Unit)? = null,
    /** Opens a regimen of the OTHER kind, whose doses this screen lists but cannot open itself. */
    onOpenItem: OpenRegimen = { _, _, _ -> },
    preselectItemId: String? = null,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn(
            if (owner.kind == "medication") "Medications" else "Supplements",
            eyebrow = if (owner.kind == "medication") "Track · Regimen" else "Track · Supplements",
            intro = "Regimen details are hidden until access is restored.",
        ) {
            ListReadError(
                title = "Could not load regimens",
                description = "Access to these regimens was rejected. Retry before showing protected health data again.",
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
        val lease = remember { RegimenOwnerLease() }
        DisposableEffect(lease) {
            onDispose { lease.active = false }
        }
        val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
            val rejected = OfflinePolicy.isSessionRejected(error)
            if (
                rejected &&
                lease.active &&
                claimedGeneration == authorizationGeneration
            ) {
                lease.active = false
                authorizationFailure = error to System.currentTimeMillis()
            }
            rejected
        }
        RegimenContent(
            vm = vm,
            session = session,
            owner = owner,
            captureInstant = captureInstant,
            presentationAt = presentationAt,
            authorizationGeneration = claimedGeneration,
            onAuthorizationError = rejectIfUnauthorized,
            onSelectedScope = onSelectedScope,
            doseLog = doseLog,
            supplyMemory = supplyMemory,
            onManagePeople = onManagePeople,
            onAddPerson = onAddPerson,
            onOpenRegimen = onOpenRegimen,
            onOpenTreatments = onOpenTreatments,
            onOpenItem = onOpenItem,
            preselectItemId = preselectItemId,
        )
        // A dose that lands while this owner is mounted — ticked here or on Today — reports a
        // rejected session here. Once the owner has left, its lease is inactive and the hook answers
        // just as the default does.
        SideEffect { doseLog.isSessionRejected = rejectIfUnauthorized }
    }
}

@Composable
private fun RegimenContent(
    vm: MainViewModel,
    session: Session,
    owner: RegimenUiOwner,
    captureInstant: () -> String,
    presentationAt: java.time.Instant,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
    onSelectedScope: (String) -> Unit,
    doseLog: DoseLogState,
    supplyMemory: CreateFormMemory,
    onManagePeople: () -> Unit = {},
    onAddPerson: (() -> Unit)? = null,
    onOpenRegimen: (kind: String, memberId: String) -> Unit = { _, _ -> },
    onOpenTreatments: (() -> Unit)? = null,
    /** Opens a regimen of the OTHER kind, whose doses this screen lists but cannot open itself. */
    onOpenItem: OpenRegimen = { _, _, _ -> },
    preselectItemId: String? = null,
) {
    val repo = owner.repository
    val fid = owner.familyId
    val kind = owner.kind
    val day = owner.day
    val editable = owner.editable
    val selectedScope = owner.personId
    val onboardKey = if (kind == "medication") "medications" else "supplements"
    val scope = rememberCoroutineScope()
    val isMed = kind == "medication"
    val noun = if (isMed) "medication" else "supplement"
    val understand = rememberRecordExplanation(repo, session)
    fun understandOf(regimen: SupplementOut): (() -> Unit)? =
        understand?.let { { it(com.dossiermd.data.SourceRef(regimen.id, com.dossiermd.data.SourceKind.supplement)) } }
    val members by load(listOf(owner, authorizationGeneration, MembersRefresh.version)) {
        regimenOwnedRequest(onAuthorizationError) { repo.api.members(fid) }
    }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty().filter { it.linked_unit_name == null }
    val memberId = selectedScope.takeIf { it.isNotBlank() }
    if (members == null) {
        com.dossiermd.ui.design.DossierScreen { MutedText("Loading people…") }
        return
    }
    if (members?.isFailure == true || memberList.isEmpty() || (memberId != null && memberList.none { it.id == memberId })) {
        com.dossiermd.ui.design.DossierScreen {
            MutedText(if(members?.isFailure == true) "Couldn't load people." else "No local profile is available for this regimen.")
        }
        return
    }
    var refresh by remember { mutableStateOf(0) }
    var view by rememberSaveable(owner, authorizationGeneration) { mutableStateOf(if (preselectItemId == null) "today" else "all") }
    var detailId by rememberSaveable(owner, authorizationGeneration) {
        mutableStateOf<String?>(null)
    }
    var addOpen by remember { mutableStateOf(false) }
    var addMemberId by remember { mutableStateOf<String?>(null) }
    var bulkOpen by remember { mutableStateOf(false) }
    var actionsOpen by remember(repo, session.me.id, fid, selectedScope, kind) { mutableStateOf(false) }
    // The detail's own small writes (remove a dose, stop, reactivate) share one guard.
    var detailBusy by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    // Tracks which of doseLog's settles this (re-entrant) composition has already applied.
    // doseLog lives ABOVE the members early-returns above (one per account and family, held by the
    // ViewModel, so it also outlives a switch of scope and of screen), so its settledWrites survives a recovery
    // pass through them; message/refresh do not (they live below the
    // returns, so a recovery recreates them fresh). Seeding this from the CURRENT
    // settledWrites at creation time — rather than 0 — stops the effect below from replaying
    // an old settle (an extra read) the moment this screen re-enters composition after such a
    // recovery. Its sentence cannot replay: doseLog hands each one out once (takeOutcomeFor).
    var appliedSettles by remember { mutableStateOf(doseLog.settledWrites) }
    var editTarget by remember { mutableStateOf<SupplementOut?>(null) }
    var deleteTarget by remember(repo, session.me.id, fid, selectedScope, kind) { mutableStateOf<SupplementOut?>(null) }
    var stopTarget by remember(repo, session.me.id, fid, selectedScope, kind) { mutableStateOf<SupplementOut?>(null) }
    var historyTarget by remember { mutableStateOf<SupplementOut?>(null) }
    var targetHandled by remember { mutableStateOf(false) }
    val targetRequester = remember { BringIntoViewRequester() }
    var logEarlierTarget by remember { mutableStateOf<SupplementOut?>(null) }
    /** The person the tracked-dose sheet (the quick-add "Dose" target) opens on, or null. */
    var quickDoseFor by remember { mutableStateOf<String?>(null) }
    fun changeView(next: String) {
        if (view == next) return
        view = next
        detailId = null
        addOpen = false
        addMemberId = null
        bulkOpen = false
        actionsOpen = false
        message = null
        editTarget = null
        deleteTarget = null
        stopTarget = null
        historyTarget = null
        logEarlierTarget = null
        quickDoseFor = null
    }
    val extRefresh = SupplementsRefresh.version
    val supplements by load(Triple(fid, selectedScope, "$kind-$refresh-$extRefresh")) {
        regimenOwnedRequest(onAuthorizationError) {
            repo.api.supplements(fid, memberId, includeInactive = true, kind = kind)
        }
    }
    // The dose sheet logs either kind, and "＋ → Dose" lands here on the medication screen, so a
    // supplement logged from it must still show (loggedElsewhere). A failed read only hides those
    // rows: this screen's own list decides everything else.
    val otherKind = if (isMed) "supplement" else "medication"
    val otherRegimens by load(Triple(fid, selectedScope, "$otherKind-$refresh-$extRefresh")) {
        if (session.flag(if (isMed) "supplements" else "medications")) {
            repo.api.supplements(fid, memberId, kind = otherKind)
        } else emptyList()
    }
    // Read-safe: only widens the days of doses to read.
    val otherActive = otherRegimens?.getOrNull().orEmpty().filter { it.kind == otherKind && it.active && !it.course_complete }
    // Every active regimen's OWN day (doseReadWindow): the account's day for the common case, widened
    // when a schedule in another zone is already on another date — its doses are filed on that day.
    // Only a regimen list that ANSWERED can widen it; until then there are no rows to count.
    val intakeWindow = when (val listed = supplements.readFact()) {
        is com.dossiermd.ui.design.ReadFact.Known ->
            doseReadWindow(listed.value.filter { it.active && !it.course_complete } + otherActive, day, presentationAt)
        else -> day to day
    }
    // Through the dose state: this read is what releases a settled dose's guard (readIntakes).
    val todayIntakes by load(Triple(fid, selectedScope, "$day-$refresh-$extRefresh-$intakeWindow")) {
        doseLog.readIntakes(memberId) {
            regimenOwnedRequest(onAuthorizationError) {
                repo.api.supplementIntakes(
                    fid,
                    memberId = memberId,
                    start = intakeWindow.first.toString(),
                    end = intakeWindow.second.toString(),
                )
            }
        }
    }
    val window = if(isMed) 49 else 30
    // The generic intake vault has a bounded lookback; exact aggregate history must not silently use it.
    // Each regimen's figure ends on its own day (regimenAdherence), so the read covers those days.
    val historyWindow = when (val listed = supplements.readFact()) {
        is com.dossiermd.ui.design.ReadFact.Known ->
            doseReadWindow(listed.value.filter { it.active && !it.course_complete }, day, presentationAt, window)
        else -> day.minusDays(window - 1L) to day
    }
    val history by load(Triple(fid, selectedScope, "$day-$refresh-$extRefresh-$historyWindow")) {
        regimenOwnedRequest(onAuthorizationError) {
            if (OfflineState.shortCircuit) throw java.io.IOException("Exact dose history is unavailable offline")
            kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) {
                repo.rawApi.supplementIntakes(
                    fid,
                    memberId = memberId,
                    start = historyWindow.first.toString(),
                    end = historyWindow.second.toString(),
                )
            } ?: throw java.io.IOException("Dose history timed out")
        }
    }
    val eligibleIds = memberList.map { it.id }.toSet()
    // Everyone hides OTHER people's private regimens only. The signed-in person's own private
    // items stay visible and counted — privacy protects them from other readers, not from their
    // owner, and a medication added with "Keep private" on must not vanish from the list the
    // user returns to.
    val selfId = session.selfMemberId
    fun inScope(regimen: SupplementOut) = regimen.member_id in eligibleIds && (memberId == null || regimen.member_id == memberId) &&
        (memberId != null || !regimen.exclude_from_processing || regimen.member_id == selfId)
    // Read-safe: the list shows its own read state.
    val all = supplements?.getOrNull().orEmpty().filter { it.kind == kind && inScope(it) }
    val otherInScope = otherActive.filter(::inScope)
    val linkedItem = all.firstOrNull { it.id == preselectItemId && it.member_id == memberId }
    val missingTarget = preselectItemId != null && supplements?.isSuccess == true && linkedItem == null
    LaunchedEffect(linkedItem?.id, view) {
        if (linkedItem != null && view == "all") {
            androidx.compose.runtime.withFrameNanos { }
            targetRequester.bringIntoView()
        }
    }
    LaunchedEffect(supplements, preselectItemId) {
        if (!targetHandled && supplements?.isSuccess == true) {
            targetHandled = true
            historyTarget = linkedItem
        }
        if (historyTarget != null && all.none { it.id == historyTarget?.id }) historyTarget = null
    }
    /** The owner's first name, for rows and the detail in the Everyone scope. */
    fun ownerName(regimen: SupplementOut): String? =
        if (memberId != null) null else memberList.find { it.id == regimen.member_id }?.display_name?.substringBefore(" ")
    val selectedRegimen = all.firstOrNull { it.id == detailId }
    LaunchedEffect(supplements, detailId) {
        if (supplements?.isSuccess == true && detailId != selectedRegimen?.id) {
            detailId = null
            editTarget = null
            deleteTarget = null
            historyTarget = null
            logEarlierTarget = null
            message = null
        }
    }
    val active = all.filter { it.active && !it.course_complete }
    // The durable queue's snapshot (rememberPendingWrites keeps the last one through a transient
    // cipher failure — readQueueOrKeep), projected onto each regimen's own day. The quick-dose
    // sheet counts from the same snapshot.
    val captureRead = rememberPendingCaptures(repo, fid, session.me.id)
    val pendingWrites = captureRead.writes
    val doseProjection = remember(fid, session.me.id, memberId) { com.dossiermd.data.offline.PendingProjection<SupplementIntakeOut>() }
    val captureWrites = pendingWrites + doseLog.provisionalWrites(fid)
    val unconfirmedDose = projectIntakes(emptyList(), captureWrites.filter { it.confirmedId == null }, all + otherInScope, fid, day).isNotEmpty()
    val intakeBaseline = doseProjection.baseline(todayIntakes?.getOrNull(), !captureRead.ready || unconfirmedDose, todayIntakes?.isFailure == true)
    val projectedWrites = doseProjection.update(captureWrites, intakeBaseline.orEmpty().map { it.id }.toSet())
    OnCaptureConfirmed(pendingWrites, fid, setOf("supplement_intake")) { refresh++ }
    LaunchedEffect(pendingWrites) { doseLog.handoff(pendingWrites.map { it.idempotencyKey }.toSet()) }
    // Writes only need the regimen list — `logSupplementIntake` queues offline regardless
    // of whether today's intake history could be read, and blocking it on `todayIntakes` left a
    // user unable to log ANY dose offline on a fresh install (nothing vaulted yet) even though
    // the regimen list loaded fine. `countsKnown` gates the "N of M taken" figures specifically,
    // since those numbers really are wrong (not merely delayed) when today's intakes failed —
    // and it ALSO gates the per-row "Due" state and the bulk shortcut below: a
    // regimen already taken and synced from another device must not render as a confident,
    // swipeable "Due" row (or get swept up by "Mark all taken") when this device simply couldn't
    // read what was already logged.
    val ready = supplements?.isSuccess == true
    val countsKnown = ready && intakeBaseline != null
    val intakes = projectIntakes(intakeBaseline.orEmpty(), projectedWrites, all + otherInScope, fid, day)
    // Each regimen's doses on ITS day (dosesOnScheduleDay) — the read may span neighbouring dates.
    val dosesBySupp = all.associate { it.id to dosesOnScheduleDay(it, intakes, day, presentationAt) }
    fun withOwner(row: RegimenDoseRow) = if(memberId != null) row else row.copy(subtitle = listOfNotNull(
        ownerName(row.regimen),
        row.subtitle.takeIf { it.isNotBlank() }).joinToString(" · "))
    val rows = regimenDoseRows(active, intakes, day, intakesKnown = countsKnown, now = presentationAt).map(::withOwner)
    // Doses of the other kind, taken only: nothing here is owed on this screen or counted in its header.
    val loggedElsewhere = regimenDoseRows(otherInScope, intakes, day, intakesKnown = countsKnown, now = presentationAt)
        .filter { it.taken }.map(::withOwner)
    // A settled batch re-reads today's intakes — only a settle this composition hasn't already
    // applied (see appliedSettles above). Its sentence replaces the screen's message only in a scope
    // holding the people whose doses it was about (Everyone holds them all): a dose ticked for Maya
    // that settles after a switch to Robert waits in doseLog and is taken — on this pass, or when her
    // scope mounts again — by her view, never shown on his. Taken once, so it is never replayed.
    LaunchedEffect(doseLog.settledWrites) {
        if (doseLog.settledWrites > appliedSettles) {
            appliedSettles = doseLog.settledWrites
            refresh++
        }
        doseLog.takeOutcomeFor(memberId)?.let { message = it.text }
    }
    fun blockedFor(regimenId: String): Boolean = doseLog.blockedFor(regimenId)
    // What each regimen owes TODAY under its schedule (0 on a day it skips — dueTargetOn), so
    // neither "Mark all taken" nor the header's count reaches a dose that isn't due.
    val dueTargets = active.associate { it.id to (dueTargetOn(it, day, presentationAt) ?: 0) }
    val targets = active.mapNotNull { s ->
        val left = ((dueTargets[s.id] ?: 0) - dosesBySupp[s.id].orEmpty().size).coerceAtLeast(0)
        if(left > 0) s to left else null
    }
    // "Mark all taken" covers what is not already pending; arming it displaces (commits) an
    // open window rather than waiting for it. It empties out entirely when
    // today's counts are unknown — a single tap would mark every active regimen taken while
    // genuinely blind to what another device already logged. Per-row logging (with the row's
    // own unknown-state marker) stays available; only the bulk shortcut is withheld.
    val bulkTargets = if (countsKnown) targets.filter { !blockedFor(it.first.id) } else emptyList()
    val expected = active.sumOf { dueTargets[it.id] ?: 0 }
    val taken = active.sumOf { s -> minOf(dosesBySupp[s.id].orEmpty().size, dueTargets[s.id] ?: 0) }
    val scopeName = memberList.find { it.id == memberId }?.display_name ?: "everyone"
    val configuration = LocalConfiguration.current
    val twoPane = isTwoPane()
    val compactLandscape = configuration.screenHeightDp < 600 &&
        configuration.screenWidthDp > configuration.screenHeightDp
    val showTwoPane = twoPane &&
        !(isMed && compactLandscape && view == "today" && detailId == null)
    val doseGrid = isMed && configuration.screenWidthDp >= 600 && !showTwoPane
    val shellBelow = com.dossiermd.ui.design.LocalScreenBelow.current
    // One person's own scope counts their private regimens (as the per-row ring does); Everyone
    // keeps the caregiver overview's exclusion.
    val adherence = if(history?.isSuccess == true && supplements?.isSuccess == true)
        // Read-safe: computed only when both reads landed.
        regimenAdherence(active, history?.getOrNull().orEmpty(), day, window, includePrivate = memberId != null) else null
    fun selectRegimen(id: String) {
        val next = if (!twoPane && detailId == id) null else id
        if (detailId != next) {
            message = null
            editTarget = null
            deleteTarget = null
            historyTarget = null
            logEarlierTarget = null
        }
        detailId = next
    }

    /**
     * The one dose transaction: swipe, ring tap and "Mark all taken" all arm the five-second undo
     * window and nothing is written until it closes. A second action on
     * ANOTHER row is allowed while a window is open — it displaces the first, which commits on the
     * ViewModel scope so leaving the screen cannot cancel it. The same regimen is guarded.
     */
    fun deferDoses(doses: List<Pair<SupplementOut, Int>>) {
        if (!editable || !ready) return
        doseLog.defer(doses, captureInstant())
    }
    /** Writes one dose now — the detail page's explicit button, not a pocketable gesture — under the
     *  dose state's own guard. */
    fun logNow(regimen: SupplementOut) {
        if (editable) doseLog.logNow(regimen, captureInstant())
    }
    /** Who a form opened from this screen writes for: the scoped person, else the one selected
     *  app-wide, else the signed-in user's own record, else the first local person. Every form
     *  here carries a person switcher, so this is a starting point rather than a decision. */
    fun formMemberId(): String = memberId
        ?: ActivePerson.memberId?.takeIf { id -> memberList.any { it.id == id } }
        ?: selfId?.takeIf { id -> memberList.any { it.id == id } }
        ?: memberList.first().id
    /** Opens the add form for the selected person, else the active person, else self. The form
     *  carries a person switcher, so no separate "who is this for?" step is needed. */
    fun add() {
        if(!editable) return
        addMemberId = formMemberId()
        addOpen = true
    }
    ConsumeQuickAdd(if (isMed) "medication" else "supplement") { resolve ->
        if (editable) {
            add()
            resolve(QuickAddResolution.Opened)
        } else resolve(QuickAddResolution.Declined)
    }
    // The add sheet's (and Search's, and Today's quick-log tile's) "Dose" target: recording that
    // something already tracked WAS TAKEN, which is a different act from adding it to the regimen.
    // It opens the tracked-dose sheet (QuickDoseSheet) for the scoped person,
    // else the header's — never the free-text one-off dose form, whose dose counts toward nothing —
    // and its write goes through THIS screen's shared dose state, so the row it logs is guarded
    // like a ticked one and the Undo/outcome line shows here.
    ConsumeQuickAdd("dose") { resolve ->
        if (editable) {
            quickDoseFor = formMemberId()
            resolve(QuickAddResolution.Opened)
        } else resolve(QuickAddResolution.Declined)
    }
    val doseCard: @Composable (RegimenDoseRow, Modifier) -> Unit = { row, modifier ->
        val rowBlocked = blockedFor(row.regimen.id)
        SwipeRow(
            start = if(editable && !rowBlocked && row.actionable) {
                SwipeAction("Mark taken", Icons.Outlined.Check, Tone.SAGE) {
                    deferDoses(listOf(row.regimen to 1))
                }
            } else null,
            modifier = modifier.fillMaxWidth(),
        ) {
            RegimenChecklistRow(
                row = row,
                enabled = editable && !rowBlocked,
                compact = compactLandscape && isMed,
                selected = if (twoPane) detailId == row.regimen.id else null,
                onLog = { deferDoses(listOf(row.regimen to 1)) },
                onOpen = { selectRegimen(row.regimen.id) },
            )
        }
    }

    val loggedElsewhereSection: @Composable () -> Unit = {
        if (view == "today" && loggedElsewhere.isNotEmpty()) {
            SectionLabel(if (isMed) "Supplements logged today" else "Medications logged today")
            loggedElsewhere.forEach { row ->
                key(row.id) {
                    RegimenChecklistRow(
                        row = row,
                        enabled = false,
                        compact = compactLandscape && isMed,
                        onLog = {},
                        onOpen = { onOpenItem(row.regimen.kind, row.regimen.member_id, row.regimen.id) },
                    )
                }
            }
        }
    }

    // ONE add control per screen state (root CLAUDE.md: "one concept, one component, never
    // duplicated"). The pinned footer is it wherever there is room for a footer; compact
    // landscape has none, so the header carries a labelled add of its own there; and while the
    // list is empty the first-run PageSetup's own primary is the add. Never two at once — two
    // visible "Add medication" controls is the duplicate affordance the rule forbids.
    //
    // The add is NOT an item inside the compact-landscape "Log a dose" button's menu: nobody
    // wanting to add a medication presses "Log a dose", which left that one layout with no add
    // affordance at all — the owner's original report, surviving in landscape. The exception is
    // the two-pane landscape states (a regimen selected, or the All view), where the list pane
    // is a fixed 340 dp: a third control there pushes the screen title into an ellipsis, so the
    // add moves into that layout's overflow — which is a plain "Medication actions" kebab, the
    // ordinary place for it, not a button that says it does something else.
    val addFooterVisible = editable && !compactLandscape && supplements?.isSuccess == true &&
        !(all.isEmpty() && onboardingActive(session, onboardKey))
    val addInHeader = editable && compactLandscape && !showTwoPane &&
        !(all.isEmpty() && onboardingActive(session, onboardKey))
    val addInMenu = editable && !addFooterVisible && !addInHeader &&
        !(all.isEmpty() && onboardingActive(session, onboardKey))

    val headerTitle = when {
        isMed && compactLandscape -> "Medications"
        isMed && view == "all" -> "All regimens"
        isMed -> "Doses today"
        else -> "Supplements"
    }
    // The regimen scope's own chip (Regimen places its own, so it carries the same
    // two menu actions the shell's chip does — one menu everywhere).
    val scopeChipActions = shellPersonMenuActions(onManagePeople, onAddPerson)
    val headerTrailing: (@Composable () -> Unit)? = when {
        isMed && compactLandscape -> ({
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                // The scope is named ONCE, by the chip beside this; the summary counts the day.
                // (It used to read "Everyone · 2 of 3 today" next to a chip also reading
                // "Everyone" — the same word twice in the tightest header in the app.)
                if (!showTwoPane && countsKnown) {
                    Text(
                        "$taken of $expected today",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                    )
                }
                // The one person switcher, beside the actions menu rather than inside it.
                PersonChip(
                    repo = repo,
                    familyId = fid,
                    members = memberList,
                    selectedId = selectedScope,
                    onSelect = onSelectedScope,
                    includeEveryone = true,
                    actions = scopeChipActions,
                )
                // The one add for this layout: visible, and named for what it does.
                if (addInHeader) {
                    androidx.compose.material3.IconButton(onClick = ::add) {
                        Icon(Icons.Outlined.Add, contentDescription = "Add $noun")
                    }
                }
                RegimenActionsMenu(
                    expanded = actionsOpen,
                    onExpandedChange = { actionsOpen = it },
                    compact = true,
                    compactButton = !showTwoPane,
                    view = view,
                    onView = ::changeView,
                    editable = editable,
                    // The header's own add control carries it here; this menu is dose actions.
                    showAdd = addInMenu,
                    ready = ready,
                    pendingDoseCount = bulkTargets.sumOf { it.second },
                    onAdd = ::add,
                    onBulk = { bulkOpen = true },
                    doseOptions = rows.filter { it.actionable && !blockedFor(it.regimen.id) }.distinctBy { it.regimen.id },
                    onLog = { regimen -> deferDoses(listOf(regimen to 1)) },
                )
            }
        })
        // The chip (the header carries the shell person chip beside the title) plus
        // whatever bulk action this screen offers — the "Mark all taken" text at normal size, its
        // large-text menu equivalent, or Supplements' own kebab. None of these is a MODE control
        // (Today/All), which moved into the body instead.
        else -> ({
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                PersonChip(
                    repo = repo,
                    familyId = fid,
                    members = memberList,
                    selectedId = selectedScope,
                    onSelect = onSelectedScope,
                    includeEveryone = true,
                    actions = scopeChipActions,
                )
                when {
                    // The chip already takes most of the trailing slot's width, so Meds gets the
                    // same compact kebab Supplements uses at EVERY text size now, not only above
                    // 1.3× — a "Mark all taken" text button here crowded the serif title down to
                    // ~44dp at 360dp/1.3x and ~62dp in the 340dp tablet list pane.
                    isMed -> RegimenActionsMenu(
                        expanded = actionsOpen,
                        onExpandedChange = { actionsOpen = it },
                        compact = false,
                        view = view,
                        onView = ::changeView,
                        editable = editable,
                        showAdd = addInMenu,
                        ready = ready,
                        pendingDoseCount = bulkTargets.sumOf { it.second },
                        onAdd = ::add,
                        onBulk = { bulkOpen = true },
                    )
                    // The kebab renders only when it has something in it: Add lives in the
                    // pinned footer, so on the All view at normal font there is nothing left
                    // for a menu to hold.
                    !isMed && editable && (addInMenu || (view == "today" && targets.isNotEmpty())) -> Box {
                        androidx.compose.material3.IconButton(onClick = { actionsOpen = true }) {
                            Icon(Icons.Outlined.MoreVert, contentDescription = regimenVocabulary(kind).actions)
                        }
                        androidx.compose.material3.DropdownMenu(
                            expanded = actionsOpen,
                            onDismissRequest = { actionsOpen = false },
                        ) {
                            if (addInMenu) {
                                androidx.compose.material3.DropdownMenuItem(
                                    text = { Text("Add supplement") },
                                    onClick = { actionsOpen = false; add() },
                                )
                            }
                            if (view == "today" && targets.isNotEmpty()) {
                                androidx.compose.material3.DropdownMenuItem(
                                    text = { Text("Mark all taken") },
                                    enabled = ready && bulkTargets.isNotEmpty(),
                                    onClick = { actionsOpen = false; bulkOpen = true },
                                )
                            }
                        }
                    }
                }
            }
        })
    }

    /** One small detail write at a time; a failure is reported in place and never signs out. */
    fun detailWrite(failure: String, success: String? = null, handled: (Exception) -> Boolean = { false }, write: suspend () -> Unit) {
        if (detailBusy) return
        detailBusy = true
        scope.launch {
            try {
                regimenOwnedRequest(onAuthorizationError) { write() }
                message = success
                refresh++
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (error: Exception) {
                if (!OfflinePolicy.isSessionRejected(error) && !handled(error)) message = friendlyWriteError(error, failure)
            } finally { detailBusy = false }
        }
    }
    fun removeDose(intakeId: String) = detailWrite("Couldn't remove this dose.") {
        repo.api.deleteSupplementIntake(fid, intakeId)
    }
    fun stopRegimen(regimen: SupplementOut) = detailWrite("Couldn't stop ${regimen.name}.", regimenVocabulary(regimen.kind).stopped) {
        // No `ended_on`: the server ends the period on the schedule's own day.
        repo.api.updateSupplement(fid, regimen.id, SupplementUpdate(active = false).toBody())
    }
    // A restart that would make a second active entry of one name asks first; never confirmed by itself.
    var restartReview by remember { mutableStateOf<Pair<SupplementOut, com.dossiermd.data.RegimenDuplicateReviewDetail>?>(null) }
    fun reactivateRegimen(regimen: SupplementOut, review: com.dossiermd.data.RegimenDuplicateReviewDetail? = null) = detailWrite(
        "Couldn't reactivate ${regimen.name}.", regimenVocabulary(regimen.kind).start,
        handled = { failure -> duplicateReview(failure, regimen.member_id, regimen.kind)?.let { restartReview = regimen to it } != null },
    ) {
        sendRegimen(confirmingDuplicate("""{"active":true}""", review)) {
            repo.api.updateSupplement(fid, regimen.id, it.toRequestBody(JSON_BODY))
        }
    }
    // The two-pane detail pane. Controls DISABLE while this regimen's dose is pending — they
    // never unmount, so a swipe elsewhere cannot make Edit and Log dose vanish for five seconds.
    val regimenDetail: @Composable (SupplementOut) -> Unit = { regimen ->
        key(regimen.id) {
            SectionCard("Regimen details") {
                SupplementRow(
                    regimen,
                    dosesBySupp[regimen.id].orEmpty(),
                    editable,
                    enabled = !blockedFor(regimen.id) && !detailBusy,
                    owner = ownerName(regimen),
                    countsKnown = countsKnown,
                    presentationAt = presentationAt,
                    onLogDose = { logNow(regimen) },
                    onRemoveDose = ::removeDose,
                    onLogEarlier = { logEarlierTarget = regimen },
                    onOpen = { editTarget = regimen },
                    onHistory = { historyTarget = regimen },
                    onStop = { if (regimen.active) { stopTarget = regimen } else reactivateRegimen(regimen) },
                    onDelete = { deleteTarget = regimen },
                    onUnderstand = understandOf(regimen),
                    supply = { SupplyPanel(repo, fid, regimen, editable, onAuthorizationError, supplyMemory) { refresh++ } },
                )
            }
        }
    }
    val listPane: @Composable () -> Unit = {
        com.dossiermd.ui.design.DossierScreen(
        header = {
            com.dossiermd.ui.design.ScreenHeader(
                title = headerTitle,
                titleVariant = when {
                    isMed && compactLandscape -> ScreenTitleVariant.COMPACT_LANDSCAPE
                    isMed && view == "today" -> ScreenTitleVariant.PROMINENT
                    else -> ScreenTitleVariant.STANDARD
                },
                eyebrow = if(isMed) "Track · Regimen" else "Track · Supplements",
                intro = when {
                    view != "today" -> null
                    countsKnown && isMed -> "$taken of $expected taken · $scopeName"
                    countsKnown -> "$taken of $expected scheduled doses taken · $scopeName"
                    else -> scopeName
                },
                trailing = headerTrailing,
                // The header carries only the Regimen hub pills now; the
                // Today/All mode control moved to the first body element above the
                // list it switches, and the scope chip into `trailing` above.
                below = if (compactLandscape && isMed) null else shellBelow,
            )
        },
        // The always-visible add: a pinned footer, reachable at every font size and on both
        // views without scrolling a long checklist to its end (`ScreenFooter`'s purpose).
        footer = if (!addFooterVisible) null else {
            {
                ScreenFooter {
                    OutlinedButton(
                        onClick = ::add,
                        modifier = Modifier.weight(1f).sizeIn(minWidth = Space.hitTarget, minHeight = Space.hitTarget),
                        shape = RoundedCornerShape(12.dp),
                    ) { Text(regimenVocabulary(kind).add) }
                }
            }
        },
        contentSpacing = 9.dp,
    ) {
        // Read-safe: names for refused doses kept on this device.
        RefusedIntakeReceipts(repo, pendingWrites, supplements?.getOrNull().orEmpty(), fid, memberId)
        message?.let { MutedText(it) }
        if (missingTarget) MutedText("This item is no longer available.")
        if(supplements == null) {
            if (doseGrid) {
                repeat(3) {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                        repeat(2) {
                            androidx.compose.material3.Card(
                                Modifier.weight(1f).height(if (compactLandscape) 54.dp else 64.dp),
                            ) {}
                        }
                    }
                }
            } else {
                repeat(5) {
                    androidx.compose.material3.Card(Modifier.fillMaxWidth().height(64.dp)) {}
                }
            }
            MutedText("Loading regimens…")
        } else if(supplements?.isFailure == true) {
            MutedText("Couldn't load regimens.")
            TextButton(onClick = { refresh++ }) { Text("Retry") }
        } else if(all.isEmpty()) {
            // First run: the shared setup prompt with its Skip (recorded as "skipped", as on web).
            // Once the step is done or skipped — or for a read-only viewer — it is the plain empty
            // state (never a second blurred preview) and the pinned "Add" footer is the way in.
            PageSetup(
                session = session,
                pageKey = onboardKey,
                icon = Icons.Outlined.Medication,
                title = "No ${noun}s yet",
                description = if (isMed) {
                    "Add the medications you take to track doses, adherence and reminders."
                } else {
                    "Add the supplements you take to build your stack and track adherence."
                },
                primaryLabel = "Add your current ${noun}s",
                onPrimary = ::add,
                onSkip = { vm.markOnboarding(onboardKey, "skipped") },
                sample = SampleKind.LIST,
                // Same copy as the web page's empty state.
                emptyDescription = if (isMed) {
                    "Medications you add appear here with their schedule, doses and reminders."
                } else {
                    "Supplements you add appear here with their schedule and adherence."
                },
            )
            loggedElsewhereSection()
        } else {
            // Today/All — the first body element, directly above the list it switches,
            // alone: the compact-landscape layout keeps its own menu-item toggle
            // instead (RegimenActionsMenu's `compact` branch).
            if (!(compactLandscape && isMed)) {
                com.dossiermd.ui.design.SegmentedControl(
                    listOf("today" to "Today", "all" to if (isMed) "All regimens" else "All supplements"),
                    view,
                    ::changeView,
                )
            }
            if(view == "today") {
                if(!isMed) RegimenAdherenceCard(adherence, history == null, window)
                when {
                    todayIntakes == null -> MutedText("Loading today's doses…")
                    // A failed intake read must not blank the checklist — the regimen list
                    // (`supplements`) already loaded, `rows` falls back to it with today's taken
                    // count treated as unknown/zero, and "Log dose" still queues offline. Only
                    // when there is nothing to fall back to (no active regimens either) is this
                    // the dead end the old code always showed.
                    rows.isEmpty() && todayIntakes?.isFailure == true -> {
                        MutedText("Today's doses are unavailable. Open a regimen's history to review it.")
                        TextButton(onClick = { refresh++ }) { Text("Retry") }
                    }
                    rows.isEmpty() -> MutedText("No active doses today. Open All to review your regimens.")
                    else -> {
                        if (todayIntakes?.isFailure == true) {
                            MutedText("Today's taken counts couldn't load, so doses below show as due. Logging still works and will sync.")
                            TextButton(onClick = { refresh++ }) { Text("Retry") }
                        }
                        if (doseGrid) {
                            rows.chunked(2).forEach { pair ->
                                Row(
                                    Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.spacedBy(14.dp),
                                ) {
                                    pair.forEach { row ->
                                        key(row.id) { doseCard(row, Modifier.weight(1f)) }
                                    }
                                    if (pair.size == 1) Spacer(Modifier.weight(1f))
                                }
                            }
                        } else {
                            rows.forEach { row -> key(row.id) { doseCard(row, Modifier) } }
                        }
                    }
                }
                loggedElsewhereSection()
                if(isMed && !compactLandscape) RegimenAdherenceCard(adherence, history == null, window)
            } else {
                active.forEach { s ->
                    val select = { selectRegimen(s.id) }
                    Box(
                        Modifier.fillMaxWidth().testTag("regimen-item-${s.id}")
                            .let { if (s.id == preselectItemId) it.bringIntoViewRequester(targetRequester)
                                .border(2.dp, MaterialTheme.colorScheme.primary, RoundedCornerShape(12.dp)) else it }
                            .semantics { selected = s.id == preselectItemId || detailId == s.id }.let { base ->
                            if (twoPane) {
                                base
                                    .semantics(mergeDescendants = true) {
                                        selected = s.id == preselectItemId || detailId == s.id
                                    }
                                    .clickable(onClick = select)
                            } else {
                                base
                            }
                        },
                    ) {
                        SectionCard(onClick = if (twoPane) null else select) {
                            RowItem(
                                s.name,
                                // Everyone: say whose it is — two people on the same drug are
                                // otherwise indistinguishable, and Edit acts on the tapped one.
                                listOfNotNull(ownerName(s), supplementSummary(s).takeIf { it.isNotBlank() },
                                    regimenNextDueLabel(s, if (countsKnown) dosesBySupp[s.id].orEmpty().size else null, presentationAt)).joinToString(" · "),
                                // The supply line, as web's stack card shows it on every item: low
                                // and out carry a tone glyph, the words carry the meaning.
                                below = if (s.supply == null) null else {{ s.supply?.let { SupplyRowLine(it) } }},
                                trailing = {
                                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                        // The short pill; its sentence is listed once below the
                                        // list and describes it for TalkBack.
                                        val reason = regimenHistoryMessage(s)
                                        Text(
                                            supplementAdherencePill(s),
                                            style = MaterialTheme.typography.labelSmall,
                                            modifier = Modifier.semantics { if (reason != null) stateDescription = reason },
                                        )
                                        if (!twoPane) {
                                            Icon(
                                                Icons.AutoMirrored.Outlined.KeyboardArrowRight,
                                                contentDescription = null,
                                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                                modifier = Modifier.size(16.dp),
                                            )
                                        }
                                    }
                                },
                            )
                        }
                    }
                }
                // One explanation region for the list's "Building history" pills: each distinct
                // sentence once. TWIN: web SupplementsPage, iOS SupplementsScreen.
                val historyNotes = active.mapNotNull { regimenHistoryMessage(it) }.distinct()
                if (historyNotes.isNotEmpty()) {
                    Column(
                        Modifier.fillMaxWidth().testTag("regimen-history-notes").padding(horizontal = 4.dp)
                            // Named like web's list and iOS's region.
                            .semantics { contentDescription = "Why some adherence figures are not shown yet" },
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                    ) { historyNotes.forEach { MutedText(it) } }
                }
                val stopped = all.filter { !it.active || it.course_complete }
                if(stopped.isNotEmpty()) SectionCard("Stopped ${noun}s") {
                    stopped.forEach { s ->
                        val select = { selectRegimen(s.id) }
                        Box(
                            Modifier.fillMaxWidth().testTag("regimen-item-${s.id}")
                            .let { if (s.id == preselectItemId) it.bringIntoViewRequester(targetRequester)
                                .border(2.dp, MaterialTheme.colorScheme.primary, RoundedCornerShape(12.dp)) else it }
                                .semantics { selected = s.id == preselectItemId || detailId == s.id }.let { base ->
                                if (twoPane) {
                                    base
                                        .semantics(mergeDescendants = true) {
                                            selected = s.id == preselectItemId || detailId == s.id
                                        }
                                        .clickable(onClick = select)
                                } else {
                                    base
                                }
                            },
                        ) {
                            RowItem(
                                s.name,
                                listOfNotNull(ownerName(s), courseLabel(s) ?: s.ended_on?.takeIf { it.isNotEmpty() }?.let { "${regimenVocabulary(s.kind).stopped} ${fmtDate(it)}" }).joinToString(" · "),
                                onClick = if (twoPane) null else select,
                                trailing = if(!editable) null else {{
                                    TextButton(enabled = !detailBusy, onClick = { reactivateRegimen(s) }) { Text(regimenVocabulary(s.kind).start) }
                                }},
                            )
                        }
                    }
                }
                // Everyone is the default medication scope, so keying the titration tracker on an
                // explicitly selected person hid it from the view a user actually lands on. In
                // Everyone it tracks the signed-in person's own dose changes.
                val medChangeMember = memberId ?: selfId?.takeIf { id -> memberList.any { it.id == id } }
                if(isMed && session.flag("trigger_finder") && medChangeMember != null) {
                    androidx.compose.runtime.key(session.me.id, fid, medChangeMember) {
                        MedChangeCard(
                            repo,
                            session,
                            fid,
                            medChangeMember,
                            day.toString(),
                            onAuthorizationError,
                        )
                    }
                }
            }
        }
        // Below the list, in every state: the first dose stays in the first fold, and someone with
        // no medications yet is who this line is for.
        if (isMed && session.flag("treatments") && onOpenTreatments != null) {
            TextButton(onClick = onOpenTreatments, modifier = Modifier.fillMaxWidth()) {
                Text(TREATMENT_CYCLES_POINTER, modifier = Modifier.fillMaxWidth())
            }
        }
    }
    }
    // The phone detail is its own page, replacing the list until Back or Close; the undo bar sits
    // above this whole owner ([SupplementsScreen]), outside the pane switch.
    val phoneDetail = if (twoPane) null else selectedRegimen
    BackHandler(enabled = phoneDetail != null) { detailId = null }
    Column(Modifier.fillMaxSize()) {
        Box(Modifier.weight(1f)) {
            when {
                showTwoPane -> ListDetailLayout(
                    list = listPane,
                    detail = {
                        val regimen = selectedRegimen
                        if (regimen == null) {
                            CentredState {
                                Text(
                                    "Select a regimen",
                                    style = MaterialTheme.typography.headlineSmall,
                                )
                            }
                        } else {
                            ScreenColumn(
                                "Regimen details",
                                eyebrow = if(isMed) "Track · Regimen" else "Track · Supplements",
                                intro = ownerName(regimen)?.let { "$it · Regimen details." } ?: "Regimen details.",
                            ) {
                                regimenDetail(regimen)
                            }
                        }
                    },
                )
                phoneDetail != null -> RegimenDetailPage(
                    regimen = phoneDetail,
                    todayDoses = dosesBySupp[phoneDetail.id].orEmpty(),
                    countsKnown = countsKnown,
                    presentationAt = presentationAt,
                    owner = ownerName(phoneDetail),
                    eyebrow = if(isMed) "Track · Regimen" else "Track · Supplements",
                    editable = editable,
                    enabled = !blockedFor(phoneDetail.id) && !detailBusy,
                    message = message,
                    onBack = { detailId = null },
                    onLogDose = { logNow(phoneDetail) },
                    onLogEarlier = { logEarlierTarget = phoneDetail },
                    onRemoveDose = ::removeDose,
                    onHistory = { historyTarget = phoneDetail },
                    onEdit = { editTarget = phoneDetail },
                    onStop = { if (phoneDetail.active) { stopTarget = phoneDetail } else reactivateRegimen(phoneDetail) },
                    onDelete = { deleteTarget = phoneDetail },
                    onUnderstand = understandOf(phoneDetail),
                    supply = { SupplyPanel(repo, fid, phoneDetail, editable, onAuthorizationError, supplyMemory) { refresh++ } },
                )
                else -> listPane()
            }
        }
    }
    // A single tap that writes N records keeps its confirmation; the undo bar then follows.
    if (bulkOpen) ConfirmDialog(
        title = "Mark ${bulkTargets.sumOf { it.second }} doses taken?",
        body = "Records the remaining daily targets for $scopeName. Only mark doses you actually took. Weekly and as-needed regimens are excluded.",
        confirmLabel = "Mark taken",
        onConfirm = { bulkOpen = false; deferDoses(bulkTargets) },
        onDismiss = { bulkOpen = false },
    )

    if (addOpen) {
        AddSupplementDialog(
            repo = repo,
            familyId = fid,
            memberId = requireNotNull(addMemberId),
            members = memberList,
            onMemberChange = { addMemberId = it },
            kind = kind,
            defaultPrivate = session.usage?.default_private,
            onAuthorizationError = onAuthorizationError,
            onDismiss = { addOpen = false },
            onOpenItem = { k, person, id -> addOpen = false; onOpenItem(k, person, id) },
            onSaved = { savedFor ->
                message = regimenVocabulary(kind).added
                addOpen = false
                refresh++
                // First item added → the setup step is complete (synced, so it never reappears).
                if (session.onboarding[onboardKey] == null) vm.markOnboarding(onboardKey, "done")
                // Added for someone other than the person on screen: show them, not an unchanged list.
                if (memberId != null && savedFor != memberId) onSelectedScope(savedFor)
            },
        )
    }

    editTarget?.let { s ->
        RegimenEditor(
            repo = repo,
            session = session,
            scope = selectedScope,
            supplement = s,
            personOf = { id -> memberList.find { it.id == id }?.display_name },
            onAuthorizationError = onAuthorizationError,
            onDismiss = { editTarget = null },
            onSaved = { editTarget = null; refresh++ },
            onOpenItem = { k, person, id -> editTarget = null; onOpenItem(k, person, id) },
        )
    }

    restartReview?.let { (regimen, review) ->
        RegimenDuplicateReview(
            review = review, person = memberList.find { it.id == review.member_id }?.display_name, restart = true,
            onConfirm = { restartReview = null; reactivateRegimen(regimen, review) },
            onBack = { restartReview = null },
            onView = { k, person, id -> restartReview = null; onOpenItem(k, person, id) },
        )
    }

    stopTarget?.let { s ->
        val vocabulary = regimenVocabulary(s.kind)
        com.dossiermd.ui.design.FormDialog(
            onDismissRequest = { if (!detailBusy) stopTarget = null },
            title = { Text(vocabulary.stop) },
            text = { Text(vocabulary.stopConfirmation(s.name)) },
            confirmButton = { TextButton(enabled = !detailBusy, onClick = {
                stopTarget = null
                stopRegimen(s)
            }) { Text(vocabulary.stop) } },
            dismissButton = { TextButton(enabled = !detailBusy, onClick = { stopTarget = null }) { Text(vocabulary.keepTaking) } },
        )
    }

    deleteTarget?.let { s ->
        val deletion = rememberFormWrite(listOf(repo, session.me.id, fid, selectedScope, s.id))
        com.dossiermd.ui.design.FormDialog(
            onDismissRequest = { if (!deletion.busy) deleteTarget = null },
            modifier = Modifier.testTag("regimen-delete-confirmation"),
            confirmButton = {
                TextButton(enabled = !deletion.busy, onClick = {
                    deletion.run("Couldn't delete ${s.name}.",
                        write = {
                            regimenOwnedRequest(onAuthorizationError) {
                                repo.api.deleteSupplement(fid, s.id)
                            }
                        },
                        onSuccess = {
                            deleteTarget = null
                            if (detailId == s.id) detailId = null
                            message = null
                            refresh++
                        })
                }) { Text(if (deletion.busy) "Deleting…" else "Delete") }
            },
            dismissButton = { TextButton(enabled = !deletion.busy, onClick = { deleteTarget = null }) { Text("Cancel") } },
            title = { Text("Delete ${s.name}?") },
            text = { Column(Modifier.verticalScroll(rememberScrollState())) {
                Text(regimenVocabulary(s.kind).deleteDescription)
                deletion.error?.let { Text(if (it == VIEW_ONLY_MESSAGE) it else "Couldn't delete ${s.name}. Try again.", color = MaterialTheme.colorScheme.error) }
            } },
        )
    }

    historyTarget?.let { s ->
        SupplementHistoryDialog(
            repo = repo,
            familyId = fid,
            editable = editable,
            supplement = s,
            personName = memberList.find { it.id == s.member_id }?.display_name ?: "Someone",
            today = day,
            onAuthorizationError = onAuthorizationError,
            onDismiss = { historyTarget = null },
            onChanged = { refresh++ },
        )
    }

    logEarlierTarget?.let { s ->
        val earlierWrite = rememberCreateFormWrite(repo, fid, listOf(selectedScope, "earlier", s.id))
        LogEarlierDialog(
            supplement = s,
            busy = earlierWrite.busy,
            error = earlierWrite.error,
            createWrite = earlierWrite,
            onDismiss = { if (!earlierWrite.busy) logEarlierTarget = null },
            onLog = { takenOn, takenAtIso ->
                // Offline-capable (queued + replayed on a transport failure). The keyed runner
                // drops a second tap while this is on the wire and retries only the frozen dose,
                // so the same backdated dose cannot be logged twice.
                val dose = SupplementIntakeCreate(taken_on = takenOn, taken_at = takenAtIso)
                earlierWrite.runKeyed(earlierWrite.snapshotFor(repo, fid, s.member_id, "supplements/${s.id}/log", dose),
                    write = { frozen ->
                        regimenOwnedRequest(onAuthorizationError) {
                            repo.logSupplementIntake(frozen.owner.familyId, s.id, frozen.decoded<SupplementIntakeCreate>(), idempotencyKey = frozen.key)
                        }
                    },
                    onSuccess = { outcome ->
                        message = if(outcome == com.dossiermd.data.QuickLogOutcome.SAVED_OFFLINE) "Dose saved offline." else null
                        logEarlierTarget = null
                        refresh++
                    })
            },
        )
    }

    // The quick-add "Dose" form: the tracked-dose sheet, over this screen's own checklist. Its read
    // and write go through this owner (a rejected session reaches the access page), its write
    // through the ONE dose state (so a row already ticked here cannot be logged twice from it) and
    // through the queued wrapper (so it replays offline). "Add a new …" of this screen's kind opens
    // this screen's own add form; the other kind's lives on its own screen.
    quickDoseFor?.let { doseMemberId ->
        QuickDoseSheet(
            session = session,
            defaultMemberId = doseMemberId,
            members = memberList,
            doseLog = doseLog,
            repo = repo,
            pendingWrites = pendingWrites,
            day = day,
            read = { person ->
                regimenOwnedRequest(onAuthorizationError) { repo.api.supplements(fid, person) }
            },
            readIntakes = { person, window ->
                regimenOwnedRequest(onAuthorizationError) {
                    repo.api.supplementIntakes(
                        fid,
                        memberId = person,
                        start = window.first.toString(),
                        end = window.second.toString(),
                    )
                }
            },
            onDismiss = { quickDoseFor = null },
            onAddNew = { addKind, person ->
                quickDoseFor = null
                if (addKind == kind) {
                    if (editable) {
                        addMemberId = person
                        addOpen = true
                    }
                } else {
                    onOpenRegimen(addKind, person)
                }
            },
        )
    }
}

/**
 * The phone detail page for one regimen: Close/back, the person, the summary card, today's
 * doses, and every management action visible without scrolling. Log dose and Earlier… are
 * pinned in the footer. Controls disable rather than unmount while a write is pending.
 */
@Composable
private fun RegimenDetailPage(
    regimen: SupplementOut,
    todayDoses: List<SupplementIntakeOut>,
    countsKnown: Boolean,
    presentationAt: java.time.Instant,
    owner: String?,
    eyebrow: String,
    editable: Boolean,
    enabled: Boolean,
    message: String?,
    onBack: () -> Unit,
    onLogDose: () -> Unit,
    onLogEarlier: () -> Unit,
    onRemoveDose: (String) -> Unit,
    onHistory: () -> Unit,
    onEdit: () -> Unit,
    onStop: () -> Unit,
    onDelete: () -> Unit,
    onUnderstand: (() -> Unit)? = null,
    /** The item's supply block ([SupplyPanel]), under today's doses. */
    supply: @Composable () -> Unit = {},
) {
    val live = regimen.active && !regimen.course_complete
    com.dossiermd.ui.design.DossierScreen(
        header = {
            Column(Modifier.background(MaterialTheme.colorScheme.surface)) {
                BackChevron(onBack)
                // The chevron above is the one Back (to the list); the header must not also draw the
                // shell's for a pushed route (ScreenColumn's rule).
                CompositionLocalProvider(LocalScreenBack provides null) {
                    com.dossiermd.ui.design.ScreenHeader(
                        title = "Regimen details",
                        eyebrow = eyebrow,
                        intro = owner?.let { "$it · Regimen details" } ?: "Regimen details",
                    )
                }
            }
        },
        footer = if (!(editable && live)) null else {
            {
                ScreenFooter {
                    Button(
                        enabled = enabled,
                        onClick = onLogDose,
                        modifier = Modifier.weight(1f).sizeIn(minWidth = Space.hitTarget, minHeight = Space.hitTarget),
                        shape = RoundedCornerShape(12.dp),
                    ) { Text("Log dose") }
                    OutlinedButton(
                        enabled = enabled,
                        onClick = onLogEarlier,
                        modifier = Modifier.sizeIn(minWidth = Space.hitTarget, minHeight = Space.hitTarget),
                        shape = RoundedCornerShape(12.dp),
                    ) { Text("Earlier…") }
                }
            }
        },
        contentSpacing = 9.dp,
    ) {
        message?.let { MutedText(it) }
        SectionCard("Regimen details") {
            RegimenSummary(regimen, handledToday = if (countsKnown) todayDoses.size else null, at = presentationAt)
            if (live) DoseChips(regimen, todayDoses, enabled = editable && enabled, onRemoveDose = onRemoveDose)
            supply()
            UnderstandRecordAction(onUnderstand)
        }
        SectionCard("Manage") {
            RowItem("History", "Every logged dose, by day", onClick = onHistory)
            if (editable) {
                RowItem("Edit", "Dose, schedule, reminders and privacy", onClick = if (enabled) onEdit else null)
                RowItem(
                    if (regimen.active) regimenVocabulary(regimen.kind).stop else regimenVocabulary(regimen.kind).start,
                    if (regimen.active) "Keeps the history; reactivate any time" else "Back onto the active list",
                    onClick = if (enabled) onStop else null,
                )
                RowItem("Delete", regimenVocabulary(regimen.kind).deleteDescription, onClick = if (enabled) onDelete else null, showDivider = false)
            }
        }
    }
}

/** The person slot of the add form: the shared switcher when there is a choice, a name when
 *  there is not (or while the form is busy). */
@Composable
private fun RegimenPersonSlot(
    repo: DossierMDRepository,
    familyId: String,
    members: List<MemberDto>,
    selectedId: String,
    enabled: Boolean,
    onSelect: (String) -> Unit,
) {
    val selected = members.find { it.id == selectedId }
    if (members.size < 2 || !enabled) {
        Text(
            selected?.display_name?.substringBefore(" ").orEmpty().ifBlank { "Person" },
            modifier = Modifier.padding(horizontal = 12.dp),
            style = MaterialTheme.typography.labelLarge,
        )
        return
    }
    val people = remember(members) { members.map { SwitchablePerson(it.id, it.display_name) } }
    PersonSwitcherChip(
        people = people,
        selectedId = selectedId,
        onSelect = { onSelect(it.id) },
        modifier = Modifier.padding(end = 6.dp),
        avatar = { person, size ->
            val member = members.find { it.id == person.id }
            if (member == null) {
                GeneratedCircle(person.displayName, size)
            } else {
                MemberAvatar(
                    repo = repo,
                    familyId = familyId,
                    memberId = member.id,
                    name = member.display_name,
                    hasPhoto = member.has_photo,
                    size = size,
                    photoScanStatus = member.photo_scan_status,
                )
            }
        },
    )
}

/** Actions only — the person switcher is the shared [PersonChip], rendered beside this at
 *  every size, with the household-wide "Everyone" option the regimen scope adds. */
@Composable
private fun RegimenActionsMenu(
    expanded: Boolean,
    onExpandedChange: (Boolean) -> Unit,
    compact: Boolean,
    compactButton: Boolean = true,
    view: String,
    onView: (String) -> Unit,
    editable: Boolean,
    ready: Boolean,
    pendingDoseCount: Int,
    onAdd: () -> Unit,
    onBulk: () -> Unit,
    /** False where the screen's pinned footer already carries the one "Add medication". */
    showAdd: Boolean = true,
    doseOptions: List<RegimenDoseRow> = emptyList(),
    onLog: (SupplementOut) -> Unit = {},
) {
    val canAdd = editable && showAdd
    val canBulk = editable && view == "today" && pendingDoseCount > 0
    // An empty menu is not an affordance: render the button only when it opens onto something.
    if (!compact && !canAdd && !canBulk) return
    Box {
        if (compact && compactButton) {
            androidx.compose.material3.Button(
                onClick = { onExpandedChange(true) },
                contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 14.dp),
            ) { Text("Log a dose") }
        } else {
            androidx.compose.material3.IconButton(onClick = { onExpandedChange(true) }) {
                Icon(Icons.Outlined.MoreVert, contentDescription = regimenVocabulary("medication").actions)
            }
        }
        androidx.compose.material3.DropdownMenu(
            expanded = expanded,
            onDismissRequest = { onExpandedChange(false) },
        ) {
            if (compact && editable && doseOptions.isNotEmpty()) {
                doseOptions.forEach { row ->
                    androidx.compose.material3.DropdownMenuItem(
                        text = { Text("Log ${row.title}") },
                        enabled = ready,
                        onClick = {
                            onExpandedChange(false)
                            onLog(row.regimen)
                        },
                    )
                }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            }
            if (compact) {
                val target = if (view == "today") "all" else "today"
                androidx.compose.material3.DropdownMenuItem(
                    text = { Text(if (target == "all") "All regimens" else "Doses today") },
                    onClick = {
                        onExpandedChange(false)
                        onView(target)
                    },
                )
            }
            if (canAdd) {
                androidx.compose.material3.DropdownMenuItem(
                    text = { Text(regimenVocabulary("medication").add) },
                    onClick = {
                        onExpandedChange(false)
                        onAdd()
                    },
                )
            }
            if (canBulk) {
                androidx.compose.material3.DropdownMenuItem(
                    text = { Text("Mark all taken") },
                    enabled = ready,
                    onClick = {
                        onExpandedChange(false)
                        onBulk()
                    },
                )
            }
        }
    }
}

/** Pick a past date + time and log a forgotten/backdated dose. Busy disables both buttons and
 *  the pickers, so a double tap cannot log the same backdated dose twice; the error stays in
 *  the dialog with the chosen date and time. */
@Composable
private fun LogEarlierDialog(
    supplement: SupplementOut,
    busy: Boolean,
    onDismiss: () -> Unit,
    onLog: (takenOn: String, takenAtIso: String) -> Unit,
    error: String? = null,
    createWrite: FormWriteState? = null,
) {
    var date by remember { mutableStateOf(today()) }
    var time by remember { mutableStateOf(nowClock()) }
    // Every control locks while the dose is in flight or unresolved; leaving then asks first.
    val locked = createWrite?.editsLocked ?: busy
    var confirmLeave by remember { mutableStateOf(false) }
    FormLeaveConfirmation(confirmLeave, onKeep = { confirmLeave = false }, onLeave = { confirmLeave = false; onDismiss() })
    val close = { if (!busy) { if (createWrite?.snapshot != null) confirmLeave = true else onDismiss() } }
    com.dossiermd.ui.design.FormDialog(
        onDismissRequest = close,
        confirmButton = {
            // A cleared Date or Time has no instant to log (isoAtLocal would throw) — the quick
            // dose sheet's rule.
            val ready = !locked && date.isNotBlank() && time.isNotBlank()
            TextButton(enabled = ready, onClick = { if (ready) onLog(date, isoAtLocal(date, time)) }) {
                Text(if (busy) "Logging…" else "Log")
            }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = close) { Text("Cancel") } },
        title = { Text("Log earlier dose") },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                FormActionMessage(error, onRetry = createWrite.retryAction,
                    failureRevision = createWrite?.failureRevision ?: 0, onStartNewAfterReview = createWrite.startNewAction)
                MutedText(supplement.name)
                DateField("Date", date, enabled = !locked) { date = it }
                TimeField("Time", time, enabled = !locked) { time = it }
            }
        },
        properties = DialogProperties(dismissOnBackPress = !busy, dismissOnClickOutside = !busy),
    )
}

// nowClock() and isoAtLocal() are gone: both are now account-zone helpers in ui/DateFormat.kt,
// shared with NotificationsScreen instead of duplicated per screen.

/** ISO-8601 instant for now (for an additive "log dose"). An INSTANT — correctly zone-free. */
private fun nowInstantIso(): String = java.time.format.DateTimeFormatter.ISO_INSTANT.format(java.time.Instant.now())

/** ↔ web lib/supplements.ts doseChipLabel ↔ iOS Screens/SupplementsScreen.swift doseChipLabel */
internal fun doseChipLabel(time: String, dose: String?): String {
    val d = dose?.trim().orEmpty()
    return if (d.isEmpty()) time else "$time · $d"
}

/** ↔ web lib/supplements.ts removeDoseLabel ↔ iOS Screens/SupplementsScreen.swift removeDoseLabel */
internal fun removeDoseLabel(time: String): String = "Remove dose logged ${if (time == "logged") "earlier" else time}"

/** A dose chip's label: the local clock time it was logged, or "logged" when older. */
private fun doseChipTime(d: SupplementIntakeOut): String {
    val at = d.taken_at ?: return "logged"
    return runCatching {
        java.time.Instant.parse(at)
            .atZone(displayZone())
            .toLocalTime()
            .let { "%02d:%02d".format(it.hour, it.minute) }
    }.getOrDefault("logged")
}

// --- legacy time-of-day ("When") ------------------------------------------

/** Labels for the legacy `timing` value an item saved before dose schedules may still carry
 *  (the schedule's slot labels replaced the picker). Empty value = "Any time" (unset/null). */
private val TIME_OF_DAY = listOf(
    "" to "Any time",
    "morning" to "Morning",
    "noon" to "Noon",
    "afternoon" to "Afternoon",
    "evening" to "Evening",
    "night" to "Night",
    "bedtime" to "Bedtime",
)

private fun timingLabel(timing: String): String =
    TIME_OF_DAY.firstOrNull { it.first == timing }?.second
        ?: timing.replaceFirstChar { it.uppercase() }

/** The legacy time of day a summary still shows ("Bedtime"), or null once any dose carries a
 *  time or a label: the schedule then says when, and the legacy value would repeat or contradict
 *  it ("… · at bedtime · Bedtime"). An item edited since keeps no `timing` (the edit body sends
 *  an explicit null); this covers the rows nobody has re-saved.
 *  Twins: iOS `SupplementsScreen.swift` `legacyTimingLabel`, web SupplementsPage/SupplementsCard. */
internal fun legacyTimingLabel(s: SupplementOut, todayIso: String): String? =
    s.timing?.takeIf { it.isNotBlank() && !slotsCarryWhen(scheduleOf(s, todayIso)) }?.let(::timingLabel)

/** How to take it relative to food/water — the canonical option list + labels, shared by
 *  the add/edit dialogs and the row/summary. Distinct from [TIME_OF_DAY] ("when"). Empty
 *  value = unset (no chip selected; sends null). */
val INTAKE_TIMING = listOf(
    "" to "Unspecified",
    "no_preference" to "No preference",
    "with_food" to "With food",
    "empty_stomach" to "On an empty stomach",
    "before_food" to "Before food",
    "after_food" to "After food",
    "with_water" to "With water",
)

fun intakeTimingLabel(value: String): String =
    INTAKE_TIMING.firstOrNull { it.first == value }?.second
        ?: value.replace('_', ' ').replaceFirstChar { it.uppercase() }

/** Common dose units for the picker — a constrained choice rather than free text, with a
 *  "custom" escape. Twin: web `web/src/lib/supplements.ts` `DOSE_UNITS`. */
val DOSE_UNITS = listOf(
    "mg", "mcg", "g", "IU", "mL", "drops", "spray", "puff",
    "tablet", "capsule", "gummy", "sachet", "unit", "%",
)

// --- ingredient class (structured facet) -----------------------------------
// A lightweight structured class so a non-micronutrient (Nattokinase → enzyme, fish oil →
// fatty_acid) isn't just free text. Same vocabulary as the backend SUPPLEMENT_CLASSES and the
// catalog's `category`. `classifySupplement` is a TWIN of backend
// `app/services/supplement_classify.py classify_supplement` and web
// `web/src/lib/supplements.ts classifySupplement` — keep the ordered rules + `-ase` fallback
// byte-for-byte in sync.
val SUPPLEMENT_CLASSES = listOf(
    "vitamin", "mineral", "botanical", "enzyme", "probiotic",
    "amino_acid", "fatty_acid", "protein", "other",
)

private val SUPPLEMENT_CLASS_LABELS = mapOf(
    "vitamin" to "Vitamin",
    "mineral" to "Mineral",
    "botanical" to "Botanical / herb",
    "enzyme" to "Enzyme",
    "probiotic" to "Probiotic",
    "amino_acid" to "Amino acid",
    "fatty_acid" to "Fatty acid",
    "protein" to "Protein",
    "other" to "Other",
)

// ↔ backend schemas ↔ web supplements.ts ↔ iOS SupplementsScreen.swift.
val MEDICATION_CLASS_LABELS = mapOf(
    "analgesic" to "Pain relief",
    "nsaid" to "Anti-inflammatory medicine",
    "antiplatelet" to "Antiplatelet",
    "antibiotic" to "Antibiotic",
    "ace_inhibitor" to "ACE inhibitor",
    "arb" to "Angiotensin receptor blocker",
    "calcium_channel_blocker" to "Calcium channel blocker",
    "beta_blocker" to "Beta blocker",
    "statin" to "Statin",
    "antidiabetic" to "Diabetes medicine",
    "insulin" to "Insulin",
    "thyroid" to "Thyroid medicine",
    "ppi" to "Proton pump inhibitor",
    "h2_antagonist" to "H2 blocker",
    "bronchodilator" to "Bronchodilator",
    "corticosteroid" to "Corticosteroid",
    "leukotriene_antagonist" to "Leukotriene blocker",
    "antihistamine" to "Antihistamine",
    "ssri" to "SSRI antidepressant",
    "antidepressant" to "Antidepressant",
    "anticonvulsant" to "Anticonvulsant",
    "benzodiazepine" to "Benzodiazepine",
    "anticoagulant" to "Anticoagulant",
    "diuretic" to "Diuretic",
    "supplement_rx" to "Prescribed vitamin or mineral",
    "other" to "Other medicine",
)

fun regimenClassLabel(kind: String?, value: String?): String =
    value?.let { (if (kind == "medication") MEDICATION_CLASS_LABELS else SUPPLEMENT_CLASS_LABELS)[it] }
        ?: if (kind == "medication") "Other medicine" else "Other supplement"

fun supplementClassLabel(value: String?): String = regimenClassLabel("supplement", value)

/** ↔ web/iOS regimenVocabulary: one source for visible and accessible kind copy. */
data class RegimenVocabulary(val add: String, val added: String, val actions: String,
    val reminder: String, val stop: String, val start: String, val stopped: String,
    val deleteDescription: String, val keepTaking: String) {
    fun stopConfirmation(name: String) = "Stop taking $name? Reminders will stop. Your dose history will be kept."
}

fun regimenVocabulary(kind: String?): RegimenVocabulary {
    val noun = if (kind == "medication") "medication" else "supplement"
    val title = if (kind == "medication") "Medication" else "Supplement"
    return RegimenVocabulary("Add $noun", "$title added", "$title actions", "$title reminder",
        "Stop taking", "Start taking again", "Stopped taking",
        "This removes the $noun and its dose history.", "Keep taking")
}

// Ordered (class, keywords) rules — FIRST MATCH WINS; order matters (protein before amino_acid;
// fatty_acid before botanical). Mirrors the web/backend twins exactly.
private val CLASS_KEYWORDS: List<Pair<String, List<String>>> = listOf(
    "enzyme" to listOf("nattokinase", "serrapeptase", "serratiopeptidase", "lumbrokinase",
        "bromelain", "papain", "lipase", "protease", "amylase", "lactase",
        "digestive enzyme", "enzyme"),
    "probiotic" to listOf("probiotic", "lactobacillus", "bifidobacter", "acidophilus",
        "saccharomyces", "cfu"),
    "fatty_acid" to listOf("omega", "fish oil", "krill", "cod liver", "epa", "dha",
        "flax oil", "flaxseed oil", "evening primrose", "mct", "fatty acid"),
    "protein" to listOf("whey", "casein", "collagen", "protein"),
    "vitamin" to listOf("vitamin", "multivitamin", "folate", "folic", "biotin", "niacin",
        "thiamin", "riboflavin", "cobalamin", "ascorbic", "tocopherol", "retinol"),
    "mineral" to listOf("magnesium", "zinc", "iron", "calcium", "potassium", "selenium",
        "iodine", "copper", "manganese", "chromium", "molybdenum", "phosphorus", "boron"),
    "amino_acid" to listOf("amino", "creatine", "glutamine", "taurine", "carnitine", "arginine",
        "citrulline", "lysine", "glycine", "tyrosine", "tryptophan", "theanine", "beta-alanine",
        "cysteine", "nac ", "n-acetyl"),
    "botanical" to listOf("extract", "root", "leaf", "bark", "herb", "botanical", "turmeric",
        "curcumin", "ashwagandha", "ginkgo", "garlic", "ginseng", "echinacea", "milk thistle",
        "rhodiola", "ginger", "green tea", "saw palmetto", "valerian", "elderberry", "berberine",
        "maca"),
)

/** Best-effort ingredient class from a supplement name (one of SUPPLEMENT_CLASSES), for
 *  pre-filling the class chip in the add dialog. Falls back to "other". Mirrors the backend. */
fun classifySupplement(name: String?): String {
    val n = (name ?: "").lowercase()
    if (n.isBlank()) return "other"
    for ((cls, keywords) in CLASS_KEYWORDS) {
        if (keywords.any { it in n }) return cls
    }
    // A trailing "-ase" token (an enzyme) not caught by the explicit list above.
    if (n.replace('-', ' ').split(Regex("\\s+")).any { it.length > 4 && it.endsWith("ase") }) {
        return "enzyme"
    }
    return "other"
}

// --- single-ingredient nutrient recognition --------------------------------
// Twin of web `web/src/lib/supplements.ts derivedSupplementNutrient` + backend
// `derive_supplement_nutrients`: recognise a single-nutrient supplement (Vitamin C, Iron, …)
// from its name + dose so it counts toward the micronutrient view without manual entry. Keep the
// aliases/units in sync across all three. The backend is authoritative; this is for a live hint.
private val NUTRIENT_ALIASES: List<Pair<String, String>> = listOf(
    "vitamin b12" to "vitamin_b12_ug",
    "cobalamin" to "vitamin_b12_ug",
    "vitamin d3" to "vitamin_d_iu",
    "vitamin d2" to "vitamin_d_iu",
    "vitamin d" to "vitamin_d_iu",
    "cholecalciferol" to "vitamin_d_iu",
    "vitamin c" to "vitamin_c_mg",
    "ascorbic acid" to "vitamin_c_mg",
    "vitamin a" to "vitamin_a_ug",
    "folate" to "folate_ug",
    "folic acid" to "folate_ug",
    "iron" to "iron_mg",
    "calcium" to "calcium_mg",
    "magnesium" to "magnesium_mg",
    "zinc" to "zinc_mg",
    "potassium" to "potassium_mg",
    "sodium" to "sodium_mg",
    "fibre" to "fiber_g",
    "fiber" to "fiber_g",
    "protein" to "protein_g",
)
private val MASS_UG = mapOf("g" to 1_000_000.0, "mg" to 1000.0, "mcg" to 1.0)

private fun normDoseUnit(unit: String?): String = when ((unit ?: "").trim().lowercase()) {
    "mcg", "µg", "ug", "microgram", "micrograms" -> "mcg"
    "mg", "milligram", "milligrams" -> "mg"
    "g", "gram", "grams", "gm" -> "g"
    "iu", "i.u.", "iu.", "international unit", "international units" -> "iu"
    else -> (unit ?: "").trim().lowercase()
}

private fun canonicalUnit(key: String): String {
    for (suffix in listOf("_iu", "_mg", "_ug", "_g")) if (key.endsWith(suffix)) return suffix.drop(1)
    return ""
}

/** Best-effort per-dose nutrient a single-ingredient supplement provides, from its name + dose
 *  (e.g. "Vitamin C" @ 500 mg -> "vitamin_c_mg" to 500.0). null when unrecognised or the dose
 *  unit can't be converted (e.g. "1 tablet"). */
fun derivedSupplementNutrient(name: String?, dose: String?, doseUnit: String?): Pair<String, Double>? {
    if (name.isNullOrBlank()) return null
    // Read the way Save reads it, so the hint shows for a comma-decimal "2,5".
    val doseVal = parseAmount(dose ?: "") ?: return null
    if (doseVal <= 0.0) return null
    val low = name.lowercase()
    val key = NUTRIENT_ALIASES.firstOrNull { low.contains(it.first) }?.second ?: return null
    val du = normDoseUnit(doseUnit)
    val amount: Double? = when (canonicalUnit(key)) {
        "iu" -> when {
            du == "iu" -> doseVal
            du in MASS_UG -> doseVal * MASS_UG.getValue(du) * 40.0 // µg -> IU (1 µg = 40 IU)
            else -> null
        }
        "mg" -> if (du in MASS_UG) doseVal * MASS_UG.getValue(du) / 1000.0 else null
        "ug" -> if (du in MASS_UG) doseVal * MASS_UG.getValue(du) else null
        "g" -> if (du in MASS_UG) doseVal * MASS_UG.getValue(du) / 1_000_000.0 else null
        else -> null
    }
    if (amount == null || amount <= 0.0) return null
    return key to (Math.round(amount * 10000.0) / 10000.0)
}

/** Live confirmation that a single-ingredient supplement (e.g. "Vitamin C" @ 500 mg) is
 *  recognised and counted toward daily nutrients — so structured tracking is visible without
 *  opening the "Nutrient contributions" editor. Mirrors the web DerivedNutrientHint. */
@Composable
private fun DerivedNutrientHint(
    name: String,
    dose: String,
    doseUnit: String,
    explicit: Map<String, String> = emptyMap(),
) {
    val d = derivedSupplementNutrient(name, dose, doseUnit) ?: return
    val (key, amount) = d
    // The user's own entered amount wins — don't show the auto hint then.
    if (explicit[key]?.isNotBlank() == true) return
    val amt = if (amount >= 100) Math.round(amount).toString()
    else (Math.round(amount * 10) / 10.0).toString()
    Text(
        "✓ Counted as $amt ${NUTRIENT_UNITS[key] ?: ""} ${NUTRIENT_LABELS[key] ?: key} in your daily nutrient totals.",
        style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.primary,
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(8.dp))
            .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.06f))
            .padding(horizontal = 10.dp, vertical = 6.dp),
    )
}

// A course's end = start + (length − 1) inclusive (so "7 days" from today ends on day 7).
private fun courseEnd(startIso: String, daysStr: String): String? {
    val days = parseCourseDays(daysStr) ?: return null
    return runCatching {
        java.time.LocalDate.parse(startIso).plusDays((days - 1).toLong()).toString()
    }.getOrNull()
}

// Inclusive course length between two ISO dates, for prefilling the edit form.
private fun courseDaysBetween(startIso: String?, endIso: String?): String {
    if (startIso == null || endIso == null) return ""
    return runCatching {
        val n = java.time.temporal.ChronoUnit.DAYS.between(
            java.time.LocalDate.parse(startIso), java.time.LocalDate.parse(endIso),
        ) + 1
        if (n > 0) n.toString() else ""
    }.getOrDefault("")
}

/** Drop a trailing ".0" so "5.0 mg" reads "5 mg" but "2.5 mg" stays.
 * Twin: iOS Screens/SupplementsScreen.swift trimDose. Long.MAX_VALUE rounds UP to 2^63:
 * use an exclusive upper bound before converting; large/non-finite doses keep their text. */
private fun trimDose(d: Double): String =
    if (d.isFinite() && d >= Long.MIN_VALUE.toDouble() && d < Long.MAX_VALUE.toDouble() && d % 1.0 == 0.0) {
        d.toLong().toString()
    } else d.toString()

/** A nonblank malformed nutrient amount blocks Save. */
private fun amountParses(text: String): Boolean = text.isBlank() || parseAmount(text) != null

/** "5 mg" — the regimen's dose (also the quick-dose sheet's prefill); null when unset. */
internal fun doseLine(supplement: SupplementOut): String? = doseLine(supplement.dose, supplement.dose_unit)

/** [doseLine] for a dose not saved yet (an Inbox medication draft's card). */
internal fun doseLine(dose: Double?, unit: String?): String? {
    dose ?: return unit?.takeIf { it.isNotBlank() }
    return buildString {
        append(trimDose(dose))
        unit?.takeIf { it.isNotBlank() }?.let { append(" $it") }
    }
}

/** One-line summary of a supplement (dose · schedule · when · intake timing · brand),
 *  shared by the stack row and the read-only person-profile card so they never drift. The
 *  legacy `timing` shows only while no dose says when ([legacyTimingLabel]). */
fun supplementSummary(supplement: SupplementOut): String = listOfNotNull(
    doseLine(supplement),
    scheduleSummary(supplement),
    legacyTimingLabel(supplement, today()),
    supplement.intake_timing?.takeIf { it.isNotBlank() }?.let { intakeTimingLabel(it) },
    courseLabel(supplement),
    // Ingredient class (skip the noisy "other" bucket).
    supplement.supplement_class?.takeIf { it.isNotBlank() && it != "other" }?.let { regimenClassLabel(supplement.kind, it) },
    supplement.brand?.takeIf { it.isNotBlank() },
).joinToString(" · ")

/** Course status for the summary line, or null for an ongoing med. */
fun courseLabel(s: SupplementOut): String? = when {
    !s.is_course -> null
    s.course_complete -> "Course complete"
    s.days_remaining == 0 -> "Course · ends today"
    s.days_remaining != null -> "Course · ${s.days_remaining}d left"
    else -> "Course"
}

/** The Medications screen's line to Treatment cycles, shown only while `treatments` is on. It
 *  settles which page a repeating course belongs on; regular doses stay in Medications.
 *  TWIN: web `lib/supplements.ts`, iOS `Screens/SupplementsScreen.swift`. */
internal const val TREATMENT_CYCLES_POINTER =
    "On a repeating course of chemo, biologics or infusions? Track it in Treatment cycles."

/** What we say instead of a percentage when the server declined to compute one for a regimen
 *  that DOES have a schedule — it has not been active long enough for the ratio to mean
 *  anything, or nothing was due in the window yet (created on a non-dose day, most of an
 *  every-12-weeks cycle). One vocabulary for every adherence surface: an as-needed item
 *  ([takenAsNeeded], from the schedule) is "As needed"/"PRN", a null on a scheduled regimen is
 *  this. Collapsing the two would call a medication added today "as needed".
 *
 * The sentence says WHY, from the schedule-aware
 *  [AdherenceAvailabilityOut]; null when a figure is available, for as needed and with no
 *  availability. A frozen [archiveWindow] states what it covers and never a future promise.
 *
 *  TWIN: web `lib/supplements.ts` `ADHERENCE_NO_HISTORY`,
 *  iOS `Screens/SupplementsScreen.swift` `ADHERENCE_NO_HISTORY`. */
@Suppress("FunctionName")
fun ADHERENCE_NO_HISTORY(availability: AdherenceAvailabilityOut?, archiveWindow: HistoryWindow? = null): String? {
    if (availability == null || availability.status == "available") return null
    if (availability.status == "start_unknown") return "Add a start date to show adherence."
    if (archiveWindow != null) {
        return "Not enough history at export — this archive covers ${archiveWindow.days} days and ${archiveWindow.expected} expected doses."
    }
    if (availability.status == "waiting" && availability.minimum_days != null) {
        return "Not enough history yet — adherence appears after ${availability.minimum_days} days"
    }
    return ADHERENCE_TOO_SPARSE
}

const val ADHERENCE_TOO_SPARSE = "Not enough history yet — fewer than 3 doses are expected in this scoring period."

/** The short pill a live regimen list shows for a scheduled item with no figure yet; its full
 *  [ADHERENCE_NO_HISTORY] sentence sits once in the list's explanation region and describes it.
 *  Also the neutral word for an aggregate with no schedule-specific prediction.
 *  TWIN: web/iOS `ADHERENCE_BUILDING`. */
const val ADHERENCE_BUILDING = "Building history"

/** Why a live, scheduled regimen has no adherence figure, or null when it has one (or is as
 *  needed, or an available response came without a ratio — the plain [ADHERENCE_BUILDING]
 *  state). Reads the server's `adherence_availability`; a response cached before it existed is
 *  worked out with the same pure helper over the live 30-day window.
 *  TWIN: web/iOS `regimenHistoryMessage`. */
fun regimenHistoryMessage(
    s: SupplementOut,
    todayIso: String = today(),
    now: java.time.Instant = java.time.Instant.now(),
): String? {
    val schedule = scheduleOf(s, todayIso)
    if (schedule.pattern == "as_needed" || s.adherence_30d != null) return null
    return ADHERENCE_NO_HISTORY(availabilityOf(s, todayIso, now))
}

private fun availabilityOf(s: SupplementOut, todayIso: String, now: java.time.Instant): AdherenceAvailabilityOut? {
    // The fallback scores on the schedule's OWN day, as the server's `schedule_today` does.
    val schedule = scheduleOf(s, todayIso)
    val day = schedule.tz?.let { todayIn(it, now) } ?: todayIso
    return s.adherence_availability ?: adherenceAvailability(
        schedule, s.started_on, s.ended_on, day, java.time.LocalDate.parse(day).minusDays(29).toString(),
    )
}

/** Whether the item's schedule can never reach enough doses in the scoring window. */
internal fun tooSparse(s: SupplementOut, todayIso: String, now: java.time.Instant): Boolean =
    availabilityOf(s, todayIso, now)?.status == "too_sparse"

/** The list pill: "As needed", "NN% (30d)" or [ADHERENCE_BUILDING]. */
fun supplementAdherencePill(supplement: SupplementOut): String {
    if (takenAsNeeded(supplement)) return "As needed"
    if (supplement.adherence_30d == null) return ADHERENCE_BUILDING
    return supplementAdherenceLabel(supplement) // the same "NN% (30d)"
}

/** Whether an item is taken as needed — its schedule says so, nothing else. A
 *  scheduled item whose 30-day adherence is null (nothing was due in the window yet: created on
 *  a non-dose day, most of an every-12-weeks cycle) is NOT as needed. Twins: iOS
 *  `takenAsNeeded`, web SupplementsPage `AdherencePill` / SupplementsCard. */
internal fun takenAsNeeded(s: SupplementOut): Boolean = scheduleOf(s, today()).pattern == "as_needed"

/** Adherence label as plain text (e.g. "82% (30d)" / "As needed"), for the read-only
 *  person card — the FULL [regimenHistoryMessage] for a scheduled item with no figure yet (the
 *  card has no list explanation region), never "As needed" ([takenAsNeeded]). */
fun supplementAdherenceLabel(supplement: SupplementOut): String {
    if (takenAsNeeded(supplement)) return "As needed"
    val adherence = supplement.adherence_30d
        ?: return regimenHistoryMessage(supplement) ?: ADHERENCE_BUILDING
    val pct = (adherence.toFloat().coerceIn(0f, 1f) * 100).toInt()
    return "$pct% (30d)"
}

// --- stack row ------------------------------------------------------------

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SupplementRow(
    supplement: SupplementOut,
    todayDoses: List<SupplementIntakeOut>,
    editable: Boolean,
    onLogDose: () -> Unit,
    onRemoveDose: (String) -> Unit,
    onLogEarlier: () -> Unit,
    onOpen: () -> Unit,
    onHistory: () -> Unit,
    /** False while a write for this regimen is pending: controls disable, never unmount. */
    enabled: Boolean = true,
    owner: String? = null,
    countsKnown: Boolean,
    presentationAt: java.time.Instant = java.time.Instant.now(),
    onStop: (() -> Unit)? = null,
    onDelete: (() -> Unit)? = null,
    onUnderstand: (() -> Unit)? = null,
    /** The item's supply block ([SupplyPanel]), under the today control as on web. */
    supply: @Composable () -> Unit = {},
) {
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(10.dp)) {
        RegimenSummary(supplement, owner, if (countsKnown) todayDoses.size else null, presentationAt)
        // TODAY — additive logging: one "Log dose" per dose, a progress indicator that
        // never caps logging, today's doses listed with their own ✕ to undo, and an
        // "Earlier…" backdate option. Mirrors the web control.
        if (supplement.active && editable) {
            TodayControl(
                supplement = supplement,
                todayDoses = todayDoses,
                enabled = enabled,
                onLogDose = onLogDose,
                onRemoveDose = onRemoveDose,
                onLogEarlier = onLogEarlier,
            )
        }
        supply()
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            TextButton(onClick = onHistory) { Text("History") }
            UnderstandRecordAction(onUnderstand)
            if (editable) TextButton(enabled = enabled, onClick = onOpen) { Text("Edit") }
            if (editable && onStop != null) {
                TextButton(enabled = enabled, onClick = onStop) { Text(if (supplement.active) regimenVocabulary(supplement.kind).stop else regimenVocabulary(supplement.kind).start) }
            }
            if (editable && onDelete != null) {
                TextButton(enabled = enabled, onClick = onDelete) { Text("Delete", color = MaterialTheme.colorScheme.error) }
            }
        }
    }
}

/** Name, summary line, storage, the private note, the source link and the adherence ring —
 *  what both the two-pane pane and the phone detail page lead with. */
@Composable
private fun RegimenSummary(supplement: SupplementOut, owner: String? = null, handledToday: Int? = null, at: java.time.Instant = java.time.Instant.now()) {
    Row(
        modifier = Modifier.testTag("regimen-summary"),
        verticalAlignment = Alignment.Top,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(Modifier.weight(1f)) {
            Text(
                supplement.name,
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.SemiBold,
            )
            listOfNotNull(owner, supplementSummary(supplement).takeIf { it.isNotBlank() })
                .joinToString(" · ").takeIf { it.isNotBlank() }?.let { MutedText(it) }
            regimenNextDueLabel(supplement, handledToday, at)?.let { MutedText(it) }
            supplement.storage?.takeIf { it.isNotBlank() }?.let { MutedText("Storage: $it") }
            if (supplement.exclude_from_processing) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Icon(
                        Icons.Outlined.Lock,
                        contentDescription = null,
                        modifier = Modifier.size(14.dp),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    MutedText("Kept private")
                }
            }
            supplement.source_url?.takeIf { it.isNotBlank() }?.let { SourceUrlLink(it) }
        }
        // Circular 30-day adherence ring (the design's per-card gauge).
        AdherenceRing(supplement)
    }
}

/** Circular 30-day adherence gauge (web's per-card ring): a teal arc + the % in the
 *  centre, "PRN" for as-needed items, or [ADHERENCE_NO_HISTORY] for a scheduled item with no
 *  figure yet ([takenAsNeeded], from the schedule: a prescription is never "PRN"). */
@Composable
private fun AdherenceRing(supplement: SupplementOut) {
    val asNeeded = takenAsNeeded(supplement)
    val adherence = supplement.adherence_30d
    if (asNeeded || adherence == null) {
        // The detail pane shows the short state; TalkBack hears the full reason.
        val reason = if (asNeeded) null else regimenHistoryMessage(supplement)
        Box(
            Modifier.widthIn(min = 52.dp, max = 96.dp).heightIn(min = 52.dp)
                .semantics { if (reason != null) stateDescription = reason },
            contentAlignment = Alignment.Center,
        ) {
            Text(
                if (asNeeded) "PRN" else ADHERENCE_BUILDING,
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center,
            )
        }
        return
    }
    val frac = adherence.toFloat().coerceIn(0f, 1f)
    Box(Modifier.size(52.dp), contentAlignment = Alignment.Center) {
        CircularProgressIndicator(
            progress = { frac },
            modifier = Modifier.fillMaxSize(),
            strokeWidth = 4.dp,
            color = MaterialTheme.colorScheme.primary,
            trackColor = MaterialTheme.colorScheme.surfaceVariant,
        )
        Text(
            "${(frac * 100).toInt()}%",
            style = MaterialTheme.typography.labelMedium,
            fontWeight = FontWeight.SemiBold,
        )
    }
}

/** "Today's stack" summary — doses taken vs scheduled today across the active stack, in a
 *  teal-tint card with a small bar gauge (the design's header card). */
@Composable
private fun TodayStackCard(
    list: List<SupplementOut>,
    dosesBySupp: Map<String, List<SupplementIntakeOut>>,
) {
    val target = list.sumOf { it.target_per_day ?: 0 }
    if (target == 0) return // all as-needed — nothing scheduled to total
    val taken = list.sumOf { s ->
        (dosesBySupp[s.id]?.size ?: 0).coerceAtMost(s.target_per_day ?: 0)
    }
    Surface(
        color = MaterialTheme.colorScheme.secondaryContainer,
        shape = MaterialTheme.shapes.medium,
    ) {
        Row(
            Modifier.fillMaxWidth().padding(18.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column {
                SectionLabel("Today's stack", tone = Tone.TEAL)
                Row(verticalAlignment = Alignment.Bottom) {
                    Text(
                        "$taken",
                        style = MaterialTheme.typography.headlineMedium,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSecondaryContainer,
                    )
                    Text(
                        " of $target doses",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSecondaryContainer,
                        modifier = Modifier.padding(bottom = 3.dp),
                    )
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                repeat(target.coerceAtMost(8)) { i ->
                    Box(
                        Modifier
                            .width(9.dp)
                            .height(30.dp)
                            .clip(RoundedCornerShape(3.dp))
                            .background(
                                if (i < taken) MaterialTheme.colorScheme.primary
                                else MaterialTheme.colorScheme.primary.copy(alpha = 0.20f),
                            ),
                    )
                }
            }
        }
    }
}

/** Today's additive logging control: "Log dose" + n/target progress + today's dose
 *  chips (each removable) + an "Earlier…" backdate. The per-day target only drives the
 *  indicator — it never limits how many doses you can log. */
@Composable
private fun TodayControl(
    supplement: SupplementOut,
    todayDoses: List<SupplementIntakeOut>,
    onLogDose: () -> Unit,
    onRemoveDose: (String) -> Unit,
    onLogEarlier: () -> Unit,
    enabled: Boolean = true,
) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        DoseChips(supplement, todayDoses, enabled, onRemoveDose)
        // Primary "Log dose" filled (design) + a quiet "Earlier…" backdate.
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Button(enabled = enabled, onClick = onLogDose) { Text("Log dose") }
            TextButton(enabled = enabled, onClick = onLogEarlier, modifier = Modifier.sizeIn(minWidth = Space.hitTarget, minHeight = Space.hitTarget)) { Text("Earlier…") }
        }
    }
}

/** Progress pill (sage-tint + ✓ when the day's target is met) + today's dose chips, each
 *  removable. Shared by the two-pane control and the phone detail page. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun DoseChips(
    supplement: SupplementOut,
    todayDoses: List<SupplementIntakeOut>,
    enabled: Boolean,
    onRemoveDose: (String) -> Unit,
) {
    val target = supplement.target_per_day
    val count = todayDoses.size
    // A day the schedule skips has nothing due — "Not due today", never "0/1" (as-needed keeps
    // its own treatment: it has no target).
    val notDue = target != null && !isDueToday(supplement, today())
    val met = !notDue && (if (target != null) count >= target else count > 0)
    val progress = when {
        notDue -> "Not due today"
        target != null -> "$count/$target today"
        count > 0 -> "$count logged today"
        else -> "none logged today"
    }
    // They wrap: a row that scrolled sideways hid the end of the line at large text sizes.
    FlowRow(
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
        itemVerticalAlignment = Alignment.CenterVertically,
    ) {
        Surface(
            shape = RoundedCornerShape(50),
            color = if (met) MaterialTheme.colorScheme.secondaryContainer
            else MaterialTheme.colorScheme.surfaceVariant,
        ) {
            Text(
                (if (met) "✓ " else "") + progress,
                style = MaterialTheme.typography.labelMedium,
                color = if (met) MaterialTheme.colorScheme.onSecondaryContainer
                else MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
            )
        }
        todayDoses.forEach { d ->
            val time = doseChipTime(d)
            val pending = d.id.startsWith("pending:")
            DoseChip(doseChipLabel(time, d.dose) + if (pending) " · Pending" else "", time, enabled && !pending) { onRemoveDose(d.id) }
        }
    }
}

/** A removable "today's dose" pill: the logged time + a ✕ to undo that one dose. */
@Composable
private fun DoseChip(label: String, time: String, enabled: Boolean = true, onRemove: () -> Unit) {
    Surface(
        shape = RoundedCornerShape(50),
        color = MaterialTheme.colorScheme.surfaceVariant,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                label,
                style = MaterialTheme.typography.labelMedium,
                // A long label wraps and leaves the ✕ its full size.
                modifier = Modifier.weight(1f, fill = false).padding(start = 10.dp),
            )
            IconButton(
                enabled = enabled,
                onClick = onRemove,
                modifier = Modifier.sizeIn(minWidth = Space.hitTarget, minHeight = Space.hitTarget)
                    .semantics { contentDescription = removeDoseLabel(time) },
            ) {
                Text("✕", style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

/** Clickable "Source" link that opens the supplement's reference URL in the browser.
 *  Shared by the stack row and the read-only person card. */
@Composable
fun SourceUrlLink(url: String) {
    val context = androidx.compose.ui.platform.LocalContext.current
    Text(
        "Source",
        style = MaterialTheme.typography.bodyMedium,
        color = MaterialTheme.colorScheme.primary,
        modifier = Modifier.clickable {
            val normalized = if (url.startsWith("http://") || url.startsWith("https://")) url else "https://$url"
            runCatching {
                context.startActivity(
                    android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse(normalized)),
                )
            }
        },
    )
}

/** A small adherence bar + "NN% (30d)", "As needed" for an as-needed item ([takenAsNeeded], from
 *  the schedule), or [ADHERENCE_NO_HISTORY] for a scheduled one with no figure yet. */
@Composable
private fun AdherenceLine(supplement: SupplementOut) {
    if (takenAsNeeded(supplement)) {
        MutedText("As needed")
        return
    }
    val adherence = supplement.adherence_30d
    if (adherence == null) {
        MutedText(regimenHistoryMessage(supplement) ?: ADHERENCE_BUILDING)
        return
    }
    val frac = adherence.toFloat().coerceIn(0f, 1f)
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        LinearProgressIndicator(progress = { frac }, modifier = Modifier.width(120.dp))
        MutedText("${(frac * 100).toInt()}% (30d)")
    }
}

// --- dose schedule (shared by the dialogs) ---------------------------------

/** Whether any dose carries its own time or label — the legacy `timing` then says nothing more. */
private fun slotsCarryWhen(s: DoseScheduleDto): Boolean = s.slots.any { it.time != null || it.label != null }

/** A legacy time-of-day `timing` that a dose label can say, on an item whose doses don't say
 *  when yet — the one [initialSchedule] moves onto the first dose. */
private fun movableTiming(s: SupplementOut, schedule: DoseScheduleDto): String? =
    s.timing?.takeIf { t -> SLOT_LABELS.any { it.value == t } && schedule.slots.isNotEmpty() && !slotsCarryWhen(schedule) }

/** The editor's starting value: a new item's default, or the item's schedule (a legacy row's
 *  derived one) with a legacy time-of-day `timing` moved onto its dose as that dose's label
 *  when no dose says when yet — the web `defaultRegimen` rule. A schedule that reminds while a
 *  dose has no time (a legacy twice-daily item with one reminder time) would open with Save
 *  blocked, so those doses get a time on open by [setRemind]'s own fill rule, shown before
 *  anything is saved. Twins: web `defaultRegimen`, iOS `editSchedule`. */
internal fun initialSchedule(s: SupplementOut?): DoseScheduleDto {
    if (s == null) return defaultSchedule(resolvedTimeZone())
    val stored = scheduleOf(s, today())
    val timing = movableTiming(s, stored)
    val schedule = if (timing == null) {
        stored
    } else {
        stored.copy(slots = listOf(stored.slots[0].copy(label = timing)) + stored.slots.drop(1))
    }
    return if (schedule.remind && schedule.slots.any { it.time == null }) setRemind(schedule, true) else schedule
}

/** The legacy `timing` the edit dialog sends back while no dose says when: null once
 *  [initialSchedule] moved it onto the first dose (that dose's label owns it now, so choosing
 *  "No label" sends a null for it rather than resending it). Web: `defaultRegimen`'s `legacyTiming`. */
internal fun legacyTiming(s: SupplementOut): String? =
    s.timing?.takeIf { it.isNotBlank() && movableTiming(s, scheduleOf(s, today())) == null }

// Builds the tree: the default Gson leaves every null field out of it.
private val supplementTreeGson = Gson()

// Writes the tree: serializeNulls, so the JsonNull members [toBody] put in reach the wire. A
// default writer (Retrofit's converter included) silently drops them.
private val supplementWireGson = GsonBuilder().serializeNulls().create()

private val JSON_BODY = "application/json; charset=utf-8".toMediaType()

/** This patch as a request body, writing each key in [clear] that it leaves unset as an explicit
 *  JSON null. The endpoint reads an omitted key as unchanged, so a field meant to be CLEARED
 *  needs the explicit null. Only the keys in [clear]: every other unset field stays omitted,
 *  because `serializeNulls()` on the DTO itself would make every edit wipe what it omits. */
internal fun SupplementUpdate.toBody(clear: Set<String> = emptySet()): RequestBody = toPatchJson(clear).toWireBody()

/** [toBody]'s tree before it is written: each key in [clear] the patch leaves unset is a JsonNull. */
private fun SupplementUpdate.toPatchJson(clear: Set<String>): JsonObject {
    val o = supplementTreeGson.toJsonTree(this).asJsonObject
    for (key in clear) if (!o.has(key)) o.add(key, JsonNull.INSTANCE)
    return o
}

private fun JsonObject.toWireBody(): RequestBody = supplementWireGson.toJson(this).toRequestBody(JSON_BODY)

/** The edit dialog's optional fields. Web's edit body sends each one as `x.trim() || null`, so an
 *  emptied field goes to the server as an explicit null. The name is required, and fields the
 *  dialog doesn't edit (`unii_code`, `reminder_times`, …) stay omitted, which means unchanged.
 *  `supply` is one too, but only for a switch-off ([supplementEditPatch]'s `stopSupply`): an
 *  untouched Track supply section sends nothing, and a null there would stop tracking. */
private val EDIT_OPTIONAL_FIELDS = setOf(
    "brand", "dose", "dose_unit", "form", "timing", "intake_timing",
    "route", "prescriber", "source_url", "notes", "storage", "supply",
)

/** The supply settings an object always carries in full (it replaces what is stored),
 *  a blank one as an explicit null like web's body. `on_hand` is not one: it is sent only when set. */
private val SUPPLY_NULLABLE_SETTINGS = listOf("pack_size", "warn_left")

/** Shared decimal grammar, independent of device locale. Twins: web parseNumber, iOS parseAmount. */
internal fun parseAmount(text: String): Double? = parseNumber(text)

/** The edit dialog's PATCH body. Once a dose says when (a time or a label), the legacy `timing`
 *  would contradict it, so the body sends an explicit `"timing": null`; otherwise [legacyTiming]
 *  goes back as it was, and a null there (moved onto a dose, or never set) is sent as an
 *  explicit null too. Every other optional field the user emptied is an explicit null as well.
 *  Follows web's edit body for the schedule, `timing` (`regimenBody`'s `timing: slotsSayWhen ? null
 *  : legacyTiming`) and the trimmed brand/link/storage/route/prescriber; unlike web it keeps the
 *  form, food timing and notes as typed (only a blank one goes to null). The nulls clear the stored
 *  values: the server's `update_supplement` (app/services/supplement.py) reads an explicit null
 *  as a removal.
 *
 *  [dose] is the pair to save, two nulls to clear it. Null leaves both keys out: the dose is as it
 *  opened, so an old half-filled one stays as stored.
 */
internal fun supplementEditBody(
    update: SupplementUpdate,
    legacyTiming: String?,
    dose: RegimenDose?,
    stopSupply: Boolean = false,
): RequestBody = supplementEditPatch(update, legacyTiming, dose, stopSupply).toWireBody()

/** [supplementEditBody] as the JSON tree it writes — what the edit dialog hands an Inbox draft
 *  (draft mode). Its JsonNull members are the clears, and only a null-writing writer keeps them:
 *  a default Gson, Retrofit's converter included, silently drops them. */
internal fun supplementEditPatch(
    update: SupplementUpdate,
    legacyTiming: String?,
    dose: RegimenDose?,
    /** The Track supply switch went off on a tracked item: `"supply": null` stops tracking. */
    stopSupply: Boolean = false,
): JsonObject {
    // An untouched schedule is omitted, and so is its legacy time of day — an
    // unrelated save never re-stamps a zone, re-sends a stored conflict or clears `timing`.
    val scheduleSent = update.schedule != null
    val timing = if (!scheduleSent || update.schedule?.let(::slotsCarryWhen) == true) null else legacyTiming
    var clear = if (dose == null) EDIT_OPTIONAL_FIELDS - setOf("dose", "dose_unit") else EDIT_OPTIONAL_FIELDS
    if (!scheduleSent) clear = clear - "timing"
    // Supply: omitted while untouched (unchanged), an object when changed, null only on switch-off.
    if (!stopSupply || update.supply != null) clear = clear - "supply"
    return update.copy(timing = timing, dose = dose?.dose, dose_unit = dose?.dose_unit).toPatchJson(clear).apply {
        get("supply")?.takeIf { it.isJsonObject }?.asJsonObject?.let { supply ->
            for (key in SUPPLY_NULLABLE_SETTINGS) if (!supply.has(key)) supply.add(key, JsonNull.INSTANCE)
        }
    }
}

/** [s] as wire JSON the way an untouched Save of the edit dialog sends it back — what an Inbox
 *  medication change is compared against ([medicationChanges]). It applies the transforms
 *  Save applies to the schedule, `timing` and the text fields, and no others. The schedule: the dialog opens on
 *  [initialSchedule] (a legacy row's derived schedule, a legacy time of day moved onto its first
 *  dose) and saves it in a zone ([normalizeForSave]). The legacy `timing`: none once a dose says
 *  when ([supplementEditPatch]). The text, as [EditSupplementDialog]'s Save builds it: the name
 *  trimmed; the unit, brand, source link, storage, route and prescriber trimmed, a blank one to null;
 *  the form, food timing and notes as typed, spaces kept, but one that is blank or only
 *  whitespace to null. Every other field goes back as [s] holds it, bar a zero nutrient, which Save
 *  drops (no editor writes one). Built on [recordJson], never `copy()`: a record Gson read can hold
 *  null in a non-null field (an older server's), which `copy()` refuses.
 *  Twin: iOS Screens/SupplementDialogs.swift `supplementAsEdited`, which follows its own Save (that
 *  one trims every text field). */
internal fun supplementAsEdited(s: SupplementOut): JsonObject {
    // Supply is not part of it: a draft host's editor hides Track supply and its body never
    // carries `supply`, so the record as edited keeps its own (web `supplementAsEdited`).
    val opened = initialSchedule(s)
    val schedule = normalizeForSave(opened, scheduleZone(opened, resolvedTimeZone()))
    return recordJson(s).apply {
        add("schedule", recordJson(schedule))
        add("timing", (if (slotsCarryWhen(schedule)) null else legacyTiming(s))?.let(::JsonPrimitive) ?: JsonNull.INSTANCE)
        asSaved("name") { it.trim() }
        for (key in listOf("dose_unit", "brand", "source_url", "storage", "route", "prescriber")) asSaved(key) { it.trim().ifBlank { null } }
        for (key in listOf("form", "intake_timing", "notes")) asSaved(key) { it.ifBlank { null } }
    }
}

/** This tree's [key], when it holds text, as [save] makes it. A null from [save] is an explicit
 *  JsonNull, as Save sends a blank field. */
private fun JsonObject.asSaved(key: String, save: (String) -> String?) {
    val text = get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString ?: return
    add(key, save(text)?.let(::JsonPrimitive) ?: JsonNull.INSTANCE)
}

/** The typed `422 schedule_label_time_conflict` detail in a refused write, read from the
 *  response body (peeked, so the friendly-error path can still read it), or null for anything
 *  else — an unknown code or malformed detail stays a generic, untargeted failure.
 *  TWIN: web `scheduleTimingRefusal` (lib/doseSchedule.ts), iOS `scheduleTimingRefusal`. */
internal fun scheduleTimingRefusal(error: Throwable): ScheduleTimingRefusal? {
    val http = error as? retrofit2.HttpException ?: return null
    if (http.code() != 422) return null
    val body = runCatching { http.response()?.errorBody()?.source()?.peek()?.readUtf8() }.getOrNull() ?: return null
    return scheduleTimingRefusalFromBody(body)
}

internal fun scheduleTimingRefusalFromBody(body: String): ScheduleTimingRefusal? = runCatching {
    val detail = com.google.gson.JsonParser.parseString(body).asJsonObject.getAsJsonObject("detail")
    fun str(key: String): String? =
        detail.get(key)?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
    // A whole, non-negative JSON number only ("0", never "0.5" or "-1").
    val index = detail.get("slot_index")?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isNumber }
        ?.asNumber?.toString()?.takeIf { Regex("^[0-9]{1,3}$").matches(it) }?.toInt()
    val label = str("label")
    val time = str("time")
    if (str("code") != "schedule_label_time_conflict" || index == null) return null
    if (label == null || SLOT_LABELS.none { it.value == label } || time == null || !Regex("^([01][0-9]|2[0-3]):[0-5][0-9]$").matches(time)) return null
    ScheduleTimingRefusal(
        code = "schedule_label_time_conflict",
        message = str("message") ?: return null,
        slot_index = index,
        label = label,
        time = time,
        default_time = str("default_time") ?: return null,
    )
}.getOrNull()

// --- catalogue typeahead (the food, supplement/medication and exercise pickers) ------------

/** The pause and length floor every catalogue typeahead shares — global search's numbers
 *  (`SearchScreen`), so a picker asks once per pause in typing, not once per keystroke. */
internal const val CATALOGUE_DEBOUNCE_MS = 250L
internal const val CATALOGUE_MIN_QUERY = 2

/** The server's answer to "how much of the catalogue did this search cover?" — `suggestions`
 *  (a query under three trimmed characters searches only the family's own and curated items) or
 *  `full`. TWIN: web `useCatalogueSearch.tsx` ↔ iOS `UI/CatalogueSearch.swift`. */
internal const val CATALOGUE_SCOPE_HEADER = "X-Catalogue-Scope"
internal const val CATALOGUE_SUGGESTIONS_NOTE = "Type 3 or more characters to search the full catalogue."

/** One catalogue answer: its rows and the scope it covered (null for a catalogue with no scope). */
internal data class CatalogueAnswer<T>(val items: List<T>, val scope: String? = null)

/** A Retrofit catalogue answer; a non-2xx throws [retrofit2.HttpException] like a plain list method. */
internal fun <T> retrofit2.Response<List<T>>.catalogueAnswer(): CatalogueAnswer<T> {
    if (!isSuccessful) throw retrofit2.HttpException(this)
    return CatalogueAnswer(body().orEmpty(), headers()[CATALOGUE_SCOPE_HEADER])
}

/**
 * One catalogue typeahead and what it may honestly claim about the text now typed.
 *
 * The three pickers used to read `runCatching { … }.getOrDefault(emptyList())` per keystroke, so a
 * catalogue that could not be reached (a proxy's 503, a dead link) looked exactly like one with
 * nothing to offer — and they ACTED on that: "add it as custom", and this screen's IME Done, turned
 * a coded catalogue item into an uncoded free-text duplicate (no UNII code, no default dose, no
 * ingredient class for [classifySupplement]). So in-flight, failed and answered are kept apart, and
 * an answer names the query it answered: a stale answer, or none yet, never stands in for the text
 * now typed. Offering the typed text as custom is honest only under [answeredNothingFor].
 */
@androidx.compose.runtime.Stable
internal class CatalogueSearch<T> {
    var items by mutableStateOf<List<T>>(emptyList()); private set
    var loading by mutableStateOf(false); private set
    var failed by mutableStateOf(false); private set
    /** The scope the last answer covered ([CATALOGUE_SCOPE_HEADER]). */
    var scope by mutableStateOf<String?>(null); private set
    private var answeredQuery by mutableStateOf<String?>(null)
    var attempt by androidx.compose.runtime.mutableIntStateOf(0); private set

    fun retry() { attempt++ }

    /** The catalogue answered [query] — with matches or without. */
    fun answered(query: String): Boolean = !loading && !failed && answeredQuery == query.trim()

    /** The catalogue answered [query] and had nothing: the one state in which "add it as custom"
     *  does not stand in for a catalogue item the read simply could not show. */
    fun answeredNothingFor(query: String): Boolean = answered(query) && items.isEmpty()

    /** The answer for [query] covered only the suggestions, so an empty one is not "the catalogue
     *  has nothing" — say [CATALOGUE_SUGGESTIONS_NOTE] under the results. */
    fun suggestionsOnlyFor(query: String): Boolean =
        query.trim().isNotEmpty() && answered(query) && scope == "suggestions"

    suspend fun search(query: String, read: suspend (String) -> CatalogueAnswer<T>) {
        val q = query.trim()
        failed = false
        if (q.length < CATALOGUE_MIN_QUERY) {
            items = emptyList()
            scope = null
            answeredQuery = null
            loading = false
            return
        }
        loading = true
        kotlinx.coroutines.delay(CATALOGUE_DEBOUNCE_MS)
        // Bounded like every screen read. A newer keystroke cancels this run, and [boundedRead]
        // rethrows that rather than settling it — a stale query never writes over a newer one.
        boundedRead { read(q) }
            .onSuccess { items = it.items; scope = it.scope }
            .onFailure { items = emptyList(); scope = null; failed = true }
        answeredQuery = q
        loading = false
    }
}

/** A [CatalogueSearch] that re-asks as [query] changes, and afresh whenever [keys] change. */
@Composable
internal fun <T> rememberCatalogueSearch(
    query: String,
    vararg keys: Any?,
    read: suspend (String) -> CatalogueAnswer<T>,
): CatalogueSearch<T> {
    val search = remember(*keys) { CatalogueSearch<T>() }
    val latestRead by androidx.compose.runtime.rememberUpdatedState(read)
    LaunchedEffect(search, query, search.attempt) { search.search(query) { latestRead(it) } }
    return search
}

/** The in-flight and failed states, said the same way in every picker. What an ANSWERED empty
 *  search says ("No matches.", "add it as custom") stays each picker's own. */
@Composable
internal fun CatalogueSearchNotice(search: CatalogueSearch<*>) {
    when {
        search.loading -> MutedText("Searching…")
        search.failed -> {
            Box(Modifier.semantics { liveRegion = LiveRegionMode.Polite }) {
                MutedText("Couldn't reach the catalogue. Your search is still here.")
            }
            TextButton(onClick = search::retry) { Text("Try again") }
        }
    }
}

/** Under the results: a suggestions-only answer says how to reach the full catalogue. */
@Composable
internal fun CatalogueScopeNote(search: CatalogueSearch<*>, query: String) {
    if (search.suggestionsOnlyFor(query)) MutedText(CATALOGUE_SUGGESTIONS_NOTE)
}

// --- add dialog -----------------------------------------------------------

/**
 * The add form, as a full page (Close / title / person / scrolling form / pinned action) —
 * the same frame as the log-a-reading page. [memberId] is the preselected person and the
 * person slot lets the user change it; [onSaved] reports who the regimen was created for.
 * [defaultPrivate] seeds "Keep private" from the session synchronously; only when the session
 * does not know it is `/usage` asked, and then under the read deadline so the primary action is
 * never stuck disabled. Unknown still fails closed to private.
 *
 * Draft mode (the Inbox's "Add to your records"): with [onDraft] set, Save hands
 * the [SupplementCreate] to it and writes nothing — no create, and no catalogue save (that toggle is
 * hidden). The person slot is hidden too: the Inbox's "File to" owns the person; [memberId] still
 * stamps the body and the Inbox re-stamps it when it files. So is Keep private: the filing's own
 * decides for everything in it, and a private filing adds no records, so the body is never private.
 * Title, fields and confirm label stay the editor's own. [draft] reopens a saved draft with
 * every field as it was saved, its start date (and so its course end) included. TWIN: web
 * `components/AddSupplementDialog.tsx` (`draft`/`onSubmitDraft`) ↔ iOS
 * `Screens/SupplementDialogs.swift` `AddSupplementDialog(draft:)`.
 */
@Composable
internal fun AddSupplementDialog(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    members: List<MemberDto>,
    onMemberChange: (String) -> Unit,
    kind: String = "supplement",
    defaultPrivate: Boolean?,
    onAuthorizationError: (Throwable) -> Boolean,
    onDismiss: () -> Unit,
    onSaved: (memberId: String) -> Unit,
    draft: SupplementCreate? = null,
    onDraft: ((SupplementCreate) -> Unit)? = null,
    /** Leaves for an entry the person already has. */
    onOpenItem: OpenRegimen? = null,
) {
    val noun = if (kind == "medication") "medication" else "supplement"
    val draftMode = onDraft != null
    var mode by remember { mutableStateOf("search") }
    var query by remember { mutableStateOf("") }
    // One retained keyed attempt per open form: a Save retried after a lost response replays the
    // first create instead of filing a second regimen with a second set of reminders, and every
    // control stays locked while it is in flight or unresolved. TWIN: web AddSupplementDialog.
    val addWrite = rememberCreateFormWrite(repo, familyId, "add-$kind")
    val busy = addWrite.editsLocked
    // "Save to my ${noun}s": the catalogue parent is its own keyed create, frozen with the
    // attempt; once confirmed it is never recreated when only the regimen's answer was lost.
    var catalogParent by remember { mutableStateOf<SupplementCatalogParent?>(null) }
    var confirmDiscard by remember { mutableStateOf(false) }
    var confirmLeave by remember { mutableStateOf(false) }
    FormLeaveConfirmation(confirmLeave, onKeep = { confirmLeave = false }, onLeave = { confirmLeave = false; onDismiss() })

    // Shared supplement fields (prefilled from catalog or typed for custom, or a reopened draft's).
    var name by remember { mutableStateOf(draft?.name.orEmpty()) }
    var brand by remember { mutableStateOf(draft?.brand.orEmpty()) }
    // A named draft was saved from these fields, so one without a dose was saved as not known.
    var dose by remember { mutableStateOf(doseDraft(draft?.dose, draft?.dose_unit, unknown = draft?.name?.isNotBlank() == true)) }
    var form by remember { mutableStateOf(draft?.form.orEmpty()) }
    // When it's taken + optional timed reminders (DoseScheduleEditor).
    var schedule by remember { mutableStateOf(draft?.schedule ?: initialSchedule(null)) }
    // What the editor opened on: a schedule changed from it is typed content (dismissal asks).
    val openedSchedule = remember { schedule }
    // The server's typed timing refusal for the last Save, until the person chooses.
    var timingRefusal by remember { mutableStateOf<ScheduleTimingRefusal?>(null) }
    // Pending only while it still names a slot of this draft (`pendingRefusal`); the last failure
    // being a typed refusal hides Retry even after a choice — Retry would resend the refused bytes.
    val activeRefusal = pendingRefusal(timingRefusal, schedule)
    var lastRefused by remember { mutableStateOf(false) }
    var isCourse by remember { mutableStateOf(draft?.is_course ?: false) } // finite course vs ongoing
    // course length in days
    var courseDays by remember {
        mutableStateOf(draft?.takeIf { it.is_course }?.let { courseDaysBetween(it.started_on, it.ended_on) }.orEmpty())
    }
    var intakeTiming by remember { mutableStateOf(draft?.intake_timing.orEmpty()) } // food/water relationship ("" = unset)
    var sourceUrl by remember { mutableStateOf(draft?.source_url.orEmpty()) }
    var storage by remember { mutableStateOf(draft?.storage.orEmpty()) }
    var route by remember { mutableStateOf(draft?.route.orEmpty()) }
    var prescriber by remember { mutableStateOf(draft?.prescriber.orEmpty()) }
    // "Keep private": exclude from reports, caregiver digest, and the assistant (birth control, HRT…).
    // Seeded from the unit's default_private (mirrors the web Add dialog). The session already
    // holds it after sign-in; the fetch below is only the fallback, and it is deadline-bound. Draft
    // mode has none to seed: the Inbox filing's own Keep private decides.
    var keepPrivate by remember { mutableStateOf(defaultPrivate ?: true) }
    var privacyReady by remember { mutableStateOf(draftMode || defaultPrivate != null) }
    var privacyTouched by remember { mutableStateOf(false) }
    LaunchedEffect(repo, familyId) {
        if (privacyReady) return@LaunchedEffect
        try {
            val resolved = kotlinx.coroutines.withTimeoutOrNull(OfflinePolicy.READ_DEADLINE_MS) {
                regimenOwnedRequest(onAuthorizationError) {
                    repo.api.usage(familyId).default_private
                }
            }
            // Timed out: fail closed (private stays on) rather than strand the form.
            if (resolved != null && !privacyTouched) keepPrivate = resolved
            privacyReady = true
        } catch (cancelled: CancellationException) {
            throw cancelled
        } catch (_: Exception) {
            // Fail closed when the preference cannot be loaded, but do not strand the form.
            privacyReady = true
        }
    }
    // A reopened draft opens on its saved fields, not on an empty search — and offers neither the
    // catalogue Search chip nor "Back to search" (which empties the name): the fields ARE the item.
    // TWIN: iOS Screens/SupplementDialogs.swift AddSupplementDialog `reopened` ↔ web
    // components/AddSupplementDialog.tsx `reopened`.
    val reopened = draft?.name?.isNotBlank() == true
    var picked by remember { mutableStateOf(reopened) }
    val nutrientEdits = remember {
        mutableStateMapOf<String, String>().apply { draft?.nutrients?.forEach { (k, v) -> put(k, trimDose(v)) } }
    }
    // Custom-tab only: also persist this as a reusable catalog item for next time.
    var saveToCatalog by remember { mutableStateOf(false) }
    // Structured identity: an explicit class override ("" = follow the name) + the coded
    // substance (set only when a coded catalog item is picked). A draft's class that its name
    // gives anyway stays "follow the name".
    var classOverride by remember {
        mutableStateOf(draft?.let { d -> d.supplement_class?.takeIf { it != (if (kind == "medication") "other" else classifySupplement(d.name)) } }.orEmpty())
    }
    var uniiCode by remember { mutableStateOf(draft?.unii_code) }
    var uniiDisplay by remember { mutableStateOf(draft?.unii_display) }
    // "Track supply" (ui/SupplyFields.kt). A draft host hides it and never sends supply.
    var supply by remember { mutableStateOf(supplyDraft(null)) }
    val asNeeded = schedule.pattern == "as_needed"
    val supplyForm = form.jsTrim().ifEmpty { null }

    val catalogueSearch = rememberCatalogueSearch<SupplementCatalogItemOut>(query, familyId, kind) { q ->
        regimenOwnedRequest(onAuthorizationError) { repo.api.supplementCatalog(familyId, q, kind).catalogueAnswer() }
    }
    val results = catalogueSearch.items

    // The body Save sends (in draft mode, hands to onDraft).
    fun buildRequest(): SupplementCreate {
        // A new schedule is in the adder's own zone.
        val toSave = normalizeForSave(schedule, scheduleZone(schedule, resolvedTimeZone()))
        // A reopened draft keeps the day it started on, and so its course end: never re-dated to today.
        val startedOn = draft?.started_on ?: today()
        val (amount, unit) = dose.asTyped()
        return SupplementCreate(
            member_id = memberId,
            kind = kind,
            name = name.trim(),
            brand = brand.trim().ifBlank { null },
            dose = amount,
            dose_unit = unit,
            form = form.ifBlank { null },
            intake_timing = intakeTiming.ifBlank { null },
            source_url = sourceUrl.trim().ifBlank { null },
            storage = storage.trim().ifBlank { null },
            route = route.trim().ifBlank { null },
            prescriber = prescriber.trim().ifBlank { null },
            nutrients = nutrientEdits.toNutrientMap(),
            supplement_class = classOverride.ifBlank { if (kind == "medication") "other" else classifySupplement(name) },
            unii_code = uniiCode,
            unii_display = uniiDisplay,
            // The server ignores frequency/reminder_times when a schedule is
            // sent; frequency is its coarse summary.
            frequency = derivedFrequency(toSave),
            is_course = isCourse,
            started_on = startedOn,
            ended_on = if (isCourse) courseEnd(startedOn, courseDays) else null,
            // An "off" nobody chose is left out: the server applies the setting as it is at save time.
            exclude_from_processing = if (draftMode) false else keepPrivate.takeIf { it || privacyTouched },
            schedule = toSave,
            supply = if (draftMode) null else (supplyBody(supply, supplyForm, asNeeded) as? SupplyBody.Track)?.supply,
        )
    }

    val canSave = name.isNotBlank() && privacyReady && !busy && dose.parsed() != null && nutrientEdits.values.all { amountParses(it) } &&
        (!isCourse || parseCourseDays(courseDays) != null) &&
        scheduleProblem(schedule) == null && activeRefusal == null &&
        (draftMode || !supplyBlocksSave(supply, supplyForm, asNeeded))
    // Anything typed makes dismissal ask first (`android/CLAUDE.md` (UI conventions): "if any field has
    // content, dismissal asks"). A draft is lost only on an explicit Discard. A [draft] reopened
    // from the Inbox asks once the form no longer matches what was saved into it — its person aside:
    // the Inbox re-stamps that from "File to" when it files.
    val dirty = if (draft != null) {
        buildRequest().copy(member_id = draft.member_id) != draft
    } else {
        name.isNotBlank() || query.isNotBlank() || dose != DoseDraft() || brand.isNotBlank() ||
            form.isNotBlank() || sourceUrl.isNotBlank() || storage.isNotBlank() || route.isNotBlank() ||
            prescriber.isNotBlank() || courseDays.isNotBlank() || nutrientEdits.values.any { it.isNotBlank() } ||
            schedule != openedSchedule || supply != supplyDraft(null)
    }
    val requestDismiss = {
        if (!addWrite.busy) {
            if (addWrite.snapshot != null) confirmLeave = true
            else if (dirty) confirmDiscard = true else onDismiss()
        }
    }
    if (confirmDiscard) {
        ConfirmDialog(
            title = "Discard this $noun?",
            body = "Nothing has been saved yet.",
            confirmLabel = "Discard",
            destructive = true,
            dismissLabel = "Keep editing",
            onConfirm = { confirmDiscard = false; onDismiss() },
            onDismiss = { confirmDiscard = false },
        )
    }

    FullPageForm(
        onDismissRequest = requestDismiss,
        busy = addWrite.busy,
        title = { Text(regimenVocabulary(kind).add) },
        person = if (draftMode) null else ({
            RegimenPersonSlot(
                repo = repo,
                familyId = familyId,
                members = members,
                selectedId = memberId,
                enabled = !busy,
                // An attempt belongs to one person. One still open to editing stored nothing, so
                // another person's Save starts a new one.
                onSelect = { addWrite.clear(); onMemberChange(it) },
            )
        }),
        confirmButton = {
                // The failure sits WITH the action that produced it. On a full page at a large
                // font the top of the form is off screen when the pinned Save is pressed, so an
                // error rendered above the first field is a save that silently did nothing.
                // A typed timing refusal is answered by a choice in the editor, never a resend of
                // the refused bytes: no Retry while it is pending.
                FormActionMessage(addWrite.error, onRetry = addWrite.retryAction.takeIf { !lastRefused },
                    failureRevision = addWrite.failureRevision, onStartNewAfterReview = addWrite.startNewAction)
                CreateDuplicateReview(addWrite, { id -> members.find { it.id == id }?.display_name }, onView = onOpenItem)
                Button(
                    modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp),
                    shape = RoundedCornerShape(12.dp),
                    enabled = canSave,
                    onClick = create@{
                        if (!canSave) return@create
                        timingRefusal = null; lastRefused = false
                        // Capture amount + unit and the rest of the draft before the catalog await.
                        // Twins: iOS SupplementDialogs.swift AddSupplementDialog; web AddSupplementDialog.tsx.
                        val request = buildRequest()
                        // A draft is the Inbox's to file: nothing is written here.
                        if (onDraft != null) {
                            onDraft(request)
                            return@create
                        }
                        val saveCatalog = saveToCatalog && mode == "custom"
                        // Refused → new key; confirmed → kept for this entry attempt only; an unconfirmed
                        // one keeps its key only for an IDENTICAL body (nextCatalogParentKey).
                        val prior = catalogParent
                        catalogParent = if (!saveCatalog) null else com.dossiermd.data.SupplementCatalogCreate(
                            kind = kind,
                            name = request.name,
                            default_dose = request.dose,
                            default_unit = request.dose_unit,
                            form = request.form,
                            category = request.supplement_class,
                        ).let { body ->
                            val key = nextCatalogParentKey(prior?.key, prior?.body, prior?.refused == true,
                                prior?.confirmedId != null, prior?.entryKey, body, addWrite.snapshot?.key)
                            if (prior != null && key == prior.key) prior else SupplementCatalogParent(key, body)
                        }
                        // One bounded keyed write (the form deadline): the catalogue pre-step shares
                        // it, and at the deadline the outcome is unknown, so Retry replays both keys.
                        addWrite.runKeyed(repo, familyId, memberId, "supplements", request,
                            write = { frozen ->
                                // Custom tab only: the reusable catalog item is created first, as part
                                // of THIS save (twins: the food "Save to my foods" parent; web
                                // AddSupplementDialog). Its failure reaches the keyed runner, so a lost
                                // answer is Retry under this same parent key; only a definitive refusal
                                // lets the next Save freeze a new parent. Catalog picks already exist.
                                catalogParent?.takeIf { it.confirmedId == null }?.let { parent ->
                                    val created = try {
                                        regimenOwnedRequest(onAuthorizationError) {
                                            repo.api.createSupplementCatalog(frozen.owner.familyId, parent.body, parent.key)
                                        }
                                    } catch (refusal: retrofit2.HttpException) {
                                        // Only a definitive refusal frees the next Save to mint a new parent.
                                        if (refusal.code() in 400..499 && !OfflinePolicy.isUnreachable(refusal)) catalogParent = parent.copy(refused = true)
                                        throw refusal
                                    }
                                    validateFormReceipt(created)
                                    catalogParent = parent.copy(confirmedId = created.id, entryKey = frozen.key)
                                }
                                try {
                                    regimenOwnedRequest(onAuthorizationError) {
                                        sendRegimen(frozen.bodyJson) { repo.api.addSupplement(frozen.owner.familyId, frozen.copy(bodyJson = it).requestBody(), frozen.key) }
                                    }
                                } catch (refused: retrofit2.HttpException) {
                                    // Captured BEFORE the generic failure path, then
                                    // rethrown so success never runs; the draft stays as typed.
                                    scheduleTimingRefusal(refused)?.let { timingRefusal = it; lastRefused = true }
                                    throw refused
                                }
                            },
                            // Who the server holds it for: the frozen person, replayed on a retry.
                            onSuccess = { saved -> catalogParent = null; onSaved(saved.member_id) })
                    },
                ) { Text(if (addWrite.busy) "Saving…" else regimenVocabulary(kind).add) }
        },
        text = {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (!reopened) {
                    ChipRow(
                        options = listOf("search" to "Search", "custom" to "Custom"),
                        selected = mode,
                        enabled = !busy,
                        onSelect = {
                            mode = it
                            if (it == "custom") picked = false
                        },
                    )
                }
                if (mode == "search" && !picked) {
                    // Empty search + Enter (or tapping the hint) → Custom tab, name prefilled.
                    val toCustom = {
                        if (!busy) {
                            name = query.trim()
                            mode = "custom"
                            picked = false
                        }
                    }
                    OutlinedTextField(
                        value = query,
                        onValueChange = { query = it },
                        enabled = !busy,
                        label = { Text("Search ${noun}s") },
                        // Examples of the kind being added — never vitamins for a medication.
                        // The web and iOS placeholders, word for word.
                        placeholder = {
                            Text(
                                if (kind == "medication") {
                                    "Search (e.g. metformin, amlodipine)…"
                                } else {
                                    "Search (e.g. vitamin D, magnesium)…"
                                },
                            )
                        },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                        // Only on an ANSWERED "nothing": Done on a failed or unanswered read would
                        // file a coded catalogue item as uncoded free text.
                        keyboardActions = KeyboardActions(onDone = {
                            if (catalogueSearch.answeredNothingFor(query)) toCustom()
                        }),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Column(
                        modifier = Modifier.heightIn(max = 240.dp).verticalScroll(rememberScrollState()),
                    ) {
                        CatalogueSearchNotice(catalogueSearch)
                        if (catalogueSearch.answeredNothingFor(query)) {
                            TextButton(enabled = !busy, onClick = toCustom) {
                                Text("No matches for \"${query.trim()}\" — tap to add it as custom")
                            }
                        }
                        results.forEach { item ->
                            RowItem(
                                title = item.name,
                                subtitle = listOfNotNull(
                                    item.default_dose?.let { d ->
                                        buildString {
                                            append(trimDose(d))
                                            item.default_unit?.let { append(" $it") }
                                        }
                                    },
                                    item.form?.takeIf { it.isNotBlank() },
                                    regimenClassLabel(kind, item.category).takeIf { it.isNotBlank() },
                                    if (item.unii != null) "UNII ${item.unii}" else null,
                                    if (item.is_custom) "yours" else null,
                                ).joinToString(" · "),
                                onClick = if (busy) null else {
                                    {
                                        name = item.name
                                        dose = doseDraft(item.default_dose, item.default_unit)
                                        form = item.form.orEmpty()
                                        // Carry the catalog row's structured identity onto the regimen.
                                        classOverride = item.category.orEmpty()
                                        uniiCode = item.unii
                                        uniiDisplay = if (item.unii != null) item.name else null
                                        picked = true
                                    }
                                },
                            )
                        }
                        CatalogueScopeNote(catalogueSearch, query)
                    }
                } else {
                    if (mode == "search" && picked && !reopened) {
                        TextButton(enabled = !busy, onClick = {
                            picked = false; name = ""; dose = DoseDraft(); classOverride = ""; uniiCode = null; uniiDisplay = null
                        }) { Text("‹ Back to search") }
                    }
                    OutlinedTextField(
                        value = name,
                        // Manually editing the name drops any coded UNII (it may no longer apply).
                        onValueChange = { name = it; uniiCode = null; uniiDisplay = null },
                        enabled = !busy,
                        label = { Text("Name") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    RegimenDoseFields(dose, enabled = !busy) { dose = it }
                    // What one dose adds to the day's nutrients — a supplement's concern, never a
                    // medication's (web hides it on the medication form too).
                    if (kind != "medication") {
                        SupplementNutrientFields(
                            nutrientEdits,
                            name,
                            dose.amount,
                            dose.unit,
                            enabled = !busy,
                        )
                    }

                    Text("Class", style = MaterialTheme.typography.bodyMedium)
                    ChipRow(
                        options = (if (kind == "medication") MEDICATION_CLASS_LABELS.keys.toList() else SUPPLEMENT_CLASSES).map { it to regimenClassLabel(kind, it) },
                        selected = classOverride.ifBlank { if (kind == "medication") "other" else classifySupplement(name) },
                        enabled = !busy,
                        onSelect = { classOverride = it },
                    )
                    uniiCode?.let { code ->
                        Text(
                            "✓ Coded as UNII $code",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.primary,
                        )
                    }

                    Text("Type", style = MaterialTheme.typography.bodyMedium)
                    ChipRow(
                        options = listOf("false" to "Ongoing", "true" to "Course"),
                        selected = isCourse.toString(),
                        enabled = !busy,
                        onSelect = { isCourse = it == "true" },
                    )
                    if (isCourse) {
                        CourseDaysField(courseDays, enabled = !busy) { courseDays = it }
                    }

                    DoseScheduleEditor(schedule, enabled = !busy, refusal = activeRefusal,
                        onRefusalResolved = { timingRefusal = null }) { schedule = it }

                    Text("How to take it", style = MaterialTheme.typography.bodyMedium)
                    ChipRow(
                        options = INTAKE_TIMING,
                        selected = intakeTiming,
                        enabled = !busy,
                        onSelect = { intakeTiming = it },
                    )

                    // Not in draft mode: a filing never carries supply.
                    if (!draftMode) {
                        SupplyFields(supply, { supply = it }, form = supplyForm, asNeeded = asNeeded, enabled = !busy)
                    }

                    // Not in draft mode: the Inbox filing's own Keep private decides.
                    if (!draftMode) {
                        // Locked until the family default has settled: the fail-closed "on" shown
                        // meanwhile is a placeholder the seed may still replace, so it must not read
                        // as a choice the person can rely on (or make) yet.
                        ToggleRow("Keep private", keepPrivate, enabled = !busy && privacyReady) {
                            privacyTouched = true
                            keepPrivate = it
                        }
                        MutedText(
                            REGIMEN_PRIVACY_COPY,
                        )
                    }

                    // Secondary descriptive fields — collapsed by default (brand is not the point).
                    var moreOpen by remember { mutableStateOf(false) }
                    TextButton(enabled = !busy, onClick = { moreOpen = !moreOpen }) {
                        Text(if (moreOpen) "Hide extra details" else "More details (optional)")
                    }
                    if (moreOpen) {
                        OutlinedTextField(
                            value = brand,
                            onValueChange = { brand = it },
                            enabled = !busy,
                            label = { Text("Brand") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        OutlinedTextField(
                            value = form,
                            onValueChange = { form = it },
                            enabled = !busy,
                            label = { Text("Form (e.g. tablet, capsule)") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        if (kind == "medication") {
                            OutlinedTextField(
                                value = route,
                                onValueChange = { route = it },
                                enabled = !busy,
                                label = { Text("Route (oral, topical…)") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth(),
                            )
                            OutlinedTextField(
                                value = prescriber,
                                onValueChange = { prescriber = it },
                                enabled = !busy,
                                label = { Text("Prescriber") },
                                singleLine = true,
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                        OutlinedTextField(
                            value = sourceUrl,
                            onValueChange = { sourceUrl = it },
                            enabled = !busy,
                            label = { Text("Source URL") },
                            singleLine = true,
                            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                            modifier = Modifier.fillMaxWidth(),
                        )
                        OutlinedTextField(
                            value = storage,
                            onValueChange = { storage = it },
                            enabled = !busy,
                            label = { Text("Storage") },
                            placeholder = { Text("e.g. Keep refrigerated") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }

                    // Custom tab only — mirror the web "Save to my supplements/medications for
                    // next time". Not on a draft: saving to the catalogue is a write of its own.
                    if (mode == "custom" && !draftMode) {
                        ToggleRow(
                            "Save to my ${noun}s for next time",
                            saveToCatalog,
                            enabled = !busy,
                            onChange = { saveToCatalog = it },
                        )
                    }
                }
            }
        },
    )
}

/** "Save to my supplements/medications": the catalogue row frozen with the regimen attempt, under
 *  its own key; [confirmedId] is set once the server acknowledged it. TWIN: iOS SupplementDialogs.swift. */
internal data class SupplementCatalogParent(
    val key: String,
    val body: com.dossiermd.data.SupplementCatalogCreate,
    val confirmedId: String? = null,
    /** The server definitively refused this parent (nothing filed): the next Save mints a new key. */
    val refused: Boolean = false,
    /** The entry attempt (its key) the confirmation belongs to: only that entry keeps the parent. */
    val entryKey: String? = null,
)

// --- edit dialog ----------------------------------------------------------

/** The edit dialog with its write: the one editor behind the regimen screens and "Add reminder".
 *  [scope] is what the caller shows; another scope, person or session starts afresh. */
@Composable
internal fun RegimenEditor(
    repo: DossierMDRepository,
    session: Session,
    scope: Any?,
    supplement: SupplementOut,
    personOf: (String) -> String?,
    onAuthorizationError: (Throwable) -> Boolean,
    onDismiss: () -> Unit,
    onSaved: () -> Unit,
    /** Leaves for an entry the person already has. */
    onOpenItem: OpenRegimen? = null,
) {
    val fid = session.activeFamilyId
    val editWrite = rememberFormWrite(listOf(repo, session.me.id, fid, scope, "edit", supplement.id))
    // The typed timing refusal belongs to THIS write's scope: a new item, person or session
    // starts without it.
    var editRefusal by key(repo, session.me.id, fid, scope, supplement.id) {
        remember { mutableStateOf<ScheduleTimingRefusal?>(null) }
    }
    // The Save whose answer was lost, held with [editWrite] (it goes when the dialog does).
    // An edit can carry a supply count; resent under a fresh key after a dose was logged, it
    // would record the count again and cancel that dose. [editAttemptKey] reuses the key only
    // for the identical body. TWIN: iOS RegimenSubmitState.submitEdit / web edit dialog.
    var editAttempt by key(repo, session.me.id, fid, scope, "edit", supplement.id) {
        remember { mutableStateOf<EditAttempt?>(null) }
    }
    // More days on a finished course start it again, beside an active entry of the same name.
    var editReview by key(repo, session.me.id, fid, scope, "edit-review", supplement.id) {
        remember { mutableStateOf<Pair<String, com.dossiermd.data.RegimenDuplicateReviewDetail>?>(null) }
    }
    // The review [editAttempt] confirmed. The attempt is named by the form's own body, so an
    // unchanged Save after a lost confirmation sends the confirmation again under its key.
    var confirmedReview by key(repo, session.me.id, fid, scope, "edit-confirmed", supplement.id) {
        remember { mutableStateOf<com.dossiermd.data.RegimenDuplicateReviewDetail?>(null) }
    }
    fun saveEdit(bodyJson: String, review: com.dossiermd.data.RegimenDuplicateReviewDetail? = null) {
        editRefusal = null // a new attempt answers for itself
        editReview = null
        editWrite.run("Couldn't save ${supplement.name}. Your changes have not been saved.",
            write = {
                // The form's exact bytes name the attempt; they go on the wire, with the
                // confirmation when there is one.
                val attempt = editAttemptKey(editAttempt, bodyJson)
                val confirmed = review ?: confirmedReview.takeIf { attempt.key == editAttempt?.key }
                editAttempt = attempt
                confirmedReview = confirmed
                val sent = if (confirmed == null) bodyJson else confirmingDuplicate(bodyJson, confirmed)
                try {
                    regimenOwnedRequest(onAuthorizationError) {
                        sendRegimen(sent) { repo.api.updateSupplement(fid, supplement.id, it.toRequestBody(JSON_BODY), attempt.key) }
                    }
                } catch (failure: Exception) {
                    // Captured before the generic failure message; rethrown so the
                    // success branch (dismiss + refresh) never runs.
                    scheduleTimingRefusal(failure)?.let { editRefusal = it }
                    duplicateReview(failure, supplement.member_id, supplement.kind)?.let { editReview = bodyJson to it }
                    // DossierMD's own refusal stored nothing: the next Save is a new
                    // attempt. A lost answer (deadline, transport, 5xx) keeps this one.
                    if (!outcomeUnknown(failure)) editAttempt = null
                    throw failure
                }
                editAttempt = null
            },
            onSuccess = onSaved)
    }
    EditSupplementDialog(
        supplement = supplement,
        owner = personOf(supplement.member_id),
        busy = editWrite.busy,
        error = editWrite.error,
        onDismiss = { if (!editWrite.busy) onDismiss() },
        timingRefusal = editRefusal,
        onTimingRefusalResolved = { editRefusal = null },
        onSave = { body -> saveEdit(okio.Buffer().also(body::writeTo).readUtf8()) },
    )
    editReview?.let { (body, review) ->
        RegimenDuplicateReview(
            review = review, person = personOf(review.member_id), restart = true,
            onConfirm = { saveEdit(body, review) },
            onBack = { editReview = null; editWrite.clear() },
            onView = onOpenItem,
        )
    }
}

/**
 * The edit form, on the same full page as Add. [busy] comes from the caller's write state: the
 * primary action and every field disable while a save is on the wire, so a double tap cannot
 * issue two PATCHes and dismissal waits for the receipt. The title names the regimen's kind.
 *
 * Editing is all this form does. Stop/Reactivate and Delete belong to the regimen's detail
 * surface (the phone detail page's Manage card, the two-pane detail's action row) and are NOT
 * repeated here: two "Delete" controls for one regimen is the duplicate affordance the root
 * CLAUDE.md forbids, and it made the delete the user reached depend on which one they found.
 *
 * Draft mode (the Inbox's "Add to your records"): with [onDraft] set, Save hands
 * it the change as the JSON the PATCH would send ([supplementEditPatch] — an emptied field is an
 * explicit null) instead of calling [onSave], and the person label is hidden (the Inbox's "File to"
 * owns the person), as is Keep private (the filing's own decides). To reopen a change, pass the
 * medication with that change applied as [supplement]. TWIN: the edit dialog in web
 * `components/AddSupplementDialog.tsx`
 * (`onSubmitDraft`) ↔ iOS `Screens/SupplementDialogs.swift` `EditSupplementDialog`.
 */
@Composable
internal fun EditSupplementDialog(
    supplement: SupplementOut,
    owner: String?,
    busy: Boolean,
    onDismiss: () -> Unit,
    onSave: (RequestBody) -> Unit,
    error: String? = null,
    /** The server's typed timing refusal for this item's last Save. */
    timingRefusal: ScheduleTimingRefusal? = null,
    onTimingRefusalResolved: () -> Unit = {},
    onDraft: ((JsonObject) -> Unit)? = null,
) {
    val noun = if (supplement.kind == "medication") "medication" else "supplement"
    val draftMode = onDraft != null
    var confirmDiscard by remember { mutableStateOf(false) }
    var name by remember { mutableStateOf(supplement.name) }
    var brand by remember { mutableStateOf(supplement.brand.orEmpty()) }
    val openedDose = remember { doseDraft(supplement.dose, supplement.dose_unit, unknown = true) }
    var dose by remember { mutableStateOf(openedDose) }
    var form by remember { mutableStateOf(supplement.form.orEmpty()) }
    var schedule by remember { mutableStateOf(initialSchedule(supplement)) }
    // What the editor opened on: a schedule changed from it is an unsaved change (dismissal asks).
    val openedSchedule = remember { schedule }
    // Left equal to this, the schedule is not sent or re-checked: a stored label/time
    // conflict stays accepted on an unrelated edit. An explicit timing choice clears it (null),
    // so the chosen schedule is always sent.
    var baseline by remember { mutableStateOf<DoseScheduleDto?>(schedule) }
    val scheduleUntouched = baseline != null && schedule == baseline
    // Pending only while it still names a slot of this draft (`pendingRefusal`).
    val activeRefusal = pendingRefusal(timingRefusal, schedule)
    val keptTiming = remember { legacyTiming(supplement) }
    var isCourse by remember { mutableStateOf(supplement.is_course) }
    var courseDays by remember {
        mutableStateOf(if (supplement.is_course) courseDaysBetween(courseStart(supplement.started_on, supplement.spans), supplement.ended_on) else "")
    }
    var intakeTiming by remember { mutableStateOf(supplement.intake_timing.orEmpty()) } // "" = unset
    var sourceUrl by remember { mutableStateOf(supplement.source_url.orEmpty()) }
    var storage by remember { mutableStateOf(supplement.storage.orEmpty()) }
    var route by remember { mutableStateOf(supplement.route.orEmpty()) }
    var prescriber by remember { mutableStateOf(supplement.prescriber.orEmpty()) }
    var notes by remember { mutableStateOf(supplement.notes.orEmpty()) }
    var classOverride by remember { mutableStateOf(supplement.supplement_class.orEmpty()) }
    var keepPrivate by remember { mutableStateOf(supplement.exclude_from_processing) }
    val nutrientEdits = remember {
        mutableStateMapOf<String, String>().apply {
            supplement.nutrients.orEmpty().forEach { (k, v) -> put(k, formatDecimalInput(v)) }
        }
    }
    // "Track supply" opens on the stored supply (ui/SupplyFields.kt). Hidden in draft mode, where it
    // is neither checked nor sent: the record keeps its own.
    val openedSupply = remember { supplyDraft(supplement.supply) }
    var supply by remember { mutableStateOf(openedSupply) }
    val asNeeded = schedule.pattern == "as_needed"
    val supplyForm = form.jsTrim().ifEmpty { null }
    val supplyBlocked = !draftMode && supplyBlocksSave(supply, supplyForm, asNeeded)
    val fieldsValid = name.isNotBlank() && (dose == openedDose || dose.parsed() != null) &&
        (!isCourse || parseCourseDays(courseDays) != null) && nutrientEdits.values.all { amountParses(it) }

    val dirty = name != supplement.name || brand != supplement.brand.orEmpty() ||
        dose != openedDose ||
        form != supplement.form.orEmpty() || schedule != openedSchedule || isCourse != supplement.is_course ||
        intakeTiming != supplement.intake_timing.orEmpty() ||
        sourceUrl != supplement.source_url.orEmpty() || storage != supplement.storage.orEmpty() ||
        route != supplement.route.orEmpty() || prescriber != supplement.prescriber.orEmpty() ||
        notes != supplement.notes.orEmpty() || classOverride != supplement.supplement_class.orEmpty() ||
        keepPrivate != supplement.exclude_from_processing || supply != openedSupply
    val requestDismiss = {
        if (!busy) {
            if (dirty) confirmDiscard = true else onDismiss()
        }
    }
    if (confirmDiscard) {
        ConfirmDialog(
            title = "Discard your changes?",
            body = "${supplement.name} keeps its saved details.",
            confirmLabel = "Discard",
            destructive = true,
            dismissLabel = "Keep editing",
            onConfirm = { confirmDiscard = false; onDismiss() },
            onDismiss = { confirmDiscard = false },
        )
    }

    FullPageForm(
        onDismissRequest = requestDismiss,
        busy = busy,
        title = { Text("Edit $noun") },
        person = if (draftMode) null else ({
            Text(
                owner?.substringBefore(" ").orEmpty().ifBlank { "Person" },
                modifier = Modifier.padding(horizontal = 12.dp),
                style = MaterialTheme.typography.labelLarge,
            )
        }),
        confirmButton = {
            // Beside the action, not at the top of a page the user has scrolled away from.
            error?.let {
                Text(
                    it,
                    modifier = Modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite },
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                )
            }
            Button(
                modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp),
                shape = RoundedCornerShape(12.dp),
                enabled = fieldsValid && !busy &&
                    (scheduleUntouched || scheduleProblem(schedule) == null) && activeRefusal == null && !supplyBlocked,
                onClick = save@{
                    if (busy || !fieldsValid) return@save
                    if (activeRefusal != null || (!scheduleUntouched && scheduleProblem(schedule) != null) || supplyBlocked) return@save
                    // An untouched section is omitted, a switch-off is an explicit null.
                    val supplyChange = if (draftMode) SupplyBody.Omit else supplyBody(supply, supplyForm, asNeeded)
                    val update = SupplementUpdate(
                        name = name.trim(),
                        brand = brand.trim().ifBlank { null },
                        form = form.ifBlank { null },
                        intake_timing = intakeTiming.ifBlank { null },
                        source_url = sourceUrl.trim().ifBlank { null },
                        storage = storage.trim().ifBlank { null },
                        route = route.trim().ifBlank { null },
                        prescriber = prescriber.trim().ifBlank { null },
                        notes = notes.ifBlank { null },
                        nutrients = nutrientEdits.toNutrientMap(),
                        supplement_class = classOverride.takeIf { it != supplement.supplement_class.orEmpty() },
                        is_course = isCourse,
                        exclude_from_processing = keepPrivate,
                        ended_on = if (isCourse) {
                            courseEnd(courseStart(supplement.started_on, supplement.spans) ?: today(), courseDays)
                        } else {
                            null
                        },
                        // The schedule replaces frequency + reminder_times (not sent). It
                        // keeps its own zone — the item may be someone else's — and
                        // is omitted when untouched, so no legacy zone is stamped on it.
                        // A DRAFT always carries it (web: `baseline: onSubmitDraft ? null : baseline`): the
                        // Inbox reopens a change laid over the record, and an omitted schedule would
                        // silently drop that change. The Inbox diffs it against the record, so an
                        // untouched one is still no change; the check above still accepts a stored conflict.
                        schedule = if (scheduleUntouched && !draftMode) null
                        else normalizeForSave(schedule, scheduleZone(schedule, resolvedTimeZone())),
                        supply = (supplyChange as? SupplyBody.Track)?.supply,
                    )
                    // A draft is the Inbox's to file: it gets the same JSON the PATCH would send.
                    if (onDraft != null) onDraft(supplementEditPatch(update, keptTiming, dose.asTyped()))
                    else onSave(supplementEditBody(update, keptTiming, dose.takeIf { it != openedDose }?.parsed(), stopSupply = supplyChange == SupplyBody.Stop))
                },
            ) { Text(if (busy) "Saving…" else "Save changes") }
        },
        text = {
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = name,
                    onValueChange = { name = it },
                    enabled = !busy,
                    label = { Text("Name") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                RegimenDoseFields(dose, enabled = !busy) { dose = it }
                // A supplement's question, not a medication's — as on the add form (web and iOS
                // hide it too). Hidden, not cleared: the stored values still ride the save.
                if (supplement.kind != "medication") {
                    SupplementNutrientFields(nutrientEdits, name, dose.amount, dose.unit, enabled = !busy)
                }

                Text("Class", style = MaterialTheme.typography.bodyMedium)
                ChipRow(
                    options = (if (supplement.kind == "medication") MEDICATION_CLASS_LABELS.keys.toList() else SUPPLEMENT_CLASSES).map { it to regimenClassLabel(supplement.kind, it) },
                    selected = classOverride.takeIf { it in (if (supplement.kind == "medication") MEDICATION_CLASS_LABELS.keys else SUPPLEMENT_CLASSES) }
                            ?: "other",
                    enabled = !busy,
                    onSelect = { classOverride = it },
                )
                if (classOverride.isNotBlank() && classOverride !in (if (supplement.kind == "medication") MEDICATION_CLASS_LABELS.keys else SUPPLEMENT_CLASSES)) {
                    MutedText("Review class")
                }
                supplement.unii_code?.let { code ->
                    Text(
                        "Coded as UNII $code" + (supplement.unii_display?.let { " · $it" } ?: ""),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }

                Text("Type", style = MaterialTheme.typography.bodyMedium)
                ChipRow(
                    options = listOf("false" to "Ongoing", "true" to "Course"),
                    selected = isCourse.toString(),
                    enabled = !busy,
                    onSelect = { isCourse = it == "true" },
                )
                if (isCourse) {
                    CourseDaysField(courseDays, enabled = !busy) { courseDays = it }
                }

                DoseScheduleEditor(schedule, enabled = !busy, originalSchedule = baseline, refusal = activeRefusal,
                    onRefusalResolved = { baseline = null; onTimingRefusalResolved() }) { schedule = it }

                Text("How to take it", style = MaterialTheme.typography.bodyMedium)
                ChipRow(options = INTAKE_TIMING, selected = intakeTiming, enabled = !busy, onSelect = { intakeTiming = it })

                // Not in draft mode: a filing never carries supply.
                if (!draftMode) {
                    SupplyFields(supply, { supply = it }, form = supplyForm, asNeeded = asNeeded, enabled = !busy)
                }

                // Not in draft mode: the Inbox filing's own Keep private decides.
                if (!draftMode) {
                    ToggleRow("Keep private", keepPrivate, enabled = !busy) { keepPrivate = it }
                    MutedText(
                        REGIMEN_PRIVACY_COPY,
                    )
                }


                // Secondary descriptive fields — collapsed by default (brand is not the point).
                var moreOpen by remember { mutableStateOf(false) }
                TextButton(enabled = !busy, onClick = { moreOpen = !moreOpen }) {
                    Text(if (moreOpen) "Hide extra details" else "More details (optional)")
                }
                if (moreOpen) {
                    OutlinedTextField(
                        value = brand,
                        onValueChange = { brand = it },
                        enabled = !busy,
                        label = { Text("Brand") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        value = form,
                        onValueChange = { form = it },
                        enabled = !busy,
                        label = { Text("Form") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    if (supplement.kind == "medication") {
                        OutlinedTextField(
                            value = route,
                            onValueChange = { route = it },
                            enabled = !busy,
                            label = { Text("Route (oral, topical…)") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        OutlinedTextField(
                            value = prescriber,
                            onValueChange = { prescriber = it },
                            enabled = !busy,
                            label = { Text("Prescriber") },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    OutlinedTextField(
                        value = sourceUrl,
                        onValueChange = { sourceUrl = it },
                        enabled = !busy,
                        label = { Text("Source URL") },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        value = storage,
                        onValueChange = { storage = it },
                        enabled = !busy,
                        label = { Text("Storage") },
                        placeholder = { Text("e.g. Keep refrigerated") },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    OutlinedTextField(
                        value = notes,
                        onValueChange = { notes = it },
                        enabled = !busy,
                        label = { Text("Notes") },
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
        },
    )
}

// --- intake history dialog ------------------------------------------------

/**
 * One heatmap day: 2 = full (the day's target met), 1 = incomplete (a PAST dose day below
 * target — missed once-daily or partial multi-daily), 0 = off (outside the regimen, TODAY still
 * in progress, or a day with no dose expected and none taken). [target] is the schedule's
 * `expectedDoses` for the day — 0 on a day it skips, null for as-needed — so a skipped day is
 * never a miss. Same rule as web `adherenceDayLevel` and RegimenOverlay's `dayLevel`; pinned by
 * QuickDoseRowsTest.
 */
internal fun intakeDayLevel(
    day: String,
    count: Int,
    target: Int?,
    effStart: String,
    endedOn: String?,
    today: String,
): Int {
    if (day < effStart || (endedOn != null && day > endedOn) || day > today) return 0
    if (target == null || target == 0) return if (count > 0) 2 else 0
    if (count >= target) return 2
    if (day == today) return 0 // today's shortfall isn't a miss yet — the day isn't over
    return 1
}

/** The heatmap level (0/1/2) of any ISO day for one item, from its intakes — [intakeDayLevel]
 *  over the item's own schedule and regimen window. Shared by the intake-history dialog and the
 *  hub adherence tile so both colour a day identically. */
internal fun intakeLevelOf(
    supplement: SupplementOut,
    intakes: List<SupplementIntakeOut>,
    today: String,
    dayKnown: (String) -> Boolean = { true },
): (String) -> Int {
    val countByDay = intakes.groupingBy { it.taken_on }.eachCount()
    val schedule = scheduleOf(supplement, today)
    // Don't count days before the regimen started as missed (fallback: earliest intake, else
    // today). TWIN: web SupplementsPage IntakeHistory.
    val effStart = supplement.started_on ?: intakes.minByOrNull { it.taken_on }?.taken_on ?: today
    return { day ->
        if (!dayKnown(day)) -1
        else if (underEarlierSchedule(supplement, day) && schedule.pattern != "as_needed") 0
        else intakeDayLevel(day, countByDay[day] ?: 0, doseTarget(supplement, schedule, day), effStart, supplement.ended_on, today)
    }
}

/** The GitHub-style intake heatmap (week columns, month labels) from [windowStart] to [today].
 *  [onDayTap] null = read-only (the hub tile); the history dialog passes inspection selection. */
@Composable
internal fun IntakeHeatmap(
    supplement: SupplementOut,
    intakes: List<SupplementIntakeOut>,
    windowStart: java.time.LocalDate,
    today: java.time.LocalDate,
    onDayTap: ((String) -> Unit)? = null,
    dayKnown: (String) -> Boolean = { true },
    statusToday: java.time.LocalDate = today,
    personName: String = "",
    focusState: DateGridFocus? = null,
) {
    val localFocus = rememberDateGridFocus(minOf(windowStart, today).toString(), today.toString(), statusToday.toString())
    val focus = focusState ?: localFocus
    val levelOf = remember(supplement, intakes, statusToday, dayKnown) { intakeLevelOf(supplement, intakes, statusToday.toString(), dayKnown) }
    // Week columns (7 rows = Sun…Sat), GitHub-style, covering the window.
    val gridStart = windowStart.minusDays(windowStart.dayOfWeek.value.toLong() % 7)
    val weeks = buildList {
        var cur = gridStart
        while (!cur.isAfter(today)) {
            add((0 until 7).map { cur.plusDays(it.toLong()) })
            cur = cur.plusDays(7)
        }
    }
    fun inWindow(d: java.time.LocalDate) = !d.isBefore(windowStart) && !d.isAfter(today)
    // Green when the full day's target was taken, orange when only some of it was, muted for none.
    val full = toneColor(Tone.SAGE)
    val partial = toneColor(Tone.OCHRE)
    val none = MaterialTheme.colorScheme.surfaceVariant
    // Month labels above + cells below share one horizontal scroll so they stay aligned.
    val heatScroll = rememberScrollState()
    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
        Row(
            Modifier.horizontalScroll(heatScroll),
            horizontalArrangement = Arrangement.spacedBy(3.dp),
        ) {
            weeks.forEachIndexed { i, col ->
                val m = col[0].monthValue
                val prevM = if (i == 0) 0 else weeks[i - 1][0].monthValue
                Box(Modifier.width(13.dp)) {
                    if (m != prevM) {
                        Text(
                            fmtMonthName(m),
                            style = MaterialTheme.typography.labelSmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            softWrap = false,
                            maxLines = 1,
                            overflow = androidx.compose.ui.text.style.TextOverflow.Visible,
                        )
                    }
                }
            }
        }
        Column(Modifier.horizontalScroll(heatScroll).semantics { collectionInfo = CollectionInfo(7, weeks.size) }, verticalArrangement = Arrangement.spacedBy(3.dp)) {
            for (row in 0 until 7) {
                Row(horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                    weeks.forEachIndexed { column, week ->
                        val date = week[row]
                        if (!inWindow(date)) Spacer(Modifier.size(13.dp)) else {
                            key(date) {
                                val iso = date.toString()
                                val lvl = levelOf(iso)
                                val entries = intakes.filter { it.taken_on == iso }
                                val expected = doseTargetLabel(supplement, scheduleOf(supplement, statusToday.toString()), iso)
                                val first = supplement.started_on ?: intakes.minOfOrNull { it.taken_on } ?: statusToday.toString()
                                val outside = iso < first || supplement.ended_on?.let { iso > it } == true
                                val status = if (lvl < 0) "Dose history unavailable" else "${entries.size} taken · " +
                                    if (outside) "outside active period" else expected
                                val description = "${fmtDate(iso)} — $status · $personName · ${supplement.name}" +
                                    entries.joinToString(separator = "", transform = { " · ${regimenInspectionTime(it.taken_at).replaceFirstChar { c -> c.lowercase() }}" })
                                Box(Modifier.size(13.dp)
                                    .dateGridTarget(focus, iso, minOf(windowStart, today).toString(), today.toString(), "heatmap", 0)
                                    .clip(RoundedCornerShape(3.dp))
                                    .background(if (lvl < 0) none.copy(alpha = 0.3f) else if (lvl == 2) full else if (lvl == 1) partial else none)
                                    .then(if (focus.focused == iso) Modifier.border(2.dp, MaterialTheme.colorScheme.onSurface, RoundedCornerShape(3.dp)) else Modifier)
                                    .clickable(enabled = onDayTap != null) { focus.active = iso; onDayTap?.invoke(iso) }
                                    .semantics { contentDescription = description; collectionItemInfo = CollectionItemInfo(row, 1, column, 1) })
                            }
                        }
                    }
                }
            }
        }
        // TWIN: web SupplementsPage IntakeHistory ↔ iOS SupplementDialogs IntakeHeatmap.
        Box {
            MutedText("Full · Incomplete · Not yet complete today / not scheduled / earlier schedule / outside active period · Unknown")
            DateGridAnnouncement(focus.announcement)
        }
    }
}

@Composable
internal fun SupplementHistoryDialog(
    repo: DossierMDRepository,
    familyId: String,
    editable: Boolean,
    supplement: SupplementOut,
    personName: String,
    today: java.time.LocalDate = todayDate(),
    onAuthorizationError: (Throwable) -> Boolean,
    onDismiss: () -> Unit,
    onChanged: () -> Unit,
) {
    var refresh by remember { mutableStateOf(0) }
    var selectedDate by remember(familyId, supplement.id, personName) { mutableStateOf<String?>(null) }
    val removal = rememberFormWrite(listOf(repo, familyId, supplement.id, personName))
    var live by remember { mutableStateOf(true) }
    DisposableEffect(Unit) { onDispose { live = false } }
    var range by remember { mutableStateOf(TimeRangeSel("1y")) }
    val bounds = rangeBounds(range, today)
    val requestStart = bounds.first?.toString() ?: supplement.started_on ?: "1900-01-01"
    val requestEnd = bounds.second.toString()
    val historyRead = loadRetained<com.dossiermd.data.offline.IntakeHistoryRead>(listOf(familyId, supplement.id, requestStart, requestEnd), refresh) {
        regimenOwnedRequest(onAuthorizationError) {
            repo.supplementIntakesCovered(familyId, supplement.id, requestStart, requestEnd)
        }
    }
    val intakes = historyRead.result
    val coverage = intakes?.getOrNull()?.coverage
    // Read-safe: the history shows its own read state.
    val list = intakes?.getOrNull()?.rows.orEmpty()
    val countByDay = list.groupingBy { it.taken_on }.eachCount()
    val timesByDay = list.groupBy { it.taken_on }
        .mapValues { (_, v) -> v.sortedBy { it.taken_at ?: "" }.map { doseChipTime(it) } }
    val todayStr = today.toString()
    // The regimen's active window: don't count days before it started (or after it ended) as
    // missed. Fall back to the earliest logged intake, else today. TWIN: web SupplementsPage
    // IntakeHistory.
    val effStart = supplement.started_on ?: list.minByOrNull { it.taken_on }?.taken_on ?: todayStr
    // Window start from the shared picker; "all" falls back to the regimen start.
    val windowStart = rangeBounds(range, today).first ?: java.time.LocalDate.parse(effStart)
    val historyFocus = rememberDateGridFocus(minOf(windowStart, today).toString(), todayStr, todayStr)
    val windowLen = (java.time.temporal.ChronoUnit.DAYS.between(windowStart, today).toInt() + 1).coerceAtLeast(1)
    // Each day's level from the item's own schedule — the same function the hub adherence tile uses.
    val dayKnown: (String) -> Boolean = { day -> intakes?.isSuccess == true && historyRead.refreshError == null && coverage?.contains(day) != false }
    val levelOf = intakeLevelOf(supplement, list, todayStr, dayKnown)

    // Only a confirmed entry id reaches this connected-only writer; selection never queues.
    fun removeEntry(id: String) {
        if (!editable || OfflineState.offline || intakes?.isSuccess != true || historyRead.refreshError != null) return
        removal.run("Could not remove this entry. Try again.", write = {
            regimenOwnedRequest(onAuthorizationError) { repo.api.deleteSupplementIntake(familyId, id) }
        }, onSuccess = {
            if (live) { refresh++; onChanged() }
        })
    }

    val fullDays = (0 until windowLen).count { levelOf(today.minusDays(it.toLong()).toString()) == 2 }
    val incompleteDays =
        (0 until windowLen).count { levelOf(today.minusDays(it.toLong()).toString()) == 1 }

    // The shared form surface, not a bare AlertDialog: one dialog component per app.
    com.dossiermd.ui.design.FormDialog(
        onDismissRequest = onDismiss,
        confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
        title = { Text(supplement.name) },
        text = {
            Column(
                modifier = Modifier.testTag("regimen-history-${supplement.id}").heightIn(max = 460.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                TimeRangeChips(range) { selectedDate = null; range = it }
                val dates = regimenHistoryDates(windowStart.toString(), todayStr)
                if (dates != null) {
                    DateField("Choose date", selectedDate ?: dates.endInclusive, maxDate = dates.endInclusive) { date ->
                        if (date in dates) { historyFocus.active = date; selectedDate = date }
                    }
                } else MutedText("No history dates in this range.")
                if (historyRead.refreshError != null) MutedText("Showing the last successful dose history. Refresh unavailable.")
                coverage?.let { MutedText("Saved dose history: ${fmtDate(it.start)}–${fmtDate(it.end)}. Other dates are unknown and excluded from adherence.") }
                if (intakes == null) MutedText("Loading dose history…")
                else if (intakes.isFailure || historyRead.refreshError != null) com.dossiermd.ui.design.SectionReadError("Dose history is unavailable. Try again.", onRetry = { refresh++ })
                val windowLabel = when {
                    range.preset == "all" -> "all time"
                    range.preset == "custom" -> "since $windowStart"
                    else -> "in the last ${rangeDays(range)} days"
                }
                if (intakes?.isSuccess == true && historyRead.refreshError == null) MutedText(
                    "$fullDays full" +
                        (if (incompleteDays > 0) " · $incompleteDays incomplete" else "") +
                        " day${if (fullDays + incompleteDays == 1) "" else "s"} $windowLabel" + " — select a day to inspect.",
                )
                IntakeHeatmap(
                    supplement,
                    list,
                    windowStart,
                    today,
                    onDayTap = { date -> selectedDate = date },
                    dayKnown = dayKnown,
                    personName = personName,
                    focusState = historyFocus,
                )
                Spacer(Modifier.height(4.dp))
                // Recent doses with their times (not just dates).
                if (list.isEmpty()) {
                    MutedText(if (coverage != null) "No doses recorded in the saved range." else if (intakes?.isSuccess == true && historyRead.refreshError == null) "Nothing logged yet." else "Dose history unknown.")
                } else {
                    list.sortedByDescending { it.taken_on }
                        .map { it.taken_on }
                        .distinct()
                        .take(14)
                        .forEach { day ->
                            val times = timesByDay[day].orEmpty().filter { it != "logged" }
                            val n = countByDay[day] ?: 0
                            val detail = if (times.isNotEmpty()) times.joinToString(", ")
                            else "$n dose${if (n == 1) "" else "s"}"
                            MutedText("${fmtDate(day)} · $detail")
                        }
                }
            }
        },
    )
    selectedDate?.let { date ->
        val read: Result<List<SupplementIntakeOut>>? = when {
            intakes == null -> null
            !dayKnown(date) -> Result.failure(IllegalStateException("Dose history unavailable"))
            else -> Result.success(list)
        }
        RegimenDaySheet(date, personName, supplement, read, editable && !OfflineState.offline,
            removal.busy, removal.error, onDismiss = { selectedDate = null; historyFocus.restore() }, onRemove = ::removeEntry, onRetry = { refresh++ })
    }

}

// --- supplement nutrient contributions (feeds the unified Nutrients view) ----

private val SUPP_NUTRIENT_KEYS = listOf("protein_g", "fiber_g") + MICRO_KEYS

private fun Map<String, String>.toNutrientMap(): Map<String, Double> {
    val out = HashMap<String, Double>()
    for ((k, s) in this) parseAmount(s)?.let { if (it != 0.0) out[k] = it }
    return out
}

@Composable
private fun SupplementNutrientFields(
    edits: androidx.compose.runtime.snapshots.SnapshotStateMap<String, String>,
    name: String,
    dose: String,
    doseUnit: String,
    enabled: Boolean = true,
) {
    // The whole point of tracking a supplement — shown prominently, not tucked behind a toggle.
    Column(
        Modifier.fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.05f))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Text(
            "Nutrient contributions",
            style = MaterialTheme.typography.titleSmall,
            fontWeight = FontWeight.SemiBold,
        )
        MutedText(
            "What one dose provides — this is what makes a supplement count toward daily nutrient " +
                "totals. A single-nutrient supplement (e.g. Vitamin C) is recognised automatically " +
                "from the name + dose above; fill these in for a multivitamin or to override.",
        )
        DerivedNutrientHint(name, dose, doseUnit, edits)
        SUPP_NUTRIENT_KEYS.forEach { k ->
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                DecimalField(
                    value = edits[k] ?: "", label = "${NUTRIENT_LABELS[k] ?: k} per dose",
                    onChange = { raw, _ -> edits[k] = raw }, enabled = enabled,
                    error = if (!amountParses(edits[k] ?: "")) "Enter a number using a dot or comma." else null,
                    modifier = Modifier.weight(1f),
                )
                Text(NUTRIENT_UNITS[k] ?: "", style = MaterialTheme.typography.labelSmall)
            }
        }
    }
}

/**
 * Titration tracker on the Medications screen: log a dose change, then see how outcomes
 * (sleep, mood, energy, resting HR/HRV) moved in the ~4 weeks after vs before it — an
 * interrupted-time-series "before → after", never a dose suggestion. Stats are server-side
 * (`pack=med_change`). TWIN: web `components/MedChangeCard.tsx`.
 */
@Composable
private fun MedChangeCard(
    repo: DossierMDRepository,
    session: Session,
    fid: String,
    memberId: String,
    currentDay: String,
    onAuthorizationError: (Throwable) -> Boolean,
) {
    var refresh by remember(memberId) { mutableStateOf(0) }
    var logOpen by remember { mutableStateOf(false) }
    // One retained keyed attempt for the dose-change log (an episode): Retry resends the frozen
    // note and day. TWIN: web MedChangeCard DoseChangeDialog.
    val changeWrite = rememberCreateFormWrite(repo, fid, "dose-change/$memberId")
    // TWIN: iOS SupplementsScreen.swift MedChangeCard acknowledgement-driven refresh.
    val captures = rememberPendingCaptures(repo, fid, session.me.id)
    val changes = com.dossiermd.data.offline.doseChangeCaptures(captures.writes, fid, memberId)
    OnCaptureConfirmed(changes, fid, setOf("episode")) { refresh++ }
    val analysis by load(Triple(fid, memberId, "medchange-$refresh")) {
        regimenOwnedRequest(onAuthorizationError) {
            repo.api.triggerAnalysis(fid, memberId, "med_change", days = 180)
        }
    }
    val a = analysis?.getOrNull()
    val measured = a?.findings.orEmpty().filter { it.before != null && it.after != null }

    SectionCard("Titration tracker") {
        CaptureRefusalNotice(changes, fid, setOf("episode"))
        // ONE sentence around the button. The card used to say the same thing three times —
        // this line, "Log a dose change to start tracking its effect." in the locked branch, and
        // a closing "Describes what followed your doctor's change — it never suggests a dose." —
        // which the default scope made visible on the default scope. The button says what to do; this says
        // what it is for, and keeps the clause that matters clinically.
        MutedText(
            "Record a dose change to see how your sleep, mood, energy and heart rate " +
                "followed — it never suggests a dose.",
        )
        if (canEdit(session)) {
            OutlinedButton(onClick = { logOpen = true }, modifier = Modifier.fillMaxWidth()) {
                Text("Log a change")
            }
        }
        // A captured dose change has nothing to show in the analysis below (the server computes
        // it), so the receipt is the only thing that tells the user it was kept.
        if (changes.any { it.willReplay }) {
            Row(
                Modifier.fillMaxWidth().semantics { liveRegion = LiveRegionMode.Polite },
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                StatusTag("Pending", Tone.OCHRE)
                MutedText(if (OfflineState.shortCircuit) OFFLINE_RECEIPT else CAPTURE_RECEIPT)
            }
        }
        when {
            analysis == null -> CenteredLoader()
            // `locked` = no dose change logged yet, which the sentence above already describes.
            a?.status == "locked" -> Unit
            a?.status == "ready" && measured.isNotEmpty() -> {
                a.change_label?.let {
                    Text(
                        "Since $it:",
                        style = MaterialTheme.typography.bodyLarge,
                        fontWeight = FontWeight.Medium,
                    )
                }
                measured.forEach { f ->
                    Row(
                        Modifier.fillMaxWidth().padding(vertical = 6.dp),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            f.label,
                            modifier = Modifier.weight(1f),
                            style = MaterialTheme.typography.bodyMedium,
                            fontWeight = FontWeight.Medium,
                        )
                        MutedText("${trimNum(f.before)} → ${trimNum(f.after)}")
                        val d = f.delta
                        Text(
                            if (d != null && d > 0) "+${trimNum(d)}" else trimNum(f.delta),
                            style = MaterialTheme.typography.bodyMedium,
                            fontWeight = FontWeight.Medium,
                        )
                    }
                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                }
            }
            a?.status == "ready" -> MutedText(
                "Not enough daily data around your last change yet — keep logging your daily mood " +
                    "and energy so the before/after comparison can fill in.",
            )
        }
    }

    if (logOpen) {
        DoseChangeDialog(
            currentDay = currentDay,
            createWrite = changeWrite,
            onDismiss = { if (!changeWrite.busy) logOpen = false },
            onSave = { notes, date ->
                // Queued like every other episode write: a dose change
                // is exactly the note you make away from a desk. `started_at` goes through
                // episodeWindow so the instant is the user's own midday, not a fixed 09:00 UTC —
                // the naive-local-as-UTC bug the episodes screen fixed.
                val change = EpisodeCreate(
                    member_id = memberId,
                    started_at = episodeWindow(date, "12:00", null).first,
                    kind = "dose_change",
                    notes = notes,
                )
                changeWrite.runKeyed(changeWrite.snapshotFor(repo, fid, memberId, "episodes", change),
                    write = { frozen ->
                        regimenOwnedRequest(onAuthorizationError) {
                            repo.logEpisode(frozen.owner.familyId, frozen.decoded<EpisodeCreate>(), idempotencyKey = frozen.key)
                        }
                    },
                    onSuccess = { outcome ->
                        if (outcome == QuickLogOutcome.SYNCED) refresh++
                        logOpen = false
                    })
            },
        )
    }
}

/** Log-a-dose-change form. TWIN: web `DoseChangeDialog` in components/MedChangeCard.tsx. */
@Composable
internal fun DoseChangeDialog(
    currentDay: String,
    onDismiss: () -> Unit,
    onSave: (notes: String, date: String) -> Unit,
    // The host's retained keyed attempt; every control locks while it is in flight or unresolved.
    createWrite: FormWriteState? = null,
) {
    var med by remember { mutableStateOf("") }
    var from by remember { mutableStateOf("") }
    var to by remember { mutableStateOf("") }
    var date by remember { mutableStateOf(currentDay) }
    val busy = createWrite?.busy == true
    val locked = createWrite?.editsLocked == true
    var confirmLeave by remember { mutableStateOf(false) }
    FormLeaveConfirmation(confirmLeave, onKeep = { confirmLeave = false }, onLeave = { confirmLeave = false; onDismiss() })
    val close = { if (!busy) { if (createWrite?.snapshot != null) confirmLeave = true else onDismiss() } }

    com.dossiermd.ui.design.FormDialog(
        onDismissRequest = close,
        confirmButton = {
            TextButton(enabled = med.isNotBlank() && !locked, onClick = {
                val change = listOf(from, to).filter { it.isNotBlank() }.joinToString(" → ")
                val notes = listOf(med, change).filter { it.isNotBlank() }.joinToString(": ")
                onSave(notes.ifBlank { "Dose change" }, date)
            }) { Text(if (busy) "Saving…" else "Save") }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = close) { Text("Cancel") } },
        title = { Text("Log a dose change") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                FormActionMessage(createWrite?.error, onRetry = createWrite.retryAction,
                    failureRevision = createWrite?.failureRevision ?: 0, onStartNewAfterReview = createWrite.startNewAction)
                OutlinedTextField(med, { med = it }, enabled = !locked,
                    label = { Text("Medication") }, placeholder = { Text("e.g. Sertraline") },
                    singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(from, { from = it }, enabled = !locked,
                    label = { Text("From") }, placeholder = { Text("50 mg") },
                    singleLine = true, modifier = Modifier.fillMaxWidth())
                OutlinedTextField(to, { to = it }, enabled = !locked,
                    label = { Text("To") }, placeholder = { Text("100 mg") },
                    singleLine = true, modifier = Modifier.fillMaxWidth())
                if (locked) MutedText("Date of change: ${fmtDate(date)}")
                else DateField("Date of change", date) { date = it }
            }
        },
    )
}

/** Compact number formatting for before/after (drops a trailing .0). */
private fun trimNum(v: Double?): String {
    if (v == null) return "–"
    return if (v == v.toLong().toDouble()) v.toLong().toString() else "%.1f".format(v)
}
