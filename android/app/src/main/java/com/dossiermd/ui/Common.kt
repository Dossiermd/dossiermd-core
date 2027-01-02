package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.focusable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.outlined.Info
import androidx.compose.material.icons.outlined.VisibilityOff
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.LocalContentColor
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.unit.Dp
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.DossierPullToRefresh
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.design.LocalScreenBelow
import com.dossiermd.ui.design.LocalScreenTrailing
import com.dossiermd.ui.design.ScreenFooter
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.WriteError
import com.dossiermd.ui.theme.Space

/**
 * The standard screen body: the redesign's header block, then a scrolling content column.
 *
 * This is where the redesign reaches most of the app. Forty-three screens compose it, so the
 * measured values live here rather than at sixty-eight call sites — the **18dp gutter** on every
 * edge, the card-coloured header band with its bottom hairline, and the 10dp between cards.
 *
 * [eyebrow] names WHOSE page this is, only where no person chip does. It never names where the page
 * sits in the app: Back and the bottom bar do that.
 *
 * [intro] is for something worth reading, such as a count; it never just describes the page or repeats
 * the person. On a pushed screen it is the first line of the body, because that header is one line.
 *
 * [aboveTitle] is the rare hierarchy above a title. [trailing] is the top-right slot: the
 * person-switcher chip on a person-scoped screen, or an action elsewhere. [below] holds a sub-tab
 * row or button pair. [footer] is the action bar pinned to the bottom, so a screen's primary action
 * is reachable without scrolling a long list to its end.
 */
@Composable
fun ScreenColumn(
    title: String,
    eyebrow: String? = null,
    intro: String? = null,
    onBack: (() -> Unit)? = null,
    trailing: (@Composable () -> Unit)? = null,
    below: (@Composable ColumnScope.() -> Unit)? = null,
    footer: (@Composable RowScope.() -> Unit)? = null,
    /** Opt in to pull-to-refresh. Only where a remote source exists — see [DossierScreen]. */
    onRefresh: (() -> Unit)? = null,
    refreshing: Boolean = false,
    eyebrowAsLabel: Boolean = true,
    titleVariant: ScreenTitleVariant = ScreenTitleVariant.STANDARD,
    aboveTitle: (@Composable () -> Unit)? = null,
    banner: (@Composable () -> Unit)? = null,
    focusTitle: Boolean = false,
    content: @Composable ColumnScope.() -> Unit,
) {
    // An explicit argument wins; otherwise take whatever the shell put in the slot for this route
    // — the Track sub-tab row and the person-switcher chip, which every screen in a hub carries and
    // none of them should have to declare.
    val titleFocus = remember { FocusRequester() }
    LaunchedEffect(title, focusTitle) { if (focusTitle) titleFocus.requestFocus() }
    val resolvedBelow = below ?: LocalScreenBelow.current
    val resolvedTrailing = trailing ?: LocalScreenTrailing.current
    val resolvedBack = onBack ?: LocalScreenBack.current
    DossierScreen(
        header = {
            ScreenHeader(
                title = title,
                titleModifier = if (focusTitle) Modifier.focusRequester(titleFocus).focusable() else Modifier,
                eyebrow = eyebrow,
                intro = intro.takeIf { resolvedBack == null },
                aboveTitle = aboveTitle,
                trailing = resolvedTrailing,
                below = resolvedBelow,
                eyebrowAsLabel = eyebrowAsLabel,
                titleVariant = titleVariant,
                onBack = resolvedBack,
            )
        },
        footer = if (footer == null) {
            null
        } else {
            { ScreenFooter(content = footer) }
        },
        onRefresh = onRefresh,
        refreshing = refreshing,
        banner = banner,
    ) {
        if (resolvedBack != null && !intro.isNullOrBlank()) MutedText(intro)
        content()
    }
}

