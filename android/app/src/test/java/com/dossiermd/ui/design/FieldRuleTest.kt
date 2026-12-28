package com.dossiermd.ui.design

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** Screens draw `ui/design/TextField.kt`, never Material's own fields, so every field looks the same. */
class FieldRuleTest {
    @Test fun noScreenDrawsMaterialsOwnFields() {
        val roots = listOf(File("src/main/java"), File("../operator/src/main/java"))
        val own = Regex("""androidx\.compose\.material3\.(OutlinedTextField|TextField)\b""")
        val offenders = roots.onEach { assertTrue("${it.absolutePath} is missing", it.isDirectory) }
            .flatMap { root -> root.walkTopDown().filter { it.extension == "kt" } }
            .filter { file ->
                val text = file.readText()
                // A star import brings Material's in unless ours is imported by name.
                own.containsMatchIn(text) || ("import androidx.compose.material3.*" in text &&
                    !text.contains("package com.dossiermd.ui.design\n") &&
                    listOf("OutlinedTextField", "TextField").any { name ->
                        Regex("""(?<![\w.])$name\s*\(""").containsMatchIn(text) &&
                            "import com.dossiermd.ui.design.$name\n" !in text
                    })
            }
        assertEquals(emptyList<String>(), offenders.map { it.path })
    }
}
