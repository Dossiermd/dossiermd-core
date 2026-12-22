package com.dossiermd.ui.design

import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.text
import androidx.compose.ui.text.AnnotatedString

/**
 * For a label drawn in capitals with `.uppercase()`: a screen reader gets [text] as written, not the
 * shouted glyphs, which it may spell out letter by letter.
 */
internal fun Modifier.announcedAs(text: String): Modifier =
    clearAndSetSemantics { this.text = AnnotatedString(text) }
