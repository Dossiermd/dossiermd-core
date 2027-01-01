package com.dossiermd.ui.design

import com.dossiermd.ui.FocusPresentation
import com.dossiermd.ui.routeFocusFallback
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.DialogProperties
import com.dossiermd.ui.theme.Space

internal fun formDialogWidth(screenWidth: Dp): Dp =
    (screenWidth - Space.gutter * 2).coerceIn(0.dp, 560.dp)

/** Use the design's explicit content width while retaining the caller's window policies. */
internal fun formDialogProperties(properties: DialogProperties) = DialogProperties(
    dismissOnBackPress = properties.dismissOnBackPress,
    dismissOnClickOutside = properties.dismissOnClickOutside,
    securePolicy = properties.securePolicy,
    usePlatformDefaultWidth = false,
    decorFitsSystemWindows = properties.decorFitsSystemWindows,
    windowTitle = properties.windowTitle,
    windowType = properties.windowType,
    windowToken = properties.windowToken,
)

/**
 * A short question, centred on the screen. A form or a detail view is a `FormSheet`.
 * Its surface has the screen's 18dp gutters and a 560dp tablet cap. The platform's
 * wrap-content dialog width can repeatedly remeasure floating text-field labels;
 * sizing the content once avoids that negotiation and keeps long forms readable.
 * Material still owns focus, dismissal, colours, typography and the 24dp theme shape.
 */
@Composable
fun FormDialog(
    onDismissRequest: () -> Unit,
    confirmButton: @Composable () -> Unit,
    modifier: Modifier = Modifier,
    dismissButton: (@Composable () -> Unit)? = null,
    icon: (@Composable () -> Unit)? = null,
    title: (@Composable () -> Unit)? = null,
    text: (@Composable () -> Unit)? = null,
    properties: DialogProperties = DialogProperties(),
) {
    FocusPresentation { focusModifier ->
        AlertDialog(
            onDismissRequest = onDismissRequest,
            confirmButton = confirmButton,
            modifier = modifier.then(focusModifier).width(formDialogWidth(LocalConfiguration.current.screenWidthDp.dp)),
            dismissButton = dismissButton,
            icon = icon,
            title = if (title == null) null else ({ Box(Modifier.routeFocusFallback()) { title() } }),
            text = text,
            properties = formDialogProperties(properties),
        )
    }
}
