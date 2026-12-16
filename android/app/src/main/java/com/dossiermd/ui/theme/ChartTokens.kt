package com.dossiermd.ui.theme

import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.lerp

/**
 * The semantic ramps the charts and clinical bands are drawn with, resolved from theme tokens.
 *
 * These used to be hard-coded Tailwind hexes scattered across fourteen screens — an amber-500 here,
 * an emerald-500 there, a translucent sky-400 in the water glass. None of them moved with dark mode
 * or high contrast, which is the failure the redesign names first and the single most likely way an
 * implementation of it goes wrong. Every value here derives from `Brand` through [toneColor], so a
 * theme change reaches all of them at once.
 *
 * Two rules govern what lives here. **A tone is a fill or a glyph, never text** — everything in this
 * file is a fill, and a caller that wants a status *word* uses `StatusTag` instead. And **tone is
 * never the only signal**: every band, level and ramp step below is drawn beside a label that says
 * the same thing in words, so the meaning survives high contrast and colour blindness.
 */

/**
 * The mood ramp, rough (1) to great (5).
 *
 * A five-point ordinal needs five distinguishable steps, and the tone set has only three that carry
 * severity — so the ends are clay and sage and the middle interpolates through ochre. Interpolating
 * *between tokens* rather than picking two more hexes is what keeps the ramp theme-aware: in dark
 * mode all five move together, because all five are derived from three values that moved.
 */
@Composable
fun moodColor(mood: Int?): Color? {
    val rough = toneColor(Tone.CLAY)
    val middle = toneColor(Tone.OCHRE)
    val great = toneColor(Tone.SAGE)
    return when (mood) {
        1 -> rough
        2 -> lerp(rough, middle, 0.5f)
        3 -> middle
        4 -> lerp(middle, great, 0.6f)
        5 -> great
        else -> null
    }
}

/**
 * A questionnaire band's severity as a tone.
 *
 * Severity ranks a band by clinical concern rather than by numeric direction — an ability scale maps
 * full function to "none" and severe dependence to "high" — so the ramp is always "more concern is
 * warmer". Five severities collapse onto three tones, and that is deliberate: the band's own name
 * ("Moderately severe", "Severe") carries the distinction, and inventing two more tones for it would
 * mean using steel or plum, which are categorical and say nothing about severity.
 */
fun severityTone(severity: String?): Tone = when (severity) {
    "severe", "high", "critical", "moderately_severe" -> Tone.CLAY
    "moderate", "low", "mild" -> Tone.OCHRE
    "none" -> Tone.SAGE
    else -> Tone.MUTED
}

/** The fill for a severity region shaded behind a score chart. Faint enough to stay behind the
 *  line, and derived from the same tone the band's tag uses so the two agree. */
@Composable
fun severityBandFill(severity: String?): Color =
    toneColor(severityTone(severity)).copy(alpha = BAND_FILL_ALPHA)

/**
 * A resolver for severity band fills, for callers that need one inside a `Canvas`.
 *
 * A draw scope is not composable, so a token cannot be read from inside one. This resolves every
 * tone the ramp can produce up front and hands back a plain function the draw scope can call.
 */
@Composable
fun rememberSeverityBandFill(): (String?) -> Color {
    val clay = toneColor(Tone.CLAY).copy(alpha = BAND_FILL_ALPHA)
    val ochre = toneColor(Tone.OCHRE).copy(alpha = BAND_FILL_ALPHA)
    val sage = toneColor(Tone.SAGE).copy(alpha = BAND_FILL_ALPHA)
    val muted = toneColor(Tone.MUTED).copy(alpha = BAND_FILL_ALPHA)
    return { severity ->
        when (severityTone(severity)) {
            Tone.CLAY -> clay
            Tone.OCHRE -> ochre
            Tone.SAGE -> sage
            else -> muted
        }
    }
}

/**
 * The five glucose bands, from very low to very high.
 *
 * Clay at both ends, ochre either side of target, sage in range. Low and high share a tone and so do
 * very-low and very-high, which reads as ambiguous written down and is not on the chart: the bands
 * are stacked on a value axis, so below-target sits below the sage band and above-target sits above
 * it. Position disambiguates direction; the tone carries only how far from target it is, which is
 * the thing the tone set is for.
 */
fun glucoseBandTone(index: Int): Tone = when (index) {
    0 -> Tone.CLAY // very low
    1 -> Tone.OCHRE // low
    2 -> Tone.SAGE // in target
    3 -> Tone.OCHRE // high
    else -> Tone.CLAY // very high
}

/** The AGP target band, shaded behind the day overlay. */
@Composable
fun agpTargetBandFill(): Color = toneColor(Tone.SAGE).copy(alpha = BAND_FILL_ALPHA)

/**
 * Water is steel, everywhere.
 *
 * It is categorical rather than a severity — being under a hydration target is not a clinical
 * warning — and the drawings use `--steel` for the glass, the bar and the history. Naming it once
 * stops the next screen reaching for a sky blue that has no token behind it.
 */
val WaterTone = Tone.STEEL

/** The fill of a filled glass, bar or ring for a hydration figure. */
@Composable
fun waterFill(): Color = toneColor(WaterTone)

/** The unfilled remainder behind a hydration figure. */
@Composable
fun waterTrack(): Color = toneColor(WaterTone).copy(alpha = TRACK_ALPHA)

/** A target that was met, and one that was missed — sage and clay, drawn as fills on a calendar
 *  cell or an adherence pip rather than as text. */
@Composable
fun goalMetFill(): Color = toneColor(Tone.SAGE)

@Composable
fun goalMissedFill(): Color = toneColor(Tone.CLAY).copy(alpha = 0.6f)

/** A reference band shaded behind a measurement chart — the range the readings are being judged
 *  against, not a goal. */
@Composable
fun referenceBandFill(): Color = toneColor(Tone.SAGE).copy(alpha = BAND_FILL_ALPHA)

/** An activity or session window shaded behind a chart, marking when something was happening
 *  rather than how good it was. */
@Composable
fun activityBandFill(): Color = toneColor(Tone.OCHRE).copy(alpha = 0.15f)

/** Shaded regions sit behind a line and must not compete with it. */
private const val BAND_FILL_ALPHA = 0.13f

/** An unfilled track behind a filled bar. */
private const val TRACK_ALPHA = 0.14f
