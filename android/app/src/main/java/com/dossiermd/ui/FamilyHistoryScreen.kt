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
import com.dossiermd.ui.design.SectionReadError
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.design.sectionReadError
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
                // Only DossierMD's own refusal: a captive portal's page must not close an open capture.
                OfflinePolicy.isSessionRejected(error) && OfflinePolicy.isApiRejection(error) &&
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
    // The reads the hereditary list is made of; the roster only names people.
    val evidenceFailure = listOf(history, records, tree).firstNotNullOfOrNull { it?.exceptionOrNull() }
    // The validated subject's name (shown only when it is not the caller).
    val otherSubjectId = subjectId?.takeIf { it != session.selfMemberId }
    val subjectName = otherSubjectId?.let { id -> members?.getOrNull()?.find { it.id == id }?.display_name }
    val subjectLabel = if (otherSubjectId == null) "You" else subjectName ?: "This person"
    // Read-safe: a failed read marks the summary as partial.
    val rows = hereditaryRows(history?.getOrNull().orEmpty(), records?.getOrNull().orEmpty(),
        members?.getOrNull().orEmpty(), tree?.getOrNull())
    // One card per condition, holding one row per relative.
    val firstOf = conditionGroupsAcrossPeople(rows.map { it.conditions })
    val conditions = rows.indices.groupBy { firstOf[it] }.values.map { group -> group.map(rows::get) }
    val cards = conditions.associateBy(::conditionGroupKey)
    // A timeline entry opens on its own: one that is no blood relative's has no card.
    // Read-safe: a failed read opens nothing here, and its section says so.
    val timeline = history?.getOrNull().orEmpty().associate { "$TIMELINE_KEY${it.shared_id}" to listOf(it.toTimelineRow(subjectLabel)) }
    val selectedRows = selectedConditionKey?.let { cards[it] ?: timeline[it] }
    LaunchedEffect(loading, cards.keys, timeline.keys, selectedConditionKey) {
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
            // Nothing to show and a failed read is that section's own error below, never two messages.
            if (partial && (conditions.isNotEmpty() || evidenceFailure == null)) {
                MutedText("Some family records could not be loaded. The summary may be incomplete.")
                TextButton(onClick = {
                    selectedConditionKey = null
                    refresh++
                }) { Text("Try again") }
            }
            SectionLabel("Carried in this family")
            if (loading) MutedText("Checking shared and recorded conditions…")
            else if (conditions.isEmpty() && evidenceFailure != null) SectionReadError(
                sectionReadError("the hereditary conditions in this family"),
                onRetry = { refresh++ },
                failure = readFailure(evidenceFailure),
                includeReason = true,
                retryLabel = "Try again",
            )
            else if (conditions.isEmpty()) MutedText(if (partial) "No conditions in the available records." else "No hereditary conditions recorded in blood relatives yet.")
            conditions.forEach { group ->
                val groupKey = conditionGroupKey(group)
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
            tree?.exceptionOrNull()?.let { error ->
                SectionReadError(
                    sectionReadError("the family tree"),
                    onRetry = { refresh++ },
                    failure = readFailure(error),
                    includeReason = true,
                    retryLabel = "Try again",
                )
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
                ListState(history, empty = "No shared family history yet.", onRetry = { refresh++ }) { list ->
                    SectionCard("Shared family history") {
                        sortSharedTimeline(list).forEach { entry ->
                            val row = entry.toTimelineRow(subjectLabel)
                            val groupKey = "$TIMELINE_KEY${entry.shared_id}"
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

/** One card's identity: its condition's codes when any row has one, else its title. It outlives the
 *  relatives on the card, and two codes under one title stay apart. */
private fun conditionGroupKey(rows: List<HereditaryRow>): String {
    val conditions = rows.flatMap { it.conditions }
    return conditions.filter { it.code != null }.map { "${it.codeSystem}|${it.code}" }.distinct().sorted()
        .joinToString(",").ifEmpty { conditions.first().name }
}

private const val TIMELINE_KEY = "share:"

/** A row's own titles, where the heading above it names the condition differently. */
private fun recordedAsLine(row: HereditaryRow, heading: String): String? =
    if (normaliseConditionName(row.title) == normaliseConditionName(heading)) alsoRecordedAsLabel(row.alsoRecordedAs)
    else "Recorded as ${(listOf(row.title) + row.alsoRecordedAs).joinToString(", ")}"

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
                recordedAsLine(row, rows.first().title)?.let { MutedText(it) }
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
