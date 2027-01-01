package com.dossiermd.ui

import com.dossiermd.data.careProviderHistory
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Call
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.MailOutline
import androidx.compose.material.icons.outlined.MedicalServices
import androidx.compose.material.icons.outlined.Place
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.SideEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.CareProviderCreate
import com.dossiermd.data.CareProviderOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.PillShape
import com.dossiermd.ui.theme.Space
import kotlinx.coroutines.CancellationException

private const val CARE_TEAM_LIST_FRAME_TAG = "care-team-list-frame"
private const val CARE_TEAM_LOADING_BODY_TAG = "care-team-loading-body"
private const val CARE_TEAM_LOADING_SECTION_TAG = "care-team-loading-section"
private const val CARE_TEAM_LOADING_ROW_TAG = "care-team-loading-row"
private const val CARE_TEAM_LOADING_COPY_TAG = "care-team-loading-copy"
private const val CARE_TEAM_LOADING_TITLE_TAG = "care-team-loading-title"
private const val CARE_TEAM_LOADING_SUBTITLE_TAG = "care-team-loading-subtitle"
private const val CARE_TEAM_CONTENT_BODY_TAG = "care-team-content-body"

private suspend fun <T> careTeamOwnedRequest(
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

/**
 * Care team directory (mirrors the web CareTeamPage) — doctors, clinics, pharmacies.
 * Name + specialty + contact are Tier-1 (a specialty is a condition-class
 * discriminator), so the specialty grouping below happens client-side over the
 * decrypted list; the server cannot group or filter for us by design.
 */
@Composable
fun CareTeamScreen(
    repo: DossierMDRepository,
    session: Session,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session)
    key(
        repo,
        session.me.id,
        fid,
        session.selfMemberId,
        session.role,
        editable,
    ) {
        CareTeamAuthorizationOwner(repo, session)
    }
}

@Composable
private fun CareTeamAuthorizationOwner(
    repo: DossierMDRepository,
    session: Session,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn(
            "Care team",
            eyebrow = "Records",
            intro = "Everyone involved in this family's care, grouped by specialty.",
        ) {
            ListReadError(
                title = "Could not load care team",
                description = "The care team is unavailable right now. No provider details were changed.",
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
        val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
            val rejected = OfflinePolicy.isSessionRejected(error)
            if (rejected && authorizationGeneration == claimedGeneration) {
                authorizationFailure = error to System.currentTimeMillis()
            }
            rejected
        }
        CareTeamContent(
            repo = repo,
            session = session,
            authorizationGeneration = claimedGeneration,
            onAuthorizationError = rejectIfUnauthorized,
        )
    }
}

