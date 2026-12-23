package com.dossiermd.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance

/**
 * Brand tokens mirroring the web app's CSS variables (web/src/index.css), so the
 * two clients look like one product. Color.hsl(hueDegrees, saturation, lightness)
 * lets us copy the HSL values verbatim — no manual hex conversion.
 */
object Brand {
    // Light — "Dossier" warm-paper palette (mirrors web index.css :root, redesign). The page
    // is a soft warm cream, cards a near-white paper, ink a warm near-black, primary a deep
    // teal. Color.hsl values copy the web CSS variables verbatim.
    val primary = Color.hsl(174f, 0.74f, 0.25f)
    val primaryFg = Color.hsl(0f, 0f, 1f)
    val background = Color.hsl(40f, 0.33f, 0.93f)
    val foreground = Color.hsl(38f, 0.13f, 0.12f)
    val card = Color.hsl(40f, 0.60f, 0.98f)
    // surface-2 — chips, segmented controls, headers read as a distinct surface (web --muted).
    val muted = Color.hsl(40f, 0.32f, 0.89f)
    val mutedFg = Color.hsl(42f, 0.08f, 0.38f)
    val accent = Color.hsl(165f, 0.25f, 0.91f)
    val accentFg = Color.hsl(174f, 0.74f, 0.25f)
    val destructive = Color.hsl(7f, 0.50f, 0.43f)
    val success = Color.hsl(104f, 0.27f, 0.34f)
    val border = Color.hsl(40f, 0.26f, 0.87f)

    // Dark (web .dark)
    val dPrimary = Color.hsl(169f, 0.53f, 0.53f)
    val dPrimaryFg = Color.hsl(171f, 0.66f, 0.08f)
    val dBackground = Color.hsl(30f, 0.21f, 0.07f)
    val dForeground = Color.hsl(40f, 0.41f, 0.93f)
    val dCard = Color.hsl(33f, 0.15f, 0.12f)
    val dMuted = Color.hsl(27f, 0.14f, 0.16f)
    val dMutedFg = Color.hsl(35f, 0.13f, 0.64f)
    val dAccent = Color.hsl(170f, 0.41f, 0.15f)
    val dAccentFg = Color.hsl(169f, 0.53f, 0.53f)
    val dDestructive = Color.hsl(8f, 0.70f, 0.67f)
    val dDestructiveFg = Color.hsl(30f, 0.21f, 0.07f)
    val dSuccess = Color.hsl(96f, 0.31f, 0.66f)
    val dBorder = Color.hsl(30f, 0.12f, 0.19f)

    // Editorial accent set (web --ink-3/--sage/--clay/--ochre/--plum/--steel + tints), used
    // for category/status dots, badges, charts and tinted icon tiles. See Tone / toneColor().
    val ink3 = Color.hsl(39f, 0.09f, 0.38f)
    val sage = Color.hsl(104f, 0.30f, 0.34f); val sageTint = Color.hsl(92f, 0.35f, 0.90f)
    val clay = Color.hsl(16f, 0.45f, 0.42f); val clayTint = Color.hsl(23f, 0.51f, 0.91f)
    val ochre = Color.hsl(38f, 0.52f, 0.33f); val ochreTint = Color.hsl(42f, 0.60f, 0.88f)
    val plum = Color.hsl(306f, 0.14f, 0.42f); val plumTint = Color.hsl(305f, 0.24f, 0.91f)
    val steel = Color.hsl(210f, 0.26f, 0.41f); val steelTint = Color.hsl(208f, 0.32f, 0.91f)
    val dInk3 = Color.hsl(36f, 0.10f, 0.55f)
    val dSage = Color.hsl(96f, 0.31f, 0.66f); val dSageTint = Color.hsl(103f, 0.27f, 0.13f)
    val dClay = Color.hsl(18f, 0.61f, 0.66f); val dClayTint = Color.hsl(20f, 0.38f, 0.14f)
    val dOchre = Color.hsl(41f, 0.64f, 0.64f); val dOchreTint = Color.hsl(42f, 0.42f, 0.13f)
    val dPlum = Color.hsl(309f, 0.25f, 0.67f); val dPlumTint = Color.hsl(311f, 0.15f, 0.14f)
    val dSteel = Color.hsl(209f, 0.34f, 0.66f); val dSteelTint = Color.hsl(207f, 0.32f, 0.13f)

