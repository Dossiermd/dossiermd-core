import Foundation

// Port of android ui/ImportRuns.kt. Function names and output strings are IDENTICAL by
// design - `ImportRunsTests.swift` and `ImportRunsTest.kt` assert the same literals, and the
// pair is registered in the ROOT `CLAUDE.md` twin list. 
//
// NOT a web twin: `web/src/pages/ImportDataPage.tsx` renders the same figures as JSX with real
// plurals. This pair is canonical for Android + iOS; the web card is canonical for the web
// page. Byte-identical across all three: the four figure labels (New / Already there /
// Unreadable / In file) and the failed-run row `Import failed · 0 of N saved`.
// `status="failed"` is written ONLY after the parse succeeded and the COMMIT write raised
// (`mark_import_run_failed`), so this must never read as a file problem — it says the SAVE
// didn't finish, not that the file couldn't be read.
//
// The ONE vocabulary for import figures on iOS, used by the preview sheet AND the
// import-history rows so the two can never disagree about what a number means.
//
// Exactly five count names exist across this feature; no client invents a sixth:
//   rows       readings the parser recognised and this run considered
//   staged (preview) or created (completed run) — would be / actually written
//   duplicates already present for this person
//   skipped    rows the parser could not read
//   truncated  recognised NEW readings dropped by the server's per-file cap
//
// "In file" is deliberately NOT a server field: it is rows + truncated + skipped. The server
// sends every addend precisely so no client has to guess one.

/// Thousands grouping, fixed to en-US so the twin tests on both platforms assert one string.
func importCount(_ n: Int) -> String {
    let f = NumberFormatter()
    f.numberStyle = .decimal
    f.locale = Locale(identifier: "en_US")
    return f.string(from: NSNumber(value: n)) ?? "\(n)"
}

/// Readings the FILE held, as the server accounts for them.
func importInFile(rows: Int, truncated: Int, skipped: Int) -> Int { rows + truncated + skipped }

/// The figure row under the preview headline: New / Already there / Unreadable / In file.
func importFigureRow(_ p: ImportPreviewOut) -> [(String, String)] {
    [
        ("New", importCount(p.staged)),
        ("Already there", importCount(p.duplicates)),
        ("Unreadable", importCount(p.skipped)),
        ("In file", importCount(importInFile(rows: p.rows, truncated: p.truncated, skipped: p.skipped))),
    ]
}

/// Whose record the staged file goes to: the run's own person. Twin: Android `importPersonLine`.
func importPersonLine(_ name: String?) -> String { "Importing into \(name ?? "the person you chose")" }

/// Twin: Android `IMPORT_CHANGE_PERSON_HINT`; web ImportPreviewCard's Person hint.
let IMPORT_CHANGE_PERSON_HINT = "Changing this reads the file again against that person's history."

/// Headline for a staged dry run, including the three degenerate states (nothing new,
/// nothing readable, partial parse).
func importPreviewHeadline(_ p: ImportPreviewOut) -> String {
    if p.staged > 0 { return "\(importCount(p.staged)) new reading(s) ready to import" }
    if p.rows == 0 { return "Nothing readable in this file" }
    if p.duplicates == p.rows { return "Nothing new — you already have every reading in this file" }
    return "Nothing new to import"
}

/// The dedup guarantee, stated BEFORE committing — and stated on the run where it did nothing,
/// so it is observed rather than only discovered on a frightening run.
func importDedupLine(_ duplicates: Int) -> String {
    duplicates == 0
        ? "No duplicates found in this file."
        : "\(importCount(duplicates)) reading(s) are already in your record and will be skipped."
}

/// Primary button label — always the real count, never "Import".
func importCommitLabel(_ p: ImportPreviewOut) -> String {
    "Import \(importCount(p.staged)) reading" + (p.staged == 1 ? "" : "s")
}

/// One history row's subtitle.
func importRunSummary(_ r: ImportRunOut) -> String {
    if r.status == "failed" {
        // status="failed" is written ONLY by mark_import_run_failed — the parse succeeded
        // (these Tier-0 counts are real) and the COMMIT write raised. Say so: this must never
        // read as a file problem when the file read fine and the SAVE is what failed.
        let total = importInFile(rows: r.rows, truncated: r.truncated, skipped: r.skipped)
        return "Import failed · 0 of \(importCount(total)) saved"
    }
    var parts = ["\(importCount(r.created)) new"]
    if r.duplicates > 0 { parts.append("\(importCount(r.duplicates)) already there") }
    if r.skipped > 0 { parts.append("\(importCount(r.skipped)) unreadable") }
    if r.rejected_count > 0 { parts.append("\(importCount(r.rejected_count)) refused") }
    if r.truncated > 0 { parts.append("\(importCount(r.truncated)) left for a second import") }
    return parts.joined(separator: " · ")
}

/// The one-line result shown after a commit — same vocabulary as the history row.
func importCommitMessage(_ r: ImportRunOut) -> String { "Imported — \(importRunSummary(r))" }

/// The "N row problem(s)" toggle label — always `skipped` (Tier-0, uncapped), NEVER
/// `errors.count`: the server caps the itemised per-row message list at 25
/// (measurement_import.py), so a file with 812 bad rows must not read "Show 25 row
/// problem(s)". Twin: web `ImportPreviewCard.tsx` labels with `skipped`; Android `ImportRuns.kt`.
func importErrorsLabel(_ p: ImportPreviewOut) -> String { "Show \(importCount(p.skipped)) row problem(s)" }

/// "Showing the first N." note for the itemised list, shown only when the server's 25-row cap
/// actually elided some — never when every skipped row got its own message.
func importErrorsTruncatedNote(_ p: ImportPreviewOut) -> String? {
    let shown = importPreviewIssues(p).filter { $0.row != nil }.count
    return shown > 0 && shown < p.skipped ? "Showing the first \(importCount(shown))." : nil
}

/// THE predicate for "may this person import a file here?" — the operator's
/// `integration_file_import` flag AND edit rights. Every file-import surface calls this one
/// function; the flag used to be checked on only one of three mounts.
/// Twin: android `ui/ImportSection.kt` `fileImportEnabled`.
func fileImportEnabled(_ session: Session) -> Bool {
    canEdit(session) && session.flag("integration_file_import")
}