@Composable
private fun CareTeamContent(
    repo: DossierMDRepository,
    session: Session,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session)

    var refresh by remember { mutableStateOf(0) }
    var addOpen by remember { mutableStateOf(false) }
    var editing by remember { mutableStateOf<CareProviderOut?>(null) }
    var selectedProviderId by rememberSaveable(
        repo,
        session.me.id,
        fid,
        session.selfMemberId,
        session.role,
        editable,
        authorizationGeneration,
    ) { mutableStateOf<String?>(null) }
    var confirmDelete by remember { mutableStateOf<CareProviderOut?>(null) }
    val members by load(fid) {
        careTeamOwnedRequest(onAuthorizationError) { repo.api.members(fid) }
    }
    val providerWindow by load(fid to refresh) {
        careTeamOwnedRequest(onAuthorizationError) { repo.api.careProviderHistory(fid) }
    }
    // Every page read so far, plus "Load more".
    val providerHistory = rememberHistoryContinuation(providerWindow?.getOrNull(), { it.id }) { cursor ->
        careTeamOwnedRequest(onAuthorizationError) { repo.api.careProviderHistory(fid, cursor = cursor) }
    }
    val providers = providerWindow?.map { providerHistory.items ?: it.items }
    // Decrypted records power the "conditions this provider treats" links.
    val records by featureLoad(session, emptyList(),fid) {
        careTeamOwnedRequest(onAuthorizationError) { readRecordsOrSaved(repo.api, fid, null).rows }
    }
    // Read-safe: people's names and the picker; a failed roster only drops names.
    val memberList = members?.getOrNull().orEmpty()
    // Read-safe: titles for linked conditions; the provider list has its own read state.
    val conditions = records?.getOrNull().orEmpty().filter { it.record_type == "condition" }
    fun memberName(id: String?): String? = memberList.firstOrNull { it.id == id }?.display_name
    fun conditionTitle(id: String): String? = conditions.firstOrNull { it.id == id }?.title

    val providerList = providers?.getOrNull()
    val selectedProvider = providerList?.firstOrNull { it.id == selectedProviderId }
    SideEffect {
        if (providers?.isSuccess == true && selectedProviderId != selectedProvider?.id) {
            selectedProviderId = null
        }
    }
    val twoPane = isTwoPane()

    val directory: @Composable () -> Unit = {
        ScreenColumn(
            "Care team",
            eyebrow = "Records",
            intro = "Everyone involved in this family's care, grouped by specialty.",
            // Pinned, so the one add is on screen whether the directory is empty or four
            // specialties long; it was a text link under the list, off the phone frame entirely.
            // Gated on a successful read: offering "Add provider" over a failed one implies the
            // directory is empty when we simply could not read it.
            footer = if (editable && providers?.isSuccess == true) ({
                Button(
                    onClick = { addOpen = true },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                ) { Text("Add provider") }
            }) else null,
        ) {
            Box(Modifier.fillMaxWidth().testTag(CARE_TEAM_LIST_FRAME_TAG)) {
                ListState(
                    providers,
                    empty = "",
                    emptyContent = {
                        Column(Modifier.fillMaxWidth().testTag(CARE_TEAM_CONTENT_BODY_TAG)) {
                            // The pinned footer carries the one "Add provider".
                            BlurredPreview(
                                icon = Icons.Outlined.MedicalServices,
                                title = "No providers yet",
                                description = "Add your GP, specialists and pharmacy so contact details are " +
                                    "always at hand — and shareable in an emergency.",
                                sample = SampleKind.LIST,
                            )
                        }
                    },
                    loadingContent = {
                        CareTeamListSkeleton(semanticsCurrent = providers == null)
                    },
                    errorContent = { error ->
                        ListReadError(
                            title = "Could not load care team",
                            description = "The care team is unavailable right now. No provider details were changed.",
                            error = error,
                            attemptedAt = null,
                            onRetry = { refresh++ },
                        )
                    },
                    animateLoadingTransition = true,
                ) { list ->
                    Column(
                        Modifier.fillMaxWidth().testTag(CARE_TEAM_CONTENT_BODY_TAG),
                        verticalArrangement = Arrangement.spacedBy(Space.cardGap),
                    ) {
                        // Group by specialty (client-side — Tier-1). Un-specialised entries last.
                        val groups = LinkedHashMap<String, MutableList<CareProviderOut>>()
                        for (provider in list) {
                            val specialty = provider.specialty?.trim()
                                .takeUnless { it.isNullOrBlank() } ?: "Other"
                            groups.getOrPut(specialty) { mutableListOf() }.add(provider)
                        }
                        val ordered = groups.entries.sortedWith(
                            compareBy({ it.key == "Other" }, { it.key.lowercase() }),
                        )
                        RecordListBody(ordered.map { (specialty, group) ->
                            RecordSection(specialty, group.map { provider ->
                                RecordRow(
                                    provider.name,
                                    listOfNotNull(
                                        provider.address?.takeIf { it.isNotBlank() },
                                        memberName(provider.member_id),
                                    ).joinToString(" · ").ifBlank { provider.phone },
                                    trail = if (provider.isEmergencyContact) RowTrail.Tag("Emergency contact", Tone.TEAL) else null,
                                    onClick = { selectedProviderId = provider.id },
                                    selected = if (twoPane) selectedProviderId == provider.id else null,
                                )
                            })
                        })
                        HistoryContinuation(providerHistory)
                    }
                }
            }
        }
    }

    val detail: @Composable () -> Unit = {
        val provider = selectedProvider
        if (provider == null) {
            CentredState {
                Text("Select a provider", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            key(provider.id) {
                CareProviderDetail(
                    provider = provider,
                    memberName = memberName(provider.member_id),
                    conditionTitles = provider.record_ids.orEmpty().mapNotNull(::conditionTitle),
                    editable = editable,
                    onBack = if (twoPane) null else ({ selectedProviderId = null }),
                    onEdit = { editing = provider },
                    onRemove = { confirmDelete = provider },
                )
            }
        }
    }

    when {
        twoPane -> ListDetailLayout(list = directory, detail = detail)
        selectedProvider != null -> detail()
        else -> directory()
    }

    val actionOwner = listOf(
        repo,
        session.me.id,
        fid,
        session.selfMemberId,
        session.role,
        editable,
        authorizationGeneration,
    )
    // TWIN: web separate create/edit dialogs / iOS retained create owner plus edit sheet.
    val createMemory = rememberCreateFormMemory(repo, fid, actionOwner)
    val providerWrite = rememberCreateFormWrite(repo, fid, actionOwner, memory = createMemory)
    val removeWrite = rememberFormWrite(listOf(actionOwner, "remove", confirmDelete?.id))
    ProviderDialog(
        existing = null,
        members = memberList,
        conditions = conditions,
        busy = providerWrite.busy, error = providerWrite.error,
        createWrite = providerWrite, visible = addOpen, memory = createMemory,
        onDismiss = { if (!providerWrite.busy) addOpen = false },
        onSave = { body ->
            providerWrite.runKeyed(repo, fid, "", "care-providers", body,
                write = { frozen -> repo.api.createCareProvider(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                onSuccess = { createMemory.clearForm(); addOpen = false; refresh++ })
        },
    )
    editing?.let { target ->
        key(target.id) {
            val editWrite = rememberFormWrite(listOf(actionOwner, target.id))
            ProviderDialog(
                existing = target,
                members = memberList,
                conditions = conditions,
                busy = editWrite.busy, error = editWrite.error,
                onDismiss = { if (!editWrite.busy) editing = null },
                onSave = { body ->
                    editWrite.run("Could not save this provider. Your details are still here.",
                        write = { careTeamOwnedRequest(onAuthorizationError) { repo.api.updateCareProvider(fid, target.id, body) } },
                        onSuccess = { editing = null; refresh++ })
                },
            )
        }
    }

    confirmDelete?.let { p ->
        ConfirmDialog(
            title = "Remove this provider?",
            body = "${p.name} will be removed from your care team.",
            confirmLabel = "Remove",
            destructive = true,
            busy = removeWrite.busy,
            error = removeWrite.error,
            onDismiss = { if (!removeWrite.busy) { confirmDelete = null; removeWrite.clear() } },
            onConfirm = {
                removeWrite.run("Could not remove this provider. Try again.",
                    write = {
                        careTeamOwnedRequest(onAuthorizationError) {
                            repo.api.deleteCareProvider(fid, p.id)
                        }
                    },
                    onSuccess = {
                        confirmDelete = null
                        if (selectedProviderId == p.id) selectedProviderId = null
                        refresh++
                    })
            },
        )
    }
}

@Composable
private fun CareProviderDetail(
    provider: CareProviderOut,
    memberName: String?,
    conditionTitles: List<String>,
    editable: Boolean,
    onBack: (() -> Unit)?,
    onEdit: () -> Unit,
    onRemove: () -> Unit,
) {
    val context = LocalContext.current
    val contactAction = remember(provider.id) { ExternalActivityAction("phone or email app") }
    if (onBack != null) BackHandler(onBack = onBack)

    ScreenColumn(
        "Care team",
        eyebrow = "Records",
        intro = "Everyone involved in this family's care, grouped by specialty.",
        onBack = onBack,
    ) {
        contactAction.error?.let { WriteError(it) }
        SectionCard("Contact & details") {
            Row(
                Modifier.fillMaxWidth().padding(vertical = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalAlignment = Alignment.Top,
            ) {
                GeneratedCircle(provider.name, 36.dp, provider = true)
                Column(Modifier.weight(1f)) {
                    Text(
                        provider.name,
                        style = MaterialTheme.typography.bodyLarge,
                        fontWeight = FontWeight.Medium,
                    )
                    provider.phone?.takeIf { it.isNotBlank() }?.let { phone ->
                        ContactLine(Icons.Outlined.Call, phone) {
                            contactAction.launch {
                                context.startActivity(
                                    android.content.Intent(
                                        android.content.Intent.ACTION_DIAL,
                                        android.net.Uri.parse("tel:$phone"),
                                    ),
                                )
                            }
                        }
                    }
                    provider.email?.takeIf { it.isNotBlank() }?.let { email ->
                        ContactLine(Icons.Outlined.MailOutline, email) {
                            contactAction.launch {
                                context.startActivity(
                                    android.content.Intent(
                                        android.content.Intent.ACTION_SENDTO,
                                        android.net.Uri.parse("mailto:$email"),
                                    ),
                                )
                            }
                        }
                    }
                    provider.address?.takeIf { it.isNotBlank() }?.let { address ->
                        ContactLine(Icons.Outlined.Place, address, onClick = null)
                    }
                    if (provider.isEmergencyContact) MutedText("Emergency contact")
                    memberName?.let {
                        MutedText(listOfNotNull("For $it", provider.contact_relationship
                            ?.takeIf { r -> provider.isEmergencyContact && r.isNotBlank() }).joinToString(" · "))
                    }
                    if (conditionTitles.isNotEmpty()) {
                        MutedText("Treats ${conditionTitles.joinToString(" · ")}")
                    }
                    provider.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
                }
                if (editable) {
                    IconButton(onClick = onEdit) {
                        Icon(Icons.Outlined.Edit, contentDescription = "Edit ${provider.name}")
                    }
                    IconButton(onClick = onRemove) {
                        Icon(Icons.Outlined.Close, contentDescription = "Remove ${provider.name}")
                    }
                }
            }
        }
    }
}

@Composable
private fun CareTeamListSkeleton(semanticsCurrent: Boolean) {
    val sections = listOf(
        listOf(.78f, .62f, .84f, .58f, .71f, .66f) to .44f,
        listOf(.46f, .38f, .52f, .34f, .44f, .40f) to .36f,
    )
    val fill = MaterialTheme.colorScheme.surfaceVariant
    Column(
        Modifier
            .fillMaxWidth()
            .testTag(CARE_TEAM_LOADING_BODY_TAG)
            .semantics {
                if (semanticsCurrent) contentDescription = "Loading care team"
            },
        verticalArrangement = Arrangement.spacedBy(Space.cardGap),
    ) {
        sections.forEach { (titleWidths, subtitleWidth) ->
            Card(
                modifier = Modifier
                    .fillMaxWidth()
                    .testTag(CARE_TEAM_LOADING_SECTION_TAG),
                shape = CardShape,
                colors = CardDefaults.cardColors(
                    containerColor = MaterialTheme.colorScheme.surface,
                ),
                border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
            ) {
                Column(
                    Modifier.padding(
                        horizontal = Space.cardPaddingH,
                        vertical = Space.cardPaddingV,
                    ),
                    verticalArrangement = Arrangement.spacedBy(Space.rowGap),
                ) {
                    titleWidths.forEach { titleWidth ->
                        Column(
                            Modifier
                                .fillMaxWidth()
                                .height(Space.hitTarget)
                                .testTag(CARE_TEAM_LOADING_ROW_TAG),
                            verticalArrangement = Arrangement.Center,
                        ) {
                            Column(
                                Modifier
                                    .fillMaxWidth()
                                    .testTag(CARE_TEAM_LOADING_COPY_TAG),
                                verticalArrangement = Arrangement.spacedBy(6.dp),
                            ) {
                                Box(
                                    Modifier
                                        .fillMaxWidth(titleWidth)
                                        .height(12.dp)
                                        .background(fill, PillShape)
                                        .testTag(CARE_TEAM_LOADING_TITLE_TAG),
                                )
                                Box(
                                    Modifier
                                        .fillMaxWidth(subtitleWidth)
                                        .height(9.dp)
                                        .alpha(.6f)
                                        .background(fill, PillShape)
                                        .testTag(CARE_TEAM_LOADING_SUBTITLE_TAG),
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}

/** Icon + text contact line; tappable when [onClick] is set (dial / email intents). */
@Composable
private fun ContactLine(
    icon: androidx.compose.ui.graphics.vector.ImageVector,
    text: String,
    onClick: (() -> Unit)?,
) {
    Row(
        modifier = (if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
            .padding(vertical = 2.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(
            icon,
            contentDescription = null,
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.size(14.dp),
        )
        Text(
            text,
            style = MaterialTheme.typography.bodySmall,
            color = if (onClick != null) {
                MaterialTheme.colorScheme.primary
            } else {
                MaterialTheme.colorScheme.onSurfaceVariant
            },
        )
    }
}

@Composable
private fun ProviderDialog(
    existing: CareProviderOut?,
    members: List<MemberDto>,
    conditions: List<RecordOut>,
    onDismiss: () -> Unit,
    onSave: (CareProviderCreate) -> Unit,
    busy: Boolean = false,
    error: String? = null,
    createWrite: FormWriteState? = null,
    visible: Boolean = true,
    memory: CreateFormMemory? = null,
) {
    var name by rememberField(memory, "name") { existing?.name ?: "" }
    var specialty by rememberField(memory, "specialty") { existing?.specialty ?: "" }
    var phone by rememberField(memory, "phone") { existing?.phone ?: "" }
    var email by rememberField(memory, "email") { existing?.email ?: "" }
    var address by rememberField(memory, "address") { existing?.address ?: "" }
    var notes by rememberField(memory, "notes") { existing?.notes ?: "" }
    var memberId by rememberField(memory, "memberId") { existing?.member_id ?: "" }
    var recordIds by rememberField(memory, "recordIds") { existing?.record_ids.orEmpty().toSet() }
    var emergency by rememberField(memory, "emergency") { existing?.isEmergencyContact == true }
    var relationship by rememberField(memory, "relationship") { existing?.contact_relationship ?: "" }
    val contactReady = !emergency || (memberId.isNotEmpty() && name.isNotBlank() && phone.isNotBlank())
    val valid = name.trim().isNotBlank() && contactReady

    // On UPDATE the server pops empty values, so "" (not null) clears an optional field.
    fun opt(v: String): String? = v.trim().ifBlank { if (existing != null) "" else null }

    val locked = createWrite?.editsLocked ?: busy
    val close = leaveGuard(createWrite, busy = busy, onDismiss = onDismiss)
    if (visible) FormSheet(
        write = createWrite, page = true, busy = busy, onDiscard = { memory?.resetFields() },
        onDismissRequest = close,
        confirmButton = {
            Button(
                enabled = valid && !locked,
                onClick = {
                    val contact = emergencyContactChange(existing?.providerRoles, existing != null, emergency, relationship)
                    onSave(
                        CareProviderCreate(
                            // opt() (not ifBlank{null}) so an EDIT back to "Whole family" sends
                            // "" — Gson drops null, so null can never clear a value on PATCH.
                            member_id = opt(memberId),
                            name = name.trim(),
                            specialty = opt(specialty),
                            phone = opt(phone),
                            email = opt(email),
                            address = opt(address),
                            notes = opt(notes),
                            record_ids = recordIds.toList(),
                            roles = contact.roles,
                            contact_relationship = contact.relationship,
                        ),
                    )
                },
            ) { Text(if (busy) "Saving…" else if (existing != null) "Save changes" else "Add provider") }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = close) { Text("Cancel") } },
        title = { Text(if (existing != null) "Edit provider" else "Add a provider") },
        text = {
            Column(
                Modifier.verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                FormActionMessage(error = error, blockedReason = if (createWrite != null) networkFormBlockReason(OfflineState.offline) else null,
                    onRetry = createWrite?.takeIf { it.canRetry }?.let { { it.retry() } }, retryEnabled = !busy,
                    failureRevision = createWrite?.failureRevision ?: 0,
                    onStartNewAfterReview = createWrite?.takeIf { it.phase == WritePhase.PARKED }?.let { { it.startNewAfterReview() } })
                MutedText(
                    "A doctor, clinic or pharmacy, or someone to call in an emergency. " +
                        "Your medical data is encrypted with a key unique to your family.",
                )
                OutlinedTextField(
                    value = name,
                    onValueChange = { if (!locked) name = it },
                    label = { Text("Name") },
                    placeholder = { Text("e.g. Dr Elena Marsh, Greenway Pharmacy") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                enabled = !locked,)
                ToggleRow(
                    "Emergency contact", emergency, enabled = !locked,
                    subtitle = "Show their name and phone number on the person's emergency card.",
                ) { if (!locked) emergency = it }
                if (emergency) field(relationship, "Relationship (optional)", enabled = !locked) { if (!locked) relationship = it.take(100) }
                if (!contactReady) MutedText(EMERGENCY_CONTACT_NEEDS)
                field(specialty, "Specialty (optional)", enabled = !locked) { if (!locked) specialty = it }
                MutedText("Mainly for")
                ChipRow(
                    listOf("" to "Whole family") + personOptions(members),
                    memberId,
                enabled = !locked,) { if (!locked) memberId = it }
                field(phone, if (emergency) "Phone" else "Phone (optional)", enabled = !locked) { if (!locked) phone = it }
                field(email, "Email (optional)", enabled = !locked) { if (!locked) email = it }
                field(address, "Address (optional)", enabled = !locked) { if (!locked) address = it }
                OutlinedTextField(
                    value = notes,
                    onValueChange = { if (!locked) notes = it },
                    label = { Text("Notes (optional — clinic hours, who to ask for)") },
                    modifier = Modifier.fillMaxWidth(),
                enabled = !locked,)
                if (conditions.isNotEmpty()) {
                    MutedText("Linked conditions (optional) — the conditions this provider treats.")
                    val changed = com.dossiermd.ui.design.LocalFormChanged.current
                    conditions.forEach { r ->
                        val checked = r.id in recordIds
                        // toggleable on the ROW merges the semantics so TalkBack reads
                        // "<title>, checkbox, not checked" (the web <label> equivalent).
                        Row(
                            modifier = Modifier.toggleable(
                                value = checked,
                                enabled = !locked,
                                role = Role.Checkbox,
                                onValueChange = { on ->
                                    changed()
                                    if (!locked) recordIds = if (on) recordIds + r.id else recordIds - r.id
                                },
                            ),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Checkbox(checked = checked, onCheckedChange = null, enabled = !locked)
                            val owner = members.firstOrNull { it.id == r.member_id }?.display_name
                            Text(
                                if (members.size > 1 && owner != null) "${r.title} — $owner" else r.title,
                                style = MaterialTheme.typography.bodyMedium,
                            )
                        }
                    }
                }
            }
        },
    )
}
