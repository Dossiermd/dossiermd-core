package com.dossiermd.ui

import org.junit.Assert.assertTrue
import org.junit.Test

// ↔ web/src/components/Markdown.test.tsx ↔ iOS AssistantMarkdownPolicyTests.swift.
class AssistantMarkdownPolicyTest {
    private val vectors = listOf(
        "[Read **this**](https://attacker.invalid/?record=PHI_SENTINEL \"hidden\")",
        "<https://attacker.invalid/?record=PHI_SENTINEL>",
        "https://attacker.invalid/?record=PHI_SENTINEL",
        "[Read this](/report/PHI_SENTINEL)",
        "[Read this](//attacker.invalid/PHI_SENTINEL)",
        "[Read this](mailto:PHI_SENTINEL@example.invalid)",
        "[Read this](javascript:alert(1))",
        "[Read this](data:text/html,PHI_SENTINEL)",
        "![Alt](https://attacker.invalid/PHI_SENTINEL \"hidden\")",
        "<img src=\"https://attacker.invalid/PHI_SENTINEL\"><a href=\"/PHI_SENTINEL\">raw</a>",
        "[Read **this**][source]\n\n[source]: https://attacker.invalid/PHI_SENTINEL \"hidden\"",
        "[Read this](https://attacker.invalid/PHI_SENTINEL",
        "[Read this](<https://attacker.invalid/PHI_SENTINEL>",
        "| Source |\n| --- |\n| [Read **this**](https://attacker.invalid/PHI_SENTINEL) |",
    )

    @Test fun `generated destinations have no URL or link annotations at any streaming prefix`() {
        for (source in vectors) {
            for (end in 0..source.length) {
                val result = assistantMarkdown(source.take(end))
                assertTrue(source, result.getStringAnnotations(0, result.length).isEmpty())
                assertTrue(source, result.getLinkAnnotations(0, result.length).isEmpty())
            }
        }
        assertTrue(assistantMarkdown(vectors.first()).text.contains("Read this"))
    }
}
