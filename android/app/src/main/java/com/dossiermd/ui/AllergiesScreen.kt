package com.dossiermd.ui

import com.dossiermd.data.toUpdateBody
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.RecordOut
import com.dossiermd.data.Session
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ListReadLoading
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RetainedDataBanner
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException

private fun isEmergency(sev: String?) = sev == "severe" || sev == "life-threatening"

internal fun severityTone(sev: String?) = when {
    isEmergency(sev) -> Tone.CLAY
    sev == "moderate" -> Tone.OCHRE
    else -> Tone.MUTED
}

// Sort key: most severe first. Shared with the person-page Allergies section.
// Twin: web lib/allergies.ts allergySeverityRank.
fun allergySeverityRank(sev: String?): Int = when (sev) {
    "life-threatening" -> 3
    "severe" -> 2
    "moderate" -> 1
    else -> 0
}

internal fun severityLabel(sev: String?): String? = when (sev) {
    "mild" -> "Mild"
    "moderate" -> "Moderate"
    "severe" -> "Severe"
    "life-threatening" -> "Life-threatening"
    else -> null
}

// Twins of web lib/allergies.ts ALLERGY_SEVERITY / ALLERGY_PATTERNS — keep the keys identical.
val ALLERGY_SEVERITY_OPTIONS = listOf(
    "mild" to "Mild",
    "moderate" to "Moderate",
    "severe" to "Severe",
    "life-threatening" to "Life-threatening",
)
val ALLERGY_PATTERN_OPTIONS = listOf(
    "seasonal" to "Seasonal",
    "perennial" to "Perennial (year-round)",
    "episodic" to "Episodic",
)

fun allergyPatternLabel(p: String?): String? =
    ALLERGY_PATTERN_OPTIONS.firstOrNull { it.first == p }?.second

/**
 * Allergies & intolerances — the Android mirror of the web AllergiesPage. Lists
 * allergy/intolerance records with life-threatening ones surfaced in an emergency banner;
 * add/edit reuses the canonical [AddRecordDialog].
 */
/** What a person's empty allergy list says. TWIN: iOS `noAllergiesText`. */
internal fun noAllergiesText(memberId: String, complete: Boolean = true): String =
    if (!complete) EMERGENCY_INCOMPLETE else if (PrivateOmitted.has(listOf("records"), memberId)) PRIVATE_NONE_SHOWN else "None recorded."

@Composable
fun AllergiesScreen(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String? = null,
    onOpenDocument: (String) -> Unit = {},
    onOpenCollection: (String) -> Unit = {},
) {
    val editable = canEdit(session)
    key(
        repo,
        session.me.id,
        session.activeFamilyId,
        session.selfMemberId,
        session.role,
        editable,
        preselectMemberId,
    ) {
        AllergiesAccountAuthorizationOwner(repo, session, preselectMemberId, onOpenDocument, onOpenCollection)
    }
}

private suspend fun <T> allergiesOwnedRequest(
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
private fun AllergiesAccountAuthorizationOwner(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String?,
    onOpenDocument: (String) -> Unit,
    onOpenCollection: (String) -> Unit,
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
        AllergiesAuthorizationError(rejection) { authorizationFailure = null }
    } else {
        key(authorizationGeneration) {
            AllergiesAccountContent(
                repo = repo,
                session = session,
                preselectMemberId = preselectMemberId,
                authorizationGeneration = authorizationGeneration,
                onAuthorizationError = rejectIfUnauthorized,
                onOpenDocument = onOpenDocument,
                onOpenCollection = onOpenCollection,
            )
        }
    }
}

