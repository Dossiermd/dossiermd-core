package com.dossiermd.ui.screens

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.getUnclippedBoundsInRoot
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import com.dossiermd.ui.*
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class NotificationsRedesignTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val path = "families/$FAMILY_ID/notifications"
    private val data = """[
      {"id":"n1","kind":"family_history","title":"Blood pressure above target","member_name":"Robert","read":false,"due_on":"2026-09-07"},
      {"id":"n2","kind":"reminder","title":"Annual bloods overdue","member_name":"Nadia","read":false,"due_on":"2026-08-12"},
      {"id":"n3","kind":"connection_accepted","title":"Nadia accepted your link","read":true,"due_on":"2026-09-04"}
    ]"""
    @Before fun setup() { api = FakeApi().on(path, data) }
    @After fun teardown() { api.stop() }
    @Test fun separatesUnreadAndEarlierAndOpensSettings() {
        val repo = api.repository()
        var route = ""
        compose.renderScreen { NotificationsScreen(repo, testSession(), {}, { route = it }) }
        compose.awaitText("2 unread")
        // Natural-case semantics text (the uppercase-semantics fix): `SectionLabel` still
        // renders the glyphs uppercase, but a screen reader announces "Unread"/"Earlier", not
        // "UNREAD"/"EARLIER" — see `ui/Common.kt`'s `SectionLabel`.
        compose.shows("Unread"); compose.shows("Earlier")
        val count = compose.onNodeWithText("2 unread").getUnclippedBoundsInRoot()
        val mark = compose.onNodeWithText("Mark all read").assertIsDisplayed().assertIsEnabled().getUnclippedBoundsInRoot()
        Assert.assertEquals("Unread count and mark action share one line", (count.top.value + count.bottom.value) / 2,
            (mark.top.value + mark.bottom.value) / 2, 1f)
        compose.onNodeWithText("Notification settings").assertIsDisplayed().assertIsEnabled()
        compose.capture("notifications-redesign")
        compose.onNodeWithText("Notification settings").performClick()
        Assert.assertEquals("settings", route)
    }
    @Test fun enlargedTextKeepsActionsAndContents() {
        val repo = api.repository()
        compose.renderScreen(fontScale = 2f) { NotificationsScreen(repo, testSession(), {}, {}) }
        compose.awaitText("2 unread")
        compose.shows("Blood pressure above target")
        compose.shows("Notification settings")
        val layout = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText("Notifications").fetchSemanticsNode().config[SemanticsActions.GetTextLayoutResult].action!!(layout)
        Assert.assertEquals("Header action must not break the title into word fragments", 1, layout.single().lineCount)
        val count = compose.onNodeWithText("2 unread").getUnclippedBoundsInRoot()
        val mark = compose.onNodeWithText("Mark all read").assertIsDisplayed().assertIsEnabled().getUnclippedBoundsInRoot()
        Assert.assertTrue("Enlarged mark action follows the unread count without overlap", count.bottom <= mark.top)
        compose.onNodeWithText("Notification settings").assertIsDisplayed().assertIsEnabled()
        compose.capture("notifications-redesign-large-text")
    }
    @Test fun shellTickRefreshesVisibleNotifications() {
        val repo = api.repository()
        val tick = mutableStateOf(0)
        compose.renderScreen { NotificationsScreen(repo, testSession(), {}, {}, refreshKey = tick.value) }
        compose.awaitText("2 unread")
        api.on(path, data.replace("false", "true"))
        compose.runOnIdle { tick.value++ }
        compose.awaitText("0 unread")
        Assert.assertEquals(2, api.requests.count { it == "GET $path" })
    }
    @Test fun reminderRetainsSnoozeAction() {
        val repo = api.repository()
        compose.renderScreen { NotificationsScreen(repo, testSession(), {}, {}) }
        compose.awaitText("2 unread")
        compose.onNodeWithContentDescription("Actions for Annual bloods overdue").performClick()
        compose.onNodeWithText("Snooze 1h").performClick()
        compose.waitUntil(5_000) { api.requests.contains("POST $path/n2/snooze") }
    }
    @Test fun bulkReadOnlyWritesUnreadAndReportsPartialFailure() {
        api.on("$path/n2/read", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK) { NotificationsScreen(repo, testSession(), {}, {}) }
        compose.awaitText("2 unread")
        compose.onNodeWithText("Mark all read").performClick()
        compose.awaitText("Could not mark 1 notification read")
        Assert.assertEquals(1, api.requests.count { it == "POST $path/n1/read" })
        Assert.assertEquals(1, api.requests.count { it == "POST $path/n2/read" })
        Assert.assertFalse(api.requests.contains("POST $path/n3/read"))
        compose.capture("notifications-redesign-dark-error")
    }
}
