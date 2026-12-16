package com.dossiermd.ui

import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import androidx.compose.ui.test.performTextClearance
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.IntakeLinkCreate
import com.google.gson.Gson
import com.google.gson.JsonParser
import okhttp3.mockwebserver.MockResponse
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/**
 * Intake admission: the IntakeMessages twin and the native SendIntakeLinkDialog.
 * TWIN: web `src/lib/intakeMessages.test.ts` + `src/components/IntakeLinkDialog.test.tsx` ↔ iOS
 * `IntakeAdmissionTests.swift` — the message vectors below are byte-identical on all three.
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class IntakeAdmissionTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private val base = "families/$FAMILY_ID"
    private val linkPath = "$base/members/mem-1/intake-links"

    private fun detail(json: String) = JsonParser.parseString(json)

    // --- the twin's copy and helpers -------------------------------------------------------------

    @Test fun theCopyIsExact() {
        assertEquals("This questionnaire cannot be submitted yet. Ask the sender to review pending questionnaires, then try again.", INTAKE_PENDING_LIMIT_MESSAGE)
        assertEquals("This saved questionnaire cannot be applied. Review it and add its details manually.", INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE)
        assertEquals("Choose a use limit from 1 to 100.", INTAKE_MAX_USES_INVALID_MESSAGE)
        assertEquals("Choose a listed code system or leave the item uncoded.", INTAKE_CODE_SYSTEM_INVALID_MESSAGE)
        assertEquals("We couldn't accept these answers. Check the form and try again.", INTAKE_INVALID_SUBMISSION_MESSAGE)
        assertEquals("This questionnaire has already been reviewed. Refresh the list.", INTAKE_ALREADY_REVIEWED_MESSAGE)
        assertEquals(
            "This intake link is unavailable. It may have expired, been revoked or reached its submission limit. Ask the sender for a new link.",
            INTAKE_LINK_UNAVAILABLE_MESSAGE,
        )
        assertEquals("This link has reached its submission limit. Create a new link to accept more questionnaires.", INTAKE_LINK_EXHAUSTED_MESSAGE)
        assertEquals("We couldn't load these answers. Try again.", INTAKE_DETAIL_UNAVAILABLE_MESSAGE)
        assertEquals(10, INTAKE_MAX_USES_DEFAULT)
        assertEquals(1, INTAKE_MAX_USES_MIN)
        assertEquals(100, INTAKE_MAX_USES_MAX)
    }

    @Test fun theErrorMapperMapsOnlyTheFixedCodesAndLocations() {
        val mapped = listOf(
            Triple(409, """{"code":"intake_pending_limit","message":"server text"}""", INTAKE_PENDING_LIMIT_MESSAGE),
            Triple(422, """{"code":"intake_answers_unprocessable","message":"server text"}""", INTAKE_ANSWERS_UNPROCESSABLE_MESSAGE),
            Triple(422, """[{"type":"less_than_equal","loc":["body","max_uses"],"msg":"Input should be less than or equal to 100","input":101,"ctx":{"le":100}}]""", INTAKE_MAX_USES_INVALID_MESSAGE),
            Triple(422, """[{"type":"enum","loc":["body","answers","conditions",0,"code_system"],"msg":"Input should be 'icd10', 'snomed', 'loinc' or 'none'","input":"old-system"}]""", INTAKE_CODE_SYSTEM_INVALID_MESSAGE),
            Triple(422, """[{"loc":["body","expires_in_days"],"msg":"x"},{"loc":["body","max_uses"],"msg":"y"}]""", INTAKE_MAX_USES_INVALID_MESSAGE),
            Triple(400, """"invalid submission"""", INTAKE_INVALID_SUBMISSION_MESSAGE),
            Triple(409, """"submission already processed"""", INTAKE_ALREADY_REVIEWED_MESSAGE),
        )
        for ((status, json, copy) in mapped) assertEquals(json, copy, intakeErrorMessage(status, detail(json)))
        val unmapped = listOf(
            422 to """{"code":"intake_pending_limit","message":"server text"}""",
            409 to """{"code":"intake_answers_unprocessable","message":"server text"}""",
            409 to """{"code":"something_else","message":"server text"}""",
            422 to """{"code":"history_page_too_large","message":"Choose fewer items per page."}""",
            422 to """[{"loc":["body","expires_in_days"],"msg":"Input should be greater than or equal to 1","input":0}]""",
            422 to """[{"loc":["body","max_uses_extra"],"msg":"x"}]""",
            422 to """[{"loc":"max_uses","msg":"x"}]""",
            400 to """[{"loc":["body","max_uses"],"msg":"x"}]""",
            400 to """"Invalid submission"""",
            409 to """"invalid submission"""",
            404 to """"submission not found"""",
            500 to "null",
        )
        for ((status, json) in unmapped) assertNull("$status $json", intakeErrorMessage(status, detail(json)))
        assertNull(intakeErrorMessage(500, null))
        assertNull(intakeErrorMessage(IllegalStateException("not http")))
    }

    @Test fun theLinkHelpersAreExact() {
        assertFalse(intakeLinkExhausted(9, 10))
        assertTrue(intakeLinkExhausted(10, 10))
        assertTrue(intakeLinkExhausted(150, 150))
        assertTrue(intakeLinkExhausted(151, 150))
        assertEquals("This link can accept up to 1 submission.", maxUsesHint(1))
        assertEquals("This link can accept up to 10 submissions.", maxUsesHint(10))
        assertEquals("This link can accept up to 100 submissions.", maxUsesHint(100))
        assertEquals("Used 3 of 10", usageLine(3, 10))
        assertEquals("Used 150 of 150", usageLine(150, 150))
        assertEquals("Loaded 1 questionnaire", loadedCountLabel(1))
        assertEquals("Loaded 2 questionnaires", loadedCountLabel(2))
    }

    @Test fun theCreateBodyCarriesTheUseLimit() {
        val json = Gson().toJsonTree(IntakeLinkCreate()).asJsonObject
        assertEquals(10, json.get("max_uses").asInt)
        assertEquals(1, Gson().toJsonTree(IntakeLinkCreate(max_uses = 1)).asJsonObject.get("max_uses").asInt)
        val body = intakeLinkCreate("14", true, " relative@example.test ", 25)
        assertEquals(25, body.max_uses)
        assertEquals("relative@example.test", body.recipient_email)
    }

    // TWIN: web IntakeLinkDialog `parseMaxUses` ↔ iOS IntakeAdmissionTests (same vectors).
    @Test fun theUseLimitIsAWholeNumberFromOneToOneHundred() {
        val vectors = listOf(
            "1" to 1, "10" to 10, "100" to 100, " 7 " to 7, "007" to 7,
            "0" to null, "101" to null, "" to null, "  " to null, "1.5" to null, "-1" to null,
            "1e2" to null, "1000" to null, "\u0663" to null, "+5" to null,
        )
        for ((typed, parsed) in vectors) assertEquals(typed, parsed, parseMaxUses(typed))
    }

    // --- SendIntakeLinkDialog --------------------------------------------------------------------

    private fun minted(id: String) =
        """{"id":"$id","member_id":"mem-1","url":"https://example.test/intake/$id","password":"pw-$id","password_protected":true,"expires_at":"2026-10-30T12:00:00Z","created_at":"2026-10-16T12:00:00Z","use_count":0,"max_uses":10}"""

    private fun posted(api: FakeApi) =
        api.requestBodies.filter { it.first == "POST" && it.second == linkPath }.map { JsonParser.parseString(it.third).asJsonObject }

    @Test fun theNormalPathSendsTheDefaultLimit() {
        val api = FakeApi().strict().on(linkPath, "[]").onMethod(linkPath, "POST", minted("link-1"))
        try {
            val repo = api.repository()
            compose.renderScreen { SendIntakeLinkDialog(repo, FAMILY_ID, "mem-1", "Robert", {}) }
            compose.awaitText("Create link")
            // The limit is an advanced option, not a step on the normal path.
            compose.onNodeWithText("Maximum submissions").assertDoesNotExist()
            compose.onNodeWithText("Create link").performClick()
            compose.awaitText("pw-link-1")
            val body = posted(api).single()
            assertEquals(10, body.get("max_uses").asInt)
            assertEquals(14, body.get("expires_in_days").asInt)
            assertTrue(body.get("password_protect").asBoolean)
            api.assertNoUnmatchedRequests()
        } finally { api.stop() }
    }

    @Test fun aLimitOfOneIsSentAndHinted() = customLimit(1)
    @Test fun aLimitOfOneHundredIsSentAndHinted() = customLimit(100)

    private fun customLimit(limit: Int) {
        run {
            val api = FakeApi().strict().on(linkPath, "[]").onMethod(linkPath, "POST", minted("link-$limit"))
            try {
                val repo = api.repository()
                compose.renderScreen { SendIntakeLinkDialog(repo, FAMILY_ID, "mem-1", "Robert", {}) }
                compose.awaitText("Advanced options")
                compose.onNodeWithText("Advanced options").performScrollTo().performClick()
                compose.awaitText(maxUsesHint(10))
                compose.onNodeWithText("Maximum submissions").performTextClearance()
                compose.onNodeWithText("Maximum submissions").performTextInput("$limit")
                compose.awaitText(maxUsesHint(limit))
                compose.onNodeWithText("Create link").performClick()
                compose.awaitText("pw-link-$limit")
                assertEquals(limit, posted(api).single().get("max_uses").asInt)
            } finally { api.stop() }
        }
    }

    @Test fun aLimitOfZeroIsRefusedBeforeSending() = refusedLocally("0")
    @Test fun aLimitOfOneHundredOneIsRefusedBeforeSending() = refusedLocally("101")
    @Test fun aBlankLimitIsRefusedBeforeSending() = refusedLocally("")

    // As on web: an out-of-range limit says so and disables Create; nothing is sent.
    private fun refusedLocally(typed: String) {
        val api = FakeApi().strict().on(linkPath, "[]")
        try {
            val repo = api.repository()
            compose.renderScreen { SendIntakeLinkDialog(repo, FAMILY_ID, "mem-1", "Robert", {}) }
            compose.awaitText("Advanced options")
            compose.onNodeWithText("Email to (optional)").performTextInput("relative@example.test")
            compose.onNodeWithText("Advanced options").performScrollTo().performClick()
            compose.onNodeWithText("Maximum submissions").performTextClearance()
            if (typed.isNotEmpty()) compose.onNodeWithText("Maximum submissions").performTextInput(typed)
            compose.awaitText(INTAKE_MAX_USES_INVALID_MESSAGE)
            compose.onNodeWithText("Create link").assertIsNotEnabled()
            compose.onNodeWithText("Create link").performClick()
            compose.waitForIdle()
            compose.onNodeWithText("relative@example.test").assertExists()
            assertTrue(posted(api).isEmpty())
        } finally { api.stop() }
    }

    @Test fun aServerRefusedLimitKeepsEveryFieldAndShowsNoLink() {
        val api = FakeApi().strict().on(linkPath, "[]").onMethod(
            linkPath, "POST",
            """{"detail":[{"type":"less_than_equal","loc":["body","max_uses"],"msg":"Input should be less than or equal to 100","input":50,"ctx":{"le":100}}]}""",
            statusCode = 422,
        )
        try {
            val repo = api.repository()
            compose.renderScreen { SendIntakeLinkDialog(repo, FAMILY_ID, "mem-1", "Robert", {}) }
            compose.awaitText("Advanced options")
            compose.onNodeWithText("Email to (optional)").performTextInput("relative@example.test")
            compose.onNodeWithText("Advanced options").performScrollTo().performClick()
            compose.onNodeWithText("Maximum submissions").performTextClearance()
            compose.onNodeWithText("Maximum submissions").performTextInput("50")
            compose.onNodeWithText("Create link").performClick()
            compose.awaitText(INTAKE_MAX_USES_INVALID_MESSAGE)
            // Nothing the server said is echoed, nothing is revealed, and every field stays.
            compose.onNodeWithText("Input should be", substring = true).assertDoesNotExist()
            compose.onNodeWithText("New link", substring = true).assertDoesNotExist()
            compose.onNodeWithText("relative@example.test").assertExists()
            compose.onNodeWithText("50").assertExists()
            compose.onNodeWithText("Create link").assertIsEnabled()
            assertEquals(50, posted(api).single().get("max_uses").asInt)
            assertEquals("relative@example.test", posted(api).single().get("recipient_email").asString)
        } finally { api.stop() }
    }

    @Test fun aFailedMintNeverRetriesOnItsOwnAndARetrySendsTheCurrentLimit() {
        val api = FakeApi().strict().on(linkPath, "[]")
        var answer = 500
        api.onMethodResponse(linkPath, "POST") {
            if (answer == 500) MockResponse().setResponseCode(500).setHeader("Content-Type", "application/json").setBody("""{"detail":"Internal error"}""")
            else MockResponse().setResponseCode(201).setHeader("Content-Type", "application/json").setBody(minted("link-2"))
        }
        try {
            val repo = api.repository()
            compose.renderScreen { SendIntakeLinkDialog(repo, FAMILY_ID, "mem-1", "Robert", {}) }
            compose.awaitText("Advanced options")
            compose.onNodeWithText("Advanced options").performScrollTo().performClick()
            compose.onNodeWithText("Maximum submissions").performTextClearance()
            compose.onNodeWithText("Maximum submissions").performTextInput("25")
            compose.onNodeWithText("Create link").performClick()
            compose.awaitUiWithFrames { posted(api).size == 1 && countOfText("Creating…") == 0 }
            compose.onNodeWithText("New link", substring = true).assertDoesNotExist()
            compose.waitForIdle()
            assertEquals(1, posted(api).size)
            answer = 201
            compose.onNodeWithText("Maximum submissions").performTextClearance()
            compose.onNodeWithText("Maximum submissions").performTextInput("30")
            compose.onNodeWithText("Create link").performClick()
            compose.awaitText("pw-link-2")
            assertEquals(listOf(25, 30), posted(api).map { it.get("max_uses").asInt })
        } finally { api.stop() }
    }

    private fun countOfText(text: String) = compose.countOf(text)

    @Test fun anExhaustedLegacyLinkSaysSoAndCreateNewLinkMintsANewOne() {
        val listed = """[{"id":"old-link","member_id":"mem-1","password_protected":false,"expires_at":"2026-10-30T12:00:00Z","created_at":"2026-01-16T12:00:00Z","use_count":150,"max_uses":150}]"""
        val api = FakeApi().strict().on(linkPath, listed).onMethod(linkPath, "POST", minted("new-link"))
        try {
            val repo = api.repository()
            compose.renderScreen { SendIntakeLinkDialog(repo, FAMILY_ID, "mem-1", "Robert", {}) }
            compose.awaitText(INTAKE_LINK_EXHAUSTED_MESSAGE)
            compose.onNodeWithText("Used 150 of 150", substring = true).assertExists()
            // Revoke stays available beside the replacement.
            compose.onNodeWithText("Used 150 of 150 · tap to revoke", substring = true).assertExists()
            compose.onNodeWithText("Create new link").performScrollTo().performClick()
            compose.awaitText("https://example.test/intake/new-link")
            assertEquals(10, posted(api).single().get("max_uses").asInt)
            assertFalse(api.requests.any { it.startsWith("DELETE") })
        } finally { api.stop() }
    }

    @Test fun aLinkWithRoomLeftShowsItsUsageAndNoReplacement() {
        val listed = """[{"id":"link-1","member_id":"mem-1","password_protected":true,"expires_at":"2026-10-30T12:00:00Z","created_at":"2026-10-16T12:00:00Z","use_count":3,"max_uses":10}]"""
        val api = FakeApi().strict().on(linkPath, listed)
        try {
            val repo = api.repository()
            compose.renderScreen { SendIntakeLinkDialog(repo, FAMILY_ID, "mem-1", "Robert", {}) }
            compose.awaitText("Used 3 of 10")
            compose.onNodeWithText(INTAKE_LINK_EXHAUSTED_MESSAGE).assertDoesNotExist()
            compose.onNodeWithText("Create new link").assertDoesNotExist()
        } finally { api.stop() }
    }

    @Test fun aFailedRevokeSaysSoAndKeepsTheLink() {
        val listed = """[{"id":"link-1","member_id":"mem-1","password_protected":true,"expires_at":"2026-10-30T12:00:00Z","created_at":"2026-10-16T12:00:00Z","use_count":3,"max_uses":10}]"""
        val api = FakeApi().strict().on(linkPath, listed)
            .onMethod("$base/intake-links/link-1", "DELETE", "{}", statusCode = 500)
        try {
            val repo = api.repository()
            compose.renderScreen { SendIntakeLinkDialog(repo, FAMILY_ID, "mem-1", "Robert", {}) }
            compose.awaitText("Used 3 of 10")
            compose.onNodeWithText("Used 3 of 10", substring = true).performScrollTo().performClick()
            compose.awaitText(INTAKE_REVOKE_FAILED)
            compose.onNodeWithText("Used 3 of 10", substring = true).assertExists()
            assertEquals(1, api.requests.count { it == "DELETE $base/intake-links/link-1" })
            // The list was not re-read as if the revoke had landed.
            assertEquals(1, api.requests.count { it == "GET $linkPath" })
        } finally { api.stop() }
    }
}
