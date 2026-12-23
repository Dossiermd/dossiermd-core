package com.dossiermd.operator

import android.app.Application
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.AppGson
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.google.gson.JsonObject
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Observability, email in and data sources. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class, qualifiers = "w411dp-h891dp")
class InstancePagesTest : ConsolePageHarness() {
    private fun live(db: String = """{"connections":12,"waiting_locks":2,"top_tables":[{"name":"record","rows":1200,"bytes":2048}]}""", errors: String = "[]") =
        """{"role":"api","uptime_s":7200.5,"http":{"requests_total":1000,"err_5xx":5,"p95_ms":41.6,
        "top_routes":[{"route":"GET /slow","count":3,"avg_ms":10,"p95_ms":900.2,"max_ms":950}]},
        "assistant":{},"jobs":{"total":4,"failed":1,"by_name":{"index":4},"failed_by_name":{"index":1},"durations_ms":{"index":12.4}},
        "redis":{"reachable":false},"api_pool":{"in_use":9,"capacity":10},"worker_pool":{"in_use":1,"capacity":10},
        "worker_age_s":600,"db":$db,"recent_errors":$errors}"""
    private fun point(minute: Int, requests: Int, role: String = "api") =
        """{"captured_at":"2026-12-23T10:0$minute:00+00:00","role":"$role","requests_total":$requests,"pool_in_use":1,"pool_capacity":4}"""

    private fun openObservability(vararg answers: Pair<String, String>) {
        signIn(
            mapOf(
                "GET admin/observability" to live(),
                "GET admin/observability/history" to "[${point(0, 5)},${point(1, 9)},${point(1, 500, "worker")},${point(2, 2)}]",
                "GET admin/observability/growth" to """{"days":30,"series":{"users":[{"date":"2026-12-22","count":1},{"date":"2026-12-23","count":3}]}}""",
                "GET admin/api-usage" to """{"active_tokens":0,"points":[]}""",
                *answers,
            ),
        )
        goTo("Observability")
        awaitText("API requests")
    }

    private fun shows(text: String) = compose.onNodeWithText(text).performScrollTo().assertIsDisplayed()

    @Test fun observabilityShowsTheFiguresAndWhatNeedsAttention() {
        openObservability()
        listOf(
            "1,000", "uptime 2.0h", "0.50%", "9 / 10 (90%)", "GET /slow", "p95 900ms · avg 10ms · max 950ms",
            "1,200 rows · 2.0 KB", "Redis unreachable. The worker can't run.", "stale: the worker may be down",
            "Worker jobs: 4 runs, 1 failed", "1 failed", "New users: 4 in 30 days",
        ).forEach { shows(it) }
        // Only the API's snapshots, and a restart is not a fall.
        compose.onNode(hasContentDescription("Line chart of Requests by Time", substring = true))
            .performScrollTo().assert(hasContentDescription("highest 4, latest 0", substring = true))
        compose.onNodeWithText("Queue depth (backlog), last 24h").assertDoesNotExist()
    }

    @Test fun aFigureThatCouldNotBeReadIsNotCalledZero() {
        openObservability("GET admin/observability" to live(db = "{}"))
        shows("Cache hit")
        compose.onNodeWithText("0.0%").assertDoesNotExist()
        compose.onNodeWithText("0 B").assertDoesNotExist()
    }

    @Test fun aRecentErrorOpensItsWholeReport() {
        val fixture = File("../../tests/fixtures/bug_report_v1.json").readText()
        val error = AppGson.fromJson(fixture, JsonObject::class.java)["error"]
        openObservability("GET admin/observability" to live(errors = "[$error]"))
        tap("Report")
        compose.onNode(hasText("What was happening? (optional)") and hasSetTextAction()).performScrollTo().performTextInput("Opened the diary")
        compose.onNodeWithText("Opened the diary\n\n### Where", substring = true).performScrollTo().assertIsDisplayed()
        tap("Copy report")
        shows("Report copied")
        shows("Open a GitHub issue")
    }

    @Test fun anErrorOfAnExtensionIsNotForThePublicRepository() {
        openObservability(
            "GET admin/observability" to live(
                errors = """[{"last_at":"2026-12-23T10:15:00Z","version":"0.2.0","method":"GET","route":"/x","status":500,
                "request_id":"r","extension":true}]""",
            ),
        )
        tap("Report")
        compose.onNodeWithText("Open a GitHub issue").assertDoesNotExist()
        compose.onNodeWithText("Report it privately").assertDoesNotExist()
        shows("Copy report")
    }

    @Test fun errorsThatCouldNotBeReadAreNotCalledNone() {
        openObservability("GET admin/observability" to live(errors = "null"))
        compose.onNodeWithText("The recent errors are unavailable", substring = true).assertExists()
        compose.onNodeWithText("No server errors in the last 7 days.").assertDoesNotExist()
    }

