package com.dossiermd

import androidx.compose.material3.Text
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.datastore.preferences.core.emptyPreferences
import com.dossiermd.widget.WIDGET_MODE_KEY
import com.dossiermd.widget.WidgetMode
import com.dossiermd.widget.observedWidgetMode
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Tests the observed Preferences/privacy-branch seam in a live composition; not a launcher host. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class WidgetCompositionLockTest {
    @get:Rule val compose = createComposeRule()

    @Test fun existingCompositionFlipsAtLockDeadlineAndUnlock() {
        val state = mutableStateOf(emptyPreferences())
        compose.setContent { Text(observedWidgetMode(state.value).name) }
        compose.onNodeWithText("LOCKED").assertIsDisplayed()
        for (mode in listOf(WidgetMode.FULL, WidgetMode.LOCKED, WidgetMode.FULL, WidgetMode.LOCKED, WidgetMode.FULL)) {
            compose.runOnIdle { state.value = state.value.toMutablePreferences().apply { this[WIDGET_MODE_KEY] = mode.name } }
            compose.onNodeWithText(mode.name).assertIsDisplayed()
        }
    }
}
