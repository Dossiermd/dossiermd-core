package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.Layout
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Constraints
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.ui.routeFocusFallback
import com.dossiermd.ui.theme.Space

/**
 * Header slots the **shell** fills in, so a screen does not have to know which tab or hub it is in.
 *
 * A person-scoped screen carries the person-switcher chip in its header, and a hub's child (Regimen,
 * Exercise, Nutrition) carries the hub's one row of sub-views. But a screen like `SleepScreen` has no
 * navigation controller and no business owning a list of its siblings, and threading both through
 * every tracker's signature would put shell knowledge into every one of them.
 *
 * So the shell provides them once, around the whole `NavHost`, keyed on the route it is already
 * tracking. [ScreenColumn] and [LazyScreenColumn] read them and render them under the title. A
 * screen that passes its own `below` or `trailing` wins — an explicit argument always beats the
 * ambient one.
 *
 * Both default to null, which is what a screen with neither gets: Today carries the household rail
 * instead, and People and More are about the household or the account rather than one person, so
 * they carry neither.
 */
val LocalScreenBelow = compositionLocalOf<(@Composable ColumnScope.() -> Unit)?> { null }

val LocalScreenTrailing = compositionLocalOf<(@Composable () -> Unit)?> { null }

/**
 * The shell's Back for a pushed screen, in any tab. Trackers used to be reached through a pill row
 * and had no way back to anything; opened from the Trends library — or a screen opened from More — they need
 * one. The shell sets it to "pop" whenever the route is not a tab root and has an entry beneath it; a screen's
 * own `onBack` always wins.
 *
 * `onBack = null` alone therefore does NOT mean "no Back": it means "the shell's". A header that draws its own
 * [com.dossiermd.ui.BackChevron], or a screen that must have none right now (a detail pane beside its list, a
 * write in flight), provides this as null around its header.
 */
val LocalScreenBack = compositionLocalOf<(() -> Unit)?> { null }

enum class ScreenTitleVariant { STANDARD, HOME, SOLO_HOME, PROMINENT, PROFILE, COMPACT_LANDSCAPE, OFFLINE_DOCUMENT }

internal const val PULL_TO_REFRESH_TAG = "dossier-pull-to-refresh"

/** Tags [ScreenHeader]'s root, so a test can assert a node sits INSIDE or OUTSIDE the header band
 *  — e.g. that a primary action lives in the body, not the header's one row of controls. */
internal const val SCREEN_HEADER_TAG = "screen-header"

/** The one pull surface used by both eager and lazy screen scaffolds. */
@Composable
internal fun DossierPullToRefresh(
    isRefreshing: Boolean,
    onRefresh: () -> Unit,
    modifier: Modifier = Modifier,
    content: @Composable BoxScope.() -> Unit,
) {
    PullToRefreshBox(
        isRefreshing = isRefreshing,
        onRefresh = onRefresh,
        modifier = modifier
            .testTag(PULL_TO_REFRESH_TAG)
            .semantics {
                stateDescription = if (isRefreshing) "Refreshing" else "Pull to refresh"
            },
        content = content,
    )
}

/**
 * The frame every redesigned screen is built in.
 *
 * Three regions, and the drawings never depart from them: a card-coloured [ScreenHeader] with a
 * bottom hairline, a scrolling content column on the page background, and an optional card-coloured
 * footer with a top hairline holding the screen's actions. The bottom bar is not part of this — it
 * belongs to the shell, so a screen pushed onto a tab's back stack gets the same frame as a tab
 * root without either of them knowing about the bar.
 *
 * The **18dp gutter** is applied here rather than at each call site, which is the whole reason this
 * exists: it is the one spacing value every screen shares, including inside the column that holds
 * cards, and nothing may sit closer to the edge.
 */