@Composable
private fun AllergiesAccountContent(
    repo: DossierMDRepository,
    session: Session,
    preselectMemberId: String?,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
    onOpenDocument: (String) -> Unit,
    onOpenCollection: (String) -> Unit,
) {
    val fid = session.activeFamilyId
    var memberRetry by remember { mutableStateOf(0) }
    val membersState = featureScopedRead(session, emptyList(),
        identity = listOf(repo, session.me.id, fid, authorizationGeneration, "allergy-members"),
        refresh = listOf(MembersRefresh.version, memberRetry),
    ) {
        allergiesOwnedRequest(onAuthorizationError) { repo.api.members(fid) }
    }
    val usageState = featureScopedRead(session, emptyList(),
        identity = listOf(repo, session.me.id, fid, authorizationGeneration, "allergy-usage"),
        refresh = Unit,
    ) {
        allergiesOwnedRequest(onAuthorizationError) { repo.api.usage(fid) }
    }
    val memberList = membersState.data
    val activePersonId = ActivePerson.memberId
    val requestedMemberId = preselectMemberId ?: activePersonId ?: session.selfMemberId
    val member = if (requestedMemberId != null) {
        memberList?.firstOrNull { it.id == requestedMemberId }
    } else {
        memberList?.firstOrNull { it.is_self } ?: memberList?.firstOrNull()
    }
    // A signed-in self member is already an authorization-bound identity. Keep that safe
    // fallback for a successful legacy/empty roster response; arbitrary person ids must still
    // resolve through the current roster before any person-scoped records are requested.
    val memberId = member?.id ?: session.selfMemberId?.takeIf {
        memberList?.isEmpty() == true && requestedMemberId == it
    }

    if (memberId != null) {
        key(requestedMemberId, memberId, canEdit(session)) {
            AllergiesPersonAuthorizationOwner(
                repo = repo,
                session = session,
                memberId = memberId,
                preferredTaxonomy = usageState.data?.preferred_taxonomy ?: "none",
                onOpenDocument = onOpenDocument,
                onOpenCollection = onOpenCollection,
            )
        }
        return
    }

    ScreenColumn(
        "Allergies & intolerances",
    ) {
        when {
            membersState.loading -> ListReadLoading("Loading people")
            membersState.error != null -> ListReadError(
                "Could not load allergies",
                "Allergies cannot be shown until the people in this household can be read.",
                membersState.error,
                membersState.attemptedAt,
            ) { memberRetry++ }
            else -> MutedText("Add a person to start tracking allergies and intolerances.")
        }
    }
}

@Composable
private fun AllergiesPersonAuthorizationOwner(
    repo: DossierMDRepository,
    session: Session,
    memberId: String,
    preferredTaxonomy: String,
    onOpenDocument: (String) -> Unit,
    onOpenCollection: (String) -> Unit,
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
        AllergiesAuthorizationError(rejection) { authorizationFailure = null }
    } else {
        key(authorizationGeneration) {
            AllergiesPersonContent(
                repo = repo,
                session = session,
                memberId = memberId,
                preferredTaxonomy = preferredTaxonomy,
                authorizationGeneration = authorizationGeneration,
                onAuthorizationError = rejectIfUnauthorized,
                onOpenDocument = onOpenDocument,
                onOpenCollection = onOpenCollection,
            )
        }
    }
}

@Composable
private fun AllergiesAuthorizationError(
    rejection: Pair<Throwable, Long>,
    onRetry: () -> Unit,
) {
    ScreenColumn(
        "Allergies & intolerances",
    ) {
        ListReadError(
            "Could not load allergies",
            "Access to these records was rejected. Retry before showing protected health data again.",
            rejection.first,
            rejection.second,
            onRetry = onRetry,
        )
    }
}

