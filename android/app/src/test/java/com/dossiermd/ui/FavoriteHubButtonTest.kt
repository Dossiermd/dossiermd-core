package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.foundation.layout.Column
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FavoriteHubButtonTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gson = Gson()
    @Before fun setup() { HubShortcutFavorites.clear(); OfflineState.markOnline(); api = FakeApi().strict() }
    @After fun cleanup() { api.stop(); HubShortcutFavorites.clear(); OfflineState.markOnline() }

    @Test fun legacyPinMapsOnlyToTheFirstServerHubAndUnstarRemovesAllItsAliases() {
        val session = testSession().let { it.copy(me = it.me.copy(favorite_hubs = listOf("other", "record", "r:record:0", "uuid"))) }
        val current = com.dossiermd.data.HubSummaryOut("uuid", "mem-1", record_id = "record", title = "Mine", inherited_private = false)
        val sibling = current.copy(id = "sibling", title = "Sibling")
        api.on("families/$FAMILY_ID/members/mem-1/hubs", gson.toJson(listOf(current, sibling)))
            .onMethod("me", "PATCH", gson.toJson(session.me.copy(favorite_hubs = listOf("other"))))
        val repo = api.repository()
        HubShortcutFavorites.sync(session)
        HubShortcutFavorites.rememberAliases(mapOf("r:record:0" to "uuid"), session, HubLauncherShortcuts.sessionEpoch())
        var receipts = 0
        compose.renderScreen {
            Column {
                FavoriteHubButton(repo, session, "uuid", legacyRecordId = "record", memberId = "mem-1", onProfileUpdated = { receipts++ })
                FavoriteHubButton(repo, session, "sibling", legacyRecordId = "record", memberId = "mem-1", onProfileUpdated = { receipts++ })
            }
        }
        compose.waitUntil(20_000) { HubShortcutFavorites.aliases(session)["record"] == "uuid" }
        compose.onNodeWithContentDescription("Add to shortcuts")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.Selected, false))
        compose.onNodeWithContentDescription("Remove from shortcuts").assertIsEnabled().performClick()
        compose.waitUntil(20_000) { receipts == 1 }
        Assert.assertEquals("{\"favorite_hubs\":[\"other\"]}", api.requestBodies.single { it.first == "PATCH" }.third)
        compose.onAllNodesWithContentDescription("Add to shortcuts").assertCountEquals(2)
        api.assertNoUnmatchedRequests()
    }

    @Test fun failedLegacyResolutionBlocksWholeListWritesUntilRetrySucceeds() {
        val session = testSession().let { it.copy(me = it.me.copy(favorite_hubs = listOf("record"))) }
        val path = "families/$FAMILY_ID/members/mem-1/hubs"
        api.on(path, "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen { FavoriteHubButton(repo, session, "uuid", legacyRecordId = "record", memberId = "mem-1") }
        compose.waitUntil(20_000) { compose.onAllNodesWithContentDescription("Try again to load shortcuts").fetchSemanticsNodes().isNotEmpty() }
        api.on(path, gson.toJson(listOf(com.dossiermd.data.HubSummaryOut("uuid", "mem-1", record_id = "record", title = "Mine", inherited_private = false))))
        compose.onNodeWithContentDescription("Try again to load shortcuts").performClick()
        compose.awaitText("Couldn't load this shortcut's hub.")
        compose.onNodeWithText("Try again").performClick()
        compose.waitUntil(20_000) { compose.onAllNodesWithContentDescription("Remove from shortcuts").fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription("Remove from shortcuts").assertIsEnabled()
        Assert.assertTrue(api.requests.none { it.startsWith("PATCH ") })
        api.assertNoUnmatchedRequests()
    }

    @Test fun aPrivateStarOfTheSameConditionIsExplainedAndNothingIsWritten() {
        val session = testSession().let { it.copy(me = it.me.copy(favorite_hubs = listOf("r:record:0", "starred"))) }
        val repo = api.repository()
        HubShortcutFavorites.sync(session)
        val epoch = HubLauncherShortcuts.sessionEpoch()
        HubShortcutFavorites.rememberAliases(emptyMap(), session, epoch, needKey = setOf("r:record:0"))
        compose.renderScreen {
            Column {
                FavoriteHubButton(repo, session, "uuid", legacyRecordId = "record", memberId = "mem-1")
                FavoriteHubButton(repo, session, "elsewhere", legacyRecordId = "record-2", memberId = "mem-1")
                FavoriteHubButton(repo, session, "starred", legacyRecordId = "record", memberId = "mem-1")
            }
        }
        compose.onNodeWithContentDescription("Add to shortcuts").assertIsEnabled()
        compose.onNodeWithContentDescription("Remove from shortcuts").assertIsEnabled()
        api.on("families/$FAMILY_ID/members/mem-1/hubs", "[]")
            .on("families/$FAMILY_ID/hubs/r:record:0", """{"detail":{"code":"vault_private_key_required"}}""", statusCode = 428)
        compose.onNodeWithContentDescription(HUB_STAR_NEEDS_KEY).performClick()
        compose.awaitText("This shortcut can't be changed here, because this device doesn't have the key for private entries.")
        Assert.assertTrue(api.requests.none { it.startsWith("PATCH ") })
        compose.onNodeWithText("Close").performClick()
        compose.onNodeWithText(HUB_STAR_NEEDS_KEY).assertDoesNotExist()
        // Once the key is here a tap reads the star again, and it works.
        val opened = com.dossiermd.data.HubOut("uuid", "mem-1", record_id = "record", title = "Mine",
            default_window = com.dossiermd.data.HubWindow(preset = "90d"), inherited_private = true)
        api.on("families/$FAMILY_ID/hubs/r:record:0", gson.toJson(opened))
        compose.onNodeWithContentDescription(HUB_STAR_NEEDS_KEY).performClick()
        compose.waitUntil(20_000) { HubShortcutFavorites.aliases(session)["r:record:0"] == "uuid" }
        compose.onNodeWithText("Close").performClick()
        compose.onAllNodesWithContentDescription("Remove from shortcuts").assertCountEquals(2)
        compose.onNodeWithContentDescription(HUB_STAR_NEEDS_KEY).assertDoesNotExist()
    }

    @Test fun aStarOfTheSameConditionIsToldBeforeAnythingIsWritten() {
        val session = testSession().let { it.copy(me = it.me.copy(favorite_hubs = listOf("r:record:0"))) }
        val sibling = com.dossiermd.data.HubSummaryOut("uuid", "mem-1", record_id = "record", title = "Mine", inherited_private = false)
        val star = "families/$FAMILY_ID/hubs/r:record:0"
        api.on("families/$FAMILY_ID/members/mem-1/hubs", gson.toJson(listOf(sibling)))
            .on(star, """{"detail":{"code":"vault_private_key_required"}}""", statusCode = 428, bodyDelayMs = 500)
        compose.renderScreen { FavoriteHubButton(api.repository(), session, "uuid", legacyRecordId = "record", memberId = "mem-1") }
        compose.onNodeWithContentDescription("Add to shortcuts").assertIsNotEnabled()
        compose.waitUntil(20_000) { compose.onAllNodesWithContentDescription(HUB_STAR_NEEDS_KEY).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithContentDescription(HUB_STAR_NEEDS_KEY).assertIsEnabled()
        Assert.assertTrue(api.requests.none { it.startsWith("PATCH ") })
        api.assertNoUnmatchedRequests()
    }

    @Test fun aRemovedStarOfTheSameConditionHoldsNothingBack() {
        val session = testSession().let { it.copy(me = it.me.copy(favorite_hubs = listOf("r:record:0"))) }
        val sibling = com.dossiermd.data.HubSummaryOut("uuid", "mem-1", record_id = "record", title = "Mine", inherited_private = false)
        api.on("families/$FAMILY_ID/members/mem-1/hubs", gson.toJson(listOf(sibling)))
            .on("families/$FAMILY_ID/hubs/r:record:0", """{"detail":"hub not found"}""", statusCode = 404)
        compose.renderScreen { FavoriteHubButton(api.repository(), session, "uuid", legacyRecordId = "record", memberId = "mem-1") }
        compose.waitUntil(20_000) { runCatching { compose.onNodeWithContentDescription("Add to shortcuts").assertIsEnabled() }.isSuccess }
    }

    @Test fun aPrivateStarThatIsRemovedLaterStopsHoldingBackItsSiblings() {
        val session = testSession().let { it.copy(me = it.me.copy(favorite_hubs = listOf("r:record:0"))) }
        api.on("families/$FAMILY_ID/members/mem-1/hubs", "[]")
            .on("families/$FAMILY_ID/hubs/r:record:0", """{"detail":"hub not found"}""", statusCode = 404)
        HubShortcutFavorites.sync(session)
        val epoch = HubLauncherShortcuts.sessionEpoch()
        HubShortcutFavorites.rememberAliases(emptyMap(), session, epoch, needKey = setOf("r:record:0"))
        compose.renderScreen { FavoriteHubButton(api.repository(), session, "uuid", legacyRecordId = "record", memberId = "mem-1") }
        compose.onNodeWithContentDescription(HUB_STAR_NEEDS_KEY).assertIsEnabled()
        compose.runOnIdle { HubShortcutFavorites.rememberAliases(emptyMap(), session, epoch, removed = setOf("r:record:0")) }
        compose.waitUntil(20_000) { runCatching { compose.onNodeWithContentDescription("Add to shortcuts").assertIsEnabled() }.isSuccess }
    }

    @Test fun viewerCanStarAndUnstarWithTheWholeProfileList() {
        val session = mutableStateOf(testSession(role = "viewer"))
        session.value = session.value.copy(me = session.value.me.copy(favorite_hubs = listOf("old")))
        api.onMethod("me", "PATCH", gson.toJson(session.value.me.copy(favorite_hubs = listOf("old", "a"))))
        val repo = api.repository()
        var receipts = 0
        compose.renderScreen {
            FavoriteHubButton(repo, session.value, "a", onProfileUpdated = { me ->
                session.value = session.value.copy(me = me); receipts++
            })
        }
        compose.onNodeWithContentDescription("Add to shortcuts")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.Selected, false)).performClick()
        compose.waitUntil(20_000) { receipts == 1 }
        compose.onNodeWithContentDescription("Remove from shortcuts")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.Selected, true))
        Assert.assertEquals("{\"favorite_hubs\":[\"old\",\"a\"]}", api.requestBodies.single { it.first == "PATCH" }.third)
        api.onMethod("me", "PATCH", gson.toJson(session.value.me.copy(favorite_hubs = listOf("old"))))
        compose.onNodeWithContentDescription("Remove from shortcuts").performClick()
        compose.waitUntil(20_000) { receipts == 2 }
        compose.onNodeWithContentDescription("Add to shortcuts")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.Selected, false))
        Assert.assertEquals(listOf("{\"favorite_hubs\":[\"old\",\"a\"]}", "{\"favorite_hubs\":[\"old\"]}"),
            api.requestBodies.filter { it.first == "PATCH" }.map { it.third })
        api.assertNoUnmatchedRequests()
    }

    @Test fun failedPatchKeepsTheStarUnselectedAndShowsAnError() {
        api.onMethod("me", "PATCH", "{}", statusCode = 503)
        var receipts = 0
        val repo = api.repository()
        compose.renderScreen { FavoriteHubButton(repo, testSession(), "a", onProfileUpdated = { receipts++ }) }
        compose.onNodeWithContentDescription("Add to shortcuts").performClick()
        compose.awaitText("Could not update shortcuts.")
        compose.onNodeWithContentDescription("Add to shortcuts")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.Selected, false))
        Assert.assertEquals(0, receipts)
        api.assertNoUnmatchedRequests()
    }

    @Test fun differentHubStarsShareTheWriteGuardAndTheConfirmedList() {
        val session = mutableStateOf(testSession())
        api.onMethod("me", "PATCH", gson.toJson(session.value.me.copy(favorite_hubs = listOf("a"))), bodyDelayMs = 300)
        val repo = api.repository()
        var receipts = 0
        compose.renderScreen {
            Column {
                listOf("a", "b").forEach { id ->
                    FavoriteHubButton(repo, session.value, id, onProfileUpdated = { me ->
                        session.value = session.value.copy(me = me); receipts++
                    })
                }
            }
        }
        compose.onAllNodesWithContentDescription("Add to shortcuts")[0].performClick()
        compose.onAllNodesWithContentDescription("Add to shortcuts")[1].assertIsNotEnabled()
        compose.waitUntil(20_000) { receipts == 1 }
        api.onMethod("me", "PATCH", gson.toJson(session.value.me.copy(favorite_hubs = listOf("a", "b"))))
        compose.onNodeWithContentDescription("Add to shortcuts").performClick()
        compose.waitUntil(20_000) { receipts == 2 }
        Assert.assertEquals(listOf("a", "b"), session.value.me.favorite_hubs)
        Assert.assertEquals(listOf("{\"favorite_hubs\":[\"a\"]}", "{\"favorite_hubs\":[\"a\",\"b\"]}"),
            api.requestBodies.filter { it.first == "PATCH" }.map { it.third })
        api.assertNoUnmatchedRequests()
    }

    @Test fun stalePublishedSessionCannotReplaceThePatchReceipt() {
        val session = mutableStateOf(testSession())
        api.onMethod("me", "PATCH", gson.toJson(session.value.me.copy(favorite_hubs = listOf("a"))))
        api.onMethod("me", "GET", gson.toJson(session.value.me.copy(favorite_hubs = listOf("a"))), bodyDelayMs = 300)
        api.on("families/$FAMILY_ID/records", "[]")
        val repo = api.repository()
        var receipts = 0
        compose.renderScreen {
            Column {
                HubShortcutSync(repo, session.value)
                listOf("a", "b").forEach { id ->
                    FavoriteHubButton(repo, session.value, id, onProfileUpdated = { receipts++ })
                }
            }
        }
        compose.onAllNodesWithContentDescription("Add to shortcuts")[0].performClick()
        compose.waitUntil(20_000) { receipts == 1 }
        // A recovery already read /me before the PATCH: its later publication still has no pins.
        compose.runOnIdle { session.value = session.value.copy(role = "viewer") }
        compose.onNodeWithContentDescription("Remove from shortcuts").assertExists()
        compose.waitUntil(20_000) { api.requests.any { it == "GET me" } }
        compose.onNodeWithContentDescription("Remove from shortcuts").assertExists()
        api.onMethod("me", "PATCH", gson.toJson(session.value.me.copy(favorite_hubs = listOf("a", "b"))))
        compose.onNodeWithContentDescription("Add to shortcuts").performClick()
        compose.waitUntil(20_000) { receipts == 2 }
        Assert.assertEquals("{\"favorite_hubs\":[\"a\",\"b\"]}", api.requestBodies.filter { it.first == "PATCH" }.last().third)
        api.assertNoUnmatchedRequests()
    }
}
