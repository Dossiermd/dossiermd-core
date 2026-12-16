package com.dossiermd

import com.dossiermd.data.ImportIssue
import com.dossiermd.data.ImportLimits
import com.dossiermd.data.ImportPreviewOut
import com.dossiermd.data.ImportRejection
import com.dossiermd.data.ImportRunOut
import com.dossiermd.ui.importCommitLabel
import com.dossiermd.ui.importCommitMessage
import com.dossiermd.ui.importDedupLine
import com.dossiermd.ui.importErrorsLabel
import com.dossiermd.ui.importErrorsTruncatedNote
import com.dossiermd.ui.importFigureRow
import com.dossiermd.ui.importInFile
import com.dossiermd.ui.importPreviewHeadline
import com.dossiermd.ui.importRunSummary
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The import-figure vocabulary. iOS twin: `ios/DossierMDTests/ImportRunsTests.swift` over
 * `ios/DossierMD/UI/ImportRuns.swift`. NOT a web twin: `web/src/pages/ImportDataPage.tsx`
 * renders the same figures as JSX with real plurals, so these string builders are canonical
 * for Android + iOS only and the web card is canonical for the web page. The literals that
 * ARE byte-identical on all three clients: the four figure labels (New / Already there /
 * Unreadable / In file) and the failed-run row `Import failed · 0 of N saved`.
 *
 * Exactly five count names exist across the feature — rows / staged (preview) or created
 * (completed run) / duplicates / skipped / truncated — and "In file" is not one of them: it
 * is rows + truncated + skipped, computed here from addends the SERVER sends, never guessed.
 */
class ImportRunsTest {

    private val limits = ImportLimits(max_import_rows = 10000, max_parse_rows = 20000, max_upload_mb = 25)

    private fun preview(
        rows: Int,
        staged: Int,
        duplicates: Int = 0,
        skipped: Int = 0,
        truncated: Int = 0,
        rejected: List<ImportRejection> = emptyList(),
        errors: List<String> = emptyList(),
        issues: List<ImportIssue>? = null,
    ) = ImportPreviewOut(
        run_id = "r1",
        member_id = "m1",
        format = "csv",
        detection = "unknown",
        filename = "readings.csv",
        rows = rows,
        staged = staged,
        duplicates = duplicates,
        skipped = skipped,
        truncated = truncated,
        rejected = rejected,
        errors = errors,
        issues = issues,
        limits = limits,
        expires_at = "2026-08-26T09:00:00Z",
    )

    private fun run(
        status: String,
        rows: Int,
        created: Int,
        duplicates: Int = 0,
        skipped: Int = 0,
        truncated: Int = 0,
        rejectedCount: Int = 0,
    ) = ImportRunOut(
        id = "run1",
        member_id = "m1",
        format = "apple_health",
        filename = "apple_health_export.zip",
        status = status,
        rows = rows,
        created = created,
        duplicates = duplicates,
        skipped = skipped,
        truncated = truncated,
        rejected_count = rejectedCount,
        created_at = "2026-08-23T10:00:00Z",
    )

    // --- "In file" is derived from three server fields, never from one -----------------------

    @Test
    fun `in-file counts the recognised rows plus what was capped plus what was unreadable`() {
        assertEquals(4209, importInFile(rows = 4120, truncated = 84, skipped = 5))
        assertEquals(0, importInFile(rows = 0, truncated = 0, skipped = 0))
    }

    // --- The four-figure row (New / Already there / Unreadable / In file) ---------------------

    @Test
    fun `the figure row labels four figures and groups thousands`() {
        // truncated > 0 forces staged === the cap (10000): the server stages exactly
        // max_import_rows and reports the remainder via `truncated`
        // (measurement_import.py plan_import: `staged = kept[:max_rows]`), never a
        // partial-of-the-cap count alongside a nonzero truncated.
        val p = preview(rows = 10088, staged = 10000, duplicates = 88, skipped = 5, truncated = 84)
        assertEquals(
            listOf(
                "New" to "10,000",
                "Already there" to "88",
                "Unreadable" to "5",
                "In file" to "10,177",
            ),
            importFigureRow(p),
        )
    }

    // --- The row-problems toggle: an honest, uncapped count, never the capped message list ----

