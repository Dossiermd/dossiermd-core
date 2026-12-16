package com.dossiermd.ui.theme

import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.Easing
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.unit.dp

/**
 * The thirteen measured spacing values, and nothing else.
 *
 * These were measured off the redesign drawings, not chosen. Where a screen appears to depart from
 * them the screen is wrong and this table is right — every exception in the drawings turned out to
 * be a value tightened to fit, which is a sign the content needed cutting rather than the spacing.
 *
 * The one to know before writing a line: **the screen gutter is 18dp everywhere**, including inside
 * the column that holds cards. Nothing sits closer to the edge.
 */
object Space {
    /** Left and right on every screen. Nothing sits closer to the edge than this. */
    val gutter = 18.dp

    /** The card-coloured header band: 12dp above the eyebrow, 12dp below the last line in it. */
    val headerTop = 12.dp
    val headerBottom = 12.dp

    /** Eyebrow (10.5sp, uppercase, 0.1em tracking, muted-foreground) to the serif title. */
    val eyebrowToTitle = 5.dp

    /** Title to the optional 12sp muted intro line. */
    val titleToIntro = 4.dp

    /** The header's bottom hairline to the first card under it. */
    val headerToFirstCard = 12.dp

    /** Card to card down a screen. */
    val cardGap = 10.dp

    /** Card to card where the cards are single-line rows rather than sections. */
    val rowCardGap = 8.dp

    /** Card padding: 16dp horizontal, 12dp vertical. */
    val cardPaddingH = 16.dp
    val cardPaddingV = 12.dp

    /** Vertical card padding where the first child is a large figure. */
    val cardPaddingVFigure = 14.dp

    /** Row to row inside a card. */
    val rowGap = 11.dp

    /** Row to row where the rows are dense. */
    val rowGapDense = 9.dp

    /** A progress bar and the label that names it. */
    val barLabelGap = 7.dp

    /** Row title (13.5sp semibold) to subtitle (11.5sp). */
    val titleToSubtitle = 2.dp

    /** The leading tile on a row: 34dp, holding an 18–20dp glyph. */
    val iconTile = 34.dp
    val iconGlyph = 19.dp

    /** Status tag / pill padding. */
    val pillPaddingH = 9.dp
    val pillPaddingV = 3.dp

    /** The bottom bar: 8dp top, 10dp bottom, 6dp sides. */
    val barTop = 8.dp
    val barBottom = 10.dp
    val barSides = 6.dp

    /** The bar's centre action, and how far it is raised above the bar. */
    val barAction = 48.dp
    val barActionRaise = 16.dp

    /** Minimum hit target. Nothing tappable is smaller. */
    val hitTarget = 48.dp

    /** The tab bar's icon-only target, used past a 1.6x font scale. */
    val barIconOnlyTarget = 56.dp
}

/**
 * Four radii. There are no others.
 *
 * 18dp cards, 12dp controls, 999dp pills, 24dp sheets and dialogs. [DossierShapes] wires the first
 * three into Material's slots; [pill] and [sheet] are named here because Material has no slot that
 * means either of them.
 */
object Radius {
    val card = 18.dp
    val control = 12.dp
    val sheet = 24.dp
    val pill = 999.dp
}

val PillShape = RoundedCornerShape(Radius.pill)
val CardShape = RoundedCornerShape(Radius.card)
val ControlShape = RoundedCornerShape(Radius.control)
val SheetShape = RoundedCornerShape(topStart = Radius.sheet, topEnd = Radius.sheet)
val DialogShape = RoundedCornerShape(Radius.sheet)

/**
 * The eight motion entries, several of them deliberately none.
 *
 * This app is opened to check something and closed again, so motion gets out of the way of that.
 * Two are worth knowing before writing a transition: **switching tabs has no transition at all** —
 * it is a hard cut, because each tab restores its own scroll position and cross-fading makes the app
 * feel slower than it is — and **charts have no entrance animation**, because a line that draws
 * itself delays the reading and these are clinical values.
 *
 * Honour the system's reduce-motion setting by dropping everything here to a cross-fade.
 */
object Motion {
    /** Standard easing for a push or pop. */
    val standard: Easing = FastOutSlowInEasing

    /** Emphasised decelerate — the add sheet rising over its scrim. */
    val emphasisedDecelerate: Easing = CubicBezierEasing(0.05f, 0.7f, 0.1f, 1.0f)

    /** Tab switch. A hard cut; there is no duration to pick. */
    const val TAB_SWITCH_MS = 0

    /** Push and pop, sliding from the trailing edge. The platform default. */
    const val PUSH_MS = 240

    /** The add sheet: 280ms in, 200ms out. */
    const val SHEET_IN_MS = 280
    const val SHEET_OUT_MS = 200

    /** Dialogs: a fade and a 0.96 -> 1 scale. Destructive dialogs use the same timing — slowing one
     *  down to add gravity makes it feel broken, not serious. */
    const val DIALOG_MS = 180
    const val DIALOG_SCALE_FROM = 0.96f

    /** Skeleton to content. A cross-fade, no shimmer: the row heights already match, so nothing
     *  moves and only the fill changes. */
    const val SKELETON_MS = 120

    /** Sub-tab change — the content area fades, the tab row itself does not animate. */
    const val SUBTAB_MS = 150

    /** Charts on first paint. Deliberately none. */
    const val CHART_ENTRANCE_MS = 0

    /** A queued offline write resolving: its ochre tint fades out in place. The row does not move
     *  or re-sort. */
    const val QUEUED_RESOLVE_MS = 200
}

/**
 * The adaptive breakpoints.
 *
 * The 840dp one is the only adaptive change that alters *behaviour* rather than layout: selection
 * replaces navigation, so back leaves the destination rather than the selected row.
 */
object Breakpoint {
    /** At or above this width the bottom bar becomes a vertical rail. */
    val rail = 600.dp

    /** At or above this width a list destination splits into list and detail. */
    val twoPane = 840.dp

    /** The rail's width, and the list pane's width beside it in two-pane. */
    val railWidth = 88.dp
    val listPaneWidth = 340.dp

    /** Past this font scale the bar drops its labels for icons rather than wrapping onto two
     *  lines. */
    const val ICON_ONLY_FONT_SCALE = 1.6f
}
