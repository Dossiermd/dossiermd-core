package com.dossiermd.operator

import android.app.Application
import android.net.Uri
import com.dossiermd.data.AppGson
import com.google.gson.JsonObject
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** TWIN: admin/src/lib/bugReport.test.ts, on the same fixture. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class BugReportTest {
    private val fixture = AppGson.fromJson(File("../../tests/fixtures/bug_report_v1.json").readText(), JsonObject::class.java)
    private val error = AppGson.fromJson(fixture["error"], RecentError::class.java)
    private val doing = fixture["doing"].asString
    private val title = fixture["title"].asString
    private val answers = fixture["answers"].asJsonObject.entrySet().associate { it.key to it.value.asString }

    @Test fun theLinkFillsInThePublicBugForm() {
        val url = Uri.parse(bugReportUrl(error, doing))
        assertEquals("https://github.com/Dossiermd/dossiermd-core/issues/new", url.buildUpon().clearQuery().build().toString())
        assertEquals(
            answers + mapOf("template" to "bug-report.yml", "title" to title),
            url.queryParameterNames.associateWith { url.getQueryParameter(it) },
        )
    }

    @Test fun theCopiedTextSaysTheSame() {
        val headings = fixture["headings"].asJsonObject
        val parts = answers.map { (id, body) -> "### ${headings[id].asString}\n\n" + if (id == "logs") "```text\n$body\n```" else body }
        assertEquals((listOf(title) + parts).joinToString("\n\n"), bugReportText(error, doing))
    }
}
