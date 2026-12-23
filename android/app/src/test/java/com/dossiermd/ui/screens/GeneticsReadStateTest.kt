package com.dossiermd.ui.screens

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.performClick
import com.dossiermd.ui.ActivePerson
import com.dossiermd.ui.FAMILY_ID
import com.dossiermd.ui.FakeApi
import com.dossiermd.ui.GeneticsScreen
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
class GeneticsReadStateTest {
    @get:Rule val compose = createComposeRule()
    private val apis = mutableListOf<FakeApi>()
    private val base = "families/$FAMILY_ID"
    private val roster =
        """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]"""

    @Before fun setup() {
        ActivePerson.memberId = null
    }

    @After fun teardown() {
        ActivePerson.memberId = null
        apis.forEach { it.stop() }
    }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun variant(id: String, memberId: String, gene: String, notes: String = "") =
        """[{"id":"$id","member_id":"$memberId","gene":"$gene","notes":"$notes","exclude_from_processing":true}]"""

    @Test fun personSwitchClearsOldTier2BeforeDelayedResponse() {
        val api = newApi()
            .on(base + "/members", roster)
            .onQuery(
                base + "/genetic-variants",
                mapOf("member_id" to "mem-1"),
                """[{"id":"old","member_id":"mem-1","gene":"OLD-BRCA","notes":"old private note","exclude_from_processing":true}]""",
            )
            .onQuery(
                base + "/genetic-variants",
                mapOf("member_id" to "mem-2"),
                """[{"id":"new","member_id":"mem-2","gene":"NEW-MSH2","exclude_from_processing":true}]""",
            )
        val repo = api.repository()
        try {
            ActivePerson.memberId = "mem-1"
            compose.renderScreen { GeneticsScreen(repo, testSession()) }
            compose.awaitText("OLD-BRCA")
            api.on(base + "/genetic-variants", "[]", bodyDelayMs = 1_500)
            compose.onNodeWithContentDescription("Showing Maya Ellison. Switch person").performClick()
            compose.onNodeWithText("Robert Ellison").performClick()
            compose.onNodeWithText("OLD-BRCA", substring = true).assertDoesNotExist()
            compose.onNodeWithText("old private note").assertDoesNotExist()
            compose.onNodeWithContentDescription("Loading genetic variants").assertExists()
            compose.awaitText("NEW-MSH2")
            Assert.assertTrue(api.requestUrls.any {
                it.contains("genetic-variants") && it.contains("member_id=mem-2")
            })
        } finally {
            ActivePerson.memberId = null
        }
    }

