package com.dossiermd.ui

import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.Alignment
import androidx.compose.ui.semantics.Role
import androidx.compose.foundation.selection.toggleable
import com.dossiermd.data.pregnancyHistory
import com.dossiermd.data.workoutSessionHistory
import com.dossiermd.data.labPanelHistory
import com.dossiermd.data.careProviderHistory
import com.dossiermd.data.toMemberProfileUpdateBody

import com.dossiermd.data.toUpdateBody
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateCentroid
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.PhotoCamera
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.data.DoseLogCreate
import com.dossiermd.data.PendingUploads
import com.dossiermd.data.DoseLogOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.FlagResolution
import com.dossiermd.data.HereditaryRiskOut
import com.dossiermd.data.InvitationCreate
import com.dossiermd.data.InvitationOut
import com.dossiermd.data.LabPanelOut
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.QuickLogOutcome
import com.dossiermd.data.RecordOut
import com.dossiermd.data.RelationshipOut
import com.dossiermd.data.ReportLinkOut
import com.dossiermd.data.Session
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.data.orNull
import com.dossiermd.ui.design.*
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.readableWhenDisabled
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.activityBandFill
import com.dossiermd.ui.theme.goalMetFill
import com.dossiermd.ui.theme.goalMissedFill
import com.dossiermd.ui.theme.referenceBandFill
import com.dossiermd.ui.theme.rememberSeverityBandFill
import com.dossiermd.ui.theme.toneColor
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

private class PersonDocumentsOwnerLease {
    var active: Boolean = true
}

/**
 * Per-person detail — the read-only mirror of the web PersonPage: profile header
 * plus records, measurements (with a trend chart), lab results, and relationships.
 * All served by existing read endpoints; everything is decrypted server-side.
 */
@Composable
fun PersonScreen(
    vm: MainViewModel,
    session: Session,
    memberId: String,
    onBack: () -> Unit,
    onOpenCollection: (String) -> Unit = {},
    onOpenDocument: (String) -> Unit = {},
    onOpenConnections: () -> Unit = {},
    onOpenSleep: (String) -> Unit = {},
    onOpenCycle: (String) -> Unit = {},
    onOpenNutrition: (String) -> Unit = {},
    onOpenExercise: (String) -> Unit = {},
    onOpenMeasurements: (String) -> Unit = {},
    onOpenMedications: (String) -> Unit = {},
    onOpenSupplements: (String) -> Unit = {},
    onOpenLabs: (String) -> Unit = {},
    onOpenHub: (String) -> Unit = {},
    onOpenHubs: (String) -> Unit = {},
    onOpenAllergies: (String) -> Unit = {},
    onOpenGrowth: ((String) -> Unit)? = null,
    onOpenAssistant: (String) -> Unit = {},
    today: java.time.LocalDate = java.time.LocalDate.now(displayZone()),
    showHouseholdRail: Boolean = true,
    // A relative inspected from family history shows "Back to {name}'s family history"
    // (calling [onBack]) instead of the profile's own Back.
    contextBackLabel: String? = null,
    onSelectPerson: (String) -> Unit = {},
    onBackToPeople: () -> Unit = onBack,
    onSpeakEntry: (String) -> Unit = {},
    onOpenMetric: ((String, String) -> Unit)? = null,
    onOpenTimeline: ((String) -> Unit)? = null,
    /** Opens the route-hosted reading page. Non-null: there is ONE reading editor and it is a
     *  page, so this screen no longer carries a second, modal copy of it. */
    onLogReading: (String) -> Unit = {},
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    key(
        repo,
        session.me.id,
        fid,
        session.selfMemberId,
        memberId,
        session.role,
        editable,
        session.flag("lab_extraction"),
        session.flag("imaging_viewer"),
    ) {
        var documentAuthorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
        var documentAuthorizationGeneration by remember { mutableStateOf(0) }
        val rejection = documentAuthorizationFailure
        // DossierMD's own answer outranks whatever is on screen or saved. TWIN: iOS PersonScreen.notFound ↔ web PersonPage.
        val refused = repo.refusedPeople()?.collectAsState()?.value?.get(session.me.id to fid)?.containsKey(memberId) == true
        var notFound by remember { mutableStateOf(false) }
        // Out here because the page is replaced as soon as the person is deleted.
        var deletionRequestId by remember { mutableStateOf<String?>(null) }
        deletionRequestId?.let { requestId ->
            ErasureStatusDialog(
                requestId,
                pendingTitle = "This person is being deleted",
                completedTitle = "This person has been deleted",
                load = repo.api::erasureRequest,
                onDismiss = { deletionRequestId = null; onBack() },
            )
        }
        if (rejection != null) {
            ScreenColumn(
                "Person",
                intro = "This profile is hidden until access is restored.",
            ) {
                ListReadError(
                    title = "Could not load this person",
                    description = "Access to this profile was rejected. Retry before showing protected health information again.",
                    error = rejection.first,
                    attemptedAt = rejection.second,
                    onRetry = { documentAuthorizationFailure = null },
                )
            }
        } else if (refused || notFound) {
            // Asked again on every visit: they may have been let back in.
            val again by load(refused) { repo.api.member(fid, memberId) }
            LaunchedEffect(again) { if (again?.isSuccess == true) notFound = false }
            ScreenColumn("Person") {
                ListReadEmpty(
                    "Person not found",
                    "They may have been removed, or belong to another family.",
                    secondary = "Back to people" to onBackToPeople,
                )
            }
        } else {
            key(documentAuthorizationGeneration) {
                val claimedGeneration = documentAuthorizationGeneration
                val ownerLease = remember { PersonDocumentsOwnerLease() }
                DisposableEffect(ownerLease) {
                    onDispose { ownerLease.active = false }
                }
                val onDocumentReadFailure: (Throwable) -> Unit = { error ->
                    val rejected = OfflinePolicy.isSessionRejected(error)
                    if (
                        rejected && ownerLease.active &&
                        claimedGeneration == documentAuthorizationGeneration
                    ) {
                        ownerLease.active = false
                        documentAuthorizationFailure = error to System.currentTimeMillis()
                        documentAuthorizationGeneration++
                    }
                }
    val understand = rememberRecordExplanation(repo, session)
    val scope = rememberCoroutineScope()
    val memberWrite = rememberFormWrite("member/$fid/$memberId")
    val relationshipDeleteWrite = rememberFormWrite(listOf(repo, fid, memberId, "relationship-delete"))
    val relationshipWrite = rememberCreateFormWrite(repo, fid, "relationship/$fid/$memberId")
    var editMemberOpen by remember { mutableStateOf(false) }
    var manageOpen by remember(memberId) { mutableStateOf(false) }
    var removeOpen by remember(memberId) { mutableStateOf(false) }
    var addRelOpen by remember { mutableStateOf(false) }
    var shareReportOpen by remember { mutableStateOf(false) }
    var loginAccessOpen by remember { mutableStateOf(false) }
    var claimGrantOpen by remember { mutableStateOf(false) }
    var claimSelfOpen by remember { mutableStateOf(false) }
    var moveOutOpen by remember { mutableStateOf(false) }
    var leaveOpen by remember { mutableStateOf(false) }
    var intakeWizardOpen by remember { mutableStateOf(false) }
    var intakeDraftRevision by remember { mutableStateOf(0) }
    var intakeLinkOpen by remember { mutableStateOf(false) }
    // Bumped after an intake is applied (local wizard or an approved review) so the person's
    // health sections reload — a whole batch of records/meds/demographics may have landed.
    var intakeRefresh by remember { mutableStateOf(0) }
    var deleteError by remember { mutableStateOf<String?>(null) }
    var deleteRel by remember { mutableStateOf<RelationshipOut?>(null) }
    var memberRefresh by remember { mutableStateOf(0) }
    var relRefresh by remember { mutableStateOf(0) }
    val observedMember by load(memberId to memberRefresh) { withReadObservation { repo.api.member(fid, memberId) } }
    val member = observedMember?.map { it.value }
    LaunchedEffect(member) { if (OfflinePolicy.isPersonRefusal(member?.exceptionOrNull())) notFound = true }
    val members by load(fid to relRefresh) { repo.api.members(fid) }

    val m = member?.getOrNull()
    // TWIN: iOS PersonScreen.canMoveOut uses actual login equality, never the stored root flag.
    val canMoveOut = m?.user_id == session.me.id && m?.linked_unit_name == null
    LaunchedEffect(m?.user_id, session.me.id) { if (!canMoveOut) moveOutOpen = false }
    // A "shared-in" person (linked from a connected account) only tracks how they relate
    // to you here — their real health data lives in their own account. Hide every health
    // section (records, measurements, labs, documents, supplements); keep header + rels.
    val linked = m?.linked_unit_name != null
    var domain by remember(memberId) { mutableStateOf("vitals") }
    // Relationships are the whole of a linked person's page and otherwise live on the Profile
    // tab, so the unit's edge list is read when it is being shown rather than on every open.
    val rels = if (linked || domain == "profile") {
        load(fid to relRefresh) { repo.api.relationships(fid) }.value
    } else {
        null
    }
    // The rail's status dots come from the same scheduled events Home reads (ui/RailPeople.kt);
    // without them the strip persists but its one signal does not.
    val railEvents = if (showHouseholdRail) load(fid) { repo.api.events(fid) }.value else null
    // The record is no longer folded away behind a link: the four design tabs carry the health
    // domains and a fifth, Profile, carries the record itself — records, allergies, the emergency
    // card, relationships, hereditary risk, genetics, social history, goals, assessments, intake.
    val personTabs = listOf(SubTab("Vitals", "vitals"), SubTab("Meds", "meds")) +
        (if (session.flag("labs")) listOf(SubTab("Labs", "labs")) else emptyList()) +
        listOf(SubTab("Docs", "docs"), SubTab("Profile", "profile"))
    // Everything that manages the PERSON (rather than reads their health) is one sheet, reached
    // from the header — the design's add-sheet vocabulary, not a text link under the fold.
    val writeTargets: List<AddTarget> = if (m == null || linked || !editable) {
        emptyList()
    } else {
        buildList {
            if (session.flag("assistant")) {
                add(AddTarget("Ask assistant", "A plain-language summary of this record", "", "assistant"))
            }
            add(AddTarget(DoctorSharingCopy.ENTRY, "A scoped link that expires", "", "share"))
            // A managed person (tracked here, no login of their own) can be invited to claim their
            // record and keep every recorded history. Owner/admin only (mirrors the backend guard),
            // and hidden on a 1-login unit (solo declutter) where the invite would be refused.
            if (m.user_id == null && canManage(session) && !soloUsers(session.usage)) {
                add(AddTarget("Give login access", "Invite them to hold this record", "", "login"))
            }
            if (m.user_id == null && canManage(session)) add(AddTarget("Allow a login to claim this person", "Create or cancel claim permissions", "", "claim-grant"))
            if (m.user_id == null && session.me.email_status == "verified") add(AddTarget("Link my login", "Use a claim code", "", "claim-self"))
            add(AddTarget("Health-history intake", "Fill the guided questionnaire in with them", "", "intake"))
            if (canManage(session)) {
                add(AddTarget("Send intake questionnaire", "Email a link for them to fill in", "", "intake-link"))
            }
            if (canManage(session) && !m.is_self && m.user_id == null) {
                add(AddTarget("Remove person", "Delete this record and everything on it", "", "remove"))
            }
        }
    }
    // Leaving is self-service membership management, including for a read-only viewer.
    val selfMoveTarget = if (canMoveOut) listOf(AddTarget("Move out to own family", "Detach their login into its own record", "", "move-out")) else emptyList()
    val manageTargets = writeTargets + selfMoveTarget + if (m?.user_id == session.me.id && !linked) {
        listOf(AddTarget("Leave family…", "Choose what stays; your account stays open", "", "leave"))
    } else emptyList()
    val focusHandoff = LocalFocusHandoff.current
    val focusRoute = LocalFocusRoute.current
    val manageFocus = rememberFocusReturnTarget(enabled = manageTargets.isNotEmpty())
    val editFocus = rememberFocusReturnTarget(enabled = editable)
    DossierScreen(
        contentSpacing = 10.dp,
        header = {
            Surface(color = MaterialTheme.colorScheme.surface) {
                Column {
                    val rail = railPeople(
                        // Read-safe: people's names and the picker; a failed roster only drops names.
                        members?.getOrNull().orEmpty(),
                        today,
                        // Read-safe: dots on the household rail; none is drawn without the read.
                        railEvents?.getOrNull().orEmpty(),
                    )
                    if (showHouseholdRail) HouseholdRail(rail, memberId, onSelect = { onSelectPerson(it.id) },
                        modifier = Modifier.padding(horizontal = 18.dp, vertical = 8.dp), avatar = { p ->
                            MemberAvatar(repo, fid, p.id, p.name, members?.getOrNull()?.find { it.id == p.id }?.has_photo == true, size = 34.dp, photoScanStatus = members?.getOrNull()?.find { it.id == p.id }?.photo_scan_status)
                        })
                    if (contextBackLabel != null) TextButton(onClick = onBack, modifier = Modifier.padding(horizontal = 8.dp)) { Text(contextBackLabel) }
                    ScreenHeader(m?.display_name ?: "Person",
                        intro = m?.let { listOfNotNull(it.relationship_label, memberAgeYears(it.birth_date, it.birth_year, it.is_deceased, it.deceased_on, today)?.let { age -> "$age years" }).joinToString(" · ") },
                        // Pushed profiles carry a labelled Back. A solo unit's profile opens from
                        // Records' profile row and takes the shell's Back, which is there only when
                        // something lies beneath it.
                        onBack = if (showHouseholdRail && !soloMembers(session.usage)) onBack else null,
                        trailing = {
                            if (m != null && !linked && onOpenTimeline != null) {
                                TextButton(onClick = { onOpenTimeline(memberId) }) { Text("Timeline") }
                            }
                        },
                        below = {
                            if (m != null && !linked) {
                                Row(
                                    Modifier.fillMaxWidth(),
                                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                                    verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                                ) {
                                    if (editable) {
                                        TextButton(modifier = Modifier.focusReturnTarget(editFocus), onClick = {
                                            focusHandoff?.begin(editFocus, focusRoute)
                                            editMemberOpen = true
                                        }) { Text("Edit details") }
                                    }
                                    if (manageTargets.isNotEmpty()) {
                                        TextButton(modifier = Modifier.focusReturnTarget(manageFocus), onClick = {
                                            focusHandoff?.begin(manageFocus, focusRoute)
                                            manageOpen = true
                                        }) { Text("Manage") }
                                    }
                                    // Leaving does not remove a viewer's existing assistant read action.
                                    if (!editable && session.flag("assistant")) {
                                        TextButton(onClick = { onOpenAssistant(memberId) }) { Text("Ask assistant") }
                                    }
                                }
                                SegmentedControl(personTabs.map { it.route to it.label }, domain, onSelect = { domain = it })
                            }
                        },
                        titleVariant = ScreenTitleVariant.PROFILE,
                    )
                }
            }
        },
        footer = if (m != null && editable && !linked) ({
            ScreenFooter {
                if (session.flag("voice") && !session.me.is_demo) Button(
                    onClick = { onSpeakEntry(memberId) },
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(12.dp),
                ) { Text("Speak an entry") }
                OutlinedButton(
                    onClick = { onLogReading(memberId) },
                    modifier = Modifier.weight(1f),
                    shape = RoundedCornerShape(12.dp),
                ) { Text("Log manually") }
            }
        }) else null,
    ) {
        if (m == null) MutedText(if (member?.isFailure == true) "Couldn't load this person's profile." else "Loading profile…")
        if (m != null && !linked && domain == "profile") {
            SectionCard("Details") {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                    verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                ) {
                    // Photo + a camera affordance to set/replace it (hidden for a linked
                    // person — their profile, incl. photo, is managed in their own account).
                    MemberPhotoHeader(
                        repo = repo,
                        familyId = fid,
                        member = m,
                        editable = editable,
                        onUpdated = { memberRefresh++ },
                    )
                    // The demographics used to be an unlabelled column reading "Tap to edit":
                    // a control with no name for a screen reader and no shape for anyone else.
                    // Editing is the header's "Edit details" action; this is the record.
                    Column(Modifier.weight(1f)) { MutedText(memberSubtitle(m)) }
                }
            }
        }

        if (linked) {
            SectionCard {
                MutedText(
                    "Shared from ${m!!.linked_unit_name} — health details are managed in their own " +
                        "account. Here you only track how they connect to your family.",
                )
                MutedText(
                    "To remove this person, unlink the accounts on the Connections page — they " +
                        "can't be deleted from here.",
                )
                OutlinedButton(onClick = onOpenConnections, modifier = Modifier.fillMaxWidth()) {
                    Text("Go to Connections")
                }
            }
        } else if (m != null) {
            // Link-sourced intake submissions land pending — owner/admin reviews them on the
            // record itself. Every other person-level action is in the header's Manage sheet.
            if (domain == "profile" && canManage(session)) {
                IntakePendingReviewSection(
                    repo = repo,
                    session = session,
                    familyId = fid,
                    memberId = memberId,
                    externalRefresh = intakeRefresh,
                    onReviewed = { intakeRefresh++; memberRefresh++; MembersRefresh.bump() },
                )
            }
            // Health sections load their own data, so a linked person never fetches it.
            // Keyed on intakeRefresh so an applied intake (a batch of records/meds/demographics)
            // reloads every section at once.
            androidx.compose.runtime.key(intakeRefresh) {
                PersonHealthSections(
                    understand = understand,
                    me = session.me,
                    repo,
                    fid,
                    session,
                    memberId,
                    m?.display_name ?: "this person",
                    editable,
                    onOpenCollection,
                    onOpenDocument,
                    onOpenSleep = { onOpenSleep(memberId) },
                    onOpenCycle = { onOpenCycle(memberId) },
                    onOpenNutrition = { onOpenNutrition(memberId) },
                    onOpenExercise = { onOpenExercise(memberId) },
                    onOpenMeasurements = { onOpenMeasurements(memberId) },
                    onOpenMedications = { onOpenMedications(memberId) },
                    onOpenSupplements = { onOpenSupplements(memberId) },
                    // The regimen screen opens its own add form when it sees this key
                    // (ConsumeQuickAdd("medication") in SupplementsScreen).
                    onAddMedication = { PendingAdd.target = "medication"; onOpenMedications(memberId) },
                    onOpenMetric = { metric -> onOpenMetric?.invoke(memberId, metric) ?: onOpenMeasurements(memberId) },
                    onOpenLabs = { onOpenLabs(memberId) },
                    labsEnabled = session.flag("labs"),
                    onOpenGrowth = if (onOpenGrowth != null && session.flag("growth")) { { onOpenGrowth(memberId) } } else null,
                    onOpenHub = onOpenHub,
                    onOpenHubs = onOpenHubs,
                    onOpenAllergies = onOpenAllergies,
                    hubBuilderEnabled = hubCanBuild(editable, session.flag("hub_builder"), "resolved"),
                    hubsEnabled = session.flag("condition_hubs"),
                    geneticsEnabled = session.flag("genetics"),
                    treatmentsEnabled = session.flag("treatments"),
                    pregnancyOperatorOn = session.operatorFlag("pregnancy"),
                    labExtractionEnabled = session.flag("lab_extraction"),
                    imagingViewerEnabled = session.flag("imaging_viewer"),
                    country = session.me.country,
                    sex = m?.sex,
                    bloodType = m?.blood_type,
                    profileObservation = observedMember?.getOrNull()?.observation,
                    birthYear = m?.birth_year,
                    birthDate = m?.birth_date,
                    isDeceased = m?.is_deceased == true,
                    deceasedOn = m?.deceased_on,
                    minor = minorIfRead(m),
                    relRefresh = relRefresh,
                    domain = domain,
                    onDocumentReadFailure = onDocumentReadFailure,
                )
            }
        }

        if (claimGrantOpen && m?.user_id == null && editable && canManage(session)) {
            key(session.me.id, fid, memberId) { ClaimGrantDialog(repo, session, fid, memberId) { claimGrantOpen = false } }
        }
        if (claimSelfOpen && editable) {
            key(session.me.id, fid, memberId) { ClaimSelfDialog(repo, fid, memberId, { claimSelfOpen = false }, { memberRefresh++; MembersRefresh.bump(); vm.reloadSession() }) }
        }
        if (moveOutOpen && m != null && canMoveOut) {
            MoveOutDialog(vm, fid, memberId, m.display_name, onDismiss = { moveOutOpen = false }, onMovedOut = onBack)
        }

        if (leaveOpen) {
            LeaveFamilyDialog(vm, fid, session.me.units.find { it.id == fid }?.name ?: "this family",
                onDismiss = { leaveOpen = false }, onLeft = onBack)
        }

        if (shareReportOpen) {
            // The ONE doctor-sharing flow, this person preselected (fresh safe sections).
            DoctorSharingFlow(
                repo = repo,
                session = session,
                preset = DoctorSharingPreset(memberId, null, emptyList(), null),
                onDismiss = { shareReportOpen = false },
                onReadFailure = onDocumentReadFailure,
            )
        }

        if (m != null) {
            GiveLoginAccessDialog(
                open = loginAccessOpen,
                repo = repo,
                familyId = fid,
                memberId = memberId,
                memberName = m.display_name,
                emailConfigured = session.me.email_configured,
                onDismiss = { loginAccessOpen = false },
            )
        }

        if (m != null) androidx.compose.runtime.key(intakeDraftRevision) {
            IntakeWizard(
                open = intakeWizardOpen,
                repo = repo,
                familyId = fid,
                memberId = memberId,
                memberName = m.display_name,
                onDismiss = { intakeWizardOpen = false },
                onApplied = {
                    intakeWizardOpen = false
                    intakeDraftRevision++
                    intakeRefresh++
                    memberRefresh++
                    MembersRefresh.bump()
                },
            )
        }

        if (intakeLinkOpen && m != null) {
            SendIntakeLinkDialog(
                repo = repo,
                familyId = fid,
                memberId = memberId,
                memberName = m.display_name,
                onDismiss = { intakeLinkOpen = false },
            )
        }

        if (manageOpen && m != null) {
            AddSheet(
                forPersonName = m.display_name,
                targets = manageTargets,
                onVoice = null,
                title = "Manage this person",
                subtitle = "Their record, who may see it, and who holds it",
                onTarget = { target ->
                    // These dialogs replace the sheet; only their final close returns to Manage.
                    // Twin: web PersonPage.tsx moreButton.
                    if (target.key != "assistant") focusHandoff?.handoff()
                    manageOpen = false
                    when (target.key) {
                        "assistant" -> onOpenAssistant(memberId)
                        "share" -> shareReportOpen = true
                        "login" -> loginAccessOpen = true
                        "claim-grant" -> claimGrantOpen = true
                        "claim-self" -> claimSelfOpen = true
                        "intake" -> intakeWizardOpen = true
                        "intake-link" -> intakeLinkOpen = true
                        "move-out" -> if (canMoveOut) moveOutOpen = true
                        "leave" -> leaveOpen = true
                        "remove" -> removeOpen = true
                    }
                },
                onDismiss = { manageOpen = false },
            )
        }

        if (removeOpen && m != null) {
            // Deleting a person re-authenticates like leave. Never queued offline.
            var removePassword by rememberUntilLock { "" }
            var removeCode by rememberUntilLock { "" }
            val removeOwner = rememberSigninCodeState(repo, "remove/$fid/$memberId")
            val removeTotp by load(Unit) { repo.api.twofaStatus() }
            val removeReauth = rememberReauthPasskey(repo.api, me = session.me, twoFactorEnabled = removeTotp?.getOrNull()?.enabled)
            val removeTotpOn = removeTotp?.getOrNull()?.enabled == true
            // A FormDialog, not ConfirmDialog: a password field in a wrap-content AlertDialog never settles.
            val removeBusy = memberWrite.busy || removeOwner.busy
            FormDialog(
                onDismissRequest = { if (!removeBusy) { removeOpen = false; memberWrite.clear() } },
                title = { Text("Remove ${m.display_name}?") },
                text = {
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        Text("This deletes their record and everything recorded against it — " +
                            "measurements, documents, history. It can't be undone.")
                        MutedText(PERSON_DELETE_REAUTH)
                        DossierTextField(value = removePassword, onChange = { removePassword = it }, label = "Your password",
                            enabled = !memberWrite.busy, password = true)
                        if (removeTotpOn) DossierTextField(value = removeCode, onChange = { removeCode = it }, label = "Authentication code",
                            enabled = !memberWrite.busy, keyboardType = KeyboardType.NumberPassword)
                        ReauthPasskeyNote(removeReauth)
                        SigninCodeEntry(repo, removeOwner, enabled = !memberWrite.busy, showFactor = false)
                        memberWrite.error?.let { WriteError(it) }
                    }
                },
                dismissButton = {
                    OutlinedButton(enabled = !removeBusy, onClick = { removeOpen = false; memberWrite.clear() }) { Text("Cancel") }
                },
                confirmButton = { Button(
                    enabled = !removeBusy && removePassword.isNotBlank() && (!removeTotpOn || removeCode.isNotBlank()),
                    colors = androidx.compose.material3.ButtonDefaults.buttonColors(containerColor = com.dossiermd.ui.theme.toneTint(com.dossiermd.ui.theme.Tone.CLAY), contentColor = MaterialTheme.colorScheme.onSurface).readableWhenDisabled(),
                    onClick = {
                    memberWrite.run("Couldn't remove this person.", write = {
                        try {
                            val response = removeReauth.send(fid) { passkey -> removeOwner.attempt { proof ->
                                repo.api.deleteMember(fid, memberId, com.dossiermd.data.MemberDeleteRequest(
                                    password = removePassword, totp_code = removeCode.trim().ifBlank { null },
                                    preauth_nonce = proof?.nonce, attempt_grant = proof?.grant,
                                    passkey_handle = passkey?.handle, passkey_assertion = passkey?.assertion,
                                )).also { if (!it.isSuccessful) throw retrofit2.HttpException(it) }
                            } }
                            deletionRequestId = response.body()?.request_id
                        }
                        catch (e: Exception) {
                            if (e is kotlinx.coroutines.CancellationException) throw e
                            reauthRefusalMessage(e)?.let { throw IllegalStateException(it) }
                            // TWIN: iOS PersonScreen.swift — 409 also carries login departure guidance.
                            if ((e as? retrofit2.HttpException)?.code() == 409) {
                                removeOpen = false
                                deleteError = personDepartureMessage(e.response()?.errorBody()?.string().orEmpty())
                                    ?: "Couldn't remove this person."
                            }
                            throw e
                        }
                    }, onSuccess = { removeOpen = false; memberRefresh++; MembersRefresh.bump(); if (deletionRequestId == null) onBack() },
                        deadlineMs = removeReauth.writeDeadlineMs)
                    },
                ) { Text(if (memberWrite.busy) "Remove person…" else "Remove person") } },
            )
        }

        if (domain == "profile" || linked) SectionCard("Relationships") {
            if (editable) {
                OutlinedButton(onClick = { addRelOpen = true }, modifier = Modifier.fillMaxWidth()) {
                    Text("Add relationship")
                }
            }
            val relList = rels?.getOrNull()
            val mem = members?.getOrNull()
            when {
                rels?.isFailure == true || members?.isFailure == true ->
                    MutedText("Couldn't load relationships.")
                relList == null || mem == null -> CircularProgressIndicator(Modifier.height(20.dp))
                else -> {
                    val byId = mem.associateBy { it.id }
                    val mine = relList.filter { it.from_member_id == memberId || it.to_member_id == memberId }
                    if (mine.isEmpty()) {
                        MutedText("No relationships recorded.")
                    } else {
                        if (editable) MutedText("Tap a relationship to remove it.")
                        mine.forEach { rel ->
                            val (label, otherId) = interpretRelation(rel, memberId)
                            RowItem(
                                title = byId[otherId]?.display_name ?: "Unknown",
                                subtitle = label,
                                onClick = if (editable) ({ deleteRel = rel }) else null,
                            )
                        }
                    }
                }
            }
        }

        if (editMemberOpen && m != null) {
            EditMemberDialog(
                member = m,
                saving = memberWrite.busy, error = memberWrite.error,
                onDismiss = { editMemberOpen = false; memberWrite.clear() },
                onSave = { upd ->
                    memberWrite.run("Couldn't save this person.", write = { repo.api.updateMemberProfile(fid, memberId, upd.toMemberProfileUpdateBody(m.birth_date)) },
                        onSuccess = { editMemberOpen = false; memberRefresh++; MembersRefresh.bump() })
                },
                // Removing a person is not an edit: it lives in the header's Manage sheet,
                // behind a ConfirmDialog, gated on owner/admin the way the server gates it.
            )
        }
        deleteError?.let { msg ->
            val linkedConflict = msg.startsWith("This person is shared from a connected account.")
            AlertDialog(
                title = { Text("Can't remove this person") },
                text = { Text(msg) },
                confirmButton = {
                    TextButton(onClick = { deleteError = null; if (linkedConflict) onOpenConnections() }) {
                        Text(if (linkedConflict) "Connections" else "OK")
                    }
                },
                dismissButton = {
                    if (linkedConflict) TextButton(onClick = { deleteError = null }) { Text("OK") }
                },
                onDismissRequest = { deleteError = null },
            )
        }
        if (addRelOpen || relationshipWrite.snapshot != null) {
            // One Idempotency-Key per open form (rememberCreateKey): a retry replays, never re-links.
            AddRelationshipDialog(
                open = addRelOpen,
                meId = memberId,
                // Read-safe: people's names and the picker; a failed roster only drops names.
                members = members?.getOrNull().orEmpty(),
                saving = relationshipWrite.busy, error = relationshipWrite.error,
                write = relationshipWrite, onRetry = { relationshipWrite.retry() },
                onDismiss = { addRelOpen = false },
                onSave = { rel ->
                    relationshipWrite.runKeyed(repo, fid, memberId, "relationships", rel,
                        write = { frozen -> repo.api.createRelationship(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                        onSuccess = { addRelOpen = false; relRefresh++ })
                },
            )
        }
        deleteRel?.let { rel ->
            val otherId = interpretRelation(rel, memberId).second
            // Read-safe: the row that opened this came from the same list.
            val parentLinks = if (rel.relation_type == "sibling") sharedParentLinks(rels?.getOrNull().orEmpty(), memberId, otherId) else emptyList()
            var ticked by remember(rel.id) { mutableStateOf(emptySet<String>()) }
            val context = LocalContext.current
            fun nameOf(id: String) = members?.getOrNull()?.find { it.id == id }?.display_name ?: "Unknown"
            ConfirmDialog(
                title = "Remove relationship?",
                body = "This removes the link, not the person.",
                confirmLabel = "Remove",
                destructive = true,
                busy = relationshipDeleteWrite.busy,
                error = relationshipDeleteWrite.error,
                onDismiss = {
                    if (!relationshipDeleteWrite.busy) {
                        // A removal that failed or timed out part-way may have removed some links.
                        if (relationshipDeleteWrite.error != null) relRefresh++
                        deleteRel = null; relationshipDeleteWrite.clear()
                    }
                },
                onConfirm = {
                    // The sibling link first, then each ticked parent link; one that fails doesn't stop the
                    // rest. A link that is already gone counts as removed.
                    suspend fun remove(id: String) {
                        try {
                            repo.api.deleteRelationship(fid, id)
                        } catch (e: retrofit2.HttpException) {
                            if (!OfflinePolicy.isApiRejection(e, setOf(404))) throw e
                        }
                    }
                    val parentIds = parentLinks.map { it.id }.filter { it in ticked }
                    var parentsLeft = false
                    relationshipDeleteWrite.run("Couldn't remove this relationship.", write = {
                        remove(rel.id)
                        parentIds.forEach { id ->
                            try {
                                remove(id)
                            } catch (e: kotlinx.coroutines.CancellationException) {
                                throw e
                            } catch (_: Exception) {
                                parentsLeft = true
                            }
                        }
                    }, onSuccess = {
                        deleteRel = null; relRefresh++
                        if (parentsLeft) android.widget.Toast.makeText(context, PARENT_LINKS_LEFT, android.widget.Toast.LENGTH_LONG).showUnlessLocked()
                    })
                },
                extraContent = if (parentLinks.isEmpty()) null else ({
                    MutedText(sharedParentsNote(parentLinks.map { it.from_member_id }.distinct().map(::nameOf)))
                    parentLinks.forEach { link ->
                        Row(
                            Modifier.fillMaxWidth().heightIn(min = 48.dp)
                                .toggleable(value = link.id in ticked, enabled = !relationshipDeleteWrite.busy, role = Role.Checkbox) {
                                    ticked = if (it) ticked + link.id else ticked - link.id
                                },
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                        ) {
                            androidx.compose.material3.Checkbox(checked = link.id in ticked, onCheckedChange = null)
                            Text("${nameOf(link.from_member_id)} — parent of ${nameOf(link.to_member_id)}")
                        }
                    }
                }),
            )
        }
    }
            }
        }
    }
}

