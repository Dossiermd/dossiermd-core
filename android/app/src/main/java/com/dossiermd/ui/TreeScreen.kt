package com.dossiermd.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Group
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.key
import androidx.compose.ui.platform.LocalDensity
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.ScreenFooter
import androidx.compose.ui.layout.layout
import androidx.compose.ui.graphics.TransformOrigin
import kotlin.math.pow
import kotlin.math.roundToInt
import com.dossiermd.ui.design.SegmentedControl
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeout
import com.dossiermd.data.offline.OfflinePolicy
import com.dossiermd.ui.design.StatusTag
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.Constraints
import com.dossiermd.ui.theme.Space
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.data.ConnectedTreeNode
import com.dossiermd.data.ConnectedTreeResponse
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.Session
import com.dossiermd.data.TreeNode
import com.dossiermd.data.TreeResponse
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton

/**
 * Family tree — a generational **DAG graph** (like the web) and an accessible
 * degree-grouped **list**, toggleable. The graph lays nodes out by generation
 * (parents above, children below), orders each row by parent barycentre so children
 * sit under their parents, and draws parent/partner connector lines on a Canvas.
 */
@Composable
fun TreeScreen(vm: MainViewModel, session: Session, onOpenPerson: (String) -> Unit) {
    key(session.me.id, session.activeFamilyId) { TreeContent(vm, session, onOpenPerson) }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun TreeContent(vm: MainViewModel, session: Session, onOpenPerson: (String) -> Unit) {
    val repo = vm.repo
    val fid = session.activeFamilyId
    val scope = rememberCoroutineScope()
    val createMemory = rememberCreateFormMemory(repo, fid, listOf(session.me.id, session.role))
    var refresh by createMemory.state("refresh") { 0 }
    // TWIN: iOS TreeScreen.swift; scope belongs to the account/unit key above, never the network.
    var addOpen by createMemory.state("open") { false }
    var addMembers by createMemory.state<List<com.dossiermd.data.MemberDto>?>("members") { null }
    val memberWrite = rememberCreateFormWrite(repo, fid, "tree-member", memory = createMemory)
    // The person and their relationship are ONE POST /members (FamilyMemberCreate.relationship).
    val activeWrite = memberWrite
    val saving = memberWrite.editsLocked
    ConsumeQuickAdd("person") { resolve ->
        if (canEdit(session) && !activeWrite.busy) {
            addOpen = true
            resolve(QuickAddResolution.Opened)
        } else resolve(QuickAddResolution.Declined)
    }
    val tree by load(fid to refresh) { repo.api.tree(fid) }
    val members by load(fid to refresh) { repo.api.members(fid) }
    // A failed recovery read must not replace an open, filled form with a loading/error dialog.
    if (addOpen && addMembers == null) addMembers = members?.getOrNull()
    // The cross-unit tree (this unit merged with every unit reachable via confirmed
    // member links). Only offered as a mode when ≥2 units are present.
    val connected by load(fid to refresh) { repo.api.connectedTree(fid) }
    val annotationOwner = rememberFeatureReadOwner(session, listOf("family_history"), fid)
    val annotationsEnabled = session.flag("family_history")
    // Sharing revocation must not leave clinical flags sourced from a stale offline snapshot.
    val annotationRecords by key(refresh, annotationsEnabled) { featureLoad(session, listOf("family_history"), Unit) { if (annotationsEnabled) readFamilyRecords(repo, fid, annotationOwner) else emptyList() } }
    val annotationHistory by key(refresh, annotationsEnabled) { featureLoad(session, listOf("family_history"), Unit) {
        if (!annotationsEnabled || OfflineState.shortCircuit) emptyList()
        else withTimeout(OfflinePolicy.READ_DEADLINE_MS) { repo.rawApi.familyHistory(fid).entries }
    } }
    var mode by remember { mutableStateOf(TreeMode.Graph) }
    // The connected (cross-unit) tree renders as a graph by default, with a list toggle.
    var connectedGraph by remember { mutableStateOf(true) }
    var fitGraph by remember { mutableStateOf(false) }

    // Once we know there's a connected family (≥2 units) but the current mode is no
    // longer offered (it never was, here it always is), keep the selection valid.
    val connectedResp = connected?.getOrNull()
    val showConnected = (connectedResp?.units?.size ?: 0) >= 2
    if (!showConnected && mode == TreeMode.Connected) mode = TreeMode.Graph
    val annotationsLoading = annotationsEnabled && (annotationRecords == null || annotationHistory == null || tree == null || connected == null)
    val annotationsPartial = annotationsEnabled && (annotationRecords?.isFailure == true || annotationHistory?.isFailure == true || tree?.isFailure == true || connected?.isFailure == true)
    val projection = treeAnnotations(fid,
        if (mode == TreeMode.Connected) connectedAnnotationNodes(connectedResp) else localAnnotationNodes(fid, tree?.getOrNull(), connectedResp),
        // Read-safe: a failed read marks the summary as partial.
        annotationRecords?.getOrNull().orEmpty(), annotationHistory?.getOrNull().orEmpty())
    val counts = if (annotationsEnabled) projection.counts.filterValues { it > 0 || (!annotationsLoading && !annotationsPartial && projection.unassigned == 0) } else emptyMap()
    val flagSummary = when {
        !annotationsEnabled -> null
        annotationsLoading -> "Checking hereditary flags…"
        annotationsPartial -> "${projection.assigned} recorded flags · incomplete"
        else -> "${projection.assigned} hereditary ${if (projection.assigned == 1) "flag" else "flags"}"
    }


    // NB: not ScreenColumn — the graph has its own 2-D scroll, which must NOT be nested
    // inside a verticalScroll (that hands it infinite height and crashes). The content
    // sits in a bounded weight(1f) area; the list/connected modes scroll themselves.
    DossierScreen(
        scrollable = false,
        header = { ScreenHeader("Family tree",
            trailing = {
                SegmentedControl(
                    options = buildList { add("Graph" to "Graph"); add("List" to "List"); if (showConnected) add("Connected" to "Connected") },
                    selected = mode.name, onSelect = { mode = TreeMode.valueOf(it) })
            }) },
        footer = { Column {
            if (annotationsEnabled) FlowRow(Modifier.fillMaxWidth().padding(horizontal = 18.dp, vertical = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                StatusTag("You", Tone.TEAL)
                StatusTag("Hereditary flag", Tone.OCHRE)
                StatusTag("Connected family", Tone.MUTED)
            }
            ScreenFooter {
            if (canEdit(session)) Button(onClick = { addOpen = true }, enabled = !activeWrite.busy, modifier = Modifier.weight(1f), shape = RoundedCornerShape(12.dp)) { Text("Add a person") }
            if (mode == TreeMode.Graph || (mode == TreeMode.Connected && connectedGraph)) {
                OutlinedButton(onClick = { fitGraph = !fitGraph }, shape = RoundedCornerShape(12.dp)) { Text(if (fitGraph) "Actual size" else "Fit to screen") }
            }
        } } },
    ) {
        listOfNotNull((if (mode == TreeMode.Connected) connectedResp?.nodes?.mapNotNull { it.generation } else tree?.getOrNull()?.nodes?.mapNotNull { it.generation })?.distinct()?.size?.let { "$it ${if (it == 1) "generation" else "generations"}" }, flagSummary)
            .joinToString(" · ").takeIf { it.isNotBlank() }?.let { MutedText(it) }
        if (annotationsPartial) {
            MutedText("Hereditary records are unavailable from one or more sources. Counts show only available evidence.")
            TextButton(onClick = { refresh++ }) { Text("Retry hereditary records") }
        }
        if (annotationsEnabled && projection.unassigned > 0) MutedText("${projection.unassigned} hereditary ${if (projection.unassigned == 1) "flag without" else "flags without"} a matched person in this view.")
        if (addOpen && canEdit(session) && addMembers == null) {
            com.dossiermd.ui.design.FormDialog(
                onDismissRequest = { addOpen = false; addMembers = null },
                title = { Text("Add a person") },
                text = { Text(if (members == null) "Loading people before opening the form…" else "Could not load people. Try again before adding a person.") },
                confirmButton = { if (members?.isFailure == true) TextButton(onClick = { refresh++ }) { Text("Try again") } },
                dismissButton = { TextButton(onClick = { addOpen = false; addMembers = null }) { Text("Cancel") } },
            )
        }
        if ((addOpen || activeWrite.snapshot != null) && canEdit(session) && addMembers != null) {
            key(createMemory) { AddMemberDialog(
                members = addMembers.orEmpty(), open = addOpen,
                // No implicit anchor (web parity): the person chooses whom they relate to.
                defaultAnchorId = null,
                onDismiss = { if (!activeWrite.busy) { addOpen = false; if (activeWrite.snapshot == null) addMembers = null } },
                saving = activeWrite.busy, write = activeWrite,
                onRetry = { activeWrite.retry() },
                onStartNewAfterReview = { activeWrite.startNewAfterReview() },
                onSave = { member ->
                    if (canEdit(session) && !saving && !OfflineState.offline) {
                        memberWrite.runKeyed(repo, fid, session.selfMemberId.orEmpty(), "members", member,
                            write = { frozen -> repo.api.createMember(frozen.owner.familyId, frozen.requestBody(), frozen.key) },
                            onSuccess = {
                                MembersRefresh.bump()
                                addOpen = false; addMembers = null; refresh++
                                if (session.onboarding["people"] == null) vm.markOnboarding("people", "done")
                            })
                    }
                },
            ) }
        }
        // First-run setup takes over the page for a fresh, editable account that has only the
        // signed-in person — parity with the web page, which hides the tree during first-run.
        val memberCount = members?.getOrNull()?.size
        if (memberCount != null && memberCount <= 1 && onboardingActive(session, "people")) {
            PageSetup(
                session = session,
                pageKey = "people",
                icon = Icons.Outlined.Group,
                title = "Add a family member",
                description = "Track a partner, child, parent — anyone whose health you follow. Your tree and directory fill in here.",
                primaryLabel = "Add a family member",
                onPrimary = { addOpen = true },
                onSkip = { vm.markOnboarding("people", "skipped") },
            )
            return@DossierScreen
        }
        if (mode == TreeMode.Connected && connectedResp != null) {
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                FilterChip(connectedGraph, onClick = { connectedGraph = true }, label = { Text("Graph") })
                FilterChip(!connectedGraph, onClick = { connectedGraph = false }, label = { Text("List") })
            }
            Box(Modifier.weight(1f).fillMaxWidth()) {
                if (connectedGraph) {
                    FamilyTreeGraph(repo, fid, connectedResp.toGraph(fid, counts), onOpenPerson, fitGraph)
                } else {
                    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
                        ConnectedTreeList(repo, fid, connectedResp, onOpenPerson, counts)
                    }
                }
            }
            return@DossierScreen
        }
        val t = tree
        when {
            t == null -> MutedText("Loading…")
            t.isFailure -> { MutedText("Couldn't load the tree."); TextButton(onClick = { refresh++ }) { Text("Try again") } }
            t.getOrThrow().nodes.isEmpty() -> MutedText("No tree yet — add relatives to build it.")
            else -> {
                val resp = t.getOrThrow()
                Box(Modifier.weight(1f).fillMaxWidth()) {
                    if (mode == TreeMode.Graph) {
                        FamilyTreeGraph(repo, fid, resp.toGraph(counts), onOpenPerson, fitGraph)
                    } else {
                        Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
                            TreeList(repo, fid, resp, onOpenPerson, counts)
                        }
                    }
                }
            }
        }
    }
}

