package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.background
import androidx.compose.material3.MaterialTheme
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.Dp
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.design.ScreenFooter
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.ScreenTitleVariant
import com.dossiermd.ui.theme.Space

/** Gives the existing preview the actual available route height, without changing its owner. */
@Composable
internal fun DocumentDetailScaffold(
    title: String, intro: String?, onBack: (() -> Unit)?,
    titleVariant: ScreenTitleVariant = ScreenTitleVariant.STANDARD,
    trailing: (@Composable () -> Unit)? = null,
    footer: (@Composable RowScope.() -> Unit)?,
    content: @Composable ColumnScope.(Dp) -> Unit,
) {
    DossierScreen(scrollable = false,
        header = {
            Column(Modifier.background(MaterialTheme.colorScheme.surface)) {
                if (onBack != null) BackChevron(onBack)
                // The chevron above is this screen's one Back — and a null onBack (the detail beside
                // the library) means none — so the header must not add the shell's.
                CompositionLocalProvider(LocalScreenBack provides null) {
                    ScreenHeader(title, intro = intro, trailing = trailing, titleVariant = titleVariant)
                }
            }
        },
        footer = if (footer == null) null else ({ ScreenFooter(content = footer) }),
    ) {
        BoxWithConstraints(Modifier.fillMaxSize()) {
            val viewport = maxHeight
            Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(Space.cardGap)) { content(viewport) }
        }
    }
}