/**
 * LazyColumn variant of [ScreenColumn], for screens whose body is one long list of homogeneous rows
 * — filters go in `item {}` blocks and the rows in `items(...)`, so decades of documents do not all
 * compose at once. Because a LazyColumn cannot be nested inside a `verticalScroll`, this MUST be the
 * screen's top-level scroll container: use it INSTEAD of [ScreenColumn], never inside one.
 *
 * The header stays outside the lazy list rather than riding in an `item {}`. It is a fixed band on
 * `--card` with a bottom hairline, and a header that scrolls away takes the screen's identity — and,
 * on a hub, its sub-tabs — with it.
 */
@Composable
fun LazyScreenColumn(
    title: String,
    eyebrow: String? = null,
    intro: String? = null,
    onBack: (() -> Unit)? = null,
    trailing: (@Composable () -> Unit)? = null,
    below: (@Composable ColumnScope.() -> Unit)? = null,
    footer: (@Composable RowScope.() -> Unit)? = null,
    itemSpacing: Dp = Space.cardGap,
    onRefresh: (() -> Unit)? = null,
    refreshing: Boolean = false,
    titleVariant: ScreenTitleVariant = ScreenTitleVariant.STANDARD,
    banner: (@Composable () -> Unit)? = null,
    bodyContentModifier: Modifier = Modifier,
    bodyOverlay: (@Composable BoxScope.() -> Unit)? = null,
    content: LazyListScope.() -> Unit,
) {
    val resolvedBelow = below ?: LocalScreenBelow.current
    val resolvedTrailing = trailing ?: LocalScreenTrailing.current
    val resolvedBack = onBack ?: LocalScreenBack.current
    CompositionLocalProvider(LocalContentColor provides MaterialTheme.colorScheme.onSurface) {
        Column(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)) {
            ScreenHeader(
                title = title,
                eyebrow = eyebrow,
                intro = intro.takeIf { resolvedBack == null },
                trailing = resolvedTrailing,
                below = resolvedBelow,
                titleVariant = titleVariant,
                onBack = resolvedBack,
            )
            banner?.invoke()
            val list: @Composable (Modifier) -> Unit = { listModifier ->
                LazyColumn(
                    modifier = listModifier.fillMaxWidth().then(bodyContentModifier),
                    contentPadding = PaddingValues(
                        start = Space.gutter,
                        end = Space.gutter,
                        top = Space.headerToFirstCard,
                        bottom = Space.headerToFirstCard,
                    ),
                    verticalArrangement = Arrangement.spacedBy(itemSpacing),
                ) {
                    if (resolvedBack != null && !intro.isNullOrBlank()) item(key = "screen-intro") {
                        Box(Modifier.padding(bottom = (Space.cardGap - itemSpacing).coerceAtLeast(0.dp))) { MutedText(intro) }
                    }
                    content()
                }
            }
            if (bodyOverlay == null) {
                if (onRefresh == null) list(Modifier.weight(1f))
                else DossierPullToRefresh(
                    isRefreshing = refreshing, onRefresh = onRefresh,
                    modifier = Modifier.weight(1f).fillMaxWidth(),
                ) { list(Modifier.fillMaxSize()) }
            } else {
                Box(Modifier.weight(1f).fillMaxWidth()) {
                    if (onRefresh == null) list(Modifier.fillMaxSize())
                    else DossierPullToRefresh(
                        isRefreshing = refreshing, onRefresh = onRefresh,
                        modifier = Modifier.fillMaxSize(),
                    ) { list(Modifier.fillMaxSize()) }
                    bodyOverlay()
                }
            }
            if (footer != null) ScreenFooter(content = footer)
        }
    }
}

/** The back affordance the drawings put above a pushed screen's title: a chevron on the top line of
 *  the header band, auto-mirrored for RTL, at a full hit target. */
