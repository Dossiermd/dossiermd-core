package com.dossiermd.ui.design

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.RowScope
import androidx.compose.material3.ButtonColors
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import com.dossiermd.ui.theme.ControlShape

/*
 * The app's buttons. They are Material's own, except for their shape (the 12dp of every control, as on
 * web, not Material's pill) and when disabled: Material fades a disabled label
 * to 38% of the text colour, which on this paper cannot be read, and it offers no theme colour to
 * change that. A disabled button here is a flat muted fill with the muted text colour, so its label
 * stays readable in light, dark and high contrast. `ButtonRuleTest` keeps screens on these.
 */

@Composable
fun Button(
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    shape: Shape = ControlShape,
    colors: ButtonColors = ButtonDefaults.buttonColors().readableWhenDisabled(),
    contentPadding: PaddingValues = ButtonDefaults.ContentPadding,
    content: @Composable RowScope.() -> Unit,
) = androidx.compose.material3.Button(
    onClick, modifier, enabled, shape, colors,
    contentPadding = contentPadding, content = content,
)

@Composable
fun OutlinedButton(
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    shape: Shape = ControlShape,
    colors: ButtonColors = ButtonDefaults.outlinedButtonColors().readableWhenDisabled(),
    border: BorderStroke? = ButtonDefaults.outlinedButtonBorder(enabled),
    contentPadding: PaddingValues = ButtonDefaults.ContentPadding,
    content: @Composable RowScope.() -> Unit,
) = androidx.compose.material3.OutlinedButton(
    onClick, modifier, enabled, shape, colors,
    border = border, contentPadding = contentPadding, content = content,
)

@Composable
fun TextButton(
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    shape: Shape = ButtonDefaults.textShape,
    colors: ButtonColors = ButtonDefaults.textButtonColors().readableWhenDisabled(fill = Color.Transparent),
    contentPadding: PaddingValues = ButtonDefaults.TextButtonContentPadding,
    content: @Composable RowScope.() -> Unit,
) = androidx.compose.material3.TextButton(
    onClick, modifier, enabled, shape, colors,
    contentPadding = contentPadding, content = content,
)

/** For a button with its own [ButtonColors]; the defaults above already have it. */
@Composable
fun ButtonColors.readableWhenDisabled(fill: Color = MaterialTheme.colorScheme.surfaceVariant) =
    copy(disabledContainerColor = fill, disabledContentColor = MaterialTheme.colorScheme.onSurfaceVariant)
