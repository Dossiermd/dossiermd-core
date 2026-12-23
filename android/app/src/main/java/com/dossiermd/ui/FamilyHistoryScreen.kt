package com.dossiermd.ui

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.CentredState
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.ListReadError
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.theme.Tone
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withTimeout

/** Family evidence for one SUBJECT; relationship degrees remain owned by the server's biological tree.
 *
 *  [subjectMemberId] is the caller's validated selection at entry (null = self). Every read
 *  is scoped to account + family + subject and sends it explicitly (`root_member_id`), and opening a
 *  relative goes through [onOpenRelative] with the subject, so inspecting a relative never changes the
 *  global person selection. "Add a relative" opens the two-stage [FamilyHistoryCapture] in place.
 *  Twins: web `pages/FamilyHistoryPage.tsx`, iOS `Screens/FamilyHistoryScreen.swift`. */
@Composable
fun FamilyHistoryScreen(
    repo: DossierMDRepository,
    session: Session,
    onOpenPerson: (String) -> Unit = {},
    onOpenTree: () -> Unit = {},
    subjectMemberId: String? = null,
    onOpenRelative: ((relativeId: String, subjectId: String?) -> Unit)? = null,
) {
    val editable = canEdit(session)
    key(
        repo,
        session.me.id,
        session.activeFamilyId,
        session.selfMemberId,
        session.role,
        editable,
        subjectMemberId,
    ) {
        FamilyHistoryAuthorizationOwner(
            repo,
            session,
            editable,
            subjectMemberId,
            onOpenRelative ?: { relative, _ -> onOpenPerson(relative) },
            onOpenTree,
        )
    }
}

