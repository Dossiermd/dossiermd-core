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
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.LocalTextStyle
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.autofill.ContentType
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.semantics.contentType
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.ControlShape
import com.dossiermd.ui.theme.LocalHighContrast
import com.dossiermd.ui.theme.Space

/** True on the sign-in cover (`ui/SignInCover.kt`), where fields and buttons are larger and the main
 *  button is cream. It stands here because the operator app compiles this file without the cover. */
internal val LocalOnCover = staticCompositionLocalOf { false }

/** Told when the person types, picks or switches something: a form sheet then asks before it closes.
 *  The shared fields, chips and switches report themselves; a screen's own control calls it. */
internal val LocalFormChanged = staticCompositionLocalOf<() -> Unit> { {} }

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
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        modifier = modifier.fillMaxWidth().then(
            if (contentType != null) Modifier.semantics { this.contentType = contentType } else Modifier,
        ),
        enabled = enabled,
        readOnly = readOnly,
        label = { Text(label) },
        placeholder = placeholder?.let { { Text(it) } },
        trailingIcon = trailing,
        isError = isError,
        visualTransformation = if (password) PasswordVisualTransformation() else VisualTransformation.None,
        keyboardOptions = KeyboardOptions(keyboardType = keyboardType, imeAction = imeAction),
        keyboardActions = keyboardActions,
        // A chosen value wraps: nobody can scroll along it to read the rest.
        singleLine = !readOnly,
    )
}

/**
 * [DossierTextField]'s look with Material's call shape, for a field that needs several lines, words
 * under the box ([supportingText]) or an icon in it. `FieldRuleTest` keeps screens off Material's own.
 */
@Composable
fun OutlinedTextField(
    value: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    readOnly: Boolean = false,
    label: (@Composable () -> Unit)? = null,
    placeholder: (@Composable () -> Unit)? = null,
    leadingIcon: (@Composable () -> Unit)? = null,
    trailingIcon: (@Composable () -> Unit)? = null,
    suffix: (@Composable () -> Unit)? = null,
    supportingText: (@Composable () -> Unit)? = null,
    isError: Boolean = false,
    visualTransformation: VisualTransformation = VisualTransformation.None,
    keyboardOptions: KeyboardOptions = KeyboardOptions.Default,
    keyboardActions: KeyboardActions = KeyboardActions.Default,
    singleLine: Boolean = false,
    minLines: Int = 1,
) {
    val interactions = remember { MutableInteractionSource() }
    val changed = LocalFormChanged.current
    BasicTextField(
        value = value,
        onValueChange = { changed(); onValueChange(it) },
        modifier = modifier.fillMaxWidth().fieldError(isError),
        enabled = enabled,
        readOnly = readOnly,
        textStyle = fieldTextStyle(enabled),
        keyboardOptions = keyboardOptions,
        keyboardActions = keyboardActions,
        singleLine = singleLine,
        minLines = minLines,
        visualTransformation = visualTransformation,
        interactionSource = interactions,
        cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
        decorationBox = { inner ->
            FieldBox(value.isEmpty(), interactions, enabled, isError, minLines > 1,
                label, placeholder, leadingIcon, trailingIcon, suffix, supportingText, inner)
        },
    )
}

/** The same field for a caller that moves the selection itself. */
@Composable
fun OutlinedTextField(
    value: TextFieldValue,
    onValueChange: (TextFieldValue) -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    label: (@Composable () -> Unit)? = null,
    supportingText: (@Composable () -> Unit)? = null,
    isError: Boolean = false,
    keyboardOptions: KeyboardOptions = KeyboardOptions.Default,
    keyboardActions: KeyboardActions = KeyboardActions.Default,
    singleLine: Boolean = false,
) {
    val interactions = remember { MutableInteractionSource() }
    val changed = LocalFormChanged.current
    BasicTextField(
        value = value,
        onValueChange = { if (it.text != value.text) changed(); onValueChange(it) },
        modifier = modifier.fillMaxWidth().fieldError(isError),
        enabled = enabled,
        textStyle = fieldTextStyle(enabled),
        keyboardOptions = keyboardOptions,
        keyboardActions = keyboardActions,
        singleLine = singleLine,
        interactionSource = interactions,
        cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
        decorationBox = { inner ->
            FieldBox(value.text.isEmpty(), interactions, enabled, isError, false,
                label, null, null, null, null, supportingText, inner)
        },
    )
}

