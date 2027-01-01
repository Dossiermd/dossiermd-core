package com.dossiermd.ui

import java.text.Normalizer
import java.util.Locale

// TWIN: web/src/lib/optionSearch.ts ↔ iOS UI/OptionSearch.swift — keep the rules identical.
private val SEARCH_MARKS = Regex("\\p{M}+")
private val SEARCH_SEPARATORS = Regex("[^\\p{L}\\p{N}]+")

fun foldForSearch(s: String): String = Normalizer.normalize(s, Normalizer.Form.NFD)
    .replace(SEARCH_MARKS, "").lowercase(Locale.ROOT)
    .replace('ς', 'σ')
    .replace(SEARCH_SEPARATORS, " ").trim()

data class SearchIndexEntry(
    val option: Pair<String, String>,
    val label: String,
    val aliases: List<String>,
    val value: String,
)

fun buildSearchIndex(
    options: List<Pair<String, String>>,
    keywords: Map<String, List<String>>,
): List<SearchIndexEntry> = options.map { option ->
    SearchIndexEntry(option, foldForSearch(option.second),
        (keywords[option.first] ?: emptyList()).map(::foldForSearch), foldForSearch(option.first))
}

fun rankIndex(index: List<SearchIndexEntry>, query: String): List<Pair<String, String>> {
    val q = foldForSearch(query)
    if (q.isEmpty()) return index.map { it.option }
    val tiers = List(4) { mutableListOf<Pair<String, String>>() }
    for ((option, label, aliases, value) in index) {
        val tier = when {
            label == q || q in aliases || value == q -> 0
            label.startsWith(q) -> 1
            label.split(" ").any { it.startsWith(q) } || aliases.any { it.startsWith(q) } -> 2
            label.contains(q) || aliases.any { it.contains(q) } -> 3
            else -> -1
        }
        if (tier >= 0) tiers[tier].add(option)
    }
    return tiers.flatten()
}

fun rankOptions(
    options: List<Pair<String, String>>,
    query: String,
    keywords: Map<String, List<String>>,
): List<Pair<String, String>> = rankIndex(buildSearchIndex(options, keywords), query)

// TWIN: iOS OptionSearch.swift — native picker scroll and announcement policy.
/** One part of a picker's list; [title] is null for a plain list. An option may be in two sections. */
internal data class PickerSection(val title: String?, val options: List<Pair<String, String>>)

/** The row an unsearched list opens on: the chosen one, or the top of a list with headings, whose
 *  first section is the one to see. A search starts at its best result. */
internal fun pickerScrollIndex(sections: List<PickerSection>, query: String, value: String): Int {
    val plain = sections.singleOrNull()?.takeIf { it.title == null }
    if (plain == null || foldForSearch(query).isNotEmpty()) return 0
    return plain.options.indexOfFirst { it.first == value }.coerceAtLeast(0)
}

fun pickerAnnouncement(query: String, resultCount: Int): String? =
    if (foldForSearch(query).isNotEmpty() && resultCount == 0) "No matches for “$query”" else null
