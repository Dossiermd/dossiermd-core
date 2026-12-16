package com.dossiermd.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import com.dossiermd.ui.design.FormDialog
import com.dossiermd.ui.design.formDialogProperties
import com.dossiermd.ui.design.formDialogWidth
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.ui.Modifier
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.assertWidthIsEqualTo
import androidx.compose.ui.window.SecureFlagPolicy
import org.junit.Assert.*
import androidx.compose.ui.unit.dp
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Regression for the repeated text-field measurement in platform wrap-width dialogs. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FormDialogTest {
    @get:Rule val compose = createComposeRule()

    @Test fun widthAndWindowPoliciesPreserveSecurityAndDismissal() {
        assertEquals(376.dp, formDialogWidth(412.dp))
        assertEquals(560.dp, formDialogWidth(900.dp))
        val original = DialogProperties(dismissOnBackPress = false, dismissOnClickOutside = false,
            securePolicy = SecureFlagPolicy.SecureOn, decorFitsSystemWindows = false, windowTitle = "Private record")
        val sized = formDialogProperties(original)
        assertFalse(sized.usePlatformDefaultWidth)
        assertFalse(sized.dismissOnBackPress)
        assertFalse(sized.dismissOnClickOutside)
        assertFalse(sized.decorFitsSystemWindows)
        assertEquals(SecureFlagPolicy.SecureOn, sized.securePolicy)
        assertEquals(original.windowTitle, sized.windowTitle)
        assertEquals(original.windowType, sized.windowType)
        assertEquals(original.windowToken, sized.windowToken)
    }

    @Test fun oneFieldDialog() {
        compose.renderScreen {
            FormDialog(onDismissRequest = {}, title = { Text("Diagnostic") },
                text = { OutlinedTextField(value = "", onValueChange = {}, label = { Text("Insurer") }) },
                confirmButton = { TextButton(onClick = {}) { Text("Close") } })
        }
        compose.shows("Insurer")
        compose.onNode(isDialog()).assertWidthIsEqualTo(376.dp)
    }

    @Test fun scrollableFormFitsTabletCap() {
        compose.renderScreen(widthDp = 900) {
            FormDialog(onDismissRequest = {}, title = { Text("Diagnostic") },
                text = { Column(Modifier.heightIn(max = 480.dp).verticalScroll(rememberScrollState())) {
                    repeat(12) { index -> OutlinedTextField(value = "", onValueChange = {}, label = { Text("Field $index") }) }
                } }, confirmButton = { TextButton(onClick = {}) { Text("Close") } })
        }
        compose.shows("Field 0")
        compose.onNode(isDialog()).assertWidthIsEqualTo(560.dp)
    }
}