    @Test fun accountSwitchWithSameFamilyAndMemberClearsOldTier2() {
        val api = newApi()
            .on("$base/members", roster)
            .onQuery("$base/genetic-variants", mapOf("member_id" to "mem-1"),
                variant("old-account", "mem-1", "OLD-ACCOUNT", "account private note"))
        val repo = api.repository()
        val session = mutableStateOf(testSession())
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { GeneticsScreen(repo, session.value) }
        compose.awaitText("OLD-ACCOUNT")

        api.onQuery("$base/genetic-variants", mapOf("member_id" to "mem-1"),
            variant("new-account", "mem-1", "NEW-ACCOUNT"))
        api.on("$base/members", roster, bodyDelayMs = 1_500)
        api.on("$base/genetic-variants", "[]", bodyDelayMs = 1_500)
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "user-2")) }

        compose.onNodeWithText("OLD-ACCOUNT", substring = true).assertDoesNotExist()
        compose.onNodeWithText("account private note").assertDoesNotExist()
        compose.onNodeWithText("Add variant").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading people").assertExists()
        compose.awaitText("NEW-ACCOUNT")
    }

    @Test fun familySwitchClearsOldTier2AndUsesNewPath() {
        val nextBase = "families/family-2"
        val api = newApi()
            .on("$base/members", roster)
            .onQuery("$base/genetic-variants", mapOf("member_id" to "mem-1"),
                variant("old-family", "mem-1", "OLD-FAMILY", "family private note"))
            .on(nextBase + "/members", roster, bodyDelayMs = 1_500)
            .onQuery(nextBase + "/genetic-variants", mapOf("member_id" to "mem-1"),
                variant("new-family", "mem-1", "NEW-FAMILY"))
            .on(nextBase + "/genetic-variants", "[]", bodyDelayMs = 1_500)
        val repo = api.repository()
        val session = mutableStateOf(testSession())
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { GeneticsScreen(repo, session.value) }
        compose.awaitText("OLD-FAMILY")

        compose.runOnIdle { session.value = session.value.copy(activeFamilyId = "family-2") }

        compose.onNodeWithText("OLD-FAMILY", substring = true).assertDoesNotExist()
        compose.onNodeWithText("family private note").assertDoesNotExist()
        compose.onNodeWithText("Add variant").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading people").assertExists()
        compose.awaitText("NEW-FAMILY")
        Assert.assertTrue(api.requestUrls.any {
            it.contains("families/family-2/genetic-variants") && it.contains("member_id=mem-1")
        })
    }

    @Test fun personSwitchDisposesSelectedDetailsAndEditDraft() {
        val api = newApi()
            .on("$base/members", roster)
            .onQuery("$base/genetic-variants", mapOf("member_id" to "mem-1"),
                variant("old", "mem-1", "OLD-DETAIL", "old selected detail"))
            .onQuery("$base/genetic-variants", mapOf("member_id" to "mem-2"),
                variant("new", "mem-2", "NEW-DETAIL"))
        val repo = api.repository()
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { GeneticsScreen(repo, testSession()) }
        compose.awaitText("OLD-DETAIL")
        compose.onNodeWithText("OLD-DETAIL").performClick()
        compose.onNodeWithContentDescription("Edit OLD-DETAIL").performClick()
        compose.onNodeWithText("Gene").performTextReplacement("OLD-DRAFT-GENE")
        api.onMethod("$base/genetic-variants/old", "PATCH", "{}", statusCode = 503)
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Could not save this variant. Your details are still here.")

        api.on("$base/genetic-variants", "[]", bodyDelayMs = 1_500)
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }

        compose.onNodeWithText("OLD-DETAIL", substring = true).assertDoesNotExist()
        compose.onNodeWithText("old selected detail").assertDoesNotExist()
        compose.onNodeWithText("OLD-DRAFT-GENE").assertDoesNotExist()
        compose.onNodeWithText("Could not save this variant. Your details are still here.").assertDoesNotExist()
        compose.onNodeWithText("Edit variant").assertDoesNotExist()
        compose.onNodeWithText("Save changes").assertDoesNotExist()
        compose.onNodeWithContentDescription("Edit OLD-DETAIL").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading genetic variants").assertExists()
        compose.awaitText("NEW-DETAIL")
    }

    @Test fun identitySwitchDisposesAddAndRemoveDialogs() {
        val api = newApi()
            .on("$base/members", roster)
            .onQuery("$base/genetic-variants", mapOf("member_id" to "mem-1"),
                variant("old", "mem-1", "OLD-DIALOG"))
            .onQuery("$base/genetic-variants", mapOf("member_id" to "mem-2"),
                variant("new", "mem-2", "NEW-DIALOG"))
        val repo = api.repository()
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { GeneticsScreen(repo, testSession()) }
        compose.awaitText("OLD-DIALOG")
        compose.onNodeWithText("Add variant").performClick()
        compose.onNodeWithText("Gene").performTextInput("ADD-DRAFT-SECRET")

        api.on("$base/genetic-variants", "[]", bodyDelayMs = 1_500)
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }

        compose.onNodeWithText("ADD-DRAFT-SECRET").assertDoesNotExist()
        compose.onNodeWithText("Add a variant").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading genetic variants").assertExists()
        compose.awaitText("NEW-DIALOG")

        compose.onNodeWithText("NEW-DIALOG").performClick()
        compose.onNodeWithContentDescription("Remove NEW-DIALOG").performClick()
        compose.onNodeWithText("Remove this variant?").assertExists()
        api.on("$base/genetic-variants", "[]", bodyDelayMs = 1_500)
        compose.runOnIdle { ActivePerson.memberId = "mem-1" }

        compose.onNodeWithText("Remove this variant?").assertDoesNotExist()
        compose.onNodeWithText("The NEW-DIALOG variant will be removed.").assertDoesNotExist()
        compose.onNodeWithText("NEW-DIALOG", substring = true).assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading genetic variants").assertExists()
        compose.awaitText("OLD-DIALOG")
    }

    @Test fun initialLoadingIsNotEmpty() {
        val api = newApi()
            .on("$base/members", roster)
            .onQuery("$base/genetic-variants", mapOf("member_id" to "mem-1"),
                variant("later", "mem-1", "LATER-VARIANT"))
            .on("$base/genetic-variants", "[]", bodyDelayMs = 1_500)
        val repo = api.repository()
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { GeneticsScreen(repo, testSession()) }
        compose.waitUntil(5_000) { api.requestUrls.any { it.contains("genetic-variants") } }

        compose.onNodeWithContentDescription("Loading genetic variants").assertExists()
        compose.onNodeWithText("No variants recorded").assertDoesNotExist()
        compose.onNodeWithText("LATER-VARIANT").assertDoesNotExist()
        compose.awaitText("LATER-VARIANT")
    }

    @Test fun initialFailureRetriesWithoutPretendingEmpty() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/genetic-variants", "{}", statusCode = 503)
        val repo = api.repository()
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { GeneticsScreen(repo, testSession()) }
        compose.awaitText("Could not load genetic variants")

        compose.onNodeWithText("No variants recorded").assertDoesNotExist()
        compose.onNodeWithText("Add a person to start tracking.").assertDoesNotExist()
        api.on("$base/genetic-variants", variant("retry", "mem-1", "RETRIED-VARIANT"))
        compose.onNodeWithText("Try again").performClick()

        compose.awaitText("RETRIED-VARIANT")
        Assert.assertEquals(2, api.requestUrls.count { it.contains("genetic-variants") })
    }

    @Test fun successfulEmptyShowsPrivateEmptyPreview() {
        val api = newApi()
            .on("$base/members", roster)
            .on("$base/genetic-variants", "[]")
        val repo = api.repository()
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { GeneticsScreen(repo, testSession()) }

        compose.awaitText("No variants recorded")
        compose.onNodeWithText("kept strictly private.", substring = true).assertExists()
        compose.onNodeWithText("Could not load genetic variants").assertDoesNotExist()
    }

    @Test fun rosterFailureShowsNoGeneticsAndMakesNoVariantRequest() {
        val api = newApi().on("$base/members", "{}", statusCode = 503)
        val repo = api.repository()
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { GeneticsScreen(repo, testSession()) }
        compose.awaitText("Could not load people")

        compose.onNodeWithText("No variants recorded").assertDoesNotExist()
        compose.onNodeWithText("Add variant").assertDoesNotExist()
        compose.onNodeWithContentDescription("Loading genetic variants").assertDoesNotExist()
        Assert.assertFalse(api.requestUrls.any { it.contains("genetic-variants") })
        api.assertNoUnmatchedRequests()
    }
    @Test fun delayedRejectedWritesDisposeOpenEditorDraftAndRemoveDialogWithoutReplay() {
        val api = newApi()
            .on("$base/members", roster)
            .onQuery("$base/genetic-variants", mapOf("member_id" to "mem-1"),
                variant("rejected", "mem-1", "REJECTED-BRCA", "rejected private note"))
        val variantPath = "$base/genetic-variants/rejected"
        val repo = api.repository()
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { GeneticsScreen(repo, testSession()) }
        compose.awaitText("REJECTED-BRCA")

        compose.onNodeWithText("REJECTED-BRCA").performClick()
        compose.onNodeWithContentDescription("Edit REJECTED-BRCA").performClick()
        compose.onNodeWithText("Gene").performTextReplacement("REJECTED-EDITOR-DRAFT")
        api.onMethod(variantPath, "PATCH", "{}", statusCode = 403, bodyDelayMs = 1_500)
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(5_000) {
            api.requests.count { it == "PATCH $variantPath" } == 1
        }
        compose.onNodeWithText("REJECTED-EDITOR-DRAFT").assertExists()

        compose.awaitText("Could not load genetic variants")
        compose.onNodeWithText("REJECTED-EDITOR-DRAFT").assertDoesNotExist()
        compose.onNodeWithText("Edit variant").assertDoesNotExist()
        compose.onNodeWithText("Save changes").assertDoesNotExist()

        assertExactJsonRequest(
            api,
            "PATCH",
            variantPath,
            """{"member_id":"mem-1","gene":"REJECTED-EDITOR-DRAFT","variant":"","zygosity":"","classification":"","condition":"","lab":"","notes":"rejected private note","exclude_from_processing":true}""",
        )
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("REJECTED-BRCA")
        compose.onNodeWithText("REJECTED-EDITOR-DRAFT").assertDoesNotExist()
        compose.onNodeWithText("Edit variant").assertDoesNotExist()
        Assert.assertEquals(
            "Retrying the owner read must not replay the rejected PATCH",
            1,
            api.requests.count { it == "PATCH $variantPath" },
        )

        compose.onNodeWithText("REJECTED-BRCA").performClick()
        compose.onNodeWithContentDescription("Remove REJECTED-BRCA").performClick()
        compose.onNodeWithText("Remove this variant?").assertExists()
        api.onMethod(variantPath, "DELETE", "{}", statusCode = 403, bodyDelayMs = 1_500)
        compose.onNode(
            hasText("Remove", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.waitUntil(5_000) {
            api.requests.count { it == "DELETE $variantPath" } == 1
        }
        compose.onNodeWithText("Remove this variant?").assertExists()

        compose.awaitText("Could not load genetic variants")
        compose.onNodeWithText("Remove this variant?").assertDoesNotExist()
        compose.onNodeWithText("The REJECTED-BRCA variant will be removed.").assertDoesNotExist()

        val deletes = api.requestBodies.filter { (method, path, _) ->
            method == "DELETE" && path == variantPath
        }
        Assert.assertEquals(1, deletes.size)
        Assert.assertEquals("", deletes.single().third)
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("REJECTED-BRCA")
        compose.onNodeWithText("Remove this variant?").assertDoesNotExist()
        compose.onNodeWithText("REJECTED-EDITOR-DRAFT").assertDoesNotExist()
        Assert.assertEquals(
            "Retrying the owner read must not replay the rejected DELETE",
            1,
            api.requests.count { it == "DELETE $variantPath" },
        )
        Assert.assertEquals(
            3,
            api.requests.count { it == "GET $base/genetic-variants" },
        )
    }

    @Test fun transientSameScopeRefreshRetainsDatedRowsButRejectionClears() {
        val api = newApi()
            .on("$base/members", roster)
            .onQuery("$base/genetic-variants", mapOf("member_id" to "mem-1"),
                variant("retained", "mem-1", "RETAINED-BRCA", "retained private note"))
        val repo = api.repository()
        ActivePerson.memberId = "mem-1"
        compose.renderScreen { GeneticsScreen(repo, testSession()) }
        compose.awaitText("RETAINED-BRCA")
        compose.onNodeWithText("RETAINED-BRCA").performClick()
        compose.onNodeWithText("retained private note").assertExists()

        val variantPath = "$base/genetic-variants/retained"
        compose.onNodeWithContentDescription("Edit RETAINED-BRCA").performClick()
        compose.onNodeWithText("Notes (optional)")
            .performTextReplacement("accepted private update")
        api.onMethod(
            variantPath,
            "PATCH",
            """{"id":"retained","member_id":"mem-1","gene":"RETAINED-BRCA","notes":"accepted private update","exclude_from_processing":true}""",
            statusCode = 200,
            bodyDelayMs = 0,
        )
        api.on("$base/genetic-variants", "{}", statusCode = 503, bodyDelayMs = 150)
        compose.onNodeWithText("Save changes").performClick()
        compose.waitUntil(5_000) {
            api.requests.count { it == "PATCH $variantPath" } == 1 &&
                api.requests.count { it == "GET $base/genetic-variants" } == 2
        }
        compose.awaitText("Could not refresh variants. Last updated")
        compose.onAllNodesWithText("RETAINED-BRCA").assertCountEquals(2)
        compose.onNodeWithText("retained private note").assertExists()
        assertExactJsonRequest(
            api,
            "PATCH",
            variantPath,
            """{"member_id":"mem-1","gene":"RETAINED-BRCA","variant":"","zygosity":"","classification":"","condition":"","lab":"","notes":"accepted private update","exclude_from_processing":true}""",
        )

        api.on("$base/genetic-variants", "{}", statusCode = 403)
        compose.onNodeWithText("Retry").performClick()
        compose.awaitText("Could not load genetic variants")

        compose.onNodeWithText("RETAINED-BRCA", substring = true).assertDoesNotExist()
        compose.onNodeWithText("retained private note").assertDoesNotExist()
        Assert.assertEquals(
            "Retrying the retained read must not replay the successful PATCH",
            1,
            api.requests.count { it == "PATCH $variantPath" },
        )
        Assert.assertEquals(3, api.requests.count { it == "GET $base/genetic-variants" })
    }

    private fun assertExactJsonRequest(
        api: FakeApi,
        method: String,
        path: String,
        expectedBody: String,
    ) {
        val requests = api.requestBodies.filter { (actualMethod, actualPath, _) ->
            actualMethod == method && actualPath == path
        }
        Assert.assertEquals(1, requests.size)
        Assert.assertEquals(
            JsonParser.parseString(expectedBody),
            JsonParser.parseString(requests.single().third),
        )
    }
}
