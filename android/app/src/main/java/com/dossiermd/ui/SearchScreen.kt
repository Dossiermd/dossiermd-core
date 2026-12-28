package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.key
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.platform.testTag
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.ensureActive
import kotlin.coroutines.coroutineContext
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Close
import androidx.compose.material.icons.outlined.Forum
import androidx.compose.material.icons.outlined.Medication
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.TableChart
import androidx.compose.material.icons.outlined.Timeline
import androidx.compose.material.icons.outlined.UploadFile
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import com.dossiermd.ui.design.LocalScreenBack
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.SearchHit
import com.dossiermd.data.operatorFlagValue
import com.dossiermd.data.Session
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.design.StatusTagPlacement
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint
import kotlinx.coroutines.delay

/** A jump destination for the search "Go to" list — built from the nav groups in AppRoot so
 *  it stays in lockstep with the drawer (the mobile equivalent of the web command palette's
 *  "Go to" section). */
data class SearchJumpTarget(
    val label: String,
    val route: String,
    val icon: ImageVector,
    val flag: String?,
    // The parent nav-hub's own label, for a hub CHILD target (e.g. "Nutrition" for its
    // "Today"/"Trends" children) — so typing the hub's name still finds its children, not just
    // their own labels. Null for a non-hub target. Twin: web GlobalSearch.tsx `parentLabel`.
    val parentLabel: String? = null,
)

