package com.dossiermd.ui

import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.theme.ThemeMode
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ScreenContentColorTest {
    @get:Rule val compose = createComposeRule()
    private fun verify(mode: ThemeMode) {
        val observed = mutableMapOf<String, Color>()
        var expected = Color.Unspecified
        compose.renderScreen(theme = mode) {
            expected = MaterialTheme.colorScheme.onSurface
            DossierScreen(header = { observed["header"] = LocalContentColor.current },
                footer = { observed["footer"] = LocalContentColor.current }) {
                observed["body"] = LocalContentColor.current
            }
        }
        compose.runOnIdle {
            assertEquals(setOf("header", "body", "footer"), observed.keys)
            observed.values.forEach { assertEquals(expected, it) }
        }
    }
    @Test fun darkScreenSuppliesReadableDefaultInkToAllRegions() = verify(ThemeMode.DARK)
    @Test fun lightScreenSuppliesItsOwnThemeInk() = verify(ThemeMode.LIGHT)
    @Test fun lazyDarkScreenSuppliesReadableInkToAllRegions() {
        val observed = mutableMapOf<String, Color>()
        var expected = Color.Unspecified
        compose.renderScreen(theme = ThemeMode.DARK) {
            expected = MaterialTheme.colorScheme.onSurface
            LazyScreenColumn("Library", trailing = { observed["header"] = LocalContentColor.current },
                footer = { observed["footer"] = LocalContentColor.current }) {
                item { observed["body"] = LocalContentColor.current }
            }
        }
        compose.runOnIdle {
            assertEquals(setOf("header", "body", "footer"), observed.keys)
            observed.values.forEach { assertEquals(expected, it) }
        }
    }

}
