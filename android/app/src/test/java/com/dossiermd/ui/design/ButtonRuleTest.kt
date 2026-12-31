package com.dossiermd.ui.design

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import com.dossiermd.ui.theme.Accent
import com.dossiermd.ui.theme.dossierColorScheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** Screens draw `ui/design/Buttons.kt`, never Material's own buttons: Material's disabled label is
 *  the text colour at 38% and cannot be read on this paper. The same goes for `ui/design/Switch.kt`. */
class ButtonRuleTest {
    @Test fun noScreenDrawsMaterialsOwnButtons() {
        val roots = listOf(File("src/main/java"), File("../operator/src/main/java"))
        val own = Regex("""androidx\.compose\.material3\.(Button|OutlinedButton|TextButton|FilledTonalButton|ElevatedButton|Switch)\b""")
        val offenders = roots.onEach { assertTrue("${it.absolutePath} is missing", it.isDirectory) }
            .flatMap { root -> root.walkTopDown().filter { it.extension == "kt" && it.name !in listOf("Buttons.kt", "Switch.kt") } }
            .filter { file ->
                val text = file.readText()
                // A star import brings Material's in unless ours is imported by name.
                own.containsMatchIn(text) || ("import androidx.compose.material3.*" in text &&
                    !text.contains("package com.dossiermd.ui.design\n") &&
                    listOf("Button", "OutlinedButton", "TextButton", "Switch").any { name ->
                        Regex("""(?<![\w.])$name\s*[({]""").containsMatchIn(text) &&
                            "import com.dossiermd.ui.design.$name\n" !in text
                    })
            }
        assertEquals(emptyList<String>(), offenders.map { it.path })
    }

    /** An off switch's knob and outline are `onSurfaceVariant`; WCAG asks 3:1 of a control's parts. */
    @Test fun anOffSwitchCanBeSeen() {
        for (accent in Accent.entries) for (dark in listOf(false, true)) for (high in listOf(false, true)) {
            val scheme = dossierColorScheme(dark, accent, high)
            for (behind in listOf(scheme.surfaceContainerHighest, scheme.surface, scheme.background)) {
                val ratio = contrast(scheme.onSurfaceVariant, behind)
                assertTrue("dark=$dark high=$high accent=$accent: $ratio", ratio >= 3)
            }
        }
    }

    @Test fun aDisabledLabelCanBeRead() {
        for (accent in Accent.entries) for (dark in listOf(false, true)) for (high in listOf(false, true)) {
            val scheme = dossierColorScheme(dark, accent, high)
            // Filled and outlined buttons stand on the muted fill; a text button stands on a card or the page.
            for (behind in listOf(scheme.surfaceVariant, scheme.surface, scheme.background)) {
                val ratio = contrast(scheme.onSurfaceVariant, behind)
                assertTrue("dark=$dark high=$high accent=$accent: $ratio", ratio >= 4.5)
            }
        }
    }

    private fun contrast(a: Color, b: Color): Double {
        val (hi, lo) = listOf(a.luminance(), b.luminance()).sortedDescending()
        return (hi + 0.05) / (lo + 0.05)
    }
}
