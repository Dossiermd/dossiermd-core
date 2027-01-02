package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec

/**
 * A person switch must never paint the previous person's data under the new person's name.
 *
 * The shell's person chip reassigns [ActivePerson.memberId] without navigating on routes that carry
 * no `{memberId}`, and `load()` deliberately keeps a SUCCESSFUL result on screen while a re-keyed
 * read is in flight (`LoadRetryState` — it is what stops every save blinking to a skeleton). So on a
 * screen whose person-scoped reads are not keyed on the person, the new person's name sat over the
 * old person's workouts, calories and immunisations for as long as the new read took — on a slow
 * link, indefinitely. Each test here answers the first person's reads, then stalls the second
 * person's, switches, and looks at the screen while the second read is still in flight.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PersonScopeKeyTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val context get() = RuntimeEnvironment.getApplication()
    private val twoPeople = """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Sam Ellison"}]"""

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingAdd.target = null
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(context) }
        api = FakeApi().on("$base/members", twoPeople)
    }

    @After fun cleanup() {
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        OfflineState.markOnline()
        runBlocking { WorkoutDraftStore.clear(context) }
    }

    private fun switchTo(memberId: String) {
        compose.runOnIdle { ActivePerson.memberId = memberId }
        compose.waitForIdle()
    }

    /** Keeps looking for [ms] of real time: [text] must not be painted at any point in that window
     *  — the window in which a read not keyed on the person still shows the last person's answer. */
    private fun assertNeverShownFor(text: String, ms: Long) {
        val until = System.currentTimeMillis() + ms
        compose.waitUntil(ms + 10_000) {
            Assert.assertEquals("\"$text\" was shown for the wrong person", 0, compose.countOf(text))
            System.currentTimeMillis() >= until
        }
    }

    private fun water(memberId: String, ml: Int) =
        """[{"id":"water-$memberId","member_id":"$memberId","metric_type":"other","custom_metric":"hydration","unit":"ml","value":$ml,"measured_at":"2026-08-30T12:00:00Z"}]"""

    @Test fun switchingPersonClearsTheExerciseHeroBeforeTheNewReadSettles() {
        val day = LocalDate.of(2026, 9, 6)
        api.on("$base/workout-sessions", gson.toJson(listOf(
            WorkoutSessionOut("w1", "mem-1", "2026-09-01", duration_min = 58.0),
            WorkoutSessionOut("w2", "mem-1", "2026-09-03", duration_min = 45.0),
        )))
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
        api.on("$base/exercise-catalog", "[]")
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("2 of 3")

        // Sam's history and goal are on a slow link: both answer, but only after a while.
        api.on("$base/workout-sessions", "[]", bodyDelayMs = 4_000)
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-2")), bodyDelayMs = 4_000)
        switchTo("mem-2")

        // Maya's two sessions must not be Sam's week, ACWR or training calendar.
        compose.onNodeWithText("2 of 3").assertDoesNotExist()
        compose.onNodeWithContentDescription("This week's training summary").assertDoesNotExist()
        compose.shows("Loading training history…")

        // And once Sam's own history lands, it is Sam's.
        compose.awaitText("0 of 3")
        compose.onNodeWithText("2 of 3").assertDoesNotExist()
    }

    @Test fun switchingPersonDoesNotMeasureTheNewPersonsWeekAgainstTheLastPersonsGoal() {
        val day = LocalDate.of(2026, 9, 6)
        api.on("$base/workout-sessions", gson.toJson(listOf(
            WorkoutSessionOut("w1", "mem-1", "2026-09-01", duration_min = 58.0),
            WorkoutSessionOut("w2", "mem-1", "2026-09-03", duration_min = 45.0),
        )))
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1", weekly_sessions_target = 5)))
        api.on("$base/exercise-catalog", "[]")
        val repo = api.repository()
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("2 of 5")

        // Sam's history answers at once; only his goal is on the slow link — so the history read
        // cannot be what holds the screen back, and the goal alone decides what the hero says.
        api.on("$base/workout-sessions", "[]")
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-2", weekly_sessions_target = 4)), bodyDelayMs = 6_000)
        switchTo("mem-2")
        compose.waitUntil(10_000) {
            api.requestUrls.any { it.contains("/workout-sessions?") && it.contains("member_id=mem-2") }
        }

        // Sam's empty week must not be measured against Maya's five-session target (nor his heart-rate
        // zones against her max-HR override — the same goal read).
        assertNeverShownFor("0 of 5", 2_000)
        compose.awaitText("0 of 4")
    }

    @Test fun switchingPersonDoesNotShowTheLastPersonsNutritionTrends() {
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"protein_g":100,"carbs_g":250,"fat_g":67,"water_target_ml":2000,"dri_preset":"","nutrient_targets":{}}""")
        val food = listOf(24 to 1800, 25 to 1950, 26 to 2000, 27 to 2200, 29 to 2500, 30 to 1600)
        api.on("$base/food-entries", food.joinToString(prefix = "[", postfix = "]") { (d, calories) ->
            """{"id":"food-$d","member_id":"mem-1","logged_on":"2026-08-$d","meal":"lunch","name":"Logged meal","quantity":1,"serving_unit":"plate","source":"catalog","nutrients":{"calories":$calories,"protein_g":92,"carbs_g":210,"fat_g":58}}"""
        })
        api.on("$base/measurements", canonicalReadingsJson("""[{"id":"water-1","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","value":1900,"measured_at":"2026-08-30T12:00:00Z"}]"""))
        val vm = testViewModel(api.repository())
        compose.renderScreen { NutritionTrendsScreen(vm, testSession(onboarding = mapOf("nutrition" to "done")), currentDay = "2026-08-30") }
        compose.awaitText("6 of 7")
        // formatKcal groups thousands now ("2,008", not "2008" — NutritionScreen.kt).
        compose.shows("2,008 kcal")
        // The water read lands on its own, after or before the food read that drew the line above.
        compose.awaitText("1.9 L on average")

        api.on("$base/food-entries", "[]", bodyDelayMs = 4_000)
        api.on("$base/measurements", "[]", bodyDelayMs = 4_000)
        api.on("$base/nutrition-goal", """{"member_id":"mem-2","calorie_target":1800,"water_target_ml":1500,"dri_preset":"","nutrient_targets":{}}""", bodyDelayMs = 4_000)
        switchTo("mem-2")

        // Maya's calorie average, logging streak and hydration are not Sam's.
        compose.onNodeWithText("2,008 kcal").assertDoesNotExist()
        compose.onNodeWithText("6 of 7", substring = true).assertDoesNotExist()
        compose.onNodeWithText("1.9 L on average").assertDoesNotExist()
        compose.waitUntil(10_000) {
            api.requestUrls.any { it.contains("/food-entries?") && it.contains("member_id=mem-2") }
        }
    }

    @Test fun switchingPersonDoesNotHoldTheNewPersonsWaterToTheLastPersonsTarget() {
        api.on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"protein_g":100,"carbs_g":250,"fat_g":67,"water_target_ml":3500,"dri_preset":"","nutrient_targets":{}}""")
        api.on("$base/food-entries", "[]")
        api.on("$base/measurements", canonicalReadingsJson(water("mem-1", 1900)))
        val vm = testViewModel(api.repository())
        compose.renderScreen { NutritionTrendsScreen(vm, testSession(onboarding = mapOf("nutrition" to "done")), currentDay = "2026-08-30") }
        compose.awaitText("1.9 L on average")
        // The goal read is separate from the water read and can land after it; until then the
        // screen draws the default target, so wait for Maya's own line rather than asserting once.
        compose.awaitText("Target 3.5 L")

        // Sam's water answers at once; only his goal is on the slow link.
        api.on("$base/measurements", canonicalReadingsJson(water("mem-2", 1200)))
        api.on("$base/nutrition-goal", """{"member_id":"mem-2","calorie_target":1800,"water_target_ml":1500,"dri_preset":"","nutrient_targets":{}}""", bodyDelayMs = 6_000)
        switchTo("mem-2")
        compose.awaitText("1.2 L on average")

        // Sam's water must not be drawn against Maya's 3.5 L target line.
        compose.onNodeWithText("Target 3.5 L", substring = true).assertDoesNotExist()
        compose.awaitText("Target 1.5 L")
    }

    @Test fun switchingPersonDoesNotCarryTheLastPersonsVaccinesIntoTravelAdvice() {
        api.on("$base/travel-catalog", TRAVEL_CATALOG)
        api.on("$base/immunizations", """[{"id":"i1","member_id":"mem-1","vaccine_code":"yf","given_on":"2025-03-01"}]""")
        val repo = api.repository()
        compose.renderScreen { TravelScreen(repo, testSession()) }
        compose.awaitText("Recorded")

        api.on("$base/immunizations", "[]", bodyDelayMs = 4_000)
        switchTo("mem-2")

        // Maya's yellow-fever dose must not tell Sam he is covered for the border.
        compose.onNodeWithText("Recorded", substring = false).assertDoesNotExist()
        compose.waitUntil(10_000) {
            api.requestUrls.any { it.contains("/immunizations") && it.contains("member_id=mem-2") }
        }
    }

    @Test fun aMedicationAddedForOnePersonIsNotShownAsAddedForTheNext() {
        api.on("$base/travel-catalog", TRAVEL_CATALOG)
        api.on("$base/immunizations", "[]")
        api.onMethod("$base/supplements", "POST",
            """{"id":"s1","member_id":"mem-1","kind":"medication","active":true,"name":"Atovaquone-proguanil","frequency":"daily","target_per_day":1}""",
            statusCode = 201)
        val repo = api.repository()
        compose.renderScreen { TravelScreen(repo, testSession()) }
        compose.awaitText("Yellow fever")
        compose.onNodeWithText("Add", substring = false).performScrollTo().performClick()
        compose.awaitText("Added")

        switchTo("mem-2")

        // The receipt was Maya's: Sam has no prophylaxis, and must still be offered one.
        compose.onNodeWithText("Added", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Add", substring = false).assertExists()
    }

    @Test fun aMedicationAddedForOnePersonIsStillShownAsAddedAfterSwitchingAwayAndBack() {
        api.on("$base/travel-catalog", TRAVEL_CATALOG)
        api.on("$base/immunizations", "[]")
        api.onMethod("$base/supplements", "POST",
            """{"id":"s1","member_id":"mem-1","kind":"medication","active":true,"name":"Atovaquone-proguanil","frequency":"daily","target_per_day":1}""",
            statusCode = 201)
        val repo = api.repository()
        compose.renderScreen { TravelScreen(repo, testSession()) }
        compose.awaitText("Yellow fever")
        compose.onNodeWithText("Add", substring = false).performScrollTo().performClick()
        compose.awaitText("Added")

        switchTo("mem-2")
        compose.onNodeWithText("Add", substring = false).assertExists()
        switchTo("mem-1")

        // Nothing on this page re-reads medications, so the receipt is the only thing standing
        // between Maya and a second, duplicate daily Atovaquone-proguanil (the POST has no
        // idempotency key). Visiting Sam must not cost her it.
        compose.awaitText("Added")
        compose.onNodeWithText("Add", substring = false).assertDoesNotExist()
        Assert.assertEquals(1, api.requests.count { it == "POST $base/supplements" })
    }

    @Test fun switchingPersonDoesNotListTheLastPersonsQueuedWorkouts() {
        val day = LocalDate.of(2026, 9, 6)
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        val queue = vault.queue("user-1")
        runBlocking {
            queue.enqueue(OfflineQueue.PendingWrite("maya-queued-workout", "workout", FAMILY_ID, "workout-sessions",
                gson.toJson(WorkoutSessionCreate("mem-1", "2026-09-05", title = "Hill repeats")), 1234))
        }
        api.on("$base/workout-sessions", "[]")
        api.on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1")))
        api.on("$base/exercise-catalog", "[]")
        val repo = api.repository(vault)
        compose.renderScreen { ExerciseScreen(repo, testSession(), todayDate = day) }
        compose.awaitText("Hill repeats")

        // Sam's read of the device queue waits behind another holder of it (the replay worker, a
        // vault sweep): a moment on a quiet phone, as long as that holder takes on a busy one.
        val release = holdMonitor(queueLock(queue))
        try {
            switchTo("mem-2")
            // Maya's queued workout — with its Discard — must not be listed under Sam's name.
            compose.onNodeWithText("Hill repeats").assertDoesNotExist()
            compose.onNodeWithText("Saved on this device").assertDoesNotExist()
        } finally { release() }
    }

    /** The monitor every read and write of this queue serialises on. Reflection, because the queue
     *  exposes no way to hold it — and holding the real one is what a busy replay does. */
    private fun queueLock(queue: OfflineQueue): Any =
        OfflineQueue::class.java.getDeclaredField("lock").apply { isAccessible = true }.get(queue)!!

    /** Takes [lock] on another thread until the returned function is called (or 20 s pass). */
    private fun holdMonitor(lock: Any): () -> Unit {
        val held = CountDownLatch(1)
        val release = CountDownLatch(1)
        Thread { synchronized(lock) { held.countDown(); release.await(20, TimeUnit.SECONDS) } }
            .apply { isDaemon = true; start() }
        check(held.await(5, TimeUnit.SECONDS)) { "could not take the monitor" }
        return { release.countDown() }
    }

    private companion object {
        const val TRAVEL_CATALOG = """{"disclaimer":"Talk to a travel clinic before you go.","destinations":[
            {"key":"ke","name":"Kenya","region":"Africa",
             "vaccines":[{"code":"yf","name":"Yellow fever","requirement":"required","note":"Certificate checked at the border"}],
             "medications":[{"name":"Atovaquone-proguanil","category":"malaria","note":"Start one to two days before travel"}],
             "advice":["Use insect repellent after dusk"]}]}"""
    }
}