/** The card's reads, each with its own state, and the one model ([buildEmergencyCard]) both the card
 *  and its shared text are drawn from. TWINS: web `useEmergencyCard` ↔ iOS `emergencyCard`. */
@Composable
private fun EmergencyCardSection(
    person: MemberDto,
    profile: ReadObservation?,
    records: Result<ObservedRead<List<RecordOut>>>?,
    medications: Result<ObservedRead<List<SupplementOut>>>?,
    contacts: Result<ObservedRead<com.dossiermd.data.CollectedHistory<com.dossiermd.data.CareProviderOut>>>?,
    session: Session,
    onRetryRecords: () -> Unit,
    onRetryMedications: () -> Unit,
    onRetryContacts: () -> Unit,
) {
    val formats = DateFormatPrefs.context
    val recordsFact = records.readFact()
    val saved = (listOf(profile) + listOf(records, medications, contacts).map { it?.getOrNull()?.observation })
        .filterNotNull().filter { it.failure != null }.map { it.syncedAt }
    val card = buildEmergencyCard(
        person = person,
        records = recordsFact.map { it.value },
        medications = medications.readFact().map { it.value },
        // Only a resolved policy says the care team is off; an unchecked one proves nothing.
        contacts = when (session.flagResolution) {
            FlagResolution.PENDING -> ReadFact.Pending
            FlagResolution.ERROR -> ReadFact.Unavailable(null)
            FlagResolution.RESOLVED -> if (session.flag("care_team")) contacts.readFact().map { it.value } else null
        },
        format = EmergencyFormat({ fmtDate(it, formats) }, { fmtTime(it, formats) }, today()),
        savedCopy = if (saved.isEmpty()) null
        else EmergencySavedCopy(if (null in saved) null else saved.filterNotNull().min().let { fmtInstant(it, formats) }),
        recordsIncomplete = (recordsFact as? ReadFact.Unavailable)?.error is com.dossiermd.data.offline.IncompleteSavedCopyException,
        // What the shown rows were read with, or what a read since then said.
        privateLeftOut = listOf(records, medications).any { it?.getOrNull()?.observation?.privateLeftOut == true } ||
            PrivateOmitted.has(listOf("records", "supplements"), person.id),
    )
    val context = androidx.compose.ui.platform.LocalContext.current
    val retryAvailability = LocalFeatureAvailabilityRetry.current
    val phoneAction = remember(person.id) { ExternalActivityAction("phone app") }
    SectionCard("Emergency (ICE)") {
        Text(card.identity, style = MaterialTheme.typography.bodyMedium)
        card.provenance.forEach { Text(it, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold) }
        phoneAction.error?.let { WriteError(it) }
        card.sections.forEach { section ->
            EmergencySectionBody(
                section,
                onRetry = when (section.key) {
                    "contacts" -> if (session.flagResolution == FlagResolution.ERROR) retryAvailability ?: onRetryContacts else onRetryContacts
                    "medications" -> onRetryMedications
                    else -> onRetryRecords
                },
                onDial = { href ->
                    phoneAction.launch {
                        context.startActivity(android.content.Intent(android.content.Intent.ACTION_DIAL, android.net.Uri.parse(href)))
                    }
                },
            )
        }
        MutedText(if (card.includesPrivate) "$EMERGENCY_CAVEAT $EMERGENCY_PRIVATE_NOTE" else EMERGENCY_CAVEAT)
        OutlinedButton(
            onClick = {
                val send = android.content.Intent(android.content.Intent.ACTION_SEND).apply {
                    type = "text/plain"
                    putExtra(android.content.Intent.EXTRA_TEXT, emergencyText(card))
                }
                runCatching { context.startActivity(android.content.Intent.createChooser(send, "Share emergency card")) }
            },
            modifier = Modifier.fillMaxWidth(),
            // Shareable as soon as ANY section landed — the text names the ones that did not.
            enabled = card.shareable,
        ) { Text("Share as text") }
    }
}

/** One labelled section of the ICE card, answering for its own read. */
@Composable
private fun EmergencySectionBody(section: EmergencySection, onRetry: () -> Unit, onDial: (String) -> Unit) {
    MutedText(section.title)
    ReadFactSection(section.read, section.subject, onRetry = onRetry) { facts ->
        if (facts.items.isEmpty()) MutedText(section.empty)
        facts.items.forEach { item ->
            val contact = item.contact
            val href = contact?.href
            if (contact == null || href == null) {
                Text("• ${item.line}", style = MaterialTheme.typography.bodyMedium)
            } else {
                Text("• ${contact.label}", style = MaterialTheme.typography.bodyMedium)
                TextButton(
                    onClick = { onDial(href) },
                    modifier = Modifier.semantics { contentDescription = "Call ${contact.name}, ${contact.phone}" },
                ) { Text(contact.phone) }
            }
        }
        facts.note?.let { MutedText(it) }
        if (facts.resolved.isNotEmpty()) {
            Text(EMERGENCY_RESOLVED, style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.SemiBold)
            facts.resolved.forEach { Text("• ${it.line}", style = MaterialTheme.typography.bodyMedium) }
        }
    }
}

/**
 * The health sections of a person's profile — records, measurements (+ glucose
 * analytics), lab results, supplements, and documents. Only rendered for a person
 * tracked in *this* family; a "shared-in" (linked) person hides all of these, so this
 * composable owns its own data loads (they never run for a linked member).
 */
