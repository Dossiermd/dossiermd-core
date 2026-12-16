package com.dossiermd.ui

// Twin: ios/DossierMD/UI/ShareScopePresentation.swift. Reuse the report picker's section labels.
internal fun shareScopeLabels(raw: String): List<String> {
    val scope = raw.removePrefix("Report link · ").trim()
    if (scope == "all sections") return listOf("All sections")
    return scope.split(',').map(String::trim).filter(String::isNotEmpty).map { key ->
        REPORT_SECTIONS.firstOrNull { it.first == key }?.second ?: "Unrecognized section: $key"
    }
}

/** Long scopes keep the row compact; the metadata destination exposes every section. */
internal fun shareScopeSummary(raw: String): String {
    val labels = shareScopeLabels(raw)
    val unknown = labels.count { it.startsWith("Unrecognized section: ") }
    if (labels.size <= 3 && unknown == 0) return labels.joinToString(" · ")
    return plural(labels.size, "section") + if (unknown > 0) " · $unknown unrecognized" else ""
}

internal fun shareSubtitle(item: com.dossiermd.data.ShareOverviewItem): String? = item.subtitle?.let {
    if (item.kind == "report_link") shareScopeSummary(it) else it
}
