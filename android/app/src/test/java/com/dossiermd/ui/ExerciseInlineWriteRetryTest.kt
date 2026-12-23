package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import org.robolectric.RuntimeEnvironment
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class ExerciseInlineWriteRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        // Actual editor tests persist drafts; establish this fixture's empty state explicitly.
        runBlocking {
            val context = RuntimeEnvironment.getApplication()
            WorkoutDraftStore.clear(context)
            Assert.assertNull(WorkoutDraftStore.load(context))
        }
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya"}]""")
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    @Test fun routineShareFailureKeepsSwitchStateAndRetriesExactDesiredValue() = retry("share")
    @Test fun familyCopyFailureRetainsSourceAndRetriesSameRoutine() = retry("copy")
    @Test fun attendanceFailureKeepsClassAndRetriesSameResolution() = retry("attend")

    private fun classesWith(vararg events: EventOut) {
        api.on("$base/events", gson.toJson(events.toList()))
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "classes", todayDate = LocalDate.of(2026, 9, 8)) }
        compose.awaitText(events.first().title)
    }
    private fun awaitPosts(path: String, n: Int) =
        compose.waitUntilShowing(10_000) { api.requests.count { it == "POST $path" } == n }
    private val attended = hasClickAction() and hasText("Attended", substring = false)

    /** Each class row is keyed by its event id: a resolve that drops the row above must not hand
     *  the row below the dropped row's state. Its write state already follows the id (it is
     *  keyed inside rememberFormWrite); its open Cancel confirmation was positional, so a class
     *  resolving above closed the confirmation the user had just opened below it. */
    @Test fun aResolveAboveDoesNotResetTheRowBelow() {
        val first = EventOut("event-1", "mem-1", event_type = "class", scheduled_for = "2026-09-09", status = "scheduled", title = "Evening pilates")
        val second = EventOut("event-2", "mem-1", event_type = "class", scheduled_for = "2026-09-10", status = "scheduled", title = "Spin")
        api.onMethod("$base/events/event-2/resolve", "POST", """{"detail":"This class is closed."}""", 422)
        api.onMethod("$base/events/event-1/resolve", "POST", gson.toJson(first.copy(status = "completed")), 200, 1500)
        classesWith(first, second)
        compose.waitUntilShowing(10_000) { compose.onAllNodes(attended and isEnabled()).fetchSemanticsNodes().size == 2 }
        // Row 2's Attended fails, so its error stands.
        compose.onAllNodes(attended)[1].performScrollTo().performClick()
        awaitPosts("$base/events/event-2/resolve", 1)
        compose.awaitText("This class is closed.")
        // Row 1's Attended lands while row 2's Cancel confirmation is open; row 1 drops out.
        api.on("$base/events", gson.toJson(listOf(second)))
        compose.onAllNodes(attended)[0].performScrollTo().performClick()
        compose.onAllNodes(hasClickAction() and hasText("Cancel", substring = false))[1].performScrollTo().performClick()
        compose.awaitText("Cancel this class?")
        awaitPosts("$base/events/event-1/resolve", 1)
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText("Evening pilates").fetchSemanticsNodes().isEmpty() }
        compose.waitForIdle()
        compose.onAllNodesWithText("Cancel this class?").assertCountEquals(1)
        compose.onAllNodesWithText("This class is closed.").assertCountEquals(1)
    }

    /** A lost Attended leaves the row's attempt unresolved and LOCKED: Attended and Cancel are both
     *  disabled, so no different request (a Cancel) can be sent behind it; Retry replays the
     *  Attended under its own key. (The old "Cancel after a lost Attended needs its own key" case is
     *  unreachable by design.) */
    @Test fun aLostAttendedLocksTheRowAndOnlyRetryReplaysItsKey() {
        val event = EventOut("event-1", "mem-1", event_type = "class", scheduled_for = "2026-09-09", status = "scheduled", title = "Evening pilates")
        val path = "$base/events/event-1/resolve"
        api.onMethod(path, "POST", "{}", 503)
        classesWith(event)
        compose.waitUntilShowing(10_000) { compose.onAllNodes(attended and isEnabled()).fetchSemanticsNodes().size == 1 }
        compose.onNode(attended).performScrollTo().performClick()
        awaitPosts(path, 1)
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNode(attended).assertIsNotEnabled()
        compose.onNode(hasClickAction() and hasText("Cancel", substring = false)).assertIsNotEnabled()
        api.onMethod(path, "POST", gson.toJson(event.copy(status = "completed")), 200)
        api.on("$base/events", "[]")
        compose.retryUnknownWrite()
        awaitPosts(path, 2)
        val keys = api.createKeys(path)
        Assert.assertEquals("every resolve must carry a key: $keys", 2, keys.size)
        Assert.assertEquals("a retry of Attended replays its own key", keys[0], keys[1])
        val sent = api.requestBodies.filter { it.first == "POST" && it.second == path }
            .map { gson.fromJson(it.third, EventResolve::class.java) }
        Assert.assertEquals("both answer for the day tapped", List(2) { EventResolve("completed", "2026-09-09") }, sent)
    }
    private fun retry(action: String) {
        val routine = RoutineOut("routine-1", "Morning strength", member_id = "mem-1")
        val event = EventOut("event-1", "mem-1", event_type = "class", scheduled_for = "2026-09-09", status = "scheduled", title = "Evening pilates")
        val method = if (action == "share") "PATCH" else "POST"
        val path = when(action) { "share" -> "$base/workout-routines/routine-1"; "copy" -> "connections/connection-1/copy-routine"; else -> "$base/events/event-1/resolve" }
        if (action == "share") api.on("$base/workout-routines", gson.toJson(listOf(routine)))
        if (action == "copy") {
            api.on("units/$FAMILY_ID/connections", gson.toJson(listOf(ConnectionOut("connection-1", "accepted", "incoming", "family-2", "Other household"))))
            api.on("connections/connection-1/shared-routines", gson.toJson(listOf(routine)))
        }
        if (action == "attend") api.on("$base/events", gson.toJson(listOf(event)))
        api.onMethod(path, method, "{}", 503)
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = if(action == "attend") "classes" else "overview", todayDate = LocalDate.of(2026,9,8)) }
        compose.awaitText("Workouts, goals & details")
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.settleFakeApi()
        if (action != "attend") compose.onNodeWithText("Manage routines, plans & goal", substring = true).performScrollTo().performClick()
        val label = if (action == "copy") "Copy" else "Attended"
        val actionMatcher = if (action == "share") isToggleable() else hasClickAction() and
            (hasText(label, substring = false) or hasAnyDescendant(hasText(label, substring = false)))
        fun control(): SemanticsNodeInteraction = compose.onNode(actionMatcher, useUnmergedTree = true)
        // Opening the disclosure does not await its independent routines, connections, or
        // class-events request. Wait for the actual enabled action, including attendance.
        compose.waitUntilShowing(10_000) {
            compose.onAllNodes(actionMatcher and isEnabled(), useUnmergedTree = true).fetchSemanticsNodes().size == 1
        }
        control().performScrollTo().performClick()
        // Sharing is an update; a routine copy and a class resolution are keyed creates whose outcome is unknown.
        val error = when(action) { "share" -> "Could not change routine sharing. Try again."; else -> KEYED_WRITE_UNKNOWN }
        compose.awaitText(error)
        compose.onNodeWithText(error).performScrollTo()
        if (action == "share") control().assertIsOff()
        compose.onAllNodesWithText("Resume", substring = false).assertCountEquals(0)
        compose.capture("exercise-$action-retry-error")
        val successBody = if(action == "attend") gson.toJson(event.copy(status = "completed")) else gson.toJson(routine.copy(shared = action == "share"))
        api.onMethod(path, method, successBody, 200, 1200)
        if (action == "share") api.on("$base/workout-routines", gson.toJson(listOf(routine.copy(shared = true))))
        if (action == "attend") api.on("$base/events", "[]")
        if (action == "share") control().performScrollTo().performClick() else compose.retryUnknownWrite()
        val pending = when (action) { "share" -> "Updating sharing…"; "copy" -> "Copying…"; else -> "Saving…" }
        compose.awaitText(pending)
        // The busy state is TEXT on the disabled control, so a screen reader announces it.
        if (action == "share") control().assertIsNotEnabled() else compose.onNodeWithText(pending).assertIsNotEnabled()
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText(pending).fetchSemanticsNodes().isEmpty() }
        val writes = api.requestBodies.filter { it.first == method && it.second == path }
        Assert.assertEquals(2, writes.size)
        Assert.assertEquals(writes[0].third, writes[1].third)
        when(action) {
            "share" -> { Assert.assertEquals(true, gson.fromJson(writes.last().third, RoutineUpdate::class.java).shared); compose.waitUntilShowing(10_000) {
                compose.onAllNodes(isToggleable()).fetchSemanticsNodes().any {
                    it.config[androidx.compose.ui.semantics.SemanticsProperties.ToggleableState] == androidx.compose.ui.state.ToggleableState.On
                }
            }; control().assertIsOn() }
            "copy" -> Assert.assertEquals("routine-1", gson.fromJson(writes.last().third, RoutineCopy::class.java).routine_id)
            else -> {
                Assert.assertEquals("completed", gson.fromJson(writes.last().third, EventResolve::class.java).status)
                // The retry re-sent the class's Idempotency-Key, so a lost answer replays rather
                // than logging a second attendance.
                api.assertOneCreateKey(path)
            }
        }
    }
}