    @Test fun aHistoryThatFailsToLoadSaysSo() {
        signIn(mapOf("GET admin/observability" to live()))
        goTo("Observability")
        await { compose.onAllNodesWithText("Couldn't load the history.", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Collecting snapshots.", substring = true).assertDoesNotExist()
    }

    private fun health(drops: String, scanner: String = "unverified") =
        """{"configured":true,"switched_on":false,"statuses":[{"status":"held","last_24h":1,"last_7d":4}],
        "receipts":[{"via":"imap","configured":true,"last_received_at":null}],"drops":$drops,
        "scanner":{"state":"$scanner","checked_at":null}}"""

    private fun openEmailIn(health: String) {
        signIn(mapOf("GET admin/observability/email-in" to health))
        goTo("Email in")
        awaitText("IMAP mailbox")
    }

    @Test fun emailInSaysWhatIsDroppedAndWhy() {
        openEmailIn(health("""[{"reason":"infected","last_24h":0,"last_7d":2}]"""))
        listOf(
            "Every attachment is being dropped: the malware scanner failed its limits check",
            "Held: sender not trusted", "1 in the last 24 hours · 4 in the last 7 days",
            "No email dropped in the last 7 days.", "Malware found", "0 in the last 24 hours · 2 in the last 7 days",
        ).forEach { shows(it) }
        compose.onNodeWithText("Email in is turned off in Feature flags", substring = true).assertExists()
    }

    @Test fun missingDropCountsAreNotCalledNone() {
        openEmailIn(health("null", "verified"))
        compose.onNodeWithText("The drop counts are unavailable", substring = true).assertExists()
        compose.onNodeWithText("No email dropped in the last 7 days.").assertDoesNotExist()
        compose.onNodeWithText("Every attachment is being dropped", substring = true).assertDoesNotExist()
    }

    private val off = """{"source":"off","status":"ok","total_items":1200,"imported_release":"1","latest_release":"2","update_available":true}"""
    private val icd = """{"source":"icd10","status":"error","last_error":"bad zip","imported_release":"2026","latest_release":"2027",
        "latest_release_url":"https://example.org/2027.zip","update_available":true}"""
    private val ai = """{"provider":"extractive","base_url":"","model":"","configured":true,"reachable":true}"""

    private fun openSources(vararg answers: Pair<String, String>) {
        signIn(
            mapOf(
                "GET admin/food-sources" to "[$off]", "GET admin/code-sources" to "[$icd]",
                "GET admin/supplement-sources" to """[{"source":"dsld","status":"never"}]""", "GET admin/ai-settings" to ai, *answers,
            ),
        )
        goTo("Data sources")
        awaitText("AI assistant: chat provider")
    }

    @Test fun anImportIsConfirmedAndASyncIsNot() {
        openSources(
            "POST admin/code-sources/icd10/import" to """{"status":"enqueued"}""",
            "POST admin/food-sources/off/sync" to """{"status":"enqueued"}""",
        )
        shows("1,200 items in catalog")
        shows("bad zip")
        shows("Tap Import with the box empty to load the latest export.")
        tap("Import 2027")
        awaitText("Import enqueued for ICD-10-CM")
        assertEquals("""{"purpose":"destructive","target":"instance"}""", console.confirmed.toString())
        assertEquals("""{"ref":"https://example.org/2027.zip"}""", console.sent["admin/code-sources/icd10/import"].toString())
        console.confirmed = null
        await { console.count("admin/code-sources") == 2 }
        tap("Sync delta")
        awaitText("Delta sync enqueued for Open Food Facts")
        assertNull(console.confirmed)
    }

    @Test fun theAssistantsAddressIsTestedAndSaved() {
        openSources(
            "POST admin/ai-settings/test" to """{"ok":false,"error":"no route","latency_ms":7}""",
            "PUT admin/ai-settings" to ai.replace("extractive", "openai").replace("\"model\":\"\"", "\"model\":\"saved\""),
        )
        tap("Provider: extractive (offline excerpts)")
        compose.onNodeWithText("openai-compatible (LLM)").performClick()
        compose.onNode(hasText("Base URL") and hasSetTextAction()).performScrollTo().performTextInput("http://ai.internal/v1")
        compose.onNode(hasText("Model") and hasSetTextAction()).performScrollTo().performTextInput("m")
        tap("Test connection")
        awaitText("no route")
        val sent = """{"provider":"openai","base_url":"http://ai.internal/v1","model":"m"}"""
        assertEquals(sent, console.sent["admin/ai-settings/test"].toString())
        // It was about another model.
        compose.onNode(hasText("Model") and hasSetTextAction()).performTextInput("x")
        compose.onNodeWithText("no route").assertDoesNotExist()
        tap("Save")
        awaitText("AI settings saved")
        assertEquals("destructive", console.confirmed!!["purpose"].asString)
        // The card shows what the server saved, without waiting for another read.
        shows("saved")
        assertEquals("one read, one save", 2, console.count("admin/ai-settings"))
    }

    @Test fun aTestWhoseAnswerIsLostChangedNothing() {
        openSources("POST admin/ai-settings/test" to FakeConsole.LOST)
        tap("Test connection")
        awaitText("Can't reach the console. Check your connection and try again.")
        compose.onNodeWithText(UNCONFIRMED).assertDoesNotExist()
    }

    @Test fun aRefusedSaveIsSaidOnAnotherPageToo() {
        openSources()
        val real = finger
        finger = FingerprintPrompt { signature, title, subtitle ->
            goTo("Your account")
            real.release(signature, title, subtitle)
        }
        tap("Save")
        awaitText("Could not save. (404)")
    }

    @Test fun anAdminCannotChangeWherePatientDataIsSent() {
        console.role = "admin"
        openSources()
        compose.onNodeWithText("Only a super admin can change where patient data is sent.").assertExists()
        compose.onNodeWithText("Provider: extractive (offline excerpts)").assertIsNotEnabled()
        compose.onNodeWithText("Save").assertDoesNotExist()
        compose.onNodeWithText("Test connection").assertDoesNotExist()
    }

    @Test fun theFiguresReadAsInTheWebConsole() {
        assertEquals(listOf("89s", "2m", "1.5h"), listOf(89.0, 120.0, 5400.0).map(::formatAge))
        assertEquals(listOf(4.0, 0.0), rises(listOf(5.0, 9.0, 2.0)))
        val source = FoodSourceStatusOut("off", "ok")
        assertNull(releaseNote(source))
        assertEquals("Release 1", releaseNote(source.copy(imported_release = "1")))
        assertEquals("Up to date · release 1", releaseNote(source.copy(imported_release = "1", latest_release = "1")))
    }
}
