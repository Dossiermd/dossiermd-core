package com.dossiermd.ui

import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.content.pm.ShortcutInfo
import android.content.pm.ShortcutManager
import com.dossiermd.MainActivity
import com.dossiermd.data.RecordOut
import com.dossiermd.navRouteFromIntent
import com.google.gson.Gson
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class HubLauncherShortcutsTest {
    private lateinit var api: FakeApi
    private val context: Context get() = RuntimeEnvironment.getApplication()
    private val manager: ShortcutManager get() = context.getSystemService(ShortcutManager::class.java)
    private val asthma = RecordOut("a", "mem-1", "condition", title = "Personal asthma title")
    private val session = testSession().let { it.copy(me = it.me.copy(favorite_hubs = listOf("a", "private", "d"))) }
    @Before fun setup() { api = FakeApi().strict(); OfflineState.markOnline(); HubShortcutFavorites.clear(); HubLauncherShortcuts.clear(context) }
    @After fun cleanup() { api.stop(); HubShortcutFavorites.clear(); HubLauncherShortcuts.clear(context) }

    @Test fun aliasPublicationCannotCrossFamilyOrSessionTeardown() {
        HubShortcutFavorites.sync(session)
        val epoch = HubLauncherShortcuts.sessionEpoch()
        HubShortcutFavorites.rememberAliases(mapOf("r:record:0" to "uuid"), session, epoch)
        Assert.assertEquals(mapOf("r:record:0" to "uuid"), HubShortcutFavorites.aliases(session))
        val otherUser = session.copy(me = session.me.copy(id = "other-user"))
        HubShortcutFavorites.sync(otherUser)
        HubShortcutFavorites.rememberAliases(mapOf("record" to "old"), session, epoch)
        Assert.assertTrue(HubShortcutFavorites.aliases(otherUser).isEmpty())
        HubShortcutFavorites.sync(session)
        val otherFamily = session.copy(activeFamilyId = "other")
        HubShortcutFavorites.sync(otherFamily)
        HubShortcutFavorites.rememberAliases(mapOf("record" to "old"), session, epoch)
        Assert.assertTrue(HubShortcutFavorites.aliases(otherFamily).isEmpty())
        HubShortcutFavorites.sync(session)
        HubLauncherShortcuts.clear(context)
        HubShortcutFavorites.rememberAliases(mapOf("record" to "late"), session, epoch)
        Assert.assertTrue(HubShortcutFavorites.aliases(session).isEmpty())
    }

    @Test fun teardownRejectsAnInFlightProfileReceipt() {
        HubShortcutFavorites.sync(session)
        val ticket = HubShortcutFavorites.begin(session)!!
        HubLauncherShortcuts.clear(context)
        Assert.assertFalse(HubShortcutFavorites.confirm(ticket, session.me.copy(favorite_hubs = listOf("uuid"))))
    }

    @Test fun redirectReadCompletingAfterTeardownCannotRestoreAliasesOrLauncherPhi() = runBlocking {
        val current = com.dossiermd.data.HubSummaryOut("uuid", "mem-1", record_id = "a", title = "Current hub", inherited_private = false)
        val redirected = com.dossiermd.data.HubOut("uuid", "mem-1", record_id = "a", title = "Current hub",
            default_window = com.dossiermd.data.HubWindow(preset = "90d"), inherited_private = false)
        val currentSession = session.copy(me = session.me.copy(favorite_hubs = listOf("r:a:0")))
        api.onHubRecordsJson(Gson().toJson(listOf(asthma)))
            .on("families/$FAMILY_ID/members/mem-1/hubs", Gson().toJson(listOf(current)))
            .on("families/$FAMILY_ID/hubs/r:a:0", Gson().toJson(redirected), bodyDelayMs = 300)
        HubShortcutFavorites.sync(currentSession)
        val pending = async { HubLauncherShortcuts.rebuild(context, api.repository(), currentSession) }
        withTimeout(5_000) { while (api.requests.none { it == "GET families/$FAMILY_ID/hubs/r:a:0" }) delay(5) }
        HubLauncherShortcuts.clear(context)
        pending.await()
        Assert.assertTrue(HubShortcutFavorites.aliases(currentSession).isEmpty())
        Assert.assertTrue(manager.dynamicShortcuts.isEmpty())
        api.assertNoUnmatchedRequests()
    }

    @Test fun redirectedVirtualPinPublishesTheCurrentHubAndItsAlias() = runBlocking {
        val current = com.dossiermd.data.HubSummaryOut("uuid", "mem-1", record_id = "a", title = "Current hub", inherited_private = false)
        val redirected = com.dossiermd.data.HubOut("uuid", "mem-1", record_id = "a", title = "Current hub",
            default_window = com.dossiermd.data.HubWindow(preset = "90d"), inherited_private = false)
        val currentSession = session.copy(me = session.me.copy(favorite_hubs = listOf("r:a:0")))
        api.onHubRecordsJson(Gson().toJson(listOf(asthma)))
            .on("families/$FAMILY_ID/members/mem-1/hubs", Gson().toJson(listOf(current)))
            .on("families/$FAMILY_ID/hubs/r:a:0", Gson().toJson(redirected))
        HubShortcutFavorites.sync(currentSession)
        HubLauncherShortcuts.rebuild(context, api.repository(), currentSession)
        Assert.assertEquals(listOf("hub-uuid"), manager.dynamicShortcuts.map { it.id })
        Assert.assertEquals("hubs/uuid", navRouteFromIntent(manager.dynamicShortcuts.single().intent!!))
        Assert.assertEquals(mapOf("r:a:0" to "uuid"), HubShortcutFavorites.aliases(currentSession))
        api.assertNoUnmatchedRequests()
    }

    @Test fun aPrivateHubWithoutItsKeyLeavesTheOtherPinsWorking() = runBlocking {
        val current = com.dossiermd.data.HubSummaryOut("uuid", "mem-1", record_id = "a", title = "Current hub", inherited_private = false)
        val redirected = com.dossiermd.data.HubOut("uuid", "mem-1", record_id = "a", title = "Current hub",
            default_window = com.dossiermd.data.HubWindow(preset = "90d"), inherited_private = false)
        val currentSession = session.copy(me = session.me.copy(favorite_hubs = listOf("r:p:0", "r:a:0")))
        api.onHubRecordsJson(Gson().toJson(listOf(asthma)))
            .on("families/$FAMILY_ID/members/mem-1/hubs", Gson().toJson(listOf(current)))
            .on("families/$FAMILY_ID/hubs/r:a:0", Gson().toJson(redirected))
            .on("families/$FAMILY_ID/hubs/r:p:0", """{"detail":{"code":"vault_private_key_required"}}""", statusCode = 428)
        HubShortcutFavorites.sync(currentSession)
        HubLauncherShortcuts.rebuild(context, api.repository(), currentSession)
        Assert.assertEquals(listOf("hub-uuid"), manager.dynamicShortcuts.map { it.id })
        Assert.assertEquals(mapOf("r:a:0" to "uuid"), HubShortcutFavorites.aliases(currentSession))
        Assert.assertEquals(setOf("r:p:0"), HubShortcutFavorites.needKey(currentSession))
        // A read that didn't ask for the star leaves it as it is.
        HubShortcutFavorites.rememberAliases(mapOf("r:a:0" to "uuid"), currentSession, HubLauncherShortcuts.sessionEpoch())
        Assert.assertEquals(setOf("r:p:0"), HubShortcutFavorites.needKey(currentSession))
        // A hub removed since then is no longer waited for.
        HubShortcutFavorites.rememberAliases(emptyMap(), currentSession, HubLauncherShortcuts.sessionEpoch(), removed = setOf("r:p:0"))
        Assert.assertTrue(HubShortcutFavorites.needKey(currentSession).isEmpty())
        // Its star stays in the list that the next star writes.
        Assert.assertEquals(listOf("r:p:0"), toggledFavoriteHubs(currentSession.me.favorite_hubs, "uuid", listOf("r:a:0")))
        api.assertNoUnmatchedRequests()
    }

    @Test fun aRebuildThatCannotAskForAConditionStarLeavesItNeedingTheKey() = runBlocking {
        val record = "0a0b0101-0000-4000-8000-000000000202"
        val currentSession = session.copy(me = session.me.copy(favorite_hubs = listOf(record)))
        api.onHubRecordsJson(Gson().toJson(listOf(asthma)))
            .on("families/$FAMILY_ID/members/mem-1/hubs", "[]")
        HubShortcutFavorites.sync(currentSession)
        HubShortcutFavorites.rememberAliases(emptyMap(), currentSession, HubLauncherShortcuts.sessionEpoch(), needKey = setOf(record))
        HubLauncherShortcuts.rebuild(context, api.repository(), currentSession)
        Assert.assertEquals(setOf(record), HubShortcutFavorites.needKey(currentSession))
        api.assertNoUnmatchedRequests()
    }

    @Test fun anyOtherRefusalOfAPinStillFailsTheWholeResolution() = runBlocking {
        for ((status, body) in listOf(428 to """{"detail":{"code":"vault_locked"}}""", 403 to """{"detail":"Refused"}""")) {
            api.on("families/$FAMILY_ID/hubs/r:p:0", body, statusCode = status)
            val failure = runCatching { resolveHubFavorites(api.repository().api, FAMILY_ID, listOf("r:p:0"), emptyList()) }.exceptionOrNull()
            Assert.assertEquals(status, (failure as? retrofit2.HttpException)?.code())
        }
    }

    @Test fun publishesHubLabelsAndValidatedMainActivityIntentsAndClearsOnSessionEnd() = runBlocking {
        api.onHubRecordsJson( Gson().toJson(listOf(asthma,
            asthma.copy(id = "private", exclude_from_processing = true),
            asthma.copy(id = "d", title = "Type 2 diabetes"))))
        HubLauncherShortcuts.rebuild(context, api.repository(), session)
        Assert.assertEquals(listOf("Personal asthma title", "Type 2 diabetes"), manager.dynamicShortcuts.map { it.shortLabel.toString() })
        val intent = manager.dynamicShortcuts.first().intent!!
        Assert.assertEquals(MainActivity::class.java.name, intent.component?.className)
        Assert.assertEquals("hubs/a", navRouteFromIntent(intent))
        Assert.assertEquals(listOf("hubs/a", "hubs/d"), manager.dynamicShortcuts.map {
            it.intent!!.getStringExtra(MainActivity.EXTRA_NAV_ROUTE)
        })
        LocalPhi.clearAll(context)
        Assert.assertTrue(manager.dynamicShortcuts.isEmpty())
        api.assertNoUnmatchedRequests()
    }

    @Test fun recordReadCompletingAfterTeardownCannotRestoreLauncherPhi() = runBlocking {
        pinAsthma()
        api.onHubRecordsJson( Gson().toJson(listOf(asthma)), bodyDelayMs = 300)
        val repo = api.repository()
        val requestsBefore = api.requests.size
        val pending = async { HubLauncherShortcuts.rebuild(context, repo, session) }
        withTimeout(5_000) { while (api.requests.size == requestsBefore) delay(5) }
        LocalPhi.clearAll(context)
        pending.await()
        Assert.assertTrue(manager.dynamicShortcuts.isEmpty())
        assertRedactedAndDisabled("hub-a")
        api.assertNoUnmatchedRequests()
    }

    @Test fun hidingHubsOrRemovingTheLastPinRemovesExistingLauncherEntries() = runBlocking {
        api.onHubRecordsJson( Gson().toJson(listOf(asthma)))
        val repo = api.repository()
        HubLauncherShortcuts.rebuild(context, repo, session)
        Assert.assertEquals(1, manager.dynamicShortcuts.size)
        HubLauncherShortcuts.rebuild(context, repo, session.copy(me = session.me.copy(hidden_features = listOf("condition_hubs"))))
        Assert.assertTrue(manager.dynamicShortcuts.isEmpty())
        HubLauncherShortcuts.rebuild(context, repo, session)
        Assert.assertEquals(1, manager.dynamicShortcuts.size)
        HubLauncherShortcuts.rebuild(context, repo, session.copy(me = session.me.copy(favorite_hubs = emptyList())))
        Assert.assertTrue(manager.dynamicShortcuts.isEmpty())
        api.assertNoUnmatchedRequests()
    }

    @Test fun teardownRedactsAndDisablesAPinnedLauncherCopy() = runBlocking {
        pinAsthma()
        LocalPhi.clearAll(context)
        assertRedactedAndDisabled("hub-a")
        Assert.assertTrue(manager.dynamicShortcuts.isEmpty())
    }

    @Test fun keepingAHubPrivateRedactsAndDisablesItsPinnedLauncherCopy() = runBlocking {
        pinAsthma()
        api.onHubRecordsJson( Gson().toJson(listOf(asthma.copy(exclude_from_processing = true))))
        HubLauncherShortcuts.rebuild(context, api.repository(), session)
        assertRedactedAndDisabled("hub-a")
        Assert.assertTrue(manager.dynamicShortcuts.isEmpty())
    }

    @Test fun unstarringAHubRedactsItsPinnedCopyWhileOtherHubsRemainAllowed() = runBlocking {
        pinAsthma()
        api.onHubRecordsJson( Gson().toJson(listOf(asthma, asthma.copy(id = "d", title = "Type 2 diabetes"))))
        HubLauncherShortcuts.rebuild(context, api.repository(), session.copy(me = session.me.copy(favorite_hubs = listOf("d"))))
        assertRedactedAndDisabled("hub-a")
        Assert.assertEquals(listOf("hub-d"), manager.dynamicShortcuts.map { it.id })
    }

    @Test fun allowingAHubAgainEnablesItsPinnedCopyBeforePublishing() = runBlocking {
        pinAsthma()
        manager.disableShortcuts(listOf("hub-a"), "Open DossierMD to use your shortcuts")
        HubLauncherShortcuts.rebuild(context, api.repository(), session)
        val shortcut = manager.pinnedShortcuts.single()
        Assert.assertEquals("Personal asthma title", shortcut.shortLabel.toString())
        Assert.assertEquals("hubs/a", navRouteFromIntent(shortcut.intent!!))
        // The shadow tracks disabled pins separately but does not set ShortcutInfo.isEnabled.
        // A pin request is refused while disabled, so this also catches a missing enable call.
        Assert.assertTrue(manager.requestPinShortcut(shortcut, null))
    }

    @Test fun clearLeavesOtherPinnedShortcutIdsAlone() {
        val shortcut = ShortcutInfo.Builder(context, "other")
            .setShortLabel("Other shortcut")
            .setIntent(Intent(context, MainActivity::class.java).setAction(Intent.ACTION_MAIN)).build()
        Assert.assertTrue(manager.requestPinShortcut(shortcut, null))
        HubLauncherShortcuts.clear(context)
        Assert.assertEquals("Other shortcut", manager.pinnedShortcuts.single().shortLabel.toString())
        Assert.assertTrue(manager.requestPinShortcut(shortcut, null))
    }

    @Test fun launcherFailureCannotBreakClearOrRebuild() = runBlocking {
        val unavailable = object : ContextWrapper(context) {
            override fun getSystemService(name: String): Any? {
                if (name == Context.SHORTCUT_SERVICE) throw IllegalStateException("Launcher unavailable")
                return super.getSystemService(name)
            }
        }
        api.onHubRecordsJson( Gson().toJson(listOf(asthma)))
        HubLauncherShortcuts.clear(unavailable)
        HubLauncherShortcuts.rebuild(unavailable, api.repository(), session)
        api.assertNoUnmatchedRequests()
    }

    private suspend fun pinAsthma() {
        api.onHubRecordsJson( Gson().toJson(listOf(asthma)))
        HubLauncherShortcuts.rebuild(context, api.repository(), session)
        Assert.assertTrue(manager.requestPinShortcut(manager.dynamicShortcuts.single(), null))
        Assert.assertEquals("Personal asthma title", manager.pinnedShortcuts.single().shortLabel.toString())
    }

    private fun assertRedactedAndDisabled(id: String) {
        val shortcut = manager.pinnedShortcuts.single { it.id == id }
        Assert.assertEquals("DossierMD", shortcut.shortLabel.toString())
        Assert.assertEquals("DossierMD", shortcut.longLabel.toString())
        Assert.assertEquals("Open DossierMD to use your shortcuts", shortcut.disabledMessage.toString())
        Assert.assertEquals(MainActivity::class.java.name, shortcut.intent!!.component?.className)
        Assert.assertNull(navRouteFromIntent(shortcut.intent!!))
        Assert.assertNull(shortcut.intent!!.getStringExtra(MainActivity.EXTRA_NAV_ROUTE))
        Assert.assertThrows(IllegalArgumentException::class.java) { manager.requestPinShortcut(shortcut, null) }
    }
}
