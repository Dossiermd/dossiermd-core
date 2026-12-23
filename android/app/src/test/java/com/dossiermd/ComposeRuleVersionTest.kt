package com.dossiermd

import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * New Compose UI tests use the v2 rule (`androidx.compose.ui.test.junit4.v2.createComposeRule`).
 *
 * The deprecated v1 rule runs the composition's coroutines on an UnconfinedTestDispatcher, so a
 * read's continuation resumes on OkHttp's callback thread and recomposes and lays out THERE, beside
 * the test thread. CI failed that way (`CalledFromWrongThreadException` and "performMeasureAndLayout
 * called during measure layout" from `RealCall$AsyncCall.run`, DecimalInsuranceFormsTest 2026-11), and
 * a state write on that thread can go unseen until a wait runs out. v2 queues the continuation on the
 * test thread instead. The classes still on v1 are a ratchet: lower [V1_FILES] as they migrate,
 * never raise it (the Robolectric order leaks are tracked as an issue).
 */
class ComposeRuleVersionTest {
    private val v1Import = Regex(
        "^import androidx\\.compose\\.ui\\.test\\.junit4\\.(createComposeRule|createAndroidComposeRule|createEmptyComposeRule)$",
        RegexOption.MULTILINE,
    )

    @Test fun noNewTestUsesTheV1ComposeRule() {
        val root = File("src/test/java")
        assertTrue("run from the :app module directory", root.isDirectory)
        val v1 = root.walk().filter { it.extension == "kt" && v1Import.containsMatchIn(it.readText()) }.map { it.name }.sorted().toList()
        assertTrue("${v1.size} test files use the v1 Compose rule (limit $V1_FILES); use junit4.v2.createComposeRule", v1.size <= V1_FILES)
    }

    private companion object {
        const val V1_FILES = 147
    }
}
