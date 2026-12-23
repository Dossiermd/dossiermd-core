package com.dossiermd.ui.design

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.contentType
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.LocalHighContrast
import com.dossiermd.ui.theme.Space

/** True on the sign-in cover (`ui/SignInCover.kt`), where fields and buttons are larger and the main
 *  button is cream. It stands here because the operator app compiles this file without the cover. */
internal val LocalOnCover = staticCompositionLocalOf { false }

/**
 * The one text-input field style across the app: a label above a bordered, rounded
 * surface. Lifted from the login screen's [BasicTextField]-based field, which is the only one of
 * the three stylings the app had (a bare M3 `OutlinedTextField` in `WriteDialogs.kt`'s `field()`
 * and in `RecoveryPhraseScreen.kt`, a local `OutlinedTextField` variant in
 * `OnboardingScreens.kt`'s `numericField`, and this boxed look on the auth screens) that matched
 * the design system's own drawings — so this one is what the other three now render through, not
 * the reverse.
 *
 * The outline says which field is active: 1dp at rest, 2dp in the accent while focused, and the error
 * colour when [isError] (which only colours the outline; the caller states the error in words). A
 * disabled field dims its label, outline and value together.
 *
 * **Never pass [contentType] for a PIN or duress field.** A password manager offering to save or
 * autofill a PIN is not a convenience, and duress must never be reachable via a saved credential.
 */
@Composable
fun DossierTextField(
    value: String,
    label: String,
    onChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    /** The value is chosen elsewhere (a picker lies over the field), never typed. */
    readOnly: Boolean = false,
    isError: Boolean = false,
    password: Boolean = false,
    placeholder: String? = null,
    keyboardType: KeyboardType = KeyboardType.Text,
    contentType: ContentType? = null,
    imeAction: ImeAction = ImeAction.Default,
    keyboardActions: KeyboardActions = KeyboardActions.Default,
    /** A control inside the box, at its end, such as Show password. */
    trailing: (@Composable () -> Unit)? = null,
) {
    val scheme = MaterialTheme.colorScheme
    val interactions = remember { MutableInteractionSource() }
    val focused by interactions.collectIsFocusedAsState()
    // Material 3's disabled emphasis. High contrast dims less, so a locked value still reads at AA.
    val disabledAlpha = if (LocalHighContrast.current) 0.6f else 0.38f
    val disabledContent = scheme.onSurface.copy(alpha = disabledAlpha)
    val outline = when {
        !enabled -> scheme.outlineVariant.copy(alpha = disabledAlpha)
        isError -> scheme.error
        focused -> scheme.primary
        else -> scheme.outlineVariant
    }
    BasicTextField(
        value = value,
        onValueChange = onChange,
        enabled = enabled,
        readOnly = readOnly,
        // A chosen value wraps: nobody can scroll along it to read the rest.
        singleLine = !readOnly,
        textStyle = (if (LocalOnCover.current) MaterialTheme.typography.bodyLarge else MaterialTheme.typography.bodyMedium).copy(color = if (enabled) scheme.onSurface else disabledContent),
        keyboardOptions = KeyboardOptions(keyboardType = keyboardType, imeAction = imeAction),
        keyboardActions = keyboardActions,
        visualTransformation = if (password) PasswordVisualTransformation() else VisualTransformation.None,
        interactionSource = interactions,
        cursorBrush = SolidColor(scheme.primary),
        modifier = modifier.fillMaxWidth().then(
            if (contentType != null) Modifier.semantics { this.contentType = contentType } else Modifier,
        ),
        decorationBox = { inner ->
            Column(verticalArrangement = Arrangement.spacedBy(Space.eyebrowToTitle)) {
                Text(label, style = MaterialTheme.typography.labelMedium, color = if (enabled) Color.Unspecified else disabledContent)
                Surface(
                    shape = ControlShape,
                    color = scheme.surface,
                    border = BorderStroke(if (enabled && focused) 2.dp else 1.dp, outline),
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Box(
                            Modifier.weight(1f).heightIn(min = if (LocalOnCover.current) 56.dp else 48.dp).padding(horizontal = 12.dp, vertical = 10.dp),
                            contentAlignment = Alignment.CenterStart,
                        ) {
                            if (value.isEmpty() && placeholder != null) {
                                Text(placeholder, style = MaterialTheme.typography.bodyMedium, color = if (enabled) scheme.onSurfaceVariant else disabledContent)
                            }
                            inner()
                        }
                        trailing?.invoke()
                    }
                }
            }
        },
    )
}
