package com.dossiermd.operator

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.MutedText
import com.dossiermd.ui.SectionCard
import com.dossiermd.ui.design.DossierTextField
import com.dossiermd.ui.theme.Tone

/** TWIN: admin/src/lib/bugReport.ts. Both tests read `tests/fixtures/bug_report_v1.json`. */
private const val REPO = "https://github.com/Dossiermd/dossiermd-core"
private const val PRIVATE_REPORT_URL = "$REPO/security/advisories/new"
private const val MAX_DOING = 500

internal fun errorTitle(error: RecentError) =
    "${error.status} on ${error.method} ${error.route}${error.error?.let { ": $it" }.orEmpty()}"

private class ReportPart(val id: String, val heading: String, val body: String)

/** The answers to `.github/ISSUE_TEMPLATE/bug-report.yml`, by the id of each question. */
private fun answers(error: RecentError, doing: String) = listOf(
    ReportPart("what-happened", "What happened", "The server answered ${error.status} to ${error.method} ${error.route}."),
    ReportPart("steps", "Steps to reproduce", doing.trim().ifEmpty { "Not known. The error was found in the operator console." }),
    ReportPart("surface", "Where", "Server or API"),
    ReportPart("version", "Version", error.version),
    ReportPart(
        "logs",
        "Logs",
        listOf(
            "status=${error.status} ${error.method} ${error.route}",
            "error=${error.error ?: "none (the server refused the request itself)"}",
            "last_seen=${error.last_at} times_in_a_week=${error.count} request_id=${error.request_id}",
        ).plus(error.frames).joinToString("\n"),
    ),
)

/** The same report, in GitHub's own layout. */
internal fun bugReportText(error: RecentError, doing: String) = buildList {
    add(errorTitle(error))
    answers(error, doing).forEach { add("### ${it.heading}\n\n" + if (it.id == "logs") "```text\n${it.body}\n```" else it.body) }
}.joinToString("\n\n")

/** The public bug form, filled in. Nothing is sent until the person submits it on GitHub. */
internal fun bugReportUrl(error: RecentError, doing: String): String =
    Uri.parse("$REPO/issues/new").buildUpon()
        .appendQueryParameter("template", "bug-report.yml")
        .appendQueryParameter("title", errorTitle(error))
        .apply { answers(error, doing).forEach { appendQueryParameter(it.id, it.body) } }
        .build().toString()

/** 502, 503 and 504 are answers the server chose: something it needs was busy or down. */
private fun refused(error: RecentError) = error.status > 500

/** TWIN: admin/src/components/RecentErrors.tsx. */
@Composable
internal fun RecentErrors(errors: List<RecentError>?) {
    var open by remember { mutableStateOf<RecentError?>(null) }
    if (errors == null) {
        SectionCard("Recent errors") {
            MutedText("The recent errors are unavailable, because Redis did not answer. The API's log still has them.")
        }
    } else {
        ListCard("Recent errors", errors, "No server errors in the last 7 days.") { error ->
            Item(
                "${error.method} ${error.route}",
                listOf("${error.status}" to if (refused(error)) Tone.OCHRE else Tone.CLAY),
                listOf(
                    error.error ?: "No exception",
                    "${if (error.count == 1) "once" else "${error.count} times"} · last ${formatDateTime(error.last_at)}",
                ),
            ) { OutlinedButton(onClick = { open = error }) { Text("Report") } }
        }
    }
    // Outside the list, so an open report outlives a refresh that failed.
    open?.let { Report(it) { open = null } }
}

@Composable
private fun Report(error: RecentError, onDone: () -> Unit) {
    var doing by remember { mutableStateOf("") }
    val links = LocalUriHandler.current
    val context = LocalContext.current
    val report = bugReportText(error, doing)
    var copied by remember { mutableStateOf<String?>(null) }
    ResultDialog("Report this error", onDone) {
        MutedText(
            if (refused(error)) {
                "The server gave this answer on purpose, because something it needs was busy or down. Check that service before you report a bug."
            } else {
                "The server crashed on this request. Nothing is sent until you send it yourself."
            },
        )
        DossierTextField(doing, "What was happening? (optional)", { doing = it.take(MAX_DOING) })
        MutedText("Issues are public. Leave out names, health data, passwords and your server's address.")
        SectionCard("The whole report") {
            SelectionContainer {
                Text(
                    report,
                    style = MaterialTheme.typography.bodySmall,
                    fontFamily = FontFamily.Monospace,
                )
            }
        }
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (!error.extension) {
                Button(onClick = { links.openUri(bugReportUrl(error, doing)) }) { Text("Open a GitHub issue") }
            }
            OutlinedButton(onClick = {
                val clip = ClipData.newPlainText("Bug report", report)
                (context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(clip)
                copied = report
            }) { Text(if (copied == report) "Report copied" else "Copy report") }
        }
        if (error.extension) {
            MutedText(
                "This error is in an installed extension, not in DossierMD itself. Copy the report and send it to whoever maintains the extension.",
            )
        } else {
            MutedText("Could someone use this to see or change data that isn't theirs? Don't open an issue. Report it privately and paste the copied report there.")
            TextButton(onClick = { links.openUri(PRIVATE_REPORT_URL) }) { Text("Report it privately") }
        }
    }
}