private enum class TreeMode { Graph, List, Connected }

// --- DAG graph -------------------------------------------------------------

private const val H_GAP = 20f
private const val V_GAP = 72f

/**
 * Normalised graph input so the SAME layout + rendering serves both the single-unit
 * tree and the cross-unit connected tree (mirrors web `lib/treeGraph.ts`).
 * `avatarMemberId` is the person's member id in the *viewing* unit (drives the photo
 * avatar + tap-to-open); a relative who lives only in another unit has none → generated
 * avatar, not tappable, tinted, with a badge naming their family.
 */
private data class GraphPerson(
    val id: String,
    val displayName: String,
    val generation: Int?,
    val isSelf: Boolean,
    val birthYear: Int?,
    val hasPhoto: Boolean,
    val avatarMemberId: String?,
    val badge: String?,
    val relation: String?,
    val hereditaryCount: Int?,
)

private data class GraphEdgeN(val from: String, val to: String, val relationType: String)

private data class GraphData(val nodes: List<GraphPerson>, val edges: List<GraphEdgeN>)

private fun TreeResponse.toGraph(counts: Map<String, Int>): GraphData = GraphData(
    nodes = nodes.map {
        GraphPerson(it.id, it.display_name, it.generation, it.is_self, it.birth_year, it.has_photo, it.id, null, it.relation ?: it.relationship_label, counts[it.id])
    },
    edges = edges.map { GraphEdgeN(it.from_member_id, it.to_member_id, it.relation_type) },
)

