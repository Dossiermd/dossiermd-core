package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.launch
import com.dossiermd.data.Session
import com.dossiermd.ui.design.*
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.PillShape
import com.dossiermd.ui.theme.Space
import java.time.Instant


private const val IMPORT_SOURCE_FRAME_TAG = "import-source-row-frame"
private const val IMPORT_SOURCE_LOADING_ROW_TAG = "import-source-loading-row"
private const val IMPORT_SOURCE_LOADING_COPY_TAG = "import-source-loading-copy"
private const val IMPORT_SOURCE_LOADING_TITLE_TAG = "import-source-loading-title"
private const val IMPORT_SOURCE_LOADING_SUBTITLE_TAG = "import-source-loading-subtitle"
private const val IMPORT_SOURCE_CONTENT_ROW_TAG = "import-source-content-row"
@Composable
fun ImportDataScreen(vm: MainViewModel, session: Session, onOpenDocuments: () -> Unit = {}, onOpenIntegrations: () -> Unit = {}, now: () -> Long = System::currentTimeMillis,
    /** A measurement page's "Import readings from a file" names the person (adopted into
     *  the header switcher once, after a roster check) and the series (context only — the
     *  importer has no metric filter). Null = follow the header as before. */
    preselectMemberId: String? = null,
    preselectMetric: String? = null,
) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    // Adopted once per route entry, so a later header switch retargets the page as usual.
    var adopted by rememberSaveable(session.me.id, fid, preselectMemberId) { mutableStateOf(preselectMemberId == null) }
    // ONE target for the whole page: every section — the upload card, Connected/Registered
    // sources, and Recent imports — now scopes to the same person the header chip is on, so
    // switching it there can no longer send an upload to someone other than who the rest of the
    // page describes. Twin of `ImportFromFileCard`'s own resolution (`ImportSection.kt`); reusing
    // [resolveImportMemberId] (no in-card override at this level — `choosePerson = false` below)
    // keeps the two in lockstep by construction rather than by two call sites agreeing by hand.
    val target = resolveImportMemberId(null, ActivePerson.memberId, session.selfMemberId)
    key(repo, session.me.id, fid, target, canEdit(session), session.flag("integration_file_import")) {
    val scope = rememberCoroutineScope()
    val identity = listOf(
        repo,
        session.me.id,
        fid,
        target,
        canEdit(session),
        session.flag("integration_file_import"),
    )
    var sourceRefresh by remember(identity) { mutableStateOf(0) }
    var expanded by remember(identity) { mutableStateOf(false) }
    var removing by remember(identity) { mutableStateOf<String?>(null) }
    var confirmRemoveSource by remember(identity) { mutableStateOf<com.dossiermd.data.HealthSourceOut?>(null) }
    var error by remember(identity) { mutableStateOf<String?>(null) }
    val sourceState = scopedRead(
        identity = identity,
        refresh = sourceRefresh,
        retainOnRefreshFailure = true,
        now = now,
    ) { if (target == null) emptyList() else repo.api.healthSources(fid, target) }
    val sources = sourceState.data?.let { Result.success(it) }
        ?: sourceState.error?.let { Result.failure(it) }
    val members by key(repo, session.me.id, fid) {
        load(listOf(repo, session.me.id, fid)) { repo.api.members(fid) }
    }
    val name = members?.getOrNull()?.firstOrNull { it.id == target }?.display_name ?: "your linked profile"
    val roster = members?.getOrNull()
    LaunchedEffect(roster, adopted) {
        if (!adopted && preselectMemberId != null && roster?.any { it.id == preselectMemberId && it.linked_unit_name == null } == true) {
            ActivePerson.memberId = preselectMemberId
            adopted = true
        }
    }
    // Never a silent fallback to self: until the linked person is confirmed, nothing uploads.
    val uploadBlocked = when {
        adopted -> null
        members == null -> "Checking who these readings are for…"
        roster == null -> "Couldn't check who these readings are for. Choose the person with the switcher at the top."
        else -> "We couldn't find that person in this family. Choose who these readings are for with the switcher at the top."
    }
    val staleSources = sourceState.data != null && sourceState.error != null
    val registeredRowState = sourceState.data?.let { Result.success(Unit) }
        ?: sourceState.error?.let { Result.failure(it) }
    ScreenColumn(
        "Import",
        // Names the person the whole page is scoped to — the header chip changes it.
        intro = "Importing for $name — bring readings in from a file you already have. " +
            "The sources and history below are $name's too.",
        eyebrow = "More · Data",
        onRefresh = { if (!sourceState.loading) sourceRefresh++ },
        refreshing = sourceState.data != null && sourceState.loading,
        banner = sourceState.succeededAt.takeIf { staleSources }?.let { succeededAt ->
            {
                RetainedDataBanner(
                    titlePrefix = "Showing registered sources from",
                    description = "The refresh failed. These are the last registered sources loaded for this person; this check did not remove any readings or sources.",
                    succeededAt = succeededAt,
                    onRetry = { if (!sourceState.loading) sourceRefresh++ },
                )
            }
        },
    ) {
        if (adopted && preselectMetric != null && preselectMemberId == target) SectionCard("Importing") {
            Text(importForPersonBanner(name))
            MutedText("Opened from: ${prettyMetric(readingSeriesMetric(preselectMetric), readingSeriesCustom(preselectMetric).ifBlank { null })}")
        }
        ImportFromFileCard(
            vm, session, onOpenDocuments,
            uploadBlockedReason = uploadBlocked,
            // Non-null even while the page's own roster read is in flight, so the card never
            // fires a second members request of its own.
            // Read-safe: people's names and the picker; a failed roster only drops names.
            cachedMembers = members?.getOrNull().orEmpty(),
            // The header's person chip is this page's one picker.
            choosePerson = false,
        )
        HealthConnectSourcesCard(vm)
        SectionCard("Connected sources") {
            ImportConnectedRow(
                title = "Integrations",
                subtitle = "Manage device and service connections",
                trail = RowTrail.Chevron,
                onClick = onOpenIntegrations,
            )
            Box(Modifier.fillMaxWidth().testTag(IMPORT_SOURCE_FRAME_TAG)) {
                ListState(
                    state = registeredRowState,
                    empty = "",
                    loadingContent = {
                        ImportSourceLoadingRow(
                            name = name,
                            semanticsCurrent = registeredRowState == null,
                        )
                    },
                    errorContent = {
                        ImportConnectedRow(
                            title = "Registered sources",
                            subtitle = "Source status unavailable",
                            trail = RowTrail.Plain("Unavailable"),
                            modifier = Modifier.testTag(IMPORT_SOURCE_CONTENT_ROW_TAG),
                        )
                    },
                    animateLoadingTransition = true,
                ) {
                    val sourceCount = sourceState.data.orEmpty().size
                    ImportConnectedRow(
                        title = "Registered sources",
                        subtitle = "$sourceCount ${if (sourceCount == 1) "source" else "sources"} for $name",
                        trail = RowTrail.Chevron,
                        onClick = { expanded = !expanded },
                        modifier = Modifier.testTag(IMPORT_SOURCE_CONTENT_ROW_TAG),
                    )
                }
            }
        }
        // Rendered immediately after its own trigger card — this used to appear after the
        // unrelated "Recent imports" card below, so tapping the "Registered sources" chevron
        // expanded content the user then had to scroll past history to find.
        if (expanded && sourceState.data != null) SectionCard("Registered sources") {
            ListState(sources, empty = "No registered sources for this person.") { list ->
                list.forEach { source ->
                    RowItem(source.label, "${source.reading_count} readings" + (source.last_synced_at?.let { " · last synced ${fmtDateTime(it)}" } ?: ""))
                    if (canEdit(session)) TextButton(enabled = removing == null, onClick = {
                        confirmRemoveSource = source
                    }) { Text(if (removing == source.id) "Removing…" else "Remove ${source.label}") }
                }
            }
        }
        if (sourceState.data == null && sourceState.error != null) SectionCard {
                Text(
                    "Registered sources could not be loaded",
                    style = MaterialTheme.typography.titleMedium,
                )
                Text(
                    "We could not check this person's registered sources. This check did not remove any readings or sources.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Button(
                    onClick = { if (!sourceState.loading) sourceRefresh++ },
                    modifier = Modifier.fillMaxWidth().heightIn(min = 44.dp),
                ) { Text("Try again") }
                sourceState.attemptedAt?.let { attempted ->
                    Text(
                        "Last checked ${fmtTime(Instant.ofEpochMilli(attempted).atZone(displayZone()).toLocalTime())}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        WriteError(error)
        // The persisted history of what has already been imported for this person. Last on the
        // page on purpose: it is a record of past runs, not something you act on to import.
        ImportHistoryCard(vm, session, target)
    }
    confirmRemoveSource?.let { source ->
        ConfirmDialog(
            title = "Remove ${source.label}?",
            body = "This removes it from your sources list. Readings already imported stay in your record.",
            confirmLabel = "Remove source",
            destructive = true,
            busy = removing == source.id,
            onDismiss = { if (removing == null) confirmRemoveSource = null },
            onConfirm = {
                removing = source.id
                scope.launch {
                    val outcome = runCatching { repo.api.deleteHealthSource(fid, source.id) }
                    error = if (outcome.isFailure) "Couldn't remove ${source.label}. Try again." else null
                    if (outcome.isSuccess) sourceRefresh++
                    removing = null
                    confirmRemoveSource = null
                }
            },
        )
    }
    }
}

@Composable
private fun ImportSourceLoadingRow(name: String, semanticsCurrent: Boolean) {
    val fill = MaterialTheme.colorScheme.surfaceVariant
    BoxWithConstraints(
        Modifier
            .fillMaxWidth()
            .testTag(IMPORT_SOURCE_LOADING_ROW_TAG)
            .semantics {
                if (semanticsCurrent) contentDescription = "Loading registered sources"
            },
    ) {
        val density = LocalDensity.current
        val placement = StatusTagPlacement.forFontScale(density.fontScale)
        val textWidth = with(density) { (maxWidth - 34.dp).roundToPx() }.coerceAtLeast(0)
        val measurer = rememberTextMeasurer()
        val titleHeight = measurer.measure(
            text = AnnotatedString("Registered sources"),
            style = MaterialTheme.typography.titleSmall,
            maxLines = if (placement == StatusTagPlacement.BelowValue) Int.MAX_VALUE else 2,
            overflow = TextOverflow.Ellipsis,
            constraints = Constraints(maxWidth = textWidth),
        ).size.height
        val subtitleHeight = measurer.measure(
            // This value is measured only. It is never composed, painted, or exposed to semantics.
            text = AnnotatedString("1 source for $name"),
            style = MaterialTheme.typography.bodySmall,
            maxLines = if (placement == StatusTagPlacement.BelowValue) Int.MAX_VALUE else 1,
            overflow = TextOverflow.Ellipsis,
            constraints = Constraints(maxWidth = textWidth),
        ).size.height
        val responsiveHeight = with(density) { (titleHeight + subtitleHeight).toDp() } +
            Space.titleToSubtitle
        Box(Modifier.fillMaxWidth().height(maxOf(Space.hitTarget, responsiveHeight))) {
            Column(
                Modifier
                    .align(Alignment.CenterStart)
                    .fillMaxWidth()
                    .testTag(IMPORT_SOURCE_LOADING_COPY_TAG),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Box(
                    Modifier
                        .fillMaxWidth(.72f)
                        .height(12.dp)
                        .background(fill, PillShape)
                        .testTag(IMPORT_SOURCE_LOADING_TITLE_TAG),
                )
                Box(
                    Modifier
                        .fillMaxWidth(.48f)
                        .height(9.dp)
                        .alpha(.6f)
                        .background(fill, PillShape)
                        .testTag(IMPORT_SOURCE_LOADING_SUBTITLE_TAG),
                )
            }
        }
    }
}

@Composable
private fun ImportConnectedRow(
    title: String,
    subtitle: String,
    trail: RowTrail? = null,
    onClick: (() -> Unit)? = null,
    modifier: Modifier = Modifier,
) {
    val placement = StatusTagPlacement.forFontScale(LocalDensity.current.fontScale)
    val trailBelow = placement == StatusTagPlacement.BelowValue && trail != RowTrail.Chevron
    val rowModifier = modifier
        .fillMaxWidth()
        .let {
            if (onClick != null) {
                it.clickable(onClick = onClick).defaultMinSize(minHeight = Space.hitTarget)
            } else {
                it.defaultMinSize(minHeight = Space.hitTarget)
            }
        }
    Row(
        rowModifier,
        verticalAlignment = Alignment.Top,
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Column(Modifier.weight(1f)) {
            Text(
                title,
                style = MaterialTheme.typography.titleSmall,
                maxLines = if (placement == StatusTagPlacement.BelowValue) Int.MAX_VALUE else 2,
                overflow = TextOverflow.Ellipsis,
            )
            Text(
                subtitle,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = if (placement == StatusTagPlacement.BelowValue) Int.MAX_VALUE else 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.padding(top = Space.titleToSubtitle),
            )
            if (trailBelow) {
                Row(Modifier.padding(top = 6.dp)) {
                    ImportSourceTrail(trail!!)
                }
            }
        }
        if (!trailBelow) {
            trail?.let { sourceTrail ->
                if (sourceTrail == RowTrail.Chevron) {
                    Icon(
                        Icons.AutoMirrored.Filled.KeyboardArrowRight,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.align(Alignment.CenterVertically),
                    )
                } else {
                    ImportSourceTrail(sourceTrail)
                }
            }
        }
    }
}

@Composable
private fun ImportSourceTrail(trail: RowTrail) {
    when (trail) {
        RowTrail.Chevron, is RowTrail.Toggle -> Unit
        is RowTrail.Tag -> StatusTag(trail.text, trail.tone)
        is RowTrail.Plain -> Text(
            trail.text,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 1,
        )
    }
}
