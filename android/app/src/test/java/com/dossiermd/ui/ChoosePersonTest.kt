package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.theme.ThemeMode
import java.io.File
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** An offline start whose saved copy doesn't say who the login is. Twin: iOS FamilyKeyChangeTests. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ChoosePersonTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private val session = testSession().copy(selfMemberId = null, selfUnknown = true)

    @Before fun setup() {
        api = FakeApi()
        val key = javax.crypto.KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        val folder = File(RuntimeEnvironment.getApplication().cacheDir, "choose-person").apply { deleteRecursively(); mkdirs() }
        vault = OfflineVault(folder) { key }
        vault.setActiveScope(session.me.id, FAMILY_ID)
        ActivePerson.bindScope(PersonSelectionScope(session.me.id, FAMILY_ID))
        OfflineState.markOffline(null)
    }

    @After fun close() {
        OfflineState.markOnline()
        ActivePerson.clear()
        api.stop()
    }

    private fun save(people: String) = vault.write(session.me.id, FAMILY_ID, VaultDatasets.MEMBERS, people)

    private fun renderPage(theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, onRetry: () -> Unit = {}) {
        save("""[{"id":"mem-1","display_name":"Maya Ellison"},{"id":"mem-2","display_name":"Robert Ellison"},
            {"id":"mem-3","display_name":"Ana Silva","linked_unit_name":"Silva family"}]""")
        val repo = api.repository(vault)
        compose.renderScreen(theme = theme, fontScale = scale) { SelfPendingPage(repo, FAMILY_ID, ActivePerson::standIn, onRetry) }
    }

    @Test fun nobodyIsOpenedUntilOneIsChosen() {
        Assert.assertTrue(selfPending(Dest.Home.route, session))
        renderPage()
        compose.awaitText("Maya Ellison")
        compose.shows(FamilyKeyGateCopy.CHOOSE_TITLE)
        compose.shows(FamilyKeyGateCopy.CHOOSE_BODY)
        // Someone shared from another family can't stand in: nothing can be added for them here.
        compose.onNodeWithText("Ana Silva").assertDoesNotExist()
        Assert.assertNull(ActivePerson.memberId)
        compose.capture("choose-person-offline")
        compose.onNodeWithText("Robert Ellison").performClick()
        compose.runOnIdle {
            Assert.assertEquals("mem-2", ActivePerson.memberId)
            Assert.assertFalse(selfPending(Dest.Home.route, session))
            // New entries fall back to them, not to the family's first person, also while someone
            // shared from another family is open.
            ActivePerson.memberId = "mem-3"
            Assert.assertEquals("mem-2", session.defaultPersonId)
            Assert.assertEquals("mem-1", session.copy(selfMemberId = "mem-1").defaultPersonId)
            // Once the server has said that the login has no person of its own, the choice is over.
            Assert.assertNull(session.copy(selfUnknown = false).defaultPersonId)
        }
    }

    @Test fun darkChoice() {
        renderPage(ThemeMode.DARK)
        compose.awaitText("Maya Ellison")
        compose.capture("choose-person-offline-dark")
    }

    @Test fun largeTextChoice() {
        renderPage(scale = 2f)
        compose.awaitText("Maya Ellison")
        compose.capture("choose-person-offline-large-text")
    }

    @Test fun aCopyWithOnlySharedPeopleStillOpens() {
        save("""[{"id":"mem-3","display_name":"Ana Silva","linked_unit_name":"Silva family"}]""")
        val repo = api.repository(vault)
        compose.renderScreen { SelfPendingPage(repo, FAMILY_ID, ActivePerson::standIn) {} }
        compose.awaitText("Shared from Silva family")
        compose.onNodeWithText("Ana Silva").performClick()
        compose.runOnIdle { Assert.assertFalse(selfPending(Dest.Home.route, session)) }
    }

    @Test fun aCopyWithoutPeopleOffersARetry() {
        save("[]")
        var retries = 0
        val repo = api.repository(vault)
        compose.renderScreen { SelfPendingPage(repo, FAMILY_ID, ActivePerson::standIn) { retries++ } }
        compose.awaitText(FamilyKeyGateCopy.CHOOSE_EMPTY)
        compose.onNodeWithText(FamilyKeyGateCopy.CHOOSE_BODY).assertDoesNotExist()
        compose.onNodeWithText("Try again").performClick()
        compose.runOnIdle { Assert.assertEquals(1, retries) }
    }
}
