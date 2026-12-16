package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.NotificationOut
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PeopleAttentionStateTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        api = FakeApi().on("$base/members", """[{"id":"m1","display_name":"Ada Example"}]""")
        api.on("$base/measurements", "[]").on("$base/records", "[]")
    }
    @After fun cleanup() { api.stop() }

    @Test fun loadingAndFailureAreDistinctFromConfirmedZero() {
        val ids = setOf("m1")
        Assert.assertEquals("1 tracked · Loading attention…", peopleAttentionSummary(ids, null))
        Assert.assertEquals("1 tracked · Attention unavailable", peopleAttentionSummary(ids, Result.failure(java.io.IOException())))
        Assert.assertEquals("1 tracked · 0 need attention", peopleAttentionSummary(ids, Result.success(emptyList())))
        val rows = listOf(NotificationOut("a", member_id = "m1"), NotificationOut("b", member_id = "m1"),
            NotificationOut("c", member_id = "not-in-roster"), NotificationOut("d", member_id = null),
            NotificationOut("e", member_id = "m2", read = true))
        Assert.assertEquals("2 tracked · 1 need attention", peopleAttentionSummary(setOf("m1", "m2"), Result.success(rows)))
    }

    @Test fun actualDirectoryDoesNotClaimZeroAfterNotificationFailureAtTwoTimesText() {
        api.on("$base/notifications", "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) {
            PeopleScreen(vm, testSession(), {}, {}, {})
        }
        compose.awaitText("1 tracked · Attention unavailable")
        compose.onNodeWithText("1 tracked · 0 need attention").assertDoesNotExist()
        compose.onNodeWithText("Ada Example").assertExists()
        compose.awaitText("None yet")
        compose.waitUntil { compose.onAllNodesWithText("0", substring = false).fetchSemanticsNodes().isNotEmpty() }
        compose.capture("people-attention-unavailable-dark-large")
    }

    @Test fun actualDirectoryCountsOnlyUnreadPeopleInItsRoster() {
        api.on("$base/notifications", """[
          {"id":"a","member_id":"m1","read":false},
          {"id":"b","member_id":"m1","read":false},
          {"id":"c","member_id":"removed-person","read":false},
          {"id":"d","member_id":null,"read":false}]
        """)
        val vm = testViewModel(api.repository())
        var target: String? = null
        compose.renderScreen { PeopleScreen(vm, testSession(), { target = it }, {}, {}) }
        compose.awaitText("1 tracked · 1 need attention")
        compose.awaitText("None yet")
        compose.waitUntil { compose.onAllNodesWithText("0", substring = false).fetchSemanticsNodes().isNotEmpty() }
        compose.capture("people-attention-roster-scoped")
        compose.onNodeWithText("Ada Example").performClick()
        Assert.assertEquals("m1", target)
    }
}
