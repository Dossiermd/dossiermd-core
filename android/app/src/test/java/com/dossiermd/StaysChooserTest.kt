package com.dossiermd

import com.dossiermd.ui.STAYS_OPTIONS
import com.dossiermd.ui.RETENTION_OPTIONS
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Test

class StaysChooserTest {
    @Test fun moveOutOptionsUseTheWebValuesLabelsAndHints() {
        assertEquals(listOf("full_copy", "placeholder", "placeholder_hereditary"), RETENTION_OPTIONS.map { it.value })
        assertEquals(listOf("Full copy", "Basic profile only", "Basic profile + hereditary conditions"), RETENTION_OPTIONS.map { it.label })
        val web = sequenceOf(File("../web/src/components/RetentionChooser.tsx"), File("../../web/src/components/RetentionChooser.tsx")).first { it.exists() }.readText()
        RETENTION_OPTIONS.forEach { option ->
            org.junit.Assert.assertTrue(web.contains("hint: \"${option.hint}\""))
        }
    }
    @Test fun labelsAndOrderMatchTheWebTwinExactly() {
        val expected = listOf(
            "everything" to "Everything stays with the family",
            "placeholder" to "Only my name stays",
            "placeholder_hereditary" to "My name and hereditary conditions stay",
            "nothing" to "Nothing stays — remove me completely",
        )
        assertEquals(expected, STAYS_OPTIONS)
        val web = sequenceOf(File("../web/src/lib/erasure.ts"), File("../../web/src/lib/erasure.ts"))
            .first { it.exists() }.readText()
        val labels = Regex("value: \"([^\"]+)\", label: \"([^\"]+)\"").findAll(web)
            .map { it.groupValues[1] to it.groupValues[2] }.toList()
        assertEquals(expected, labels)
    }
}
