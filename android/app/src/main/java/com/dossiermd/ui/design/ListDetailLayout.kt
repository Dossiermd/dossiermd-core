package com.dossiermd.ui.design

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.width
import androidx.compose.material3.VerticalDivider
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import com.dossiermd.ui.theme.Breakpoint

/**
 * Selection belongs to the destination. No detail BackHandler: system back leaves the destination.
 *
 * The detail pane takes no shell Back ([LocalScreenBack]): the list pane's header already carries the one Back
 * out of the destination, and a second in the detail header would be a duplicate control that leaves the
 * whole screen rather than the selection. The shell's person chip ([LocalScreenTrailing]) stays there too.
 */
@Composable
fun ListDetailLayout(
    list: @Composable () -> Unit,
    detail: @Composable () -> Unit,
) {
    if (isTwoPane()) {
        Row(Modifier.fillMaxSize()) {
            Box(Modifier.width(Breakpoint.listPaneWidth)) { list() }
            VerticalDivider()
            Box(Modifier.weight(1f)) { CompositionLocalProvider(LocalScreenBack provides null, LocalScreenTrailing provides null) { detail() } }
        }
    } else {
        list()
    }
}
