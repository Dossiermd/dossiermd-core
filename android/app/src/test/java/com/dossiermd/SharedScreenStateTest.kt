package com.dossiermd

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Test

/** Source scan: screen state that code outside `ui/` reaches is created before any screen, see [sharedScreenState]. */
class SharedScreenStateTest {
    @Test
    fun `state shared with code outside the screens is created at app start`() {
        val root = File("src/main/java/com/dossiermd")
        val sources = root.walk().filter { it.extension == "kt" }.associateWith { it.readText() }
        fun outsideScreens(file: File) =
            !file.startsWith(File(root, "ui")) && file.name !in setOf("MainActivity.kt", "DossierMDApp.kt")
        val body = Regex("""^(?:internal |private )?object (\w+)[^\n]*\{\n(.*?)^\}""", setOf(RegexOption.MULTILINE, RegexOption.DOT_MATCHES_ALL))
        val state = Regex("""^ {4}(?:\w+ )*va[lr] .*mutable\w*(?:State|StateList|StateMap)Of""", RegexOption.MULTILINE)
        val shared = sources.flatMap { (file, text) ->
            body.findAll(text).filter { state.containsMatchIn(it.groupValues[2]) }.map { it.groupValues[1] }
                .filter { name ->
                    val use = Regex("""\b$name\.""")
                    outsideScreens(file) || sources.any { (other, code) -> outsideScreens(other) && use.containsMatchIn(code) }
                }
        }
        assertEquals(shared.sorted(), sharedScreenState().map { it::class.java.simpleName }.sorted())
    }
}
