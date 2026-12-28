package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.setValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.compose.material3.OutlinedTextField
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.hideFromAccessibility
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.theme.Space

/** Twin: web DecimalInput.tsx ↔ iOS UI/DecimalField.swift. Domain validators own bounds.
 *  The format hint is always spoken, and drawn only under an entry that can't be read as a number. */
@Composable
fun DecimalField(
    value: String,
    label: String,
    onChange: (String, Double?) -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    fieldModifier: Modifier = Modifier,
    placeholder: String? = null,
    // The measurement hero reports validation in its existing shared error line.
    hero: Boolean = false,
    compact: Boolean = false,
    selectAllOnFocus: Boolean = false,
    error: String? = null,
    showHint: Boolean = true, // Visual only; grouped fields retain their accessible hint.
    imeAction: ImeAction = ImeAction.Default,
    keyboardActions: KeyboardActions = KeyboardActions.Default,
    // A button on the field's own line, so a message below never moves it.
    action: (@Composable () -> Unit)? = null,
) {
    val describedField = fieldModifier.semantics {
        contentDescription = label
        if (error != null) error(error)
        // The hero's shared validation line supplies its own semantics through fieldModifier.
        if (error != DECIMAL_HINT && (showHint || !hero)) stateDescription = DECIMAL_HINT
    }
    val drawHint = showHint && error != DECIMAL_HINT && value.isNotBlank() && parseNumber(value) == null
    if (compact) {
        var tf by remember { mutableStateOf(TextFieldValue(value)) }
        var focused by remember { mutableStateOf(false) }
        if (tf.text != value) tf = tf.copy(text = value)
        // The focus-gaining tap also places the cursor. Select after that event, once per focus.
        LaunchedEffect(focused, selectAllOnFocus) {
            if (focused && selectAllOnFocus && tf.text.isNotEmpty()) tf = tf.copy(selection = TextRange(0, tf.text.length))
        }
        Column(modifier) {
            OutlinedTextField(value = tf, onValueChange = { next ->
                tf = next
                onChange(next.text, parseNumber(next.text))
            }, label = { Text(label) }, enabled = enabled, singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal, imeAction = imeAction),
                keyboardActions = keyboardActions,
                modifier = Modifier.fillMaxWidth().then(describedField).onFocusChanged { state ->
                    focused = state.isFocused
                })
            DecimalMessages(error, drawHint)
        }
        return
    }
    if (hero) {
        Column(modifier, horizontalAlignment = Alignment.CenterHorizontally) {
            SectionLabel(label)
            BasicTextField(
                value = value,
                onValueChange = { raw -> onChange(raw, parseNumber(raw)) },
                enabled = enabled,
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal, imeAction = imeAction),
                keyboardActions = keyboardActions,
                textStyle = heroStyle(),
                modifier = Modifier.fillMaxWidth().then(describedField),
                decorationBox = { inner ->
                    Box(Modifier.fillMaxWidth(), contentAlignment = Alignment.Center) {
                        if (value.isBlank() && placeholder != null) {
                            Text(
                                placeholder,
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                        inner()
                    }
                },
            )
            DecimalMessages(error, drawHint)
        }
        return
    }
    Column(modifier, verticalArrangement = Arrangement.spacedBy(Space.eyebrowToTitle)) {
        Row(verticalAlignment = Alignment.Bottom, horizontalArrangement = Arrangement.spacedBy(Space.eyebrowToTitle)) {
            DossierTextField(
                modifier = Modifier.weight(1f).then(describedField),
                value = value,
                label = label,
                placeholder = placeholder,
                onChange = { raw -> onChange(raw, parseNumber(raw)) },
                enabled = enabled,
                isError = error != null,
                keyboardType = KeyboardType.Decimal,
                imeAction = imeAction,
                keyboardActions = keyboardActions,
            )
            action?.invoke()
        }
        DecimalMessages(error, drawHint)
    }
}

@Composable
private fun heroStyle() = MaterialTheme.typography.headlineLarge.copy(
    fontSize = if (LocalDensity.current.fontScale > 1.3f) 36.sp else 50.sp,
    fontWeight = FontWeight.SemiBold,
    fontFamily = com.dossiermd.ui.theme.HankenGrotesk,
    textAlign = TextAlign.Center,
    color = MaterialTheme.colorScheme.onSurface,
)

/** A width for a hero field that just holds [value], so a unit can stand beside the number. Measured
 *  here because the field's own intrinsic width can keep the size of an earlier value. */
@Composable
internal fun heroValueWidth(value: String): Dp {
    val number = rememberTextMeasurer().measure(value, heroStyle(), maxLines = 1).size.width
    return with(LocalDensity.current) { maxOf(96.sp.toDp(), number.toDp() + 8.dp) }
}

/** What is drawn under the field. The field's own semantics already speak both. */
@Composable
private fun DecimalMessages(error: String?, drawHint: Boolean) {
    if (error != null) Text(error, style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.error, modifier = Modifier.clearAndSetSemantics {})
    if (drawHint) Text(DECIMAL_HINT, style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.clearAndSetSemantics {})
}

/** Full-width guidance for a compact group; each DecimalField already announces it. */
@Composable
fun DecimalGroupHint() {
    Text(DECIMAL_HINT, style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = Modifier.fillMaxWidth().semantics { hideFromAccessibility() })
}
