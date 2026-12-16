package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SwipeToDismissBox
import androidx.compose.material3.SwipeToDismissBoxValue
import androidx.compose.material3.Text
import androidx.compose.material3.rememberSwipeToDismissBoxState
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.semantics.CustomAccessibilityAction
import androidx.compose.ui.semantics.customActions
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneColor
import com.dossiermd.ui.theme.toneTint

/**
 * One side of a swipe: what it looks like behind the row, and what it does.
 *
 * [onTrigger] never performs the thing it names. A take goes through [UndoQueue] so the write
 * waits out its undo window; a delete opens a confirm dialog. `android/CLAUDE.md` (UI conventions) is explicit
 * that the swipe reveals an action rather than being one — these are medical records, and a
 * gesture the user can make by accident in a pocket must not be the last word.
 */
data class SwipeAction(
    val label: String,
    val icon: ImageVector,
    val tone: Tone,
    val onTrigger: () -> Unit,
)

/**
 * A row that can be swiped left, right, both or neither.
 *
 * Pass null for a direction to leave it inert, which is how the read-only lists stay read-only:
 * `android/CLAUDE.md` (UI conventions) gives lab results, the activity log and anything device-sourced no
 * swipe at all, because nothing there is the user's to remove and a gesture that does nothing
 * is worse than no gesture.
 *
 * **The row always springs back.** Neither direction dismisses it: marking a dose taken leaves
 * the medication on screen, and a delete has a dialog still to clear. `confirmValueChange`
 * therefore fires the action and returns false, which is what makes this a swipe-to-act rather
 * than a swipe-to-dismiss.
 *
 * Both actions are also exposed as accessibility custom actions. A swipe is invisible to
 * TalkBack, so without these the only way to mark a dose taken would be one the screen reader
 * cannot describe or reach.
 */
@Composable
fun SwipeRow(
    start: SwipeAction? = null,
    end: SwipeAction? = null,
    modifier: Modifier = Modifier,
    content: @Composable () -> Unit,
) {
    if (start == null && end == null) {
        Box(modifier) { content() }
        return
    }

    val state = rememberSwipeToDismissBoxState(
        confirmValueChange = { value ->
            when (value) {
                SwipeToDismissBoxValue.StartToEnd -> start?.onTrigger()
                SwipeToDismissBoxValue.EndToStart -> end?.onTrigger()
                SwipeToDismissBoxValue.Settled -> Unit
            }
            false // always spring back — see the doc comment
        },
    )

    val actions = listOfNotNull(
        start?.let { CustomAccessibilityAction(it.label) { it.onTrigger(); true } },
        end?.let { CustomAccessibilityAction(it.label) { it.onTrigger(); true } },
    )

    SwipeToDismissBox(
        state = state,
        enableDismissFromStartToEnd = start != null,
        enableDismissFromEndToStart = end != null,
        modifier = modifier.semantics { customActions = actions },
        backgroundContent = {
            val action = when (state.dismissDirection) {
                SwipeToDismissBoxValue.StartToEnd -> start
                SwipeToDismissBoxValue.EndToStart -> end
                SwipeToDismissBoxValue.Settled -> null
            }
            if (action != null) SwipeBackground(action, state.dismissDirection)
        },
        content = { content() },
    )
}

/**
 * What sits behind the row while it is being dragged.
 *
 * The tone is a tinted FILL with the label in `onSurface` — never tone-coloured text. Sage,
 * ochre and clay are mid-lightness chart fills and measure 2.5–3.3:1 as type on the page, which
 * is the colour rule in `android/CLAUDE.md` (UI conventions); the icon may carry the tone because a glyph is
 * not text.
 */
@Composable
private fun SwipeBackground(action: SwipeAction, direction: SwipeToDismissBoxValue) {
    val alignment =
        if (direction == SwipeToDismissBoxValue.StartToEnd) Alignment.CenterStart
        else Alignment.CenterEnd
    Box(
        Modifier
            .fillMaxSize()
            .background(toneTint(action.tone), MaterialTheme.shapes.large)
            .padding(horizontal = Space.cardPaddingH),
        contentAlignment = alignment,
    ) {
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Icon(
                action.icon,
                contentDescription = null, // the row's custom action already names it
                tint = toneColor(action.tone),
                modifier = Modifier.size(Space.iconGlyph),
            )
            Text(
                action.label,
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.onSurface,
            )
        }
    }
}
