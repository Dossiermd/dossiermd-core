package com.dossiermd.ui.theme

import android.view.View
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.core.view.WindowCompat
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class SystemBarAppearanceTest {
    @get:Rule val compose = createComposeRule()

    @Test @Config(qualifiers = "night")
    fun explicitThemeAndHighContrastControlBothBarsDespiteSystemDarkMode() {
        val mode = mutableStateOf(ThemeMode.LIGHT)
        val contrast = mutableStateOf(false)
        lateinit var view: View
        compose.setContent {
            DossierMDTheme(mode = mode.value, highContrast = contrast.value) {
                view = LocalView.current
            }
        }
        fun assertIcons(expected: Boolean) = compose.runOnIdle {
            val controller = WindowCompat.getInsetsController(requireNotNull(systemBarWindow(view)), view)
            assertEquals(expected, controller.isAppearanceLightStatusBars)
            assertEquals(expected, controller.isAppearanceLightNavigationBars)
        }
        assertIcons(true)
        compose.runOnIdle { mode.value = ThemeMode.DARK }
        assertIcons(false)
        compose.runOnIdle { contrast.value = true }
        assertIcons(false)
        compose.runOnIdle { mode.value = ThemeMode.LIGHT }
        assertIcons(true)
        compose.runOnIdle { mode.value = ThemeMode.SYSTEM }
        assertIcons(false)
    }

    @Test @Config(qualifiers = "notnight")
    fun systemLightThemeUsesDarkSystemIcons() {
        lateinit var view: View
        compose.setContent { DossierMDTheme { view = LocalView.current } }
        compose.runOnIdle {
            val controller = WindowCompat.getInsetsController(requireNotNull(systemBarWindow(view)), view)
            assertEquals(true, controller.isAppearanceLightStatusBars)
            assertEquals(true, controller.isAppearanceLightNavigationBars)
        }
    }
}
