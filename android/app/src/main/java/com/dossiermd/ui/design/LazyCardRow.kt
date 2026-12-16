package com.dossiermd.ui.design

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.Radius
import com.dossiermd.ui.theme.Space

/** A fragment of one divided card, allowing its rows to stay individually lazy. */
@Composable
fun LazyCardRow(first: Boolean, last: Boolean, showDivider: Boolean = true, content: @Composable () -> Unit) {
    val border = MaterialTheme.colorScheme.outlineVariant
    val shape = RoundedCornerShape(
        topStart = if (first) Radius.card else 0.dp, topEnd = if (first) Radius.card else 0.dp,
        bottomStart = if (last) Radius.card else 0.dp, bottomEnd = if (last) Radius.card else 0.dp,
    )
    Box(Modifier.clip(shape).background(MaterialTheme.colorScheme.surface).drawWithContent {
        drawContent()
        val line = 1.dp.toPx(); val edge = line / 2; val radius = Radius.card.toPx()
        val right = size.width - edge; val bottom = size.height - edge
        val path = Path().apply {
            if (first) {
                moveTo(edge, radius); quadraticTo(edge, edge, radius, edge)
                lineTo(size.width - radius, edge); quadraticTo(right, edge, right, radius)
            } else moveTo(right, 0f)
            lineTo(right, if (last) size.height - radius else size.height)
            if (last) {
                quadraticTo(right, bottom, size.width - radius, bottom)
                lineTo(radius, bottom); quadraticTo(edge, bottom, edge, size.height - radius)
            } else moveTo(edge, size.height)
            lineTo(edge, if (first) radius else 0f)
        }
        drawPath(path, border, style = Stroke(line))
        if (showDivider && !last) drawLine(border, Offset(Space.cardPaddingH.toPx(), bottom), Offset(size.width - Space.cardPaddingH.toPx(), bottom), line)
    }.padding(horizontal = Space.cardPaddingH)) { content() }
}
