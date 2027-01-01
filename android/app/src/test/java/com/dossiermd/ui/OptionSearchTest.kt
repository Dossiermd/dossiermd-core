package com.dossiermd.ui

import org.junit.Assert.assertEquals
import org.junit.Test

// TWIN: web/src/lib/optionSearch.test.ts ↔ iOS OptionSearchTests.swift — same vectors.
class OptionSearchTest {
    @Test fun foldVectors() {
        val vectors = listOf(
            "Côte d'Ivoire" to "cote d ivoire",
            "Åland Islands" to "aland islands",
            "Türkiye" to "turkiye",
            "America/Sao_Paulo" to "america sao paulo",
            "  Réunion " to "reunion",
            "Guinea-Bissau" to "guinea bissau",
            "ΟΔΟΣ" to "οδοσ",
            "οδος" to "οδοσ",
            "" to "",
        )
        for ((input, expected) in vectors) assertEquals(expected, foldForSearch(input))
        assertEquals("abc 你好 １２٣", foldForSearch("A\u0301B\u0903C\u20dd 你好 １２٣"))
    }

    @Test fun countryVectors() {
        val vectors = listOf(
            Triple("UK", listOf("GB", "UA"), true),
            Triple("us", listOf("US"), true),
            Triple("gb", listOf("GB"), true),
            Triple("germ", listOf("DE"), false),
            Triple("aland", listOf("AX", "NZ"), false),
            Triple("cote", listOf("CI"), false),
            Triple("holland", listOf("NL"), false),
            Triple("turkey", listOf("TR"), false),
            Triple("england", listOf("GB"), false),
            Triple("korea", listOf("KR", "KP"), false),
            Triple("congo", listOf("CG", "CD"), true),
            Triple("in", listOf("IN", "ID"), true),
            Triple("zz", listOf("CG"), false),
        )
        for ((query, expected, prefix) in vectors) {
            val codes = rankOptions(COUNTRIES, query, COUNTRY_ALIASES).map { it.first }
            assertEquals(rankOptions(COUNTRIES, query, COUNTRY_ALIASES), rankIndex(buildSearchIndex(COUNTRIES, COUNTRY_ALIASES), query))
            assertEquals(query, expected, if (prefix) codes.take(expected.size) else codes)
        }
        assertEquals(COUNTRIES, rankOptions(COUNTRIES, "", COUNTRY_ALIASES))
        assertEquals(249, COUNTRIES.size)
    }

    @Test fun lowestTierAndStableOrder() {
        val choices = listOf(
            "contains" to "Notalpha",
            "word" to "The Alpha",
            "prefix" to "Alphabet",
            "alias" to "Other",
            "exact" to "Alpha",
            "prefix2" to "Alphanumeric",
            "aliasPrefix" to "Elsewhere",
            "aliasContains" to "Somewhere",
        )
        assertEquals(
            listOf("alias", "exact", "prefix", "prefix2", "word", "aliasPrefix", "contains", "aliasContains"),
            rankOptions(choices, "alpha", mapOf(
                "alias" to listOf("Alpha"), "aliasPrefix" to listOf("Alphabet"), "aliasContains" to listOf("Notalpha"),
            )).map { it.first },
        )
    }

    @Test fun exactFoldedCodeOnlyAndPunctuationBrowse() {
        val choices = listOf("id-123" to "Other")
        assertEquals(emptyList<Pair<String, String>>(), rankOptions(choices, "123", emptyMap()))
        assertEquals(choices, rankOptions(choices, " ID-123 ", emptyMap()))
        assertEquals(choices, rankOptions(choices, "id 123", emptyMap()))
        assertEquals(choices, rankOptions(choices, "---", emptyMap()))
    }

    @Test fun exactCodeUsesTheSameFoldAsTheQuery() {
        val gb = listOf("GB" to "Britannia")
        assertEquals(gb, rankOptions(gb, "\uFEFFGB", emptyMap()))
        assertEquals(gb, rankOptions(gb, "\u0085gb", emptyMap()))
    }

    @Test fun cachedIndexBrowse() {
        val index = buildSearchIndex(COUNTRIES, COUNTRY_ALIASES)
        for (query in listOf("", "---")) assertEquals(COUNTRIES, rankIndex(index, query))
    }

    @Test fun greekSigmaMatch() {
        assertEquals(listOf("X"), rankOptions(listOf("X" to "ΟΔΟΣ"), "οδος", emptyMap()).map { it.first })
    }

    @Test fun pickerScrollReturnsToCommittedRowWhenCleared() {
        val choices = listOf(PickerSection(null, listOf("" to "— Not set —", "DE" to "Germany", "US" to "United States")))
        for (query in listOf("", "---")) {
            assertEquals(1, pickerScrollIndex(choices, query, "DE"))
            assertEquals(0, pickerScrollIndex(choices, query, "missing"))
        }
        for (query in listOf("United", "Freedonia")) assertEquals(0, pickerScrollIndex(choices, query, "DE"))
    }

    @Test fun aListWithHeadingsOpensAtItsTop() {
        val sections = listOf(PickerSection("Recent", listOf("b" to "B")), PickerSection("All", listOf("a" to "A", "c" to "C")))
        assertEquals(0, pickerScrollIndex(sections, "", "c"))
    }

    @Test fun pickerNoMatchesAnnouncement() {
        assertEquals("No matches for “Freedonia”", pickerAnnouncement("Freedonia", 0))
        assertEquals(null, pickerAnnouncement("Germany", 1))
        assertEquals(null, pickerAnnouncement("", 0))
        assertEquals(null, pickerAnnouncement("---", 0))
    }

    @Test fun decomposedScriptsPrefixMatch() {
        assertEquals(listOf("K"), rankOptions(listOf("K" to "한글"), "하", emptyMap()).map { it.first })
    }
}