private suspend fun <T> familyHistoryOwnedRequest(
    onAuthorizationError: (Throwable) -> Unit,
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

@Composable
private fun FamilyHistoryAuthorizationOwner(
    repo: DossierMDRepository,
    session: Session,
    editable: Boolean,
    subjectMemberId: String?,
    onOpenRelative: (String, String?) -> Unit,
    onOpenTree: () -> Unit,
) {
    var authorizationFailure by remember { mutableStateOf<Pair<Throwable, Long>?>(null) }
    var authorizationGeneration by remember { mutableIntStateOf(0) }
    val rejection = authorizationFailure
    if (rejection != null) {
        ScreenColumn(
            "Family & heredity",
            intro = "Family health evidence shared with this account.",
            titleVariant = ScreenTitleVariant.PROMINENT,
        ) {
            ListReadError(
                "Could not load family history",
                "Access to this family history was rejected. Try again before showing protected family records.",
                rejection.first,
                rejection.second,
            ) {
                authorizationFailure = null
            }
        }
        return
    }

    key(authorizationGeneration) {
        val requestGeneration = authorizationGeneration
        val onAuthorizationError: (Throwable) -> Unit = { error ->
            if (
                OfflinePolicy.isSessionRejected(error) &&
                requestGeneration == authorizationGeneration
            ) {
                authorizationFailure = error to System.currentTimeMillis()
                authorizationGeneration++
            }
        }
        FamilyHistoryContent(
            repo,
            session,
            editable,
            authorizationGeneration,
            onAuthorizationError,
            subjectMemberId,
            onOpenRelative,
            onOpenTree,
        )
    }
}

@Composable
private fun FamilyHistoryContent(
    repo: DossierMDRepository,
    session: Session,
    editable: Boolean,
    authorizationGeneration: Int,
    onAuthorizationError: (Throwable) -> Unit,
    subjectMemberId: String?,
    onOpenRelative: (String, String?) -> Unit,
    onOpenTree: () -> Unit,
) {
    val fid = session.activeFamilyId
    val historyOwner = rememberFeatureReadOwner(session, listOf("family_history"), fid)
    var refresh by remember { mutableStateOf(0) }
    val members by key(refresh) {
        featureLoad(session, listOf("family_history"), Unit) {
            familyHistoryOwnedRequest(onAuthorizationError) { repo.api.members(fid) }
        }
    }
    // The subject is validated against this family's roster before any subject-rooted read; a
    // foreign, deleted or unreadable roster falls back to the caller (self).
    // The last answered roster: a refresh (e.g. after a capture save) must not flip a validated subject
    // back to pending; a failed first read resolves to the caller.
    var knownRoster by remember(session.me.id, fid) { mutableStateOf<List<String>?>(null) }
    members?.let { r -> r.getOrNull()?.let { knownRoster = it.map(MemberDto::id) } ?: run { if (knownRoster == null) knownRoster = emptyList() } }
    val subject = familyHistorySubject(subjectMemberId, session.selfMemberId, knownRoster)
    val subjectReady = subject != FamilyHistorySubject.Pending
    val subjectId = (subject as? FamilyHistorySubject.Resolved)?.memberId
    val history by key(refresh, SharingRefresh.version, subject) {
        featureLoad(session, listOf("family_history"), Unit) {
            if (!subjectReady) kotlinx.coroutines.awaitCancellation()
            familyHistoryOwnedRequest(onAuthorizationError) {
                withTimeout(OfflinePolicy.READ_DEADLINE_MS) {
                    repo.api.familyHistory(fid, subjectId).entries
                }
            }
        }
    }
    val tree by key(refresh, subject) {
        featureLoad(session, listOf("family_history"), Unit) {
            if (!subjectReady) kotlinx.coroutines.awaitCancellation()
            familyHistoryOwnedRequest(onAuthorizationError) {
                withTimeout(OfflinePolicy.READ_DEADLINE_MS) { repo.api.tree(fid, subjectId) }
            }
        }
    }
    // The capture keeps the roster it opened with: its own saves refresh the reads, and a reload must
    // never unmount a capture holding a saved relative (TWIN: TreeScreen addMembers).
    var captureRoster by remember(session.me.id, fid, subjectId) { mutableStateOf<List<MemberDto>?>(null) }
    val records by key(refresh, SharingRefresh.version) {
        featureLoad(session, listOf("family_history"), Unit) {
            familyHistoryOwnedRequest(onAuthorizationError) { readFamilyRecords(repo, fid, historyOwner) }
        }
    }
    var selectedConditionKey by rememberSaveable(
        repo,
        session.me.id,
        fid,
        session.selfMemberId,
        session.role,
        editable,
        authorizationGeneration,
        subjectId,
    ) { mutableStateOf<String?>(null) }
    var sharedOpen by remember { mutableStateOf(false) }
    val loading = history == null || records == null || members == null || tree == null
    val partial = listOf(history, records, members, tree).any { it?.isFailure == true }
    // Read-safe: a failed read marks the summary as partial.
    val rows = hereditaryRows(fid, history?.getOrNull().orEmpty(), records?.getOrNull().orEmpty(),
        members?.getOrNull().orEmpty(), tree?.getOrNull())
    val conditionGroups = rows.groupBy { conditionGroupKey(it.title) }
    val conditions = conditionGroups.values.toList()
    val selectedRows = selectedConditionKey?.let(conditionGroups::get)
    LaunchedEffect(loading, conditionGroups.keys, selectedConditionKey) {
        if (!loading && selectedConditionKey != null && selectedRows == null) {
            selectedConditionKey = null
        }
    }
    val peopleCount = members?.getOrNull()?.size
    val summary = if (loading) "Loading family records…" else buildList {
        peopleCount?.let { add("$it ${if (it == 1) "person" else "people"}") }
        add("${conditions.size} hereditary ${if (conditions.size == 1) "condition" else "conditions"} in ${if (partial) "available" else "recorded"} history")
    }.joinToString(" · ")
    val twoPane = isTwoPane()
    // The validated subject's name (shown only when it is not the caller).
    val subjectName = subjectId?.takeIf { it != session.selfMemberId }?.let { id -> members?.getOrNull()?.find { it.id == id }?.display_name }
    val roster = members?.getOrNull()
    captureRoster?.takeIf { editable }?.let { opened ->
        key(session.me.id, fid, subjectId) {
            FamilyHistoryCapture(repo, session, fid, subjectId, opened,
                onChanged = { refresh++ }, onClose = { captureRoster = null })
        }
    }

    val listPane: @Composable () -> Unit = {
        ScreenColumn("Family & heredity", eyebrow = subjectName, intro = summary, titleVariant = ScreenTitleVariant.PROMINENT, footer = {
            if (editable) Button(onClick = { captureRoster = roster }, enabled = roster != null, modifier = Modifier.weight(1f), shape = RoundedCornerShape(12.dp)) { Text(FamilyHistoryCopy.ADD_RELATIVE) }
            OutlinedButton(onClick = onOpenTree, shape = RoundedCornerShape(12.dp)) { Text("Tree") }
        }) {
            if (partial) {
                MutedText("Some family records could not be loaded. The summary may be incomplete.")
                TextButton(onClick = {
                    selectedConditionKey = null
                    refresh++
                }) { Text("Try again") }
            }
            SectionLabel("Carried in this family")
            if (loading) MutedText("Checking shared and recorded conditions…")
            else if (conditions.isEmpty()) MutedText(if (partial) "No conditions in the available records." else "No hereditary conditions recorded in blood relatives yet.")
            conditions.forEach { group ->
                val groupKey = conditionGroupKey(group.first().title)
                val count = group.mapNotNull { it.memberIdentity }.distinct().size
                val allIdentified = group.all { it.memberIdentity != null }
                val label = if (allIdentified) "$count ${if (count == 1) "relative" else "relatives"}" else "${group.size} records"
                SectionCard(
                    onClick = { selectedConditionKey = groupKey },
                    selected = if (twoPane) selectedConditionKey == groupKey else null,
                ) {
                    RowItem(group.first().title, group.map { it.who }.distinct().joinToString(", "),
                        trailing = { StatusTag(label, if (count > 1) Tone.OCHRE else Tone.PLUM) }, showDivider = false)
                }
            }
            tree?.getOrNull()?.let { response ->
                val relatives = response.copy(nodes = response.nodes.filter { it.id != response.root_member_id })
                TreeList(
                    repo,
                    fid,
                    relatives,
                    { relative -> onOpenRelative(relative, subjectId) },
                    onReadFailure = onAuthorizationError,
                )
            }
            TextButton(onClick = { sharedOpen = !sharedOpen }) { Text(if (sharedOpen) "Hide shared history" else "Shared family history") }
            if (sharedOpen) {
                ListState(history, empty = "No shared family history yet.") { list ->
                    SectionCard("Shared family history") {
                        list.sortedByDescending { entry ->
                            recordDateGroup(entry.date_precision, entry.occurred_year, entry.occurred_on).let { g ->
                                when (g) { is RecordDateGroup.Day -> g.date; is RecordDateGroup.Year -> g.year.toString().padStart(4, '0'); RecordDateGroup.Unknown -> entry.shared_at }
                            }
                        }.forEach { entry ->
                            val row = entry.toHereditaryRow()
                            val groupKey = conditionGroupKey(row.title)
                            RowItem(
                                row.title,
                                row.rowSubtitle(),
                                onClick = { selectedConditionKey = groupKey },
                                selected = if (twoPane) selectedConditionKey == groupKey else null,
                            )
                        }
                    }
                }
            }
        }
    }

    val detailPane: @Composable () -> Unit = {
        val currentRows = selectedRows
        if (currentRows == null) {
            CentredState {
                Text("Select a hereditary condition", style = MaterialTheme.typography.headlineSmall)
            }
        } else {
            key(selectedConditionKey) {
                ScreenColumn(
                    currentRows.first().title,
                    eyebrow = "Family & heredity",
                    intro = "Hereditary evidence recorded for this family.",
                ) {
                    HereditaryDetailBody(currentRows)
                }
            }
        }
    }

    if (twoPane) {
        ListDetailLayout(list = listPane, detail = detailPane)
    } else {
        listPane()
        selectedRows?.let { currentRows ->
            HereditaryDetailDialog(currentRows) { selectedConditionKey = null }
        }
    }
}

private fun conditionGroupKey(title: String) = title.trim().lowercase()

/** Keep identity separate from display name: two relatives can have exactly the same name. */
data class HereditaryRow(
    // [date] is the already-formatted canonical record date (ui/Records.kt), null when unknown.
    val title: String, val who: String, val degree: Int?, val date: String?,
    val inheritancePattern: String?, val body: String?,
    val memberIdentity: String? = null, val recordIdentity: String? = null,
    // Typed age at onset, independent of the date (never derived from it or from a DOB).
    val onsetYears: Int? = null, val onsetPrecision: String? = null,
)

internal fun hereditaryRows(
    familyId: String, history: List<FamilyHistoryEntry>, records: List<RecordOut>,
    members: List<MemberDto>, tree: TreeResponse?,
): List<HereditaryRow> {
    val names = members.associate { it.id to it.display_name }
    val degrees = tree?.nodes.orEmpty().associate { it.id to it.degree }
    // Whose SIDE a condition runs on is the point of this card — a name forces the reader to
    // cross-reference the tree. Prefer the derived kinship relation (as TreeScreen's own row does).
    val relations = tree?.nodes.orEmpty().associate { it.id to (it.relation ?: it.relationship_label) }
    return buildList {
        // Local records first, so a duplicate keeps the local row — and its onset, explicit unknown
        // included — over a connected copy. The endpoint already restricts shares to hereditary
        // records. Unknown inheritance or an unlinked relationship must not hide a returned record.
        records.filter { it.is_hereditary && (degrees[it.member_id] ?: 0) >= 1 }.forEach { r ->
            add(recordHereditaryRow(familyId, r, relations[r.member_id] ?: names[r.member_id] ?: "Relative", degrees[r.member_id]))
        }
        history.forEach { add(it.toHereditaryRow()) }
    }.distinctBy { it.title.trim().lowercase() to (it.memberIdentity ?: it.recordIdentity) }
        .sortedWith(compareBy<HereditaryRow> { it.degree ?: Int.MAX_VALUE }.thenBy { it.title })
}

/** A local hereditary record as a row. Twin: iOS `recordHereditaryRow`. */
internal fun recordHereditaryRow(familyId: String, r: RecordOut, who: String, degree: Int?) = HereditaryRow(
    r.title, who, degree,
    recordDateLabel(r).takeIf { recordDateGroup(r) != RecordDateGroup.Unknown },
    r.inheritance_pattern, r.body, "$familyId/${r.member_id}", r.id,
    r.onset_age_years, r.onset_age_precision,
)

/** A connected family-history entry as a row. Twin: iOS `FamilyHistoryEntry.toHereditaryRow`. */
internal fun FamilyHistoryEntry.toHereditaryRow() = HereditaryRow(
    title, source_member_name ?: "Relative", degree,
    if (recordDateGroup(date_precision, occurred_year, occurred_on) != RecordDateGroup.Unknown)
        recordDateLabel(date_precision, occurred_year, occurred_on, occurred_on_approximate)
    else shared_at?.let(::fmtDate),
    inheritance_pattern, body,
    if (owner_family_id != null && source_member_id != null) "$owner_family_id/$source_member_id" else null,
    shared_id,
    onset_age_years, onset_age_precision,
)
private fun HereditaryRow.rowSubtitle() =
    listOfNotNull(who, degree?.let { "$it° relative" }, date, onsetAgeLabel(onsetYears, onsetPrecision)).joinToString(" · ")

@Composable
internal fun HereditaryDetailBody(
    rows: List<HereditaryRow>,
    modifier: Modifier = Modifier,
) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(12.dp)) {
        rows.forEach { row ->
            Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(row.who, style = MaterialTheme.typography.titleMedium)
                MutedText(row.rowSubtitle())
                MutedText("Inheritance: ${row.inheritancePattern?.replace('_', ' ') ?: "Unknown"}")
                row.body?.takeIf { it.isNotBlank() }?.let { MutedText(it) }
            }
        }
    }
}

@Composable
private fun HereditaryDetailDialog(rows: List<HereditaryRow>, onDismiss: () -> Unit) {
    FormDialog(onDismissRequest = onDismiss,
        title = { Text(rows.first().title) },
        confirmButton = { TextButton(onClick = onDismiss) { Text("Close") } },
        text = {
            HereditaryDetailBody(rows, Modifier.verticalScroll(rememberScrollState()))
        })
}
