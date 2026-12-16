package com.dossiermd.ui.help

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.CheckCircle
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material.icons.outlined.Lightbulb
import androidx.compose.material.icons.outlined.RadioButtonUnchecked
import androidx.compose.material.icons.outlined.Schedule
import androidx.compose.material.icons.outlined.Search
import androidx.compose.material.icons.outlined.Warning
import androidx.compose.material3.TextButton
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RowTrail
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.EmptyState
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.ScreenColumn
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.design.ListDetailLayout
import com.dossiermd.ui.design.isTwoPane
import com.dossiermd.ui.theme.successColor

/**
 * In-app help center — the Android mirror of web/src/pages/HelpCenter.tsx. ONE screen
 * that switches between a category/article browser, a search-results list, and an
 * article-detail view, all driven by the shared [HELP_CATEGORIES] / [HELP_ARTICLES]
 * registry. Article action buttons deep-link into the app via [onNavigate].
 *
 * [isRouteEnabled] answers "is the feature this article is ABOUT shipped here?" — the caller
 * (ui/AppRoot.kt) derives it from the nav registry, exactly as web does. Permissive by default,
 * mirroring the shared package's optional predicate.
 */
@Composable
fun HelpScreen(
    onNavigate: (String) -> Unit,
    onVote: (String, Boolean) -> Unit = { _, _ -> },
    isRouteEnabled: (String) -> Boolean = { true },
    initialSlug: String? = null,
    // The "Was this helpful?" row. Off when the server takes no votes (the `feedback` flag).
    // Twins: shared HelpChrome.showArticleVotes ↔ iOS HelpScreen.
    showVotes: Boolean = true,
) {
    // Local navigation state: which article is open (null = the browse/search view).
    var openSlug by rememberSaveable { mutableStateOf(initialSlug) }
    var query by remember { mutableStateOf("") }
    val normalizedQuery = foldHelp(query)
    var browseAll by remember { mutableStateOf(false) }
    val searchFocus = remember { FocusRequester() }
    var focusSearch by remember { mutableStateOf(false) }
    val twoPane = isTwoPane()
    val curatedGroups = listOf(
        "Privacy & encryption" to listOf("how-encryption-works", "data-tiers", "recovery-and-access", "duress-pin"),
        "Using the app" to listOf("voice-capture", "share-document", "import-measurements"),
    )
    val searchHits = if (normalizedQuery.isNotEmpty()) {
        searchHelp(query).filter { helpArticleVisible(it, isRouteEnabled) }
    } else {
        emptyList()
    }
    val selectedSlug = openSlug
    val selectedVisibleInBrowser = when {
        !twoPane || selectedSlug == null -> true
        normalizedQuery.isNotEmpty() -> searchHits.any { it.slug == selectedSlug }
        browseAll -> true
        else -> curatedGroups.any { (_, slugs) -> selectedSlug in slugs }
    }

    // An article about a feature this deployment doesn't ship is hidden everywhere, including
    // when opened by slug — otherwise the reader still lands on a page that bounces them home.
    val found = helpArticle(selectedSlug)
    val unknown = selectedSlug != null && found == null
    val article = found
        ?.takeIf { helpArticleVisible(it, isRouteEnabled) }
        ?.takeIf { selectedVisibleInBrowser }
    LaunchedEffect(selectedSlug, article) {
        if (found != null && article == null) openSlug = null
    }
    val openLinkedArticle: (String) -> Unit = { slug ->
        val targetVisible = when {
            normalizedQuery.isNotEmpty() -> searchHits.any { it.slug == slug }
            browseAll -> true
            else -> curatedGroups.any { (_, slugs) -> slug in slugs }
        }
        if (!targetVisible) {
            query = ""
            if (curatedGroups.none { (_, slugs) -> slug in slugs }) browseAll = true
        }
        openSlug = slug
    }
    // Recovery clears search, matching shared/src/help/HelpCenterView.tsx and iOS Help/HelpScreen.swift.
    val recovery: @Composable () -> Unit = {
        ScreenColumn(HELP_NOT_FOUND, intro = HELP_UNAVAILABLE, onBack = { openSlug = null }) {
            Button(onClick = { openSlug = null; query = ""; focusSearch = true }) { Text(HELP_SEARCH) }
            OutlinedButton(onClick = { openSlug = null; query = ""; browseAll = true }) { Text(HELP_BROWSE) }
        }
    }
    if (!twoPane && unknown) {
        BackHandler { openSlug = null }
        recovery()
        return
    }
    if (!twoPane && article != null) {
        BackHandler { openSlug = null }
        HelpArticleView(
            article = article,
            onBack = { openSlug = null },
            onOpenArticle = openLinkedArticle,
            onNavigate = onNavigate,
            onVote = onVote,
            isRouteEnabled = isRouteEnabled,
            showVotes = showVotes,
        )
        return
    }

    val browser: @Composable () -> Unit = {
        LaunchedEffect(focusSearch) {
            if (focusSearch) {
                searchFocus.requestFocus()
                focusSearch = false
            }
        }
        ScreenColumn("Help", eyebrow = "More · System", intro = "Answers about your privacy and using the app") {
            OutlinedTextField(
                value = query,
                onValueChange = { query = it },
                label = { Text(HELP_SEARCH) },
                singleLine = true,
                leadingIcon = { Icon(Icons.Outlined.Search, contentDescription = null) },
                modifier = Modifier.fillMaxWidth().focusRequester(searchFocus),
            )

            if (normalizedQuery.isNotEmpty()) {
                Text(
                    "${searchHits.size} result${if (searchHits.size == 1) "" else "s"} for \"$query\"",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                )
                if (searchHits.isEmpty()) {
                    MutedText(HELP_NO_MATCHES)
                } else {
                    searchHits.forEach { hit ->
                        ArticleResultCard(
                            hit,
                            selected = if (twoPane) openSlug == hit.slug else null,
                        ) { openSlug = hit.slug }
                    }
                }
            } else {
                val curated = curatedGroups.mapNotNull { (label, slugs) ->
                    val rows = slugs.mapNotNull { slug ->
                        helpArticle(slug)?.takeIf { helpArticleVisible(it, isRouteEnabled) }?.let { entry ->
                            RecordRow(
                                entry.title,
                                entry.summary,
                                RowTrail.Plain("Read"),
                                { openSlug = entry.slug },
                                selected = if (twoPane) openSlug == entry.slug else null,
                            )
                        }
                    }
                    if (rows.isEmpty()) null else RecordSection(label, rows)
                }
                RecordListBody(curated)
                if (isRouteEnabled("support")) {
                    RecordListBody(listOf(RecordSection("Contact", listOf(
                        RecordRow(
                            "Contact support",
                            "Open your support requests",
                            RowTrail.Chevron,
                            onClick = { onNavigate("support") },
                        ),
                    ))))
                }
                TextButton(onClick = { browseAll = !browseAll }) {
                    Text(if (browseAll) "Hide all topics" else "Browse all topics")
                }
                if (browseAll) HELP_CATEGORIES.forEach { cat ->
                    // Filtered, so a category whose articles are all about switched-off features
                    // disappears rather than rendering empty.
                    val arts = articlesInCategory(cat.slug).filter { helpArticleVisible(it, isRouteEnabled) }
                    if (arts.isNotEmpty()) {
                        SectionCard(cat.title) {
                            MutedText(cat.description)
                            arts.forEach { a ->
                                HelpRow(
                                    a.title,
                                    a.summary,
                                    selected = if (twoPane) openSlug == a.slug else null,
                                ) { openSlug = a.slug }
                            }
                        }
                    }
                }
            }
        }
    }

    if (twoPane) {
        ListDetailLayout(
            list = browser,
            detail = {
                if (unknown) {
                    recovery()
                } else if (article == null) {
                    ScreenColumn("Help article", intro = "Choose an article from the list") {
                        EmptyState(
                            Icons.Outlined.Info,
                            "Select an article",
                            "Its guidance will open here while the topic list stays available.",
                        )
                    }
                } else {
                    HelpArticleView(
                        article = article,
                        onBack = null,
                        onOpenArticle = openLinkedArticle,
                        onNavigate = onNavigate,
                        onVote = onVote,
                        isRouteEnabled = isRouteEnabled,
                        showVotes = showVotes,
                    )
                }
            },
        )
    } else {
        browser()
    }
}