@Composable
private fun PersonHealthSections(
    understand: ((com.dossiermd.data.SourceRef) -> Unit)?,
    me: com.dossiermd.data.Me?,
    repo: DossierMDRepository,
    fid: String,
    session: Session,
    memberId: String,
    memberName: String,
    editable: Boolean,
    onOpenCollection: (String) -> Unit,
    onOpenDocument: (String) -> Unit,
    onOpenSleep: () -> Unit,
    onOpenCycle: () -> Unit,
    onOpenNutrition: () -> Unit,
    onOpenExercise: () -> Unit,
    onOpenMeasurements: () -> Unit,
    onOpenLabs: () -> Unit,
    labsEnabled: Boolean,
    // The person's Growth screen, when reachable (a known child's BMI note links there).
    onOpenGrowth: (() -> Unit)? = null,
    onOpenMetric: (String) -> Unit,
    onOpenHub: (String) -> Unit = {},
    onOpenHubs: (String) -> Unit = {},
    onOpenAllergies: (String) -> Unit = {},
    hubsEnabled: Boolean = false,
    hubBuilderEnabled: Boolean = false,
    geneticsEnabled: Boolean = false,
    treatmentsEnabled: Boolean = false,
    // Switched off by the operator, the pregnancy API refuses: a KNOWN "no pregnancy" for the
    // cycle card, not a failed read (Today reads it the same way).
    pregnancyOperatorOn: Boolean = true,
    // Plan-tiered flags for the Documents card rows (default true = today's behaviour).
    labExtractionEnabled: Boolean = true,
    imagingViewerEnabled: Boolean = true,
    country: String?,
    sex: String?,
    bloodType: String? = null,
    profileObservation: ReadObservation? = null,
    birthYear: Int? = null,
    birthDate: String? = null,
    isDeceased: Boolean = false,
    deceasedOn: String? = null,
    minor: Boolean? = false,
    // The outer screen's relationship-reload counter — adding/removing a relationship changes
    // this person's hereditary-risk (which blood relatives are counted), so fold it into that fetch.
    relRefresh: Int = 0,
    domain: String = "vitals",
    onOpenMedications: () -> Unit = {},
    onOpenSupplements: () -> Unit = {},
    onAddMedication: () -> Unit = {},
    onDocumentReadFailure: (Throwable) -> Unit = {},
) {
    var measRefresh by remember { mutableStateOf(0) }
    var recRefresh by remember { mutableStateOf(0) }
    var contactRefresh by remember { mutableStateOf(0) }
    var addRecordOpen by remember(fid, memberId) { mutableStateOf(false) }
    var addAllergyOpen by remember(fid, memberId) { mutableStateOf(false) }
    var editRecord by remember(fid, memberId) { mutableStateOf<RecordOut?>(null) }
    val recordWrite = rememberCreateFormWrite(repo, fid, "record")
    val allergyCreateWrite = rememberCreateFormWrite(repo, fid, "new-allergy/$memberId")
    val recordCreateWrite = rememberCreateFormWrite(repo, fid, "new-record/$memberId")
    val readingDeleteWrite = rememberFormWrite("delete-reading/$fid/$memberId")
    val favoriteWrite = rememberFormWrite(listOf(repo, fid, memberId, "favorite"))
    val labWrite = rememberFormWrite("lab/$fid/$memberId")
    val labWriteOwner = rememberFeatureReadOwner(session, listOf("labs"), "$fid/$memberId", live = true)
    var deleteReading by remember(fid, memberId) { mutableStateOf<MeasurementOut?>(null) }
    var labRefresh by remember { mutableStateOf(0) }
    // Retry seams for reads whose failure used to render as an EMPTY list. Each is
    // in its read's key, so bumping it re-reads exactly that list and nothing else.
    var medsRefresh by remember { mutableStateOf(0) }
    var riskRefresh by remember { mutableStateOf(0) }
    var cycleRefresh by remember { mutableStateOf(0) }
    var sleepRefresh by remember { mutableStateOf(0) }
    var nutritionRefresh by remember { mutableStateOf(0) }
    var exerciseRefresh by remember { mutableStateOf(0) }
    var addLabOpen by remember(fid, memberId) { mutableStateOf(false) }
    var confirmDeletePanel by remember(fid, memberId) { mutableStateOf<LabPanelOut?>(null) }
    var editLabPanel by remember(fid, memberId) { mutableStateOf<LabPanelOut?>(null) }
    // Every read below is keyed to the tab that DRAWS it. The profile used to issue all twenty on
    // every open — documents, the lab catalog, hereditary risk, four trackers — for a screen that
    // then rendered three vital cards, so the slowest of them set how long the page took to settle
    // and the person paid for nine sections they were not looking at. A tab switch reads
    // what that tab needs, and nothing else.
    val vitals = domain == "vitals"
    val profile = domain == "profile"
    val meds = domain == "meds"
    val docs = domain == "docs"
    val labs = domain == "labs"
    // Records feed the Profile tab's own three cards AND the Docs tab's condition filter.
    // The emergency card must have every record; the other cards share that read. Where only a saved
    // copy that may be incomplete is left, they still show it and the emergency card does not.
    val allRecords = if (profile) {
        featureLoad(session, emptyList(), memberId to recRefresh) { withReadObservation("records", memberId) { readPersonRecords(repo.api, fid, memberId) } }.value
    } else {
        null
    }
    val recordsRead = if (docs || allRecords?.exceptionOrNull() is com.dossiermd.data.offline.IncompleteSavedCopyException) {
        featureLoad(session, emptyList(), memberId to recRefresh) { readRecordsOrSaved(repo.api, fid, memberId) }.value
    } else {
        allRecords?.map { RecordsRead(it.value, complete = true, live = it.observation.failure == null) }
    }
    val records = recordsRead?.map { it.rows }
    val recordsIncomplete = recordsRead?.getOrNull()?.complete == false
    val contacts = if (profile) {
        featureLoad(session, listOf("care_team"), memberId to contactRefresh) {
            withReadObservation { repo.api.careProviderHistory(fid, memberId) }
        }.value
    } else {
        null
    }
    val personReadings = if (vitals) load(listOf(memberId to measRefresh, displayZone().id)) { repo.personReadings(fid, memberId) }.value else null
    val measurements = personReadings?.map { it.readings }
    // Read-safe: the failed read is shown by every card that takes `measurements`.
    val measurementDays = personReadings?.getOrNull()?.days
    val metricRanges = if (vitals) load(memberId to measRefresh) { repo.api.metricRanges(fid, memberId) }.value else null
    // Panels carry the Vitals tab's HbA1c story as well as the Labs tab's own list.
    val panels = if (vitals || labs) featureLoad(session, listOf("labs"), memberId to labRefresh) { repo.api.labPanelHistory(fid, memberId).items }.value else null
    val labCatalog = if (labs) featureLoad(session, listOf("labs"), fid) { repo.api.labCatalog(fid) }.value else null
    val hereditaryRisk =
        if (profile) {
            featureLoad(session, listOf("family_history"), Triple(memberId, relRefresh, riskRefresh)) { repo.api.hereditaryRisk(fid, memberId) }.value
        } else {
            null
        }
    // Also keyed on SupplementsRefresh, so a dose logged from the quick-add sheet (or a change made
    // on the regimen screen) updates the Meds tab and the emergency card here too.
    val supplements =
        if (meds) {
            load(Triple(memberId, medsRefresh, SupplementsRefresh.version)) {
                repo.api.supplements(fid, memberId, kind = "supplement")
            }.value
        } else {
            null
        }
    // Medications are the Meds tab's stack and the emergency card's "current medications".
    val observedMedications =
        if (meds || profile) {
            load(Triple(memberId, medsRefresh, SupplementsRefresh.version)) {
                withReadObservation("supplements", memberId) { repo.api.supplements(fid, memberId, kind = "medication") }
            }.value
        } else {
            null
        }
    val medications = observedMedications?.map { it.value }
    var documentRefresh by remember(fid, memberId) { mutableStateOf(0) }
    val documents = if (docs) {
        featureLoad(session, listOf("documents"), Triple(fid, memberId, documentRefresh)) {
            documentsOwnedRequest(onDocumentReadFailure) {
                repo.api.documents(fid, memberId, ungrouped = true)
            }
        }.value
    } else {
        null
    }
    val collections = if (docs) {
        featureLoad(session, listOf("documents"), Triple(fid, memberId, documentRefresh)) {
            documentsOwnedRequest(onDocumentReadFailure) { repo.api.collections(fid, memberId) }
        }.value
    } else {
        null
    }
    val sleep = if (vitals) load(memberId to sleepRefresh) { repo.api.sleepEntries(fid, memberId) }.value else null
    val cycle = if (vitals) load(memberId) { repo.cycleLogs(fid, memberId) }.value else null
    // Cycle-card context so its summary matches the full Cycle screen: an active pregnancy
    // suspends predictions; the expected lengths seed them before averages are measurable.
    val cyclePregnancies = if (vitals) {
        load(Triple(memberId, cycleRefresh, pregnancyOperatorOn)) {
            if (pregnancyOperatorOn) repo.api.pregnancyHistory(fid, memberId).completeOrThrow() else emptyList()
        }.value
    } else {
        null
    }
    val cyclePref = if (vitals) load(memberId to cycleRefresh) { repo.api.cyclePreference(fid, memberId) }.value else null
    // 14-day window covers the person-screen Nutrition card's "today + recent days".
    val foodEntries = if (vitals) {
        load(memberId to nutritionRefresh) {
            // Day totals over the whole window, or the card's read failure — never a prefix.
            val start = todayDate().minusDays(13).toString()
            repo.foodHistory(fid, memberId, start = start, end = today()).requireFrom(start)
        }.value
    } else {
        null
    }
    val nutritionGoal = if (vitals) load(memberId to nutritionRefresh) { repo.api.nutritionGoal(fid, memberId) }.value else null
    val workouts = if (vitals) {
        load(memberId to exerciseRefresh) {
            repo.api.workoutSessionHistory(
                fid,
                memberId,
                start = todayDate().minusDays(27).toString(),
                end = today(),
            ).completeOrThrow()
        }.value
    } else {
        null
    }
    val memberHubs = if (profile && hubsEnabled) {
        key(fid, memberId) { load(listOf(fid, memberId, HubsRefresh.layout, "person-hubs")) { repo.api.memberHubs(fid, memberId) }.value }
    } else null
    val workoutGoal = if (vitals) load(memberId to exerciseRefresh) { repo.api.workoutGoal(fid, memberId) }.value else null
    // The condition/allergy picker queries the catalog server-side (debounced) from
    // inside AddRecordDialog — we only need the unit's preferred taxonomy here.
    val taxonomy = if (profile) load(fid) { repo.api.usage(fid).preferred_taxonomy }.value else null
    val preferred = taxonomy?.getOrNull() ?: "none"

    if (vitals) {
        PersonVitalStories(measurements, if (labsEnabled) panels else Result.success(emptyList()), metricRanges, onOpenMeasurements, onOpenLabs, onOpenMetric, me = me, repo = repo, familyId = fid,
            onRetryReadings = { measRefresh++ }, onRetryPanels = { labRefresh++ }, days = measurementDays)
    }

    if (profile) {
    // Active allergies/intolerances have their own section below. Historical entries
    // and medication/lab-result records remain readable in general clinical history.
    val dedicatedTypes = listOf("allergy", "intolerance")
    ExpandSection("Records", defaultOpen = true) {
        SectionCard("Records") {
            if (editable) {
                OutlinedButton(onClick = { addRecordOpen = true }, modifier = Modifier.fillMaxWidth()) {
                    Text("Add record")
                }
                MutedText("General clinical history — tap a record to edit or delete it.")
            } else {
                MutedText("General clinical history.")
            }
            ListState(records, empty = if (recordsIncomplete) EMERGENCY_INCOMPLETE else "No records recorded.", onRetry = { recRefresh++ }) { list ->
                val general = list.filter { it.record_type !in dedicatedTypes || it.ended_on != null }
                if (general.isEmpty()) {
                    MutedText(if (recordsIncomplete) EMERGENCY_INCOMPLETE else "No records yet.")
                } else {
                    if (recordsIncomplete) MutedText(EMERGENCY_INCOMPLETE)
                    general.sortedByDescending { recordSortKey(it) }.forEach { r ->
                        RecordRow(r, onClick = if (editable) ({ editRecord = r }) else null, onUnderstand = understand?.let { { it(com.dossiermd.data.SourceRef(r.id, com.dossiermd.data.SourceKind.record)) } })
                        // The hub the server linked to this condition (templates match server-side).
                        // An optional link: a failed hub read just omits it — it never claims "no hub".
                        if (hubsEnabled) {
                            memberHubs?.getOrNull()?.firstOrNull { it.record_id == r.id && !it.hidden }?.let { hub ->
                                TextButton(onClick = { onOpenHub(hub.id) }) { Text("Open ${hub.title} →") }
                            }
                        }
                    }
                }
            }
        }
    }

    if (hubsEnabled) {
        PersonHubsSection(
            repo = repo,
            familyId = fid,
            memberId = memberId,
            hubs = memberHubs,
            editable = editable,
            builderEnabled = hubBuilderEnabled,
            memberName = memberName,
            onOpenHub = onOpenHub,
            onOpenAll = { onOpenHubs(memberId) },
            session = session,
        )
    }

    // Allergies & intolerances — a focused section (add/edit reuses the record dialog).
    ExpandSection("Allergies & intolerances", defaultOpen = true) {
        SectionCard("Allergies & intolerances") {
            TextButton(onClick = { onOpenAllergies(memberId) }) { Text("Allergies") }
            if (editable) {
                OutlinedButton(onClick = { addAllergyOpen = true }, modifier = Modifier.fillMaxWidth()) {
                    Text("Add allergy / intolerance")
                }
            }
            // A failed read here used to say "None recorded." about ALLERGIES — the one empty state
            // in the app that can get someone hurt, and the one that must never be guessed.
            val none = noAllergiesText(memberId, complete = !recordsIncomplete)
            ListState(records, empty = none, onRetry = { recRefresh++ }) { list ->
                val allergies = list.filter { it.record_type in listOf("allergy", "intolerance") && it.ended_on == null }
                    .sortedByDescending { allergySeverityRank(it.details?.get("severity")) }
                if (allergies.isEmpty()) {
                    MutedText(none)
                } else {
                    if (recordsIncomplete) MutedText(EMERGENCY_INCOMPLETE)
                    allergies.forEach { r ->
                        UnderstandRecordAction(understand?.let { { it(com.dossiermd.data.SourceRef(r.id, com.dossiermd.data.SourceKind.record)) } })
                        val sev = r.details?.get("severity")
                        RowItem(
                            title = r.title,
                            subtitle = listOfNotNull(
                                if (r.record_type == "allergy") "Allergy" else "Intolerance",
                                sev?.replaceFirstChar { it.uppercase() },
                                r.details?.get("reaction"),
                            ).joinToString(" · "),
                            onClick = if (editable) ({ editRecord = r }) else null,
                        )
                    }
                }
            }
        }
    }

    // Emergency (ICE) — composed from what's already recorded; shareable as plain text.
    EmergencyCardSection(
        person = MemberDto(memberId, memberName, sex = sex, birth_year = birthYear, birth_date = birthDate, blood_type = bloodType),
        profile = profileObservation,
        records = allRecords,
        medications = observedMedications,
        contacts = contacts,
        session = session,
        onRetryRecords = { recRefresh++ },
        onRetryMedications = { medsRefresh++ },
        onRetryContacts = { contactRefresh++ },
    )

    // Geriatric snapshot — suggest-only surfacing for adults 65+ (never for the deceased).
    if (!isDeceased && (memberAgeYears(birthDate, birthYear, isDeceased, deceasedOn) ?: 0) >= 65) {
        CaregiverSection(
            repo = repo,
            fid = fid,
            memberId = memberId,
            // A copy that may lack an incident is an unread one here, never "None".
            records = if (recordsIncomplete) Result.failure(com.dossiermd.data.offline.IncompleteSavedCopyException()) else records,
            medications = medications,
            onRetryRecords = { recRefresh++ },
            onRetryMedications = { medsRefresh++ },
        )
    }

    }

    if (addAllergyOpen || allergyCreateWrite.snapshot != null) {
        AddRecordDialog(
            open = addAllergyOpen,
            memberId = memberId,
            repo = repo,
            familyId = fid,
            preferredTaxonomy = preferred,
            memberName = memberName,
            busy = allergyCreateWrite.busy, error = allergyCreateWrite.error,
                write = allergyCreateWrite, onRetry = { allergyCreateWrite.retry() },
            defaultType = "allergy",
            allowedTypes = listOf("allergy", "intolerance"),
            onDismiss = { addAllergyOpen = false },
            onSave = { create ->
                allergyCreateWrite.runKeyed(repo, fid, create.member_id, "records", create,
                    write = { frozen -> repo.api.createRecord(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                    onSuccess = { addAllergyOpen = false; recRefresh++ })
            },
            session = session,
        )
    }

    if (addRecordOpen || recordCreateWrite.snapshot != null) {
        AddRecordDialog(
            open = addRecordOpen,
            memberId = memberId,
            repo = repo,
            familyId = fid,
            preferredTaxonomy = preferred,
            memberName = memberName,
            busy = recordCreateWrite.busy, error = recordCreateWrite.error,
                write = recordCreateWrite, onRetry = { recordCreateWrite.retry() },
            onDismiss = { addRecordOpen = false },
            onSave = { create ->
                recordCreateWrite.runKeyed(repo, fid, create.member_id, "records", create,
                    write = { frozen -> repo.api.createRecord(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                    onSuccess = { addRecordOpen = false; recRefresh++ })
            },
            session = session,
        )
    }
    editRecord?.let { rec ->
        AddRecordDialog(
            memberId = memberId,
            repo = repo,
            familyId = fid,
            preferredTaxonomy = preferred,
            memberName = memberName,
            busy = recordWrite.busy, error = recordWrite.error,
            existing = rec,
            onDismiss = { editRecord = null; recordWrite.clear() },
            onSave = { upd ->
                recordWrite.run("Couldn't save the record.", write = { repo.api.updateRecord(fid, rec.id, upd.toUpdateBody()) },
                    onSuccess = { editRecord = null; recRefresh++ })
            },
            onDelete = {
                recordWrite.run("Couldn't delete the record.", write = { repo.api.deleteRecord(fid, rec.id) },
                    onSuccess = { editRecord = null; recRefresh++ })
            },
            session = session,
        )
    }

    if (vitals) {
    measurements?.getOrNull()?.takeIf { it.isNotEmpty() }?.let {
        // The metrics the cards at the top of this tab show already.
        val shownAbove = remember(it, panels, metricRanges, me, measurementDays, labsEnabled) {
            personVitalStories(it, if (labsEnabled) panels?.getOrNull() else null, metricRanges?.getOrNull(), me, measurementDays)
                .map { story -> story.key }.toSet()
        }
        // A favourite stays: its star is the only way to take it off on this page.
        val others = it.filter { m ->
            measurementComputationKey(m) !in shownAbove || isMetricFavorite(metricRanges?.getOrNull(), m.metric_type, m.custom_metric)
        }
        if (others.isNotEmpty()) SectionCard("More readings") {
            MutedText("Tap one to open its chart.")
            WriteError(favoriteWrite.error)
            MeasurementSparklines(
                others,
                me = me,
                repo = repo,
                familyId = fid,
                onPick = onOpenMetric,
                // Read-safe: without ranges a reading shows its value and no verdict.
                overrides = metricRanges?.getOrNull().orEmpty(),
                onToggleFavorite = if (editable) { mt, cm, fav ->
                    favoriteWrite.run(FAVORITE_FAILED,
                        write = { repo.api.setMetricFavorite(fid, com.dossiermd.data.MetricRangeFavorite(memberId, mt, cm, fav)).orNull() },
                        onSuccess = { measRefresh++ })
                } else null,
                favoriteBusy = favoriteWrite.busy,
                days = measurementDays,
            )
        }
        BodyCompositionCard(it, sex, minor, onOpenGrowth)
    }

    // Closed at first: it draws the metrics above once more. Logging is the bar at the bottom.
    ExpandSection("Charts and recent readings") {
        SectionCard("Measurements") {
            OutlinedButton(onClick = onOpenMeasurements, modifier = Modifier.fillMaxWidth()) {
                Text("Open all measurements")
            }
            ListState(measurements, empty = "No measurements yet.", onRetry = { measRefresh++ }) {
                MeasurementsBody(
                    list = it,
                    // Read-safe: without ranges a reading shows its value and no verdict.
                    overrides = metricRanges?.getOrNull().orEmpty(),
                    editable = editable,
                    repo = repo,
                    familyId = fid,
                    memberId = memberId,
                    memberName = memberName,
                    onChanged = { measRefresh++ },
                    onDeleteReading = { m -> deleteReading = m },
                    me = me,
                    days = measurementDays,
                    minor = minor != false,
                    session = session,
                    onOpenDocument = onOpenDocument,
                )
            }
        }
    }

    }

    deleteReading?.let { m ->
        AlertDialog(
            onDismissRequest = { if (!readingDeleteWrite.busy) { deleteReading = null; readingDeleteWrite.clear() } },
            confirmButton = {
                TextButton(enabled = !readingDeleteWrite.busy, onClick = {
                    readingDeleteWrite.run("Couldn't delete this reading.", write = { repo.api.deleteMeasurement(fid, m.id) },
                        onSuccess = { deleteReading = null; measRefresh++ })
                }) { Text("Delete", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(enabled = !readingDeleteWrite.busy, onClick = { deleteReading = null; readingDeleteWrite.clear() }) { Text("Cancel") } },
            title = { Text("Delete reading?") },
            text = { Column {
                readingDeleteWrite.error?.let { WriteError(it) }
                MutedText(
                    "${prettyMetric(m.metric_type, m.custom_metric)} · ${m.display()} · " +
                        fmtInstant(measuredMillis(m.measured_at)),
                )
            } },
        )
    }


    if (vitals) {
    // CGM-style analytics for blood-glucose readings (time-in-range, GMI, CV).
    measurements?.getOrNull()
        ?.filter { it.metric_type == "blood_glucose" }
        ?.takeIf { it.isNotEmpty() }
        ?.let { PersonGlucoseAnalytics(repo, fid, memberId, accountGlucoseUnit(me), measRefresh) }

    }

    if (meds) DosesSection(repo, fid, memberId, editable, memberName = memberName)

    if (profile) {
    if (!session.knownOff("assessments")) AssessmentsPersonSection(repo = repo, fid = fid, memberId = memberId, editable = editable)

    SocialHistorySection(repo, fid, memberId, editable)

    // Weight goals are adults-only (children get growth percentiles; the server enforces it too).
    if (minor == false) {
        WeightGoalSection(repo, fid, memberId, editable, isDeceased = isDeceased)
    }

    }

    if (labs && labsEnabled) {
    // Derived from the same bloodwork, so it belongs beside it. Renders nothing unless all
    // nine PhenoAge markers are present and recent (the endpoint 404s otherwise).
    BiologicalAgeCard(repo, session, memberId)

    SectionCard("Lab results") {
        if (editable) {
            OutlinedButton(onClick = { addLabOpen = true }, modifier = Modifier.fillMaxWidth()) {
                Text("Add lab panel")
            }
        }
        ListState(panels, empty = "No lab results yet.", onRetry = { labRefresh++ }) { list ->
            // Per-analyte trend across panels (mirrors the web LabResultsCard chart).
            LabTrendSection(
                repo = repo,
                familyId = fid,
                memberId = memberId,
                panels = list,
                catalog = labCatalog?.getOrNull(),
                refresh = labRefresh,
                session = session,
            )
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            list.sortedByDescending { it.collected_on }.forEach { p ->
                LabPanelRow(
                    panel = p,
                    catalog = labCatalog?.getOrNull(),
                    onUnderstand = understand?.let { { it(com.dossiermd.data.SourceRef(p.id, com.dossiermd.data.SourceKind.lab_panel)) } },
                    onDelete = if (editable) ({ confirmDeletePanel = p }) else null,
                    onEdit = if (editable) ({ editLabPanel = p }) else null,
                )
            }
            MedicalDisclaimer(LAB_DISCLAIMER)
        }
        if (labsEnabled) {
            OutlinedButton(onClick = onOpenLabs, modifier = Modifier.fillMaxWidth()) {
                Text("Open Lab results")
            }
        }
    }

    }

    LaunchedEffect(session.flag("labs"), editable) {
        if (!session.flag("labs") || !editable) { addLabOpen = false; editLabPanel = null; confirmDeletePanel = null }
    }
    if (session.flag("labs") && editable) {
    confirmDeletePanel?.let { p ->
        AlertDialog(
            onDismissRequest = { if (!labWrite.busy) { confirmDeletePanel = null; labWrite.clear() } },
            confirmButton = {
                TextButton(enabled = !labWrite.busy, onClick = {
                    labWrite.run("Couldn't delete this lab panel.", write = { labWriteOwner.read { if (!editable) throw kotlinx.coroutines.CancellationException("Lab editor retired"); repo.api.deleteLabPanel(fid, p.id) } },
                        onSuccess = { labWriteOwner.assertCurrent(); confirmDeletePanel = null; labRefresh++ })
                }) { Text("Delete", color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(enabled = !labWrite.busy, onClick = { confirmDeletePanel = null; labWrite.clear() }) { Text("Cancel") } },
            title = { Text("Delete “${p.panel_name}”?") },
            text = { Column { labWrite.error?.let { WriteError(it) }; MutedText("This removes the panel and all its results. This can't be undone.") } },
        )
    }

    // The shared editor hydrates once; wait for its catalogue before opening an edit.
    editLabPanel?.takeIf { labCatalog?.getOrNull() != null }?.let { target ->
        PersistedLabPanelDialog(repo, fid, memberId, labCatalog?.getOrNull(), panel = target,
            onDismiss = { editLabPanel = null },
            onFailure = onDocumentReadFailure,
            onSaved = { editLabPanel = null; labRefresh++ },
            session = session,
        )
    }

    run {
        PersistedLabPanelDialog(repo, fid, memberId, labCatalog?.getOrNull(),
            visible = addLabOpen,
            onDismiss = { addLabOpen = false },
            onFailure = onDocumentReadFailure,
            onSaved = { addLabOpen = false; labRefresh++ },
            session = session,
        )
    }

    }

    if (profile) {
    // Hereditary conditions among this person's blood relatives — drawn from the
    // family tree + relatives' hereditary records (server-computed).
    if (session.flag("family_history")) SectionCard("Hereditary risk") {
        MutedText("Hereditary conditions among this person's blood relatives.")
        ListState(
            hereditaryRisk,
            empty = "No hereditary conditions among blood relatives.",
            onRetry = { riskRefresh++ },
        ) { list ->
            list.forEach { HereditaryRiskRow(it) }
            MedicalDisclaimer(
                "Hereditary risk reflects conditions recorded for blood relatives — it is " +
                    "informational, not a diagnosis or a genetic-risk assessment. Discuss your " +
                    "family history with a healthcare professional.",
            )
        }
    }

    // Structured genetics — self-hides when empty (mirrors GeneticsCard.tsx). Tier-2 by
    // default; the editor lives on the Genetics screen.
    if (geneticsEnabled) GeneticsPersonSection(repo, session, memberId)

    }

    if (meds) {
    // A summary of this person's active stack, with the way OUT of it: the tab used to end in
    // "Add them on the Medications page" and offer no link to that page, so the one place a
    // reader expects to manage a person's medications was a dead end.
    ExpandSection("Medications", defaultOpen = true) {
        SupplementStackSection(
            "Medications",
            medications,
            understand = understand,
            onManage = onOpenMedications,
            onAdd = if (editable) onAddMedication else null,
            onRetry = { medsRefresh++ },
        )
    }
    SupplementStackSection(
        "Supplements",
        supplements,
        understand = understand,
        onManage = onOpenSupplements,
        onRetry = { medsRefresh++ },
    )

    // Active treatment cycles (chemo / biologics) with their current C×D — self-hides when
    // there are none active (mirrors TreatmentsCard.tsx). Full editor on the Treatments screen.
    if (treatmentsEnabled) TreatmentsPersonSection(repo, fid, memberId)

    }

    if (vitals) {
    // Compact per-person summaries of the two domains that have their own screens.
    // Both reuse the canonical compute (PersonSleepCard / PersonNutritionCard) so the
    // numbers match the full Sleep / Nutrition pages; each handles its own empty state
    // and opens that page for details. That empty state ("No sleep logged…") is a statement about
    // the person, so a card is drawn only from a read that landed.
    PersonReadCard("Sleep", sleep.readFact(), "this person's sleep", onRetry = { sleepRefresh++ }) { entries ->
        PersonSleepCard(entries, onOpenSleep = onOpenSleep)
    }

    // Cycle — self-hides when the person has zero logs (mirrors CycleCard.tsx), so nothing
    // renders while loading or for a non-tracker. Its summary also needs the pregnancies and the
    // preference, and neither is read as "no" from a failure (Today's rule): a failed preference
    // read is a "Fertile window" told to someone on the pill, a failed pregnancy read a period
    // predicted for someone pregnant. A pending read waits; a failed one says so.
    cycle?.getOrNull()?.takeIf { it.isNotEmpty() }?.let { logs ->
        when (val basis = zipKnown(cyclePregnancies.readFact(), cyclePref.readFact()) { preg, pref -> preg to pref }) {
            is ReadFact.Known -> PersonCycleCard(
                logs = logs,
                pregnancies = basis.value.first,
                pref = basis.value.second,
                onOpen = onOpenCycle,
            )
            is ReadFact.Unavailable -> SectionCard("Cycle") {
                SectionReadError("This person's cycle summary couldn't be loaded.", onRetry = { cycleRefresh++ })
            }
            ReadFact.Pending -> Unit
        }
    }

    // One shared fetch for both the nutrition section's units — PersonNutritionCard needs the
    // imperial bool, NutrientsCard needs the raw "metric"/"imperial" string.
    val nutritionUsage by load(fid) { repo.api.usage(fid) }
    val nutritionUnits = nutritionUsage?.getOrNull()?.nutrition_units ?: "metric"

    val foodCaptures = rememberPendingCaptures(repo, fid, repo.offlineScope()?.first.orEmpty()).writes
    OnCaptureConfirmed(foodCaptures, fid, setOf("food_entry", "meal_preset_log")) { nutritionRefresh++ }
    PersonReadCard("Nutrition", foodEntries.readFact(), "this person's food diary", onRetry = { nutritionRefresh++ }) { entries ->
        PersonNutritionCard(
            entries = entries.rows,
            goal = nutritionGoal?.getOrNull(),
            onOpenNutrition = onOpenNutrition,
            imperial = nutritionUnits == "imperial",
        )
        if (foodWaiting(foodCaptures, fid, memberId, todayDate().minusDays(13).toString()..today(), entries)) MutedText(FOOD_WAITING)
    }

    // Pin "list": a 15-tile card grid is too dense in the profile layout.
    NutrientsCard(repo, fid, memberId, country, today(), nutritionUnits, view = "list", editable = editable, zone = displayZone().id)

    PersonReadCard("Exercise", workouts.readFact(), "this person's workouts", onRetry = { exerciseRefresh++ }) { window ->
        PersonExerciseCard(
            window = window,
            goal = workoutGoal?.getOrNull(),
            onOpen = onOpenExercise,
        )
    }

    }

    // Documents: filter by linked condition + type, sort by date, and share the
    // condition-scoped subset via a documents-only report link. Mirrors the web
    // PersonDocumentsCard.
    var docType by remember { mutableStateOf("") }
    var docSort by remember { mutableStateOf("newest") }
    // Scoped to family + person: a chip picked for one person never filters another's.
    var docConditionIds by remember(fid, memberId) { mutableStateOf<Set<String>>(emptySet()) }
    var shareDocsOpen by remember { mutableStateOf(false) }
    // Read-safe: the filter shows its own failure, and a picked condition is kept until a read lands.
    val recordList = records?.getOrNull().orEmpty()
    // Twin: web PersonDocumentsCard — the library's own labels, this person only.
    val conditions = documentConditionOptions(recordList, mapOf(memberId to memberName), memberId)
    val effectiveConditions = keptConditionSelection(docConditionIds, recordsRead, conditions)
    if (docs) {
    SectionCard("Documents") {
        // Read-safe: the card says which half failed and claims none only from both.
        val cols = collections?.getOrNull().orEmpty()
        val docs = documents?.getOrNull().orEmpty()
        val hasAny = cols.isNotEmpty() || docs.isNotEmpty()
        // Two reads make this one list: it is whole, and may say "No documents yet", only once
        // both have landed.
        val documentsFact = allKnown(documents.readFact(), collections.readFact())

        if (hasAny) {
            if (documentsFact is ReadFact.Unavailable) {
                SectionReadError(
                    "Some of this person's documents could not be loaded, so this list is incomplete.",
                    onRetry = { documentRefresh++ },
                )
            }
            SearchablePickerField("Type", docType, listOf("" to "All types") + DOCUMENT_TYPE_FILTERS, onPick = { docType = it })
            MutedText("Sort")
            ChipRow(listOf("newest" to "Newest first", "oldest" to "Oldest first"), docSort) { docSort = it }
            if (records?.isFailure == true) {
                SectionReadError(sectionReadError("this person's conditions"), onRetry = { recRefresh++ })
            }
            if (conditions.isNotEmpty() || effectiveConditions.isNotEmpty()) {
                MutedText(
                    if (conditions.isNotEmpty()) "Conditions"
                    else "Showing only documents for the conditions you picked.",
                )
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    FilterChip(
                        selected = effectiveConditions.isEmpty(),
                        onClick = { docConditionIds = emptySet() },
                        label = { Text("All") },
                    )
                    conditions.forEach { c ->
                        FilterChip(
                            selected = c.id in effectiveConditions,
                            onClick = {
                                docConditionIds =
                                    if (c.id in effectiveConditions) effectiveConditions - c.id else effectiveConditions + c.id
                            },
                            label = { Text(c.label) },
                        )
                    }
                }
            }
            if (editable) {
                TextButton(onClick = { shareDocsOpen = true }) {
                    Text(
                        if (effectiveConditions.isNotEmpty()) "Share these with a physician"
                        else "Share documents with a physician",
                    )
                }
            }
        }

        fun matchesCondition(linked: List<String>) =
            effectiveConditions.isEmpty() || linked.any { it in effectiveConditions }
        fun matchesType(t: String) = docType.isEmpty() || t == docType

        if (!hasAny) {
            ReadFactSection(documentsFact, "this person's documents", onRetry = { documentRefresh++ }) {
                MutedText("No documents yet.")
            }
        } else {
            // Background malware scan: poll while any listed file is still being checked.
            LaunchedEffect(docs) { evictScanned(docs) }
            ScanPolling(docs.any { it.scan_status == "pending" && it.file_available }) { documentRefresh++ }
            val shownCols = cols.filter { matchesCondition(it.linked_record_ids) && matchesType(it.document_type) }
            val shownDocs = docs.filter { matchesCondition(it.linked_record_ids) && matchesType(it.document_type) }
            val feed = shownCols.map { it.collection_date to DocFeedItem.Col(it) } +
                shownDocs.map { it.document_date to DocFeedItem.Doc(it) }
            val dated = feed.filter { !it.first.isNullOrBlank() }.sortedBy { it.first }
            val undated = feed.filter { it.first.isNullOrBlank() }
            val ordered = (if (docSort == "oldest") dated else dated.asReversed()) + undated
            if (ordered.isEmpty()) {
                MutedText("No documents match the filter.")
            } else {
                ordered.forEach { (_, item) ->
                    when (item) {
                        is DocFeedItem.Col ->
                            CollectionRow(
                                repo,
                                fid,
                                item.c,
                                editable = editable,
                                onReadFailure = onDocumentReadFailure,
                                onOpen = onOpenCollection,
                            )
                        is DocFeedItem.Doc ->
                            DocumentRow(
                                repo, fid, item.d, records = recordList, editable = editable,
                                onUnderstand = understand?.let { { it(com.dossiermd.data.SourceRef(item.d.id, com.dossiermd.data.SourceKind.document)) } },
                                labExtraction = labExtractionEnabled,
                                imagingViewer = imagingViewerEnabled,
                                onChanged = { documentRefresh++ },
                                onReadFailure = onDocumentReadFailure,
                            )
                    }
                }
            }
        }
    }

    }

    if (shareDocsOpen) {
        // Documents only, scoped to the conditions the Documents filter shows.
        DoctorSharingFlow(
            repo = repo,
            session = session,
            preset = documentDoctorSharingPreset(memberId, effectiveConditions),
            onDismiss = { shareDocsOpen = false },
            onReadFailure = onDocumentReadFailure,
        )
    }
}

/**
 * Caregiver dashboard — a compact geriatric overview shown for adults 65+ (suggest-only,
 * like questionnaire audience hints): polypharmacy + adherence (medications), falls /
 * incidents in the last 6 months (the "2 falls in 6 months" clinical trigger), the
 * latest cognition/function/falls screens, and the next appointment. Records and
 * medications reuse the loads the person page already holds. TWIN: web
 * `components/CaregiverCard.tsx`.
 */
@Composable
private fun CaregiverSection(
    repo: DossierMDRepository,
    fid: String,
    memberId: String,
    records: Result<List<RecordOut>>?,
    medications: Result<List<SupplementOut>>?,
    onRetryRecords: () -> Unit,
    onRetryMedications: () -> Unit,
) {
    var screensRefresh by remember { mutableStateOf(0) }
    var eventsRefresh by remember { mutableStateOf(0) }
    val assessments by load(memberId to screensRefresh) { repo.api.assessments(fid, memberId) }
    val events by load(memberId to eventsRefresh) { repo.api.events(fid, memberId) }
    val catalog by load(Triple(fid, "questionnaire-catalog", screensRefresh)) { repo.api.questionnaireCatalog(fid) }

    SectionCard("Caregiver overview") {
        MutedText("A geriatric snapshot — meds, falls, function screens, appointments.")

        // Four independent reads, so four facts: "0 active", "None" and "None scheduled" are said
        // only from a read that landed, and one failure never hides what the others did answer.
        ReadFactSection(medications.readFact(), "this person's medications", onRetryMedications) { list ->
            val activeMeds = list.filter { it.active }
            CaregiverFactRow(
                "Medications",
                "${activeMeds.size} active" + (if (activeMeds.size >= 5) " — polypharmacy" else ""),
                activeMeds.size >= 5,
            )
            val adherences = activeMeds.mapNotNull { it.adherence_30d }
            if (adherences.isNotEmpty()) {
                val avgAdherence = Math.round(adherences.average() * 100).toInt()
                CaregiverFactRow("Adherence (30 d)", "$avgAdherence%", avgAdherence < 80)
            }
        }

        // Calendar-6-months window (TWIN: web CaregiverCard localMonthsAgo(6)).
        val cutoff = todayDate().minusMonths(6).toString()
        val incidents = records.readFact().map { list ->
            list.filter { it.record_type == "incident" && it.occurred_on != null && it.occurred_on >= cutoff }
        }
        // Only decides the advice below and the count beside a known list, so unknown reads as 0.
        val falls = (incidents as? ReadFact.Known)?.value?.count { it.title.contains("fall", ignoreCase = true) } ?: 0
        ReadFactSection(incidents, "this person's falls and incidents", onRetryRecords) { recentIncidents ->
            CaregiverFactRow(
                "Falls / incidents (6 mo)",
                if (recentIncidents.isEmpty()) {
                    "None"
                } else {
                    "${recentIncidents.size}" +
                        (if (falls > 0) " ($falls fall${if (falls == 1) "" else "s"})" else "")
                },
                falls >= 2 || recentIncidents.size >= 2,
            )
        }

        // Latest function screen per instrument the catalog offers (the list is newest-first,
        // two takes of one day included). TWIN: web caregiverScreens.
        val screens = zipKnown(catalog.readFact(), assessments.readFact()) { offered, taken ->
            val instruments = caregiverScreens(offered.questionnaires)
            val screenKeys = instruments.map { it.first }
            val latest = taken
                .filter { it.questionnaire_key in screenKeys }
                .distinctBy { it.questionnaire_key }
                .associateBy { it.questionnaire_key }
            instruments.mapNotNull { (key, label) -> latest[key]?.let { label to it } }
        }
        ReadFactSection(screens, "this person's function screens", onRetry = { screensRefresh++ }) { rows ->
            rows.forEach { (label, a) ->
                CaregiverFactRow(label, "${a.interpretation ?: "Taken"} · ${fmtDate(a.taken_on)}")
            }
        }

        val today = today()
        ReadFactSection(events.readFact(), "this person's appointments", onRetry = { eventsRefresh++ }) { list ->
            val nextEvent = list
                .filter { it.status == "scheduled" && it.scheduled_for >= today }
                .minByOrNull { it.scheduled_for }
            CaregiverFactRow("Next appointment", nextEvent?.let { fmtDate(it.scheduled_for) } ?: "None scheduled")
        }

        if (falls >= 2) {
            MutedText(
                "Two or more falls in six months is the point clinicians recommend a falls " +
                    "assessment — consider the STEADI questionnaire and a doctor's visit.",
            )
        }
    }
}

@Composable
private fun CaregiverFactRow(label: String, value: String, warn: Boolean = false) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 4.dp),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
    ) {
        MutedText(label)
        Text(
            value,
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.Medium,
            color = if (warn) toneColor(Tone.OCHRE) else MaterialTheme.colorScheme.onSurface,
        )
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

/** A summary card that brings its own [SectionCard]: drawn only from a read that landed. Until
 *  then, and after a failure, the same titled card says which. */
@Composable
private fun <T> PersonReadCard(
    title: String,
    fact: ReadFact<T>,
    subject: String,
    onRetry: () -> Unit,
    card: @Composable (T) -> Unit,
) {
    if (fact is ReadFact.Known) card(fact.value)
    else SectionCard(title) { ReadFactSection(fact, subject, onRetry) {} }
}

/** Read-only stack summary for a person's supplements OR medications (one component, two
 *  uses — mirrors the web SupplementsCard with a `kind`). */
@Composable
private fun SupplementStackSection(
    title: String,
    data: Result<List<SupplementOut>>?,
    understand: ((com.dossiermd.data.SourceRef) -> Unit)?,
    onManage: (() -> Unit)? = null,
    onAdd: (() -> Unit)? = null,
    /** Read again. Without it a failed read says "No medications yet.", which about a
     *  medication list is a clinically dangerous thing to state on a guess. */
    onRetry: (() -> Unit)? = null,
) {
    SectionCard(
        title,
        // "Manage" appears on both stack cards and again in the header, so each one says what it
        // manages to a screen reader rather than reading as a third identical word.
        action = onManage?.let { manage ->
            {
                TextButton(
                    onClick = manage,
                    modifier = Modifier.semantics { contentDescription = "Manage $title" },
                ) { Text("Manage") }
            }
        },
    ) {
        ListState(data, empty = "No ${title.lowercase()} yet.", onRetry = onRetry) { list ->
            val stack = list.filter { it.active && !it.course_complete }
            if (stack.isEmpty()) {
                MutedText("No active ${title.lowercase()} recorded.")
            } else {
                val trackable = stack.filter { it.frequency != "as_needed" && it.adherence_30d != null }
                val overall = if (trackable.isNotEmpty()) {
                    (trackable.sumOf { it.adherence_30d ?: 0.0 } / trackable.size * 100).toInt()
                } else {
                    null
                }
                val takenToday = stack.count { it.taken_today }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    MutedText("Taken today")
                    Text(
                        buildString {
                            append("$takenToday / ${stack.size}")
                            if (overall != null) append("  ·  $overall% (30d)")
                        },
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                }
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                stack.forEach { s -> SupplementSummaryRow(s, understand?.let { { it(com.dossiermd.data.SourceRef(s.id, com.dossiermd.data.SourceKind.supplement)) } }) }
            }
        }
        onAdd?.let { add ->
            OutlinedButton(onClick = add, modifier = Modifier.fillMaxWidth()) {
                Text(regimenVocabulary(title.lowercase().dropLast(1)).add)
            }
        }
    }
}

/** Read-only summary of one active supplement, reusing the shared text helpers. */
@Composable
private fun SupplementSummaryRow(s: SupplementOut, onUnderstand: (() -> Unit)? = null) {
    Column(Modifier.fillMaxWidth().padding(vertical = 8.dp)) {
        Text(s.name, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
        regimenNextDueLabel(s, s.answeredToday, java.time.Instant.now())?.let { MutedText(it) }
        supplementSummary(s).takeIf { it.isNotBlank() }?.let { MutedText(it) }
        s.source_url?.takeIf { it.isNotBlank() }?.let { SourceUrlLink(it) }
        supplementAdherenceLabel(s).takeIf { it.isNotEmpty() }?.let { MutedText(it) }
        UnderstandRecordAction(onUnderstand)
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

// --- records ---------------------------------------------------------------

/** Render one entry of a record's type-specific `details` map as "Label: Value".
 * The key is humanized generically (`_`→space, capitalised); a few keys whose
 * *values* are enums (e.g. `intake_timing`) are humanized via their shared label
 * helper so a medication doesn't read "intake timing: with_food". */
fun recordDetailLine(key: String, value: String): String =
    recordDetailFact(key, value).let { (label, shown) -> "$label: $shown" }

fun recordDetailFact(key: String, value: String): Pair<String, String> {
    val label = when (key) {
        "er_visit" -> "A&E / ER visit"
        else -> key.replace('_', ' ').replaceFirstChar { it.uppercase() }
    }
    val shown = when (key) {
        "intake_timing" -> intakeTimingLabel(value)
        "er_visit" -> if (value == "true") "Yes" else "No"
        "pattern" -> allergyPatternLabel(value) ?: value
        "severity" -> severityLabel(value) ?: value
        else -> value
    }
    return label to shown
}

@Composable
internal fun RecordRow(r: RecordOut, onClick: (() -> Unit)?, onUnderstand: (() -> Unit)? = null) {
    Column(
        Modifier
            .fillMaxWidth()
            .let { if (onClick != null) it.clickable(onClick = onClick) else it }
            .padding(vertical = 8.dp),
    ) {
        Text(r.title, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
        val meta = listOfNotNull(
            r.record_type.replace('_', ' ').replaceFirstChar { it.uppercase() },
            recordDateLine(r),
        ).joinToString(" · ")
        MutedText(meta)
        r.body?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
        // The reserved onset keys are shown by the typed label below, never as raw details.
        withoutOnsetKeys(r.details)?.let { d ->
            MutedText(
                d.entries
                    .filter { it.value.isNotBlank() }
                    .joinToString(" · ") { (k, v) -> recordDetailLine(k, v) },
            )
        }
        if (r.is_hereditary) {
            Text(
                "Hereditary" + (r.inheritance_pattern?.let { " · ${it.replace('_', ' ')}" } ?: "") +
                    " · " + onsetAgeLabel(r.onset_age_years, r.onset_age_precision),
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.primary,
            )
        }
        UnderstandRecordAction(onUnderstand)
        codedTermLabel(r.code_system, r.code, r.code_display)?.let { MutedText(it) }
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

/** A muted line for a record's official coded concept, e.g.
 *  "Coded as ICD-10 E11.9 — Type 2 diabetes mellitus without complications".
 *  Returns null when there's no code to show. */
fun codedTermLabel(system: String?, code: String?, display: String?): String? {
    val c = code?.takeIf { it.isNotBlank() } ?: return null
    val sys = when (system) {
        "icd10" -> "ICD-10"
        "snomed" -> "SNOMED CT"
        else -> system?.uppercase()
    }
    return buildString {
        append("Coded as ")
        sys?.takeIf { it.isNotBlank() }?.let { append("$it ") }
        append(c)
        display?.takeIf { it.isNotBlank() }?.let { append(" — $it") }
    }
}

// The canonical start (ui/Records.kt) — a year stays a year — then the end. Null when unknown.
private fun recordDateLine(r: RecordOut): String? {
    if (recordDateGroup(r) == RecordDateGroup.Unknown) return null
    val ended = r.ended_on?.takeIf { it.isNotEmpty() }
    return if (ended != null) "${recordDateLabel(r)} → ${fmtDate(ended)}" else recordDateLabel(r)
}

// --- measurements + chart --------------------------------------------------

// Series identity comes from the shared `seriesKeyOf` (MeasurementsScreen.kt) — a local copy
// here missed the promoted-metric fold, so a legacy `other:hrv` reading grouped separately
// from a first-class `hrv` one. One concept, one helper.

/** The person-page card's chart series: checked values in the account's display unit
 * (`measurementForAccount`), and the unit its axis and reference range read in — the range
 * resolves in that same unit, so a verdict never compares a converted value to a canonical band.
 * TWIN: iOS PersonSections `personCardSeries`; web MeasurementsCard `shown`/`activeUnit`. */
internal fun personCardSeries(originals: List<MeasurementOut>, metric: String, isOther: Boolean, me: com.dossiermd.data.Me?): Pair<List<MeasurementOut>, String?> {
    val points = originals.mapNotNull { measurementForAccount(it, me) }
    val unit = points.firstOrNull()?.unit ?: if (isOther) originals.firstOrNull()?.unit else accountDisplayUnit(metric, me) ?: metricDefinition(metric)?.canonical_unit
    return points to unit
}

/** The person page's glucose card: the server's complete summary of the window chosen on the card.
 *  TWIN: web GlucoseAnalyticsCard, iOS PersonSections. */
@Composable
internal fun PersonGlucoseAnalytics(repo: DossierMDRepository, familyId: String, memberId: String, unit: String, refresh: Int) {
    var range by remember { mutableStateOf(TimeRangeSel(preset = "14d")) }
    var retry by remember { mutableIntStateOf(0) }
    val scope = editableMeasurementWindow(range)?.let { glucoseScope(memberId, it) }
    val state = rememberSummaryState(repo, familyId, scope, refresh to retry)
    GlucoseAnalyticsCard(state, unit, window = range, onWindow = { range = it }, onRetry = { retry++ })
}

@Composable
internal fun MeasurementsBody(
    list: List<MeasurementOut>,
    overrides: List<com.dossiermd.data.MetricRangeOut>,
    editable: Boolean,
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    onChanged: () -> Unit,
    onDeleteReading: (MeasurementOut) -> Unit,
    // The signed-in account: the chart, range and axis read in its display unit.
    me: com.dossiermd.data.Me?,
    // The lines of a dense history ([PersonReadings.days]); null when [list] holds every reading.
    days: List<com.dossiermd.data.MeasurementDailyOut>? = null,
    // [mayBeMinor]: the range editor never opens on the built-in adult band.
    minor: Boolean,
    session: Session,
    onOpenDocument: (String) -> Unit = {},
    memberName: String = "",
) {
    val series = remember(list) { list.groupBy { measurementComputationKey(it) } }
    val keys = series.keys.toList()
    // Default to the series with the most-recent reading by instant, so the chart opens on what the person logged last.
    val latestKey = remember(list) { list.maxByOrNull { measuredMillis(it.measured_at) }?.let { measurementComputationKey(it) } }
    var selected by remember(keys) { mutableStateOf(latestKey ?: keys.firstOrNull()) }
    var editRangeOpen by remember { mutableStateOf(false) }

    Row(
        modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        keys.forEach { k ->
            val sample = series[k]!!.first()
            val unitTag = sample.unit?.takeIf { it.isNotBlank() }?.let { " ($it)" }.orEmpty()
            FilterChip(
                selected = selected == k,
                onClick = { selected = k },
                label = { Text(prettyMetric(sample.metric_type, sample.custom_metric) + if (sample.metric_type == "other") unitTag else "") },
            )
        }
    }

    val originals = selected?.let { series[it] }?.sortedBy { measuredMillis(it.measured_at) } ?: emptyList()
    val sample = originals.firstOrNull()
    val isOther = (selected ?: "").startsWith("other:")
    val activeMetric = sample?.metric_type ?: ""
    val activeCustom = sample?.custom_metric
    val (readingPoints, unit) = personCardSeries(originals, activeMetric, isOther, me)
    val cumulative = isCumulativeMetric(activeMetric, activeCustom)
    val lineDays = remember(originals, days) { lineDays(originals, days) }
    // The chart's window is held here only for a bucketed line, which is read again for it ([cardLine]).
    var range by remember { mutableStateOf(TimeRangeSel(preset = "14d")) }
    val lineWindow = if (lineDays.isNullOrEmpty()) null else editableMeasurementWindow(range)
    var lineRetry by remember { mutableIntStateOf(0) }
    val lineRead = lineWindow?.let { window ->
        key(familyId, memberId, selected, window.start, window.end) {
            load(days to lineRetry) { repo.cardLine(familyId, originals.last(), lineDays.orEmpty(), window, cumulative) }.value
        }
    }
    // Read-safe: a failure is shown in place of the chart below.
    val line = lineRead?.getOrNull()
    val hours = line?.hours
    val lineBuckets = if (line?.readings != null) null else hours ?: lineDays
    val buckets = remember(lineBuckets, unit) {
        lineBuckets?.sortedWith(compareBy({ it.day }, { it.hour }))?.mapNotNull { d -> if (isOther || unit == null) d else measurementDailyForDisplay(d, unit) }
    }
    val points = buckets?.mapNotNull { cardBucketPoint(it, cumulative) } ?: line?.readings?.let { personCardSeries(it, activeMetric, isOther, me).first } ?: readingPoints
    val override = findRangeOverride(overrides, activeMetric, activeCustom)
    // The chart band is the SERVER-RESOLVED policy of the visible span (label-only),
    // projected into the shown unit — never a local override/default resolution.
    val zone = displayZone()
    val policyScope = remember(originals, zone.id) { visibleSpanScope(originals, zone) }
    // Read again when [minor] changes: a corrected birth date changes what the server suggests.
    val policy = rememberSummaryState(repo, familyId, policyScope, refresh = minor)
    val resolved = effectiveRange((policy as? SummaryState.Ready)?.summary?.resolved_range, activeMetric, unit)
    val suggestedRange = (policy as? SummaryState.Ready)?.summary?.suggested_range
    val eff = drawableBand(resolved)
    val personal = resolved?.label == "Personal target"

    Row(
        Modifier.fillMaxWidth(),
        verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween,
    ) {
        MutedText(
            personRangeCaption(resolved, unit, personal) ?: if (policy is SummaryState.Ready) {
                "No reference range"
            } else {
                SUMMARY_UNAVAILABLE
            },
        )
        if (editable) {
            if (hasRangeSuggestion(suggestedRange)) ChooseRangeButton(seriesLabel(selected ?: activeMetric), onClick = { editRangeOpen = true })
            else TextButton(onClick = { editRangeOpen = true }) { Text("Edit range") }
        }
    }

    (if (lineDays == null) measurementExclusionNote(originals) else measurementExclusionNote(lineDays.sumOf { it.excluded_unconvertible }))
        ?.let { MutedText(it) }
    if (!lineDays.isNullOrEmpty()) TimeRangeChips(value = range, onChange = { range = it })
    if (lineDays?.isEmpty() == true) MutedText(LINE_UNAVAILABLE)
    else if (lineWindow != null && lineRead == null) MutedText("Loading chart…")
    else if (lineRead?.isFailure == true) ReadFactSection(lineRead.readFact(), "these readings", { lineRetry++ }) {}
    else if (hours?.isEmpty() == true) MutedText("No readings in this range.")
    else if (points.isEmpty() && originals.isNotEmpty()) MutedText("Measurement chart unavailable — retained readings need review.") else MeasurementChart(
        points = points,
        refLow = eff.low,
        refHigh = eff.high,
        target = eff.target,
        refLabel = if (personal) "your range" else if (resolved?.label == "Condition-based target") "target range" else "typical range",
        cumulative = cumulative,
        grain = if (buckets == null) Grain.RAW else if (hours != null) Grain.HOUR else Grain.DAY,
        range = range.takeIf { !lineDays.isNullOrEmpty() },
        bands = if (cumulative) emptyList() else cardBucketWindow().let { win -> buckets?.mapNotNull { bucketToBand(it, within = win) }.orEmpty() },
        // A unitless custom metric had no Y-axis title at all (binding convention).
        // Twin: iOS PersonSections' chart, web MeasurementsCard.
        yLabel = selected?.let { seriesAxisTitle(it.substringBefore("\u001f"), unit) },
        measurementDates = true,
        // The person's own diastolic band (else the built-in), as web MeasurementsCard passes it.
        ref2Low = eff.value2Low,
        ref2High = eff.value2High,
    )
    val recent = originals.asReversed().take(8)
    val documents = rememberReadingDocuments(repo, session, recent)
    recent.forEach { m ->
        RowItem(
            title = m.display(),
            // Date AND time in the account's zone and format — two same-day readings were
            // indistinguishable here too (the Measurements screen's `recentReadingLine`),
            // with the same unknown-provenance rule as the recent list and data table.
            subtitle = recentReadingLine(m) +
                (if(measurementForComputation(m) == null) " · Unit needs review — excluded from calculations" else ""),
            trailing = if (editable) ({ RowDeleteButton("Delete ${m.display()} of ${fmtInstant(measuredMillis(m.measured_at))}") { onDeleteReading(m) } }) else null,
            below = m.document_id?.let { id -> { ReadingDocumentLink(session, id, documents[id], onOpenDocument) } },
        )
    }

    if (editRangeOpen) {
        EditRangeDialog(
            repo = repo,
            familyId = familyId,
            memberId = memberId,
            memberName = memberName,
            metric = activeMetric,
            customMetric = activeCustom,
            unit = unit,
            override = override,
            suggested = suggestedRange,
            summaryDelivered = policy is SummaryState.Ready,
            minor = minor,
            onDismiss = { editRangeOpen = false },
            onSaved = { editRangeOpen = false; onChanged() },
        )
    }
}

private const val CHART_DAY = 86_400_000L
private val CHART_PRESETS = listOf("7d" to 7L, "14d" to 14L, "30d" to 30L, "90d" to 90L, "1y" to 365L)

/**
 * The line/band break threshold `MeasurementChart` draws with: [breakGapMs] verbatim when the
 * caller passes one, else the adaptive `max(2h, 4× median gap)` heuristic (tuned for irregular
 * continuous readings — a watch taken off for months among minute-by-minute samples — where the
 * threshold has to scale with whatever cadence is actually present). Extracted out of the Canvas
 * draw scope so the rule is independently unit-testable (`bandRuns` in `Rollup.kt` — reused for
 * both the band ribbon and, via this threshold, the line itself — is the other pure half of the
 * same contract).
 */
internal fun chartGapThreshold(sortedMillis: List<Long>, breakGapMs: Long?): Long {
    if (breakGapMs != null) return breakGapMs
    val gapsList = sortedMillis.zipWithNext { a, b -> b - a }.sorted()
    val medianGap = if (gapsList.isEmpty()) 0L else gapsList[gapsList.size / 2]
    return maxOf(2L * 60 * 60 * 1000, medianGap * 4)
}

/** Parse a reading's `measured_at` (ISO instant / offset, or date-only) to epoch ms. */
fun measuredMillis(iso: String): Long = runCatching {
    java.time.Instant.parse(iso).toEpochMilli()
}.recoverCatching {
    java.time.OffsetDateTime.parse(iso).toInstant().toEpochMilli()
}.recoverCatching {
    java.time.LocalDate.parse(iso.substringBefore("T"))
        .atStartOfDay(java.time.ZoneOffset.UTC).toInstant().toEpochMilli()
}.getOrDefault(0L)

// UTC day bounds by default — the same convention as the naive "YYYY-MM-DDT00:00:00" fetch bounds the
// Measurements screen sends, so a chart domain and the fetch agree on where a day starts.
internal fun dateStartMillis(d: String, zone: java.time.ZoneId = java.time.ZoneOffset.UTC): Long = runCatching {
    java.time.LocalDate.parse(d).atStartOfDay(zone).toInstant().toEpochMilli()
}.getOrDefault(0L)

internal fun dateEndMillis(d: String, zone: java.time.ZoneId = java.time.ZoneOffset.UTC): Long = runCatching {
    java.time.LocalDate.parse(d).plusDays(1).atStartOfDay(zone)
        .toInstant().toEpochMilli() - 1
}.getOrDefault(0L)

private fun millisDate(t: Long): String =
    java.time.Instant.ofEpochMilli(t).atZone(java.time.ZoneOffset.UTC).toLocalDate().toString()

/** Dependency-free line chart over a single metric's readings (uses `value`, plus `value2` as a
 *  second series for a paired metric — blood pressure's diastolic), time-scaled.
 *  Shares the time controls with the web MeasurementChart (web/src/components/MeasurementChart.tsx):
 *  preset windows (7D/14D/30D/90D/1Y/All) + a custom from/to range. A one-pointer horizontal
 *  drag scrubs the nearest visible point; a two-pointer pinch zooms the window and exposes
 *  "Reset zoom". `showControls=false` hides the preset/range row where a parent owns it. */
/** The narrowest window a pinch may produce. Five minutes — below that a series of readings
 *  taken minutes apart collapses onto one pixel and the chart stops saying anything. */
internal const val MIN_CHART_SPAN_MS = 5L * 60L * 1000L

/**
 * The window a pinch produces, clamped to the data it has.
 *
 * `android/CLAUDE.md` (UI conventions) gives pinch the job of changing the window. Pure and file scope so the
 * clamping is assertable without a gesture: the interesting cases are all edges — zooming past
 * the ends of the data, and zooming in far enough to invert the span.
 *
 * [focus] is where the fingers are, 0..1 across the plot, so a pinch keeps the moment under the
 * fingers put rather than always working from the centre.
 */
internal fun pinchWindow(
    winMin: Long,
    winMax: Long,
    zoomFactor: Float,
    focus: Float,
    dataMin: Long,
    dataMax: Long,
): Pair<Long, Long> {
    val span = (winMax - winMin).coerceAtLeast(1L)
    // Fingers apart (zoom > 1) means "show me less time, closer up".
    val wanted = (span / zoomFactor.coerceIn(0.05f, 20f)).toLong()
    val dataSpan = (dataMax - dataMin).coerceAtLeast(MIN_CHART_SPAN_MS)
    val next = wanted.coerceIn(MIN_CHART_SPAN_MS, dataSpan)
    val anchorAt = winMin + (span * focus.coerceIn(0f, 1f)).toLong()
    var lo = anchorAt - (next * focus.coerceIn(0f, 1f)).toLong()
    var hi = lo + next
    // Slide, never squash, when the new window runs off an end: a pinch that shrank the span
    // because it hit a boundary would zoom by a different amount than the fingers asked for.
    if (lo < dataMin) { lo = dataMin; hi = lo + next }
    if (hi > dataMax) { hi = dataMax; lo = (hi - next).coerceAtLeast(dataMin) }
    return lo to hi
}

/** Whole days as bars judged against a target: [onTarget] days take [color], the rest a muted tone of
 *  it. Twin: web MeasurementChart `dayBars`, iOS `DayBars`. */
class DayBars(val color: Color, val onTarget: (Double) -> Boolean)

/** How much of its colour a bar keeps on a day that missed its target. */
internal const val MISSED_DAY_ALPHA = 0.45f

/** At most this many day bars are read out one by one. */
private const val SPOKEN_DAY_BARS = 31

@Composable
fun MeasurementChart(
    points: List<MeasurementOut>,
    showControls: Boolean = true,
    // Controlled window: when set, a parent owns the shared TimeRangeChips selector and the
    // chart's window follows this (incl. a custom start/end). Overrides the internal preset;
    // pinch zoom still overrides locally. Twin of the web MeasurementChart `range` prop.
    range: TimeRangeSel? = null,
    refLow: Double? = null,
    refHigh: Double? = null,
    target: Double? = null,
    refLabel: String = "typical range",
    // Each reading's OWN range, keyed by the point's `id`: a lab trend whose
    // results carry different ranges draws a thin whisker low→high at each result (only the cap for
    // a one-sided range) instead of one band across them all. The bounds join the Y scale like the
    // band, every reading is marked, and the TalkBack description says so. A caller passes either
    // this or a band. Empty (the default) is unchanged output for every other caller.
    // TWIN: web MeasurementChart `pointRanges`, iOS `pointRanges`.
    pointRanges: Map<String, LabPointRange> = emptyMap(),
    annotationsAt: List<Long> = emptyList(),
    // The END of the window the caller fetched (epoch ms). Outside a zoom the chart's right edge
    // reaches the latest note in [annotationsAt] at or before it, so a note dated after the newest
    // reading is drawn. Null (every other caller) leaves the window unchanged.
    // Twin: web MeasurementChart `annotationsUntil`, iOS `annotationsUntil`.
    annotationsUntil: Long? = null,
    activityRanges: List<Pair<Long, Long>> = emptyList(),
    cumulative: Boolean = false,
    trendLine: Boolean = false,
    xLabel: String = "Date",
    yLabel: String? = null,
    plotHeight: androidx.compose.ui.unit.Dp = 168.dp,
    showSummary: Boolean = true,
    // The caption's newer-half vs older-half direction. Measurement callers leave it off —
    // a plotted (possibly decimated) payload is not a window statistic; the scoped summary panel
    // owns measurement interpretation. Complete-domain non-measurement callers opt in.
    // Twin: web MeasurementChart `spokenTrend`, iOS MeasurementChart `trendCaption`.
    trendCaption: Boolean = false,
    // The resolution `points` were fetched at (ui/Rollup.kt). DAY/HOUR means each point is a
    // bucket MEAN, and `bands` carries that bucket's exact min–max; the chart shades the band and
    // says so in its caption AND its TalkBack description, so a bucketed line is never passed off
    // as readings. Twin: web MeasurementChart / iOS MeasurementChart.
    grain: Grain = Grain.RAW,
    bands: List<ChartBand> = emptyList(),
    // Hard-fix the value axis to a known scale instead of fitting it to the data. For a
    // BOUNDED instrument this is the honest axis: a PHQ-9 runs 0–27, so an axis fitted to
    // the data makes a maximum score look like it has headroom.
    // TWIN: web MeasurementChart `yDomain`, iOS `yDomain`.
    yDomain: Pair<Double, Double>? = null,
    // Interpretive regions shaded across the plot (an instrument's score bands). Which band
    // a score sits in is the only thing that gives it meaning.
    // TWIN: web MeasurementChart `scoreBands`.
    scoreBands: List<ScoreBand> = emptyList(),
    // Point-in-time events rather than a continuous signal: a marker per reading and a thin
    // connector, with no area fill. TWIN: web MeasurementChart `discrete`.
    discrete: Boolean = false,
    // Medication / supplement timelines drawn as a lane strip BELOW the plot: an active-period
    // bar, start/stop/dose-change marks, and per-day adherence cells. Empty (the default) is
    // byte-identical to today's output, so every existing call site is unaffected.
    // Twin: web MeasurementChart `regimenLanes`, iOS `regimenLanes`.
    regimenLanes: List<RegimenLane> = emptyList(),
    // Presentation only: Nutrition uses a line through the same daily totals.
    cumulativeBars: Boolean = true,
    // Override the line/band break rule with a FIXED threshold instead of the adaptive
    // `max(2h, 4× median gap)` heuristic below. That heuristic is tuned for irregular continuous
    // readings (a watch taken off for months among minute-by-minute samples) — for a fixed daily
    // cadence, a handful of missing calendar days among mostly-adjacent ones keeps the observed
    // median gap (and so the threshold) scaled to the gaps present, so a single missing day is
    // bridged as a straight line rather than shown as a break. Null (the default) keeps every
    // other caller byte-identical. Twin: none yet — this is a render-only knob, not a data shape.
    breakGapMs: Long? = null,
    // Opt-in sparse domain: the window the caller FETCHED (never the selected range — see
    // [ChartDomain]). Below SPARSE_READINGS points the chart spans it instead of shrinking to the
    // data, and a single reading draws as a dot at its date rather than "Add another reading to
    // see a trend." Null (every other caller) is byte-identical to before. Twin: web
    // MeasurementChart's domain prop, iOS `domain`.
    domain: ChartDomain? = null,
    // The band for a paired metric's SECOND series (BP diastolic). Null = the built-in
    // metricNormalRange2 (mobile has no suppress sentinel, as with refLow/refHigh) — see
    // [chartBand2]. Twin: web MeasurementChart ref2Low/ref2High, iOS `ref2Low`/`ref2High`.
    ref2Low: Double? = null,
    ref2High: Double? = null,
    // The TRUE reading count of the fetched window (the server summary's n) for a raw chart whose
    // payload may be a max_points-decimated sample — see [sampledReadingCount]. Null
    // (every caller but the Measurements screen) keeps the payload count.
    // Twin: web MeasurementChart `readingCount`, iOS `readingCount`.
    readingCount: Int? = null,
    measurementWindow: MeasurementWindow? = null,
    measurementDates: Boolean = false,
    // TWIN: web MeasurementChart / iOS UI/MeasurementChart.swift. Axis ticks stay on ChartAxis.
    formatValue: ((Double) -> String)? = null,
    // Every point is a whole day (a lab result's collection date), placed at [civilNoonIso]: labels
    // name the day with no clock time, and a custom range is the account's days. TWIN: web, iOS.
    dateOnly: Boolean = false,
    // A cumulative series drawn as one bar per day against [target] (see [DayBars]). Pass a custom
    // [range] to span every day of the window, logged or not; a window of about a week names each day.
    // Null (every other caller) is unchanged output. TWIN: web, iOS.
    dayBars: DayBars? = null,
) {
    var sel by remember { mutableStateOf(TimeRangeSel(preset = if (showControls) "14d" else "all")) }
    val hardWindow = measurementWindow ?: if (measurementDates) editableMeasurementWindow(range ?: sel) else null
    if (measurementDates && hardWindow == null) {
        if (showControls && range == null) TimeRangeChips(value = sel, onChange = { sel = it })
        MutedText("Choose valid measurement dates.")
        return
    }
    val memberPoints = remember(points, hardWindow) {
        if (hardWindow == null) points else points.filter { m -> measurementInstant(m.measured_at)?.let(hardWindow::contains) == true }
    }
    val formatContext = DateFormatPrefs.context
    // Cumulative metrics (steps, calories…) collapse to one synthetic reading per account
    // day (the day's sum), so the chart shows daily totals as bars, not raw readings.
    val prepared = remember(memberPoints, cumulative, hardWindow?.tz, formatContext) {
        if (!cumulative) {
            memberPoints
        } else {
            dayTotals(memberPoints, hardWindow?.tz?.let(java.time.ZoneId::of) ?: displayZone(formatContext))
        }
    }
    val sorted = remember(prepared) { prepared.sortedBy { measuredMillis(it.measured_at) } }
    // The chart's own window selection when it owns the selector (uncontrolled). Default to
    // 14D when it shows its own controls; show all when a parent owns the window.
    // The effective selection: a controlled `range` from the parent overrides the internal one.
    val effSel = range ?: sel
    var zoom by remember { mutableStateOf<Pair<Long, Long>?>(null) }
    var canvasW by remember { mutableStateOf(1) }
    // Tap/scrub-to-inspect: the index of the last nearest visible point (date+time tooltip).
    var selected by remember { mutableStateOf<Int?>(null) }
    // "Focus on usual readings": fit the Y axis to the usual readings. Opt-in, never
    // persisted, and reset when the series changes — data is never off the axis by
    // default. Twin: web MeasurementChart `fit`, iOS `fitTypical`.
    val seriesKey = points.firstOrNull()?.let { "${it.metric_type}:${it.custom_metric ?: ""}" }
    var fitTypical by remember(seriesKey) { mutableStateOf(false) }

    // Changing the parent-owned window clears any local zoom (so the new window is shown).
    LaunchedEffect(range?.preset, range?.start, range?.end) { if (range != null) zoom = null }

    val now = System.currentTimeMillis()
    val dataMin = sorted.firstOrNull()?.let { measuredMillis(it.measured_at) } ?: (now - 7 * CHART_DAY)
    val dataMax = sorted.lastOrNull()?.let { measuredMillis(it.measured_at) } ?: now
    // Sparse: the caller passed its fetched window and there are too few points to fit to.
    val sparse = appliesSparseDomain(sorted.size, domain)
    fun windowAt(zoomed: Pair<Long, Long>?) = chartWindow(
        dataMin, dataMax, sorted.size, effSel, zoomed, domain, latestNoteWithin(annotationsAt, annotationsUntil), hardWindow,
        displayZone(formatContext),
    )
    val window = windowAt(zoom)
    val winMin = window.min
    val winMax = window.max
    // Day bars zoom within their whole window, empty days at its ends included.
    val (zoomMin, zoomMax) = if (dayBars == null) dataMin to dataMax else windowAt(null).let { it.min to it.max }
    val span = (winMax - winMin).takeIf { it > 0 } ?: 1L
    val pts = sorted.filter { val t = measuredMillis(it.measured_at); t in winMin..winMax }

    // The chart's own selector (the shared TimeRangeChips) when it owns the window; hidden when
    // a parent owns it (showControls=false or a `range` prop). Pinch zoom + Reset stay.
    if (showControls && range == null) {
        TimeRangeChips(value = sel, onChange = { sel = it; zoom = null })
    }
    if (zoom != null) {
        TextButton(onClick = { zoom = null }) { Text("Reset zoom") }
    }

    // A sparse chart draws even a single reading — as a dot at its date inside the fetched window.
    if (pts.isEmpty() || (pts.size < 2 && !cumulative && !sparse)) {
        MutedText(if (pts.isEmpty()) "No readings in this range." else "Add another reading to see a trend.")
        return
    }

    // The shaded "normal" band: only an explicit range from the caller (a server-resolved
    // measurement band, or e.g. a lab analyte's reference range) — no local default.
    // Cumulative metrics (daily totals) have no meaningful "normal" band. Mirrors web MeasurementChart.
    val band: Pair<Double, Double>? = when {
        cumulative -> null
        refLow != null && refHigh != null -> refLow to refHigh
        else -> null
    }
    // Blood pressure is TWO series: the diastolic line, its markers and its own band
    // are drawn, and its values are on the scale. Twin: web MeasurementChart `paired`/`band2`.
    val paired = !cumulative && pts.any { it.value2 != null }
    val band2 = chartBand2(pts.firstOrNull()?.metric_type, pts.firstOrNull()?.unit, ref2Low, ref2High, band, cumulative)
    // The bucket bands inside the window — their exact extremes are part of the value scale, so
    // the shaded range is never clipped by the mean line's own min/max.
    val winBands = bands.filter { it.t in winMin..winMax }.sortedBy { it.t }
    val bucketExtremes = winBands.flatMap { listOf(it.min, it.max) }
    // Each VISIBLE reading's own range (the whiskers below); none on a cumulative chart.
    val ranged = chartPointRanges(pts, pointRanges, cumulative)
    // A reading drawn with its own range is marked, so the whisker is read against its dot — decided
    // over every reading handed in, like web's `anyPointRange`.
    val markAll = markEveryReading(discrete, sparse, ranged = chartPointRanges(sorted, pointRanges, cumulative).isNotEmpty())
    // The bands, each reading's own range, the target and a bar chart's zero baseline are on the
    // SCALE, never in the stated range.
    val guides = chartGuides(band, band2, ranged, target, zeroBaseline = cumulative && cumulativeBars)
    val extra = guides + bucketExtremes
    // A caller-supplied domain is the instrument's own scale and wins over the data fit; the
    // caption and text alternative state the DATA (dataLo–dataHi) whatever the scale.
    val extents = chartExtents(
        pts.map { it.value }, if (paired) pts.map { it.value2 } else emptyList(), bucketExtremes, guides, yDomain,
    )
    val scaleLo = extents.scaleLo
    val scaleHi = extents.scaleHi
    val dataLo = extents.dataLo
    val dataHi = extents.dataHi
    // "Focus on usual readings", offered only when an extreme reading squashes the axis
    // — and only on a raw, non-cumulative chart on no fixed scale: a bucket's min–max band exists
    // to show excursions, a bar from zero clamped would truncate a total, and a yDomain is the
    // instrument's own honest axis. Twin: web MeasurementChart / iOS MeasurementChart.
    val fit = if (grain == Grain.RAW && !cumulative && yDomain == null) {
        usualReadingsFit(pts.map { it.value }, if (paired) pts.map { it.value2 } else emptyList(), extra)
    } else {
        null
    }
    val fitted = fit?.takeIf { fitTypical }
    // The PLOT scale. A sparse chart takes web's degenerate handling: a flat series gets
    // ±1 so a lone point sits mid-plot instead of on the floor under a single tick, then 10 %
    // padding. A focused chart takes the scale fitted to its usual readings. Every other chart
    // keeps its tight data fit, and the caption's range still states the DATA (dataLo–dataHi) —
    // fitted or not. Twin: iOS MeasurementChart's `scale`.
    val (min, max) = if (fitted != null) {
        fitted.lo to fitted.hi
    } else if (!sparse || yDomain != null) {
        scaleLo to scaleHi
    } else {
        val lo = if (scaleLo == scaleHi) scaleLo - 1.0 else scaleLo
        val hi = if (scaleLo == scaleHi) scaleHi + 1.0 else scaleHi
        val pad = (hi - lo) * 0.1
        // A count metric can't be negative — its padded axis floor stops at zero.
        (if (cumulative && scaleLo >= 0.0) maxOf(0.0, lo - pad) else lo - pad) to hi + pad
    }
    val range = (max - min).takeIf { it > 0.0 } ?: 1.0
    val lineColor = MaterialTheme.colorScheme.primary
    // The reference band behind the line, and the target line itself — sage, from tokens.
    val normalColor = referenceBandFill()
    val targetColor = toneColor(Tone.SAGE)
    // Adherence pips and the moving-average overlay. Resolved here because a Canvas draw scope is
    // not composable, so a token cannot be read from inside one.
    val goalMet = goalMetFill()
    val goalMissed = goalMissedFill()
    val trendColor = toneColor(Tone.OCHRE)
    // A reading's own range: the band's sage tone, strong enough to read as a thin line.
    val whiskerColor = targetColor.copy(alpha = 0.6f)
    // Severity band fills, resolved outside the Canvas for the same reason.
    val severityFill = rememberSeverityBandFill()
    // Axis gutters: a left strip for value (Y) labels, a bottom strip for date (X) labels.
    val axisColor = MaterialTheme.colorScheme.onSurfaceVariant
    val gridColor = axisColor.copy(alpha = 0.15f)
    // Hoisted out of the Canvas: activityBandFill() is @Composable and a DrawScope is not.
    val activityColor = activityBandFill()
    val density = androidx.compose.ui.platform.LocalDensity.current
    // Round-number ticks, and a gutter sized from the labels they produce — a fixed gutter is
    // what let a five-digit label run back under the rotated Y-axis title.
    val axisTicks = niceTicks(min, max, 5, looksIntegral(pts.map { it.value }) && (max - min) >= 4.0)
    val axisTickDecimals = tickDecimals(axisTicks)
    val axisTickLabels = axisTicks.map { formatTick(it, axisTickDecimals) }
    // Extra left/bottom gutters leave room for the rotated Y-axis title + the X-axis title.
    val axisFontScale = density.fontScale.coerceAtLeast(1f)
    val leftPadPx = with(density) { (axisLeftPadDp(axisTickLabels, hasTitle = true, minDp = 46).dp * axisFontScale).toPx() }
    // The regimen strip lives in extra bottom gutter: the canvas grows by exactly the same
    // amount, so the PLOT keeps its height and every existing chart is pixel-identical.
    val laneH = 22.dp
    val laneGap = 6.dp
    val laneTotal = if (regimenLanes.isEmpty()) 0.dp else laneGap + laneH * regimenLanes.size
    val laneTotalPx = with(density) { laneTotal.toPx() }
    val laneHPx = with(density) { laneH.toPx() }
    val laneGapPx = with(density) { laneGap.toPx() }
    val bottomPadPx = with(density) { (30.dp * axisFontScale).toPx() } + laneTotalPx
    val topPadPx = with(density) { 4.dp.toPx() }
    val labelPx = with(density) { 10.sp.toPx() }
    // The true count when the raw payload handed in is a decimated sample; null otherwise.
    val sampled = sampledReadingCount(memberPoints.size, readingCount, grain, cumulative)
    // A decimated payload's off-axis count is of plotted points, not readings (web parity).
    val offAxisNoun = if (sampled != null) "point" else "reading"
    // TalkBack summary — the Canvas itself is invisible to screen readers without this.
    // A bucketed chart names its grain here too: "82 daily buckets" is not "82 readings". A raw
    // chart counts what it SHOWS — except a cumulative one, whose day bars aren't
    // readings, which keeps counting the readings handed in. A focused chart says what it leaves
    // off the axis, while the range it states stays the true one.
    // A reading prints through the caller's formatter, else the canonical reading formatter
    // (`fmtReadingValue`, web `formatReading`).
    fun reading(p: MeasurementOut): String {
        val format = formatValue ?: ::fmtReadingValue
        val v2 = p.value2
        return if (paired && v2 != null) "${format(p.value)}/${format(v2)}" else format(p.value)
    }
    fun pointWhen(p: MeasurementOut): String = measuredMillis(p.measured_at)
        .let { if (dateOnly || cumulative) fmtDay(it, formatContext) else fmtInstant(it, formatContext) }
    val chartDesc = (if (dayBars != null && yLabel != null) "$yLabel. " else "") + withPointRangesSpoken(if (memberPoints.isEmpty()) {
        "Chart with no readings"
    } else {
        chartDescription(
            grain,
            cumulative,
            if (grain == Grain.RAW && cumulative) memberPoints.size else pts.size,
            sampled,
            paired,
            dataLo,
            dataHi,
            memberPoints.maxByOrNull { measuredMillis(it.measured_at) }?.let { p ->
                if (formatValue == null) p.display() else reading(p) + (p.unit?.let { " $it" } ?: "")
            },
            formatValue,
        )
    } + (if (regimenLanes.isEmpty()) "" else ", with ${laneAriaLabel(regimenLanes)}") +
        (fitted?.let { ". ${offAxisCaption(it.above, it.below, offAxisNoun)}" } ?: "") +
        ". Date axis ${axisDate(window.labelMin, formatContext)} – ${axisDate(window.labelMax, formatContext)}.",
        // The whiskers are drawn on the Canvas, so the sentence is what tells TalkBack.
        ranged,
    ) + if (dayBars != null && pts.size <= SPOKEN_DAY_BARS) {
        pts.joinToString(", ", " ", ".") { p ->
            "${pointWhen(p)}: ${reading(p)}${p.unit?.let { " $it" } ?: ""}" +
                if (target != null && dayBars.onTarget(p.value)) ", on target" else ""
        }
    } else {
        ""
    }
    // Offered only when the fitted axis would actually leave a reading off it; the chip's selected
    // state is what TalkBack announces. Twin: web `<button aria-pressed>`, iOS `.toggleStyle(.button)`.
    if (fit != null) {
        FilterChip(
            selected = fitTypical,
            onClick = { fitTypical = !fitTypical },
            label = { Text("Focus on usual readings") },
        )
    }
    Canvas(
        modifier = Modifier
            .fillMaxWidth()
            .height(plotHeight + laneTotal)
            .padding(vertical = 8.dp)
            .semantics { contentDescription = chartDesc }
            .onSizeChanged { canvasW = it.width.coerceAtLeast(1) }
            // Pinch changes the window. It claims ONLY multi-touch and
            // consumes nothing on a single pointer, so the one-finger scrub below still sees it.
            .pointerInput(winMin, winMax, zoomMin, zoomMax) {
                awaitEachGesture {
                    awaitFirstDown(requireUnconsumed = false)
                    do {
                        val event = awaitPointerEvent()
                        if (event.changes.size >= 2) {
                            val factor = event.calculateZoom()
                            if (factor != 1f && factor > 0f) {
                                val pw = (canvasW - leftPadPx).coerceAtLeast(1f)
                                val cx = event.calculateCentroid(useCurrent = true).x
                                val focus = ((cx - leftPadPx) / pw).coerceIn(0f, 1f)
                                zoom = pinchWindow(winMin, winMax, factor, focus, zoomMin, zoomMax)
                                event.changes.forEach { it.consume() }
                            }
                        }
                    } while (event.changes.any { it.pressed })
                }
            }
            .pointerInput(winMin, winMax, pts) {
                // A tap is a scrub with no move, so both paths use the same time→nearest-point
                // mapping. Selection changes on down and every move, then remains after release.
                awaitEachGesture {
                    val down = awaitFirstDown(requireUnconsumed = false)
                    val inPlot = laneTotalPx <= 0f || down.position.y <= size.height - laneTotalPx
                    var horizontal = 0f
                    var vertical = 0f
                    var claimed = false
                    var yielded = false
                    var multiTouch = false

                    fun selectAt(x: Float) {
                        val pw = (canvasW - leftPadPx).coerceAtLeast(1f)
                        val tx = winMin + (((x - leftPadPx).coerceIn(0f, pw) / pw) * span).toLong()
                        selected = pts.indices.minByOrNull {
                            kotlin.math.abs(measuredMillis(pts[it].measured_at) - tx)
                        }
                    }

                    if (inPlot) selectAt(down.position.x)
                    do {
                        val event = awaitPointerEvent()
                        if (event.changes.count { it.pressed } > 1) multiTouch = true
                        val change = event.changes.firstOrNull { it.id == down.id }
                        if (!multiTouch && !yielded && change != null) {
                            val dx = change.position.x - change.previousPosition.x
                            val dy = change.position.y - change.previousPosition.y
                            horizontal += dx
                            vertical += dy
                            if (inPlot && change.pressed) selectAt(change.position.x)

                            val slop = viewConfiguration.touchSlop
                            if (!claimed && kotlin.math.abs(vertical) > slop &&
                                kotlin.math.abs(vertical) > kotlin.math.abs(horizontal)) {
                                // Let the surrounding vertical screen take a scroll.
                                yielded = true
                            } else if (!claimed && kotlin.math.abs(horizontal) > slop &&
                                kotlin.math.abs(horizontal) > kotlin.math.abs(vertical)) {
                                claimed = true
                            }
                            if (claimed && (dx != 0f || dy != 0f)) change.consume()
                        }
                    } while (event.changes.any { it.pressed })
                }
            },
    ) {
        val w = size.width
        val h = size.height
        val plotW = (w - leftPadPx).coerceAtLeast(1f)
        val plotH = (h - bottomPadPx - topPadPx).coerceAtLeast(1f)
        fun px(t: Long) = leftPadPx + ((t - winMin).toFloat() / span) * plotW
        fun py(v: Double) = topPadPx + (plotH - ((v - min) / range).toFloat() * plotH)
        val plotBottom = topPadPx + plotH
        // --- axes: Y value ticks (left gutter) + X date ticks (bottom gutter) ---
        val labelPaint = android.graphics.Paint().apply {
            color = axisColor.toArgb()
            textSize = labelPx
            isAntiAlias = true
        }
        val nc = drawContext.canvas.nativeCanvas
        // Ticks on round numbers rather than max / midpoint / min — the old three gave a step
        // chart an axis reading "14304.4 steps", a fraction of a discrete thing
        // TWIN: web lib/chartAxis.ts.
        axisTicks.forEachIndexed { i, v ->
            val y = py(v)
            drawLine(gridColor, androidx.compose.ui.geometry.Offset(leftPadPx, y), androidx.compose.ui.geometry.Offset(w, y), strokeWidth = 1f)
            val s = axisTickLabels[i]
            nc.drawText(s, (leftPadPx - 4f - labelPaint.measureText(s)).coerceAtLeast(0f), y + labelPx / 3f, labelPaint)
        }
        // About a week of day bars names every day, as long as the names fit side by side.
        val dayNames = if (dayBars == null) emptyList() else weekOfDayNames(winMin, winMax, displayZone(formatContext))
        val namesFit = dayNames.isNotEmpty() &&
            dayNames.maxOf { labelPaint.measureText(it.second) } + labelPx / 2 <= plotW / dayNames.size
        if (namesFit) dayNames.forEach { (noon, name) ->
            nc.drawText(name, px(noon) - labelPaint.measureText(name) / 2, plotBottom + labelPx + 2f, labelPaint)
        } else listOf(window.labelMin, (window.labelMin + window.labelMax) / 2, window.labelMax).forEachIndexed { i, tms ->
            val s = axisDate(tms, formatContext)
            val tw = labelPaint.measureText(s)
            val tx = when (i) {
                0 -> px(tms)
                2 -> px(tms) - tw
                else -> px(tms) - tw / 2
            }.coerceIn(leftPadPx, (w - tw).coerceAtLeast(leftPadPx))
            nc.drawText(s, tx, plotBottom + labelPx + 2f, labelPaint)
        }
        // --- axis titles (bold-ish): X centred under the date ticks, Y rotated at far left ---
        val titlePaint = android.graphics.Paint().apply {
            color = axisColor.toArgb()
            textSize = labelPx
            isAntiAlias = true
            isFakeBoldText = true
        }
        val xt = xLabel
        // Sits above the regimen strip, not at the very bottom of the taller canvas.
        nc.drawText(
            xt,
            leftPadPx + (plotW - titlePaint.measureText(xt)) / 2f,
            h - laneTotalPx - 2f,
            titlePaint,
        )
        val yt = yLabel ?: pts.firstOrNull()?.unit ?: ""
        if (yt.isNotBlank()) {
            nc.save()
            val cy = topPadPx + plotH / 2f
            nc.rotate(-90f, labelPx, cy)
            nc.drawText(yt, labelPx - titlePaint.measureText(yt) / 2f, cy, titlePaint)
            nc.restore()
        }
        // activity spans (e.g. workouts) shaded behind the line — HR active vs sedentary
        activityRanges.forEach { (s, e) ->
            if (e < winMin || s > winMax) return@forEach
            val x0 = px(maxOf(s, winMin))
            val x1 = px(minOf(e, winMax))
            if (x1 > x0) {
                drawRect(
                    color = activityColor,
                    topLeft = androidx.compose.ui.geometry.Offset(x0, topPadPx),
                    size = androidx.compose.ui.geometry.Size(x1 - x0, plotH),
                )
            }
        }
        // Interpretive score bands (behind everything) — an instrument's severity regions.
        scoreBands.forEach { sb ->
            val top = py(minOf(sb.max, max))
            val bottom = py(maxOf(sb.min, min))
            val h = (bottom - top).coerceAtLeast(0f)
            if (h > 0f) {
                drawRect(
                    color = severityFill(sb.severity),
                    topLeft = androidx.compose.ui.geometry.Offset(leftPadPx, top),
                    size = androidx.compose.ui.geometry.Size(plotW, h),
                )
            }
        }
        // shaded normal band (behind the line) — and a paired chart's second one, so every normal
        // diastolic isn't drawn below the "typical range". Twin: web `band2`.
        (listOf(band) + if (paired) listOf(band2) else emptyList()).filterNotNull().forEach { (lo, hi) ->
            val top = py(hi)
            drawRect(
                color = normalColor,
                topLeft = androidx.compose.ui.geometry.Offset(leftPadPx, top),
                size = androidx.compose.ui.geometry.Size(plotW, (py(lo) - top).coerceAtLeast(0f)),
            )
        }
        // Break the line — and the bucket ribbon below — across long gaps (e.g. a watch taken off
        // overnight, or months with no readings) so we don't draw a misleading jump between
        // clusters. Threshold = max(2h, 4× the typical gap), or [breakGapMs] verbatim when set.
        val ts = pts.map { measuredMillis(it.measured_at) }
        // TWIN: web MeasurementChart.tsx / iOS MeasurementChart.swift.
        val bucketGap = when (grain) { Grain.DAY -> 129_600_000L; Grain.HOUR -> 5_400_000L; else -> null }
        val gapThreshold = chartGapThreshold(ts, breakGapMs ?: bucketGap)
        // Marks are sized in dp: raw pixels are a third of the size on a phone's dense screen.
        val lineW = (if (discrete) 2.dp else 3.dp).toPx()
        val markR = 5.dp.toPx()
        val selectedR = 7.dp.toPx()
        val edgeW = 5.dp.toPx()
        val edgeH = 9.dp.toPx()
        // Bucketed series: shade each bucket's EXACT min–max behind the mean line, so a wide
        // window shows every excursion the mean smooths away. One ribbon PER CONTIGUOUS RUN
        // (bandRuns, same gap threshold as the line): a ribbon drawn straight across a gap would
        // shade a range over a period with NO readings. Twin: web MeasurementChart `bandPaths`.
        val bandColor = lineColor.copy(alpha = 0.22f)
        bandRuns(winBands, gapThreshold).forEach { runBands ->
            if (runBands.size == 1) {
                // A lone bucket (both neighbours beyond the gap) still shows its spread — as a
                // hairline, so an isolated day with a wide range isn't reduced to its mean.
                val b = runBands.first()
                val top = py(b.max)
                drawRect(
                    color = bandColor,
                    topLeft = androidx.compose.ui.geometry.Offset(px(b.t) - 1f, top),
                    size = androidx.compose.ui.geometry.Size(2f, (py(b.min) - top).coerceAtLeast(1f)),
                )
            } else {
                val ribbon = Path()
                runBands.forEachIndexed { i, b ->
                    if (i == 0) ribbon.moveTo(px(b.t), py(b.max)) else ribbon.lineTo(px(b.t), py(b.max))
                }
                runBands.asReversed().forEach { b -> ribbon.lineTo(px(b.t), py(b.min)) }
                ribbon.close()
                drawPath(ribbon, color = bandColor)
            }
        }
        target?.takeIf { dayBars == null }?.let { t ->
            val y = py(t)
            drawLine(
                color = targetColor,
                start = androidx.compose.ui.geometry.Offset(leftPadPx, y),
                end = androidx.compose.ui.geometry.Offset(w, y),
                strokeWidth = 2f,
                pathEffect = androidx.compose.ui.graphics.PathEffect.dashPathEffect(floatArrayOf(8f, 6f)),
            )
        }
        // Timeline annotation markers, CLUSTERED by pixel proximity (within ~10px collapse to
        // one line) so hundreds of notes don't become an unreadable wall of dashes.
        var lastMarkerX = Float.NEGATIVE_INFINITY
        annotationsAt.filter { it in winMin..winMax }.sorted().forEach { t ->
            val x = px(t)
            if (x - lastMarkerX < 10f) return@forEach
            lastMarkerX = x
            // Easy to spot but out of the way (twin of web): a faint guide aligns to the data,
            // plus a small flag pinned to the x-axis instead of a dominant full-height line.
            drawLine(
                color = lineColor.copy(alpha = 0.15f),
                start = androidx.compose.ui.geometry.Offset(x, topPadPx),
                end = androidx.compose.ui.geometry.Offset(x, plotBottom),
                strokeWidth = 1f,
                pathEffect = androidx.compose.ui.graphics.PathEffect.dashPathEffect(floatArrayOf(3f, 5f)),
            )
            val flag = Path().apply {
                moveTo(x, plotBottom - 9f)
                lineTo(x - 5f, plotBottom)
                lineTo(x + 5f, plotBottom)
                close()
            }
            drawPath(flag, color = lineColor)
        }
        // --- regimen lane strip, in the extra bottom gutter -------------------------------
        // Twin of the web sibling <svg>. Per-day cells are suppressed past DOT_MAX_DAYS,
        // where a cell would be sub-pixel and would read as precision it does not have.
        if (regimenLanes.isNotEmpty()) {
            val laneDetail = laneDetailFor((winMax - winMin).toDouble() / CHART_DAY)
            val dayW = (px(winMin + CHART_DAY) - px(winMin) - 1f).coerceAtLeast(1f)
            val stripTop = plotBottom + bottomPadPx - laneTotalPx - topPadPx
            lanesInView(regimenLanes, winMin, winMax).forEachIndexed { i, lane ->
                val barY = stripTop + laneGapPx + i * laneHPx + 7f
                lane.spans.forEach { sp ->
                    val end = sp.end ?: winMax
                    if (end < winMin || sp.start > winMax) return@forEach
                    val x0 = px(maxOf(sp.start, winMin))
                    val x1 = px(minOf(end, winMax))
                    if (x1 <= x0) return@forEach
                    drawRect(
                        color = lineColor.copy(alpha = if (lane.approximate) 0.25f else 0.45f),
                        topLeft = androidx.compose.ui.geometry.Offset(x0, barY),
                        size = androidx.compose.ui.geometry.Size((x1 - x0).coerceAtLeast(1f), 8f),
                    )
                }
                if (laneDetail == LaneDetail.DOTS) {
                    lane.days?.forEach { d ->
                        if (d.day < winMin || d.day > winMax) return@forEach
                        if (d.level == LaneLevel.OFF) return@forEach
                        drawRect(
                            color = if (d.level == LaneLevel.FULL) goalMet else goalMissed,
                            topLeft = androidx.compose.ui.geometry.Offset(px(d.day) - dayW / 2, barY),
                            size = androidx.compose.ui.geometry.Size(dayW, 8f),
                        )
                    }
                }
                lane.marks.forEach { m ->
                    if (m.at < winMin || m.at > winMax) return@forEach
                    val mx = px(m.at)
                    val tri = Path().apply {
                        moveTo(mx, barY - 3f)
                        lineTo(mx - 3f, barY - 8f)
                        lineTo(mx + 3f, barY - 8f)
                        close()
                    }
                    drawPath(tri, color = lineColor.copy(alpha = 0.7f))
                }
            }
        }
        // A fitted axis leaves readings past its ends, and a Compose Canvas does not clip: a line to
        // 260 would paint over the controls above. So while fitted — and only then, leaving the
        // unfitted chart exactly as it was — the series is clipped to the plot's height (not its
        // width: that would half-cut the first and last markers). Twin: web clipPath, iOS clip.
        if (fitted != null) {
            drawContext.canvas.save()
            drawContext.transform.clipRect(0f, topPadPx, w, plotBottom)
        }
        // Each reading's own range: a stem low→high with a 6 dp cap at each
        // bound (a one-sided range draws only its cap), in the band's tone, behind the reading.
        // TalkBack hears PER_POINT_RANGES_SPOKEN in the description. Twin: web / iOS whiskers.
        val whiskerW = 1.5.dp.toPx()
        val capHalf = 3.dp.toPx()
        ranged.forEach { r ->
            val x = px(r.t)
            if (r.low != null && r.high != null) {
                drawLine(
                    whiskerColor,
                    androidx.compose.ui.geometry.Offset(x, py(r.high)),
                    androidx.compose.ui.geometry.Offset(x, py(r.low)),
                    strokeWidth = whiskerW,
                )
            }
            listOfNotNull(r.low, r.high).forEach { v ->
                val y = py(v)
                drawLine(
                    whiskerColor,
                    androidx.compose.ui.geometry.Offset(x - capHalf, y),
                    androidx.compose.ui.geometry.Offset(x + capHalf, y),
                    strokeWidth = whiskerW,
                )
            }
        }
        if (cumulative && cumulativeBars) {
            // Daily-total bars from the zero baseline.
            val base = py(0.0.coerceAtLeast(min))
            val spanDays = (winMax - winMin).toDouble() / CHART_DAY
            val bw = (plotW / spanDays.coerceAtLeast(1.0) * 0.7).toFloat().coerceIn(2f, if (dayBars == null) 40f else 28.dp.toPx())
            pts.forEach { p ->
                val cx = px(measuredMillis(p.measured_at))
                val top = py(p.value)
                // Endpoint bars must stay inside the plot, clear of axis labels and card edges.
                val barLeft = (cx - bw / 2).coerceAtLeast(leftPadPx)
                val barRight = (cx + bw / 2).coerceAtMost(w)
                val barAt = androidx.compose.ui.geometry.Offset(barLeft, minOf(top, base))
                val barSize = androidx.compose.ui.geometry.Size((barRight - barLeft).coerceAtLeast(0f), kotlin.math.abs(base - top).coerceAtLeast(1f))
                if (dayBars == null) {
                    drawRect(color = lineColor, topLeft = barAt, size = barSize)
                } else {
                    drawRoundRect(
                        color = if (dayBars.onTarget(p.value)) dayBars.color else dayBars.color.copy(alpha = MISSED_DAY_ALPHA),
                        topLeft = barAt,
                        size = barSize,
                        cornerRadius = androidx.compose.ui.geometry.CornerRadius(minOf(4.dp.toPx(), bw / 4)),
                    )
                }
            }
            // Over the bars, which would otherwise hide it, in a tone neither kind of bar has.
            if (dayBars != null && target != null) {
                drawLine(
                    color = trendColor,
                    start = androidx.compose.ui.geometry.Offset(leftPadPx, py(target)),
                    end = androidx.compose.ui.geometry.Offset(w, py(target)),
                    strokeWidth = 1.5.dp.toPx(),
                    pathEffect = androidx.compose.ui.graphics.PathEffect.dashPathEffect(floatArrayOf(6.dp.toPx(), 4.dp.toPx())),
                )
            }
        } else {
            val path = Path()
            var prevT: Long? = null
            pts.forEach { p ->
                val t = measuredMillis(p.measured_at)
                val x = px(t)
                val y = py(p.value)
                if (prevT == null || t - prevT!! > gapThreshold) path.moveTo(x, y) else path.lineTo(x, y)
                prevT = t
            }
            // The diastolic line, under the systolic one in the muted axis colour — over the readings
            // that carry a value2, broken across gaps between THOSE readings (web `line("value2")`).
            if (paired) {
                val path2 = Path()
                var prev2: Long? = null
                pts.forEach { p ->
                    val v2 = p.value2 ?: return@forEach
                    val t = measuredMillis(p.measured_at)
                    val x = px(t)
                    val y = py(v2)
                    if (prev2 == null || t - prev2!! > gapThreshold) path2.moveTo(x, y) else path2.lineTo(x, y)
                    prev2 = t
                }
                drawPath(path2, color = axisColor, style = Stroke(width = lineW))
            }
            // Soft area fill under the line (the editorial chart, matching web MeasurementChart)
            // — replaced by the bucket ribbon above when the series is bucketed.
            // Area fill is suppressed for a `discrete` series: an area between two
            // point-in-time events implies a continuum between them that does not exist.
            // Filled PER CONTIGUOUS RUN, split on the same [gapThreshold] the line above breaks
            // on (reusing `bandRuns` — it only needs each point's timestamp to split, so a
            // point maps to a degenerate ChartBand): a single first-to-last polygon drew a
            // ribbon straight across a gap the line itself already breaks (e.g. an unlogged
            // nutrition day, observation).
            if (!discrete && winBands.isEmpty() && pts.size >= 2) {
                val baseY = py(min)
                val ptBands = pts.map { ChartBand(measuredMillis(it.measured_at), it.value, it.value) }
                bandRuns(ptBands, gapThreshold).forEach { run ->
                    if (run.size < 2) return@forEach
                    val area = Path()
                    area.moveTo(px(run.first().t), baseY)
                    run.forEach { b -> area.lineTo(px(b.t), py(b.max)) }
                    area.lineTo(px(run.last().t), baseY)
                    area.close()
                    drawPath(area, color = lineColor.copy(alpha = 0.08f))
                }
            }
            // A discrete series gets a thin connector: it shows order, not a trajectory.
            drawPath(path, color = lineColor, style = Stroke(width = lineW))
            // Every reading is its own event, so every reading gets a marker — and on a sparse
            // chart the one to four markers ARE the data. Otherwise the latest gets one (the
            // editorial look; tap selection still highlights any point), and so does a reading
            // with a gap on both sides: no line reaches it, so without a marker it is not drawn
            // at all. A BP reading is two points, and the second needs its own.
            val marked = if (markAll) pts.indices.toList() else (isolatedPoints(ts, gapThreshold) + pts.lastIndex).distinct()
            marked.forEach { i ->
                drawCircle(lineColor, radius = markR, center = androidx.compose.ui.geometry.Offset(px(ts[i]), py(pts[i].value)))
            }
            if (paired) {
                val seconds = pts.mapNotNull { p -> p.value2?.let { measuredMillis(p.measured_at) to it } }
                val marked2 = if (markAll) seconds.indices.toList() else isolatedPoints(seconds.map { it.first }, gapThreshold)
                marked2.forEach { i ->
                    drawCircle(axisColor, radius = markR, center = androidx.compose.ui.geometry.Offset(px(seconds[i].first), py(seconds[i].second)))
                }
            }
            // Trailing 7-day moving average overlay (smooths day-to-day noise).
            if (trendLine && pts.size >= 3) {
                val vp = pts.map { measuredMillis(it.measured_at) to it.value }
                val window = 7L * 24 * 60 * 60 * 1000
                val trend = Path()
                vp.forEachIndexed { i, (t, _) ->
                    var sum = 0.0; var c = 0
                    var j = i
                    while (j >= 0 && vp[j].first >= t - window) { sum += vp[j].second; c++; j-- }
                    val x = px(t); val y = py(sum / c)
                    if (i == 0) trend.moveTo(x, y) else trend.lineTo(x, y)
                }
                drawPath(
                    trend,
                    color = trendColor,
                    style = Stroke(width = 3.dp.toPx(), pathEffect = androidx.compose.ui.graphics.PathEffect.dashPathEffect(floatArrayOf(12.dp.toPx(), 8.dp.toPx()))),
                )
            }
        }
        if (fitted != null) {
            drawContext.canvas.restore()
            // Every value left off the fitted axis gets a small triangle on the edge it went past —
            // above points up, below points down — so a focused chart never silently drops a
            // reading. Drawn outside the clip. Twin: web edge markers, iOS.
            fun edge(t: Long, v: Double?, color: Color) {
                if (v == null || v in min..max) return
                val x = px(t)
                val tri = Path().apply {
                    if (v > max) {
                        moveTo(x, topPadPx)
                        lineTo(x - edgeW, topPadPx + edgeH)
                        lineTo(x + edgeW, topPadPx + edgeH)
                    } else {
                        moveTo(x, plotBottom)
                        lineTo(x - edgeW, plotBottom - edgeH)
                        lineTo(x + edgeW, plotBottom - edgeH)
                    }
                    close()
                }
                drawPath(tri, color = color)
            }
            pts.forEach { p ->
                val t = measuredMillis(p.measured_at)
                edge(t, p.value, lineColor)
                if (paired) edge(t, p.value2, axisColor)
            }
        }
        // Highlight the tapped or scrubbed point (both values of a BP reading). On a fitted axis
        // the dot stays on the plot's edge; the tooltip below still states the true value.
        fun pyc(v: Double) = if (fitted != null) py(v.coerceIn(min, max)) else py(v)
        selected?.let { pts.getOrNull(it) }?.let { p ->
            drawCircle(
                lineColor,
                radius = selectedR,
                center = androidx.compose.ui.geometry.Offset(
                    px(measuredMillis(p.measured_at)), pyc(p.value),
                ),
            )
            p.value2?.takeIf { paired }?.let { v2 ->
                drawCircle(
                    axisColor,
                    radius = selectedR,
                    center = androidx.compose.ui.geometry.Offset(px(measuredMillis(p.measured_at)), pyc(v2)),
                )
            }
        }
    }
    val unit = pts.first().unit?.let { " $it" } ?: ""
    // "120/80" on a paired chart — a BP reading is both numbers, never just its systolic.
    // Tapped/scrubbed-point tooltip: value + date & time (honouring the format preference). The TRUE
    // value, even when a focused axis clamps its highlight to the edge.
    selected?.let { pts.getOrNull(it) }?.let { p ->
        Text(
            "${reading(p)}$unit · ${pointWhen(p)}",
            style = MaterialTheme.typography.bodyMedium,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
        )
    }
    if (showSummary) {
        val trend = if (trendCaption) trendInsight(pts) else null
        // The caption states the DATA (dataLo–dataHi), never the scale's guides.
        MutedText(
            "${fmtDay(window.labelMin, formatContext)} – ${fmtDay(window.labelMax, formatContext)} · " +
                "range ${(formatValue ?: ::fmtReadingValue)(dataLo)}–${(formatValue ?: ::fmtReadingValue)(dataHi)}$unit" + (trend?.let { " · $it" } ?: ""),
        )
    } else if (dayBars == null || zoom != null) {
        MutedText("${fmtDay(window.labelMin, formatContext)} – ${fmtDay(window.labelMax, formatContext)}")
    }
    // What a focused axis leaves off, and which line is which on a paired chart, are how the plot
    // itself is read — shown whatever [showSummary] says.
    fitted?.let { MutedText(offAxisCaption(it.above, it.below, offAxisNoun)) }
    if (paired) {
        // Which line is which (web's swatch legend) — each a bucket MEAN on a bucketed chart.
        val suffix = if (grain == Grain.RAW) "" else " (${grainAdjective(grain)} mean)"
        Row(
            horizontalArrangement = Arrangement.spacedBy(12.dp),
            verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
        ) {
            listOf("Systolic$suffix" to lineColor, "Diastolic$suffix" to axisColor).forEach { (label, color) ->
                Row(
                    horizontalArrangement = Arrangement.spacedBy(4.dp),
                    verticalAlignment = androidx.compose.ui.Alignment.CenterVertically,
                ) {
                    androidx.compose.foundation.layout.Box(
                        Modifier.size(width = 12.dp, height = 2.dp).background(color),
                    )
                    Text(label, style = MaterialTheme.typography.bodySmall, color = axisColor)
                }
            }
        }
    }
    // Never leave a bucketed line looking like readings: say what is plotted. A cumulative metric
    // is folded to one BAR per day whatever the bucket grain, and plots the day's exact total.
    if (grain != Grain.RAW && dayBars == null) {
        val noun = if (cumulative) "day" else grainNoun(grain)
        MutedText(
            "n = ${pts.size} $noun${if (pts.size == 1) "" else "s"} · " +
                if (cumulative) "daily total" else grainLabel(grain),
        )
    } else if (sampled != null) {
        // The true count behind a decimated raw payload — web's legend line.
        MutedText("n = $sampled (showing ${pts.size})")
    }
    if (showSummary) {
        pts.lastOrNull()?.let { last ->
            // The last point of a bucketed series is a bucket MEAN (or day total), never a reading.
            val latestLabel = if (cumulative) {
                "Latest daily total"
            } else if (grain == Grain.RAW) {
                "Latest"
            } else {
                "Latest ${grainAdjective(grain)} mean"
            }
            MutedText("$latestLabel ${reading(last)}$unit · ${pointWhen(last)}")
        }
        bandCaptions(refLabel, band, band2, paired, unit, formatValue).forEach { MutedText(it) }
        target?.let { MutedText("Target ${(formatValue ?: ::fmtReadingValue)(it)}$unit") }
    }
}

/**
 * The chart's visible time window [winMin, winMax]: zoom > sparse domain > custom range > preset >
 * all. Pure so the rules are pinned without a Compose UI test (SparseSeriesTest).
 *
 * A caller that passes the window it FETCHED as [domain] opts into the sparse rule:
 * below SPARSE_READINGS points the chart spans that window, padded 3 % each side so no reading sits
 * on an axis, instead of shrinking to the data — where one reading collapsed to a zero-width
 * window. Without a domain (Sleep, Labs, Nutrition, …) the window is exactly what it always was.
 * Neither edge ever cuts a reading the caller handed in: the window is
 * [min(startMs ?? first, first), max(endMs, last)].
 *
 * Outside a zoom, the right edge also REACHES [lastNoteMs] — the latest chart note the caller
 * fetched ([latestNoteWithin]) — so a note dated after the newest reading is still drawn. The
 * left edge never moves, and a null [lastNoteMs] leaves every window exactly as it was.
 * Twin: iOS `chartWindow`, web MeasurementChart (`latestNoteMs`/`reach`).
 */
internal fun chartWindow(
    firstMs: Long,
    lastMs: Long,
    count: Int,
    sel: TimeRangeSel,
    zoom: Pair<Long, Long>?,
    domain: ChartDomain?,
    lastNoteMs: Long? = null,
    measurementWindow: MeasurementWindow? = null,
    // The zone whose days a custom range or preset counts; the chart passes the account's.
    dayZone: java.time.ZoneId = java.time.ZoneOffset.UTC,
): ChartWindow {
    if (zoom != null) return ChartWindow(zoom.first, zoom.second)
    fun reach(edge: Long) = if (lastNoteMs != null && lastNoteMs > edge) lastNoteMs else edge
    if (domain != null && count in 1 until SPARSE_READINGS) {
        // A fetch floor is a calendar DATE, so a reading from the morning of its first day can
        // precede a precise startMs; a reading stamped past the fetch's "now" (a skewed clock)
        // can follow endMs. Both still draw.
        var lo = minOf(domain.startMs ?: firstMs, firstMs)
        var hi = reach(maxOf(domain.endMs, lastMs))
        if (hi <= lo) {
            lo -= CHART_DAY / 2
            hi += CHART_DAY / 2
        }
        val pad = (hi - lo) * 3 / 100
        // The axis dates and caption name the window itself, not its padding.
        return ChartWindow(lo - pad, hi + pad, labelMin = lo, labelMax = if (measurementWindow == null) hi else minOf(hi, measurementWindow.endExclusiveInstant.toEpochMilli() - 1))
    }
    if (measurementWindow != null) {
        // The account window bounds the axis, and inside it the axis follows the data, whatever
        // the preset or domain — neither edge draws a stretch of empty days. Labels stop
        // before the exclusive end. Twin: web MeasurementChart `view`, iOS chartWindow.
        val start = measurementWindow.startInstant.toEpochMilli()
        val end = measurementWindow.endExclusiveInstant.toEpochMilli()
        if (count == 0) return ChartWindow(start, end, labelMax = end - 1)
        val hi = reach(minOf(end, lastMs))
        return ChartWindow(maxOf(start, firstMs), hi, labelMax = minOf(hi, end - 1))
    }
    if (sel.preset == "custom" && !sel.start.isNullOrBlank() && !sel.end.isNullOrBlank()) {
        val s = dateStartMillis(sel.start, dayZone)
        val e = dateEndMillis(sel.end, dayZone)
        return ChartWindow(minOf(s, e), reach(maxOf(s, e)))
    }
    if (sel.preset != "all") {
        // Anchor on the latest reading + clamp to the first, so the default 14D shows the last 14
        // days OF DATA, or the whole series when shorter (14D or max, whichever is less), never an
        // empty stretch of axis — unless a chart note sits after the newest reading. Twin of web
        // MeasurementChart.
        val days = CHART_PRESETS.firstOrNull { it.first == sel.preset }?.second ?: 14L
        // Calendar days in [dayZone], so a clock change never cuts off a whole-day point at the edge.
        val start = java.time.Instant.ofEpochMilli(lastMs).atZone(dayZone).minusDays(days).toInstant().toEpochMilli()
        return ChartWindow(maxOf(start, firstMs), reach(lastMs))
    }
    return ChartWindow(firstMs, reach(lastMs))
}

/** The latest chart note at or before [untilMs] — the instant a window's right edge must reach so a
 *  note dated after the newest reading is still drawn. Null when the caller opted out
 *  ([untilMs] null) or no note qualifies, so a future-dated note never stretches the axis.
 *  Twin: iOS `latestNoteWithin`, web MeasurementChart `latestNoteMs`. */
internal fun latestNoteWithin(notesAt: List<Long>, untilMs: Long?): Long? =
    if (untilMs == null) null else notesAt.filter { it <= untilMs }.maxOrNull()

/** Sparse: the caller passed the window it fetched ([domain]) and the chart holds one to four points
 *  — the condition [chartWindow] spans the domain on. Twin: iOS `appliesSparseDomain`. */
internal fun appliesSparseDomain(count: Int, domain: ChartDomain?): Boolean =
    domain != null && count in 1 until SPARSE_READINGS

/** Whether every reading gets a marker rather than only the latest: a discrete series,
 *  and a sparse one — a bare line through three readings with only the newest marked reads as a
 *  trajectory and hides how few there are. Only the markers change; the connector and area fill
 *  stay the series' own. A reading drawn with its own range ([ranged]) is
 *  marked too, so its whisker is read against its dot. Twin: iOS `markEveryReading`, web
 *  MeasurementChart `markEvery`. */
internal fun markEveryReading(discrete: Boolean, sparse: Boolean, ranged: Boolean = false): Boolean =
    discrete || sparse || ranged

/** The points of [times] (ascending) with no neighbour within [gap] on either side: the line,
 *  which breaks at every gap, draws nothing through them. Twin: iOS and web `isolatedPoints`. */
internal fun isolatedPoints(times: List<Long>, gap: Long): List<Int> = times.indices.filter { i ->
    (i == 0 || times[i] - times[i - 1] > gap) && (i == times.lastIndex || times[i + 1] - times[i] > gap)
}

/** One reading's own range as the chart draws it: a whisker at [t]. */
internal data class ChartPointRange(val id: String, val t: Long, val low: Double?, val high: Double?)

/** Each of [points]' OWN range from [pointRanges] (keyed by the point's `id`), in the points' order,
 *  for every point whose entry has a bound — none on a cumulative chart, whose day totals are not
 *  results. Twin: iOS `chartPointRanges`, web MeasurementChart `ranged`. */
internal fun chartPointRanges(
    points: List<MeasurementOut>,
    pointRanges: Map<String, LabPointRange>,
    cumulative: Boolean,
): List<ChartPointRange> =
    if (cumulative || pointRanges.isEmpty()) emptyList()
    else points.mapNotNull { m ->
        pointRanges[m.id]?.takeIf { it.low != null || it.high != null }
            ?.let { ChartPointRange(m.id, measuredMillis(m.measured_at), it.low, it.high) }
    }

/** What the Y SCALE holds beyond the readings — never the stated range: the band, a
 *  paired chart's second band, each reading's own range bounds ([ranged], finite only), the target
 *  and, for bars, the zero baseline. Twin: iOS `chartGuides`, web MeasurementChart `refs`. */
internal fun chartGuides(
    band: Pair<Double, Double>?,
    band2: Pair<Double, Double>?,
    ranged: List<ChartPointRange>,
    target: Double?,
    zeroBaseline: Boolean,
): List<Double> = buildList {
    band?.let { add(it.first); add(it.second) }
    band2?.let { add(it.first); add(it.second) }
    ranged.forEach { r -> listOfNotNull(r.low, r.high).filter { it.isFinite() }.forEach(::add) }
    target?.let { add(it) }
    if (zeroBaseline) add(0.0)  // bars read from a zero baseline
}

/** The TalkBack description, ending with [PER_POINT_RANGES_SPOKEN] whenever a reading's own range
 *  is drawn — the whiskers are Canvas marks a screen reader cannot see. Twin: iOS
 *  `withPointRangesSpoken`, web MeasurementChart's aria-label. */
internal fun withPointRangesSpoken(description: String, ranged: List<ChartPointRange>): String =
    if (ranged.isEmpty()) description else "$description $PER_POINT_RANGES_SPOKEN"

/** The band for a paired metric's SECOND series (BP diastolic): none on a cumulative chart or
 *  without a systolic [band]; the caller's (ref2Low, ref2High) when both are set; else none —
 *  Removed the built-in default (the caller passes the server-resolved band). Twin: iOS
 *  `chartBand2`, web MeasurementChart's `band2` memo. */
@Suppress("UNUSED_PARAMETER")
internal fun chartBand2(
    metric: String?,
    unit: String?,
    ref2Low: Double?,
    ref2High: Double?,
    band: Pair<Double, Double>?,
    cumulative: Boolean,
): Pair<Double, Double>? = when {
    cumulative || band == null -> null
    ref2Low != null && ref2High != null -> ref2Low to ref2High
    else -> null
}

/** The value extent the Y scale must hold: every value, every non-null second value (a BP
 *  diastolic is data too — without it one reading's extent was 120–120 and its diastolic dot fell
 *  off the plot) and [extra] (bands, target, bucket extremes). Callers pass [values2] only
 *  for a paired series. Twin: iOS `chartValueExtent`, web MeasurementChart's `values`. */
internal fun chartValueExtent(values: List<Double>, values2: List<Double?>, extra: List<Double>): Pair<Double, Double> {
    val all = values + values2.filterNotNull() + extra
    return (all.minOrNull() ?: 0.0) to (all.maxOrNull() ?: 1.0)
}

/** The chart's two value extents: the SCALE the Y axis must hold, and the DATA range the
 *  caption and the text alternative state. */
internal data class ChartExtents(val scaleLo: Double, val scaleHi: Double, val dataLo: Double, val dataHi: Double)

/** Both extents hold every reading (a paired series' [values2] too) and the in-window
 *  [bucketExtremes] — a bucket's min/max are readings. Only the scale also holds the [guides] (the
 *  bands, the target, a cumulative chart's zero baseline) and yields to a caller's [yDomain]: a
 *  caption that said "range 60–135 mmHg" for readings of 82–135 was stating the diastolic band's
 *  floor as if it were one of the patient's readings. Twin: iOS `chartExtents` (no yDomain there). */
internal fun chartExtents(
    values: List<Double>,
    values2: List<Double?>,
    bucketExtremes: List<Double>,
    guides: List<Double>,
    yDomain: Pair<Double, Double>?,
): ChartExtents {
    val (dataLo, dataHi) = chartValueExtent(values, values2, bucketExtremes)
    val (scaleLo, scaleHi) = chartValueExtent(values, values2, bucketExtremes + guides)
    return ChartExtents(yDomain?.first ?: scaleLo, yDomain?.second ?: scaleHi, dataLo, dataHi)
}

/** The TRUE reading count behind a raw payload that is a max_points-decimated SAMPLE:
 *  [readingCount] (the server summary's n for the fetched window) when it exceeds the [payload] the
 *  caller handed the chart — not the visible count, which a preset window anchored on the newest
 *  reading can trim below an undecimated fetch. Null for buckets and for a cumulative chart (its
 *  points are day totals, never a sample). Twin: iOS `sampledReadingCount`, web MeasurementChart
 *  `decimated`. */
internal fun sampledReadingCount(payload: Int, readingCount: Int?, grain: Grain, cumulative: Boolean): Int? =
    readingCount?.takeIf { grain == Grain.RAW && !cumulative && it > payload }

/** "3948 readings (showing 950)" when [sampled] (the visible line reads "n = 3948 (showing 950)"),
 *  else "N reading(s)". [shown] is the VISIBLE point count. Twin: iOS
 *  `readingCountPhrase`, web MeasurementChart `countPhrase`. */
internal fun readingCountPhrase(shown: Int, sampled: Int?): String =
    if (sampled != null) "$sampled readings (showing $shown)" else "$shown reading${if (shown == 1) "" else "s"}"

/** The chart's TalkBack text (its Canvas is invisible without it). A raw chart names its count
 *  ([readingCountPhrase]) and the payload's newest reading ([latest]); a bucketed one its grain and
 *  the TRUE data range. A paired series says so right after the count. The caller
 *  appends the regimen lanes and the off-axis sentence. Twin: iOS `chartDescription`, web
 *  MeasurementChart `chartDescription`. */
internal fun chartDescription(
    grain: Grain,
    cumulative: Boolean,
    shown: Int,
    sampled: Int?,
    paired: Boolean,
    rangeLo: Double,
    rangeHi: Double,
    latest: String?,
    formatValue: ((Double) -> String)? = null,
): String {
    val both = if (paired) ", systolic and diastolic" else ""
    return if (grain != Grain.RAW) {
        "Measurement chart, $shown ${if (cumulative) "day" else grainNoun(grain)}" +
            "${if (shown == 1) "" else "s"}$both — " +
            "${if (cumulative) "daily total" else grainLabel(grain)}, " +
            "range ${(formatValue ?: ::fmtReadingValue)(rangeLo)}–${(formatValue ?: ::fmtReadingValue)(rangeHi)}"
    } else {
        "Measurement chart, ${readingCountPhrase(shown, sampled)}$both" + (latest?.let { ", latest $it" } ?: "")
    }
}

/** The reference-band caption(s) under the chart. A paired chart with a second band names WHICH
 *  series each is for — "typical range 90–120" beside a diastolic line reads as a verdict on it.
 *  [unit] arrives as " mmHg" (leading space) or "". Twin: iOS `bandCaptions`, web MeasurementChart
 *  legend. */
internal fun bandCaptions(
    refLabel: String,
    band: Pair<Double, Double>?,
    band2: Pair<Double, Double>?,
    paired: Boolean,
    unit: String,
    formatValue: ((Double) -> String)? = null,
): List<String> = when {
    band == null -> emptyList()
    paired && band2 != null -> listOf(
        "$refLabel (systolic) ${(formatValue ?: ::fmtReadingValue)(band.first)}–${(formatValue ?: ::fmtReadingValue)(band.second)}$unit",
        "$refLabel (diastolic) ${(formatValue ?: ::fmtReadingValue)(band2.first)}–${(formatValue ?: ::fmtReadingValue)(band2.second)}$unit",
    )
    else -> listOf("$refLabel ${(formatValue ?: ::fmtReadingValue)(band.first)}–${(formatValue ?: ::fmtReadingValue)(band.second)}$unit")
}

/** A Y scale fitted to the usual readings, and how many READINGS it leaves off each end. */
internal data class UsualFit(val lo: Double, val hi: Double, val above: Int, val below: Int)

/**
 * "Focus on usual readings": the Y scale fitted to the usual readings, or null when
 * there is nothing to focus on. Fences are PER SERIES ([extremeReadings] over [values], then over
 * the non-null [values2]) — pooled, BP's systolic and diastolic are bimodal and hide a systolic
 * typo. A flagged series contributes its usual extent instead of its values; [extra] (the bands and
 * target) stays in; then web's pad (±1 when flat, 10 % each side). A reading with either value past
 * an end counts once. Null unless at least one reading actually falls off the fitted scale.
 * [values2] is index-aligned with [values], empty for an unpaired series. Twin: iOS
 * `usualReadingsFit`, web MeasurementChart's chart memo (`domainOf` over `ex1`/`ex2`).
 */
internal fun usualReadingsFit(values: List<Double>, values2: List<Double?>, extra: List<Double>): UsualFit? {
    val second = values2.filterNotNull()
    val ex1 = extremeReadings(values)
    val ex2 = extremeReadings(second)
    if (ex1 == null && ex2 == null) return null
    val inputs = (ex1?.let { listOf(it.typicalMin, it.typicalMax) } ?: values) +
        (ex2?.let { listOf(it.typicalMin, it.typicalMax) } ?: second) + extra
    var lo = inputs.min()
    var hi = inputs.max()
    if (lo == hi) {
        lo -= 1.0
        hi += 1.0
    }
    val pad = (hi - lo) * 0.1
    lo -= pad
    hi += pad
    var above = 0
    var below = 0
    values.forEachIndexed { i, v ->
        val vs = listOfNotNull(v, values2.getOrNull(i))
        if (vs.any { it > hi }) above++
        if (vs.any { it < lo }) below++
    }
    return if (above + below > 0) UsualFit(lo, hi, above, below) else null
}

/** The chart's visible window ([min]..[max], what points are placed on) and the dates its axis and
 *  caption name ([labelMin]..[labelMax] — narrower only by a sparse window's padding). */
internal data class ChartWindow(
    val min: Long,
    val max: Long,
    val labelMin: Long = min,
    val labelMax: Long = max,
)

/** Direction of travel over the visible window — mean of the newer half vs the older
 *  half (robust to a single outlier). Mirrors the web MeasurementsCard insight. Shown only from
 *  SPARSE_READINGS points: it used to appear at 4, while the analytics panel says
 *  patterns start at 5. Never for a temperature, whose percentage depends on the unit. */
internal fun trendInsight(pts: List<MeasurementOut>): String? {
    if (pts.size < SPARSE_READINGS || isIntervalScale(pts[0].metric_type, pts[0].unit)) return null
    val mid = pts.size / 2
    val older = pts.take(mid).map { it.value }.average()
    val newer = pts.drop(mid).map { it.value }.average()
    if (older == 0.0) return null
    val pct = (newer - older) / kotlin.math.abs(older) * 100
    return when {
        kotlin.math.abs(pct) < 2 -> "steady →"
        pct > 0 -> "↑ ${kotlin.math.abs(pct).toInt()}%"
        else -> "↓ ${kotlin.math.abs(pct).toInt()}%"
    }
}

/** Trim a trailing ".0" for clean chart labels (also used by LabsScreen). */
fun trim(v: Double): String = if (v % 1.0 == 0.0) v.toInt().toString() else v.toString()

/** Each day of a window of at most eight days as its noon and "S 27"; empty for a longer one.
 *  TWIN: web `weekOfDayNames` (lib/chartAxis.ts), iOS `weekOfDayNames`. */
internal fun weekOfDayNames(fromMs: Long, toMs: Long, zone: java.time.ZoneId): List<Pair<Long, String>> {
    val first = java.time.Instant.ofEpochMilli(fromMs).atZone(zone).toLocalDate()
    val last = java.time.Instant.ofEpochMilli(toMs).atZone(zone).toLocalDate()
    if (java.time.temporal.ChronoUnit.DAYS.between(first, last) >= 8) return emptyList()
    return generateSequence(first) { it.plusDays(1) }.takeWhile { !it.isAfter(last) }
        .map { it.atTime(12, 0).atZone(zone).toInstant().toEpochMilli() to "${it.dayOfWeek.name.first()} ${it.dayOfMonth}" }
        // A zoomed window can start or end part-way through a day.
        .filter { it.first in fromMs..toMs }.toList()
}

/** Short date for the chart's X axis (e.g. "Jun 22"). */
private fun axisDate(millis: Long, context: FormatContext = DateFormatPrefs.context): String = fmtShortDate(millis, context)

// --- hereditary risk -------------------------------------------------------

@Composable
internal fun HereditaryRiskRow(risk: HereditaryRiskOut) {
    Column(Modifier.fillMaxWidth().padding(vertical = 8.dp)) {
        Text(risk.title, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
        val who = listOfNotNull(
            risk.relative_name,
            risk.relation?.takeIf { it.isNotBlank() }
                ?: risk.degree?.let { "${it}° relative" },
        ).joinToString(" · ")
        who.takeIf { it.isNotBlank() }?.let { MutedText(it) }
        listOfNotNull(
            risk.inheritance_pattern
                ?.replace('_', ' ')
                ?.replaceFirstChar { it.uppercase() },
            recordDateLabel(risk.date_precision, risk.occurred_year, risk.occurred_on, risk.occurred_on_approximate)
                .takeIf { recordDateGroup(risk.date_precision, risk.occurred_year, risk.occurred_on) != RecordDateGroup.Unknown },
            // The age at onset, independent of the date.
            onsetAgeLabel(risk.onset_age_years, risk.onset_age_precision),
        ).joinToString(" · ").takeIf { it.isNotBlank() }?.let { MutedText(it) }
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

/** Pull the FastAPI `{"detail": "..."}` message out of an HTTP error response, if present. */
fun httpDetail(e: retrofit2.HttpException): String? = runCatching {
    val raw = e.response()?.errorBody()?.string() ?: return null
    val detail = org.json.JSONObject(raw).opt("detail") ?: return null
    detail.toString().takeIf { it.isNotBlank() }
}.getOrNull()

// --- member photo ----------------------------------------------------------

/** The person's avatar with a camera affordance to set/replace their photo. Picks an
 *  image from the gallery, uploads it (multipart, re-encrypted server-side), then
 *  refreshes the avatar via [onUpdated]. Read-only (no button) when [editable] is false. */
@Composable
private fun MemberPhotoHeader(
    repo: DossierMDRepository,
    familyId: String,
    member: MemberDto,
    editable: Boolean,
    onUpdated: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var uploading by remember { mutableStateOf(false) }
    // Bump to force MemberAvatar to refetch after an upload (it keys on member id).
    var photoVersion by remember { mutableStateOf(0) }
    // While the photo is being virus-checked, re-read the member until the server settles it.
    ScanPolling(member.photo_scan_status == "pending") { onUpdated() }

    val pickImage = rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.GetContent(),
        afterUnlock { uri ->
        if (uri == null || uploading) return@afterUnlock
        uploading = true
        scope.launch {
            val ok = runCatching {
                val bytes = withContext(Dispatchers.IO) {
                    context.contentResolver.openInputStream(uri)!!.use { it.readBytes() }
                }
                val type = context.contentResolver.getType(uri)
                repo.uploadMemberPhoto(
                    familyId,
                    member.id,
                    "photo.jpg",
                    type,
                    bytes,
                ).also { updated ->
                    // Only after the server answered: the uploader sees their own photo while it
                    // is still being virus-checked (the server would 409 a fetch until then).
                    if (updated.photo_scan_status == "pending") {
                        PendingUploads.put(member.id, bytes, type ?: "image/jpeg")
                    }
                }
            }
            uploading = false
            if (ok.isSuccess) {
                invalidateMemberAvatar(member.id) // drop the cached photo so the new one loads
                // Not for a pending answer: see bumpsPhotoVersion. The member reload below brings
                // the pending status and the avatar then shows the local copy.
                if (bumpsPhotoVersion(ok.getOrNull()?.photo_scan_status, member.photo_scan_status)) photoVersion++
                onUpdated()
                android.widget.Toast.makeText(context, "Photo updated", android.widget.Toast.LENGTH_SHORT).showUnlessLocked()
            } else {
                // Through the one mapper: a malware-scan rejection or a 409/410 reads as itself, and
                // a lost connection as "offline", never a bare "Upload failed.".
                android.widget.Toast.makeText(
                    context,
                    friendlyWriteError(ok.exceptionOrNull() ?: IllegalStateException(), "Upload failed."),
                    android.widget.Toast.LENGTH_SHORT,
                ).showUnlessLocked()
            }
        }
    })

    androidx.compose.foundation.layout.Box {
        // photoVersion in the key forces a refetch after an upload (avatar caches by id).
        androidx.compose.runtime.key(photoVersion) {
            MemberAvatar(repo, familyId, member.id, member.display_name, member.has_photo, size = 56.dp, photoScanStatus = member.photo_scan_status)
        }
        if (editable) {
            Surface(
                onClick = { if (!uploading) pickImage.launch("image/*") },
                shape = androidx.compose.foundation.shape.CircleShape,
                color = MaterialTheme.colorScheme.primary,
                modifier = Modifier
                    .align(androidx.compose.ui.Alignment.BottomEnd)
                    .size(22.dp),
            ) {
                androidx.compose.foundation.layout.Box(contentAlignment = androidx.compose.ui.Alignment.Center) {
                    if (uploading) {
                        CircularProgressIndicator(
                            Modifier.size(14.dp),
                            color = MaterialTheme.colorScheme.onPrimary,
                            strokeWidth = 2.dp,
                        )
                    } else {
                        Icon(
                            Icons.Outlined.PhotoCamera,
                            contentDescription = if (member.has_photo) "Change photo" else "Add photo",
                            tint = MaterialTheme.colorScheme.onPrimary,
                            modifier = Modifier.size(13.dp),
                        )
                    }
                }
            }
        }
    }
}

// --- give login access (claim a managed person) ----------------------------

/** Invite a managed person (no login) to claim their record + create their own login.
 *  Mirrors the web GiveLoginAccessDialog: enter their email → POST an invitation tied to
 *  this member → show the accept link/token to copy or share (the backend also emails it). */
@Composable
private fun GiveLoginAccessDialog(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    memberName: String,
    emailConfigured: Boolean,
    onDismiss: () -> Unit,
    open: Boolean = true,
) {
    val write = rememberCreateFormWrite(repo, familyId, "claim/$memberId")
    val sharing = rememberSharingAuth(repo, familyId)
    var email by remember { mutableStateOf("") }
    var invite by remember { mutableStateOf<InvitationOut?>(null) }
    // One Idempotency-Key for this dialog: a retry after a lost response replays the invite
    // rather than mailing (and seating) it twice.

    var leaving by remember { mutableStateOf(false) }
    val close = { if (write.snapshot == null) { email = ""; invite = null }; onDismiss() }
    val requestClose = {
        if (!write.busy) {
            if (write.unconfirmed) leaving = true else close()
        }
    }
    FormLeaveConfirmation(open && leaving, onKeep = { leaving = false }, onLeave = { leaving = false; close() })
    if (open) FormSheet(
        write = write, page = true, asksToDiscard = invite == null,
        onDismissRequest = requestClose,
        confirmButton = {
            if (invite == null) {
                Button(
                    enabled = !write.editsLocked && email.isNotBlank(),
                    onClick = {
                        write.runKeyed(repo, familyId, memberId, "units/$familyId/invitations",
                            InvitationCreate(email = email.trim(), role = "member", member_id = memberId),
                            write = { frozen -> sharing.runSharing { stepUp -> repo.api.inviteMember(frozen.owner.familyId, frozen.requestBody(), frozen.key, stepUp) } },
                            onSuccess = { invite = it },
                            deadlineMs = SHARING_WRITE_DEADLINE_MS)
                    },
                ) { Text("Create invite") }
            } else {
                TextButton(onClick = close) { Text("Done") }
            }
        },
        dismissButton = if (invite == null) {
            { TextButton(enabled = !write.busy, onClick = requestClose) { Text("Cancel") } }
        } else {
            null
        },
        title = { Text(if (invite == null) "Give $memberName login access" else "Invite created") },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (invite == null) {
                    MutedText(giveLoginIntro(memberName, emailConfigured))
                    MutedText(familyAccessNote(memberName))
                    OutlinedTextField(
                        value = email,
                        onValueChange = { email = it },
                        enabled = !write.editsLocked,
                        label = { Text("Their email") },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    FormActionMessage(write.error, networkFormBlockReason(OfflineState.offline),
                        onRetry = if (write.canRetry) ({ write.retry() }) else null, failureRevision = write.failureRevision, onStartNewAfterReview = if (write.phase == WritePhase.PARKED) ({ write.startNewAfterReview() }) else null)
                } else {
                    invite?.let { InviteLinkResult(it, memberName) }
                }
            }
        },
    )
}

// --- physician report share links ------------------------------------------
// Section keys/labels come from the ONE canonical REPORT_SECTIONS in ReportSections.kt
// (the twin of web/src/lib/report.ts) — shared by this dialog, the Reports screen and
// the break-glass panel; a second copy here drifted and broke the build.

// The share picker, review and delivery live in the ONE DoctorSharingFlow (DoctorSharingFlow.kt).

/** The show-once URL + password of a just-minted report link — copy or OS-share. Rendered by the
 *  canonical DoctorSharingFlow for person and document shares (one concept, one component). The token is
 *  hashed at rest and the password exists once, so this is the only time either is shown. */
@Composable
internal fun CreatedReportLink(link: com.dossiermd.data.OutwardShares.SealedLink, chooserTitle: String) {
    val context = LocalContext.current
    fun copy(label: String, value: String, toast: String, sensitive: Boolean = false) {
        copyShareText(context, label, value, sensitive = sensitive)
        android.widget.Toast.makeText(context, toast, android.widget.Toast.LENGTH_SHORT).showUnlessLocked()
    }
    fun shareUrl(url: String) {
        val send = android.content.Intent(android.content.Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(android.content.Intent.EXTRA_TEXT, url)
        }
        runCatching { context.startActivity(android.content.Intent.createChooser(send, chooserTitle)) }
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    MutedText(
        "New link — copy or share it now. For security it's shown only once; " +
            "if lost, revoke it and create a new one.",
    )
    RowItem(
        title = link.url,
        subtitle = "Tap to copy link",
        onClick = { copy("report link", link.url, "Link copied", sensitive = true) },
    )
    TextButton(onClick = { shareUrl(link.url) }) { Text("Share") }
    link.password?.let { pw ->
        RowItem(
            title = pw,
            subtitle = "Password · shown only once · tap to copy",
            onClick = { copy("report password", pw, "Password copied", sensitive = true) },
        )
    }
}

/** The Active links header: "tap to revoke" only while some listed link is this login's
 *  to revoke — a member looking at other people's links is not told to tap rows that do nothing.
 *  TWIN: iOS `UI/DoctorSharingFlow.swift` activeLinksHeader. */
internal fun activeLinksHeader(anyRevocable: Boolean): String =
    if (anyRevocable) "Active links — tap to revoke. Links are shown in full only when created."
    else "Active links. Links are shown in full only when created."

@Composable
internal fun ReportLinkRow(
    link: ReportLinkOut,
    onRevoke: () -> Unit,
) {
    // Existing links never carry their url/token (hashed at rest), so we show
    // metadata + the revoke action only — no copy/share. Only the link's creator or an
    // owner/admin may revoke it; null (an older server, which let any member) reads as allowed.
    val revocable = link.can_revoke != false
    RowItem(
        title = "Created ${fmtDate(link.created_at)}",
        subtitle = "Expires ${fmtDate(link.expires_at)} · ${link.access_count} view(s)" +
            (if (link.sections.isEmpty()) " · all sections" else " · ${link.sections.size} section(s)") +
            (if (link.password_protected) " · password-protected" else "") +
            (if (revocable) " · tap to revoke" else ""),
        onClick = if (revocable) onRevoke else null,
    )
    // A legacy link whose sections need review says so; revoke/recreate stays here.
    legacyLinkReviewNote(link.review_required)?.let { MutedText(it) }
}

// --- relationships ---------------------------------------------------------

// --- log a reading (write) -------------------------------------------------
// Metric + unit metadata is canonical in Metrics.kt (METRIC_OPTIONS / unit options /
// remembered defaults), shared with the Vitals screen and the reminder logging form.

// Twin: web/src/lib/utils.ts ↔ iOS UI/MeasurementChart.swift.
const val DECIMAL_HINT = "Use a dot or comma for decimals. Don't use thousands separators."

// ECMAScript trim whitespace, identical to web String.trim() and the Swift twin.
internal const val DECIMAL_WHITESPACE = "\t\n\u000B\u000C\r \u00A0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200A\u2028\u2029\u202F\u205F\u3000\uFEFF"
private val DECIMAL_NUMBER_PATTERN = Regex("""[+-]?(?:[0-9]+(?:[.,][0-9]*)?|[.,][0-9]+)""")

/** Decimal entry only: one dot or comma, no grouping or exponents. Keep editing text intact. */
fun parseNumber(s: String): Double? {
    val text = s.trim { it in DECIMAL_WHITESPACE }
    if (!DECIMAL_NUMBER_PATTERN.matches(text)) return null
    return text.replace(',', '.').toDoubleOrNull()?.takeIf { it.isFinite() }
}

/** Lossless, locale-independent edit text. Twin: web utils.ts ↔ iOS MeasurementChart.swift. */
fun formatDecimalInput(value: Double, keepDecimalZero: Boolean = false): String {
    if (!value.isFinite()) return ""
    val text = if (value == 0.0 && value.toRawBits() == (-0.0).toRawBits()) "-0"
        else java.math.BigDecimal(value.toString()).stripTrailingZeros().toPlainString()
    return if (keepDecimalZero && '.' !in text) "$text.0" else text
}

/** Label this edge from [meId]'s viewpoint, returning (label, otherMemberId). */
private fun interpretRelation(rel: RelationshipOut, meId: String): Pair<String, String> {
    val other = if (rel.from_member_id == meId) rel.to_member_id else rel.from_member_id
    val label = when (rel.relation_type) {
        // parent edge stores from=parent, to=child
        "parent" -> if (rel.from_member_id == meId) "Child" else "Parent"
        "sibling" -> if (rel.half) "Half-sibling" else "Sibling"
        "partner" -> "Partner"
        else -> rel.relation_type.replaceFirstChar { it.uppercase() }
    }
    // A non-biological parent/child/sibling link (adoptive/step/social) is shown but
    // is excluded from hereditary reach + relatedness — annotate it. (Ignore for partner.)
    val annotated = if (!rel.biological && rel.relation_type != "partner") "Adopted $label" else label
    return annotated to other
}

// --- ad-hoc doses (insulin units / one-off meds) ---------------------------

/**
 * The canonical interactive Doses section — a "Log dose" button, the insulin-over-time chart +
 * dose list ([DosesBody]), and delete. Owns its own load/refresh so it can be dropped into any
 * screen. Reused by the person screen and the condition hub, so there's ONE implementation.
 * TWIN: web `DosesCard`.
 */
@Composable
internal fun DosesSection(
    repo: DossierMDRepository,
    fid: String,
    memberId: String,
    editable: Boolean,
    // Required, not defaulted: the dose form names whose dose it is on every route that hosts
    // this section (the person page and the condition hub's insulin panel), so a caller cannot
    // quietly drop the person header the way an optional argument allowed.
    memberName: String?,
    /** When the dose was taken, stamped at the tap. Injectable for the same reason the regimen
     *  screen's is (`SupplementsScreen(captureInstant = …)`): a queued dose renders its own date,
     *  so a golden of one would otherwise re-record itself tomorrow. */
    captureInstant: () -> String = { java.time.format.DateTimeFormatter.ISO_INSTANT.format(java.time.Instant.now()) },
) {
    var refresh by remember(memberId) { mutableStateOf(0) }
    var addOpen by remember { mutableStateOf(false) }
    var confirmDelete by remember(memberId) { mutableStateOf<DoseLogOut?>(null) }
    // In-place receipt for a dose captured offline: queued on this device, not on the server yet.
    var receipt by remember(memberId) { mutableStateOf<CaptureReceipt?>(null) }
    val doseMemory = rememberCreateFormMemory(repo, fid, listOf(memberId, "log-dose"))
    val doseWrite = rememberCreateFormWrite(repo, fid, "log-dose", memory = doseMemory)
    val deleteWrite = rememberFormWrite(listOf(fid, memberId, "delete-dose"))
    val doses by load(listOf(fid, memberId, refresh, HubsRefresh.data, "doses-section")) { repo.api.doses(fid, memberId) }
    // Doses captured on this device ride the loaded list: the section
    // said "Saved on this device…" and "No doses logged." at the same time until it merged them.
    // The queue's own scope names its owner, because the hosts of this section carry no Session.
    val captureRead = rememberPendingCaptures(repo, fid, repo.offlineScope()?.first.orEmpty())
    val captures = captureRead.writes
    OnCaptureConfirmed(captures, fid, setOf("dose")) { refresh++ }
    val projection = remember(fid, memberId) { com.dossiermd.data.offline.PendingProjection<DoseLogOut>() }
    val saved = projection.baseline(doses?.getOrNull(), !captureRead.ready ||
        queuedDoses(captures.filter { it.willReplay }, fid, memberId).isNotEmpty(), doses?.isFailure == true)
    val pending = projection.update(captures, saved.orEmpty().map { it.id }.toSet())
    val queued = queuedDoses(pending, fid, memberId)
    SectionCard("Doses") {
        if (editable) {
            OutlinedButton(onClick = { addOpen = true; receipt = null }, modifier = Modifier.fillMaxWidth()) {
                Text("Log dose")
            }
        }
        MutedText(
            "Insulin, a painkiller, a rescue inhaler — one-off doses." +
                if (editable) " Tap a dose to delete." else "",
        )
        receipt?.text(captures)?.let { MutedText(it) }
        queued.filter { it.failureStatus != null }.forEach { q ->
            captures.firstOrNull { it.idempotencyKey == q.idempotencyKey }?.let { write ->
                RefusedCaptureReceipt(repo, write, "Dose refused: ${q.body.name}", "dose")
            }
        }
        ListState(
            // A captured dose is logged — only the server is behind — so the empty state speaks
            // only when there is genuinely nothing, waiting to send included. Capture stamps
            // `taken_at` at the moment of the tap, and the server answers newest-first, so a
            // queued dose belongs at the top.
            if (queued.isNotEmpty()) Result.success(queued.map(::queuedDoseLog) + saved.orEmpty())
            else saved?.let { Result.success(it) } ?: doses,
            empty = "No doses logged.",
            onRetry = { refresh++ },
        ) { list ->
            DosesBody(
                list = list,
                onDelete = if (!editable) null else ({ d -> confirmDelete = d }),
                queued = queued.associate { it.id to (it.statusLabel to it.tone) },
            )
        }
    }
    if (addOpen) {
        LogDoseDialog(
            memberName = memberName,
            busy = doseWrite.busy,
            error = doseWrite.error,
            createWrite = doseWrite, memory = doseMemory,
            onDismiss = { if (!doseWrite.busy) addOpen = false },
            onSave = { body ->
                var captured: CaptureReceipt? = null
                // Close after durable capture; a later server refusal stays in the dose list with actions.
                val draft = body.copy(member_id = memberId, taken_at = captureInstant())
                doseWrite.runKeyed(doseWrite.snapshotFor(repo, fid, memberId, "doses", draft),
                    write = { frozen ->
                        captured = captureWithReceipt { repo.logDose(frozen.owner.familyId,
                            frozen.decoded<DoseLogCreate>(), idempotencyKey = frozen.key) }
                        captured!!.outcome
                    },
                    onSuccess = {
                        addOpen = false
                        receipt = captured
                        doseMemory.clearForm()
                        refresh++
                    })
            },
        )
    }
    confirmDelete?.let { d ->
        ConfirmDialog(
            title = "Delete this dose?",
            body = "${d.name} on ${fmtDate(d.taken_at)} will be removed. This can't be undone.",
            confirmLabel = "Delete",
            destructive = true,
            busy = deleteWrite.busy,
            error = deleteWrite.error,
            onDismiss = { if (!deleteWrite.busy) { confirmDelete = null; deleteWrite.clear() } },
            onConfirm = {
                deleteWrite.run("Couldn't delete this dose.",
                    write = { repo.api.deleteDose(fid, d.id) },
                    onSuccess = { confirmDelete = null; refresh++ })
            },
        )
    }
}

/** A dose still in the offline queue, as the row the synced list would have drawn. The capture
 *  carries no server id, so the row is keyed on the idempotency key and has nothing to delete. */
internal fun queuedDoseLog(queued: QueuedWrite<DoseLogCreate>): DoseLogOut = DoseLogOut(
    id = queued.id,
    member_id = queued.body.member_id,
    taken_at = queued.body.taken_at ?: java.time.Instant.ofEpochMilli(queued.capturedAtEpochMs).toString(),
    kind = queued.body.kind,
    source = queued.body.source,
    name = queued.body.name,
    amount = queued.body.amount,
    unit = queued.body.unit,
    notes = queued.body.notes,
)

@Composable
internal fun DosesBody(
    list: List<DoseLogOut>,
    onDelete: ((DoseLogOut) -> Unit)?,
    /** Row id → the "Queued"/"Needs review" tag a dose captured on this device carries. */
    queued: Map<String, Pair<String, Tone>> = emptyMap(),
) {
    val insulin = remember(list) {
        list.filter { it.kind == "insulin" && it.amount != null }.sortedBy { it.taken_at }
    }
    if (insulin.size >= 2) {
        MutedText("Insulin over time")
        val pts = insulin.map { d ->
            MeasurementOut(
                id = d.id,
                member_id = d.member_id,
                metric_type = "other",
                custom_metric = "Insulin",
                unit = d.unit ?: "units",
                measured_at = d.taken_at,
                value = d.amount ?: 0.0,
                value2 = null,
                notes = d.notes,
                source = d.source,
            )
        }
        MeasurementChart(points = pts, refLow = null, refHigh = null)
    }
    list.take(12).forEach { d ->
        val amt = d.amount?.let { a -> "${trim(a)}${d.unit?.let { u -> " $u" } ?: ""}" } ?: (d.unit ?: "")
        // A queued dose has no server row behind it, so it offers no delete and says why.
        val tag = queued[d.id]
        RowItem(
            title = listOfNotNull(d.name.ifBlank { null }, amt.ifBlank { null }).joinToString(" · "),
            subtitle = listOfNotNull(
                // The shared formatter, so the row and its delete confirmation read the same
                // date in the account's own format rather than a raw ISO day.
                fmtDate(d.taken_at),
                d.source.takeIf { it.isNotBlank() && it != "manual" },
                d.notes,
            ).joinToString(" · "),
            trailing = when {
                tag != null -> ({ StatusTag(tag.first, tag.second) })
                onDelete != null -> ({ RowDeleteButton("Delete ${d.name.ifBlank { "dose" }} of ${fmtDate(d.taken_at)}") { onDelete(d) } })
                else -> null
            },
        )
    }
}

/** Full-page dose entry (Close / title / person, scrolling fields, pinned action) — the same
 *  chrome as the manual reading page. The owner holds the write state: on a rejection the form
 *  stays open with the error and its draft; it closes only once the write has a receipt.
 *
 *  THE one-off dose form, shared rather than copied: the person's Meds tab and the condition hub
 *  reach it through [DosesSection], and the regimen screen hosts it directly for the add sheet's
 *  "Dose" target (`ui/SupplementsScreen.kt`). One concept, one component. */
@Composable
internal fun LogDoseDialog(
    memberName: String?,
    busy: Boolean,
    error: String?,
    onDismiss: () -> Unit,
    onSave: (DoseLogCreate) -> Unit,
    createWrite: FormWriteState? = null,
    memory: CreateFormMemory? = null,
) {
    var kind by rememberField(memory, "kind") { "insulin" }
    var name by rememberField(memory, "name") { "" }
    var amount by rememberField(memory, "amount") { "" }
    var unit by rememberField(memory, "unit") { "units" }
    var notes by rememberField(memory, "notes") { "" }
    var localError by remember(memory) { memory?.state<String?>("localError") { null } ?: mutableStateOf<String?>(null) }
    val locked = createWrite?.editsLocked ?: busy
    val close = leaveGuard(createWrite, busy = busy, onDismiss = onDismiss)
    val valid = name.isNotBlank()
    FullPageForm(
        onDismissRequest = close,
        busy = busy,
        title = { Text("Log a dose") },
        person = memberName?.let { full ->
            {
                Text(
                    full.substringBefore(' ').ifBlank { "Person" },
                    modifier = Modifier.padding(horizontal = 12.dp),
                    style = MaterialTheme.typography.labelLarge,
                )
            }
        },
        confirmButton = {
            Button(
                modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp),
                shape = RoundedCornerShape(12.dp),
                enabled = valid && !locked,
                onClick = {
                    if (locked || !valid) return@Button
                    val parsedAmount = parseNumber(amount)
                    if (amount.isNotBlank() && (parsedAmount == null || parsedAmount <= 0)) {
                        localError = "Enter a positive amount."
                        return@Button
                    }
                    localError = null
                    onSave(
                        DoseLogCreate(
                            member_id = "",
                            name = name.trim(),
                            amount = parsedAmount,
                            unit = unit.ifBlank { null },
                            kind = kind,
                            notes = notes.ifBlank { null },
                        ),
                    )
                },
            ) { Text(if (busy) "Saving…" else "Save dose") }
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                // Whatever the server rejected, said in the form rather than swallowed.
                FormActionMessage(error,
                    onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } },
                    failureRevision = createWrite?.failureRevision ?: 0,
                    onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
                ChipRow(
                    listOf(
                        "insulin" to "Insulin",
                        "inhaler" to "Inhaler (rescue)",
                        "medication" to "Medication",
                        "other" to "Other",
                    ),
                    kind,
                    enabled = !locked,
                ) {
                    if (!locked) {
                        kind = it
                        if (it == "insulin" && unit.isBlank()) unit = "units"
                        if (it == "inhaler" && unit.isBlank()) unit = "puffs"
                    }
                }
                OutlinedTextField(
                    value = name,
                    onValueChange = { name = it },
                    enabled = !locked,
                    label = {
                        Text(
                            when (kind) {
                                "insulin" -> "Name (e.g. Insulin rapid)"
                                "inhaler" -> "Name (e.g. Salbutamol)"
                                else -> "Name"
                            },
                        )
                    },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    DecimalField(
                        value = amount, label = "Amount", enabled = !locked,
                        onChange = { raw, _ -> amount = raw; localError = null }, error = localError,
                        modifier = Modifier.weight(1f),
                    )
                    OutlinedTextField(
                        value = unit,
                        onValueChange = { unit = it },
                        enabled = !locked,
                        label = { Text("Unit") },
                        singleLine = true,
                        modifier = Modifier.weight(1f),
                    )
                }
                MutedText(
                    "Leave the amount blank for the usual dose." +
                        if (kind == "insulin") " Insulin with no amount is left out of charts and totals." else "",
                )
                OutlinedTextField(
                    value = notes,
                    onValueChange = { notes = it },
                    enabled = !locked,
                    label = { Text("Notes (optional)") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
    )
}

/** The Person report-link dialog's Create action key for its per-action wait. */
internal const val REPORT_LINK_ACTION = "report-link"

// The delete confirm's re-auth line. ↔ web PersonPage / iOS Screens/PersonScreen.swift.
internal const val PERSON_DELETE_REAUTH = "Deleting a person can't be undone. Enter your password to confirm."