    // Calendar cells belonging to an adjacent month — a clearly recessed warm shade so
    // leading/trailing (next-month) days read as "not this month" (web --calendar-outside).
    val calendarOutside = Color.hsl(40f, 0.24f, 0.84f)
    val dCalendarOutside = Color.hsl(30f, 0.12f, 0.05f)
}

/** True when the *applied* theme is dark — resolves the app's light/dark override (a forced
 *  light app on a dark phone, etc.), not just the system setting, so the tone helpers below
 *  pick the variant that actually matches what's on screen. */
@Composable
private fun resolvedDark(): Boolean = MaterialTheme.colorScheme.background.luminance() < 0.5f

/** `success` isn't a Material role; expose it for status chips/charts. */
val successColor: Color
    @Composable get() = if (resolvedDark()) Brand.dSuccess else Brand.success

/** Recessed shade for adjacent-month calendar cells (web --calendar-outside). */
val calendarOutsideColor: Color
    @Composable get() = if (resolvedDark()) Brand.dCalendarOutside else Brand.calendarOutside

/** Editorial accent tones (web `Tone`) for category/status dots, badges, charts and tinted
 *  icon tiles. `toneColor` is the solid accent, `toneTint` the soft surface behind it; both
 *  resolve light/dark. Mirrors `web/src/components/ui/section.tsx`. */
enum class Tone { TEAL, SAGE, CLAY, OCHRE, PLUM, STEEL, MUTED }

@Composable
fun toneColor(tone: Tone): Color {
    val dark = resolvedDark()
    return when (tone) {
        Tone.TEAL -> if (dark) Brand.dPrimary else Brand.primary
        Tone.SAGE -> if (dark) Brand.dSage else Brand.sage
        Tone.CLAY -> if (dark) Brand.dClay else Brand.clay
        Tone.OCHRE -> if (dark) Brand.dOchre else Brand.ochre
        Tone.PLUM -> if (dark) Brand.dPlum else Brand.plum
        Tone.STEEL -> if (dark) Brand.dSteel else Brand.steel
        Tone.MUTED -> if (dark) Brand.dMutedFg else Brand.mutedFg
    }
}

@Composable
fun toneTint(tone: Tone): Color {
    val dark = resolvedDark()
    return when (tone) {
        Tone.TEAL -> if (dark) Brand.dAccent else Brand.accent
        Tone.SAGE -> if (dark) Brand.dSageTint else Brand.sageTint
        Tone.CLAY -> if (dark) Brand.dClayTint else Brand.clayTint
        Tone.OCHRE -> if (dark) Brand.dOchreTint else Brand.ochreTint
        Tone.PLUM -> if (dark) Brand.dPlumTint else Brand.plumTint
        Tone.STEEL -> if (dark) Brand.dSteelTint else Brand.steelTint
        Tone.MUTED -> if (dark) Brand.dMuted else Brand.muted
    }
}

private val LightColors = lightColorScheme(
    primary = Brand.primary,
    onPrimary = Brand.primaryFg,
    secondary = Brand.primary,
    onSecondary = Brand.primaryFg,
    secondaryContainer = Brand.accent,
    onSecondaryContainer = Brand.accentFg,
    background = Brand.background,
    onBackground = Brand.foreground,
    surface = Brand.card,
    // Material 3's newer containers otherwise inherit its lavender default palette.
    // The kit uses the same --card / --popover paper for cards, menus and dialogs;
    // only recessed or filled controls use --muted. No elevation colour is invented.
    surfaceContainerLowest = Brand.background,
    surfaceContainerLow = Brand.card,
    surfaceContainer = Brand.card,
    surfaceContainerHigh = Brand.card,
    surfaceContainerHighest = Brand.muted,
    surfaceBright = Brand.card,
    surfaceDim = Brand.muted,
    surfaceTint = Brand.card,
    onSurface = Brand.foreground,
    surfaceVariant = Brand.muted,
    onSurfaceVariant = Brand.mutedFg,
    error = Brand.destructive,
    onError = Color.White,
    outline = Brand.border,
    outlineVariant = Brand.border,
)