@Composable
internal fun BackChevron(onBack: () -> Unit) {
    IconButton(
        onClick = onBack,
        modifier = Modifier.padding(start = Space.gutter - 12.dp).size(Space.hitTarget),
    ) {
        Icon(
            Icons.AutoMirrored.Outlined.ArrowBack,
            contentDescription = "Back",
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** A centered empty-state — an icon, a title, and a hint — matching the web app's
 *  `EmptyState`. Use inside cards/lists when there's nothing to show yet.
 *
 *  Superseded by `design/ListReadStates.kt ListReadEmpty`, the drawn archetype (52dp muted tile,
 *  serif title, up to two full-width actions); its remaining callers move over in the read-state
 *  sweep. Do not add new ones. */
@Composable
fun EmptyState(icon: ImageVector, title: String, description: String? = null) {
    Column(
        modifier = Modifier.fillMaxWidth().padding(vertical = 24.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(6.dp),
    ) {
        Box(
            Modifier.size(44.dp)
                .clip(RoundedCornerShape(12.dp))
                .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.10f)),
            contentAlignment = Alignment.Center,
        ) {
            Icon(
                icon,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.primary,
                modifier = Modifier.size(22.dp),
            )
        }
        Text(title, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
        if (description != null) {
            Text(
                description,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

/** "This feature is switched off — here's how to turn it back on."
 *
 *  Shown by the route guard (`NavGraphBuilder.appComposable`, ui/AppRoot.kt) when a destination
 *  is unreachable because the USER hid it from their own nav (Settings → Menu features), not
 *  because an operator switched the feature off. The distinction is deliberate: an
 *  OPERATOR-disabled feature is meant to look ABSENT (the backend 404s it rather than 403ing —
 *  `app/deps.py` `require_flag`), so naming it on its own route would advertise a feature this
 *  deployment doesn't ship; the guard silently redirects home there. A SELF-hidden page is a
 *  declutter preference the user chose and can undo, so a silent bounce is just confusing —
 *  this names it and offers one tap to restore it.
 *
 *  Twin: web `FeatureOffPage` (components/FeatureOffPage.tsx), iOS `FeatureOffPage`
 *  (UI/Common.swift). The wording is shared across all three — keep them in sync.
 */
internal fun featureDisplayLabel(flag: String): String = when (flag) {
    "cycle" -> "Cycle"
    else -> HIDEABLE_FEATURES.firstOrNull { it.key == flag }?.label ?: "This feature"
}

/** Full-page recovery state from the redesign. It stays scrollable at enlarged text while
 * centering the message in the available viewport at ordinary sizes. */
@Composable
fun FeatureOffPage(
    flag: String,
    saving: Boolean,
    error: String? = null,
    onRestore: () -> Unit,
    onManageFeatures: () -> Unit,
) {
    val label = featureDisplayLabel(flag)
    val title = if (flag == "cycle") "Cycle tracking is switched off" else "$label is switched off"
    DossierScreen(
        scrollable = false,
        header = { ScreenHeader(title = label) },
    ) {
        BoxWithConstraints(Modifier.fillMaxWidth().weight(1f)) {
            val minimumHeight = maxHeight
            Column(
                Modifier.fillMaxWidth().verticalScroll(rememberScrollState())
                    .heightIn(min = minimumHeight).padding(horizontal = 16.dp, vertical = 24.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center,
            ) {
                Box(
                    Modifier.size(52.dp).clip(RoundedCornerShape(16.dp))
                        .background(MaterialTheme.colorScheme.surfaceVariant),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        Icons.Outlined.VisibilityOff,
                        contentDescription = null,
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                androidx.compose.foundation.layout.Spacer(Modifier.height(16.dp))
                Text(
                    title,
                    style = MaterialTheme.typography.headlineSmall,
                    textAlign = TextAlign.Center,
                )
                androidx.compose.foundation.layout.Spacer(Modifier.height(8.dp))
                Text(
                    "Nothing has been deleted. Turning it back on restores everything that was already logged.",
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    textAlign = TextAlign.Center,
                )
                error?.let {
                    androidx.compose.foundation.layout.Spacer(Modifier.height(12.dp))
                    WriteError(it)
                }
                androidx.compose.foundation.layout.Spacer(Modifier.height(18.dp))
                Button(onClick = onRestore, enabled = !saving, modifier = Modifier.fillMaxWidth()) {
                    Text(if (saving) "Turning on…" else "Turn $label on")
                }
                TextButton(onClick = onManageFeatures, enabled = !saving) {
                    Text("Manage features")
                }
            }
        }
    }
}

/**
 * A first-run "empty" state: what the page is for, and the one action that starts it.
 * Twin of iOS `FirstRunCard` (UI/Common.swift); web's is `BlurredPreview`.
 */
@Composable
fun FirstRunCard(
    title: String,
    description: String? = null,
    icon: ImageVector? = null,
    action: (@Composable () -> Unit)? = null,
) {
    SectionCard {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            if (icon != null) {
                Box(
                    Modifier.size(44.dp).clip(RoundedCornerShape(12.dp))
                        .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.10f)),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(icon, contentDescription = null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(22.dp))
                }
            }
            Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
        }
        if (description != null) {
            Text(
                description,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
        action?.invoke()
    }
}

/** The canonical one-liner. Keep identical to the web twin (`MEDICAL_DISCLAIMER_TEXT`). */
const val MEDICAL_DISCLAIMER_TEXT =
    "Informational only — not medical advice or a diagnosis. Talk to a healthcare " +
        "professional about any medical decision."

/**
 * Inline "informational, not medical advice" notice — ONE shared composable reused on every
 * interpretive surface (lab flags, BP/BMI categories, hereditary risk, analytics, goals,
 * assessments). Never hand-roll a disclaimer line; call this so wording + a11y stay consistent.
 * Pass [text] to override the copy for a surface-specific note. Twin of the web `MedicalDisclaimer`
 * (`components/ui/disclaimer.tsx`).
 */
@Composable
fun MedicalDisclaimer(text: String = MEDICAL_DISCLAIMER_TEXT) {
    Row(
        modifier = Modifier.padding(top = 4.dp),
        horizontalArrangement = Arrangement.spacedBy(6.dp),
        verticalAlignment = Alignment.Top,
    ) {
        Icon(
            Icons.Outlined.Info,
            contentDescription = null,
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.padding(top = 2.dp).size(14.dp),
        )
        Text(
            text,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** Human-readable byte size (shared by documents + storage usage). */
fun formatBytes(bytes: Long): String = when {
    bytes >= 1_073_741_824 -> String.format(java.util.Locale.US, "%.1f GB", bytes / 1_073_741_824.0).replace(".0 GB", " GB")
    bytes >= 1_000_000 -> String.format(java.util.Locale.US, "%.1f MB", bytes / 1_000_000.0)
    bytes >= 1_000 -> String.format(java.util.Locale.US, "%.0f KB", bytes / 1_000.0)
    else -> "$bytes B"
}

/** A transfer held back by [MobileDataConfirmDialog] — the size it states (null = unknown),
 *  the verb it uses, and the untouched original action to run if the user says yes. */
data class PendingTransfer(val sizeBytes: Long?, val verb: String, val run: () -> Unit)

/**
 * "Use mobile data?" — the ONE confirm shown before a large user-initiated transfer when the
 * user has "Sync only on Wi-Fi" on and the phone is on a metered network. Reused by every
 * gated transfer (document upload, scan/study upload, archive + backup download, archive
 * import, export-job download) so the wording and the choice are identical everywhere.
 *
 * Whether to ask at all is `data/BackgroundPolicy.kt`'s `shouldConfirmLargeTransfer` — this
 * only asks. Confirming runs the original action unchanged; cancelling does nothing at all —
 * nothing is queued or deferred.
 *
 * [sizeBytes] null = unknown, which is the honest case for an archive/backup built on the
 * server (its size isn't known until it has been downloaded). [verb] is "upload" or "download".
 */
@Composable
fun MobileDataConfirmDialog(
    sizeBytes: Long?,
    verb: String,
    onConfirm: () -> Unit,
    onDismiss: () -> Unit,
) {
    AlertDialog(
        onDismissRequest = onDismiss,
        confirmButton = {
            TextButton(onClick = onConfirm) {
                Text(verb.replaceFirstChar { it.uppercase() } + " now")
            }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
        title = { Text("Use mobile data?") },
        text = {
            MutedText(
                if (sizeBytes == null) {
                    "This $verb may be large and you've set sync to Wi-Fi only."
                } else {
                    "This $verb is ${formatBytes(sizeBytes)} and you've set sync to Wi-Fi only."
                },
            )
        },
    )
}