/** A search-result card: title, summary, and the category it lives in. */
@Composable
private fun ArticleResultCard(article: HelpArticle, selected: Boolean?, onClick: () -> Unit) {
    Card(
        modifier = Modifier
            .fillMaxWidth()
            .let { base -> selected?.let { value -> base.semantics { this.selected = value } } ?: base }
            .clickable(onClick = onClick),
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(article.title, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
            MutedText(article.summary)
            Text(
                helpCategory(article.category)?.title.orEmpty(),
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** A tappable row inside a category card — title + one-line summary. */
@Composable
private fun HelpRow(title: String, summary: String, selected: Boolean?, onClick: () -> Unit) {
    Column(
        Modifier
            .fillMaxWidth()
            .let { base -> selected?.let { value -> base.semantics { this.selected = value } } ?: base }
            .clickable(onClick = onClick)
            .padding(vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        Text(title, style = MaterialTheme.typography.bodyLarge)
        MutedText(summary)
    }
}

/** The article-detail view: breadcrumb, title, summary, body blocks, prev/next. */
@Composable
private fun HelpArticleView(
    article: HelpArticle,
    onBack: (() -> Unit)?,
    onOpenArticle: (String) -> Unit,
    onNavigate: (String) -> Unit,
    onVote: (String, Boolean) -> Unit = { _, _ -> },
    isRouteEnabled: (String) -> Boolean = { true },
    showVotes: Boolean = true,
) {
    val category = helpCategory(article.category)
    // Prev/next skip hidden articles too, or the reader can page straight into one.
    val siblings = articlesInCategory(article.category).filter { helpArticleVisible(it, isRouteEnabled) }
    val idx = siblings.indexOfFirst { it.slug == article.slug }
    val prev = if (idx > 0) siblings[idx - 1] else null
    val next = if (idx in 0 until siblings.size - 1) siblings[idx + 1] else null

    ScreenColumn(article.title, eyebrow = "Help${category?.let { " · ${it.title}" } ?: ""}", intro = article.summary, onBack = onBack) {
        article.body.forEach { block ->
            // Twin: shared backup-export RecoverySupportAction ↔ iOS HelpScreen.
            if (block !is Block.Action || block.route != HelpRoutes.SUPPORT || isRouteEnabled(block.route)) {
                BlockView(block, onNavigate)
            }
        }

        if (showVotes) HelpfulWidget(slug = article.slug, onVote = onVote)

        if (prev != null || next != null) {
            Spacer(Modifier.size(4.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (prev != null) {
                    OutlinedButton(onClick = { onOpenArticle(prev.slug) }, modifier = Modifier.weight(1f)) {
                        Text("‹ ${prev.title}", maxLines = 2)
                    }
                }
                if (next != null) {
                    OutlinedButton(onClick = { onOpenArticle(next.slug) }, modifier = Modifier.weight(1f)) {
                        Text("${next.title} ›", maxLines = 2)
                    }
                }
            }
        }
    }
}

/** "Was this helpful?" — one vote per user per article (upserted server-side). Twin of the
 *  web HelpfulWidget; the counts surface in the operator console's Feedback page. */
@Composable
private fun HelpfulWidget(slug: String, onVote: (String, Boolean) -> Unit) {
    var voted by remember(slug) { mutableStateOf<Boolean?>(null) }
    Spacer(Modifier.size(4.dp))
    if (voted == null) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Was this helpful?", style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Medium)
            OutlinedButton(onClick = { voted = true; onVote(slug, true) }) { Text("👍 Yes") }
            OutlinedButton(onClick = { voted = false; onVote(slug, false) }) { Text("👎 No") }
        }
    } else {
        MutedText("Thanks for your feedback.")
    }
}

/** Render one body block. Mirrors the web's HTML + callout/steps/matrix building blocks. */
@Composable
private fun BlockView(block: Block, onNavigate: (String) -> Unit) {
    when (block) {
        is Block.Para -> MutedText(block.text)
        is Block.Heading ->
            Text(block.text, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
        is Block.Bullets -> Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            block.items.forEach { item ->
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text("•", color = MaterialTheme.colorScheme.onSurfaceVariant)
                    MutedText(item)
                }
            }
        }
        is Block.Steps -> Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            block.items.forEachIndexed { i, step ->
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalAlignment = Alignment.Top) {
                    Box(
                        Modifier
                            .size(24.dp)
                            .clip(CircleShape)
                            .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.12f)),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(
                            "${i + 1}",
                            style = MaterialTheme.typography.labelMedium,
                            fontWeight = FontWeight.SemiBold,
                            color = MaterialTheme.colorScheme.primary,
                        )
                    }
                    MutedText(step)
                }
            }
        }
        is Block.Callout -> CalloutView(block.kind, block.text)
        is Block.Action ->
            if (block.outline) {
                OutlinedButton(onClick = { onNavigate(block.route) }) { Text(block.label) }
            } else {
                Button(onClick = { onNavigate(block.route) }) { Text(block.label) }
            }
        is Block.Matrix -> MatrixView(block.rows)
    }
}

