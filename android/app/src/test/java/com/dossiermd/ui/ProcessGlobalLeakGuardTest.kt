package com.dossiermd.ui

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Source scan: a test class that SETS a process-global must also clear it.
 *
 * Gradle runs the whole `:app` unit-test suite in one JVM fork, so `ActivePerson`, `PendingNav`,
 * `PendingAdd` and friends survive from one test class into the next in file order. A class that
 * sets one and never clears it therefore changes what a LATER, unrelated class renders — and the
 * symptom is the worst kind: the victim passes in isolation and fails only in the full suite.
 *
 * This is not hypothetical. `MeasurementsAdaptiveTest` and `CaptureRedesignTest` both set
 * `ActivePerson.memberId = "mem-1"` in `@Before` and cleared it in neither `@After`, which flipped
 * `ActualShellRedesignTest`'s `people-adaptive-840-person-pane` golden in a full-suite run while
 * that class verified clean on its own. Chasing that back cost more than this guard will.
 *
 * The rule is deliberately per-FILE and purely textual: if a file assigns a non-default value to
 * one of these globals anywhere, it must also restore the default (or a saved previous value),
 * directly or through the owner's clear method. That is cheap and needs
 * no base class or JUnit rule that 200+ existing classes would have to adopt.
 *
 * [DateFormatPrefs] is in the list for a second, subtler reason. Its three fields drive EVERY
 * rendered date and time, so a class that leaves one set decides how a later class's goldens
 * render their clocks — and a one-hour difference is 0.025–0.111% of a 412×900 frame, under
 * Roborazzi's 1% threshold. That produces the same moving-victim symptom as `ActivePerson`, only
 * silently: the suite stays green while the committed image shows the wrong time. (The JVM's own
 * default zone is pinned to UTC in `build.gradle.kts` for the same reason; this guard is about
 * the account-level override on top of it.)
 */
class ProcessGlobalLeakGuardTest {

    /**
     * Globals that live for the life of the JVM fork and are written by tests, each with the
     * value that means "back to how the fork started".
     */
    private val globals = mapOf(
        "ActivePerson.memberId" to "null",
        "ActivePerson.scope" to "null",
        "PendingNav.route" to "null",
        "PendingAdd.target" to "null",
        "DateFormatPrefs.timeZone" to "null",
        "DateFormatPrefs.dateStyle" to "\"auto\"",
        "DateFormatPrefs.timeStyle" to "\"auto\"",
    )

    private fun testSources(): List<File> {
        var dir: File? = File(".").absoluteFile
        while (dir != null) {
            val root = File(dir, "src/test/java/com/dossiermd")
            if (root.isDirectory) {
                return root.walkTopDown().filter { it.isFile && it.extension == "kt" }.toList()
            }
            dir = dir.parentFile
        }
        error(
            "Could not locate src/test/java/com/dossiermd by walking up from " +
                File(".").absolutePath + " - the process-global leak scan cannot run",
        )
    }

    private fun unrestoredGlobals(source: String): List<String> {
        // Skip comment lines so prose about a global is never mistaken for an assignment or clear.
        val text = source.lineSequence()
            .filterNot { it.trimStart().startsWith("//") || it.trimStart().startsWith("*") }
            .joinToString("\n")
        val offenders = mutableListOf<String>()
        for ((global, default) in globals) {
            // `=(?!=)` so a comparison (`PendingAdd.target == "x"`, including one inside a
            // string literal) is not read as an assignment, and the value stops at the first
            // delimiter so `...;ActivePerson.memberId=null}` yields `null`, not `null}`.
            val assigns = Regex(Regex.escape(global) + """\s*=(?!=)\s*([^\s;,)}]+)""")
                .findAll(text).map { it.groupValues[1] }.toMutableList()
            if (global == "ActivePerson.scope" && text.contains(Regex("""ActivePerson\.bindScope\s*\("""))) {
                assigns += "bound"
            }
            if (assigns.isEmpty()) continue
            // Restore either the default, a saved previous value, or the owner's canonical clear.
            val savedPrevious = text.contains(Regex("""=\s*""" + Regex.escape(global) + """\b"""))
            val clearsPerson = global.startsWith("ActivePerson.") && text.contains(Regex("""ActivePerson\.clear\s*\("""))
            val clearsFormats = global.startsWith("DateFormatPrefs.") && text.contains(Regex("""DateFormatPrefs\.clear\s*\("""))
            val restores = assigns.any { it == default } || savedPrevious || clearsPerson || clearsFormats
            if (assigns.any { it != default } && !restores) offenders += global
        }
        return offenders
    }

    @Test fun canonicalFormatClearRestoresOnlyFormatterGlobals() {
        val writes = """
            ActivePerson.memberId = "child"
            DateFormatPrefs.timeZone = "Asia/Kathmandu"
            DateFormatPrefs.dateStyle = "dmy"
            DateFormatPrefs.timeStyle = "h24"
        """.trimIndent()
        val expected = listOf("ActivePerson.memberId", "DateFormatPrefs.timeZone", "DateFormatPrefs.dateStyle", "DateFormatPrefs.timeStyle")
        assertEquals(expected, unrestoredGlobals(writes))
        assertEquals(expected, unrestoredGlobals("$writes\n// DateFormatPrefs.clear()"))
        assertEquals(listOf("ActivePerson.memberId"), unrestoredGlobals("$writes\nDateFormatPrefs.clear()"))
    }

    @Test
    fun a_test_class_that_sets_a_process_global_also_clears_it() {
        val offenders = mutableListOf<String>()
        for (file in testSources()) {
            if (file.name == "ProcessGlobalLeakGuardTest.kt") continue
            for (global in unrestoredGlobals(file.readText())) {
                offenders += "${file.name} sets $global but never restores it to ${globals.getValue(global)}"
            }
        }
        assertTrue(
            "These test classes leak a process-global into every class that runs after them in " +
                "the same JVM fork. Restore it in @After (or in a finally):\n  " +
                offenders.joinToString("\n  "),
            offenders.isEmpty(),
        )
    }
}
