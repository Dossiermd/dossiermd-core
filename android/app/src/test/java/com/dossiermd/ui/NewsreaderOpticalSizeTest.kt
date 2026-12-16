package com.dossiermd.ui

import androidx.compose.ui.text.font.FontListFontFamily
import androidx.compose.ui.text.font.ResourceFont
import androidx.compose.ui.unit.Density
import com.dossiermd.ui.theme.DossierTypography
import com.dossiermd.ui.theme.Newsreader
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class NewsreaderOpticalSizeTest {
    @Test fun everyBundledWeightKeepsTheSameOpticalAxisAcrossDisplayAndFontScales() {
        val fonts = (Newsreader as FontListFontFamily).fonts.map { it as ResourceFont }
        assertEquals(setOf(400, 500, 600, 700), fonts.map { it.weight.weight }.toSet())
        fonts.forEach { font ->
            val optical = font.variationSettings.settings.single { it.axisName == "opsz" }
            assertFalse("Optical design must not depend on accessibility scale", optical.needsDensity)
            assertEquals(18f, optical.toVariationValue(null), 0f)
            for (density in listOf(1f, 2f, 3f)) for (scale in listOf(1f, 1.3f, 1.6f, 2f)) {
                assertEquals("weight=${font.weight.weight}, density=$density, fontScale=$scale",
                    18f, optical.toVariationValue(Density(density, scale)), 0f)
                val weight = font.variationSettings.settings.single { it.axisName == "wght" }
                assertEquals(font.weight.weight.toFloat(), weight.toVariationValue(Density(density, scale)), 0f)
            }
        }
    }

    @Test fun fixingOutlineDesignDoesNotDisableScalableDisplayText() {
        val styles = listOf(DossierTypography.displayLarge, DossierTypography.displayMedium,
            DossierTypography.displaySmall, DossierTypography.headlineLarge,
            DossierTypography.headlineMedium, DossierTypography.headlineSmall)
        styles.forEach { style ->
            assertEquals(Newsreader, style.fontFamily)
            val configuredSize = style.fontSize
            assertTrue("Display size remains scalable sp", configuredSize.isSp)
            val normal = with(Density(2f, 1f)) { configuredSize.toPx() }
            val enlarged = with(Density(2f, 2f)) { configuredSize.toPx() }
            // Android's accessibility scaling is nonlinear for larger text sizes.
            assertTrue("Accessibility font scale must enlarge display text", enlarged > normal)
            assertEquals(configuredSize, style.fontSize)
        }
    }
}
