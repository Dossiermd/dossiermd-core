package com.dossiermd.ui

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Source scan: collapsing a read into an empty list may only ever get rarer.
 *
 * `load()` (`ui/Screens.kt:227`) returns `Result<T>?` and is already correct — `null` is pending,
 * `Result.failure` is failed, and the read has a real deadline. `getOrNull().orEmpty()` is the
 * one-line way to throw two of those three states away and state "you have none of this" instead,
 * and [COLLAPSE] matches it in every shape it is written in `ui/`.
 *
 * That idiom is the cause behind the Emergency card telling a paramedic a child on two inhalers
 * takes nothing, Year in review's six zeros beside a screen reporting 735 measurements,
 * Immunisations' "0 Recorded" above four recorded doses, and ~15 other confident false
 * clinical claims. CI has a schema drift test and an Android DTO drift
 * test and nothing at all for this, which is why it grew to [CEILING].
 *
 * The guard:
 *
 *   - [CEILING] may be LOWERED, never raised. Lower it in the same commit that removes the sites.
 *   - [HONEST_FILES] are files that have been cleared and must stay at zero. Add a file when you
 *     clear it; never remove one.
 *
 * If this test fails on a change you believe is correct, you are adding a site that states a fact
 * about a person from a read that may not have happened. Use `ui/design/ReadFact.kt` instead: a
 * `ReadFact<List<X>>` has no `.orEmpty()` and no `?: emptyList()`, so the collapse does not
 * compile, and `allKnown` keeps a claim derived from several reads unknown while any one of them
 * has not landed.
 *
 * This is a guard, not a red-green test: it ships AT the measured ceiling and so passes the day it
 * is written. Its red-green belongs to the tasks that lower it.
 */
class ReadHonestyRatchetTest {

    /**
     * "A read I could not complete, rendered as an empty collection" — in any shape.
     *
     * It is a REGEX and not a list of literals on purpose. The first draft of this test enumerated
     * two spellings and silently missed 29 live sites, because the parenthesised form is house
     * style in six screen files (`JournalScreen`, `SleepScreen`, `CycleScreen`, `PregnancyScreen`,
     * `GrowthScreen`, `AssessmentsScreen`) and a seventh shape threads a field access through the
     * middle. All six shapes in the tree today, and why each has to match:
     *
     *   x?.getOrNull().orEmpty()                      x?.getOrNull() ?: emptyList()
     *   (x?.getOrNull()).orEmpty()                    (x?.getOrNull()) ?: emptyList()
     *   x?.getOrNull()?.days.orEmpty()                (x?.getOrNull())?.questionnaires ?: emptyList()
     *
     * Enumerating spellings makes the guard evadable by find-and-replace — a rewrite between two
     * equivalent forms would read as progress and could re-dirty a [HONEST_FILES] file without
     * going red. That is the exact dishonesty this test exists to prevent, so the match is on the
     * SHAPE: `getOrNull()`, then any run of closing parens and `?.field` hops, then an
     * empty-collection fallback.
     */
    private val COLLAPSE =
        Regex("""getOrNull\(\)[)\s]*(?:\?\.\w+[)\s]*)*(?:\.orEmpty\(\)|\?:\s*empty(?:List|Set|Map)\(\))""")

    /**
     * Measured on the committed tree, 2026-09-22, BY THE FUNCTION BELOW: **203**.
     * LOWER ONLY — never raise it.
     *
     * Count the same way before you change it, because this class has been counted four different
     * ways and every number was "right":
     *   168  `grep -rn "getOrNull().orEmpty()" | wc -l` — LINES, and four lines carry two sites
     *   172  the same needle counted as SITES
     *   171  …minus one line of prose in `ScreeningScreen.kt` that quotes the idiom
     *   174  …plus the three `getOrNull() ?: emptyList()` sites
     *   203  …plus the 29 parenthesised / field-hopping sites this regex was widened to catch
     * They are one tree measured five ways. Do not "reconcile" them by editing source.
     *
     * Lowered to **201** on 2026-09-22: the Emergency (ICE) card's two sites in `PersonScreen.kt`
     * (the card that told a paramedic a child on two inhalers takes nothing) now go
     * through `ui/design/ReadFact.kt`.
     *
     * Lowered to **194** on 2026-09-23: all seven sites in `YearReviewScreen.kt` (six
     * tiles of zeros offered as a summary of the person's year while Data quality, two rows away
     * in the same menu, reported 735 measurements).
     *
     * Held at **194** on 2026-09-29: the Track split's new `TrendsScreen.kt`/`TrendsLibrary.kt`/
     * `RecordsScreen.kt`/`TodayData.kt` briefly pushed the tree to 201 (all four are new files —
     * new files are read-honest by construction, with zero sites). Clearing
     * their 7 sites returns the tree to exactly the standing ceiling, so CEILING itself does not
     * move yet — `TodayScreen.kt` (part of the same split) still had sites when this pass ended
     * and is deliberately left OUT of [HONEST_FILES] below; once it reaches zero, add it here and
     * LOWER this ceiling by its site count in the same commit.
     *
     * Lowered to **185** on 2026-09-29: `TodayScreen.kt`'s nine sites cleared and the file joins
     * [HONEST_FILES].
     *
     * Lowered to **184** on 2026-09-29: Measurements' Recent list reuses the
     * time-ordered readings the screen already derives, so its own second collapse of that read
     * is gone.
     *
     * Lowered to **155** on 2026-12-21: every remaining site was read. The ones that stated
     * something from a failed read (the person page, Me, Nutrition, Exercise, Cycle, Connections)
     * now go through `ui/design/ReadFact.kt`, and each one left says why it is safe ([SAFE]).
     */
    private val CEILING = 155