private fun ConnectedTreeResponse.toGraph(familyId: String, counts: Map<String, Int>): GraphData {
    val unitName = { id: String -> units.firstOrNull { it.family_id == id }?.name ?: "another family" }
    return GraphData(
        nodes = nodes.map { n ->
            val mine = n.representations.firstOrNull { it.family_id == familyId }
            val other = n.representations.firstOrNull { it.family_id != familyId }?.let { unitName(it.family_id) }
            GraphPerson(
                id = n.logical_id,
                displayName = relativeName(n.display_name, other),
                generation = n.generation,
                isSelf = n.logical_id == root_logical_id,
                birthYear = n.birth_year,
                hasPhoto = mine?.has_photo ?: false,
                avatarMemberId = mine?.member_id,
                // The stand-in for a name already says the family.
                badge = other.takeIf { mine == null && !n.display_name.isNullOrEmpty() },
                relation = n.relation, hereditaryCount = counts[n.logical_id],
            )
        },
        edges = edges.map { GraphEdgeN(it.from_logical_id, it.to_logical_id, it.relation_type) },
    )
}

@Composable
private fun FamilyTreeGraph(
    repo: DossierMDRepository,
    familyId: String,
    data: GraphData,
    onOpenPerson: (String) -> Unit,
    fit: Boolean = false,
) {
    val textScale = LocalDensity.current.fontScale.coerceAtLeast(1f)
    val nodeW = 176f * textScale
    val density = LocalDensity.current
    val textMeasurer = rememberTextMeasurer()
    val typography = MaterialTheme.typography
    // Layout uses the real measured lines, not a fixed tall box or guessed font multipliers.
    val textWidth = with(density) { (nodeW.dp - 48.dp).roundToPx() }
    fun textHeight(value: String, style: androidx.compose.ui.text.TextStyle, lines: Int): Float =
        with(density) { textMeasurer.measure(AnnotatedString(value), style = style,
            constraints = Constraints(maxWidth = textWidth), maxLines = lines).size.height.toDp().value }
    val nodeH = data.nodes.maxOfOrNull { node ->
        var height = textHeight(node.displayName + if (node.isSelf) " (you)" else "", typography.bodyMedium.copy(fontWeight = FontWeight.SemiBold), 2)
        node.relation?.let { height += textHeight(it, typography.bodySmall, 2) }
        val subtitle = listOfNotNull(node.birthYear?.let { "b. $it" }, node.badge).joinToString(" · ")
        if (subtitle.isNotBlank()) height += textHeight(subtitle, typography.bodySmall, 1)
        node.hereditaryCount?.let { count -> height += textHeight(if (count > 0) "$count hereditary" else "No recorded flags", typography.bodySmall.copy(fontWeight = if (count > 0) FontWeight.SemiBold else FontWeight.Normal), 1) + if (count > 0) Space.pillPaddingV.value * 2 else 0f }
        maxOf(34f, height) + 16f
    } ?: 80f
    val placed = data.nodes.filter { it.generation != null }
    if (placed.isEmpty()) {
        MutedText("No connected tree yet — switch to List, or add relationships.")
        return
    }

    val byGen = placed.groupBy { it.generation!! }
    val ordered = orderGenerations(byGen, data.edges)
    val gens = ordered.keys.toList()
    val maxCount = ordered.values.maxOf { it.size }
    val totalW = maxCount * nodeW + (maxCount - 1) * H_GAP
    val pos = HashMap<String, Offset>() // dp coordinates (top-left of each node)
    gens.forEachIndexed { gi, gen ->
        val list = ordered.getValue(gen)
        val rowW = list.size * nodeW + (list.size - 1) * H_GAP
        val startX = (totalW - rowW) / 2f
        list.forEachIndexed { i, n ->
            pos[n.id] = Offset(startX + i * (nodeW + H_GAP), gi * (nodeH + V_GAP))
        }
    }
    val contentW = totalW
    val contentH = gens.size * (nodeH + V_GAP)
    val lineColor = MaterialTheme.colorScheme.onSurfaceVariant
    val partnerColor = MaterialTheme.colorScheme.primary

    // `BoxWithConstraints` sits outside the scroll so it sees the real viewport width.
    // The scroll content is widened to at least that, and the fixed-width tree is
    // centred inside it — so a tree narrower than the screen is centred, while a wider
    // one collapses the slack to 0 and stays left-aligned + horizontally scrollable.
    BoxWithConstraints(Modifier.fillMaxSize()) {
        val viewportW = maxWidth
        val scale = if (fit) minOf(1f, maxWidth.value / contentW, maxHeight.value / contentH).coerceAtLeast(0.01f) else 1f
        Box(
            Modifier
                .fillMaxSize()
                .horizontalScroll(rememberScrollState())
                .verticalScroll(rememberScrollState()),
        ) {
            Box(
                Modifier
                    .width(maxOf((contentW * scale).dp, viewportW))
                    .height((contentH * scale).dp),
                contentAlignment = Alignment.TopCenter,
            ) {
                Box(Modifier.layout { measurable, constraints ->
                    val placeable = measurable.measure(constraints.copy(minWidth = 0, minHeight = 0, maxWidth = androidx.compose.ui.unit.Constraints.Infinity, maxHeight = androidx.compose.ui.unit.Constraints.Infinity))
                    layout((placeable.width * scale).roundToInt(), (placeable.height * scale).roundToInt()) {
                        placeable.placeWithLayer(0, 0) { scaleX = scale; scaleY = scale; transformOrigin = TransformOrigin(0f, 0f) }
                    }
                }.width(contentW.dp).height(contentH.dp)) {
            Canvas(Modifier.matchParentSize().semantics { contentDescription = "Family tree diagram; people listed below" }) {
                val w = 2.dp.toPx()
                data.edges.forEach { e ->
                    val a = pos[e.from] ?: return@forEach
                    val b = pos[e.to] ?: return@forEach
                    when (e.relationType) {
                        "parent" -> {
                            // Orthogonal elbow: down from parent, across, down to child.
                            val sx = (a.x + nodeW / 2).dp.toPx()
                            val sy = (a.y + nodeH).dp.toPx()
                            val ex = (b.x + nodeW / 2).dp.toPx()
                            val ey = b.y.dp.toPx()
                            val midY = (sy + ey) / 2f
                            drawLine(lineColor, Offset(sx, sy), Offset(sx, midY), w)
                            drawLine(lineColor, Offset(sx, midY), Offset(ex, midY), w)
                            drawLine(lineColor, Offset(ex, midY), Offset(ex, ey), w)
                        }
                        "partner" -> drawLine(
                            color = partnerColor,
                            start = Offset((a.x + nodeW / 2).dp.toPx(), (a.y + nodeH / 2).dp.toPx()),
                            end = Offset((b.x + nodeW / 2).dp.toPx(), (b.y + nodeH / 2).dp.toPx()),
                            strokeWidth = w,
                        )
                        // sibling links are implied by shared parents; not drawn
                    }
                }
            }
                placed.forEach { n ->
                    val p = pos[n.id] ?: return@forEach
                    Box(Modifier.offset(p.x.dp, p.y.dp).size(nodeW.dp, nodeH.dp)) {
                        NodeBox(repo, familyId, n, onOpenPerson)
                    }
                }
            }
            }
        }
    }
}

