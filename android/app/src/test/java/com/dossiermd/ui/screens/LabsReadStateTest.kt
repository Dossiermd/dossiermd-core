package com.dossiermd.ui.screens

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.performClick
import com.dossiermd.ui.ActivePerson
import com.dossiermd.ui.KEYED_WRITE_UNKNOWN
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.LabsScreen
import com.dossiermd.ui.awaitText
import com.dossiermd.ui.renderScreen
import com.dossiermd.ui.testSession
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class LabsReadStateTest {
    @get:Rule val compose = createComposeRule()
    private val apis = mutableListOf<FakeApi>()
    private val base = "families/$FAMILY_ID"
    private val roster =
        """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]"""

    // ActivePerson is process-global; another test's switch must not pick this screen's person.
    @Before fun resetPerson() {
        ActivePerson.memberId = null
    }

    @After fun teardown() {
        apis.forEach { it.stop() }
        ActivePerson.memberId = null
    }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun panel(id: String, memberId: String, name: String, notes: String = "") =
        """[{"id":"$id","member_id":"$memberId","panel_type":"other","panel_name":"$name","collected_on":"2026-09-01","fasting":false,"notes":"$notes","results":[]}]"""

    private fun panelWithResult(id: String, name: String, memberId: String = "mem-1") =
        """[{"id":"$id","member_id":"$memberId","panel_type":"other","panel_name":"$name","collected_on":"2026-09-01","fasting":false,"results":[{"id":"result-$id","analyte":"glucose","value":6.2,"unit":"mmol/L","flag":"high"}]}]"""

    private fun awaitAuthorizationRejection() {
        compose.waitUntil(5_000) {
            compose.onAllNodesWithText("Could not load lab results").fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun pullDown() {
        val tagged = compose.onAllNodesWithTag("dossier-pull-to-refresh").fetchSemanticsNodes().isNotEmpty()
        val target = if (tagged) compose.onNodeWithTag("dossier-pull-to-refresh") else compose.onRoot()
        target.performTouchInput {
            swipe(
                start = percentOffset(0.5f, 0.28f),
                end = percentOffset(0.5f, 0.86f),
                durationMillis = 700,
            )
        }
        compose.waitForIdle()
    }

    @Test fun personSwitchClearsOldPanelBeforeDelayedResponse() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("old", "mem-1", "OLD-MAYA-PANEL"),
            )
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-2"),
                panel("new", "mem-2", "NEW-ROBERT-PANEL"),
            )
        val repo = api.repository()
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { LabsScreen(repo, testSession()) }
        compose.awaitText("OLD-MAYA-PANEL")
        // The person is picked with the header's chip, like every person-scoped screen — not a
        // row of people under the title.
        compose.onNodeWithText("All people").assertDoesNotExist()
        compose.onNodeWithText("Robert Ellison").assertDoesNotExist()

        api.on("$base/lab-panels", "[]", bodyDelayMs = 1_500)
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }

        compose.onNodeWithText("OLD-MAYA-PANEL").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading lab results").assertExists()
        compose.awaitText("NEW-ROBERT-PANEL")
        Assert.assertTrue(api.requestUrls.any {
            it.contains("lab-panels") && it.contains("member_id=mem-2")
        })
    }

    @Test fun initialFailureIsNotSuccessfulEmptyAndRetriesOnce() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .on("$base/lab-panels", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("Could not load lab results")

        compose.onNodeWithText("No test results yet", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Nothing has been lost", substring = true).assertExists()
        compose.onAllNodesWithText("Try again").assertCountEquals(1)
        api.on("$base/lab-panels", panel("retry", "mem-1", "RETRIED-PANEL"))
        compose.onNodeWithText("Try again").performClick()

        compose.awaitText("RETRIED-PANEL")
        Assert.assertEquals(2, api.requestUrls.count { it.contains("lab-panels") })
    }

    @Test fun sameScopeTransientRefreshRetainsDatedPanelsButRejectionClears() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("retained", "mem-1", "RETAINED-PANEL", "retained private note"),
            )
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            LabsScreen(repo, testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("RETAINED-PANEL")
        compose.onNodeWithText("RETAINED-PANEL").performClick()
        compose.awaitText("retained private note")

        api.on("$base/lab-panels", "{}", statusCode = 503, bodyDelayMs = 150)
        pullDown()
        compose.waitUntil(5_000) {
            api.requestUrls.count { it.contains("lab-panels") } == 2
        }
        compose.awaitText("Showing results from")
        compose.onAllNodesWithText("RETAINED-PANEL").assertCountEquals(2)
        compose.onNodeWithText("retained private note").assertExists()

        api.on("$base/lab-panels", "{}", statusCode = 403)
        compose.onNodeWithText("Retry").performClick()
        compose.awaitText("Could not load lab results")
        compose.onNodeWithText("RETAINED-PANEL", substring = true).assertDoesNotExist()
        compose.onNodeWithText("retained private note").assertDoesNotExist()
    }

    @Test fun catalogFailureDoesNotBlockPanelRowsOrFallbackLabels() {
        val panels = """[
            {"id":"other","member_id":"mem-1","panel_type":"other","panel_name":"OTHER-PANEL","collected_on":"2026-09-01","fasting":false,"results":[]},
            {"id":"metabolic","member_id":"mem-1","panel_type":"metabolic","panel_name":"METABOLIC-PANEL","collected_on":"2026-09-02","fasting":false,"results":[]}
        ]""".trimIndent()
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", "{}", statusCode = 503)
            .onQuery("$base/lab-panels", mapOf("member_id" to "mem-1"), panels)
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, testSession(), preselectMemberId = "mem-1") }

        compose.awaitText("OTHER-PANEL")
        compose.onNodeWithText("METABOLIC-PANEL").assertExists()
        compose.onNodeWithContentDescription("Panel type, All panel types. Change").performClick()
        compose.onNodeWithText("Other").assertExists()
        compose.onNodeWithText("Metabolic").assertExists()
        compose.onNodeWithText("Could not load lab results").assertDoesNotExist()
    }

    @Test fun accountAndFamilyChangesDisposePanelDetailAndMutationUi() {
        val nextBase = "families/family-2"
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("old", "mem-1", "OLD-ACCOUNT-PANEL"),
            )
        val session = mutableStateOf(testSession())
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, session.value, preselectMemberId = "mem-1") }
        compose.awaitText("OLD-ACCOUNT-PANEL")
        compose.onNodeWithText("Add lab panel").performClick()
        compose.onNodeWithText("Analyte name").performTextInput("ACCOUNT-DRAFT-SECRET")
        compose.onNodeWithText("Value").performTextInput("6.8")
        api.onMethod("$base/lab-panels", "POST", "{}", statusCode = 503)
        val collectedOn = java.time.LocalDate.now().toString()
        compose.onNodeWithText("Save results").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        Assert.assertEquals(
            JsonParser.parseString(
                """{"member_id":"mem-1","panel_type":"custom","panel_name":"Test panel","collected_on":"$collectedOn","fasting":false,"source":"lab_import","results":[{"analyte":"account_draft_secret","value":6.8}]}""",
            ),
            JsonParser.parseString(
                api.requestBodies.single { (method, path, _) ->
                    method == "POST" && path == "$base/lab-panels"
                }.third,
            ),
        )

        api.onQuery(
            "$base/lab-panels",
            mapOf("member_id" to "mem-1"),
            panel("new-account", "mem-1", "NEW-ACCOUNT-PANEL", "new account detail"),
        )
        api.on("$base/lab-panels", "[]", bodyDelayMs = 1_500)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "user-2")) }

        compose.onNodeWithText("ACCOUNT-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
        compose.onNodeWithText("Could not save results. Try again.").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading lab results").assertExists()
        compose.awaitText("NEW-ACCOUNT-PANEL")

        compose.onNodeWithText("NEW-ACCOUNT-PANEL").performClick()
        compose.awaitText("new account detail")
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Delete panel").performClick()
        compose.awaitText("Delete “NEW-ACCOUNT-PANEL”?")

        api.on("$nextBase/members", roster)
            .on("$nextBase/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$nextBase/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("family", "mem-1", "NEW-FAMILY-PANEL"),
            )
            .on("$nextBase/lab-panels", "[]", bodyDelayMs = 1_500)
        compose.runOnIdle { session.value = session.value.copy(activeFamilyId = "family-2") }

        compose.onNodeWithText("NEW-ACCOUNT-PANEL", substring = true).assertDoesNotExist()
        compose.onNodeWithText("new account detail").assertDoesNotExist()
        compose.onNodeWithText("Delete “NEW-ACCOUNT-PANEL”?").assertDoesNotExist()
        compose.onNodeWithText("Could not save results. Try again.").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading lab results").assertExists()
        compose.awaitText("NEW-FAMILY-PANEL")
        Assert.assertTrue(api.requestUrls.any {
            it.contains("families/family-2/lab-panels") && it.contains("member_id=mem-1")
        })
    }

    @Test fun repositoryChangeDisposesMountedDetailAndDeleteBusyState() {
        val apiA = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("old-repo", "mem-1", "OLD-REPOSITORY-PANEL", "repository private detail"),
            )
        val apiB = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("new-repo", "mem-1", "NEW-REPOSITORY-PANEL"),
            )
            .on("$base/lab-panels", "[]", bodyDelayMs = 1_500)
        val repository = mutableStateOf(apiA.repository())
        compose.renderScreen { LabsScreen(repository.value, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("OLD-REPOSITORY-PANEL")
        compose.onNodeWithText("OLD-REPOSITORY-PANEL").performClick()
        compose.awaitText("repository private detail")
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Delete panel").performClick()
        apiA.onMethod("$base/lab-panels/old-repo", "DELETE", "{}", statusCode = 200, bodyDelayMs = 1_500)
        compose.onNodeWithText("Delete").performClick()
        // ConfirmDialog appends an ellipsis to the busy confirm label ("Delete…") rather
        // than leaving a disabled button that still reads the plain "Delete".
        compose.onNodeWithText("Delete…").assertIsNotEnabled()
        compose.waitUntil(5_000) {
            apiA.requests.contains("DELETE $base/lab-panels/old-repo")
        }

        compose.runOnIdle { repository.value = apiB.repository() }
        compose.onNodeWithText("OLD-REPOSITORY-PANEL", substring = true).assertDoesNotExist()
        compose.onNodeWithText("repository private detail").assertDoesNotExist()
        compose.onNodeWithText("Delete “OLD-REPOSITORY-PANEL”?").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading lab results").assertExists()
        compose.awaitText("NEW-REPOSITORY-PANEL")
        Assert.assertTrue(apiA.requestBodies.any { (method, path, body) ->
            method == "DELETE" && path == "$base/lab-panels/old-repo" && body.isEmpty()
        })
    }

    @Test fun roleDemotionDisposesAddDraftAndDeleteConfirmation() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("role", "mem-1", "ROLE-PANEL", "role private detail"),
            )
        val session = mutableStateOf(testSession())
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, session.value, preselectMemberId = "mem-1") }
        compose.awaitText("ROLE-PANEL")
        compose.onNodeWithText("Add lab panel").performClick()
        compose.onNodeWithText("Analyte name").performTextInput("ROLE-DRAFT-SECRET")
        compose.onNodeWithText("Value").performTextInput("7.1")
        api.onMethod("$base/lab-panels", "POST", "{}", bodyDelayMs = 1_500)
        compose.onNodeWithText("Save results").performClick()
        compose.onNodeWithText("Save results").assertIsNotEnabled()
        api.on("$base/lab-panels", "[]", bodyDelayMs = 1_500)
        compose.runOnIdle { session.value = session.value.copy(role = "viewer") }

        compose.onNodeWithText("ROLE-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
        compose.onNodeWithText("Add lab panel").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading lab results").assertExists()
        compose.awaitText("ROLE-PANEL")

        api.on("$base/lab-panels", panel("role", "mem-1", "ROLE-PANEL", "role private detail"))
        compose.runOnIdle { session.value = session.value.copy(role = "owner") }
        compose.awaitText("ROLE-PANEL")
        compose.onNodeWithText("ROLE-PANEL").performClick()
        compose.awaitText("role private detail")
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Delete panel").performClick()
        compose.awaitText("Delete “ROLE-PANEL”?")

        api.on("$base/lab-panels", "[]", bodyDelayMs = 1_500)
        compose.runOnIdle { session.value = session.value.copy(role = "viewer") }

        compose.onNodeWithText("Delete “ROLE-PANEL”?").assertDoesNotExist()
        compose.onNodeWithText("role private detail").assertDoesNotExist()
        compose.onNodeWithText("Add lab panel").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading lab results").assertExists()
        compose.awaitText("ROLE-PANEL")
        compose.onNodeWithContentDescription("Panel options").assertDoesNotExist()
    }

    @Test fun rejectionDisposesRowsAndProtectedUiWithoutReappearanceOnRetry() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("rejected", "mem-1", "REJECTED-PANEL", "rejected private detail"),
            )
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("REJECTED-PANEL")

        api.on("$base/lab-panels", "{}", statusCode = 401, bodyDelayMs = 1_500)
        pullDown()
        compose.waitUntil(5_000) {
            api.requestUrls.count { it.contains("lab-panels") } == 2
        }
        compose.onNodeWithText("Add lab panel").performClick()
        compose.onNodeWithText("Analyte name").performTextInput("REJECTED-DRAFT-SECRET")
        compose.onNodeWithText("REJECTED-DRAFT-SECRET").assertExists()
        compose.awaitText("Could not load lab results")
        compose.onNodeWithText("REJECTED-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
        compose.onNodeWithText("REJECTED-PANEL", substring = true).assertDoesNotExist()

        api.on("$base/lab-panels", panel("rejected", "mem-1", "REJECTED-PANEL", "rejected private detail"))
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("REJECTED-PANEL")
        compose.onNodeWithText("REJECTED-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()

        api.on("$base/lab-panels", "{}", statusCode = 403, bodyDelayMs = 1_500)
        pullDown()
        compose.waitUntil(5_000) {
            api.requestUrls.count { it.contains("lab-panels") } == 4
        }
        compose.onNodeWithText("REJECTED-PANEL").performClick()
        compose.awaitText("rejected private detail")
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Delete panel").performClick()
        compose.awaitText("Delete “REJECTED-PANEL”?")
        compose.awaitText("Could not load lab results")
        compose.onNodeWithText("Delete “REJECTED-PANEL”?").assertDoesNotExist()
        compose.onNodeWithText("rejected private detail").assertDoesNotExist()
        compose.onNodeWithText("REJECTED-PANEL", substring = true).assertDoesNotExist()

        api.on("$base/lab-panels", panel("rejected", "mem-1", "REJECTED-PANEL", "rejected private detail"))
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("REJECTED-PANEL")
        compose.onNodeWithText("Delete “REJECTED-PANEL”?").assertDoesNotExist()
        compose.onNodeWithText("REJECTED-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
        Assert.assertEquals(5, api.requestUrls.count { it.contains("lab-panels") })
    }

    @Test fun post401DisposesDraftRowsAndRetryDoesNotResurrect() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("post-old", "mem-1", "POST-OLD-PANEL"),
            )
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("POST-OLD-PANEL")
        compose.onNodeWithText("Add lab panel").performClick()
        compose.onNodeWithText("Analyte name").performTextInput("POST-DRAFT-SECRET")
        compose.onNodeWithText("Value").performTextInput("8.4")
        api.onMethod("$base/lab-panels", "POST", "{}", statusCode = 401)

        compose.onNodeWithText("Save results").performClick()
        awaitAuthorizationRejection()
        compose.onNodeWithText("POST-OLD-PANEL").assertDoesNotExist()
        compose.onNodeWithText("POST-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
        compose.onNodeWithText("Could not save results. Try again.").assertDoesNotExist()

        api.onQuery(
            "$base/lab-panels",
            mapOf("member_id" to "mem-1"),
            panel("post-new", "mem-1", "POST-RETRY-PANEL"),
        )
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("POST-RETRY-PANEL")
        compose.onNodeWithText("POST-OLD-PANEL").assertDoesNotExist()
        compose.onNodeWithText("POST-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
    }

    @Test fun createMembership403HidesAnotherPersonsPanelsAndTrendUntilAccessRetry() = membershipDenial(false)
    @Test fun editMembership403HidesAnotherPersonsPanelsAndTrendUntilAccessRetry() = membershipDenial(true)

    private fun membershipDenial(edit: Boolean) {
        val method = if (edit) "PATCH" else "POST"
        val path = "$base/lab-panels" + if (edit) "/create-denied" else ""
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery("$base/lab-panels", mapOf("member_id" to "mem-2"),
                panelWithResult("create-denied", "OTHER-PERSON-PANEL", "mem-2"))
            .on("$base/lab-results", """[
                {"id":"result-previous","panel_id":"previous","collected_on":"2026-08-31","value":5.1,"unit":"mmol/L"},
                {"id":"result-create-denied","panel_id":"create-denied","collected_on":"2026-09-01","value":6.2,"unit":"mmol/L"}
            ]""".trimIndent())
            .onMethod(path, method,
                """{"detail":"not a member of this family"}""", statusCode = 403)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            LabsScreen(repo, testSession(), preselectMemberId = "mem-2")
        }
        compose.awaitText("OTHER-PERSON-PANEL")
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasContentDescription("Measurement chart", substring = true)).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Trend").assertExists()
        val readsBefore = api.requests.count { it == "GET $base/lab-panels" }
        if (edit) {
            compose.onNodeWithText("OTHER-PERSON-PANEL").performClick()
            compose.onNodeWithContentDescription("Panel options").performClick()
            compose.onNodeWithText("Edit panel").performClick()
        } else {
            compose.onNodeWithText("Add lab panel").performClick()
            compose.onNodeWithText("Analyte name").performTextInput("DENIED-CREATE-DRAFT")
            compose.onNodeWithText("Value").performTextInput("6.8")
        }
        compose.onNodeWithText("Panel name", substring = false).performTextReplacement("DENIED-PANEL-DRAFT")
        compose.onNodeWithText(if (edit) "Save changes" else "Save results").performClick()

        awaitAuthorizationRejection()
        compose.onNodeWithText("Access to these lab results was rejected.", substring = true).assertExists()
        compose.onNodeWithText("OTHER-PERSON-PANEL").assertDoesNotExist()
        compose.onNodeWithText("Trend").assertDoesNotExist()
        compose.onAllNodes(hasContentDescription("Measurement chart", substring = true)).assertCountEquals(0)
        compose.onNodeWithText("DENIED-CREATE-DRAFT").assertDoesNotExist()
        compose.onNodeWithText("DENIED-PANEL-DRAFT").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
        compose.onNodeWithText("Edit test results").assertDoesNotExist()
        compose.onNodeWithText("Could not save results. Try again.").assertDoesNotExist()
        Assert.assertEquals(readsBefore, api.requests.count { it == "GET $base/lab-panels" })
        val writes = api.requestBodies.filter { it.first == method && it.second == path }
        Assert.assertEquals(1, writes.size)
        if (!edit) Assert.assertEquals("mem-2", JsonParser.parseString(writes.single().third).asJsonObject["member_id"].asString)

        api.on("$base/members", """{"detail":"not a member of this family"}""", statusCode = 403)
        compose.onNodeWithText("Try again").performClick()
        compose.waitUntil(5_000) { api.requests.count { it == "GET $base/members" } == 2 }
        awaitAuthorizationRejection()
        compose.onNodeWithText("OTHER-PERSON-PANEL").assertDoesNotExist()
        compose.onNodeWithText("Trend").assertDoesNotExist()
        Assert.assertEquals(1, api.requestBodies.count { it.first == method && it.second == path })
        api.assertNoUnmatchedRequests()
    }

    @Test fun delete403DisposesDetailDialogRowsAndRetryDoesNotResurrect() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("delete-old", "mem-1", "DELETE-OLD-PANEL", "delete protected note"),
            )
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("DELETE-OLD-PANEL")
        compose.onNodeWithText("DELETE-OLD-PANEL").performClick()
        compose.awaitText("delete protected note")
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Delete panel").performClick()
        api.onMethod("$base/lab-panels/delete-old", "DELETE", "{}", statusCode = 403)

        compose.onNodeWithText("Delete").performClick()
        awaitAuthorizationRejection()
        compose.onNodeWithText("DELETE-OLD-PANEL", substring = true).assertDoesNotExist()
        compose.onNodeWithText("delete protected note").assertDoesNotExist()
        compose.onNodeWithText("Delete “DELETE-OLD-PANEL”?").assertDoesNotExist()
        compose.onNodeWithText("Could not delete this panel. Try again.").assertDoesNotExist()

        api.onQuery(
            "$base/lab-panels",
            mapOf("member_id" to "mem-1"),
            panel("delete-new", "mem-1", "DELETE-RETRY-PANEL"),
        )
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("DELETE-RETRY-PANEL")
        compose.onNodeWithText("delete protected note").assertDoesNotExist()
        compose.onNodeWithText("Delete “DELETE-OLD-PANEL”?").assertDoesNotExist()
    }

    @Test fun delayedRoster401DisposesMountedDraftAndRetryStartsClean() {
        val api = newApi()
            .on("$base/members", roster, statusCode = 401, bodyDelayMs = 2_500)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("roster-old", "mem-1", "ROSTER-OLD-PANEL"),
            )
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("ROSTER-OLD-PANEL")
        compose.onNodeWithText("Add lab panel").performClick()
        compose.onNodeWithText("Analyte name").performTextInput("ROSTER-DRAFT-SECRET")

        awaitAuthorizationRejection()
        compose.onNodeWithText("ROSTER-OLD-PANEL").assertDoesNotExist()
        compose.onNodeWithText("ROSTER-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()

        api.on("$base/members", roster)
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("roster-new", "mem-1", "ROSTER-RETRY-PANEL"),
            )
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("ROSTER-RETRY-PANEL")
        compose.onNodeWithText("ROSTER-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
    }

    @Test fun delayedCatalog403DisposesProtectedUiAndCancelsInFlightPanelSuccess() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""", statusCode = 403, bodyDelayMs = 2_500)
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("catalog-old", "mem-1", "CATALOG-OLD-PANEL"),
            )
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("CATALOG-OLD-PANEL")
        api.on("$base/lab-panels", "[]", bodyDelayMs = 4_000)
        pullDown()
        compose.waitUntil(5_000) {
            api.requestUrls.count { it.contains("lab-panels") } == 2
        }
        compose.onNodeWithText("Add lab panel").performClick()
        compose.onNodeWithText("Analyte name").performTextInput("CATALOG-DRAFT-SECRET")

        awaitAuthorizationRejection()
        compose.onNodeWithText("CATALOG-OLD-PANEL").assertDoesNotExist()
        compose.onNodeWithText("CATALOG-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
        val afterPanelWouldHaveReturned = System.nanoTime() + 2_500_000_000L
        compose.waitUntil(4_000) { System.nanoTime() >= afterPanelWouldHaveReturned }
        compose.onNodeWithText("Could not load lab results").assertExists()
        compose.onNodeWithText("CATALOG-OLD-PANEL").assertDoesNotExist()

        api.on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .on("$base/lab-panels", "[]")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panel("catalog-new", "mem-1", "CATALOG-RETRY-PANEL"),
            )
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("CATALOG-RETRY-PANEL")
        compose.onNodeWithText("CATALOG-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Record test results").assertDoesNotExist()
    }

    @Test fun delayedTrend401DisposesDetailDialogAndRetryStartsClean() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panelWithResult("trend-old", "TREND-OLD-PANEL"),
            )
            .on("$base/lab-results", "[]", statusCode = 401, bodyDelayMs = 2_500)
            .onQuery(
                "$base/lab-results",
                mapOf("member_id" to "mem-1", "analyte" to "glucose"),
                """[{"id":"trend-old-1","panel_id":"trend-old","collected_on":"2026-09-01","value":6.2,"unit":"mmol/L"}]""",
            )
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            LabsScreen(repo, testSession(), preselectMemberId = "mem-1")
        }
        compose.awaitText("TREND-OLD-PANEL")
        compose.onNodeWithText("TREND-OLD-PANEL").performClick()
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Delete panel").performClick()

        awaitAuthorizationRejection()
        compose.onNodeWithText("TREND-OLD-PANEL", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Delete “TREND-OLD-PANEL”?").assertDoesNotExist()
        compose.onNodeWithText("Could not load this trend.").assertDoesNotExist()

        api.on("$base/lab-results", "[]")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panelWithResult("trend-new", "TREND-RETRY-PANEL"),
            )
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("TREND-RETRY-PANEL")
        compose.onNodeWithText("Delete “TREND-OLD-PANEL”?").assertDoesNotExist()
        compose.onNodeWithText("TREND-OLD-PANEL", substring = true).assertDoesNotExist()
    }
    @Test fun compactDetailTrend403DisposesDetailDialogAndRetryStartsClean() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/lab-catalog", """{"panels":[],"analytes":[]}""")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panelWithResult("detail-trend-old", "DETAIL-TREND-OLD-PANEL"),
            )
            .on("$base/lab-results", "[]", statusCode = 403, bodyDelayMs = 2_500)
            .onQuery(
                "$base/lab-results",
                mapOf("member_id" to "mem-1", "analyte" to "glucose"),
                """[{"id":"detail-trend-old-1","panel_id":"detail-trend-old","collected_on":"2026-09-01","value":6.2,"unit":"mmol/L"}]""",
            )
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("DETAIL-TREND-OLD-PANEL")
        compose.waitUntil(5_000) {
            api.requestUrls.count { it.contains("lab-results") } >= 1
        }
        compose.onNodeWithText("DETAIL-TREND-OLD-PANEL").performClick()
        compose.onNodeWithText("Trends").performClick()
        compose.waitUntil(5_000) {
            api.requestUrls.count { it.contains("lab-results") } >= 2
        }
        compose.onNodeWithContentDescription("Panel options").performClick()
        compose.onNodeWithText("Delete panel").performClick()
        compose.awaitText("Delete “DETAIL-TREND-OLD-PANEL”?")

        compose.waitUntil(5_000) {
            compose.onAllNodesWithText("Could not load lab results").fetchSemanticsNodes().isNotEmpty() ||
                compose.onAllNodesWithText("Could not load this trend.").fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Could not load lab results").assertExists()
        compose.onNodeWithText("DETAIL-TREND-OLD-PANEL", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Delete “DETAIL-TREND-OLD-PANEL”?").assertDoesNotExist()
        compose.onNodeWithText("Could not load this trend.").assertDoesNotExist()

        api.on("$base/lab-results", "[]")
            .onQuery(
                "$base/lab-panels",
                mapOf("member_id" to "mem-1"),
                panelWithResult("detail-trend-new", "DETAIL-TREND-RETRY-PANEL"),
            )
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("DETAIL-TREND-RETRY-PANEL")
        compose.onNodeWithText("DETAIL-TREND-OLD-PANEL", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Delete “DETAIL-TREND-OLD-PANEL”?").assertDoesNotExist()
        compose.onNodeWithText("Could not load this trend.").assertDoesNotExist()
    }

}