    /** The reason a site may stay: a comment naming what tells the failure, or why nothing needs to. */
    private val SAFE = "// Read-safe: "

    /** Files that no longer collapse a read in ANY shape. Add; never remove. */
    private val HONEST_FILES = setOf(
        "YearReviewScreen.kt",
        "TrendsScreen.kt",
        "TrendsLibrary.kt",
        "RecordsScreen.kt",
        "TodayData.kt",
        "TodayScreen.kt",
    )

    /** Walk up to the source root: gradle's working directory for this task is not guaranteed. */
    private fun uiSources(): List<File> {
        var dir: File? = File(".").absoluteFile
        while (dir != null) {
            val root = File(dir, "src/main/java/com/dossiermd/ui")
            if (root.isDirectory) {
                return root.walkTopDown().filter { it.isFile && it.extension == "kt" }.toList()
            }
            dir = dir.parentFile
        }
        error(
            "Could not locate src/main/java/com/dossiermd/ui by walking up from " +
                File(".").absolutePath + " - the read-honesty scan cannot run",
        )
    }

    /**
     * Sites in one file, ignoring comment lines so prose about the idiom is not counted as one.
     *
     * A block-comment opener is in the filter alongside `//` and a leading `*`, because a KDoc
     * reflowed so that its opening line also carries the idiom would otherwise redden this guard
     * over a comment. Two files quote the idiom in prose today, so this is not hypothetical.
     */
    private fun countIn(file: File): Int =
        file.readLines()
            .map { it.trimStart() }
            .filterNot { it.startsWith("//") || it.startsWith("*") || it.startsWith("/*") }
            .sumOf { line -> COLLAPSE.findAll(line).count() }

    /** Keyed by file NAME (no duplicates under `ui/` today); grouped so a future one still sums. */
    private fun perFile(): Map<String, Int> =
        uiSources().groupBy { it.name }.mapValues { (_, files) -> files.sumOf(::countIn) }

    @Test
    fun the_number_of_reads_rendered_as_facts_only_ever_goes_down() {
        val perFile = perFile()
        val total = perFile.values.sum()
        val worst = perFile.filterValues { it > 0 }.entries.sortedByDescending { it.value }
            .take(8).joinToString(" · ") { "${it.key} ${it.value}" }
        assertTrue(
            "A read collapsed into an empty list rose to $total (ceiling $CEILING). Worst: $worst\n" +
                "Use ui/design/ReadFact.kt where the empty branch asserts something about the person.",
            total <= CEILING,
        )
    }

    @Test
    fun a_file_that_was_made_honest_stays_honest() {
        val perFile = perFile()
        for (name in HONEST_FILES) {
            assertEquals(
                "$name was cleared of the read-collapsing idioms; it must stay clear",
                0,
                perFile[name] ?: 0,
            )
        }
    }

    /** Directly above the site, or above a run of neighbouring sites that share the reason. */
    @Test
    fun every_remaining_site_says_why_a_failed_read_is_safe_there() {
        val unexplained = uiSources().flatMap { file ->
            val lines = file.readLines().map { it.trimStart() }
            fun isSite(line: String) = !line.startsWith("//") && !line.startsWith("*") &&
                !line.startsWith("/*") && COLLAPSE.containsMatchIn(line)
            lines.indices.filter { isSite(lines[it]) }.filterNot { site ->
                var above = site - 1
                while (above >= 0 && isSite(lines[above])) above--
                above >= 0 && lines[above].startsWith(SAFE)
            }.map { "${file.name}:${it + 1}" }
        }
        assertEquals(
            "A read collapsed into an empty list needs \"$SAFE<why>\" on the line above it, or " +
                "ui/design/ReadFact.kt if a failure would state something about the person",
            emptyList<String>(),
            unexplained,
        )
    }
}