@Composable
private fun AllergiesPersonContent(
    repo: DossierMDRepository,
    session: Session,
    memberId: String,
    preferredTaxonomy: String,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Boolean,
    onOpenDocument: (String) -> Unit,
    onOpenCollection: (String) -> Unit,
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session)
    var refresh by remember { mutableStateOf(0) }
    val recordsState = featureScopedRead(session, emptyList(),
        identity = listOf(
            repo,
            session.me.id,
            fid,
            memberId,
            session.role,
            editable,
            authorizationGeneration,
            "allergy-records",
        ),
        refresh = refresh,
        retainOnRefreshFailure = true,
    ) {
        allergiesOwnedRequest(onAuthorizationError) {
            readRecordsOrSaved(repo.api, fid, memberId)
        }
    }

    var addOpen by remember { mutableStateOf(false) }
    var edit by remember { mutableStateOf<RecordOut?>(null) }
    var selectedAllergyId by rememberSaveable(
        repo,
        session.me.id,
        fid,
        memberId,
        session.role,
        editable,
        authorizationGeneration,
    ) { mutableStateOf<String?>(null) }
    val shown = recordsState.data?.rows.orEmpty()
        .filter {
            it.member_id == memberId &&
                (it.record_type == "allergy" || it.record_type == "intolerance")
        }
    val selectedAllergy = shown.firstOrNull { it.id == selectedAllergyId }
    LaunchedEffect(recordsState.data, recordsState.error, selectedAllergyId) {
        if (
            selectedAllergyId != null &&
            ((recordsState.data != null && selectedAllergy == null) ||
                (recordsState.data == null && recordsState.error != null))
        ) {
            selectedAllergyId = null
        }
    }
    val twoPane = isTwoPane()

    val list: @Composable () -> Unit = {
        ScreenColumn(
            "Allergies & intolerances",
            // ONE add control, pinned where the drawings put it, instead of a text link that
            // sits below however many allergies the person has.
            footer = if (editable) ({
                com.dossiermd.ui.design.Button(
                    onClick = { addOpen = true },
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                ) { Text("Add allergy or intolerance") }
            }) else null,
        ) {
            when {
                recordsState.data == null && recordsState.loading ->
                    ListReadLoading("Loading allergies and intolerances")
                recordsState.data == null && recordsState.error != null -> ListReadError(
                    "Could not load allergies",
                    "The record could not be read. Try again to see this person's allergies and intolerances.",
                    recordsState.error,
                    recordsState.attemptedAt,
                ) { refresh++ }
                recordsState.data != null -> {
                    if (recordsState.error != null && recordsState.succeededAt != null) {
                        RetainedDataBanner(
                            "Could not refresh allergies. Last updated",
                            "Showing the last successful result for this person.",
                            recordsState.succeededAt,
                        ) { refresh++ }
                    }
                    val complete = recordsState.data.complete
                    if (!complete) MutedText(EMERGENCY_INCOMPLETE)
                    if (shown.isEmpty() && complete) {
                        val privateLeftOut = PrivateOmitted.has(listOf("records"), null)
                        FirstRunCard(
                            title = if (privateLeftOut) "No allergies or intolerances shown" else "No known allergies or intolerances",
                            description = if (privateLeftOut) "Private entries are left out, so there may be one that isn't on this page."
                            else "Record an allergy or intolerance so it's on hand for you and your clinicians.",
                        )
                    } else if (shown.isNotEmpty()) {
                        RecordListBody(
                            allergyRecordSections(
                                records = shown,
                                selectionEnabled = twoPane,
                                selectedId = selectedAllergyId,
                            ) { selectedAllergyId = it.id },
                        )
                    }
                }
            }
        }
    }

    val detail: @Composable (onBack: (() -> Unit)?) -> Unit = { onBack ->
        val record = selectedAllergy
        if (record == null) {
            CentredState {
                Text(
                    "Select an allergy or intolerance",
                    style = MaterialTheme.typography.headlineSmall,
                )
            }
        } else {
            key(record.id) {
                ScreenColumn(
                    record.title,
                    onBack = onBack,
                    trailing = { if (editable) EditAction { edit = record } },
                ) {
                    RecordFactsCard(record, onAddNote = if (editable) ({ edit = record }) else null)
                    RecordDocumentLinksPanel(repo, session, record.id, onOpenDocument, onOpenCollection)
                }
            }
        }
    }

    // android/CLAUDE.md (UI conventions): a list row opens a detail — pushed at phone width, a pane at 840dp. The
    // phone path was an AlertDialog of raw "severity: severe" lines, which is neither.
    if (twoPane) {
        ListDetailLayout(list = list, detail = { detail(null) })
    } else if (selectedAllergy != null) {
        BackHandler(enabled = true) { selectedAllergyId = null }
        detail { selectedAllergyId = null }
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
    val recordWrite = rememberCreateFormWrite(repo, fid, actionOwner)
    val recordCreateWrite = rememberCreateFormWrite(repo, fid, "create/$actionOwner")
    if (addOpen || recordCreateWrite.snapshot != null) {
        // One Idempotency-Key per open form (rememberCreateKey): a retry replays, never duplicates.
        AddRecordDialog(
            open = addOpen,
            memberId = memberId,
            repo = repo,
            familyId = fid,
            preferredTaxonomy = preferredTaxonomy,
            onReadFailure = { failure -> onAuthorizationError(failure) },
            busy = recordCreateWrite.busy, error = recordCreateWrite.error,
            write = recordCreateWrite, onRetry = { recordCreateWrite.retry() },
            defaultType = "allergy",
            allowedTypes = listOf("allergy", "intolerance"),
            onDismiss = { addOpen = false },
            onSave = { create ->
                recordCreateWrite.runKeyed(repo, fid, create.member_id, "records", create,
                    write = { frozen ->
                        allergiesOwnedRequest(onAuthorizationError) {
                            repo.api.createRecord(frozen.owner.familyId, frozen.requestBody(), frozen.key)
                        }
                    },
                    onSuccess = { addOpen = false; refresh++ },
                )
            },
            session = session,
        )
    }
    edit?.let { rec ->
        val target = rec
        AddRecordDialog(
            memberId = target.member_id,
            repo = repo,
            familyId = fid,
            preferredTaxonomy = preferredTaxonomy,
            onReadFailure = { failure -> onAuthorizationError(failure) },
            busy = recordWrite.busy, error = recordWrite.error,
            existing = target,
            onDismiss = { edit = null; recordWrite.clear() },
            onSave = { upd ->
                recordWrite.run(
                    "Couldn't save the record.",
                    write = {
                        allergiesOwnedRequest(onAuthorizationError) {
                            repo.api.updateRecord(fid, target.id, upd.toUpdateBody())
                        }
                    },
                    onSuccess = { edit = null; refresh++ },
                )
            },
            onDelete = {
                recordWrite.run(
                    "Couldn't delete the record.",
                    write = {
                        allergiesOwnedRequest(onAuthorizationError) {
                            repo.api.deleteRecord(fid, target.id)
                        }
                    },
                    onSuccess = {
                        edit = null
                        if (selectedAllergyId == target.id) selectedAllergyId = null
                        refresh++
                    },
                )
            },
            session = session,
        )
    }
}

