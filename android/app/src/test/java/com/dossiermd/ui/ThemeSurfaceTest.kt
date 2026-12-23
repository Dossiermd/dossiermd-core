package com.dossiermd.ui

import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.Space
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import com.dossiermd.ui.theme.Accent
import com.dossiermd.ui.theme.Brand
import com.dossiermd.ui.theme.dossierColorScheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ThemeSurfaceTest {
    @Test fun standaloneTargetsHaveTheAndroid48DpFloor() {
        assertEquals(48.dp, Space.hitTarget)
    }

    @Test fun materialContainersUseWarmTokensInEveryThemeAndAccent() {
        for (dark in listOf(false, true)) for (highContrast in listOf(false, true)) for (accent in Accent.entries) {
            val scheme = dossierColorScheme(dark, accent, highContrast)
            val paper = if (dark) Brand.dCard else Brand.card
            val muted = if (dark) Brand.dMuted else Brand.muted
            val background = if (dark) Brand.dBackground else Brand.background
            assertEquals(paper, scheme.surface)
            assertEquals(paper, scheme.surfaceContainerLow)
            assertEquals(paper, scheme.surfaceContainer)
            // AlertDialogDefaults and modal sheets resolve this role. It must not fall
            // through to Material's default lavender palette when no colour is passed.
            assertEquals(paper, scheme.surfaceContainerHigh)
            assertEquals(muted, scheme.surfaceContainerHighest)
            assertEquals(background, scheme.surfaceContainerLowest)
            assertEquals(if (dark) muted else paper, scheme.surfaceBright)
            assertEquals(if (dark) background else muted, scheme.surfaceDim)
            // Tonal elevation on the paper surface must remain the same paper colour.
            assertEquals(paper, scheme.surfaceTint)
        }
    }

    @Test fun highContrastChangesInkAndOutlinesWithoutReplacingSurfaces() {
        for (dark in listOf(false, true)) {
            val normal = dossierColorScheme(dark)
            val high = dossierColorScheme(dark, highContrast = true)
            assertEquals(normal.surfaceContainerHigh, high.surfaceContainerHigh)
            assertEquals(normal.surfaceContainerHighest, high.surfaceContainerHighest)
            assertEquals(if (dark) Color.White else Color.Black, high.onSurface)
            assertEquals(high.outline, high.outlineVariant)
        }
    }

    @Test fun highContrastTextAndNavigationRemainReadableInBothModesAndEveryAccent() {
        for (dark in listOf(false, true)) for (accent in Accent.entries) {
            val scheme = dossierColorScheme(dark, accent, highContrast = true)
            for (surface in listOf(scheme.background, scheme.surface, scheme.surfaceVariant)) {
                for (ink in listOf(scheme.onSurface, scheme.onSurfaceVariant)) {
                    assertContrast(ink, surface, 7f)
                }
                assertContrast(scheme.outline, surface, 3f)
                assertTrue(if (dark) surface.luminance() < 0.5f else surface.luminance() > 0.5f)
            }
            // The rail/bar use surface, primary and onSurfaceVariant; the selected rail
            // item uses primary on secondaryContainer (DossierNavigation.kt).
            assertContrast(scheme.primary, scheme.surface, 4.5f)
            assertContrast(scheme.primary, scheme.secondaryContainer, 4.5f)
            // CalendarMonth.kt DayCell uses this exact number/circle pair for today.
            assertContrast(scheme.onPrimary, scheme.primary, 4.5f)
            assertContrast(scheme.onSecondaryContainer, scheme.secondaryContainer, 4.5f)
        }
    }

    // The web's check-contrast.mjs gates the shared values. These are the pairs only the phone's
    // own colour roles make.
    @Test fun coloursReadInTheNormalThemesAndEveryAccent() {
        for (dark in listOf(false, true)) for (accent in Accent.entries) {
            val scheme = dossierColorScheme(dark, accent)
            for (surface in listOf(scheme.background, scheme.surface, scheme.surfaceVariant)) {
                for (ink in listOf(scheme.onSurface, scheme.onSurfaceVariant, scheme.primary, scheme.error)) {
                    assertContrast(ink, surface, 4.5f)
                }
            }
            assertContrast(scheme.primary, scheme.secondaryContainer, 4.5f)
            assertContrast(scheme.onPrimary, scheme.primary, 4.5f)
            assertContrast(scheme.onSecondary, scheme.secondary, 4.5f)
            assertContrast(scheme.onError, scheme.error, 4.5f)
        }
    }

    private fun assertContrast(foreground: Color, background: Color, minimum: Float) {
        val a = foreground.luminance() + 0.05f
        val b = background.luminance() + 0.05f
        val ratio = maxOf(a, b) / minOf(a, b)
        assertTrue("Contrast $ratio must be at least $minimum", ratio >= minimum)
    }
}
