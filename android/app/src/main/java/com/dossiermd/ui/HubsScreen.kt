package com.dossiermd.ui

import androidx.compose.runtime.key
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Dashboard
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ListReadError
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubSummaryOut
import com.dossiermd.data.Session

/**
 * The per-person hub list: the person's hubs — template hubs the server matched to
 * their conditions (virtual until customised) and hubs they built — plus New hub and the hidden
 * ones. Matching happens server-side now; nothing here reads a diagnosis.
 * TWIN: web `pages/HubsPage.tsx`, iOS `Screens/HubsScreen.swift`.
 */
@Composable
fun HubsScreen(
    repo: DossierMDRepository,
    session: Session,
    onOpenHub: (String) -> Unit,
    // MainViewModel.markOnboarding — records the `hubs` onboarding step and reloads /me.
    onMarkOnboarding: (key: String, value: String) -> Unit = { _, _ -> },
): Unit = key(repo, session.me.id, session.activeFamilyId, ActivePerson.memberId ?: session.selfMemberId,
    session.role, session.flag("hub_builder")) {
    val fid = session.activeFamilyId
    // Scoped to the header-selected person (the person page's "All hubs" sets it before navigating,
    // since the list route is the bare `hubs` — A15).
    val memberId = ActivePerson.memberId ?: session.selfMemberId
    val writes = rememberFormWrite(fid to memberId)
    val editable = canEdit(session)
    val builder = hubCanBuild(editable, session.flag("hub_builder"), "resolved") // Fails closed
    val offline = OfflineState.offline
    var showHidden by remember { mutableStateOf(false) }
    var newOpen by remember(fid, memberId) { mutableStateOf(false) }
    var retry by remember { mutableIntStateOf(0) }
    var retryPending by remember { mutableStateOf(false) }
    val hubs by key(fid, memberId) { load(listOf(fid, memberId, HubsRefresh.layout, retry)) {
        if (memberId == null) emptyList() else repo.api.memberHubs(fid, memberId)
    } }
    LaunchedEffect(hubs) { if (hubs != null) retryPending = false }
    val members by load(fid to "hub-members") { repo.api.members(fid) }
    val name = members?.getOrNull()?.firstOrNull { it.id == memberId }?.display_name ?: "this person"

    ScreenColumn("Condition hubs") {
        MutedText(if (builder) HubCopy.INDEX_BUILD else HubCopy.INDEX_READ)
        if (builder && memberId != null) {
            Button(enabled = !offline, onClick = { newOpen = true }, modifier = Modifier.fillMaxWidth()) {
                Text(HubCopy.NEW_HUB)
            }
            if (offline) MutedText(HubCopy.OFFLINE)
        }
        writes.error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
        val noHubsYet = hubEmptyListMessage(name, editable, builder)
        ListState(
            if (retryPending) null else hubs,
            empty = "",
            onRetry = {
                if (!retryPending && hubs?.isFailure == true) {
                    retryPending = true
                    retry++
                }
            },
            emptyContent = {
                // The first-run hubs index may use PageSetup with the `hubs` key — only where a
                // hub can actually be created (else the plain explanation).
                if (builder && memberId != null && !offline) {
                    PageSetup(
                        session = session,
                        pageKey = HUBS_ONBOARDING_KEY,
                        title = HubCopy.FIRST_HUB_TITLE,
                        description = HubCopy.FIRST_HUB_BODY,
                        primaryLabel = HubCopy.NEW_HUB,
                        onPrimary = { newOpen = true },
                        onSkip = { onMarkOnboarding(HUBS_ONBOARDING_KEY, "skipped") },
                        icon = Icons.Outlined.Dashboard,
                        emptyDescription = noHubsYet,
                    )
                } else {
                    MutedText(noHubsYet)
                }
            },
        ) { list ->
            val visible = list.filter { !it.hidden }.sortedBy { it.position }
            val hidden = list.filter { it.hidden }
            if (visible.isEmpty()) {
                MutedText(HubCopy.ALL_HIDDEN.replace("{person}", name))
            } else {
                SectionCard { visible.forEach { h -> HubRow(h, repo, session) { onOpenHub(h.id) } } }
            }
            if (hidden.isNotEmpty()) {
                TextButton(onClick = { showHidden = !showHidden }) { Text(HubCopy.SHOW_HIDDEN) }
                if (showHidden) {
                    SectionCard {
                        hidden.forEach { h ->
                            RowItem(
                                title = h.title,
                                subtitle = "Hidden",
                                trailing = if (editable) {
                                    {
                                        TextButton(enabled = !offline && !writes.busy, onClick = {
                                            writes.run("Couldn't show this hub.", write = {
                                                repo.api.unhideHub(fid, h.id)
                                            }, onSuccess = { HubsRefresh.bump(HubRefreshKind.LAYOUT) })
                                        }) { Text(HubCopy.SHOW_THIS_HUB) }
                                    }
                                } else {
                                    null
                                },
                            )
                        }
                    }
                }
            }
        }
    }
    if (builder && memberId != null) {
        NewHubDialog(repo, fid, memberId, visible = newOpen, onDismiss = { newOpen = false }, onCreated = { hub ->
            newOpen = false
            if (session.onboarding[HUBS_ONBOARDING_KEY] == null) onMarkOnboarding(HUBS_ONBOARDING_KEY, "done")
            HubsRefresh.bump(HubRefreshKind.LAYOUT)
            onOpenHub(hub.id)
        },
            session = session,
        )
    }
}

