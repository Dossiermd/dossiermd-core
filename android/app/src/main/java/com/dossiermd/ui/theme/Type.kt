package com.dossiermd.ui.theme

import androidx.compose.material3.Typography
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontVariation
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.LineHeightStyle
import androidx.compose.ui.unit.sp
import com.dossiermd.R

/**
 * The redesign's two faces, bundled rather than fetched.
 *
 * **Hanken Grotesk** for UI, **Newsreader** for serif display headings — the pair the design system
 * is authored in (`_ds/…/fonts/fonts.css`). Both ship in `res/font` as variable TTFs converted from
 * the woff2 faces already vendored at `web/public/fonts/`, so the two clients render the same
 * outlines. They are **never** loaded as downloadable Google Fonts: that would reintroduce the
 * runtime Google request web/ and admin/ deliberately removed.
 *
 * Both files carry a `wght` axis, so every weight below is one instance of one file rather than a
 * separate static face — six weights cost nothing extra on disk. `FontVariation` needs API 26,
 * which is this module's minSdk.
 *
 * The subset is Google's `latin` range, matching the design bundle exactly. Glyphs outside it fall
 * back to the platform chain the way any missing glyph does, so a name with an unusual mark still
 * renders — it simply renders in the system face.
 */
private fun hanken(weight: FontWeight) = Font(
    R.font.hanken_grotesk_variable,
    weight = weight,
    variationSettings = FontVariation.Settings(FontVariation.weight(weight.weight)),
)

/**
 * Newsreader also carries an optical-size axis. Display headings sit between 20sp and 34sp in the
 * drawings, so they are pinned to an 18pt optical size — the face's own default, and the size its
 * proportions were drawn for. Letting `opsz` track the rendered size would make the 34sp cycle-day
 * figure and the 21sp empty-state title disagree about stroke contrast.
 * Use a raw axis value: opticalSizing(18.sp) multiplies by accessibility fontScale,
 * which changes outlines and can reuse a scale-dependent typeface across captures.
 * Text sizes remain in sp and still scale; only the font outline design axis is fixed.
 */
private fun newsreader(weight: FontWeight) = Font(
    R.font.newsreader_variable,
    weight = weight,
    variationSettings = FontVariation.Settings(
        FontVariation.weight(weight.weight),
        FontVariation.Setting("opsz", 18f),
    ),
)

/** UI face — labels, body, values, everything that is not a display heading. */
val HankenGrotesk = FontFamily(
    hanken(FontWeight.Light),
    hanken(FontWeight.Normal),
    hanken(FontWeight.Medium),
    hanken(FontWeight.SemiBold),
    hanken(FontWeight.Bold),
)

/** Display face — the serif titles at the top of a screen, and the large figures beside them. */
val Newsreader = FontFamily(
    newsreader(FontWeight.Normal),
    newsreader(FontWeight.Medium),
    newsreader(FontWeight.SemiBold),
    newsreader(FontWeight.Bold),
)

/**
 * Trim the first line's leading so a serif title sits where the drawings put it.
 *
 * Compose centres a line inside its line height by default, which pushes a 24sp/1.1 title down by a
 * couple of dp and breaks the measured 5dp eyebrow-to-title gap. The drawings' headers are built on
 * a text box whose top edge is the glyph box, so the header block trims the top of the first line
 * and the bottom of the last.
 */
private val TrimBoth = LineHeightStyle(
    alignment = LineHeightStyle.Alignment.Center,
    trim = LineHeightStyle.Trim.Both,
)

private fun serif(size: Int, lineHeight: Float, weight: FontWeight = FontWeight.Normal) = TextStyle(
    fontFamily = Newsreader,
    fontWeight = weight,
    fontSize = size.sp,
    lineHeight = (size * lineHeight).sp,
    lineHeightStyle = TrimBoth,
)

private fun sans(
    size: Float,
    lineHeight: Float,
    weight: FontWeight = FontWeight.Normal,
    tracking: Float = 0f,
) = TextStyle(
    fontFamily = HankenGrotesk,
    fontWeight = weight,
    fontSize = size.sp,
    lineHeight = (size * lineHeight).sp,
    letterSpacing = tracking.sp,
)

/**
 * The type scale, measured off the drawings rather than taken from Material's defaults.
 *
 * The mapping that matters: **display and headline are Newsreader**, everything else is Hanken
 * Grotesk. Screen titles are `headlineMedium` (24sp serif); the big figures a screen leads with —
 * cycle day, gestational age, a night's duration — are `displaySmall` (34sp serif).
 *
 * `bodySmall` at 11.5sp is the floor the conventions set, and it is reserved for supporting lines.
 * A value never renders at it.
 */
val DossierTypography = Typography(
    displayLarge = serif(44, 1.08f),
    displayMedium = serif(40, 1.1f),
    displaySmall = serif(34, 1.0f),

    headlineLarge = serif(26, 1.1f),
    headlineMedium = serif(24, 1.1f),
    headlineSmall = serif(21, 1.25f),

    // Card and sheet titles stay sans — only screen-level headings take the serif.
    titleLarge = sans(20f, 1.2f, FontWeight.SemiBold),
    titleMedium = sans(16f, 1.3f, FontWeight.SemiBold),
    titleSmall = sans(13.5f, 1.3f, FontWeight.SemiBold),

    bodyLarge = sans(15f, 1.5f),
    bodyMedium = sans(13f, 1.45f),
    bodySmall = sans(11.5f, 1.45f),

    labelLarge = sans(13f, 1.2f, FontWeight.SemiBold),
    labelMedium = sans(12f, 1.3f, FontWeight.Medium),
    // The eyebrow above every screen title: 10.5sp, uppercase, 0.1em tracking.
    labelSmall = sans(10.5f, 1.3f, FontWeight.SemiBold, tracking = 1.05f),
)

/**
 * Tabular figures.
 *
 * The convention is narrow and worth stating: **anything that sits in a column or updates in
 * place** — times, doses, measurements, counts, centiles, percentages. Proportional figures make a
 * column of readings jitter horizontally as the digits change, which is exactly the surface where a
 * reader is comparing one row against the row above it.
 *
 * It is not for prose. A gestational age inside a sentence reads better proportional.
 */
fun TextStyle.tabular(): TextStyle = copy(fontFeatureSettings = "tnum")