@Composable
private fun CalloutView(kind: CalloutKind, text: String) {
    val (icon, tint) = when (kind) {
        CalloutKind.TIP -> Icons.Outlined.Lightbulb to successColor
        CalloutKind.NOTE -> Icons.Outlined.Info to MaterialTheme.colorScheme.primary
        CalloutKind.WARNING -> Icons.Outlined.Warning to MaterialTheme.colorScheme.error
    }
    Card(
        modifier = Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(containerColor = tint.copy(alpha = 0.10f)),
        border = BorderStroke(1.dp, tint.copy(alpha = 0.30f)),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
    ) {
        Row(
            Modifier.padding(12.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
            verticalAlignment = Alignment.Top,
        ) {
            Icon(icon, contentDescription = null, tint = tint, modifier = Modifier.size(18.dp))
            Text(text, style = MaterialTheme.typography.bodyMedium)
        }
    }
}

/** The integration support matrix as compact per-row cards (no wide table on a phone). */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun MatrixView(rows: List<MatrixRow>) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        rows.forEach { row ->
            Card(
                modifier = Modifier.fillMaxWidth(),
                colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
                border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
                elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
            ) {
                Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(row.name, style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Medium)
                    Row(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                        SupportCell("Web", row.web)
                        SupportCell("Android", row.android)
                        SupportCell("iOS", row.ios)
                    }
                    MutedText(row.notes)
                }
            }
        }
        // Legend mirrors the web's matrix footer.
        FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            LegendItem(Icons.Outlined.CheckCircle, successColor, "Supported")
            LegendItem(Icons.Outlined.Schedule, MaterialTheme.colorScheme.onSurfaceVariant, "Partial / planned")
            LegendItem(Icons.Outlined.RadioButtonUnchecked, MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.5f), "Not yet")
        }
    }
}

@Composable
private fun SupportCell(label: String, support: Support) {
    val (icon, tint) = supportGlyph(support)
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Icon(icon, contentDescription = supportLabel(support), tint = tint, modifier = Modifier.size(16.dp))
    }
}

@Composable
private fun supportGlyph(support: Support): Pair<ImageVector, Color> = when (support) {
    Support.YES -> Icons.Outlined.CheckCircle to successColor
    Support.PARTIAL -> Icons.Outlined.Schedule to MaterialTheme.colorScheme.error
    Support.PLANNED -> Icons.Outlined.Schedule to MaterialTheme.colorScheme.onSurfaceVariant
    Support.NO -> Icons.Outlined.RadioButtonUnchecked to MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = 0.5f)
}

private fun supportLabel(support: Support): String = when (support) {
    Support.YES -> "Supported"
    Support.PARTIAL -> "Partial"
    Support.PLANNED -> "Planned"
    Support.NO -> "Not supported"
}

@Composable
private fun LegendItem(icon: ImageVector, tint: Color, label: String) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        Icon(icon, contentDescription = null, tint = tint, modifier = Modifier.size(14.dp))
        Text(label, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}
