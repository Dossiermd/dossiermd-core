package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import java.time.LocalDate
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

// TWIN: web RegimenDisplayMounts.test.tsx / iOS RegimenDisplayMountTests.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ReminderPrivateDisplayTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val gates = mutableListOf<Gate>()
    private val today = LocalDate.of(2026, 9, 7)
    @Before fun setup() {
        api = FakeApi()
        val base = "families/$FAMILY_ID"
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true},{"id":"mem-2","display_name":"Sam"}]""")
            .on("$base/events", """[{"id":"e1","member_id":"mem-1","supplement_id":"m1","event_type":"supplement","title":"Medication reminder","scheduled_for":"2026-09-07","status":"scheduled"}]""")
            .on("$base/notifications", "[]").on("$base/treatment-cycles", "[]").on("$base/usage", "{}")
            .on("$base/supplements", """[
              {"id":"m1","member_id":"mem-1","kind":"medication","name":"Zinnia self medicine","dose":7.5,"dose_unit":"mg","active":true,"frequency":"daily","exclude_from_processing":true},
              {"id":"s1","member_id":"mem-1","kind":"supplement","name":"Zinnia self vitamin","active":true,"frequency":"daily","exclude_from_processing":true},
              {"id":"m2","member_id":"mem-2","kind":"medication","name":"Zinnia other medicine","active":true,"frequency":"daily","exclude_from_processing":true},
              {"id":"s2","member_id":"mem-2","kind":"supplement","name":"Zinnia other vitamin","active":true,"frequency":"daily","exclude_from_processing":true},
              {"id":"public","member_id":"mem-2","kind":"medication","name":"Public control","active":true,"frequency":"daily"}]""")
    }
    @After fun close() { gates.forEach { it.release.complete(Unit) }; api.stop() }
    @Test fun remindersNamesOnlyPrivateSelfAndClearsOnMissingSelfAndLock() {
        api.on("families/$FAMILY_ID/events", "[]")
        val session = mutableStateOf(testSession())
        val unlocked = mutableStateOf(true)
        val repo = api.repository()
        compose.renderScreen { RemindersScreen(repo, session.value, todayDate = today, unlocked = unlocked.value) }
        compose.awaitText("Public control")
        compose.onNodeWithText("Zinnia self medicine").assertExists()
        compose.onNodeWithText("Zinnia self vitamin").assertExists()
        compose.onAllNodesWithText("Kept private", substring = true).assertCountEquals(2)
        compose.onNodeWithText("Zinnia other medicine").assertDoesNotExist()
        compose.onNodeWithText("Zinnia other vitamin").assertDoesNotExist()
        compose.runOnIdle { session.value = session.value.copy(selfMemberId = null) }
        compose.onNodeWithText("Zinnia self medicine").assertDoesNotExist()
        compose.runOnIdle { session.value = testSession(); unlocked.value = false }
        compose.onNodeWithText("Zinnia self medicine").assertDoesNotExist()
        assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    }
    @Test fun remindersOtherPersonOwnerAndViewerNeverNamesPrivate() {
        val session = mutableStateOf(testSession().copy(selfMemberId = null))
        val repo = api.repository()
        compose.renderScreen { RemindersScreen(repo, session.value, todayDate = today) }
        compose.awaitText("Public control")
        for (role in listOf("owner", "admin", "viewer")) {
            compose.runOnIdle { session.value = session.value.copy(role = role) }
            compose.onNodeWithText("Zinnia self medicine").assertDoesNotExist()
            compose.onNodeWithText("Zinnia other medicine").assertDoesNotExist()
            compose.onNodeWithText("7.5", substring = true).assertDoesNotExist()
        }
    }
    @Test fun calendarAdapterDenialReachesProtectedContentBoundary() {
        val status = mutableStateOf(403)
        val contentType = mutableStateOf("application/json")
        val repo = api.repository()
        api.onMethodResponse("families/$FAMILY_ID/supplements", "GET") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(status.value)
                .setHeader("Content-Type", contentType.value).setBody("{\"detail\":\"refused\"}")
        }
        compose.renderScreen { CalendarScreen(repo, testSession(), {}, today = today) }
        compose.awaitText("Access to this calendar was rejected. Retry before showing protected health data again.")
        compose.onNodeWithText("Medication reminder").assertDoesNotExist()
        // Native isSessionRejected includes non-JSON portal refusals; it does not destroy credentials.
        compose.runOnIdle { status.value = 401; contentType.value = "text/html" }
        // The whole-screen read failure (ListReadError) labels its action "Try again".
        compose.onNodeWithText("Try again").performClick()
        compose.awaitText("Access to this calendar was rejected. Retry before showing protected health data again.")
    }
    private fun regimenChanged() {
        compose.runOnIdle {
            realtimeEffects("supplements").forEach { effect ->
                applyShellRealtimeEffect(effect, notifications = {}, reloadSession = {}, measurements = {})
            }
        }
    }
    /** Wait (20 s, like [awaitText]) until the number of nodes carrying [text] satisfies [count]. */
    private fun ComposeContentTestRule.awaitNodes(text: String, substring: Boolean, count: (Int) -> Boolean) {
        try {
            waitUntil(timeoutMillis = 20_000) { count(onAllNodesWithText(text, substring = substring).fetchSemanticsNodes().size) }
        } catch (timeout: ComposeTimeoutException) {
            throw ComposeTimeoutException("Count of \"$text\" never settled. On screen: ${visibleTexts()} || Requests: ${FakeApi.recentRequests()}")
        }
    }
    @Test fun calendarWithoutVisibleLinkedRowsOmitsPrivateDetailsFailure() = transientDetails(false, false)
    @Test fun remindersWithoutVisibleLinkedRowsOmitPrivateDetailsFailure() = transientDetails(true, false)
    @Test fun calendarWithVisibleLinkedRowOffersPrivateDetailsRetry() = transientDetails(false, true)
    @Test fun privateDetailsFeedbackDisappearsWhenLinkedRowsAreHidden() {
        val linked = mutableStateOf(true)
        val repo = api.repository()
        api.on("families/$FAMILY_ID/supplements", """{"detail":"unavailable"}""", statusCode = 503)
        compose.renderScreen {
            RegimenDisplayOwner(repo, testSession(), true) {
                RegimenDisplayFeedback(linked.value)
                androidx.compose.material3.Text("Visible content")
            }
        }
        compose.awaitText("Couldn't load private reminder details.")
        compose.runOnIdle { linked.value = false }
        compose.onNodeWithText("Couldn't load private reminder details.").assertDoesNotExist()
        compose.onNodeWithText("Retry").assertDoesNotExist()
        compose.onNodeWithText("Visible content").assertExists()
        compose.runOnIdle { linked.value = true }
        compose.onNodeWithText("Couldn't load private reminder details.").assertExists()
    }
    private fun transientDetails(reminders: Boolean, linked: Boolean) {
        if (!linked) api.on("families/$FAMILY_ID/events", """[
            {"id":"public","member_id":"mem-1","event_type":"appointment","title":"Public event control","scheduled_for":"2026-09-07","status":"scheduled"},
            {"id":"hidden","member_id":"mem-1","supplement_id":"m1","event_type":"supplement","title":"Hidden past reminder","scheduled_for":"2026-09-01","status":"scheduled"}]""")
        api.on("families/$FAMILY_ID/usage", """{"hide_past_reminders":true}""")
        api.on("families/$FAMILY_ID/supplements", """{"detail":"unavailable"}""", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen(heightDp = 1600) {
            if (reminders) RemindersScreen(repo, testSession(), todayDate = today)
            else CalendarScreen(repo, testSession(), {}, today = today)
        }
        if (linked) {
            compose.awaitText("Couldn't load private reminder details.")
            compose.onNodeWithText("Medication reminder").assertExists()
            api.on("families/$FAMILY_ID/supplements", """[{"id":"m1","member_id":"mem-1","kind":"medication","active":true,"frequency":"daily","name":"Recovered private name","exclude_from_processing":true}]""")
            compose.onNodeWithText("Retry").performClick()
            compose.awaitText("Take Recovered private name")
            compose.onNodeWithText("Couldn't load private reminder details.").assertDoesNotExist()
        } else {
            compose.awaitText("Public event control")
            compose.awaitNoLoader()
            compose.onNodeWithText("Couldn't load private reminder details.").assertDoesNotExist()
            compose.onNodeWithText("Hidden past reminder").assertDoesNotExist()
        }
    }
    @Test fun calendarRefreshesMountedPrivateNamesAndDropsDeletedItems() = mountedRefresh(false)
    @Test fun remindersRefreshMountedPrivateNamesAndSourceSchedules() = mountedRefresh(true)
    private fun mountedRefresh(reminders: Boolean) {
        val repo = api.repository()
        compose.renderScreen(heightDp = 1600) {
            if (reminders) RemindersScreen(repo, testSession(), todayDate = today)
            else CalendarScreen(repo, testSession(), {}, today = today)
        }
        if (reminders) {
            compose.awaitText("Zinnia self medicine")
            compose.onNodeWithText("Upcoming and past reminders").performClick()
        }
        compose.awaitText("Take Zinnia self medicine")
        api.on("families/$FAMILY_ID/supplements", """[
            {"id":"m1","member_id":"mem-1","kind":"medication","name":"Updated private name","active":true,"frequency":"daily","exclude_from_processing":true}]""")
        regimenChanged()
        compose.awaitText("Take Updated private name")
        // Two independent reads answer one regimen change: the event-display adapter ("Take …") and,
        // on Reminders, the source-schedule rows ("Doses"). Waiting for the first proves nothing about
        // the second, so wait for each before asserting on it.
        if (reminders) compose.awaitNodes("Updated private name", substring = false) { it > 0 }
        compose.awaitNodes("Zinnia self medicine", substring = true) { it == 0 }
        if (reminders) compose.onNodeWithText("Updated private name", substring = false).assertExists()
        api.on("families/$FAMILY_ID/supplements", "[]")
        regimenChanged()
        compose.awaitText("Medication reminder")
        compose.awaitNodes("Updated private name", substring = true) { it == 0 }
        compose.onAllNodesWithText("Updated private name", substring = true).assertCountEquals(0)
        assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    }
    @Test fun calendarRefreshedDenialRetiresSuccessfulEnrichment() {
        val repo = api.repository()
        compose.renderScreen { CalendarScreen(repo, testSession(), {}, today = today) }
        compose.awaitText("Take Zinnia self medicine")
        api.onMethodResponse("families/$FAMILY_ID/supplements", "GET") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(403).setHeader("Content-Type", "application/json").setBody("{\"detail\":\"refused\"}")
        }
        regimenChanged()
        compose.awaitText("Access to this calendar was rejected. Retry before showing protected health data again.")
        compose.onNodeWithText("Take Zinnia self medicine").assertDoesNotExist()
    }
    @Test fun calendarRegimenRefreshRetiresPendingRead() {
        val gate = Gate().also { gates += it }
        val held = java.util.concurrent.atomic.AtomicBoolean(false)
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun supplements(familyId: String, memberId: String?, includeInactive: Boolean, kind: String?): List<SupplementOut> {
                val rows = raw.supplements(familyId, memberId, includeInactive, kind)
                if (!held.getAndSet(true)) gate.hold()
                return rows
            }
        })
        compose.renderScreen { CalendarScreen(repo, testSession(), {}, today = today) }
        compose.waitUntil(5_000) { gate.entered.isCompleted }
        api.on("families/$FAMILY_ID/supplements", """[
            {"id":"m1","member_id":"mem-1","kind":"medication","name":"Updated private name","active":false,"frequency":"daily","exclude_from_processing":true}]""")
        regimenChanged()
        compose.awaitText("Take Updated private name")
        gate.release.complete(Unit)
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.onNodeWithText("Take Zinnia self medicine").assertDoesNotExist()
        compose.onNodeWithText("Take Updated private name").assertExists()
    }
    @Test fun remindersAccountOrFamilySwitchRejectsLateRead() = pendingBoundary("family")
    @Test fun remindersAccountSwitchRejectsLateRead() = pendingBoundary("account")
    @Test fun remindersLockWhileReadPendingNeverPublishesPrivate() = pendingBoundary("lock")
    private class Gate {
        val entered = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        suspend fun hold() = withContext(NonCancellable) {
            entered.complete(Unit); release.await(); exited.complete(Unit)
        }
    }
    private fun pendingBoundary(boundary: String) {
        val owner = mutableStateOf(testSession())
        val unlocked = mutableStateOf(true)
        val gate = Gate().also { gates += it }
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun supplements(familyId: String, memberId: String?, includeInactive: Boolean, kind: String?): List<SupplementOut> {
                val rows = raw.supplements(familyId, memberId, includeInactive, kind)
                gate.hold()
                return rows
            }
        })
        compose.renderScreen { RemindersScreen(repo, owner.value, todayDate = today, unlocked = unlocked.value) }
        compose.waitUntil(5_000) { gate.entered.isCompleted }
        compose.runOnIdle {
            when (boundary) {
                "family" -> owner.value = owner.value.copy(activeFamilyId = "family-2", selfMemberId = null)
                "account" -> owner.value = owner.value.copy(me = owner.value.me.copy(id = "user-2"), selfMemberId = null)
                else -> unlocked.value = false
            }
        }
        gate.release.complete(Unit)
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        // The new family intentionally has no records; the current shell is the positive control.
        compose.awaitText("Reminders")
        compose.onNodeWithText("Zinnia self medicine").assertDoesNotExist()
        compose.onNodeWithText("Take Zinnia self medicine").assertDoesNotExist()
        compose.onNodeWithText("7.5", substring = true).assertDoesNotExist()
    }
    @Test fun personalTodayAdapterDenialReachesItsOwner() = personalDenial(false)
    @Test fun meAdapterDenialReachesItsOwner() = personalDenial(true)
    private fun personalDenial(me: Boolean) {
        val session = testSession()
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        api.onMethodResponse("families/$FAMILY_ID/supplements", "GET") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(403).setHeader("Content-Type", "text/html").setBody("refused")
        }
        compose.renderScreen {
            if (me) MeScreen(vm, session, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, today = today)
            else TodayScreen(vm, session, today, onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {})
        }
        compose.awaitText("Access to this record was rejected. Retry before showing protected health data again.")
        compose.onNodeWithText("Zinnia self medicine").assertDoesNotExist()
    }

    @Test fun reminderAdapterCurrentDenialReachesItsOwner() {
        val repo = api.repository()
        api.onMethodResponse("families/$FAMILY_ID/supplements", "GET") {
            okhttp3.mockwebserver.MockResponse().setResponseCode(403).setHeader("Content-Type", "application/json").setBody("{\"detail\":\"refused\"}")
        }
        compose.renderScreen { RemindersScreen(repo, testSession(), todayDate = today) }
        compose.awaitText("Access to this calendar was rejected. Retry before showing protected health data again.")
    }
    @Test fun personalTodayNamesBadgesAndKeepsActualAmount() {
        val session = testSession()
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        var opened = ""
        compose.renderScreen(heightDp = 1600) { TodayScreen(vm, session, today, onOpen = { opened = it }, onQuickLog = { _, _ -> }, onLogReading = {}) }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Zinnia self medicine", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodesWithText("Kept private", substring = true).onFirst().assertExists()
        compose.onAllNodesWithText("7.5", substring = true).onFirst().assertExists()
        compose.onNodeWithText("Zinnia other medicine", substring = true).assertDoesNotExist()
        compose.onNodeWithContentDescription("Zinnia self medicine 7.5 mg", substring = true).performClick()
        compose.awaitText("Open Zinnia self medicine")
        compose.onNodeWithText("Open Zinnia self medicine").performClick()
        assertEquals("medications/mem-1?item=m1", opened)
    }
    @Test fun notificationSummaryStaysNeutralAndTheSheetMatchesPersonAndItem() {
        api.on("families/$FAMILY_ID/notifications", """[{"id":"n1","member_id":"mem-1","member_name":"Maya","kind":"reminder","event_type":"supplement","supplement_id":"m1","title":"Medication reminder","read":false,"scheduled_for":"2026-09-07"}]""")
        api.on("families/$FAMILY_ID/supplements", """[
            {"id":"m1","member_id":"mem-2","name":"Wrong record sentinel","active":true},
            {"id":"m1","member_id":"mem-1","kind":"medication","name":"Zinnia private name","dose":7.5,"dose_unit":"mg","active":true,"frequency":"daily","exclude_from_processing":true}]""")
        val session = testSession()
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        val sheet = mutableStateOf(false)
        compose.renderScreen {
            NotificationsScreen(vm.repo, session, {}, {}, onOpenDose = { sheet.value = true })
            if (sheet.value) DueDoseSheet(vm.repo, session, rememberDoseLog(vm, session), DueDoseTarget("mem-1"), today.toString(), null, {}, {}, {})
        }
        compose.awaitText("Medication reminder")
        compose.onNodeWithText("Zinnia private name").assertDoesNotExist()
        compose.onNodeWithText("Medication reminder").performClick()
        compose.awaitText("Zinnia private name")
        compose.onNodeWithText("Kept private").assertExists()
        compose.onNodeWithText("Wrong record sentinel").assertDoesNotExist()
        assertTrue(api.requests.none { it.startsWith("POST ") || it.startsWith("PATCH ") })
    }

}
