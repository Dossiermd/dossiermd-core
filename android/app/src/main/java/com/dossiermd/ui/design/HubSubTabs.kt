package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.withFrameNanos
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.toSize
import com.dossiermd.ui.theme.PillShape
import com.dossiermd.ui.theme.Space

/** One sub-tab in a hub: what it says, and the route it lands on. */
data class SubTab(val label: String, val route: String)

/**
 * The sub-tab row a hub carries its group in.
 *
 * **A hub carries its group as sub-tabs, never as a nested list.** Track · Exercise has five
 * (Overview / Strength / Cardio / Classes / Sport & other); Track · Reproductive health has four
 * (Cycle / Pregnancy / Newborn / Growth). That is the rule this component exists to enforce: a hub
 * is a view across existing data, never a second place to enter it, so tapping a sub-tab changes
 * what is shown and never pushes a screen.
 *
 * The row scrolls horizontally rather than wrapping — five pills do not fit a 412dp width at any
 * font scale, and wrapping them onto two lines pushes the content down further than scrolling costs.
 * The content area beneath **swipes** between sub-tabs; top-level tabs never do.
 *
 * Pills are 999dp, 12sp semibold, active on `--accent` with primary text and inactive on `--muted`
 * with foreground text. Neither pairs a tone with its own text colour, so the row survives high
 * contrast unchanged.
 */
@Composable
fun HubSubTabs(
    tabs: List<SubTab>,
    selected: String,
    onSelect: (SubTab) -> Unit,
    modifier: Modifier = Modifier,
) {
    val selectedRequester = remember { BringIntoViewRequester() }
    var selectedSize by remember { mutableStateOf(Size.Zero) }
    val fade = with(LocalDensity.current) { 28.dp.toPx() }
    LaunchedEffect(selected, tabs.map { it.route }) {
        if (tabs.any { it.route == selected }) {
            // Deep links and body swipes can select a tab outside the current viewport.
            // Reveal it once after attachment, without overriding later manual scrolling.
            withFrameNanos { }
            // Clear of the fade too, so the selected pill is never the faint one.
            selectedRequester.bringIntoView(Rect(-fade, 0f, selectedSize.width + fade, selectedSize.height))
        }
    }
    val scroll = rememberScrollState()
    Row(
        modifier
            // The row fades out at the side that has more tabs, so a cut-off pill reads as "scroll".
            .graphicsLayer { compositingStrategy = CompositingStrategy.Offscreen }
            .drawWithContent {
                drawContent()
                if (scroll.canScrollForward) {
                    drawRect(Brush.horizontalGradient(listOf(Color.Black, Color.Transparent), size.width - fade, size.width), blendMode = BlendMode.DstIn)
                }
                if (scroll.canScrollBackward) {
                    drawRect(Brush.horizontalGradient(listOf(Color.Transparent, Color.Black), 0f, fade), blendMode = BlendMode.DstIn)
                }
            }
            .horizontalScroll(scroll),
        horizontalArrangement = Arrangement.spacedBy(7.dp),
    ) {
        tabs.forEach { tab ->
            val active = tab.route == selected
            // The touch target and the pill are separate on purpose. The drawings put the pill at
            // 5dp x 11dp, which is well under the 44dp floor the conventions set for anything
            // tappable, so the target is a transparent box around a pill that keeps its drawn size.
            // It costs the header about 10dp of height against the drawings; a sub-44dp target on a
            // medical app costs more.
            Box(
                Modifier
                    .let { if (active) it.bringIntoViewRequester(selectedRequester).onSizeChanged { size -> selectedSize = size.toSize() } else it }
                    .selectable(selected = active, role = Role.Tab, onClick = { onSelect(tab) })
                    .defaultMinSize(minHeight = Space.hitTarget),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    tab.label,
                    style = MaterialTheme.typography.labelMedium,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                    color = if (active) {
                        MaterialTheme.colorScheme.primary
                    } else {
                        MaterialTheme.colorScheme.onSurface
                    },
                    modifier = Modifier
                        .clip(PillShape)
                        .background(
                            if (active) {
                                MaterialTheme.colorScheme.secondaryContainer
                            } else {
                                MaterialTheme.colorScheme.surfaceVariant
                            },
                        )
                        .padding(horizontal = 11.dp, vertical = 5.dp),
                )
            }
        }
    }
}
