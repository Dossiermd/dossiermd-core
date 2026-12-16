package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Add
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.VerticalDivider
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.layout.layout
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.LocalFocusHandoff
import com.dossiermd.ui.focusReturnTarget
import com.dossiermd.ui.rememberFocusReturnTarget
import com.dossiermd.ui.FocusReturnTarget
import com.dossiermd.ui.theme.Breakpoint
import com.dossiermd.ui.theme.Space

/**
 * One of the four destinations in the bar. The centre add position is not one of these — it is an
 * action, not a place, and is passed separately.
 */
data class NavDestination(
    val route: String,
    val label: String,
    val icon: ImageVector,
)

/**
 * The five-position bar: **Today · Trends · add · Records · More**.
 *
 * Three navigation models were built and compared (an index-and-drawer, this, and a command
 * palette); this one won. Four rules govern it, and only the first two are visible here — the other
 * two live in the shell:
 *
 * 1. Each tab keeps its own back stack. Switching tabs never clears another tab's position.
 * 2. **The centre position is an action, not a destination.** Tap opens the add sheet; hold opens
 *    voice already listening when available. Voice also leads the sheet.
 * 3. A hub that remains a hub carries its children as one row of sub-views (see [HubSubTabs]).
 * 4. The bar is identical for every unit — solo or household — so its tabs never move under the thumb.
 *
 * There is **no transition between tabs**. The bar is a hard cut, because each tab restores its own
 * scroll position and cross-fading makes the app feel slower than it is.
 *
 * [onAdd] is null for a read-only viewer, which leaves the centre slot empty rather than
 * redistributing the four tabs — the bar keeps its geometry so the tabs do not move under the thumb
 * when a permission changes.
 */
@Composable
fun DossierBottomBar(
    destinations: List<NavDestination>,
    selectedRoute: String?,
    onSelect: (NavDestination) -> Unit,
    onAdd: (() -> Unit)?,
    modifier: Modifier = Modifier,
    onAddHold: (() -> Unit)? = null,
    /** The shell's Add return target, which outlives this bar (see [DossierShell]). */
    addFocusTarget: FocusReturnTarget? = null,
) {
    // Past 1.6x the bar drops its labels for icons at a 56dp target. Five words at 2.0x wrap onto
    // two lines and take a third of the bar's height with them; an icon row at a larger target is
    // both more legible and more reliably hit.
    val iconOnly = LocalDensity.current.fontScale > Breakpoint.ICON_ONLY_FONT_SCALE

    Column(modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface)) {
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        Row(
            Modifier
                .fillMaxWidth()
                .selectableGroup()
                .navigationBarsPadding()
                .padding(
                    start = Space.barSides,
                    end = Space.barSides,
                    top = Space.barTop,
                    bottom = Space.barBottom,
                ),
            verticalAlignment = Alignment.Bottom,
        ) {
            val leading = destinations.take(2)
            val trailing = destinations.drop(2)

            leading.forEach { BarItem(it, it.route == selectedRoute, iconOnly, onSelect, Modifier.weight(1f)) }

            Box(Modifier.width(Space.barAction + 12.dp), contentAlignment = Alignment.Center) {
                if (onAdd != null) AddAction(onAdd, onAddHold, addFocusTarget)
            }

            trailing.forEach { BarItem(it, it.route == selectedRoute, iconOnly, onSelect, Modifier.weight(1f)) }
        }
    }
}

/** The filled centre action, raised 16dp above the bar so it reads as an action rather than a
 *  fifth tab. 48dp, primary, a 999dp circle. */
@Composable
private fun AddAction(onAdd: () -> Unit, onAddHold: (() -> Unit)?, focusTarget: FocusReturnTarget?) {
    val target = focusTarget ?: rememberFocusReturnTarget()
    val handoff = LocalFocusHandoff.current
    val haptics = LocalHapticFeedback.current
    Box(
        Modifier
            .offsetUp(Space.barActionRaise)
            .size(Space.barAction)
            .focusReturnTarget(target)
            .clip(CircleShape)
            .background(MaterialTheme.colorScheme.primary)
            .combinedClickable(
                onClick = { handoff?.begin(target); onAdd() },
                role = Role.Button,
                onLongClick = {
                    haptics.performHapticFeedback(HapticFeedbackType.LongPress)
                    handoff?.begin(target)
                    (onAddHold ?: onAdd)()
                },
                onLongClickLabel = if (onAddHold != null) "Speak to log" else null,
                hapticFeedbackEnabled = false,
            ),
        contentAlignment = Alignment.Center,
    ) {
        Icon(
            Icons.Outlined.Add,
            contentDescription = "Add something",
            tint = MaterialTheme.colorScheme.onPrimary,
            modifier = Modifier.size(24.dp),
        )
    }
}