@Composable
fun DossierScreen(
    modifier: Modifier = Modifier,
    containerColor: Color = MaterialTheme.colorScheme.background,
    header: (@Composable () -> Unit)? = null,
    footer: (@Composable () -> Unit)? = null,
    scrollable: Boolean = true,
    contentSpacing: androidx.compose.ui.unit.Dp = Space.cardGap,
    onRefresh: (() -> Unit)? = null,
    refreshing: Boolean = false,
    banner: (@Composable () -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    // A painted background alone does not set Material content ink. Without this, unstyled
    // header actions and inline body text inherit black even when the screen is dark.
    CompositionLocalProvider(LocalContentColor provides MaterialTheme.colorScheme.onSurface) {
        Column(modifier.fillMaxSize().background(containerColor)) {
            header?.invoke()
            banner?.invoke()

            // The scroll + gutter, WITHOUT the weight: `weight` only means anything on a direct child
            // of this Column, and when pull-to-refresh is on that child is the box, not the column.
            val body = Modifier
                .fillMaxWidth()
                .let { if (scrollable) it.verticalScroll(rememberScrollState()) else it }
                .padding(
                    start = Space.gutter,
                    end = Space.gutter,
                    top = Space.headerToFirstCard,
                    bottom = Space.headerToFirstCard,
                )
            // `m` FIRST: the original order was weight -> fillMaxWidth -> scroll -> padding, and
            // modifier order is measurement order. Appending the weight instead would reorder the
            // chain on every screen and move goldens that had no business moving.
            val column: @Composable (Modifier) -> Unit = { m ->
                Column(
                    m.then(body),
                    verticalArrangement = Arrangement.spacedBy(contentSpacing),
                    content = content,
                )
            }
            // Pull to refresh is OPT-IN, and deliberately so. `android/CLAUDE.md` (UI conventions) allows it only
            // where a remote source exists — integrations, sharing, the assistant, import — and
            // forbids it on local-only lists, where the spinner implies the data on screen could be
            // stale when nothing but this device can change it. A screen that passes no onRefresh
            // gets the plain column it always had, which is also why adding this moved no golden.
            if (onRefresh == null) {
                column(Modifier.weight(1f))
            } else {
                DossierPullToRefresh(
                    isRefreshing = refreshing,
                    onRefresh = onRefresh,
                    modifier = Modifier.weight(1f).fillMaxWidth(),
                ) { column(Modifier.fillMaxSize()) }
            }

            footer?.invoke()
        }
    }
}

/**
 * The header block: eyebrow, serif title, optional intro, and whatever the screen hangs under them.
 *
 * The measured gaps are 5dp from eyebrow to title and 4dp from title to intro, which is tighter
 * than it sounds — the type is trimmed to its glyph box (see `Type.kt`) so the optical gap matches
 * the drawings rather than the numbers.
 *
 * [aboveTitle] holds hierarchy that precedes the title, such as unfolded Home's person switcher.
 * [trailing] is the top-right slot: an action link on most screens, the person-switcher chip on
 * every person-scoped one. [below] holds a sub-tab row, a segmented control or a button pair, and
 * gets 9dp of clearance because those sit on their own baseline rather than in the text block.
 *
 * A screen's own [trailing] sits **beside** whatever the shell put in [LocalScreenTrailing], it does
 * not replace it: a screen that declared one action used to silently lose the person-switcher chip,
 * so the chip was present on twelve Track screens and absent on the three that had something of
 * their own to offer. The two are the same lambda when a screen simply forwards the ambient one
 * (`trailing = LocalScreenTrailing.current`), and that identity is what keeps it from drawing twice.
 */
@Composable
fun ScreenHeader(
    title: String,
    modifier: Modifier = Modifier,
    eyebrow: String? = null,
    intro: String? = null,
    /** Collapses the eyebrow and intro onto one line — landscape, where header height is scarce. */
    compact: Boolean = LocalConfiguration.current.screenHeightDp < 600 &&
        LocalConfiguration.current.screenWidthDp > LocalConfiguration.current.screenHeightDp,
    trailing: (@Composable () -> Unit)? = null,
    below: (@Composable ColumnScope.() -> Unit)? = null,
    /** Dates on Home are captions, while route ancestry remains an uppercase micro-label. */
    eyebrowAsLabel: Boolean = true,
    titleVariant: ScreenTitleVariant = ScreenTitleVariant.STANDARD,
    aboveTitle: (@Composable () -> Unit)? = null,
    /** A pushed screen's labelled Back, and with it the one-line header ([PushedHeader]): [titleVariant],
     *  [aboveTitle] and [compact] are for the screens without one. Tab ROOTS pass null: there is nothing
     *  above them to return to. */
    onBack: (() -> Unit)? = null,
    titleModifier: Modifier = Modifier,
) {
    val resolvedBack = onBack ?: LocalScreenBack.current
    val shellTrailing = LocalScreenTrailing.current
    val resolvedTrailing: (@Composable () -> Unit)? = when {
        trailing == null -> shellTrailing
        shellTrailing == null || trailing === shellTrailing -> trailing
        else -> ({
            Row(
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                trailing?.invoke()
                shellTrailing?.invoke()
            }
        })
    }
    if (resolvedBack != null) {
        PushedHeader(title, titleModifier, eyebrow, intro, resolvedBack, resolvedTrailing, below, modifier)
        return
    }
    Column(
        modifier
            .fillMaxWidth()
            .background(MaterialTheme.colorScheme.surface)
            .testTag(SCREEN_HEADER_TAG),
    ) {
        Column(
            Modifier.padding(
                start = Space.gutter,
                end = Space.gutter,
                top = Space.headerTop,
                bottom = Space.headerBottom,
            ),
        ) {
            if (aboveTitle != null) {
                aboveTitle()
                Spacer(Modifier.height(9.dp))
            }
            // A title alone is level with what sits beside it; under an eyebrow or intro, a screen's action takes the last line.
            Row(verticalAlignment = if (eyebrow == null && intro == null) Alignment.CenterVertically else Alignment.Bottom) {
                Column(Modifier.weight(1f)) {
                    if (eyebrow != null && !compact) {
                        // Drawn in capitals, announced as written: a screen reader may spell capitals out.
                        Box(if (eyebrowAsLabel) Modifier.announcedAs(eyebrow) else Modifier) {
                            Text(
                                if (eyebrowAsLabel) eyebrow.uppercase() else eyebrow,
                                style = if (eyebrowAsLabel) {
                                    MaterialTheme.typography.labelSmall
                                } else {
                                    MaterialTheme.typography.bodySmall
                                },
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        Spacer(Modifier.height(Space.eyebrowToTitle))
                    }
                    val titleStyle = when (titleVariant) {
                        ScreenTitleVariant.STANDARD -> MaterialTheme.typography.headlineMedium
                        ScreenTitleVariant.HOME -> MaterialTheme.typography.headlineMedium.copy(fontSize = 25.sp, lineHeight = 28.75.sp)
                        ScreenTitleVariant.SOLO_HOME -> MaterialTheme.typography.headlineMedium.copy(fontSize = 20.sp, lineHeight = 22.sp)
                        ScreenTitleVariant.PROMINENT -> MaterialTheme.typography.headlineLarge
                        ScreenTitleVariant.PROFILE -> MaterialTheme.typography.headlineMedium.copy(fontSize = 23.sp, lineHeight = 25.3.sp)
                        ScreenTitleVariant.COMPACT_LANDSCAPE -> MaterialTheme.typography.headlineMedium.copy(fontSize = 19.sp, lineHeight = 20.9.sp)
                        ScreenTitleVariant.OFFLINE_DOCUMENT -> MaterialTheme.typography.headlineMedium.copy(fontSize = 22.sp, lineHeight = 25.3.sp)
                    }
                    Text(
                        title,
                        style = titleStyle,
                        color = MaterialTheme.colorScheme.onSurface,
                        // Titles wrap to two lines and then ellipsis — never one clipped line.
                        maxLines = if (LocalDensity.current.fontScale > 1.3f) Int.MAX_VALUE else if (compact) 1 else 2,
                        overflow = TextOverflow.Ellipsis,
                        // TalkBack heading navigation needs a heading on every screen; the deleted
                        // `NutritionDayLayout` marked its own eyebrow this way, but no other
                        // `ScreenHeader` screen had one.
                        modifier = titleModifier.routeFocusFallback().semantics { heading() },
                    )
                    if (intro != null && !compact) {
                        Spacer(Modifier.height(Space.titleToIntro))
                        Text(
                            intro,
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                if (resolvedTrailing != null && LocalDensity.current.fontScale <= 1.3f) {
                    Spacer(Modifier.width(12.dp))
                    if (shellTrailing != null) {
                        // The shell's slot — the person chip — is pinned to the header's top edge,
                        // so it sits in the same place on every screen. Bottom-aligned, it followed
                        // the height of the text beside it: level with the title on Track, but
                        // pushed a line lower wherever an eyebrow and intro made the block taller
                        // (Allergies, Immunisations). A screen's own action keeps the bottom line.
                        Box(Modifier.align(Alignment.Top)) { resolvedTrailing() }
                    } else {
                        resolvedTrailing()
                    }
                }
            }
            // Enlarged action text must not squeeze a heading into fragments of a word.
            if (resolvedTrailing != null && LocalDensity.current.fontScale > 1.3f) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) { resolvedTrailing() }
            }
            if (below != null) {
                Spacer(Modifier.height(9.dp))
                below()
            }
        }
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    }
}

/**
 * A pushed screen's header: Back, the title and [trailing] on one line, then [below] (a hub's tabs).
 *
 * The line has no room for where the page sits or what it is for, and neither belongs there. [eyebrow] is
 * for WHOSE page it is, where no person chip says so, and [intro] for a person's own relationship and age;
 * any other sentence is the first line of the body ([com.dossiermd.ui.ScreenColumn] puts its intro there).
 */
@Composable
private fun PushedHeader(
    title: String,
    titleModifier: Modifier,
    eyebrow: String?,
    intro: String?,
    onBack: () -> Unit,
    trailing: (@Composable () -> Unit)?,
    below: (@Composable ColumnScope.() -> Unit)?,
    modifier: Modifier,
) {
    Column(modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface).testTag(SCREEN_HEADER_TAG)) {
        TitleLine(
            Modifier.fillMaxWidth().padding(end = Space.gutter, top = 3.dp, bottom = 3.dp),
            back = { com.dossiermd.ui.BackChevron(onBack) },
            title = {
                Column(Modifier.padding(vertical = 4.dp)) {
                    if (!eyebrow.isNullOrBlank()) HeaderCaption(eyebrow)
                    Text(
                        title,
                        style = MaterialTheme.typography.headlineSmall,
                        color = MaterialTheme.colorScheme.onSurface,
                        maxLines = if (LocalDensity.current.fontScale > 1.3f) Int.MAX_VALUE else 3,
                        overflow = TextOverflow.Ellipsis,
                        modifier = titleModifier.routeFocusFallback().semantics { heading() },
                    )
                    if (!intro.isNullOrBlank()) HeaderCaption(intro)
                }
            },
            trailing = { if (trailing != null) trailing() },
        )
        if (below != null) Column(Modifier.padding(start = Space.gutter, end = Space.gutter, bottom = 3.dp), content = below)
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
    }
}

@Composable
private fun HeaderCaption(text: String) = Text(
    text,
    style = MaterialTheme.typography.labelMedium,
    color = MaterialTheme.colorScheme.onSurfaceVariant,
)

/** Back, title and trailing side by side. Where the title's longest word does not fit beside [trailing], or
 *  the whole title is wider than two lines there (enlarged text, a wide control, a long record name),
 *  [trailing] takes a line of its own, at the end, under the title. */
@Composable
private fun TitleLine(
    modifier: Modifier,
    back: @Composable () -> Unit,
    title: @Composable () -> Unit,
    trailing: @Composable () -> Unit,
) = Layout(
    contents = listOf(back, title, { Row(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalAlignment = Alignment.CenterVertically) { trailing() } }),
    modifier = modifier,
) { (backs, titles, trailings), constraints ->
    val loose = constraints.copy(minWidth = 0, minHeight = 0)
    val backPart = backs.single().measure(loose)
    val room = (constraints.maxWidth - backPart.width).coerceAtLeast(0)
    val end = trailings.single().measure(loose)
    val gap = if (end.width > 0) 12.dp.roundToPx() else 0
    val narrow = (room - gap - end.width).coerceAtLeast(0)
    val beside = end.width == 0 ||
        titles.single().minIntrinsicWidth(Constraints.Infinity) <= narrow &&
        titles.single().maxIntrinsicWidth(Constraints.Infinity) <= narrow * 2
    val titlePart = titles.single().measure(loose.copy(maxWidth = if (beside) narrow else room))
    val line = maxOf(backPart.height, titlePart.height, if (beside) end.height else 0)
    layout(constraints.maxWidth, line + if (beside) 0 else end.height) {
        backPart.placeRelative(0, (line - backPart.height) / 2)
        titlePart.placeRelative(backPart.width, (line - titlePart.height) / 2)
        end.placeRelative(constraints.maxWidth - end.width, if (beside) (line - end.height) / 2 else line)
    }
}

/**
 * The footer action bar — a top hairline, the card colour, and one or two buttons.
 *
 * It is a sibling of the content column rather than the last card in it, so the primary action of a
 * screen is reachable without scrolling to the end of a long list. Where a screen has no actions it
 * simply passes no footer and the content runs to the bottom bar.
 */
@Composable
fun ScreenFooter(
    modifier: Modifier = Modifier,
    content: @Composable RowScope.() -> Unit,
) {
    Column(modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surface)) {
        HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
        Row(
            Modifier.padding(
                start = Space.gutter,
                end = Space.gutter,
                top = Space.headerTop,
                bottom = 14.dp,
            ),
            horizontalArrangement = Arrangement.spacedBy(Space.rowCardGap),
            verticalAlignment = Alignment.CenterVertically,
            content = content,
        )
    }
}

/**
 * A full-bleed banner strip directly under the header — offline, stale data, a queued write.
 *
 * It sits between the header and the content rather than inside either, because it must not scroll
 * away: a banner saying the readings below are from 07:05 is worthless once the readings have
 * scrolled past it. Full width, no gutter of its own beyond the standard one.
 */
@Composable
fun ScreenBanner(
    background: androidx.compose.ui.graphics.Color,
    modifier: Modifier = Modifier,
    content: @Composable RowScope.() -> Unit,
) {
    Row(
        modifier
            .fillMaxWidth()
            .background(background)
            .padding(horizontal = Space.gutter, vertical = 10.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
        verticalAlignment = Alignment.CenterVertically,
        content = content,
    )
}

/** Fills the remaining height and centres its content — the shape every empty, error and
 *  feature-off screen takes, with a 34dp inset so a two-line sentence breaks where the drawings
 *  break it. */
@Composable
fun CentredState(
    modifier: Modifier = Modifier,
    content: @Composable ColumnScope.() -> Unit,
) {
    Box(modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        Column(
            Modifier.fillMaxWidth().padding(horizontal = 34.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            content = content,
        )
    }
}
