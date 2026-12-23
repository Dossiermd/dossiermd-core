package com.dossiermd

import org.junit.Assert.assertEquals
import org.junit.Test
import java.io.File

/**
 * What every Compose UI test must use, so that it does not fail at random.
 *
 * The rule is the v2 one (`androidx.compose.ui.test.junit4.v2.createComposeRule`). The deprecated v1 rule
 * runs the composition's coroutines on an UnconfinedTestDispatcher, so a read's continuation resumes on
 * OkHttp's callback thread and recomposes and lays out THERE, beside the test thread. CI failed that way
 * (`CalledFromWrongThreadException`, "performMeasureAndLayout called during measure layout"), and a state
 * write on that thread can go unseen until a wait runs out. v2 queues the continuation on the test thread.
 *
 * Taps and scrolls are the ones in `ui/SteadyActions.kt`, which wait for the node. Tests in
 * `com.dossiermd.ui` get them without an import; other packages import them by name.
 */
class ComposeRuleVersionTest {
    private val sources = File("src/test/java").walk().filter { it.extension == "kt" }.associate { it.path to it.readText() }
        .also { check(it.isNotEmpty()) { "run from the :app module directory" } }

    private fun filesWith(pattern: Regex) = sources.filterValues { pattern.containsMatchIn(it) }.keys.sorted()

    @Test fun noTestUsesTheV1ComposeRule() = assertEquals(
        "use androidx.compose.ui.test.junit4.v2.createComposeRule",
        emptyList<String>(),
        filesWith(Regex("^import androidx\\.compose\\.ui\\.test\\.junit4\\.(create\\w*ComposeRule|\\*)", RegexOption.MULTILINE)),
    )

    @Test fun everyTestTapsAndScrollsWithTheSteadyActions() {
        val actions = listOf("performClick", "performScrollTo")
        assertEquals(
            "use the actions in ui/SteadyActions.kt",
            emptyList<String>(),
            filesWith(Regex("^import androidx\\.compose\\.ui\\.test\\.(${actions.joinToString("|")})\\b", RegexOption.MULTILINE)) - "src/test/java/com/dossiermd/ui/SteadyActions.kt",
        )
        val elsewhere = sources.filterValues { !Regex("^package com\\.dossiermd\\.ui$", RegexOption.MULTILINE).containsMatchIn(it) }
        for (action in actions) assertEquals(
            "outside com.dossiermd.ui, import com.dossiermd.ui.$action by name",
            emptyList<String>(),
            elsewhere.filterValues { ".$action(" in it && "import com.dossiermd.ui.$action\n" !in it }.keys.sorted(),
        )
    }
}