private val DarkColors = darkColorScheme(
    primary = Brand.dPrimary,
    onPrimary = Brand.dPrimaryFg,
    secondary = Brand.dPrimary,
    onSecondary = Brand.dPrimaryFg,
    secondaryContainer = Brand.dAccent,
    onSecondaryContainer = Brand.dAccentFg,
    background = Brand.dBackground,
    onBackground = Brand.dForeground,
    surface = Brand.dCard,
    surfaceContainerLowest = Brand.dBackground,
    surfaceContainerLow = Brand.dCard,
    surfaceContainer = Brand.dCard,
    surfaceContainerHigh = Brand.dCard,
    surfaceContainerHighest = Brand.dMuted,
    surfaceBright = Brand.dMuted,
    surfaceDim = Brand.dBackground,
    surfaceTint = Brand.dCard,
    onSurface = Brand.dForeground,
    surfaceVariant = Brand.dMuted,
    onSurfaceVariant = Brand.dMutedFg,
    error = Brand.dDestructive,
    onError = Brand.dDestructiveFg,
    outline = Brand.dBorder,
    outlineVariant = Brand.dBorder,
)

/**
 * Four radii, and the redesign names no others: **18dp cards, 12dp controls, 999dp pills, 24dp
 * sheets and dialogs** (`--radius: 1.125rem` ≈ 18dp).
 *
 * Material has four slots and the design has three that map onto them, so `extraSmall`/`small` both
 * take the control radius and `large`/`extraLarge` both take the sheet radius. That way every
 * Material component lands on a value the design actually names rather than on an interpolation
 * between two of them — a menu at 12dp and a dialog at 24dp, never a 22dp or 28dp corner that
 * appears nowhere in the drawings. Pills have no Material slot; they come from [PillShape].
 */
private val BrandShapes = Shapes(
    extraSmall = RoundedCornerShape(Radius.control),
    small = RoundedCornerShape(Radius.control),
    medium = RoundedCornerShape(Radius.card),
    large = RoundedCornerShape(Radius.sheet),
    extraLarge = RoundedCornerShape(Radius.sheet),
)

/** Selectable accent palettes — TEAL is the default (matches Brand). Hues mirror the
 *  web `[data-accent]` overrides in index.css so the clients stay in lockstep. */
enum class Accent { TEAL, GREEN, BLUE, VIOLET, ROSE, ORANGE }

private data class AccentColors(
    val primary: Color,
    val dPrimary: Color,
    val accent: Color,
    val accentFg: Color,
    val dAccent: Color,
    val dAccentFg: Color,
    /** Violet and rose are too light in dark theme for the teal-tinted default. */
    val dPrimaryFg: Color = Brand.dPrimaryFg,
)

private fun accentColors(a: Accent): AccentColors = when (a) {
    Accent.TEAL -> AccentColors(
        Color.hsl(174f, 0.74f, 0.25f), Color.hsl(169f, 0.53f, 0.53f),
        Color.hsl(165f, 0.25f, 0.91f), Color.hsl(174f, 0.74f, 0.25f),
        Color.hsl(170f, 0.41f, 0.15f), Color.hsl(169f, 0.53f, 0.53f),
    )
    Accent.GREEN -> AccentColors(
        Color.hsl(142f, 0.64f, 0.27f), Color.hsl(142f, 0.52f, 0.49f),
        Color.hsl(142f, 0.50f, 0.94f), Color.hsl(142f, 0.64f, 0.22f),
        Color.hsl(142f, 0.34f, 0.20f), Color.hsl(142f, 0.56f, 0.70f),
    )
    Accent.BLUE -> AccentColors(
        Color.hsl(217f, 0.78f, 0.45f), Color.hsl(213f, 0.80f, 0.66f),
        Color.hsl(217f, 0.60f, 0.95f), Color.hsl(217f, 0.78f, 0.32f),
        Color.hsl(217f, 0.40f, 0.22f), Color.hsl(213f, 0.80f, 0.76f),
    )
    Accent.VIOLET -> AccentColors(
        Color.hsl(263f, 0.62f, 0.52f), Color.hsl(263f, 0.70f, 0.74f),
        Color.hsl(263f, 0.56f, 0.95f), Color.hsl(263f, 0.62f, 0.36f),
        Color.hsl(263f, 0.36f, 0.24f), Color.hsl(263f, 0.70f, 0.80f),
        Color.hsl(263f, 0.32f, 0.10f),
    )
    Accent.ROSE -> AccentColors(
        Color.hsl(346f, 0.70f, 0.43f), Color.hsl(346f, 0.74f, 0.71f),
        Color.hsl(346f, 0.70f, 0.95f), Color.hsl(346f, 0.70f, 0.34f),
        Color.hsl(346f, 0.40f, 0.24f), Color.hsl(346f, 0.74f, 0.78f),
        Color.hsl(346f, 0.32f, 0.10f),
    )
    Accent.ORANGE -> AccentColors(
        Color.hsl(24f, 0.80f, 0.35f), Color.hsl(28f, 0.84f, 0.58f),
        Color.hsl(28f, 0.80f, 0.94f), Color.hsl(24f, 0.80f, 0.32f),
        Color.hsl(26f, 0.44f, 0.22f), Color.hsl(30f, 0.84f, 0.74f),
    )
}

