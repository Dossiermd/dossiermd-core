package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.AuditEntryOut
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import okhttp3.HttpUrl.Companion.toHttpUrl
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AuditRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val path = "families/$FAMILY_ID/audit"
    private val fixedNow = Instant.parse("2026-09-08T18:00:00Z")
    private fun row(id: String, action: String = "record_update", actor: String = "Robert Ellison", stamp: String = "2026-09-08T10:30:00Z", reason: String = "Saved clinical notes", resource: String? = "records/$id") =
        """{"id":"$id","created_at":"$stamp","actor_type":"user","actor_label":"$actor","action":"$action","resource":${resource?.let { "\"$it\"" } ?: "null"},"reason":"$reason"}"""
    private fun page(count: Int, start: Int = 0) = (start until start + count).joinToString(",", "[", "]") { row("entry-$it", action = "record_$it") }
    @Before fun setup() { api = FakeApi().on(path, "[${row("first")},${row("second", "share_read", "Maya Ellison", "2026-09-07T10:00:00Z") }]") }
    @After fun close() { api.stop() }
    private fun render(name: String, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, export: ((String) -> Unit)? = null) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = scale) { AuditScreen(repo, testSession(), now = { fixedNow }, onExportJson = export) }
        compose.awaitText("Record updated")
        compose.capture(name)
    }
    private fun renderForExport(export: (String) -> Unit) {
        val repo = api.repository()
        compose.renderScreen { AuditScreen(repo, testSession(), now = { fixedNow }, onExportJson = export) }
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Export").fetchSemanticsNodes().isNotEmpty() && api.requests.isNotEmpty() }
    }
    @Test fun lightGroupsActualDaysAndRetainsFullDetail() {
        render("audit-redesign")
        // Natural-case semantics text (the uppercase-semantics fix in `SectionLabel`).
        compose.shows("Today"); compose.shows("Yesterday")
        compose.onNodeWithText("Record updated").performClick()
        compose.shows("Robert Ellison"); compose.shows("records/first"); compose.shows("Saved clinical notes")
        Assert.assertTrue(api.requestUrls.any { it.toHttpUrl().queryParameter("end") == fixedNow.toString() })
    }
    @Test fun darkFailureRetryLoadsActualEntries() {
        api.on(path, "{}", 503)
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK) { AuditScreen(repo, testSession(), now = { fixedNow }) }
        compose.awaitText("Activity couldn't be loaded.")
        compose.capture("audit-redesign-dark-error")
        api.on(path, "[${row("retry")}]")
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("Record updated")
        compose.capture("audit-redesign-dark")
        Assert.assertEquals(2, api.requests.count { it == "GET $path" })
    }
    @Test fun enlargedActorTimeAndLongReasonRemainAccessible() {
        val longReason = "A long recorded reason describing the source and the requested family access. ".repeat(18)
        api.on(path, "[${row("large", reason = longReason)}]")
        render("audit-redesign-large-text", scale = 2f)
        compose.onNodeWithText("Record updated").performClick()
        compose.onNodeWithText(longReason).performScrollTo().assertExists()
        compose.onNodeWithText("Close").performClick()
    }
    @Test fun actorAndSearchStartAgainFromTheNewestPageAndUseServerFilter() {
        api.onQuery(path, mapOf("limit" to "100"), page(100), nextCursor = "older")
            .onQuery(path, mapOf("cursor" to "older"), "[${row("older", "older_record")}]")
            .onQuery(path, mapOf("actor" to "system"), "[${row("system", "key_unwrap", "System worker")}]")
            .onQuery(path, mapOf("actor" to "system", "q" to "laboratory"), "[${row("searched", "laboratory_export", "System worker")}]")
        val repo = api.repository()
        compose.renderScreen { AuditScreen(repo, testSession(), now = { fixedNow }) }
        compose.awaitText("Record 0")
        // Works with the reference footer; scroll to the old implementation's footer if needed.
        if (compose.onAllNodesWithText("Load older entries").fetchSemanticsNodes().isEmpty()) compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText("Load older entries"))
        compose.onNodeWithText("Load older entries").performClick()
        compose.awaitText("101 loaded")
        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(0)
        compose.onNodeWithText("Filter activity").performClick()
        compose.onNodeWithText("System").performClick()
        compose.awaitText("Records opened")
        compose.onNodeWithText("Search actions, resources or reasons").performTextInput("laboratory")
        compose.awaitText("Laboratory export")
        Assert.assertTrue(api.requestUrls.any { it.contains("cursor=older") })
        Assert.assertTrue(!api.requestUrls.last().contains("cursor=") && api.requestUrls.last().contains("actor=system") && api.requestUrls.last().contains("q=laboratory"))
        compose.onNodeWithText("Record 0").assertDoesNotExist()
    }
    @Test fun exportIncludesOlderUnloadedPagesAndRetainsFilters() {
        api.onQuery(path, mapOf("limit" to "500"), page(500), nextCursor = "older")
            .onQuery(path, mapOf("limit" to "500", "cursor" to "older"), page(2, 500))
        var exported: String? = null
        render("audit-export-preview", export = { exported = it })
        compose.onNodeWithText("Export").performClick()
        compose.onNodeWithText("Export JSON").performClick()
        compose.waitUntil(10000) { exported != null }
        val json = JsonParser.parseString(exported).asJsonObject
        Assert.assertEquals(502, json["entries"].asJsonArray.size())
        Assert.assertEquals(FAMILY_ID, json["family_id"].asString)
        Assert.assertEquals(fixedNow.toString(), json["filters"].asJsonObject["end"].asString)
        Assert.assertTrue(api.requestUrls.any { it.contains("limit=500") && it.contains("cursor=older") })
    }
    @Test fun aLogPast500EntriesLoadsToItsEnd() {
        fun at(index: Int) = if (index == 0) null else "page-$index"
        for (index in 0..5) {
            api.onQuery(path, if (index == 0) mapOf("limit" to "100") else mapOf("limit" to "100", "cursor" to at(index)!!),
                page(if (index == 5) 1 else 100, index * 100), nextCursor = if (index == 5) null else at(index + 1))
        }
        val repo = api.repository()
        compose.renderScreen { AuditScreen(repo, testSession(), now = { fixedNow }) }
        for (loaded in listOf(100, 200, 300, 400, 500)) {
            compose.awaitText("$loaded loaded")
            compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText("Load older entries"))
            compose.onNodeWithText("Load older entries").performClick()
        }
        compose.awaitText("501 loaded")
        compose.onNodeWithText("Load older entries").assertDoesNotExist()
    }
    @Test fun anExportPastTheLimitSaysSoAndMakesNoFile() {
        // Every page points at another one, so the walk can only end at the limit.
        api.onQuery(path, mapOf("limit" to "500"), page(500), nextCursor = "older")
        var exported: String? = null
        renderForExport { exported = it }
        compose.onNodeWithText("Export").performClick()
        compose.onNodeWithText("Export JSON").performClick()
        compose.waitUntil(60_000) { compose.countOf(AUDIT_EXPORT_TOO_LARGE) > 0 }
        Assert.assertNull(exported)
        Assert.assertEquals(101, api.requestUrls.count { it.contains("limit=500") })
    }
    @Test fun cancelStopsARunningExport() {
        var exported: String? = null
        renderForExport { exported = it }
        api.on(path, "[${row("late")}]", bodyDelayMs = 1_500)
        compose.onNodeWithText("Export").performClick()
        compose.onNodeWithText("Export JSON").performClick()
        compose.onNodeWithText("Cancel").performClick()
        compose.onNode(isDialog()).assertDoesNotExist()
        Thread.sleep(2_000)
        compose.waitForIdle()
        Assert.assertNull(exported)
    }
    @Test fun exportFailureKeepsConfirmationAndRetryProducesCompleteJson() {
        var exported: String? = null
        render("audit-export-error-before", export = { exported = it })
        api.on(path, "{}", 503)
        compose.onNodeWithText("Export").performClick()
        compose.onNodeWithText("Export JSON").performClick()
        compose.awaitText("Export couldn't finish.")
        Assert.assertNull(exported)
        compose.onNode(isDialog()).assertExists()
        api.on(path, "[${row("retry-export")}]")
        compose.onNodeWithText("Export JSON").performClick()
        compose.waitUntil { exported != null }
        Assert.assertEquals(1, JsonParser.parseString(exported).asJsonObject["entries"].asJsonArray.size())
    }
    @Test fun localDateGroupingUsesDisplayZoneAcrossMidnightAndRejectsMalformedTime() {
        Assert.assertEquals(LocalDate.of(2026, 9, 8), auditLocalDay("2026-09-07T23:30:00Z", ZoneId.of("Europe/London")))
        Assert.assertEquals(LocalDate.of(2026, 9, 7), auditLocalDay("2026-09-07T23:30:00Z", ZoneId.of("America/New_York")))
        Assert.assertNull(auditLocalDay("not-a-time", ZoneId.of("UTC")))
    }
    @Test fun actionCategoryUsesActualActionAndDoesNotGuessUnknownEvents() {
        Assert.assertEquals("READ", auditCategory("document_read").first)
        Assert.assertEquals("WRITE", auditCategory("measurement_create").first)
        Assert.assertEquals("ADMIN", auditCategory("share_revoke").first)
        Assert.assertEquals("AUTH", auditCategory("login").first)
        Assert.assertEquals("SYNC", auditCategory("health_sync").first)
        Assert.assertEquals("ACTION", auditCategory("future_event").first)
    }

    // Readable action labels, never a raw id, and actor+reason in one subtitle.
    @Test fun actionLabelDecodesTheResourceVerbShapeAndNamesTheFewIrregulars() {
        Assert.assertEquals("Record updated", auditActionLabel("record_update"))
        Assert.assertEquals("Document deleted", auditActionLabel("document_delete"))
        Assert.assertEquals("Measurement viewed", auditActionLabel("measurement_read"))
        Assert.assertEquals("Membership changed", auditActionLabel("membership_role_change"))
        Assert.assertEquals("Records opened", auditActionLabel("key_unwrap"))
        Assert.assertEquals("Signed in", auditActionLabel("login"))
        // Unrecognised and un-suffixed actions fall back to the old title-casing — never worse.
        Assert.assertEquals("Future event", auditActionLabel("future_event"))
    }

    @Test fun resourceLabelHidesBareIdsAndKindPrefixedIdsButKeepsMeaningfulValues() {
        Assert.assertNull(auditResourceLabel("3fa85f64-5717-4562-b3fc-2c963f66afa6"))
        Assert.assertNull(auditResourceLabel("device:3fa85f64-5717-4562-b3fc-2c963f66afa6"))
        Assert.assertEquals("doses", auditResourceLabel("doses"))
        Assert.assertEquals("records/first", auditResourceLabel("records/first"))
        Assert.assertNull(auditResourceLabel(null))
    }

    @Test fun subtitleCombinesActorAndReasonButFallsBackToActorAlone() {
        val withReason = AuditEntryOut(
            id = "e1", created_at = "2026-09-08T10:00:00Z", actor_type = "user",
            actor_label = "Robert Ellison", action = "record_update", reason = "Saved clinical notes",
        )
        Assert.assertEquals("Robert Ellison · Saved clinical notes", auditSubtitle(withReason))
        val noReason = withReason.copy(reason = null)
        Assert.assertEquals("Robert Ellison", auditSubtitle(noReason))
        val blankReason = withReason.copy(reason = "  ")
        Assert.assertEquals("Robert Ellison", auditSubtitle(blankReason))
    }

    // Twin fixtures: web AuditLogList.test.tsx / iOS AuditEntryTests.swift.
    @Test fun fixedReasonsSurviveScreenDetailAndExportWithNullableResource() {
        val repairNow = Instant.parse("2026-10-18T12:00:00Z")
        val reasons = listOf("Action recorded.", "Legacy audit detail removed.", "2 key unwraps")
        api.on(path, reasons.mapIndexed { index, reason ->
            row("safe-$index", actor = "Alex", reason = reason, stamp = repairNow.toString(),
                resource = if (index == 1) "30000000-0000-0000-0000-000000000003" else null)
        }.joinToString(",", "[", "]"))
        var exported: String? = null
        val repo = api.repository()
        compose.renderScreen { AuditScreen(repo, testSession(), now = { repairNow }, onExportJson = { exported = it }) }
        compose.awaitText("3 loaded")
        for ((index, reason) in reasons.withIndex()) {
            compose.onAllNodesWithText("Record updated")[index].performClick()
            compose.shows("Alex"); compose.shows(reason); compose.shows("Record updated")
            compose.onNodeWithText("Close").performClick()
        }
        compose.onNodeWithText("Export").performClick()
        compose.onNodeWithText("Export JSON").performClick()
        compose.waitUntil(10000) { exported != null }
        val entries = JsonParser.parseString(exported).asJsonObject["entries"].asJsonArray
        Assert.assertEquals(reasons, entries.map { it.asJsonObject["reason"].asString })
        Assert.assertTrue(entries[0].asJsonObject["resource"]?.isJsonNull != false)
        Assert.assertEquals("30000000-0000-0000-0000-000000000003", entries[1].asJsonObject["resource"].asString)
        Assert.assertTrue(entries.all { it.asJsonObject["actor_label"].asString == "Alex" && it.asJsonObject["action"].asString == "record_update" })
        Assert.assertTrue(entries.all { it.asJsonObject["created_at"].asString == repairNow.toString() })
    }

}