/** One hub in a list — the canonical row for the Hubs screen and the person page. */
@Composable
fun HubRow(
    hub: HubSummaryOut, repo: DossierMDRepository? = null, session: Session? = null, onOpen: () -> Unit,
) {
    RowItem(title = hub.title, subtitle = hubSubtitle(hub), onClick = onOpen,
        trailing = if (repo != null && session != null) ({
            FavoriteHubButton(repo, session, hub.id, legacyRecordId = hub.record_id, memberId = hub.member_id)
        }) else null)
}

/** New hub: a name, blank or from a (server) template, optionally linked to one of the person's
 *  ongoing conditions. */
@Composable
fun NewHubDialog(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    onDismiss: () -> Unit,
    onCreated: (HubOut) -> Unit,
    session: Session,
    visible: Boolean = true,
) {
    val memory = rememberCreateFormMemory(repo, familyId, memberId)
    val writes = rememberCreateFormWrite(repo, familyId, memberId, memory = memory)
    val currentSession = rememberUpdatedState(session)
    val owner = rememberFeatureReadOwner(session, listOf("hub_builder"), listOf(familyId, memberId), live = true)
    LaunchedEffect(owner) { if (!owner.allowed) memory.clearForm() }
    var templateRetry by remember { mutableIntStateOf(0) }
    // TWIN: iOS NewHubDialog / web NewHubDialog only load options for an active form.
    val loadOptions = visible || writes.snapshot != null
    val templates by load(listOf(familyId, "hub-templates", templateRetry, loadOptions)) { if (loadOptions) repo.api.hubTemplates(familyId) else emptyList() }
    val records by featureLoad(session, emptyList(), listOf(familyId, memberId, "hub-conditions", loadOptions)) { if (loadOptions) repo.api.records(familyId, memberId) else emptyList() }
    // Read-safe: an optional link to a condition.
    val conditions = records?.getOrNull().orEmpty().filter { it.record_type == "condition" && it.ended_on == null }
    var title by memory.state("title") { "" }
    var templateKey by memory.state<String?>("template") { null }
    var recordId by memory.state<String?>("record") { null }
    val busy = writes.busy
    val body = newHubCreate(title, templateKey, recordId)
    var leaving by remember { mutableStateOf(false) }
    val close = { if (!busy) { if (writes.snapshot != null) leaving = true else onDismiss() } }
    if (leaving) com.dossiermd.ui.design.ConfirmDialog(
        title = "This save hasn't been confirmed. Leave this form?",
        body = "Your details stay here while this page is open. Check your saved history before starting a new entry.",
        confirmLabel = "Leave form", dismissLabel = "Keep editing",
        onConfirm = { leaving = false; onDismiss() }, onDismiss = { leaving = false })
    if (visible && owner.allowed) FormDialog(
        onDismissRequest = close,
        confirmButton = {
            Button(enabled = body != null && !writes.editsLocked && !OfflineState.offline && !session.featureFlagsError, onClick = {
                body?.takeIf { owner.allowed && currentSession.value.canEdit && !currentSession.value.featureFlagsError }?.let { b ->
                    writes.runKeyed(repo, familyId, memberId, "hubs", b,
                        write = { frozen ->
                            owner.assertCurrent()
                            repo.api.createHub(frozen.owner.familyId, frozen.owner.subjectId, frozen.requestBody(), frozen.key).also { owner.assertCurrent() }
                        },
                        onSuccess = { saved -> memory.clearForm(); onCreated(saved) })
                }
            }) { Text("Create") }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = close) { Text(HubCopy.CANCEL) } },
        title = { Text(HubCopy.NEW_HUB) },
        text = {
            Column(
                Modifier.heightIn(max = 480.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    enabled = !writes.editsLocked,
                    value = title,
                    onValueChange = { title = it.take(120) },
                    label = { Text("Name") },
                    placeholder = { Text("e.g. My energy") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                SectionLabel(HubCopy.START_FROM_TEMPLATE)
                ListState(templates, empty = HubCopy.NO_TEMPLATES,
                    loadingContent = { MutedText(HubCopy.LOADING_TEMPLATES) },
                    errorContent = { MutedText(HubCopy.TEMPLATES_READ_ERROR); TextButton(onClick = { templateRetry++ }) { Text("Try again") } },
                ) { list ->
                    ChipRow(listOf("" to "Blank") + list.map { it.key to it.label }, templateKey ?: "", wrap = true, enabled = !writes.editsLocked) {
                        templateKey = it.ifBlank { null }
                    }
                }
                if (conditions.isNotEmpty()) {
                    SectionLabel("Link to a condition (optional)")
                    ChipRow(listOf("" to "None") + conditions.map { it.id to it.title }, recordId ?: "", wrap = true, enabled = !writes.editsLocked) {
                        recordId = it.ifBlank { null }
                    }
                }
                // A template's default hub title (`HubTemplateOut.title`) is used when Name is blank.
                val templateTitle = templates?.getOrNull()?.firstOrNull { it.key == templateKey }?.title
                MutedText(
                    when {
                        templateKey == null -> HubCopy.BLANK_HUB_BODY
                        title.isBlank() && templateTitle != null ->
                            HubCopy.TEMPLATE_DEFAULT_NAME.replace("{title}", templateTitle) + " " + HubCopy.TEMPLATE_BODY
                        else -> HubCopy.TEMPLATE_BODY
                    },
                )
                if (OfflineState.offline) MutedText(HubCopy.OFFLINE)
                FeatureAvailabilityNotice(session)
                FormActionMessage(error = writes.error, blockedReason = networkFormBlockReason(OfflineState.offline),
                    onRetry = if (writes.canRetry) writes::retry else null, retryEnabled = !writes.busy, failureRevision = writes.failureRevision,
                    onStartNewAfterReview = if (writes.phase == WritePhase.PARKED) writes::startNewAfterReview else null)
            }
        },
    )
}

/** The Hubs section on a person's page: their visible hubs, "All hubs", and New hub. [hubs] is the
 *  caller's single fetch (it also drives the record rows' "Open … →" links). */
@Composable
fun PersonHubsSection(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    hubs: Result<List<HubSummaryOut>>?,
    editable: Boolean,
    builderEnabled: Boolean,
    onOpenHub: (String) -> Unit,
    onOpenAll: () -> Unit,
    memberName: String = "this person",
    session: Session,
) {
    var newOpen by remember { mutableStateOf(false) }
    SectionCard("Hubs", action = { TextButton(onClick = onOpenAll) { Text("All hubs") } }) {
        ListState(hubs, empty = "", emptyContent = { MutedText(hubEmptyListMessage(memberName, editable, builderEnabled)) }) { list ->
            val visible = list.filter { !it.hidden }.sortedBy { it.position }
            if (visible.isEmpty()) MutedText(HubCopy.ALL_HIDDEN.replace("{person}", memberName))
            visible.take(5).forEach { h -> HubRow(h) { onOpenHub(h.id) } }
        }
        if (editable && builderEnabled) {
            OutlinedButton(enabled = !OfflineState.offline, onClick = { newOpen = true }, modifier = Modifier.fillMaxWidth()) {
                Text(HubCopy.NEW_HUB)
            }
            if (OfflineState.offline) MutedText(HubCopy.OFFLINE)
        }
    }
    if (editable && builderEnabled) {
        NewHubDialog(repo, familyId, memberId, visible = newOpen, onDismiss = { newOpen = false }, onCreated = { h ->
            newOpen = false
            HubsRefresh.bump(HubRefreshKind.LAYOUT)
            onOpenHub(h.id)
        },
            session = session,
        )
    }
}

/** Existing `condition/<recordId>` deep links (record rows on older builds, check-in reminders) name
 *  a condition RECORD; its hub is matched server-side now, so resolve and hand over. */
@Composable
fun ConditionHubRedirect(
    repo: DossierMDRepository,
    session: Session,
    recordId: String,
    onResolved: (String) -> Unit,
) {
    val fid = session.activeFamilyId
    var retry by remember { mutableIntStateOf(0) }
    var retryPending by remember { mutableStateOf(false) }
    val recordsOwner = rememberFeatureReadOwner(session, emptyList(), recordId)
    val records by key(fid, recordId) { featureLoad(session, emptyList(), listOf(fid, recordId, retry)) {
        if (OfflineState.offline) repo.api.records(fid) else readFamilyRecords(repo, fid, recordsOwner)
    } }
    val record = records?.getOrNull()?.firstOrNull { it.id == recordId }
    val hubs by key(fid, record?.member_id) { load(listOf(fid, record?.member_id, retry, "redirect-hubs")) {
        record?.member_id?.let { repo.api.memberHubs(fid, it) }
    } }
    LaunchedEffect(records, hubs) { if (records != null && hubs != null) retryPending = false }
    val target = hubs?.getOrNull()?.let { hubForRecord(it, recordId) }
    LaunchedEffect(target?.id) { target?.let { onResolved(it.id) } }
    ScreenColumn("Condition hub") {
        when {
            retryPending || records == null -> CenteredLoader()
            records?.isFailure == true || hubs?.isFailure == true -> ListReadError(
                title = "Couldn't load this hub",
                description = "Nothing has been lost — try reading it again.",
                error = records?.exceptionOrNull() ?: hubs!!.exceptionOrNull()!!,
                attemptedAt = null,
                onRetry = { if (!retryPending) { retryPending = true; retry++ } },
            )
            record == null -> MutedText("That record wasn't found.")
            hubs == null -> CenteredLoader()
            target == null -> MutedText("No hub is available for this condition yet.")
            else -> CenteredLoader()
        }
    }
}