/** A representative swatch (light primary) for the accent picker UI. */
fun accentSwatch(a: Accent): Color = accentColors(a).primary

/** Editorial type system — the real faces, bundled. See `Type.kt`: **Newsreader** for display and
 *  headline, **Hanken Grotesk** for everything else, both as variable TTFs in `res/font` converted
 *  from the woff2 faces already vendored at `web/public/fonts/`. Never downloadable Google Fonts:
 *  that would reintroduce the runtime Google request web/ and admin/ removed.
 *  The scale is measured off the redesign drawings rather than taken from Material's defaults. */
private val BrandTypography = DossierTypography

/** User appearance preference (mirrors the web app's light/dark/system toggle). */
enum class ThemeMode { SYSTEM, LIGHT, DARK }

/** Lets components apply the design system's high-contrast-only outlines. */
val LocalHighContrast = androidx.compose.runtime.staticCompositionLocalOf { false }

/**
 * The app's resolved colour scheme. Extracted from [DossierMDTheme] so the **home-screen widgets**
 * can render in the same palette (`widget/WidgetTheme.kt`) instead of Glance's Material You
 * default — one definition of what DossierMD looks like, not two that drift.
 */
fun dossierColorScheme(
    darkTheme: Boolean,
    accent: Accent = Accent.TEAL,
    highContrast: Boolean = false,
): androidx.compose.material3.ColorScheme {
    val ac = accentColors(accent)
    var scheme = if (darkTheme) {
        DarkColors.copy(
            primary = ac.dPrimary,
            onPrimary = ac.dPrimaryFg,
            secondary = ac.dPrimary,
            onSecondary = ac.dPrimaryFg,
            secondaryContainer = ac.dAccent,
            onSecondaryContainer = ac.dAccentFg,
        )
    } else {
        LightColors.copy(
            primary = ac.primary,
            secondary = ac.primary,
            secondaryContainer = ac.accent,
            onSecondaryContainer = ac.accentFg,
        )
    }
    // High contrast (accessibility). These are the design system's own `.high-contrast` block,
    // copied value for value rather than approximated: foreground 0%/100%, muted-foreground
    // 20%/85%, and border AND input both 35%/70% — the DS gives those two the same lightness, so
    // outline and outlineVariant do too. The tone
    // tokens (sage/ochre/clay/plum/steel) keep their values, and high contrast is where tone-coded
    // rows fail first precisely because the surfaces around them move and the tones do not.
    if (highContrast) {
        // Navigation uses primary text on the accent surface; mirror web's HC nav pair.
        scheme = scheme.copy(primary = scheme.onSecondaryContainer)
        scheme = if (darkTheme) {
            scheme.copy(
                onSurface = Color.White,
                onBackground = Color.White,
                onSurfaceVariant = Color.hsl(0f, 0f, 0.85f),
                outline = Color.hsl(0f, 0f, 0.70f),
                outlineVariant = Color.hsl(0f, 0f, 0.70f),
            )
        } else {
            scheme.copy(
                onSurface = Color.Black,
                onBackground = Color.Black,
                onSurfaceVariant = Color.hsl(0f, 0f, 0.20f),
                outline = Color.hsl(0f, 0f, 0.35f),
                outlineVariant = Color.hsl(0f, 0f, 0.35f),
            )
        }
    }
    return scheme
}

@Composable
fun DossierMDTheme(
    mode: ThemeMode = ThemeMode.SYSTEM,
    accent: Accent = Accent.TEAL,
    highContrast: Boolean = false,
    content: @Composable () -> Unit,
) {
    val darkTheme = when (mode) {
        ThemeMode.LIGHT -> false
        ThemeMode.DARK -> true
        ThemeMode.SYSTEM -> isSystemInDarkTheme()
    }
    val scheme = dossierColorScheme(darkTheme, accent, highContrast)
    SystemBarAppearance(scheme.background)
    androidx.compose.runtime.CompositionLocalProvider(LocalHighContrast provides highContrast) {
        MaterialTheme(
            colorScheme = scheme,
            shapes = BrandShapes,
            typography = BrandTypography,
            content = content,
        )
    }
}
