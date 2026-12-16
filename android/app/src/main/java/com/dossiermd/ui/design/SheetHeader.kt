package com.dossiermd.ui.design

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ProvideTextStyle
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.dp

/**
 * The heading every bottom sheet wears: serif `headlineSmall`, and one quiet line saying whose
 * record and when.
 *
 * Frames 24, 30 and 42 draw the same two lines on three different sheets, and the app had grown
 * three copies of them — the add sheet's own header, the document sheet's title row and the record
 * editor's sans `titleLarge`. This is that heading, once, with no padding of its own so the sheet
 * keeps owning its gutters.
 */
@Composable
fun SheetHeader(
    title: String,
    subtitle: String? = null,
    modifier: Modifier = Modifier,
) {
    SheetHeader(modifier) {
        Text(
            title,
            style = MaterialTheme.typography.headlineSmall,
            color = MaterialTheme.colorScheme.onSurface,
        )
        if (subtitle != null) {
            Text(
                subtitle,
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(top = 3.dp),
            )
        }
    }
}

/**
 * The same heading where the caller composes its own lines — the record editor's title changes with
 * the record type and its context line is assembled from the person and the date.
 *
 * [style] is the one knob: a sheet's heading is `headlineSmall` (frames 24, 30, 42) and a full-page
 * editor's is the screen-sized `headlineMedium`.
 */
@Composable
fun SheetHeader(
    modifier: Modifier = Modifier,
    style: TextStyle = MaterialTheme.typography.headlineSmall,
    content: @Composable ColumnScope.() -> Unit,
) {
    Column(modifier) {
        val scope = this
        // ProvideTextStyle emits no layout node, so the caller's lines still land in this column —
        // they simply start from the serif heading style instead of the sheet's body text.
        ProvideTextStyle(style.copy(color = MaterialTheme.colorScheme.onSurface)) { scope.content() }
    }
}
