package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ShareRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val document = """{"id":"doc-1","member_id":"mem-1","filename":"Cardiology report.pdf","content_type":"application/pdf","document_type":"lab","size_bytes":4096,"linked_record_ids":[],"extracted_measurements_count":0,"exclude_from_processing":false}"""
    private val issued = """{"id":"link-1","url":"https://example.test/s/one-time-token","password":"one-time-password","password_protected":true,"emailed":false,"created_at":"2026-09-08T10:00:00Z","expires_at":"2026-09-15T10:00:00Z","access_count":0}"""
    private val overview = """{"items":[{"kind":"document_link","id":"link-1","title":"Cardiology report","subtitle":"One document","status":"active","created_at":"2026-09-08","expires_at":"2026-09-15","access_count":2,"password_protected":true},{"kind":"report_link","id":"report-1","title":"Robert's health report","status":"active","created_at":"2026-09-08","access_count":0},{"kind":"document_link","id":"closed-1","title":"Older laboratory report","status":"expired","created_at":"2026-08-01","expires_at":"2026-08-08","access_count":1},{"kind":"connection","id":"connection-1","title":"Maya's family","status":"active","created_at":"2026-08-01"}]}"""
    @Before fun setup() { api = FakeApi().on("$base/documents/doc-1", document).on("$base/documents/doc-1/share-links", "[]").on("$base/shares/overview", overview) }
    @After fun close() { api.stop() }
    private fun renderShare(name: String, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = scale) { DocumentShareScreen(repo, testSession(), "doc-1", {}) }
        compose.awaitText("Cardiology report.pdf")
        compose.capture(name)
    }
    @Test fun lightCreationPreservesExactRecipientExpiryAndOneTimeSecrets() {
        api.onMethod("$base/documents/doc-1/share-links", "POST", issued)
        renderShare("share-create-redesign")
        compose.onNodeWithText("Email to (optional)").performTextInput("doctor@example.test")
        compose.onNodeWithText("30d").performClick()
        compose.onNodeWithText("Create link").performClick()
        compose.awaitText("one-time-password")
        val request = api.requestBodies.first { it.first == "POST" && it.second.endsWith("share-links") }.third
        val body = com.google.gson.JsonParser.parseString(request).asJsonObject
        Assert.assertEquals(30, body["expires_in_days"].asInt)
        Assert.assertTrue(body["password_protect"].asBoolean)
        Assert.assertEquals("doctor@example.test", body["recipient_email"].asString)
        compose.onNodeWithText("Copy link").performScrollTo().performClick()
        compose.awaitText("Link copied")
        val clipboard = org.robolectric.RuntimeEnvironment.getApplication()
            .getSystemService(android.content.Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
        Assert.assertEquals("https://example.test/s/one-time-token", clipboard.primaryClip!!.getItemAt(0).text.toString())
        // ADR-0061: the link is the capability (a sealed one carries its key), so it is sensitive too.
        Assert.assertTrue(clipboard.primaryClipDescription!!.extras!!.getBoolean("android.content.extra.IS_SENSITIVE"))
        compose.onNodeWithText("Copy password").performScrollTo().performClick()
        Assert.assertEquals("one-time-password", clipboard.primaryClip!!.getItemAt(0).text.toString())
        Assert.assertTrue(clipboard.primaryClipDescription!!.extras!!.getBoolean("android.content.extra.IS_SENSITIVE"))
        compose.onNodeWithText("Manage active links").performScrollTo().performClick()
        compose.shows("one-time-password")
    }
    @Test fun darkCreationFailureRetainsEditableFields() {
        renderShare("share-create-redesign-dark", ThemeMode.DARK)
        compose.onNodeWithText("Email to (optional)").performTextInput("doctor@example.test")
        api.on("$base/documents/doc-1/share-links", "{}", 503)
        compose.onNodeWithText("Create link").performClick()
        compose.awaitText("Couldn't save this link. Try again.")
        compose.onNodeWithText("Email to (optional)").assertTextContains("doctor@example.test")
        compose.capture("share-create-error-redesign-dark")
    }
    @Test fun largeCreationSupportsUnprotectedOneDayLink() {
        val unprotected = com.google.gson.JsonParser.parseString(issued).asJsonObject.apply { remove("password"); addProperty("password_protected", false) }
        api.onMethod("$base/documents/doc-1/share-links", "POST", unprotected.toString())
        renderShare("share-create-redesign-large-text", scale = 2f)
        compose.onNodeWithText("24h").performScrollTo().performClick()
        compose.onNode(isToggleable()).performScrollTo().performClick()
        compose.onNode(isToggleable()).assertIsOff()
        compose.onNodeWithText("Create link").performClick()
        compose.awaitText("Link created")
        val body = com.google.gson.JsonParser.parseString(api.requestBodies.first { it.first == "POST" }.third).asJsonObject
        Assert.assertEquals(1, body["expires_in_days"].asInt)
        Assert.assertFalse(body["password_protect"].asBoolean)
    }
    // The intro names whose record is leaving the app, not just the filename.
    @Test fun introNamesWhoseRecordIsLeavingTheAppWhenTheMemberResolves() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison"}]""")
        val repo = api.repository()
        compose.renderScreen { DocumentShareScreen(repo, testSession(), "doc-1", {}) }
        compose.awaitText("Cardiology report.pdf · Robert Ellison")
    }

    @Test fun introUsesTheCustomDocumentNameWhenSharing() {
        val named = com.google.gson.JsonParser.parseString(document).asJsonObject.apply {
            addProperty("display_name", "Sleep test results")
        }
        api.on("$base/documents/doc-1", named.toString())
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison"}]""")
        val repo = api.repository()
        compose.renderScreen { DocumentShareScreen(repo, testSession(), "doc-1", {}) }
        compose.awaitText("Sleep test results · Robert Ellison")
        compose.onNodeWithText("Cardiology report.pdf", substring = true).assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }

    // Extended to this form's own "Manage active links" list (ShareLinkForm.kt):
    // a countdown (or, far out, the account-format date) instead of raw ISO, and one wording
    // for the view count.
    @Test fun manageActiveLinksUsesTheAccountDateFormatAndConsistentViewWording() {
        api.on(
            "$base/documents/doc-1/share-links",
            """[{"id":"active-link","created_at":"2026-09-08T10:00:00Z","expires_at":"2099-01-01T00:00:00Z","access_count":1,"password_protected":true}]""",
        )
        val repo = api.repository()
        compose.renderScreen { DocumentShareScreen(repo, testSession(), "doc-1", {}) }
        compose.awaitText("Cardiology report.pdf")
        compose.onNodeWithText("Manage active links").performScrollTo().performClick()
        // The links list is its own async read, independent of the document's — wait for it
        // rather than asserting on the tree the instant the click returns.
        compose.awaitText("Opened once")
        // 2099 is far beyond the 30-day countdown window, so this pins the (deterministic)
        // absolute-date fallback rather than a real-clock-dependent "N days left".
        compose.onNodeWithText("Expires ${fmtDate("2099-01-01T00:00:00Z")}", substring = true).assertExists()
    }

    // A member revokes only the links they created (an owner/admin any); the server says
    // which per caller (`can_revoke`), and a row it refuses opens no revoke confirm.
    @Test fun manageActiveLinksOffersRevokeOnlyWhereTheServerAllowsIt() {
        api.on(
            "$base/documents/doc-1/share-links",
            """[{"id":"theirs","created_at":"2026-09-01T10:00:00Z","expires_at":"2099-01-01T00:00:00Z","access_count":0,"can_revoke":false},{"id":"mine","created_at":"2026-09-08T10:00:00Z","expires_at":"2099-01-01T00:00:00Z","access_count":0,"can_revoke":true}]""",
        )
        val repo = api.repository()
        compose.renderScreen { DocumentShareScreen(repo, testSession(role = "member"), "doc-1", {}) }
        compose.awaitText("Cardiology report.pdf")
        compose.onNodeWithText("Manage active links").performScrollTo().performClick()
        val theirs = "Created ${fmtDate("2026-09-01T10:00:00Z")}"
        val mine = "Created ${fmtDate("2026-09-08T10:00:00Z")}"
        compose.awaitText(mine)
        compose.onNodeWithText(theirs).performScrollTo().performClick()
        compose.waitForIdle()
        Assert.assertEquals(0, compose.countOf("Revoke this link?"))
        compose.onNodeWithText(mine).performScrollTo().performClick()
        compose.awaitText("Revoke this link?")
        Assert.assertTrue(api.requests.none { it.startsWith("DELETE") })
    }

    @Test fun aRefusedRevokeShowsTheServersMessageAndNeverCutsTheLibrary() {
        // The list said "yours" but the server refuses (e.g. a role change since it loaded).
        // That refuses one action: its message shows, and the Documents owner never sees an API
        // rejection that would hide the whole library.
        val refusal = "Only the person who created this link, or a family owner or admin, can revoke it."
        api.on(
            "$base/documents/doc-1/share-links",
            """[{"id":"mine","created_at":"2026-09-08T10:00:00Z","expires_at":"2099-01-01T00:00:00Z","access_count":0,"can_revoke":true}]""",
        ).onMethod(
            "$base/document-share-links/mine", "DELETE",
            """{"detail":{"code":"link_revoke_forbidden","message":"$refusal"}}""", statusCode = 403,
        )
        val failures = java.util.concurrent.CopyOnWriteArrayList<Throwable>()
        val repo = api.repository()
        compose.renderScreen {
            DocumentShareScreen(repo, testSession(role = "member"), "doc-1", {}, onReadFailure = { failures += it })
        }
        compose.awaitText("Cardiology report.pdf")
        compose.onNodeWithText("Manage active links").performScrollTo().performClick()
        val mine = "Created ${fmtDate("2026-09-08T10:00:00Z")}"
        compose.awaitText(mine)
        compose.onNodeWithText(mine).performScrollTo().performClick()
        compose.awaitText("Revoke this link?")
        compose.onNodeWithText("Revoke").performClick()
        compose.awaitText(refusal)
        Assert.assertTrue(api.requests.any { it.startsWith("DELETE") })
        Assert.assertTrue(failures.none { com.dossiermd.data.offline.OfflinePolicy.isApiRejection(it) })
        Assert.assertTrue(failures.none { com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(it) })
    }

    @Test fun linkRevokeRefusalReadsOnlyDossierMDsOwnCode() {
        fun http(code: Int, type: String, body: String) =
            retrofit2.HttpException(retrofit2.Response.error<Any>(code, body.toResponseBody(type.toMediaType())))
        val json = "application/json"
        Assert.assertEquals("Not yours.", linkRevokeRefusal(http(403, json, """{"detail":{"code":"link_revoke_forbidden","message":"Not yours."}}"""))?.message)
        Assert.assertEquals(LINK_REVOKE_FORBIDDEN_MESSAGE, linkRevokeRefusal(http(403, json, """{"detail":{"code":"link_revoke_forbidden"}}"""))?.message)
        Assert.assertNull(linkRevokeRefusal(http(403, json, """{"detail":{"code":"security_hold","message":"Later."}}""")))
        Assert.assertNull(linkRevokeRefusal(http(403, "text/html", """{"detail":{"code":"link_revoke_forbidden"}}""")))
        Assert.assertNull(linkRevokeRefusal(http(401, json, """{"detail":{"code":"link_revoke_forbidden"}}""")))
        Assert.assertNull(linkRevokeRefusal(http(404, json, """{"detail":"link not found"}""")))
    }

    @Test fun viewerCannotCreate() {
        val repo = api.repository()
        compose.renderScreen { DocumentShareScreen(repo, testSession(role = "viewer"), "doc-1", {}) }
        compose.onNodeWithText("Create link").assertDoesNotExist()
        Assert.assertTrue(api.requests.none { it.startsWith("POST") })
    }
    private fun renderOverview(name: String, theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, role: String = "owner") {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = scale) { SharingScreen(repo, testSession(role = role), onBack = {}) }
        compose.awaitText("Robert's health report")
        compose.onNodeWithContentDescription("Back").assertIsDisplayed()
        compose.awaitText("2 active · 1 expired or revoked")
        compose.capture(name)
    }
    @Test fun overviewLightBulkPartialFailureRetriesOnlyRemainingPublicLink() {
        api.on("$base/document-share-links/link-1", "{}")
        api.on("$base/report-links/report-1", "{}", 503)
        renderOverview("shared-links-redesign")
        compose.onNodeWithContentDescription("Revoke all active links").performClick()
        compose.onNode(hasText("Revoke") and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("1 revocation failed. Retry only these remaining items.")
        Assert.assertTrue(api.requests.none { it.contains("connection-1") })
        api.on("$base/report-links/report-1", "{}")
        compose.onNode(hasText("Revoke") and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(1, api.requests.count { it == "DELETE $base/document-share-links/link-1" })
        Assert.assertEquals(2, api.requests.count { it == "DELETE $base/report-links/report-1" })
    }
    @Test fun overviewDarkRetainsClosedMetadataAndCancelDoesNotClear() {
        renderOverview("shared-links-redesign-dark", ThemeMode.DARK)
        compose.onNodeWithText("Older laboratory report").performClick()
        compose.shows("Status: Expired")
        compose.onNodeWithText("Clear from history").performClick()
        compose.onNodeWithText("Keep history").performClick()
        Assert.assertTrue(api.requests.none { it.contains("share-history") })
    }
    @Test fun overviewLargeReadOnlyMemberRetainsAccessDetails() {
        // A member's Revoke follows each link's `can_revoke`; none of these are theirs.
        api.on("$base/shares/overview", overview.replace("\"status\":\"active\",", "\"status\":\"active\",\"can_revoke\":false,"))
        renderOverview("shared-links-redesign-large-text", scale = 2f, role = "member")
        compose.onNodeWithText("Revoke all active links").assertDoesNotExist()
        compose.onNodeWithText("Cardiology report").performClick()
        compose.shows("Password protected")
        compose.onNodeWithText("Revoke").assertDoesNotExist()
    }
    // (web SharingAccessCard parity): a member sees Revoke on the link they created and
    // not on another's; a refused revoke (e.g. a role change since the list loaded) shows the
    // server's own sentence and never reads as access withdrawn for the whole screen.
    @Test fun overviewMemberRevokesOwnLinkAndARefusalShowsTheServersMessage() {
        val refusal = "Only the person who created this link, or a family owner or admin, can revoke it."
        api.on(
            "$base/shares/overview",
            overview.replace("\"id\":\"link-1\",", "\"id\":\"link-1\",\"can_revoke\":true,")
                .replace("\"id\":\"report-1\",", "\"id\":\"report-1\",\"can_revoke\":false,"),
        ).onMethod(
            "$base/document-share-links/link-1", "DELETE",
            """{"detail":{"code":"link_revoke_forbidden","message":"$refusal"}}""", statusCode = 403,
        )
        val repo = api.repository()
        compose.renderScreen { SharingScreen(repo, testSession(role = "member"), onBack = {}) }
        compose.awaitText("Robert's health report")
        compose.onNodeWithContentDescription("Revoke all active links").assertDoesNotExist()
        compose.onNodeWithContentDescription("Revoke Robert's health report").assertDoesNotExist()
        compose.onNodeWithContentDescription("Revoke Cardiology report").performClick()
        compose.onNode(hasText("Revoke") and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(refusal)
        Assert.assertEquals(1, api.requests.count { it == "DELETE $base/document-share-links/link-1" })
        Assert.assertTrue(api.requests.none { it.contains("report-1") && it.startsWith("DELETE") })
        compose.onNodeWithText("Access to shared links was rejected", substring = true).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }
}