/**
 * Global "search or jump to" — the mobile equivalent of the web ⌘K command palette
 * (web/src/components/GlobalSearch.tsx): debounced search across people, documents, records
 * (decrypted titles) and lab panels, **plus** a "Go to" navigation list and "Quick actions"
 * (which reuse the quick-add mechanism, so the add form auto-opens on the target screen).
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun SearchScreen(
    repo: DossierMDRepository,
    session: Session,
    /** The person the palette's create rows act on: the shell's quick-add person (the header's
     *  active local person, else the signed-in user's own — the "＋" sheet's rule),
     *  or null with no personal record. */
    personId: String?,
    gotoTargets: List<SearchJumpTarget>,
    onOpenPerson: (String) -> Unit,
    onOpen: (SearchHit) -> Unit,
    onJump: (String) -> Unit,
    onQuickAdd: (route: String, key: String) -> Unit,
    onCancel: () -> Unit = {},
    /** Whether the shell has read the family's people. Then no [personId] means nobody to add for. */
    peopleKnown: Boolean = false,
) {
    val generation by repo.tokens.formEpoch.collectAsState()
    key(repo, session.me.id, session.activeFamilyId, session.selfMemberId, personId, generation) {
        SearchContent(repo, session, personId, gotoTargets, onOpenPerson, onOpen, onJump, onQuickAdd, onCancel, peopleKnown)
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun SearchContent(
    repo: DossierMDRepository,
    session: Session,
    personId: String?,
    gotoTargets: List<SearchJumpTarget>,
    onOpenPerson: (String) -> Unit,
    onOpen: (SearchHit) -> Unit,
    onJump: (String) -> Unit,
    onQuickAdd: (String, String) -> Unit,
    onCancel: () -> Unit,
    peopleKnown: Boolean,
) {
    val fid = session.activeFamilyId
    val searchIdentity = Triple(repo, session.me.id, fid)
    var query by remember(searchIdentity) { mutableStateOf("") }
    var hits by remember(searchIdentity) { mutableStateOf<List<SearchHit>>(emptyList()) }
    var loading by remember(searchIdentity) { mutableStateOf(false) }
    var truncated by remember(searchIdentity) { mutableStateOf(false) }

    var error by remember(searchIdentity) { mutableStateOf(false) }
    var refresh by remember(searchIdentity) { mutableStateOf(0) }
    var navigationOpen by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val currentSession by rememberUpdatedState(session)
    val generation = remember { repo.tokens.formEpoch.value }
    var live by remember { mutableStateOf(true) }
    var selectionJob by remember { mutableStateOf<Job?>(null) }
    var selectionError by remember { mutableStateOf<String?>(null) }
    var retryHit by remember { mutableStateOf<SearchHit?>(null) }
    var selecting by remember { mutableStateOf(false) }
    DisposableEffect(Unit) { onDispose { live = false; selectionJob?.cancel() } }
    fun current() = live && generation == repo.tokens.formEpoch.value
    fun clearSelection() {
        selectionJob?.cancel(); selectionJob = null
        selecting = false; selectionError = null; retryHit = null
    }
    fun leave(action: () -> Unit) {
        clearSelection(); hits = emptyList(); query = ""; truncated = false; live = false
        action()
    }
    fun openHit(hit: SearchHit) {
        if (!current() || selecting) return
        selectionError = null; retryHit = null
        if (hit.kind != "supplement") {
            leave { if (searchHitOpensDirectly(hit.kind)) onOpen(hit) else hit.member_id?.let(onOpenPerson) }
            return
        }
        val memberId = hit.member_id
        if (memberId == null) { selectionError = "This item is no longer available."; return }
        fun openResolved(resolved: SearchHit) {
            val flag = if (resolved.regimen_kind == "medication") "medications" else "supplements"
            if (!operatorFlagValue(currentSession.featureFlags, flag)) {
                selectionError = "This item is currently unavailable."
            } else leave { onOpen(resolved) }
        }
        if (hit.regimen_kind in listOf("medication", "supplement")) { openResolved(hit); return }
        selecting = true
        selectionJob = scope.launch {
            val result = boundedRead { repo.rawApi.supplements(fid, memberId, includeInactive = true) }
            coroutineContext.ensureActive()
            if (current()) {
                result.onSuccess { rows ->
                    val item = rows.firstOrNull { it.id == hit.id && it.member_id == memberId }
                    if (item == null || item.kind !in listOf("medication", "supplement")) {
                        selectionError = "This item is no longer available."
                    } else openResolved(hit.copy(regimen_kind = item.kind))
                }.onFailure {
                    selectionError = "Couldn't open this item. Try again."
                    retryHit = hit
                }
                selecting = false
            }
        }
    }

    // Twins: web GlobalSearch.tsx / iOS SearchScreen.swift. Debounce raw edits, including
    // whitespace and edit-back, even when the trimmed query stays the same.
    LaunchedEffect(searchIdentity, query, refresh, OfflineState.recoveryVersion) {
        error = false
        hits = emptyList(); truncated = false
        val q = query.trim()
        if (q.length < 2) {
            hits = emptyList()
            loading = false
            return@LaunchedEffect
        }
        loading = true
        delay(250)
        // Bounded like every screen read: on a link that trickles bytes the socket timers never
        // fire, and the error + Retry below was unreachable for as long as the trickle lasted.
        // A new keystroke cancels this run, which [boundedRead] rethrows rather than reports.
        val result = boundedRead { repo.rawApi.search(fid, q, includeOwnPrivateRegimen = true) }
        coroutineContext.ensureActive()
        if (current()) {
            result.onSuccess { hits = it.hits; truncated = it.truncated }
                .onFailure { hits = emptyList(); error = true }
            loading = false
        }
    }

    val visibleHits = hits.filter { hit ->
        hit.kind != "supplement" || when (hit.regimen_kind) {
            "medication" -> operatorFlagValue(session.featureFlags, "medications")
            "supplement" -> operatorFlagValue(session.featureFlags, "supplements")
            else -> true
        }
    }
    val q = query.trim()
    val ql = q.lowercase()

    // Quick actions — create flows reuse the quick-add mechanism (the dialog auto-opens on the
    // target screen via PendingAdd); the rest just navigate. Mirrors the web palette's actions.
    // The create rows ARE add-sheet targets, looked up by key rather than declared a second time
    // here: same route, same intent key, same flag gating. "Log a dose" used to route to
    // `person/{me}` with a key nothing consumed, so it navigated to a profile and opened no form
    // at all. Taking the route from the registry means the palette cannot drift away from the
    // sheet, and cannot emit an intent with no consumer.
    // Until the shell has read the people, the registry's fallbacks apply (self, then the
    // un-scoped hub). After that, a family with nobody to add for is offered nothing.
    val addRows = quickAddTargets(session, personId, rosterResolved = peopleKnown).mapNotNull { target ->
        SEARCH_ADD_ROWS[target.key]?.let { row ->
            QuickActionItem(row.first, row.second, row.third, target.route, target.key, null)
        }
    }
    val quickActions = listOfNotNull(
        if (peopleKnown && personId == null) null
        else QuickActionItem("Log a reading", Icons.Outlined.Timeline, Tone.TEAL, personId?.let { "person/$it/reading" } ?: "measurements", null, null),
    ) + addRows + listOf(
        QuickActionItem("Ask the assistant", Icons.Outlined.Forum, Tone.TEAL, "assistant", null, "assistant"),
        QuickActionItem("Measurement data table", Icons.Outlined.TableChart, Tone.SAGE, "measurement-data", null, "measurements"),
    )

    // Go to — the real nav (flag-filtered), narrowed by the query.
    val gotos = gotoTargets
        .filter { it.flag == null || session.flag(it.flag) }
        .filter {
            ql.isEmpty() || it.label.lowercase().contains(ql) ||
                it.parentLabel?.lowercase()?.contains(ql) == true ||
                navAliasMatches(it.route, ql)
        }
    // Quick actions. Create flows (addKey set) are hidden for read-only viewers.
    val qas = quickActions
        .filter { it.flag == null || session.flag(it.flag) }
        .filter { it.addKey == null || canEdit(session) }
        .filter { ql.isEmpty() || it.label.lowercase().contains(ql) }

    // The shared scaffold, which this was the one screen in the app not to use:
    // it hand-rolled a header band and a `verticalScroll` Column, so it
    // alone drew its title, divider and gutters by hand and could not carry a shell slot. The
    // field and Cancel keep the positions the drawing gives them — a pill field with Cancel
    // beside it on the card band — by riding the header's own `below` and `trailing` slots.
    // Cancel is this screen's drawn exit; the shell's Back would be a second one.
    CompositionLocalProvider(LocalScreenBack provides null) {
        LazyScreenColumn(
            title = "Search",
            trailing = { TextButton(onClick = { leave(onCancel) }) { Text("Cancel") } },
            below = {
                OutlinedTextField(
                    value = query,
                    onValueChange = { clearSelection(); hits = emptyList(); query = it },
                    placeholder = { Text("Search or jump to…") },
                    leadingIcon = {
                        Icon(
                            Icons.Outlined.Search,
                            contentDescription = null,
                            tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    },
                    trailingIcon = if (query.isNotEmpty()) ({
                        IconButton(onClick = { clearSelection(); hits = emptyList(); query = "" }) {
                            Icon(
                                Icons.Outlined.Close,
                                contentDescription = "Clear search",
                                tint = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }) else null,
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                    shape = RoundedCornerShape(12.dp),
                )
            },
            bodyContentModifier = Modifier.imePadding(),
        ) {
            // Results — only while actively searching (2+ chars).
            if (q.length >= 2) {
                item {
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        when {
                            loading -> CircularProgressIndicator(Modifier.size(20.dp))
                            error -> {
                                MutedText("Search couldn't load. Your query is still here.")
                                OutlinedButton(onClick = { refresh++ }) { Text("Retry") }
                            }
                            visibleHits.isEmpty() -> if (!truncated) MutedText("No matches.")
                            else -> {
                                SectionLabel("${visibleHits.size} result${if (visibleHits.size == 1) "" else "s"}")
                                // One card holding every row, as the drawing has it — the hits are
                                // server-capped (`truncated` says so), so this is a short list, not
                                // the long homogeneous one a lazy `items` would be for.
                                SectionCard {
                                    visibleHits.forEachIndexed { i, h ->
                                        SearchResultRow(
                                            hit = h,
                                            onClick = { openHit(h) },
                                        )
                                        if (i != visibleHits.lastIndex) {
                                            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                                        }
                                    }
                                }
                            }
                        }
                        // Twins: web GlobalSearch.tsx / iOS SearchScreen.swift. A scan cap can leave zero hits.
                        if (!loading && !error && truncated) MutedText("Some results are not shown. Refine your search.")
                    }
                }
            }

            if (selecting || selectionError != null) item {
                Column {
                    if (selecting) MutedText("Opening item…")
                    selectionError?.let { MutedText(it) }
                    retryHit?.let { hit -> OutlinedButton(onClick = { openHit(hit) }) { Text("Retry") } }
                }
            }
            item {
                Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    MutedText("Search includes document text and records available for processing. Your own private medications and supplements are included while this app is unlocked. Other private entries are excluded.")
                    if (q.isNotEmpty()) {
                        TextButton(
                            onClick = { navigationOpen = !navigationOpen },
                            contentPadding = PaddingValues(0.dp),
                        ) {
                            Text(if (navigationOpen) "Hide navigation and actions" else "Navigation and actions")
                        }
                    }
                }
            }
            if ((q.isEmpty() || navigationOpen) && gotos.isNotEmpty()) {
                item {
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        SectionLabel("Go to")
                        SectionCard {
                            gotos.forEachIndexed { i, t ->
                                PaletteRow(t.icon, Tone.MUTED, t.label) { leave { onJump(t.route) } }
                                if (i != gotos.lastIndex) {
                                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                                }
                            }
                        }
                    }
                }
            }
            if ((q.isEmpty() || navigationOpen) && qas.isNotEmpty()) {
                item {
                    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                        SectionLabel("Quick actions")
                        SectionCard {
                            qas.forEachIndexed { i, a ->
                                PaletteRow(a.icon, a.tone, a.label) {
                                    leave { if (a.addKey != null) onQuickAdd(a.route, a.addKey) else onJump(a.route) }
                                }
                                if (i != qas.lastIndex) {
                                    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

/** The add-sheet targets the palette repeats as create rows, with the wording and tone the
 *  palette gives them ("Log a dose", not the sheet's "Dose"). Keyed on [AddTarget.key], so the
 *  route and the gating come from `quickAddTargets` and only the presentation lives here. */
private val SEARCH_ADD_ROWS: Map<String, Triple<String, ImageVector, Tone>> = mapOf(
    "dose" to Triple("Log a dose", Icons.Outlined.Medication, Tone.CLAY),
    "document" to Triple("Upload a document", Icons.Outlined.UploadFile, Tone.STEEL),
)

private data class QuickActionItem(
    val label: String,
    val icon: ImageVector,
    val tone: Tone,
    val route: String,
    /** Quick-add key (auto-opens the add form on the target screen); null = plain navigation. */
    val addKey: String?,
    val flag: String?,
)

/** A "Go to" / quick-action row: tone icon tile + label + chevron. */
@Composable
private fun PaletteRow(icon: ImageVector, tone: Tone, title: String, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clickable(onClick = onClick).padding(vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Box(
            Modifier.size(36.dp).clip(RoundedCornerShape(10.dp)).background(toneTint(tone)),
            contentAlignment = Alignment.Center,
        ) {
            Icon(icon, contentDescription = null, tint = toneColor(tone), modifier = Modifier.size(18.dp))
        }
        Text(
            title,
            style = MaterialTheme.typography.titleSmall,
            fontWeight = FontWeight.Medium,
            modifier = Modifier.weight(1f),
        )
        Icon(
            Icons.AutoMirrored.Outlined.KeyboardArrowRight,
            contentDescription = null,
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/**
 * One search result: the **kind**, then the title, then where it came from, then a chevron.
 *
 * The kind leads because the kind is what the frame is about (v3-15 draws LAB / DOC / RECORD down
 * the left edge): a list mixing a lab value, a scanned letter and a condition is unreadable until
 * each row says which it is. It used to lead with a tone-filled icon tile, which encoded the same
 * fact in a colour and a glyph and left people to decode it — and tone is never the only signal
 * here (`design/StatusTag`). The trailing "Person" pill is gone with it: it said in a second place
 * what the leading tag now says once.
 */
@Composable
private fun SearchResultRow(
    hit: SearchHit,
    onClick: () -> Unit,
) {
    // The tag does not grow with the type (`design/StatusTag`), so past the font scale at which
    // the design system moves a trailing tag off the row's edge it stops being a leading column
    // too: an 11.5sp pill beside 2x type leaves about half the row for the title, and
    // "Endocrinology letter" broke as "Endocrinolo / gy letter". Above the limit it sits over
    // the title instead, and the row grows rather than truncating.
    val stacked = LocalDensity.current.fontScale > StatusTagPlacement.TRAILING_LIMIT
    Row(
        Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
            .padding(vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        if (!stacked) StatusTag(searchResultLabel(hit), searchKindTone(hit.kind), modifier = Modifier.testTag("search-kind-${hit.id}"))
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            if (stacked) StatusTag(searchResultLabel(hit), searchKindTone(hit.kind), modifier = Modifier.testTag("search-kind-${hit.id}"))
            Text(hit.title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Medium)
            Text(
                hit.subtitle ?: searchResultLabel(hit),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        Icon(
            Icons.AutoMirrored.Outlined.KeyboardArrowRight,
            contentDescription = null,
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

private fun searchKindTone(kind: String): Tone = when (kind) {
    "document", "collection", "lab_panel" -> Tone.STEEL
    "record" -> Tone.CLAY
    "supplement" -> Tone.OCHRE
    "food", "measurement" -> Tone.SAGE
    "workout", "event", "care_provider", "member" -> Tone.TEAL
    else -> Tone.MUTED
}

private fun kindLabel(kind: String): String = when (kind) {
    "member" -> "Person"
    "document" -> "Document"
    "collection" -> "Scan collection"
    "record" -> "Record"
    "lab_panel" -> "Lab panel"
    "supplement" -> "Supplement"
    "food" -> "Food"
    "workout" -> "Workout"
    "event" -> "Event"
    "measurement" -> "Measurement"
    "care_provider" -> "Care provider"
    else -> kind
}

// Twins: iOS Screens/SearchScreen.swift; entity icon/tone still use hit.kind.
internal fun searchResultLabel(hit: SearchHit): String =
    if (hit.kind == "supplement") when (hit.regimen_kind) {
        "medication" -> "Medication"
        "supplement" -> "Supplement"
        else -> "Regimen"
    } else kindLabel(hit.kind)