/** A recorded-status marker, never a prediction of familial risk. Text/counts remain beside it. */
@Composable
private fun TreeStatusDot(count: Int?) {
    val description = when {
        count == null -> "Recorded status unavailable"
        count > 0 -> "Recorded hereditary flag"
        else -> "No recorded hereditary flags"
    }
    Box(Modifier.size(8.dp).clip(androidx.compose.foundation.shape.CircleShape)
        .background(if (count != null && count > 0) com.dossiermd.ui.theme.toneColor(Tone.OCHRE)
            else MaterialTheme.colorScheme.onSurfaceVariant)
        .semantics { contentDescription = description })
}

@Composable
private fun NodeBox(repo: DossierMDRepository, familyId: String, n: GraphPerson, onOpenPerson: (String) -> Unit) {
    // A relative who lives only in another unit has no member record here: not tappable,
    // tinted + outlined (mirrors the connected list's dashed cross-unit rows).
    val tappable = n.avatarMemberId != null
    val tint = MaterialTheme.colorScheme.primary
    val borderColor = when {
        n.isSelf -> tint
        !tappable -> tint.copy(alpha = 0.5f)
        else -> MaterialTheme.colorScheme.outlineVariant
    }
    Surface(
        modifier = Modifier
            .fillMaxSize()
            .then(if (tappable) Modifier.clickable { onOpenPerson(n.avatarMemberId!!) } else Modifier),
        shape = RoundedCornerShape(10.dp),
        // Opaque so connector lines stay behind; cross-unit people get a faint tint.
        color = if (n.isSelf) toneTint(Tone.TEAL) else if (tappable) MaterialTheme.colorScheme.surface else tint.copy(alpha = 0.06f),
        border = BorderStroke(if (n.isSelf) 2.dp else 1.dp, borderColor),
        contentColor = MaterialTheme.colorScheme.onSurface,
        shadowElevation = 2.dp,
    ) {
        Row(
            Modifier.fillMaxSize().padding(8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            if (n.hasPhoto && n.avatarMemberId != null) {
                MemberAvatar(repo, familyId, n.avatarMemberId, n.displayName, true, size = 24.dp)
            } else {
                TreeStatusDot(n.hereditaryCount)
            }
            Column(Modifier.weight(1f)) {
                Text(
                    n.displayName + if (n.isSelf) " (you)" else "",
                    style = MaterialTheme.typography.bodyMedium,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                )
                n.relation?.let { Text(it, style = MaterialTheme.typography.bodySmall, maxLines = 2, overflow = TextOverflow.Ellipsis) }
                val sub = listOfNotNull(n.birthYear?.let { "b. $it" }, n.badge).joinToString(" · ")
                if (sub.isNotBlank()) {
                    Text(
                        sub,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                n.hereditaryCount?.let { count ->
                    if (count > 0) StatusTag("$count hereditary", Tone.OCHRE)
                    else Text("No recorded flags", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
        }
    }
}

/**
 * Order each generation to minimise crossings: iterative barycentre (children align
 * under parents going down; parents align over children going up), partners kept
 * adjacent, and a sibling/partner fallback so a node with no parent edges (e.g. a
 * sibling that was never given shared-parent edges) still sits next to its family.
 */
private fun orderGenerations(
    byGen: Map<Int, List<GraphPerson>>,
    edges: List<GraphEdgeN>,
): LinkedHashMap<Int, List<GraphPerson>> {
    val gens = byGen.keys.sorted()
    val parents = HashMap<String, MutableList<String>>()
    val children = HashMap<String, MutableList<String>>()
    val partners = HashMap<String, MutableList<String>>()
    val siblings = HashMap<String, MutableList<String>>()
    edges.forEach { e ->
        when (e.relationType) {
            "parent" -> {
                children.getOrPut(e.from) { mutableListOf() }.add(e.to)
                parents.getOrPut(e.to) { mutableListOf() }.add(e.from)
            }
            "partner" -> {
                partners.getOrPut(e.from) { mutableListOf() }.add(e.to)
                partners.getOrPut(e.to) { mutableListOf() }.add(e.from)
            }
            "sibling" -> {
                siblings.getOrPut(e.from) { mutableListOf() }.add(e.to)
                siblings.getOrPut(e.to) { mutableListOf() }.add(e.from)
            }
        }
    }
    val order = HashMap<Int, List<GraphPerson>>()
    gens.forEach { order[it] = byGen.getValue(it) }
    fun idx(g: Int, id: String) = order[g]?.indexOfFirst { it.id == id } ?: -1

    repeat(8) { iter ->
        val down = iter % 2 == 0
        val seq = if (down) gens else gens.asReversed()
        for (g in seq) {
            val list = order.getValue(g)
            val nbrGen = if (down) g - 1 else g + 1
            val nbrMap = if (down) parents else children
            val base = HashMap<String, Double>()
            list.forEachIndexed { i, n ->
                val nbrs = if (order.containsKey(nbrGen)) {
                    nbrMap[n.id].orEmpty().map { idx(nbrGen, it) }.filter { it >= 0 }
                } else {
                    emptyList()
                }
                base[n.id] = if (nbrs.isNotEmpty()) {
                    nbrs.map { it.toDouble() }.average()
                } else {
                    val same = (siblings[n.id].orEmpty() + partners[n.id].orEmpty())
                        .map { idx(g, it) }.filter { it >= 0 && it != i }
                    if (same.isNotEmpty()) same.map { it.toDouble() }.average() else i.toDouble()
                }
            }
            val key = HashMap<String, Double>()
            list.forEach { n ->
                val mate = partners[n.id].orEmpty().firstOrNull { m -> list.any { it.id == m } }
                key[n.id] = if (mate != null) (base.getValue(n.id) + base.getValue(mate)) / 2.0 else base.getValue(n.id)
            }
            val sorted = list.sortedWith(compareBy({ key.getValue(it.id) }, { idx(g, it.id) }))
            order[g] = pullPartnersAdjacent(sorted, partners)
        }
    }
    val result = LinkedHashMap<Int, List<GraphPerson>>()
    gens.forEach { result[it] = order.getValue(it) }
    return result
}

private fun pullPartnersAdjacent(list: List<GraphPerson>, partners: Map<String, List<String>>): List<GraphPerson> {
    val result = ArrayList<GraphPerson>(list.size)
    val placed = HashSet<String>()
    list.forEach { n ->
        if (n.id in placed) return@forEach
        result.add(n)
        placed.add(n.id)
        partners[n.id].orEmpty().forEach { pid ->
            list.firstOrNull { it.id == pid && it.id !in placed }?.let {
                result.add(it)
                placed.add(it.id)
            }
        }
    }
    return result
}

// --- degree-grouped list ---------------------------------------------------

@Composable
internal fun TreeList(
    repo: DossierMDRepository,
    familyId: String,
    resp: TreeResponse,
    onOpenPerson: (String) -> Unit,
    counts: Map<String, Int> = emptyMap(),
    onReadFailure: (Throwable) -> Unit = {},
) {
    val groups = resp.nodes.groupBy { it.degree }
    groups.keys.filterNotNull().sorted().forEach { degree ->
        DegreeGroup(
            degreeLabel(degree),
            groups.getValue(degree),
            repo,
            familyId,
            onOpenPerson,
            counts,
            onReadFailure,
        )
    }
    // Degree-less people (partners / in-laws like a connected relative's spouse) aren't
    // blood relatives, but most carry a derived `relation` label ("Sister-in-law"). Show
    // them in their own group (each row labelled by `relation`) rather than dropping them;
    // only those with no derivable relation at all fall into the generic bucket.
    groups[null]?.let { others ->
        val (related, unrelated) = others.partition { it.relation != null }
        if (related.isNotEmpty()) {
            DegreeGroup(
                "Partners & in-laws",
                related,
                repo,
                familyId,
                onOpenPerson,
                counts,
                onReadFailure,
            )
        }
        if (unrelated.isNotEmpty()) {
            DegreeGroup(
                "Not blood-related (in this family)",
                unrelated,
                repo,
                familyId,
                onOpenPerson,
                counts,
                onReadFailure,
            )
        }
    }
}

@Composable
private fun DegreeGroup(
    title: String,
    nodes: List<TreeNode>,
    repo: DossierMDRepository,
    familyId: String,
    onOpenPerson: (String) -> Unit,
    counts: Map<String, Int>,
    onReadFailure: (Throwable) -> Unit,
) {
    SectionCard(title) {
        nodes
            .sortedBy { it.generation ?: 0 }
            .forEach { n ->
                RowItem(
                    title = n.display_name + if (n.is_self) " (you)" else "",
                    subtitle = nodeSubtitle(n),
                    trailing = counts[n.id]?.let { count -> { StatusTag("$count hereditary", if (count > 0) Tone.OCHRE else Tone.MUTED) } },
                    onClick = { onOpenPerson(n.id) },
                    leading = {
                        MemberAvatar(
                            repo,
                            familyId,
                            n.id,
                            n.display_name,
                            n.has_photo,
                            onReadFailure = onReadFailure,
                            photoScanStatus = n.photo_scan_status,
                        )
                    },
                )
            }
    }
}

// --- connected (cross-unit) family list ------------------------------------

/**
 * The combined cross-family tree (this unit merged with every unit reachable via
 * confirmed member links), shown as a degree-grouped list — parity with the web
 * `ConnectedFamilyCard`. Mirrors its logic exactly: exclude the root, sort by
 * `degree ?? 99`, group by a heading = `relation` ?: (degree → degreeLabel else
 * "In-laws & partners"). A person represented in the current family is clickable
 * (navigates to that member); people who only live in another unit are read-only.
 */
@Composable
private fun ConnectedTreeList(
    repo: DossierMDRepository,
    familyId: String,
    resp: ConnectedTreeResponse,
    onOpenPerson: (String) -> Unit,
    counts: Map<String, Int>,
) {
    val unitName = { id: String -> resp.units.firstOrNull { it.family_id == id }?.name ?: "another family" }
    // A node's heading: its kinship label when known (so partners/in-laws — whose
    // blood `degree` is null — still appear with a meaningful label), else its degree
    // of relatedness, else a catch-all for non-blood people with no derivable label.
    val headingOf = { n: ConnectedTreeNode ->
        n.relation ?: (n.degree?.let { degreeLabel(it) } ?: "In-laws & partners")
    }
    // Relatives beyond yourself, blood relatives first (closest first), then non-blood
    // (degree null: partners/in-laws). Stable within each group (LinkedHashMap).
    val relatives = resp.nodes
        .filter { it.logical_id != resp.root_logical_id }
        .sortedBy { it.degree ?: 99 }
    val groups = LinkedHashMap<String, MutableList<ConnectedTreeNode>>()
    relatives.forEach { groups.getOrPut(headingOf(it)) { mutableListOf() }.add(it) }

    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        MutedText("Relatives across ${resp.units.size} linked families. Add member links on a connection to grow this.")
        if (relatives.isEmpty()) {
            MutedText("No linked relatives yet — confirm member links on a connection.")
        } else {
            groups.forEach { (heading, people) ->
                SectionCard(heading) {
                    people.forEach { n ->
                        // The representation in the CURRENT family makes the node navigable;
                        // a person who only lives in another unit (e.g. a connected account's
                        // spouse) is shown read-only.
                        val mine = n.representations.firstOrNull { it.family_id == familyId }
                        // Which OTHER unit this person comes from (if any), to badge their origin.
                        val otherUnit = n.representations.firstOrNull { it.family_id != familyId }?.let { unitName(it.family_id) }
                        val name = relativeName(n.display_name, otherUnit)
                        // A person who exists only in another account is outlined (dashed border
                        // + tint) to show they belong to a different family unit.
                        val fromOther = mine == null
                        val tint = MaterialTheme.colorScheme.primary
                        val rowMod = if (fromOther) {
                            Modifier
                                .clip(RoundedCornerShape(8.dp))
                                .background(tint.copy(alpha = 0.05f))
                                .dashedBorder(tint.copy(alpha = 0.5f))
                                .padding(horizontal = 8.dp)
                        } else {
                            Modifier
                        }
                        Box(rowMod) {
                            RowItem(
                                title = name,
                                trailing = counts[n.logical_id]?.let { count -> { StatusTag("$count hereditary", if (count > 0) Tone.OCHRE else Tone.MUTED) } },
                                subtitle = connectedSubtitle(n, otherUnit),
                                onClick = mine?.let { { onOpenPerson(it.member_id) } },
                                leading = {
                                    MemberAvatar(repo, familyId, mine?.member_id ?: n.logical_id, name, hasPhoto = false)
                                },
                            )
                        }
                    }
                }
            }
        }
    }
}

private fun connectedSubtitle(n: ConnectedTreeNode, otherUnitName: String?): String = listOfNotNull(
    n.birth_year?.let { "b. $it" },
    if (n.is_deceased) "deceased" else null,
    // The stand-in for a name already says the family.
    otherUnitName.takeUnless { n.display_name.isNullOrEmpty() },
).joinToString(" · ").ifBlank { "Relative" }

private fun degreeLabel(degree: Int): String {
    val base = when (degree) {
        0 -> "You"
        1 -> "1st-degree relatives"
        2 -> "2nd-degree relatives"
        3 -> "3rd-degree relatives"
        else -> "${degree}th-degree relatives"
    }
    // Shared DNA is a pure function of degree — a clinically-relevant number (risk scales
    // with it) that costs nothing to show alongside the relatedness a degree already names.
    if (degree < 1) return base
    val sharedPercent = (0.5.pow(degree) * 100).roundToInt()
    return "$base · $sharedPercent% shared"
}

private fun nodeSubtitle(n: TreeNode): String = listOfNotNull(
    // Derived kinship relative to the root wins ("Father"), else the stored hint.
    n.relation ?: n.relationship_label,
    n.sex?.replaceFirstChar { it.uppercase() },
    n.birth_year?.let { "b. $it" },
    if (n.is_deceased) "deceased" else null,
).joinToString(" · ").ifBlank { "Relative" }

/** A rounded dashed border — marks connected people who belong to another account. */
private fun Modifier.dashedBorder(color: Color, radius: Dp = 8.dp): Modifier = drawBehind {
    drawRoundRect(
        color = color,
        cornerRadius = CornerRadius(radius.toPx()),
        style = Stroke(width = 2f, pathEffect = PathEffect.dashPathEffect(floatArrayOf(8f, 6f))),
    )
}
