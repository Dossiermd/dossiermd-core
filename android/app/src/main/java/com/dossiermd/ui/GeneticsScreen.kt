package com.dossiermd.ui

import com.dossiermd.data.geneticVariantHistory
import com.dossiermd.data.CollectedHistory
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Biotech
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Edit
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.GeneticVariantCreate
import com.dossiermd.data.GeneticVariantOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.LocalScreenTrailing
import com.dossiermd.ui.design.PersonMenuAction
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RetainedDataBanner
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.ConfirmDialog
import com.dossiermd.ui.design.isTwoPane
import kotlinx.coroutines.CancellationException

// Shared genetics presentation helpers. TWIN: web/src/lib/genetics.ts
// (CLASSIFICATIONS / ZYGOSITIES / classificationTone). Genetics data is Tier-2 by
// default and never leaves the owner's device except via their own portable archive.

/** ACMG 5-tier classification suggestions (free text is still allowed). */
val CLASSIFICATIONS = listOf(
    "Pathogenic",
    "Likely pathogenic",
    "Uncertain significance",
    "Likely benign",
    "Benign",
)

val ZYGOSITIES = listOf("Heterozygous", "Homozygous", "Hemizygous", "Compound heterozygous")

/** Tone for a classification chip — pathogenic reads as concern, benign as reassuring.
 *  Matching on a lowercased prefix so free-text variants still colour sensibly. */
fun classificationTone(classification: String?): Tone {
    val c = (classification ?: "").lowercase()
    return when {
        c.startsWith("pathogenic") -> Tone.CLAY
        c.startsWith("likely pathogenic") -> Tone.OCHRE
        c.contains("uncertain") -> Tone.MUTED
        c.contains("benign") -> Tone.SAGE
        else -> Tone.MUTED
    }
}

private fun geneticsIntro(member: MemberDto? = null): String =
    member?.let { "Genetic test results for ${it.display_name}." }
        ?: "Structured genetic test results."

/**
 * Structured genetics — variant-level results (gene, classification, zygosity). The most
 * identifying data class in the app: everything clinical is encrypted, variants are Tier-2
 * by default (no agent/report/share path reads them), and they leave your device only via
 * your own portable archive. Person-scoped via the top-bar person switcher ([ActivePerson]).
 */
@Composable
fun GeneticsScreen(
    repo: DossierMDRepository,
    session: Session,
    // Genetics places its own chip, so the shell's two menu actions are threaded
    // through it the same way MainShell builds them for its own chip — one menu everywhere.
    onManagePeople: () -> Unit = {},
    onAddPerson: (() -> Unit)? = null,
) {
    val editable = canEdit(session)
    key(
        repo,
        session.me.id,
        session.activeFamilyId,
        session.selfMemberId,
        session.role,
        editable,
    ) {
        GeneticsAuthorizationOwner(repo, session, onManagePeople, onAddPerson)
    }
}

private suspend fun <T> geneticsOwnedRequest(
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
private fun GeneticsAuthorizationOwner(
    repo: DossierMDRepository,
    session: Session,
    onManagePeople: () -> Unit = {},
    onAddPerson: (() -> Unit)? = null,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val requestGeneration = authorizationGeneration
    val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
        val rejected = OfflinePolicy.isSessionRejected(error)
        if (rejected && requestGeneration == authorizationGeneration) {
            authorizationFailure = error to System.currentTimeMillis()
            authorizationGeneration++
        }
        rejected
    }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn(
            "Genetics",
            eyebrow = "Records",
            intro = geneticsIntro(),
        ) {
            GeneticsPrivacyNote()
            ListReadError(
                "Could not load genetic variants",
                "Access to these genetic variants was rejected. Retry before showing protected health data again.",
                rejection.first,
                rejection.second,
            ) { authorizationFailure = null }
        }
    } else {
        key(authorizationGeneration) {
            GeneticsAccountContent(
                repo = repo,
                session = session,
                authorizationGeneration = authorizationGeneration,
                onAuthorizationError = rejectIfUnauthorized,
                onManagePeople = onManagePeople,
                onAddPerson = onAddPerson,
            )
        }
    }
}