/** TalkBack hears that the entry is invalid; the outline alone would only show it. */
private fun Modifier.fieldError(isError: Boolean) =
    if (isError) semantics { error("Invalid input") } else this

@Composable
private fun fieldTextStyle(enabled: Boolean): TextStyle {
    val typography = MaterialTheme.typography
    return (if (LocalOnCover.current) typography.bodyLarge else typography.bodyMedium)
        .copy(color = if (enabled) MaterialTheme.colorScheme.onSurface else disabledFieldContent())
}

// Material 3's disabled emphasis. High contrast dims less, so a locked value still reads at AA.
@Composable
private fun disabledFieldAlpha() = if (LocalHighContrast.current) 0.6f else 0.38f

@Composable
private fun disabledFieldContent() = MaterialTheme.colorScheme.onSurface.copy(alpha = disabledFieldAlpha())

@Composable
private fun FieldBox(
    empty: Boolean,
    interactions: MutableInteractionSource,
    enabled: Boolean,
    isError: Boolean,
    tall: Boolean,
    label: (@Composable () -> Unit)?,
    placeholder: (@Composable () -> Unit)?,
    leadingIcon: (@Composable () -> Unit)?,
    trailingIcon: (@Composable () -> Unit)?,
    suffix: (@Composable () -> Unit)?,
    supportingText: (@Composable () -> Unit)?,
    inner: @Composable () -> Unit,
) {
    val scheme = MaterialTheme.colorScheme
    val typography = MaterialTheme.typography
    val focused by interactions.collectIsFocusedAsState()
    val disabledContent = disabledFieldContent()
    val muted = if (enabled) scheme.onSurfaceVariant else disabledContent
    val outline = when {
        !enabled -> scheme.outlineVariant.copy(alpha = disabledFieldAlpha())
        isError -> scheme.error
        focused -> scheme.primary
        else -> scheme.outlineVariant
    }
    val slot: @Composable (TextStyle, Color, @Composable () -> Unit) -> Unit = { style, color, content ->
        CompositionLocalProvider(LocalTextStyle provides style, LocalContentColor provides color, content = content)
    }
    Column(verticalArrangement = Arrangement.spacedBy(Space.eyebrowToTitle)) {
        label?.let { slot(typography.labelMedium, if (enabled) LocalContentColor.current else disabledContent, it) }
        Surface(
            shape = ControlShape,
            color = scheme.surface,
            border = BorderStroke(if (enabled && focused) 2.dp else 1.dp, outline),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                leadingIcon?.let { Box(Modifier.padding(start = 12.dp)) { slot(typography.bodyMedium, muted, it) } }
                Box(
                    Modifier.weight(1f).heightIn(min = if (LocalOnCover.current) 56.dp else 48.dp).padding(horizontal = 12.dp, vertical = 10.dp),
                    contentAlignment = if (tall) Alignment.TopStart else Alignment.CenterStart,
                ) {
                    if (empty) placeholder?.let { slot(typography.bodyMedium, muted, it) }
                    inner()
                }
                suffix?.let { Box(Modifier.padding(end = 12.dp)) { slot(typography.bodyMedium, muted, it) } }
                trailingIcon?.let { slot(typography.bodyMedium, muted, it) }
            }
        }
        supportingText?.let { slot(typography.bodySmall, if (isError && enabled) scheme.error else muted, it) }
    }
}