/** Decrypted rows only; severe active reactions appear once, ahead of the routine list. */
internal fun allergyRecordSections(
    records: List<RecordOut>,
    selectionEnabled: Boolean = false,
    selectedId: String? = null,
    onOpen: (RecordOut) -> Unit,
): List<RecordSection> {
    val active = records.filter { it.ended_on == null }.sortedByDescending { allergySeverityRank(it.details?.get("severity")) }
    fun row(r: RecordOut): RecordRow {
        val severity = r.details?.get("severity")
        // An emergency row names what to DO as well as what happens: the drawing's caption is
        // "anaphylaxis sits above the fold in its own card, with the treatment named", and the
        // treatment is whatever the person wrote on the record.
        val treatment = if (isEmergency(severity) && r.ended_on == null) {
            r.body?.takeIf { it.isNotBlank() }
        } else {
            null
        }
        return RecordRow(r.title,
            listOfNotNull(r.details?.get("reaction"), allergyPatternLabel(r.details?.get("pattern")),
                treatment,
                r.ended_on?.let { "Resolved ${fmtDate(it)}" }).joinToString(" · ").ifBlank { if (r.record_type == "allergy") "Allergy" else "Intolerance" },
            if (r.ended_on != null) RowTrail.Plain("Resolved") else severityLabel(severity)?.let {
                RowTrail.Tag(it, severityTone(severity))
            }, onClick = { onOpen(r) }, selected = if (selectionEnabled) selectedId == r.id else null)
    }
    return buildList {
        val emergencies = active.filter { isEmergency(it.details?.get("severity")) }
        val routine = active.filterNot { isEmergency(it.details?.get("severity")) }
        if (emergencies.isNotEmpty()) add(RecordSection("Emergency — severe allergies", emergencies.map(::row), Tone.CLAY))
        if (routine.isNotEmpty()) add(RecordSection("Active", routine.map(::row)))
        val resolved = records.filter { it.ended_on != null }
        if (resolved.isNotEmpty()) add(RecordSection("Resolved / past", resolved.map(::row)))
    }
}
