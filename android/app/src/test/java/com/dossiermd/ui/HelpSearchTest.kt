package com.dossiermd.ui

import com.dossiermd.ui.help.*
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

// HELP_SEARCH_VECTORS_V1_BEGIN
private val HELP_SEARCH_VECTORS_V1 = """{
  "version": 1,
  "category": {"slug": "care", "title": "Care plans"},
  "articles": [
    {"slug": "report", "title": "Doctor report", "summary": "", "keywords": ["share with doctor", "doctor report"]},
    {"slug": "document", "title": "Share a document with a doctor", "summary": "", "keywords": []},
    {"slug": "z", "title": "Alpha guide", "summary": "needle", "keywords": []},
    {"slug": "a", "title": "Alpha guide", "summary": "needle", "keywords": []},
    {"slug": "b", "title": "Beta guide", "summary": "needle", "keywords": []},
    {"slug": "phrase", "title": "Needle guide", "summary": "", "keywords": []}
  ],
  "cases": [
    {"query": "", "slugs": []},
    {"query": " \n\t ", "slugs": []},
    {"query": "share with doctor", "slugs": ["report", "document"]},
    {"query": "doctor report", "slugs": ["report"]},
    {"query": "doctor nonexistent", "slugs": []},
    {"query": " NEEDLE   guide ", "slugs": ["phrase", "a", "z", "b"]},
    {"query": "needle needle guide", "slugs": ["phrase", "a", "z", "b"]},
    {"query": "care needle", "slugs": ["phrase", "a", "z", "b"]}
  ]
}"""
// HELP_SEARCH_VECTORS_V1_END

class HelpSearchTest {
    private val fixture = JsonParser.parseString(HELP_SEARCH_VECTORS_V1).asJsonObject
    private val category = fixture.getAsJsonObject("category").let {
        HelpCategory(it["slug"].asString, it["title"].asString, "")
    }
    private val articles = fixture.getAsJsonArray("articles").map { value ->
        val a = value.asJsonObject
        HelpArticle(a["slug"].asString, category.slug, a["title"].asString,
            a["summary"].asString, a.getAsJsonArray("keywords").map { it.asString }, body = emptyList())
    }
    private fun rank(query: String, input: List<HelpArticle> = articles, limit: Int = 20) =
        rankHelpArticles(query, input, listOf(category), limit).map { it.slug }

    @Test fun literalVectorsAndReversedInput() {
        fixture.getAsJsonArray("cases").forEach { value ->
            val case = value.asJsonObject
            val query = case["query"].asString
            val expected = case.getAsJsonArray("slugs").map { it.asString }
            assertEquals(query, expected, rank(query))
            assertEquals(query, expected, rank(query, articles.reversed()))
        }
    }

    @Test fun limitsApplyAfterOrdering() {
        assertEquals(listOf("phrase", "a"), rank("needle guide", limit = 2))
        assertEquals(emptyList<String>(), rank("needle", limit = 0))
        assertEquals(emptyList<String>(), rank("needle", limit = -1))
    }

    @Test fun titlePhraseOutranksAliasesAndHigherWeightedCandidates() {
        val input = listOf(
            articles[0].copy(slug = "weighted", title = "Doctor guide report", summary = "doctor report", keywords = listOf("doctor report")),
            articles[0].copy(slug = "alias", title = "Guide", keywords = listOf("doctor report")),
            articles[0].copy(slug = "literal", title = "Doctor report", keywords = emptyList()),
        )
        assertEquals(listOf("literal", "weighted", "alias"), rank("doctor report", input))
    }

    @Test fun everyFieldCanSatisfyATermButEveryTermIsRequired() {
        val input = listOf(articles[0].copy(title = "Title", summary = "Summary", keywords = listOf("Keyword")))
        listOf("title", "summary", "keyword", "care", "title summary keyword care").forEach { query ->
            assertEquals(listOf("report"), rank(query, input))
            assertEquals(emptyList<String>(), rank("$query missing", input))
        }
    }

    @Test fun ordinalTitlesDoNotFoldAccents() {
        val input = listOf(articles[2].copy(slug = "o", title = "øclair"), articles[2].copy(slug = "e", title = "éclair"))
        assertEquals(listOf("e", "o"), rank("needle", input))
        assertEquals(emptyList<String>(), rank("eclair", input))
    }

    @Test fun realDoctorIntentAndRecoveryCopy() {
        assertEquals("physician-report", searchHelp("share with doctor").first().slug)
        assertEquals("physician-report", searchHelp("doctor report").first().slug)
        assertTrue(searchHelp("doctor nonexistentword").isEmpty())
        assertEquals(null, helpArticle("no-such-article"))
        assertEquals("No articles match all those words. Try fewer words or browse a topic.", HELP_NO_MATCHES)
        assertEquals("Article not found", HELP_NOT_FOUND)
        assertEquals("This help article is unavailable.", HELP_UNAVAILABLE)
        assertEquals("Search help", HELP_SEARCH)
        assertEquals("Browse help", HELP_BROWSE)
    }
}
