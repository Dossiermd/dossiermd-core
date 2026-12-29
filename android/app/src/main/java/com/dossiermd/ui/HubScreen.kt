package com.dossiermd.ui

import androidx.compose.runtime.key
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Dashboard
import androidx.compose.material.icons.outlined.MoreVert
import com.dossiermd.ui.design.DropdownMenu
import com.dossiermd.ui.design.FormDialog
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.HubDataRequest
import com.dossiermd.data.HubOut
import com.dossiermd.data.HubSaveResult
import com.dossiermd.data.HubTile
import com.dossiermd.data.Session
import com.dossiermd.data.TileResult
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive

/**
 * One hub: header (title, linked condition, the hub window via the shared
 * RangeMenu, Customize / Share), the responsive tile grid ([hubColumns] from the window
 * width), and edit mode — Add tile, per-tile Edit / Move up / Move down / Size / Remove, one PUT on
 * Save with the layout version, and the 409 "Load theirs / Keep mine" dialog. Every number is
 * resolved server-side (POST hub-data); offline, the vaulted layout + last data render read-only.
 * TWIN: web `pages/HubPage.tsx`, iOS `Screens/HubScreen.swift`.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun HubScreen(
    repo: DossierMDRepository,
    session: Session,
    hubId: String,
    openCheckin: Boolean = false,
    onHubIdChanged: (String) -> Unit = {},
    onBack: () -> Unit = {},
    nav: HubNav = HubNav(),
) {
    val fid = session.activeFamilyId
    val editable = canEdit(session)
    val canCustomize = hubCanBuild(editable, session.flag("hub_builder"), "resolved") // fails closed
    val offline = OfflineState.offline
    val tz = remember(session.me.timezone) { hubTz(session.me.timezone, java.time.ZoneId.systemDefault().id) }

    val hubState by key(fid, hubId) { load(listOf(fid, hubId, HubsRefresh.layout)) { repo.api.hub(fid, hubId) } }
    val hub = hubState?.getOrNull()
    var sel by remember(hub?.id) { mutableStateOf(rangeSelOf(hub?.default_window)) }
    // TWIN: web HubPage/HubEditor ↔ iOS HubScreen — retain drafts while capability disables actions.
    var draft by remember(fid, hubId) { mutableStateOf<HubDraft?>(null) }
    var sheet by remember(fid, hubId) { mutableStateOf<HubTileSheetState?>(null) }
    var templatesOpen by remember(fid, hubId) { mutableStateOf(false) }
    var conflict by remember(fid, hubId) { mutableStateOf<HubOut?>(null) }
    var confirmDelete by remember(fid, hubId) { mutableStateOf(false) }
    val writes = rememberFormWrite(fid to hubId)
    val saving = writes.busy
    var error by remember(fid, hubId) { mutableStateOf<String?>(null) }

    val recordsState by featureLoad(session, emptyList(), listOf(fid, hub?.member_id, hub?.record_id, "hub-record")) {
        val h = hub
        if (h == null || h.record_id == null) emptyList() else readRecordsOrSaved(repo.api, fid, h.member_id).rows
    }
    val memberState by key(fid, hub?.member_id) { load(fid to hub?.member_id) {
        hub?.member_id?.let { repo.api.member(fid, it) }
    } }
    val linked = recordsState?.getOrNull()?.firstOrNull { it.id == hub?.record_id }?.title

    val tiles = draft?.tiles ?: hub?.tiles.orEmpty()
    // TWIN: iOS HubScreen.dataDenial / web useHubs: pending retries retain scope denial.
    var dataDenial by remember(session.me.id, fid, hub?.member_id) { mutableStateOf<Throwable?>(null) }
    var dataEpoch by remember(session.me.id, fid, hub?.member_id) { mutableStateOf<String?>(null) }
    val scopeAccess = repo.hubAccessStates()?.collectAsState()?.value?.get(listOf(session.me.id, fid, hub?.member_id.orEmpty()))
    val dataState by key(fid, hubId, hub?.version, sel, draft?.let { previewKey(it.tiles) }) { load(
        listOf(fid, hubId, hub?.member_id, hub?.version, sel, HubsRefresh.data, draft?.let { previewKey(it.tiles) }),
    ) {
        val h = hub ?: return@load null
        val d = draft
        val window = hubWindowOf(sel)
        try {
            val read = when {
                d == null -> repo.readHubData(fid, h.member_id, HubDataRequest(hub_id = hubId, window = window, tz = tz))
                d.tiles.isEmpty() -> null
                else -> repo.readHubData(fid, h.member_id, HubDataRequest(tiles = d.tiles, window = window, tz = tz))
            }
            currentCoroutineContext().ensureActive()
            if (read != null) { dataDenial = null; dataEpoch = read.second }
            read?.first
        } catch (e: Exception) {
            if (e is kotlinx.coroutines.CancellationException) throw e
            if (com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(e)) dataDenial = e
            throw e
        }
    }
    }
    // TWIN: iOS HubScreen.resolvedData, web useHubs.useHubData. OfflineFallbackApi also
    // quarantines the person's vaulted windows; a cached success cannot lift this denial.
    val denied = dataDenial != null || scopeAccess?.denied != null || dataEpoch != scopeAccess?.epoch
    val resolvedData = if (!denied) dataState?.getOrNull() else null
    val shownWindow = if (offline && resolvedData != null) hubSnapshotRange(resolvedData) else sel
    val results = resolvedData?.tiles?.associateBy { it.tile_id }.orEmpty()
    val dataFailed = denied || dataState?.isFailure == true
    val ctx = hub?.let {
        HubTileContext(repo, session, fid, it.member_id, draft?.recordId ?: it.record_id, shownWindow, resolvedData?.tz ?: tz, openCheckin, nav, memberName = memberState?.getOrNull()?.display_name, memberIsSelf = memberState?.getOrNull()?.is_self == true, resolvedWindow = resolvedData?.window)
    }

    fun save() {
        val d = draft ?: return
        if (!canCustomize || offline || saving) return
        error = null
        writes.run("Couldn't save this hub.", write = {
                when (val r = repo.saveHub(fid, d.hubId, d.toUpdate())) {
                    is HubSaveResult.Saved -> {
                        draft = null
                        HubsRefresh.bump(HubRefreshKind.LAYOUT)
                        // Saving a virtual hub creates its row — follow it to the new id.
                        if (r.hub.id != hubId) {
                            HubShortcutFavorites.rememberAliases(mapOf(hubId to r.hub.id), session, HubLauncherShortcuts.sessionEpoch())
                            onHubIdChanged(r.hub.id)
                        }
                    }
                    is HubSaveResult.Conflict -> conflict = r.theirs
                    HubSaveResult.Offline -> error = HubCopy.OFFLINE
                }
        }, onSuccess = {})
    }

    fun act(block: suspend () -> Unit, after: () -> Unit) {
        error = null
        if (!editable || offline || saving) return
        writes.run("Couldn't change this hub.", write = block, onSuccess = {
            HubsRefresh.bump(HubRefreshKind.LAYOUT)
            after()
        })
    }

    var shortcutProblem by remember(session.me.id, fid, hubId) { mutableStateOf<ShortcutProblem?>(null) }
    ScreenColumn(
        draft?.title ?: hub?.title ?: "Hub",
        // A hub named after its condition says the name once. TWIN: iOS HubScreen, web HubPage.
        eyebrow = listOfNotNull(memberState?.getOrNull()?.display_name, linked?.takeIf { it != hub?.title }).joinToString(" · ").ifBlank { null },
        onBack = onBack,
        trailing = hub?.let { h ->
            {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    FavoriteHubButton(repo, session, h.id, legacyRecordId = h.record_id, memberId = h.member_id, onProblem = { shortcutProblem = it })
                    if (draft == null) {
                        HubOverflow(
                            h,
                            editable = editable,
                            enabled = !offline && !saving,
                            onCustomize = if (canCustomize) ({ error = null; draft = draftFrom(h) }) else null,
                            onHide = { act({ repo.api.hideHub(fid, h.id) }, onBack) },
                            onRevert = { act({ revertHub(repo.api, fid, h.id) { HubsRefresh.bump(HubRefreshKind.LAYOUT) } }, onBack) },
                            onDelete = { confirmDelete = true },
                        )
                    }
                }
            }
        },
    ) {
        val h = hub
        val c = ctx
        when {
            hubState == null -> SectionLoading()
            h == null || c == null -> MutedText(hubReadError(hubState?.exceptionOrNull()))
            else -> {
                if (offline) {
                    resolvedData?.let { saved ->
                        MutedText("Saved view: ${fmtDate(shownWindow.start)}–${fmtDate(shownWindow.end)}. " +
                            "Updated ${fmtInstant(hubInstantMs(saved.generated_at))}.")
                    }
                } else RangeMenu(sel, onChange = { sel = it })
                if (offline && canCustomize) MutedText(HubCopy.OFFLINE)
                (error ?: writes.error)?.let { WriteError(it) }
                shortcutProblem?.let { problem ->
                    MutedText(problem.message)
                    problem.retry?.let { TextButton(onClick = it) { Text("Try again") } }
                }
                val d = draft
                if (d != null) {
                    OutlinedTextField(
                        value = d.title,
                        enabled = canCustomize && !saving && !offline,
                        onValueChange = { if (canCustomize && !saving && !OfflineState.offline) draft = applyHubEdit(d, HubEdit.Retitle(it.take(120))) },
                        label = { Text(HubCopy.HUB_NAME) },
                        singleLine = true,
                        modifier = Modifier.fillMaxWidth(),
                    )
                    val window = hubWindowOf(sel)
                    if (window != d.defaultWindow) {
                        TextButton(enabled = canCustomize && !saving && !offline, onClick = {
                            if (canCustomize && !saving && !OfflineState.offline) draft = applyHubEdit(d, HubEdit.SetWindow(window))
                        }) {
                            Text("Open with this window next time")
                        }
                    }
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Button(enabled = canCustomize && !saving && !offline && d.title.isNotBlank(), onClick = { save() }) {
                            Text(HubCopy.SAVE)
                        }
                        OutlinedButton(enabled = canCustomize && !saving && !offline && d.tiles.size < HUB_MAX_TILES, onClick = {
                            if (canCustomize && !saving && !OfflineState.offline) sheet = HubTileSheetState(null)
                        }) {
                            Text(HubCopy.ADD_TILE)
                        }
                        TextButton(enabled = canCustomize && !saving && !offline, onClick = {
                            if (canCustomize && !saving && !OfflineState.offline) templatesOpen = true
                        }) { Text(HubCopy.START_FROM_TEMPLATE) }
                        TextButton(enabled = !saving, onClick = { draft = null; error = null; writes.clear() }) { Text(HubCopy.CANCEL) }
                    }
                }
                if (!denied && dataFailed && tiles.isNotEmpty()) MutedText("Couldn't refresh this hub's numbers — pull again later.")
                if (denied) {
                    MutedText("You don't have access to this.")
                } else if (tiles.isEmpty()) {
                    HubEmptyState(
                        canCustomize = canCustomize && !offline && !saving,
                        onAddFirst = {
                            if (!canCustomize || saving || OfflineState.offline) return@HubEmptyState
                            draft = draft ?: draftFrom(h)
                            sheet = HubTileSheetState(null)
                        },
                        onTemplate = {
                            if (!canCustomize || saving || OfflineState.offline) return@HubEmptyState
                            draft = draft ?: draftFrom(h)
                            templatesOpen = true
                        },
                    )
                } else {
                    HubGrid(
                        tiles = tiles,
                        results = results,
                        dataFailed = dataFailed,
                        dataLoading = dataState == null,
                        draft = if (!canCustomize || saving || offline) null else draft,
                        ctx = c,
                        onDraft = { if (canCustomize && !saving && !OfflineState.offline) draft = it },
                        onEditTile = { if (canCustomize && !saving && !OfflineState.offline) sheet = HubTileSheetState(it) },
                    )
                }
            }
        }
    }

    val d = draft
    val st = sheet
    if (st != null && d != null && ctx != null) {
        HubTileSheet(
            ctx,
            initial = st.tile,
            existingIds = d.tiles.map { it.id }.toSet(),
            onDismiss = { sheet = null },
            onSave = { t ->
                if (canCustomize && !saving && !OfflineState.offline) {
                    draft = applyHubEdit(d, if (st.tile == null) HubEdit.Add(t) else HubEdit.Replace(t))
                    sheet = null
                }
            },
        )
    }
    if (templatesOpen && hub != null && canCustomize && !offline) {
        HubTemplateDialog(
            repo,
            fid,
            onDismiss = { templatesOpen = false },
            onPick = { tpl ->
                if (canCustomize && !saving && !OfflineState.offline) {
                    draft = applyHubEdit(draft ?: draftFrom(hub), HubEdit.ReplaceAll(tpl.tiles))
                    templatesOpen = false
                }
            },
        )
    }
    conflict?.let { theirs ->
        FormDialog(
            onDismissRequest = { if (!saving) conflict = null },
            title = { Text(HubCopy.CONFLICT_TITLE) },
            text = {
                Text(
                    "Your changes haven't been saved. Load the version that's there now, or keep yours " +
                        "and save it over theirs.",
                )
            },
            confirmButton = {
                TextButton(enabled = canCustomize && !saving && !offline, onClick = {
                    if (!canCustomize || saving || OfflineState.offline) return@TextButton
                    draft = draft?.let { keepMine(it, theirs) }
                    conflict = null
                    save()
                }) { Text(HubCopy.KEEP_MINE) }
            },
            dismissButton = {
                TextButton(enabled = !saving, onClick = {
                    draft = null
                    conflict = null
                    HubsRefresh.bump(HubRefreshKind.LAYOUT)
                }) { Text(HubCopy.LOAD_THEIRS) }
            },
        )
    }
    if (confirmDelete && hub != null) {
        FormDialog(
            onDismissRequest = { confirmDelete = false },
            title = { Text("Delete ${hub.title}?") },
            text = { Text("The hub's layout is removed. Your records and readings are not affected.") },
            confirmButton = {
                TextButton(onClick = {
                    confirmDelete = false
                    act({ repo.api.deleteHub(fid, hub.id) }, onBack)
                }) { Text(HubCopy.DELETE_HUB, color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text(HubCopy.CANCEL) } },
        )
    }
}

@Composable
private fun HubGrid(
    tiles: List<HubTile>,
    results: Map<String, TileResult>,
    dataFailed: Boolean,
    dataLoading: Boolean,
    draft: HubDraft?,
    ctx: HubTileContext,
    onDraft: (HubDraft) -> Unit,
    onEditTile: (HubTile) -> Unit,
) {
    val bp = hubBreakpoint(LocalConfiguration.current.screenWidthDp)
    val columns = hubColumns(null, bp).columns
    // View mode hides kinds whose feature is switched off; edit mode shows everything so it can be removed.
    val shown = if (draft != null) tiles else tiles.filter { tileKindVisible(it.kind, hubFlags(ctx.session)) }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(12.dp)) {
        hubRows(shown, bp).forEach { row ->
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.Top,
            ) {
                row.forEach { cell ->
                    val t = cell.tile
                    val result = results[t.id]
                    val title = defaultTileTitle(t, result)
                    key(t.id, ctx.familyId, ctx.memberId, ctx.window) {
                    Box(Modifier.weight(cell.span.toFloat())) {
                        HubTileFrame(
                            title = title,
                            tile = t,
                            message = tileFrameMessage(t.kind, result, dataFailed, dataLoading = dataLoading),
                            editing = draft != null,
                            canMoveUp = draft != null && canMoveUp(draft, t.id),
                            canMoveDown = draft != null && canMoveDown(draft, t.id),
                            onEdit = { onEditTile(t) },
                            onMoveUp = { draft?.let { onDraft(applyHubEdit(it, HubEdit.MoveUp(t.id))) } },
                            onMoveDown = { draft?.let { onDraft(applyHubEdit(it, HubEdit.MoveDown(t.id))) } },
                            onResize = { w, h -> draft?.let { onDraft(applyHubEdit(it, HubEdit.Resize(t.id, w, h))) } },
                            onRemove = { draft?.let { onDraft(applyHubEdit(it, HubEdit.Remove(t.id))) } },
                        ) { HubTileView(t, result, title, ctx.copy(window = rangeSelOf(t.window ?: hubWindowOf(ctx.window)), resolvedWindow = result?.window ?: ctx.resolvedWindow)) }
                    }
                    }
                }
                val used = row.sumOf { it.span }
                if (used < columns) Spacer(Modifier.weight((columns - used).toFloat()))
            }
        }
    }
}

/** An empty hub: for editors the canonical first-run preview with both starts (PageSetup's visual —
 *  PageSetup itself is bound to an onboarding key and one action, see the P6 report); for viewers
 *  the plain empty state. */