@Composable
private fun GeneticsAccountContent(
    repo: DossierMDRepository,
    session: Session,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
    onManagePeople: () -> Unit = {},
    onAddPerson: (() -> Unit)? = null,
) {
    val fid = session.activeFamilyId
    var memberRetry by remember { mutableStateOf(0) }
    val membersState = scopedRead(
        identity = listOf(repo, session.me.id, fid, authorizationGeneration, "genetics-members"),
        refresh = listOf(MembersRefresh.version, memberRetry),
    ) { geneticsOwnedRequest(onAuthorizationError) { repo.api.members(fid) } }
    val memberList = membersState.data
    val activePersonId = ActivePerson.memberId
    val requested = activePersonId ?: session.selfMemberId
    val member = memberList?.firstOrNull { it.id == requested }
        ?: memberList?.firstOrNull { it.is_self }
        ?: memberList?.firstOrNull()

    if (member != null) {
        key(activePersonId, member.id, canEdit(session)) {
            GeneticsPersonAuthorizationOwner(
                repo = repo,
                session = session,
                memberList = memberList.orEmpty(),
                member = member,
                onManagePeople = onManagePeople,
                onAddPerson = onAddPerson,
            )
        }
        return
    }

    ScreenColumn(
        "Genetics",
        eyebrow = "Records",
        intro = geneticsIntro(),
    ) {
        GeneticsPrivacyNote()
        when {
            membersState.loading -> ListReadLoading("Loading people")
            membersState.error != null -> ListReadError(
                "Could not load people",
                "Genetic variants cannot be shown until the people in this household can be read.",
                membersState.error,
                membersState.attemptedAt,
            ) { memberRetry++ }
            else -> MutedText("Add a person to start tracking.")
        }
    }
}

@Composable
private fun GeneticsPersonAuthorizationOwner(
    repo: DossierMDRepository,
    session: Session,
    memberList: List<MemberDto>,
    member: MemberDto,
    onManagePeople: () -> Unit = {},
    onAddPerson: (() -> Unit)? = null,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableStateOf(0) }
    val requestGeneration = authorizationGeneration
    val rejectIfUnauthorized: (Throwable) -> Boolean = { error ->
        val rejected = OfflinePolicy.isSessionRejected(error)
        if (rejected && requestGeneration == authorizationGeneration) {
            authorizationFailure = error to System.currentTimeMillis()
            authorizationGeneration++
        }
        rejected
    }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn(
            "Genetics",
            eyebrow = "Records",
            intro = geneticsIntro(member),
        ) {
            GeneticsPrivacyNote()
            ListReadError(
                "Could not load genetic variants",
                "Access to these genetic variants was rejected. Retry before showing protected health data again.",
                rejection.first,
                rejection.second,
            ) { authorizationFailure = null }
        }
    } else {
        key(authorizationGeneration) {
            GeneticsPersonContent(
                repo = repo,
                session = session,
                memberList = memberList,
                member = member,
                authorizationGeneration = authorizationGeneration,
                onAuthorizationError = rejectIfUnauthorized,
                onManagePeople = onManagePeople,
                onAddPerson = onAddPerson,
            )
        }
    }
}

@Composable
private fun GeneticsPersonContent(
    repo: DossierMDRepository,
    session: Session,
    memberList: List<MemberDto>,
    member: MemberDto,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
    onManagePeople: () -> Unit = {},
    onAddPerson: (() -> Unit)? = null,
) {
    val fid = session.activeFamilyId
    var refresh by remember { mutableStateOf(0) }
    val variantsState = featureScopedRead(session, listOf("genetics"),
        identity = listOf(
            repo,
            session.me.id,
            fid,
            member.id,
            authorizationGeneration,
            "genetic-variants",
        ),
        refresh = refresh,
        retainOnRefreshFailure = true,
    ) {
        geneticsOwnedRequest(onAuthorizationError) {
            repo.api.geneticVariantHistory(fid, member.id)
        }
    }
    GeneticsPersonReadContent(
        repo = repo,
        session = session,
        memberList = memberList,
        member = member,
        variantsState = variantsState,
        refresh = { refresh++ },
        authorizationGeneration = authorizationGeneration,
        onAuthorizationError = onAuthorizationError,
        onManagePeople = onManagePeople,
        onAddPerson = onAddPerson,
    )
}

