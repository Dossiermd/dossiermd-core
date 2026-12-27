package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.unit.Density
import com.dossiermd.data.UPDATE_REQUIRED_TITLE
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.github.takahirom.roborazzi.captureRoboImage
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], qualifiers = "w412dp-h915dp-xxhdpi", application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class VisualAuditWave2Test {
    @get:Rule val compose = createComposeRule()

    @Test
    fun isolatedChartPointsAreDetectedAcrossGaps() {
        val day = 24L * 60L * 60L * 1000L
        val hourGap = 3L * 60L * 60L * 1000L
        val dailySpaced = listOf(0L, day, 2 * day, 3 * day)
        // Every hourly-bucket point spaced 24h apart exceeds the 3h gap threshold -> all isolated.
        for (i in dailySpaced.indices) {
            assertTrue("index $i should be isolated", isIsolatedChartPoint(dailySpaced, i, hourGap))
        }
        // Contiguous points within threshold are connected and not isolated.
        val contiguous = listOf(0L, 60L * 60L * 1000L, 2L * 60L * 60L * 1000L)
        for (i in contiguous.indices) {
            assertFalse("index $i should be connected", isIsolatedChartPoint(contiguous, i, hourGap))
        }
        // Mixed: first point isolated, last two connected.
        val mixed = listOf(0L, day, day + 60L * 60L * 1000L)
        assertTrue(isIsolatedChartPoint(mixed, 0, hourGap))
        assertFalse(isIsolatedChartPoint(mixed, 1, hourGap))
        assertFalse(isIsolatedChartPoint(mixed, 2, hourGap))
    }

    @Test
    fun episodeMonthShortLabelFormatsEnglishMonths() {
        assertEquals("Apr", episodeMonthShortLabel("2026-04"))
        assertEquals("Sep", episodeMonthShortLabel("2026-09"))
        assertEquals("Dec", episodeMonthShortLabel("2026-12"))
        assertEquals("99", episodeMonthShortLabel("bad-99"))
    }

    @Test
    fun updateRequiredScreenLightGolden() {
        compose.setContent {
            DossierMDTheme(mode = ThemeMode.LIGHT) {
                Box(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)) {
                    UpdateRequiredScreen(check = { true }, canViewOffline = { true })
                }
            }
        }
        compose.onNodeWithText(UPDATE_REQUIRED_TITLE).assertIsDisplayed()
        compose.onRoot().captureRoboImage("src/test/snapshots/screen-update-required-light.png", SCREENSHOT_OPTIONS)
    }

    @Test
    fun updateRequiredScreenDarkLargeGolden() {
        compose.setContent {
            val base = LocalDensity.current
            CompositionLocalProvider(LocalDensity provides Density(base.density, fontScale = 1.8f)) {
                DossierMDTheme(mode = ThemeMode.DARK) {
                    Box(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background)) {
                        UpdateRequiredScreen(check = { true }, canViewOffline = { true })
                    }
                }
            }
        }
        compose.onNodeWithText(UPDATE_REQUIRED_TITLE).assertIsDisplayed()
        compose.onRoot().captureRoboImage("src/test/snapshots/screen-update-required-dark-large.png", SCREENSHOT_OPTIONS)
    }
}
