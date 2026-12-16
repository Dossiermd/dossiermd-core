package com.dossiermd.widget

import android.content.Context
import android.content.res.Configuration
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.glance.color.ColorProviders
import androidx.glance.material3.ColorProviders as material3ColorProviders
import com.dossiermd.DossierMDApp
import com.dossiermd.ui.theme.Accent
import com.dossiermd.ui.theme.Brand
import com.dossiermd.ui.theme.ThemeMode
import com.dossiermd.ui.theme.dossierColorScheme

/**
 * The widgets' palette — DossierMD's own warm-paper/deep-teal, not Glance's Material You default.
 *
 * Two things make this more than a colour swap:
 *
 *  1. **It honours the app's OWN light/dark choice, not the system's.** Glance normally flips on
 *     the system uiMode, so a user who forces DossierMD light on a dark phone would get dark
 *     widgets for a light app. We resolve the mode ourselves and hand Glance the same scheme for
 *     both slots, which pins it.
 *  2. **High contrast reaches the widgets.** It is an accessibility setting, and a low-vision user
 *     does not stop being one at the home screen.
 *
 * Every value comes from [Brand] via [dossierColorScheme], so there is one definition of what the
 * product looks like rather than a widget copy that drifts.
 */

/**
 * The semantic accents the design leans on — sage in range, ochre elevated, clay symptom, steel
 * hydration, plum medication. These are not Material roles, so they can't ride the ColorScheme and
 * are resolved separately (exactly as `toneColor`/`toneTint` do inside the app).
 */
data class WidgetPalette(
    val dark: Boolean,
    val card: Color,
    val foreground: Color,
    val muted: Color,
    val mutedFg: Color,
    val border: Color,
    val primary: Color,
    val primaryFg: Color,
    val accent: Color,
    val accentFg: Color,
    val sage: Color,
    val sageTint: Color,
    val ochre: Color,
    val ochreTint: Color,
    val clay: Color,
    val clayTint: Color,
    val plum: Color,
    val plumTint: Color,
    val steel: Color,
    val steelTint: Color,
) {
    /** Canvas paints take packed ints, not Compose colours. */
    fun argb(c: Color): Int = c.toArgb()

    /** The track behind a ring or gauge — the muted surface, never a tinted one. */
    val track: Color get() = muted
}

private fun palette(dark: Boolean, highContrast: Boolean, accent: Accent): WidgetPalette {
    val s = dossierColorScheme(dark, accent, highContrast)
    return WidgetPalette(
        dark = dark,
        card = s.surface,
        foreground = s.onSurface,
        muted = s.surfaceVariant,
        mutedFg = s.onSurfaceVariant,
        border = s.outline,
        primary = s.primary,
        primaryFg = s.onPrimary,
        accent = s.secondaryContainer,
        accentFg = s.onSecondaryContainer,
        sage = if (dark) Brand.dSage else Brand.sage,
        sageTint = if (dark) Brand.dSageTint else Brand.sageTint,
        ochre = if (dark) Brand.dOchre else Brand.ochre,
        ochreTint = if (dark) Brand.dOchreTint else Brand.ochreTint,
        clay = if (dark) Brand.dClay else Brand.clay,
        clayTint = if (dark) Brand.dClayTint else Brand.clayTint,
        plum = if (dark) Brand.dPlum else Brand.plum,
        plumTint = if (dark) Brand.dPlumTint else Brand.plumTint,
        steel = if (dark) Brand.dSteel else Brand.steel,
        steelTint = if (dark) Brand.dSteelTint else Brand.steelTint,
    )
}

/**
 * Resolve a snapshot's tone KEY to this theme's colour. Unknown keys fall back to the muted ink
 * rather than throwing — a snapshot written by a newer build must never crash an older widget.
 */
fun WidgetPalette.tone(key: String): Color = when (key) {
    "sage" -> sage
    "ochre" -> ochre
    "clay" -> clay
    "plum" -> plum
    "steel" -> steel
    "primary", "teal" -> primary
    "foreground" -> foreground
    else -> mutedFg
}

/** The soft surface behind a tone — the tinted pill/tile fills in the design. */
fun WidgetPalette.toneTint(key: String): Color = when (key) {
    "sage" -> sageTint
    "ochre" -> ochreTint
    "clay" -> clayTint
    "plum" -> plumTint
    "steel" -> steelTint
    "primary", "teal" -> accent
    else -> muted
}

/** What a widget needs to theme itself: the palette plus the Glance colour providers. */
class WidgetTheming(val palette: WidgetPalette, val colors: ColorProviders)

/**
 * Resolve the widget theme from the user's stored appearance preferences.
 *
 * Safe headlessly: these are direct DataStore reads, not the `TokenStore` volatiles that only
 * `MainViewModel.restore()` primes (the same trap `mode()` documents for the lock flags). Any
 * failure falls back to following the system, which is the pre-existing behaviour.
 */
suspend fun resolveWidgetTheming(context: Context): WidgetTheming {
    val systemDark = (context.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
        Configuration.UI_MODE_NIGHT_YES
    val (mode, accent, contrast) = runCatching {
        val tokens = (context.applicationContext as DossierMDApp).repository.tokens
        Triple(
            runCatching { tokens.themeMode()?.let { ThemeMode.valueOf(it) } }.getOrNull(),
            runCatching { tokens.accent()?.let { Accent.valueOf(it) } }.getOrNull(),
            runCatching { tokens.highContrast() }.getOrDefault(false),
        )
    }.getOrDefault(Triple(null, null, false))

    val dark = when (mode ?: ThemeMode.SYSTEM) {
        ThemeMode.LIGHT -> false
        ThemeMode.DARK -> true
        ThemeMode.SYSTEM -> systemDark
    }
    val p = palette(dark, contrast, accent ?: Accent.TEAL)
    val scheme = dossierColorScheme(dark, accent ?: Accent.TEAL, contrast)
    // Both slots get the SAME scheme on purpose — that is what pins the app's own light/dark
    // choice against Glance's system-uiMode switch.
    return WidgetTheming(p, material3ColorProviders(light = scheme, dark = scheme))
}