@Composable
private fun HubEmptyState(canCustomize: Boolean, onAddFirst: () -> Unit, onTemplate: () -> Unit) {
    if (!canCustomize) {
        EmptyState(Icons.Outlined.Dashboard, HubCopy.EMPTY_HUB_TITLE)
        return
    }
    BlurredPreview(
        title = HubCopy.EMPTY_HUB_TITLE,
        description = HubCopy.EMPTY_BUILD_BODY,
        sample = SampleKind.CHART,
        icon = Icons.Outlined.Dashboard,
        action = {
            Button(onClick = onAddFirst, modifier = Modifier.fillMaxWidth()) { Text(HubCopy.ADD_FIRST_TILE) }
            OutlinedButton(onClick = onTemplate, modifier = Modifier.fillMaxWidth()) { Text(HubCopy.START_FROM_TEMPLATE) }
        },
    )
}

@Composable
private fun HubOverflow(
    hub: HubOut,
    editable: Boolean,
    enabled: Boolean,
    onCustomize: (() -> Unit)?,
    onHide: () -> Unit,
    onRevert: () -> Unit,
    onDelete: () -> Unit,
) {
    val actions = if (editable) hubActions(hub) else emptySet()
    if (actions.isEmpty() && onCustomize == null) return
    var open by remember { mutableStateOf(false) }
    Box {
        IconButton(onClick = { open = true }) {
            Icon(Icons.Outlined.MoreVert, contentDescription = "More actions for ${hub.title}")
        }
        DropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            if (onCustomize != null) {
                DropdownMenuItem(text = { Text(HubCopy.CUSTOMIZE) }, enabled = enabled, onClick = { open = false; onCustomize() })
            }
            if ("hide" in actions) {
                DropdownMenuItem(text = { Text(HubCopy.HIDE_HUB) }, enabled = enabled, onClick = { open = false; onHide() })
            }
            if ("revert" in actions) {
                DropdownMenuItem(text = { Text(HubCopy.REVERT_TO_TEMPLATE) }, enabled = enabled, onClick = { open = false; onRevert() })
            }
            if ("delete" in actions) {
                DropdownMenuItem(text = { Text(HubCopy.DELETE_HUB) }, enabled = enabled, onClick = { open = false; onDelete() })
            }
        }
    }
}
