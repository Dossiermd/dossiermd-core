package com.dossiermd.ui.design

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight

/**
 * The one "big number + small unit" figure — a vital, a lab reading, a home-dashboard metric.
 * Before this it was re-implemented per call site with hand-picked `fontSize` pairs and no shared
 * name for "the value" vs "the unit". [valueStyle] is the one legitimate size variance
 * between call sites (a dashboard tile reads smaller than a profile hero); pass the caller's
 * existing style through rather than inventing a new number.
 *
 * One `Text` over an `AnnotatedString` — matching the pre-existing call sites' own shape (and
 * `MaterialTheme.typography`-derived `SpanStyle`s) — with a two-space gap
 * before [unit], so the merged node still reads "82  kg" wherever a caller or test looks for it.
 * [unit] blank/null omits the unit entirely (no stray trailing gap).
 */
@Composable
fun ValueUnit(
    value: String,
    unit: String?,
    valueStyle: TextStyle,
    modifier: Modifier = Modifier,
    unitStyle: TextStyle = MaterialTheme.typography.bodySmall,
    unitColor: Color = MaterialTheme.colorScheme.onSurfaceVariant,
    valueWeight: FontWeight? = FontWeight.SemiBold,
) {
    val text = buildAnnotatedString {
        withStyle(valueStyle.copy(fontWeight = valueWeight).toSpanStyle()) { append(value) }
        if (!unit.isNullOrBlank()) {
            withStyle(unitStyle.copy(color = unitColor).toSpanStyle()) { append("  $unit") }
        }
    }
    Text(text, modifier = modifier)
}