@Composable
private fun GeneticsPersonReadContent(
    repo: DossierMDRepository,
    session: Session,
    memberList: List<MemberDto>,
    member: MemberDto,
    variantsState: ScopedReadState<CollectedHistory<GeneticVariantOut>>,
    refresh: () -> Unit,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
    onManagePeople: () -> Unit = {},
    onAddPerson: (() -> Unit)? = null,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session) // read-only viewers get no write affordances
    val memberId = member.id

    var addOpen by remember { mutableStateOf(false) }
    var editing by remember { mutableStateOf<GeneticVariantOut?>(null) }
    var confirmDelete by remember { mutableStateOf<GeneticVariantOut?>(null) }
    var selectedVariantId by rememberSaveable(
        repo,
        session.me.id,
        fid,
        memberId,
        session.role,
        editable,
        authorizationGeneration,
    ) { mutableStateOf<String?>(null) }
    // Every page read so far, plus "Load more".
    val history = rememberHistoryContinuation(variantsState.data, { it.id }) { cursor ->
        geneticsOwnedRequest(onAuthorizationError) { repo.api.geneticVariantHistory(fid, memberId, cursor = cursor) }
    }
    val variantList = history.items
    val selectedVariant = variantList?.firstOrNull { it.id == selectedVariantId }
    LaunchedEffect(variantList, variantsState.error, selectedVariantId) {
        if (
            selectedVariantId != null &&
            ((variantList != null && selectedVariant == null) ||
                (variantList == null && variantsState.error != null))
        ) {
            selectedVariantId = null
        }
    }
    val twoPane = isTwoPane()

    val list: @Composable () -> Unit = {
        // The chip rides the header's person slot rather than `trailing`, so it is pinned where
        // every other person-scoped screen has it instead of dropping beside the intro.
        CompositionLocalProvider(LocalScreenTrailing provides {
            PersonChip(repo, fid, memberList, member.id, actions = shellPersonMenuActions(onManagePeople, onAddPerson))
        }) {
        ScreenColumn(
            "Genetics",
            eyebrow = "Records",
            intro = geneticsIntro(member),
            // The variants come first (the drawing leads with the list), the add is a pinned
            // primary rather than a bare link, and the privacy copy has moved into the footnote
            // beside the classification disclaimer where the other standing caveats live.
            footer = if (editable) ({
                Button(
                    onClick = { addOpen = true },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                ) { Text("Add variant") }
            }) else null,
        ) {
            when {
                variantsState.data == null && variantsState.loading ->
                    ListReadLoading("Loading genetic variants")
                variantsState.data == null && variantsState.error != null -> ListReadError(
                    "Could not load genetic variants",
                    "The record could not be read. Try again to see the variants recorded for this person.",
                    variantsState.error,
                    variantsState.attemptedAt,
                ) { refresh() }
                variantsState.data != null -> {
                    if (variantsState.error != null && variantsState.succeededAt != null) {
                        RetainedDataBanner(
                            "Could not refresh variants. Last updated",
                            "Showing the last successful result for this person.",
                            variantsState.succeededAt,
                        ) { refresh() }
                    }
                    ListState(
                        Result.success(variantList.orEmpty()),
                        empty = "",
                        emptyContent = {
                            BlurredPreview(
                                icon = Icons.Outlined.Biotech,
                                title = "No variants recorded",
                                description = "Record variant-level results from a clinical panel or a " +
                                    "consumer test — gene, classification and zygosity — kept strictly private.",
                                sample = SampleKind.LIST,
                            )
                        },
                    ) { variants ->
                        RecordListBody(
                            listOf(
                                RecordSection(
                                    "Variants",
                                    variants.map { variant ->
                                        RecordRow(
                                            listOfNotNull(variant.gene, variant.variant)
                                                .joinToString(" "),
                                            listOfNotNull(variant.zygosity, variant.condition)
                                                .joinToString(" · "),
                                            variant.classification?.let {
                                                RowTrail.Tag(it, classificationTone(it))
                                            },
                                            onClick = {
                                                selectedVariantId = if (
                                                    !twoPane && selectedVariantId == variant.id
                                                ) null else variant.id
                                            },
                                            selected = if (twoPane) {
                                                selectedVariantId == variant.id
                                            } else {
                                                null
                                            },
                                        )
                                    },
                                ),
                            ),
                        )
                        HistoryContinuation(history)
                        if (!twoPane && selectedVariant != null) {
                            GeneticVariantDetailCard(
                                variant = selectedVariant,
                                editable = editable,
                                onEdit = { editing = selectedVariant },
                                onRemove = { confirmDelete = selectedVariant },
                            )
                        }
                    }
                }
            }

            GeneticsPrivacyNote()
            GeneticsDisclaimer()
        }
        }
    }

    val detail: @Composable () -> Unit = {
        val variant = selectedVariant
        if (variant == null) {
            CentredState {
                Text("Select a variant", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            key(variant.id) {
                ScreenColumn(
                    "Genetics",
                    eyebrow = "Records",
                    intro = geneticsIntro(member),
                ) {
                    GeneticVariantDetailCard(
                        variant = variant,
                        editable = editable,
                        onEdit = { editing = variant },
                        onRemove = { confirmDelete = variant },
                    )
                }
            }
        }
    }

    if (twoPane) {
        ListDetailLayout(list = list, detail = detail)
    } else {
        list()
    }

    val actionOwner = listOf(
        repo,
        session.me.id,
        fid,
        memberId,
        session.role,
        editable,
        authorizationGeneration,
    )
    // TWIN: web separate create/edit dialogs / iOS retained create owner plus edit sheet.
    val createMemory = rememberCreateFormMemory(repo, fid, actionOwner)
    val variantWrite = rememberCreateFormWrite(repo, fid, actionOwner, memory = createMemory)
    val removeWrite = rememberFormWrite(listOf(actionOwner, "remove", confirmDelete?.id))
    VariantDialog(
        existing = null,
        busy = variantWrite.busy, error = variantWrite.error,
        createWrite = variantWrite, visible = addOpen, memory = createMemory,
        onDismiss = { if (!variantWrite.busy) addOpen = false },
        onSave = { body ->
            variantWrite.runKeyed(repo, fid, memberId, "genetic-variants", body.copy(member_id = memberId),
                write = { frozen -> repo.api.createGeneticVariant(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                onSuccess = { createMemory.clearForm(); addOpen = false; refresh() })
        },
    )
    editing?.let { target ->
        key(target.id) {
            val editWrite = rememberFormWrite(listOf(actionOwner, target.id))
            VariantDialog(
                existing = target,
                busy = editWrite.busy, error = editWrite.error,
                onDismiss = { if (!editWrite.busy) editing = null },
                onSave = { body ->
                    editWrite.run("Could not save this variant. Your details are still here.",
                        write = { geneticsOwnedRequest(onAuthorizationError) { repo.api.updateGeneticVariant(fid, target.id, body.copy(member_id = target.member_id)) } },
                        onSuccess = { editing = null; refresh() })
                },
            )
        }
    }

    confirmDelete?.let { v ->
        ConfirmDialog(
            title = "Remove this variant?",
            body = "The ${v.gene} variant will be removed.",
            confirmLabel = "Remove",
            destructive = true,
            busy = removeWrite.busy,
            error = removeWrite.error,
            onDismiss = { if (!removeWrite.busy) { confirmDelete = null; removeWrite.clear() } },
            onConfirm = {
                removeWrite.run("Could not remove this variant. Try again.",
                    write = {
                        geneticsOwnedRequest(onAuthorizationError) {
                            repo.api.deleteGeneticVariant(fid, v.id)
                        }
                    },
                    onSuccess = {
                        confirmDelete = null
                        if (selectedVariantId == v.id) selectedVariantId = null
                        refresh()
                    })
            },
        )
    }
}

@Composable
private fun GeneticVariantDetailCard(
    variant: GeneticVariantOut,
    editable: Boolean,
    onEdit: () -> Unit,
    onRemove: () -> Unit,
) {
    SectionCard("Variant details") {
        Row(
            Modifier.fillMaxWidth().padding(vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.Top,
        ) {
            Column(
                Modifier.weight(1f),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Row(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        variant.gene,
                        style = MaterialTheme.typography.bodyLarge,
                        fontWeight = FontWeight.SemiBold,
                        fontFamily = FontFamily.Monospace,
                    )
                    variant.variant?.takeIf { it.isNotBlank() }?.let {
                        Text(
                            it,
                            style = MaterialTheme.typography.bodySmall,
                            fontFamily = FontFamily.Monospace,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    variant.classification?.takeIf { it.isNotBlank() }?.let {
                        ClassificationChip(it)
                    }
                    if (!variant.exclude_from_processing) {
                        Pill("Processing enabled", Tone.OCHRE)
                    }
                }
                MutedText(
                    listOfNotNull(
                        variant.zygosity?.takeIf { it.isNotBlank() },
                        variant.condition?.takeIf { it.isNotBlank() },
                        variant.lab?.takeIf { it.isNotBlank() },
                        variant.tested_on?.takeIf { it.isNotBlank() }
                            ?.let { "Tested ${fmtDate(it)}" },
                    ).joinToString(" · "),
                )
                variant.notes?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
            }
            if (editable) {
                IconButton(onClick = onEdit) {
                    Icon(Icons.Outlined.Edit, contentDescription = "Edit ${variant.gene}")
                }
                IconButton(onClick = onRemove) {
                    Icon(Icons.Outlined.Close, contentDescription = "Remove ${variant.gene}")
                }
            }
        }
    }
}

@Composable
private fun GeneticsDisclaimer() {
    MedicalDisclaimer(
        "A classification (e.g. \"pathogenic\") reflects a lab's interpretation at the time " +
            "of testing and can change. Discuss any genetic result with a clinician or genetic " +
            "counsellor.",
    )
}

@Composable
private fun GeneticsPrivacyNote() {
    // Privacy note — mirrors the web page's lock callout.
    SectionCard {
        Row(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.Top,
        ) {
            Icon(
                Icons.Outlined.Lock,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(top = 2.dp).size(14.dp),
            )
            MutedText(
                "Genetic results are the most identifying data you can store. They're " +
                    "encrypted, kept out of the assistant and any shared report by default, " +
                    "and never leave your device except in your own encrypted archive.",
            )
        }
    }
}

/** A classification pill, coloured by [classificationTone] (twin: web classificationTone). */
@Composable
fun ClassificationChip(text: String) {
    Pill(text, classificationTone(text))
}

/** A small tinted pill (rounded, tone-coloured). Local to the genetics/treatment surfaces. */
@Composable
fun Pill(text: String, tone: Tone) {
    Text(
        text,
        color = toneColor(tone),
        style = MaterialTheme.typography.labelSmall,
        fontWeight = FontWeight.SemiBold,
        modifier = Modifier
            .clip(RoundedCornerShape(50))
            .background(toneTint(tone))
            .padding(horizontal = 8.dp, vertical = 2.dp),
    )
}

@Composable
private fun VariantDialog(
    existing: GeneticVariantOut?,
    onDismiss: () -> Unit,
    onSave: (GeneticVariantCreate) -> Unit,
    busy: Boolean = false,
    error: String? = null,
    createWrite: FormWriteState? = null,
    visible: Boolean = true,
    memory: CreateFormMemory? = null,
) {
    var gene by remember(memory) { memory?.state("gene") { existing?.gene ?: "" } ?: mutableStateOf(existing?.gene ?: "") }
    var variant by remember(memory) { memory?.state("variant") { existing?.variant ?: "" } ?: mutableStateOf(existing?.variant ?: "") }
    var zygosity by remember(memory) { memory?.state("zygosity") { existing?.zygosity ?: "" } ?: mutableStateOf(existing?.zygosity ?: "") }
    var classification by remember(memory) { memory?.state("classification") { existing?.classification ?: "" } ?: mutableStateOf(existing?.classification ?: "") }
    var condition by remember(memory) { memory?.state("condition") { existing?.condition ?: "" } ?: mutableStateOf(existing?.condition ?: "") }
    var lab by remember(memory) { memory?.state("lab") { existing?.lab ?: "" } ?: mutableStateOf(existing?.lab ?: "") }
    var notes by remember(memory) { memory?.state("notes") { existing?.notes ?: "" } ?: mutableStateOf(existing?.notes ?: "") }
    var testedOn by remember(memory) { memory?.state("testedOn") { existing?.tested_on ?: "" } ?: mutableStateOf(existing?.tested_on ?: "") }
    // Off by default (recommended); when off the variant stays Tier-2.
    var allowProcessing by remember(memory) { memory?.state("allowProcessing") { existing != null && !existing.exclude_from_processing } ?: mutableStateOf(existing != null && !existing.exclude_from_processing) }
    val valid = gene.trim().isNotBlank()

    // On UPDATE the server pops empty values, so "" (not null) clears an optional field.
    fun opt(v: String): String? = v.trim().ifBlank { if (existing != null) "" else null }

    val locked = createWrite?.editsLocked ?: busy
    var confirmLeave by remember { mutableStateOf(false) }
    val close = {
        if (!busy) {
            if (createWrite?.snapshot != null) confirmLeave = true else onDismiss()
        }
    }
    if (confirmLeave) com.dossiermd.ui.design.ConfirmDialog(
        title = "This save hasn't been confirmed. Leave this form?",
        body = "Your details stay here while this page is open. Check your saved history before starting a new entry.",
        confirmLabel = "Leave form", dismissLabel = "Keep editing",
        onConfirm = { confirmLeave = false; onDismiss() }, onDismiss = { confirmLeave = false },
    )
    if (visible) FormDialog(
        onDismissRequest = close,
        confirmButton = {
            TextButton(
                enabled = valid && !locked,
                onClick = {
                    onSave(
                        GeneticVariantCreate(
                            member_id = existing?.member_id ?: "",
                            gene = gene.trim(),
                            variant = opt(variant),
                            zygosity = opt(zygosity),
                            classification = opt(classification),
                            condition = opt(condition),
                            lab = opt(lab),
                            // tested_on is a date column the server sets directly — send null
                            // (not "") when empty so a bad "" never lands in a date field.
                            tested_on = testedOn.ifBlank { null },
                            notes = opt(notes),
                            exclude_from_processing = !allowProcessing,
                        ),
                    )
                },
            ) { Text(if (existing != null) "Save changes" else "Add variant") }
        },
        dismissButton = { TextButton(enabled = !busy, onClick = close) { Text("Cancel") } },
        title = { Text(if (existing != null) "Edit variant" else "Add a variant") },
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
                    "A structured genetic result. Everything here is encrypted and kept out of " +
                        "any shared report or the assistant by default.",
                )
                OutlinedTextField(
                    value = gene,
                    onValueChange = { if (!locked) gene = it },
                    label = { Text("Gene") },
                    placeholder = { Text("e.g. BRCA1") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                enabled = !locked,)
                field(variant, "Variant (optional — HGVS / rsID)", enabled = !locked) { if (!locked) variant = it }
                field(classification, "Classification (optional)", enabled = !locked) { if (!locked) classification = it }
                ChipRow(CLASSIFICATIONS.map { it to it }, classification, enabled = !locked) { if (!locked) classification = it }
                field(zygosity, "Zygosity (optional)", enabled = !locked) { if (!locked) zygosity = it }
                ChipRow(ZYGOSITIES.map { it to it }, zygosity, enabled = !locked) { if (!locked) zygosity = it }
                field(condition, "Associated condition (optional)", enabled = !locked) { if (!locked) condition = it }
                field(lab, "Testing lab / product (optional)", enabled = !locked) { if (!locked) lab = it }
                DateField("Tested on (optional)", testedOn, enabled = !locked) { if (!locked) testedOn = it }
                OutlinedTextField(
                    value = notes,
                    onValueChange = { if (!locked) notes = it },
                    label = { Text("Notes (optional)") },
                    modifier = Modifier.fillMaxWidth(),
                enabled = !locked,)
                ToggleRow("Allow processing (off = Tier-2, recommended)", allowProcessing, enabled = !locked) {
                    if (!locked) allowProcessing = it
                }
            }
        },
    )
}

// --- Person-page section (compact summary) -----------------------------------

/**
 * Compact genetics summary on the person page — variants with their classification chips.
 * Read-only; the editor lives on the Genetics screen. Renders nothing when empty (like the
 * web GeneticsCard). TWIN: web components/GeneticsCard.tsx.
 */
@Composable
fun GeneticsPersonSection(repo: DossierMDRepository, session: Session, memberId: String) {
    var refresh by remember { mutableStateOf(0) }
    val variants by featureLoad(session, listOf("genetics"), memberId to refresh) {
        // The card shows five; newest first, so the first page holds them.
        repo.api.geneticVariantHistory(session.activeFamilyId, memberId).items
    }
    val retryAvailability = LocalFeatureAvailabilityRetry.current
    androidx.compose.runtime.LaunchedEffect(variants?.exceptionOrNull()) {
        val failure = variants?.exceptionOrNull() as? retrofit2.HttpException
        if (failure?.code() == 404) {
            repo.invalidateFeatureFlags()
            retryAvailability?.invoke()
        }
    }
    if (variants?.isFailure == true) {
        SectionCard("Genetics") {
            com.dossiermd.ui.design.SectionReadError("Couldn't load genetics information", onRetry = { refresh++ })
        }
        return
    }
    // Read-safe: the failure returned above.
    val list = variants?.getOrNull().orEmpty()
    if (list.isEmpty()) return

    SectionCard("Genetics") {
        list.take(5).forEach { v ->
            Row(
                Modifier.fillMaxWidth().padding(vertical = 4.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(
                    Icons.Outlined.Biotech,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(16.dp),
                )
                Text(
                    v.gene,
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.SemiBold,
                    fontFamily = FontFamily.Monospace,
                )
                v.classification?.takeIf { it.isNotBlank() }?.let { ClassificationChip(it) }
                v.condition?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
            }
        }
    }
}