@Composable
private fun BarItem(
    destination: NavDestination,
    selected: Boolean,
    iconOnly: Boolean,
    onSelect: (NavDestination) -> Unit,
    modifier: Modifier = Modifier,
) {
    val tint = if (selected) {
        MaterialTheme.colorScheme.primary
    } else {
        MaterialTheme.colorScheme.onSurfaceVariant
    }
    Column(
        modifier
            .clip(RoundedCornerShape(12.dp))
            .selectable(
                selected = selected,
                role = Role.Tab,
                onClick = { onSelect(destination) },
            )
            .defaultMinSize(
                minWidth = Space.hitTarget,
                minHeight = if (iconOnly) Space.barIconOnlyTarget else Space.hitTarget,
            )
            .padding(vertical = 4.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        if (iconOnly) {
            Icon(
                destination.icon,
                contentDescription = destination.label,
                tint = tint,
                modifier = Modifier.size(24.dp),
            )
        } else {
            // The 1.0x reference bar is deliberately typographic: the active place is a short
            // teal rule above its label. Destination icons appear only in the >1.6x fallback,
            // where labels would wrap and the handoff explicitly switches to icon-only targets.
            Box(
                Modifier
                    .width(22.dp)
                    .height(3.dp)
                    .clip(CircleShape)
                    .background(if (selected) MaterialTheme.colorScheme.primary else Color.Transparent),
            )
            Spacer(Modifier.height(8.dp))
            Text(
                destination.label,
                style = MaterialTheme.typography.bodySmall,
                fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                color = tint,
                textAlign = TextAlign.Center,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

/**
 * The rail the bar becomes at 600dp and up, and in phone landscape.
 *
 * Same four destinations in the same order, with **the add action at the top** rather than in the
 * middle: nothing about a rail is thumb-reachable, so the reason the action sat in the centre of the
 * bar does not survive the rotation. Landscape gets the rail too — a bottom bar costs a third of a
 * 412dp height.
 */
@Composable
fun DossierNavRail(
    destinations: List<NavDestination>,
    selectedRoute: String?,
    onSelect: (NavDestination) -> Unit,
    onAdd: (() -> Unit)?,
    modifier: Modifier = Modifier,
    onAddHold: (() -> Unit)? = null,
    /** The shell's Add return target, which outlives this rail (see [DossierShell]). */
    addFocusTarget: FocusReturnTarget? = null,
) {
    val target = addFocusTarget ?: rememberFocusReturnTarget()
    val handoff = LocalFocusHandoff.current
    val haptics = LocalHapticFeedback.current
    val iconOnly = LocalDensity.current.fontScale > Breakpoint.ICON_ONLY_FONT_SCALE
    Row(modifier.fillMaxHeight()) {
        Column(
            Modifier
                .width(Breakpoint.railWidth)
                .selectableGroup()
                .fillMaxHeight()
                .background(MaterialTheme.colorScheme.surface)
                .padding(top = 14.dp, bottom = 16.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            if (onAdd != null) {
                Box(
                    Modifier
                        .size(52.dp)
                        .focusReturnTarget(target)
                        .clip(RoundedCornerShape(Space.gutter))
                        .background(MaterialTheme.colorScheme.primary)
                        .combinedClickable(
                            onClick = { handoff?.begin(target); onAdd() },
                            role = Role.Button,
                            onLongClick = {
                                haptics.performHapticFeedback(HapticFeedbackType.LongPress)
                                handoff?.begin(target)
                                (onAddHold ?: onAdd)()
                            },
                            onLongClickLabel = if (onAddHold != null) "Speak to log" else null,
                            hapticFeedbackEnabled = false,
                        ),
                    contentAlignment = Alignment.Center,
                ) {
                    Icon(
                        Icons.Outlined.Add,
                        contentDescription = "Add something",
                        tint = MaterialTheme.colorScheme.onPrimary,
                        modifier = Modifier.size(24.dp),
                    )
                }
                Spacer(Modifier.height(10.dp))
            }
            destinations.forEach { destination ->
                val selected = destination.route == selectedRoute
                val tint = if (selected) {
                    MaterialTheme.colorScheme.primary
                } else {
                    MaterialTheme.colorScheme.onSurfaceVariant
                }
                Column(
                    Modifier
                        .width(68.dp)
                        .defaultMinSize(
                            minWidth = Space.hitTarget,
                            minHeight = if (iconOnly) Space.barIconOnlyTarget else Space.hitTarget,
                        )
                        .clip(RoundedCornerShape(16.dp))
                        .background(
                            if (selected) MaterialTheme.colorScheme.secondaryContainer
                            else Color.Transparent,
                        )
                        .selectable(
                            selected = selected,
                            role = Role.Tab,
                            onClick = { onSelect(destination) },
                        )
                        .padding(vertical = 9.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    Icon(
                        destination.icon,
                        contentDescription = if (iconOnly) destination.label else null,
                        tint = tint,
                        modifier = Modifier.size(24.dp),
                    )
                    if (!iconOnly) Text(
                        destination.label,
                        style = MaterialTheme.typography.bodySmall,
                        fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                        color = tint,
                        textAlign = TextAlign.Center,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
            }
        }
        VerticalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    }
}

/** Raise a composable above its row without reserving the space, so the bar keeps its own height
 *  and the action overhangs it. */
private fun Modifier.offsetUp(by: androidx.compose.ui.unit.Dp) = this.then(
    Modifier.layout { measurable, constraints ->
        val placeable = measurable.measure(constraints)
        layout(placeable.width, placeable.height) {
            placeable.placeRelative(0, -by.roundToPx())
        }
    },
)

/**
 * Which navigation form this window takes.
 *
 * The rail replaces the bar at 600dp, and phone landscape takes the rail regardless of width for
 * the same reason: a bottom bar costs a third of a short viewport's height.
 */
enum class NavForm { Bar, Rail }

@Composable
fun rememberNavForm(): NavForm {
    val config = LocalConfiguration.current
    val landscape = config.screenHeightDp < config.screenWidthDp
    return if (config.screenWidthDp.dp >= Breakpoint.rail || landscape) NavForm.Rail else NavForm.Bar
}

/** True where a list destination shows list and detail side by side. Past this width, selecting a
 *  row fills the detail pane instead of navigating — which changes what back means, and is the one
 *  adaptive rule that alters behaviour rather than layout. */
@Composable
fun isTwoPane(): Boolean =
    LocalConfiguration.current.screenWidthDp.dp >= Breakpoint.twoPane

/**
 * The app shell: the four destinations and the add action, in whichever form this window takes.
 *
 * One composable rather than two call sites, because the bar and the rail are the same navigation
 * in different furniture — the same four in the same order, differing only in where the add action
 * sits and which edge the destinations live on. A screen inside [content] never learns which it got.
 *
 * The rail is a sibling of the content rather than a `Scaffold` slot, so it spans the full height
 * including behind any per-screen header — which is what makes the header's own hairline stop at the
 * rail's edge instead of running under it.
 */
@Composable
fun DossierShell(
    destinations: List<NavDestination>,
    selectedRoute: String?,
    onSelect: (NavDestination) -> Unit,
    onAdd: (() -> Unit)?,
    modifier: Modifier = Modifier,
    onAddHold: (() -> Unit)? = null,
    showNavigation: Boolean = true,
    content: @Composable (PaddingValues) -> Unit,
) {
    // One Add return target for the bar, the rail and a full-page route that hides both: a quick
    // add's final close waits for this same launcher to come back (FocusHandoffHost.finish).
    val addFocusTarget = rememberFocusReturnTarget()
    // Standalone detail screens can own their footer without a second navigation bar/rail.
    // Retain Scaffold insets and the existing NavHost/back stack in either presentation.
    //
    // ONE Scaffold call site per form, with the furniture switched inside it. The shell's first
    // frame has no back-stack entry yet (so the bar shows) and the real route then hides it; a
    // separate `Scaffold` call for the hidden case moved `content` to a different composition
    // position at that moment, which disposed and re-composed the whole NavHost, so every screen
    // that hides the bar (document, collection, extract, ...) read all of its data twice.
    when (rememberNavForm()) {
        NavForm.Bar -> Scaffold(
            modifier = modifier,
            containerColor = MaterialTheme.colorScheme.background,
            bottomBar = {
                if (showNavigation) DossierBottomBar(
                    destinations = destinations,
                    selectedRoute = selectedRoute,
                    onSelect = onSelect,
                    onAdd = onAdd,
                    onAddHold = onAddHold,
                    addFocusTarget = addFocusTarget,
                )
            },
            content = content,
        )

        NavForm.Rail -> Row(modifier.fillMaxSize()) {
            if (showNavigation) DossierNavRail(
                destinations = destinations,
                selectedRoute = selectedRoute,
                onSelect = onSelect,
                onAdd = onAdd,
                onAddHold = onAddHold,
                addFocusTarget = addFocusTarget,
            )
            Scaffold(
                containerColor = MaterialTheme.colorScheme.background,
                content = content,
            )
        }
    }
}
