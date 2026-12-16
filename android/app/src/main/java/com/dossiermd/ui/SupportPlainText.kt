package com.dossiermd.ui

/** Legacy rich-text ticket content is displayed as inert text, never as links or HTML views. */
internal fun supportPlainText(value: String): String {
    // Keep literal code/comparisons in ordinary plain-text bug reports untouched.
    if (!Regex("(?is)</?(?:p|br|div|span|strong|b|em|i|u|a|ul|ol|li|blockquote|pre|code|h[1-6])(?:\\s[^>]*)?\\s*/?>").containsMatchIn(value)) return value
    return androidx.core.text.HtmlCompat.fromHtml(value, androidx.core.text.HtmlCompat.FROM_HTML_MODE_LEGACY)
        .toString().trim()
}
