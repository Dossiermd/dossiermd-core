package com.dossiermd.ui

import android.view.MotionEvent
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import okhttp3.mockwebserver.MockResponse
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowDialog
import retrofit2.HttpException
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class LabPanelWriteRetryTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val release = CountDownLatch(1)
    private val panel = LabPanelOut("panel", "mem-1", panel_type = "other", panel_name = "Synthetic panel",
        collected_on = "2026-10-01", lab_name = "Synthetic lab", notes = "Synthetic notes",
        results = listOf(LabResultOut("result", "synthetic", value = 1.0)))

    @Before fun setup() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
        val member = MemberDto("mem-1", "Robin", is_self = true, user_id = "user-1")
        api = FakeApi().withEmptyAssessments()
            .on("$base/members", gson.toJson(listOf(member)))
            .on("$base/members/mem-1", gson.toJson(member))
            .on("$base/relationships", "[]")
            .on("$base/lab-panels", gson.toJson(listOf(panel)))
            .on("$base/lab-catalog", gson.toJson(LabCatalog()))
    }
    @After fun cleanup() { release.countDown(); api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    @Test fun createResourceRefusalStaysInTheForm() = createRefusal(403, "Resource unavailable", false)
    @Test fun createMembershipRefusalReachesTheAuthorizationOwner() = createRefusal(403, "not a member of this family", true)
    @Test fun createSessionRefusalReachesTheAuthorizationOwner() = createRefusal(401, "Session rejected", true)
    private fun createRefusal(status: Int, detail: String, reject: Boolean) {
        api.onMethod("$base/lab-panels", "POST", gson.toJson(mapOf("detail" to detail)), status)
        var rejected = false
        val repo = api.repository()
        compose.renderScreen {
            PersistedLabPanelDialog(repo, FAMILY_ID, "mem-1", LabCatalog(), onDismiss = {}, onSaved = {},
                onFailure = { rejected = true }, session = testSession())
        }
        compose.awaitText("Analyte name")
        compose.onNodeWithText("Analyte name").performTextInput("Synthetic marker")
        compose.onNodeWithText("Value", substring = false).performTextInput("6.2")
        compose.onNodeWithText("Save results").performClick()
        compose.awaitText("Retry")
        compose.runOnIdle { assertEquals(reject, rejected) }
        compose.onNodeWithText("Synthetic marker").assertExists()
        assertEquals(1, api.createKeys("$base/lab-panels").size)
    }

    @Test fun aRefusedCreateThatIsDiscardedReopensAsAFreshEntry() {
        api.onMethod("$base/lab-panels", "POST", gson.toJson(mapOf("detail" to "Check the value")), 422)
        val repo = api.repository()
        compose.renderScreen {
            val visible = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(true) }
            androidx.compose.material3.Button(onClick = { visible.value = true }) { androidx.compose.material3.Text("Add lab panel") }
            PersistedLabPanelDialog(repo, FAMILY_ID, "mem-1", LabCatalog(), visible = visible.value,
                onDismiss = { visible.value = false }, onSaved = {}, session = testSession())
        }
        compose.awaitText("Analyte name")
        compose.onNodeWithText("Analyte name").performTextInput("Wrong analyte")
        compose.onNodeWithText("Value", substring = false).performTextInput("6.2")
        compose.onNodeWithText("Save results").performClick()
        compose.awaitText("Check the value")
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Discard").performClick()
        compose.onNodeWithText("Add lab panel").performClick()
        compose.awaitText("Analyte name")
        compose.onNodeWithText("Wrong analyte").assertDoesNotExist()
        compose.onNodeWithText("Check the value").assertDoesNotExist()
        // An added row is a change too.
        compose.onNodeWithText("Add analyte").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Discard your changes?").assertExists()
    }

    // TWIN: iOS CreateFormWriteRetryTests.testClinicalLabSuccessReopensAsAFreshEntry / web AddLabPanelDialog.test.tsx.
    @Test fun acknowledgedCreateReopensWithFreshFieldsAndANewKey() {
        api.onMethod("$base/lab-panels", "POST", gson.toJson(panel), 201)
        val repo = api.repository()
        compose.renderScreen {
            val visible = androidx.compose.runtime.remember { androidx.compose.runtime.mutableStateOf(false) }
            androidx.compose.material3.Button(onClick = { visible.value = true }) { androidx.compose.material3.Text("Add lab panel") }
            PersistedLabPanelDialog(repo, FAMILY_ID, "mem-1", LabCatalog(), visible = visible.value,
                onDismiss = { visible.value = false }, onSaved = { visible.value = false }, session = testSession())
        }
        compose.onNodeWithText("Add lab panel").performClick()
        compose.awaitText("Analyte name")
        compose.onNodeWithText("Analyte name").performTextInput("Completed analyte")
        compose.onNodeWithText("Value", substring = false).performTextInput("6.2")
        compose.onNodeWithText("Panel name", substring = false).performTextReplacement("Completed panel")
        compose.onNodeWithContentDescription("Keep private").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Fasting sample").performScrollTo().performClick()
        compose.onNodeWithText("Lab / provider (optional)").performScrollTo().performTextInput("Completed lab")
        compose.onNodeWithText("Notes (optional)").performScrollTo().performTextInput("Completed notes")
        compose.onNodeWithText("Save results").performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Record test results").fetchSemanticsNodes().isEmpty() }
        compose.onNodeWithText("Add lab panel").performClick()
        compose.awaitText("Analyte name")
        compose.onNode(hasText("Analyte name") and hasSetTextAction()).assert(hasText("Completed analyte").not())
        compose.onNode(hasText("Panel name") and hasSetTextAction()).assert(hasText("Completed panel").not())
        compose.onNodeWithText("Save results").assertIsNotEnabled()
        compose.onNodeWithText("Analyte name").performTextInput("Fresh analyte")
        compose.onNodeWithText("Value", substring = false).performTextInput("7.5")
        compose.onNodeWithText("Save results").performClick()
        compose.waitUntil(10_000) { api.createKeys("$base/lab-panels").size == 2 }
        val keys = api.createKeys("$base/lab-panels")
        assertNotEquals(keys[0], keys[1])
        val bodies = api.requestBodies.filter { it.first == "POST" && it.second == "$base/lab-panels" }
        val fresh = gson.fromJson(bodies.last().third, LabPanelCreate::class.java)
        assertEquals(today(), fresh.collected_on)
        // The first entry flipped "Keep private"; the fresh one didn't, so it leaves the flag to the
        // unit's "Private by default" (TWIN: web AddLabPanelDialog.test.tsx).
        assertEquals(true, gson.fromJson(bodies.first().third, LabPanelCreate::class.java).exclude_from_processing)
        assertNull(fresh.exclude_from_processing)
        assertFalse(fresh.fasting)
        assertNull(fresh.notes); assertNull(fresh.lab_name)
        assertEquals(1, fresh.results.size)
        assertEquals("fresh_analyte", fresh.results.single().analyte)
        assertEquals(7.5, fresh.results.single().value!!, 0.0)
    }

    @Test fun labsEditHoldsTheDraftThroughDismissalFailureAndRetry() = heldFailureRetry(false, false)
    @Test fun personEditHoldsTheDraftThroughDismissalFailureAndRetry() = heldFailureRetry(true, false)
    @Test fun labsCreateHoldsTheDraftAndRetryKey() = heldFailureRetry(false, true)
    @Test fun personCreateHoldsTheDraftAndRetryKey() = heldFailureRetry(true, true)

    @Test fun personCreateShowsTheJson422Reason() = heldFailureRetry(true, true, 422,
        "each analyte may appear only once per panel", "each analyte may appear only once per panel")
    @Test fun labsEditShowsTheJson422Reason() = heldFailureRetry(false, false, 422,
        "each analyte may appear only once per panel", "each analyte may appear only once per panel")
    @Test fun labsCreateReadOnlyRefusalKeepsTheDraftAndScreen() = readOnlyRetry(false, true)
    @Test fun labsEditReadOnlyRefusalKeepsTheDraftAndScreen() = readOnlyRetry(false, false)
    @Test fun personCreateReadOnlyRefusalKeepsTheDraftAndScreen() = readOnlyRetry(true, true)
    @Test fun personEditReadOnlyRefusalKeepsTheDraftAndScreen() = readOnlyRetry(true, false)

    private fun readOnlyRetry(person: Boolean, create: Boolean) = heldFailureRetry(person, create, 403,
        "read-only access — needs member role or higher", VIEW_ONLY_MESSAGE)

    @Test fun createValidationRefusalStaysInTheFormAndKeepsDraft() = typedFailure(false)
    @Test fun editFailureNotifiesCallerBeforeMappingAndKeepsDraft() = typedFailure(true)

    @Test fun personCreateMembership403HidesTheWholeProfileAndDraft() = personMembershipDenial(false)
    @Test fun personEditMembership403HidesTheWholeProfileAndDraft() = personMembershipDenial(true)

    @Test fun json4xxDetailsSurviveWhileOtherFailuresUseSafeCopy() {
        val fallback = "Could not save results. Try again."
        fun http(status: Int, body: String, type: String = "application/json") =
            HttpException(retrofit2.Response.error<Any>(status, body.toResponseBody(type.toMediaType())))
        for (status in listOf(400, 404, 409, 422)) {
            assertEquals("Synthetic refusal", labPanelWriteError(http(status,
                """{"detail":"Synthetic refusal"}"""), fallback))
        }
        assertEquals(VIEW_ONLY_MESSAGE, labPanelWriteError(http(403,
            """{"detail":"read-only access — needs member role or higher"}"""), fallback))
        assertEquals(OFFLINE_WRITE_MESSAGE, labPanelWriteError(java.net.SocketException("Raw socket error"), fallback))
        for (failure in listOf(http(503, """{"detail":"Raw server error"}"""),
            http(422, "{}"), http(422, "{broken"), http(422, """{"detail":"   "}"""),
            http(422, "Raw proxy response", "text/html"), IllegalArgumentException("Raw encoding error"),
            IllegalArgumentException("Raw wrapper error", http(422, """{"detail":"Synthetic refusal"}""")))) {
            assertEquals(fallback, labPanelWriteError(failure, fallback))
        }
    }

    private fun personMembershipDenial(edit: Boolean) {
        val method = if (edit) "PATCH" else "POST"
        val path = "$base/lab-panels" + if (edit) "/panel" else ""
        val member = MemberDto("mem-2", "OTHER-PERSON-PROFILE")
        val protectedPanel = panel.copy(member_id = member.id, panel_name = "OTHER-PERSON-PANEL",
            notes = "Protected synthetic note")
        api.on("$base/members", gson.toJson(listOf(member)))
            .on("$base/members/${member.id}", gson.toJson(member))
            .on("$base/lab-panels", gson.toJson(listOf(protectedPanel)))
            .on("$base/lab-results", """[
                {"id":"result-previous","panel_id":"previous","collected_on":"2026-09-30","value":0.8},
                {"id":"result-panel","panel_id":"panel","collected_on":"2026-10-01","value":1.0}
            ]""".trimIndent())
            .onMethod(path, method, """{"detail":"not a member of this family"}""", statusCode = 403)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            PersonScreen(vm, testSession(), member.id, {}, showHouseholdRail = false)
        }
        compose.waitForIdle()
        compose.awaitText(member.display_name)
        compose.onNode(hasText("Labs", substring = false) and isSelectable()).performClick()
        compose.awaitText(protectedPanel.panel_name)
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasContentDescription("Measurement chart", substring = true)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText(protectedPanel.notes!!).assertExists()
        val readsBefore = api.requests.count { it == "GET $base/lab-panels" }
        if (edit) {
            compose.onNodeWithContentDescription("Edit panel").performScrollTo().performClick()
        } else {
            compose.onNodeWithText("Add lab panel").performScrollTo().performClick()
            compose.onNodeWithText("Analyte name").performTextInput("Denied synthetic analyte")
            compose.onNodeWithText("Value", substring = false).performTextInput("2")
        }
        compose.onNodeWithText("Panel name", substring = false).performTextReplacement("DENIED-PERSON-DRAFT")
        compose.onNodeWithText(if (edit) "Save changes" else "Save results").performClick()
        compose.awaitText("Could not load this person")
        compose.onNodeWithText("Access to this profile was rejected.", substring = true).assertExists()
        for (text in listOf(member.display_name, protectedPanel.panel_name, protectedPanel.notes!!,
            "DENIED-PERSON-DRAFT", "Trend", "Record test results", "Edit test results", "Log manually")) {
            compose.onNodeWithText(text).assertDoesNotExist()
        }
        compose.onNode(hasText("Labs", substring = false) and isSelectable()).assertDoesNotExist()
        compose.onAllNodes(hasContentDescription("Measurement chart", substring = true)).assertCountEquals(0)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Could not save results. Try again.").assertDoesNotExist()
        assertEquals(readsBefore, api.requests.count { it == "GET $base/lab-panels" })
        assertEquals(1, api.requestBodies.count { it.first == method && it.second == path })

        api.on("$base/lab-panels", gson.toJson(listOf(protectedPanel.copy(panel_name = "RESTORED-PERSON-PANEL"))))
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(member.display_name)
        compose.onNode(hasText("Labs", substring = false) and isSelectable()).performClick()
        compose.awaitText("RESTORED-PERSON-PANEL")
        compose.onNodeWithText("DENIED-PERSON-DRAFT").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
        compose.onNodeWithText("Edit test results").assertDoesNotExist()
        assertEquals(1, api.requestBodies.count { it.first == method && it.second == path })
    }

    private fun typedFailure(edit: Boolean) {
        val method = if (edit) "PATCH" else "POST"
        val path = "$base/lab-panels" + if (edit) "/panel" else ""
        val body = """{"detail":"Synthetic validation refusal"}"""
        api.onMethod(path, method, body, statusCode = 422)
        var notified: Throwable? = null
        var notifiedBody: String? = null
        var notifications = 0
        var saved = 0
        val repo = api.repository()
        compose.renderScreen {
            PersistedLabPanelDialog(repo, FAMILY_ID, "mem-1", LabCatalog(),
                panel = if (edit) panel else null,
                onDismiss = {}, onSaved = { saved++ },
                onFailure = {
                    notifications++
                    notified = it
                    // The mapper consumes the body; the caller must see the typed failure first.
                    notifiedBody = (it as HttpException).response()?.errorBody()?.source()?.peek()?.use { source -> source.readUtf8() }
                },
                session = testSession(),
            )
        }
        compose.awaitText(if (edit) "Edit test results" else "Record test results")
        if (!edit) {
            compose.onNodeWithText("Analyte name").performTextInput("Retained analyte")
            compose.onNodeWithText("Value", substring = false).performTextInput("2")
        }
        compose.onNodeWithText("Panel name", substring = false).performTextReplacement("Retained panel")
        compose.onNodeWithText(if (edit) "Save changes" else "Save results").performClick()
        compose.awaitText("Synthetic validation refusal")
        if (edit) {
            assertEquals(422, (notified as HttpException).code())
            assertEquals(body, notifiedBody)
            assertEquals(1, notifications)
        } else {
            assertEquals(0, notifications)
            assertEquals(null, notified)
            assertEquals(null, notifiedBody)
        }
        assertEquals(0, saved)
        compose.onNodeWithText("Retained panel").assertExists()
        compose.onNodeWithText("Cancel", substring = false).assertIsEnabled()
        compose.onNodeWithText("Could not save results. Try again.").assertDoesNotExist()
    }

    private fun heldFailureRetry(person: Boolean, create: Boolean, firstStatus: Int = 503,
        detail: String = "Synthetic server failure", failureCopy: String = "Could not save results. Try again.") {
        val method = if (create) "POST" else "PATCH"
        val path = "$base/lab-panels" + if (create) "" else "/panel"
        val attempts = AtomicInteger()
        api.onMethodResponse(path, method) {
            val first = attempts.incrementAndGet() == 1
            if (first) release.await(15, TimeUnit.SECONDS)
            MockResponse().setHeader("Content-Type", "application/json")
                .setResponseCode(if (first) firstStatus else 200)
                .setBody(if (first) gson.toJson(mapOf("detail" to detail)) else gson.toJson(panel))
        }
        val repo = api.repository()
        val vm = if (person) testViewModel(repo) else null
        compose.renderScreen {
            if (person) PersonScreen(vm!!, testSession(), "mem-1", {}, showHouseholdRail = false)
            else LabsScreen(repo, testSession())
        }
        compose.waitForIdle()
        if (person) {
            compose.awaitText("Log manually")
            compose.onNode(hasText("Labs", substring = false) and isSelectable()).performClick()
        }
        compose.awaitText("Synthetic panel")
        if (create) {
            compose.onNodeWithText("Add lab panel").performScrollTo().performClick()
            compose.onNodeWithText("Analyte name").performTextInput("Synthetic analyte")
            compose.onNodeWithText("Value", substring = false).performTextInput("2")
        } else if (person) {
            compose.onNodeWithContentDescription("Edit panel").performScrollTo().performClick()
        } else {
            compose.onNodeWithText("Synthetic panel").performClick()
            compose.onNodeWithContentDescription("Panel options").performClick()
            compose.onNodeWithText("Edit panel").performClick()
        }
        val title = if (create) "Record test results" else "Edit test results"
        val save = if (create) "Save results" else "Save changes"
        compose.awaitText(title)
        compose.onNodeWithText("Panel name", substring = false).performTextReplacement("Retained synthetic panel")
        compose.onNodeWithText("Lab / provider (optional)").performScrollTo().performTextReplacement("")
        compose.onNodeWithText("Notes (optional)").performScrollTo().performTextReplacement("Retained synthetic notes")
        val readsBefore = api.requests.count { it == "GET $base/lab-panels" }
        compose.onNodeWithText(save).performClick()
        compose.waitUntil(10_000) { api.requestBodies.any { it.first == method && it.second == path } }
        compose.onNodeWithText(save).assertIsNotEnabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
        val dialog = requireNotNull(ShadowDialog.getLatestDialog())
        compose.runOnIdle {
            dialog.onBackPressed()
            val outside = MotionEvent.obtain(0, 0, MotionEvent.ACTION_DOWN, -20f, -20f, 0)
            try { dialog.onTouchEvent(outside) } finally { outside.recycle() }
        }
        compose.onNodeWithText(title).assertExists()
        assertEquals(readsBefore, api.requests.count { it == "GET $base/lab-panels" })
        release.countDown()
        val expectedFailure = if (create && firstStatus >= 500) KEYED_WRITE_UNKNOWN else failureCopy
        compose.awaitText(expectedFailure)
        compose.onNodeWithText(expectedFailure).assertIsDisplayed()
        compose.onNodeWithText(title).assertExists()
        compose.onNodeWithText("Could not load this person").assertDoesNotExist()
        compose.onNodeWithText("Could not load lab results").assertDoesNotExist()
        compose.onNodeWithText("Retained synthetic notes").assertExists()
        assertEquals(readsBefore, api.requests.count { it == "GET $base/lab-panels" })
        compose.onNodeWithText("Cancel", substring = false).assertIsEnabled()
        // A 422 unlocks the form, so its own button sends it again; Retry is for a locked attempt.
        compose.onNodeWithText(if (create && firstStatus != 422) "Retry" else save).assertIsEnabled().performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText(title).fetchSemanticsNodes().isEmpty() }
        compose.waitUntil(10_000) { api.requests.count { it == "GET $base/lab-panels" } > readsBefore }
        val writes = api.requestBodies.filter { it.first == method && it.second == path }
        assertEquals(2, writes.size)
        assertEquals(writes[0].third, writes[1].third)
        assertTrue(writes[0].third.contains("Retained synthetic panel"))
        assertTrue(writes[0].third.contains("Retained synthetic notes"))
        if (create) api.assertOneCreateKey(path)
    }
}