    @Test
    fun `the row-problems label counts skipped, not the capped error message list`() {
        // The server caps the itemised `errors` list at 25 (measurement_import.py) but
        // `skipped` is the real, uncapped Tier-0 count. A file with 812 bad rows must read
        // "Show 812 row problem(s)", never "Show 25 row problem(s)".
        val p = preview(
            rows = 4208,
            staged = 4120,
            skipped = 812,
            errors = listOf("ValueError PHI_SENTINEL"),
            issues = List(25) { ImportIssue(it + 2, "Value", "not_number", "abc", "Row ${it + 2}: 'abc' isn't a number.") },
        )
        assertEquals("Show 812 row problem(s)", importErrorsLabel(p))
        assertEquals("Showing the first 25.", importErrorsTruncatedNote(p))
        assertEquals("812", importFigureRow(p).first { it.first == "Unreadable" }.second)
        assertEquals(5020, importInFile(p.rows, p.truncated, p.skipped))
        assertEquals(null, importErrorsTruncatedNote(p.copy(issues = null)))
    }

    @Test
    fun `the row-problems note is absent when every skipped row got its own message`() {
        val p = preview(
            rows = 20,
            staged = 15,
            skipped = 5,
            issues = List(5) { ImportIssue(it + 2, "Value", "not_number", "abc", "Row ${it + 2}: 'abc' isn't a number.") },
        )
        assertEquals("Show 5 row problem(s)", importErrorsLabel(p))
        assertEquals(null, importErrorsTruncatedNote(p))
    }

    // --- Headline, incl. the three degenerate states ------------------------------------------

    @Test
    fun `headline carries the real count when there is something new`() {
        assertEquals(
            "4,120 new reading(s) ready to import",
            importPreviewHeadline(preview(rows = 4208, staged = 4120, duplicates = 88)),
        )
    }

    @Test
    fun `headline names the all-duplicates state rather than reporting zero`() {
        assertEquals(
            "Nothing new — you already have every reading in this file",
            importPreviewHeadline(preview(rows = 30, staged = 0, duplicates = 30)),
        )
    }

    @Test
    fun `headline names the nothing-readable state`() {
        assertEquals(
            "Nothing readable in this file",
            importPreviewHeadline(preview(rows = 0, staged = 0, skipped = 812)),
        )
    }

    @Test
    fun `headline names the partial-parse state when only rejections remain`() {
        val p = preview(
            rows = 2,
            staged = 0,
            duplicates = 1,
            rejected = listOf(ImportRejection(reason = "implausible weight")),
        )
        assertEquals("Nothing new to import", importPreviewHeadline(p))
    }

    // --- The dedup guarantee is stated on the run where it did NOTHING -------------------------

    @Test
    fun `the dedup line renders even when nothing was duplicated`() {
        assertEquals("Nothing here duplicates what you already have.", importDedupLine(0))
        assertEquals(
            "1,204 reading(s) are already in your record and will be skipped.",
            importDedupLine(1204),
        )
    }

    // --- The commit button always carries the real count --------------------------------------

    @Test
    fun `the commit label carries the staged count and pluralises`() {
        assertEquals("Import 4,120 readings", importCommitLabel(preview(rows = 4120, staged = 4120)))
        assertEquals("Import 1 reading", importCommitLabel(preview(rows = 1, staged = 1)))
    }

    // --- History rows --------------------------------------------------------------------------

    @Test
    fun `a completed run reads new then already-there`() {
        assertEquals(
            "4,120 new · 88 already there",
            importRunSummary(run("completed", rows = 4208, created = 4120, duplicates = 88)),
        )
    }

    @Test
    fun `a run that added nothing still states what it found`() {
        assertEquals(
            "0 new · 30 already there",
            importRunSummary(run("completed", rows = 30, created = 0, duplicates = 30)),
        )
    }

    @Test
    fun `a capped run says what is left for a second import`() {
        assertEquals(
            "10,000 new · 5,000 left for a second import",
            importRunSummary(run("completed", rows = 10000, created = 10000, truncated = 5000)),
        )
    }

    @Test
    fun `a failed run says the save did not finish, never that the file could not be read`() {
        // status="failed" is written ONLY after the parse succeeded and the COMMIT write
        // raised (mark_import_run_failed) — rows/skipped are real, non-zero Tier-0 counts
        // staged by the preview. `rows = 0` would make "the file couldn't be read" look
        // plausible and is what hid this bug.
        assertEquals(
            "Import failed · 0 of 4,220 saved",
            importRunSummary(run("failed", rows = 4208, created = 0, skipped = 12)),
        )
    }

    @Test
    fun `the post-commit message reuses the history vocabulary`() {
        assertEquals(
            "Imported — 4,120 new · 88 already there",
            importCommitMessage(run("completed", rows = 4208, created = 4120, duplicates = 88)),
        )
    }
}
