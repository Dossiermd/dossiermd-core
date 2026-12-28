package com.dossiermd.ui

import com.dossiermd.data.ImportPreviewOut
import com.dossiermd.data.ImportRunOut

/**
 * The ONE vocabulary for import figures on Android — used by the preview sheet AND the
 * import-history rows, so the two can never disagree about what a number means.
 *
 * Twin: `ios/DossierMD/UI/ImportRuns.swift`, registered in the ROOT `CLAUDE.md` twin list.
 * Pinned by `ImportRunsTest.kt` here and `ImportRunsTests.swift` on iOS, which assert the same
 * literals.
 *
 * NOT a web twin, and this is the ruling: `web/src/pages/ImportDataPage.tsx` renders the same
 * figures as JSX with real plurals (`plural()`), so it cannot share a string builder with
 * Compose. THIS PAIR IS CANONICAL FOR ANDROID + iOS; THE WEB CARD IS CANONICAL FOR THE WEB
 * PAGE. Exactly two things are byte-identical on all three clients and must stay so: the four
 * figure labels (New / Already there / Unreadable / In file) and the failed-run row
 * `Import failed · 0 of N saved` (curly apostrophe elsewhere - web's `runSummary` is where
 * that literal comes from). `status="failed"` is written ONLY after the parse succeeded and
 * the COMMIT write raised (`mark_import_run_failed`), so this must never read as a file
 * problem — it says the SAVE didn't finish, not that the file couldn't be read. Everywhere
 * else the mobile copy deliberately differs and that is not drift:
 * "reading(s)" where web writes real plurals, an all-duplicates headline web has no branch
 * for, and the `refused` / `left for a second import` clauses web's history row omits.
 *
 * Exactly five count names exist across this feature; no client invents a sixth:
 *   rows       readings the parser recognised and this run considered
 *   staged (preview) or created (completed run) — would be / actually written
 *   duplicates already present for this person
 *   skipped    rows the parser could not read
 *   truncated  recognised NEW readings dropped by the server's per-file cap
 *
 * "In file" is deliberately NOT a server field: it is rows + truncated + skipped. The server
 * sends every addend precisely so no client has to guess one.
 */

/** Thousands grouping, fixed to en-US so the twin tests on both platforms assert one string. */
internal fun importCount(n: Int): String = String.format(java.util.Locale.US, "%,d", n)

/** Readings the FILE held, as the server accounts for them. */
fun importInFile(rows: Int, truncated: Int, skipped: Int): Int = rows + truncated + skipped

/** The figure row under the preview headline: New / Already there / Unreadable / In file. */
fun importFigureRow(p: ImportPreviewOut): List<Pair<String, String>> = listOf(
    "New" to importCount(p.staged),
    "Already there" to importCount(p.duplicates),
    "Unreadable" to importCount(p.skipped),
    "In file" to importCount(importInFile(p.rows, p.truncated, p.skipped)),
)

/** Whose record the staged file goes to: the run's own person. Twin: iOS `importPersonLine`. */
fun importPersonLine(name: String?): String = "Importing into ${name ?: "the person you chose"}"

/** Twin: iOS `IMPORT_CHANGE_PERSON_HINT`; web ImportPreviewCard's Person hint. */
const val IMPORT_CHANGE_PERSON_HINT = "Changing this reads the file again against that person's history."

/** Headline for a staged dry run, including the three degenerate states (nothing new,
 *  nothing readable, partial parse). */
fun importPreviewHeadline(p: ImportPreviewOut): String = when {
    p.staged > 0 -> "${importCount(p.staged)} new reading(s) ready to import"
    p.rows == 0 -> "Nothing readable in this file"
    p.duplicates == p.rows -> "Nothing new — you already have every reading in this file"
    else -> "Nothing new to import"
}

/** The dedup guarantee, stated BEFORE committing — and stated on the run where it did nothing,
 *  so it is observed rather than only discovered on a frightening run. */
fun importDedupLine(duplicates: Int): String =
    if (duplicates == 0) {
        "No duplicates found in this file."
    } else {
        "${importCount(duplicates)} reading(s) are already in your record and will be skipped."
    }

/** Primary button label — always the real count, never "Import". */
fun importCommitLabel(p: ImportPreviewOut): String =
    "Import ${importCount(p.staged)} reading" + if (p.staged == 1) "" else "s"

/** One history row's subtitle. */
fun importRunSummary(r: ImportRunOut): String {
    if (r.status == "failed") {
        // status="failed" is written ONLY by mark_import_run_failed — the parse succeeded
        // (these Tier-0 counts are real) and the COMMIT write raised. Say so: this must never
        // read as a file problem when the file read fine and the SAVE is what failed.
        return "Import failed · 0 of ${importCount(importInFile(r.rows, r.truncated, r.skipped))} saved"
    }
    val parts = mutableListOf("${importCount(r.created)} new")
    if (r.duplicates > 0) parts += "${importCount(r.duplicates)} already there"
    if (r.skipped > 0) parts += "${importCount(r.skipped)} unreadable"
    if (r.rejected_count > 0) parts += "${importCount(r.rejected_count)} refused"
    if (r.truncated > 0) parts += "${importCount(r.truncated)} left for a second import"
    return parts.joinToString(" · ")
}

/** The one-line result shown after a commit — same vocabulary as the history row. */
fun importCommitMessage(r: ImportRunOut): String = "Imported — ${importRunSummary(r)}"

/** The "N row problem(s)" toggle label — always `skipped` (Tier-0, uncapped), NEVER
 *  `errors.size`: the server caps the itemised per-row message list at 25
 *  (measurement_import.py), so a file with 812 bad rows must not read "Show 25 row
 *  problem(s)". Twin: web `ImportPreviewCard.tsx` labels with `skipped`; iOS `ImportRuns.swift`. */
fun importErrorsLabel(p: ImportPreviewOut): String = "Show ${importCount(p.skipped)} row problem(s)"

/** "Showing the first N." note for the itemised list, shown only when the server's 25-row cap
 *  actually elided some — never when every skipped row got its own message. */
fun importErrorsTruncatedNote(p: ImportPreviewOut): String? {
    val shown = importPreviewIssues(p).count { it.row != null }
    return if (shown > 0 && shown < p.skipped) "Showing the first ${importCount(shown)}." else null
}
