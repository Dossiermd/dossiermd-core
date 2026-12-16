package com.dossiermd.ui.design

import com.dossiermd.ui.FocusPresentation
import com.dossiermd.ui.routeFocusFallback
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.KeyboardArrowRight
import androidx.compose.material.icons.outlined.Mic
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.CardShape
import com.dossiermd.ui.theme.SheetShape
import com.dossiermd.ui.theme.Space

/**
 * One of the things the add sheet can start.
 *
 * [route] is where tapping it lands and [key] is the form it should open there — the screen it
 * lands on is often a hub, and the key says which of its forms to open ready to fill rather than
 * leaving the user to find it.
 */
data class AddTarget(val label: String, val note: String, val route: String, val key: String)

/**
 * The sheet the centre action opens.
 *
 * **It is a sheet, not a screen**, which is rule two of the navigation model: adding something is
 * an interruption of whatever you were doing, and it returns you there rather than pushing onto a
 * back stack you then have to unwind.
 *
 * **Tap opens the sheet; hold opens voice already listening when available.** Voice also sits at
 * the top of the sheet, in accent, above the grid; that row opens idle capture.
 *
 * The subtitle names the person the form will open against, because the sheet is reached from
 * anywhere and the answer to "for whom" is not on screen at the moment it is asked.
 *
 * A read-only viewer never sees this sheet — the shell passes no add action at all, rather than
 * showing it and failing on save.
 *
 * Dismissal is by drag handle or back. If a form opened from here has content, *that form* asks
 * before dismissing and offers to keep the draft; the sheet itself holds no state to lose.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AddSheet(
    forPersonName: String?,
    targets: List<AddTarget>,
    onVoice: (() -> Unit)?,
    onTarget: (AddTarget) -> Unit,
    onDismiss: () -> Unit,
    /** Overridden by the person profile's "Manage" sheet, which offers actions on the RECORD
     *  rather than things to add. Same component, same grid, same two-line heading — a second
     *  sheet implementation is exactly what this one exists to prevent. */
    title: String = "Add something",
    subtitle: String? = null,
) {
    FocusPresentation { focusModifier ->
        val state = rememberModalBottomSheetState(skipPartiallyExpanded = true)
        ModalBottomSheet(
            onDismissRequest = onDismiss,
            modifier = focusModifier,
            sheetState = state,
            shape = SheetShape,
            containerColor = MaterialTheme.colorScheme.surface,
        ) {
            Column(
                Modifier.verticalScroll(rememberScrollState()).padding(
                    start = Space.gutter,
                    end = Space.gutter,
                    bottom = Space.gutter,
                ),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                // The one sheet heading (design/SheetHeader.kt) — the same two lines the record editor
                // and the document sheet wear.
                SheetHeader(
                    title = title,
                    modifier = Modifier.routeFocusFallback(),
                    subtitle = subtitle ?: if (forPersonName != null) {
                        "For $forPersonName · the form opens ready to fill"
                    } else {
                        "The form opens ready to fill"
                    },
                )

                onVoice?.let { VoiceRow(it) }

                // The grid is whatever the caller offers, two to a row, in the order it hands them
                // over — the registry (ui/QuickAddTargets.kt) decides what a session may start, not
                // this component. The drawn order it keeps is Reading, Supplement, Food, Workout,
                // Event, Document, Person, with the regimen pair, Log sleep and Intimacy where their
                // flags put them. Reading leads because it is what the app is opened to do.
                //
                // An empty grid is never a resting state: the sheet is only opened for a session that
                // can write, so nothing to offer means the roster has not resolved yet.
                if (targets.isEmpty()) {
                    Text(
                        "Loading people…",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                targets.chunked(2).forEach { pair ->
                    // IntrinsicSize.Min lets the shorter card match the taller one, so a note that
                    // wraps onto two lines does not leave its neighbour floating half a row up.
                    Row(
                        Modifier.height(IntrinsicSize.Min),
                        horizontalArrangement = Arrangement.spacedBy(Space.cardGap),
                    ) {
                        pair.forEach { target ->
                            TargetCard(target, Modifier.weight(1f).fillMaxHeight()) { onTarget(target) }
                        }
                        // An odd count leaves the last row half-filled rather than stretching one card
                        // across both columns, so the grid stays a grid.
                        if (pair.size == 1) Box(Modifier.weight(1f))
                    }
                }

                if (onVoice != null) Text(
                    "You can review and change a spoken entry before saving.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

@Composable
private fun VoiceRow(onVoice: () -> Unit) {
    Card(
        shape = CardShape,
        colors = CardDefaults.cardColors(
            containerColor = toneTint(Tone.TEAL),
        ),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
        modifier = Modifier.fillMaxWidth().clickable(onClick = onVoice),
    ) {
        Row(
            Modifier.padding(horizontal = Space.cardPaddingH, vertical = Space.cardPaddingV),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Box(
                Modifier
                    .size(38.dp)
                    .clip(CircleShape)
                    .background(MaterialTheme.colorScheme.primary),
                contentAlignment = Alignment.Center,
            ) {
                Icon(
                    Icons.Outlined.Mic,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onPrimary,
                    modifier = Modifier.size(20.dp),
                )
            }
            Column(Modifier.weight(1f)) {
                Text(
                    "Just say it",
                    style = MaterialTheme.typography.titleSmall,
                    // On a tinted fill, text takes the tint's own foreground role.
                    color = MaterialTheme.colorScheme.onSecondaryContainer,
                )
                Text(
                    "“Dad’s blood pressure is 128 over 82”",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Icon(
                Icons.AutoMirrored.Outlined.KeyboardArrowRight,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onSurface,
                modifier = Modifier.size(18.dp),
            )
        }
    }
}

@Composable
private fun TargetCard(target: AddTarget, modifier: Modifier, onClick: () -> Unit) {
    Card(
        shape = CardShape,
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surface),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant),
        elevation = CardDefaults.cardElevation(defaultElevation = 0.dp),
        modifier = modifier.fillMaxWidth().clickable(onClick = onClick),
    ) {
        Column(
            Modifier.padding(horizontal = Space.cardPaddingH, vertical = Space.cardPaddingV),
        ) {
            Text(
                target.label,
                style = MaterialTheme.typography.titleSmall,
                color = MaterialTheme.colorScheme.onSurface,
            )
            Text(
                target.note,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(top = 3.dp),
            )
        }
    }
}
